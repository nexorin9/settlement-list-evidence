"""字典刷新五段式测试（T52）。

五段各段落点：拉取（fetcher 注入）→ 结构校验（漂移显式报错、写入前拦截）→
合并本地增补（本地优先于注册表同名码、origin 标注 local/registry）→ 规范化
（去空白/大写、按域分组、按码排序）→ 原子物化（临时文件 + replace、幂等）。
另守四条红线断言：原子写不产生半写文件（无 .tmp 残留、replace 前后内容完整）、
符号链接目标被拒、越界路径被拒、版本未知不编造。
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from settle_evidence.adapters.code_registry import RegistryFetchResult
from settle_evidence.dict import DictionaryRefreshError, refresh_dictionary, summarize
from settle_evidence.dict.refresh import _validate_target_path

ICD10_ITEMS = [
    {"code": " i21000 ", "name": "急性ST段抬高型心肌梗死"},  # 规范化测试：含空白 + 小写
    {"code": "E11900", "name": "2型糖尿病"},
]
ICD9CM3_ITEMS = [{"code": "360701", "name": "冠状动脉造影"}]


def make_fetcher(version="2026Q4", version_known=True, icd10_items=None, icd9cm3_items=None):
    """注入式拉取器：协议 fetcher(domain) -> RegistryFetchResult。"""
    items_by_domain = {
        "icd10": ICD10_ITEMS if icd10_items is None else icd10_items,
        "icd9cm3": ICD9CM3_ITEMS if icd9cm3_items is None else icd9cm3_items,
    }

    def fetcher(domain):
        return RegistryFetchResult(
            domain=domain,
            success=True,
            version=version if version_known else None,
            version_known=version_known,
            items=items_by_domain[domain],
        )

    return fetcher


def write_supplements(dict_dir, payload):
    """在物化目录下写医院自补码表 local_supplements.json。"""
    os.makedirs(dict_dir, exist_ok=True)
    path = os.path.join(str(dict_dir), "local_supplements.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    return path


def test_five_stages_materialize_supplements_and_origin(tmp_path):
    """五段式各段生效：物化文件内容 / 增补合并 / 来源标注 / 规范化 / 分组。"""
    dict_dir = tmp_path / "dict"
    write_supplements(
        dict_dir,
        {
            "icd10": [
                {"code": "Z23000", "name": "免疫接种"},  # 仅本地有 → origin=local
                {"code": "I21000", "name": "心梗（本院补码）"},  # 与注册表同码 → 本地优先
            ]
        },
    )
    result = refresh_dictionary(fetcher=make_fetcher(), dict_dir=str(dict_dir))

    assert result.ok is True
    assert result.version == "2026Q4"
    # 第 4 段·按域分组：每域一个 JSON
    assert (dict_dir / "icd10.json").exists()
    assert (dict_dir / "icd9cm3.json").exists()

    payload = json.loads((dict_dir / "icd10.json").read_text(encoding="utf-8"))
    # 第 5 段·物化文件内容约定
    assert set(payload) >= {"domain", "version", "revision", "generated_at", "source", "entries"}
    assert payload["domain"] == "icd10"
    assert payload["version"] == "2026Q4"
    assert payload["revision"] == 1
    assert "local_supplements" in payload["source"]

    entries = {entry["code"]: entry for entry in payload["entries"]}
    # 第 4 段·规范化：去空白、大写（" i21000 " → "I21000"）
    assert "I21000" in entries
    assert all(" " not in code and code == code.upper() for code in entries)
    # 第 3 段·合并本地增补：本地优先于注册表同名码，来源标注 local/registry
    assert entries["I21000"]["origin"] == "local"
    assert entries["I21000"]["name"] == "心梗（本院补码）"
    assert entries["Z23000"]["origin"] == "local"
    assert entries["E11900"]["origin"] == "registry"
    # 条目按 code 排序（同一数据永远同一份内容）
    assert [entry["code"] for entry in payload["entries"]] == sorted(entries)
    # icd9cm3 域无增补：来源全部 registry
    other = json.loads((dict_dir / "icd9cm3.json").read_text(encoding="utf-8"))
    assert all(entry["origin"] == "registry" for entry in other["entries"])
    # 摘要哈希由数据确定性复算一致
    expected = summarize(payload["entries"], domain="icd10", version="2026Q4")
    assert result.domains["icd10"].summary_hash == expected["summary_hash"]


def test_atomic_write_no_tmp_residue_and_complete_content(tmp_path, monkeypatch):
    """原子写：replace 前临时文件内容完整（无半写），replace 后 dict_dir 无 .tmp 残留。"""
    dict_dir = tmp_path / "dict"
    replaces: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy_replace(src, dst):
        # replace 发生前：临时文件必须已是完整可解析的 JSON（不是半写文件）
        with open(src, encoding="utf-8") as handle:
            content = handle.read()
        payload = json.loads(content)
        assert payload["entries"], "临时文件条目为空"
        replaces.append((src, dst))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    result = refresh_dictionary(fetcher=make_fetcher(), dict_dir=str(dict_dir))
    assert result.ok is True
    assert len(replaces) == 2  # 每域一次原子 replace
    for src, dst in replaces:
        # 临时文件与目标同目录（同目录 rename 才具备原子性）
        assert os.path.dirname(src) == os.path.dirname(dst)
    # dict_dir 内无 .tmp 残留
    assert [name for name in os.listdir(dict_dir) if ".tmp" in name] == []
    # 物化文件内容完整可回读
    for domain in ("icd10", "icd9cm3"):
        payload = json.loads((dict_dir / f"{domain}.json").read_text(encoding="utf-8"))
        assert set(payload) >= {"domain", "version", "revision", "generated_at", "source", "entries"}


def _make_outbound_link(target_dir, link_path):
    """造一个指向目录外的链接：优先 symlink，其次 Windows junction（无需管理员）。"""
    try:
        os.symlink(str(target_dir), str(link_path), target_is_directory=True)
        return "symlink"
    except OSError:
        pass
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
        )
        if proc.returncode == 0:
            return "junction"
    raise RuntimeError("当前环境无法创建符号链接或 junction")


def test_symlinked_dict_dir_rejected(tmp_path):
    """符号链接目标被拒：dict_dir 是指向外部的链接 → 显式报错，且不写穿链接。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "dict_link"
    kind = _make_outbound_link(outside, link)
    assert kind in ("symlink", "junction")

    with pytest.raises(DictionaryRefreshError) as excinfo:
        refresh_dictionary(fetcher=make_fetcher(), dict_dir=str(link))
    assert excinfo.value.code == "SYMLINK_REJECTED"
    # 拒绝发生在写入之前：链接指向的外部目录仍是空的
    assert list(outside.iterdir()) == []


