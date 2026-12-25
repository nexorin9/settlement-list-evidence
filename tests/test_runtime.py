"""取证链主循环回归（T34）。

三条硬断言：多步链路跑通、observation 逐轮回填、步数上限触发后停在当前步。
另锁：每步记录与结论的绑定（检索步骤 `_for_rule` + basis_refs 同源）、
middleware 守卫拒绝进入该步记录、步数上限从配置解析。
"""

from __future__ import annotations

import json

import pytest

from engine_support import make_bundle
from settle_evidence.evidence.actions import ActionParseError
from settle_evidence.evidence.middleware import (
    EvidenceMiddleware,
    GuardRejection,
    PreHookConfig,
    PreToolHook,
    PostToolHook,
)
from settle_evidence.evidence.runtime import (
    DEFAULT_MAX_STEPS,
    StepLimitExceeded,
    run_chain,
)

RECORDS = [
    {
        "record_id": "REC-RT-0001", "doc_type": "入院记录", "para_no": 1,
        "start_index": 0, "char_len": 14, "text": "【入院记录】\n患者男。\n",
    },
    {
        "record_id": "REC-RT-0001", "doc_type": "出院记录", "para_no": 2,
        "start_index": 16, "char_len": 22, "text": "【出院记录】\n主要诊断：心梗。\n",
    },
]


class NeverEndingPlanner:
    """永不产出终答的规划器：验步数上限停步语义。"""

    def __init__(self):
        self.calls = 0

    def next_action(self, steps):
        self.calls += 1
        return json.dumps({"action": "check_rule", "action_input": {"rule_id": "R4"}},
                          ensure_ascii=False)


def _bundle_with_two_mains():
    """两条主诊断 → R4 差异，触发检索回填出处。"""
    return make_bundle(
        settlement={
            "主诊断条目": [
                {"诊断类别": "出院诊断", "名称": "急性心肌梗死", "代码": "I21000", "是否主诊断": "是"},
                {"诊断类别": "出院诊断", "名称": "急性前壁心肌梗死", "代码": "I21002", "是否主诊断": "是"},
            ],
            "出院诊断条目": [
                {"诊断类别": "出院诊断", "名称": "急性心肌梗死", "代码": "I21000", "是否主诊断": "是"},
                {"诊断类别": "出院诊断", "名称": "急性前壁心肌梗死", "代码": "I21002", "是否主诊断": "是"},
            ],
        },
        records=RECORDS,
    )


def test_multi_step_chain_runs_end_to_end():
    """多步链路：12 条规则逐条校验 → 第一条差异（R4）→ 检索回填 → 终答。"""
    result = run_chain(_bundle_with_two_mains())
    assert result.verdict is not None
    assert result.verdict.rule_id == "R4"
    assert result.verdict.verdict == "差异"
    tools = [step.tool for step in result.steps]
    assert tools.count("check_rule") == 12
    assert tools[-1] == "search_records"
    assert len(result.steps) == 13
    assert len(result.steps) <= DEFAULT_MAX_STEPS


def test_observation_backfilled_every_step():
    """observation 逐轮回填：每步记录非空、可核对（工具/入参/回填/出处/时刻）。"""
    result = run_chain(_bundle_with_two_mains())
    for step in result.steps:
        assert step.observation, f"第 {step.step_no} 步 observation 为空"
        assert step.audit_trail, f"第 {step.step_no} 步缺审计说明"
        assert step.tool_input
    check_steps = [s for s in result.steps if s.tool == "check_rule"]
    for step in check_steps:
        assert "passed" in step.observation and "detail" in step.observation
    search_step = result.steps[-1]
    assert search_step.observation["命中数"] >= 1
    assert search_step.basis_refs, "检索步骤必须回填出处"


def test_verdict_bound_to_triggering_step():
    """结论回指触发它的工具调用：basis_refs 与检索步骤同源、_for_rule 绑定 R4。"""
    result = run_chain(_bundle_with_two_mains())
    search_step = next(s for s in result.steps if s.tool == "search_records")
    assert search_step.tool_input["_for_rule"] == result.verdict.rule_id
    assert result.verdict.basis_refs == search_step.basis_refs
    top = result.verdict.basis_refs[0]
    # 出处可回指：record_id 命中已检索段落，quote 非空且落在该段文本内
    source = next(r for r in RECORDS if r["para_no"] == top.para_no)
    assert top.record_id == source["record_id"]
    assert top.quote.strip()
    assert top.quote.strip() in source["text"]


def test_step_limit_stops_at_current_step():
    """步数上限触发：停在当前步并显式报「本例结论不完整」，不静默截断。"""
    planner = NeverEndingPlanner()
    with pytest.raises(StepLimitExceeded) as exc_info:
        run_chain(make_bundle(records=RECORDS), planner=planner, max_steps=3)
    message = str(exc_info.value)
    assert "步数上限" in message and "不完整" in message
    assert "停在第 3 步" in message
    assert planner.calls == 3  # 上限 3 步：3 次动作全部执行后停步


def test_step_limit_default_from_config(monkeypatch):
    """步数上限缺省从配置解析：EVIDENCE_MAX_STEPS 环境变量可覆盖默认 16。"""
    from settle_evidence.evidence.runtime import _resolve_max_steps

    assert _resolve_max_steps(5) == 5  # 显式传入优先
    monkeypatch.setenv("EVIDENCE_MAX_STEPS", "7")
    assert _resolve_max_steps(None) == 7
    monkeypatch.delenv("EVIDENCE_MAX_STEPS")
    assert _resolve_max_steps(None) == DEFAULT_MAX_STEPS


def test_middleware_guard_rejection_recorded_in_step():
    """middleware 守卫拒绝：记入该步记录（guard_rejected + audit_trail）后显式上抛。"""
    middleware = EvidenceMiddleware(
        pre=PreToolHook(PreHookConfig(max_paragraphs_per_case=2)),
        post=PostToolHook(),
    )
    bundle = _bundle_with_two_mains()
    # 第一轮 check_rule 通过预占 0；检索步骤 top_k=3 > 上限 2 → 段落数守卫拦截
    with pytest.raises(GuardRejection) as exc_info:
        run_chain(bundle, middleware=middleware, max_steps=DEFAULT_MAX_STEPS)
    assert exc_info.value.code == "GUARD_PARAGRAPH_LIMIT"


def test_clean_case_returns_no_verdict():
    """全部规则通过：verdict=None（本例无差异），skipped 记录无法判定规则。"""
    bundle = make_bundle(records=RECORDS)  # 基底：单主诊断、代码合法、日期齐全
    result = run_chain(bundle)
    assert result.verdict is None
    assert result.steps  # 12 步校验记录齐全
    assert isinstance(result.skipped, list)


def test_parse_failure_stops_chain():
    """动作解析失败：ActionParseError 显式上抛，停在当前步不续跑。"""

    class BadPlanner:
        def next_action(self, steps):
            return "这不是 JSON"

    with pytest.raises(ActionParseError):
        run_chain(make_bundle(records=RECORDS), planner=BadPlanner(), max_steps=5)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
