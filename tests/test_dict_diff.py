"""确定性摘要与版本差分测试（T53）。

三条断言线：同一版本重复计算摘要结果一致且哈希相同；差分四类
（新增/删除/名称变更/位结构变化）正确；失效码清单可被取证链读取
（invalid_codes / prefilter_invalid 对给定码表返回正确清单）。
摘要与差分全部由数据算出，无模型参与。
"""

from __future__ import annotations

import pytest

from settle_evidence.adapters.code_registry import RegistryFetchResult
from settle_evidence.dict import (
    DictStore,
    diff_versions,
    invalid_codes,
    prefilter_invalid,
    refresh_dictionary,
    summarize,
)

SAMPLE_ENTRIES = [
    {"code": "I21000", "name": "急性ST段抬高型心肌梗死", "origin": "registry"},
    {"code": "I10", "name": "原发性高血压", "origin": "registry"},
    {"code": "E11900", "name": "2型糖尿病", "origin": "local"},
]


def test_summarize_same_version_same_hash_deterministic():
    """同一版本重复计算摘要：结果一致、哈希相同；全部由数据算出。"""
    first = summarize(SAMPLE_ENTRIES, domain="icd10", version="2026Q4")
    second = summarize(SAMPLE_ENTRIES, domain="icd10", version="2026Q4")
    assert first == second
    assert first["summary_hash"] == second["summary_hash"]
    assert first["total"] == 3
    # 按首字母分布：icd10 首字母 A–Z 分桶，键排序保证确定性
    assert first["first_letter_distribution"] == {"E": 1, "I": 2}
    # 变更条数不进哈希：同版本同内容在任何刷新上下文里哈希一致
    third = summarize(SAMPLE_ENTRIES, domain="icd10", version="2026Q4", changed=5)
    assert third["summary_hash"] == first["summary_hash"]
    assert third["changed"] == 5
    # 版本未知 → None，不编造，且哈希与已知版本不同
    fourth = summarize(SAMPLE_ENTRIES, domain="icd10", version=None)
    assert fourth["version"] is None
    assert fourth["summary_hash"] != first["summary_hash"]
    # 畸形条目显式报错，不静默跳过
    with pytest.raises(ValueError):
        summarize([{"name": "无代码"}], domain="icd10")


OLD_ENTRIES = [
    {"code": "I21000", "name": "急性ST段抬高型心肌梗死", "origin": "registry"},  # → 名称变更
    {"code": "K80100", "name": "慢性胆囊炎伴结石", "origin": "registry"},       # → 删除
    {"code": "E1190", "name": "2型糖尿病", "origin": "registry"},               # → 位结构变化（5位→6位）
    {"code": "J18900", "name": "支气管肺炎", "origin": "registry"},             # → 无变化
]
NEW_ENTRIES = [
    {"code": "I21000", "name": "急性ST段抬高型心肌梗死（2026修订）", "origin": "registry"},
    {"code": "E11900", "name": "2型糖尿病", "origin": "registry"},
    {"code": "J18900", "name": "支气管肺炎", "origin": "registry"},
    {"code": "M10900", "name": "痛风，未特指", "origin": "local"},              # → 新增
]


