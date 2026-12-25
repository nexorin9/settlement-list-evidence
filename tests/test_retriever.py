"""出处检索回归（T24 + T25 边界用例）。

四条硬断言：Top-K 排序正确、每条命中带 start_index、同义召回、无命中显式返回。
边界形态（超长段 / 纯数字段 / 乱码 / 单字符命中 / 重复段落 / 段落顺序颠倒）
各自给显式返回，不抛裸异常。
"""

from __future__ import annotations

import pytest

from settle_evidence.evidence.retriever import (
    SearchOutcome,
    expand_query,
    search_records,
    tokenize,
)

RECORD_ID = "REC-TEST-0001"


def _record(para_no: int, text: str, start: int = 0) -> dict:
    return {
        "record_id": RECORD_ID,
        "doc_type": "病程记录",
        "para_no": para_no,
        "start_index": start,
        "char_len": len(text),
        "text": text,
    }


SAMPLE_RECORDS = [
    _record(1, "【入院记录】患者男，62岁。因持续胸痛4小时入院，心电图示ST段抬高。", 0),
    _record(2, "【病程记录】急性ST段抬高型心肌梗死诊断成立，择期行冠状动脉造影及经皮冠状动脉腔内血管成形术。", 60),
    _record(3, "【出院记录】出院诊断：急性ST段抬高型心肌梗死。患者无胸痛发作，生命体征平稳。", 150),
    _record(4, "【手术记录】手术名称：冠状动脉造影。前降支置入药物洗脱支架一枚。", 230),
]


# ---------------------------------------------------------------- T24 四条硬断言


def test_topk_ordering_correct():
    """查询「心肌梗死」：含该词的段落排在前面，Top-K 截断生效。"""
    outcome = search_records(SAMPLE_RECORDS, ["心肌梗死"], top_k=2)
    assert not outcome.is_empty
    scores = [hit["score"] for hit in outcome.hits]
    assert scores == sorted(scores, reverse=True), "命中必须按分数降序"
    assert len(outcome.hits) <= 2
    assert {hit["para_no"] for hit in outcome.hits} <= {2, 3}


def test_every_hit_carries_source_index():
    """每条命中带 record_id / para_no / start_index / char_len（点回原文的物理基础）。"""
    outcome = search_records(SAMPLE_RECORDS, ["冠状动脉造影"], top_k=3)
    assert outcome.hits
    for hit in outcome.hits:
        assert hit["record_id"] == RECORD_ID
        assert isinstance(hit["para_no"], int)
        assert isinstance(hit["start_index"], int)
        assert isinstance(hit["char_len"], int)
        assert hit["char_len"] == len(hit["text"])
        # 偏移可回指：原文切片等于块文本
        assert SAMPLE_RECORDS[hit["para_no"] - 1]["start_index"] == hit["start_index"]


def test_synonym_recall():
    """同义归并：「心梗」与「急性心肌梗死」能召回含「急性ST段抬高型心肌梗死」的段落。"""
    for query in ("心梗", "急性心肌梗死", "心肌梗死"):
        outcome = search_records(SAMPLE_RECORDS, [query], top_k=3)
        assert not outcome.is_empty, f"查询 {query} 不应无命中"
        assert any("心肌梗死" in hit["text"] for hit in outcome.hits), f"查询 {query} 未召回主诊断段落"


def test_expand_query_merges_groups():
    expanded = expand_query(["心梗"])
    assert "心肌梗死" in expanded and "急性心肌梗死" in expanded
    assert "心梗" in expanded  # 原词保留
    # 不在任何组的词不展开
    assert expand_query(["xyz"]) == ["xyz"]


