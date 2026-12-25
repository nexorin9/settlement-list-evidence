"""只增不改的审计链：事件类型、逐级回指的记录入口、整链回放。

链的每一级都要能被回指：
    结论 → cause（哪次工具调用 / 哪个段落，payload 带 step_no 与 basis_refs）
         → 调用元数据 → 段落出处 → 规则依据（core/rules.py 只读 Rule.basis）
         → 字典版本 → 确认人 / 时刻 → 回执号。

模块层面**不提供任何 update/delete 接口**：写入只有 append（经
CaseStore.append_audit_event），读取只有 replay / query。旧记录一旦落库
就不允许被修改——内审与飞检拿到的链必须是单调增长的原始事实。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

from ..core.rules import get_rule


class AuditEventType(str, Enum):
    """审计事件类型枚举；payload 一律 JSON。"""

    CASE_CREATED = "CASE_CREATED"
    STATE_TRANSITION = "STATE_TRANSITION"
    STATE_TRANSITION_REJECTED = "STATE_TRANSITION_REJECTED"
    EVIDENCE_STEP = "EVIDENCE_STEP"
    VERDICT_PRODUCED = "VERDICT_PRODUCED"
    CONFIRM = "CONFIRM"
    SUBMIT_ATTEMPT = "SUBMIT_ATTEMPT"
    RECEIPT_RETURNED = "RECEIPT_RETURNED"
    DEGRADE = "DEGRADE"


@dataclass(frozen=True)
class AuditRecord:
    """replay 的输出单元：一条可读时序记录。"""

    seq: int
    event_type: str
    payload: dict[str, Any]
    created_at: str

    def render(self) -> str:
        """一行可读文本，供界面展示与内审导出。"""
        summary = _summarize(self.event_type, self.payload)
        return f"[{self.created_at}] #{self.seq} {self.event_type} {summary}"


def _summarize(event_type: str, payload: Mapping[str, Any]) -> str:
    """按事件类型挑关键字段拼摘要；缺字段不报错，显示为空。"""
    get = payload.get
    if event_type == AuditEventType.CASE_CREATED.value:
        return f"建例 {get('encounter_no', '')}（{get('case_dir', '')}）"
    if event_type in (
        AuditEventType.STATE_TRANSITION.value,
        AuditEventType.STATE_TRANSITION_REJECTED.value,
    ):
        rejected = "被拒" if event_type == AuditEventType.STATE_TRANSITION_REJECTED.value else ""
        return (
            f"{get('from_state', '')}→{get('to_state', '')}{rejected}"
            f"（actor={get('actor', '')}，原因={get('reason', '')}）"
        )
    if event_type == AuditEventType.EVIDENCE_STEP.value:
        return f"第 {get('step_no', '')} 步 工具={get('tool', '')}"
    if event_type == AuditEventType.VERDICT_PRODUCED.value:
        return f"结论 {get('rule_id', '')}/{get('field', '')} = {get('verdict', '')}"
    if event_type == AuditEventType.CONFIRM.value:
        return f"确认 {get('rule_id', '')}/{get('field', '')} by {get('confirmed_by', '')}"
    if event_type == AuditEventType.SUBMIT_ATTEMPT.value:
        return f"提交尝试 key={str(get('idempotency_key', ''))[:12]}…"
    if event_type == AuditEventType.RECEIPT_RETURNED.value:
        return f"回执 {get('receipt_no', '')}（{get('status', '')}）"
    if event_type == AuditEventType.DEGRADE.value:
        return f"降级：{get('level', '')} {get('detail', '')}"
    return ""


def record_case_created(store: Any, encounter_no: str, case_dir: str = "") -> int:
    """链头：建例事件。"""
    return store.append_audit_event(
        encounter_no,
        AuditEventType.CASE_CREATED.value,
        {"encounter_no": encounter_no, "case_dir": case_dir},
    )


def record_state_transition(
    store: Any,
    encounter_no: str,
    from_state: str,
    to_state: str,
    actor: str,
    reason: str = "",
    state_version: int | None = None,
) -> int:
    """合法迁移留痕；非法/并发被拒走 record_state_rejected。"""
    payload: dict[str, Any] = {
        "encounter_no": encounter_no,
        "from_state": from_state,
        "to_state": to_state,
        "actor": actor,
        "reason": reason,
    }
    if state_version is not None:
        payload["state_version"] = state_version
    return store.append_audit_event(
        encounter_no, AuditEventType.STATE_TRANSITION.value, payload
    )


def record_state_rejected(
    store: Any,
    encounter_no: str,
    from_state: str,
    to_state: str,
    actor: str,
    reason: str,
) -> int:
    """非法迁移 / 并发冲突被拒：谁、何时、从哪态到哪态、被拒原因，全记。"""
    return store.append_audit_event(
        encounter_no,
        AuditEventType.STATE_TRANSITION_REJECTED.value,
        {
            "encounter_no": encounter_no,
            "from_state": from_state,
            "to_state": to_state,
            "actor": actor,
            "reason": reason,
        },
    )


def record_evidence_step(
    store: Any,
    encounter_no: str,
    step_no: int,
    tool: str,
    tool_input: Mapping[str, Any],
    observation: Mapping[str, Any],
    basis_refs: list[Mapping[str, Any]] | None = None,
    audit_trail: str = "",
) -> int:
    """取证步骤事件：cause 级回指（哪次工具调用、落在哪个段落）。"""
    return store.append_audit_event(
        encounter_no,
        AuditEventType.EVIDENCE_STEP.value,
        {
            "encounter_no": encounter_no,
            "step_no": step_no,
            "tool": tool,
            "tool_input": dict(tool_input),
            "observation": dict(observation),
            "basis_refs": [dict(ref) for ref in (basis_refs or [])],
            "audit_trail": audit_trail,
        },
    )


def record_verdict_produced(
    store: Any,
    encounter_no: str,
    verdict_id: int,
    rule_id: str,
    field: str,
    list_value: str,
    home_value: str,
    verdict: str,
    basis_refs: list[Mapping[str, Any]],
    dict_version: str,
) -> int:
    """结论产出事件：带出处、字典版本快照，并回指规则依据（只读 RULES）。

    规则依据从 core/rules.py 现取 Rule.basis，不在审计里复制一份可被
    篡改的副本；规则未登记时显式记「未登记」，不静默。
    """
    try:
        rule = get_rule(rule_id)
        rule_basis = rule.basis
    except KeyError:
        rule_basis = f"规则 {rule_id} 未登记在规则表"
    return store.append_audit_event(
        encounter_no,
        AuditEventType.VERDICT_PRODUCED.value,
        {
            "encounter_no": encounter_no,
            "verdict_id": verdict_id,
            "rule_id": rule_id,
            "field": field,
            "list_value": list_value,
            "home_value": home_value,
            "verdict": verdict,
            "basis_refs": [dict(ref) for ref in basis_refs],
            "dict_version": dict_version,
            "rule_basis": rule_basis,
        },
    )


def record_confirm(
    store: Any,
    encounter_no: str,
    verdict_id: int,
    rule_id: str,
    field: str,
    confirmed_by: str,
    confirmed_at: str,
    dict_version: str,
) -> int:
    """人工确认事件：确认人 / 时刻 / 字典版本快照进链。"""
    return store.append_audit_event(
        encounter_no,
        AuditEventType.CONFIRM.value,
        {
            "encounter_no": encounter_no,
            "verdict_id": verdict_id,
            "rule_id": rule_id,
            "field": field,
            "confirmed_by": confirmed_by,
            "confirmed_at": confirmed_at,
            "dict_version": dict_version,
        },
    )


def record_submit_attempt(
    store: Any,
    encounter_no: str,
    idempotency_key: str,
    content_hash: str,
    actor: str,
    attempt_no: int,
    items: list[Mapping[str, Any]] | None = None,
) -> int:
    """提交尝试事件：幂等键、内容哈希、操作人进链，供重投安全边界比对。"""
    return store.append_audit_event(
        encounter_no,
        AuditEventType.SUBMIT_ATTEMPT.value,
        {
            "encounter_no": encounter_no,
            "idempotency_key": idempotency_key,
            "content_hash": content_hash,
            "actor": actor,
            "attempt_no": attempt_no,
            "items": [dict(item) for item in (items or [])],
        },
    )


def record_receipt_returned(
    store: Any,
    encounter_no: str,
    receipt_no: str,
    status: str,
    idempotency_key: str,
    dict_version: str,
) -> int:
    """回执回流事件：链尾，回执号 / 受理状态 / 字典版本进链。"""
    return store.append_audit_event(
        encounter_no,
        AuditEventType.RECEIPT_RETURNED.value,
        {
            "encounter_no": encounter_no,
            "receipt_no": receipt_no,
            "status": status,
            "idempotency_key": idempotency_key,
            "dict_version": dict_version,
        },
    )


def record_degrade(
    store: Any,
    encounter_no: str,
    level: str,
    detail: str,
) -> int:
    """降级事件：5xx 重投耗尽、4xx 拒绝等失败分档进链，不静默吞错。"""
    return store.append_audit_event(
        encounter_no,
        AuditEventType.DEGRADE.value,
        {"encounter_no": encounter_no, "level": level, "detail": detail},
    )


def replay(store: Any, encounter_no: str) -> list[AuditRecord]:
    """按病例号回放整条审计链，输出可读时序记录（供界面与内审导出）。"""
    rows = store.query_audit_events(encounter_no=encounter_no)
    return [
        AuditRecord(
            seq=row["seq"],
            event_type=row["event_type"],
            payload=row["payload"],
            created_at=row["created_at"],
        )
        for row in rows
    ]


def export_lines(store: Any, encounter_no: str) -> list[str]:
    """replay 的文本形态：一行一个事件，直接可写进导出文件。"""
    return [record.render() for record in replay(store, encounter_no)]


# 模块纪律：本文件不定义、不导出任何 update/delete 语义的入口。
_AUDIT_WRITERS = (
    record_case_created,
    record_state_transition,
    record_state_rejected,
    record_evidence_step,
    record_verdict_produced,
    record_confirm,
    record_submit_attempt,
    record_receipt_returned,
    record_degrade,
)

__all__ = [
    "AuditEventType",
    "AuditRecord",
    "export_lines",
    "replay",
    *(func.__name__ for func in _AUDIT_WRITERS),
]