def test_diff_versions_four_categories():
    """差分四类正确：新增 / 删除 / 名称变更 / 位结构变化，且四类互斥。"""
    diff = diff_versions(OLD_ENTRIES, NEW_ENTRIES)
    assert [entry["code"] for entry in diff["added"]] == ["M10900"]
    assert diff["added"][0]["origin"] == "local"
    assert [entry["code"] for entry in diff["removed"]] == ["K80100"]
    assert diff["renamed"] == [
        {
            "code": "I21000",
            "old_name": "急性ST段抬高型心肌梗死",
            "new_name": "急性ST段抬高型心肌梗死（2026修订）",
        }
    ]
    # 位结构变化：名称相同、码字符串不同、字符类形态不同（E1190 → E11900）
    assert diff["structure"] == [
        {
            "name": "2型糖尿病",
            "old_code": "E1190",
            "new_code": "E11900",
            "old_shape": "A9999",
            "new_shape": "A99999",
        }
    ]
    # 被配成位结构迁移的编码对不再计入 added/removed（四类互斥）
    assert "E1190" not in [entry["code"] for entry in diff["removed"]]
    assert "E11900" not in [entry["code"] for entry in diff["added"]]
    assert diff["counts"] == {"added": 1, "removed": 1, "renamed": 1, "structure": 1}
    # 同版本差分恒空（确定性）
    empty = diff_versions(OLD_ENTRIES, OLD_ENTRIES)
    assert empty["counts"] == {"added": 0, "removed": 0, "renamed": 0, "structure": 0}
    # 重复码显式报错，不静默去重
    with pytest.raises(ValueError):
        diff_versions(
            [{"code": "A01000", "name": "x"}, {"code": "A01000", "name": "y"}], []
        )


def test_invalid_codes_list():
    """失效码清单：标记退役且确实不在当前版本里的编码；仍在当前版本的不算失效。"""
    current = [
        {"code": "I21000", "name": "急性ST段抬高型心肌梗死"},
        {"code": "E11900", "name": "2型糖尿病"},
    ]
    retired = ["I21000", "K80100", " k80101 "]
    # I21000 仍在当前版本 → 不失效；其余两码规范化后不在 → 失效清单（排序）
    assert invalid_codes(current, retired) == ["K80100", "K80101"]
    assert invalid_codes(current, []) == []


def _materialized_store(tmp_path):
    """用刷新链路物化一个小字典，返回 DictStore（预筛的生产供给面）。"""

    def fetcher(domain):
        if domain == "icd10":
            items = [
                {"code": "I21000", "name": "急性ST段抬高型心肌梗死"},
                {"code": "E11900", "name": "2型糖尿病"},
            ]
        else:
            items = [
                {"code": "360701", "name": "冠状动脉造影"},
                {"code": "470100", "name": "其他部位淋巴结病损的切除"},
            ]
        return RegistryFetchResult(
            domain=domain, success=True, version="2026Q4", version_known=True, items=items
        )

    dict_dir = tmp_path / "dict"
    result = refresh_dictionary(fetcher=fetcher, dict_dir=str(dict_dir))
    assert result.ok is True
    return DictStore(str(dict_dir))


def test_prefilter_invalid_feeds_evidence_chain(tmp_path):
    """失效码预筛：对给定码表返回正确清单，结论可带字典版本回指。"""
    store = _materialized_store(tmp_path)
    case_codes = [
        "I21000",  # 在字典内 → 不失效
        "Z99999",  # icd10 无此码 → 失效（域按形态推断）
        ("470900", "icd9cm3"),  # icd9cm3 无此码 → 失效（二元组形态）
        {"code": "360701", "domain": "icd9cm3"},  # 在字典内 → 不失效（对象形态）
        {"code": "", "domain": "icd10"},  # 空码跳过（填报缺项属 R1/R2 口径）
    ]
    invalid = prefilter_invalid(case_codes, store)
    # 按输入顺序返回（确定性）：仅 lookup 明确判 False 的进清单
    assert [item["code"] for item in invalid] == ["Z99999", "470900"]
    for item in invalid:
        assert item["dict_version"] == "2026Q4"  # 取证链结论「字典版本 X 无此码」可落款
        assert "无此码" in item["reason"]
        assert item["domain"] in ("icd10", "icd9cm3")

    # 字典不可用（空目录）→ lookup 全 None → 失效清单为空：
    # 拒判优先于给错答案，字典答不上时不编造「无此码」
    empty_store = DictStore(str(tmp_path / "nonexistent"))
    assert prefilter_invalid(["I21000", "Z99999"], empty_store) == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))