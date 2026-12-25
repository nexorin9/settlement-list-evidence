"""出处强校验回归（T33）。

四条硬断言 + 最高危组语义：

1. 三元组命中通过（record_id + para_no + start_index 落在已检索段落）；
2. id 不存在作废（已检索段落中无该 id，留痕两侧 id）；
3. start_index 越界作废；
4. 跨段 start_index 作废（落在另一段落区间内视为命中失败）；
5. 引文核验：声称的引文不被原文支持 → 作废（金标准负样本最高危组）；
6. 语义结论（requires_source=True）空出处作废；条款型空出处有效。
"""

from __future__ import annotations

import pytest

from settle_evidence.core.models import BasisRef, EvidenceVerdict
from settle_evidence.evidence.basis_guard import GuardResult, guard_verdict

# 已检索段落集合（取证链 search_records 回填的形态）。
SEARCHED = [
    {
        "record_id": "REC-G-0001", "doc_type": "出院记录", "para_no": 4,
        "start_index": 444, "char_len": 20, "text": "出院诊断：急性心肌梗死。\n",
    },
    {
        "record_id": "REC-G-0001", "doc_type": "入院记录", "para_no": 1,
        "start_index": 0, "char_len": 12, "text": "患者男，62岁入院。\n",
    },
    {
        "record_id": "REC-G-0002", "doc_type": "手术记录", "para_no": 3,
        "start_index": 100, "char_len": 10, "text": "行冠状动脉造影术。\n",
    },
]


def _verdict(refs: list[BasisRef], rule_id: str = "R14") -> EvidenceVerdict:
    return EvidenceVerdict(
        field="出院诊断.主要诊断",
        list_value="急性心肌梗死",
        home_value="急性前壁心肌梗死",
        verdict="差异",
        basis_refs=tuple(refs),
        dict_version="本院字典-2025Q1",
        rule_id=rule_id,
    )


def _ref(record_id: str = "REC-G-0001", para_no: int = 4,
         start_index: int = 444, char_len: int = 20,
         quote: str = "出院诊断：急性心肌梗死。\n") -> BasisRef:
    return BasisRef(
        record_id=record_id, para_no=para_no,
        start_index=start_index, char_len=char_len, quote=quote,
    )


def test_triple_hit_passes():
    """三元组命中：record_id+para_no 存在且区间落在段落内、引文逐字相符 → 有效。"""
    result = guard_verdict(_verdict([_ref()]), SEARCHED)
    assert result.valid is True
    assert result.verdict is not None
    assert result.checked_refs == 1
    assert result.audit["event"] == "BASIS_GUARD_PASS"


def test_unknown_record_id_rejected_with_both_sides_audited():
    """id 不存在作废：审计同时留「已检索段落 id」与「模型声称 id」。"""
    result = guard_verdict(_verdict([_ref(record_id="REC-FAKE-9999")]), SEARCHED)
    assert result.valid is False
    assert result.verdict is None  # 作废不塞半成品
    assert "REC-FAKE-9999" in result.reason
    checks = result.audit["checks"]
    assert checks[0]["claimed"]["record_id"] == "REC-FAKE-9999"
    assert ("REC-G-0001", 4) in checks[0]["searched_ids"]  # 已检索侧留痕


def test_start_index_out_of_range_rejected():
    """start_index 越界（超出段落区间）作废。"""
    result = guard_verdict(_verdict([_ref(start_index=999, char_len=5)]), SEARCHED)
    assert result.valid is False
    assert "越出" in result.reason or "区间" in result.reason


def test_start_index_lands_in_other_paragraph_rejected():
    """跨段：start_index 落在另一段落区间内 → 视为命中失败（不猜）。"""
    # 声称 REC-G-0001#4，但 start_index=100 落在 REC-G-0002#3 的区间 [100,110)
    result = guard_verdict(_verdict([_ref(start_index=100, char_len=5)]), SEARCHED)
    assert result.valid is False
    checks = result.audit["checks"]
    assert checks[0].get("lands_in_other_paragraph") == [("REC-G-0002", 3)]


def test_fabricated_quote_rejected():
    """最高危组：区间命中但引文不被原文支持 → 作废（声称有出处、原文不支持）。"""
    fabricated = _ref(quote="出院诊断：晚期肿瘤转移。\n")  # 原文里没有这句
    result = guard_verdict(_verdict([fabricated]), SEARCHED)
    assert result.valid is False
    assert "引文核验失败" in result.reason


def test_substring_quote_within_paragraph_passes():
    """段内子区间引用：quote 是段落文本子串 → 有效。"""
    sub = _ref(start_index=449, char_len=5, quote="心肌梗死")
    result = guard_verdict(_verdict([sub]), SEARCHED)
    assert result.valid is True


def test_semantic_conclusion_without_refs_rejected():
    """语义结论（R13/R14）空出处作废；条款型空出处有效。"""
    semantic = _verdict([], rule_id="R14")
    result = guard_verdict(semantic, SEARCHED, requires_source=True)
    assert result.valid is False
    assert "无出处" in result.reason

    clause = _verdict([], rule_id="R4")
    ok = guard_verdict(clause, SEARCHED, requires_source=False)
    assert ok.valid is True
    assert "条款型" in ok.reason


def test_audit_sink_receives_events():
    """审计回调：通过与作废都落事件（T36/T51 接审计链）。"""
    events: list[tuple[str, dict]] = []
    sink = lambda event, payload: events.append((event, payload))  # noqa: E731
    guard_verdict(_verdict([_ref()]), SEARCHED, audit_sink=sink)
    guard_verdict(_verdict([_ref(record_id="REC-FAKE")]), SEARCHED, audit_sink=sink)
    assert [event for event, _ in events] == ["BASIS_GUARD_PASS", "BASIS_GUARD_REJECT"]


def test_multi_ref_one_failure_rejects_whole():
    """多条出处中任一条命中不到 → 整条作废（不计入判定、不进提交集）。"""
    refs = [_ref(), _ref(record_id="REC-G-0002", para_no=3, start_index=100,
                         char_len=10, quote="行冠状动脉造影术。\n")]
    mixed = [_ref(), _ref(record_id="REC-Ghost", para_no=9, start_index=0, char_len=1)]
    assert guard_verdict(_verdict(refs), SEARCHED).valid is True
    assert guard_verdict(_verdict(mixed), SEARCHED).valid is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
