"""规则边界、容差与「判不了」清单回归（T30）。

四条硬语义：

1. 缺字段降级：判定输入缺失 → 「无法判定（缺字段）」并列出缺项，
   不计入失败也不计入通过；
2. 空值域与无法归一：显式提示，不抛裸异常、不静默兜底；
3. 「判不了」清单（R15/P1–P4）不出结论，只进报告；语义规则（R13/R14）
   确定性引擎不判；
4. 非法值域 / 异常输入一律降级为显式结论，绝不抛裸异常。
"""

from __future__ import annotations

import pytest

from engine_support import make_bundle
from settle_evidence.core.engine import (
    IMPLEMENTED_RULES,
    PendingRuleError,
    RuleOutcome,
    SemanticRuleError,
    VERDICT_UNKNOWN,
    evaluate_all,
    evaluate_rule,
)
from settle_evidence.core.rules import PENDING_RULES, RULES


def test_missing_field_degrades_to_unknown_not_fail():
    """R6 勾稽字段缺失 → 无法判定 + 缺项清单；passed 为 None（三态）。"""
    outcome = evaluate_rule(make_bundle(), "R6")
    assert outcome.passed is None
    assert outcome.verdict == VERDICT_UNKNOWN
    assert outcome.missing_fields  # 列出缺了哪些判定输入
    assert "无法判定（缺字段）" in outcome.detail


def test_empty_value_range_explicit_message():
    """R8 值域为空 → 显式「该字段本例为空，无法判定」。"""
    bundle = make_bundle(settlement={"重症监护病房类型": ""})
    outcome = evaluate_rule(bundle, "R8")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert "为空" in outcome.detail


def test_pending_rules_never_produce_verdicts():
    """判不了清单：R15/P1–P4 抛 PendingRuleError，不出结论、不进提交集。"""
    bundle = make_bundle()
    for rule in PENDING_RULES:
        with pytest.raises(PendingRuleError):
            evaluate_rule(bundle, rule.rule_id)
        assert rule.rule_id not in RULES


def test_semantic_rules_rejected_by_deterministic_engine():
    """R13/R14 是语义规则：确定性引擎显式拒绝，由语义内核负责。"""
    bundle = make_bundle()
    for rule_id in ("R13", "R14"):
        with pytest.raises(SemanticRuleError):
            evaluate_rule(bundle, rule_id)


def test_unknown_rule_raises_instead_of_silent_skip():
    with pytest.raises(KeyError):
        evaluate_rule(make_bundle(), "R99")


def test_dict_lookup_exception_does_not_propagate():
    """字典查询抛异常 → 捕获并降级为仅位结构判定 + 显式警告，不抛裸异常。"""

    def broken_lookup(code: str, domain: str):
        raise ConnectionError("字典服务不可达")

    bundle = make_bundle()
    outcome = evaluate_rule(bundle, "R9", dict_lookup=broken_lookup)
    assert outcome.verdict != "差异"  # 位结构合法 → 不因字典异常而误判
    assert any("字典查询" in warning for warning in outcome.extras.get("警告", []))


def test_garbage_inputs_never_raise_raw_exceptions():
    """空壳/非法输入：evaluate_all 对全部已实现规则都给出显式结论，不抛裸异常。"""
    bundle = make_bundle(
        settlement={},
        homepage={},
        charges=[{"项目码": None, "名称": None, "金额": "不是数", "发生日期": "乱码", "费用类别": None}],
        dict_version="未刷新",
    )
    outcomes = evaluate_all(bundle)
    assert len(outcomes) == len(IMPLEMENTED_RULES)
    for outcome in outcomes:
        assert isinstance(outcome, RuleOutcome)
        assert outcome.verdict in ("一致", "差异", "无法判定")
        assert outcome.rule_id in IMPLEMENTED_RULES


def test_undecidable_does_not_block_other_rules():
    """「无法判定」的规则不阻断其余规则：evaluate_all 全量跑完。"""
    bundle = make_bundle(settlement={"重症监护病房类型": ""})  # R8 无法判定
    outcomes = {o.rule_id: o for o in evaluate_all(bundle)}
    assert outcomes["R8"].verdict == VERDICT_UNKNOWN
    assert outcomes["R4"].verdict == "一致"  # 其余规则照常出结论


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
