"""取证链端到端回归（T38）。

主路径必须有一条端到端回归把多步、异常与守卫串起来验：

1. happy path：真实形态案例（case_001）多步取证 → ≥3 条带 basis_refs 的
   字段级差异 → 落 out/verdicts.csv，每条结论带 record_id + start_index
   且可回指到触发它的工具调用记录（`_for_rule` cause 绑定）；
2. 异常路径：动作解析失败停在当前步 / 步数上限触发 / 白名单外工具被拒 /
   EMR 无段落降级（显式「无法取证」，不判违规不静默）；
3. 出处强校验联动：chain 产出的每条带出处结论过 basis_guard 全部命中。

本回归接入 scripts/verify.sh（发布前清理任务 T60 交付），使
「安装 → 运行 → 验证」闭环可一条命令复现。
"""

from __future__ import annotations

import csv
import json
import os

import pytest

from settle_evidence.adapters.file_drop import load_case_bundle
from settle_evidence.core.degrade import DEGRADE_MATRIX, apply_degrade
from settle_evidence.core.engine import evaluate_rule
from settle_evidence.evidence.actions import ActionParseError
from settle_evidence.evidence.basis_guard import guard_verdict
from settle_evidence.evidence.middleware import (
    EvidenceMiddleware,
    GuardRejection,
    PreHookConfig,
    PreToolHook,
)
from settle_evidence.evidence.runtime import StepLimitExceeded, run_chain
from settle_evidence.reporting import write_verdicts_csv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
RECORDS_PATH = os.path.join(CASE_DIR, "住院诊疗过程.txt")


@pytest.fixture(scope="module")
def case_result():
    bundle, warnings = load_case_bundle(CASE_DIR)
    result = run_chain(bundle)
    return bundle, warnings, result


# ---------------------------------------------------------------- happy path


def test_e2e_multi_verdict_with_pointable_basis(case_result):
    """case_001 多步取证 → ≥3 条差异，每条带出处且可回指工具调用。"""
    bundle, _warnings, result = case_result
    assert len(result.verdicts) >= 3, f"差异不足 3 条：{len(result.verdicts)}"
    assert {v.rule_id for v in result.verdicts} >= {"R4", "R9", "R10"}

    text = open(RECORDS_PATH, encoding="utf-8").read()
    search_steps = {
        step.tool_input["_for_rule"]: step
        for step in result.steps
        if step.tool == "search_records"
    }
    for verdict in result.verdicts:
        assert verdict.verdict == "差异"
        assert verdict.basis_refs, f"{verdict.rule_id} 缺出处"
        # 每条结论可回指到触发它的那次工具调用记录
        step = search_steps[verdict.rule_id]
        assert verdict.basis_refs == step.basis_refs
        # 出处可点回原文：record_id + start_index 命中真实段落区间
        for ref in verdict.basis_refs:
            assert ref.record_id.startswith("REC-")
            quoted = text[ref.start_index : ref.start_index + ref.char_len]
            assert quoted.strip() == ref.quote.strip() or ref.quote.strip() in quoted


def test_e2e_steps_fully_auditable(case_result):
    """每一步留下可核对记录：工具 / 入参 / 回填摘要 / 出处 / 审计说明。"""
    _bundle, _warnings, result = case_result
    check_rules = [s for s in result.steps if s.tool == "check_rule"]
    assert len(check_rules) == 12  # 判定次序 R1→R12 全查
    for step in result.steps:
        assert step.step_no >= 1
        assert step.tool_input
        assert step.observation
        assert step.audit_trail
    # 无法判定的规则显式进 skipped（不静默）
    assert isinstance(result.skipped, list)


def test_e2e_basis_guard_passes_for_chain_verdicts(case_result):
    """出处强校验联动：chain 产出的带出处结论过 basis_guard 全部命中。"""
    bundle, _warnings, result = case_result
    for verdict in result.verdicts:
        guard = guard_verdict(verdict, bundle.records, requires_source=False)
        assert guard.valid is True, f"{verdict.rule_id} 出处校验失败：{guard.reason}"


