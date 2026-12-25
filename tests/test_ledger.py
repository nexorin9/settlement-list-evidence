"""T50 台账回流与历史回填测试：回执落库 / 同类检索命中 / 无既往记录显式返回。

三条断言对应任务书：
1. 回执回流落库（病例、结论、确认人、时刻、回执号、字典版本快照）；
2. 同类差异检索命中（rule_id + field + 值型，排除当前病例）；
3. 历史为空时显式返回空列表 + 「无既往记录」标记（纯查询，不预填不勾选）。
"""

from __future__ import annotations

import httpx
import pytest

from settle_evidence.adapters.amendment import AmendmentClient
from settle_evidence.config import AppConfig
from settle_evidence.state.ledger import (
    NO_HISTORY_NOTE,
    dict_version_snapshot,
    ledger_for_case,
    similar_history,
)
from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore
from settle_evidence.state.submit import submit_case

DICT_VERSION = "2026-11 版"
REFS = [
    {
        "record_id": "REC-1",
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


def prepare_confirmed_case(store: CaseStore, encounter_no: str) -> int:
    store.create_case(encounter_no, case_dir=f"cases/{encounter_no}")
    machine = StateMachine(store)
    machine.transition(encounter_no, CaseState.EVIDENCING, "编码员甲", expected_version=1)
    machine.transition(
        encounter_no, CaseState.PENDING_CONFIRMATION, "编码员甲", expected_version=2
    )
    verdict_id = store.add_verdict(
        encounter_no=encounter_no,
        rule_id="R4",
        field="出院诊断.主要诊断",
        list_value="甲 / 乙",
        home_value="甲",
        verdict="差异",
        basis_refs=REFS,
        dict_version=DICT_VERSION,
    )
    store.confirm_verdict(verdict_id, "编码员甲")
    return verdict_id


def test_receipt_backflow_lands_in_ledger(store):
    """回执回流：submit_case 后台账有完整一条（含字典版本快照与时刻）。"""
    encounter = "CASE-A-0001"
    prepare_confirmed_case(store, encounter)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"receipt_no": "R-LEDGER-1", "status": "accepted", "message": ""}
        )

    outcome = submit_case(store, encounter, "编码员甲", client=make_client(handler))
    assert outcome.ok is True

    ledger = ledger_for_case(store, encounter)
    assert len(ledger) == 1
    entry = ledger[0]
    assert entry["encounter_no"] == encounter
    assert entry["rule_id"] == "R4"
    assert entry["field"] == "出院诊断.主要诊断"
    assert entry["value_type"] == "出院诊断"
    assert entry["suggested_value"] == "甲"
    assert entry["receipt_no"] == "R-LEDGER-1"
    assert entry["dict_version"] == DICT_VERSION, "字典版本快照必须随台账落库"
    assert entry["submitted_at"], "回流时刻必须落库"

    # 确认人经 verdicts 行可回指（台账查询侧的字典版本快照补记）。
    assert dict_version_snapshot(store, encounter) == DICT_VERSION


def test_similar_history_finds_previous_correction(store):
    """同类差异检索：rule_id + field + 值型 命中既往改法，排除当前病例。"""
    prepare_confirmed_case(store, "CASE-A-0001")
    prepare_confirmed_case(store, "CASE-B-0002")

    # CASE-B 已按既往方式改过（直接落台账，模拟历史）；CASE-A 也有一条既往改法。
    store.add_ledger_entry(
        encounter_no="CASE-B-0002",
        rule_id="R4",
        field="出院诊断.主要诊断",
        value_type="出院诊断",
        suggested_value="甲",
        receipt_no="R-HIST-9",
        dict_version="2026-05 版",
    )
    store.add_ledger_entry(
        encounter_no="CASE-A-0001",
        rule_id="R4",
        field="出院诊断.主要诊断",
        value_type="出院诊断",
        suggested_value="甲",
        receipt_no="R-A-1",
        dict_version="2026-05 版",
    )

    history = similar_history(
        store, "R4", "出院诊断.主要诊断", "出院诊断", exclude_encounter="CASE-B-0002"
    )
    assert history.has_history is True
    assert history.note == ""
    assert len(history.entries) == 1
    entry = history.entries[0]
    assert entry["encounter_no"] == "CASE-A-0001"
    assert entry["suggested_value"] == "甲"
    assert entry["receipt_no"]  # 既往改法 + 回执号 + 时刻 作为参考列

    # 不排除时两条都在；排除当前病例后只剩既往那条。
    both = similar_history(store, "R4", "出院诊断.主要诊断", "出院诊断")
    assert len(both.entries) == 2
    only_history = similar_history(
        store, "R4", "出院诊断.主要诊断", "出院诊断", exclude_encounter="CASE-A-0001"
    )
    assert [e["encounter_no"] for e in only_history.entries] == ["CASE-B-0002"]


def test_empty_history_returns_explicit_marker(store):
    """无既往记录：显式返回空列表 + 「无既往记录」标记，不静默。"""
    history = similar_history(store, "R4", "出院诊断.主要诊断", "出院诊断")
    assert history.entries == []
    assert history.has_history is False
    assert history.note == NO_HISTORY_NOTE == "无既往记录"
    assert history.is_empty()

    # 未登记的规则同样显式空返回（纯查询不炸、不预填）。
    other = similar_history(store, "R99", "不存在.字段", "不存在")
    assert other.entries == []
    assert other.note == NO_HISTORY_NOTE


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
