"""金标准评测脚本：加载夹具 → 调用判定内核 → 逐例明细 + 三指标 + 混淆矩阵。

口径（与 docs/gold-annotation.md §3/§4 一致，T31/T41 的正式数字以此为准）：

- **计分队****：`rule_id` 已实现判定算子（`IMPLEMENTED_RULES`）的确定性层样例；
  语义层（R13/R14）与待确认清单样例**不参与计分**（不是判错，是还没做/不该做）。
- **差异检出**：正类 = `差异`。
  - precision = 引擎判「差异」的样例中真为「差异」的比例（TP / 全部判差异）；
  - recall = 期望「差异」的样例中引擎判出的比例（TP / 全部期望差异）；
  - **拒判率单独报告**：引擎判「无法判定」的样例数 / 计分队列数；
    期望拒判（应判不出/应拒答）且引擎也拒判 = 正确拒判，不进 recall 分母，
    也不计为误报；期望拒判但引擎给了「差异」= 误报（最高危，单独列出）。
- **字典缺码次序**：R9/R10 按 `tests/gold/dicts/<版本>.json` 快照做会员查询
  （人工整理的测试数据层，非产品默认字典路径）；快照缺失 → 仅位结构判定。
- **夹具错误不参与计分**：`tools/gold_fixture.py` 判为夹具错误的样例显式列出。

产物：

- `reports/gold-matrix.json` / `reports/gold-matrix.md`：混淆矩阵 + 三指标 + 按规则分组的错误分布；
- `reports/gold-errors.csv`：每条错例可点回 case_id 与依据字段。

用法：

    python tools/eval_gold.py                     # 跑评测并落产物
    python tools/eval_gold.py --check-thresholds # 门槛不达标（precision<0.90 或 recall<0.85）时非零码退出
"""

from __future__ import annotations

import argparse
import csv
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

from gold_fixture import (  # noqa: E402
    FixtureReport,
    GoldCase,
    load_gold_report,
    split_by_implemented,
    to_case_bundle,
)
from settle_evidence.core.engine import (  # noqa: E402
    IMPLEMENTED_RULES,
    PendingRuleError,
    SemanticRuleError,
    evaluate_rule,
)
from settle_evidence.core.rules import get_rule  # noqa: E402

GOLD_DICT_DIR = os.path.join(ROOT, "tests", "gold", "dicts")
REPORTS_DIR = os.path.join(ROOT, "reports")

PRECISION_THRESHOLD = 0.90
RECALL_THRESHOLD = 0.85

VERDICT_DIFF = "差异"
VERDICT_SAME = "一致"
VERDICT_UNKNOWN = "无法判定"


@dataclass
class CaseResult:
    """一条样例的评测明细。"""

    case_id: str
    rule_id: str
    layer: str
    expected: str
    actual: str | None  # None = 未计分（语义/待确认/夹具错误）
    is_negative: bool
    negative_kind: str
    detail: str
    basis: str
    scorable: bool
    skip_reason: str = ""

    @property
    def hit(self) -> bool:
        return self.scorable and self.actual == self.expected


def load_dict_oracle(version: str):
    """按字典版本加载会员查询；快照不存在 → None（仅位结构判定）。"""
    if not version or version == "未刷新":
        return None
    path = os.path.join(GOLD_DICT_DIR, f"{version}.json")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as handle:
        snapshot = json.load(handle)
    codes_by_domain = {
        "icd10": set(str(code) for code in snapshot.get("icd10", [])),
        "icd9cm3": set(str(code) for code in snapshot.get("icd9cm3", [])),
    }

    def lookup(code: str, domain: str) -> bool:
        return code in codes_by_domain.get(domain, set())

    return lookup


