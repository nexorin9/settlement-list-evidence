"""回写客户端编排：取已确认结论 → 组装 → 幂等键 → POST → 回执回流 → 状态推进。

人工确认门：一条已确认（confirmed=1）的结论都没有 → 拒绝提交并显式报错，
未勾选条目永不进提交集。

失败分档与最终状态映射（与 adapters/amendment.py 的结果对象对应）：
- 2xx accepted / 409 复用回执 → submission_status="已提交"，状态推进已提交；
- 2xx rejected → submission_status="已驳回"，状态推进已驳回（院内结论原样记录）；
- 5xx 重试耗尽 / 超时 → submission_status="状态未知"，**状态不擅自改**，待人工核对；
- 其余 4xx → 不重试，submission_status="失败"，状态不擅自改。

重投安全边界：resubmit_case 只允许在 submission_status 为「状态未知」或
「失败」时发起，且复用同一幂等键（内容哈希一致时）；内容变了拒绝重投。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..adapters.amendment import (
    AmendmentClient,
    AmendmentItem,
    AmendmentRequest,
    AmendmentResult,
    compute_request_key,
)
from ..core.models import BasisRef
from . import audit_chain
from .idempotency import content_hash
from .machine import CaseState, StateMachine
from .store import CaseStore

# submission_status 的四个合法取值；空串表示尚未发起过提交。
SUBMISSION_ACCEPTED = "已提交"
SUBMISSION_REJECTED = "已驳回"
SUBMISSION_UNKNOWN = "状态未知"
SUBMISSION_FAILED = "失败"

# 允许重投的提交状态集合。
RESUBMITTABLE_STATUSES = frozenset({SUBMISSION_UNKNOWN, SUBMISSION_FAILED})


class SubmitError(Exception):
    """提交编排层的显式报错基类。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


class NoConfirmedVerdictError(SubmitError):
    """人工确认门：没有任何已勾选确认的结论，拒绝提交。"""


class CaseNotRegisteredError(SubmitError):
    """病例未登记在台账库。"""


class StateNotSubmittableError(SubmitError):
    """当前五态不允许发起提交（例如已提交/已驳回终态）。"""


class ResubmitNotAllowedError(SubmitError):
    """submission_status 不在「状态未知/失败」，拒绝重投。"""


class ResubmitContentChangedError(SubmitError):
    """重投时结论内容已变更，幂等键不再一致，拒绝复用旧回执。"""


@dataclass(frozen=True)
class SubmitOutcome:
    """submit_case / resubmit_case 的返回值。"""

    ok: bool
    receipt_no: str | None
    status: str  # accepted / rejected / unknown
    attempts: int
    submission_status: str
    state: str  # 提交后的五态（失败档保持原态）
    error_code: str | None
    message: str
    reused: bool = False  # 409 复用既有回执


def _value_type_of(field_name: str) -> str:
    """值型 = 字段域前缀（"出院诊断.主要诊断" → "出院诊断"）。

    台账按 rule_id + field + 值型 检索「同类差异此前被改成什么」；
    前缀口径与清单字段规范的分组一致，无点号时整字段即值型。
    """
    return field_name.split(".", 1)[0] if "." in field_name else field_name


def _request_content_hash(request: AmendmentRequest) -> str:
    """请求级内容哈希：整份请求体（含 basis_refs）规范化后 sha256。"""
    return content_hash(request.to_body())


def assemble_submission(
    store: CaseStore, encounter_no: str
) -> tuple[AmendmentRequest, list[dict[str, Any]]]:
    """取已勾选确认（confirmed=1）的结论，组装修正申请请求体。

    未勾选条目不进提交集；一条已确认的都没有 → 拒绝提交并显式报错。
    """
    case = store.get_case(encounter_no)
    if case is None:
        raise CaseNotRegisteredError("CASE_NOT_REGISTERED", f"病例 {encounter_no} 未登记")

    confirmed_rows = store.list_verdicts(encounter_no, confirmed_only=True)
    if not confirmed_rows:
        raise NoConfirmedVerdictError(
            "NO_CONFIRMED_VERDICT",
            f"病例 {encounter_no} 没有任何已勾选确认的结论，拒绝提交（人工确认门）",
        )

    items: list[AmendmentItem] = []
    for row in confirmed_rows:
        items.append(
            AmendmentItem(
                field=str(row["field"]),
                current_value=str(row["list_value"]),
                suggested_value=str(row["home_value"]),
                basis_refs=tuple(BasisRef.from_dict(ref) for ref in row["basis_refs"]),
                rule_id=str(row["rule_id"]),
            )
        )

    request = AmendmentRequest(
        encounter_no=encounter_no,
        items=tuple(items),
        dict_version=str(confirmed_rows[0]["dict_version"]),
    )
    return request, confirmed_rows


