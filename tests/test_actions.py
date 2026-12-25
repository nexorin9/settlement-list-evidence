"""结构化动作解析回归（T11 · 2/2）。

动作与终答互斥（同现即抛 ActionParseError）、非法 JSON 显式报错
（错误信息带原始片段与失败位置）、终答走 schema 校验——三条硬语义。
这是源产品 ChatOutputParser.parse（OutputParserException）机制的融合改写
（spec.md §9 开源对照）：围栏提取沿用，动作换中文语义 Action。
"""

from __future__ import annotations

import json

import pytest

from settle_evidence.core.models import EvidenceVerdict
from settle_evidence.evidence.actions import (
    Action,
    ActionParseError,
    parse_action_payload,
)


def test_valid_action_parsed():
    raw = json.dumps({"action": "search_records", "action_input": {"query_terms": ["主要诊断"]}, "log": "回原文取证"}, ensure_ascii=False)
    parsed = parse_action_payload(raw)
    assert isinstance(parsed, Action)
    assert parsed.tool == "search_records"
    assert parsed.tool_input == {"query_terms": ["主要诊断"]}
    assert parsed.log == "回原文取证"


def test_valid_final_parsed_as_verdict():
    final = {
        "field": "出院诊断.主要诊断",
        "list_value": "A / B",
        "home_value": "A",
        "verdict": "差异",
        "basis_refs": [],
        "dict_version": "本院字典-2025Q1",
        "rule_id": "R4",
    }
    parsed = parse_action_payload(json.dumps({"final": final}, ensure_ascii=False))
    assert isinstance(parsed, EvidenceVerdict)
    assert parsed.rule_id == "R4"
    assert parsed.verdict == "差异"


def test_action_and_final_mutually_exclusive():
    """动作与终答同时出现 → ActionParseError，停在当前步。"""
    raw = json.dumps({"action": "check_rule", "final": {"field": "x"}}, ensure_ascii=False)
    with pytest.raises(ActionParseError) as exc_info:
        parse_action_payload(raw)
    assert "同时包含" in str(exc_info.value)


def test_neither_action_nor_final_raises():
    raw = json.dumps({"thought": "我先想想"}, ensure_ascii=False)
    with pytest.raises(ActionParseError) as exc_info:
        parse_action_payload(raw)
    assert "既无动作也无终答" in str(exc_info.value)


def test_invalid_json_raises_with_snippet_and_position():
    """非法 JSON：错误信息带原始输出片段与失败位置，不猜一个动作。"""
    with pytest.raises(ActionParseError) as exc_info:
        parse_action_payload('{"action": "check_rule", ')
    message = str(exc_info.value)
    assert "不是合法 JSON" in message
    assert "位置" in message
    assert "action" in message  # 原始片段回显


def test_non_object_payload_raises():
    with pytest.raises(ActionParseError):
        parse_action_payload("[1, 2, 3]")
    with pytest.raises(ActionParseError):
        parse_action_payload('"只是字符串"')


def test_fenced_json_accepted():
    """```json 围栏沿用源产品机制；无围栏按纯 JSON。"""
    raw = "```json\n" + json.dumps({"action": "check_rule", "action_input": {"rule_id": "R4"}}, ensure_ascii=False) + "\n```"
    parsed = parse_action_payload(raw)
    assert isinstance(parsed, Action)
    assert parsed.tool_input == {"rule_id": "R4"}


def test_action_field_validation():
    """动作字段类型校验：action 非空字符串、action_input 对象、log 字符串。"""
    with pytest.raises(ActionParseError):
        parse_action_payload(json.dumps({"action": "", "action_input": {}}))
    with pytest.raises(ActionParseError):
        parse_action_payload(json.dumps({"action": "x", "action_input": "不是对象"}))
    with pytest.raises(ActionParseError):
        parse_action_payload(json.dumps({"action": "x", "action_input": {}, "log": 123}))


def test_final_schema_violation_wrapped_as_parse_error():
    """终答结构不合 schema → ActionParseError（携带 schema 错误原因），不塞半成品。"""
    raw = json.dumps({"final": {"field": "x", "verdict": "非法取值"}}, ensure_ascii=False)
    with pytest.raises(ActionParseError) as exc_info:
        parse_action_payload(raw)
    assert "终答结构不合约定" in str(exc_info.value)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
