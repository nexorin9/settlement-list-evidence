"""确定性规则 R5–R7 回归（T27）。

R5 离院方式联动 / R6 金额勾稽（容差 0.01 元，decimal）/ R7 14 类费用求和 ⊆ 合计。
金额比较一律 decimal + 容差，测试覆盖「恰好等于容差边界」。
"""

from __future__ import annotations

from engine_support import charge_row, make_bundle
from settle_evidence.core.engine import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
    evaluate_rule,
)
from settle_evidence.core.rules import get_rule


# ---------------------------------------------------------------- R5


def test_r5_positive_no_linkage_for_discharge_1():
    assert evaluate_rule(make_bundle(), "R5").verdict == VERDICT_PASS


def test_r5_negative_transfer_without_institution():
    """gold-det-imp-003 / hw-005 形态：离院方式=2 而拟接收机构为空 → 差异。"""
    bundle = make_bundle(settlement={"离院方式": "2", "拟接收机构名称": ""})
    outcome = evaluate_rule(bundle, "R5")
    assert outcome.verdict == VERDICT_FAIL
    assert "拟接收机构名称为空" in outcome.detail
    assert "拟接收机构名称" in outcome.missing_fields
    rule = get_rule("R5")
    assert "33(2)(3)" in rule.basis_doc_no


def test_r5_negative_discharge_3_without_institution():
    bundle = make_bundle(settlement={"离院方式": "3", "拟接收机构名称": ""})
    assert evaluate_rule(bundle, "R5").verdict == VERDICT_FAIL


def test_r5_boundary_with_institution_filled():
    bundle = make_bundle(settlement={"离院方式": "2", "拟接收机构名称": "某康复医院"})
    assert evaluate_rule(bundle, "R5").verdict == VERDICT_PASS


def test_r5_boundary_empty_discharge_method_is_undecidable():
    bundle = make_bundle(settlement={"离院方式": ""})
    outcome = evaluate_rule(bundle, "R5")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert "离院方式" in outcome.missing_fields


# ---------------------------------------------------------------- R6

RECONCILED = {
    "金额合计": "10000.00",
    "医保统筹基金支付": "7000.00",
    "补充医疗保险支付": "1000.00",
    "医疗救助支付": "500.00",
    "个人负担": "1500.00",
    "其他支付": "300.00",
    "个人支付": "1200.00",
}


def test_r6_positive_both_equations_hold():
    bundle = make_bundle(settlement=RECONCILED)
    outcome = evaluate_rule(bundle, "R6")
    assert outcome.verdict == VERDICT_PASS
    assert len(outcome.extras["已校验等式"]) == 2
    rule = get_rule("R6")
    assert "勾稽关系" in rule.basis_doc_no or "勾稽" in rule.basis_clause


def test_r6_negative_equation_broken():
    broken = dict(RECONCILED)
    broken["医保统筹基金支付"] = "6000.00"  # 分项之和 9000 ≠ 合计 10000
    outcome = evaluate_rule(make_bundle(settlement=broken), "R6")
    assert outcome.verdict == VERDICT_FAIL
    assert "金额勾稽不等" in outcome.detail


def test_r6_boundary_exactly_tolerance_passes():
    """边界：差恰好 0.01 元（容差内）→ 一致。"""
    at_edge = dict(RECONCILED)
    at_edge["医保统筹基金支付"] = "7000.01"  # 分项之和 10000.01，差 0.01
    assert evaluate_rule(make_bundle(settlement=at_edge), "R6").verdict == VERDICT_PASS


def test_r6_boundary_one_cent_over_fails():
    """边界：差 0.02 元（超容差）→ 差异。"""
    over = dict(RECONCILED)
    over["医保统筹基金支付"] = "7000.02"  # 分项之和 10000.02，差 0.02
    outcome = evaluate_rule(make_bundle(settlement=over), "R6")
    assert outcome.verdict == VERDICT_FAIL
    assert "金额勾稽不等" in outcome.detail


def test_r6_missing_components_is_undecidable():
    """基底只有合计与统筹 → 勾稽等式凑不齐 → 无法判定（缺字段），列出缺项。"""
    outcome = evaluate_rule(make_bundle(), "R6")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert "补充医疗保险支付" in outcome.missing_fields
    assert "个人负担" in outcome.missing_fields


def test_r6_invalid_amount_does_not_raise():
    invalid = dict(RECONCILED)
    invalid["医疗救助支付"] = "五十元"
    outcome = evaluate_rule(make_bundle(settlement=invalid), "R6")
    # 非法值不参与等式；等式一仍可用其余字段判定？——医疗救助缺失 → 等式一不可判；
    # 等式二（个人负担=其他+个人）字段齐全可判且成立 → 整体一致 + 显式警告。
    assert outcome.verdict in (VERDICT_PASS, VERDICT_UNKNOWN)
    assert outcome.extras.get("警告") or outcome.missing_fields


# ---------------------------------------------------------------- R7


def test_r7_positive_sum_within_total():
    bundle = make_bundle(
        settlement={"金额合计": "10000.00"},
        charges=[charge_row(), charge_row(name="西药费", amount="200.00", category="西药费")],
    )
    outcome = evaluate_rule(bundle, "R7")
    assert outcome.verdict == VERDICT_PASS
    assert outcome.extras["14类费用求和"] == "300.00"


def test_r7_negative_sum_exceeds_total():
    bundle = make_bundle(
        settlement={"金额合计": "100.00"},
        charges=[charge_row(amount="200.00")],
    )
    outcome = evaluate_rule(bundle, "R7")
    assert outcome.verdict == VERDICT_FAIL
    assert "超出金额合计" in outcome.detail


def test_r7_boundary_exactly_tolerance_passes():
    """边界：求和 = 合计 + 0.01（容差内）→ 一致；+0.02 → 差异。"""
    within = make_bundle(
        settlement={"金额合计": "299.99"},
        charges=[charge_row(amount="300.00")],
    )
    assert evaluate_rule(within, "R7").verdict == VERDICT_PASS

    over = make_bundle(
        settlement={"金额合计": "299.98"},
        charges=[charge_row(amount="300.00")],
    )
    assert evaluate_rule(over, "R7").verdict == VERDICT_FAIL


def test_r7_unclassifiable_category_reported_not_swallowed():
    """费用类别不在 14 类清单 → 显式报告且不计入求和（不静默）。"""
    bundle = make_bundle(
        settlement={"金额合计": "10000.00"},
        charges=[
            charge_row(amount="100.00"),
            charge_row(name="自费特需项目", amount="9999.00", category="自费项目"),
        ],
    )
    outcome = evaluate_rule(bundle, "R7")
    assert outcome.verdict == VERDICT_PASS  # 14 类和 100 ⊆ 10000
    assert "自费项目" in outcome.extras["无法归类的费用类别"]
    assert outcome.extras["14类费用求和"] == "100.00"


def test_r7_missing_total_is_undecidable():
    bundle = make_bundle(settlement={"金额合计": ""}, charges=[charge_row()])
    outcome = evaluate_rule(bundle, "R7")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert "金额合计" in outcome.missing_fields


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
