"""字段级差异结论的 schema 与校验失败语义。

结构校验失败 = 该条结论作废：不补默认值、不塞半成品。
"""

from __future__ import annotations

from typing import Any

from .models import BasisRef, EvidenceVerdict

# 结论取值枚举：差异 / 一致 / 无法判定。
VERDICT_VALUES = ("差异", "一致", "无法判定")

REQUIRED_FIELDS = (
    "field",
    "list_value",
    "home_value",
    "verdict",
    "basis_refs",
    "dict_version",
    "rule_id",
)


class StructuredOutputError(Exception):
    """结构化输出不合约定：该条结论作废。"""


def validate_verdict(payload: dict[str, Any]) -> EvidenceVerdict:
    """校验并构造一条字段级差异结论。

    校验不过抛 StructuredOutputError，由调用方把该条结论作废并记审计。
    """
    if not isinstance(payload, dict):
        raise StructuredOutputError(f"结论必须是对象，收到 {type(payload).__name__}")

    missing = [key for key in REQUIRED_FIELDS if key not in payload]
    if missing:
        raise StructuredOutputError(f"结论缺字段：{'、'.join(missing)}")

    verdict = payload["verdict"]
    if verdict not in VERDICT_VALUES:
        raise StructuredOutputError(
            f"verdict 取值非法：{verdict!r}，允许 {VERDICT_VALUES}"
        )

    raw_refs = payload["basis_refs"]
    if not isinstance(raw_refs, list):
        raise StructuredOutputError("basis_refs 必须是数组")

    refs: list[BasisRef] = []
    for index, raw in enumerate(raw_refs):
        if not isinstance(raw, dict):
            raise StructuredOutputError(f"basis_refs[{index}] 必须是对象")
        try:
            refs.append(BasisRef.from_dict(raw))
        except ValueError as exc:
            raise StructuredOutputError(f"basis_refs[{index}] 不合规：{exc}") from exc

    for key in ("field", "list_value", "home_value", "dict_version", "rule_id"):
        if not isinstance(payload[key], str):
            raise StructuredOutputError(f"{key} 必须是字符串")

    return EvidenceVerdict(
        field=payload["field"],
        list_value=payload["list_value"],
        home_value=payload["home_value"],
        verdict=verdict,
        basis_refs=tuple(refs),
        dict_version=payload["dict_version"],
        rule_id=payload["rule_id"],
    )
