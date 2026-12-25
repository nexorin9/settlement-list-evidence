"""检索 Recall@K 评测：以金标准标注的支撑段落为真值，测检索召回。

口径：

- **真值**：`tests/gold/` 段落型样例的 `expected_basis.basis_refs` 指向的
  `para_no` 集合（人工标注的支撑段落，不是规则生成器产的）。
- **查询**：样例的主诊断名称（编码员在界面上最自然的检索词）。
- **Recall@K**：期望支撑段落出现在 Top-K 命中里的样例占比，K=3 / K=5 各报一次。
- **miss 归因三类**（写入报告，供「先修检索再谈判定」）：
  - `段落未切到`：期望 para_no 不在样例 records 里（切块/夹具问题）；
  - `同义未归并`：期望段落文本含查询词的同一同义组成员，但组表没覆盖到；
  - `词形不匹配`：查询词与期望段落无任何词法通路（分词/词表问题）。

产物：`reports/retrieval-recall.json`。压力集（tests/stress/）**不参与**本评测。

用法：

    python tools/eval_retrieval.py            # 跑评测并落报告
    python tools/eval_retrieval.py --k 3,5,10
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (os.path.join(ROOT, "src"), os.path.join(ROOT, "tools"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from gold_fixture import load_gold_report  # noqa: E402
from settle_evidence.evidence.retriever import (  # noqa: E402
    SYNONYM_GROUPS,
    SearchOutcome,
    expand_query,
    search_records,
    tokenize,
)

REPORTS_DIR = os.path.join(ROOT, "reports")

ATTR_SEGMENT_MISSING = "段落未切到"
ATTR_SYNONYM_GAP = "同义未归并"
ATTR_LEXICAL_GAP = "词形不匹配"
ATTR_RANKED_OUT = "排序未进TopK"


@dataclass
class RetrievalCaseResult:
    """一条样例的检索评测明细。"""

    case_id: str
    rule_id: str
    query: list[str]
    expected_paras: list[int]
    available_paras: list[int]
    hits_by_k: dict[int, list[int]]
    miss_reasons: dict[str, str]  # para_no(str) → 归因类别
    skipped: bool = False
    skip_reason: str = ""


def _main_diagnosis_query(case_input: dict[str, Any]) -> list[str]:
    """查询词 = 主诊断条目名称（缺省回退首页主诊断名称）。"""
    settlement = case_input.get("settlement") or {}
    mains = settlement.get("主诊断条目") or []
    for entry in mains:
        if isinstance(entry, dict) and str(entry.get("名称") or "").strip():
            return [str(entry["名称"]).strip()]
    home = (case_input.get("homepage") or {}).get("主诊断") or {}
    name = str(home.get("名称") or "").strip()
    return [name] if name else []


def expected_para_nos(case) -> list[int]:
    """段落型样例的支撑段落号；条款型样例无支撑段落（不参与检索评测）。"""
    refs = case.expected_basis.get("basis_refs") or []
    return sorted({int(ref["para_no"]) for ref in refs if "para_no" in ref})


def attribute_miss(
    records: list[dict[str, Any]],
    query_terms: list[str],
    para_no: int,
    synonym_groups: tuple[tuple[str, ...], ...] = SYNONYM_GROUPS,
) -> str:
    """单个期望段落未进 Top-K 的归因（三类 + 排序）。"""
    record = next((r for r in records if int(r.get("para_no", -1)) == para_no), None)
    if record is None:
        return ATTR_SEGMENT_MISSING
    para_tokens = set(tokenize(str(record.get("text") or "")))
    expanded = expand_query(list(query_terms))
    query_tokens = set(tokenize(" ".join(expanded)))
    if para_tokens & query_tokens:
        # 有词法通路却没进 Top-K → 排序问题（分数低/被截断）。
        return ATTR_RANKED_OUT
    # 无词法通路：看同义组里是否有成员出现在段落文本里 → 同义未归并。
    para_text = str(record.get("text") or "")
    for group in synonym_groups:
        if any(term in group for term in query_terms):
            if any(member in para_text for member in group):
                return ATTR_SYNONYM_GAP
    return ATTR_LEXICAL_GAP


def recall_at_k(results: list[RetrievalCaseResult], k: int) -> float:
    """Recall@K：期望支撑段落出现在 Top-K 的样例占比（跳过不计分样例）。"""
    scorable = [r for r in results if not r.skipped and r.expected_paras]
    if not scorable:
        return 0.0
    hits = 0
    for r in scorable:
        top_k_paras = set(r.hits_by_k.get(k, []))
        if all(para in top_k_paras for para in r.expected_paras):
            hits += 1
    return round(hits / len(scorable), 4)


def evaluate(results: list[RetrievalCaseResult], k_values: list[int]) -> dict[str, Any]:
    """汇总：各 K 的 Recall + 归因分布 + 逐例明细。"""
    scorable = [r for r in results if not r.skipped and r.expected_paras]
    attribution: dict[str, int] = {}
    for r in scorable:
        for reason in r.miss_reasons.values():
            attribution[reason] = attribution.get(reason, 0) + 1
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cases_total": len(results),
        "cases_scorable": len(scorable),
        "cases_skipped": [
            {"case_id": r.case_id, "reason": r.skip_reason} for r in results if r.skipped
        ],
        "recall_by_k": {str(k): recall_at_k(results, k) for k in k_values},
        "miss_attribution": attribution,
        "per_case": [
            {
                "case_id": r.case_id,
                "rule_id": r.rule_id,
                "query": r.query,
                "expected_paras": r.expected_paras,
                "available_paras": r.available_paras,
                "hits_by_k": {str(k): v for k, v in r.hits_by_k.items()},
                "miss_reasons": r.miss_reasons,
                "skipped": r.skipped,
                "skip_reason": r.skip_reason,
            }
            for r in results
        ],
    }


def run_evaluation(k_values: list[int] | None = None) -> dict[str, Any]:
    """加载金标准 → 逐例检索 → 汇总。"""
    k_values = k_values or [3, 5]
    report = load_gold_report()
    results: list[RetrievalCaseResult] = []
    for case in report.cases:
        expected = expected_para_nos(case)
        records = case.input.get("records") or []
        query = _main_diagnosis_query(case.input)
        if not expected:
            results.append(RetrievalCaseResult(
                case_id=case.case_id, rule_id=case.rule_id, query=query,
                expected_paras=[], available_paras=[int(r.get("para_no", 0)) for r in records],
                hits_by_k={}, miss_reasons={}, skipped=True,
                skip_reason="条款型样例（无支撑段落），不参与检索评测",
            ))
            continue
        if not records:
            results.append(RetrievalCaseResult(
                case_id=case.case_id, rule_id=case.rule_id, query=query,
                expected_paras=expected, available_paras=[],
                hits_by_k={}, miss_reasons={str(p): ATTR_SEGMENT_MISSING for p in expected},
                skipped=True, skip_reason="样例无 records，无法检索（夹具问题）",
            ))
            continue
        if not query:
            results.append(RetrievalCaseResult(
                case_id=case.case_id, rule_id=case.rule_id, query=[],
                expected_paras=expected,
                available_paras=[int(r.get("para_no", 0)) for r in records],
                hits_by_k={}, miss_reasons={}, skipped=True,
                skip_reason="主诊断名称为空，无法构造查询",
            ))
            continue

        outcome: SearchOutcome = search_records(records, query, top_k=max(k_values))
        hits_by_k = {
            k: [int(hit["para_no"]) for hit in outcome.hits[:k]] for k in k_values
        }
        hit_paras = {int(hit["para_no"]) for hit in outcome.hits}
        miss_reasons = {
            str(para): attribute_miss(records, query, para)
            for para in expected
            if para not in hit_paras
        }
        results.append(RetrievalCaseResult(
            case_id=case.case_id, rule_id=case.rule_id, query=query,
            expected_paras=expected,
            available_paras=[int(r.get("para_no", 0)) for r in records],
            hits_by_k=hits_by_k, miss_reasons=miss_reasons,
        ))
    return evaluate(results, k_values)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检索 Recall@K 评测")
    parser.add_argument("--k", default="3,5", help="K 值列表（逗号分隔）")
    parser.add_argument("--out", default=os.path.join(REPORTS_DIR, "retrieval-recall.json"))
    args = parser.parse_args(argv)

    k_values = [int(part) for part in str(args.k).split(",") if part.strip()]
    summary = run_evaluation(k_values)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2)

    print(f"计分样例：{summary['cases_scorable']} / {summary['cases_total']}")
    for k, recall in summary["recall_by_k"].items():
        print(f"Recall@{k} = {recall:.4f}")
    if summary["miss_attribution"]:
        print("miss 归因：" + "、".join(f"{k}={v}" for k, v in sorted(summary["miss_attribution"].items())))
    # Windows 跨盘符 relpath 会抛 ValueError，同盘才显示相对路径。
    try:
        shown = os.path.relpath(args.out, ROOT)
    except ValueError:
        shown = os.path.abspath(args.out)
    print(f"产物：{shown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
