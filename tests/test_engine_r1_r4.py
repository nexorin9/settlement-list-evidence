"""确定性规则 R1–R4 回归（T26）。

每条规则 ≥1 正例 + ≥1 负例 + ≥1 边界例；失败结论带 rule_id 与依据条款
（依据条款经规则表登记，此处断言 rule_id 与登记表 basis 可对应）。
"""

from __future__ import annotations

import pytest

from engine_support import make_bundle, surgery_entry
from settle_evidence.core.engine import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
    evaluate_rule,
)
from settle_evidence.core.rules import get_rule


def assert_basis_registered(rule_id: str, doc_no_fragment: str) -> None:
    """失败结论的依据可回溯到规则表登记（文件 + 文号 + 条款）。"""
    rule = get_rule(rule_id)
    assert doc_no_fragment in rule.basis_doc_no, f"{rule_id} 依据文号缺 {doc_no_fragment}"
    assert rule.basis_clause.strip()
    assert rule.basis_file.strip()


# ---------------------------------------------------------------- R1


def test_r1_positive_all_names_and_codes_filled():
    bundle = make_bundle()
    outcome = evaluate_rule(bundle, "R1")
    assert outcome.verdict == VERDICT_PASS
    assert outcome.rule_id == "R1"


def test_r1_negative_diagnosis_missing_code():
    bundle = make_bundle(settlement={
        "出院诊断条目": [
            {"诊断类别": "出院诊断", "名称": "急性心肌梗死", "代码": "", "是否主诊断": "是"},
        ],
        "主诊断条目": [
            {"诊断类别": "出院诊断", "名称": "急性心肌梗死", "代码": "", "是否主诊断": "是"},
        ],
    })
    outcome = evaluate_rule(bundle, "R1")
    assert outcome.verdict == VERDICT_FAIL
    assert "缺代码" in outcome.detail
    assert_basis_registered("R1", "34 号")


def test_r1_boundary_surgery_code_without_name_and_homepage_pair():
    """边界：手术条目只填代码（gold-det-hw-004 形态）+ 首页主诊断只填名称。"""
    bundle = make_bundle(
        settlement={"手术操作条目": [surgery_entry(name="", code="47.09", main="是")]},
        homepage={"主诊断": {"名称": "急性心肌梗死", "代码": ""}},
    )
    outcome = evaluate_rule(bundle, "R1")
    assert outcome.verdict == VERDICT_FAIL
    assert "手术操作" in outcome.detail and "首页主诊断" in outcome.detail
    assert outcome.extras["违规条数"] == 2


# ---------------------------------------------------------------- R2


def test_r2_positive_with_unique_main_surgery():
    bundle = make_bundle(settlement={
        "手术操作条目": [
            surgery_entry(main="是"),
            surgery_entry(name="心内电生理检查", code="880000", main=""),
        ],
    })
    outcome = evaluate_rule(bundle, "R2")
    assert outcome.verdict == VERDICT_PASS
    assert outcome.rule_id == "R2"


def test_r2_negative_missing_main_surgery_marker():
    """gold-det-imp-002 形态：手术条目非空但无主手术操作标记 → 差异（字段缺失）。"""
    bundle = make_bundle(settlement={
        "手术操作条目": [
            surgery_entry(main=""),
            surgery_entry(name="阑尾切除术", code="470900", main=""),
        ],
    })
    outcome = evaluate_rule(bundle, "R2")
    assert outcome.verdict == VERDICT_FAIL
    assert "主手术操作缺失" in outcome.detail
    assert "手术操作条目.是否主手术操作" in outcome.missing_fields
    assert_basis_registered("R2", "(七)")


def test_r2_negative_two_main_surgery_markers():
    bundle = make_bundle(settlement={
        "手术操作条目": [surgery_entry(main="是"), surgery_entry(name="另一术式", code="470900", main="是")],
    })
    outcome = evaluate_rule(bundle, "R2")
    assert outcome.verdict == VERDICT_FAIL
    assert "不唯一" in outcome.detail


def test_r2_negative_required_field_empty():
    """住院必填字段空缺（离院方式）→ 差异并列出缺哪项。"""
    bundle = make_bundle(settlement={"离院方式": ""})
    outcome = evaluate_rule(bundle, "R2")
    assert outcome.verdict == VERDICT_FAIL
    assert "离院方式" in outcome.missing_fields


def test_r2_boundary_should_be_empty_but_filled():
    """边界：离院方式=1（非 2/3）却填了拟接收机构 → 差异（无则空项）。"""
    filled = make_bundle(settlement={"拟接收机构名称": "某康复医院"})
    assert evaluate_rule(filled, "R2").verdict == VERDICT_FAIL

    transfer = make_bundle(settlement={"离院方式": "2", "拟接收机构名称": "某康复医院"})
    assert evaluate_rule(transfer, "R2").verdict == VERDICT_PASS


