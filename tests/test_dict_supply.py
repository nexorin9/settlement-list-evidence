"""字典版本供给取证链测试（T55）。

三条断言线：结论带版本号（CaseBundle + DictStore.lookup 喂给
engine.evaluate_rule 跑 R9，结论 dict_version 字段与物化版本一致）；
快照随病例落库（record → get 回指）；刷新后状态不变（state.db 不存在/未被修改）。
另覆盖 DictStore.lookup 三态与 tools.py 接线点（物化目录有文件 → 真实会员结果；
没有 → 保留原显式提示）。
"""

from __future__ import annotations

import json
import os

import pytest

from engine_support import make_bundle
from settle_evidence.adapters.code_registry import RegistryFetchResult
from settle_evidence.core.engine import evaluate_rule
from settle_evidence.core.schema import validate_verdict
from settle_evidence.dict import (
    DictionaryRefreshError,
    DictStore,
    refresh_dictionary,
)
from settle_evidence.evidence.tools import run_tool

VERSION = "2026Q4"


def fetcher(domain):
    """正常拉取器：icd10 含 I21000/E11900，icd9cm3 含 360701/470100。"""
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
        domain=domain, success=True, version=VERSION, version_known=True, items=items
    )


def test_r9_verdict_carries_materialized_dict_version(tmp_path):
    """结论带版本号：DictStore.lookup 喂 evaluate_rule 跑 R9，结论版本与物化版本一致。"""
    dict_dir = tmp_path / "dict"
    result = refresh_dictionary(fetcher=fetcher, dict_dir=str(dict_dir))
    assert result.ok is True
    store = DictStore(str(dict_dir))

    # CaseBundle 的 dict_version 取自物化版本；lookup 即 engine 的 dict_lookup 生产实现
    bundle = make_bundle(dict_version=store.version("icd10"))
    assert bundle.dict_version == VERSION
    outcome = evaluate_rule(bundle, "R9", dict_lookup=store.lookup)
    assert outcome.passed is True  # I21000/E11900 都在字典内且位结构合法

    verdict = validate_verdict(
        {
            "field": "出院诊断.诊断代码位结构",
            "list_value": "I21000",
            "home_value": "",
            "verdict": outcome.verdict,
            "basis_refs": [],
            "dict_version": store.version("icd10"),
            "rule_id": "R9",
        }
    )
    # 结论 dict_version 字段与物化版本一致（可回指来源版本）
    materialized = json.loads((dict_dir / "icd10.json").read_text(encoding="utf-8"))["version"]
    assert verdict.dict_version == materialized == VERSION

    # 字典缺码 → 拒判优先：不判违规，「字典版本 X 无此码」进无法判定
    bundle2 = make_bundle(
        dict_version=VERSION,
        settlement={
            "出院诊断条目": [
                {"名称": "冠状动脉狭窄", "代码": "I25999", "是否主诊断": "是"},
            ],
            "主诊断条目": [
                {"名称": "冠状动脉狭窄", "代码": "I25999", "是否主诊断": "是"},
            ],
        },
    )
    outcome2 = evaluate_rule(bundle2, "R9", dict_lookup=store.lookup)
    assert outcome2.passed is None
    assert "无此码" in outcome2.detail
    assert VERSION in outcome2.detail


def test_case_snapshot_roundtrip(tmp_path):
    """快照随病例落库：record → get 回指当时的字典版本与摘要哈希。"""
    dict_dir = tmp_path / "dict"
    refresh_dictionary(fetcher=fetcher, dict_dir=str(dict_dir))
    store = DictStore(str(dict_dir))
    version = store.version("icd10")
    shash = store.summary_hash("icd10")

    store.record_case_snapshot("ENG-SNAP-0001", version, shash)
    snapshot = store.get_case_snapshot("ENG-SNAP-0001")
    assert snapshot is not None
    assert snapshot["encounter_no"] == "ENG-SNAP-0001"
    assert snapshot["version"] == version  # 回指本例当时所用字典版本
    assert snapshot["summary_hash"] == shash
    assert (dict_dir / "snapshots" / "ENG-SNAP-0001.json").exists()
    # 快照文件本身完整可解析（原子写产物）
    on_disk = json.loads((dict_dir / "snapshots" / "ENG-SNAP-0001.json").read_text(encoding="utf-8"))
    assert on_disk["version"] == version

    # 无 snapshot 的病例号 → None（显式，不抛裸异常）
    assert store.get_case_snapshot("ENG-NOPE") is None
    # 非法病例号（.. 逃逸）→ 显式拒绝，不写穿
    with pytest.raises(DictionaryRefreshError):
        store.record_case_snapshot("../evil", version, shash)