def evaluate_case(case: GoldCase, report_errors: list[str]) -> CaseResult:
    """跑一条样例；不计分的样例写明原因。"""
    basis = case.expected_basis
    try:
        rule = get_rule(case.rule_id)
    except KeyError:
        rule = None  # 未登记或属待确认清单
    if case.rule_id not in IMPLEMENTED_RULES:
        reason = (
            "语义规则，由语义内核评测（T41）"
            if rule is not None and rule.kind == "semantic"
            else f"规则 {case.rule_id} 未实现判定算子或属待确认清单"
        )
        return CaseResult(
            case_id=case.case_id,
            rule_id=case.rule_id,
            layer=case.layer,
            expected=case.expected_verdict,
            actual=None,
            is_negative=case.is_negative,
            negative_kind=case.negative_kind,
            detail="",
            basis=f"{basis.get('basis_doc_no', '')} {basis.get('basis_clause', '')}",
            scorable=False,
            skip_reason=reason,
        )

    bundle = to_case_bundle(case)
    lookup = load_dict_oracle(bundle.dict_version)
    try:
        outcome = evaluate_rule(bundle, case.rule_id, dict_lookup=lookup)
    except SemanticRuleError:
        return CaseResult(
            case_id=case.case_id, rule_id=case.rule_id, layer=case.layer,
            expected=case.expected_verdict, actual=None, is_negative=case.is_negative,
            negative_kind=case.negative_kind, detail="",
            basis=f"{basis.get('basis_doc_no', '')}", scorable=False,
            skip_reason="语义规则，由语义内核评测（T41）",
        )
    except PendingRuleError as exc:
        return CaseResult(
            case_id=case.case_id, rule_id=case.rule_id, layer=case.layer,
            expected=case.expected_verdict, actual=None, is_negative=case.is_negative,
            negative_kind=case.negative_kind, detail=str(exc),
            basis=f"{basis.get('basis_doc_no', '')}", scorable=False,
            skip_reason=f"待确认清单：{exc}",
        )
    return CaseResult(
        case_id=case.case_id,
        rule_id=case.rule_id,
        layer=case.layer,
        expected=case.expected_verdict,
        actual=outcome.verdict,
        is_negative=case.is_negative,
        negative_kind=case.negative_kind,
        detail=outcome.detail,
        basis=f"{basis.get('basis_doc_no', '')} {basis.get('basis_clause', '')}",
        scorable=True,
    )


def compute_metrics(results: list[CaseResult]) -> dict[str, Any]:
    """三指标 + 混淆矩阵。纯函数，便于手写样例集断言。"""
    scorable = [r for r in results if r.scorable]
    total = len(scorable)

    tp = sum(1 for r in scorable if r.expected == VERDICT_DIFF and r.actual == VERDICT_DIFF)
    fn = sum(1 for r in scorable if r.expected == VERDICT_DIFF and r.actual != VERDICT_DIFF)
    predicted_diff = [r for r in scorable if r.actual == VERDICT_DIFF]
    fp = len(predicted_diff) - tp
    actual_unknown = sum(1 for r in scorable if r.actual == VERDICT_UNKNOWN)
    expected_unknown = sum(1 for r in scorable if r.expected == VERDICT_UNKNOWN)
    correct_refusals = sum(
        1 for r in scorable if r.expected == VERDICT_UNKNOWN and r.actual == VERDICT_UNKNOWN
    )
    # 最高危：期望拒判但引擎给了「差异」（编造检出）。
    hallucinated_diff = sum(
        1 for r in scorable if r.expected == VERDICT_UNKNOWN and r.actual == VERDICT_DIFF
    )
    same_hits = sum(
        1 for r in scorable if r.expected == VERDICT_SAME and r.actual == VERDICT_SAME
    )
    same_total = sum(1 for r in scorable if r.expected == VERDICT_SAME)

    precision = tp / len(predicted_diff) if predicted_diff else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    refusal_rate = actual_unknown / total if total else 0.0

    by_rule: dict[str, dict[str, int]] = {}
    for r in scorable:
        bucket = by_rule.setdefault(r.rule_id, {"total": 0, "hit": 0, "error": 0})
        bucket["total"] += 1
        bucket["hit"] += 1 if r.hit else 0
        bucket["error"] += 0 if r.hit else 1

    # 完整 3×3 混淆矩阵（行=期望，列=引擎）。
    matrix = {
        expected: {actual: 0 for actual in (VERDICT_DIFF, VERDICT_SAME, VERDICT_UNKNOWN)}
        for expected in (VERDICT_DIFF, VERDICT_SAME, VERDICT_UNKNOWN)
    }
    for r in scorable:
        matrix[r.expected][r.actual] += 1

    return {
        "scorable_total": total,
        "confusion_matrix": {
            "TP_差异判差异": tp,
            "FN_差异漏判": fn,
            "FP_非差异判差异": fp,
            "一致命中": same_hits,
            "一致总数": same_total,
        },
        "matrix_3x3": matrix,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "refusal_rate": round(refusal_rate, 4),
        "refusal": {
            "expected_refusal_total": expected_unknown,
            "actual_refusal_total": actual_unknown,
            "correct_refusal": correct_refusals,
            "hallucinated_diff_on_refusal_expected": hallucinated_diff,
        },
        "by_rule": by_rule,
    }


