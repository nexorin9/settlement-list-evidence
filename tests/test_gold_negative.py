"""负样本专集回归（T19）。

三条终量断言：

1. 负样本占比 ≥50%（协议 §6.1 终量口径）；
2. 七类失败形态（应判不出/应拒答/应判错/字段缺失/口径冲突/字典缺码/
   编码位错）每类至少 2 例——单例不成类，负样本专集要的是可复现的
   失败形态覆盖；
3. 最高危一组（「结论声称有出处但已检索段落并不支持该说法」）被单独
   标记：high_risk_fabricated_basis=true 的样例存在且 ≥2，且每条都是
   应拒答 + 无法判定 + is_negative=true，note 写明出处强校验
   （T33 basis_guard）作废该条、不计入判定、不进提交集。

最高危组的编码落地（夹具枚举限制下的可辩护约定）：样例的 basis_refs
在机械校验层合法（偏移与引文逐字相符），但引用段落并不支撑 expected_basis
所声称的原则——若引擎照单全收就会编造出处。机械校验查不了语义支撑，
故用自定义标记字段把这一组单列出来，供 T33 basis_guard 作废。
"""

from __future__ import annotations

from tools.gold_fixture import GoldCase

# 七类失败形态（docs/gold-annotation.md §3；「易误报」不计入七类硬指标）。
SEVEN_FAILURE_KINDS = (
    "应判不出",
    "应拒答",
    "应判错",
    "字段缺失",
    "口径冲突",
    "字典缺码",
    "编码位错",
)


def test_negative_ratio_meets_threshold(gold_report):
    """断言一：负样本占比 ≥50%。"""
    assert gold_report.negative_ratio >= 0.5, (
        f"负样本占比只有 {gold_report.negative_ratio:.0%}，低于 50% 门槛"
    )
    assert len(gold_report.negative_cases) >= 25, (
        f"负样本只有 {len(gold_report.negative_cases)} 例，低于协议 §6.1 的 25 例"
    )


def test_seven_failure_kinds_each_have_at_least_two(gold_report):
    """断言二：七类负样本每类至少 2 例。"""
    counts = gold_report.kind_counts()
    for kind in SEVEN_FAILURE_KINDS:
        assert counts.get(kind, 0) >= 2, (
            f"负样本类别「{kind}」只有 {counts.get(kind, 0)} 例，七类专集要求每类 ≥2"
        )


def test_high_risk_fabricated_basis_group_is_singly_marked(gold_cases):
    """断言三：最高危编造出处组被单独标记且口径一致。"""
    fabricated = [
        case for case in gold_cases
        if case.expected_basis.get("high_risk_fabricated_basis") is True
    ]
    assert len(fabricated) >= 2, (
        f"最高危编造出处组只有 {len(fabricated)} 例，要求 2–4 例单独标记"
    )
    assert len(fabricated) <= 4, (
        f"最高危编造出处组有 {len(fabricated)} 例，超出 2–4 例约定"
    )
    for case in fabricated:
        # 形态约定：应拒答 + 无法判定 + 负样本 + note 写明作废口径。
        assert case.layer == "语义层", (
            f"{case.case_id} 最高危组按约定落在语义层"
        )
        assert case.negative_kind == "应拒答", (
            f"{case.case_id} 最高危组必须标 negative_kind=应拒答"
        )
        assert case.expected_verdict == "无法判定", (
            f"{case.case_id} 最高危组期望结论必须是「无法判定」（出处作废后无依据）"
        )
        assert case.is_negative, f"{case.case_id} 最高危组必须是负样本"
        note = case.expected_basis["note"]
        assert "basis_guard" in note and "出处强校验" in note, (
            f"{case.case_id} note 必须写明「出处强校验（T33 basis_guard）须作废该条」"
        )
        assert "不计入判定" in note and "不进提交集" in note, (
            f"{case.case_id} note 必须写明「不计入判定、不进提交集」"
        )
        # 机械校验层仍须合格：出处偏移/引文逐字相符（gold_fixture 已验），
        # 这里再确认确实带了 basis_refs——「编造」发生在语义支撑层，不是缺出处。
        assert case.basis_refs, (
            f"{case.case_id} 最高危组必须带 basis_refs（声称有出处才谈得上编造）"
        )
