"""T15 回归：UI 状态与打磨。

- 三类错态独立文案：模型不可达 / EMR 取不到段落 / 字典缺条目，
  提示文本一律读 core/degrade.DEGRADE_MATRIX[code].ui_hint，不许各写各的；
- 降级横幅常驻位：模型不可达时「语义判定已降级为待人工判读」，
  可关闭但关闭后状态栏保留标记；
- toast 反馈 + 破坏性操作二次确认（QMessageBox 模态）；
- 响应式两档（1280/768）：窄档折叠左栏可切回，三视图不塌；
- 动效三处落点接 theme.motion_duration 令牌档位 + reduced_motion_enabled
  开关（duration 归零等价降级）。

离屏平台，范式同 tests/test_ui_skeleton.py。
"""

from __future__ import annotations

import os
import re

# 离屏平台必须在 QApplication 创建前设定（CI 无图形环境）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shutil

import pytest

from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton

from settle_evidence.core.degrade import DEGRADE_MATRIX
from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore
from settle_evidence.ui import theme, wiring
from settle_evidence.ui.main_window import STATE_ERROR, STATE_LOADING, MainWindow
from settle_evidence.ui.source_view import SourceQuoteDialog
from settle_evidence.ui.workspace import NARROW_TIER_WIDTH, WorkspaceController

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
KEY = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"

EMOJI_PATTERN = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF]"
)
HEX_PATTERN = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")


@pytest.fixture(scope="module")
def app() -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    theme.apply_theme(application)
    return application


@pytest.fixture()
def env(app, tmp_path):
    store = CaseStore(str(tmp_path / "state.db"))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    window = MainWindow()
    window.show()
    ws = WorkspaceController(window, store, StateMachine(store), inbox_dir=str(inbox))
    yield ws, window, store, tmp_path
    window.close()
    window.deleteLater()
    store.close()


def _prepare_pending_case(env, tmp_path) -> str:
    """造一例「待取证」病例（case_001 形态副本），供开始取证路径使用。"""
    ws, window, store, _ = env
    case_copy = tmp_path / "case_pending"
    shutil.copytree(CASE_DIR, case_copy)
    from settle_evidence.adapters.file_drop import load_case_bundle

    bundle, _w = load_case_bundle(str(case_copy))
    store.create_case(bundle.encounter_no, str(case_copy), CaseState.PENDING_EVIDENCE.value)
    ws.refresh_cases()
    ws.select_case(bundle.encounter_no)
    return bundle.encounter_no


# ---------------------------------------------------------------- 三类错态文案


def test_loading_state_shows_step_counter(env, monkeypatch):
    """加载态：取证链进度 + 步骤计数文案「第 N/M 步」（进度回调驱动面板）。"""
    ws, window, store, tmp_path = env
    _prepare_pending_case(env, tmp_path)
    captured: list[tuple[str, str]] = []

    def fake_run(*args, **kwargs):
        # 运行中：链窗格已切加载态
        assert window.chain_pane.current_state() == STATE_LOADING
        progress = kwargs.get("progress")
        assert progress is not None
        progress(1, 12, "check_rule")
        captured.append(
            (window.chain_pane.loading_panel.desc_label.text(), "step1")
        )
        progress(5, 15, "search_records")
        captured.append(
            (window.chain_pane.loading_panel.desc_label.text(), "step5")
        )
        raise wiring.EvidenceRunError("MODEL_UNREACHABLE", "中断模拟")

    monkeypatch.setattr(wiring, "run_case_evidence", fake_run)
    window.start_button.click()

    texts = [text for text, _ in captured]
    assert any("第 1/12 步" in text and "check_rule" in text for text in texts)
    assert any("第 5/15 步" in text and "search_records" in text for text in texts)
    panel = window.chain_pane.loading_panel
    assert panel.progress.maximum() == 15  # 进度条随估计总步数确定化


@pytest.mark.parametrize(
    "code", ["MODEL_UNREACHABLE", "EMR_NO_RECORDS", "DICT_CODE_MISSING"]
)
def test_error_states_use_degrade_matrix(env, monkeypatch, code):
    """错态提示文本直接读 DEGRADE_MATRIX[code].ui_hint（三类独立，不许各写各的）。"""
    ws, window, store, tmp_path = env
    _prepare_pending_case(env, tmp_path)

    def fake_run(*args, **kwargs):
        raise wiring.EvidenceRunError(code, f"{code} 模拟失败")

    monkeypatch.setattr(wiring, "run_case_evidence", fake_run)
    window.start_button.click()

    assert window.chain_pane.current_state() == STATE_ERROR
    labels = [lbl.text() for lbl in window.chain_pane.error_panel.findChildren(QLabel)]
    hint = DEGRADE_MATRIX[code].ui_hint
    assert any(hint in text for text in labels), "错态文案必须来自 DEGRADE_MATRIX.ui_hint"
    assert any(code in text for text in labels), "错态必须显示降级码"


def test_three_error_hints_are_distinct():
    """三类错态文案互不相同（独立文案与处置建议）。"""
    hints = {DEGRADE_MATRIX[code].ui_hint for code in
             ("MODEL_UNREACHABLE", "EMR_NO_RECORDS", "DICT_CODE_MISSING")}
    assert len(hints) == 3


def test_describe_error_unknown_code_falls_back_to_message():
    code, hint = wiring.describe_error("CASE_DIR_MISSING", "投递目录不存在")
    assert code == "CASE_DIR_MISSING"
    assert hint == "投递目录不存在"


