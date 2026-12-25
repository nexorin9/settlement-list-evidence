"""结构化动作解析。

一次结构化输出要么是「下一步调哪个工具」（Action），要么是「取证结论」
（EvidenceVerdict），两者互斥：同时出现即不合约定，抛 ActionParseError。
解析失败停在当前步，不猜一个动作、不静默兜底。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..core.models import EvidenceVerdict
from ..core.schema import StructuredOutputError, validate_verdict

# 允许 ```json ... ``` 围栏；无围栏时按纯 JSON 解析。
_FENCE_PATTERN = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)

_ACTION_KEY = "action"
_FINAL_KEY = "final"


class ActionParseError(Exception):
    """结构化输出不合约定：停在当前步并向上抛出。"""


@dataclass(frozen=True)
class Action:
    """下一步动作：调哪个工具、带什么入参。"""

    tool: str
    tool_input: dict[str, Any]
    log: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"tool": self.tool, "tool_input": self.tool_input, "log": self.log}


def _strip_fence(raw: str) -> str:
    match = _FENCE_PATTERN.search(raw)
    if match:
        return match.group(1).strip()
    return raw.strip()


def parse_action_payload(raw: str) -> Action | EvidenceVerdict:
    """把一次结构化输出解析成 Action 或 EvidenceVerdict。

    两者同时出现 → ActionParseError；都不出现 → ActionParseError；
    JSON 非法 → ActionParseError（错误信息带上原始片段与失败位置）。
    """
    text = _strip_fence(raw)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        snippet = text[:120]
        raise ActionParseError(
            f"结构化输出不是合法 JSON（{exc.msg}，位置 {exc.pos}）：{snippet!r}"
        ) from exc

    if not isinstance(payload, dict):
        raise ActionParseError(
            f"结构化输出必须是对象，收到 {type(payload).__name__}：{text[:120]!r}"
        )

    has_action = _ACTION_KEY in payload
    has_final = _FINAL_KEY in payload
    if has_action and has_final:
        raise ActionParseError(
            "结构化输出同时包含动作与终答，不合约定；停在当前步"
        )
    if not has_action and not has_final:
        raise ActionParseError(
            f"结构化输出既无动作也无终答：{text[:120]!r}"
        )

    if has_action:
        return _build_action(payload[_ACTION_KEY], payload.get("action_input", {}), payload.get("log", ""))
    return _build_verdict(payload[_FINAL_KEY])


def _build_action(raw_tool: Any, raw_input: Any, raw_log: Any) -> Action:
    if not isinstance(raw_tool, str) or not raw_tool:
        raise ActionParseError("动作的 action 必须是非空字符串")
    if not isinstance(raw_input, dict):
        raise ActionParseError("动作的 action_input 必须是对象")
    if not isinstance(raw_log, str):
        raise ActionParseError("动作的 log 必须是字符串")
    return Action(tool=raw_tool, tool_input=dict(raw_input), log=raw_log)


def _build_verdict(raw_final: Any) -> EvidenceVerdict:
    if not isinstance(raw_final, dict):
        raise ActionParseError("终答的 final 必须是对象")
    try:
        return validate_verdict(raw_final)
    except StructuredOutputError as exc:
        raise ActionParseError(f"终答结构不合约定：{exc}") from exc
