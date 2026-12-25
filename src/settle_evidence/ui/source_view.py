"""病历原文段落视图：出处点开后高亮 ref 指向的 start_index 区间（T14）。

「点结论就能跳回原文对应区间」是本产品的可信度卖点：basis_guard 校验过的
每条出处（record_id + para_no + start_index + char_len + quote）都必须可点回。

实现：只读 QTextEdit + 富文本高亮——原文 HTML 转义后，把每个 ref 的
[start_index, start_index+char_len) 区间包一层带背景色的 span（色值一律取
theme.TOKENS，无裸色值）；打开后滚动并选中第一处出处。
"""

from __future__ import annotations

import html
from typing import Any, Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import theme

#: 高亮底色令牌（出处区间）；边框令牌用于选中态。
_HIGHLIGHT_BG = "color_warning_subtle"
_HIGHLIGHT_BORDER = "color_warning"


class SourceQuoteDialog(QDialog):
    """住院诊疗过程原文 + 出处区间高亮。

    ``records_text`` 为原文全文（切块不变量保证 start_index 对得上）；
    ``refs`` 为出处 dict 列表（record_id/para_no/start_index/char_len/quote）。
    """

    def __init__(
        self,
        records_text: str,
        refs: Sequence[dict[str, Any]],
        title: str = "病历原文 · 出处高亮",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        tokens = theme.tokens()
        self.setObjectName("SourceQuoteDialog")
        self.setWindowTitle(title)
        self.resize(720, 560)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            int(tokens["space_4"].rstrip("px")),
            int(tokens["space_4"].rstrip("px")),
            int(tokens["space_4"].rstrip("px")),
            int(tokens["space_4"].rstrip("px")),
        )
        layout.setSpacing(int(tokens["space_2"].rstrip("px")))

        self.summary_label = QLabel(self._summary_text(refs))
        self.summary_label.setStyleSheet(
            f"color: {tokens['color_text_secondary']}; "
            f"font-size: {tokens['font_size_xs']};"
        )
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.text_view = QTextEdit()
        self.text_view.setReadOnly(True)
        self.text_view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        #: 渲染后的富文本（span 高亮 + 令牌色值）；测试与审计直接对它断言。
        self.rendered_html = self._render_highlighted(records_text, refs, tokens)
        self.text_view.setHtml(self.rendered_html)
        layout.addWidget(self.text_view, stretch=1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close_button = QPushButton("关闭")
        close_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        close_button.clicked.connect(self.accept)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self._select_first_ref(records_text, refs)
        self._fade_in()

    def _fade_in(self) -> None:
        """动效落点三：对话框出场（时长取 duration_3 令牌档；
        reduced motion 时归零=等价降级，直接显示不做动画）。"""
        from PySide6.QtCore import QPropertyAnimation
        from PySide6.QtWidgets import QGraphicsOpacityEffect

        duration = theme.motion_duration("duration_3")
        self.fade_duration_ms = duration
        if duration <= 0:
            return
        effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", self)
        animation.setDuration(duration)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.start()
        self._fade_animation = animation  # 持有引用，动画对象不被回收

    # ------------------------------------------------------------------ 渲染

    @staticmethod
    def _summary_text(refs: Sequence[dict[str, Any]]) -> str:
        if not refs:
            return "该条结论无原文出处（条款型或出处缺失）：不进提交集、不可确认。"
        parts = [
            f"{ref.get('record_id', '')} 第 {ref.get('para_no', '')} 段 "
            f"start_index={ref.get('start_index', '')}（{ref.get('char_len', '')} 字）"
            for ref in refs
        ]
        return f"出处 {len(refs)} 处，已高亮：" + "；".join(parts)

    @staticmethod
    def _render_highlighted(
        records_text: str,
        refs: Sequence[dict[str, Any]],
        tokens: dict[str, str],
    ) -> str:
        """原文转义后按 ref 区间切段插入高亮 span（区间不重叠时逐段拼）。"""
        spans: list[tuple[int, int]] = []
        for ref in refs:
            try:
                start = int(ref.get("start_index", 0))
                length = int(ref.get("char_len", 0))
            except (TypeError, ValueError):
                continue
            if length <= 0 or start < 0 or start + length > len(records_text):
                continue  # 越界出处不高亮（guard 已作废的不会走到这里）
            spans.append((start, start + length))
        spans.sort()
        # 合并重叠区间，避免嵌套 span。
        merged: list[tuple[int, int]] = []
        for start, end in spans:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))

        highlight_style = (
            f"background-color: {tokens[_HIGHLIGHT_BG]}; "
            f"border: {tokens['size_hairline']} solid {tokens[_HIGHLIGHT_BORDER]};"
        )
        pieces: list[str] = []
        cursor = 0
        for start, end in merged:
            pieces.append(html.escape(records_text[cursor:start]))
            pieces.append(
                f'<span style="{highlight_style}">'
                f"{html.escape(records_text[start:end])}</span>"
            )
            cursor = end
        pieces.append(html.escape(records_text[cursor:]))
        mono = tokens["font_family_mono"]
        return (
            f'<div style="white-space: pre-wrap; font-family: {mono}; '
            f'font-size: {tokens["font_size_sm"]}; line-height: {tokens["line_height_body"]};">'
            + "".join(pieces)
            + "</div>"
        )

    def _select_first_ref(self, records_text: str, refs: Sequence[dict[str, Any]]) -> None:
        """打开即选中第一处出处：滚动定位 + 选区高亮（QTextCursor）。

        文档纯文本层与 records_text 逐字符一致（HTML 实体在文档层已解码），
        因此 start_index/char_len 可直接用于定位选区。
        """
        for ref in refs:
            try:
                start = int(ref.get("start_index", 0))
                length = int(ref.get("char_len", 0))
            except (TypeError, ValueError):
                continue
            if length <= 0 or start >= len(records_text):
                continue
            end = min(start + length, len(records_text))
            cursor = QTextCursor(self.text_view.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            self.text_view.setTextCursor(cursor)
            self.text_view.ensureCursorVisible()
            break


__all__ = ["SourceQuoteDialog"]
