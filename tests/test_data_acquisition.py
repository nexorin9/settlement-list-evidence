"""数据获取产物验收测试（T56）。

覆盖四块：

1. **产物目录隔离**：合成与公开数据只落 tests/datasets/（与 tests/stress/），
   路径校验写死在脚本里——金标准目录 tests/gold/ 绝不沾；gold 目录文件清单
   不因数据获取变化。
2. **规模阈值**：≥500 例就诊、≥5000 段文书；本机断网无缓存导致降级路径产出
   规模不足时测试显式 skip（报「降级：未达规模」），不假绿。
3. **断网降级路径**：monkeypatch 网络失败 → 走缓存（显式标注「本次未获取
   新数据」）/ 无缓存显式失败；不抛裸异常、不空转。
4. **幂等**：已存在且校验通过 → 跳过下载。

测试替身（假下载器、tmp 根目录 monkeypatch）只进 tests/。
"""

from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
for path in (SCRIPTS,):
    if path not in sys.path:
        sys.path.insert(0, path)

import fetch_public_datasets as fetch_mod  # noqa: E402
import gen_synthea as synthea_mod  # noqa: E402

GOLD_DIR = os.path.join(ROOT, "tests", "gold")
SYNTHEA_DIR = os.path.join(ROOT, "tests", "datasets", "synthea")
SYNTHEA_MANIFEST = os.path.join(SYNTHEA_DIR, "manifest.json")
SYNTHEA_CASES = os.path.join(SYNTHEA_DIR, "cases.json")


def _gold_listing() -> list[str]:
    """tests/gold/ 的递归文件清单（相对路径），用于隔离断言。"""
    entries: list[str] = []
    for dirpath, _dirnames, filenames in os.walk(GOLD_DIR):
        for filename in filenames:
            entries.append(os.path.relpath(os.path.join(dirpath, filename), GOLD_DIR))
    return sorted(entries)


def _tmp_fetch_roots(monkeypatch, tmp_path):
    """把获取脚本的产物根 monkeypatch 到 tmp（替身只进 tests/）。"""
    public_root = tmp_path / "public"
    cache_root = tmp_path / "cache"
    manifest_path = public_root / "manifest.json"
    monkeypatch.setattr(fetch_mod, "PUBLIC_ROOT", str(public_root))
    monkeypatch.setattr(fetch_mod, "CACHE_ROOT", str(cache_root))
    monkeypatch.setattr(fetch_mod, "MANIFEST_PATH", str(manifest_path))
    monkeypatch.setattr(
        fetch_mod, "ALLOWED_WRITE_ROOTS", (os.path.realpath(str(tmp_path)),)
    )
    return public_root, cache_root, manifest_path


# ---------------------------------------------------------------- 1. 产物目录隔离


def test_synthea_guard_rejects_gold_and_foreign_paths(tmp_path):
    """合成脚本路径校验写死：tests/gold/ 与 datasets/stress 之外一律拒写。"""
    with pytest.raises(synthea_mod.SyntheaGenerationError):
        synthea_mod.assert_isolated_write(os.path.join(GOLD_DIR, "cases.json"))
    with pytest.raises(synthea_mod.SyntheaGenerationError):
        synthea_mod.assert_isolated_write(str(tmp_path / "elsewhere"))
    # 允许根之内通过。
    allowed = synthea_mod.assert_isolated_write(SYNTHEA_DIR)
    assert allowed.startswith(os.path.realpath(os.path.join(ROOT, "tests", "datasets")))


def test_fetch_guard_rejects_gold_and_foreign_paths(tmp_path):
    """获取脚本同样拒绝写出 tests/datasets/ 之外。"""
    with pytest.raises(fetch_mod.AcquisitionError):
        fetch_mod.assert_isolated_write(os.path.join(GOLD_DIR, "public"))
    with pytest.raises(fetch_mod.AcquisitionError):
        fetch_mod.assert_isolated_write(str(tmp_path / "elsewhere"))


def test_gold_listing_unchanged_by_data_acquisition():
    """实跑生成器（幂等同种子重跑）后，gold 目录文件清单逐条不变。"""
    before = _gold_listing()
    assert before, "gold 目录清单为空，测试前提不成立"
    exit_code = synthea_mod.main([])
    assert exit_code == 0
    after = _gold_listing()
    assert after == before, "数据获取改动了金标准目录"


# ---------------------------------------------------------------- 2. 规模阈值


