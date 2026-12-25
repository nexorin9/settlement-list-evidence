"""benchmark 验收测试（T57）。

覆盖四块：

1. 耗时统计口径正确：构造已知延迟序列断言取**中位数**而非单次/均值；
2. benchmark 产物字段齐全：generated_at / latency_ms 四统计 / recall_vs_gold /
   baseline_comparison.source；
3. 金标准召回口径：复用 eval_gold 计分队列口径，recall 达项目门槛（≥0.85）；
4. 断网/无合成数据时的降级路径：显式标注，不假绿、不抛裸异常。

测试替身（tmp 落盘路径、monkeypatch 合成批路径）只进 tests/。
"""

from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
for path in (TOOLS, os.path.join(ROOT, "src"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

import benchmark as benchmark_mod  # noqa: E402


# ---------------------------------------------------------------- 1. 耗时统计口径


def test_latency_stats_uses_median_not_single_or_mean():
    """已知延迟序列：median 是中位数，不是单次值也不是均值。"""
    values = [10.0, 20.0, 30.0, 1000.0]
    stats = benchmark_mod.latency_stats(values)
    assert stats["median"] == 25.0  # (20+30)/2；均值是 265，单次最大是 1000
    assert stats["median"] != max(values)
    assert stats["min"] == 10.0
    assert stats["max"] == 1000.0
    # p95 最近秩法：ceil(0.95*4)-1 = 3 → 1000
    assert stats["p95"] == 1000.0


def test_latency_stats_odd_length_and_empty():
    """奇数长度取中间值；空序列显式返回 None 统计（不抛裸异常）。"""
    stats = benchmark_mod.latency_stats([5.0, 1.0, 9.0, 3.0, 7.0])
    assert stats["median"] == 5.0
    empty = benchmark_mod.latency_stats([])
    assert empty == {"median": None, "p95": None, "min": None, "max": None}


# ---------------------------------------------------------------- 2. 产物字段齐全


def _run_benchmark_into(tmp_path, extra_args=()):
    out_path = tmp_path / "benchmark.json"
    verdicts_dir = tmp_path / "verdicts"
    argv = [
        "--out", str(out_path),
        "--verdicts-dir", str(verdicts_dir),
        "--repeats", "1",
        *extra_args,
    ]
    exit_code = benchmark_mod.main(argv)
    assert exit_code == 0
    with open(out_path, encoding="utf-8") as handle:
        return json.load(handle)


def test_benchmark_artifact_fields_complete(tmp_path):
    """产物字段齐全：generated_at / latency_ms 四统计 / recall / baseline.source。"""
    report = _run_benchmark_into(tmp_path, extra_args=["--no-synthea"])

    assert report["generated_at"]
    assert report["n_cases"] == 51  # case_001 + 50 例金标准确定性层
    assert report["repeats_per_case"] == 1

    latency = report["latency_ms"]
    for key in ("median", "p95", "min", "max"):
        assert isinstance(latency[key], (int, float)), f"latency_ms.{key} 缺失或非数值"
    assert latency["median"] > 0
    assert latency["min"] <= latency["median"] <= latency["max"]
    assert len(latency["per_case"]) == 51

    sample_entries = [entry for entry in latency["per_case"] if entry["case_id"] == "sample:case_001"]
    assert sample_entries and sample_entries[0]["batch"] == "sample_case"
    assert sample_entries[0]["median_ms"] > 0

    recall = report["recall_vs_gold"]
    assert "recall" in recall and "precision" in recall
    assert recall["scorable_total"] == 50
    assert report["batches"]["synthea"] == 0

    baseline = report["baseline_comparison"]
    assert baseline["manual_minutes_range"] == [20, 40]
    assert baseline["source"], "基线来源必须显式写明（立项研究 status_quo 口径）"
    assert "无真人计时抽样" in baseline["source"]
    assert baseline["sample_size"] == 0
    assert "未实连/未抽样" in baseline["sample_note"]
    assert baseline["steps_saved"]
    assert baseline["product_minutes_median"] >= 0

    assert report["synthea_batch"]["included"] is False
    assert "不参与" in report["synthea_batch"]["note"]


def test_benchmark_recall_meets_project_threshold(tmp_path):
    """金标准差异召回达项目门槛（spec.md §8：recall ≥ 0.85）。"""
    report = _run_benchmark_into(tmp_path, extra_args=["--no-synthea"])
    recall = report["recall_vs_gold"]["recall"]
    assert recall >= 0.85, f"召回 {recall} 低于门槛 0.85"
    # 口径注明复用 eval_gold，数字可与 reports/gold-matrix.json 对照。
    assert "eval_gold" in report["recall_vs_gold"]["口径"]


# ---------------------------------------------------------------- 4. 降级路径


def test_benchmark_synthea_missing_degrades_with_explicit_note(tmp_path, monkeypatch):
    """无合成数据：降级路径显式标注「降级：无合成数据」，不假绿。"""
    monkeypatch.setattr(benchmark_mod, "SYNTHEA_CASES_PATH", str(tmp_path / "no_such_cases.json"))
    report = benchmark_mod.run_benchmark(repeats=1, include_synthea=True, verdicts_dir=str(tmp_path / "v"))
    assert report["synthea_batch"]["included"] is False
    assert report["synthea_batch"]["n_cases"] == 0
    assert "降级" in report["synthea_batch"]["note"]
    assert "无合成数据" in report["synthea_batch"]["note"]


def test_benchmark_no_synthea_flag_note(tmp_path):
    """--no-synthea：合成批不参与计时，说明写进产物。"""
    report = _run_benchmark_into(tmp_path, extra_args=["--no-synthea"])
    assert report["synthea_batch"]["included"] is False
    assert report["synthea_batch"]["note"] == "--no-synthea：合成批不参与计时"


def test_benchmark_rejects_bad_repeats(tmp_path):
    """--repeats < 1 显式报错退出（退出码 2），不静默跑单次。"""
    exit_code = benchmark_mod.main(
        ["--out", str(tmp_path / "b.json"), "--repeats", "0"]
    )
    assert exit_code == 2