def test_r2_boundary_outpatient_basis_skips_inpatient_required():
    """边界：门诊慢特病口径不要求住院日期（gold-det-imp-008 形态）。"""
    bundle = make_bundle(settlement={
        "住院医疗类型": "",
        "门诊慢特病诊疗信息": "已填",
        "住院诊疗信息": "",
        "入院日期": "",
        "出院日期": "",
    })
    outcome = evaluate_rule(bundle, "R2")
    assert outcome.verdict == VERDICT_PASS


# ---------------------------------------------------------------- R3


def test_r3_positive_inpatient_sections_exclusive():
    bundle = make_bundle()  # 住院医疗类型=1，住院占用、门诊未占
    outcome = evaluate_rule(bundle, "R3")
    assert outcome.verdict == VERDICT_PASS
    assert_basis_registered("R3", "(九)")


def test_r3_positive_outpatient_basis():
    """gold-det-imp-008 形态：门诊慢特病已填、住院诊疗信息为空 → 一致。"""
    bundle = make_bundle(settlement={
        "住院医疗类型": "",
        "门诊慢特病诊疗信息": "已填",
        "住院诊疗信息": "",
        "入院日期": "",
        "出院日期": "",
    })
    assert evaluate_rule(bundle, "R3").verdict == VERDICT_PASS


def test_r3_negative_inpatient_type_but_no_inpatient_info():
    bundle = make_bundle(settlement={
        "住院医疗类型": "1",
        "出院诊断条目": [],
        "主诊断条目": [],
    })
    outcome = evaluate_rule(bundle, "R3")
    assert outcome.verdict == VERDICT_FAIL
    assert "住院诊疗信息为空" in outcome.detail


def test_r3_negative_both_sections_filled():
    bundle = make_bundle(settlement={"门诊慢特病诊疗信息": "已填", "住院诊疗信息": "已填"})
    outcome = evaluate_rule(bundle, "R3")
    assert outcome.verdict == VERDICT_FAIL
    assert "同时被填" in outcome.detail


def test_r3_boundary_no_markers_at_all_is_undecidable():
    """边界：类型与分区标记全缺 → 无法判定（缺字段），不猜口径。"""
    bundle = make_bundle(settlement={
        "住院医疗类型": None,
        "出院诊断条目": [],
        "主诊断条目": [],
    })
    bundle.settlement.pop("住院医疗类型", None)
    outcome = evaluate_rule(bundle, "R3")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert outcome.missing_fields


# ---------------------------------------------------------------- R4


def test_r4_positive_unique_main_despite_many_diagnoses():
    """gold-det-hw-001 形态：4 条出院诊断但主诊断唯一 → 一致（易误报负样本）。"""
    bundle = make_bundle()
    outcome = evaluate_rule(bundle, "R4")
    assert outcome.verdict == VERDICT_PASS
    assert outcome.extras["主诊断条目计数"] == 1
    assert_basis_registered("R4", "11(1)")


def test_r4_negative_two_main_diagnoses():
    """gold-det-imp-001 形态：两条主诊断 → 差异。"""
    bundle = make_bundle(settlement={
        "主诊断条目": [
            {"诊断类别": "出院诊断", "名称": "急性ST段抬高型心肌梗死", "代码": "I21000", "是否主诊断": "是"},
            {"诊断类别": "出院诊断", "名称": "急性前壁心肌梗死", "代码": "I21002", "是否主诊断": "是"},
        ],
    })
    outcome = evaluate_rule(bundle, "R4")
    assert outcome.verdict == VERDICT_FAIL
    assert outcome.extras["主诊断条目计数"] == 2
    assert "急性前壁心肌梗死" in outcome.detail


def test_r4_boundary_zero_main_diagnoses():
    bundle = make_bundle(settlement={"主诊断条目": []})
    outcome = evaluate_rule(bundle, "R4")
    assert outcome.verdict == VERDICT_FAIL
    assert "主诊断缺失" in outcome.detail


def test_r4_boundary_derive_from_diagnosis_entries_when_key_missing():
    """边界：无「主诊断条目」键时从出院诊断条目显式标记派生，不改写入参。"""
    bundle = make_bundle(settlement={"主诊断条目": None})
    bundle.settlement.pop("主诊断条目", None)
    outcome = evaluate_rule(bundle, "R4")
    assert outcome.verdict == VERDICT_PASS  # 基底恰有 1 条「是」
    assert "主诊断条目" not in bundle.settlement  # 判定未改写入参


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