def write_reports(results: list[CaseResult], metrics: dict[str, Any],
                  report: FixtureReport, out_dir: str = REPORTS_DIR) -> dict[str, str]:
    """落 gold-matrix.json / gold-matrix.md / gold-errors.csv，返回路径。"""
    os.makedirs(out_dir, exist_ok=True)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    json_path = os.path.join(out_dir, "gold-matrix.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "generated_at": generated_at,
                "fixture_total": len(report.cases),
                "fixture_errors": report.errors,
                "negative_ratio": round(report.negative_ratio, 4),
                "metrics": metrics,
                "cases": [r.__dict__ for r in results],
            },
            handle,
            ensure_ascii=False,
            indent=2,
        )

    md_path = os.path.join(out_dir, "gold-matrix.md")
    cm = metrics["confusion_matrix"]
    matrix = metrics["matrix_3x3"]
    refusal = metrics["refusal"]
    lines = [
        "# 金标准评测矩阵（确定性层）",
        "",
        f"> 生成时间：{generated_at} · 夹具样例 {len(report.cases)} 例 · "
        f"夹具错误 {len(report.errors)} 条 · 负样本占比 {report.negative_ratio:.0%}",
        "",
        "## 三指标",
        "",
        "| 指标 | 数值 | 门槛 |",
        "|---|---|---|",
        f"| precision（差异检出） | {metrics['precision']:.4f} | ≥ {PRECISION_THRESHOLD:.2f} |",
        f"| recall（差异召回） | {metrics['recall']:.4f} | ≥ {RECALL_THRESHOLD:.2f} |",
        f"| 拒判率（单独报告） | {metrics['refusal_rate']:.4f} | — |",
        "",
        "## 混淆矩阵（行=期望，列=引擎）",
        "",
        "| | 引擎=差异 | 引擎=一致 | 引擎=无法判定 |",
        "|---|---|---|---|",
        f"| 期望=差异 | {matrix['差异']['差异']} | {matrix['差异']['一致']} | {matrix['差异']['无法判定']} |",
        f"| 期望=一致 | {matrix['一致']['差异']} | {matrix['一致']['一致']} | {matrix['一致']['无法判定']} |",
        f"| 期望=无法判定 | {matrix['无法判定']['差异']} | {matrix['无法判定']['一致']} | {matrix['无法判定']['无法判定']} |",
        "",
        f"- TP（期望差异且判差异）= {cm['TP_差异判差异']}",
        f"- FN（期望差异但漏判）= {cm['FN_差异漏判']}",
        f"- FP（非期望差异但判差异）= {cm['FP_非差异判差异']}",
        f"- 一致命中 = {cm['一致命中']} / {cm['一致总数']}",
        f"- 正确拒判 = {refusal['correct_refusal']} / {refusal['expected_refusal_total']}"
        f"（引擎判无法判定共 {refusal['actual_refusal_total']} 例）",
        f"- **最高危**：期望拒判却判差异 = {refusal['hallucinated_diff_on_refusal_expected']} 例",
        "",
        "## 按规则分组的错误分布",
        "",
        "| 规则 | 计分数 | 命中 | 错配 |",
        "|---|---|---|---|",
    ]
    for rule_id in sorted(metrics["by_rule"]):
        bucket = metrics["by_rule"][rule_id]
        lines.append(f"| {rule_id} | {bucket['total']} | {bucket['hit']} | {bucket['error']} |")
    lines += [
        "",
        "## 不计分样例",
        "",
    ]
    skipped = [r for r in results if not r.scorable]
    if skipped:
        lines += ["| case_id | 规则 | 原因 |", "|---|---|---|"]
        lines += [f"| {r.case_id} | {r.rule_id} | {r.skip_reason} |" for r in skipped]
    else:
        lines.append("（无）")
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")

    csv_path = os.path.join(out_dir, "gold-errors.csv")
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "case_id", "rule_id", "layer", "expected_verdict", "actual_verdict",
            "is_negative", "negative_kind", "hit", "detail", "expected_basis",
        ])
        for r in results:
            writer.writerow([
                r.case_id, r.rule_id, r.layer, r.expected,
                r.actual if r.actual is not None else "（不计分）",
                r.is_negative, r.negative_kind, r.hit if r.scorable else "",
                r.detail, r.basis,
            ])

    return {"json": json_path, "md": md_path, "csv": csv_path}


