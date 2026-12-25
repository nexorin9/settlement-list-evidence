"""T55 快照接线回归：取证编排层把字典版本快照随病例落库。

_run_case_evidence/_persist_verdicts 落结论时调用 _record_dict_snapshot：
版本可用 → 快照落 dict_dir/snapshots/ + DICT_SNAPSHOT_RECORDED 审计；
「未刷新」/目录缺失 → 跳过；快照失败 → DICT_SNAPSHOT_FAILED 显式留痕不阻断。
"""

from __future__ import annotations

import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "src"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from settle_evidence.state.store import CaseStore
from settle_evidence.ui.wiring import _record_dict_snapshot


@pytest.fixture()
def store(tmp_path):
    s = CaseStore(str(tmp_path / "state.db"))
    s.create_case("ENC-SNAP-01", case_dir="inbox/ENC-SNAP-01")
    yield s
    s.close()


def _make_dict_dir(tmp_path, version="本院字典-2026Q1"):
    dict_dir = tmp_path / "dict"
    dict_dir.mkdir()
    (dict_dir / "icd10.json").write_text(
        json.dumps(
            {
                "domain": "icd10",
                "version": version,
                "revision": 1,
                "generated_at": "2026-12-22 00:00:00",
                "source": "code_registry",
                "entries": [{"code": "I21000", "name": "急性心肌梗死", "origin": "registry"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return dict_dir


def test_snapshot_recorded_with_audit(store, tmp_path, monkeypatch):
    """版本可用 → 快照落库 + DICT_SNAPSHOT_RECORDED 审计。"""
    dict_dir = _make_dict_dir(tmp_path)
    monkeypatch.setattr(
        "settle_evidence.config.load_config",
        lambda dotenv=True: type(
            "C", (), {"dict_dir": str(dict_dir), "resolve": staticmethod(lambda p: p)}
        )(),
    )
    _record_dict_snapshot(store, "ENC-SNAP-01", "本院字典-2026Q1")
    snapshot_path = dict_dir / "snapshots" / "ENC-SNAP-01.json"
    assert snapshot_path.is_file()
    payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert (
        payload.get("dict_version") == "本院字典-2026Q1"
        or payload.get("version") == "本院字典-2026Q1"
    ), payload
    events = [e for e in store.query_audit_events(encounter_no="ENC-SNAP-01")]
    assert any(e["event_type"] == "DICT_SNAPSHOT_RECORDED" for e in events)


def test_not_refreshed_skips_snapshot(store, tmp_path, monkeypatch):
    """「未刷新」→ 不落快照、不记审计（结论里显式保留「未刷新」）。"""
    dict_dir = _make_dict_dir(tmp_path)
    monkeypatch.setattr(
        "settle_evidence.config.load_config",
        lambda dotenv=True: type(
            "C", (), {"dict_dir": str(dict_dir), "resolve": staticmethod(lambda p: p)}
        )(),
    )
    _record_dict_snapshot(store, "ENC-SNAP-01", "未刷新")
    assert not (dict_dir / "snapshots" / "ENC-SNAP-01.json").exists()
    assert not store.query_audit_events(encounter_no="ENC-SNAP-01")


def test_missing_dict_dir_skips(store, tmp_path, monkeypatch):
    """物化目录不存在 → 跳过，不抛异常。"""
    monkeypatch.setattr(
        "settle_evidence.config.load_config",
        lambda dotenv=True: type(
            "C", (), {"dict_dir": str(tmp_path / "nope"), "resolve": staticmethod(lambda p: p)}
        )(),
    )
    _record_dict_snapshot(store, "ENC-SNAP-01", "本院字典-2026Q1")  # 不抛即通过
    assert not store.query_audit_events(encounter_no="ENC-SNAP-01")


def test_snapshot_failure_audited_not_fatal(store, tmp_path, monkeypatch):
    """快照失败 → DICT_SNAPSHOT_FAILED 显式留痕，不阻断取证（不上抛）。"""
    dict_dir = _make_dict_dir(tmp_path)
    monkeypatch.setattr(
        "settle_evidence.config.load_config",
        lambda dotenv=True: type(
            "C", (), {"dict_dir": str(dict_dir), "resolve": staticmethod(lambda p: p)}
        )(),
    )

    def broken(self, encounter_no, version, summary_hash):
        raise OSError("磁盘只读")

    monkeypatch.setattr("settle_evidence.dict.snapshot.DictStore.record_case_snapshot", broken)
    _record_dict_snapshot(store, "ENC-SNAP-01", "本院字典-2026Q1")  # 不上抛
    events = store.query_audit_events(encounter_no="ENC-SNAP-01")
    assert any(e["event_type"] == "DICT_SNAPSHOT_FAILED" for e in events)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