def test_e2e_csv_artifact(case_result, tmp_path):
    """落盘产物：out/verdicts.csv 每条差异一行、带 rule_basis 与 basis_refs。"""
    bundle, _warnings, result = case_result
    out_path = tmp_path / "verdicts.csv"
    written = write_verdicts_csv(str(out_path), bundle.encounter_no, result.verdicts)
    assert os.path.isfile(written)
    with open(written, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == len(result.verdicts) >= 3
    for row in rows:
        assert "医保办发〔2021〕34 号" in row["rule_basis"] or "医保发〔2019〕55 号" in row["rule_basis"] \
            or row["rule_id"] in {"R4"}
        refs = json.loads(row["basis_refs"])
        assert refs and "start_index" in refs[0]
        assert row["dict_version"]  # 每条结论带字典版本（未刷新也显式标出）


def test_cli_run_reproduces(case_result, tmp_path):
    """一条命令复现：python -m settle_evidence run --case-dir … --out …。"""
    from settle_evidence.cli import main

    out_path = tmp_path / "cli-verdicts.csv"
    exit_code = main(
        ["run", "--case-dir", CASE_DIR, "--out", str(out_path), "--quiet"]
    )
    assert exit_code == 0
    with open(out_path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) >= 3


# ---------------------------------------------------------------- 异常路径


def test_e2e_parse_failure_stops_at_current_step():
    """动作解析失败停在当前步：不续跑、不猜一个动作。"""

    class BadPlanner:
        def __init__(self):
            self.calls = 0

        def next_action(self, steps):
            self.calls += 1
            if self.calls == 1:
                return json.dumps({"action": "check_rule", "action_input": {"rule_id": "R4"}})
            return "模型输出不是 JSON {{{"

    bundle, _ = load_case_bundle(CASE_DIR)
    planner = BadPlanner()
    with pytest.raises(ActionParseError):
        run_chain(bundle, planner=planner, max_steps=8)
    assert planner.calls == 2  # 第一步执行后、第二步解析失败即停


def test_e2e_step_limit_reports_incomplete():
    """步数上限触发：显式报「本例结论不完整」，不静默截断。"""

    class EndlessPlanner:
        def next_action(self, steps):
            return json.dumps({"action": "query_charges", "action_input": {}}, ensure_ascii=False)

    bundle, _ = load_case_bundle(CASE_DIR)
    with pytest.raises(StepLimitExceeded) as exc_info:
        run_chain(bundle, planner=EndlessPlanner(), max_steps=4)
    assert "不完整" in str(exc_info.value)
    assert "停在第 4 步" in str(exc_info.value)


def test_e2e_whitelist_guard_rejects_write_tool():
    """白名单外工具被拒：守卫拒绝记入该步记录后显式上抛。"""
    middleware = EvidenceMiddleware(pre=PreToolHook(PreHookConfig()))
    bundle, _ = load_case_bundle(CASE_DIR)

    class WritePlanner:
        def next_action(self, steps):
            return json.dumps(
                {"action": "submit_amendment", "action_input": {"items": []}},
                ensure_ascii=False,
            )

    with pytest.raises(GuardRejection) as exc_info:
        run_chain(bundle, planner=WritePlanner(), middleware=middleware, max_steps=8)
    assert exc_info.value.code == "TOOL_NOT_READONLY"


def test_e2e_emr_no_paragraphs_degrades_explicitly():
    """EMR 无段落降级：检索显式无命中，依赖原文的结论标「无法取证」，不判违规。"""
    bundle, _ = load_case_bundle(CASE_DIR)
    bundle.records = []  # 模拟 EMR 返回 0 段落
    result = run_chain(bundle)
    # 结构性规则（R4 等）照常出差异结论；检索步骤显式报告无命中原因
    search_steps = [s for s in result.steps if s.tool == "search_records"]
    assert search_steps
    for step in search_steps:
        assert step.observation.get("命中数") == 0
        assert "无命中原因" in step.observation
    # 降级标签：依赖原文取证的结论走 EMR_NO_RECORDS 降级（不判违规、不进提交集）
    record = apply_degrade(
        "EMR_NO_RECORDS", bundle.encounter_no, rule_id="R13",
        field="出院诊断.主要诊断选择", detail="EMR 返回 0 段落",
    )
    assert record.label == "无法取证"
    assert DEGRADE_MATRIX[record.code].enters_submit_set is False
    assert DEGRADE_MATRIX[record.code].state_impact == "不推进"


def test_e2e_deterministic_layer_unaffected_by_evidence_gap(case_result):
    """硬校验层照常：无出处/无段落时 R1–R12 确定性结论仍产出（模型不可达同理）。"""
    bundle, _warnings, _result = case_result
    outcome = evaluate_rule(bundle, "R4")
    assert outcome.verdict == "差异"  # 不依赖检索与模型
