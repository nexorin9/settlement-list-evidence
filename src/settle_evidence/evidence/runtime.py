"""取证链主循环。

一次取证是一串「结构化动作 → 调只读工具 → observation 回填 → 下一步动作」，
直到产出取证结论。每一步都留下可核对记录（工具 / 入参 / 回填摘要 / 出处），
步数上限防止跑飞：触达上限时停在当前步并显式报告，不静默截断。

当前版本的规划器是确定性实现（与模型输出同构的 JSON 契约）：按判定次序
（docs/gold-annotation.md §4：R1→R12）逐条校验，停在第一条「差异」规则上，
回检索出处后落终答；「无法判定」的规则不阻断链路，记入 skipped 继续往下判。
多结论并发判定、前后钩子 middleware 与出处强校验分别落在 T34–T38。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..core.models import BasisRef, CaseBundle, EvidenceStep, EvidenceVerdict
from ..core.rules import deterministic_rules
from .actions import Action, parse_action_payload
from .tools import get_tool, run_tool

# 步数上限默认值：12 条规则校验 + 每条差异规则至多一次检索回填 + 余量。
# 触达即显式报「不完整」。生产默认从配置读（config.load_config()
# .max_evidence_steps，环境变量 EVIDENCE_MAX_STEPS 可覆盖）；CLI --max-steps
# 可显式传入。
DEFAULT_MAX_STEPS = 32


def _resolve_max_steps(max_steps: int | None) -> int:
    """步数上限解析：显式传入 > 配置（环境变量 EVIDENCE_MAX_STEPS）> 默认 16。"""
    if max_steps is not None:
        return max_steps
    try:
        from ..config import load_config

        return load_config(dotenv=False).max_evidence_steps
    except Exception:  # noqa: BLE001 - 配置不可读时退回默认，不静默改语义
        return DEFAULT_MAX_STEPS

# 每条规则结论落到哪个字段（字段级差异的 field 口径）。
RULE_FIELD: dict[str, str] = {
    "R1": "出院诊断.名称与代码同填",
    "R2": "必填字段.有则必填无则空项",
    "R3": "诊疗信息分区.住院门诊互斥",
    "R4": "出院诊断.主要诊断",
    "R5": "离院方式.拟接收机构",
    "R6": "医疗收费信息.金额勾稽",
    "R7": "医疗收费信息.14类费用合计",
    "R8": "住院诊疗信息.重症监护病房类型",
    "R9": "出院诊断.诊断代码位结构",
    "R10": "手术操作.手术代码位结构",
    "R11": "医疗收费信息.费用发生日期",
    "R12": "出院诊断.性别年龄相容",
}


class StepLimitExceeded(Exception):
    """已达取证步数上限，本例结论不完整。"""


@dataclass
class ChainResult:
    """一次取证的产出：结论 + 每一步的可核对记录。

    `verdicts` 是本例全部差异结论（按判定次序，每条带出处或条款依据）；
    `verdict` 为第一条（向后兼容与界面主展示）。全部规则通过时两者均为
    None/空（本例无差异结论）；`skipped` 记录判为「无法判定」的规则 id，
    供界面与台账显式展示，不静默吞掉。
    """

    verdict: EvidenceVerdict | None
    verdicts: list[EvidenceVerdict] = field(default_factory=list)
    steps: list[EvidenceStep] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict.to_dict() if self.verdict is not None else None,
            "verdicts": [v.to_dict() for v in self.verdicts],
            "steps": [step.to_dict() for step in self.steps],
            "skipped": list(self.skipped),
        }


class Planner(Protocol):
    """产出结构化输出文本（JSON）：下一步动作，或终答。

    返回 None 表示「链路结束」。终答（EvidenceVerdict）可以有多条：
    规划器每产出一条终答后会被再次调用，决定继续产出（多结论取证）
    还是返回 None 收链。全部规则通过、无差异结论时直接返回 None。
    """

    def next_action(self, steps: list[EvidenceStep]) -> str | None: ...


def _refs_from_hits(observation: dict[str, Any]) -> tuple[BasisRef, ...]:
    refs: list[BasisRef] = []
    for hit in observation.get("命中") or []:
        refs.append(
            BasisRef(
                record_id=str(hit["record_id"]),
                para_no=int(hit["para_no"]),
                start_index=int(hit["start_index"]),
                char_len=int(hit["char_len"]),
                quote=str(hit["quote"]),
            )
        )
    return tuple(refs)


class DeterministicPlanner:
    """确定性规划器。

    产出的结构化输出与模型输出同构（同一套 JSON 契约、同一个解析入口），
    差别只在于内容由规则与检索结果决定，而不是由模型决定。

    多结论语义：逐条校验全部确定性规则（判定次序 R1→R12），对每一条
    「差异」规则回检索填出处并产出一条终答；「无法判定」的规则不产结论、
    记入 skipped；全部差异规则产出后返回 None 收链。

    检索步骤用内部绑定键 `_for_rule` 记明「这次检索是为哪条规则回填出处」，
    使结论能回指到触发它的那次工具调用（T34 会把 cause 绑定正式化）。
    """

    def __init__(self, case: CaseBundle, rule_ids: list[str] | None = None) -> None:
        self.case = case
        self.rule_ids = rule_ids or [rule.rule_id for rule in deterministic_rules()]
        self._emitted: list[str] = []  # 已产出终答的规则（多结论收链判据）

    def next_action(self, steps: list[EvidenceStep]) -> str | None:
        checked = [step for step in steps if step.tool == "check_rule"]
        if len(checked) < len(self.rule_ids):
            rule_id = self.rule_ids[len(checked)]
            return json.dumps(
                {
                    "action": "check_rule",
                    "action_input": {"rule_id": rule_id},
                    "log": f"按判定次序校验确定性规则 {rule_id}",
                },
                ensure_ascii=False,
            )

        # 按判定次序找出尚未产出终答的差异规则（多结论）。
        for step in checked:
            rule_id = str(step.tool_input.get("rule_id") or "")
            if step.observation.get("passed") is not False:
                continue  # 一致或无法判定都不产差异结论
            if rule_id in self._emitted:
                continue
            outcome = step.observation
            query = [
                str(term) for term in (outcome.get("evidence_query") or []) if str(term).strip()
            ]
            searched = [
                s for s in steps
                if s.tool == "search_records" and s.tool_input.get("_for_rule") == rule_id
            ]
            if not searched:
                if query:
                    return json.dumps(
                        {
                            "action": "search_records",
                            "action_input": {
                                "query_terms": query,
                                "top_k": 3,
                                "_for_rule": rule_id,
                            },
                            "log": "按规则给出的查询词回原文取证",
                        },
                        ensure_ascii=False,
                    )
                # 无查询词（条款型差异）：直接产出，出处=规则表登记条款。
                self._emitted.append(rule_id)
                return self._final(outcome, (), rule_id)
            refs = searched[0].basis_refs
            self._emitted.append(rule_id)
            return self._final(outcome, refs, rule_id)

        return None  # 全部差异规则已产出终答，收链

    def _final(
        self, outcome: dict[str, Any], refs: tuple[BasisRef, ...], rule_id: str
    ) -> str:
        rule_id = str(outcome.get("rule_id") or rule_id)
        payload = {
            "final": {
                "field": RULE_FIELD.get(rule_id, rule_id),
                "list_value": str(outcome.get("list_value") or ""),
                "home_value": str(outcome.get("home_value") or ""),
                "verdict": "差异",
                "basis_refs": [ref.to_dict() for ref in refs],
                "dict_version": self.case.dict_version,
                "rule_id": rule_id,
            }
        }
        return json.dumps(payload, ensure_ascii=False)


def run_chain(
    case: CaseBundle,
    planner: Planner | None = None,
    max_steps: int | None = None,
    middleware: Any | None = None,
) -> ChainResult:
    """跑一条取证链，返回结论与每一步的可核对记录。

    多结论：链路收集全部差异规则的终答（`verdicts`），`verdict` 为第一条；
    - `max_steps` 缺省从配置读（EVIDENCE_MAX_STEPS）；触达上限停在当前步
      并显式报「本例结论不完整」，不静默截断也不假装完成；
    - `middleware` 可选（EvidenceMiddleware）：传入时工具调用走前钩子守卫
      （白名单/超时/段落数上限），守卫拒绝记入该步审计后显式上抛；
    - 每一步的可核对记录（工具/入参/回填/出处/时刻）与结论绑定：检索步骤
      用 `_for_rule` 记明为哪条规则回填出处，结论的 basis_refs 即来自该步。
    """
    active = planner or DeterministicPlanner(case)
    steps: list[EvidenceStep] = []
    verdicts: list[EvidenceVerdict] = []
    limit = _resolve_max_steps(max_steps)

    for _ in range(limit):
        raw = active.next_action(steps)
        if raw is None:
            skipped = [
                str(step.tool_input.get("rule_id") or "")
                for step in steps
                if step.tool == "check_rule" and step.observation.get("passed") is None
            ]
            return ChainResult(
                verdict=verdicts[0] if verdicts else None,
                verdicts=verdicts,
                steps=steps,
                skipped=[item for item in skipped if item],
            )
        parsed = parse_action_payload(raw)
        if isinstance(parsed, EvidenceVerdict):
            verdicts.append(parsed)
            continue  # 多结论：继续问规划器是否还有差异要产出

        action: Action = parsed
        if middleware is not None:
            from .middleware import GuardRejection

            try:
                observation = middleware.guarded_run(action.tool, action.tool_input, case)
            except GuardRejection as exc:
                # 守卫拒绝进入该步记录与审计：结论不得在缺步的情况下宣称完整。
                steps.append(
                    EvidenceStep(
                        step_no=len(steps) + 1,
                        tool=action.tool,
                        tool_input=dict(action.tool_input),
                        observation={"guard_rejected": exc.code, "reason": exc.reason},
                        basis_refs=(),
                        audit_trail=f"守卫拒绝：{exc.code} · {exc.reason}",
                    )
                )
                raise
        else:
            observation = run_tool(action.tool, action.tool_input, case)
        spec = get_tool(action.tool)  # 白名单守卫之后再取工具说明（未知工具显式报错）
        refs = _refs_from_hits(observation) if action.tool == "search_records" else ()
        steps.append(
            EvidenceStep(
                step_no=len(steps) + 1,
                tool=action.tool,
                tool_input=dict(action.tool_input),
                observation=observation,
                basis_refs=refs,
                audit_trail=f"{spec.category}：{action.log}",
            )
        )

    raise StepLimitExceeded(
        f"已达取证步数上限（{limit} 步），本例结论不完整；停在第 {len(steps)} 步"
    )
