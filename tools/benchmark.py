"""benchmark：本产品端到端耗时 vs 人工两表对读基线（T57）。

在同一批案例上测：

- **耗时**：每例跑「load（如适用）+ run_chain + write_verdicts_csv」全链路，
  毫秒级，每例重复若干次取**中位数**（不取单次），批级再汇总 median/p95/min/max；
- **差异召回**：相对金标准（`tests/gold/deterministic.json`），口径与
  `tools/eval_gold.py` 一致（计分队列 = 已实现判定算子的确定性层样例；
  语义层与待确认清单不计分）——直接复用 eval_gold 的 `evaluate_case` /
  `compute_metrics`，保证数字可对照 `reports/gold-matrix.json`。

案例批 = `tests/samples/case_001`（file_drop 真实装载）+
`tests/gold/deterministic.json` 的 input（to_case_bundle）+
`tests/datasets/synthea/` 合成批（**若存在**；不存在或 --no-synthea 时显式降级
标注，不假绿）。

人工基线口径（诚实标注，不臆造）：20–40 分钟/例取自立项研究 status_quo
（`spec.md` §1 验收故事与 `ideas.md` Q1 friction：「一例 20–40 分钟」），
**本轮没有真人计时抽样**——报告中显式写「未实连/未抽样」，样本量记 0，
基线是区间口径而非实测值。

产物：`reports/benchmark.json`。

用法：

    python tools/benchmark.py                       # 默认 3 次重复、含合成批（若存在）
    python tools/benchmark.py --repeats 1 --no-synthea
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (os.path.join(ROOT, "src"), os.path.join(ROOT, "tools"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from gold_fixture import load_gold_report, to_case_bundle  # noqa: E402
from settle_evidence.adapters.file_drop import load_case_bundle  # noqa: E402
from settle_evidence.core.models import CaseBundle  # noqa: E402
from settle_evidence.evidence.runtime import run_chain  # noqa: E402
from settle_evidence.reporting import write_verdicts_csv  # noqa: E402

import eval_gold  # noqa: E402  - 金标准口径复用（只读导入，不改其文件）

SAMPLE_CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
SYNTHEA_CASES_PATH = os.path.join(ROOT, "tests", "datasets", "synthea", "cases.json")
DEFAULT_OUT = os.path.join(ROOT, "reports", "benchmark.json")
DEFAULT_VERDICTS_DIR = os.path.join(ROOT, "out", "benchmark")

# 人工基线口径（立项研究 status_quo；本轮无真人计时抽样——诚实标注）。
MANUAL_MINUTES_RANGE = [20, 40]
MANUAL_SOURCE = (
    "院内既有做法时间记录（立项研究 status_quo 口径：spec.md §1 验收故事与 ideas.md Q1 "
    "friction「一例结算清单口径互证 20–40 分钟」）+ 本轮无真人计时抽样——诚实标注"
)
STEPS_SAVED = (
    "两表对读→翻规范→手工对账→抄修正申请 四步压成一步"
    "（取证链一次产出带原文出处与字典版本的差异清单）"
)


@dataclass
class TimedCase:
    """一例的计时明细。"""

    case_id: str
    batch: str
    runs_ms: list[float] = field(default_factory=list)

    @property
    def median_ms(self) -> float:
        return statistics.median(self.runs_ms) if self.runs_ms else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "batch": self.batch,
            "median_ms": round(self.median_ms, 3),
            "runs_ms": [round(value, 3) for value in self.runs_ms],
            "repeats": len(self.runs_ms),
        }


def latency_stats(values: list[float]) -> dict[str, float | None]:
    """批级耗时统计：中位数（不取单次）+ p95（最近秩法）+ min/max。纯函数便于测试。"""
    if not values:
        return {"median": None, "p95": None, "min": None, "max": None}
    ordered = sorted(values)
    count = len(ordered)
    p95_index = max(0, math.ceil(0.95 * count) - 1)
    return {
        "median": round(statistics.median(ordered), 3),
        "p95": round(ordered[p95_index], 3),
        "min": round(ordered[0], 3),
        "max": round(ordered[-1], 3),
    }


def build_case_batch(
    *, include_synthea: bool = True
) -> tuple[list[tuple[str, str, Callable[[], CaseBundle]]], dict[str, Any]]:
    """装配案例批：[(batch, case_id, load 函数)] + 批次说明。

    load 函数把「取数/构 bundle」这一步也计入端到端耗时（file_drop 路径是
    真实读盘装载；金标准与合成批是 input → CaseBundle 的契约装载）。
    """
    batch: list[tuple[str, str, Callable[[], CaseBundle]]] = []

    def load_sample() -> CaseBundle:
        bundle, _warnings = load_case_bundle(SAMPLE_CASE_DIR)
        return bundle

    batch.append(("sample_case", "sample:case_001", load_sample))

    # 计时批只取 deterministic.json 的 input（任务口径）；语义层样例不参与端到端
    # 计时（召回口径里它们本就不计分，见 recall_vs_gold）。
    report = load_gold_report()
    deterministic_cases = [case for case in report.cases if case.layer == "确定性层"]
    for case in deterministic_cases:
        batch.append(("gold_deterministic", case.case_id, lambda case=case: to_case_bundle(case)))

    synthea_note: dict[str, Any] = {"included": False, "n_cases": 0, "note": ""}
    if include_synthea and os.path.isfile(SYNTHEA_CASES_PATH):
        with open(SYNTHEA_CASES_PATH, encoding="utf-8") as handle:
            cases = json.load(handle)

        def make_loader(payload: dict[str, Any]) -> Callable[[], CaseBundle]:
            def load() -> CaseBundle:
                return CaseBundle(
                    encounter_no=str(payload["encounter_no"]),
                    settlement=dict(payload["settlement"]),
                    homepage=dict(payload["homepage"]),
                    charges=[dict(row) for row in payload["charges"]],
                    records=[dict(record) for record in payload["records"]],
                    dict_version=str(payload.get("dict_version") or "未刷新"),
                )

            return load

        for index, payload in enumerate(cases):
            case_id = f"synthea:{payload.get('encounter_no') or index}"
            batch.append(("synthea", case_id, make_loader(payload)))
        synthea_note = {
            "included": True,
            "n_cases": len(cases),
            "note": f"合成批来自 {os.path.relpath(SYNTHEA_CASES_PATH, ROOT)}（结构化合成数据）",
        }
    elif not include_synthea:
        synthea_note = {"included": False, "n_cases": 0, "note": "--no-synthea：合成批不参与计时"}
    else:
        synthea_note = {
            "included": False,
            "n_cases": 0,
            "note": "降级：无合成数据（tests/datasets/synthea/cases.json 不存在），"
            "计时批 = case_001 + 金标准确定性批",
        }
    return batch, synthea_note


def time_case(
    case_id: str, batch: str, loader: Callable[[], CaseBundle], verdicts_dir: str, repeats: int
) -> TimedCase:
    """一例全链路计时：load + run_chain + write_verdicts_csv，重复 repeats 次。"""
    timed = TimedCase(case_id=case_id, batch=batch)
    safe_id = case_id.replace(":", "_").replace("/", "_")
    csv_path = os.path.join(verdicts_dir, f"verdicts_{safe_id}.csv")
    for _ in range(repeats):
        started = time.perf_counter()
        bundle = loader()
        chain = run_chain(bundle)
        write_verdicts_csv(csv_path, bundle.encounter_no, chain.verdicts)
        timed.runs_ms.append((time.perf_counter() - started) * 1000)
    return timed


def recall_vs_gold() -> dict[str, Any]:
    """金标准差异召回：复用 eval_gold 口径（evaluate_case + compute_metrics）。"""
    report = load_gold_report()
    results = [eval_gold.evaluate_case(case, report.errors) for case in report.cases]
    metrics = eval_gold.compute_metrics(results)
    return {
        "口径": "eval_gold 计分队列口径（确定性层 R1–R12 已实现判定算子；语义层与待确认清单不计分）",
        "scorable_total": metrics["scorable_total"],
        "precision": metrics["precision"],
        "recall": metrics["recall"],
        "refusal_rate": metrics["refusal_rate"],
        "confusion_matrix": metrics["confusion_matrix"],
        "fixture_errors": len(report.errors),
    }


def run_benchmark(
    *, repeats: int = 3, include_synthea: bool = True, verdicts_dir: str = DEFAULT_VERDICTS_DIR
) -> dict[str, Any]:
    """跑一轮 benchmark，返回可落盘的报告结构。"""
    os.makedirs(verdicts_dir, exist_ok=True)
    batch, synthea_note = build_case_batch(include_synthea=include_synthea)

    timed_cases: list[TimedCase] = []
    for batch_name, case_id, loader in batch:
        timed_cases.append(time_case(case_id, batch_name, loader, verdicts_dir, repeats))

    medians = [case.median_ms for case in timed_cases]
    stats = latency_stats(medians)
    recall = recall_vs_gold()
    product_minutes_median = (stats["median"] or 0.0) / 60000.0
    batch_counts = {
        "sample_case": sum(1 for case in timed_cases if case.batch == "sample_case"),
        "gold_deterministic": sum(1 for case in timed_cases if case.batch == "gold_deterministic"),
        "synthea": sum(1 for case in timed_cases if case.batch == "synthea"),
    }

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "n_cases": len(timed_cases),
        "batches": batch_counts,
        "repeats_per_case": repeats,
        "latency_ms": {
            **stats,
            "统计口径": "每例重复若干次取中位数（非单次），批级统计基于各例中位数",
            "per_case": [case.to_dict() for case in timed_cases],
        },
        "recall_vs_gold": recall,
        "baseline_comparison": {
            "manual_minutes_range": MANUAL_MINUTES_RANGE,
            "source": MANUAL_SOURCE,
            "sample_size": 0,
            "sample_note": "本轮未实连/未抽样真人计时——基线为立项研究区间口径，非实测值",
            "steps_saved": STEPS_SAVED,
            "product_minutes_median": round(product_minutes_median, 6),
        },
        "synthea_batch": synthea_note,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="端到端 benchmark（T57）")
    parser.add_argument("--out", default=DEFAULT_OUT, help="报告落盘路径（默认 reports/benchmark.json）")
    parser.add_argument("--repeats", type=int, default=3, help="每例重复次数（取中位数）")
    parser.add_argument("--no-synthea", action="store_true", help="合成批不参与计时")
    parser.add_argument("--verdicts-dir", default=DEFAULT_VERDICTS_DIR, help="结论 CSV 落盘目录")
    args = parser.parse_args(argv)

    if args.repeats < 1:
        print("--repeats 须 ≥ 1", file=sys.stderr)
        return 2

    report = run_benchmark(
        repeats=args.repeats,
        include_synthea=not args.no_synthea,
        verdicts_dir=args.verdicts_dir,
    )

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")

    stats = report["latency_ms"]
    print(
        f"[t57] benchmark：{report['n_cases']} 例 × {report['repeats_per_case']} 次重复；"
        f"单例耗时中位数 {stats['median']} ms（p95 {stats['p95']} ms，min {stats['min']} ms，max {stats['max']} ms）"
    )
    print(
        f"[t57] 金标准差异召回 recall = {report['recall_vs_gold']['recall']}"
        f"（precision = {report['recall_vs_gold']['precision']}，"
        f"计分队列 {report['recall_vs_gold']['scorable_total']} 例）"
    )
    print(
        f"[t57] 人工基线：{MANUAL_MINUTES_RANGE[0]}–{MANUAL_MINUTES_RANGE[1]} 分钟/例"
        f"（{MANUAL_SOURCE}）；合成批：{report['synthea_batch']['note']}"
    )
    print(f"[t57] 产物：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
