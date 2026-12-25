"""确定性规则 R11–R12 回归（T29）。

R11 费用日期落在住院期间（边界含入院当日/出院当日，越界一天即差异）；
R12 诊断与性别/年龄章节级匹配（逐条疾病细化标经验推断进待确认 P3）。
"""

from __future__ import annotations

from engine_support import charge_row, make_bundle
from settle_evidence.core.engine import (
    VERDICT_FAIL,
    VERDICT_PASS,
    VERDICT_UNKNOWN,
    evaluate_rule,
)
from settle_evidence.core.rules import get_rule


# ---------------------------------------------------------------- R11


def test_r11_positive_dates_within_stay():
    bundle = make_bundle(charges=[
        charge_row(date="2026-05-01"),  # 入院当日
        charge_row(date="2026-05-10"),  # 出院当日
        charge_row(date="2026-05-05"),
    ])
    outcome = evaluate_rule(bundle, "R11")
    assert outcome.verdict == VERDICT_PASS
    rule = get_rule("R11")
    assert "第 6 条" in rule.basis_doc_no or "住院期间" in rule.basis_clause


def test_r11_boundary_admission_and_discharge_day_inclusive():
    """边界：入院当日与出院当日都在区间内（含端点）。"""
    bundle = make_bundle(charges=[
        charge_row(date="2026-05-01"),
        charge_row(date="2026-05-10"),
    ])
    assert evaluate_rule(bundle, "R11").verdict == VERDICT_PASS


def test_r11_negative_one_day_out():
    """gold-det-hw-006 形态：床位费发生日期越界一天 → 差异。"""
    bundle = make_bundle(charges=[charge_row(date="2026-05-11")])
    outcome = evaluate_rule(bundle, "R11")
    assert outcome.verdict == VERDICT_FAIL
    assert "越出住院区间" in outcome.detail
    assert outcome.extras["越界行数"] == 1


def test_r11_boundary_unparseable_charge_date_reported():
    """边界：非法日期（2026-02-30）显式报告、不参与判定，不拖垮整条规则。"""
    bundle = make_bundle(charges=[
        charge_row(date="2026-05-03"),
        charge_row(name="心电监护", date="2026-02-30"),
    ])
    outcome = evaluate_rule(bundle, "R11")
    assert outcome.verdict == VERDICT_PASS
    assert outcome.extras["无法归一行数"] == 1
    assert outcome.extras["无法归明细目"]


def test_r11_missing_stay_dates_is_undecidable():
    bundle = make_bundle(settlement={"入院日期": "", "出院日期": ""}, charges=[charge_row()])
    outcome = evaluate_rule(bundle, "R11")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert set(outcome.missing_fields) == {"入院日期", "出院日期"}


# ---------------------------------------------------------------- R12


def test_r12_positive_chapter_compatible():
    bundle = make_bundle()  # 男 + I21000/E11900（无性别限定章节）
    outcome = evaluate_rule(bundle, "R12")
    assert outcome.verdict == VERDICT_PASS
    rule = get_rule("R12")
    assert "第三层" in rule.basis_doc_no
    assert rule.experience_inferred is True  # 章节级词表属经验推断，细化进 P3


def test_r12_negative_male_with_female_chapter():
    """gold-det-imp-007 / hw-007 形态：男性 + 子宫肌瘤（N92 女性章节）→ 差异。"""
    bundle = make_bundle(
        settlement={
            "出院诊断条目": [
                {"诊断类别": "出院诊断", "名称": "急性阑尾炎", "代码": "K35000", "是否主诊断": "是"},
                {"诊断类别": "其他诊断", "名称": "子宫肌瘤", "代码": "N92000", "是否主诊断": "否"},
            ],
            "主诊断条目": [
                {"诊断类别": "出院诊断", "名称": "急性阑尾炎", "代码": "K35000", "是否主诊断": "是"},
            ],
        },
        homepage={"性别": "男"},
    )
    outcome = evaluate_rule(bundle, "R12")
    assert outcome.verdict == VERDICT_FAIL
    assert "女性限定章节" in outcome.detail


def test_r12_negative_female_with_male_chapter():
    bundle = make_bundle(
        settlement={
            "出院诊断条目": [
                {"诊断类别": "出院诊断", "名称": "前列腺增生", "代码": "N40100", "是否主诊断": "是"},
            ],
            "主诊断条目": [],
        },
        homepage={"性别": "女"},
    )
    outcome = evaluate_rule(bundle, "R12")
    assert outcome.verdict == VERDICT_FAIL
    assert "男性限定章节" in outcome.detail


def test_r12_negative_age_limited_chapter():
    """年龄限定：P 章（围生期）出现在 45 岁患者 → 差异（章节级）。"""
    bundle = make_bundle(
        settlement={
            "出院诊断条目": [
                {"诊断类别": "出院诊断", "名称": "新生儿窒息", "代码": "P29000", "是否主诊断": "是"},
            ],
            "主诊断条目": [],
        },
        homepage={"年龄": 45},
    )
    outcome = evaluate_rule(bundle, "R12")
    assert outcome.verdict == VERDICT_FAIL
    assert "围生期" in outcome.detail


def test_r12_boundary_missing_gender_degrades_explicitly():
    """边界：性别缺失 → 性别部分显式降级（警告），年龄部分仍判。"""
    bundle = make_bundle(
        homepage={"性别": "", "年龄": 45},
        settlement={
            "出院诊断条目": [
                {"诊断类别": "出院诊断", "名称": "某病", "代码": "N92000", "是否主诊断": "是"},
            ],
            "主诊断条目": [],
        },
    )
    outcome = evaluate_rule(bundle, "R12")
    assert outcome.verdict == VERDICT_PASS  # 性别不可判 → 不报性别违规；P 章年龄检查不适用
    assert any("性别" in warning for warning in outcome.extras.get("警告", []))


def test_r12_boundary_both_missing_is_undecidable():
    bundle = make_bundle(homepage={"性别": "", "年龄": None})
    outcome = evaluate_rule(bundle, "R12")
    assert outcome.verdict == VERDICT_UNKNOWN
    assert "首页性别" in outcome.missing_fields
