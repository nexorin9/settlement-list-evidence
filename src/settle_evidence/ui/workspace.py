"""界面接线层：把 state 库与取证编排接进三视图（T13/T14/T15）。

WorkspaceController 是 MainWindow（骨架容器）与 wiring（纯业务编排）之间的
唯一接线点：病例列表分组刷新、取证链步骤、差异表真数据、逐条勾选确认门、
出处点开原文高亮、提交与回执可见、三类错态、降级横幅、toast、响应式两档。

纪律：
- 业务写操作一律经 wiring / state 层，本文件不直写库（确认清空走
  wiring.clear_case_confirmations，其内部用 store.transaction 公共接口）；
- 颜色/字号/间距/圆角/时长一律 theme.TOKENS 或 theme.motion_duration，
  代码无裸色值裸字号；图标只用 SVG 资源；无 emoji；
- 破坏性操作（清空确认）先 QMessageBox 二次确认；
- 增量刷新：行序不变只 dataChanged，结构变化才 reset（T13）。
"""

from __future__ import annotations

import os
from typing import Any, Callable

from PySide6.QtCore import (
    QFileSystemWatcher,
    QObject,
    QPoint,
    QPropertyAnimation,
    QTimer,
    Qt,
    Signal,
)
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QWidget,
)

from . import wiring
from ..adapters.file_drop import RECORDS_FILE
from ..config import AppConfig, load_config
from ..core.degrade import DEGRADE_MATRIX
from ..dict.refresh import DictionaryRefreshError, refresh_dictionary
from ..state import audit_chain
from ..state.machine import CaseState, StateMachine
from ..state.store import CaseStore, now_text
from . import theme
from .main_window import (
    STATE_DEFAULT,
    STATE_EMPTY,
    STATE_ERROR,
    STATE_LOADING,
    MainWindow,
)
from .models import VerdictTableModel
from .source_view import SourceQuoteDialog

#: 响应式窄档阈值：窗口宽度低于此值按 768 档折叠左栏。
NARROW_TIER_WIDTH = 1000

#: toast 驻留时长（毫秒）：读取展示够一次呼吸，不参与动效降级。
TOAST_HOLD_MS = 2400


# --------------------------------------------------------------------------- inbox 目录监听


