"""出处强校验：basis_refs 必须命中已检索段落，命中不到即作废。

本产品的可信度全押在这一条：**模型声称有出处、原文却不支持，是最高危的
失败模式**（金标准负样本专集单列此组，见 docs/gold-annotation.md §3 与 T19）。

校验规则（按 record_id + para_no + start_index 三元组）：

1. 命中：basis_ref 的 (record_id, para_no) 必须存在于已检索段落集合，
   且 [start_index, start_index+char_len) 完整落在该段落区间内；
2. 越界：start_index 落在段落区间之外（含落在**另一段落**区间内）= 命中失败；
3. 引文核验：整段引用要求 quote 与段落文本逐字相符（去首尾空白后）；
   段内子区间引用要求 quote 是段落文本的子串——编造的引文两条都过不了；
4. 空出处语义（与 docs/gold-annotation.md §2 两种依据形态对齐）：
   - `requires_source=False`（默认，条款型确定性结论）：basis_refs 为空**有效**，
     其依据是规则表登记的条款（文件+文号+条款），不是原文段落；
   - `requires_source=True`（语义结论 R13/R14）：basis_refs 为空即作废——
     语义判定的依据必须是可点回的原文段落，不得凭印象。

作废语义：命中不到 → 返回 `GuardResult(valid=False)` + 审计留痕
（**已检索段落 id 与模型声称 id 都留**），调用方把该条从提交集剔除并记审计链
（T36 后钩子 / T51 审计链承接）。本模块不抛裸异常、不改写结论内容。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.models import BasisRef, EvidenceVerdict

# 审计回调：(event_type, payload) -> None。由 T36/T51 注入审计链。
AuditSink = Callable[[str, dict[str, Any]], None]


@dataclass
class GuardResult:
    """一条结论的出处强校验结果。"""

    valid: bool
    verdict: EvidenceVerdict | None  # 作废时为 None（不塞半成品）
    reason: str = ""
    checked_refs: int = 0
    audit: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "reason": self.reason,
            "checked_refs": self.checked_refs,
            "audit": self.audit,
        }


def _paragraph_index(searched_records: list[dict[str, Any]]) -> dict[tuple[str, int], dict[str, Any]]:
    """(record_id, para_no) → 段落。重复键以首条为准（出处回指不猜）。"""
    index: dict[tuple[str, int], dict[str, Any]] = {}
    for record in searched_records:
        key = (str(record.get("record_id", "")), int(record.get("para_no", 0)))
        index.setdefault(key, record)
    return index


def guard_verdict(
    verdict: EvidenceVerdict,
    searched_records: list[dict[str, Any]],
    requires_source: bool = False,
    audit_sink: AuditSink | None = None,
) -> GuardResult:
    """校验一条结论的全部出处；任一出处命中不到 → 整条作废。

    参数：

    - ``verdict``：待校验的字段级差异结论；
    - ``searched_records``：本例**已检索**的段落集合（取证链 search_records
      步骤回填的段落，不是全量文书——没检索到的段落不能当出处）；
    - ``requires_source``：语义结论（R13/R14）置 True，空出处即作废；
    - ``audit_sink``：审计回调（作废与命中都留痕，原文 id 与声称 id 都落）。
    """
    refs = list(verdict.basis_refs)

    # 空出处：条款型有效 / 语义型作废。
    if not refs:
        if requires_source:
            audit = {
                "event": "BASIS_GUARD_REJECT",
                "rule_id": verdict.rule_id,
                "field": verdict.field,
                "reason": "语义结论无出处（requires_source=True 且 basis_refs 为空）",
                "searched_paragraph_ids": [
                    (str(r.get("record_id")), int(r.get("para_no"))) for r in searched_records
                ][:20],
            }
            if audit_sink is not None:
                audit_sink("BASIS_GUARD_REJECT", audit)
            return GuardResult(
                valid=False,
                verdict=None,
                reason=audit["reason"],
                checked_refs=0,
                audit=audit,
            )
        return GuardResult(
            valid=True,
            verdict=verdict,
            reason="条款型结论：依据为规则表登记条款，无原文出处要求",
            checked_refs=0,
            audit={"event": "BASIS_GUARD_PASS_CLAUSE_TYPE", "rule_id": verdict.rule_id},
        )

    index = _paragraph_index(searched_records)
    failures: list[str] = []
    matched: list[dict[str, Any]] = []

    for position, ref in enumerate(refs):
        key = (ref.record_id, ref.para_no)
        record = index.get(key)
        entry: dict[str, Any] = {
            "position": position,
            "claimed": ref.to_dict(),
        }
        if record is None:
            # 声称的段落 id 不存在：留痕「已检索段落 id 与模型声称 id」。
            entry["reason"] = f"已检索段落中无 {ref.record_id} 第 {ref.para_no} 段"
            entry["searched_ids"] = [
                (str(r.get("record_id")), int(r.get("para_no"))) for r in searched_records
            ][:20]
            failures.append(entry["reason"])
            matched.append(entry)
            continue

        para_start = int(record["start_index"])
        para_end = para_start + int(record["char_len"])
        ref_start = int(ref.start_index)
        ref_end = ref_start + int(ref.char_len)

        # 越界 / 跨段校验：引用区间必须完整落在声称段落内。
        if ref_start < para_start or ref_end > para_end:
            # start_index 落在另一段落区间内也属命中失败（同一条区间校验覆盖）。
            other = [
                (str(r.get("record_id")), int(r.get("para_no")))
                for r in searched_records
                if int(r["start_index"]) <= ref_start < int(r["start_index"]) + int(r["char_len"])
                and (str(r.get("record_id")), int(r.get("para_no"))) != key
            ]
            entry["reason"] = (
                f"start_index={ref_start} 越出段落 {ref.record_id}#{ref.para_no} 区间 "
                f"[{para_start}, {para_end})"
            )
            if other:
                entry["reason"] += f"；落在另一段落区间 {other[0]}"
                entry["lands_in_other_paragraph"] = list(other)
            failures.append(entry["reason"])
            matched.append(entry)
            continue

        # 引文核验：编造的引文过不了这一关（最高危失败模式）。
        para_text = str(record.get("text") or "")
        quote = str(ref.quote or "")
        if ref_start == para_start and ref.char_len == int(record["char_len"]):
            ok = quote.strip() == para_text.strip()
            entry["quote_check"] = "整段逐字相符" if ok else "整段引文与原文不符"
        else:
            ok = quote in para_text
            entry["quote_check"] = "子串命中" if ok else "段内引文未在该段出现"
        if not ok:
            failures.append(
                f"出处 {ref.record_id}#{ref.para_no} 引文核验失败：{entry['quote_check']}"
            )
            matched.append(entry)
            continue

        matched.append(entry)

    if failures:
        audit = {
            "event": "BASIS_GUARD_REJECT",
            "rule_id": verdict.rule_id,
            "field": verdict.field,
            "reason": "；".join(failures),
            "checks": matched,
        }
        if audit_sink is not None:
            audit_sink("BASIS_GUARD_REJECT", audit)
        return GuardResult(
            valid=False,
            verdict=None,
            reason="出处不成立：" + "；".join(failures),
            checked_refs=len(refs),
            audit=audit,
        )

    audit = {
        "event": "BASIS_GUARD_PASS",
        "rule_id": verdict.rule_id,
        "field": verdict.field,
        "checked_refs": len(refs),
        "checks": matched,
    }
    if audit_sink is not None:
        audit_sink("BASIS_GUARD_PASS", audit)
    return GuardResult(
        valid=True,
        verdict=verdict,
        reason=f"全部 {len(refs)} 处出处命中已检索段落且引文核验通过",
        checked_refs=len(refs),
        audit=audit,
    )


__all__ = ["AuditSink", "GuardResult", "guard_verdict"]
