"""取证编排层：GUI 与 CLI replay 共用的**单一出口**（T13/T16）。

本模块不 import PySide6——编排是纯业务函数，界面接线在 ui/workspace.py。
职责链（run_case_evidence）：

    load_case_bundle → 登记病例（待取证）→ 迁移取证中 → run_chain
    （可挂 EvidenceMiddleware，每步工具调用留 TOOL_CALL_AUDIT 审计元数据）
    → 每条差异结论过 basis_guard 强校验（作废的不落库、不进提交集、
    记 DEGRADE 审计）→ 结论落 verdicts 表 + 取证步骤落 evidence_steps 表
    （均按内容哈希/步序去重，重跑不产生重复行）→ 迁移待确认；
    取证失败 → 回退待取证 + DEGRADE 审计 + 显式上抛 EvidenceRunError。

字典版本：bundle.dict_version 原样随结论落库；T55 的快照接线在本层
（_record_dict_snapshot：取证时把当时用的字典版本号与摘要哈希随病例落库，
事后可复算「当时用的是哪一版字典」；刷新不推进状态的语义由 dict 模块保证）。

复用 T47–T51 已交付的状态层（state/store.py、state/machine.py、
state/submit.py、state/audit_chain.py），不重建读写层。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable

from ..adapters.contract import CaseBundleError
from ..adapters.file_drop import load_case_bundle, scan_inbox
from ..core.degrade import DEGRADE_MATRIX, apply_degrade
from ..core.models import CaseBundle
from ..core.rules import deterministic_rules
from ..evidence.basis_guard import guard_verdict
from ..evidence.middleware import EvidenceMiddleware, PostToolHook
from ..evidence.runtime import ChainResult, run_chain
from ..state import audit_chain
from ..state.idempotency import verdict_content_hash
from ..state.machine import CaseState, StateMachine
from ..state.store import CaseStore
from ..state.submit import (
    SUBMISSION_ACCEPTED,
    NoConfirmedVerdictError,
    SubmitOutcome,
    submit_case,
)

#: 缺省操作人（院内编码岗；确认/提交都落这个 actor 进审计链）。
DEFAULT_ACTOR = "编码员甲"

#: 五态分组顺序（病例列表按此分组渲染）。
STATE_GROUPS: tuple[str, ...] = (
    CaseState.PENDING_EVIDENCE.value,
    CaseState.EVIDENCING.value,
    CaseState.PENDING_CONFIRMATION.value,
    CaseState.SUBMITTED.value,
    CaseState.REJECTED.value,
)


# --------------------------------------------------------------------------- 错误分档


class EvidenceRunError(Exception):
    """一次取证编排的显式失败：错误码 + 消息 + 降级码映射。

    降级码用于界面错态文案：直接读 core/degrade.DEGRADE_MATRIX[code].ui_hint
    渲染（模型不可达 / EMR 取不到段落 / 字典缺条目三类独立文案，T15）。
    """

    def __init__(self, code: str, message: str, degrade_code: str | None = None) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.degrade_code = degrade_code or ERROR_DEGRADE_MAP.get(code, code)


#: 原始错误码 → 四类降级码的映射（三类错态文案的唯一来源是 DEGRADE_MATRIX）。
ERROR_DEGRADE_MAP: dict[str, str] = {
    "MODEL_UNREACHABLE": "MODEL_UNREACHABLE",
    "GATEWAY_UNREACHABLE": "MODEL_UNREACHABLE",
    "EMR_NO_RECORDS": "EMR_NO_RECORDS",
    "RECORDS_UNREADABLE": "EMR_NO_RECORDS",
    "RECORDS_EMPTY": "EMR_NO_RECORDS",
    "DICT_CODE_MISSING": "DICT_CODE_MISSING",
    "DICT_UNAVAILABLE": "DICT_CODE_MISSING",
}


def describe_error(code: str, message: str = "") -> tuple[str, str]:
    """错态文案：返回 (降级码, 提示文本)。

    三类错态（模型不可达 / EMR 取不到段落 / 字典缺条目）的提示文本一律取
    ``DEGRADE_MATRIX[code].ui_hint``，不许各写各的；未登记码退回原消息。
    """
    degrade_code = ERROR_DEGRADE_MAP.get(code, code)
    spec = DEGRADE_MATRIX.get(degrade_code)
    if spec is not None:
        return degrade_code, spec.ui_hint
    return degrade_code, message or "取证失败，本例回退待取证，未产生写入。"


# --------------------------------------------------------------------------- 进度估计


class StepProgressEstimator:
    """取证链步数估计：确定性规则 12 条全查 + 每条差异规则至多一次检索回填。

    M 是「截至当前已知的总步数下界估计」：差异规则出现检索需求时 +1，
    检索落地后计入。界面文案「第 N/M 步」由此而来（不假装精确，触达
    上限时 runtime 显式报不完整）。
    """

    def __init__(self) -> None:
        self.rule_count = len(deterministic_rules())
        self.searches_done = 0
        self.pending_searches = 0  # 已判差异、尚未检索回填的规则数

    def on_step(self, tool: str, tool_input: dict[str, Any], observation: dict[str, Any]) -> None:
        if tool == "check_rule" and observation.get("passed") is False:
            if [term for term in (observation.get("evidence_query") or []) if str(term).strip()]:
                self.pending_searches += 1
        elif tool == "search_records":
            self.searches_done += 1
            if self.pending_searches > 0:
                self.pending_searches -= 1

    @property
    def total_estimate(self) -> int:
        return self.rule_count + self.searches_done + self.pending_searches


ProgressCallback = Callable[[int, int, str], None]
"""进度回调：(已完成步数, 总步数估计, 当前工具名)。"""


class _AuditingPostHook(PostToolHook):
    """后钩子：工具调用审计元数据落审计链 + 进度回调。"""

    def __init__(
        self,
        store: CaseStore,
        encounter_no: str,
        progress: ProgressCallback | None = None,
        estimator: StepProgressEstimator | None = None,
    ) -> None:
        super().__init__(
            audit_sink=lambda payload: store.append_audit_event(
                encounter_no, "TOOL_CALL_AUDIT", payload
            )
        )
        self._store = store
        self._encounter_no = encounter_no
        self._progress = progress
        self._estimator = estimator

    def after_tool(self, action_tool, tool_input, observation, case, elapsed_ms, result_code="OK", retried=False):
        entry = super().after_tool(
            action_tool, tool_input, observation, case,
            elapsed_ms=elapsed_ms, result_code=result_code, retried=retried,
        )
        if self._estimator is not None:
            self._estimator.on_step(action_tool, tool_input, observation)
        if self._progress is not None:
            # 第 N 步 = 已完成的工具调用数（每步恰好一次后钩子）。
            total = self._estimator.total_estimate if self._estimator else 0
            self._progress(len(self.audit_entries), total, action_tool)
        return entry


# --------------------------------------------------------------------------- 出处集合


def searched_paragraphs(bundle: CaseBundle, chain_steps: list[Any]) -> list[dict[str, Any]]:
    """本例**已检索**的段落集合：search_records 步骤命中过的 (record_id, para_no)。

    文本以 bundle.records 为准（切块不变量保证 text 等于原文切片）；
    没检索到的段落不能当出处（basis_guard 的口径）。
    """
    keys: set[tuple[str, int]] = set()
    for step in chain_steps:
        if step.tool != "search_records":
            continue
        for hit in step.observation.get("命中") or []:
            try:
                keys.add((str(hit.get("record_id", "")), int(hit.get("para_no", 0))))
            except (TypeError, ValueError):
                continue
    return [
        record
        for record in bundle.records
        if (str(record.get("record_id", "")), int(record.get("para_no", 0))) in keys
    ]


# --------------------------------------------------------------------------- 主入口


def _register_case(store: CaseStore, encounter_no: str, case_dir: str) -> Any:
    """登记病例（幂等）：已登记复用，未登记建例为「待取证」并记建例审计。"""
    case = store.get_case(encounter_no)
    if case is None:
        store.create_case(encounter_no, case_dir, CaseState.PENDING_EVIDENCE.value)
        audit_chain.record_case_created(store, encounter_no, case_dir)
        case = store.get_case(encounter_no)
    return case


def _persist_steps(store: CaseStore, encounter_no: str, chain_steps: list[Any]) -> int:
    """取证步骤落库（按 步序+工具+入参 去重，重跑不重复落行）。返回新落行数。"""
    existing = {
        (
            int(step["step_no"]),
            str(step["tool"]),
            json.dumps(step["tool_input"], ensure_ascii=False, sort_keys=True),
        )
        for step in store.list_evidence_steps(encounter_no)
    }
    added = 0
    for step in chain_steps:
        key = (int(step.step_no), str(step.tool),
               json.dumps(step.tool_input, ensure_ascii=False, sort_keys=True))
        if key in existing:
            continue
        store.add_evidence_step(
            encounter_no,
            step.step_no,
            step.tool,
            step.tool_input,
            step.observation,
            [ref.to_dict() for ref in step.basis_refs],
            step.audit_trail,
        )
        audit_chain.record_evidence_step(
            store,
            encounter_no,
            step.step_no,
            step.tool,
            step.tool_input,
            step.observation,
            [ref.to_dict() for ref in step.basis_refs],
            step.audit_trail,
        )
        added += 1
    return added


def _persist_verdicts(
    store: CaseStore,
    encounter_no: str,
    verdicts: list[Any],
    dict_version: str,
) -> tuple[int, int]:
    """结论落库（按内容哈希去重）。返回 (新落行数, 复用行数)。

    内容一致的重跑复用既有行——已确认标记与回执号原样保留，
    这是「replay 不产生第二份修正申请」的落库侧保证。
    """
    existing_hashes = {
        str(row.get("content_hash") or "")
        for row in store.list_verdicts(encounter_no)
    }
    added = reused = 0
    for verdict in verdicts:
        refs = [ref.to_dict() for ref in verdict.basis_refs]
        chash = verdict_content_hash(
            rule_id=verdict.rule_id,
            field=verdict.field,
            list_value=verdict.list_value,
            home_value=verdict.home_value,
            basis_refs=refs,
            dict_version=verdict.dict_version or dict_version,
        )
        if chash in existing_hashes:
            reused += 1
            continue
        verdict_id = store.add_verdict(
            encounter_no,
            verdict.rule_id,
            verdict.field,
            verdict.list_value,
            verdict.home_value,
            verdict.verdict,
            refs,
            verdict.dict_version or dict_version,
        )
        audit_chain.record_verdict_produced(
            store,
            encounter_no,
            verdict_id,
            verdict.rule_id,
            verdict.field,
            verdict.list_value,
            verdict.home_value,
            verdict.verdict,
            refs,
            verdict.dict_version or dict_version,
        )
        existing_hashes.add(chash)
        added += 1
    _record_dict_snapshot(store, encounter_no, dict_version)
    return added, reused


def _record_dict_snapshot(
    store: CaseStore,
    encounter_no: str,
    dict_version: str,
) -> None:
    """T55 接线：版本快照随病例落库（取证时记下当时的字典版本号与摘要哈希）。

    - 「未刷新」/空版本：不落快照（没有可回指的版本），结论里显式保留「未刷新」；
    - 物化目录不存在或无对应域：跳过（本例无可用物化字典）；
    - 快照失败不阻断取证：显式记 DICT_SNAPSHOT_FAILED 审计，不静默吞掉。
    """
    if not dict_version or dict_version == "未刷新":
        return
    try:
        import os

        from ..config import load_config
        from ..dict.snapshot import DictStore

        cfg = load_config(dotenv=False)
        dict_dir = cfg.resolve(cfg.dict_dir)
        if not os.path.isdir(dict_dir):
            return
        dict_store = DictStore(dict_dir)
        if not dict_store.has_domain("icd10"):
            return
        summary_hash = dict_store.summary_hash("icd10")
        dict_store.record_case_snapshot(encounter_no, dict_version, summary_hash)
        store.append_audit_event(
            encounter_no,
            "DICT_SNAPSHOT_RECORDED",
            {
                "encounter_no": encounter_no,
                "dict_version": dict_version,
                "summary_hash": summary_hash or "",
                "note": "取证时的字典版本快照已随病例落库，事后可复算",
            },
        )
    except Exception as exc:  # noqa: BLE001 - 快照失败不阻断取证，但必须显式留痕
        store.append_audit_event(
            encounter_no,
            "DICT_SNAPSHOT_FAILED",
            {
                "encounter_no": encounter_no,
                "dict_version": dict_version,
                "error": str(exc),
                "note": "字典快照落库失败（不阻断取证，待人工核对）",
            },
        )


def run_case_evidence(
    store: CaseStore,
    machine: StateMachine,
    encounter_no: str,
    case_dir: str,
    actor: str = DEFAULT_ACTOR,
    middleware: Any | None = None,
    progress: ProgressCallback | None = None,
) -> ChainResult:
    """跑一例完整取证：登记 → 迁移 → 链路 → 出处强校验 → 落库 → 待确认。

    - 取证明细见模块 docstring；失败显式上抛 :class:`EvidenceRunError`
      （带降级码映射），且病例回退「待取证」+ DEGRADE 审计，不静默；
    - 终态病例（已提交/已驳回）重跑只刷新结论与出处（去重落库），
      **不推进状态、不自动再提交**；
    - ``progress`` 为可选进度回调（第 N/M 步文案由接线层渲染）。
    """
    try:
        bundle, _warnings = load_case_bundle(case_dir)
    except CaseBundleError as exc:
        raise EvidenceRunError(exc.code, exc.message) from exc

    key = str(encounter_no or "").strip() or bundle.encounter_no
    case = _register_case(store, key, case_dir)
    assert case is not None
    state = CaseState(case.state)
    version = int(case.state_version)

    # EMR 无段落：依赖原文的结论会被出处强校验作废，这里显式记一条降级审计，
    # 界面错态/横幅按 EMR_NO_RECORDS 的 ui_hint 渲染（不静默）。
    if not bundle.records:
        _record_degrade(store, key, "EMR_NO_RECORDS", detail="住院诊疗过程切块为 0 段",
                        rule_id="", field="")

    if state in (CaseState.SUBMITTED, CaseState.REJECTED):
        # 终态重跑（replay）：只刷新结论，不动五态、不再提交。
        try:
            chain = _run_with_middleware(store, key, bundle, middleware, progress)
        except Exception as exc:  # noqa: BLE001 - 终态重跑失败也要显式报
            _record_degrade(store, key, "BASIS_REJECT",
                            detail=f"终态重跑取证失败：{exc}", rule_id="", field="")
            raise EvidenceRunError("REPLAY_FAILED", f"终态病例重跑取证失败：{exc}") from exc
        _persist_steps(store, key, chain.steps)
        kept = _guard_verdicts(store, key, bundle, chain)
        _persist_verdicts(store, key, kept, bundle.dict_version)
        store.append_audit_event(
            key,
            "REPLAY",
            {
                "encounter_no": key,
                "actor": actor,
                "from_state": state.value,
                "verdicts_kept": len(kept),
                "note": "replay 重跑取证：结论按内容哈希去重落库，终态不推进、不再提交",
            },
        )
        return _with_kept(chain, kept)

    # 待取证 → 取证中（取证中=中断续跑，不重复迁移）。
    if state is CaseState.PENDING_EVIDENCE:
        version = machine.transition(
            key, CaseState.EVIDENCING, actor, version, reason="开始取证"
        )
    elif state is CaseState.PENDING_CONFIRMATION:
        # 待确认重跑（刷新结论）：不迁移状态，直接续链，留 REPLAY 痕。
        store.append_audit_event(
            key,
            "REPLAY",
            {
                "encounter_no": key,
                "actor": actor,
                "from_state": state.value,
                "note": "重跑取证刷新结论：按内容哈希去重落库，状态保持待确认",
            },
        )

    try:
        chain = _run_with_middleware(store, key, bundle, middleware, progress)
    except Exception as exc:  # noqa: BLE001 - 取证失败统一回退 + 审计 + 显式上抛
        _rollback_to_pending(store, machine, key, actor, exc)
        raise EvidenceRunError(
            getattr(exc, "code", None) or type(exc).__name__, str(exc)
        ) from exc

    _persist_steps(store, key, chain.steps)
    kept = _guard_verdicts(store, key, bundle, chain)
    _persist_verdicts(store, key, kept, bundle.dict_version)

    # 有差异且校验通过 → 待确认；全部通过 → 同样待确认（界面空态显示「无差异」）。
    current = store.get_case(key)
    if current is not None and CaseState(current.state) is CaseState.EVIDENCING:
        machine.transition(
            key, CaseState.PENDING_CONFIRMATION, actor, int(current.state_version),
            reason=f"取证完成：{len(kept)} 条差异结论通过出处强校验"
            + ("（本例无差异）" if not kept else ""),
        )
    return _with_kept(chain, kept)


def _run_with_middleware(
    store: CaseStore,
    encounter_no: str,
    bundle: CaseBundle,
    middleware: Any | None,
    progress: ProgressCallback | None,
) -> ChainResult:
    """run_chain 统一挂点：缺省中间件带审计后钩子与进度回调。"""
    if middleware is None and progress is not None:
        estimator = StepProgressEstimator()
        middleware = EvidenceMiddleware(post=_AuditingPostHook(store, encounter_no, progress, estimator))
    elif middleware is None:
        middleware = EvidenceMiddleware(
            post=PostToolHook(
                audit_sink=lambda payload: store.append_audit_event(
                    encounter_no, "TOOL_CALL_AUDIT", payload
                )
            )
        )
    return run_chain(bundle, middleware=middleware)


def _guard_verdicts(
    store: CaseStore,
    encounter_no: str,
    bundle: CaseBundle,
    chain: ChainResult,
) -> list[Any]:
    """每条差异结论过 basis_guard：作废的不落库不进提交集，记 DEGRADE 审计。"""
    searched = searched_paragraphs(bundle, chain.steps)
    kept: list[Any] = []
    for verdict in chain.verdicts:
        guard = guard_verdict(verdict, searched, requires_source=False)
        if guard.valid:
            kept.append(verdict)
            continue
        _record_degrade(
            store,
            encounter_no,
            "BASIS_REJECT",
            detail=guard.reason,
            rule_id=verdict.rule_id,
            field=verdict.field,
        )
    return kept


def _record_degrade(
    store: CaseStore,
    encounter_no: str,
    code: str,
    detail: str,
    rule_id: str = "",
    field: str = "",
) -> None:
    """降级审计：文案与提交集语义一律取 DEGRADE_MATRIX[code]。"""
    record = apply_degrade(code, encounter_no, rule_id=rule_id, field=field, detail=detail)
    store.append_audit_event(encounter_no, audit_chain.AuditEventType.DEGRADE.value, record.to_dict())


def _rollback_to_pending(
    store: CaseStore,
    machine: StateMachine,
    encounter_no: str,
    actor: str,
    exc: BaseException,
) -> None:
    """取证失败：回退待取证 + DEGRADE 审计（状态机非法迁移也不吞错）。"""
    code_text = f"{getattr(exc, 'code', '') or ''} {exc}".strip()
    _record_degrade(
        store,
        encounter_no,
        _map_failure_code(code_text),
        detail=f"取证失败回退：{exc}",
    )
    try:
        case = store.get_case(encounter_no)
        if case is not None and CaseState(case.state) is CaseState.EVIDENCING:
            machine.transition(
                encounter_no, CaseState.PENDING_EVIDENCE, actor,
                int(case.state_version), reason=f"取证失败回退：{exc}",
            )
    except Exception:  # noqa: BLE001 - 回退失败不掩盖原始错误，审计已留痕
        pass


def _map_failure_code(message: str) -> str:
    """失败消息 → 降级码：三类错态的文案来源仍是 DEGRADE_MATRIX。"""
    if "MODEL" in message.upper() or "网关" in message or "gateway" in message.lower():
        return "MODEL_UNREACHABLE"
    if "EMR" in message.upper() or "段落" in message or "RECORDS" in message.upper():
        return "EMR_NO_RECORDS"
    if "字典" in message or "DICT" in message.upper():
        return "DICT_CODE_MISSING"
    return "BASIS_REJECT"


def _with_kept(chain: ChainResult, kept: list[Any]) -> ChainResult:
    """返回只含校验通过结论的 ChainResult（作废结论不进产物）。"""
    return ChainResult(
        verdict=kept[0] if kept else None,
        verdicts=list(kept),
        steps=chain.steps,
        skipped=list(chain.skipped),
    )


# --------------------------------------------------------------------------- 提交（回执复用门）


def submit_with_receipt_reuse(
    store: CaseStore,
    machine: StateMachine,
    encounter_no: str,
    actor: str = DEFAULT_ACTOR,
    client: Any | None = None,
) -> SubmitOutcome:
    """确认门提交：全部已确认结论都能复用既有回执时**不发第二份修正申请**。

    - 一条已确认的都没有 → NoConfirmedVerdictError（submit.py 的人工确认门）；
    - 病例处于终态（已提交/已驳回）且结论内容哈希与已受理回执一致
      （find_reusable_receipt 命中）→ 复用回执号返回，不调用 client；
    - 其余 → 走 submit_case 正式通道（幂等键 + 失败分档 + 回执回流）。
    """
    case = store.get_case(encounter_no)
    if case is None:
        from ..state.submit import CaseNotRegisteredError

        raise CaseNotRegisteredError("CASE_NOT_REGISTERED", f"病例 {encounter_no} 未登记")

    confirmed = store.list_verdicts(encounter_no, confirmed_only=True)
    if not confirmed:
        raise NoConfirmedVerdictError(
            "NO_CONFIRMED_VERDICT",
            f"病例 {encounter_no} 没有任何已勾选确认的结论，拒绝提交（人工确认门）",
        )

    receipts: list[str] = []
    all_reusable = True
    for row in confirmed:
        receipt = store.find_reusable_receipt(
            encounter_no,
            str(row["rule_id"]),
            str(row["field"]),
            str(row["list_value"]),
            str(row["dict_version"]),
            {"home_value": row["home_value"], "basis_refs": row["basis_refs"]},
        )
        if not receipt:
            all_reusable = False
            break
        receipts.append(str(receipt))

    if all_reusable and CaseState(case.state) is not CaseState.PENDING_CONFIRMATION:
        return SubmitOutcome(
            ok=True,
            receipt_no=receipts[0] if receipts else None,
            status="accepted",
            attempts=0,
            submission_status=case.submission_status or SUBMISSION_ACCEPTED,
            state=case.state,
            error_code=None,
            message=(
                "结论与已受理申请一致（幂等键 + 内容哈希命中）："
                f"复用回执 {receipts[0] if receipts else '无'}，未产生第二份修正申请"
            ),
            reused=True,
        )

    return submit_case(store, encounter_no, actor, client=client)


def clear_case_confirmations(store: CaseStore, encounter_no: str, actor: str = DEFAULT_ACTOR) -> int:
    """清空本例的确认结果（破坏性操作，界面须二次确认后才调）。

    只清「已确认且未提交」（无回执号）的行——已提交条目的确认是既成事实，
    不动。每条清空记 UNCONFIRM 审计（审计链只增不改）。返回清空行数。
    """
    rows = store.list_verdicts(encounter_no)
    cleared = 0
    cleared_rows: list[dict[str, Any]] = []
    with store.transaction() as conn:
        for row in rows:
            if row["confirmed"] and not row["receipt_no"]:
                conn.execute(
                    "UPDATE verdicts SET confirmed = 0, confirmed_by = NULL,"
                    " confirmed_at = NULL WHERE id = ?",
                    (int(row["id"]),),
                )
                cleared += 1
                cleared_rows.append(row)
    # 审计追加放在事务外：append_audit_event 自带事务，不能嵌套 BEGIN。
    for row in cleared_rows:
        store.append_audit_event(
            encounter_no,
            "UNCONFIRM",
            {
                "encounter_no": encounter_no,
                "verdict_id": int(row["id"]),
                "rule_id": str(row["rule_id"]),
                "field": str(row["field"]),
                "cleared_by": actor,
            },
        )
    return cleared


# --------------------------------------------------------------------------- inbox 待办


class InboxScanError(Exception):
    """inbox 扫描失败（目录不存在/不可读）：显式报错，不静默返回空。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass
