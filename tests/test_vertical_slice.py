"""端到端竖切回归：真实形态案例 → 带出处的字段级差异 → 落盘产物。

覆盖三件事：
1. 目录投递能读成 CaseBundle（合并单元格、GB18030 生僻字、脏行、超长字段）；
2. R4 主诊断唯一性判定能出一条带 basis_refs 的差异，且出处能点回原文；
3. 结论能落成可核对的 CSV。
"""

from __future__ import annotations

import csv
import json
import os

import pytest

from settle_evidence.adapters.contract import CaseBundleError, require_authoritative_key
from settle_evidence.adapters.file_drop import load_case_bundle
from settle_evidence.core.models import CaseBundle
from settle_evidence.core.schema import StructuredOutputError, validate_verdict
from settle_evidence.evidence.actions import ActionParseError, parse_action_payload
from settle_evidence.evidence.runtime import run_chain
from settle_evidence.evidence.splitter import verify_against_source
from settle_evidence.cli import main

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
RECORDS_PATH = os.path.join(CASE_DIR, "住院诊疗过程.txt")


@pytest.fixture(scope="module")
def loaded():
    bundle, warnings = load_case_bundle(CASE_DIR)
    return bundle, warnings


def test_case_bundle_contract(loaded):
    bundle, _ = loaded
    assert bundle.encounter_no == "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"
    assert bundle.settlement["入院日期"] == "2026-03-01"
    assert bundle.settlement["出院日期"] == "2026-03-12"
    assert bundle.homepage["性别"] == "男"
    assert bundle.homepage["年龄"] == 67
    assert bundle.dict_version == "未刷新"
    assert len(bundle.records) == 4


def test_merged_cell_inherits_but_empty_cell_stays_empty(loaded):
    """合并单元格内的空值要继承；合并范围外的空值不得被上一行错位填上。"""
    bundle, _ = loaded
    entries = bundle.settlement["出院诊断条目"]
    assert entries[3]["是否主诊断"] == "否", "D6 落在合并范围内，应继承 D5 的值"
    assert entries[1]["手术名称"] == "", "E4 不在合并范围内，是真空值，不得被 E3 填上"


def test_gb18030_rare_characters_survive(loaded):
    bundle, _ = loaded
    names = {str(row["名称"]) for row in bundle.charges}
    assert "麝香注射液" in names
    assert "蟾酥注射液" in names
    assert "蕲蛇注射液" in names


def test_long_field_is_not_truncated(loaded):
    bundle, _ = loaded
    longest = max(len(str(row["名称"])) for row in bundle.charges)
    assert longest > 500, f"超长字段被截断了，实际最长 {longest}"


def test_dirty_rows_are_reported_not_swallowed(loaded):
    _, warnings = loaded
    joined = "；".join(warnings)
    assert "非表头行" in joined
    assert "金额为空" in joined
    assert "不是合法日期" in joined
    assert "汇总行" in joined


def test_splitter_offsets_match_source_text(loaded):
    bundle, _ = loaded
    text = open(RECORDS_PATH, encoding="utf-8").read()
    assert verify_against_source(text, bundle.records) is True
    for record in bundle.records:
        start = record["start_index"]
        assert text[start : start + record["char_len"]] == record["text"]


def test_r4_verdict_carries_pointable_basis(loaded):
    bundle, _ = loaded
    result = run_chain(bundle)

    verdict = result.verdict
    assert verdict.verdict == "差异"
    assert verdict.rule_id == "R4"
    assert verdict.field == "出院诊断.主要诊断"
    assert verdict.list_value == "急性ST段抬高型心肌梗死 / 急性前壁心肌梗死"
    assert verdict.home_value == "急性ST段抬高型心肌梗死"
    assert verdict.basis_refs, "差异必须带出处，否则不得计入判定"

    top = verdict.basis_refs[0]
    text = open(RECORDS_PATH, encoding="utf-8").read()
    quoted = text[top.start_index : top.start_index + top.char_len]
    assert "主要诊断" in quoted, "出处必须落在写明主要诊断的原文段落上"
    assert top.record_id == "REC-EXAMPLE-CASE-0001"
    assert top.para_no == 4

    # 判定次序（docs/gold-annotation.md §4）：R1→R12 逐条校验完毕后，
    # 对每一条差异规则回检索填出处并产出终答（多结论，T34/T38）。
    check_tools = [step for step in result.steps if step.tool == "check_rule"]
    assert [step.tool_input["rule_id"] for step in check_tools] == [
        f"R{i}" for i in range(1, 13)
    ]
    search_tools = [step for step in result.steps if step.tool == "search_records"]
    assert search_tools, "差异规则必须回检索回填出处"
    assert {step.tool_input["_for_rule"] for step in search_tools} == {"R4", "R9", "R10"}
    r4_step = check_tools[3]
    assert r4_step.tool_input["rule_id"] == "R4"
    assert r4_step.observation["extras"]["主诊断条目计数"] == 2
    # R1–R3 在重整后的样例上应通过（离院方式/主手术操作标识已填）
    assert all(step.observation["passed"] is True for step in check_tools[:3])
    # 多结论：本例共 3 条差异（R4 主诊断计数 2 / R9 带点写法 / R10 手术码带点）
    assert len(result.verdicts) == 3
    assert {v.rule_id for v in result.verdicts} == {"R4", "R9", "R10"}
    assert result.verdict is result.verdicts[0]  # verdict 为第一条（R4）


def test_action_and_final_are_mutually_exclusive():
    payload = json.dumps({"action": "check_rule", "final": {"field": "x"}})
    with pytest.raises(ActionParseError):
        parse_action_payload(payload)


def test_unparsable_action_raises_instead_of_guessing():
    with pytest.raises(ActionParseError):
        parse_action_payload("这不是 JSON")


def test_verdict_schema_rejects_incomplete_payload():
    with pytest.raises(StructuredOutputError):
        validate_verdict({"field": "x", "verdict": "差异"})


def test_missing_authoritative_key_rejects_the_case():
    with pytest.raises(CaseBundleError):
        require_authoritative_key(CaseBundle(encounter_no=""))


def test_cli_writes_checkable_csv(tmp_path):
    out_path = tmp_path / "verdicts.csv"
    exit_code = main(
        ["run", "--case-dir", CASE_DIR, "--out", str(out_path), "--quiet"]
    )
    assert exit_code == 0
    assert out_path.exists()

    with open(out_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))

    # 多结论：case_001 产出 3 条差异（R4/R9/R10），每条带可点回的出处。
    assert len(rows) == 3
    assert {row["rule_id"] for row in rows} == {"R4", "R9", "R10"}
    for row in rows:
        assert row["verdict"] == "差异"
        assert row["encounter_no"] == "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"
        refs = json.loads(row["basis_refs"])
        assert refs and "start_index" in refs[0], f"{row['rule_id']} 缺出处"
    r4_row = next(row for row in rows if row["rule_id"] == "R4")
    assert "医保办发〔2021〕34 号" in r4_row["rule_basis"]
    assert r4_row["field"] == "出院诊断.主要诊断"
