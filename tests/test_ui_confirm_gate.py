"""T14 回归：差异表逐条勾选 + 出处点开原文高亮 + 人工确认门。

三条主断言（任务书）：
1. 未勾选提交被拒：提交按钮 disabled + 直接调提交编排被 NoConfirmedVerdictError 拒；
2. 勾选后提交产出请求体：替身 client（httpx.MockTransport）收到 items 与幂等键，
   回执号写回并在界面可见；
3. 出处缺失条目无法勾选：checkbox 禁用（flags 无 ItemIsEnabled）+ 原因 tooltip，
   点击不写库。

另断言：勾选写回 confirmed=1 + CONFIRM 审计；取消勾选记 UNCONFIRM；
出处对话框高亮 start_index 区间。
"""

from __future__ import annotations

import os

# 离屏平台必须在 QApplication 创建前设定（CI 无图形环境）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import httpx
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from settle_evidence.adapters.amendment import AmendmentClient
from settle_evidence.config import AppConfig
from settle_evidence.state import audit_chain
from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore
from settle_evidence.state.submit import NoConfirmedVerdictError
from settle_evidence.ui import theme, wiring
from settle_evidence.ui.main_window import MainWindow
from settle_evidence.ui.models import VerdictTableModel
from settle_evidence.ui.source_view import SourceQuoteDialog
from settle_evidence.ui.workspace import WorkspaceController

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
KEY = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"
CHECK_COL = VerdictTableModel.CHECK_COLUMN
BASIS_COL = next(i for i, (_, key) in enumerate(VerdictTableModel.COLUMNS) if key == "basis")


@pytest.fixture(scope="module")
def app() -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    theme.apply_theme(application)
    return application


@pytest.fixture()
def env(app, tmp_path):
    """store + 主窗 + 接线 + 已跑完取证（待确认态，结论全部未勾选）。"""
    store = CaseStore(str(tmp_path / "state.db"))
    window = MainWindow()
    window.show()
    ws = WorkspaceController(
        window, store, StateMachine(store), inbox_dir=str(tmp_path / "inbox")
    )
    wiring.run_case_evidence(store, StateMachine(store), "", CASE_DIR)
    ws.refresh_cases()
    ws.select_case(KEY)
    yield ws, window, store
    window.close()
    window.deleteLater()
    store.close()


