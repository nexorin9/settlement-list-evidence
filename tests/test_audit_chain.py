"""T51 只增不改审计链测试：逐级回指 / 追加后旧记录不变 / 无删除接口。

三条断言对应任务书：
1. 链的每一级可回指：造一条完整链（建例 → 步骤 → 结论 → 确认 → 提交 →
   回执），逐级查得到，payload 带 step_no、basis_refs、规则依据、字典版本、
   确认人/时刻、幂等键与回执号；
2. 追加后旧记录不被修改：先落的事件行（id/seq/event_type/payload/时刻）
   在后续追加前后逐字段一致；
3. 无删除接口：CaseStore 与审计模块层面都不存在 update/delete 审计的方法。
"""

from __future__ import annotations

import httpx
import pytest

from settle_evidence.adapters.amendment import AmendmentClient
from settle_evidence.config import AppConfig
from settle_evidence.core.models import EvidenceStep
from settle_evidence.state import audit_chain
from settle_evidence.state.audit_chain import AuditEventType
from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore
from settle_evidence.state.submit import submit_case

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


def make_client(handler) -> AmendmentClient:
    config = AppConfig(coding_base_url="http://coding.test", coding_api_token="t")
    return AmendmentClient(
        config=config,
        transport=httpx.MockTransport(handler),
        retry_backoff_base=0.0,
    )


def build_full_chain(store: CaseStore) -> dict[str, object]:
    """造一条完整链：建例 → 迁移 → 取证步骤 → 结论 → 确认 → 提交 → 回执。"""
    store.create_case(ENCOUNTER, case_dir="cases/001")
    audit_chain.record_case_created(store, ENCOUNTER, case_dir="cases/001")

    machine = StateMachine(store)
    machine.transition(ENCOUNTER, CaseState.EVIDENCING, "编码员甲", expected_version=1)

    step = EvidenceStep(
        step_no=1,
        tool="check_rule",
        tool_input={"rule_id": "R4"},
        observation={"passed": False, "rule_id": "R4"},
        basis_refs=(),
        audit_trail="规则检查：主诊断条目计数 = 2",
    )
    store.add_evidence_step(
        ENCOUNTER,
        step_no=step.step_no,
        tool=step.tool,
        tool_input=step.tool_input,
        observation=step.observation,
        basis_refs=[],
        audit_trail=step.audit_trail,
    )
    audit_chain.record_evidence_step(
        store,
        ENCOUNTER,
        step_no=step.step_no,
        tool=step.tool,
        tool_input=step.tool_input,
        observation=step.observation,
        basis_refs=[],
        audit_trail=step.audit_trail,
    )

    machine.transition(
        ENCOUNTER, CaseState.PENDING_CONFIRMATION, "编码员甲", expected_version=2
    )

    verdict_id = store.add_verdict(
        encounter_no=ENCOUNTER,
        rule_id="R4",
        field="出院诊断.主要诊断",
        list_value="甲 / 乙",
        home_value="甲",
        verdict="差异",
        basis_refs=REFS,
        dict_version=DICT_VERSION,
    )
    audit_chain.record_verdict_produced(
        store,
        ENCOUNTER,
        verdict_id=verdict_id,
        rule_id="R4",
        field="出院诊断.主要诊断",
        list_value="甲 / 乙",
        home_value="甲",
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

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"receipt_no": "R-CHAIN-1", "status": "accepted", "message": ""}
        )

    outcome = submit_case(store, ENCOUNTER, "编码员甲", client=make_client(handler))
    return {"outcome": outcome, "verdict_id": verdict_id}


