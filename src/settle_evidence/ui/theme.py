"""设计令牌层：颜色 / 间距 / 字号 / 圆角 / 阴影 / 动效的唯一来源。

QSS 不支持 CSS 变量，所以令牌以字典维护、`theme.qss` 以 ``{{token}}`` 占位符书写，
启动时由 :func:`render_qss` 注入。改色、改字号、改进距只改本文件的 ``TOKENS``，
不动 QSS，也不动业务代码。

硬约束：``uis/UI_BASELINE.md``（令牌先行 / 一屏一个主角 / 七态齐备）。
本模块不 import PySide6 顶层符号（除函数内部按需引入），
使令牌层可在无图形环境的机器上被测试与审计。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping

# --------------------------------------------------------------------------- 路径

THEME_QSS_PATH = Path(__file__).with_name("theme.qss")
ICON_DIR = Path(__file__).with_name("icons")

# --------------------------------------------------------------------------- 令牌

#: 全部设计令牌。键名即 QSS 占位符名（``{{键名}}``）。
#:
#: 取值来源：``uis/UI_BASELINE.md`` 第二至第六节。
#: 中性层与语义四色取基线给定值；标了「派生」的几项是由基线值线性插值得到的
#: 悬停 / 斑马纹 / 弱边框填充色，不新增语义色。
TOKENS: dict[str, str] = {
    # ---- 中性层（基线第四节）----
    "color_page_bg": "#F7F8F8",
    "color_surface": "#FFFFFF",
    "color_surface_subtle": "#EFF2F3",  # 派生：基线 #F7F8F8 与 #E3E7EA 之间
    "color_surface_hover": "#EDEFF0",  # 派生
    "color_pressed_bg": "#E3E7EA",
    "color_border": "#E3E7EA",
    "color_border_strong": "#C8D0D6",  # 派生
    "color_text_primary": "#1A1F24",
    "color_text_secondary": "#5B6670",
    "color_text_placeholder": "#98A2AC",
    "color_text_on_primary": "#FFFFFF",
    "color_text_on_semantic": "#FFFFFF",
    # ---- 主色：一个，取机构识别色（深青），与语义四色里的 info 蓝拉开 ----
    "color_primary": "#0E5A6B",
    "color_primary_hover": "#0B4A58",
    "color_primary_pressed": "#083B47",
    "color_primary_subtle": "#E7F0F1",
    "color_ring": "#0E5A6B",
    # ---- 语义四色（基线第四节，状态专用，不作装饰）----
    "color_danger": "#B42318",
    "color_danger_hover": "#8F1D14",
    "color_danger_subtle": "#FEF3F2",
    "color_warning": "#B54708",
    "color_warning_subtle": "#FFFAEB",
    "color_success": "#067647",
    "color_success_subtle": "#ECFDF3",
    "color_info": "#175CD3",
    "color_info_subtle": "#EFF8FF",
    # ---- 间距栅格：4 为基数，8 为主格（基线第三节）----
    "space_1": "4px",
    "space_2": "8px",
    "space_3": "12px",
    "space_4": "16px",
    "space_5": "20px",
    "space_6": "24px",
    "space_8": "32px",
    "space_10": "40px",
    # ---- 字体：中文系统栈，不联网加载（基线第二节）----
    "font_family_sans": (
        '"PingFang SC", "HarmonyOS Sans SC", "Source Han Sans SC", '
        '"Microsoft YaHei", "Noto Sans CJK SC", -apple-system, "Segoe UI", '
        "system-ui, sans-serif"
    ),
    "font_family_mono": '"SF Mono", Menlo, Consolas, "Cascadia Mono", ui-monospace, monospace',
    "font_size_2xs": "11px",
    "font_size_xs": "12px",
    "font_size_sm": "13px",
    "font_size_base": "14px",
    "font_size_lg": "16px",
    "font_size_xl": "20px",
    "font_size_2xl": "26px",
    "font_size_3xl": "32px",
    "font_weight_regular": "400",
    "font_weight_medium": "500",
    "font_weight_semibold": "600",
    "line_height_heading": "1.25",
    "line_height_body": "1.5",
    "line_height_table": "1.35",
    "line_height_number": "1.1",
    # ---- 圆角（基线第五节：按钮 6px）----
    "radius_sm": "4px",
    "radius_md": "6px",
    "radius_lg": "8px",
    "radius_full": "999px",
    # ---- 阴影：分层靠 hairline + 轻阴影，不靠大色块 ----
    "shadow_1": "0 1px 2px rgba(16, 24, 40, 0.06)",
    "shadow_2": "0 2px 8px rgba(16, 24, 40, 0.08)",
    "shadow_3": "0 8px 24px rgba(16, 24, 40, 0.12)",
    # ---- 动效四档（基线第六节）----
    "duration_1": "120ms",
    "duration_2": "180ms",
    "duration_3": "240ms",
    "duration_4": "320ms",
    "easing_enter": "cubic-bezier(.2,.8,.2,1)",
    "easing_exit": "cubic-bezier(.4,0,1,1)",
    "easing_standard": "ease-in-out",
    # ---- 尺寸：控件与表格度量 ----
    "size_hairline": "1px",
    "size_focus_ring": "2px",
    "size_control_height_sm": "28px",
    "size_control_height_md": "32px",
    "size_control_height_lg": "36px",
    "size_row_height": "36px",
    "size_row_height_compact": "32px",
    "size_row_height_clickable": "44px",
    "size_header_height": "40px",
    "size_sidebar_width": "240px",
    "size_icon_sm": "16px",
    "size_icon_md": "20px",
    "size_icon_lg": "24px",
    "size_checkbox": "16px",
    "size_scrollbar_thin": "8px",
}

#: 减少动效时归零的令牌（基线第六节降级要求）。
MOTION_TOKEN_KEYS = ("duration_1", "duration_2", "duration_3", "duration_4")

#: 语义四色的键，审计时用来核对「不超过 5 个语义色」。
SEMANTIC_COLOR_KEYS = (
    "color_danger",
    "color_warning",
    "color_success",
    "color_info",
    "color_primary",
)

#: 中文正文字体候选，按序探测第一个可用（基线第二节）。
FONT_STACK_CANDIDATES = (
    "PingFang SC",
    "HarmonyOS Sans SC",
    "Source Han Sans SC",
    "Microsoft YaHei",
    "Noto Sans CJK SC",
    "Noto Sans SC",
)

#: 图标注册表：逻辑名 → SVG 资源文件。
#:
#: 资源取自 Fluent System Icons（MIT 许可）的 SVG 文件，
#: 只取资源文件，不引入任何界面库代码；着色由 :func:`tinted_icon` 按令牌完成。
ICONS: dict[str, str] = {
    "case-file": "case-file.svg",
    "evidence-chain": "evidence-chain.svg",
    "diff-list": "diff-list.svg",
    "source-quote": "source-quote.svg",
    "dict-version": "dict-version.svg",
    "verdict-pass": "verdict-pass.svg",
    "verdict-diff": "verdict-diff.svg",
    "pending-review": "pending-review.svg",
    "submit-request": "submit-request.svg",
    "refresh-dict": "refresh-dict.svg",
    "audit-chain": "audit-chain.svg",
    "copy-value": "copy-value.svg",
}

#: SVG 里的占位填色，运行期被替换成令牌色值。
ICON_SENTINEL = "#000000"

#: 减少动效开关的环境变量（Qt 没有 prefers-reduced-motion 媒体查询）。
REDUCED_MOTION_ENV = ("UI_REDUCED_MOTION", "QT_REDUCED_MOTION")

_TRUTHY = {"1", "true", "on", "yes", "reduce", "reduced"}

PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


class ThemeError(Exception):
    """令牌层自身的配置错误（缺令牌、缺图标资源、QSS 渲染失败）。"""


# --------------------------------------------------------------------------- 令牌取值


def tokens(reduced_motion: bool = False) -> dict[str, str]:
    """返回本次渲染要用的令牌表；减少动效时把动效四档时长归零。"""
    values = dict(TOKENS)
    if reduced_motion:
        for key in MOTION_TOKEN_KEYS:
            values[key] = "0ms"
    return values


def motion_duration(key: str, reduced_motion: bool | None = None) -> int:
    """取动效时长（毫秒）。业务代码不写死时长，只按用途取档位。"""
    if reduced_motion is None:
        reduced_motion = reduced_motion_enabled()
    raw = tokens(reduced_motion).get(key)
    if raw is None:
        raise ThemeError(f"未登记的动效令牌：{key}")
    return int(raw.rstrip("ms"))


def reduced_motion_enabled() -> bool:
    """是否开启「减少动效」。默认跟随系统环境变量，开关等价于 CSS 的 prefers-reduced-motion。"""
    for name in REDUCED_MOTION_ENV:
        if os.environ.get(name, "").strip().lower() in _TRUTHY:
            return True
    return False


# --------------------------------------------------------------------------- QSS 渲染


def render_qss(reduced_motion: bool | None = None) -> str:
    """把 `theme.qss` 模板里的 ``{{token}}`` 换成令牌值。

    模板引用了未登记的令牌时抛 :class:`ThemeError`——宁可启动失败，
    也不让样式表带着占位符上线。
    """
    if reduced_motion is None:
        reduced_motion = reduced_motion_enabled()
    values = tokens(reduced_motion)
    template = THEME_QSS_PATH.read_text(encoding="utf-8")

    missing: list[str] = []

    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            missing.append(key)
            return match.group(0)
        return values[key]

    rendered = PLACEHOLDER_RE.sub(_sub, template)
    if missing:
        raise ThemeError("QSS 模板引用了未登记的令牌：" + "、".join(sorted(set(missing))))
    return rendered


def apply_theme(app: Any, reduced_motion: bool | None = None) -> str:
    """给 QApplication 装上样式表，返回渲染后的 QSS 文本（便于测试与审计）。"""
    qss = render_qss(reduced_motion)
    app.setStyleSheet(qss)
    return qss


# --------------------------------------------------------------------------- 字体与数字


def resolve_font_family() -> str:
    """探测本机可用的中文字体族；探测不到就退回完整字体栈。"""
    try:
        from PySide6.QtGui import QFontDatabase

        available = set(QFontDatabase.families())
    except Exception:  # 无图形环境或 Qt 未初始化：退回字体栈
        return TOKENS["font_family_sans"]
    for name in FONT_STACK_CANDIDATES:
        if name in available:
            return name
    return TOKENS["font_family_sans"]


def apply_tabular_nums(font: Any) -> Any:
    """把字体切成等宽数字（等价 CSS 的 font-variant-numeric: tabular-nums）。

    表格数值列必须等宽，否则金额与计数字符会跳。Qt 6.7 起支持 tnum 特性标签；
    更早版本没有该标签时保持原字体，不做降级替换。
    """
    try:
        from PySide6.QtGui import QFont

        font.setFeature(QFont.Tag("tnum"), 1)
    except Exception:
        pass
    return font


# --------------------------------------------------------------------------- 图标


def icon_path(name: str) -> Path:
    """逻辑图标名 → SVG 资源路径。图标位一律指向 SVG，不用 emoji、不用 PNG 缩放。"""
    try:
        filename = ICONS[name]
    except KeyError:
        raise ThemeError(f"未登记的图标：{name}") from None
    path = ICON_DIR / filename
    if not path.is_file():
        raise ThemeError(f"图标资源缺失：{path}")
    return path


def icon_svg(name: str, color_token: str = "color_text_primary") -> str:
    """读出图标 SVG 文本，并把占位填色替换成指定令牌的色值。"""
    values = tokens()
    color = values.get(color_token)
    if not color:
        raise ThemeError(f"未登记的颜色令牌：{color_token}")
    svg = icon_path(name).read_text(encoding="utf-8")
    return svg.replace(ICON_SENTINEL, color)


def icon_pixmap(name: str, color_token: str = "color_text_primary", size: int = 16) -> Any:
    """把 SVG 渲染成透明底位图（按令牌着色）。"""
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtSvg import QSvgRenderer

    renderer = QSvgRenderer(QByteArray(icon_svg(name, color_token).encode("utf-8")))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    return pixmap


def tinted_icon(name: str, color_token: str = "color_text_primary", size: int = 16) -> Any:
    """返回按令牌着色后的 QIcon。"""
    from PySide6.QtGui import QIcon

    return QIcon(icon_pixmap(name, color_token, size))


def token_snapshot() -> Mapping[str, str]:
    """给审计与文档用的令牌快照（不含动效归零处理）。"""
    return dict(TOKENS)
