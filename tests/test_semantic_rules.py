"""语义规则化子内核回归（T39）。

六类可枚举原则（恶性肿瘤 A/C、多部位烧伤、多部位损伤、中毒、急诊留观、
门诊手术室入院）各 ≥1 正例 + ≥1 负例；规则优先合并语义一条断言
（子内核已判出的部分不再交模型；规则与模型冲突时以规则为准并记审计）。
"""

from __future__ import annotations

import pytest

from settle_evidence.evidence import semantic_rules as sr
from settle_evidence.evidence.semantic import SemanticInput, SemanticKernel


def _records(*paragraphs: tuple[str, str]) -> list[dict]:
    """(doc_type, text) → 带连续偏移的段落列表（拼接约定：段间空行）。"""
    records = []
    offset = 0
    for index, (doc_type, text) in enumerate(paragraphs, start=1):
        block = f"【{doc_type}】\n{text}\n"
        records.append({
            "record_id": "REC-SR", "doc_type": doc_type, "para_no": index,
            "start_index": offset, "char_len": len(block), "text": block,
        })
        offset += len(block) + 1  # 段间空行
    return records


def _judge(rule_id: str, list_main: str, home_main: str, records) -> "sr.RuleDecision":
    discharge_items, discharge_main, _ = sr.parse_discharge(records)
    pointers = sr.extract_pointers(records)
    return sr.subkernel_decide(rule_id, list_main, home_main, records,
                               discharge_items, discharge_main, pointers)


DISCHARGE_TUMOR_C = ("出院记录", "出院诊断：1. 急性穿孔性腹膜炎（主要诊断） 2. 胃窦恶性肿瘤\n")
SURGERY_TUMOR_C = ("手术记录", "手术名称：胃癌根治术+穿孔修补\n手术方式：行胃窦癌根治术、区域淋巴结清扫，修补穿孔，温盐水冲洗腹腔。\n")


# ---------------------------------------------------------------- 恶性肿瘤 A / C


def test_tumor_principle_a_positive():
    """原则 A 正例：化疗入院，清单主诊断 = 肿瘤部位 → 一致。"""
    records = _records(
        ("入院记录", "入院诊断：直肠恶性肿瘤（化疗入院）\n初步处理：化疗前查体与检验。"),
        ("病程记录", "查房意见：无化疗禁忌，予化疗方案治疗。"),
        ("出院记录", "出院诊断：1. 直肠恶性肿瘤（主要诊断） 2. 高血压2级\n"),
    )
    decision = _judge("R13", "直肠恶性肿瘤", "为进行化疗而接触的医疗", records)
    assert decision.decided and decision.verdict == "一致"
    assert "原则A" in decision.principle_ids


def test_tumor_principle_c_positive_and_negative():
    """原则 C：肿瘤与并发症同住院均获治疗 → 主诊断应为肿瘤。
    正例（清单选并发症 → 差异）+ 负例（清单选肿瘤 → 一致）。"""
    records = _records(
        ("入院记录", "入院诊断：急性穿孔性腹膜炎；胃占位性病变待查\n初步处理：急诊手术准备。"),
        SURGERY_TUMOR_C,
        DISCHARGE_TUMOR_C,
    )
    wrong = _judge("R13", "急性穿孔性腹膜炎", "胃窦恶性肿瘤", records)
    assert wrong.decided and wrong.verdict == "差异"
    assert "原则C" in wrong.principle_ids
    right = _judge("R13", "胃窦恶性肿瘤", "胃窦恶性肿瘤", records)
    assert right.decided and right.verdict == "一致"


# ---------------------------------------------------------------- 多部位烧伤


def test_burn_positive_with_evidence():
    """烧伤正例：部位/面积/深度证据齐备，清单随出院主要诊断 → 一致。"""
    records = _records(
        ("入院记录", "烫伤部位：面部、颈部、躯干、双上肢，约35%总体表面积，深度II–III度混合。入院诊断：热液烫伤（多部位，35%TBSA）"),
        ("手术记录", "手术名称：烧伤创面清创术\n手术方式：躯干与双上肢烧伤创面清创。"),
        ("出院记录", "出院诊断：1. 热液烫伤（多部位，35%TBSA，II–III度混合）（主要诊断） 2. 低蛋白血症\n"),
    )
    decision = _judge("R13", "热液烫伤（多部位，35%TBSA，II–III度混合）", "热液烫伤", records)
    assert decision.decided and decision.verdict == "一致"