class ScanSummary:
    """一次 inbox 扫描的产物：新登记 / 已存在跳过 / 拒收明细。"""

    registered: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    rejected: list[tuple[str, str, str]] = field(default_factory=list)  # (目录, 码, 消息)
    warnings: list[str] = field(default_factory=list)


def register_inbox_scan(
    store: CaseStore,
    inbox_dir: str,
    actor: str = DEFAULT_ACTOR,
) -> ScanSummary:
    """全量扫描 inbox：新病例目录登记入待办（待取证），已登记跳过，坏例显式收集。"""
    try:
        results = scan_inbox(inbox_dir)
    except CaseBundleError as exc:
        raise InboxScanError(exc.code, exc.message) from exc

    summary = ScanSummary()
    for case_dir, bundle, errors, warnings in results:
        summary.warnings.extend(warnings)
        if bundle is None:
            for error in errors or [{"code": "UNEXPECTED_ERROR", "message": "读取失败"}]:
                summary.rejected.append((case_dir, str(error.get("code", "")), str(error.get("message", ""))))
            continue
        if store.get_case(bundle.encounter_no) is not None:
            summary.skipped.append(bundle.encounter_no)
            continue
        store.create_case(bundle.encounter_no, case_dir, CaseState.PENDING_EVIDENCE.value)
        audit_chain.record_case_created(store, bundle.encounter_no, case_dir)
        summary.registered.append(bundle.encounter_no)
    return summary


