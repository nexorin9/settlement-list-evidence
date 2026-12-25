"""检索评测回归（T25）。

Recall@K 计算正确 + miss 归因三类（段落未切到 / 同义未归并 / 词形不匹配）
+ 边界样例（无 records / 条款型）显式跳过不抛异常 + 报告落盘。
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

import eval_retrieval  # noqa: E402
from eval_retrieval import (  # noqa: E402
    ATTR_LEXICAL_GAP,
    ATTR_RANKED_OUT,
    ATTR_SEGMENT_MISSING,
    ATTR_SYNONYM_GAP,
    RetrievalCaseResult,
    attribute_miss,
    evaluate,
    main,
    recall_at_k,
    run_evaluation,
)


def _case(case_id: str, expected: list[int], hits_by_k: dict, missed: dict | None = None,
          skipped: bool = False, skip_reason: str = "") -> RetrievalCaseResult:
    return RetrievalCaseResult(
        case_id=case_id, rule_id="R14", query=["某诊断"],
        expected_paras=expected, available_paras=sorted(expected),
        hits_by_k=hits_by_k, miss_reasons=missed or {},
        skipped=skipped, skip_reason=skip_reason,
    )


# ---------------------------------------------------------------- Recall@K


def test_recall_at_k_exact():
    """两例计分：一例 K=3 全中、一例漏 → Recall@3 = 0.5；K=5 全中 → 1.0。"""
    results = [
        _case("a", [1, 2], {3: [1, 2, 4], 5: [1, 2, 4, 5, 6]}),
        _case("b", [3], {3: [1, 2], 5: [1, 2, 3]}),
        _case("c", [], {}, skipped=True, skip_reason="条款型"),
    ]
    assert recall_at_k(results, 3) == 0.5
    assert recall_at_k(results, 5) == 1.0
    summary = evaluate(results, [3, 5])
    assert summary["cases_scorable"] == 2
    assert summary["recall_by_k"]["3"] == 0.5


def test_recall_at_k_requires_all_expected_paras():
    """期望多段时须全部进 Top-K 才算命中（部分命中不计）。"""
    results = [_case("a", [1, 2], {3: [1]})]  # 只命中 para 1
    assert recall_at_k(results, 3) == 0.0


def test_recall_at_k_empty_queue():
    assert recall_at_k([], 3) == 0.0
    assert recall_at_k([_case("x", [], {}, skipped=True)], 3) == 0.0


# ---------------------------------------------------------------- miss 归因


def test_attribute_segment_missing():
    records = [{"para_no": 1, "text": "某段"}]
    assert attribute_miss(records, ["词"], 9) == ATTR_SEGMENT_MISSING


def test_attribute_synonym_gap():
    """无词法通路、但同义组成员出现在段落文本 → 同义未归并。"""
    records = [{"para_no": 1, "text": "XXX BBB YYY"}]
    groups = (("AAA", "BBB"),)
    assert attribute_miss(records, ["AAA"], 1, synonym_groups=groups) == ATTR_SYNONYM_GAP


def test_attribute_lexical_gap():
    """无词法通路且同义组不覆盖 → 词形不匹配。"""
    records = [{"para_no": 1, "text": "XXX YYY"}]
    groups = (("AAA", "BBB"),)
    assert attribute_miss(records, ["AAA"], 1, synonym_groups=groups) == ATTR_LEXICAL_GAP


def test_attribute_ranked_out_when_lexical_path_exists():
    """有词法通路却没进 Top-K → 排序问题（不计入三类归因）。"""
    records = [{"para_no": 1, "text": "急性心肌梗死诊断成立"}]
    assert attribute_miss(records, ["心肌梗死"], 1) == ATTR_RANKED_OUT


# ---------------------------------------------------------------- 边界与端到端


def test_run_evaluation_on_repo_gold_structure():
    """在仓库金标准上跑通：结构齐全、条款型/无 records 样例显式跳过。"""
    summary = run_evaluation([3, 5])
    assert summary["cases_total"] >= 20
    assert "3" in summary["recall_by_k"] and "5" in summary["recall_by_k"]
    for case in summary["per_case"]:
        if case["skipped"]:
            assert case["skip_reason"]
        else:
            assert case["query"]


def test_main_writes_report(tmp_path):
    out = tmp_path / "retrieval-recall.json"
    exit_code = main(["--k", "3,5", "--out", str(out)])
    assert exit_code == 0
    assert out.exists()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert "recall_by_k" in payload and "miss_attribution" in payload


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
