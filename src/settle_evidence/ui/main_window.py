"""三视图主屏骨架：病例列表 / 取证链 / 差异表 + 七态齐备。

本文件只搭容器与状态件，**不接业务逻辑**（数据接线在 T13/T14，打磨在 T15，
托盘常驻在 T16）。硬约束（uis/UI_BASELINE.md）：

- 令牌先行：颜色/字号/间距/圆角一律 ``theme.TOKENS``，代码里无裸色值裸字号；
- 一屏一个主角：主任务（差异表）占最大视觉权重，工具栏只保留一个 primary 按钮；
- 七态齐备：默认 / 悬停 / 按下 / 焦点可见 / 禁用 / 加载 / 空与错——
  悬停/按下/焦点/禁用由 theme.qss 的伪类承担，加载/空/错由本文件的 StatePanel
  实例承担，每个态都有可运行的界面实例（tests/test_ui_skeleton.py 逐一断言）。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .models import SimpleListModel, VerdictTableModel, make_list_view, make_table_view

# 三视图的窗格状态名（QStackedWidget 的页索引语义）。
STATE_DEFAULT = "default"
STATE_LOADING = "loading"
STATE_EMPTY = "empty"
STATE_ERROR = "error"


class StatePanel(QWidget):
    """状态件基类：图标 + 标题 + 说明 +（可选）行动按钮。

    行动按钮的信号 ``action_clicked`` 由接线任务（T13/T15/T16）连到真实行为；
    骨架里按钮只发信号、不做业务。
    """

    action_clicked = Signal(str)

    def __init__(
        self,
        icon_name: str,
        title: str,
        description: str,
        action_text: str = "",
        error_code: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        tokens = theme.tokens()
        self.setObjectName("StatePanel")
        self.setStyleSheet(
            f"#StatePanel {{ background: {tokens['color_surface_subtle']}; "
            f"border: {tokens['size_hairline']} solid {tokens['color_border']}; "
            f"border-radius: {tokens['radius_lg']}; }}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            int(tokens["space_8"].rstrip("px")),
            int(tokens["space_8"].rstrip("px")),
            int(tokens["space_8"].rstrip("px")),
            int(tokens["space_8"].rstrip("px")),
        )
        layout.setSpacing(int(tokens["space_2"].rstrip("px")))
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        if icon_name:
            icon_label = QLabel()
            icon_label.setPixmap(theme.icon_pixmap(icon_name, "color_text_secondary", 24))
            icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(icon_label)

        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label = title_label
        title_label.setStyleSheet(
            f"color: {tokens['color_text_primary']}; "
            f"font-size: {tokens['font_size_lg']}; "
            f"font-weight: {tokens['font_weight_semibold']};"
        )
        layout.addWidget(title_label)

        desc_label = QLabel(description)
        desc_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc_label.setWordWrap(True)
        self.desc_label = desc_label
        desc_label.setStyleSheet(
            f"color: {tokens['color_text_secondary']}; "
            f"font-size: {tokens['font_size_sm']};"
        )
        layout.addWidget(desc_label)

        if error_code:
            code_label = QLabel(f"错误码：{error_code}")
            code_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.code_label = code_label
            code_label.setStyleSheet(
                f"color: {tokens['color_danger']}; "
                f"font-family: {tokens['font_family_mono']}; "
                f"font-size: {tokens['font_size_xs']};"
            )
            layout.addWidget(code_label)

        if action_text:
            action = QPushButton(action_text)
            action.setProperty("variant", "primary")
            action.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            action.clicked.connect(lambda _=False, text=action_text: self.action_clicked.emit(text))
            layout.addWidget(action, alignment=Qt.AlignmentFlag.AlignCenter)


class LoadingStatePanel(StatePanel):
    """加载态：进度提示（取证链进度文案 + 不确定进度条）。"""

    def __init__(self, text: str = "正在取证…", parent: QWidget | None = None) -> None:
        super().__init__("evidence-chain", "取证中", text, parent=parent)
        from PySide6.QtWidgets import QProgressBar

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # 不确定进度：步数未知时不假装精确
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(int(theme.tokens()["size_control_height_sm"].rstrip("px")))
        self.layout().addWidget(self.progress)


class EmptyStatePanel(StatePanel):
    """空态：图标 + 说明 + 下一步行动入口（不允许只有空白）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            "case-file",
            "还没有病例",
            "把一例出院病案的导出目录放进 inbox/（含 首页.xlsx、收费明细.csv、住院诊疗过程.txt），"
            "或在左侧病例列表选择一例开始取证。",
            action_text="打开 inbox 目录",
            parent=parent,
        )


