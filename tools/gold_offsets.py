"""金标准夹具编写辅助：回填段落的 `start_index` / `char_len`。

**这个脚本不产生任何判定结论。** 期望结论、依据条款、负样本类别全部由人
工写定（见 `docs/gold-annotation.md` 的标注协议）；本脚本只做一件机械活：
把「段落文本」与「引文」换算成原文上的字符偏移，让 `basis_refs` 能被
出处强校验命中。

之所以要有这一步：手写偏移必然错，而偏移错了会静默地把「点回原文」变成
「点回别处」。偏移必须由原文算出来，再逐条核对引文确实落在那一段里。

用法：

    python tools/gold_offsets.py            # 回填并写回 tests/gold/*.json
    python tools/gold_offsets.py --check    # 只核对，不写回（CI 用）
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from gold_fixture import GOLD_DIR, GOLD_FILES, assemble_text  # noqa: E402


def _locate(paragraph: str, quote: str, where: str) -> int:
    """在段落里定位引文；出现多次时要求唯一，避免指向含糊。"""
    count = paragraph.count(quote)
    if count == 0:
        raise SystemExit(f"{where}：引文在段落里找不到：{quote!r}")
    if count > 1:
        raise SystemExit(
            f"{where}：引文在段落里出现 {count} 次，指位含糊，请换更长的引文：{quote!r}"
        )
    return paragraph.index(quote)


def fill_file(path: str, write: bool) -> list[str]:
    """回填单个夹具文件的偏移；返回人类可读的改动说明。"""
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)

    changes: list[str] = []
    for case in payload.get("cases", []):
        case_id = case.get("case_id", "<无 case_id>")
        records = case.get("input", {}).get("records", [])
        if not records:
            continue

        offset = 0
        for index, record in enumerate(records):
            text = str(record.get("text") or "")
            if index:
                offset += 2  # 段落之间的一个空行
            old = (record.get("start_index"), record.get("char_len"))
            record["start_index"] = offset
            record["char_len"] = len(text)
            if old != (offset, len(text)):
                changes.append(f"{case_id} 段落 {record.get('para_no')}：{old} → {(offset, len(text))}")
            offset += len(text)

        assembled = assemble_text(records)
        for index, ref in enumerate(case.get("expected_basis", {}).get("basis_refs", [])):
            para_no = int(ref["para_no"])
            record = next((r for r in records if int(r["para_no"]) == para_no), None)
            if record is None:
                raise SystemExit(f"{case_id}：basis_refs[{index}] 指向不存在的段落 {para_no}")
            within = _locate(
                str(record["text"]), str(ref["quote"]), f"{case_id} basis_refs[{index}]"
            )
            absolute = int(record["start_index"]) + within
            old = (ref.get("start_index"), ref.get("char_len"))
            ref["start_index"] = absolute
            ref["char_len"] = len(str(ref["quote"]))
            if old != (absolute, ref["char_len"]):
                changes.append(f"{case_id} 出处[{index}]：{old} → {(absolute, ref['char_len'])}")

        if assembled and not assembled.strip():
            raise SystemExit(f"{case_id}：拼回原文为空")

    if write:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回填金标准夹具的段落偏移")
    parser.add_argument("--gold-dir", default=GOLD_DIR, help="金标准目录")
    parser.add_argument("--check", action="store_true", help="只核对不写回")
    args = parser.parse_args(argv)

    all_changes: list[str] = []
    for filename in GOLD_FILES:
        path = os.path.join(args.gold_dir, filename)
        if not os.path.isfile(path):
            print(f"跳过（文件不存在）：{filename}")
            continue
        changes = fill_file(path, write=not args.check)
        all_changes.extend(changes)
        print(f"{filename}：{'核对' if args.check else '回填'}完成，{len(changes)} 处偏移")

    for change in all_changes:
        print(f"  - {change}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
