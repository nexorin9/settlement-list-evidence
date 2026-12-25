"""托盘常驻骨架：图标 + 三关键数值 + 菜单 + inbox 监听接线点。

本文件只交付托盘控制器骨架（T16 接真实行为：inbox 目录监听、字典刷新、
主窗口唤起）。三关键数值 = 待办数 / 待确认数 / 本周已提交数，与主窗状态栏同源。

图标只用 MIT 授权的 SVG 资源（theme.ICONS），不用 emoji、不用 Qt 内置方块图标。
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import theme


class TrayController(QSystemTrayIcon):
    """托盘控制器骨架。

    - ``update_counts`` 刷新 tooltip 与菜单上的三关键数值；
    - ``inbox_dropped`` 信号与 ``notify_inbox_dropped`` 是 inbox 目录监听的
      接线点（T16 用 QFileSystemWatcher 连接，骨架期由测试直接调用验证）；
    - 菜单动作发信号（``open_main_window_requested`` /
      ``scan_inbox_requested`` / ``refresh_dict_requested`` / ``quit_requested``），
      不做业务——业务接线在 T13–T16。
    """

    open_main_window_requested = Signal()
    scan_inbox_requested = Signal()
    refresh_dict_requested = Signal()
    quit_requested = Signal()
    inbox_dropped = Signal(list)

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._counts = {"pending": 0, "confirming": 0, "submitted_week": 0}
        self._inbox_watcher: Callable[[list[str]], None] | None = None

        icon = theme.tinted_icon("case-file", "color_primary", size=32)
        self.setIcon(icon)
        self.setToolTip(self._format_tooltip())

        self.menu = QMenu()
        self.menu.addAction("打开主窗口", self.open_main_window_requested.emit)
        self.menu.addAction("立即扫描 inbox", self._on_scan_inbox)
        self.menu.addAction("刷新字典", self.refresh_dict_requested.emit)
        self.menu.addSeparator()
        self.menu.addAction("退出", self.quit_requested.emit)
        self.setContextMenu(self.menu)

    # ------------------------------------------------------------ 三关键数值

    def _format_tooltip(self) -> str:
        return (
            "结算清单填报取证\n"
            f"待办 {self._counts['pending']} · "
            f"待确认 {self._counts['confirming']} · "
            f"本周已提交 {self._counts['submitted_week']}"
        )

    def update_counts(self, pending: int, confirming: int, submitted_week: int) -> None:
        """刷新三关键数值（待办 / 待确认 / 本周已提交）。"""
        self._counts = {
            "pending": int(pending),
            "confirming": int(confirming),
            "submitted_week": int(submitted_week),
        }
        self.setToolTip(self._format_tooltip())

    def counts(self) -> dict[str, int]:
        return dict(self._counts)

    # ------------------------------------------------------------ inbox 监听接线点

    def set_inbox_watcher(self, watcher: Callable[[list[str]], None] | None) -> None:
        """注册 inbox 文件落定回调（T16 接 QFileSystemWatcher / 轮询扫描）。"""
        self._inbox_watcher = watcher

    def _on_scan_inbox(self) -> None:
        self.scan_inbox_requested.emit()
        if self._inbox_watcher is not None:
            # 骨架期没有真实目录；T16 在这里把扫描结果交给 watcher。
            self._inbox_watcher([])

    def notify_inbox_dropped(self, paths: list[str]) -> None:
        """inbox 有新投递时由监听方调用：发信号 + 通知回调。"""
        self.inbox_dropped.emit(list(paths))
        if self._inbox_watcher is not None:
            self._inbox_watcher(list(paths))

    def show_skeleton_message(self) -> None:
        """托盘气泡的骨架调用点（T15/T16 接真实消息；无托盘环境不抛异常）。"""
        try:
            self.showMessage(
                "结算清单填报取证",
                self._format_tooltip(),
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )
        except Exception:  # noqa: BLE001 - 无系统托盘环境时静默降级，不崩主程序
            pass


def wire_tray(
    tray: TrayController,
    *,
    on_open_main_window: Callable[[], None],
    on_scan_inbox: Callable[[], None],
    on_refresh_dict: Callable[[], None],
    on_quit: Callable[[], None],
) -> None:
    """T16 菜单接线：四个菜单信号连到真实行为。

    - 打开主窗口 = show + raise + activateWindow；
    - 立即扫描 inbox = 接线层的扫描入待办；
    - 刷新字典 = refresh_dictionary；
    - 退出 = 应用退出。
    信号本体保留（骨架期测试断言其可发射），这里只加消费方。
    """
    tray.open_main_window_requested.connect(on_open_main_window)
    tray.scan_inbox_requested.connect(on_scan_inbox)
    tray.refresh_dict_requested.connect(on_refresh_dict)
    tray.quit_requested.connect(on_quit)


__all__ = ["TrayController", "wire_tray"]
