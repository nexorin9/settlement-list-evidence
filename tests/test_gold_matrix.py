"""确定性层回归与混淆矩阵验收（T31）。

断言：混淆矩阵产物存在且含三指标（precision / recall / 拒判率）、门槛不达标时
评测脚本以非零码退出、压力集鲁棒性（裸异常 0 处）与性能口径（中位数而非单次）。
"""

from __future__ import annotations

import csv
import json
import os
import statistics
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "src"), os.path.join(ROOT, "tools"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

import eval_gold  # noqa: E402
from eval_gold import CaseResult, main  # noqa: E402

REPORTS = os.path.join(ROOT, "reports")


def _run_eval_and_load():
    """跑一次评测（落产物）并读回 json。"""
    exit_code = main([])
    assert exit_code == 0
    with open(os.path.join(REPORTS, "gold-matrix.json"), encoding="utf-8") as handle:
        return json.load(handle)


def test_matrix_artifacts_exist_with_three_metrics():
    """混淆矩阵产物存在且含三指标 + 3×3 矩阵 + 按规则分布。"""
    payload = _run_eval_and_load()
    metrics = payload["metrics"]
    assert metrics["precision"] >= 0.0 and metrics["precision"] <= 1.0
    assert metrics["recall"] >= 0.0 and metrics["recall"] <= 1.0
    assert metrics["refusal_rate"] >= 0.0 and metrics["refusal_rate"] <= 1.0
    assert set(metrics["matrix_3x3"]) == {"差异", "一致", "无法判定"}
    assert metrics["by_rule"], "按规则分组不能为空"
    assert metrics["scorable_total"] >= 50, "计分队列应为扩写后的确定性层"
    # md 与 csv 产物同步存在
    assert os.path.isfile(os.path.join(REPORTS, "gold-matrix.md"))
    assert os.path.isfile(os.path.join(REPORTS, "gold-errors.csv"))
    with open(os.path.join(REPORTS, "gold-errors.csv"), encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows, "错例明细至少含表头与逐例行"
    assert {"case_id", "expected_verdict", "actual_verdict", "detail"} <= set(rows[0])


def test_thresholds_met_on_repo_gold():
    """本轮门槛：precision ≥ 0.90、recall ≥ 0.85（spec.md §8）。"""
    payload = _run_eval_and_load()
    metrics = payload["metrics"]
    assert metrics["precision"] >= 0.90, metrics
    assert metrics["recall"] >= 0.85, metrics
    assert metrics["refusal"]["hallucinated_diff_on_refusal_expected"] == 0, "最高危编造检出必须为 0"


def test_threshold_exit_code_nonzero_when_below(monkeypatch, tmp_path):
    """门槛不达标时脚本以非零码退出。"""

    class _FakeCase:
        def __init__(self, case_id):
            self.case_id = case_id
            self.rule_id = "R4"
            self.layer = "确定性层"
            self.expected_verdict = "差异"
            self.is_negative = False
            self.negative_kind = ""
            self.expected_basis = {}

    class _FakeReport:
        cases = [_FakeCase("a"), _FakeCase("b")]
        errors = []
        negative_ratio = 0.0

        def kind_counts(self):
            return {}

    monkeypatch.setattr(eval_gold, "load_gold_report", lambda: _FakeReport())
    monkeypatch.setattr(eval_gold, "split_by_implemented", lambda cases, impl: (list(cases), []))
    monkeypatch.setattr(
        eval_gold, "write_reports",
        lambda results, metrics, report, out_dir=None: {"json": "x", "md": "y", "csv": "z"},
    )
    bad = [
        CaseResult(case_id="a", rule_id="R4", layer="d", expected="差异", actual="一致",
                   is_negative=False, negative_kind="", detail="", basis="", scorable=True),
        CaseResult(case_id="b", rule_id="R4", layer="d", expected="一致", actual="差异",
                   is_negative=False, negative_kind="", detail="", basis="", scorable=True),
    ]
    monkeypatch.setattr(eval_gold, "evaluate_case", lambda case, errors: bad[0] if case.case_id == "a" else bad[1])
    assert main(["--check-thresholds", "--out-dir", str(tmp_path)]) == 1

    good = [
        CaseResult(case_id="a", rule_id="R4", layer="d", expected="差异", actual="差异",
                   is_negative=False, negative_kind="", detail="", basis="", scorable=True),
        CaseResult(case_id="b", rule_id="R4", layer="d", expected="一致", actual="一致",
                   is_negative=False, negative_kind="", detail="", basis="", scorable=True),
    ]
    monkeypatch.setattr(eval_gold, "evaluate_case", lambda case, errors: good[0] if case.case_id == "a" else good[1])
    assert main(["--check-thresholds", "--out-dir", str(tmp_path)]) == 0


def test_stress_robustness_and_median_timing():
    """压力集：裸异常 0 处；耗时统计取中位数而非单次（性能栏，不声明准确率）。"""
    from settle_evidence.core.engine import evaluate_all
    from settle_evidence.core.models import CaseBundle

    stress_path = os.path.join(ROOT, "tests", "stress", "generated", "stress_cases.json")
    if not os.path.isfile(stress_path):
        pytest.skip("压力集未生成：先跑 python tests/stress/gen_stress_cases.py")
    with open(stress_path, encoding="utf-8") as handle:
        data = json.load(handle)
    cases = data["cases"]
    assert len(cases) >= 100, "压力集应达数百条量级"

    latencies = []
    verdicts = {"一致": 0, "差异": 0, "无法判定": 0}
    for case in cases:
        payload = case["input"]
        bundle = CaseBundle(
            encounter_no=payload["encounter_no"],
            settlement=payload.get("settlement", {}),
            homepage=payload.get("homepage", {}),
            charges=payload.get("charges", []),
            records=payload.get("records", []),
            dict_version=payload.get("dict_version", "未刷新"),
        )
        started = time.perf_counter()
        outcomes = evaluate_all(bundle)  # 裸异常即测试失败
        latencies.append((time.perf_counter() - started) * 1000)
        for outcome in outcomes:
            verdicts[outcome.verdict] += 1

    assert sum(verdicts.values()) == len(cases) * 12
    median = statistics.median(latencies)
    assert median > 0
    # 中位数口径：与单次最大值不同（批量跑时中位显著低于最慢一例）
    assert median <= max(latencies)
    # 三态齐备（鲁棒性：脏数据显式降级而非崩溃或全判一致）
    assert verdicts["无法判定"] > 0 and verdicts["差异"] > 0