class InboxWatcher(QObject):
    """QFileSystemWatcher 监听 inbox/ 目录：子目录新增/文件落定 → 防抖回调。

    监听失败（目录不存在/权限不足）发 ``watch_failed`` 信号并显式提示，
    不静默降级成「永远扫不到」。
    """

    dropped = Signal(list)      # 新落定的病例目录列表
    watch_failed = Signal(str)  # 显式失败原因

    def __init__(self, inbox_dir: str, debounce_ms: int = 600, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.inbox_dir = inbox_dir
        self._watcher = QFileSystemWatcher(self)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(debounce_ms)
        self._timer.timeout.connect(self._flush)
        self._watcher.directoryChanged.connect(self._on_changed)

    @property
    def watching(self) -> bool:
        return self._watcher.directories() != []

    def start(self) -> bool:
        """启动监听；失败发信号并返回 False（调用方给显式提示）。"""
        if not os.path.isdir(self.inbox_dir):
            self.watch_failed.emit(f"inbox 目录不存在：{self.inbox_dir}，监听未启动")
            return False
        if not self._watcher.addPath(self.inbox_dir):
            self.watch_failed.emit(
                f"inbox 目录监听注册失败（权限不足或平台不支持）：{self.inbox_dir}"
            )
            return False
        return True

    def _on_changed(self, _path: str) -> None:
        # 防抖：落盘过程中的多次事件合并成一次扫描。
        self._timer.start()

    def _flush(self) -> None:
        """把 inbox 根下的子目录清单交给接线层（新增判定在 store 侧幂等）。"""
        try:
            entries = sorted(os.listdir(self.inbox_dir))
        except OSError as exc:
            self.watch_failed.emit(f"inbox 目录读取失败：{exc}")
            return
        dirs = [
            os.path.join(self.inbox_dir, name)
            for name in entries
            if os.path.isdir(os.path.join(self.inbox_dir, name))
        ]
        if dirs:
            self.dropped.emit(dirs)

    def stop(self) -> None:
        self._timer.stop()
        self._watcher.removePaths(self._watcher.directories())


# --------------------------------------------------------------------------- 接线控制器


class WorkspaceController(QObject):
    """主窗接线控制器：三视图 ↔ state 库 ↔ 取证编排。"""

    counts_changed = Signal(dict)  # 三关键数值变化（托盘同源刷新）
    toast_shown = Signal(str)

    def __init__(
        self,
        window: MainWindow,
        store: CaseStore,
        machine: StateMachine,
        *,
        config: AppConfig | None = None,
        actor: str = wiring.DEFAULT_ACTOR,
        client_factory: Callable[[], Any] | None = None,
        inbox_dir: str | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.window = window
        self.store = store
        self.machine = machine
        self.config = config or load_config(dotenv=False)
        self.actor = actor
        self.client_factory = client_factory or (lambda: None)
        self.inbox_dir = inbox_dir or self.config.resolve(self.config.inbox_dir)

        self.current_encounter: str | None = None
        self.degrade_codes: set[str] = set()
        self._banner_dismissed = False
        self._case_collapsed = False
        self.last_toast = ""
        #: 本次会话的 toast 动效时长（reduced motion 时归零=等价降级）。
        self.toast_durations = {"enter": 0, "exit": 0}

        self._build_pagination_bar()
        self._wire_signals()

        window.resize_callback = self.apply_tier
        self.apply_tier(window.width())

    # ------------------------------------------------------------------ 信号接线

    def _wire_signals(self) -> None:
        w = self.window
        w.start_button.clicked.connect(self.start_evidence_selected)
        w.submit_button.clicked.connect(self.submit_current)
        w.clear_button.clicked.connect(self.clear_confirmations_current)
        w.case_toggle_button.clicked.connect(self.toggle_case_pane)
        w.case_view.clicked.connect(self._on_case_clicked)
        w.verdict_view.clicked.connect(self._on_verdict_clicked)
        for pane in (w.case_pane, w.chain_pane, w.diff_pane):
            pane.empty_panel.action_clicked.connect(self._on_empty_action)
            pane.error_panel.action_clicked.connect(self._on_error_action)

    def _on_empty_action(self, _text: str) -> None:
        """空态行动入口：打开 inbox 目录并立即扫描。"""
        self.open_inbox()

    def _on_error_action(self, _text: str) -> None:
        """错态行动入口「重试」：当前例重跑取证；无当前例则扫描 inbox。"""
        if self.current_encounter is not None:
            self.start_evidence_selected()
        else:
            self.scan_inbox()

    def open_inbox(self) -> None:
        os.makedirs(self.inbox_dir, exist_ok=True)
        try:
            from PySide6.QtGui import QDesktopServices
            from PySide6.QtCore import QUrl

            QDesktopServices.openUrl(QUrl.fromLocalFile(self.inbox_dir))
        except Exception:  # noqa: BLE001 - 无桌面环境时退化为仅扫描，不崩
            pass
        self.scan_inbox()

    def scan_inbox(self) -> wiring.ScanSummary | None:
        """全量扫描 inbox → 新例登记入待办（待取证）→ 刷新病例列表与三关键数值。

        监听/扫描失败（目录不存在/权限不足）显式提示：toast + 状态栏标记 +
        病例列表错态，不静默。
        """
        try:
            summary = wiring.register_inbox_scan(self.store, self.inbox_dir, actor=self.actor)
        except wiring.InboxScanError as exc:
            self.toast(f"inbox 扫描失败：{exc.message}")
            self.window.set_status_marker(f"inbox 不可用：{exc.code}")
            self.window.set_pane_state("case", STATE_ERROR)
            self.window.case_pane.error_panel.set_error(
                exc.code, f"inbox 目录不可用：{exc.message}。请确认目录存在且有读取权限。"
            )
            return None
        # 只清 inbox 相关标记，降级标记（语义降级中）不被扫描成功冲掉。
        if self.window.status_marker.startswith("inbox"):
            self.window.set_status_marker("")
        self.refresh_cases()
        if summary is not None and summary.registered:
            self.toast(f"收件箱扫描：新登记 {len(summary.registered)} 例待办")
        elif summary is not None and summary.rejected:
            detail = "；".join(f"{code} {message}" for _dir, code, message in summary.rejected[:2])
            self.toast(f"收件箱扫描：{len(summary.rejected)} 例拒收（{detail}）")
        elif summary is not None:
            self.toast("收件箱扫描：无新病例")
        return summary

    # ------------------------------------------------------------------ 病例列表（分组 + 增量刷新）

    def _build_case_rows(self) -> list[dict[str, Any]]:
        cases = self.store.list_cases()
        by_state: dict[str, list[Any]] = {state: [] for state in wiring.STATE_GROUPS}
        for case in cases:
            by_state.setdefault(case.state, []).append(case)
        rows: list[dict[str, Any]] = []
        for state, group_cases in by_state.items():
            rows.append(
                {
                    "key": f"group:{state}",
                    "kind": "header",
                    "title": f"{state}（{len(group_cases)}）",
                    "bold": True,
                }
            )
            for case in group_cases:
                rows.append(
                    {
                        "key": f"case:{case.encounter_no}",
                        "kind": "case",
                        "encounter_no": case.encounter_no,
                        "title": case.encounter_no,
                        "subtitle": f"{state} · 提交状态：{case.submission_status or '未发起'}",
                        "state": case.state,
                    }
                )
        return rows

    def refresh_cases(self) -> None:
        """增量刷新：行序不变只 dataChanged；结构变化（增减/换序）才 reset。"""
        rows = self._build_case_rows()
        model = self.window.case_model
        old = model.rows()
        old_keys = [str(row.get("key", row.get("title", ""))) for row in old]
        new_keys = [str(row.get("key", "")) for row in rows]
        if old_keys != new_keys:
            model.set_rows(rows)  # 结构变化：行级 reset
        else:
            for index, (old_row, new_row) in enumerate(zip(old, rows)):
                if old_row != new_row:
                    model.replace_row(index, new_row)  # 数据变化：dataChanged
        if not rows:
            self.window.set_pane_state("case", STATE_EMPTY)
        else:
            self.window.set_pane_state("case", STATE_DEFAULT)
        self.refresh_status()

    def _on_case_clicked(self, index: Any) -> None:
        rows = self.window.case_model.rows()
        if not (0 <= index.row() < len(rows)):
            return
        row = rows[index.row()]
        if row.get("kind") != "case":
            return  # 分组标题行不响应
        self.select_case(str(row.get("encounter_no", "")))

    # ------------------------------------------------------------------ 选中病例：取证链 + 差异表

    def select_case(self, encounter_no: str) -> None:
        self.current_encounter = encounter_no
        case = self.store.get_case(encounter_no)
        self._load_chain_steps(encounter_no)
        self._load_verdicts(encounter_no)
        self.window.start_button.setEnabled(
            case is not None and case.state == CaseState.PENDING_EVIDENCE.value
        )
        self._update_gate()
        self._update_primary()
        self._load_degrade_state(encounter_no)

    @staticmethod
    def _step_subtitle(step: dict[str, Any]) -> str:
        """取证步骤副标题：入参摘要 + 回填摘要 + 时刻（tooltip 可见）。"""
        observation = step.get("observation") or {}
        detail = observation.get("detail") or observation.get("原因") or ""
        if not detail:
            if "命中数" in observation:
                detail = f"命中 {observation['命中数']} 段"
            elif "passed" in observation:
                detail = {True: "通过", False: "差异", None: "无法判定"}.get(
                    observation["passed"], str(observation.get("passed"))
                )
        params = "，".join(
            f"{key}={value}"
            for key, value in (step.get("tool_input") or {}).items()
            if not str(key).startswith("_")
        )[:80]
        parts = [part for part in (params, detail, step.get("created_at", "")) if part]
        return " · ".join(parts)

    def _load_chain_steps(self, encounter_no: str) -> None:
        steps = self.store.list_evidence_steps(encounter_no)
        rows = [
            {
                "key": f"step:{step['step_no']}",
                "title": f"第 {step['step_no']} 步 · {step['tool']}",
                "subtitle": self._step_subtitle(step),
            }
            for step in steps
        ]
        self.window.step_model.set_rows(rows)
        if rows:
            self.window.set_pane_state("chain", STATE_DEFAULT)
        else:
            self.window.chain_pane.empty_panel.desc_label.setText(
                "该例尚无取证步骤：选中后点「开始取证」跑取证链。"
            )
            self.window.set_pane_state("chain", STATE_EMPTY)

    def _load_verdicts(self, encounter_no: str) -> None:
        verdicts = self.store.list_verdicts(encounter_no)
        rows = [
            {
                "key": f"verdict:{row['id']}",
                "id": row["id"],
                "field": row["field"],
                "list_value": row["list_value"],
                "home_value": row["home_value"],
                "verdict": row["verdict"],
                "rule_id": row["rule_id"],
                "dict_version": row["dict_version"],
                "basis_refs": row["basis_refs"],
                "confirmed": row["confirmed"],
                "receipt_no": row["receipt_no"],
                # 出处强校验口径：无出处的结论不可勾选、不进提交集（T14）。
                "basis_ok": bool(row["basis_refs"]),
            }
            for row in verdicts
        ]
        self.window.verdict_model.set_rows(rows)
        self._sync_pagination()
        if rows:
            self.window.set_pane_state("diff", STATE_DEFAULT)
        else:
            self.window.diff_pane.empty_panel.desc_label.setText(
                "本例无差异：全部确定性规则通过（或尚未取证）。"
            )
            self.window.set_pane_state("diff", STATE_EMPTY)

    def _load_degrade_state(self, encounter_no: str) -> None:
        """把本例审计链里的 DEGRADE 事件收进横幅状态（文案来源 DEGRADE_MATRIX）。"""
        self.degrade_codes = set()
        for event in self.store.query_audit_events(encounter_no=encounter_no):
            if event["event_type"] != "DEGRADE":
                continue
            code = str((event.get("payload") or {}).get("code", ""))
            if code in DEGRADE_MATRIX:
                self.degrade_codes.add(code)
        self._banner_dismissed = False
        self._render_banner()

    # ------------------------------------------------------------------ 取证执行（加载态 + 三态）

    def start_evidence_selected(self) -> None:
        encounter_no = self.current_encounter
        if encounter_no is None:
            self.toast("请先在病例列表选择一例")
            return
        case = self.store.get_case(encounter_no)
        if case is None or case.state != CaseState.PENDING_EVIDENCE.value:
            self.toast("只有「待取证」的病例可以发起取证")
            return

        self.window.set_pane_state("chain", STATE_LOADING)
        panel = self.window.chain_pane.loading_panel
        panel.desc_label.setText("正在取证…")
        panel.progress.setRange(0, 0)  # 不确定进度起步

        def progress(step_no: int, total: int, tool: str) -> None:
            panel.desc_label.setText(f"正在取证 第 {step_no}/{total} 步 · {tool}")
            if total > 0:
                panel.progress.setRange(0, total)
                panel.progress.setValue(min(step_no, total))

        try:
            result = wiring.run_case_evidence(
                self.store,
                self.machine,
                encounter_no,
                case.case_dir,
                actor=self.actor,
                progress=progress,
            )
        except wiring.EvidenceRunError as exc:
            self._show_evidence_error(exc)
            return

        self.refresh_cases()
        self.select_case(encounter_no)
        if result.verdicts:
            self.toast(f"取证完成：{len(result.verdicts)} 条差异待确认")
        else:
            self.toast("取证完成：本例无差异")

    def _show_evidence_error(self, exc: wiring.EvidenceRunError) -> None:
        """错态三类独立文案：提示文本一律取 DEGRADE_MATRIX[code].ui_hint。"""
        degrade_code, hint = wiring.describe_error(exc.code, exc.message)
        self.refresh_cases()
        self.select_case(self.current_encounter or "")
        # 错态在 select_case 之后落位（select_case 会按数据重置窗格状态）。
        self.window.set_pane_state("chain", STATE_ERROR)
        self.window.chain_pane.error_panel.set_error(degrade_code, hint)
        # 横幅在 select_case 之后注入（select_case 会从审计链重建降级集合）。
        if degrade_code == "MODEL_UNREACHABLE":
            self.note_degrade("MODEL_UNREACHABLE")
        self.toast(f"取证失败：{exc.message}")

    # ------------------------------------------------------------------ 差异表：勾选确认门（T14）

    def _on_verdict_clicked(self, index: Any) -> None:
        model = self.window.verdict_model
        if not index.isValid():
            return
        column = index.column()
        rows = model.page_rows()
        if not (0 <= index.row() < len(rows)):
            return
        row = rows[index.row()]

        if column == VerdictTableModel.CHECK_COLUMN:
            self._toggle_confirmation(row, index.row())
        elif column == next(i for i, (_, key) in enumerate(model.COLUMNS) if key == "basis"):
            self._open_source(index.row())

    def _toggle_confirmation(self, row: dict[str, Any], page_row: int) -> None:
        if not VerdictTableModel.is_checkable(row):
            self.toast("该条出处缺失（未命中已检索段落），按出处强校验不可确认、不进提交集")
            return
        case = self.store.get_case(self.current_encounter or "")
        if case is None or case.state != CaseState.PENDING_CONFIRMATION.value:
            self.toast("本例不在「待确认」态，确认不可更改")
            return
        verdict_id = int(row["id"])
        checked = not bool(row.get("confirmed", False))
        if checked:
            self.store.confirm_verdict(verdict_id, self.actor)
            audit_chain.record_confirm(
                self.store,
                str(self.current_encounter or ""),
                verdict_id,
                str(row.get("rule_id", "")),
                str(row.get("field", "")),
                self.actor,
                now_text(),
                str(row.get("dict_version", "")),
            )
        else:
            with self.store.transaction() as conn:
                conn.execute(
                    "UPDATE verdicts SET confirmed = 0, confirmed_by = NULL,"
                    " confirmed_at = NULL WHERE id = ?",
                    (verdict_id,),
                )
            self.store.append_audit_event(
                str(self.current_encounter or ""),
                "UNCONFIRM",
                {"verdict_id": verdict_id, "cleared_by": self.actor, "reason": "人工取消勾选"},
            )
        self.window.verdict_model.set_confirmed(page_row, checked)
        self._update_gate()
        self._update_primary()

    def _open_source(self, page_row: int) -> None:
        """点出处列 → 打开病历原文段落视图并高亮 start_index 区间。"""
        rows = self.window.verdict_model.page_rows()
        if not (0 <= page_row < len(rows)):
            return
        row = rows[page_row]
        refs = row.get("basis_refs") or []
        if not refs:
            self.toast("该条结论无原文出处（条款型或出处缺失），没有可点回的段落")
            return
        case = self.store.get_case(self.current_encounter or "")
        records_path = os.path.join(case.case_dir if case else "", RECORDS_FILE)
        if not case or not os.path.isfile(records_path):
            self.toast("读不到本例的住院诊疗过程原文，无法打开出处视图")
            return
        try:
            records_text = open(records_path, encoding="utf-8").read()
        except OSError as exc:
            self.toast(f"原文读取失败：{exc}")
            return
        dialog = SourceQuoteDialog(records_text, refs, parent=self.window)
        dialog.exec()

    # ------------------------------------------------------------------ 提交（确认门 + 回执可见）

    def _unconfirmed_count(self) -> int:
        if self.current_encounter is None:
            return 0
        verdicts = self._checkable_verdicts()
        return sum(1 for row in verdicts if not row["confirmed"])

    def _checkable_verdicts(self) -> list[dict[str, Any]]:
        """可勾选口径的结论行：出处缺失的行不进确认门分母（也不进提交集）。"""
        if self.current_encounter is None:
            return []
        return [
            row
            for row in self.store.list_verdicts(self.current_encounter)
            if VerdictTableModel.is_checkable(row)
        ]

    def _update_gate(self) -> None:
        """提交按钮确认门：未全部确认可提交 → 禁用 + 可操作提示。"""
        w = self.window
        case = self.store.get_case(self.current_encounter or "") if self.current_encounter else None
        checkable = self._checkable_verdicts()
        total = len(checkable)
        confirmed = sum(1 for row in checkable if row["confirmed"])
        unconfirmable_count = (
            len(self.store.list_verdicts(self.current_encounter)) - total
            if self.current_encounter else 0
        )
        submittable = (
            case is not None
            and case.state == CaseState.PENDING_CONFIRMATION.value
            and total > 0
            and confirmed == total
        )
        w.submit_button.setEnabled(submittable)
        if not submittable and total > 0:
            unconfirmed = total - confirmed
            if unconfirmed:
                hint = f"还有 {unconfirmed} 条未确认：逐条勾选确认后才能提交修正申请"
                if unconfirmable_count:
                    hint += f"（另有 {unconfirmable_count} 条出处缺失，不进提交集）"
                w.submit_button.setStatusTip(hint)
                w.submit_button.setToolTip(hint)
            elif unconfirmable_count:
                hint = (
                    f"可勾选条目已全部确认；另有 {unconfirmable_count} 条出处缺失，"
                    "按出处强校验不进提交集"
                )
                w.submit_button.setStatusTip(hint)
                w.submit_button.setToolTip(hint)
            else:
                w.submit_button.setStatusTip("本例已提交或不在「待确认」态")
        else:
            w.submit_button.setStatusTip("")
            w.submit_button.setToolTip("")
        # 清空确认：待确认态且有未提交的已确认条目时可用（破坏性，二次确认）。
        clearable = (
            case is not None
            and case.state == CaseState.PENDING_CONFIRMATION.value
            and any(
                row["confirmed"] and not row["receipt_no"]
                for row in self.store.list_verdicts(self.current_encounter or "")
            )
        )
        w.clear_button.setEnabled(clearable)
        w.clear_button.setStatusTip("清空本例未提交条目的确认结果（需二次确认）")

    def submit_current(self) -> None:
        if self.current_encounter is None:
            self.toast("请先选择病例")
            return
        unconfirmed = self._unconfirmed_count()
        if unconfirmed:
            self.toast(f"还有 {unconfirmed} 条未确认，提交被确认门拦下")
            return
        try:
            outcome = wiring.submit_with_receipt_reuse(
                self.store,
                self.machine,
                self.current_encounter,
                actor=self.actor,
                client=self.client_factory(),
            )
        except Exception as exc:  # noqa: BLE001 - 提交编排显式报错都要给反馈
            self.toast(f"提交失败：{exc}")
            return
        if outcome.receipt_no:
            self.window.receipt_label.setText(f"回执：{outcome.receipt_no}")
            self.window.receipt_label.setVisible(True)
        if outcome.ok:
            self.toast(
                ("复用回执 " if outcome.reused else "修正申请已受理，回执 ")
                + f"{outcome.receipt_no or '（无）'}"
            )
        else:
            self.toast(f"提交结果：{outcome.submission_status} · {outcome.message}")
        self.refresh_cases()
        if self.current_encounter:
            self.select_case(self.current_encounter)
        self._update_gate()
        self._update_primary()

    def clear_confirmations_current(self) -> None:
        """破坏性操作二次确认：QMessageBox 模态（禁原生 alert 风格）。"""
        if self.current_encounter is None:
            return
        answer = QMessageBox.question(
            self.window,
            "清空本例确认结果",
            f"将清空病例 {self.current_encounter} 所有未提交条目的勾选确认，"
            "已提交条目的确认不受影响。确定继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.toast("已取消：未清空任何确认")
            return
        cleared = wiring.clear_case_confirmations(self.store, self.current_encounter, self.actor)
        self.toast(f"已清空 {cleared} 条确认结果")
        self.refresh_cases()
        self.select_case(self.current_encounter)

    # ------------------------------------------------------------------ 降级横幅（T15）

    def note_degrade(self, code: str) -> None:
        if code in DEGRADE_MATRIX:
            self.degrade_codes.add(code)
            self._banner_dismissed = False
            self._render_banner()

    def _render_banner(self) -> None:
        w = self.window
        # 常驻横幅只挂「模型不可达」语义（T15）；其余降级码走错态文案与 toast。
        if "MODEL_UNREACHABLE" not in self.degrade_codes or self._banner_dismissed:
            w.set_banner(None)
            return
        code = "MODEL_UNREACHABLE"
        spec = DEGRADE_MATRIX[code]
        tokens = theme.tokens()

        banner = QWidget()
        banner.setObjectName("DegradeBanner")
        banner.setStyleSheet(
            f"#DegradeBanner {{ background: {tokens['color_warning_subtle']}; "
            f"border: {tokens['size_hairline']} solid {tokens['color_warning']}; "
            f"border-radius: {tokens['radius_md']}; }}"
        )
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(
            int(tokens["space_3"].rstrip("px")),
            int(tokens["space_2"].rstrip("px")),
            int(tokens["space_3"].rstrip("px")),
            int(tokens["space_2"].rstrip("px")),
        )
        layout.setSpacing(int(tokens["space_2"].rstrip("px")))
        icon = QLabel()
        icon.setPixmap(theme.icon_pixmap("pending-review", "color_warning", int(tokens["size_icon_md"].rstrip("px"))))
        layout.addWidget(icon)
        text = QLabel(
            (f"语义判定已降级为{spec.label}" if code == "MODEL_UNREACHABLE" else f"{spec.label}")
            + f"：{spec.ui_hint}"
        )
        text.setWordWrap(True)
        text.setStyleSheet(
            f"color: {tokens['color_warning']}; font-size: {tokens['font_size_sm']};"
        )
        layout.addWidget(text, stretch=1)
        close_button = QPushButton("关闭")
        close_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        close_button.clicked.connect(self._dismiss_banner)
        layout.addWidget(close_button)

        w.set_banner(banner)
        # 动效落点一：横幅出现（时长取令牌档位；reduced motion 归零=等价降级）。
        duration = theme.motion_duration("duration_1")
        self._banner_animation: QPropertyAnimation | None = None
        if duration > 0:
            effect = QGraphicsOpacityEffect(banner)
            banner.setGraphicsEffect(effect)
            animation = QPropertyAnimation(effect, b"opacity", banner)
            animation.setDuration(duration)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
            animation.start()
            self._banner_animation = animation
            self._keep_alive(animation)

    def _dismiss_banner(self) -> None:
        """横幅可关闭，但关闭后状态栏保留降级标记（不静默隐藏）。"""
        self._banner_dismissed = True
        self.window.set_banner(None)
        if self.degrade_codes:
            self.window.set_status_marker("语义降级中")

    def _keep_alive(self, animation: QPropertyAnimation) -> None:
        self._animations: list[QPropertyAnimation] = getattr(self, "_animations", [])
        self._animations.append(animation)

    # ------------------------------------------------------------------ toast（T15）

    def toast(self, message: str) -> None:
        """操作反馈 toast：动效落点二（进出场时长取令牌，reduced motion 归零）。"""
        self.last_toast = message
        self.toast_shown.emit(message)
        tokens = theme.tokens()
        enter_ms = theme.motion_duration("duration_2")
        exit_ms = theme.motion_duration("duration_2")
        self.toast_durations = {"enter": enter_ms, "exit": exit_ms}

        popup = QLabel(message, self.window, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        popup.setStyleSheet(
            f"QLabel {{ background: {tokens['color_text_primary']}; "
            f"color: {tokens['color_surface']}; "
            f"border-radius: {tokens['radius_md']}; "
            f"padding: {tokens['space_2']} {tokens['space_3']}; "
            f"font-size: {tokens['font_size_xs']}; }}"
        )
        popup.adjustSize()
        anchor = self.window.status_label
        popup.move(anchor.mapToGlobal(anchor.rect().topLeft()) + QPoint(0, -popup.height() - 8))
        popup.show()

        def hide_popup() -> None:
            if enter_ms > 0 and exit_ms > 0:
                animation = QPropertyAnimation(popup, b"windowOpacity", popup)
                animation.setDuration(exit_ms)
                animation.setStartValue(1.0)
                animation.setEndValue(0.0)
                animation.finished.connect(popup.deleteLater)
                animation.start()
                self._keep_alive(animation)
            else:
                popup.deleteLater()

        QTimer.singleShot(TOAST_HOLD_MS, hide_popup)

    # ------------------------------------------------------------------ 分页控件（T13）

    def _build_pagination_bar(self) -> None:
        tokens = theme.tokens()
        bar = QWidget()
        bar.setObjectName("PaginationBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, int(tokens["space_1"].rstrip("px")), 0, 0)
        layout.setSpacing(int(tokens["space_2"].rstrip("px")))
        layout.addStretch(1)
        self.page_prev_button = QPushButton("上一页")
        self.page_prev_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.page_prev_button.clicked.connect(lambda: self.window.verdict_model.set_page(self.window.verdict_model.page - 1))
        layout.addWidget(self.page_prev_button)
        self.page_label = QLabel("第 1/1 页")
        self.page_label.setStyleSheet(f"font-size: {tokens['font_size_xs']};")
        layout.addWidget(self.page_label)
        self.page_next_button = QPushButton("下一页")
        self.page_next_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.page_next_button.clicked.connect(lambda: self.window.verdict_model.set_page(self.window.verdict_model.page + 1))
        layout.addWidget(self.page_next_button)
        bar.setVisible(False)
        self.pagination_bar = bar
        self.window.diff_pane.layout().addWidget(bar)
        self.window.verdict_model.modelReset.connect(self._sync_pagination)
        self.window.verdict_model.dataChanged.connect(lambda *_: self._sync_pagination())

    def _sync_pagination(self) -> None:
        model = self.window.verdict_model
        self.pagination_bar.setVisible(model.needs_pagination())
        self.page_label.setText(
            f"第 {model.page + 1}/{model.page_count()} 页 · 共 {len(model.rows())} 条"
        )
        self.page_prev_button.setEnabled(model.page > 0)
        self.page_next_button.setEnabled(model.page < model.page_count() - 1)

    # ------------------------------------------------------------------ 三关键数值（托盘同源）

    def refresh_status(self) -> None:
        counts = wiring.count_key_numbers(self.store)
        self.window.update_status_counts(
            counts["pending"], counts["confirming"], counts["submitted_week"]
        )
        self.counts_changed.emit(counts)

    # ------------------------------------------------------------------ 字典刷新（托盘菜单同源）

    def refresh_dictionary(self) -> None:
        try:
            result = refresh_dictionary(self.config)
        except DictionaryRefreshError as exc:
            self.toast(f"字典刷新失败：{exc.message}")
            return
        version = result.version or "未知"
        self.window.dict_version_label.setText(f"字典版本：{version}")
        if result.ok:
            self.toast(f"字典已刷新：版本 {version}（revision {result.revision}）")
        else:
            self.toast(f"字典本次未刷新：{result.message}")

    # ------------------------------------------------------------------ 响应式两档（T15）

    def apply_tier(self, width: int) -> None:
        """1280 档三视图全开；768 档折叠左栏（可切回），差异表主角不动。"""
        narrow = width < NARROW_TIER_WIDTH
        self.window.case_toggle_button.setVisible(narrow)
        if narrow and not self._case_collapsed:
            self._set_case_collapsed(True)
        elif not narrow and self._case_collapsed:
            self._set_case_collapsed(False)

    def toggle_case_pane(self) -> None:
        self._set_case_collapsed(not self._case_collapsed)

    def _set_case_collapsed(self, collapsed: bool) -> None:
        self._case_collapsed = collapsed
        self.window.case_pane.setVisible(not collapsed)
        if collapsed:
            self.window.splitter.setSizes([0, 360, 720])
        else:
            self.window.splitter.setSizes([240, 360, 600])

    # ------------------------------------------------------------------ primary 唯一性（一屏一个主角）

    def _update_primary(self) -> None:
        """提交可用时 submit 挂 primary，否则 start 挂 primary；同屏只有一个。"""
        submit_primary = self.window.submit_button.isEnabled()
        for button, primary in (
            (self.window.submit_button, submit_primary),
            (self.window.start_button, not submit_primary),
        ):
            button.setProperty("variant", "primary" if primary else "")
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()


__all__ = ["InboxWatcher", "NARROW_TIER_WIDTH", "TOAST_HOLD_MS", "WorkspaceController"]