def _stub_client(posts: list) -> AmendmentClient:
    """替身 client：只进 tests/（httpx.MockTransport 本地协议替身）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        posts.append(request)
        return httpx.Response(
            200,
            json={"status": "accepted", "receipt_no": "REC-TEST-9001", "message": "已受理"},
        )

    config = AppConfig(coding_base_url="http://stub.local", coding_api_token="stub-token")
    return AmendmentClient(
        config=config, transport=httpx.MockTransport(handler), retry_backoff_base=0
    )


def _check_all_rows(ws, window) -> None:
    """逐条点勾选列（走真实视图点击路径 → 确认门写回）。"""
    model = window.verdict_model
    for page_row in range(model.rowCount()):
        ws._on_verdict_clicked(model.index(page_row, CHECK_COL))


# ---------------------------------------------------------------- 断言 1：未勾选提交被拒


def test_unconfirmed_submit_blocked(env):
    ws, window, store = env
    # 按钮禁用 + 可操作提示（还有 N 条未确认）
    assert window.submit_button.isEnabled() is False
    unconfirmed = len(store.list_verdicts(KEY))
    assert "未确认" in window.submit_button.statusTip()
    assert str(unconfirmed) in window.submit_button.statusTip()
    # 直接调提交编排 → 人工确认门显式拒绝
    with pytest.raises(NoConfirmedVerdictError):
        wiring.submit_with_receipt_reuse(
            store, ws.machine, KEY, client=_stub_client([])
        )
    # 拒绝时不产生任何 POST
    posts: list = []
    with pytest.raises(NoConfirmedVerdictError):
        wiring.submit_with_receipt_reuse(store, ws.machine, KEY, client=_stub_client(posts))
    assert posts == []


# ---------------------------------------------------------------- 断言 2：勾选后提交产出请求体


def test_confirm_then_submit_produces_request(env):
    ws, window, store = env
    posts: list = []
    client = _stub_client(posts)
    ws.client_factory = lambda: client

    # 勾选前：差异表默认全不勾
    model = window.verdict_model
    for page_row in range(model.rowCount()):
        assert model.data(model.index(page_row, CHECK_COL), Qt.ItemDataRole.CheckStateRole) == (
            Qt.CheckState.Unchecked
        )

    _check_all_rows(ws, window)
    # 勾选写回状态：confirmed=1 + confirmed_by/confirmed_at + CONFIRM 审计
    rows = store.list_verdicts(KEY)
    assert all(row["confirmed"] for row in rows)
    assert all(row["confirmed_by"] == wiring.DEFAULT_ACTOR for row in rows)
    assert all(row["confirmed_at"] for row in rows)
    confirm_events = store.query_audit_events(
        encounter_no=KEY, event_type=audit_chain.AuditEventType.CONFIRM.value
    )
    assert len(confirm_events) == len(rows)

    # 全部确认 → 提交按钮可点（primary 唯一性：submit 接管主操作）
    assert window.submit_button.isEnabled() is True
    assert window.submit_button.property("variant") == "primary"

    window.submit_button.click()

    # 替身 client 收到请求体：items 与幂等键
    assert len(posts) == 1
    request = posts[0]
    assert request.headers.get("Idempotency-Key")
    assert request.headers.get("Authorization") == "Bearer stub-token"
    import json

    body = json.loads(request.content)
    assert body["encounter_no"] == KEY
    assert len(body["items"]) == len(rows)
    assert all(item["basis_refs"] for item in body["items"])  # 出处随请求体带出

    # 回执号写回台账并在界面可见
    for row in store.list_verdicts(KEY):
        assert row["receipt_no"] == "REC-TEST-9001"
        assert row["submission_status"] == "已提交"
    assert window.receipt_label.isVisible()
    assert "REC-TEST-9001" in window.receipt_label.text()
    assert "REC-TEST-9001" in ws.last_toast
    assert store.get_case(KEY).state == CaseState.SUBMITTED.value


def test_uncheck_records_audit(env):
    """取消勾选：confirmed 归零 + UNCONFIRM 审计（只增不改）。"""
    ws, window, store = env
    model = window.verdict_model
    ws._on_verdict_clicked(model.index(0, CHECK_COL))
    assert store.list_verdicts(KEY)[0]["confirmed"] is True
    ws._on_verdict_clicked(model.index(0, CHECK_COL))  # 再点一次取消
    assert store.list_verdicts(KEY)[0]["confirmed"] is False
    events = store.query_audit_events(encounter_no=KEY, event_type="UNCONFIRM")
    assert events and events[-1]["payload"]["verdict_id"] == store.list_verdicts(KEY)[0]["id"]


# ---------------------------------------------------------------- 断言 3：出处缺失无法勾选


def test_missing_basis_row_cannot_be_checked(env, tmp_path):
    """出处为空（basis_guard 作废口径）：checkbox 禁用 + 原因 tooltip + 点击不写库。"""
    ws, window, store = env
    # 落一条无出处的结论（条款型/出处缺失）
    store.add_verdict(KEY, "R99", "测试字段", "清单值", "首页值", "差异", [], "未刷新")
    ws.select_case(KEY)
    model = window.verdict_model
    target = next(
        i for i, row in enumerate(model.rows()) if row["field"] == "测试字段"
    )
    index = model.index(target, CHECK_COL)

    # 禁用：勾选格不带 ItemIsEnabled（委托按禁用态渲染），仍带可勾选标记
    flags = model.flags(index)
    assert flags & Qt.ItemFlag.ItemIsUserCheckable
    assert not flags & Qt.ItemFlag.ItemIsEnabled
    # 原因说明（tooltip）
    tooltip = model.data(index, Qt.ItemDataRole.ToolTipRole)
    assert tooltip and "不可勾选" in tooltip and "出处" in tooltip
    # 模型侧拒绝写入
    assert model.set_confirmed(target, True) is False
    # 视图点击路径同样被确认门拦下：库内 confirmed 保持 0
    ws._on_verdict_clicked(index)
    row = next(r for r in store.list_verdicts(KEY) if r["field"] == "测试字段")
    assert row["confirmed"] is False
    assert "出处缺失" in ws.last_toast


# ---------------------------------------------------------------- 出处点开原文高亮


def test_source_dialog_highlights_ref_interval(env):
    """点出处 → 原文段落视图高亮 start_index 区间（富文本 span + 选区定位）。"""
    ws, window, store = env
    rows = store.list_verdicts(KEY)
    ref = rows[0]["basis_refs"][0]

    records_text = open(
        os.path.join(CASE_DIR, "住院诊疗过程.txt"), encoding="utf-8"
    ).read()
    dialog = SourceQuoteDialog(records_text, [ref], parent=window)

    # 高亮区间以 span 包裹、色值取令牌（对渲染源断言；QTextEdit 再序列化会归一化样式）
    assert "<span" in dialog.rendered_html
    assert theme.TOKENS["color_warning_subtle"] in dialog.rendered_html
    # 原文内容保真：文档纯文本层与原文逐字符一致（start_index 定位的基础）
    assert dialog.text_view.toPlainText() == records_text
    # 摘要行报出处三元组
    assert str(ref["para_no"]) in dialog.summary_label.text()
    assert str(ref["start_index"]) in dialog.summary_label.text()
    # 选区落在 ref 区间
    cursor = dialog.text_view.textCursor()
    assert cursor.selectionStart() == ref["start_index"]
    assert cursor.selectionEnd() == ref["start_index"] + ref["char_len"]


def test_basis_click_opens_dialog(env, monkeypatch):
    """点差异表出处列 → 打开原文对话框（exec 替身拦截，断言构造参数）。"""
    ws, window, store = env
    opened: list[SourceQuoteDialog] = []
    real_init = SourceQuoteDialog.__init__

    def fake_exec(self):
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(SourceQuoteDialog, "exec", fake_exec)
    original_init = real_init

    def spying_init(self, records_text, refs, title="病历原文 · 出处高亮", parent=None):
        original_init(self, records_text, refs, title=title, parent=parent)
        opened.append(self)

    monkeypatch.setattr(SourceQuoteDialog, "__init__", spying_init)
    ws._open_source(0)
    assert len(opened) == 1
    assert opened[0].summary_label.text()  # 有出处摘要


# ---------------------------------------------------------------- 破坏性操作二次确认


def test_clear_confirmations_secondary_confirmation(env, monkeypatch):
    """清空确认是破坏性操作：QMessageBox 二次确认，No 不动库，Yes 才清。"""
    ws, window, store = env
    model = window.verdict_model
    ws._on_verdict_clicked(model.index(0, CHECK_COL))
    assert store.list_verdicts(KEY)[0]["confirmed"] is True

    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: next(answers))
    )

    ws.clear_confirmations_current()  # No → 不清
    assert store.list_verdicts(KEY)[0]["confirmed"] is True
    ws.clear_confirmations_current()  # Yes → 清
    assert store.list_verdicts(KEY)[0]["confirmed"] is False
    # 清空走 UNCONFIRM 审计
    events = store.query_audit_events(encounter_no=KEY, event_type="UNCONFIRM")
    assert events