def test_refresh_does_not_advance_state(tmp_path):
    """刷新不推进状态：state.db 不存在则不创建；存在则内容与 mtime 不变。"""
    dict_dir = tmp_path / "dict"
    state_db = tmp_path / "state.db"

    # 场景一：state.db 不存在——刷新后仍不存在（刷新不创建状态）
    refresh_dictionary(fetcher=fetcher, dict_dir=str(dict_dir))
    assert not state_db.exists()

    # 场景二：state.db 存在——再刷新（幂等重跑）后内容与 mtime 都不变
    state_db.write_bytes(b"SENTINEL-STATE")
    before = (state_db.stat().st_mtime_ns, state_db.read_bytes())
    refresh_dictionary(fetcher=fetcher, dict_dir=str(dict_dir))
    after = (state_db.stat().st_mtime_ns, state_db.read_bytes())
    assert before == after

    # 纪律写死在 docstring：刷新只更新物化文件，不推进任何病例状态
    assert "不推进状态" in (refresh_dictionary.__doc__ or "")


def test_dict_store_lookup_three_states(tmp_path):
    """DictStore.lookup 三态：True=在版本内 / False=不在 / None=字典不可用或版本未知。"""
    # 字典不可用（目录不存在）→ None
    missing = DictStore(str(tmp_path / "nonexistent"))
    assert missing.lookup("I21000", "icd10") is None
    assert missing.version("icd10") is None
    assert missing.has_domain("icd10") is False

    # 版本未知（物化文件没给版本号）→ None：会员结论落不了款
    unknown_dir = tmp_path / "unknown"

    def unknown_fetcher(domain):
        return RegistryFetchResult(
            domain=domain,
            success=True,
            version=None,
            version_known=False,
            items=[{"code": "I21000", "name": "急性ST段抬高型心肌梗死"}],
        )

    refresh_dictionary(fetcher=unknown_fetcher, dict_dir=str(unknown_dir))
    unknown_store = DictStore(str(unknown_dir))
    assert unknown_store.has_domain("icd10") is True  # 有文件
    assert unknown_store.version("icd10") is None  # 但版本未知
    assert unknown_store.lookup("I21000", "icd10") is None

    # 正常字典：三态 + 编码规范化 + 跨域查询
    normal_dir = tmp_path / "normal"
    refresh_dictionary(fetcher=fetcher, dict_dir=str(normal_dir))
    store = DictStore(str(normal_dir))
    assert store.lookup("I21000", "icd10") is True
    assert store.lookup(" i21000 ", "icd10") is True  # 去空白、大写后同样查得到
    assert store.lookup("Z99999", "icd10") is False
    assert store.lookup("360701", "icd9cm3") is True
    assert store.lookup("I21000", "icd9cm3") is False  # icd10 的码在 icd9cm3 域不算会员
    # 摘要哈希可由数据复算（与刷新结果同口径）
    assert store.summary_hash("icd10")


def test_tools_lookup_dictionary_wiring(tmp_path):
    """tools.py 接线点：物化目录有对应域文件 → 真实会员结果；没有 → 原显式提示。"""
    dict_dir = tmp_path / "dict"
    refresh_dictionary(fetcher=fetcher, dict_dir=str(dict_dir))
    bundle = make_bundle(dict_version=VERSION)

    # 有文件：真实会员结果（可用/不可用三态 + 版本号），observation 键风格不变
    obs = run_tool(
        "lookup_dictionary",
        {"code": "I21000", "domain": "icd10", "dict_dir": str(dict_dir)},
        bundle,
    )
    assert set(obs) >= {"可用", "原因", "代码", "域", "字典版本"}
    assert obs["可用"] is True
    assert obs["会员状态"] is True
    assert obs["字典版本"] == VERSION

    obs2 = run_tool(
        "lookup_dictionary",
        {"code": "Z99999", "domain": "icd10", "dict_dir": str(dict_dir)},
        bundle,
    )
    assert obs2["可用"] is False
    assert obs2["会员状态"] is False
    assert "无此码" in obs2["原因"]

    # 物化目录存在但该域无文件 → 保留原显式提示
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    obs3 = run_tool(
        "lookup_dictionary",
        {"code": "I21000", "domain": "icd9cm3", "dict_dir": str(empty_dir)},
        bundle,
    )
    assert obs3["可用"] is False
    assert obs3["原因"] == "字典条目本地物化目录尚未建立"
    assert obs3["字典版本"] == VERSION

    # 无 dict_dir 注入且仓库无默认物化目录 → 原显式提示（既有行为回归保护）
    obs4 = run_tool("lookup_dictionary", {"code": "I21000", "domain": "icd10"}, bundle)
    assert obs4["可用"] is False
    assert obs4["原因"] in ("字典条目本地物化目录尚未建立",)

    # dict_version=未刷新 的分支原样保留
    stale = make_bundle(dict_version="未刷新")
    obs5 = run_tool("lookup_dictionary", {"code": "I21000", "domain": "icd10"}, stale)
    assert obs5["可用"] is False
    assert "未刷新" in obs5["原因"]
    assert obs5["字典版本"] == "未刷新"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))