def _latest_attempt_payload(
    store: CaseStore, encounter_no: str
) -> dict[str, Any] | None:
    """最近一次提交尝试的审计载荷（用于重投时比对内容哈希）。"""
    rows = store.query_audit_events(
        encounter_no=encounter_no,
        event_type=audit_chain.AuditEventType.SUBMIT_ATTEMPT.value,
    )
    return rows[-1]["payload"] if rows else None


def _attempt_count(store: CaseStore, encounter_no: str) -> int:
    """本例已发起过的提交尝试次数（审计链里的 SUBMIT_ATTEMPT 条数）。"""
    return len(
        store.query_audit_events(
            encounter_no=encounter_no,
            event_type=audit_chain.AuditEventType.SUBMIT_ATTEMPT.value,
        )
    )


def _backflow_receipt(
    store: CaseStore,
    encounter_no: str,
    request: AmendmentRequest,
    confirmed_rows: list[dict[str, Any]],
    result: AmendmentResult,
    idempotency_key: str,
) -> None:
    """回执回流：verdicts.receipt_no + ledger_entries（含字典版本快照）。"""
    receipt_no = str(result.receipt_no or "")
    for row in confirmed_rows:
        store.set_verdict_receipt(
            int(row["id"]), receipt_no, SUBMISSION_ACCEPTED
        )
        store.add_ledger_entry(
            encounter_no=encounter_no,
            rule_id=str(row["rule_id"]),
            field=str(row["field"]),
            value_type=_value_type_of(str(row["field"])),
            suggested_value=str(row["home_value"]),
            receipt_no=receipt_no,
            dict_version=str(row["dict_version"]),
        )
    audit_chain.record_receipt_returned(
        store,
        encounter_no,
        receipt_no=receipt_no,
        status=result.status,
        idempotency_key=idempotency_key,
        dict_version=request.dict_version,
    )


def _run_submission(
    store: CaseStore,
    encounter_no: str,
    actor: str,
    client: AmendmentClient,
    request: AmendmentRequest,
    confirmed_rows: list[dict[str, Any]],
) -> SubmitOutcome:
    """一次完整的提交尝试：审计 → POST → 按结果分档落库。"""
    case = store.get_case(encounter_no)
    assert case is not None  # assemble_submission 已保证
    if CaseState(case.state) is not CaseState.PENDING_CONFIRMATION:
        raise StateNotSubmittableError(
            "STATE_NOT_SUBMITTABLE",
            f"病例 {encounter_no} 当前态「{case.state}」不允许发起提交（须为待确认）",
        )

    idempotency_key = compute_request_key(request)
    request_chash = _request_content_hash(request)
    # 每条已确认结论的内容哈希在 add_verdict 落库时已写入 verdicts.content_hash，
    # 此处不重写，避免覆盖既有快照；请求级哈希只用于重投时的内容比对。

    audit_chain.record_submit_attempt(
        store,
        encounter_no,
        idempotency_key=idempotency_key,
        content_hash=request_chash,
        actor=actor,
        attempt_no=_attempt_count(store, encounter_no) + 1,
        items=[item.to_dict() for item in request.items],
    )

    result = client.submit(request)

    if result.ok and result.status == "accepted":
        machine = StateMachine(store)
        machine.transition(
            encounter_no,
            CaseState.SUBMITTED,
            actor,
            expected_version=case.state_version,
            reason="修正申请已受理，回执回流",
        )
        store.set_submission_status(encounter_no, SUBMISSION_ACCEPTED)
        _backflow_receipt(
            store, encounter_no, request, confirmed_rows, result, idempotency_key
        )
        return SubmitOutcome(
            ok=True,
            receipt_no=result.receipt_no,
            status=result.status,
            attempts=result.attempts,
            submission_status=SUBMISSION_ACCEPTED,
            state=CaseState.SUBMITTED.value,
            error_code=None,
            message=result.message,
            reused=result.reused,
        )

    if result.ok and result.status == "rejected":
        # 院内驳回是结论本身：原样记录，不覆盖、不重试。
        machine = StateMachine(store)
        machine.transition(
            encounter_no,
            CaseState.REJECTED,
            actor,
            expected_version=case.state_version,
            reason="院内驳回修正申请",
        )
        store.set_submission_status(encounter_no, SUBMISSION_REJECTED)
        audit_chain.record_receipt_returned(
            store,
            encounter_no,
            receipt_no=str(result.receipt_no or ""),
            status=result.status,
            idempotency_key=idempotency_key,
            dict_version=request.dict_version,
        )
        return SubmitOutcome(
            ok=True,
            receipt_no=result.receipt_no,
            status=result.status,
            attempts=result.attempts,
            submission_status=SUBMISSION_REJECTED,
            state=CaseState.REJECTED.value,
            error_code=None,
            message=result.message,
            reused=result.reused,
        )

    # 失败分档：5xx 耗尽/超时 → 状态未知；其余 4xx → 失败。状态列不擅自改。
    if result.error_code in ("TIMEOUT", "SERVER_ERROR", "BAD_RESPONSE"):
        submission_status = SUBMISSION_UNKNOWN
        level = "状态未知"
    else:
        submission_status = SUBMISSION_FAILED
        level = "失败"
    store.set_submission_status(encounter_no, submission_status)
    audit_chain.record_degrade(
        store,
        encounter_no,
        level=level,
        detail=f"{result.error_code or ''} {result.message}".strip(),
    )
    return SubmitOutcome(
        ok=False,
        receipt_no=None,
        status="unknown",
        attempts=result.attempts,
        submission_status=submission_status,
        state=case.state,
        error_code=result.error_code,
        message=result.message,
    )