# ---------------------------------------------------------------- 降级横幅


def test_degrade_banner_text_and_source(env, monkeypatch):
    """模型不可达 → 顶部横幅「语义判定已降级为待人工判读」，文案来源 DEGRADE_MATRIX。"""
    ws, window, store, tmp_path = env
    _prepare_pending_case(env, tmp_path)

    def fake_run(*args, **kwargs):
        raise wiring.EvidenceRunError("MODEL_UNREACHABLE", "模型网关不可达")

    monkeypatch.setattr(wiring, "run_case_evidence", fake_run)
    window.start_button.click()

    assert window.banner_area.isVisible()
    labels = [lbl.text() for lbl in window.banner_area.findChildren(QLabel)]
    assert any("语义判定已降级为待人工判读" in text for text in labels)
    assert any(DEGRADE_MATRIX["MODEL_UNREACHABLE"].ui_hint in text for text in labels)


def test_banner_dismissable_but_marker_kept(env):
    """横幅可关闭；关闭后状态栏保留降级标记（不静默隐藏）。"""
    ws, window, store, _ = env
    ws.note_degrade("MODEL_UNREACHABLE")
    assert window.banner_area.isVisible()
    ws._dismiss_banner()
    assert not window.banner_area.isVisible()
    assert "语义降级中" in window.status_label.text()


# ---------------------------------------------------------------- toast 与动效令牌


def test_toast_feedback_and_reduced_motion(env, monkeypatch):
    """toast 给操作反馈；动效时长接令牌档，reduced motion 归零=等价降级。"""
    ws, window, store, _ = env
    ws.toast("操作完成")
    assert ws.last_toast == "操作完成"
    assert ws.toast_durations["enter"] == theme.motion_duration("duration_2", reduced_motion=False)
    assert ws.toast_durations["enter"] == 180

    monkeypatch.setenv("UI_REDUCED_MOTION", "1")
    assert theme.reduced_motion_enabled() is True
    ws.toast("操作完成")
    assert ws.toast_durations == {"enter": 0, "exit": 0}


def test_motion_three_landing_points(env, monkeypatch):
    """动效三处落点：横幅（duration_1）/ toast（duration_2）/ 出处对话框（duration_3）。"""
    ws, window, store, _ = env
    monkeypatch.delenv("UI_REDUCED_MOTION", raising=False)

    ws.note_degrade("MODEL_UNREACHABLE")
    assert ws._banner_animation is not None
    assert ws._banner_animation.duration() == theme.motion_duration("duration_1")

    ws.toast("x")
    assert ws.toast_durations["enter"] == theme.motion_duration("duration_2")

    dialog = SourceQuoteDialog("正文", [], parent=window)
    assert dialog.fade_duration_ms == theme.motion_duration("duration_3")

    # reduced motion 开关：三处全部归零
    monkeypatch.setenv("UI_REDUCED_MOTION", "1")
    dialog2 = SourceQuoteDialog("正文", [], parent=window)
    assert dialog2.fade_duration_ms == 0
    assert theme.motion_duration("duration_1", reduced_motion=True) == 0


# ---------------------------------------------------------------- 响应式两档


def test_responsive_two_tiers(env):
    """1280 档三视图全开；768 档折叠左栏（可切回）；三视图不塌。"""
    ws, window, store, _ = env
    assert window.splitter.count() == 3

    window.resize(768, 600)
    assert ws._case_collapsed is True
    assert not window.case_pane.isVisibleTo(window)
    assert window.case_toggle_button.isVisibleTo(window)

    window.case_toggle_button.click()
    assert ws._case_collapsed is False
    assert window.case_pane.isVisibleTo(window)

    window.resize(1280, 800)
    assert ws._case_collapsed is False
    assert not window.case_toggle_button.isVisibleTo(window)
    assert window.splitter.count() == 3  # 两档切换都不塌


# ---------------------------------------------------------------- 空态行动入口


def test_empty_state_action_opens_inbox(env):
    """空态「打开 inbox 目录」→ 建目录 + 扫描（无新例时显式 toast，不静默）。"""
    ws, window, store, tmp_path = env
    from settle_evidence.ui.main_window import STATE_EMPTY

    window.set_pane_state("case", STATE_EMPTY)
    button = next(
        b for b in window.case_pane.empty_panel.findChildren(QPushButton)
        if b.text() == "打开 inbox 目录"
    )
    button.click()
    assert os.path.isdir(ws.inbox_dir)
    assert "无新病例" in ws.last_toast or "拒收" in ws.last_toast


# ---------------------------------------------------------------- 自检：无 emoji / 无裸色值


def test_ui_sources_have_no_emoji_or_bare_hex():
    """T15 第 5 点自检：ui/ 源码无 emoji、无裸色值（令牌除外）。"""
    ui_dir = os.path.join(ROOT, "src", "settle_evidence", "ui")
    for name in sorted(os.listdir(ui_dir)):
        if not name.endswith(".py"):
            continue
        text = open(os.path.join(ui_dir, name), encoding="utf-8").read()
        assert not EMOJI_PATTERN.search(text), f"{name} 含 emoji"
        # theme.py 的 TOKENS 登记色值除外；其余文件不得出现裸十六进制色值
        if name != "theme.py":
            assert not HEX_PATTERN.search(text), f"{name} 含裸色值"
