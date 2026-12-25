"""字典版本模块 · 版本差分与失效码预筛（T53）。

diff_versions 对比两个版本的物化条目，给出四类确定性差异：新增 / 删除 /
名称变更 / 位结构变化；invalid_codes 与 prefilter_invalid 把本院版本已失效
的编码整理成清单，供取证链预筛——是结论「字典版本 X 无此码」的数据来源之一。
全部由数据算出，无模型参与。

位结构变化的判定口径（确定性、可复算）：两个版本里编码字符串不同、但名称
相同且字符类形态不同（如 5 位 → 6 位：``E1190`` → ``E11900``）的编码对，判为
同一编码的位结构迁移（扩位/缩位/字符集形态变化），不再重复计入新增/删除。
形态 = 编码逐字符的字符类序列：字母→A、数字→9、其他→S。
"""

from __future__ import annotations

from typing import Any, Iterable, Iterator, Mapping

from .summary import normalize_code


def _shape(code: str) -> str:
    """编码的字符类形态：字母→A、数字→9、其他→S（如 ``I2100`` → ``A9999``）。"""
    out: list[str] = []
    for char in code:
        if char.isalpha():
            out.append("A")
        elif char.isdigit():
            out.append("9")
        else:
            out.append("S")
    return "".join(out)


def _index_entries(entries: Iterable[Mapping[str, Any]] | None, label: str) -> dict[str, dict[str, str]]:
    """规范化条目并建 code → 条目索引；重复码 / 空码显式报错，不静默去重。"""
    index: dict[str, dict[str, str]] = {}
    for position, entry in enumerate(entries or []):
        if not isinstance(entry, Mapping):
            raise ValueError(f"{label}条目第 {position} 条不是对象")
        code = normalize_code(entry.get("code"))
        if not code:
            raise ValueError(f"{label}条目第 {position} 条 code 为空")
        if code in index:
            raise ValueError(f"{label}存在重复编码：{code}（字典域内编码必须唯一）")
        index[code] = {
            "code": code,
            "name": str(entry.get("name") or "").strip(),
            "origin": str(entry.get("origin") or ""),
        }
    return index


