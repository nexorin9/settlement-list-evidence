"""生成四路一致性比对快照（T5/T20 产出 → T23 消费）。

同一份真实形态样例 tests/samples/case_001 走 file_drop 首页路径，
把 CaseBundle 的结构落成 JSON 快照：

- encounter_no / settlement / homepage：逐字段全量；
- charges / records：只存摘要（行数 + 首行/首段要点），避免快照
  被 600 字超长字段撑爆，也避免与金标准明细重复；
- warnings：告警是契约的一部分（缺列、错位、脏行都显式暴露），
  四路比对时 warnings 也应一致或各有解释。

快照必须可由脚本重跑再生成，且重跑结果逐字节稳定：

    python tests/conformance/make_snapshots.py
"""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from settle_evidence.adapters.file_drop import load_case_bundle  # noqa: E402

CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
OUT_PATH = os.path.join(HERE, "snapshots", "file_drop_homepage.json")

# records 摘要里每段文本只留头部若干字，完整文本以原文为准（可点回）。
TEXT_HEAD_LEN = 40


def _jsonable(value: Any) -> Any:
    """Decimal/date 等契约内类型转成 JSON 可写的稳定形态。"""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _charges_summary(charges: list[dict[str, Any]]) -> dict[str, Any]:
    first = _jsonable(charges[0]) if charges else None
    return {
        "row_count": len(charges),
        "first_row": first,
        # 生僻字与超长字段是这份样例的两个特征，摘要里点名留证。
        "has_rare_names": any(
            name in {"麝香注射液", "蟾酥注射液", "蕲蛇注射液"}
            for name in (str(row.get("名称", "")) for row in charges)
        ),
        "longest_name_len": max(
            (len(str(row.get("名称", ""))) for row in charges), default=0
        ),
    }


def _records_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "para_count": len(records),
        "doc_types": [str(record.get("doc_type", "")) for record in records],
        "first_record": (
            {
                "record_id": records[0].get("record_id"),
                "doc_type": records[0].get("doc_type"),
                "para_no": records[0].get("para_no"),
                "start_index": records[0].get("start_index"),
                "char_len": records[0].get("char_len"),
                "text_head": str(records[0].get("text", ""))[:TEXT_HEAD_LEN],
            }
            if records
            else None
        ),
    }


def build_snapshot() -> dict[str, Any]:
    """走一遍 file_drop 首页路径，产出可重跑复现的结构快照。"""
    bundle, warnings = load_case_bundle(CASE_DIR)
    return {
        "snapshot_version": 1,
        "adapter": "file_drop",
        "source_case": "tests/samples/case_001",
        "generated_by": "tests/conformance/make_snapshots.py",
        "encounter_no": bundle.encounter_no,
        "dict_version": bundle.dict_version,
        "settlement": _jsonable(bundle.settlement),
        "homepage": _jsonable(bundle.homepage),
        "charges_summary": _charges_summary(bundle.charges),
        "records_summary": _records_summary(bundle.records),
        "warnings": list(warnings),
    }


def main() -> None:
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    snapshot = build_snapshot()
    with open(OUT_PATH, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(snapshot, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"快照已生成：{OUT_PATH}")
    print(
        f"  encounter_no={snapshot['encounter_no']}，"
        f"charges {snapshot['charges_summary']['row_count']} 行，"
        f"records {snapshot['records_summary']['para_count']} 段，"
        f"warnings {len(snapshot['warnings'])} 条"
    )


if __name__ == "__main__":
    main()