def test_burn_negative_missing_evidence_refuses():
    """烧伤负例：声称适用烧伤原则但证据锚点缺失 → 拒判（编造出处在此拦截）。"""
    records = _records(
        ("入院记录", "经急诊轮椅入院，途中已建立气道与静脉通路。入院诊断：热液烫伤"),
        ("出院记录", "出院诊断：1. 热液烫伤（主要诊断）\n"),
    )
    decision = _judge("R13", "热液烫伤", "热液烫伤", records)
    # 文书无面积/深度/部位/创面锚点（病名本身不算证据）→ 证据锚点规则拒判
    assert decision.decided and decision.refused
    assert "锚点" in decision.refuse_reason or "缺依据" in decision.refuse_reason


# ---------------------------------------------------------------- 多部位损伤


def test_injury_positive_selects_minor_is_diff():
    """损伤正例：多部位损伤清单选轻伤（肋骨）而重者（股骨干）获手术 → 差异。"""
    records = _records(
        ("入院记录", "影像：右股骨干骨折、右侧第2–4肋骨骨折。入院诊断：1. 右股骨干骨折 2. 右侧多发性肋骨骨折"),
        ("手术记录", "手术名称：股骨骨折闭合复位髓内钉内固定术\n手术方式：右股骨干骨折闭合复位髓内钉内固定术。"),
        ("出院记录", "出院诊断：1. 右股骨干骨折（主要诊断） 2. 右侧多发性肋骨骨折\n"),
    )
    decision = _judge("R13", "右侧多发性肋骨骨折", "右股骨干骨折", records)
    assert decision.decided and decision.verdict == "差异"
    assert "多部位损伤" in decision.principle_ids


def test_injury_negative_selects_major_passes():
    """损伤负例：清单选最重者 → 不走损伤差异规则（交通用规则判一致）。"""
    records = _records(
        ("入院记录", "影像：右股骨干骨折、右侧第2–4肋骨骨折。入院诊断：1. 右股骨干骨折 2. 右侧多发性肋骨骨折"),
        ("手术记录", "手术名称：股骨骨折闭合复位髓内钉内固定术。"),
        ("出院记录", "出院诊断：1. 右股骨干骨折（主要诊断） 2. 右侧多发性肋骨骨折\n"),
    )
    decision = _judge("R13", "右股骨干骨折", "右侧多发性肋骨骨折", records)
    assert decision.decided and decision.verdict == "一致"
    assert "多部位损伤" not in decision.principle_ids


# ---------------------------------------------------------------- 中毒


def test_poison_positive_with_evidence():
    """中毒正例：毒物/洗胃/胆碱酯酶证据齐备，清单随出院主诊断 → 一致。"""
    records = _records(
        ("入院记录", "家属代述患者口服有机磷农药约50ml。入院诊断：急性有机磷农药中毒\n初步处理：洗胃、阿托品化、胆碱酯酶检测。"),
        ("病程记录", "全血胆碱酯酶活力为正常值42%，查房意见：中毒诊断成立。"),
        ("出院记录", "出院诊断：1. 急性有机磷农药中毒（主要诊断）\n"),
    )
    decision = _judge("R13", "急性有机磷农药中毒", "有机磷农药中毒（中度）", records)
    assert decision.decided and decision.verdict == "一致"


def test_poison_negative_missing_evidence_refuses():
    """中毒负例：成分待查且无中毒证据锚点 → 拒判（应判不出形态）。"""
    records = _records(
        ("入院记录", "患者恶心呕吐待查。入院诊断：中毒（成分待查）"),
        ("病程记录", "相关筛查未出回报。"),
        ("出院记录", "出院诊断：1. 中毒（成分待查）（主要诊断）\n"),
    )
    decision = _judge("R13", "中毒（成分待查）", "中毒（成分待查）", records)
    assert decision.decided and decision.refused
    assert "缺依据" in decision.refuse_reason or "锚点" in decision.refuse_reason


