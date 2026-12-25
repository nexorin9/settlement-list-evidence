"""令牌层自检：令牌先行、七态齐备、图标只走 SVG。

这些断言守的是「界面不退回默认样式」这条纪律：
模板里出现裸色值、占位符解析不了、控件覆盖不足、图标位落到 emoji 上，
都算令牌层没做完。
"""

from __future__ import annotations

import re

import pytest

from settle_evidence.ui import theme

HEX_PATTERN = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
EMOJI_PATTERN = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U00002B00-\U00002BFF]"
)
#: QSS 里必须覆盖到的控件类（uis/UI_BASELINE.md 第八节要求十类以上）。
REQUIRED_WIDGETS = (
    "QPushButton",
    "QLineEdit",
    "QComboBox",
    "QTableView",
    "QHeaderView",
    "QTabBar",
    "QScrollBar",
    "QToolTip",
    "QCheckBox",
    "QProgressBar",
    "QSplitter",
    "QStatusBar",
    "QMenu",
    "QLabel",
    "QGroupBox",
)


@pytest.fixture(scope="module")
def template() -> str:
    return theme.THEME_QSS_PATH.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- 令牌表


def test_token_groups_present():
    """颜色 / 间距 / 字号 / 圆角 / 阴影 / 动效四组令牌都在。"""
    keys = theme.TOKENS.keys()
    for prefix in ("color_", "space_", "font_size_", "radius_", "shadow_", "duration_"):
        assert any(k.startswith(prefix) for k in keys), f"缺 {prefix} 组令牌"


def test_semantic_colors_bounded_and_complete():
    """语义四色齐全，且语义色不超过 5 个（基线第四节）。"""
    for key in ("color_danger", "color_warning", "color_success", "color_info"):
        assert key in theme.TOKENS
    assert len(theme.SEMANTIC_COLOR_KEYS) <= 5


def test_color_values_are_hex():
    """颜色令牌取值都是合法十六进制色值。"""
    for key, value in theme.TOKENS.items():
        if key.startswith("color_"):
            assert HEX_PATTERN.fullmatch(value), f"{key} 取值不是色值：{value}"


def test_spacing_grid_is_four_and_eight():
    """间距落在 4 基数上，且阶梯与基线第三节一致。"""
    ladder = []
    for key, value in theme.TOKENS.items():
        if key.startswith("space_"):
            px = int(value.rstrip("px"))
            assert px % 4 == 0, f"{key} 不是 4 的倍数：{value}"
            ladder.append(px)
    assert sorted(ladder) == [4, 8, 12, 16, 20, 24, 32, 40]


def test_font_ladder_matches_baseline():
    """字号阶梯与基线第二节一致（11/12/13/14/16/20/26/32）。"""
    ladder = [
        theme.TOKENS["font_size_2xs"],
        theme.TOKENS["font_size_xs"],
        theme.TOKENS["font_size_sm"],
        theme.TOKENS["font_size_base"],
        theme.TOKENS["font_size_lg"],
        theme.TOKENS["font_size_xl"],
        theme.TOKENS["font_size_2xl"],
        theme.TOKENS["font_size_3xl"],
    ]
    assert ladder == ["11px", "12px", "13px", "14px", "16px", "20px", "26px", "32px"]


def test_motion_has_four_durations():
    """动效四档 120 / 180 / 240 / 320ms。"""
    assert [
        theme.TOKENS["duration_1"],
        theme.TOKENS["duration_2"],
        theme.TOKENS["duration_3"],
        theme.TOKENS["duration_4"],
    ] == ["120ms", "180ms", "240ms", "320ms"]


# --------------------------------------------------------------------------- QSS 模板


def test_qss_template_has_no_bare_color(template):
    """模板里不出现裸色值——颜色只能从令牌来。"""
    assert not HEX_PATTERN.search(template), "QSS 模板出现裸色值"


def test_qss_template_has_no_bare_font_size(template):
    """模板里不出现裸字号。"""
    assert not re.search(r"font-size\s*:\s*\d", template), "QSS 模板出现裸字号"
    assert not re.search(r"(?<![\w-])\d+px", template.replace("{{", "").replace("}}", "")), (
        "QSS 模板出现裸像素值"
    )


