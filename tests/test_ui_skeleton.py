"""视觉骨架回归（T4）：三视图 + 七态齐备，不接业务逻辑。

七态逐一有可运行的界面实例：
默认 / 悬停 / 按下 / 焦点可见 / 禁用 / 加载 / 空与错。
悬停、按下、焦点、禁用四态由 theme.qss 伪类与控件焦点策略承担（本文件断言其存在），
加载、空、错三态由 StatePanel 实例承担（本文件断言其内容与行动入口）。
"""

from __future__ import annotations

import os

# 离屏平台必须在 QApplication 创建前设定（CI 无图形环境）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from settle_evidence.ui import theme
from settle_evidence.ui.main_window import (
    STATE_DEFAULT,
    STATE_EMPTY,
    STATE_ERROR,
    STATE_LOADING,
    EmptyStatePanel,
    ErrorStatePanel,
    LoadingStatePanel,
    MainWindow,
    ViewPane,
    create_main_window,
)
from settle_evidence.ui.models import (
    PAGE_SIZE_THRESHOLD,
    SimpleListModel,
    VerdictTableModel,
    make_list_view,
    make_table_view,
)
from settle_evidence.ui.tray import TrayController


@pytest.fixture(scope="module")
def app() -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    theme.apply_theme(application)
    return application


@pytest.fixture()
def window(app) -> MainWindow:
    win = MainWindow()
    yield win
    win.close()
    win.deleteLater()


# ---------------------------------------------------------------- 三视图布局


def test_three_pane_layout(window):
    """左病例列表 / 中取证链 / 右差异表；差异表占最大视觉权重（一屏一个主角）。"""
    assert window.case_pane.current_state() == STATE_DEFAULT
    assert window.chain_pane.content is window.step_view
    assert window.diff_pane.content is window.verdict_view
    assert window.splitter.count() == 3
    assert window.splitter.widget(2) is window.diff_pane  # 差异表在最大权重位
    # 顶部唯一 primary 主操作
    assert window.start_button.property("variant") == "primary"


def test_pane_state_switching_and_unknown_state(window):
    window.set_pane_state("diff", STATE_LOADING)
    assert window.diff_pane.current_state() == STATE_LOADING
    assert window.diff_pane.loading_panel is window.diff_pane.stack.currentWidget()
    window.set_pane_state("diff", STATE_EMPTY)
    assert window.diff_pane.current_state() == STATE_EMPTY
    window.set_pane_state("diff", STATE_ERROR)
    assert window.diff_pane.current_state() == STATE_ERROR
    window.set_pane_state("diff", STATE_DEFAULT)
    with pytest.raises(ValueError):
        window.set_pane_state("diff", "不存在状态")


# ---------------------------------------------------------------- 七态


def test_state_default_and_focus_visible(window):
    """默认态有内容；焦点可见态不得省略：三视图均可键盘聚焦。"""
    assert window.case_view.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert window.step_view.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert window.verdict_view.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert window.start_button.focusPolicy() == Qt.FocusPolicy.StrongFocus


def test_state_hover_pressed_in_qss(app):
    """悬停/按下两态在主题 QSS 里有伪类实例（按钮与表格行）。"""
    qss = app.styleSheet()
    assert "QPushButton:hover" in qss
    assert "QPushButton:pressed" in qss
    assert "QTableView::item:hover" in qss
    assert "QPushButton:focus" in qss  # 焦点可见环
    assert "QPushButton:disabled" in qss


def test_state_disabled(window):
    """禁用态可运行可见：骨架期无病例，主操作按钮禁用。"""
    assert window.start_button.isEnabled() is False
    assert window.start_button.text() == "开始取证"


def test_state_loading(app):
    """加载态：进度提示 + 不确定进度条。"""
    panel = LoadingStatePanel(text="正在取证第 3 步…")
    assert panel.progress.maximum() == 0  # 不确定进度
    # 标题与说明可见
    labels = [lbl.text() for lbl in panel.findChildren(QLabel)]
    assert any("取证中" in text for text in labels)
    assert any("正在取证第 3 步" in text for text in labels)


def test_state_empty_gives_next_action(app):
    """空态给下一步动作：图标 + 说明 + 行动入口（inbox 投递）。"""
    panel = EmptyStatePanel()
    buttons = panel.findChildren(QPushButton)
    assert buttons, "空态必须有行动入口"
    assert buttons[0].text() == "打开 inbox 目录"
    labels = [lbl.text() for lbl in panel.findChildren(QLabel)]
    assert any("inbox" in text for text in labels)


def test_state_error_gives_code_and_retry(app):
    """错态给错误码与降级说明 + 重试入口。"""
    panel = ErrorStatePanel(error_code="EMR_UNREACHABLE", message="EMR 取不到段落，本例标无法取证。")
    labels = [lbl.text() for lbl in panel.findChildren(QLabel)]
    assert any("EMR_UNREACHABLE" in text for text in labels), "错态必须显示错误码"
    assert any("无法取证" in text for text in labels)
    buttons = panel.findChildren(QPushButton)
    assert buttons and buttons[0].text() == "重试"


def test_state_panels_emit_action_signal(app):
    """状态件行动按钮发 action_clicked 信号（接线任务消费，骨架不做业务）。"""
    panel = EmptyStatePanel()
    received: list[str] = []
    panel.action_clicked.connect(received.append)
    button = panel.findChildren(QPushButton)[0]
    button.click()
    assert received == ["打开 inbox 目录"]


# ---------------------------------------------------------------- 表格模型


