"""规则表登记回归（T9）。

三条硬断言 + 自检：

1. 每条硬规则都有依据字段（文件 + 文号 + 条款），依据缺失的标「经验推断」
   并进待确认清单；
2. R15 在待确认清单而不在硬规则集合；
3. 规则表自检无问题（decidable/operator/pending_reason 齐全、两表无交集）。
"""

from __future__ import annotations

import pytest

from settle_evidence.core.rules import (
    KIND_DETERMINISTIC,
    KIND_SEMANTIC,
    PENDING_RULES,
    RULES,
    deterministic_rules,
    get_pending,
    get_rule,
    hard_rule_ids,
    registry_self_check,
    semantic_rules,
)


def test_every_hard_rule_has_basis_fields():
    """每条硬规则的依据四件套（文件/文号/条款/算子）都非空。"""
    for rule in RULES.values():
        assert str(rule.basis_file).strip(), f"{rule.rule_id} 缺依据文件"
        assert str(rule.basis_doc_no).strip(), f"{rule.rule_id} 缺文号"
        assert str(rule.basis_clause).strip(), f"{rule.rule_id} 缺条款"
        assert str(rule.operator).strip(), f"{rule.rule_id} 缺判定算子"
        assert rule.basis and rule.basis != " ·  ", f"{rule.rule_id} 依据串为空"


def test_experience_inferred_rules_are_listed_as_pending():
    """依据不完整的规则（R12 章节级词表）标经验推断，细化部分进待确认清单。"""
    r12 = get_rule("R12")
    assert r12.experience_inferred is True
    p3 = get_pending("P3")
    assert p3 is not None and p3.experience_inferred is True
    assert "经验推断" in p3.pending_reason or "不伪装" in p3.pending_reason


def test_r15_is_pending_not_hard_rule():
    """R15 首页主诊断选择规则：判不了，在待确认清单、不在硬规则集合。"""
    assert "R15" not in RULES
    assert "R15" not in hard_rule_ids()
    r15 = get_pending("R15")
    assert r15 is not None
    assert r15.decidable is False
    assert "无权威原文" in r15.basis_file or "判不了" in r15.pending_reason
    # 待确认条目都写得出原因
    for rule in PENDING_RULES:
        assert rule.pending_reason.strip(), f"{rule.rule_id} 缺待确认原因"


def test_rule_kinds_and_coverage():
    """R1–R12 确定性、R13–R14 语义；待确认清单含 R15/P1/P2/P3/P4。"""
    assert {r.rule_id for r in deterministic_rules()} == {
        f"R{i}" for i in range(1, 13)
    }
    assert all(r.kind == KIND_DETERMINISTIC for r in deterministic_rules())
    assert {r.rule_id for r in semantic_rules()} == {"R13", "R14"}
    assert all(r.kind == KIND_SEMANTIC for r in semantic_rules())
    assert {r.rule_id for r in PENDING_RULES} == {"R15", "P1", "P2", "P3", "P4"}


def test_registry_self_check_clean():
    """规则表自检无问题。"""
    problems = registry_self_check()
    assert problems == [], f"规则表自检发现问题：{problems}"


def test_get_rule_unknown_raises():
    """未登记规则显式报错，不静默放行。"""
    with pytest.raises(KeyError):
        get_rule("R99")
    with pytest.raises(KeyError):
        get_rule("P1")  # 待确认条目不在硬规则表


def test_pending_rules_have_no_operator():
    """待确认条目不冒充可判定：算子为占位「—」或空。"""
    for rule in PENDING_RULES:
        assert rule.operator.strip() in ("", "—"), f"{rule.rule_id} 不应有判定算子"
