"""state 包：写回通道与状态机的公共 API。

导出真实公共面（不许空文件）：存储层、五态机、幂等键、审计链、
提交编排、台账查询。adapters/amendment.py 属于适配层，不在此重复导出。
"""

from __future__ import annotations

from . import audit_chain
from .audit_chain import (
    AuditEventType,
    AuditRecord,
    export_lines,
    replay,
)
from .idempotency import (
    IDEMPOTENCY_KEY_FIELDS,
    canonical_json,
    compute_idempotency_key,
    content_hash,
    verdict_content_hash,
)
from .ledger import (
    NO_HISTORY_NOTE,
    HistoryResult,
    dict_version_snapshot,
    ledger_for_case,
    similar_history,
)
from .machine import (
    LEGAL_TRANSITIONS,
    CaseNotFoundError,
    CaseState,
    ConcurrentUpdateError,
    IllegalTransitionError,
    StateMachine,
)
from .store import CaseRow, CaseStore
from .submit import (
    RESUBMITTABLE_STATUSES,
    SUBMISSION_ACCEPTED,
    SUBMISSION_FAILED,
    SUBMISSION_REJECTED,
    SUBMISSION_UNKNOWN,
    CaseNotRegisteredError,
    NoConfirmedVerdictError,
    ResubmitContentChangedError,
    ResubmitNotAllowedError,
    StateNotSubmittableError,
    SubmitError,
    SubmitOutcome,
    resubmit_case,
    submit_case,
)

__all__ = [
    # 幂等键（T48）
    "IDEMPOTENCY_KEY_FIELDS",
    "canonical_json",
    "compute_idempotency_key",
    "content_hash",
    "verdict_content_hash",
    # 存储层
    "CaseRow",
    "CaseStore",
    # 五态机（T47）
    "LEGAL_TRANSITIONS",
    "CaseNotFoundError",
    "CaseState",
    "ConcurrentUpdateError",
    "IllegalTransitionError",
    "StateMachine",
    # 审计链（T51）
    "AuditEventType",
    "AuditRecord",
    "export_lines",
    "replay",
    "audit_chain",
    # 提交编排（T49）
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
    "resubmit_case",
    "submit_case",
    # 台账（T50）
    "NO_HISTORY_NOTE",
    "HistoryResult",
    "dict_version_snapshot",
    "ledger_for_case",
    "similar_history",
]
