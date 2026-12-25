"""SQLite 存储层：台账、结论、取证步骤、审计事件的唯一落库入口。

建表 + CRUD + 事务。GUI（T13）与写回通道共用这一层，不各自连库。

纪律：
- audit_events **只暴露 append 与 query**，模块层面不提供 update/delete
  （T51 只增不改）；
- 时间戳统一 "YYYY-MM-DD HH:MM:SS"（本地时区，datetime.now()）；
- 库文件默认 data/state.db（AppConfig.state_db_path，相对项目根解析），
  测试用 tmp_path 注入绝对路径。
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterator, Mapping

from .idempotency import verdict_content_hash

# 时间戳格式：本地时区，秒级，入库即冻结。
TS_FORMAT = "%Y-%m-%d %H:%M:%S"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    encounter_no      TEXT PRIMARY KEY,
    case_dir          TEXT NOT NULL DEFAULT '',
    state             TEXT NOT NULL DEFAULT '待取证',
    state_version     INTEGER NOT NULL DEFAULT 1,
    submission_status TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_steps (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    encounter_no     TEXT NOT NULL,
    step_no          INTEGER NOT NULL,
    tool             TEXT NOT NULL,
    tool_input_json  TEXT NOT NULL DEFAULT '{}',
    observation_json TEXT NOT NULL DEFAULT '{}',
    basis_refs_json  TEXT NOT NULL DEFAULT '[]',
    audit_trail      TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_steps_encounter ON evidence_steps (encounter_no, step_no);

CREATE TABLE IF NOT EXISTS verdicts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    encounter_no      TEXT NOT NULL,
    rule_id           TEXT NOT NULL,
    field             TEXT NOT NULL,
    list_value        TEXT NOT NULL DEFAULT '',
    home_value        TEXT NOT NULL DEFAULT '',
    verdict           TEXT NOT NULL,
    basis_refs_json   TEXT NOT NULL DEFAULT '[]',
    dict_version      TEXT NOT NULL DEFAULT '',
    confirmed         INTEGER NOT NULL DEFAULT 0,
    confirmed_by      TEXT,
    confirmed_at      TEXT,
    receipt_no        TEXT,
    submission_status TEXT NOT NULL DEFAULT '',
    content_hash      TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_verdicts_encounter ON verdicts (encounter_no);

CREATE TABLE IF NOT EXISTS ledger_entries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    encounter_no    TEXT NOT NULL,
    rule_id         TEXT NOT NULL,
    field           TEXT NOT NULL,
    value_type      TEXT NOT NULL DEFAULT '',
    suggested_value TEXT NOT NULL DEFAULT '',
    receipt_no      TEXT NOT NULL,
    dict_version    TEXT NOT NULL DEFAULT '',
    submitted_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_lookup ON ledger_entries (rule_id, field, value_type);

CREATE TABLE IF NOT EXISTS audit_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    encounter_no TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    event_type   TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_encounter ON audit_events (encounter_no, seq);
"""


def now_text() -> str:
    """统一时间戳：本地时区，秒级。"""
    return datetime.now().strftime(TS_FORMAT)


@dataclass(frozen=True)
class CaseRow:
    """cases 表的一行。"""

    encounter_no: str
    case_dir: str
    state: str
    state_version: int
    submission_status: str
    created_at: str
    updated_at: str


