"""内部数据契约：CaseBundle 与取证链产物。

只有一份契约。四条取数路径（目录投递 / EMR 只读接口 / HIS 只读 SQL 视图 /
字典注册表接口）都必须归一到同一个 `CaseBundle`，下游规则引擎与取证链
只认这个结构，不认各院的原始表样。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BasisRef:
    """一处可点回原文的出处。

    `record_id` + `para_no` + `start_index` 三元组是出处的物理基础：
    编码员点结论就能跳回住院诊疗过程原文的对应区间并高亮。
    """

    record_id: str
    para_no: int
    start_index: int
    char_len: int
    quote: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "para_no": self.para_no,
            "start_index": self.start_index,
            "char_len": self.char_len,
            "quote": self.quote,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "BasisRef":
        missing = [
            key
            for key in ("record_id", "para_no", "start_index", "char_len", "quote")
            if key not in payload
        ]
        if missing:
            raise ValueError(f"出处缺字段：{'、'.join(missing)}")
        return cls(
            record_id=str(payload["record_id"]),
            para_no=int(payload["para_no"]),
            start_index=int(payload["start_index"]),
            char_len=int(payload["char_len"]),
            quote=str(payload["quote"]),
        )


@dataclass(frozen=True)
class EvidenceVerdict:
    """字段级差异结论。

    字段固定为 field / list_value / home_value / verdict / basis_refs /
    dict_version / rule_id。`basis_refs` 为空、或未命中已检索段落 id + start_index
    的结论一律作废，不计入判定、不进提交集。
    """

    field: str
    list_value: str
    home_value: str
    verdict: str
    basis_refs: tuple[BasisRef, ...]
    dict_version: str
    rule_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "list_value": self.list_value,
            "home_value": self.home_value,
            "verdict": self.verdict,
            "basis_refs": [ref.to_dict() for ref in self.basis_refs],
            "dict_version": self.dict_version,
            "rule_id": self.rule_id,
        }


@dataclass
class EvidenceStep:
    """取证链的一步：工具 / 入参 / 回填摘要 / 出处 / 可审计说明。

    每一步都要能被界面显示、能被审计链回指，缺一不可。
    """

    step_no: int
    tool: str
    tool_input: dict[str, Any]
    observation: dict[str, Any]
    basis_refs: tuple[BasisRef, ...] = ()
    audit_trail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_no": self.step_no,
            "tool": self.tool,
            "tool_input": self.tool_input,
            "observation": self.observation,
            "basis_refs": [ref.to_dict() for ref in self.basis_refs],
            "audit_trail": self.audit_trail,
        }


@dataclass
class CaseBundle:
    """唯一内部契约：四路取数产出同一结构。"""

    encounter_no: str
    settlement: dict[str, Any] = field(default_factory=dict)
    homepage: dict[str, Any] = field(default_factory=dict)
    charges: list[dict[str, Any]] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)
    dict_version: str = "未刷新"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "encounter_no": self.encounter_no,
            "settlement": self.settlement,
            "homepage": self.homepage,
            "charges": self.charges,
            "records": self.records,
            "dict_version": self.dict_version,
            "warnings": self.warnings,
        }