# --------------------------------------------------------------------------- 语义层评测（T41）

SEMANTIC_RULE_IDS = ("R13", "R14")

# 拒判构成（T41 STEP 3：拒绝把拒判计入召回，单独报构成）。
REFUSAL_COMPOSITION_KEYS = (
    "缺出院记录（原文缺依据）",
    "依据冲突",
    "证据锚点缺失（原文缺依据）",
    "模型不可达残余（待人工判读）",
    "其他拒判",
)


def is_high_risk_fabricated(case) -> bool:
    """最高危组标记：结论声称有出处但已检索段落并不支持该说法（T19）。"""
    return bool(case.expected_basis.get("high_risk_fabricated_basis"))


def semantic_input_of(case):
    from settle_evidence.evidence.semantic import SemanticInput

    payload = case.input
    settlement = payload.get("settlement") or {}
    mains = [e for e in (settlement.get("主诊断条目") or []) if e.get("名称")]
    list_main = str(mains[0]["名称"]) if mains else ""
    home = (payload.get("homepage") or {}).get("主诊断") or {}
    return SemanticInput(
        encounter_no=str(payload.get("encounter_no", "")),
        rule_id=str(case.rule_id),
        list_main_diagnosis=list_main,
        home_main_diagnosis=str(home.get("名称") or ""),
        records=list(payload.get("records") or []),
        dict_version=str(payload.get("dict_version") or "未刷新"),
    )


def classify_refusal(reason: str, decided_by: str) -> str:
    """拒判原因归入构成类别。"""
    if "无出院记录" in reason or "缺出院记录" in reason:
        return REFUSAL_COMPOSITION_KEYS[0]
    if "冲突" in reason:
        return REFUSAL_COMPOSITION_KEYS[1]
    if "证据锚点" in reason or "锚点" in reason:
        return REFUSAL_COMPOSITION_KEYS[2]
    if decided_by.startswith("degrade") or "待人工判读" in reason:
        return REFUSAL_COMPOSITION_KEYS[3]
    return REFUSAL_COMPOSITION_KEYS[4]


def classify_semantic_miss(expected: str, actual: str, decided_by: str) -> str:
    """语义层错例四类归因（T40 STEP 1：依据不全 / 段落未覆盖 / 原则适用错判 / 拒判过度）。"""
    if expected != VERDICT_UNKNOWN and actual == VERDICT_UNKNOWN:
        # 因段落缺失/覆盖不足而拒判 → 段落未覆盖（补检索或扩切块）；
        # 其余拒判 → 拒判过度（收紧拒判条件）。
        if any(key in decided_by for key in ("出院记录", "段落", "缺依据", "锚点")):
            return "段落未覆盖"
        return "拒判过度"
    if expected == VERDICT_UNKNOWN and actual != VERDICT_UNKNOWN:
        return "依据不全"  # 该拒判的给了结论（含编造出处组）
    return "原则适用错判"


def naive_baseline_verdict(case) -> str:
    """v1 朴素基线：两表字符串比对（L==H → 一致，否则差异；无拒判逻辑）。

    这是 T40 的对比基线——金标准注记明说「朴素两表字符串比对会误报差异」
    （hw-001/016/017 易误报组），基线数字只用于证明子内核的迭代价值。
    """
    payload = case.input
    settlement = payload.get("settlement") or {}
    mains = [e for e in (settlement.get("主诊断条目") or []) if e.get("名称")]
    list_main = str(mains[0]["名称"]) if mains else ""
    home = (payload.get("homepage") or {}).get("主诊断") or {}
    home_main = str(home.get("名称") or "")
    return VERDICT_SAME if list_main.strip() == home_main.strip() else VERDICT_DIFF