def test_qss_placeholders_all_registered(template):
    """模板引用的每个令牌都在 TOKENS 里登记。"""
    used = set(theme.PLACEHOLDER_RE.findall(template))
    assert used, "模板里没有占位符，说明没走令牌"
    unknown = used - set(theme.TOKENS)
    assert not unknown, f"模板引用了未登记的令牌：{sorted(unknown)}"


def test_rendered_qss_has_no_placeholder_left():
    """渲染后不留占位符，取值来自令牌。"""
    rendered = theme.render_qss()
    assert "{{" not in rendered
    assert theme.TOKENS["color_page_bg"] in rendered
    assert theme.TOKENS["color_primary"] in rendered


def test_render_qss_rejects_unknown_token(tmp_path, monkeypatch):
    """模板引用未登记令牌时显式报错，不带着占位符上线。"""
    bad = tmp_path / "bad.qss"
    bad.write_text("QWidget { color: {{color_not_registered}}; }", encoding="utf-8")
    monkeypatch.setattr(theme, "THEME_QSS_PATH", bad)
    with pytest.raises(theme.ThemeError):
        theme.render_qss()


def test_qss_covers_required_widgets(template):
    """十类以上控件全覆盖（基线第八节第 1 条）。"""
    missing = [w for w in REQUIRED_WIDGETS if w not in template]
    assert not missing, f"theme.qss 漏覆盖：{missing}"


def test_qss_has_focus_state_for_interactive_widgets(template):
    """每个可交互控件都有焦点可见态，且没有 outline:none。"""
    assert ":focus" in template
    for widget in ("QPushButton", "QLineEdit", "QComboBox", "QCheckBox", "QTabBar"):
        block = template.split(widget, 1)[1][:600]
        assert ":focus" in block, f"{widget} 缺焦点态"
    assert not re.search(r"outline\s*:\s*(none|0)", template, re.I), "出现 outline:none"


def test_qss_has_disabled_state(template):
    """禁用态齐备。"""
    assert ":disabled" in template


def test_qss_documents_reduced_motion_equivalent(template):
    """写明 CSS prefers-reduced-motion 的 Qt 等价降级。"""
    assert "prefers-reduced-motion" in template
    assert "UI_REDUCED_MOTION" in template


def test_qss_has_no_emoji(template):
    """样式表里不出现 emoji（emoji 不作图标）。"""
    assert not EMOJI_PATTERN.search(template)


# --------------------------------------------------------------------------- 减少动效


def test_reduced_motion_zeroes_durations():
    """开启减少动效时，四档时长归零。"""
    values = theme.tokens(reduced_motion=True)
    for key in theme.MOTION_TOKEN_KEYS:
        assert values[key] == "0ms"
    assert theme.motion_duration("duration_3", reduced_motion=True) == 0
    assert theme.motion_duration("duration_3", reduced_motion=False) == 240


def test_reduced_motion_env_switch(monkeypatch):
    """开关读环境变量，默认关闭。"""
    monkeypatch.delenv("UI_REDUCED_MOTION", raising=False)
    monkeypatch.delenv("QT_REDUCED_MOTION", raising=False)
    assert theme.reduced_motion_enabled() is False
    monkeypatch.setenv("UI_REDUCED_MOTION", "1")
    assert theme.reduced_motion_enabled() is True


def test_reduced_motion_qss_still_renders():
    """降级模式下样式表照样渲染得出来。"""
    rendered = theme.render_qss(reduced_motion=True)
    assert "{{" not in rendered


# --------------------------------------------------------------------------- 图标


def test_icon_registry_points_to_existing_svg():
    """图标位一律指向存在的 SVG 资源。"""
    for name, filename in theme.ICONS.items():
        path = theme.icon_path(name)
        assert path.is_file(), f"{name} 的资源缺失"
        assert path.suffix == ".svg"
        assert path.name == filename


def test_icon_svg_is_tinted_by_token():
    """SVG 里的占位填色被替换成令牌色值。"""
    svg = theme.icon_svg("case-file", "color_danger")
    assert theme.ICON_SENTINEL not in svg
    assert theme.TOKENS["color_danger"] in svg


def test_icon_unknown_name_raises():
    """未登记的图标名显式报错。"""
    with pytest.raises(theme.ThemeError):
        theme.icon_path("no-such-icon")


def test_no_emoji_in_icon_sources():
    """图标文件里不出现 emoji。"""
    for name in theme.ICONS:
        text = theme.icon_path(name).read_text(encoding="utf-8")
        assert not EMOJI_PATTERN.search(text), f"{name} 含 emoji"
