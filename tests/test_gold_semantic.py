"""语义层金标准回归（T18）。

语义层（R13/R14）的三条终量断言：

1. 例数 ≥20（首批 4 例 + T18 扩写 ≥16 例）；
2. 每例带引用段落 id——records 非空且每段有 record_id；段落型样例的
   basis_refs 必须挂到具体 record_id（出处可点回原文）；
3. 冲突样例标记为「应拒答」——negative_kind=应拒答 的语义样例期望结论
   必须是「无法判定」且 is_negative=true；最高危编造出处组（
   high_risk_fabricated_basis=true）同样必须落在应拒答口径。

语义样例由确定性引擎显式拒绝（SemanticRuleError），不参与计分；
本文件只守夹具侧的形态与口径。
"""

from __future__ import annotations

from tools.gold_fixture import GoldCase

SEMANTIC_RULE_IDS = ("R13", "R14")


def _semantic_cases(gold_cases) -> list[GoldCase]:
    semantic = [case for case in gold_cases if case.layer == "语义层"]
    assert semantic, "语义层一例都没有"
    return semantic


def test_semantic_case_count_meets_target(gold_cases):
    """断言一：语义层例数 ≥20。"""
    semantic = _semantic_cases(gold_cases)
    assert len(semantic) >= 20, (
        f"语义层只有 {len(semantic)} 例，低于 T18 终量 20 例"
    )
    for case in semantic:
        assert case.rule_id in SEMANTIC_RULE_IDS, (
            f"{case.case_id} 语义层样例的 rule_id 必须是 R13/R14"
        )


def test_every_semantic_case_has_pointable_record_ids(gold_cases):
    """断言二：每例带引用段落 id。

    - records 非空（语义样例必须有住院诊疗过程片段）；
    - 每段 record 都有非空 record_id；
    - 段落型样例的 basis_refs 非空，且每条出处挂到真实存在的 record_id。
    """
    for case in _semantic_cases(gold_cases):
        records = case.input["records"]
        assert isinstance(records, list) and records, (
            f"{case.case_id} 语义层样例必须有 records 段落"
        )
        record_ids = set()
        for record in records:
            record_id = str(record.get("record_id", "")).strip()
            assert record_id, f"{case.case_id} 存在缺 record_id 的段落"
            record_ids.add(record_id)

        if case.expected_basis["basis_ref_kind"] == "段落":
            assert case.basis_refs, f"{case.case_id} 是段落型样例却没带出处"
            for ref in case.basis_refs:
                assert str(ref.get("record_id", "")).strip(), (
                    f"{case.case_id} 出处缺 record_id"
                )
                assert ref["record_id"] in record_ids, (
                    f"{case.case_id} 出处 {ref.get('record_id')} 不在本例段落里"
                )


def test_conflict_semantic_cases_marked_refusal(gold_cases):
    """断言三：冲突样例标记为「应拒答」。

    - 语义层应拒答样例 ≥3（依据冲突/编造出处都必须落到应拒答）；
    - 每条应拒答样例期望结论必须是「无法判定」且 is_negative=true；
    - 最高危编造出处组（high_risk_fabricated_basis=true）必须全部是
      应拒答 + 无法判定 + 负样本，且 note 写明出处强校验作废口径。
    """
    semantic = _semantic_cases(gold_cases)
    refusal = [case for case in semantic if case.negative_kind == "应拒答"]
    assert len(refusal) >= 3, (
        f"语义层应拒答样例只有 {len(refusal)} 例，冲突场景覆盖不足"
    )
    for case in refusal:
        assert case.expected_verdict == "无法判定", (
            f"{case.case_id} 属应拒答，期望结论必须是「无法判定」，不许强行二选一"
        )
        assert case.is_negative, f"{case.case_id} 应拒答样例必须标 is_negative=true"

    fabricated = [
        case for case in semantic
        if case.expected_basis.get("high_risk_fabricated_basis") is True
    ]
    assert fabricated, "最高危编造出处组（high_risk_fabricated_basis）一例都没有"
    for case in fabricated:
        assert case.negative_kind == "应拒答", (
            f"{case.case_id} 编造出处样例必须标应拒答"
        )
        assert case.expected_verdict == "无法判定", (
            f"{case.case_id} 编造出处样例期望结论必须是「无法判定」"
        )
        assert case.is_negative, f"{case.case_id} 编造出处样例必须是负样本"
        assert "basis_guard" in case.expected_basis["note"], (
            f"{case.case_id} note 必须写明出处强校验（T33 basis_guard）作废口径"
        )