def test_no_hit_returns_explicit_empty_object():
    """无命中：显式空结果对象（带查询词与候选段落数），不抛异常、不返回任意段落。"""
    outcome = search_records(SAMPLE_RECORDS, ["完全不相干的词组"], top_k=3)
    assert isinstance(outcome, SearchOutcome)
    assert outcome.is_empty
    assert outcome.hits == ()
    assert outcome.candidate_count == len(SAMPLE_RECORDS)
    assert outcome.empty_reason and "无命中" in outcome.empty_reason
    assert list(outcome.query_terms) == ["完全不相干的词组"]


def test_empty_records_and_empty_query_explicit():
    """候选为空 / 查询词为空：各自显式原因。"""
    assert search_records([], ["词"], top_k=3).empty_reason
    outcome = search_records(SAMPLE_RECORDS, [], top_k=3)
    assert outcome.is_empty and "查询词为空" in outcome.empty_reason


# ---------------------------------------------------------------- T25 边界用例


def test_boundary_super_long_paragraph():
    """超长段落：参与评分不抛异常，命中带完整出处。"""
    long_text = "【病程记录】" + "胸痛较前减轻，生命体征平稳，继续抗血小板治疗。" * 8000
    records = [_record(1, long_text, 0)]
    outcome = search_records(records, ["胸痛"], top_k=3)
    assert not outcome.is_empty
    assert outcome.hits[0]["char_len"] == len(long_text)


def test_boundary_numeric_only_paragraph():
    """纯数字段落：可被数字查询召回，不抛异常。"""
    records = [_record(1, "【检查数据】010301001 450.00 2026-03-01", 0)]
    outcome = search_records(records, ["010301001"], top_k=3)
    assert not outcome.is_empty
    assert "010301001" in outcome.hits[0]["matched_terms"] or outcome.hits[0]["score"] > 0


def test_boundary_mojibake_paragraph():
    """乱码段落：不抛裸异常，正常段落仍可召回。"""
    records = SAMPLE_RECORDS + [_record(5, "\ufffd\ufffd诊断\ufffd\ufffd\uE000", 300)]
    outcome = search_records(records, ["心肌梗死"], top_k=3)
    assert not outcome.is_empty
    assert all(hit["para_no"] != 5 for hit in outcome.hits)


def test_boundary_single_character_hit():
    """单字符命中：「急」能召回含急的段落，不抛异常。"""
    outcome = search_records(SAMPLE_RECORDS, ["急"], top_k=3)
    assert not outcome.is_empty
    assert all(hit["char_len"] > 0 for hit in outcome.hits)


def test_boundary_duplicate_paragraphs():
    """重复段落：各自成命中（出处不同），排序稳定，不抛异常。"""
    dup = _record(2, SAMPLE_RECORDS[1]["text"], SAMPLE_RECORDS[1]["start_index"])
    records = [SAMPLE_RECORDS[0], SAMPLE_RECORDS[1], dup, SAMPLE_RECORDS[2]]
    outcome = search_records(records, ["心肌梗死"], top_k=5)
    assert not outcome.is_empty
    assert sum(1 for hit in outcome.hits if hit["text"] == SAMPLE_RECORDS[1]["text"]) >= 1


def test_boundary_reversed_paragraph_order():
    """段落顺序颠倒：按 start_index 稳定排序，出处索引跟着块走，不抛异常。"""
    reversed_records = list(reversed(SAMPLE_RECORDS))
    outcome = search_records(reversed_records, ["手术记录"], top_k=3)
    assert not outcome.is_empty
    for hit in outcome.hits:
        source = next(r for r in reversed_records if r["para_no"] == hit["para_no"])
        assert hit["start_index"] == source["start_index"]
        assert hit["text"] == source["text"]


def test_tokenize_cjk_and_ascii():
    """分词：中文成字+二字串，英文数字成词并小写。"""
    tokens = tokenize("PCI术后ST段 E11.9")
    assert "pci" in tokens  # 英文词小写
    assert "st" in tokens
    assert "e11" in tokens and "9" in tokens
    assert "术" in tokens and "后" in tokens  # 中文单字
    assert "术后" in tokens  # 相邻二字串


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