def _row_to_case(row: sqlite3.Row) -> CaseRow:
    return CaseRow(
        encounter_no=row["encounter_no"],
        case_dir=row["case_dir"],
        state=row["state"],
        state_version=int(row["state_version"]),
        submission_status=row["submission_status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class CaseStore:
    """台账库的唯一入口。一个实例持一条连接，线程内使用。"""

    def __init__(self, db_path: str | os.PathLike[str] | None = None) -> None:
        """db_path 缺省落 data/state.db（相对项目根）；测试注入 tmp_path。"""
        if db_path is None:
            from ..config import load_config

            config = load_config(dotenv=False)
            db_path = config.resolve(config.state_db_path)
        self.db_path = str(db_path)
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        # 自动提交模式关掉，事务一律由 transaction() 显式 BEGIN/COMMIT 管理。
        self._conn.isolation_level = None
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._init_schema()

    # ------------------------------------------------------------------ 连接

    def _init_schema(self) -> None:
        # executescript 会隐式提交在途事务，不能包进 transaction()；
        # 自动提交模式下逐条建表即可，CREATE TABLE IF NOT EXISTS 幂等。
        self._conn.executescript(_SCHEMA)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """显式事务：正常提交，异常回滚。建表与多写操作用它。"""
        conn = self._conn
        conn.execute("BEGIN")
        try:
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "CaseStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ cases

    def create_case(
        self,
        encounter_no: str,
        case_dir: str = "",
        state: str = "待取证",
    ) -> CaseRow:
        """登记一例，初始态默认「待取证」；重复登记同键即报错，不覆盖。"""
        ts = now_text()
        try:
            with self.transaction() as conn:
                conn.execute(
                    "INSERT INTO cases (encounter_no, case_dir, state,"
                    " state_version, submission_status, created_at, updated_at)"
                    " VALUES (?, ?, ?, 1, '', ?, ?)",
                    (encounter_no, case_dir, state, ts, ts),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"病例 {encounter_no} 已登记，拒绝重复建例") from exc
        return self.get_case(encounter_no)  # type: ignore[return-value]

    def get_case(self, encounter_no: str) -> CaseRow | None:
        row = self._conn.execute(
            "SELECT * FROM cases WHERE encounter_no = ?", (encounter_no,)
        ).fetchone()
        return _row_to_case(row) if row else None

    def list_cases(self, state: str | None = None) -> list[CaseRow]:
        if state is None:
            rows = self._conn.execute(
                "SELECT * FROM cases ORDER BY created_at, encounter_no"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM cases WHERE state = ? ORDER BY created_at, encounter_no",
                (state,),
            ).fetchall()
        return [_row_to_case(row) for row in rows]

    def set_submission_status(self, encounter_no: str, submission_status: str) -> None:
        """只动 submission_status 列，不动五态机的 state 列。"""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE cases SET submission_status = ?, updated_at = ?"
                " WHERE encounter_no = ?",
                (submission_status, now_text(), encounter_no),
            )

    def bump_case_state(
        self,
        encounter_no: str,
        new_state: str,
        expected_version: int,
    ) -> bool:
        """带版本号校验的状态推进：版本不匹配 → False（调用方报并发错），
        成功 → state_version+1。CAS 语义，不先读后写。"""
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE cases SET state = ?, state_version = state_version + 1,"
                " updated_at = ? WHERE encounter_no = ? AND state_version = ?",
                (new_state, now_text(), encounter_no, expected_version),
            )
            return cur.rowcount == 1

    # -------------------------------------------------------- evidence_steps

    def add_evidence_step(
        self,
        encounter_no: str,
        step_no: int,
        tool: str,
        tool_input: Mapping[str, Any],
        observation: Mapping[str, Any],
        basis_refs: list[Mapping[str, Any]] | None = None,
        audit_trail: str = "",
    ) -> int:
        """落一步取证记录（工具 / 入参 / 回填摘要 / 出处 / 审计说明）。"""
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO evidence_steps (encounter_no, step_no, tool,"
                " tool_input_json, observation_json, basis_refs_json, audit_trail,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    encounter_no,
                    step_no,
                    tool,
                    json.dumps(tool_input, ensure_ascii=False),
                    json.dumps(observation, ensure_ascii=False),
                    json.dumps(basis_refs or [], ensure_ascii=False),
                    audit_trail,
                    now_text(),
                ),
            )
            return int(cur.lastrowid)

    def list_evidence_steps(self, encounter_no: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM evidence_steps WHERE encounter_no = ? ORDER BY step_no",
            (encounter_no,),
        ).fetchall()
        return [
            {
                "id": row["id"],
                "encounter_no": row["encounter_no"],
                "step_no": row["step_no"],
                "tool": row["tool"],
                "tool_input": json.loads(row["tool_input_json"]),
                "observation": json.loads(row["observation_json"]),
                "basis_refs": json.loads(row["basis_refs_json"]),
                "audit_trail": row["audit_trail"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # -------------------------------------------------------------- verdicts

    def add_verdict(
        self,
        encounter_no: str,
        rule_id: str,
        field: str,
        list_value: str,
        home_value: str,
        verdict: str,
        basis_refs: list[Mapping[str, Any]],
        dict_version: str,
    ) -> int:
        """落一条字段级差异结论；dict_version 随落库一并快照（T50 要求）。

        content_hash 在落库时即算好存下，后续「键 + 内容哈希」判重直接比对，
        不重算 basis_refs 的序列化差异。
        """
        chash = verdict_content_hash(
            rule_id=rule_id,
            field=field,
            list_value=list_value,
            home_value=home_value,
            basis_refs=list(basis_refs),
            dict_version=dict_version,
        )
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO verdicts (encounter_no, rule_id, field, list_value,"
                " home_value, verdict, basis_refs_json, dict_version, confirmed,"
                " confirmed_by, confirmed_at, receipt_no, submission_status,"
                " content_hash, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL, NULL, '', ?, ?)",
                (
                    encounter_no,
                    rule_id,
                    field,
                    list_value,
                    home_value,
                    verdict,
                    json.dumps(list(basis_refs), ensure_ascii=False),
                    dict_version,
                    chash,
                    now_text(),
                ),
            )
            return int(cur.lastrowid)

    def get_verdict(self, verdict_id: int) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM verdicts WHERE id = ?", (verdict_id,)
        ).fetchone()
        return self._verdict_to_dict(row) if row else None

    def list_verdicts(
        self, encounter_no: str, confirmed_only: bool = False
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM verdicts WHERE encounter_no = ?"
        if confirmed_only:
            sql += " AND confirmed = 1"
        sql += " ORDER BY id"
        rows = self._conn.execute(sql, (encounter_no,)).fetchall()
        return [self._verdict_to_dict(row) for row in rows]

    @staticmethod
    def _verdict_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "encounter_no": row["encounter_no"],
            "rule_id": row["rule_id"],
            "field": row["field"],
            "list_value": row["list_value"],
            "home_value": row["home_value"],
            "verdict": row["verdict"],
            "basis_refs": json.loads(row["basis_refs_json"]),
            "dict_version": row["dict_version"],
            "confirmed": bool(row["confirmed"]),
            "confirmed_by": row["confirmed_by"],
            "confirmed_at": row["confirmed_at"],
            "receipt_no": row["receipt_no"],
            "submission_status": row["submission_status"],
            "content_hash": row["content_hash"],
            "created_at": row["created_at"],
        }

    def confirm_verdict(self, verdict_id: int, actor: str) -> None:
        """编码员勾选确认：confirmed=1 + 确认人 + 确认时刻。"""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE verdicts SET confirmed = 1, confirmed_by = ?,"
                " confirmed_at = ? WHERE id = ?",
                (actor, now_text(), verdict_id),
            )

    def set_verdict_receipt(
        self,
        verdict_id: int,
        receipt_no: str,
        submission_status: str,
    ) -> None:
        """回执号回流到结论行；只写回执与提交状态，不动内容列。"""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE verdicts SET receipt_no = ?, submission_status = ?"
                " WHERE id = ?",
                (receipt_no, submission_status, verdict_id),
            )

    def find_reusable_receipt(
        self,
        encounter_no: str,
        rule_id: str,
        field: str,
        list_value: str,
        dict_version: str,
        content: Mapping[str, Any],
    ) -> str | None:
        """「键 + 内容哈希」判重：同键且内容一致 → 返回旧回执号。

        content 是待提交的结论内容（home_value、basis_refs 等不进键的
        字段也在内）：内容变了 → 哈希对不上 → 返回 None，调用方必须
        当新请求处理，不得复用旧回执。
        """
        fresh_hash = verdict_content_hash(
            rule_id=rule_id,
            field=field,
            list_value=list_value,
            home_value=str(content.get("home_value", "")),
            basis_refs=list(content.get("basis_refs", [])),
            dict_version=dict_version,
        )
        rows = self._conn.execute(
            "SELECT * FROM verdicts WHERE encounter_no = ? AND rule_id = ?"
            " AND field = ? AND list_value = ? AND dict_version = ?",
            (encounter_no, rule_id, field, list_value, dict_version),
        ).fetchall()
        for row in rows:
            if row["receipt_no"] and row["content_hash"] == fresh_hash:
                return str(row["receipt_no"])
        return None

    # -------------------------------------------------------- ledger_entries

    def add_ledger_entry(
        self,
        encounter_no: str,
        rule_id: str,
        field: str,
        value_type: str,
        suggested_value: str,
        receipt_no: str,
        dict_version: str,
    ) -> int:
        """回执号回流台账：一条「被改成什么」的既成记录，只增不改。"""
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO ledger_entries (encounter_no, rule_id, field,"
                " value_type, suggested_value, receipt_no, dict_version,"
                " submitted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    encounter_no,
                    rule_id,
                    field,
                    value_type,
                    suggested_value,
                    receipt_no,
                    dict_version,
                    now_text(),
                ),
            )
            return int(cur.lastrowid)

    def list_ledger_entries(
        self,
        rule_id: str | None = None,
        field: str | None = None,
        value_type: str | None = None,
        encounter_no: str | None = None,
    ) -> list[dict[str, Any]]:
        """台账查询；可按规则 / 字段 / 值型 / 病例号过滤。"""
        sql = "SELECT * FROM ledger_entries WHERE 1 = 1"
        params: list[Any] = []
        if rule_id is not None:
            sql += " AND rule_id = ?"
            params.append(rule_id)
        if field is not None:
            sql += " AND field = ?"
            params.append(field)
        if value_type is not None:
            sql += " AND value_type = ?"
            params.append(value_type)
        if encounter_no is not None:
            sql += " AND encounter_no = ?"
            params.append(encounter_no)
        sql += " ORDER BY submitted_at, id"
        rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ---------------------------------------------------------- audit_events
    # 纪律：本表只增不改。模块只提供 append 与 query，**没有** update/delete。

    def append_audit_event(
        self,
        encounter_no: str,
        event_type: str,
        payload: Mapping[str, Any],
    ) -> int:
        """追加一条审计事件；seq 按病例号内 max+1 递增，只增不改。"""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM audit_events"
                " WHERE encounter_no = ?",
                (encounter_no,),
            ).fetchone()
            seq = int(row["m"]) + 1
            cur = conn.execute(
                "INSERT INTO audit_events (encounter_no, seq, event_type,"
                " payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    encounter_no,
                    seq,
                    event_type,
                    json.dumps(payload, ensure_ascii=False),
                    now_text(),
                ),
            )
            return int(cur.lastrowid)

    def query_audit_events(
        self,
        encounter_no: str | None = None,
        event_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """按病例号（或全局）回放审计链；可选按事件类型过滤。"""
        sql = "SELECT * FROM audit_events WHERE 1 = 1"
        params: list[Any] = []
        if encounter_no is not None:
            sql += " AND encounter_no = ?"
            params.append(encounter_no)
        if event_type is not None:
            sql += " AND event_type = ?"
            params.append(event_type)
        sql += " ORDER BY encounter_no, seq"
        rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "id": row["id"],
                "encounter_no": row["encounter_no"],
                "seq": row["seq"],
                "event_type": row["event_type"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]


__all__ = ["CaseRow", "CaseStore", "now_text"]
