"""桌面入口：托盘常驻 + 主窗 + inbox 监听 + 字典刷新的装配点（T16）。

``build_desktop`` 返回一个组装好的会话对象（窗/接线/托盘/监听器），
``run_desktop`` 在其上进入 Qt 事件循环。测试只 build 不 exec。

托盘三关键数值与主窗状态栏同源（wiring.count_key_numbers）；
inbox 监听失败（目录不存在/权限不足）显式提示，不静默。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from PySide6.QtWidgets import QApplication

from ..config import AppConfig, load_config
from ..state.machine import StateMachine
from ..state.store import CaseStore
from . import theme, wiring
from .main_window import MainWindow
from .tray import TrayController, wire_tray
from .workspace import InboxWatcher, WorkspaceController


@dataclass
class DesktopSession:
    """一次桌面会话的全部装配产物（测试可逐一断言）。"""

    app: QApplication
    window: MainWindow
    workspace: WorkspaceController
    tray: TrayController
    watcher: InboxWatcher
    store: CaseStore
    machine: StateMachine
    watch_errors: list[str] = field(default_factory=list)

    def refresh_counts(self) -> None:
        """托盘与状态栏同源刷新（inbox 落定/取证/提交后都要走一遍）。"""
        counts = wiring.count_key_numbers(self.store)
        self.tray.update_counts(
            counts["pending"], counts["confirming"], counts["submitted_week"]
        )


def build_desktop(
    *,
    config: AppConfig | None = None,
    store: CaseStore | None = None,
    actor: str = wiring.DEFAULT_ACTOR,
    client_factory: Any = None,
    inbox_dir: str | None = None,
    app: QApplication | None = None,
) -> DesktopSession:
    """装配桌面会话：主题 → 主窗 → 接线 → 托盘 → inbox 监听（启动即全量扫描）。"""
    application = app or QApplication.instance() or QApplication([])
    theme.apply_theme(application)

    cfg = config or load_config(dotenv=False)
    case_store = store or CaseStore(cfg.resolve(cfg.state_db_path))
    machine = StateMachine(case_store)

    window = MainWindow()
    workspace = WorkspaceController(
        window,
        case_store,
        machine,
        config=cfg,
        actor=actor,
        client_factory=client_factory,
        inbox_dir=inbox_dir,
    )

    tray = TrayController()

    def open_main_window() -> None:
        window.show()
        window.raise_()
        window.activateWindow()

    def scan_and_refresh() -> None:
        # session 在下方装配；本函数只会被信号/启动扫描调用，届时已就绪。
        workspace.scan_inbox()
        session.refresh_counts()

    def quit_app() -> None:
        """退出：托盘图标先收掉，再退事件循环。"""
        tray.hide()
        application.quit()

    wire_tray(
        tray,
        on_open_main_window=open_main_window,
        on_scan_inbox=scan_and_refresh,
        on_refresh_dict=workspace.refresh_dictionary,
        on_quit=quit_app,
    )
    workspace.counts_changed.connect(
        lambda counts: tray.update_counts(
            counts["pending"], counts["confirming"], counts["submitted_week"]
        )
    )

    watcher = InboxWatcher(inbox_dir or workspace.inbox_dir)
    session = DesktopSession(
        app=application,
        window=window,
        workspace=workspace,
        tray=tray,
        watcher=watcher,
        store=case_store,
        machine=machine,
    )

    def on_dropped(_dirs: list[str]) -> None:
        scan_and_refresh()

    def on_watch_failed(message: str) -> None:
        session.watch_errors.append(message)
        workspace.toast(f"inbox 监听未启动：{message}")
        # 标记叠加不覆盖：扫描失败与监听失败都要在状态栏可见。
        marker = workspace.window.status_marker
        combined = f"{marker}；inbox 监听未启动" if marker else "inbox 监听未启动"
        workspace.window.set_status_marker(combined)

    watcher.dropped.connect(on_dropped)
    watcher.watch_failed.connect(on_watch_failed)

    # 启动时全量扫描：inbox 里已投递的例入待办并刷新托盘数值与病例列表。
    workspace.scan_inbox()
    watcher.start()  # 失败走 watch_failed 显式提示
    session.refresh_counts()
    # 托盘常驻：系统托盘可用才显示（无托盘环境不崩、不假装常驻）。
    try:
        from PySide6.QtWidgets import QSystemTrayIcon

        if QSystemTrayIcon.isSystemTrayAvailable():
            tray.show()
    except Exception:  # noqa: BLE001 - 平台查询失败按无常驻处理，主程序不受影响
        pass
    return session


def run_desktop(argv: list[str] | None = None) -> int:  # noqa: ARG001 - 与 CLI 入口同签名
    """桌面程序入口：装配会话 → 显示主窗 → 事件循环。"""
    session = build_desktop()
    session.window.show()
    return int(session.app.exec())


__all__ = ["DesktopSession", "build_desktop", "run_desktop"]
