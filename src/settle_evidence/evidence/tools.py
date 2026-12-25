"""只读工具目录。

取证链每一步只能调这四类只读工具：病历段落检索、字典查询、收费明细查询、
规则校验。任何写操作都不在这里——写回由病案修正申请通道单独承担。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

from ..core.engine import evaluate_rule
from ..core.models import CaseBundle
from .retriever import search_records


@dataclass(frozen=True)
class ToolSpec:
    """一个只读工具的能力描述与调用边界。"""

    name: str
    category: str
    description: str
    params: tuple[str, ...]
    readonly: bool = True


TOOL_SPECS: dict[str, ToolSpec] = {
    "search_records": ToolSpec(
        name="search_records",
        category="病历段落检索",
        description="在住院诊疗过程原文里检索段落，返回带 record_id 与 start_index 的命中",
        params=("query_terms", "top_k"),
    ),
    "lookup_dictionary": ToolSpec(
        name="lookup_dictionary",
        category="字典查询",
        description="查询医保编码字典条目；字典注册表未接入时返回显式的未接入观察",
        params=("code", "domain"),
    ),
    "query_charges": ToolSpec(
        name="query_charges",
        category="收费明细查询",
        description="按费用类别或日期区间筛选收费明细行",
        params=("category", "date_from", "date_to"),
    ),
    "check_rule": ToolSpec(
        name="check_rule",
        category="规则校验",
        description="跑一条已登记依据的确定性规则，返回判定结果与需要在原文里找的词",
        params=("rule_id",),
    ),
}

# 只读白名单：取证链只允许调这些工具。
READONLY_TOOLS = frozenset(TOOL_SPECS)


class ToolNotAllowedError(Exception):
    """调用了白名单之外的工具。"""


class UnknownToolError(Exception):
    """工具目录里没有这个工具。"""


def get_tool(name: str) -> ToolSpec:
    """取工具说明；未知工具显式报错。"""
    try:
        return TOOL_SPECS[name]
    except KeyError as exc:
        raise UnknownToolError(f"工具 {name} 不在只读工具目录内") from exc


def _tool_search_records(case: CaseBundle, tool_input: dict[str, Any]) -> dict[str, Any]:
    query_terms = list(tool_input.get("query_terms") or [])
    top_k = int(tool_input.get("top_k") or 3)
    outcome = search_records(case.records, query_terms, top_k=top_k)
    observation = {
        "候选段落数": outcome.candidate_count,
        "查询词": list(outcome.query_terms),
        "命中数": len(outcome.hits),
        "命中": [
            {
                "record_id": hit["record_id"],
                "doc_type": hit["doc_type"],
                "para_no": hit["para_no"],
                "start_index": hit["start_index"],
                "char_len": hit["char_len"],
                "quote": str(hit["text"]).strip(),
                "score": hit["score"],
            }
            for hit in outcome.hits
        ],
    }
    if outcome.is_empty:
        # 无命中显式报告原因，不返回任意段落、不抛裸异常。
        observation["无命中原因"] = outcome.empty_reason
    return observation


def _tool_lookup_dictionary(case: CaseBundle, tool_input: dict[str, Any]) -> dict[str, Any]:
    code = str(tool_input.get("code") or "")
    domain = str(tool_input.get("domain") or "")
    if case.dict_version == "未刷新":
        return {
            "可用": False,
            "原因": "字典版本未刷新（注册表未接入或上次刷新失败）",
            "代码": code,
            "域": domain,
            "字典版本": case.dict_version,
        }

    # T55 接线：物化目录里存在对应域文件时，用 DictStore.lookup 返回真实会员
    # 结果（可用/不可用/版本未知三态 + 版本号）；不存在时保留原显式提示。
    # 目录来源：tool_input 显式注入优先，其次配置默认物化目录（data/dict）。
    dict_dir = str(tool_input.get("dict_dir") or "").strip()
    if not dict_dir:
        try:
            from ..config import load_config

            cfg = load_config()
            candidate = cfg.resolve(cfg.dict_dir)
        except Exception:  # noqa: BLE001 - 配置不可读时按「未物化」处理，不抛裸异常
            candidate = ""
        if candidate and os.path.isdir(candidate):
            dict_dir = candidate
    if dict_dir:
        from ..dict.refresh import DictionaryRefreshError
        from ..dict.snapshot import DictStore

        try:
            store = DictStore(dict_dir)
        except DictionaryRefreshError as exc:
            # 物化目录路径不合法（符号链接/越界等）：显式报告，不静默。
            return {
                "可用": False,
                "原因": f"字典物化目录不可用：{exc}",
                "代码": code,
                "域": domain,
                "字典版本": case.dict_version,
            }
        if store.has_domain(domain):
            member = store.lookup(code, domain)  # True=在版本内 / False=不在 / None=版本未知
            dict_version = store.version(domain) or "未知"
            if member is True:
                reason = f"编码在字典版本 {dict_version} 内"
            elif member is False:
                reason = f"字典版本 {dict_version} 无此码"
            else:
                reason = "字典版本未知（物化文件未给版本号），会员状态无法落款"
            return {
                "可用": member is True,
                "原因": reason,
                "代码": code,
                "域": domain,
                "字典版本": dict_version,
                # 新增键（允许）：三态会员状态与摘要哈希，供取证链预筛回指。
                "会员状态": member,
                "摘要哈希": store.summary_hash(domain) or "",
            }
    return {
        "可用": False,
        "原因": "字典条目本地物化目录尚未建立",
        "代码": code,
        "域": domain,
        "字典版本": case.dict_version,
    }


def _tool_query_charges(case: CaseBundle, tool_input: dict[str, Any]) -> dict[str, Any]:
    from decimal import Decimal, InvalidOperation

    def _amount(value: Any) -> Decimal | None:
        """金额按十进制解析（字符串/Decimal/int 都收），非法显式跳过并报告。"""
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value
        try:
            return Decimal(str(value).strip())
        except InvalidOperation:
            return None

    category = tool_input.get("category")
    date_from = tool_input.get("date_from")
    date_to = tool_input.get("date_to")
    rows = case.charges
    if category:
        rows = [row for row in rows if row.get("费用类别") == category]
    if date_from:
        rows = [row for row in rows if str(row.get("发生日期") or "") >= str(date_from)]
    if date_to:
        rows = [row for row in rows if str(row.get("发生日期") or "") <= str(date_to)]

    total = Decimal("0")
    invalid_amounts = 0
    for row in rows:
        amount = _amount(row.get("金额"))
        if amount is None:
            if row.get("金额") not in (None, ""):
                invalid_amounts += 1
            continue
        total += amount

    observation = {
        "总行数": len(case.charges),
        "命中行数": len(rows),
        "金额合计": str(total),
        "行": [
            {
                "项目码": row.get("项目码"),
                "名称": row.get("名称"),
                "金额": str(row.get("金额")),
                "发生日期": row.get("发生日期"),
                "费用类别": row.get("费用类别"),
            }
            for row in rows
        ],
    }
    if invalid_amounts:
        observation["警告"] = f"{invalid_amounts} 行金额无法归一，未计入合计（显式报告）"
    return observation


def _tool_check_rule(case: CaseBundle, tool_input: dict[str, Any]) -> dict[str, Any]:
    rule_id = str(tool_input.get("rule_id") or "")
    outcome = evaluate_rule(case, rule_id)
    return outcome.to_dict()


_HANDLERS: dict[str, Callable[[CaseBundle, dict[str, Any]], dict[str, Any]]] = {
    "search_records": _tool_search_records,
    "lookup_dictionary": _tool_lookup_dictionary,
    "query_charges": _tool_query_charges,
    "check_rule": _tool_check_rule,
}


def run_tool(name: str, tool_input: dict[str, Any], case: CaseBundle) -> dict[str, Any]:
    """执行一个只读工具，返回观察（observation）。

    白名单之外的调用一律拒绝，不静默跳过。
    """
    spec = get_tool(name)
    if not spec.readonly or name not in READONLY_TOOLS:
        raise ToolNotAllowedError(f"工具 {name} 不在只读白名单内，拒绝执行")
    return _HANDLERS[name](case, tool_input)