# --------------------------------------------------------------------------- 三关键数值


def count_key_numbers(store: CaseStore) -> dict[str, int]:
    """三关键数值（托盘 tooltip 与主窗状态栏同源）：

    - 待办 = 待取证 + 取证中（还没到人工确认的例）；
    - 待确认 = 待确认；
    - 本周已提交 = 已提交且 updated_at 在本周（周一起算）。
    """
    cases = store.list_cases()
    pending = sum(
        1
        for case in cases
        if case.state in (CaseState.PENDING_EVIDENCE.value, CaseState.EVIDENCING.value)
    )
    confirming = sum(1 for case in cases if case.state == CaseState.PENDING_CONFIRMATION.value)
    today = date.today()
    week_start = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d") + " 00:00:00"
    submitted_week = sum(
        1
        for case in cases
        if case.state == CaseState.SUBMITTED.value and str(case.updated_at) >= week_start
    )
    return {"pending": pending, "confirming": confirming, "submitted_week": submitted_week}


__all__ = [
    "DEFAULT_ACTOR",
    "ERROR_DEGRADE_MAP",
    "STATE_GROUPS",
    "EvidenceRunError",
    "InboxScanError",
    "ScanSummary",
    "StepProgressEstimator",
    "clear_case_confirmations",
    "count_key_numbers",
    "describe_error",
    "register_inbox_scan",
    "run_case_evidence",
    "searched_paragraphs",
    "submit_with_receipt_reuse",
]