def diff_versions(
    old_entries: Iterable[Mapping[str, Any]] | None,
    new_entries: Iterable[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """新旧两版字典条目的四类差分。

    返回::

        {
          "added":   [{"code", "name", "origin"}, ...],   # 新版有、旧版无
          "removed": [{"code", "name", "origin"}, ...],   # 旧版有、新版无
          "renamed": [{"code", "old_name", "new_name"}, ...],  # 两版都有、名称不同
          "structure": [{"name", "old_code", "new_code",
                         "old_shape", "new_shape"}, ...], # 名称相同、位结构形态迁移
          "counts": {"added": int, "removed": int, "renamed": int, "structure": int},
        }

    说明：被配成「位结构迁移」的编码对（旧码→新码）不再计入 removed/added——
    四类差异互斥，合计即两版编码集合的全部出入。同版本重复计算结果恒同
    （条目内部按 code 排序后输出，确定性）。
    """
    old = _index_entries(old_entries, "旧版")
    new = _index_entries(new_entries, "新版")

    added_codes = sorted(set(new) - set(old))
    removed_codes = sorted(set(old) - set(new))

    renamed: list[dict[str, str]] = []
    for code in sorted(set(old) & set(new)):
        if old[code]["name"] != new[code]["name"]:
            renamed.append(
                {"code": code, "old_name": old[code]["name"], "new_name": new[code]["name"]}
            )

    # 位结构迁移：在「旧版独有」「新版独有」两个池子里，按名称配对
    # 字符类形态不同的编码对。贪心配对按排序进行，保证确定性。
    old_by_name: dict[str, list[str]] = {}
    for code in removed_codes:
        old_by_name.setdefault(old[code]["name"], []).append(code)
    new_by_name: dict[str, list[str]] = {}
    for code in added_codes:
        new_by_name.setdefault(new[code]["name"], []).append(code)

    structure: list[dict[str, str]] = []
    consumed: set[str] = set()
    for name in sorted(set(old_by_name) & set(new_by_name)):
        if not name:  # 名称为空无法配对，留给 added/removed 显式呈现
            continue
        for new_code in new_by_name[name]:
            match = next(
                (
                    old_code
                    for old_code in old_by_name[name]
                    if old_code not in consumed and _shape(old_code) != _shape(new_code)
                ),
                None,
            )
            if match is None:
                continue
            consumed.add(match)
            consumed.add(new_code)
            structure.append(
                {
                    "name": name,
                    "old_code": match,
                    "new_code": new_code,
                    "old_shape": _shape(match),
                    "new_shape": _shape(new_code),
                }
            )
    structure.sort(key=lambda item: (item["name"], item["new_code"]))

    final_added = [
        {"code": code, "name": new[code]["name"], "origin": new[code]["origin"]}
        for code in added_codes
        if code not in consumed
    ]
    final_removed = [
        {"code": code, "name": old[code]["name"], "origin": old[code]["origin"]}
        for code in removed_codes
        if code not in consumed
    ]
    return {
        "added": final_added,
        "removed": final_removed,
        "renamed": renamed,
        "structure": structure,
        "counts": {
            "added": len(final_added),
            "removed": len(final_removed),
            "renamed": len(renamed),
            "structure": len(structure),
        },
    }


def invalid_codes(
    current_version_entries: Iterable[Mapping[str, Any]] | None,
    retired_codes: Iterable[Any] | None,
) -> list[str]:
    """失效码清单：标记已退役、且确实不在当前字典版本条目里的编码。

    参数：
        current_version_entries: 当前字典版本的物化条目（``{"code", ...}``）；
        retired_codes:  待核对的编码清单（来自差分 removed，或官方退役通知）。

    返回排序后的编码列表（规范化口径：去空白、大写）。仍在当前版本里的编码
    不算失效——退役标记与当前字典矛盾时本函数不吞掉矛盾，只是不把它列进
    失效清单；调用方（取证链 / 报告）按各自口径处理。
    """
    current = {normalize_code(entry.get("code")) for entry in (current_version_entries or [])}
    current.discard("")
    retired = {normalize_code(code) for code in (retired_codes or [])}
    retired.discard("")
    return sorted(retired - current)


def _iter_case_code_items(case_codes: Iterable[Any] | None) -> Iterator[tuple[str, str]]:
    """把待预筛编码归一成 (code, domain) 对。支持三种形态：

    - 字符串（或可转字符串的标量）：域按形态推断——首位数字 → icd9cm3，
      首位字母 → icd10，其余 → 空串（查不到字典，lookup 自然给 None）；
    - ``{"code": ..., "domain": ...}`` 对象：domain 缺省同样按形态推断；
    - ``(code, domain)`` 二元组。

    空编码跳过（空码是填报缺项问题，属 R1/R2 口径，不是字典失效码）。
    """
    for item in case_codes or []:
        domain_raw: Any = ""
        if isinstance(item, Mapping):
            code_raw = item.get("code")
            domain_raw = item.get("domain") or ""
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            code_raw, domain_raw = item
        else:
            code_raw = item
        code = normalize_code(code_raw)
        if not code:
            continue
        domain = str(domain_raw or "").strip()
        if not domain:
            head = code[0]
            domain = "icd9cm3" if head.isdigit() else ("icd10" if head.isalpha() else "")
        yield code, domain


def prefilter_invalid(case_codes: Iterable[Any] | None, dict_store: Any) -> list[dict[str, Any]]:
    """失效码预筛：把本院版本已失效的编码整理成预筛清单，供取证链使用。

    参数：
        case_codes: 待预筛编码（见 ``_iter_case_code_items`` 的三种形态）；
        dict_store: 提供 ``lookup(code, domain) -> bool | None`` 的对象
            （dict.snapshot.DictStore 即生产实现），可选提供 ``version(domain)``。

    返回 ``[{"code", "domain", "dict_version", "reason"}, ...]``：仅收录 lookup
    明确判 ``False``（不在该字典版本内）的编码。**lookup 给 None（字典不可用 /
    版本未知）的编码不进失效清单**——拒判优先于给错答案：字典答不上时不编造
    「无此码」结论，这类编码留给取证链按「无法判定」处理。
    """
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for code, domain in _iter_case_code_items(case_codes):
        if (code, domain) in seen:
            continue
        seen.add((code, domain))
        member = dict_store.lookup(code, domain)
        if member is not False:
            continue  # True=在字典内；None=字典答不上（不可用/版本未知），都不算失效
        version_getter = getattr(dict_store, "version", None)
        dict_version = version_getter(domain) if callable(version_getter) else None
        result.append(
            {
                "code": code,
                "domain": domain,
                "dict_version": dict_version,
                "reason": f"字典版本 {dict_version or '未知'} 无此码",
            }
        )
    return result


__all__ = ["diff_versions", "invalid_codes", "prefilter_invalid"]