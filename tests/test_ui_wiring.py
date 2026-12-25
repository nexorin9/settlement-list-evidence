"""T13 回归：三视图接上 state 与 runtime。

- 共用取证编排层 wiring.run_case_evidence 跑真实 case_001：登记 → 迁移 →
  链路 → 出处强校验 → 落库 → 待确认；
- 病例列表按五态分组（计数可见）；行点击 → 取证链步骤 + 差异表真数据；
- 增量刷新：结构不变只 dataChanged，不整表 reset；
- >200 行分页控件可用；
- 取证失败回退待取证 + DEGRADE 审计。

离屏平台（offscreen），范式同 tests/test_ui_skeleton.py。
"""

from __future__ import annotations

import os

# 离屏平台必须在 QApplication 创建前设定（CI 无图形环境）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore
from settle_evidence.ui import theme, wiring
from settle_evidence.ui.main_window import (
    STATE_DEFAULT,
    STATE_EMPTY,
    STATE_ERROR,
    MainWindow,
)
from settle_evidence.ui.models import VerdictTableModel
from settle_evidence.ui.workspace import WorkspaceController

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
KEY = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"


@pytest.fixture(scope="module")
def app() -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    theme.apply_theme(application)
    return application


@pytest.fixture()
def store(tmp_path):
    case_store = CaseStore(str(tmp_path / "state.db"))
    yield case_store
    case_store.close()


@pytest.fixture()
def workspace(app, store):
    window = MainWindow()
    window.show()  # 离屏 show：可见性断言才有意义
    ws = WorkspaceController(
        window, store, StateMachine(store), inbox_dir=str(store.db_path) + "_inbox"
    )
    yield ws, window
    window.close()
    window.deleteLater()


# ---------------------------------------------------------------- 编排层（单一出口）


def test_run_case_evidence_full_chain(store):
    """真实 case_001：登记 → 取证中 → 链路 → 出处校验 → 落库 → 待确认。"""
    machine = StateMachine(store)
    progress: list[tuple[int, int, str]] = []
    result = wiring.run_case_evidence(
        store, machine, "", CASE_DIR, progress=lambda n, m, t: progress.append((n, m, t))
    )
    case = store.get_case(KEY)
    assert case is not None
    assert case.state == CaseState.PENDING_CONFIRMATION.value
    # 多结论：case_001 至少 3 条差异，且全部过出处强校验后落库
    assert len(result.verdicts) >= 3
    rows = store.list_verdicts(KEY)
    assert len(rows) == len(result.verdicts)
    assert all(row["confirmed"] is False for row in rows)  # 模型产出默认不勾选
    assert all(row["basis_refs"] for row in rows)  # 落库条目都有出处（作废的不落库）
    # 取证步骤落库：工具/入参/回填/时刻齐备
    steps = store.list_evidence_steps(KEY)
    assert len(steps) == len(result.steps) >= 12
    assert all(step["tool"] and step["created_at"] for step in steps)
    # 进度回调：第 N/M 步可渲染
    assert progress and progress[0][0] == 1
    # 审计链：建例/迁移/步骤/结论/工具调用元数据都在
    events = store.query_audit_events(encounter_no=KEY)
    types = {event["event_type"] for event in events}
    assert {"CASE_CREATED", "STATE_TRANSITION", "EVIDENCE_STEP",
            "VERDICT_PRODUCED", "TOOL_CALL_AUDIT"} <= types


def test_run_case_evidence_failure_rolls_back(store, monkeypatch):
    """取证失败 → 回退待取证 + DEGRADE 审计 + 显式报错，不静默。"""
    machine = StateMachine(store)
    store.create_case(KEY, CASE_DIR, CaseState.PENDING_EVIDENCE.value)

    def boom(*args, **kwargs):
        raise RuntimeError("EMR 取不到段落：模拟失败")

    monkeypatch.setattr(wiring, "run_chain", boom)
    with pytest.raises(wiring.EvidenceRunError):
        wiring.run_case_evidence(store, machine, KEY, CASE_DIR)
    case = store.get_case(KEY)
    assert case.state == CaseState.PENDING_EVIDENCE.value  # 回退
    events = store.query_audit_events(encounter_no=KEY)
    assert any(event["event_type"] == "DEGRADE" for event in events)
    # 失败结论不落库
    assert store.list_verdicts(KEY) == []


def test_replay_dedupes_verdicts(store):
    """重跑去重：同内容结论不重复落行，状态保持待确认。"""
    machine = StateMachine(store)
    wiring.run_case_evidence(store, machine, "", CASE_DIR)
    before = len(store.list_verdicts(KEY))
    wiring.run_case_evidence(store, machine, KEY, CASE_DIR)
    assert len(store.list_verdicts(KEY)) == before
    assert store.get_case(KEY).state == CaseState.PENDING_CONFIRMATION.value


# ---------------------------------------------------------------- 三视图渲染


def test_case_list_grouped_by_state(workspace, store):
    """病例列表按五态分组，组头带计数；数据来自 store.list_cases。"""
    ws, window = workspace
    machine = StateMachine(store)
    store.create_case("C-A", "", CaseState.PENDING_EVIDENCE.value)
    store.create_case("C-B", "", CaseState.EVIDENCING.value)
    store.create_case("C-C", "", CaseState.PENDING_CONFIRMATION.value)
    ws.refresh_cases()

    titles = [row["title"] for row in window.case_model.rows()]
    assert "待取证（1）" in titles
    assert "取证中（1）" in titles
    assert "待确认（1）" in titles
    assert "已提交（0）" in titles and "已驳回（0）" in titles
    # 分组标题行粗体（FontRole），病例行普通
    headers = [row for row in window.case_model.rows() if row.get("kind") == "header"]
    assert all(row.get("bold") for row in headers)
    font = window.case_model.data(
        window.case_model.index(0, 0), Qt.ItemDataRole.FontRole
    )
    assert font is not None and font.bold()


