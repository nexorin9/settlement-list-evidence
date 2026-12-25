"""字典版本模块 · 确定性摘要（T53）。

摘要全部由数据算出，**无模型参与**：条目总数、按首字母分布、版本号、变更条数
与摘要哈希（canonical JSON 的 sha256）都是条目数据的确定性推导。同一份字典
内容永远得到同一份摘要与同一个哈希——这是「同版本幂等」与取证链回指来源
版本的基础（照搬源产品注册表刷新主路径 _summary.py summarize() 的纪律）。

摘要哈希只指纹字典内容本身（domain / version / total / 首字母分布），
**不含**「变更条数」与哈希自身：变更条数描述的是本次刷新相对上一版的差异，
属于刷新事件而非字典内容；同版本同内容在任何刷新上下文里哈希必须一致。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping

# 参与摘要哈希的字段（见模块 docstring：只指纹内容，不指纹刷新事件）。
_HASHED_FIELDS = ("domain", "version", "total", "first_letter_distribution")


def normalize_code(code: Any) -> str:
    """编码规范化：去全部空白、转大写。物化、摘要、差分共用同一口径。"""
    return "".join(str(code or "").split()).upper()


def canonical_json(payload: Mapping[str, Any]) -> str:
    """规范化 JSON 文本：键排序、无多余空白、不转义非 ASCII。哈希的唯一输入。"""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def content_hash(payload: Mapping[str, Any]) -> str:
    """canonical JSON 的 sha256（十六进制小写）。"""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def summarize(
    entries: Iterable[Mapping[str, Any]],
    *,
    domain: str = "",
    version: str | None = None,
    changed: int = 0,
) -> dict[str, Any]:
    """由字典条目计算确定性摘要（无模型参与）。

    参数：
        entries: 条目列表，每条形如 ``{"code", "name", "origin"}``（物化文件契约）；
        domain:  字典域（icd10 / icd9cm3 等），仅用于摘要标注；
        version: 字典版本号；None 表示「字典版本未知」——不编造版本号；
        changed: 相对上一版的变更条数（diff 口径，见 dict.diff），不进哈希。

    返回：
        ``{"domain", "version", "total", "first_letter_distribution",
        "changed", "summary_hash"}``。首字母分布按编码首字符分桶：icd10 为
        A–Z 字母、icd9cm3 为首位数字；只列实际出现的桶，键排序保证确定性。

    条目缺 code 或 code 为空视为数据不合契约，显式抛 ValueError，不静默跳过。
    """
    distribution: dict[str, int] = {}
    total = 0
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ValueError(f"摘要条目第 {index} 条不是对象，无法参与摘要")
        code_text = normalize_code(entry.get("code"))
        if not code_text:
            raise ValueError(f"摘要条目第 {index} 条 code 为空，无法参与摘要")
        total += 1
        bucket = code_text[0]
        distribution[bucket] = distribution.get(bucket, 0) + 1

    summary: dict[str, Any] = {
        "domain": str(domain or ""),
        "version": version if isinstance(version, str) and version.strip() else None,
        "total": total,
        "first_letter_distribution": {key: distribution[key] for key in sorted(distribution)},
        "changed": int(changed),
    }
    summary["summary_hash"] = content_hash({key: summary[key] for key in _HASHED_FIELDS})
    return summary


__all__ = ["canonical_json", "content_hash", "normalize_code", "summarize"]