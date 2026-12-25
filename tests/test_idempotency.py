"""T48 幂等键测试：键稳定性 / 内容变更键不同 / 同键复用回执。

三条断言对应任务书：
1. 键稳定性——同一批字段在不同时间（monkeypatch 时钟）、不同进程、
   不同窗口会话下算出同一个键；
2. 内容变更后键不同——list_value 被改过 → 键不同；home_value 被改过
   （不进键的字段）→ 键相同但内容哈希不同；
3. 同键复用回执——存储层按「键 + 内容哈希」判重：内容一致复用旧回执，
   内容不一致不得复用。
"""

from __future__ import annotations

import time

import pytest

from settle_evidence.state.idempotency import (
    compute_idempotency_key,
    content_hash,
    verdict_content_hash,
)
from settle_evidence.state.store import CaseStore

ENCOUNTER = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"
REFS = [
    {
        "record_id": "REC-EXAMPLE-CASE-0001",
        "para_no": 4,
        "start_index": 128,
        "char_len": 22,
        "quote": "……主要诊断……",
    }
]


def test_key_is_stable_across_time_and_sessions(monkeypatch):
    """不同时间（时钟被 monkeypatch 成任意值）、重复构造调用，键不变。"""
    baseline = compute_idempotency_key(
        ENCOUNTER, "R4", "出院诊断.主要诊断", "甲 / 乙", "2026-11 版"
    )

    # 模拟「另一个时间」：把时钟钉到不同的固定值再算，键必须一致。
    for fake_now in (0.0, 1_893_456_000.0, time.time() + 10**6):
        monkeypatch.setattr(time, "time", lambda _n=fake_now: _n)
        again = compute_idempotency_key(
            ENCOUNTER, "R4", "出院诊断.主要诊断", "甲 / 乙", "2026-11 版"
        )
        assert again == baseline, "幂等键与时钟有关，违反键稳定性"

    # 模拟「不同进程 / 不同窗口会话」：重新构造参数对象再算，键仍一致。
    fields = {
        "encounter_no": ENCOUNTER,
        "rule_id": "R4",
        "field": "出院诊断.主要诊断",
        "list_value": "甲 / 乙",
        "dict_version": "2026-11 版",
    }
    rebuilt = compute_idempotency_key(**fields)
    assert rebuilt == baseline

    # 键必须是 64 位 sha256 hex。
    assert len(baseline) == 64
    int(baseline, 16)  # 非法 hex 会抛 ValueError


def test_content_change_breaks_key_or_hash():
    """键字段变了 → 键不同；不进键的内容变了 → 键同但内容哈希不同。"""
    key_a = compute_idempotency_key(
        ENCOUNTER, "R4", "出院诊断.主要诊断", "甲 / 乙", "2026-11 版"
    )
    key_b = compute_idempotency_key(
        ENCOUNTER, "R4", "出院诊断.主要诊断", "甲", "2026-11 版"  # list_value 被改
    )
    assert key_a != key_b, "list_value 变更必须改变幂等键"

    # home_value 不进键：键相同，但内容哈希必须不同（存储层据此拒绝复用）。
    payload_a = {
        "rule_id": "R4",
        "field": "出院诊断.主要诊断",
        "list_value": "甲 / 乙",
        "home_value": "甲",
        "basis_refs": REFS,
        "dict_version": "2026-11 版",
    }
    payload_b = dict(payload_a, home_value="乙")  # 建议值被改过
    assert verdict_content_hash(**payload_a) == verdict_content_hash(**payload_a)
    assert verdict_content_hash(**payload_a) != verdict_content_hash(**payload_b)
    assert content_hash(payload_a) != content_hash(payload_b)


def test_same_key_reuses_receipt_but_changed_content_does_not(tmp_path):
    """同键且内容一致 → 复用旧回执；内容变更 → 不得复用。"""
    store = CaseStore(tmp_path / "state.db")
    verdict_id = store.add_verdict(
        encounter_no=ENCOUNTER,
        rule_id="R4",
        field="出院诊断.主要诊断",
        list_value="甲 / 乙",
        home_value="甲",
        verdict="差异",
        basis_refs=REFS,
        dict_version="2026-11 版",
    )
    store.confirm_verdict(verdict_id, "编码员甲")
    store.set_verdict_receipt(verdict_id, "R-0001", "已提交")

    # 内容一致：键 + 内容哈希都对得上 → 复用旧回执号。
    reused = store.find_reusable_receipt(
        ENCOUNTER, "R4", "出院诊断.主要诊断", "甲 / 乙", "2026-11 版",
        content={"home_value": "甲", "basis_refs": REFS},
    )
    assert reused == "R-0001", "同键同内容必须复用旧回执"

    # 内容变更（home_value 被改过）：不得复用旧回执。
    not_reused = store.find_reusable_receipt(
        ENCOUNTER, "R4", "出院诊断.主要诊断", "甲 / 乙", "2026-11 版",
        content={"home_value": "乙", "basis_refs": REFS},
    )
    assert not_reused is None, "内容变了不得复用旧回执"

    # 键字段变更（list_value 被改过）：查无同键记录，同样不复用。
    other_key = store.find_reusable_receipt(
        ENCOUNTER, "R4", "出院诊断.主要诊断", "甲", "2026-11 版",
        content={"home_value": "甲", "basis_refs": REFS},
    )
    assert other_key is None


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