class ErrorStatePanel(StatePanel):
    """错态：错误码 + 降级说明 + 重试入口（三类错态文案在 T15 按来源细分）。"""

    def __init__(
        self,
        error_code: str = "EVIDENCE_ERROR",
        message: str = "取证失败，本例停在当前步，未做任何写入。",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            "pending-review",
            "无法完成取证",
            message,
            action_text="重试",
            error_code=error_code,
            parent=parent,
        )

    def set_error(self, error_code: str, message: str) -> None:
        """T15 三类错态：错误码与文案由接线层按 DEGRADE_MATRIX 注入。"""
        self.title_label.setText("无法完成取证")
        self.desc_label.setText(message)
        if getattr(self, "code_label", None) is not None:
            self.code_label.setText(f"错误码：{error_code}")


class ViewPane(QWidget):
    """一个视图窗格：标题栏 + 内容栈（默认内容 / 加载 / 空 / 错）。

    ``set_state`` 只切栈页，不动业务数据；默认/悬停/按下/焦点/禁用五态
    由主题 QSS 与控件焦点策略承担（见 tests 断言）。
    """

    def __init__(self, title: str, icon_name: str, content: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        tokens = theme.tokens()
        self.setObjectName("ViewPane")
        self.setStyleSheet(
            f"#ViewPane {{ background: {tokens['color_surface']}; "
            f"border: {tokens['size_hairline']} solid {tokens['color_border']}; "
            f"border-radius: {tokens['radius_md']}; }}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            int(tokens["space_3"].rstrip("px")),
            int(tokens["space_3"].rstrip("px")),
            int(tokens["space_3"].rstrip("px")),
            int(tokens["space_3"].rstrip("px")),
        )
        layout.setSpacing(int(tokens["space_2"].rstrip("px")))

        header = QHBoxLayout()
        header.setSpacing(int(tokens["space_2"].rstrip("px")))
        self.icon_label = QLabel()
        self.icon_label.setPixmap(theme.icon_pixmap(icon_name, "color_primary", int(tokens["size_icon_md"].rstrip("px"))))
        header.addWidget(self.icon_label)
        title_label = QLabel(title)
        title_label.setStyleSheet(
            f"color: {tokens['color_text_primary']}; "
            f"font-size: {tokens['font_size_base']}; "
            f"font-weight: {tokens['font_weight_semibold']};"
        )
        header.addWidget(title_label)
        header.addStretch(1)
        layout.addLayout(header)

        self.stack = QStackedWidget()
        self.stack.addWidget(content)  # 页 0：默认内容
        self._loading = LoadingStatePanel()
        self._empty = EmptyStatePanel()
        self._error = ErrorStatePanel()
        self.stack.addWidget(self._loading)  # 页 1
        self.stack.addWidget(self._empty)  # 页 2
        self.stack.addWidget(self._error)  # 页 3
        layout.addWidget(self.stack, stretch=1)

        self._content = content

    @property
    def content(self) -> QWidget:
        return self._content

    @property
    def empty_panel(self) -> EmptyStatePanel:
        return self._empty

    @property
    def error_panel(self) -> ErrorStatePanel:
        return self._error

    @property
    def loading_panel(self) -> LoadingStatePanel:
        return self._loading

    def set_state(self, state: str) -> None:
        index = {
            STATE_DEFAULT: 0,
            STATE_LOADING: 1,
            STATE_EMPTY: 2,
            STATE_ERROR: 3,
        }.get(state)
        if index is None:
            raise ValueError(f"未知窗格状态：{state}")
        self.stack.setCurrentIndex(index)

    def current_state(self) -> str:
        for name, index in ((STATE_DEFAULT, 0), (STATE_LOADING, 1), (STATE_EMPTY, 2), (STATE_ERROR, 3)):
            if self.stack.currentIndex() == index:
                return name
        return STATE_DEFAULT


class MainWindow(QMainWindow):
    """主窗骨架：左病例列表 / 中取证链 / 右差异表 三视图。

    骨架期数据为空模型；T13 起由 ui/workspace.py 的 WorkspaceController
    接线（本窗只持有控件与槽位，不碰业务库）：

    - ``banner_area``：降级横幅常驻位（T15，模型不可达不静默隐藏）；
    - ``submit_button`` / ``clear_button``：确认门主操作与破坏性操作位（T14/T15）；
    - ``case_toggle_button``：768 档折叠左栏的入口（T15 响应式）；
    - ``receipt_label``：提交回执号可见位（T14）；
    - ``resize_callback``：响应式两档（1280/768）由接线层消费。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        tokens = theme.tokens()
        self.setWindowTitle("结算清单填报取证系统")
        #: 接线层（workspace）注入的尺寸变化回调；骨架期无人消费。
        #: 先于 resize() 置位：尺寸事件到达时回调槽必须已存在。
        self.resize_callback: Any = None
        self.resize(1280, 800)  # 响应式两档的桌面档（1280/768，T15 验收）
        self.setMinimumSize(768, 480)

        central = QWidget()
        central.setObjectName("CentralArea")
        central.setStyleSheet(f"#CentralArea {{ background: {tokens['color_page_bg']}; }}")
        root = QVBoxLayout(central)
        root.setContentsMargins(
            int(tokens["space_4"].rstrip("px")),
            int(tokens["space_4"].rstrip("px")),
            int(tokens["space_4"].rstrip("px")),
            int(tokens["space_4"].rstrip("px")),
        )
        root.setSpacing(int(tokens["space_3"].rstrip("px")))

        # 顶部：标题区 + 主操作位。一屏一个主角：primary 变体同一时刻只挂一个
        # 按钮（骨架期挂 start_button；接线后由 workspace 按病例状态切换）。
        top = QHBoxLayout()
        top.setSpacing(int(tokens["space_3"].rstrip("px")))
        app_title = QLabel("结算清单填报取证")
        app_title.setStyleSheet(
            f"color: {tokens['color_text_primary']}; "
            f"font-size: {tokens['font_size_xl']}; "
            f"font-weight: {tokens['font_weight_semibold']};"
        )
        top.addWidget(app_title)
        self.dict_version_label = QLabel("字典版本：未刷新")
        self.dict_version_label.setStyleSheet(
            f"color: {tokens['color_text_secondary']}; "
            f"font-size: {tokens['font_size_xs']};"
        )
        top.addWidget(self.dict_version_label)
        self.receipt_label = QLabel("")
        self.receipt_label.setStyleSheet(
            f"color: {tokens['color_success']}; "
            f"font-size: {tokens['font_size_xs']}; "
            f"font-family: {tokens['font_family_mono']};"
        )
        self.receipt_label.setVisible(False)  # 有回执后才显示（T14 回执可见位）
        top.addWidget(self.receipt_label)
        top.addStretch(1)
        self.case_toggle_button = QPushButton("病例列表")
        self.case_toggle_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.case_toggle_button.setVisible(False)  # 768 档才出现（T15 响应式）
        top.addWidget(self.case_toggle_button)
        self.clear_button = QPushButton("清空本例确认")
        self.clear_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clear_button.setEnabled(False)  # 有已确认条目后才可用（接线层控制）
        top.addWidget(self.clear_button)
        self.submit_button = QPushButton("提交修正申请")
        self.submit_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.submit_button.setEnabled(False)  # 确认门：未全部确认前禁用（T14）
        top.addWidget(self.submit_button)
        self.start_button = QPushButton("开始取证")
        self.start_button.setProperty("variant", "primary")
        self.start_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.start_button.setEnabled(False)  # 骨架期无病例：主操作禁用态可运行可见
        top.addWidget(self.start_button)
        root.addLayout(top)

        # 降级横幅常驻位（T15）：默认隐藏，接线层注入横幅内容。
        self.banner_area = QWidget()
        self.banner_area.setObjectName("BannerArea")
        self.banner_area.setVisible(False)
        banner_layout = QHBoxLayout(self.banner_area)
        banner_layout.setContentsMargins(0, 0, 0, 0)
        banner_layout.setSpacing(int(tokens["space_2"].rstrip("px")))
        self.banner_slot = banner_layout
        root.addWidget(self.banner_area)

        # 三视图：QSplitter 横向，差异表占最大权重（主角）。
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName("MainSplitter")

        self.case_model = SimpleListModel()
        self.case_view = make_list_view(self.case_model)
        self.case_pane = ViewPane("病例列表", "case-file", self.case_view)

        self.step_model = SimpleListModel()
        self.step_view = make_list_view(self.step_model)
        self.chain_pane = ViewPane("取证链", "evidence-chain", self.step_view)

        self.verdict_model = VerdictTableModel()
        self.verdict_view = make_table_view(self.verdict_model)
        self.diff_pane = ViewPane("差异表（字段级）", "diff-list", self.verdict_view)

        self.splitter.addWidget(self.case_pane)
        self.splitter.addWidget(self.chain_pane)
        self.splitter.addWidget(self.diff_pane)
        self.splitter.setStretchFactor(0, 2)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setStretchFactor(2, 5)  # 差异表最大视觉权重
        self.splitter.setSizes([240, 360, 600])
        root.addWidget(self.splitter, stretch=1)

        # 状态栏：三关键数值占位（T16 托盘同源）。
        self.status_label = QLabel("待办 0 · 待确认 0 · 本周已提交 0")
        self.status_label.setStyleSheet(
            f"color: {tokens['color_text_secondary']}; "
            f"font-size: {tokens['font_size_xs']};"
        )
        #: 状态栏尾部标记（T15：横幅关闭后降级标记保留在这里）。
        self.status_marker = ""
        self._status_text = "待办 0 · 待确认 0 · 本周已提交 0"
        root.addWidget(self.status_label)

        self.setCentralWidget(central)

    # ------------------------------------------------------------ 接线层槽位（T13–T16）

    def set_banner(self, banner: QWidget | None) -> None:
        """注入/移除降级横幅；横幅关闭由接线层处理（状态栏保留标记）。"""
        while self.banner_slot.count():
            item = self.banner_slot.takeAt(0)
            widget = item.widget()
            if widget is not None and widget is not banner:
                widget.deleteLater()
        if banner is not None and self.banner_slot.indexOf(banner) < 0:
            self.banner_slot.addWidget(banner)
        self.banner_area.setVisible(banner is not None)

    def set_status_marker(self, marker: str) -> None:
        """状态栏尾部标记（与三关键数值同一条状态栏文本）。"""
        self.status_marker = marker
        self._render_status()

    def _render_status(self) -> None:
        base = getattr(self, "_status_text", "待办 0 · 待确认 0 · 本周已提交 0")
        text = f"{base} · {self.status_marker}" if self.status_marker else base
        self.status_label.setText(text)

    # ------------------------------------------------------------ 骨架期状态切换（供测试与 T13 复用）

    def set_pane_state(self, pane: str, state: str) -> None:
        target = {"case": self.case_pane, "chain": self.chain_pane, "diff": self.diff_pane}[pane]
        target.set_state(state)

    def update_status_counts(self, pending: int, confirming: int, submitted_week: int) -> None:
        """状态栏三关键数值（与托盘 tooltip 同源；T16 接真实计数）。"""
        self._status_text = (
            f"待办 {pending} · 待确认 {confirming} · 本周已提交 {submitted_week}"
        )
        self._render_status()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        callback = getattr(self, "resize_callback", None)
        if callback is not None:
            callback(self.width())


def create_main_window(parent: QWidget | None = None) -> MainWindow:
    """主窗工厂：装主题 + 建窗。T16 的 run_desktop 会复用。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app)
    return MainWindow(parent)


__all__ = [
    "STATE_DEFAULT",
    "STATE_EMPTY",
    "STATE_ERROR",
    "STATE_LOADING",
    "EmptyStatePanel",
    "ErrorStatePanel",
    "LoadingStatePanel",
    "MainWindow",
    "StatePanel",
    "ViewPane",
    "create_main_window",
]