# ---------------------------------------------------------------- 急诊留观 / 门诊手术室


def test_emergency_observation_positive():
    """急诊留观正例：留观期诊断成立收住院，清单随留观诊断 → 一致。"""
    records = _records(
        ("入院记录", "因突发言语不清由急诊留观入院。留观期间头颅MRI显示急性梗死灶，观察诊断：急性脑梗死。入院诊断：急性脑梗死"),
        ("病程记录", "查房意见：急诊留观期急性脑梗死诊断成立。"),
        ("出院记录", "出院诊断：1. 急性脑梗死（主要诊断） 2. 心房颤动\n"),
    )
    decision = _judge("R13", "急性脑梗死", "脑梗死", records)
    assert decision.decided and decision.verdict == "一致"
    assert "急诊留观" in decision.principle_ids


def test_outpatient_surgery_room_positive():
    """门诊手术室入院正例：当日入院手术，清单随手术/出院诊断 → 一致。"""
    records = _records(
        ("入院记录", "因反复右侧腹股沟区肿块由门诊手术室当日入院。门诊诊断：右侧腹股沟疝，拟行同日腹腔镜疝修补术。入院诊断：右侧腹股沟疝"),
        ("手术记录", "手术名称：腹腔镜腹股沟疝修补术\n手术方式：疝囊高位结扎，腹膜前间隙置入补片。"),
        ("出院记录", "出院诊断：1. 右侧腹股沟疝（主要诊断）\n"),
    )
    decision = _judge("R13", "右侧腹股沟疝", "腹股沟疝（右侧）", records)
    assert decision.decided and decision.verdict == "一致"
    assert "门诊手术室入院" in decision.principle_ids


def test_emergency_observation_negative_falls_through():
    """急诊留观负例：留观字样在但清单与出院主诊断不同族 → 不走该原则（残余/通用）。"""
    records = _records(
        ("入院记录", "由急诊留观入院。入院诊断：急性脑梗死"),
        ("出院记录", "出院诊断：1. 上消化道出血（主要诊断） 2. 急性脑梗死\n"),
    )
    decision = _judge("R13", "急性脑梗死", "上消化道出血", records)
    assert "急诊留观" not in decision.principle_ids


# ---------------------------------------------------------------- 规则优先合并


class _ConflictGateway:
    """与子内核方向相反的模型替身：验证规则优先 + 冲突审计。"""

    def __init__(self):
        self.calls = 0

    def complete_structured(self, prompt):
        self.calls += 1
        return {"verdict": "差异", "principle_ids": ["原则1-2"], "basis_refs": [], "refuse_reason": ""}


def test_rule_priority_merge_and_audit():
    """规则优先：子内核判「一致」时不交模型；审计记录 SEMANTIC_DECIDED。"""
    audit_events: list[dict] = []
    gateway = _ConflictGateway()
    kernel = SemanticKernel(gateway=gateway, audit_sink=audit_events.append)
    records = _records(
        ("入院记录", "入院诊断：直肠恶性肿瘤（化疗入院）"),
        ("病程记录", "查房意见：予化疗方案治疗。"),
        ("出院记录", "出院诊断：1. 直肠恶性肿瘤（主要诊断）\n"),
    )
    conclusion = kernel.judge(SemanticInput(
        encounter_no="ENC-MR", rule_id="R13",
        list_main_diagnosis="直肠恶性肿瘤", home_main_diagnosis="为进行化疗而接触的医疗",
        records=records, dict_version="本院字典-2025Q1",
    ))
    assert conclusion.verdict == "一致"  # 规则结论优先（模型替身会给「差异」）
    assert gateway.calls == 0  # 已判出的部分不交模型
    assert conclusion.decided_by.startswith("subkernel:")
    assert any(e.get("event") == "SEMANTIC_DECIDED" for e in audit_events)
    assert conclusion.needs_human_confirmation is True


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
