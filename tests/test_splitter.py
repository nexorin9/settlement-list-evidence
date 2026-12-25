"""段落切块与起点索引回归（T8）。

出处是本产品存在的理由：每条差异都要能点回原文段落。本文件锁死两件事：

1. **偏移对齐**：拼接所有块应与原文逐字符相同，start_index 精确指向原文起点，
   char_len 与块长一致（verify_against_source + 逐块切片断言）；
2. **边界形态显式返回**：超长段落 / 纯数字段落 / 空行 / 乱码段落 /
   单字符段落 / 空文书 / 无换行单段 → 各自给显式结果，不抛裸异常。
"""

from __future__ import annotations

import pytest

from settle_evidence.evidence.splitter import split_records, verify_against_source

RECORD_ID = "REC-TEST-0001"


def _assert_offsets(text: str, records: list[dict]) -> None:
    """逐块校验：text[start:start+len] == block.text，且拼接与原文逐字符相同。"""
    assert verify_against_source(text, records) is True
    for record in records:
        start = int(record["start_index"])
        length = int(record["char_len"])
        assert text[start : start + length] == record["text"]
        assert length == len(record["text"])
    # para_no 从 1 开始连续
    assert [r["para_no"] for r in records] == list(range(1, len(records) + 1))


def test_split_preserves_offsets_on_normal_document():
    text = (
        "【入院记录】\n患者男，62岁，因胸痛入院。\n\n"
        "【出院记录】\n出院诊断：急性心肌梗死。\n"
    )
    records = split_records(text, RECORD_ID)
    assert len(records) == 2
    assert records[0]["doc_type"] == "入院记录"
    assert records[1]["doc_type"] == "出院记录"
    assert all(r["record_id"] == RECORD_ID for r in records)
    _assert_offsets(text, records)


def test_super_long_paragraph_is_one_block_with_exact_offsets():
    """超长段落（10 万字）不切散、偏移精确。"""
    long_text = "【病程记录】\n" + "胸痛较前减轻，生命体征平稳。" * 12000
    records = split_records(long_text, RECORD_ID)
    assert len(records) == 1
    assert records[0]["start_index"] == 0
    assert records[0]["char_len"] == len(long_text)
    _assert_offsets(long_text, records)


def test_numeric_only_paragraph():
    """纯数字段落（如收费明细粘贴进文书）正常成块。"""
    text = "【检查数据】\n010301001 450.00 2026-03-01\n010301002 180.00 2026-03-02\n"
    records = split_records(text, RECORD_ID)
    assert len(records) == 1
    assert records[0]["text"].strip().startswith("【检查数据】")
    _assert_offsets(text, records)


def test_blank_lines_only_returns_empty_explicitly():
    """空行文书：显式返回空列表，不抛异常。"""
    assert split_records("", RECORD_ID) == []
    assert split_records("\n\n   \n\t\n", RECORD_ID) == []


def test_mojibake_paragraph_does_not_raise():
    """乱码段落（替换符/私用区字符）：成块且偏移对齐，不抛裸异常。"""
    text = "【出院记录】\n\ufffd\ufffd诊断\ufffd\ufffd\n私人用区\uE000\uE001编码\n"
    records = split_records(text, RECORD_ID)
    assert len(records) == 1
    _assert_offsets(text, records)


def test_single_character_paragraph():
    """单字符段落：char_len=1，偏移精确。"""
    text = "【标记】\n急\n"
    records = split_records(text, RECORD_ID)
    assert len(records) == 1
    assert records[0]["char_len"] == len(text)
    _assert_offsets(text, records)


def test_no_newline_single_paragraph():
    """无换行单段：整篇一块，start_index=0。"""
    text = "患者男62岁胸痛入院诊断急性心肌梗死行介入治疗"
    records = split_records(text, RECORD_ID)
    assert len(records) == 1
    assert records[0]["start_index"] == 0
    assert records[0]["char_len"] == len(text)
    _assert_offsets(text, records)


def test_multiple_paragraphs_offsets_chain():
    """多段文书：段间空行归前一段，拼接逐字符等于原文。"""
    text = "【入院记录】\n第一段内容。\n\n【病程记录】\n第二段内容。\n\n【出院记录】\n第三段内容。\n"
    records = split_records(text, RECORD_ID)
    assert len(records) == 3
    _assert_offsets(text, records)
    # 第二段的 start_index 指向原文中「【病程记录】」的位置
    assert text[records[1]["start_index"] :].startswith("【病程记录】")


def test_doc_type_defaults_for_unmarked_block():
    """无【文书类型】标记的块归入默认类型，不抛异常。"""
    text = "普通病程内容，无类型标记。\n"
    records = split_records(text, RECORD_ID)
    assert records[0]["doc_type"] == "住院诊疗过程"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
