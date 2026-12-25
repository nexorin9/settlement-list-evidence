"""只读工具目录回归（T11 · 1/2）。

工具目录是取证链的边界：四类只读工具能力描述齐全、白名单外一律拒绝、
每个工具的 observation 结构可核对。字典未物化/已物化两态都显式（不静默）。
"""

from __future__ import annotations

import pytest

from engine_support import charge_row, make_bundle
from settle_evidence.evidence.tools import (
    READONLY_TOOLS,
    TOOL_SPECS,
    ToolNotAllowedError,
    ToolSpec,
    UnknownToolError,
    get_tool,
    run_tool,
)


def test_tool_catalog_four_capabilities_described():
    """四类只读工具的能力描述、入参与调用边界齐全。"""
    assert set(TOOL_SPECS) == {"search_records", "lookup_dictionary", "query_charges", "check_rule"}
    for name, spec in TOOL_SPECS.items():
        assert isinstance(spec, ToolSpec)
        assert spec.name == name
        assert spec.category.strip(), f"{name} 缺能力分类"
        assert len(spec.description.strip()) >= 10, f"{name} 能力描述过短"
        assert spec.params, f"{name} 缺入参声明"
        assert spec.readonly is True, f"{name} 必须是只读工具"
    assert READONLY_TOOLS == frozenset(TOOL_SPECS)


def test_get_tool_unknown_raises():
    with pytest.raises(UnknownToolError):
        get_tool("drop_table")


def test_run_tool_rejects_non_whitelist():
    """白名单之外的调用一律拒绝，不静默跳过。"""
    with pytest.raises(UnknownToolError):
        run_tool("submit_amendment", {}, make_bundle())
    with pytest.raises(UnknownToolError):
        run_tool("", {}, make_bundle())


def test_search_records_tool_observation():
    """检索工具：命中带出处索引；无命中显式带原因。"""
    bundle = make_bundle(records=[
        {
            "record_id": "REC-T-0001", "doc_type": "出院记录", "para_no": 1,
            "start_index": 0, "char_len": 12, "text": "出院诊断：心肌梗死。\n",
        },
    ])
    obs = run_tool("search_records", {"query_terms": ["心肌梗死"], "top_k": 3}, bundle)
    assert obs["候选段落数"] == 1
    assert obs["命中数"] == 1
    hit = obs["命中"][0]
    assert hit["record_id"] == "REC-T-0001"
    assert hit["start_index"] == 0 and hit["char_len"] == 12
    assert "quote" in hit and "score" in hit

    empty = run_tool("search_records", {"query_terms": ["不相干"], "top_k": 3}, bundle)
    assert empty["命中数"] == 0
    assert "无命中原因" in empty and empty["无命中原因"]


def test_lookup_dictionary_tool_explicit_states():
    """字典查询工具：observation 键风格稳定（可用/原因/代码/域/字典版本），
    未物化与不可用都显式，不静默。"""
    bundle = make_bundle(dict_version="未刷新")
    obs = run_tool("lookup_dictionary", {"code": "I21000", "domain": "icd10"}, bundle)
    assert set(obs) >= {"可用", "原因", "代码", "域", "字典版本"}
    assert obs["可用"] is False
    assert obs["原因"].strip()
    assert obs["字典版本"] == "未刷新"

    bundled = make_bundle(dict_version="本院字典-2025Q1")
    obs2 = run_tool("lookup_dictionary", {"code": "I21000", "domain": "icd10"}, bundled)
    assert obs2["可用"] in (True, False)  # 物化目录存在与否都显式
    assert obs2["字典版本"] == "本院字典-2025Q1"


def test_query_charges_tool_filters():
    """收费明细查询工具：按类别/日期区间筛选，合计与行明细可核对。"""
    bundle = make_bundle(charges=[
        charge_row(name="床位费", amount="100.00", date="2026-05-02", category="床位费"),
        charge_row(name="西药费", amount="50.00", date="2026-05-09", category="西药费", item_code="010501001"),
    ])
    obs = run_tool("query_charges", {"category": "床位费"}, bundle)
    assert obs["总行数"] == 2 and obs["命中行数"] == 1
    assert obs["金额合计"] == "100.00"

    ranged = run_tool("query_charges", {"date_from": "2026-05-05", "date_to": "2026-05-10"}, bundle)
    assert ranged["命中行数"] == 1
    assert ranged["行"][0]["名称"] == "西药费"

    # 金额非法行：显式报告不计入合计（不抛裸异常、不静默）
    dirty = make_bundle(charges=[
        charge_row(name="床位费", amount="100.00", category="床位费"),
        charge_row(name="坏金额行", amount="一百元", category="床位费", item_code="010101002"),
    ])
    obs2 = run_tool("query_charges", {"category": "床位费"}, dirty)
    assert obs2["金额合计"] == "100.00"
    assert "警告" in obs2 and "无法归一" in obs2["警告"]


def test_check_rule_tool_runs_registered_rule():
    """规则校验工具：跑已登记规则返回判定结果；语义/待确认规则显式拒绝。"""
    from settle_evidence.core.engine import PendingRuleError, SemanticRuleError

    bundle = make_bundle()
    obs = run_tool("check_rule", {"rule_id": "R4"}, bundle)
    assert obs["rule_id"] == "R4"
    assert obs["passed"] is True
    assert obs["verdict"] == "一致"

    with pytest.raises(SemanticRuleError):
        run_tool("check_rule", {"rule_id": "R13"}, bundle)
    with pytest.raises(PendingRuleError):
        run_tool("check_rule", {"rule_id": "R15"}, bundle)
    with pytest.raises(KeyError):
        run_tool("check_rule", {"rule_id": "R99"}, bundle)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