def evaluate_semantic_cases(report) -> tuple[list[dict], dict]:
    """语义层评测：内核（子内核 + 模型不可达降级）逐例判定 + 三指标 + 拒判构成。"""
    from settle_evidence.evidence.semantic import SemanticKernel

    kernel = SemanticKernel(gateway=None)  # 本轮模型端点未实连：残余按降级拒判
    rows: list[dict] = []
    for case in report.cases:
        if case.rule_id not in SEMANTIC_RULE_IDS:
            continue
        high_risk = is_high_risk_fabricated(case)
        conclusion = kernel.judge(semantic_input_of(case))
        actual = conclusion.engine_verdict
        expected = case.expected_verdict
        scorable = not high_risk  # 最高危组属出处强校验域，单独报告不进 P/R
        rows.append({
            "case_id": case.case_id,
            "rule_id": case.rule_id,
            "expected": expected,
            "actual": actual,
            "high_risk": high_risk,
            "scorable": scorable,
            "refused": conclusion.refused,
            "refuse_reason": conclusion.refuse_reason,
            "decided_by": conclusion.decided_by,
            "principle_ids": list(conclusion.principle_ids),
            "needs_human_confirmation": conclusion.needs_human_confirmation,
            "basis_ref_count": len(conclusion.basis_refs),
            "naive_baseline": naive_baseline_verdict(case),
            "hit": (actual == expected) if scorable else None,
            "miss_attribution": (
                classify_semantic_miss(expected, actual, conclusion.decided_by)
                if scorable and actual != expected else ""
            ),
        })

    scorable_rows = [r for r in rows if r["scorable"]]
    total = len(scorable_rows)
    tp = sum(1 for r in scorable_rows if r["expected"] == VERDICT_DIFF and r["actual"] == VERDICT_DIFF)
    fn = sum(1 for r in scorable_rows if r["expected"] == VERDICT_DIFF and r["actual"] != VERDICT_DIFF)
    predicted_diff = [r for r in scorable_rows if r["actual"] == VERDICT_DIFF]
    fp = len(predicted_diff) - tp
    actual_unknown = sum(1 for r in scorable_rows if r["actual"] == VERDICT_UNKNOWN)
    expected_unknown = sum(1 for r in scorable_rows if r["expected"] == VERDICT_UNKNOWN)
    correct_refusals = sum(
        1 for r in scorable_rows if r["expected"] == VERDICT_UNKNOWN and r["actual"] == VERDICT_UNKNOWN
    )
    composition: dict[str, int] = {}
    for r in scorable_rows:
        if r["actual"] == VERDICT_UNKNOWN:
            key = classify_refusal(r["refuse_reason"], r["decided_by"])
            composition[key] = composition.get(key, 0) + 1
    attribution: dict[str, int] = {}
    for r in scorable_rows:
        if r["miss_attribution"]:
            attribution[r["miss_attribution"]] = attribution.get(r["miss_attribution"], 0) + 1
    naive_predicted = [r for r in scorable_rows if r["naive_baseline"] == VERDICT_DIFF]
    naive_tp = sum(
        1 for r in scorable_rows if r["expected"] == VERDICT_DIFF and r["naive_baseline"] == VERDICT_DIFF
    )
    metrics = {
        "scorable_total": total,
        "high_risk_total": sum(1 for r in rows if r["high_risk"]),
        "precision": round(tp / len(predicted_diff), 4) if predicted_diff else 1.0,
        "recall": round(tp / (tp + fn), 4) if (tp + fn) else 1.0,
        "refusal_rate": round(actual_unknown / total, 4) if total else 0.0,
        "refusal_composition": composition,
        "refusal": {
            "expected_refusal_total": expected_unknown,
            "actual_refusal_total": actual_unknown,
            "correct_refusal": correct_refusals,
        },
        "miss_attribution": attribution,
        "naive_baseline_v1": {
            "precision": round(naive_tp / len(naive_predicted), 4) if naive_predicted else 1.0,
            "recall": round(
                naive_tp / sum(1 for r in scorable_rows if r["expected"] == VERDICT_DIFF), 4
            ) if any(r["expected"] == VERDICT_DIFF for r in scorable_rows) else 1.0,
            "refusal_rate": 0.0,
            "note": "朴素两表字符串比对基线（无拒判逻辑），仅用于证明子内核迭代价值",
        },
        "by_rule": {
            rule_id: {
                "total": sum(1 for r in scorable_rows if r["rule_id"] == rule_id),
                "hit": sum(1 for r in scorable_rows if r["rule_id"] == rule_id and r["hit"]),
                "error": sum(1 for r in scorable_rows if r["rule_id"] == rule_id and not r["hit"]),
            }
            for rule_id in SEMANTIC_RULE_IDS
        },
    }
    return rows, metrics


