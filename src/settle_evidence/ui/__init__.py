"""桌面界面层：设计令牌、样式表、图标资源。

本包只放「可复用的界面底座」，业务视图在 ``main_window.py`` / ``tray.py``。
令牌是唯一取值来源：颜色、字号、间距、圆角、动效时长一律走 ``theme.TOKENS``，
界面代码里不出现裸色值与裸字号。
"""

from .theme import (
    ICONS,
    SEMANTIC_COLOR_KEYS,
    TOKENS,
    ThemeError,
    apply_tabular_nums,
    apply_theme,
    icon_path,
    icon_svg,
    motion_duration,
    reduced_motion_enabled,
    render_qss,
    resolve_font_family,
    tinted_icon,
    tokens,
)

__all__ = [
    "ICONS",
    "SEMANTIC_COLOR_KEYS",
    "TOKENS",
    "ThemeError",
    "apply_tabular_nums",
    "apply_theme",
    "icon_path",
    "icon_svg",
    "motion_duration",
    "reduced_motion_enabled",
    "render_qss",
    "resolve_font_family",
    "tinted_icon",
    "tokens",
    # GUI 模块（懒导出：令牌层保持 Qt-free，界面符号按需取用）
    "EmptyStatePanel",
    "ErrorStatePanel",
    "LoadingStatePanel",
    "MainWindow",
    "SimpleListModel",
    "StatePanel",
    "TrayController",
    "VerdictTableModel",
    "ViewPane",
    "create_main_window",
]

# PEP 562 懒导出：`from settle_evidence.ui import MainWindow` 可用，
# 但导入本包本身不拉起重型 Qt 符号（令牌层可在无图形环境被测试与审计）。
_LAZY_GUI_EXPORTS = {
    "MainWindow": ".main_window",
    "ViewPane": ".main_window",
    "StatePanel": ".main_window",
    "LoadingStatePanel": ".main_window",
    "EmptyStatePanel": ".main_window",
    "ErrorStatePanel": ".main_window",
    "create_main_window": ".main_window",
    "VerdictTableModel": ".models",
    "SimpleListModel": ".models",
    "make_table_view": ".models",
    "make_list_view": ".models",
    "TrayController": ".tray",
}


def __getattr__(name: str):  # noqa: ANN202
    module_name = _LAZY_GUI_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module = importlib.import_module(module_name, __name__)
    return getattr(module, name)
