"""字典刷新失败路径与同版本幂等测试（T54）。

三条断言线：不可达保留旧版本 + 显式「本次未刷新（保留版本 X）」提示；
同版本幂等（不产生第二份物化文件、revision 与摘要哈希不变）；
同版本内容变更升 revision（+1）并产出差异摘要（diff_versions 进结果对象）。
界面横幅接线在主 Agent 的 T15，本模块只验证结果对象语义。
"""

from __future__ import annotations

import json
import os

import httpx
import pytest

from settle_evidence.adapters.code_registry import RegistryFetchResult
from settle_evidence.dict import refresh_dictionary

VERSION = "2025Q4"


def good_fetcher(domain):
    """正常拉取器：两个域都返回 VERSION 的固定条目。"""
    items = (
        [{"code": "I21000", "name": "急性ST段抬高型心肌梗死"}]
        if domain == "icd10"
        else [{"code": "360701", "name": "冠状动脉造影"}]
    )
    return RegistryFetchResult(
        domain=domain, success=True, version=VERSION, version_known=True, items=items
    )


def broken_fetcher(domain):
    """失败拉取器：icd10 抛网络异常；icd9cm3 返回 success=False。"""
    if domain == "icd10":
        raise httpx.ConnectError("connection refused")
    return RegistryFetchResult(
        domain="icd9cm3",
        success=False,
        keep_previous=True,
        message="本次未刷新：字典注册表接口返回 503，请沿用旧版本字典",
    )


def read_payload(dict_dir, domain):
    with open(os.path.join(str(dict_dir), f"{domain}.json"), encoding="utf-8") as handle:
        return json.load(handle)


def test_unreachable_keeps_previous_with_explicit_message(tmp_path):
    """不可达：保留旧版本物化文件不动 + message 显式「本次未刷新（保留版本 X）」。"""
    dict_dir = tmp_path / "dict"
    first = refresh_dictionary(fetcher=good_fetcher, dict_dir=str(dict_dir))
    assert first.ok is True
    before = read_payload(dict_dir, "icd10")
    mtime_before = os.stat(dict_dir / "icd10.json").st_mtime_ns

    result = refresh_dictionary(fetcher=broken_fetcher, dict_dir=str(dict_dir))
    assert result.ok is False
    # 提示语义显式（两个域各自说明未刷新与保留的版本）
    assert "本次未刷新（保留版本 2025Q4）" in result.message

    icd10_outcome = result.domains["icd10"]
    assert icd10_outcome.kept_previous is True
    assert icd10_outcome.written is False
    assert icd10_outcome.version == VERSION  # 旧版本被保留、被报告
    assert icd10_outcome.revision == before["revision"]

    # 旧物化文件不动：内容与 mtime 都不变
    assert read_payload(dict_dir, "icd10") == before
    assert os.stat(dict_dir / "icd10.json").st_mtime_ns == mtime_before
    # 失败路径不产生半写文件
    assert [name for name in os.listdir(dict_dir) if ".tmp" in name] == []


def test_unreachable_without_previous_version(tmp_path):
    """无既往版本 + 不可达：仍显式「本次未刷新」，不编造版本、不建目录。"""
    dict_dir = tmp_path / "dict"
    result = refresh_dictionary(fetcher=broken_fetcher, dict_dir=str(dict_dir))
    assert result.ok is False
    assert "本次未刷新" in result.message
    assert "无既往版本" in result.message
    assert result.version is None
    assert not dict_dir.exists()  # 没刷成功就不该在磁盘上留下任何东西


def test_same_version_refresh_is_idempotent(tmp_path):
    """同版本幂等：重复刷新不产生第二份物化文件、revision 与摘要哈希不变。"""
    dict_dir = tmp_path / "dict"
    first = refresh_dictionary(fetcher=good_fetcher, dict_dir=str(dict_dir))
    assert first.domains["icd10"].written is True
    assert first.domains["icd10"].revision == 1
    payload_before = read_payload(dict_dir, "icd10")  # 含 generated_at

    second = refresh_dictionary(fetcher=good_fetcher, dict_dir=str(dict_dir))
    outcome = second.domains["icd10"]
    assert outcome.written is False  # 内容哈希一致 → 跳过写入
    assert outcome.revision == 1  # revision 不变
    assert outcome.summary_hash == first.domains["icd10"].summary_hash  # 摘要哈希不重写
    assert outcome.added == 0 and outcome.removed == 0 and outcome.changed == 0
    # 不产生第二份物化文件：目录里只有两个域文件
    json_files = sorted(name for name in os.listdir(dict_dir) if name.endswith(".json"))
    assert json_files == ["icd10.json", "icd9cm3.json"]
    # 文件完全没被重写（连 generated_at 都不变）
    assert read_payload(dict_dir, "icd10") == payload_before


def test_same_version_content_change_bumps_revision(tmp_path):
    """同版本号内容变更：升 revision（+1）并产出差异摘要（进结果对象）。"""
    dict_dir = tmp_path / "dict"
    refresh_dictionary(fetcher=good_fetcher, dict_dir=str(dict_dir))

    def changed_fetcher(domain):
        if domain == "icd10":
            items = [
                {"code": "I21000", "name": "急性ST段抬高型心肌梗死（改名）"},  # 名称变更
                {"code": "E11900", "name": "2型糖尿病"},  # 新增
            ]
        else:
            items = [{"code": "360701", "name": "冠状动脉造影"}]
        return RegistryFetchResult(
            domain=domain, success=True, version=VERSION, version_known=True, items=items
        )

    result = refresh_dictionary(fetcher=changed_fetcher, dict_dir=str(dict_dir))
    outcome = result.domains["icd10"]
    assert outcome.written is True
    assert outcome.revision == 2  # revision +1
    assert outcome.added == 1
    assert outcome.changed == 1  # 名称变更 1 条
    # 差异摘要（diff_versions 输出）写进结果对象
    assert outcome.diff is not None
    assert outcome.diff["added"][0]["code"] == "E11900"
    assert outcome.diff["renamed"][0]["code"] == "I21000"
    assert result.diffs["icd10"] == outcome.diff
    assert read_payload(dict_dir, "icd10")["revision"] == 2  # revision 落盘

    # 新版本号：revision 从 1 起，仍对旧版产出差分
    def new_version_fetcher(domain):
        items = (
            [{"code": "I21000", "name": "急性ST段抬高型心肌梗死（改名）"}]
            if domain == "icd10"
            else [{"code": "360701", "name": "冠状动脉造影"}]
        )
        return RegistryFetchResult(
            domain=domain, success=True, version="2026Q1", version_known=True, items=items
        )

    third = refresh_dictionary(fetcher=new_version_fetcher, dict_dir=str(dict_dir))
    icd10 = third.domains["icd10"]
    assert icd10.version == "2026Q1"
    assert icd10.revision == 1  # 新版本基线
    assert icd10.diff is not None and icd10.diff["counts"]["removed"] == 1  # E11900 被移除
    assert read_payload(dict_dir, "icd10")["revision"] == 1


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))