def test_verdict_model_pagination_over_200_rows(app):
    """超过 200 行分页：250 行 → 2 页（200 + 50）。"""
    rows = [
        {
            "field": f"字段{i}", "list_value": f"清单{i}", "home_value": f"首页{i}",
            "verdict": "差异", "rule_id": "R4", "dict_version": "本院字典-2025Q1",
            "basis_refs": [{"record_id": "R1", "para_no": 1, "start_index": 0, "char_len": 2, "quote": "ab"}],
        }
        for i in range(250)
    ]
    model = VerdictTableModel(rows)
    assert model.needs_pagination() is True
    assert model.page_count() == 2
    assert model.rowCount() == PAGE_SIZE_THRESHOLD
    model.set_page(1)
    assert model.rowCount() == 50
    assert model.headerData(0, Qt.Orientation.Vertical) == "201"  # 全局行号连续


def test_verdict_model_numeric_alignment_and_tabular_nums(app):
    """数值列右对齐 + tabular-nums 字体角色。"""
    model = VerdictTableModel([
        {"field": "出院诊断.主要诊断", "basis_refs": [{}, {}]},
        {"field": "医疗收费信息.金额勾稽", "basis_refs": []},
    ])
    amount_col = next(i for i, (_, key) in enumerate(model.COLUMNS) if key == "basis")
    index = model.index(0, amount_col)
    align = model.data(index, Qt.ItemDataRole.TextAlignmentRole)
    assert align is not None and int(align) & int(Qt.AlignmentFlag.AlignRight)
    font = model.data(index, Qt.ItemDataRole.FontRole)
    assert font is not None  # tabular-nums 已置（theme.apply_tabular_nums）
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == "2"  # 出处计数
    zero_col = model.index(1, amount_col)
    assert model.data(zero_col, Qt.ItemDataRole.DisplayRole) == "0"


def test_verdict_model_check_default_unchecked(app):
    """模型产出的结论默认不勾选（人工确认门默认全不勾）。"""
    model = VerdictTableModel([{"field": "x", "confirmed": False}])
    index = model.index(0, VerdictTableModel.CHECK_COLUMN)
    assert model.data(index, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
    assert model.flags(index) & Qt.ItemFlag.ItemIsUserCheckable
    checked_model = VerdictTableModel([{"field": "x", "confirmed": True}])
    assert checked_model.data(checked_model.index(0, 0), Qt.CheckStateRole) == Qt.CheckState.Checked


def test_verdict_model_basis_tooltip(app):
    """出处列 tooltip 可点回原文段落（record_id/para_no/start_index）。"""
    model = VerdictTableModel([{
        "field": "x",
        "basis_refs": [{"record_id": "REC-1", "para_no": 4, "start_index": 444, "char_len": 167}],
    }])
    basis_col = next(i for i, (_, key) in enumerate(model.COLUMNS) if key == "basis")
    tooltip = model.data(model.index(0, basis_col), Qt.ItemDataRole.ToolTipRole)
    assert "REC-1" in tooltip and "444" in tooltip


def test_simple_list_model(app):
    model = SimpleListModel([{"title": "GOLD-CASE-0201-01", "subtitle": "待确认"}])
    assert model.rowCount() == 1
    assert model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole) == "GOLD-CASE-0201-01"
    model.set_rows([])
    assert model.rowCount() == 0  # 空数据发空行，不抛异常


def test_view_factories(app):
    view = make_table_view(VerdictTableModel([{"field": "x"}]))
    assert view.alternatingRowColors() is True
    assert view.selectionBehavior() == view.SelectionBehavior.SelectRows
    list_view = make_list_view(SimpleListModel())
    assert list_view.focusPolicy() == Qt.FocusPolicy.StrongFocus


# ---------------------------------------------------------------- 托盘骨架


def test_tray_counts_and_tooltip(app):
    tray = TrayController()
    assert tray.icon().isNull() is False  # SVG 资源图标，非 emoji 非方块
    tray.update_counts(pending=3, confirming=2, submitted_week=5)
    tooltip = tray.toolTip()
    assert "待办 3" in tooltip and "待确认 2" in tooltip and "本周已提交 5" in tooltip
    assert tray.counts() == {"pending": 3, "confirming": 2, "submitted_week": 5}


def test_tray_inbox_watcher_wiring_point(app):
    """inbox 监听接线点：回调注册 + 投递信号。"""
    tray = TrayController()
    received: list[list[str]] = []
    tray.set_inbox_watcher(received.append)
    signals: list[list] = []
    tray.inbox_dropped.connect(signals.append)
    tray.notify_inbox_dropped(["inbox/GOLD-0001/"])
    assert received == [["inbox/GOLD-0001/"]]
    assert signals == [["inbox/GOLD-0001/"]]


def test_tray_menu_signals(app):
    tray = TrayController()
    fired: list[str] = []
    tray.open_main_window_requested.connect(lambda: fired.append("open"))
    tray.scan_inbox_requested.connect(lambda: fired.append("scan"))
    tray.refresh_dict_requested.connect(lambda: fired.append("refresh"))
    tray.quit_requested.connect(lambda: fired.append("quit"))
    # 菜单动作存在且可发信号（骨架期不接业务）
    actions = [action.text() for action in tray.menu.actions() if action.text()]
    assert "打开主窗口" in actions and "立即扫描 inbox" in actions
    assert "刷新字典" in actions and "退出" in actions
    tray.open_main_window_requested.emit()
    tray.quit_requested.emit()
    assert fired == ["open", "quit"]


# ---------------------------------------------------------------- 工厂与状态栏


def test_create_main_window_applies_theme(app):
    win = create_main_window()
    assert isinstance(win, MainWindow)
    assert app.styleSheet()  # 主题已注入
    win.close()
    win.deleteLater()


def test_status_counts(window):
    window.update_status_counts(pending=1, confirming=2, submitted_week=3)
    assert "待办 1" in window.status_label.text()
    assert "待确认 2" in window.status_label.text()
    assert "本周已提交 3" in window.status_label.text()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
