"""压力集生成器：造脏数据与边界样例，只供鲁棒性与性能验证。

**不产生期望结论。** 生成物里没有 `expected_verdict` / `expected_basis`，
从结构上就杜绝了「拿压力集冒充金标准」。真值只在 `tests/gold/`。

用法：

    python3 tests/stress/gen_stress_cases.py --count 200
    python3 tests/stress/gen_stress_cases.py --count 5 --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "generated")

# 边界形态：每一种都必须让引擎显式处理，不许抛裸异常、不许静默改数据。
SHAPES = (
    "空诊断条目",
    "主诊断缺失",
    "多主诊断",
    "名称有代码无",
    "代码有名称无",
    "超长字段",
    "金额为负",
    "非法日期",
    "日期越界",
    "空收费明细",
    "超长段落",
    "单字符段落",
    "段落顺序颠倒",
    "缺权威键",
    "离院方式联动缺口",
)


def _record(record_id: str, para_no: int, text: str) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "doc_type": "住院诊疗过程",
        "para_no": para_no,
        "text": text,
    }


def make_case(index: int, shape: str) -> dict[str, Any]:
    """造一条压力样例（无期望结论）。"""
    case_no = f"STRESS-CASE-{index:05d}"
    record_id = f"REC-{case_no}"
    records = [
        _record(record_id, 1, "【入院记录】\n患者男，60岁。因“腹痛2天”入院。\n入院诊断：急性阑尾炎")
    ]

    settlement: dict[str, Any] = {
        "病例号": case_no,
        "住院流水号": "01",
        "入院日期": "2026-01-05",
        "出院日期": "2026-01-12",
        "金额合计": "12000.00",
        "离院方式": "1",
        "拟接收机构名称": "",
        "出院诊断条目": [
            {"诊断类别": "出院诊断", "名称": "急性阑尾炎", "代码": "K35000", "是否主诊断": "是"}
        ],
        "主诊断条目": [
            {"诊断类别": "出院诊断", "名称": "急性阑尾炎", "代码": "K35000", "是否主诊断": "是"}
        ],
        "手术操作条目": [],
    }
    charges: list[dict[str, Any]] = [
        {"项目码": "010301", "名称": "床位费", "金额": "600.00", "发生日期": "2026-01-07", "费用类别": "床位费"}
    ]
    encounter_no = f"{case_no}-01"

    if shape == "空诊断条目":
        settlement["出院诊断条目"] = []
        settlement["主诊断条目"] = []
    elif shape == "主诊断缺失":
        settlement["主诊断条目"] = []
    elif shape == "多主诊断":
        settlement["主诊断条目"] = settlement["主诊断条目"] * 3
    elif shape == "名称有代码无":
        settlement["出院诊断条目"][0]["代码"] = ""
        settlement["主诊断条目"][0]["代码"] = ""
    elif shape == "代码有名称无":
        settlement["出院诊断条目"][0]["名称"] = ""
        settlement["主诊断条目"][0]["名称"] = ""
    elif shape == "超长字段":
        charges[0]["名称"] = "一次性医用耗材" * 200
    elif shape == "金额为负":
        charges[0]["金额"] = "-120.50"
    elif shape == "非法日期":
        charges[0]["发生日期"] = "2026-13-45"
    elif shape == "日期越界":
        charges[0]["发生日期"] = "2026-02-30"
    elif shape == "空收费明细":
        charges = []
    elif shape == "超长段落":
        records.append(_record(record_id, 2, "【病程记录·首次】\n" + "患者一般情况可，" * 2000))
    elif shape == "单字符段落":
        records.append(_record(record_id, 2, "【病程记录·首次】\n好"))
    elif shape == "段落顺序颠倒":
        records.append(_record(record_id, 2, "【出院记录】\n出院诊断：1. 急性阑尾炎（主要诊断）"))
        records.reverse()
    elif shape == "缺权威键":
        encounter_no = ""
    elif shape == "离院方式联动缺口":
        settlement["离院方式"] = "2"

    return {
        "case_id": f"stress-{index:05d}",
        "shape": shape,
        "input": {
            "encounter_no": encounter_no,
            "settlement": settlement,
            "homepage": {"主诊断": {"名称": "急性阑尾炎", "代码": "K35000"}, "性别": "男", "年龄": 60},
            "charges": charges,
            "records": records,
            "dict_version": "本院字典-2025Q1",
        },
        "expected_verdict": None,
        "expected_basis": None,
        "note": "压力集：由脚本生成，只供鲁棒性与性能验证，不参与准确率判定",
    }


def build(count: int) -> list[dict[str, Any]]:
    return [make_case(index, SHAPES[index % len(SHAPES)]) for index in range(count)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成压力集（只供鲁棒性与性能验证）")
    parser.add_argument("--count", type=int, default=200, help="生成条数")
    parser.add_argument("--out", default=OUT_DIR, help="输出目录")
    parser.add_argument("--dry-run", action="store_true", help="只打印形态分布，不落盘")
    args = parser.parse_args(argv)

    cases = build(args.count)
    counts: dict[str, int] = {}
    for case in cases:
        counts[case["shape"]] = counts.get(case["shape"], 0) + 1

    print(f"压力集 {len(cases)} 条，形态分布：")
    for shape, number in sorted(counts.items()):
        print(f"  - {shape}：{number}")

    if args.dry_run:
        print("dry-run：未落盘")
        return 0

    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "stress_cases.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(
            {"note": "压力集：由脚本生成，不参与准确率判定", "cases": cases},
            handle,
            ensure_ascii=False,
            indent=2,
        )
        handle.write("\n")
    print(f"已落盘：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