def test_symlinked_target_file_rejected(tmp_path, monkeypatch):
    """物化目标是符号链接 → 显式拒绝，链接指向的真实文件不被触碰。

    真实文件级 symlink 需管理员权限才能创建，这里用 monkeypatch 让校验函数
    对目标看到 islink=True——走的正是生产代码的同一条拒绝分支。
    """
    dict_dir = tmp_path / "dict"
    dict_dir.mkdir()
    real_target = tmp_path / "elsewhere.json"
    real_target.write_text("keep", encoding="utf-8")
    watched = os.path.abspath(str(dict_dir / "icd10.json"))
    real_islink = os.path.islink

    def fake_islink(path):
        if os.path.abspath(str(path)) == watched:
            return True
        return real_islink(path)

    monkeypatch.setattr(os.path, "islink", fake_islink)
    with pytest.raises(DictionaryRefreshError) as excinfo:
        refresh_dictionary(fetcher=make_fetcher(), dict_dir=str(dict_dir))
    assert excinfo.value.code == "SYMLINK_REJECTED"
    assert real_target.read_text(encoding="utf-8") == "keep"  # 真实文件原样
    assert list(dict_dir.iterdir()) == []  # 没有任何物化文件被写出


def test_out_of_bounds_paths_rejected(tmp_path):
    """越界路径被拒：dict_dir 含 .. 逃逸、域名含分隔符/.. 都显式报错。"""
    for bad in ("../../etc", "..\\..\\windows", os.path.join("..", "evil")):
        with pytest.raises(DictionaryRefreshError) as excinfo:
            refresh_dictionary(fetcher=make_fetcher(), dict_dir=bad)
        assert excinfo.value.code == "PATH_OUT_OF_BOUNDS"
    # 空目录同样拒绝（不静默兜底到别处）
    with pytest.raises(DictionaryRefreshError) as excinfo:
        refresh_dictionary(fetcher=make_fetcher(), dict_dir="")
    assert excinfo.value.code == "PATH_INVALID"
    # 域名逃逸：物化目标越出物化目录 → 拒绝
    with pytest.raises(DictionaryRefreshError) as excinfo:
        _validate_target_path(str(tmp_path), "../evil")
    assert excinfo.value.code == "PATH_OUT_OF_BOUNDS"
    with pytest.raises(DictionaryRefreshError) as excinfo:
        _validate_target_path(str(tmp_path), "a/b")
    assert excinfo.value.code == "PATH_OUT_OF_BOUNDS"


def test_structural_drift_raises_before_any_write(tmp_path):
    """第 2 段·结构校验：条目缺 name → RESPONSE_DRIFT 显式报错，磁盘上无任何文件。"""

    def drift_fetcher(domain):
        if domain == "icd10":
            return RegistryFetchResult(
                domain="icd10", success=True, version="2026Q4", version_known=True,
                items=[{"code": "I21000"}],  # 缺 name 字段 → 漂移
            )
        return RegistryFetchResult(
            domain="icd9cm3", success=True, version="2026Q4", version_known=True,
            items=ICD9CM3_ITEMS,
        )

    dict_dir = tmp_path / "dict"
    with pytest.raises(DictionaryRefreshError) as excinfo:
        refresh_dictionary(fetcher=drift_fetcher, dict_dir=str(dict_dir))
    assert excinfo.value.code == "RESPONSE_DRIFT"
    assert not dict_dir.exists() or list(dict_dir.iterdir()) == []


def test_unknown_version_not_fabricated(tmp_path):
    """版本号缺失：version=None 落盘，message 显式「字典版本未知」，不编造。"""
    dict_dir = tmp_path / "dict"
    result = refresh_dictionary(
        fetcher=make_fetcher(version_known=False), dict_dir=str(dict_dir)
    )
    assert result.ok is True
    outcome = result.domains["icd10"]
    assert outcome.version is None
    assert outcome.version_known is False
    assert "字典版本未知" in outcome.message
    payload = json.loads((dict_dir / "icd10.json").read_text(encoding="utf-8"))
    assert payload["version"] is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))