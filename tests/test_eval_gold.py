"""评测骨架回归（T10）。

三件事：

1. 夹具加载器的字段完整性校验（缺字段样例判夹具错误，不进计分）；
2. 三指标（precision / recall / 拒判率）在一组手写样例上的精确断言；
3. 门槛不达标时脚本以非零码退出（T31/T41 的验收依赖这条）。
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
    CaseResult,
    compute_metrics,
    load_dict_oracle,
    main,
)
from gold_fixture import load_gold_report  # noqa: E402


# ---------------------------------------------------------------- 夹具加载器


def test_fixture_loader_rejects_broken_cases(tmp_path):
    """缺字段样例判为夹具错误，不进 cases；合格样例正常加载。"""
    good = {
        "case_id": "tmp-ok-001",
        "layer": "确定性层",
        "rule_id": "R4",
        "case_kind": "人工编写",
        "input": {
            "encounter_no": "TMP-0001-01",
            "settlement": {"主诊断条目": [{"名称": "某诊断", "代码": "A00000", "是否主诊断": "是"}]},
            "homepage": {"主诊断": {"名称": "某诊断", "代码": "A00000"}, "性别": "男", "年龄": 50},
            "charges": [],
            "records": [],
            "dict_version": "未刷新",
        },
        "expected_verdict": "一致",
        "expected_basis": {
            "basis_ref_kind": "条款",
            "rule_id": "R4",
            "basis_file": "domain/dictionaries/医保结算清单字段规范.md",
            "basis_doc_no": "医保办发〔2021〕34 号",
            "basis_clause": "§3 第 4 条",
            "basis_refs": [],
            "note": "tmp",
        },
        "is_negative": False,
        "negative_kind": "",
        "source": "tmp",
    }
    broken = dict(good, case_id="tmp-broken-001")
    del broken["expected_verdict"]  # 缺字段 → 夹具错误
    gold_dir = tmp_path / "gold"
    gold_dir.mkdir()
    (gold_dir / "deterministic.json").write_text(
        json.dumps({"fixture_version": "t", "layer": "确定性层", "note": "", "cases": [good, broken]},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    (gold_dir / "semantic.json").write_text(
        json.dumps({"fixture_version": "t", "layer": "语义层", "note": "", "cases": []},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    report = load_gold_report(str(gold_dir))
    assert [c.case_id for c in report.cases] == ["tmp-ok-001"]
    assert any("tmp-broken-001" in err for err in report.errors)


def test_repo_fixture_self_check_clean():
    """仓库内金标准夹具自检无错误（T2 的 20 例全部合格）。"""
    report = load_gold_report()
    assert report.errors == []
    assert len(report.cases) >= 20
    assert report.negative_ratio >= 0.5


# ---------------------------------------------------------------- 三指标


def _result(expected: str, actual: str | None, scorable: bool = True,
            case_id: str = "x", rule_id: str = "R4") -> CaseResult:
    return CaseResult(
        case_id=case_id, rule_id=rule_id, layer="确定性层",
        expected=expected, actual=actual, is_negative=False, negative_kind="",
        detail="", basis="", scorable=scorable,
    )


def test_compute_metrics_exact_numbers_on_handwritten_set():
    """手写 6 例：TP/FN/FP/一致/正确拒判/最高危编造各 1。"""
    results = [
        _result("差异", "差异", case_id="tp"),
        _result("差异", "一致", case_id="fn"),
        _result("一致", "差异", case_id="fp"),
        _result("一致", "一致", case_id="same"),
        _result("无法判定", "无法判定", case_id="refusal-ok"),
        _result("无法判定", "差异", case_id="hallucinated"),
        _result("差异", None, scorable=False, case_id="not-scorable"),  # 不计分
    ]
    metrics = compute_metrics(results)
    assert metrics["scorable_total"] == 6
    # precision = TP / 全部判差异 = 1 / 3（fp + hallucinated 也是判差异）
    assert metrics["precision"] == pytest.approx(1 / 3, abs=1e-4)
    # recall = TP / 全部期望差异 = 1 / 2（fn 漏判）
    assert metrics["recall"] == pytest.approx(1 / 2, abs=1e-4)
    # 拒判率 = 引擎判「无法判定」/ 计分总数 = 1 / 6（只有 refusal-ok 被判无法判定），
    # 单独报告；期望拒判 2 例中 1 例正确拒判、1 例编造为差异。
    assert metrics["refusal_rate"] == pytest.approx(1 / 6, abs=1e-4)
    assert metrics["refusal"]["correct_refusal"] == 1
    assert metrics["refusal"]["expected_refusal_total"] == 2
    assert metrics["refusal"]["hallucinated_diff_on_refusal_expected"] == 1
    assert metrics["confusion_matrix"]["TP_差异判差异"] == 1
    assert metrics["confusion_matrix"]["FN_差异漏判"] == 1  # 仅 fn 例（hallucinated 期望是拒判，不计 FN）
    assert metrics["matrix_3x3"]["差异"]["差异"] == 1
    assert metrics["matrix_3x3"]["无法判定"]["差异"] == 1


def test_compute_metrics_empty_queue():
    """零计分数：指标不除零，precision/recall 取 1.0 保守值，拒判率 0。"""
    metrics = compute_metrics([_result("差异", None, scorable=False)])
    assert metrics["scorable_total"] == 0
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == 1.0
    assert metrics["refusal_rate"] == 0.0


# ---------------------------------------------------------------- 字典快照


def test_dict_oracle_membership():
    lookup = load_dict_oracle("本院字典-2025Q1")
    assert lookup is not None
    assert lookup("A09900", "icd10") is True
    assert lookup("I51300", "icd10") is False  # 字典缺码负样本刻意不在摘录内
    assert lookup("47.09", "icd9cm3") is False
    assert load_dict_oracle("未刷新") is None
    assert load_dict_oracle("不存在的版本") is None


# ---------------------------------------------------------------- 门槛退出码


class _FakeCase:
    def __init__(self, case_id: str):
        self.case_id = case_id
        self.rule_id = "R4"
        self.layer = "确定性层"
        self.expected_verdict = "差异"
        self.is_negative = False
        self.negative_kind = ""
        self.expected_basis = {}


class _FakeReport:
    def __init__(self):
        self.cases = [_FakeCase("a"), _FakeCase("b")]
        self.errors = []
        self.negative_ratio = 0.0

    def kind_counts(self):
        return {}


def test_threshold_exit_code(monkeypatch, tmp_path):
    """门槛不达标 → 非零码；达标 → 0。评测函数被替换为手写结果集。"""
    monkeypatch.setattr(eval_gold, "load_gold_report", lambda: _FakeReport())
    monkeypatch.setattr(eval_gold, "split_by_implemented", lambda cases, impl: (list(cases), []))
    monkeypatch.setattr(eval_gold, "write_reports",
                        lambda results, metrics, report, out_dir=None: {"json": "x", "md": "y", "csv": "z"})

    bad_results = [
        _result("差异", "一致", case_id="fn1"),   # 漏判 → recall 0
        _result("一致", "差异", case_id="fp1"),   # 误报 → precision 0
    ]
    monkeypatch.setattr(eval_gold, "evaluate_case", lambda case, errors: bad_results[0]
                        if case.case_id == "a" else bad_results[1])

    # 计分队列需要 rule_id 在 IMPLEMENTED_RULES 内才会被 split_by_implemented 留下；
    # 这里直接替换 split 行为，让两条都进入 evaluate_case。
    assert main(["--check-thresholds", "--out-dir", str(tmp_path)]) == 1

    good_results = [_result("差异", "差异", case_id="tp1"), _result("一致", "一致", case_id="s1")]
    monkeypatch.setattr(eval_gold, "evaluate_case", lambda case, errors: good_results[0]
                        if case.case_id == "a" else good_results[1])
    assert main(["--check-thresholds", "--out-dir", str(tmp_path)]) == 0
