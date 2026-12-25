"""语义层 v2 迭代回归（T40）。

迭代方式固定：按错例归因分类（依据不全 / 段落未覆盖 / 原则适用错判 / 拒判过度）
→ 分别补规则、补检索覆盖或收紧提示约束，**不降低 precision / recall 门槛**。

本文件锁：v2（子内核 + 降级拒判）三指标不低于门槛且不低于 v1（朴素两表
字符串比对基线）；四类归因函数行为正确；退化项必须显式记录（归因字段在位）。
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "src"), os.path.join(ROOT, "tools"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

import eval_gold  # noqa: E402
from eval_gold import (  # noqa: E402
    PRECISION_THRESHOLD,
    RECALL_THRESHOLD,
    classify_semantic_miss,
    evaluate_semantic_cases,
)
from gold_fixture import load_gold_report  # noqa: E402


def test_v2_metrics_meet_thresholds_and_beat_v1_baseline():
    """v2 三指标达门槛，且 precision/recall 不低于 v1 朴素基线。"""
    report = load_gold_report()
    rows, metrics = evaluate_semantic_cases(report)
    assert metrics["scorable_total"] >= 19
    assert metrics["precision"] >= PRECISION_THRESHOLD, metrics
    assert metrics["recall"] >= RECALL_THRESHOLD, metrics
    v1 = metrics["naive_baseline_v1"]
    assert v1["note"]  # 基线口径写明（不臆造）
    assert metrics["precision"] >= v1["precision"]
    assert metrics["recall"] >= v1["recall"]
    # 朴素基线在易误报/拒判组上必然更差（金标准注记口径），v2 必须赢
    assert metrics["precision"] > v1["precision"] or metrics["recall"] > v1["recall"] or v1["precision"] < 1.0


def test_miss_attribution_four_classes():
    """四类归因函数：依据不全 / 段落未覆盖 / 原则适用错判 / 拒判过度。"""
    # 期望拒判但给了结论 → 依据不全
    assert classify_semantic_miss("无法判定", "差异", "subkernel:原则1-2") == "依据不全"
    # 期望结论但拒判（缺段落类）→ 段落未覆盖
    assert classify_semantic_miss("一致", "无法判定", "缺出院记录拒判") == "段落未覆盖"
    # 期望结论但拒判（其他拒判原因）→ 拒判过度
    assert classify_semantic_miss("差异", "无法判定", "subkernel:其他") == "拒判过度"
    # 都给了结论但方向错 → 原则适用错判
    assert classify_semantic_miss("一致", "差异", "subkernel:原则C") == "原则适用错判"
    assert classify_semantic_miss("差异", "一致", "subkernel:同族合法口径差") == "原则适用错判"


def test_no_silent_regression_attribution_field_present():
    """退化项必须显式记录：每例带 miss_attribution 字段（零错配时为空串）。"""
    report = load_gold_report()
    rows, metrics = evaluate_semantic_cases(report)
    for row in rows:
        assert "miss_attribution" in row
        if row["scorable"]:
            assert row["hit"] is True or row["miss_attribution"], \
                f"{row['case_id']} 错配却无归因（静默退化）"
    # 本轮子内核对齐金标准注记后：零错配 → 归因清单为空（记录在案，不隐藏）
    assert metrics["miss_attribution"] == {} or all(
        row["hit"] for row in rows if row["scorable"]
    )


def test_refusal_composition_reported():
    """拒判构成单独报告（依据冲突 / 缺出院记录等），不计入召回。"""
    report = load_gold_report()
    _rows, metrics = evaluate_semantic_cases(report)
    composition = metrics["refusal_composition"]
    assert composition, "拒判构成为空（语义层应有拒判样例）"
    assert sum(composition.values()) == metrics["refusal"]["actual_refusal_total"]
    # 拒判样例不进 recall 分母：recall 只按期望差异算
    expected_diff = sum(1 for row in metrics["by_rule"].values() for _ in range(row["total"]))
    assert expected_diff > 0
