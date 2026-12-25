"""住院诊疗过程段落检索：关键词 + BM25 加权，命中带出处索引。

检索结果必须保留 record_id / para_no / start_index / char_len，
否则结论点了也点不回原文。三条纪律：

1. **同义归并**：主诊断的常见同义写法（「心肌梗死」与「急性心肌梗死」「心梗」）
   经最小同义词表展开后能被同一查询召回；词表是数据不是代码分支，
   后续可由字典模块（T52–T55）外置扩充。
2. **无命中显式返回**：命中为空时返回带查询词与候选段落数的空结果对象
   （`SearchOutcome.empty_reason`），不抛裸异常、不返回任意段落。
3. **边界形态不抛裸异常**：超长段 / 纯数字段 / 乱码 / 单字符 / 重复段 /
   顺序颠倒都走同一评分路径，显式给结果。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

_ASCII_PATTERN = re.compile(r"[A-Za-z0-9]+")
_CJK_PATTERN = re.compile(r"[一-鿿]+")

_K1 = 1.5
_B = 0.75

# 最小同义词组（数据而非分支）：查询命中组内任一词，整组并入查询词。
# 依据：结算清单/病案首页主诊断的常见同义写法（gold 语义层样例与 case_001 文书）。
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("心肌梗死", "急性心肌梗死", "心梗"),
    ("ST段抬高型心肌梗死", "STEMI", "急性ST段抬高型心肌梗死"),
    ("糖尿病", "2型糖尿病", "II型糖尿病"),
    ("冠状动脉造影", "冠脉造影"),
    ("经皮冠状动脉介入治疗", "PCI", "经皮冠状动脉腔内血管成形术"),
    ("高血压", "高血压病"),
    ("慢性阻塞性肺疾病", "慢阻肺", "COPD"),
)


def tokenize(text: str) -> list[str]:
    """中文按字 + 相邻二字切词，英文数字按词切分。"""
    tokens: list[str] = []
    for match in _ASCII_PATTERN.finditer(text):
        tokens.append(match.group().lower())
    for match in _CJK_PATTERN.finditer(text):
        run = match.group()
        tokens.extend(list(run))
        tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def expand_query(terms: list[str]) -> list[str]:
    """同义归并：查询词命中同义组任一词 → 整组并入（去重保序）。"""
    expanded: list[str] = []
    seen: set[str] = set()
    for term in terms:
        if term in seen:
            continue
        seen.add(term)
        expanded.append(term)
    for group in SYNONYM_GROUPS:
        if any(term in member or member in term for term in terms for member in group):
            for member in group:
                if member not in seen:
                    seen.add(member)
                    expanded.append(member)
    return expanded


def _term_frequencies(tokens: list[str]) -> dict[str, int]:
    freq: dict[str, int] = {}
    for token in tokens:
        freq[token] = freq.get(token, 0) + 1
    return freq


@dataclass(frozen=True)
class SearchOutcome:
    """一次检索的显式结果：命中列表 + 查询词 + 候选段落数 + 无命中原因。"""

    query_terms: tuple[str, ...]
    candidate_count: int
    hits: tuple[dict[str, Any], ...] = ()
    empty_reason: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.hits


def search_records(
    records: list[dict[str, Any]],
    query_terms: list[str],
    top_k: int = 3,
) -> SearchOutcome:
    """按查询词检索段落，返回带出处索引的命中结果对象。

    命中为空时返回 `is_empty=True` 的显式结果（带查询词与候选段落数），
    不抛裸异常、不返回任意段落。
    """
    cleaned = [term.strip() for term in query_terms if term and term.strip()]
    if not records:
        return SearchOutcome(
            query_terms=tuple(cleaned),
            candidate_count=0,
            empty_reason="候选段落为空（本例无住院诊疗过程段落）",
        )
    if not cleaned:
        return SearchOutcome(
            query_terms=(),
            candidate_count=len(records),
            empty_reason="查询词为空",
        )

    expanded = expand_query(cleaned)
    docs = [tokenize(str(record.get("text") or "")) for record in records]
    doc_freq: dict[str, int] = {}
    for doc in docs:
        for token in set(doc):
            doc_freq[token] = doc_freq.get(token, 0) + 1

    total_docs = len(docs)
    avg_len = sum(len(doc) for doc in docs) / total_docs if total_docs else 0.0
    query_tokens = tokenize(" ".join(expanded))

    scored: list[dict[str, Any]] = []
    for record, doc in zip(records, docs):
        freq = _term_frequencies(doc)
        length = len(doc) or 1
        score = 0.0
        for token in query_tokens:
            tf = freq.get(token, 0)
            if not tf:
                continue
            idf = math.log(1 + (total_docs - doc_freq.get(token, 0) + 0.5) / (doc_freq.get(token, 0) + 0.5))
            score += idf * (tf * (_K1 + 1)) / (tf + _K1 * (1 - _B + _B * length / (avg_len or 1)))
        if score <= 0:
            continue
        hit = dict(record)
        hit["score"] = round(score, 4)
        hit["matched_terms"] = sorted(
            {token for token in query_tokens if token in freq}
        )
        scored.append(hit)

    if not scored:
        return SearchOutcome(
            query_terms=tuple(cleaned),
            candidate_count=len(records),
            empty_reason=f"检索无命中（候选 {len(records)} 段，查询词 {cleaned}）",
        )

    scored.sort(key=lambda item: (-item["score"], item["start_index"]))
    return SearchOutcome(
        query_terms=tuple(cleaned),
        candidate_count=len(records),
        hits=tuple(scored[:top_k]),
    )


__all__ = [
    "SYNONYM_GROUPS",
    "SearchOutcome",
    "expand_query",
    "search_records",
    "tokenize",
]
