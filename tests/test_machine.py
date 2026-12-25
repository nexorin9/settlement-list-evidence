"""T47 五态机测试：合法迁移链 / 非法迁移被拒 + 记审计 / 并发推进冲突。

三条断言对应任务书：
1. 合法迁移链：待取证 → 取证中 → 待确认 → 已提交，全程审计可查；
2. 非法迁移被拒：抛 IllegalTransitionError，并记一条审计
   （actor、何时、从哪态到哪态、被拒原因）；
3. 并发保护：expected_version 不匹配 → ConcurrentUpdateError，报错而非覆盖。
"""

from __future__ import annotations

import pytest

from settle_evidence.state import audit_chain
from settle_evidence.state.machine import (
    LEGAL_TRANSITIONS,
    CaseState,
    ConcurrentUpdateError,
    IllegalTransitionError,
    StateMachine,
)
from settle_evidence.state.store import CaseStore

ENCOUNTER = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"


@pytest.fixture()
def store(tmp_path):
    return CaseStore(tmp_path / "state.db")


@pytest.fixture()
def machine(store):
    return StateMachine(store)


def test_legal_chain_with_full_audit(store, machine):
    """待取证 → 取证中 → 待确认 → 已提交：每一步状态与审计都可查。"""
    store.create_case(ENCOUNTER, case_dir="cases/001")
    assert store.get_case(ENCOUNTER).state == CaseState.PENDING_EVIDENCE.value

    machine.transition(ENCOUNTER, CaseState.EVIDENCING, "编码员甲", expected_version=1)
    machine.transition(
        ENCOUNTER, CaseState.PENDING_CONFIRMATION, "编码员甲", expected_version=2
    )
    machine.transition(ENCOUNTER, CaseState.SUBMITTED, "编码员甲", expected_version=3)

    case = store.get_case(ENCOUNTER)
    assert case.state == CaseState.SUBMITTED.value
    assert case.state_version == 4, "三次成功推进后版本号应为 4"

    events = store.query_audit_events(
        ENCOUNTER, event_type=audit_chain.AuditEventType.STATE_TRANSITION.value
    )
    assert [e["payload"]["from_state"] for e in events] == [
        "待取证",
        "取证中",
        "待确认",
    ]
    assert [e["payload"]["to_state"] for e in events] == [
        "取证中",
        "待确认",
        "已提交",
    ]
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    # 审计链可整链回放（T51 接口）。
    chain = audit_chain.replay(store, ENCOUNTER)
    assert len(chain) >= 3


def test_illegal_transition_rejected_and_audited(store, machine):
    """待取证不能直跳已提交：抛错 + 记被拒审计，原状态不被覆盖。"""
    store.create_case(ENCOUNTER)

    with pytest.raises(IllegalTransitionError) as exc_info:
        machine.transition(
            ENCOUNTER, CaseState.SUBMITTED, "编码员甲", expected_version=1
        )
    assert exc_info.value.from_state is CaseState.PENDING_EVIDENCE
    assert exc_info.value.to_state is CaseState.SUBMITTED

    case = store.get_case(ENCOUNTER)
    assert case.state == CaseState.PENDING_EVIDENCE.value, "被拒后原态必须保留"
    assert case.state_version == 1, "被拒不得推进版本号"

    rejected = store.query_audit_events(
        ENCOUNTER,
        event_type=audit_chain.AuditEventType.STATE_TRANSITION_REJECTED.value,
    )
    assert len(rejected) == 1
    payload = rejected[0]["payload"]
    assert payload["actor"] == "编码员甲"
    assert payload["from_state"] == "待取证"
    assert payload["to_state"] == "已提交"
    assert payload["reason"], "被拒原因必须入审计"
    assert rejected[0]["created_at"], "何时被拒必须入审计"

    # 终态语义：已驳回 / 已提交没有出边。
    assert LEGAL_TRANSITIONS[CaseState.SUBMITTED] == ()
    assert LEGAL_TRANSITIONS[CaseState.REJECTED] == ()


def test_concurrent_version_mismatch_raises_instead_of_overwriting(store, machine):
    """版本号不匹配 → ConcurrentUpdateError；库内状态不被覆盖。"""
    store.create_case(ENCOUNTER)
    machine.transition(ENCOUNTER, CaseState.EVIDENCING, "编码员甲", expected_version=1)
    # 库内版本已是 2；仍拿旧版本 1 来推 → 必须报错。
    with pytest.raises(ConcurrentUpdateError) as exc_info:
        machine.transition(
            ENCOUNTER, CaseState.PENDING_CONFIRMATION, "编码员乙", expected_version=1
        )
    assert exc_info.value.expected_version == 1
    assert exc_info.value.actual_version == 2

    case = store.get_case(ENCOUNTER)
    assert case.state == CaseState.EVIDENCING.value, "并发冲突不得覆盖状态"
    assert case.state_version == 2

    # 用正确版本推进仍然可行（报错而非覆盖 ≠ 锁死）。
    machine.transition(
        ENCOUNTER, CaseState.PENDING_CONFIRMATION, "编码员乙", expected_version=2
    )
    assert store.get_case(ENCOUNTER).state == CaseState.PENDING_CONFIRMATION.value


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
