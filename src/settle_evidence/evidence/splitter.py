"""住院诊疗过程切块：每段带可点回原文的起点索引。

切块语义沿用长文分块的通用做法：分块携带 metadata，metadata 里带
`start_index`，使任意一块都能定位回原文的精确区间。本产品里这段区间
就是「依据在哪一段」的物理基础。

不变量：块的 text 必须等于原文对应切片（original[start:start+len] == text），
段间空白归前一段，因此所有块顺序拼接与原文逐字符相同。
"""

from __future__ import annotations

import re
from typing import Any

_DOC_TYPE_PATTERN = re.compile(r"^【(.+?)】")


def _content_spans(text: str) -> list[tuple[int, int]]:
    """找出每个内容段的 (起, 止) 区间（不含段间空白）。"""
    spans: list[tuple[int, int]] = []
    offset = 0
    cur_start: int | None = None
    cur_end = 0
    for line in text.splitlines(keepends=True):
        start = offset
        offset += len(line)
        if line.strip():
            if cur_start is None:
                cur_start = start
            cur_end = offset
        elif cur_start is not None:
            spans.append((cur_start, cur_end))
            cur_start = None
    if cur_start is not None:
        spans.append((cur_start, cur_end))
    return spans


def _doc_type_of(block: str) -> str:
    """段首若带【文书类型】则取之，否则归入住院诊疗过程。"""
    first_line = block.splitlines()[0] if block.splitlines() else ""
    match = _DOC_TYPE_PATTERN.match(first_line.strip())
    if not match:
        return "住院诊疗过程"
    return match.group(1).split("·")[0].strip() or "住院诊疗过程"


def split_records(text: str, record_id: str) -> list[dict[str, Any]]:
    """把一份住院诊疗过程文书切成段落索引。

    返回的每段含 record_id / doc_type / para_no / start_index / char_len / text。
    """
    spans = _content_spans(text)
    if not spans:
        return []

    records: list[dict[str, Any]] = []
    for index, (start, content_end) in enumerate(spans):
        # 段尾并入其后的空白分隔符，保证所有块拼接后与原文逐字符相同。
        end = spans[index + 1][0] if index + 1 < len(spans) else len(text)
        block = text[start:end]
        records.append(
            {
                "record_id": record_id,
                "doc_type": _doc_type_of(block),
                "para_no": index + 1,
                "start_index": start,
                "char_len": len(block),
                "text": block,
            }
        )
    return records


def verify_against_source(text: str, records: list[dict[str, Any]]) -> bool:
    """校验切块不变量：逐块切片等于原文，且拼接后与原文逐字符相同。"""
    for record in records:
        start = int(record["start_index"])
        length = int(record["char_len"])
        if text[start : start + length] != record["text"]:
            return False
    return "".join(str(record["text"]) for record in records) == text