def test_select_case_renders_chain_and_diff(workspace, store):
    """行点击 → 中窗取证链步骤（工具/时刻）+ 右窗差异表真数据（含出处计数）。"""
    ws, window = workspace
    wiring.run_case_evidence(store, StateMachine(store), "", CASE_DIR)
    ws.refresh_cases()
    ws.select_case(KEY)

    # 取证链：步骤数与库一致，标题含步序与工具名
    assert window.chain_pane.current_state() == STATE_DEFAULT
    assert window.step_model.rowCount() == len(store.list_evidence_steps(KEY))
    first = window.step_model.rows()[0]
    assert first["title"].startswith("第 1 步 · ")
    assert "check_rule" in first["title"]

    # 差异表：行数与 verdict 内容一致
    assert window.diff_pane.current_state() == STATE_DEFAULT
    rows = store.list_verdicts(KEY)
    assert window.verdict_model.rowCount() == len(rows)
    table_rows = window.verdict_model.rows()
    for row, source in zip(table_rows, rows):
        assert row["field"] == source["field"]
        assert row["list_value"] == source["list_value"]
        assert row["home_value"] == source["home_value"]
        assert row["verdict"] == "差异"
        assert row["rule_id"] == source["rule_id"]
        assert row["basis_ok"] is True  # 有出处 → 可勾选
    # 出处计数列 + tooltip（可点回原文）
    basis_col = next(i for i, (_, key) in enumerate(VerdictTableModel.COLUMNS) if key == "basis")
    tooltip = window.verdict_model.data(
        window.verdict_model.index(0, basis_col), Qt.ItemDataRole.ToolTipRole
    )
    assert tooltip and "start_index" in tooltip


def test_case_without_steps_shows_empty(workspace, store):
    """未取证的例：取证链空态 + 下一步动作文案，差异表空态显示「无差异」。"""
    ws, window = workspace
    store.create_case("C-NEW", "", CaseState.PENDING_EVIDENCE.value)
    ws.refresh_cases()
    ws.select_case("C-NEW")
    assert window.chain_pane.current_state() == STATE_EMPTY
    assert "开始取证" in window.chain_pane.empty_panel.desc_label.text()
    assert window.diff_pane.current_state() == STATE_EMPTY
    assert "无差异" in window.diff_pane.empty_panel.desc_label.text()


# ---------------------------------------------------------------- 增量刷新与分页


def test_incremental_refresh_uses_data_changed(workspace, store):
    """状态变化（组内字段变）→ dataChanged 增量刷新，不整表 reset。"""
    ws, window = workspace
    store.create_case("C-X", "", CaseState.PENDING_CONFIRMATION.value)
    ws.refresh_cases()
    resets: list[int] = []
    changes: list[int] = []
    window.case_model.modelReset.connect(lambda: resets.append(1))
    window.case_model.dataChanged.connect(lambda *_: changes.append(1))

    # 只动 submission_status：分组结构不变，行内容变
    store.set_submission_status("C-X", "状态未知")
    ws.refresh_cases()
    assert resets == []
    assert changes, "数据变化必须走 dataChanged"
    row = next(r for r in window.case_model.rows() if r.get("encounter_no") == "C-X")
    assert "状态未知" in row["subtitle"]

    # 跨组迁移（待确认 → 无合法自环，直接建一例待取证再迁移）制造结构变化
    store.create_case("C-Y", "", CaseState.PENDING_EVIDENCE.value)
    ws.refresh_cases()
    assert len(resets) == 1  # 结构变化才 reset


def test_pagination_bar_over_200_rows(workspace, store):
    """>200 行走分页：页码切换控件可见可用（模型分页 + 视图控件）。"""
    ws, window = workspace
    rows = [
        {
            "key": f"v{i}", "id": i, "field": f"字段{i}", "list_value": "a",
            "home_value": "b", "verdict": "差异", "rule_id": "R4",
            "dict_version": "本院字典-2025Q1", "basis_refs": [{"record_id": "R"}],
            "confirmed": False, "receipt_no": None, "basis_ok": True,
        }
        for i in range(250)
    ]
    window.verdict_model.set_rows(rows)
    assert ws.pagination_bar.isVisible()
    assert "2 页" in ws.page_label.text() or "1/2" in ws.page_label.text()
    assert window.verdict_model.rowCount() == 200
    ws.page_next_button.click()
    assert window.verdict_model.page == 1
    assert window.verdict_model.rowCount() == 50
    ws.page_prev_button.click()
    assert window.verdict_model.page == 0


# ---------------------------------------------------------------- 三关键数值


def test_status_counts_and_tray_source(workspace, store):
    """状态栏三关键数值与托盘同源（count_key_numbers）。"""
    ws, window = workspace
    store.create_case("C-1", "", CaseState.PENDING_EVIDENCE.value)
    store.create_case("C-2", "", CaseState.EVIDENCING.value)
    store.create_case("C-3", "", CaseState.PENDING_CONFIRMATION.value)
    counts = wiring.count_key_numbers(store)
    assert counts == {"pending": 2, "confirming": 1, "submitted_week": 0}
    ws.refresh_status()
    assert "待办 2" in window.status_label.text()
    assert "待确认 1" in window.status_label.text()
