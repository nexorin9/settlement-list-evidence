"""T49 回写编排测试（MockTransport 协议替身）：四类失败分档 + 人工确认门 + 重投边界。

四条断言对应任务书：
1. 409 复用回执 → submission_status=已提交，状态推进已提交；
2. 5xx 重投后仍只一份申请（替身计数），回执回流台账；
3. 4xx 不重试 → submission_status=失败，五态保持待确认；
4. 超时 → submission_status=状态未知，五态不擅自改，待人工核对。
"""

from __future__ import annotations

import httpx
import pytest

from settle_evidence.adapters.amendment import AmendmentClient
from settle_evidence.config import AppConfig
from settle_evidence.state import audit_chain
from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore
from settle_evidence.state.submit import (
    NoConfirmedVerdictError,
    ResubmitContentChangedError,
    ResubmitNotAllowedError,
    resubmit_case,
    submit_case,
)

ENCOUNTER = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"
DICT_VERSION = "2026-11 版"
REFS = [
    {
        "record_id": "REC-EXAMPLE-CASE-0001",
        "para_no": 4,
        "start_index": 128,
        "char_len": 22,
        "quote": "……主要诊断……",
    }
]


@pytest.fixture()
def store(tmp_path):
    return CaseStore(tmp_path / "state.db")


@pytest.fixture()
def pending_case(store):
    """造一例走到「待确认」，并落一条已确认的差异结论。"""
    store.create_case(ENCOUNTER, case_dir="cases/001")
    machine = StateMachine(store)
    machine.transition(ENCOUNTER, CaseState.EVIDENCING, "编码员甲", expected_version=1)
    machine.transition(
        ENCOUNTER, CaseState.PENDING_CONFIRMATION, "编码员甲", expected_version=2
    )
    verdict_id = store.add_verdict(
        encounter_no=ENCOUNTER,
        rule_id="R4",
        field="出院诊断.主要诊断",
        list_value="急性ST段抬高型心肌梗死 / 急性前壁心肌梗死",
        home_value="急性ST段抬高型心肌梗死",
        verdict="差异",
        basis_refs=REFS,
        dict_version=DICT_VERSION,
    )
    store.confirm_verdict(verdict_id, "编码员甲")
    row = store.get_verdict(verdict_id)
    audit_chain.record_confirm(
        store,
        ENCOUNTER,
        verdict_id=verdict_id,
        rule_id=row["rule_id"],
        field=row["field"],
        confirmed_by=row["confirmed_by"],
        confirmed_at=row["confirmed_at"],
        dict_version=row["dict_version"],
    )
    return verdict_id


def make_client(handler) -> AmendmentClient:
    config = AppConfig(coding_base_url="http://coding.test", coding_api_token="t")
    return AmendmentClient(
        config=config,
        transport=httpx.MockTransport(handler),
        retry_backoff_base=0.0,
    )


def test_409_reuses_existing_receipt_and_submits(pending_case, store):
    """409 回执冲突：复用既有回执，状态已提交，台账落回执号。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={"receipt_no": "R-OLD-77", "status": "accepted", "message": "已存在"},
        )

    outcome = submit_case(store, ENCOUNTER, "编码员甲", client=make_client(handler))

    assert outcome.ok is True
    assert outcome.receipt_no == "R-OLD-77"
    assert outcome.reused is True
    assert outcome.submission_status == "已提交"
    assert outcome.state == CaseState.SUBMITTED.value

    case = store.get_case(ENCOUNTER)
    assert case.state == CaseState.SUBMITTED.value
    ledger = store.list_ledger_entries(encounter_no=ENCOUNTER)
    assert len(ledger) == 1
    assert ledger[0]["receipt_no"] == "R-OLD-77"
    assert ledger[0]["dict_version"] == DICT_VERSION


def test_5xx_retry_yields_single_application(pending_case, store):
    """5xx 重投：最多 3 次尝试、同一幂等键，服务端只受理一份，回执回流。"""
    posts = {"count": 0, "keys": set()}

    def handler(request: httpx.Request) -> httpx.Response:
        posts["count"] += 1
        posts["keys"].add(request.headers["Idempotency-Key"])
        if posts["count"] <= 2:
            return httpx.Response(500, json={"message": "服务端错误"})
        return httpx.Response(
            200,
            json={"receipt_no": "R-NEW-01", "status": "accepted", "message": "已受理"},
        )

    outcome = submit_case(store, ENCOUNTER, "编码员甲", client=make_client(handler))

    assert outcome.ok is True
    assert outcome.attempts == 3
    assert posts["count"] == 3
    assert len(posts["keys"]) == 1, "重试必须复用同一幂等键"
    assert outcome.receipt_no == "R-NEW-01"
    assert outcome.state == CaseState.SUBMITTED.value

    ledger = store.list_ledger_entries(encounter_no=ENCOUNTER)
    assert len(ledger) == 1, "只产生一份申请，台账只回流一条"
    assert ledger[0]["receipt_no"] == "R-NEW-01"
    row = store.get_verdict(pending_case)
    assert row["receipt_no"] == "R-NEW-01"
    assert row["submission_status"] == "已提交"


def test_4xx_not_retried_marks_failed(pending_case, store):
    """4xx（除 409）：不重试，submission_status=失败，五态保持待确认。"""
    posts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        posts["count"] += 1
        return httpx.Response(422, json={"message": "字段校验失败"})

    outcome = submit_case(store, ENCOUNTER, "编码员甲", client=make_client(handler))

    assert outcome.ok is False
    assert outcome.attempts == 1, "4xx 不得重试"
    assert posts["count"] == 1
    assert outcome.submission_status == "失败"
    assert outcome.state == CaseState.PENDING_CONFIRMATION.value, "状态不擅自改"

    case = store.get_case(ENCOUNTER)
    assert case.state == CaseState.PENDING_CONFIRMATION.value
    assert case.submission_status == "失败"
    assert store.list_ledger_entries(encounter_no=ENCOUNTER) == [], "失败不得落台账"
    degraded = store.query_audit_events(
        ENCOUNTER, event_type=audit_chain.AuditEventType.DEGRADE.value
    )
    assert len(degraded) == 1


def test_timeout_marks_unknown_status(pending_case, store):
    """超时：重投耗尽后 submission_status=状态未知，待人工核对。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("连接超时")

    outcome = submit_case(store, ENCOUNTER, "编码员甲", client=make_client(handler))

    assert outcome.ok is False
    assert outcome.attempts == 3
    assert outcome.submission_status == "状态未知"
    assert outcome.state == CaseState.PENDING_CONFIRMATION.value

    case = store.get_case(ENCOUNTER)
    assert case.state == CaseState.PENDING_CONFIRMATION.value
    assert case.submission_status == "状态未知"
    assert store.list_ledger_entries(encounter_no=ENCOUNTER) == []


