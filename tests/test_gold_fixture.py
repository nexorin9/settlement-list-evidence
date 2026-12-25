"""金标准夹具回归：夹具本身合格、规模达标、负样本到位、隔离纪律不被破坏。

这一组测试守的是「判得对」的前置条件：夹具坏掉或被压力集污染时，
后面所有 precision / recall 数字都没有意义。
"""

from __future__ import annotations

import json
import os

import pytest

from tools.gold_fixture import (
    NEGATIVE_KINDS,
    VERDICT_VALUES,
    FixtureError,
    assemble_text,
    load_gold_report,
    validate_case,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLD_DIR = os.path.join(ROOT, "tests", "gold")
STRESS_DIR = os.path.join(ROOT, "tests", "stress")
PROTOCOL_PATH = os.path.join(ROOT, "docs", "gold-annotation.md")

FAILURE_KINDS = (
    "应判不出",
    "应拒答",
    "应判错",
    "字段缺失",
    "口径冲突",
    "字典缺码",
    "编码位错",
)

# 首批 20 例（docs/gold-annotation.md §8）。T17/T18/T19 扩写只增不删：
# 这 20 个 case_id 必须始终在夹具里。
FIRST_BATCH_CASE_IDS = (
    "gold-det-imp-001", "gold-det-imp-002", "gold-det-imp-003", "gold-det-imp-004",
    "gold-det-imp-005", "gold-det-imp-006", "gold-det-imp-007", "gold-det-imp-008",
    "gold-det-hw-001", "gold-det-hw-002", "gold-det-hw-003", "gold-det-hw-004",
    "gold-det-hw-005", "gold-det-hw-006", "gold-det-hw-007", "gold-det-hw-008",
    "gold-sem-hw-001", "gold-sem-hw-002", "gold-sem-hw-003", "gold-sem-hw-004",
)


def test_all_fixtures_pass_self_check(gold_errors):
    assert gold_errors == [], f"夹具自检不通过：{gold_errors}"


def test_first_batch_size_and_provenance(gold_cases):
    imported = [case for case in gold_cases if case.case_kind == "域内案例导入"]
    handwritten = [case for case in gold_cases if case.case_kind == "人工编写"]

    assert len(imported) == 8, "域内案例集应导入 8 例作为起点"
    # T17/T18/T19 扩写后只增不减：人工编写例数从 12 起步、只允许增长；
    # 首批 20 例的 case_id 逐一在位（见 FIRST_BATCH_CASE_IDS）。
    assert len(handwritten) >= 12, "首批应人工编写 12 例脱敏案例（扩写后只增不减）"
    by_id = {case.case_id for case in gold_cases}
    missing = [case_id for case_id in FIRST_BATCH_CASE_IDS if case_id not in by_id]
    assert not missing, f"首批 20 例被删除：{missing}"
    assert len(gold_cases) >= 20, "夹具合计不少于首批 20 例"

    for case in imported:
        assert "settlement_qc_cases.json" in case.source, "导入例必须写清来源文件"


def test_every_case_carries_basis_and_source(gold_cases):
    for case in gold_cases:
        basis = case.expected_basis
        assert basis["basis_file"].strip(), f"{case.case_id} 缺依据文件"
        assert basis["basis_doc_no"].strip(), f"{case.case_id} 缺文号"
        assert basis["basis_clause"].strip(), f"{case.case_id} 缺条款"
        assert basis["rule_id"] == case.rule_id, f"{case.case_id} 依据与规则对不上"
        assert case.source.strip(), f"{case.case_id} 缺来源"
        assert case.expected_verdict in VERDICT_VALUES


def test_handwritten_cases_have_pointable_basis(gold_cases):
    """手写 12 例是段落型：每条出处都要能点回原文并逐字相符。"""
    handwritten = [case for case in gold_cases if case.case_kind == "人工编写"]
    assert len(handwritten) >= 12  # 扩写后只增不减

    for case in handwritten:
        if case.expected_basis["basis_ref_kind"] != "段落":
            continue
        assert case.basis_refs, f"{case.case_id} 是段落型样例却没带出处"
        text = assemble_text(case.input["records"])
        for ref in case.basis_refs:
            start, length = int(ref["start_index"]), int(ref["char_len"])
            assert text[start : start + length] == ref["quote"], (
                f"{case.case_id} 的出处在原文里对不上"
            )


def test_paragraph_offsets_match_source_text(gold_cases):
    """每段的 start_index / char_len 必须与原文切片一致。"""
    for case in gold_cases:
        text = assemble_text(case.input["records"])
        for record in case.input["records"]:
            start, length = int(record["start_index"]), int(record["char_len"])
            assert text[start : start + length] == record["text"], (
                f"{case.case_id} 段落 {record['para_no']} 偏移与原文不符"
            )


def test_negative_ratio_meets_threshold(gold_report):
    assert gold_report.negative_ratio >= 0.5, (
        f"负样本占比只有 {gold_report.negative_ratio:.0%}，低于 50% 门槛"
    )


def test_all_failure_kinds_are_covered(gold_report):
    counts = gold_report.kind_counts()
    for kind in FAILURE_KINDS:
        assert counts.get(kind, 0) >= 1, f"负样本类别「{kind}」首批一例都没有"


def test_reject_cases_expect_undecidable(gold_cases):
    """应判不出 / 应拒答 的期望结论必须是「无法判定」，不许二选一。"""
    for case in gold_cases:
        if case.negative_kind in ("应判不出", "应拒答"):
            assert case.expected_verdict == "无法判定", (
                f"{case.case_id} 属 {case.negative_kind}，期望结论应为「无法判定」"
            )


def test_negative_kind_must_be_declared(gold_cases):
    for case in gold_cases:
        if case.is_negative:
            assert case.negative_kind in NEGATIVE_KINDS, (
                f"{case.case_id} 是负样本但 negative_kind 不在允许集合内"
            )
        else:
            assert case.negative_kind == "", f"{case.case_id} 非负样本不该带类别"


def test_broken_fixture_is_classified_as_fixture_error():
    """缺字段样例直接判为夹具错误，不进判定。"""
    broken = {
        "case_id": "broken-001",
        "layer": "确定性层",
        "rule_id": "R4",
        "case_kind": "人工编写",
        "input": {"encounter_no": "X-01"},
        "expected_verdict": "差异",
        "expected_basis": {},
        "is_negative": True,
        "negative_kind": "",
        "source": "手工构造",
    }
    with pytest.raises(FixtureError):
        validate_case(broken)


def test_illegal_verdict_is_rejected():
    broken = {
        "case_id": "broken-002",
        "layer": "确定性层",
        "rule_id": "R4",
        "case_kind": "人工编写",
        "input": {
            "encounter_no": "X-01",
            "settlement": {},
            "homepage": {},
            "charges": [],
            "records": [],
            "dict_version": "未刷新",
        },
        "expected_verdict": "看起来没问题",
        "expected_basis": {
            "basis_ref_kind": "条款",
            "rule_id": "R4",
            "basis_file": "x.md",
            "basis_doc_no": "x",
            "basis_clause": "x",
            "basis_refs": [],
            "note": "",
        },
        "is_negative": False,
        "negative_kind": "",
        "source": "手工构造",
    }
    with pytest.raises(FixtureError):
        validate_case(broken)


def test_broken_fixture_does_not_enter_cases(tmp_path):
    """坏夹具进 errors，不进 cases——不许被算进准确率分母。"""
    broken_dir = tmp_path / "gold"
    broken_dir.mkdir()
    (broken_dir / "deterministic.json").write_text(
        json.dumps(
            {
                "cases": [
                    {"case_id": "only-case-id"},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    report = load_gold_report(str(broken_dir))
    assert report.cases == []
    assert report.errors and "缺字段" in report.errors[0]


def test_stress_set_is_isolated_from_gold():
    """压力集不得写进金标准目录，也不得承载期望结论。"""
    gold_files = set(os.listdir(GOLD_DIR))
    assert "stress_cases.json" not in gold_files
    assert "generated" not in gold_files

    generator = os.path.join(STRESS_DIR, "gen_stress_cases.py")
    assert os.path.isfile(generator), "压力集生成器缺失"

    import importlib.util

    spec = importlib.util.spec_from_file_location("gen_stress_cases", generator)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    cases = module.build(15)
    assert len(cases) == 15
    for case in cases:
        assert case["expected_verdict"] is None, "压力集不得承载期望结论"
        assert case["expected_basis"] is None, "压力集不得承载依据"
    assert len({case["shape"] for case in cases}) == len(module.SHAPES)


def test_annotation_protocol_documents_process_and_expansion_plan():
    assert os.path.isfile(PROTOCOL_PATH), "标注协议缺失"
    text = open(PROTOCOL_PATH, encoding="utf-8").read()

    for keyword in ("双人标注", "仲裁", "分歧处理句式", "扩写计划"):
        assert keyword in text, f"标注协议缺「{keyword}」章节"

    assert "≥50" in text, "扩写计划须写明终量 ≥50 例"
    assert "≥50%" in text, "扩写计划须写明负样本 ≥50%"
    for task_id in ("T17", "T18", "T19"):
        assert task_id in text, f"扩写计划须分派到 {task_id}"


# ---------------------------------------------------------------- T17/T18/T19 扩写终量断言


def test_expansion_total_size_meets_targets(gold_cases):
    """扩写终量（协议 §6.1 + T17/T18）：确定性层 ≥50 例、语义层 ≥20 例、合计 ≥50 例。"""
    deterministic = [case for case in gold_cases if case.layer == "确定性层"]
    semantic = [case for case in gold_cases if case.layer == "语义层"]
    assert len(deterministic) >= 50, (
        f"确定性层只有 {len(deterministic)} 例，低于 T17 终量 50 例"
    )
    assert len(semantic) >= 20, (
        f"语义层只有 {len(semantic)} 例，低于 T18 终量 20 例"
    )
    assert len(gold_cases) >= 50, f"夹具合计只有 {len(gold_cases)} 例"


def test_every_deterministic_rule_is_covered(gold_cases):
    """R1–R12 每条规则在确定性层至少命中一例；R13/R14 在语义层至少一例。"""
    deterministic_rule_ids = {
        case.rule_id for case in gold_cases if case.layer == "确定性层"
    }
    for rule_id in (
        "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11", "R12",
    ):
        assert rule_id in deterministic_rule_ids, (
            f"确定性层缺 {rule_id} 的样例（每条规则至少 1 例）"
        )
    all_rule_ids = {case.rule_id for case in gold_cases}
    for rule_id in ("R13", "R14"):
        assert rule_id in all_rule_ids, f"语义层缺 {rule_id} 的样例"


def test_every_case_has_three_field_groups_complete(gold_cases):
    """每例字段齐全三项断言：案例级字段 / 依据级字段 / 输入级字段均存在且可用。"""
    for case in gold_cases:
        payload = case.to_dict()

        # 断言一：案例级字段（标识、层、规则、结论、来源）
        for key in ("case_id", "layer", "rule_id", "case_kind", "expected_verdict", "source"):
            assert str(payload.get(key, "")).strip(), (
                f"{case.case_id} 案例级字段 {key} 缺失或为空"
            )
        assert isinstance(payload.get("is_negative"), bool), (
            f"{case.case_id} is_negative 必须是布尔值"
        )

        # 断言二：依据级字段（形态、文件、文号、条款、出处、备注）
        basis = payload.get("expected_basis") or {}
        for key in ("basis_ref_kind", "rule_id", "basis_file", "basis_doc_no", "basis_clause"):
            assert str(basis.get(key, "")).strip(), (
                f"{case.case_id} 依据级字段 {key} 缺失或为空"
            )
        assert isinstance(basis.get("basis_refs"), list), (
            f"{case.case_id} basis_refs 必须是数组"
        )
        assert "note" in basis, f"{case.case_id} 依据缺 note 字段"

        # 断言三：输入级字段（权威键、两表、明细、段落、字典版本）
        inp = payload.get("input") or {}
        for key in ("encounter_no", "dict_version"):
            assert str(inp.get(key, "")).strip(), (
                f"{case.case_id} 输入级字段 {key} 缺失或为空"
            )
        for key in ("settlement", "homepage"):
            assert isinstance(inp.get(key), dict), (
                f"{case.case_id} 输入级字段 {key} 必须是对象"
            )
        for key in ("charges", "records"):
            assert isinstance(inp.get(key), list), (
                f"{case.case_id} 输入级字段 {key} 必须是数组"
            )