def submit_case(
    store: CaseStore,
    encounter_no: str,
    actor: str,
    client: AmendmentClient | None = None,
) -> SubmitOutcome:
    """发起一次修正申请提交：组装 → 幂等键 → POST → 回执回流 → 状态推进。"""
    if client is None:
        client = AmendmentClient()
    request, confirmed_rows = assemble_submission(store, encounter_no)
    return _run_submission(store, encounter_no, actor, client, request, confirmed_rows)


def resubmit_case(
    store: CaseStore,
    encounter_no: str,
    actor: str,
    client: AmendmentClient | None = None,
) -> SubmitOutcome:
    """重投：只允许在「状态未知/失败」时发起，且复用同一幂等键。

    内容哈希与最近一次尝试不一致 → 拒绝（结论变了就不是同一份申请，
    须重新走确认流程），不复用旧回执。
    """
    case = store.get_case(encounter_no)
    if case is None:
        raise CaseNotRegisteredError("CASE_NOT_REGISTERED", f"病例 {encounter_no} 未登记")
    if case.submission_status not in RESUBMITTABLE_STATUSES:
        raise ResubmitNotAllowedError(
            "RESUBMIT_NOT_ALLOWED",
            f"病例 {encounter_no} 当前提交状态「{case.submission_status or '未发起'}」"
            "不允许重投（仅「状态未知」「失败」可重投）",
        )

    if client is None:
        client = AmendmentClient()
    request, confirmed_rows = assemble_submission(store, encounter_no)

    latest = _latest_attempt_payload(store, encounter_no)
    if latest is not None:
        previous_hash = str(latest.get("content_hash") or "")
        current_hash = _request_content_hash(request)
        if previous_hash and previous_hash != current_hash:
            raise ResubmitContentChangedError(
                "CONTENT_CHANGED",
                f"病例 {encounter_no} 结论内容相对上次尝试已变更，"
                "幂等键不再一致，拒绝重投复用旧回执",
            )

    return _run_submission(store, encounter_no, actor, client, request, confirmed_rows)


__all__ = [
    "RESUBMITTABLE_STATUSES",
    "SUBMISSION_ACCEPTED",
    "SUBMISSION_FAILED",
    "SUBMISSION_REJECTED",
    "SUBMISSION_UNKNOWN",
    "CaseNotRegisteredError",
    "NoConfirmedVerdictError",
    "ResubmitContentChangedError",
    "ResubmitNotAllowedError",
    "StateNotSubmittableError",
    "SubmitError",
    "SubmitOutcome",
    "assemble_submission",
    "resubmit_case",
    "submit_case",
]
