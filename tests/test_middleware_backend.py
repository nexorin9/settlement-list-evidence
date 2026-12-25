"""取证链后钩子 middleware 回归（T36）。

三条硬断言：审计元数据落链字段齐全、未确认条目被拦、确认后放行。
隐私边界：审计只落段落 id 与摘要，不落患者可识别原文（quote 不进审计）。
"""

from __future__ import annotations

import pytest

from engine_support import make_bundle
from settle_evidence.core.models import EvidenceVerdict
from settle_evidence.evidence.middleware import (
    EvidenceMiddleware,
    PostToolHook,
)


def _verdict(rule_id: str, field: str) -> EvidenceVerdict:
    return EvidenceVerdict(
        field=field, list_value="A", home_value="B", verdict="差异",
        basis_refs=(), dict_version="本院字典-2025Q1", rule_id=rule_id,
    )


def test_audit_metadata_fields_complete():
    """每次工具调用写一条审计元数据：工具/入参摘要/回填摘要/耗时/结果码/重试/时刻。"""
    post = PostToolHook()
    mw = EvidenceMiddleware(post=post)
    bundle = make_bundle(records=[
        {"record_id": "REC-M-1", "doc_type": "出院记录", "para_no": 1,
         "start_index": 0, "char_len": 8, "text": "出院诊断：心梗。\n"},
    ])
    mw.guarded_run(
        "search_records",
        {"query_terms": ["心梗"], "top_k": 3, "_for_rule": "R4"},
        bundle,
    )
    assert len(post.audit_entries) == 1
    entry = post.audit_entries[0]
    payload = entry.to_dict()
    assert payload["event"] == "TOOL_CALL_AUDIT"
    assert payload["encounter_no"] == bundle.encounter_no
    assert payload["tool"] == "search_records"
    assert payload["tool_input_summary"]["category"] == "病历段落检索"
    assert payload["tool_input_summary"]["_for_rule"] == "R4"
    assert payload["observation_summary"]["命中数"] == 1
    assert payload["elapsed_ms"] >= 0
    assert payload["result_code"] == "OK"
    assert payload["retried"] is False
    assert payload["recorded_at"]


def test_audit_does_not_leak_patient_text():
    """隐私边界：审计落盘内容不含 quote 原文，只落段落 id 与计数。"""
    post = PostToolHook()
    mw = EvidenceMiddleware(post=post)
    bundle = make_bundle(records=[
        {"record_id": "REC-M-2", "doc_type": "入院记录", "para_no": 1,
         "start_index": 0, "char_len": 20, "text": "患者王某某，62岁，主诉胸痛。\n"},
    ])
    mw.guarded_run("search_records", {"query_terms": ["胸痛"], "top_k": 3}, bundle)
    payload = post.audit_entries[0].to_dict()
    text = str(payload)
    assert "王某某" not in text, "审计不得落患者可识别原文"
    assert "主诉胸痛" not in text
    hits = payload["observation_summary"]["hit_paragraph_ids"]
    assert hits and hits[0]["record_id"] == "REC-M-2"
    assert "quote" not in hits[0]  # 只有 id 与偏移，没有引文文本


def test_audit_sink_receives_entry():
    """审计回调：每条工具调用恰好一条元数据交给 sink（T36/T51 落审计链）。"""
    received: list[dict] = []
    post = PostToolHook(audit_sink=received.append)
    mw = EvidenceMiddleware(post=post)
    bundle = make_bundle()
    mw.guarded_run("query_charges", {}, bundle)
    mw.guarded_run("query_charges", {"category": "床位费"}, bundle)
    assert len(received) == 2
    assert all(entry["event"] == "TOOL_CALL_AUDIT" for entry in received)


def test_confirmation_gate_blocks_unconfirmed():
    """未确认条目被拦：列出「哪几条未确认」，不进提交集。"""
    hook = PostToolHook()
    verdicts = [
        _verdict("R4", "出院诊断.主要诊断"),
        _verdict("R9", "出院诊断.诊断代码位结构"),
        _verdict("R11", "医疗收费信息.费用发生日期"),
    ]
    result = hook.confirmation_gate(verdicts, confirmed_keys={"R4|出院诊断.主要诊断"})
    assert result.allowed is False
    assert len(result.unconfirmed) == 2
    assert "R9|出院诊断.诊断代码位结构" in result.unconfirmed
    assert "R11|医疗收费信息.费用发生日期" in result.unconfirmed
    assert "2 条未确认" in result.reason


def test_confirmation_gate_passes_when_all_confirmed():
    """确认后放行：全部条目已勾选 → allowed=True。"""
    hook = PostToolHook()
    verdicts = [_verdict("R4", "出院诊断.主要诊断"), _verdict("R9", "出院诊断.诊断代码位结构")]
    keys = {"R4|出院诊断.主要诊断", "R9|出院诊断.诊断代码位结构"}
    result = hook.confirmation_gate(verdicts, confirmed_keys=keys)
    assert result.allowed is True
    assert result.unconfirmed == []


def test_confirmation_gate_empty_queue():
    """空结论队列：无条目可拦，放行（提交编排层另有「无确认结论拒绝提交」门）。"""
    hook = PostToolHook()
    result = hook.confirmation_gate([], confirmed_keys=set())
    assert result.allowed is True


def test_tool_error_audited_and_reraised():
    """执行异常：记 TOOL_ERROR 审计后原样上抛，不静默吞错。"""
    post = PostToolHook()
    mw = EvidenceMiddleware(post=post)
    bundle = make_bundle()

    def broken(tool, tool_input, case):
        raise ValueError("字典服务返回漂移")

    with pytest.raises(ValueError):
        mw.guarded_run("lookup_dictionary", {"code": "X"}, bundle, executor=broken)
    assert len(post.audit_entries) == 1
    assert post.audit_entries[0].to_dict()["result_code"] == "TOOL_ERROR"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
