"""语义层评测回归（T41）。

三条硬断言：三指标产物存在且齐全、门槛不达标脚本以非零码退出、
拒判率单独字段存在（拒绝把拒判计入召回）。另锁合并端到端矩阵产物。
"""

from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "src"), os.path.join(ROOT, "tools"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

import eval_gold  # noqa: E402
from eval_gold import (  # noqa: E402
    PRECISION_THRESHOLD,
    RECALL_THRESHOLD,
    main,
)

SEMANTIC_REPORT = os.path.join(ROOT, "reports", "gold-matrix-semantic.json")
COMBINED_REPORT = os.path.join(ROOT, "reports", "gold-matrix-combined.json")


def test_semantic_artifacts_exist_and_complete():
    """三指标产物存在且齐全：precision / recall / 拒判率 + 拒判构成 + 按规则分布。"""
    exit_code = main(["--layer", "semantic"])
    assert exit_code == 0
    assert os.path.isfile(SEMANTIC_REPORT)
    with open(SEMANTIC_REPORT, encoding="utf-8") as handle:
        payload = json.load(handle)
    metrics = payload["metrics"]
    assert 0.0 <= metrics["precision"] <= 1.0
    assert 0.0 <= metrics["recall"] <= 1.0
    assert 0.0 <= metrics["refusal_rate"] <= 1.0
    assert "refusal_composition" in metrics
    assert "by_rule" in metrics and set(metrics["by_rule"]) == {"R13", "R14"}
    assert metrics["high_risk_total"] >= 1  # 最高危组单独计数
    assert payload["high_risk_note"]  # 单独报告的口径写明
    assert metrics["scorable_total"] >= 19


def test_threshold_exit_code_nonzero_when_below(monkeypatch, tmp_path):
    """门槛不达标时脚本以非零码退出；达标时 0。"""
    good_metrics = {
        "scorable_total": 19, "high_risk_total": 3,
        "precision": 1.0, "recall": 1.0, "refusal_rate": 0.3,
        "refusal_composition": {"依据冲突": 4}, "miss_attribution": {},
        "naive_baseline_v1": {"precision": 0.3, "recall": 1.0, "refusal_rate": 0.0, "note": "x"},
        "by_rule": {"R13": {"total": 10, "hit": 10, "error": 0}, "R14": {"total": 9, "hit": 9, "error": 0}},
        "refusal": {"expected_refusal_total": 6, "actual_refusal_total": 6, "correct_refusal": 6},
    }
    bad_metrics = dict(good_metrics, precision=0.5)

    monkeypatch.setattr(eval_gold, "load_gold_report",
                        lambda: type("R", (), {"cases": [], "errors": [], "negative_ratio": 0.0,
                                               "kind_counts": staticmethod(lambda: {})})())
    monkeypatch.setattr(eval_gold, "write_semantic_reports",
                        lambda rows, metrics, report, out_dir=None: {"json": "x"})
    monkeypatch.setattr(eval_gold, "evaluate_semantic_cases",
                        lambda report: ([], bad_metrics))
    assert main(["--layer", "semantic", "--check-thresholds"]) == 1

    monkeypatch.setattr(eval_gold, "evaluate_semantic_cases",
                        lambda report: ([], good_metrics))
    assert main(["--layer", "semantic", "--check-thresholds"]) == 0


def test_refusal_rate_is_separate_field():
    """拒判率单独字段存在，且拒判不计入召回分母（构造样例验证口径）。"""
    report = eval_gold.load_gold_report()
    _rows, metrics = eval_gold.evaluate_semantic_cases(report)
    assert "refusal_rate" in metrics
    assert metrics["refusal_rate"] == pytest.approx(
        metrics["refusal"]["actual_refusal_total"] / metrics["scorable_total"], abs=1e-3
    )
    # recall 分母 = 期望差异总数（拒判样例不在其中）
    expected_diff = sum(
        1 for r in _rows if r["scorable"] and r["expected"] == "差异"
    )
    actual_diff_hits = sum(
        1 for r in _rows if r["scorable"] and r["expected"] == "差异" and r["actual"] == "差异"
    )
    if expected_diff:
        assert metrics["recall"] == pytest.approx(actual_diff_hits / expected_diff, abs=1e-3)


def test_combined_matrix_artifact():
    """与确定性层合并的端到端矩阵产物存在且含分层指标。"""
    exit_code = main(["--layer", "all"])
    assert exit_code == 0
    assert os.path.isfile(COMBINED_REPORT)
    with open(COMBINED_REPORT, encoding="utf-8") as handle:
        payload = json.load(handle)
    metrics = payload["metrics"]
    assert metrics["scorable_total"] >= 50 + 19
    assert "by_layer" in metrics
    assert set(metrics["by_layer"]) == {"确定性层", "语义层"}
    assert 0.0 <= metrics["precision"] <= 1.0 and 0.0 <= metrics["recall"] <= 1.0
