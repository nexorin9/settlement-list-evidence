"""台账回流查询与「同类差异此前被改成什么」历史回填。

submit_case 已把回执号写进 ledger_entries（病例、结论、确认人经 verdicts、
时刻、回执号、字典版本快照）；本模块提供查询侧：

- ledger_for_case：本例的回执台账；
- similar_history：按 rule_id + field + 值型检索既往改法，作参考列；
- dict_version_snapshot：字典版本快照的补记查询（随 verdicts 落库时快照）。

可用性纪律：similar_history 是**纯查询函数**——只作参考显示，
不自动预填结论、不自动勾选；历史为空时显式返回空列表 + 「无既往记录」标记。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .store import CaseStore

NO_HISTORY_NOTE = "无既往记录"


@dataclass(frozen=True)
class HistoryResult:
    """历史回填结果：条目列表 + 显式的「有无既往记录」标记。"""

    entries: list[dict[str, Any]] = field(default_factory=list)
    has_history: bool = False
    note: str = NO_HISTORY_NOTE

    def is_empty(self) -> bool:
        return not self.entries


def ledger_for_case(store: CaseStore, encounter_no: str) -> list[dict[str, Any]]:
    """本例的回执台账：每条「被改成什么 + 回执号 + 字典版本快照 + 时刻」。"""
    return store.list_ledger_entries(encounter_no=encounter_no)


def similar_history(
    store: CaseStore,
    rule_id: str,
    field_name: str,
    value_type: str,
    exclude_encounter: str | None = None,
) -> HistoryResult:
    """按 rule_id + field + 值型检索历史台账，返回既往改法参考列。

    exclude_encounter：排除当前病例（自己改过什么不算「既往参考」）。
    纯查询：不写库、不预填、不勾选。历史为空显式返回空列表 + 标记。
    """
    rows = store.list_ledger_entries(
        rule_id=rule_id, field=field_name, value_type=value_type
    )
    entries = [
        {
            "encounter_no": row["encounter_no"],
            "rule_id": row["rule_id"],
            "field": row["field"],
            "value_type": row["value_type"],
            "suggested_value": row["suggested_value"],
            "receipt_no": row["receipt_no"],
            "dict_version": row["dict_version"],
            "submitted_at": row["submitted_at"],
        }
        for row in rows
        if exclude_encounter is None or row["encounter_no"] != exclude_encounter
    ]
    if not entries:
        return HistoryResult(entries=[], has_history=False, note=NO_HISTORY_NOTE)
    return HistoryResult(entries=entries, has_history=True, note="")


def dict_version_snapshot(store: CaseStore, encounter_no: str) -> str | None:
    """字典版本快照补记查询：取本例结论落库时的 dict_version 快照。

    verdicts 落库时已随条目快照 dict_version；台账条目的 dict_version
    是提交时刻的同一快照。此处以最近一条台账/结论为准回读。
    """
    verdict_rows = store.list_verdicts(encounter_no)
    if verdict_rows:
        return str(verdict_rows[-1]["dict_version"])
    ledger_rows = store.list_ledger_entries(encounter_no=encounter_no)
    if ledger_rows:
        return str(ledger_rows[-1]["dict_version"])
    return None


__all__ = [
    "NO_HISTORY_NOTE",
    "HistoryResult",
    "dict_version_snapshot",
    "ledger_for_case",
    "similar_history",
]
