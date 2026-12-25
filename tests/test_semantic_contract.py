"""语义判定内核契约回归（T12）。

三条硬断言：输出字段完整性、必须带引用段落 id、拒判路径可用。
另锁：提示契约逐条列出说明一原则、模型只提议（需人工确认恒真）、
子内核已判出的部分不再交模型（规则优先）。
"""

from __future__ import annotations

import pytest

from settle_evidence.evidence.semantic import (
    PRINCIPLE_CONTRACT,
    REFUSAL_SEMANTICS,
    SemanticConclusion,
    SemanticInput,
    SemanticKernel,
)

# 最小三件套文书（入院/手术或病程/出院），偏移按拼接约定人工给出。
_RECORDS = [
    {
        "record_id": "REC-SC-0001", "doc_type": "入院记录", "para_no": 1,
        "start_index": 0, "char_len": 30,
        "text": "【入院记录】\n入院诊断：直肠恶性肿瘤（化疗入院）\n",
    },
    {
        "record_id": "REC-SC-0001", "doc_type": "病程记录", "para_no": 2,
        "start_index": 32, "char_len": 24,
        "text": "【病程记录】\n查房意见：予化疗方案治疗\n",
    },
    {
        "record_id": "REC-SC-0001", "doc_type": "出院记录", "para_no": 3,
        "start_index": 58, "char_len": 30,
        "text": "【出院记录】\n出院诊断：1. 直肠恶性肿瘤（主要诊断）\n",
    },
]


def _input(rule_id: str = "R13", list_main: str = "直肠恶性肿瘤",
           home_main: str = "直肠恶性肿瘤", records=None) -> SemanticInput:
    return SemanticInput(
        encounter_no="ENC-SC-0001-01", rule_id=rule_id,
        list_main_diagnosis=list_main, home_main_diagnosis=home_main,
        records=records if records is not None else _RECORDS,
        dict_version="本院字典-2025Q1",
    )


class _ExplodingGateway:
    """被调用即失败的网关：验证子内核已判出的部分不再交模型。"""

    def complete_structured(self, prompt):
        raise AssertionError("子内核已判出，不应调用模型")


def test_conclusion_fields_complete():
    """输出字段完整性：结论/引用段落/依据原则/需人工确认/拒判标记齐全。"""
    conclusion = SemanticKernel(gateway=None).judge(_input())
    assert isinstance(conclusion, SemanticConclusion)
    assert conclusion.rule_id == "R13"
    assert conclusion.verdict in ("一致", "差异", None)
    assert isinstance(conclusion.refused, bool)
    assert isinstance(conclusion.refuse_reason, str)
    assert isinstance(conclusion.principle_ids, tuple)
    assert isinstance(conclusion.basis_refs, tuple)
    assert conclusion.needs_human_confirmation is True  # 模型只提议，确认门在提交侧
    assert conclusion.decided_by.startswith("subkernel:")
    # 引擎结论与 schema 枚举对齐
    assert conclusion.engine_verdict in ("一致", "差异", "无法判定")
    assert conclusion.to_dict()["needs_human_confirmation"] is True


def test_basis_refs_carry_paragraph_ids():
    """必须带引用段落 id：判定引用的段落落 BasisRef 五字段且可点回原文。"""
    conclusion = SemanticKernel(gateway=None).judge(_input())
    assert conclusion.basis_refs, "判定必须带引用段落"
    for ref in conclusion.basis_refs:
        assert ref.record_id == "REC-SC-0001"
        assert ref.para_no in (1, 2, 3)
        source = _RECORDS[ref.para_no - 1]
        assert ref.start_index == source["start_index"]
        assert ref.char_len == source["char_len"]
        assert ref.quote == source["text"].strip()


def test_refusal_paths_available():
    """拒判路径可用：缺出院记录 / 依据冲突 / 模型不可达残余，各自显式拒判给理由。"""
    kernel = SemanticKernel(gateway=None)

    # 1. 缺出院记录 → 拒判（原文缺依据）
    no_discharge = [r for r in _RECORDS if r["doc_type"] != "出院记录"]
    conclusion = kernel.judge(_input(records=no_discharge))
    assert conclusion.refused is True
    assert conclusion.engine_verdict == "无法判定"
    assert "出院记录" in conclusion.refuse_reason

    # 2. 依据冲突 → 拒判（不得强行二选一），两处出处都列出
    conflict_records = [
        {"record_id": "REC-CF", "doc_type": "病程记录", "para_no": 1,
         "start_index": 0, "char_len": 20, "text": "【病程记录】\n查房意见：按急性前壁心肌梗死收治\n"},
        {"record_id": "REC-CF", "doc_type": "出院记录", "para_no": 2,
         "start_index": 22, "char_len": 30,
         "text": "【出院记录】\n出院诊断：1. 急性ST段抬高型心肌梗死（主要诊断）\n"},
    ]
    conclusion = kernel.judge(_input(rule_id="R13", list_main="急性前壁心肌梗死",
                                     home_main="急性ST段抬高型心肌梗死", records=conflict_records))
    assert conclusion.refused is True
    assert "冲突" in conclusion.refuse_reason
    assert len(conclusion.basis_refs) >= 1  # 冲突出处可点回

    # 3. 模型不可达残余 → 标「待人工判读」+ 保留段落索引
    ambiguous_records = [
        {"record_id": "REC-AM", "doc_type": "入院记录", "para_no": 1,
         "start_index": 0, "char_len": 20, "text": "【入院记录】\n入院诊断：某病\n"},
        {"record_id": "REC-AM", "doc_type": "出院记录", "para_no": 2,
         "start_index": 22, "char_len": 34,
         "text": "【出院记录】\n出院诊断：1. 另一病（主要诊断） 2. 某病\n"},
    ]
    conclusion = kernel.judge(_input(rule_id="R13", list_main="某病",
                                     home_main="另一病", records=ambiguous_records))
    assert conclusion.refused is True
    assert conclusion.decided_by == "degrade:MODEL_UNREACHABLE"
    assert "待人工判读" in conclusion.refuse_reason


def test_prompt_contract_lists_principles_and_forbids_impression():
    """提示契约：逐条列出说明一原则清单，要求引用段落 id、不得凭印象、拒判语义齐备。"""
    prompt = SemanticKernel(gateway=None).build_prompt(_input())
    listed = {pid for pid, _ in PRINCIPLE_CONTRACT}
    for principle_id in listed:
        assert principle_id in prompt, f"提示缺原则 {principle_id}"
    assert {"原则1-2", "恶性肿瘤A", "恶性肿瘤C", "多部位烧伤", "多部位损伤",
            "中毒", "急诊留观", "门诊手术室入院"} <= listed
    assert "不得凭印象" in prompt
    assert "record_id" in prompt and "start_index" in prompt  # 引用段落 id 要求
    for semantics in REFUSAL_SEMANTICS:
        assert semantics.split("（")[0] in prompt  # 拒判语义逐条在提示里


def test_subkernel_decision_skips_model():
    """规则优先：子内核已判出的部分不再交模型（网关被调用即失败）。"""
    conclusion = SemanticKernel(gateway=_ExplodingGateway()).judge(_input())
    assert conclusion.verdict == "一致"
    assert conclusion.decided_by.startswith("subkernel:")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