def test_every_chain_level_is_pointable(store):
    """逐级回指：建例→步骤→结论→确认→提交→回执，每一级都查得到。"""
    build_full_chain(store)

    records = audit_chain.replay(store, ENCOUNTER)
    types = [r.event_type for r in records]

    expected_order = [
        AuditEventType.CASE_CREATED.value,
        AuditEventType.STATE_TRANSITION.value,
        AuditEventType.EVIDENCE_STEP.value,
        AuditEventType.STATE_TRANSITION.value,
        AuditEventType.VERDICT_PRODUCED.value,
        AuditEventType.CONFIRM.value,
        AuditEventType.SUBMIT_ATTEMPT.value,
        # 提交受理成功推进到「已提交」也留一条状态迁移审计，随后才是回执回流。
        AuditEventType.STATE_TRANSITION.value,
        AuditEventType.RECEIPT_RETURNED.value,
    ]
    assert types == expected_order, "审计链时序必须与业务顺序一致"

    by_type = {r.event_type: r for r in records}

    # 结论级：带出处（step 之外的段落回指）、规则依据、字典版本。
    produced = by_type[AuditEventType.VERDICT_PRODUCED.value].payload
    assert produced["basis_refs"][0]["start_index"] == 128
    assert "医保办发〔2021〕34 号" in produced["rule_basis"], "规则依据须回指 RULES"
    assert produced["dict_version"] == DICT_VERSION

    # 步骤级：cause 回指（哪次工具调用）。
    step_payload = by_type[AuditEventType.EVIDENCE_STEP.value].payload
    assert step_payload["step_no"] == 1
    assert step_payload["tool"] == "check_rule"

    # 确认级：确认人 / 时刻。
    confirm_payload = by_type[AuditEventType.CONFIRM.value].payload
    assert confirm_payload["confirmed_by"] == "编码员甲"
    assert confirm_payload["confirmed_at"]

    # 提交级：幂等键；回执级：回执号。
    attempt_payload = by_type[AuditEventType.SUBMIT_ATTEMPT.value].payload
    assert len(attempt_payload["idempotency_key"]) == 64
    assert attempt_payload["content_hash"]
    receipt_payload = by_type[AuditEventType.RECEIPT_RETURNED.value].payload
    assert receipt_payload["receipt_no"] == "R-CHAIN-1"
    assert receipt_payload["idempotency_key"] == attempt_payload["idempotency_key"]

    # seq 单调递增；render 输出可读时序。
    assert [r.seq for r in records] == list(range(1, len(records) + 1))
    lines = audit_chain.export_lines(store, ENCOUNTER)
    assert len(lines) == len(records)
    assert all(line.strip() for line in lines)


def test_appending_never_modifies_old_records(store):
    """只增不改：追加新事件后，旧事件行逐字段不变。"""
    build_full_chain(store)
    before = store.query_audit_events(encounter_no=ENCOUNTER)
    assert before, "完整链应先落若干事件"

    # 再追加两条（降级 + 又一条状态被拒），旧记录不得被碰。
    audit_chain.record_degrade(store, ENCOUNTER, level="状态未知", detail="测试追加")
    store.append_audit_event(
        ENCOUNTER, AuditEventType.DEGRADE.value, {"encounter_no": ENCOUNTER}
    )

    after = store.query_audit_events(encounter_no=ENCOUNTER)
    assert len(after) == len(before) + 2
    for old_row, new_row in zip(before, after[: len(before)]):
        assert old_row["id"] == new_row["id"]
        assert old_row["seq"] == new_row["seq"]
        assert old_row["event_type"] == new_row["event_type"]
        assert old_row["payload"] == new_row["payload"]
        assert old_row["created_at"] == new_row["created_at"], "旧记录时刻不得被改写"


def test_no_update_or_delete_interface_exists(store):
    """无删除接口：CaseStore 与审计模块层面都不暴露 update/delete 审计语义。"""
    forbidden_on_store = (
        "update_audit_event",
        "delete_audit_event",
        "update_audit",
        "delete_audit",
        "modify_audit_event",
        "remove_audit_event",
    )
    for name in forbidden_on_store:
        assert not hasattr(store, name), f"CaseStore 不得提供 {name}"

    # 扫描 store 实例：凡名字同时含 audit 与 update/delete/modify/remove 的一律没有。
    for name in dir(store):
        lowered = name.lower()
        if "audit" in lowered and any(
            verb in lowered for verb in ("update", "delete", "modify", "remove")
        ):
            pytest.fail(f"CaseStore 暴露了可改审计的接口：{name}")

    # 审计模块同样干净：只有 append（经 store）与 replay/query。
    for name in dir(audit_chain):
        if name.startswith("_"):
            continue
        lowered = name.lower()
        assert not (
            any(verb in lowered for verb in ("update", "delete", "modify", "remove"))
        ), f"audit_chain 暴露了可改审计的接口：{name}"

    # 事件类型枚举里也没有任何「改/删」语义的类型。
    for member in AuditEventType:
        assert "DELETE" not in member.value
        assert "UPDATE" not in member.value


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
