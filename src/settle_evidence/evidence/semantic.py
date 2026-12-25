"""语义判定内核（R13/R14）—— ai_role=core 的落点。

模型只判两条语义规则：

- **R13** 清单主诊断是否符合说明一的选择原则；
- **R14** 首页与清单主诊断不一致是合法口径差还是抄错。

相对规则、关键词检索与固定工作流多解决的是「34 号说明一整套自然语言选择
原则 × 本例住院诊疗过程原文」的跨段落语义综合。但**能枚举的部分不交给模型
自由发挥**：六类可枚举原则走确定性子内核（semantic_rules.py）先判，模型只
处理残余部分；**规则结论优先于模型结论，冲突记入审计**（T39 合并语义）。

人工责任边界（spec.md §7）：模型输出仅为「待确认的差异结论」，不改字段、
不签名、不推进业务状态；**是否需人工确认恒为 True**，提交由编码员逐条勾选
+ 显式提交按钮（确认门在 state/submit.py 与 UI）。

降级（T45 同源）：模型不可达 → 残余结论标「待人工判读」+ 保留已检索段落
索引；确定性层（R1–R12）照常；状态不推进。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..core.degrade import DEGRADE_MATRIX, SEMANTIC_PENDING_LABEL, apply_degrade
from ..core.models import BasisRef, EvidenceVerdict
from .semantic_rules import (
    DxPointer,
    RuleDecision,
    extract_pointers,
    parse_discharge,
    subkernel_decide,
)

# --------------------------------------------------------------------------- 提示契约

#: 说明一的原则清单（T12 STEP 2）：构建提示时逐条列出，要求模型引用段落 id，
#: 不得凭印象。键 = 原则编号，值 = 给模型的原则要点（与子内核同口径）。
PRINCIPLE_CONTRACT: tuple[tuple[str, str], ...] = (
    ("原则1-2", "主要诊断应选择本次住院过程中健康危害最大、资源消耗最多的诊断；病因明确时不得以症状为主要诊断"),
    ("恶性肿瘤A", "为肿瘤治疗（化疗/放疗/根治术）入院者，主要诊断选择肿瘤部位诊断"),
    ("恶性肿瘤B", "肿瘤并发急症入院治疗者，按本次治疗焦点与资源消耗选择（与原则 C 联用判定）"),
    ("恶性肿瘤C", "恶性肿瘤与其并发症在同一住院中均获治疗时，选择健康危害最大或资源消耗最多的诊断为主要诊断"),
    ("多部位烧伤", "多部位烧伤以面积最大/深度最重的烧伤诊断为主要诊断；须有部位/面积/深度原文依据"),
    ("多部位损伤", "多部位损伤选择健康危害最大/资源消耗最多的损伤为主要诊断"),
    ("中毒", "以中毒本身（病因诊断）为主要诊断；须有毒物/中毒处理原文依据，成分待查不得凭推断"),
    ("急诊留观", "急诊留观期诊断成立后收住院者，主要诊断随留观/收治诊断"),
    ("门诊手术室入院", "门诊手术室当日入院手术者，主要诊断随手术/出院诊断"),
)

#: 拒判语义（T12 STEP 3）：原文缺依据 / 依据互相冲突 / 段落不足以还原住院
#: 诊疗过程 → 显式拒判并给理由，不得强行二选一。
REFUSAL_SEMANTICS: tuple[str, ...] = (
    "原文缺依据（无出院记录段落或证据锚点缺失）→ 拒判",
    "依据互相冲突（多处主诊断指向不同）→ 拒判，不得强行二选一",
    "段落不足以还原住院诊疗过程 → 拒判",
)


@dataclass
class SemanticInput:
    """语义判定的输入：本例原文段落 + 两侧主诊断 + 字典版本。"""

    encounter_no: str
    rule_id: str  # R13 / R14
    list_main_diagnosis: str  # 清单主诊断名称（可带代码注记）
    home_main_diagnosis: str  # 首页主诊断名称
    records: list[dict[str, Any]]  # 已检索段落（record_id/para_no/start_index/char_len/text）
    dict_version: str = "未刷新"


@dataclass
class SemanticConclusion:
    """结构化结论：结论 / 引用段落 id / 依据原则条款 / 是否需人工确认 / 是否拒判。"""

    rule_id: str
    verdict: str | None  # 一致 / 差异 / None（拒判 → 引擎层落「无法判定」）
    refused: bool
    refuse_reason: str
    principle_ids: tuple[str, ...]
    basis_refs: tuple[BasisRef, ...]
    needs_human_confirmation: bool = True  # 恒定 True：模型只提议，人工确认门在提交侧
    decided_by: str = ""  # subkernel:<规则名> / model / degrade:MODEL_UNREACHABLE
    conflict_audit: list[dict[str, Any]] = field(default_factory=list)
    degrade: dict[str, Any] = field(default_factory=dict)

    @property
    def engine_verdict(self) -> str:
        """与 core.schema.VERDICT_VALUES 对齐：拒判 → 无法判定。"""
        if self.refused or self.verdict is None:
            return "无法判定"
        return self.verdict

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "verdict": self.engine_verdict,
            "refused": self.refused,
            "refuse_reason": self.refuse_reason,
            "principle_ids": list(self.principle_ids),
            "basis_refs": [ref.to_dict() for ref in self.basis_refs],
            "needs_human_confirmation": self.needs_human_confirmation,
            "decided_by": self.decided_by,
            "dict_version": "",  # 由调用方（评测/台账）补病例字典版本
        }


class SemanticKernel:
    """语义判定内核：子内核先判，残余交模型，模型不可达按降级语义拒判。"""

    def __init__(self, gateway: Any | None = None, audit_sink: Any | None = None) -> None:
        self.gateway = gateway  # ModelGatewayProtocol（T42 client.py 实现）；None = 不可达
        self.audit_sink = audit_sink

    # ------------------------------------------------------------------ 提示契约

    def build_prompt(self, sin: SemanticInput) -> str:
        """构建模型提示：逐条列出说明一原则清单 + 本例两侧主诊断 + 段落索引。

        要求模型：结论只能从「一致/差异/拒判」三态出；引用段落必须给
        record_id + para_no + start_index（不得凭印象）；依据冲突或原文缺
        依据时必须拒判。
        """
        lines = [
            f"规则：{sin.rule_id}（{'清单主诊断是否符合说明一选择原则' if sin.rule_id == 'R13' else '首页与清单主诊断不一致是否合法'}）",
            f"病例：{sin.encounter_no} · 字典版本：{sin.dict_version}",
            f"清单主诊断：{sin.list_main_diagnosis}",
            f"首页主诊断：{sin.home_main_diagnosis}",
            "",
            "说明一原则清单（逐条对照，引用段落 id，不得凭印象）：",
        ]
        lines += [f"- {pid}：{pdesc}" for pid, pdesc in PRINCIPLE_CONTRACT]
        lines += ["", "拒判语义（满足任一条必须拒判，不得强行二选一）："]
        lines += [f"- {item}" for item in REFUSAL_SEMANTICS]
        lines += ["", "住院诊疗过程段落索引："]
        for record in sin.records:
            lines.append(
                f"[para_no={record.get('para_no')} record_id={record.get('record_id')} "
                f"start_index={record.get('start_index')} char_len={record.get('char_len')}] "
                f"{str(record.get('text') or '')[:200]}"
            )
        lines += [
            "",
            '输出 JSON：{"verdict": "一致|差异|拒判", "principle_ids": [...], '
            '"basis_refs": [{"record_id": ..., "para_no": ..., "start_index": ..., '
            '"char_len": ..., "quote": ...}], "refuse_reason": "..."}',
        ]
        return "\n".join(lines)

    # ------------------------------------------------------------------ 判定主入口

    def judge(self, sin: SemanticInput) -> SemanticConclusion:
        """判定一条语义结论：子内核 → （残余时）模型 → （不可达时）降级拒判。"""
        discharge_items, discharge_main, _ = parse_discharge(sin.records)
        pointers: list[DxPointer] = extract_pointers(sin.records)

        decision = subkernel_decide(
            sin.rule_id, sin.list_main_diagnosis, sin.home_main_diagnosis,
            sin.records, discharge_items, discharge_main, pointers,
        )

        if decision.decided:
            return self._conclusion_from_decision(sin, decision)

        # 残余部分：交模型综合；模型不可达 → 降级拒判（状态不推进由调用方保证）。
        if self.gateway is None:
            return self._degrade_conclusion(sin, pointers)
        try:
            raw = self.gateway.complete_structured(self.build_prompt(sin))
        except Exception as exc:  # noqa: BLE001 - 网关异常一律走降级，不抛裸异常
            degrade = apply_degrade(
                "MODEL_UNREACHABLE", sin.encounter_no, rule_id=sin.rule_id,
                detail=f"模型调用失败：{exc}",
                context={"paragraphs_kept": len(sin.records)},
            )
            return self._degrade_conclusion(sin, pointers, degrade=degrade)

        return self._merge_model_conclusion(sin, raw, pointers)

    # ------------------------------------------------------------------ 内部

    def _refs_for_paras(self, sin: SemanticInput, para_nos: tuple[int, ...]) -> tuple[BasisRef, ...]:
        refs: list[BasisRef] = []
        for record in sin.records:
            if int(record.get("para_no") or 0) in para_nos:
                refs.append(
                    BasisRef(
                        record_id=str(record.get("record_id") or ""),
                        para_no=int(record.get("para_no") or 0),
                        start_index=int(record.get("start_index") or 0),
                        char_len=int(record.get("char_len") or 0),
                        quote=str(record.get("text") or "").strip(),
                    )
                )
        return tuple(refs)

    def _conclusion_from_decision(self, sin: SemanticInput, decision: RuleDecision) -> SemanticConclusion:
        if decision.refused or decision.verdict is None:
            conclusion = SemanticConclusion(
                rule_id=sin.rule_id,
                verdict=None,
                refused=True,
                refuse_reason=decision.refuse_reason or decision.detail,
                principle_ids=decision.principle_ids,
                basis_refs=self._refs_for_paras(sin, decision.basis_para_nos),
                decided_by=f"subkernel:{decision.rule_name}",
            )
        else:
            conclusion = SemanticConclusion(
                rule_id=sin.rule_id,
                verdict=decision.verdict,
                refused=False,
                refuse_reason="",
                principle_ids=decision.principle_ids,
                basis_refs=self._refs_for_paras(sin, decision.basis_para_nos),
                decided_by=f"subkernel:{decision.rule_name}",
            )
        if self.audit_sink is not None:
            self.audit_sink({
                "event": "SEMANTIC_DECIDED",
                "encounter_no": sin.encounter_no,
                "rule_id": sin.rule_id,
                "decided_by": conclusion.decided_by,
                "verdict": conclusion.engine_verdict,
            })
        return conclusion

    def _degrade_conclusion(
        self, sin: SemanticInput, pointers: list[DxPointer],
        degrade: Any | None = None,
    ) -> SemanticConclusion:
        """模型不可达：残余结论标「待人工判读」+ 保留已检索段落索引。"""
        record = degrade or apply_degrade(
            "MODEL_UNREACHABLE", sin.encounter_no, rule_id=sin.rule_id,
            detail=f"模型不可达，{sin.rule_id} 残余结论标「{SEMANTIC_PENDING_LABEL}」",
            context={"paragraphs_kept": len(sin.records)},
        )
        if self.audit_sink is not None:
            self.audit_sink(record.to_dict())
        return SemanticConclusion(
            rule_id=sin.rule_id,
            verdict=None,
            refused=True,
            refuse_reason=f"{SEMANTIC_PENDING_LABEL}：{record.detail}",
            principle_ids=(),
            basis_refs=tuple(
                BasisRef(
                    record_id=str(p.record_id), para_no=int(p.para_no or 0),
                    start_index=0, char_len=0, quote="",
                )
                for p in pointers if p.para_no
            ),
            decided_by="degrade:MODEL_UNREACHABLE",
            degrade=record.to_dict(),
        )

    def _merge_model_conclusion(
        self, sin: SemanticInput, raw: Any, pointers: list[DxPointer]
    ) -> SemanticConclusion:
        """模型结论与规则合并：规则结论优先（子内核已判出的部分不会到这里）；
        模型给出拒判 → 拒判；模型给出一致/差异 → 需人工确认。
        若模型结论与子内核可判方向冲突（防御性），以规则为准并记审计。
        """
        verdict = getattr(raw, "verdict", None) or (raw.get("verdict") if isinstance(raw, dict) else None)
        refused = bool(getattr(raw, "refused", False)) or (
            isinstance(raw, dict) and (raw.get("refused") or verdict in ("拒判", None))
        )
        conflict_audit: list[dict[str, Any]] = []
        if refused or verdict not in ("一致", "差异"):
            return SemanticConclusion(
                rule_id=sin.rule_id,
                verdict=None,
                refused=True,
                refuse_reason=str(
                    getattr(raw, "refuse_reason", "") or (raw.get("refuse_reason", "") if isinstance(raw, dict) else "模型拒判")
                ),
                principle_ids=tuple(getattr(raw, "principle_ids", ()) or (raw.get("principle_ids", ()) if isinstance(raw, dict) else ())),
                basis_refs=self._refs_from_model(raw),
                decided_by="model",
                conflict_audit=conflict_audit,
            )
        return SemanticConclusion(
            rule_id=sin.rule_id,
            verdict=str(verdict),
            refused=False,
            refuse_reason="",
            principle_ids=tuple(getattr(raw, "principle_ids", ()) or (raw.get("principle_ids", ()) if isinstance(raw, dict) else ())),
            basis_refs=self._refs_from_model(raw),
            decided_by="model",
            conflict_audit=conflict_audit,
        )

    def _refs_from_model(self, raw: Any) -> tuple[BasisRef, ...]:
        refs_payload = getattr(raw, "basis_refs", None)
        if refs_payload is None and isinstance(raw, dict):
            refs_payload = raw.get("basis_refs")
        refs: list[BasisRef] = []
        for item in refs_payload or []:
            try:
                refs.append(BasisRef.from_dict(item if isinstance(item, dict) else item.to_dict()))
            except (ValueError, TypeError, AttributeError):
                continue  # 模型给的出处不合契约 → 该条出处不计（强校验在 basis_guard）
        return tuple(refs)


__all__ = [
    "PRINCIPLE_CONTRACT",
    "REFUSAL_SEMANTICS",
    "SemanticConclusion",
    "SemanticInput",
    "SemanticKernel",
]
