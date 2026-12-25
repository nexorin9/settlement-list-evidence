"""拒判与降级路径回归（T37）。

四类降级各一断言 + 「降级后状态未推进」断言（用真实 store/状态机验证：
降级路径不调用 transition，状态与版本号停在降级前）。
"""

from __future__ import annotations

import pytest

from engine_support import make_bundle
from settle_evidence.core.degrade import (
    DEGRADE_CODES,
    DEGRADE_MATRIX,
    SEMANTIC_PENDING_LABEL,
    apply_degrade,
    dict_code_missing_label,
    semantic_pending_record,
)
from settle_evidence.core.engine import VERDICT_UNKNOWN, evaluate_rule
from settle_evidence.core.models import BasisRef, EvidenceVerdict
from settle_evidence.evidence.basis_guard import guard_verdict
from settle_evidence.state.audit_chain import AuditEventType, record_degrade, replay
from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore


@pytest.fixture()
def store(tmp_path):
    s = CaseStore(str(tmp_path / "state.db"))
    yield s
    s.close()


def test_matrix_has_four_degrades_with_submit_and_state_semantics():
    """四类降级齐备：全部不进提交集、全部不推进状态。"""
    assert set(DEGRADE_CODES) == set(DEGRADE_MATRIX)
    assert len(DEGRADE_CODES) == 4
    for code in DEGRADE_CODES:
        spec = DEGRADE_MATRIX[code]
        assert spec.enters_submit_set is False, f"{code} 不得进提交集"
        assert spec.state_impact == "不推进", f"{code} 状态语义必须是不推进"
        assert spec.label.strip() and spec.ui_hint.strip()
        assert spec.verdict_effect in ("作废", "无法判定", "待人工判读")


def test_basis_reject_degrade():
    """出处不成立 → 作废标签；与 basis_guard 联动。"""
    bundle = make_bundle(records=[
        {"record_id": "REC-D-1", "doc_type": "出院记录", "para_no": 1,
         "start_index": 0, "char_len": 6, "text": "出院诊断。\n"},
    ])
    bad = EvidenceVerdict(
        field="出院诊断.主要诊断", list_value="A", home_value="B", verdict="差异",
        basis_refs=(BasisRef(record_id="REC-GHOST", para_no=9, start_index=0,
                             char_len=1, quote="x"),),
        dict_version="本院字典-2025Q1", rule_id="R14",
    )
    guard = guard_verdict(bad, bundle.records)
    assert guard.valid is False
    record = apply_degrade(
        "BASIS_REJECT", bundle.encounter_no,
        rule_id=bad.rule_id, field=bad.field, detail=guard.reason,
    )
    assert record.label == "出处不成立，本条作废"
    assert DEGRADE_MATRIX[record.code].verdict_effect == "作废"
    payload = record.to_dict()
    assert payload["event"] == "DEGRADE_BASIS_REJECT"
    assert payload["enters_submit_set"] is False
    assert payload["encounter_no"] == bundle.encounter_no


def test_dict_code_missing_degrade_not_violation():
    """字典缺码 → 不判违规：引擎出「无法判定」+ 降级标签带版本号与码。"""
    bundle = make_bundle(settlement={
        "出院诊断条目": [
            {"诊断类别": "出院诊断", "名称": "扩张型心肌病", "代码": "I51300", "是否主诊断": "是"},
        ],
        "主诊断条目": [],
    })
    outcome = evaluate_rule(bundle, "R9", dict_lookup=lambda code, domain: False)
    assert outcome.verdict == VERDICT_UNKNOWN
    label = dict_code_missing_label("I51300", bundle.dict_version)
    assert "本院字典-2025Q1" in label and "I51300" in label and "无此码" in label
    record = apply_degrade("DICT_CODE_MISSING", "ENC-D-02", rule_id="R9",
                           field="出院诊断.诊断代码位结构", detail=label,
                           context={"code": "I51300", "dict_version": bundle.dict_version})
    assert DEGRADE_MATRIX[record.code].verdict_effect == "无法判定"
    assert "不判违规" in DEGRADE_MATRIX[record.code].ui_hint