def test_synthea_scale_thresholds_or_explicit_skip():
    """≥500 就诊 / ≥5000 段；无产物时显式 skip 报「降级：未达规模」，不假绿。"""
    if not (os.path.isfile(SYNTHEA_MANIFEST) and os.path.isfile(SYNTHEA_CASES)):
        pytest.skip("降级：未达规模（本机无合成产物，生成脚本未跑或失败）")
    with open(SYNTHEA_MANIFEST, encoding="utf-8") as handle:
        manifest = json.load(handle)
    assert manifest["encounters"] >= 500
    assert manifest["paragraphs"] >= 5000
    assert manifest["thresholds_met"] is True
    # 合成属性与许可证必须写明（不冒充真实医院数据）。
    assert manifest["synthetic"] is True
    assert "合成" in manifest["synthetic_notice"]
    assert "合成数据自产" in manifest["license"]


def test_synthea_cases_structure_and_offsets():
    """合成病例结构齐全、段落偏移可点回原文（抽 25 例逐段校验切块不变量）。"""
    if not os.path.isfile(SYNTHEA_CASES):
        pytest.skip("降级：无合成产物（tests/datasets/synthea/cases.json 不存在）")
    with open(SYNTHEA_CASES, encoding="utf-8") as handle:
        cases = json.load(handle)
    assert len(cases) >= 500

    from settle_evidence.evidence.splitter import verify_against_source

    sample = cases[:: max(1, len(cases) // 25)][:25]
    for case in sample:
        for key in ("encounter_no", "settlement", "homepage", "charges", "records", "dict_version"):
            assert key in case
        assert case["encounter_no"]
        records = case["records"]
        # 按文书分组校验：每篇文书的段落拼接还原该文书全文。
        by_doc: dict[str, list[dict]] = {}
        for record in records:
            by_doc.setdefault(record["record_id"], []).append(record)
        for doc_records in by_doc.values():
            text = "".join(str(record["text"]) for record in doc_records)
            assert verify_against_source(text, doc_records) is True
            for record in doc_records:
                start = record["start_index"]
                assert text[start : start + record["char_len"]] == record["text"]
        settlement = case["settlement"]
        assert len(settlement["主诊断条目"]) == 1
        assert settlement["手术操作条目"] == [] or all(
            entry["是否主手术操作"] == "是" for entry in settlement["手术操作条目"]
        )


# ---------------------------------------------------------------- 3. 断网降级路径


def _tiny_source(source_id: str = "tiny_demo") -> dict:
    """小口径候选源（tmp 降级测试用）：完整性要求极低，便于造假缓存。"""
    return {
        "id": source_id,
        "title": "tiny demo source",
        "purpose": "test",
        "kind": "spec_html",
        "url": "http://tiny.demo/data.html",
        "filename": "data.html",
        "license": "test",
        "integrity": {"min_bytes": 10, "magic": None, "markers": [], "note": "test"},
    }


def test_offline_with_cache_continues_and_marks_no_new_data(monkeypatch, tmp_path):
    """下载失败 + 有缓存快照 → 用缓存继续，显式标注「本次未获取新数据」。"""
    _tmp_fetch_roots(monkeypatch, tmp_path)
    cache_dir = tmp_path / "cache" / _tiny_source()["id"]
    cache_dir.mkdir(parents=True)
    (cache_dir / "data.html").write_bytes(b"<html>cached snapshot</html>" * 4)

    def broken_downloader(url):
        raise ConnectionError("simulated offline")

    result = fetch_mod.fetch_source(_tiny_source(), offline=False, downloader=broken_downloader)
    assert result.status == "cached"
    assert "本次未获取新数据" in result.detail
    assert result.path == str(cache_dir / "data.html")


def test_offline_without_cache_fails_explicitly(monkeypatch, tmp_path):
    """下载失败 + 无缓存 → 显式 failed（带原因），不抛裸异常、不空转。"""
    _tmp_fetch_roots(monkeypatch, tmp_path)

    def broken_downloader(url):
        raise ConnectionError("simulated offline")

    result = fetch_mod.fetch_source(_tiny_source(), offline=False, downloader=broken_downloader)
    assert result.status == "failed"
    assert "无本地缓存快照" in result.detail
    assert "本次未获取新数据" in result.detail

    # 整轮全失败 → main 退出码 2（显式失败）。
    monkeypatch.setattr(fetch_mod, "CANDIDATE_SOURCES", [_tiny_source()])
    exit_code = fetch_mod.main(["--offline"])
    assert exit_code == 2


def test_offline_mode_skips_network(monkeypatch, tmp_path):
    """--offline：不发网络请求，直接走缓存/失败分支。"""
    _tmp_fetch_roots(monkeypatch, tmp_path)

    def exploding_downloader(url):
        raise AssertionError("offline 模式不应触网")

    result = fetch_mod.fetch_source(_tiny_source(), offline=True, downloader=exploding_downloader)
    assert result.status == "failed"
    assert "--offline" in result.detail


def test_integrity_failure_is_recorded_not_silent(monkeypatch, tmp_path):
    """下载成功但完整性校验不过 → failed + 原因记录 + 残件留证。"""
    public_root, _cache_root, _manifest = _tmp_fetch_roots(monkeypatch, tmp_path)

    def tiny_payload_downloader(url):
        return b"too small"  # 低于 min_bytes=10

    result = fetch_mod.fetch_source(_tiny_source(), downloader=tiny_payload_downloader)
    assert result.status == "failed"
    assert result.integrity_failures
    assert "文件过小" in result.integrity_failures[0]
    rejected = public_root / _tiny_source()["id"] / "data.html.rejected"
    assert rejected.is_file(), "校验不过的残件必须留证供人工核对"


def test_idempotent_rerun_skips_download(monkeypatch, tmp_path):
    """已存在且校验通过 → 跳过下载（幂等，可重跑）。"""
    _tmp_fetch_roots(monkeypatch, tmp_path)
    calls: list[str] = []

    def counting_downloader(url):
        calls.append(url)
        return b"<html>ok snapshot content</html>" * 4

    first = fetch_mod.fetch_source(_tiny_source(), downloader=counting_downloader)
    assert first.status == "fetched"
    second = fetch_mod.fetch_source(_tiny_source(), downloader=counting_downloader)
    assert second.status == "skipped_existing"
    assert len(calls) == 1, "幂等：第二次不应再下载"


def test_run_acquisition_writes_manifest_with_statuses(monkeypatch, tmp_path):
    """一轮获取落 manifest：每个候选都有显式状态。"""
    _tmp_fetch_roots(monkeypatch, tmp_path)

    def broken_downloader(url):
        raise ConnectionError("simulated offline")

    report = fetch_mod.run_acquisition([_tiny_source("a"), _tiny_source("b")], downloader=broken_downloader)
    assert len(report.results) == 2
    assert all(result.status == "failed" for result in report.results)
    assert report.fresh_or_cached == []
    manifest_path = tmp_path / "public" / "manifest.json"
    assert manifest_path.is_file()
    with open(manifest_path, encoding="utf-8") as handle:
        manifest = json.load(handle)
    assert [entry["id"] for entry in manifest["results"]] == ["a", "b"]


# ---------------------------------------------------------------- 合成生成器降级


def test_synthea_generation_failure_degrades_to_existing_artifacts(monkeypatch, tmp_path):
    """生成失败但已有历史产物 → 沿用既有产物（退出码 0，显式标注）。"""
    monkeypatch.setattr(
        synthea_mod, "ALLOWED_WRITE_ROOTS", (os.path.realpath(str(tmp_path)),)
    )
    out_dir = tmp_path / "synthea_out"
    out_dir.mkdir()
    (out_dir / "cases.json").write_text("[]", encoding="utf-8")
    (out_dir / "manifest.json").write_text(
        json.dumps({"encounters": 1, "paragraphs": 1}), encoding="utf-8"
    )

    def broken_generator(encounters, seed, min_thresholds=True):
        raise synthea_mod.SyntheaGenerationError("simulated generation failure")

    monkeypatch.setattr(synthea_mod, "generate_synthetic_cases", broken_generator)
    exit_code = synthea_mod.main(["--out", str(out_dir)])
    assert exit_code == 0, "有既有产物时应降级沿用而非失败"


def test_synthea_generation_failure_without_artifacts_is_explicit(monkeypatch, tmp_path):
    """生成失败且无既有产物 → 退出码 2 显式失败，不抛裸异常。"""
    monkeypatch.setattr(
        synthea_mod, "ALLOWED_WRITE_ROOTS", (os.path.realpath(str(tmp_path)),)
    )
    out_dir = tmp_path / "synthea_empty"

    def broken_generator(encounters, seed, min_thresholds=True):
        raise synthea_mod.SyntheaGenerationError("simulated generation failure")

    monkeypatch.setattr(synthea_mod, "generate_synthetic_cases", broken_generator)
    exit_code = synthea_mod.main(["--out", str(out_dir)])
    assert exit_code == 2


def test_synthea_small_batch_generation_is_deterministic():
    """同种子小批量生成结果逐字节一致（可重跑复现）。"""
    cases_a, stats_a = synthea_mod.generate_synthetic_cases(12, seed=7, min_thresholds=False)
    cases_b, _stats_b = synthea_mod.generate_synthetic_cases(12, seed=7, min_thresholds=False)
    assert json.dumps(cases_a, ensure_ascii=False) == json.dumps(cases_b, ensure_ascii=False)
    assert len(cases_a) == 12
    assert stats_a["paragraphs"] >= 12  # 每例至少若干段