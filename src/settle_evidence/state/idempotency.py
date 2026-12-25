"""幂等键与内容哈希：写回通道的去重基础。

幂等键只由五个业务字段决定（encounter_no / rule_id / field / list_value /
dict_version），字段顺序固定、连接符固定 "|"、UTF-8 编码、sha256 hex digest。
键与时间戳、重试次数、窗口会话无关——同一批结论在不同时间、不同进程、
不同窗口会话下算出同一个键。

键相同不代表内容相同：list_value 之类被改过之后，五字段里至少一个变了，
键自然不同；但有些内容（home_value、basis_refs）不进键，因此存储层按
「键 + 内容哈希」双重判重——内容变了不得复用旧回执。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

# 幂等键的字段顺序与连接符：固定死，不随实现改动，否则跨进程键不稳定。
IDEMPOTENCY_KEY_FIELDS: tuple[str, ...] = (
    "encounter_no",
    "rule_id",
    "field",
    "list_value",
    "dict_version",
)
KEY_SEPARATOR = "|"


def _join_key_fields(values: Mapping[str, Any]) -> str:
    """按固定字段顺序拼接待哈希串；缺字段视为空串，不猜、不报错位置漂移。"""
    return KEY_SEPARATOR.join(str(values.get(name, "")) for name in IDEMPOTENCY_KEY_FIELDS)


def compute_idempotency_key(
    encounter_no: str,
    rule_id: str,
    field: str,
    list_value: str,
    dict_version: str,
) -> str:
    """算一条结论的幂等键：sha256(encounter_no|rule_id|field|list_value|dict_version)。

    纯函数：不读时钟、不读环境、不读存储，同输入必同输出。
    """
    joined = KEY_SEPARATOR.join(
        (
            str(encounter_no),
            str(rule_id),
            str(field),
            str(list_value),
            str(dict_version),
        )
    )
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def canonical_json(payload: Mapping[str, Any]) -> str:
    """内容哈希的唯一序列化入口：键排序、紧凑分隔符、非 ASCII 不转义。

    金额、偏移量等一律以原始字符串/整数进 JSON，不做浮点化。
    """
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(key_payload: Mapping[str, Any]) -> str:
    """对「键所在的那份内容」做 sha256，供存储层判重。

    与幂等键的差别：幂等键只认五个字段；内容哈希认整份载荷
    （home_value、basis_refs 等不进键的字段也在内）。
    内容变了 → 哈希变了 → 不得复用旧回执。
    """
    return hashlib.sha256(canonical_json(key_payload).encode("utf-8")).hexdigest()


def verdict_content_payload(
    rule_id: str,
    field: str,
    list_value: str,
    home_value: str,
    basis_refs: list[Mapping[str, Any]],
    dict_version: str,
) -> dict[str, Any]:
    """把一条结论整理成可哈希的内容载荷（basis_refs 归一成 dict 列表）。"""
    return {
        "rule_id": str(rule_id),
        "field": str(field),
        "list_value": str(list_value),
        "home_value": str(home_value),
        "basis_refs": [dict(ref) for ref in basis_refs],
        "dict_version": str(dict_version),
    }


def verdict_content_hash(
    rule_id: str,
    field: str,
    list_value: str,
    home_value: str,
    basis_refs: list[Mapping[str, Any]],
    dict_version: str,
) -> str:
    """一条结论的内容哈希；与 compute_idempotency_key 配合做双重判重。"""
    return content_hash(
        verdict_content_payload(
            rule_id=rule_id,
            field=field,
            list_value=list_value,
            home_value=home_value,
            basis_refs=basis_refs,
            dict_version=dict_version,
        )
    )


__all__ = [
    "IDEMPOTENCY_KEY_FIELDS",
    "KEY_SEPARATOR",
    "canonical_json",
    "compute_idempotency_key",
    "content_hash",
    "verdict_content_hash",
    "verdict_content_payload",
]
