"""拒判与降级路径：四类降级各自的结论标签、状态影响与是否进提交集。

**拒判优先于给错答案**。四条降级语义在代码里钉死（spec.md §7/§8、T37）：

| 代码 | 触发 | 结论标签 | 状态影响 | 进提交集 |
|---|---|---|---|---|
| ``BASIS_REJECT`` | 出处不成立（basis_guard 作废） | 「出处不成立，本条作废」 | 不推进 | 否 |
| ``DICT_CODE_MISSING`` | 字典版本 X 内无此码 | 「字典版本 Y 无此码」（**不判违规**） | 不推进 | 否 |
| ``EMR_NO_RECORDS`` | EMR 取不到文书段落 | 「无法取证」 | 不推进（停当前态） | 否 |
| ``MODEL_UNREACHABLE`` | 模型不可达 | 硬校验层照常出结论；语义结论标「待人工判读」 | 不推进 | 语义条目否 |

降级标签透传到界面与台账：``DegradeRecord.to_dict()`` 即审计链事件 payload
（T36 后钩子 / T51 审计链承接落库），界面横幅与「待人工判读」标签由 T15 读取
``DEGRADE_MATRIX[code].ui_hint`` 渲染——用户看到的不是「看起来正常」的结论，
而是带降级标签的显式结论。

本模块**不 import 状态机**：「状态不推进」由调用方保证（降级路径不得调用
``StateMachine.transition`` 推进到待确认/已提交），tests/test_degrade.py 用
真实 store 断言降级前后状态与版本号不变。
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field  # 避免与下方 field 字段名冲突
from datetime import datetime
from typing import Any

# 四类降级码（顺序即报告呈现顺序）。
DEGRADE_CODES: tuple[str, ...] = (
    "BASIS_REJECT",
    "DICT_CODE_MISSING",
    "EMR_NO_RECORDS",
    "MODEL_UNREACHABLE",
)

# 语义结论在模型不可达时的标签（T12/T39/T45 共用，不许各写各的）。
SEMANTIC_PENDING_LABEL = "待人工判读"


@dataclass(frozen=True)
class DegradeSpec:
    """一类降级的完整语义：标签 + 结论效力 + 状态影响 + 提交集 + 界面提示。"""

    code: str
    label: str
    verdict_effect: str  # 作废 / 无法判定 / 待人工判读
    enters_submit_set: bool
    state_impact: str  # 一律「不推进」
    ui_hint: str


DEGRADE_MATRIX: dict[str, DegradeSpec] = {
    "BASIS_REJECT": DegradeSpec(
        code="BASIS_REJECT",
        label="出处不成立，本条作废",
        verdict_effect="作废",
        enters_submit_set=False,
        state_impact="不推进",
        ui_hint="该条结论的出处未命中已检索段落（或引文不被原文支持），已作废：不计入判定、不进提交集。请核对原文后重新取证。",
    ),
    "DICT_CODE_MISSING": DegradeSpec(
        code="DICT_CODE_MISSING",
        label="字典版本内无此码",
        verdict_effect="无法判定",
        enters_submit_set=False,
        state_impact="不推进",
        ui_hint="编码不在本院字典版本内：不判违规、也不当成一致。请先刷新字典（托盘「刷新字典」）或核对编码写法。",
    ),
    "EMR_NO_RECORDS": DegradeSpec(
        code="EMR_NO_RECORDS",
        label="无法取证",
        verdict_effect="无法判定",
        enters_submit_set=False,
        state_impact="不推进",
        ui_hint="EMR 取不到本例文书段落：依赖原文的结论标「无法取证」，不判违规、不静默当成一致。本例停在当前状态。",
    ),
    "MODEL_UNREACHABLE": DegradeSpec(
        code="MODEL_UNREACHABLE",
        label=SEMANTIC_PENDING_LABEL,
        verdict_effect="待人工判读",
        enters_submit_set=False,
        state_impact="不推进",
        ui_hint="模型不可达：R1–R12 确定性结论照常产出；R13/R14 语义结论标「待人工判读」并保留已检索段落索引，状态不推进、不自动提交。",
    ),
}


@dataclass
class DegradeRecord:
    """一次降级的落库/审计记录。"""

    code: str
    label: str
    encounter_no: str
    rule_id: str = ""
    field: str = ""
    detail: str = ""
    context: dict[str, Any] = dataclass_field(default_factory=dict)
    recorded_at: str = ""

    def __post_init__(self) -> None:
        if not self.recorded_at:
            self.recorded_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def to_dict(self) -> dict[str, Any]:
        """审计链事件 payload（T36/T51 落 audit_events；只落 id 与摘要）。"""
        return {
            "event": f"DEGRADE_{self.code}",
            "code": self.code,
            "label": self.label,
            "encounter_no": self.encounter_no,
            "rule_id": self.rule_id,
            "field": self.field,
            "detail": self.detail,
            "context": dict(self.context),
            "recorded_at": self.recorded_at,
            "enters_submit_set": DEGRADE_MATRIX[self.code].enters_submit_set,
            "state_impact": DEGRADE_MATRIX[self.code].state_impact,
        }


def apply_degrade(
    code: str,
    encounter_no: str,
    rule_id: str = "",
    field: str = "",
    detail: str = "",
    context: dict[str, Any] | None = None,
) -> DegradeRecord:
    """生成一条降级记录；未知降级码显式报错，不静默兜底。"""
    try:
        spec = DEGRADE_MATRIX[code]
    except KeyError as exc:
        raise KeyError(f"未登记的降级码：{code}（允许 {DEGRADE_CODES}）") from exc
    return DegradeRecord(
        code=spec.code,
        label=spec.label,
        encounter_no=encounter_no,
        rule_id=rule_id,
        field=field,
        detail=detail,
        context=dict(context or {}),
    )


def dict_code_missing_label(code: str, dict_version: str) -> str:
    """字典缺码的结论标签：「字典版本 X 无此码：Y」——不判违规的显式说法。"""
    return f"字典版本 {dict_version} 无此码：{code}"


def semantic_pending_record(encounter_no: str, rule_id: str, field: str,
                            paragraphs_kept: int = 0) -> DegradeRecord:
    """模型不可达时语义结论的降级记录：标「待人工判读」+ 保留段落索引计数。"""
    return apply_degrade(
        "MODEL_UNREACHABLE",
        encounter_no,
        rule_id=rule_id,
        field=field,
        detail=f"语义结论标「{SEMANTIC_PENDING_LABEL}」，保留已检索段落索引 {paragraphs_kept} 处",
        context={"paragraphs_kept": paragraphs_kept, "hard_layer_unaffected": True},
    )


__all__ = [
    "DEGRADE_CODES",
    "DEGRADE_MATRIX",
    "DegradeRecord",
    "DegradeSpec",
    "SEMANTIC_PENDING_LABEL",
    "apply_degrade",
    "dict_code_missing_label",
    "semantic_pending_record",
]
