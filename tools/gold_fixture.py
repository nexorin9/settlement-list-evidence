"""金标准夹具加载与校验。

金标准是「判得对」的唯一证据，因此夹具本身先要被机器验一遍：

- 字段齐全（`case_id / input / expected_verdict / expected_basis / is_negative / source`）；
- `expected_verdict` 落在结论枚举内（`差异 / 一致 / 无法判定`）；
- `expected_basis` 写清依据（文件 + 文号 + 条款），段落型样例还要带可点回的
  `record_id + para_no + start_index`；
- `basis_refs` 的 `start_index` 必须真的落在该段落区间内且引文逐字相符。

**缺字段的样例直接判为夹具错误，不进判定**——夹具坏了要修夹具，不能让引擎
替夹具兜底，更不能把坏样例算成「判错」。

本模块只做夹具的读取与校验，不含任何判定规则：规则在 `settle_evidence.core`，
真相在 `tests/gold/*.json`。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

# 项目根目录（本文件位于 <项目根>/tools/ 下）。
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GOLD_DIR = os.path.join(ROOT, "tests", "gold")

# 夹具文件名 → 层名。金标准按层分文件，便于 T17（确定性层扩写）与
# T18（语义层编写）各自落笔而不互相踩。
GOLD_FILES: dict[str, str] = {
    "deterministic.json": "确定性层",
    "semantic.json": "语义层",
}

REQUIRED_CASE_FIELDS = (
    "case_id",
    "layer",
    "rule_id",
    "case_kind",
    "input",
    "expected_verdict",
    "expected_basis",
    "is_negative",
    "negative_kind",
    "source",
)

REQUIRED_BASIS_FIELDS = (
    "basis_ref_kind",
    "rule_id",
    "basis_file",
    "basis_doc_no",
    "basis_clause",
    "basis_refs",
    "note",
)

REQUIRED_INPUT_FIELDS = (
    "encounter_no",
    "settlement",
    "homepage",
    "charges",
    "records",
    "dict_version",
)

REQUIRED_RECORD_FIELDS = ("record_id", "doc_type", "para_no", "start_index", "char_len", "text")

REQUIRED_REF_FIELDS = ("record_id", "para_no", "start_index", "char_len", "quote")

# 结论枚举：与 `settle_evidence.core.schema.VERDICT_VALUES` 一一对应。
VERDICT_VALUES = ("差异", "一致", "无法判定")

# 负样本类别。七类失败形态 + 「易误报」（期望一致但朴素做法会误报）。
# 空串表示不是负样本。
NEGATIVE_KINDS = (
    "应判不出",
    "应拒答",
    "应判错",
    "字段缺失",
    "口径冲突",
    "字典缺码",
    "编码位错",
    "易误报",
)

# 依据形态：条款型（依据是规则条款）/ 段落型（依据落在病历原文段落）。
BASIS_REF_KINDS = ("条款", "段落")


class FixtureError(Exception):
    """夹具错误：样例本身不合格，不进判定。"""


@dataclass
class GoldCase:
    """一条金标准样例。"""

    case_id: str
    layer: str
    rule_id: str
    case_kind: str
    input: dict[str, Any]
    expected_verdict: str
    expected_basis: dict[str, Any]
    is_negative: bool
    negative_kind: str
    source: str

    @property
    def basis_refs(self) -> list[dict[str, Any]]:
        return list(self.expected_basis.get("basis_refs") or [])

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "layer": self.layer,
            "rule_id": self.rule_id,
            "case_kind": self.case_kind,
            "input": self.input,
            "expected_verdict": self.expected_verdict,
            "expected_basis": self.expected_basis,
            "is_negative": self.is_negative,
            "negative_kind": self.negative_kind,
            "source": self.source,
        }


@dataclass
class FixtureReport:
    """夹具自检结果。"""

    cases: list[GoldCase] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def negative_cases(self) -> list[GoldCase]:
        return [case for case in self.cases if case.is_negative]

    @property
    def negative_ratio(self) -> float:
        if not self.cases:
            return 0.0
        return len(self.negative_cases) / len(self.cases)

    def kind_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for case in self.cases:
            if not case.is_negative:
                continue
            kind = case.negative_kind or "未分类"
            counts[kind] = counts.get(kind, 0) + 1
        return counts


def assemble_text(records: list[dict[str, Any]]) -> str:
    """把段落拼回原文。

    约定：段落之间以一个空行（`\\n\\n`）分隔，与目录投递读到的
    「住院诊疗过程」文书排版一致。`start_index` 就是在这份原文上的偏移。
    """
    return "\n\n".join(str(record.get("text") or "") for record in records)


def validate_case(payload: dict[str, Any]) -> GoldCase:
    """校验单条样例；不合格抛 FixtureError（该样例判为夹具错误）。"""
    if not isinstance(payload, dict):
        raise FixtureError(f"样例必须是对象，收到 {type(payload).__name__}")

    missing = [key for key in REQUIRED_CASE_FIELDS if key not in payload]
    if missing:
        raise FixtureError(f"样例缺字段：{'、'.join(missing)}")

    case_id = str(payload["case_id"]).strip()
    if not case_id:
        raise FixtureError("case_id 为空")

    verdict = payload["expected_verdict"]
    if verdict not in VERDICT_VALUES:
        raise FixtureError(
            f"{case_id}：expected_verdict 取值非法 {verdict!r}，允许 {VERDICT_VALUES}"
        )

    if not isinstance(payload["is_negative"], bool):
        raise FixtureError(f"{case_id}：is_negative 必须是布尔值")

    negative_kind = str(payload["negative_kind"] or "")
    if negative_kind and negative_kind not in NEGATIVE_KINDS:
        raise FixtureError(
            f"{case_id}：negative_kind 取值非法 {negative_kind!r}，允许 {NEGATIVE_KINDS}"
        )
    if payload["is_negative"] and not negative_kind:
        raise FixtureError(f"{case_id}：负样本必须写明 negative_kind")
    if not payload["is_negative"] and negative_kind:
        raise FixtureError(f"{case_id}：非负样本不得写 negative_kind")

    basis = payload["expected_basis"]
    if not isinstance(basis, dict):
        raise FixtureError(f"{case_id}：expected_basis 必须是对象")
    basis_missing = [key for key in REQUIRED_BASIS_FIELDS if key not in basis]
    if basis_missing:
        raise FixtureError(f"{case_id}：expected_basis 缺字段：{'、'.join(basis_missing)}")
    if basis["basis_ref_kind"] not in BASIS_REF_KINDS:
        raise FixtureError(
            f"{case_id}：basis_ref_kind 取值非法 {basis['basis_ref_kind']!r}"
        )
    if not str(basis["basis_file"]).strip() or not str(basis["basis_doc_no"]).strip():
        raise FixtureError(f"{case_id}：依据必须写清文件与文号")
    if not str(basis["basis_clause"]).strip():
        raise FixtureError(f"{case_id}：依据必须写清条款")
    if not str(basis["rule_id"]).strip():
        raise FixtureError(f"{case_id}：依据必须挂到具体规则")

    payload_input = payload["input"]
    if not isinstance(payload_input, dict):
        raise FixtureError(f"{case_id}：input 必须是对象")
    input_missing = [key for key in REQUIRED_INPUT_FIELDS if key not in payload_input]
    if input_missing:
        raise FixtureError(f"{case_id}：input 缺字段：{'、'.join(input_missing)}")
    if not str(payload_input["encounter_no"]).strip():
        raise FixtureError(f"{case_id}：encounter_no 为空，权威键不可为空")

    records = payload_input["records"]
    if not isinstance(records, list):
        raise FixtureError(f"{case_id}：input.records 必须是数组")
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise FixtureError(f"{case_id}：records[{index}] 必须是对象")
        record_missing = [key for key in REQUIRED_RECORD_FIELDS if key not in record]
        if record_missing:
            raise FixtureError(
                f"{case_id}：records[{index}] 缺字段：{'、'.join(record_missing)}"
            )

    refs = basis["basis_refs"]
    if not isinstance(refs, list):
        raise FixtureError(f"{case_id}：basis_refs 必须是数组")
    for index, ref in enumerate(refs):
        if not isinstance(ref, dict):
            raise FixtureError(f"{case_id}：basis_refs[{index}] 必须是对象")
        ref_missing = [key for key in REQUIRED_REF_FIELDS if key not in ref]
        if ref_missing:
            raise FixtureError(
                f"{case_id}：basis_refs[{index}] 缺字段：{'、'.join(ref_missing)}"
            )
    if basis["basis_ref_kind"] == "段落" and not refs:
        raise FixtureError(f"{case_id}：段落型样例必须带 basis_refs")

    case = GoldCase(
        case_id=case_id,
        layer=str(payload["layer"]),
        rule_id=str(payload["rule_id"]),
        case_kind=str(payload["case_kind"]),
        input=payload_input,
        expected_verdict=str(verdict),
        expected_basis=basis,
        is_negative=bool(payload["is_negative"]),
        negative_kind=negative_kind,
        source=str(payload["source"]),
    )
    check_basis_offsets(case)
    return case


def check_basis_offsets(case: GoldCase) -> None:
    """校验出处的偏移真的落在那一段里，且引文逐字相符。

    出处是本产品存在的理由：编码员要点结论跳回原文。偏移对不上，
    说明样例本身写错了，不是引擎的问题。
    """
    records = {int(record["para_no"]): record for record in case.input["records"]}
    if not records:
        if case.basis_refs:
            raise FixtureError(f"{case.case_id}：没有段落却有 basis_refs")
        return

    text = assemble_text(case.input["records"])
    for index, ref in enumerate(case.basis_refs):
        para_no = int(ref["para_no"])
        record = records.get(para_no)
        if record is None:
            raise FixtureError(f"{case.case_id}：basis_refs[{index}] 指向不存在的段落 {para_no}")
        if ref["record_id"] != record["record_id"]:
            raise FixtureError(
                f"{case.case_id}：basis_refs[{index}] 的 record_id 与段落不一致"
            )
        start = int(ref["start_index"])
        length = int(ref["char_len"])
        quoted = text[start : start + length]
        if quoted != str(ref["quote"]):
            raise FixtureError(
                f"{case.case_id}：basis_refs[{index}] 的 start_index 指向的文本与引文不符"
            )
        para_start = int(record["start_index"])
        para_end = para_start + int(record["char_len"])
        if not (para_start <= start and start + length <= para_end):
            raise FixtureError(
                f"{case.case_id}：basis_refs[{index}] 的 start_index 落在段落区间之外"
            )


def check_record_offsets(case: GoldCase) -> None:
    """校验每段自身的 start_index / char_len 与原文切片一致。"""
    text = assemble_text(case.input["records"])
    for record in case.input["records"]:
        start = int(record["start_index"])
        length = int(record["char_len"])
        if text[start : start + length] != str(record["text"]):
            raise FixtureError(
                f"{case.case_id}：段落 {record['para_no']} 的 start_index/char_len 与原文不符"
            )


def load_gold_report(gold_dir: str = GOLD_DIR) -> FixtureReport:
    """加载全部金标准样例并做自检。

    缺字段的样例记进 `errors`（夹具错误），**不进** `cases`（不进判定）。
    """
    report = FixtureReport()
    if not os.path.isdir(gold_dir):
        report.errors.append(f"金标准目录不存在：{gold_dir}")
        return report

    seen: set[str] = set()
    for filename, layer in GOLD_FILES.items():
        path = os.path.join(gold_dir, filename)
        if not os.path.isfile(path):
            report.errors.append(f"金标准文件缺失：{filename}")
            continue
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        for raw in payload.get("cases", []):
            try:
                case = validate_case(raw)
            except FixtureError as exc:
                case_id = raw.get("case_id", "<无 case_id>") if isinstance(raw, dict) else "<非法>"
                report.errors.append(f"{filename}#{case_id}：{exc}")
                continue
            if case.case_id in seen:
                report.errors.append(f"case_id 重复：{case.case_id}")
                continue
            seen.add(case.case_id)
            if case.layer != layer:
                report.errors.append(
                    f"{case.case_id}：layer 标注 {case.layer!r} 与所在文件层 {layer!r} 不一致"
                )
            try:
                check_record_offsets(case)
            except FixtureError as exc:
                report.errors.append(str(exc))
                continue
            report.cases.append(case)
    return report


def load_gold_cases(gold_dir: str = GOLD_DIR) -> list[GoldCase]:
    """只取合格样例（夹具错误已被剔除）。"""
    return load_gold_report(gold_dir).cases


def split_by_implemented(
    cases: list[GoldCase], implemented: frozenset[str]
) -> tuple[list[GoldCase], list[GoldCase]]:
    """按「规则算子是否已实现」分组。

    规则算子还没写出来的样例**不删**（它们是金标准的一部分），
    只是暂时不参与计分——否则会误伤成「引擎判错」。
    """
    scorable = [case for case in cases if case.rule_id in implemented]
    pending = [case for case in cases if case.rule_id not in implemented]
    return scorable, pending


def to_case_bundle(case: GoldCase):
    """把样例的 input 转成 `CaseBundle`（供判定内核直接吃）。"""
    from settle_evidence.core.models import CaseBundle

    payload = case.input
    return CaseBundle(
        encounter_no=str(payload["encounter_no"]),
        settlement=dict(payload["settlement"]),
        homepage=dict(payload["homepage"]),
        charges=[dict(row) for row in payload["charges"]],
        records=[dict(record) for record in payload["records"]],
        dict_version=str(payload["dict_version"]),
    )


if __name__ == "__main__":  # 人工核对用：把夹具自检结果打到标准输出
    report = load_gold_report()
    print(f"样例总数：{len(report.cases)}")
    print(f"负样本数：{len(report.negative_cases)}（占比 {report.negative_ratio:.0%}）")
    print("负样本类别：" + "、".join(f"{k}={v}" for k, v in sorted(report.kind_counts().items())))
    if report.errors:
        print(f"夹具错误 {len(report.errors)} 条：")
        for error in report.errors:
            print(f"  - {error}")
        raise SystemExit(1)
    print("夹具自检通过")