def test_emr_no_records_degrade():
    """EMR 无段落 → 「无法取证」标签，不判违规不静默。"""
    record = apply_degrade("EMR_NO_RECORDS", "ENC-D-03", rule_id="R13",
                           field="出院诊断.主要诊断选择",
                           detail="EMR 返回 0 段落", context={"paragraphs": 0})
    assert record.label == "无法取证"
    assert "无法取证" in DEGRADE_MATRIX[record.code].ui_hint


def test_model_unreachable_degrade_semantic_pending():
    """模型不可达 → 语义结论标「待人工判读」+ 保留段落索引；确定性层不受影响。"""
    record = semantic_pending_record("ENC-D-04", "R14", "出院诊断.主要诊断", paragraphs_kept=3)
    assert record.label == SEMANTIC_PENDING_LABEL == "待人工判读"
    assert record.context["paragraphs_kept"] == 3
    assert record.context["hard_layer_unaffected"] is True
    # 硬校验层照常出结论（R4 不依赖模型）
    bundle = make_bundle()
    assert evaluate_rule(bundle, "R4").verdict == "一致"


def test_unknown_degrade_code_raises():
    with pytest.raises(KeyError):
        apply_degrade("NOT_A_CODE", "ENC-X")


def test_state_not_advanced_after_degrade(store):
    """降级后状态未推进：病例停在降级前状态，版本号不变，不自动提交。"""
    store.create_case("ENC-D-05", case_dir="inbox/ENC-D-05")
    machine = StateMachine(store)
    initial = store.get_case("ENC-D-05")
    machine.transition(
        "ENC-D-05", CaseState.EVIDENCING, actor="编码员甲",
        expected_version=initial.state_version,
    )
    case_before = store.get_case("ENC-D-05")
    assert case_before.state == CaseState.EVIDENCING.value
    version_before = case_before.state_version

    # 降级路径：只生成记录，不调用 transition（契约见 degrade.py docstring）
    record = apply_degrade("MODEL_UNREACHABLE", "ENC-D-05", rule_id="R13",
                           field="出院诊断.主要诊断")
    assert record.to_dict()["state_impact"] == "不推进"

    case_after = store.get_case("ENC-D-05")
    assert case_after.state == CaseState.EVIDENCING.value  # 状态未推进
    assert case_after.state_version == version_before  # 版本号未变
    assert case_after.submission_status in ("", None)  # 未生成提交
    # 也不得自动进入待确认/已提交
    assert case_after.state != CaseState.PENDING_CONFIRMATION.value
    assert case_after.state != CaseState.SUBMITTED.value


def test_degrade_record_payload_is_audit_ready(store):
    """降级记录可落审计链：record_degrade 进链后 replay 可读（只落 id 与摘要）。"""
    store.create_case("ENC-D-06", case_dir="inbox/ENC-D-06")
    record = apply_degrade("BASIS_REJECT", "ENC-D-06", rule_id="R4",
                           field="出院诊断.主要诊断", detail="出处未命中")
    payload = record.to_dict()
    assert payload["encounter_no"] == "ENC-D-06"
    assert payload["recorded_at"]  # 时刻已填
    # 隐私边界：context 只落码/计数/版本，不落患者可识别原文
    assert "quote" not in payload.get("context", {})
    # 审计链事件类型覆盖降级（T51 枚举含 DEGRADE）
    assert AuditEventType.DEGRADE.value == "DEGRADE"
    # 落链 + 回放：降级事件进审计链且可读
    record_degrade(store, "ENC-D-06", level=record.code, detail=record.detail)
    events = replay(store, "ENC-D-06")
    degrade_events = [e for e in events if e.event_type == AuditEventType.DEGRADE.value]
    assert len(degrade_events) == 1
    assert degrade_events[0].payload["level"] == "BASIS_REJECT"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
