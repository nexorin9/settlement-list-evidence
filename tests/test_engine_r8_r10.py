"""确定性规则 R8–R10 回归（T28）。

R8 值域白名单 / R9 ICD-10 医保版 6 位结构 / R10 ICD-9-CM-3 6 位全数字。
编码位结构写错是最常见的填报错，也是负样本专集的高频项：五类错位
（小写 / 少位 / 多位 / 含字母 / 含连字符）逐一断言。
判定次序：字典版本可用性先于位结构判定（gold-det-hw-008 形态）。
"""

from __future__ import annotations

from engine_support import make_bundle, surgery_entry
from settle_evidence.core.engine import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
    evaluate_rule,
)
from settle_evidence.core.rules import get_rule

# 字典会员替身：只认这批码（测试数据层，不进产品默认路径）。
KNOWN_CODES = {"I21000", "E11900", "I50900", "360701", "470100"}


def dict_lookup_known(code: str, domain: str):
    if domain == "icd10":
        return code in {"I21000", "E11900", "I50900"}
    return code in {"360701", "470100"}


# ---------------------------------------------------------------- R8


def test_r8_positive_whitelist_members():
    for code, expected_name in (("1", "CCU"), ("7", "ICU 综合"), ("9", "其他")):
        bundle = make_bundle(settlement={"重症监护病房类型": code})
        outcome = evaluate_rule(bundle, "R8")
        assert outcome.verdict == VERDICT_PASS, code
        assert expected_name in outcome.detail


def test_r8_negative_outside_whitelist():
    bundle = make_bundle(settlement={"重症监护病房类型": "8"})
    outcome = evaluate_rule(bundle, "R8")
    assert outcome.verdict == VERDICT_FAIL
    assert "值域白名单" in outcome.detail
    rule = get_rule("R8")
    assert "25" in rule.basis_doc_no


def test_r8_boundary_empty_field_is_undecidable():
    """边界：字段本例为空 → 无法判定（空值域），不判失败。"""
    bundle = make_bundle(settlement={"重症监护病房类型": ""})
    outcome = evaluate_rule(bundle, "R8")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert "为空" in outcome.detail


# ---------------------------------------------------------------- R9


def test_r9_positive_six_digit_structure():
    bundle = make_bundle()
    outcome = evaluate_rule(bundle, "R9", dict_lookup=dict_lookup_known)
    assert outcome.verdict == VERDICT_PASS
    rule = get_rule("R9")
    assert "55 号" in rule.basis_doc_no


def test_r9_negative_dot_style_is_structure_error():
    """gold A-2 仲裁口径：WHO 临床版带点写法「A09.9」不符合医保版 6 位结构。"""
    bundle = make_bundle(settlement={
        "出院诊断条目": [
            {"诊断类别": "出院诊断", "名称": "传染性腹泻", "代码": "A09.9", "是否主诊断": "是"},
        ],
        "主诊断条目": [
            {"诊断类别": "出院诊断", "名称": "传染性腹泻", "代码": "A09.9", "是否主诊断": "是"},
        ],
    })
    outcome = evaluate_rule(bundle, "R9", dict_lookup=lambda code, domain: True)
    assert outcome.verdict == VERDICT_FAIL
    assert "位结构不合" in outcome.detail


def test_r9_five_misstructure_kinds():
    """五类错位：小写 / 少位 / 多位 / 含字母 / 含连字符。"""
    bad_codes = {
        "小写": "i21000",
        "少位": "I2100",
        "多位": "I210000",
        "含字母": "I21A00",
        "含连字符": "I2-100",
    }
    for kind, code in bad_codes.items():
        bundle = make_bundle(settlement={
            "出院诊断条目": [
                {"诊断类别": "出院诊断", "名称": "某诊断", "代码": code, "是否主诊断": "是"},
            ],
            "主诊断条目": [],
        })
        outcome = evaluate_rule(bundle, "R9", dict_lookup=lambda c, d: True)
        assert outcome.verdict == VERDICT_FAIL, f"{kind} 应判差异"


def test_r9_dict_missing_code_is_undecidable_not_violation():
    """gold-det-hw-008 形态：位结构合法但字典版本内无此码 → 无法判定，不判违规。"""
    bundle = make_bundle(settlement={
        "出院诊断条目": [
            {"诊断类别": "出院诊断", "名称": "扩张型心肌病", "代码": "I51300", "是否主诊断": "是"},
            {"诊断类别": "其他诊断", "名称": "心力衰竭", "代码": "I50900", "是否主诊断": "否"},
        ],
        "主诊断条目": [
            {"诊断类别": "出院诊断", "名称": "扩张型心肌病", "代码": "I51300", "是否主诊断": "是"},
        ],
    })
    outcome = evaluate_rule(bundle, "R9", dict_lookup=dict_lookup_known)
    assert outcome.verdict == VERDICT_UNKNOWN
    assert "字典版本" in outcome.detail and "无此码" in outcome.detail


def test_r9_dict_unavailable_falls_back_to_structure_only():
    """字典未刷新（lookup=None）→ 仅位结构判定并显式警告。"""
    bundle = make_bundle(dict_version="未刷新")
    outcome = evaluate_rule(bundle, "R9", dict_lookup=None)
    assert outcome.verdict == VERDICT_PASS
    assert any("未刷新" in warning for warning in outcome.extras.get("警告", []))


# ---------------------------------------------------------------- R10


def test_r10_positive_six_digits():
    bundle = make_bundle(settlement={"手术操作条目": [surgery_entry(code="360701")]})
    outcome = evaluate_rule(bundle, "R10", dict_lookup=dict_lookup_known)
    assert outcome.verdict == VERDICT_PASS
    rule = get_rule("R10")
    assert "55 号" in rule.basis_doc_no


def test_r10_negative_dot_style_surgery_code():
    """gold-det-hw-004 的代码形态：「36.0701」含点，非 6 位全数字。"""
    bundle = make_bundle(settlement={"手术操作条目": [surgery_entry(code="36.0701")]})
    outcome = evaluate_rule(bundle, "R10", dict_lookup=lambda c, d: True)
    assert outcome.verdict == VERDICT_FAIL


def test_r10_boundary_five_and_seven_digits():
    for code in ("36070", "3607010"):
        bundle = make_bundle(settlement={"手术操作条目": [surgery_entry(code=code)]})
        outcome = evaluate_rule(bundle, "R10", dict_lookup=lambda c, d: True)
        assert outcome.verdict == VERDICT_FAIL, code


def test_r10_no_surgery_codes_is_undecidable():
    bundle = make_bundle()  # 基底无手术条目
    outcome = evaluate_rule(bundle, "R10", dict_lookup=None)
    assert outcome.verdict == VERDICT_UNKNOWN