def test_manual_confirmation_gate_blocks_submit(store, pending_case):
    """人工确认门：取消勾选后一条已确认的都没有 → 拒绝提交，不发请求。"""
    # 造第二例未确认的结论场景：直接对没有确认条目的病例提交。
    store.create_case("OTHER-001")
    machine = StateMachine(store)
    machine.transition("OTHER-001", CaseState.EVIDENCING, "编码员甲", expected_version=1)
    machine.transition(
        "OTHER-001", CaseState.PENDING_CONFIRMATION, "编码员甲", expected_version=2
    )

    posts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        posts["count"] += 1
        return httpx.Response(200, json={"receipt_no": "R", "status": "accepted"})

    with pytest.raises(NoConfirmedVerdictError):
        submit_case(store, "OTHER-001", "编码员甲", client=make_client(handler))
    assert posts["count"] == 0, "人工确认门必须拦住请求"


def test_resubmit_only_from_unknown_or_failed(pending_case, store):
    """重投边界：状态未知可重投（复用同一幂等键）；正常状态拒绝重投。"""

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("连接超时")

    first = submit_case(store, ENCOUNTER, "编码员甲", client=make_client(timeout_handler))
    assert first.submission_status == "状态未知"

    # 已提交/已驳回等状态不允许重投：本例尚未提交成功，先验证非重投态拒绝。
    # 直接对「未发起」的病例重投 → 拒绝。
    store.create_case("FRESH-001")
    with pytest.raises(ResubmitNotAllowedError):
        resubmit_case(
            store, "FRESH-001", "编码员甲", client=make_client(timeout_handler)
        )

    # 状态未知 → 允许重投，且复用同一幂等键。
    keys = set()

    def ok_handler(request: httpx.Request) -> httpx.Response:
        keys.add(request.headers["Idempotency-Key"])
        return httpx.Response(
            200, json={"receipt_no": "R-RETRY-1", "status": "accepted", "message": ""}
        )

    second = resubmit_case(store, ENCOUNTER, "编码员甲", client=make_client(ok_handler))
    assert second.ok is True
    assert second.receipt_no == "R-RETRY-1"
    assert second.state == CaseState.SUBMITTED.value

    attempts = store.query_audit_events(
        ENCOUNTER, event_type=audit_chain.AuditEventType.SUBMIT_ATTEMPT.value
    )
    assert len(attempts) == 2
    assert attempts[0]["payload"]["idempotency_key"] == attempts[1]["payload"][
        "idempotency_key"
    ], "重投必须复用同一幂等键"


def test_resubmit_rejects_changed_content(pending_case, store):
    """重投时内容已变更（多了一条已确认结论）→ 拒绝，不复用旧回执。"""

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("连接超时")

    submit_case(store, ENCOUNTER, "编码员甲", client=make_client(timeout_handler))

    # 编码员又确认了一条新结论：内容哈希变了，重投必须被拒。
    extra = store.add_verdict(
        encounter_no=ENCOUNTER,
        rule_id="R4",
        field="出院诊断.其他诊断",
        list_value="高血压",
        home_value="原发性高血压",
        verdict="差异",
        basis_refs=REFS,
        dict_version=DICT_VERSION,
    )
    store.confirm_verdict(extra, "编码员甲")

    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"receipt_no": "R", "status": "accepted"})

    with pytest.raises(ResubmitContentChangedError):
        resubmit_case(store, ENCOUNTER, "编码员甲", client=make_client(ok_handler))


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
