"""字段级差异结论 schema 回归（T32）。

结构校验失败 = 该条结论作废：不补默认值、不塞半成品。
另锁「schema 与金标准字段对齐」：expected_verdict 与 schema 的 verdict 枚举一一对应。
"""

from __future__ import annotations

import pytest

from settle_evidence.core.schema import (
    REQUIRED_FIELDS,
    VERDICT_VALUES,
    StructuredOutputError,
    validate_verdict,
)

VALID_PAYLOAD = {
    "field": "出院诊断.主要诊断",
    "list_value": "急性ST段抬高型心肌梗死",
    "home_value": "急性前壁心肌梗死",
    "verdict": "差异",
    "basis_refs": [
        {
            "record_id": "REC-G-0001",
            "para_no": 4,
            "start_index": 444,
            "char_len": 20,
            "quote": "出院诊断：急性心肌梗死。",
        }
    ],
    "dict_version": "本院字典-2025Q1",
    "rule_id": "R4",
}


def test_valid_payload_passes():
    """合法结论通过校验，字段逐一落位。"""
    verdict = validate_verdict(dict(VALID_PAYLOAD))
    assert verdict.field == "出院诊断.主要诊断"
    assert verdict.verdict == "差异"
    assert verdict.rule_id == "R4"
    assert len(verdict.basis_refs) == 1
    assert verdict.basis_refs[0].start_index == 444


def test_missing_field_invalidated():
    """缺字段作废：列出缺哪些字段，不补默认值。"""
    payload = dict(VALID_PAYLOAD)
    del payload["dict_version"]
    with pytest.raises(StructuredOutputError) as exc_info:
        validate_verdict(payload)
    assert "dict_version" in str(exc_info.value)


def test_wrong_type_invalidated():
    """类型错作废：field 非字符串、basis_refs 非数组各自报错。"""
    with pytest.raises(StructuredOutputError):
        validate_verdict(dict(VALID_PAYLOAD, field=123))
    with pytest.raises(StructuredOutputError):
        validate_verdict(dict(VALID_PAYLOAD, basis_refs="不是数组"))
    with pytest.raises(StructuredOutputError):
        validate_verdict(dict(VALID_PAYLOAD, basis_refs=[{"record_id": "x"}]))  # 出处缺字段


def test_illegal_verdict_invalidated():
    """非法 verdict 作废：取值必须在枚举内。"""
    with pytest.raises(StructuredOutputError) as exc_info:
        validate_verdict(dict(VALID_PAYLOAD, verdict="大概差异"))
    assert "verdict 取值非法" in str(exc_info.value)


def test_non_dict_payload_invalidated():
    with pytest.raises(StructuredOutputError):
        validate_verdict(["不是对象"])


def test_gold_verdict_enum_alignment():
    """schema 与金标准对齐：两边 verdict 枚举一一对应（顺序与取值都一致）。"""
    import sys, os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.join(root, "tools") not in sys.path:
        sys.path.insert(0, os.path.join(root, "tools"))
    from gold_fixture import VERDICT_VALUES as GOLD_VERDICT_VALUES

    assert tuple(VERDICT_VALUES) == tuple(GOLD_VERDICT_VALUES)
    # 金标准夹具里的每个 expected_verdict 都落在 schema 枚举内
    from gold_fixture import load_gold_report

    report = load_gold_report()
    assert report.errors == [], f"夹具错误混入：{report.errors}"
    for case in report.cases:
        assert case.expected_verdict in VERDICT_VALUES, case.case_id


def test_required_fields_match_verdict_dataclass():
    """REQUIRED_FIELDS 与 EvidenceVerdict 字段一一对应（schema 不漂移）。"""
    from dataclasses import fields as dc_fields

    from settle_evidence.core.models import EvidenceVerdict

    verdict_keys = {f.name for f in dc_fields(EvidenceVerdict)}
    assert set(REQUIRED_FIELDS) == verdict_keys


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
