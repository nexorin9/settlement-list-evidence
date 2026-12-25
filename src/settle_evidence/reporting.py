"""结论落盘：字段级差异导出为可核对的 CSV。"""

from __future__ import annotations

import csv
import json
import os
from typing import Any, Iterable

from .core.models import EvidenceVerdict
from .core.rules import RULES

CSV_HEADER = (
    "encounter_no",
    "field",
    "list_value",
    "home_value",
    "verdict",
    "rule_id",
    "rule_basis",
    "dict_version",
    "basis_refs",
)


def _rule_basis(rule_id: str) -> str:
    rule = RULES.get(rule_id)
    return rule.basis if rule else ""


def verdict_row(encounter_no: str, verdict: EvidenceVerdict) -> dict[str, Any]:
    """一条结论 → 一行导出记录。"""
    return {
        "encounter_no": encounter_no,
        "field": verdict.field,
        "list_value": verdict.list_value,
        "home_value": verdict.home_value,
        "verdict": verdict.verdict,
        "rule_id": verdict.rule_id,
        "rule_basis": _rule_basis(verdict.rule_id),
        "dict_version": verdict.dict_version,
        "basis_refs": json.dumps(
            [ref.to_dict() for ref in verdict.basis_refs], ensure_ascii=False
        ),
    }


def write_verdicts_csv(
    out_path: str,
    encounter_no: str,
    verdicts: Iterable[EvidenceVerdict],
) -> str:
    """把结论写成 CSV，返回写出的绝对路径。"""
    parent = os.path.dirname(os.path.abspath(out_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CSV_HEADER))
        writer.writeheader()
        for verdict in verdicts:
            writer.writerow(verdict_row(encounter_no, verdict))
    return os.path.abspath(out_path)
