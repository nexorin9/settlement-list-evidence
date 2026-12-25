"""CaseBundle 契约与归一化。

四条取数路径（目录投递 / EMR 只读接口 / HIS 只读 SQL 视图 / 字典注册表接口）
必须归一到同一个 `CaseBundle`。适配层只隔离各院差异，不改变语义。
"""

from __future__ import annotations

import re
from datetime import date as _date
from datetime import datetime as _datetime
from typing import Any

from ..core.models import CaseBundle

_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# 性别归一别名表：院内导出常见「男 / 男性 / M / 1」等写法，统一收敛到「男 / 女」。
_SEX_ALIASES = {
    "男": "男",
    "男性": "男",
    "M": "男",
    "MALE": "男",
    "1": "男",
    "女": "女",
    "女性": "女",
    "F": "女",
    "FEMALE": "女",
    "2": "女",
}


class CaseBundleError(Exception):
    """取到的数据不满足内部契约（该例拒收）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def build_encounter_no(case_no: str, seq_no: str) -> str:
    """权威键 = 病例号 + 住院流水号。"""
    return f"{case_no.strip()}-{seq_no.strip()}"


def require_authoritative_key(bundle: CaseBundle) -> CaseBundle:
    """权威键缺失即拒收该例，不猜、不补默认值。"""
    if not str(bundle.encounter_no or "").strip():
        raise CaseBundleError("MISSING_AUTHORITATIVE_KEY", "病例号为空，拒绝该例")
    if "-" not in bundle.encounter_no:
        raise CaseBundleError(
            "INVALID_AUTHORITATIVE_KEY",
            f"权威键须为「病例号 + 住院流水号」，收到 {bundle.encounter_no!r}",
        )
    return bundle


def normalize_amount(value: Any) -> Any:
    """金额按十进制解析，避免浮点误差。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip().replace(",", "").replace("￥", "").replace("元", "")
    if not text:
        return None
    try:
        from decimal import Decimal

        return Decimal(text)
    except Exception as exc:  # noqa: BLE001 - 金额非法要显式报错
        raise CaseBundleError("INVALID_AMOUNT", f"金额不是合法十进制数：{value!r}") from exc


def normalize_int(value: Any, field_name: str) -> int | None:
    """整数型字段（年龄等）归一化；非法显式报错。"""
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(str(value).strip())
    except ValueError as exc:
        raise CaseBundleError(
            "INVALID_INT_FIELD", f"{field_name} 不是合法整数：{value!r}"
        ) from exc


def normalize_date(value: Any, field_name: str = "日期") -> str:
    """日期字段归一成 YYYY-MM-DD；空值回空串，非法显式报错。

    四条取数路径共用的口径：Excel 里可能是 datetime、也可能是文本；
    文本必须是「格式对 + 日历上真实存在」的日期（2026-02-30 要拒），
    不猜、不静默吞。
    """
    if value is None:
        return ""
    if isinstance(value, (_datetime, _date)):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    if not text:
        return ""
    if not _DATE_PATTERN.match(text):
        raise CaseBundleError(
            "INVALID_DATE", f"{field_name} 不是 YYYY-MM-DD 格式：{value!r}"
        )
    try:
        parsed = _datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise CaseBundleError(
            "INVALID_DATE", f"{field_name} 不是真实存在的日期：{value!r}"
        ) from exc
    return parsed.strftime("%Y-%m-%d")


def normalize_sex(value: Any) -> str:
    """性别归一成「男 / 女」；空值回空串，其余显式报错。

    院内导出常见「男 / 男性 / M / 1」等写法，统一收敛；
    认不得的取值（如「未知」）不猜，直接拒收该例。
    """
    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    normalized = _SEX_ALIASES.get(text.upper())
    if normalized is None:
        raise CaseBundleError("INVALID_SEX", f"性别不是男/女：{value!r}")
    return normalized