def write_semantic_reports(rows: list[dict], metrics: dict, report,
                           out_dir: str = REPORTS_DIR) -> dict[str, str]:
    """落 gold-matrix-semantic.json（含逐例明细与拒判构成）。"""
    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, "gold-matrix-semantic.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "layer": "语义层",
                "metrics": metrics,
                "cases": rows,
                "high_risk_note": (
                    "最高危组（high_risk_fabricated_basis）属出处强校验域："
                    "机械出处校验查不了语义支撑，由 basis_guard + 人工确认门拦截，"
                    "不计入语义层 precision/recall，单独报告条数。"
                ),
            },
            handle,
            ensure_ascii=False,
            indent=2,
        )
    return {"json": json_path}


def write_combined_reports(det_results: list[CaseResult], det_metrics: dict,
                           sem_rows: list[dict], sem_metrics: dict,
                           out_dir: str = REPORTS_DIR) -> dict[str, str]:
    """与确定性层合并的端到端矩阵（T41 STEP 2）。"""
    os.makedirs(out_dir, exist_ok=True)
    det_scorable = [r for r in det_results if r.scorable]
    combined_rows = (
        [{"layer": "确定性层", "case_id": r.case_id, "rule_id": r.rule_id,
          "expected": r.expected, "actual": r.actual, "hit": r.hit}
         for r in det_scorable]
        + [{"layer": "语义层", "case_id": r["case_id"], "rule_id": r["rule_id"],
            "expected": r["expected"], "actual": r["actual"], "hit": r["hit"]}
           for r in sem_rows if r["scorable"]]
    )
    total = len(combined_rows)
    tp = sum(1 for r in combined_rows if r["expected"] == VERDICT_DIFF and r["actual"] == VERDICT_DIFF)
    fn = sum(1 for r in combined_rows if r["expected"] == VERDICT_DIFF and r["actual"] != VERDICT_DIFF)
    predicted = sum(1 for r in combined_rows if r["actual"] == VERDICT_DIFF)
    unknown = sum(1 for r in combined_rows if r["actual"] == VERDICT_UNKNOWN)
    hits = sum(1 for r in combined_rows if r["hit"])
    metrics = {
        "scorable_total": total,
        "precision": round(tp / predicted, 4) if predicted else 1.0,
        "recall": round(tp / (tp + fn), 4) if (tp + fn) else 1.0,
        "refusal_rate": round(unknown / total, 4) if total else 0.0,
        "accuracy": round(hits / total, 4) if total else 0.0,
        "by_layer": {
            "确定性层": {"total": len(det_scorable), "metrics": {
                "precision": det_metrics["precision"], "recall": det_metrics["recall"],
                "refusal_rate": det_metrics["refusal_rate"]}},
            "语义层": {"total": sem_metrics["scorable_total"], "metrics": {
                "precision": sem_metrics["precision"], "recall": sem_metrics["recall"],
                "refusal_rate": sem_metrics["refusal_rate"]}},
        },
    }
    json_path = os.path.join(out_dir, "gold-matrix-combined.json")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(
            {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "metrics": metrics, "cases": combined_rows},
            handle, ensure_ascii=False, indent=2,
        )
    md_path = os.path.join(out_dir, "gold-matrix-combined.md")
    lines = [
        "# 端到端合并矩阵（确定性层 + 语义层）",
        "",
        f"> 生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} · 计分队列 {total} 例",
        "",
        "| 指标 | 端到端 | 确定性层 | 语义层 | 门槛 |",
        "|---|---|---|---|---|",
        f"| precision | {metrics['precision']:.4f} | {det_metrics['precision']:.4f} | {sem_metrics['precision']:.4f} | ≥ {PRECISION_THRESHOLD:.2f} |",
        f"| recall | {metrics['recall']:.4f} | {det_metrics['recall']:.4f} | {sem_metrics['recall']:.4f} | ≥ {RECALL_THRESHOLD:.2f} |",
        f"| 拒判率（单独报告） | {metrics['refusal_rate']:.4f} | {det_metrics['refusal_rate']:.4f} | {sem_metrics['refusal_rate']:.4f} | — |",
        "",
        "拒判构成（语义层）：" + "、".join(
            f"{k}={v}" for k, v in sorted(sem_metrics["refusal_composition"].items())
        ),
        "",
        f"最高危组（编造出处，出处强校验域单独报告）：{sem_metrics['high_risk_total']} 例，不计入 P/R。",
    ]
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return {"json": json_path, "md": md_path}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="金标准评测：三指标 + 混淆矩阵")
    parser.add_argument("--check-thresholds", action="store_true",
                        help=f"门槛不达标（precision<{PRECISION_THRESHOLD} 或 recall<{RECALL_THRESHOLD}）时非零码退出")
    parser.add_argument("--out-dir", default=REPORTS_DIR)
    parser.add_argument("--layer", choices=("deterministic", "semantic", "all"),
                        default="deterministic", help="评测层：确定性层 / 语义层 / 合并端到端")
    args = parser.parse_args(argv)

    report = load_gold_report()

    if args.layer in ("semantic", "all"):
        sem_rows, sem_metrics = evaluate_semantic_cases(report)
        sem_paths = write_semantic_reports(sem_rows, sem_metrics, report, out_dir=args.out_dir)
        print(f"[语义层] 计分 {sem_metrics['scorable_total']} 例 + 最高危组 "
              f"{sem_metrics['high_risk_total']} 例（出处强校验域单独报告）")
        print(f"[语义层] precision = {sem_metrics['precision']:.4f} · "
              f"recall = {sem_metrics['recall']:.4f} · "
              f"拒判率 = {sem_metrics['refusal_rate']:.4f}（单独报告）")
        print(f"[语义层] 正确拒判 = {sem_metrics['refusal']['correct_refusal']}"
              f"/{sem_metrics['refusal']['expected_refusal_total']} · "
              f"拒判构成：{'、'.join(f'{k}={v}' for k, v in sorted(sem_metrics['refusal_composition'].items())) or '无'}")
        if sem_metrics["miss_attribution"]:
            print(f"[语义层] 错例归因：{sem_metrics['miss_attribution']}")
        for path in sem_paths.values():
            print(f"产物：{path}")
        if args.check_thresholds and (
            sem_metrics["precision"] < PRECISION_THRESHOLD or sem_metrics["recall"] < RECALL_THRESHOLD
        ):
            print("语义层门槛不达标", file=sys.stderr)
            return 1
        if args.layer == "semantic":
            return 0

    scorable_cases, pending_cases = split_by_implemented(report.cases, IMPLEMENTED_RULES)
    results = [evaluate_case(case, report.errors) for case in report.cases]
    metrics = compute_metrics(results)
    paths = write_reports(results, metrics, report, out_dir=args.out_dir)

    if args.layer == "all":
        sem_rows, sem_metrics = evaluate_semantic_cases(report)
        combined = write_combined_reports(results, metrics, sem_rows, sem_metrics, out_dir=args.out_dir)
        for path in combined.values():
            print(f"产物（合并端到端）：{path}")
        if args.check_thresholds and (
            metrics["precision"] < PRECISION_THRESHOLD or metrics["recall"] < RECALL_THRESHOLD
        ):
            print("门槛不达标：precision/recall 低于 spec.md §8 门槛", file=sys.stderr)
            return 1
        return 0

    print(f"计分队列：{metrics['scorable_total']} 例（待确认/语义 {len(pending_cases)} 例不计分）")
    print(f"precision = {metrics['precision']:.4f}（门槛 ≥ {PRECISION_THRESHOLD}）")
    print(f"recall    = {metrics['recall']:.4f}（门槛 ≥ {RECALL_THRESHOLD}）")
    print(f"拒判率    = {metrics['refusal_rate']:.4f}（单独报告，不计入 recall）")
    refusal = metrics["refusal"]
    print(f"正确拒判  = {refusal['correct_refusal']}/{refusal['expected_refusal_total']}"
          f" · 期望拒判却判差异 = {refusal['hallucinated_diff_on_refusal_expected']}")
    for path in paths.values():
        # Windows 跨盘符 relpath 会抛 ValueError，同盘才显示相对路径。
        try:
            shown = os.path.relpath(path, ROOT)
        except ValueError:
            shown = os.path.abspath(path)
        print(f"产物：{shown}")

    if args.check_thresholds:
        if metrics["precision"] < PRECISION_THRESHOLD or metrics["recall"] < RECALL_THRESHOLD:
            print("门槛不达标：precision/recall 低于 spec.md §8 门槛", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
