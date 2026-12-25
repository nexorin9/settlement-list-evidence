"""T16 回归：托盘常驻 + inbox 监听 + 运维子命令（doctor / refresh / replay）。

三条主断言（任务书）：
1. inbox 投递后待办数增加：tmp inbox 放一例 case_001 形态目录 → 扫描 →
   store 病例数 +1 + 托盘数值刷新（菜单动作信号接真实行为）；
2. doctor 缺配置时给出具体缺哪项：空环境 → 输出含 EMR_API_TOKEN 等缺项清单，
   退出码 1（缺配置即失败，清单显式）；
3. replay 重跑不产生第二份修正申请：替身 client 计数——提交一次后
   replay + 再提交 → POST 受理仍 1 次、回执号复用。

另断言：inbox 监听失败（目录不存在）显式提示不静默；refresh 结果打印 +
版本落库（audit_events/DICT_REFRESH）。
"""

from __future__ import annotations

import json
import os
import shutil

# 离屏平台必须在 QApplication 创建前设定（CI 无图形环境）。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

import httpx
from PySide6.QtWidgets import QApplication

from settle_evidence.adapters.code_registry import RegistryFetchResult
from settle_evidence.adapters.contract import CaseBundleError
from settle_evidence.cli import main
from settle_evidence.config import CREDENTIAL_GROUPS, _ENV_KEYS
from settle_evidence.dict.refresh import RefreshResult, DomainOutcome
from settle_evidence.state.machine import CaseState, StateMachine
from settle_evidence.state.store import CaseStore
from settle_evidence.ui import theme, wiring
from settle_evidence.ui.desktop import build_desktop
from settle_evidence.ui.tray import TrayController
from settle_evidence.ui.workspace import InboxWatcher

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
KEY = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"


@pytest.fixture(scope="module")
def app() -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    theme.apply_theme(application)
    return application


@pytest.fixture()
def desktop(app, tmp_path):
    """装配桌面会话：tmp 台账库 + tmp inbox（空）。"""
    store = CaseStore(str(tmp_path / "state.db"))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    session = build_desktop(
        app=app, store=store, inbox_dir=str(inbox)
    )
    yield session, store, tmp_path
    session.window.close()
    session.window.deleteLater()
    store.close()


def _stub_posts_client(posts: list, receipt: str = "REC-REPLAY-1"):
    from settle_evidence.adapters.amendment import AmendmentClient
    from settle_evidence.config import AppConfig

    def handler(request: httpx.Request) -> httpx.Response:
        posts.append(request)
        return httpx.Response(
            200, json={"status": "accepted", "receipt_no": receipt, "message": "已受理"}
        )

    config = AppConfig(coding_base_url="http://stub.local", coding_api_token="stub-token")
    return AmendmentClient(
        config=config, transport=httpx.MockTransport(handler), retry_backoff_base=0
    )


# ---------------------------------------------------------------- 断言 1：inbox 投递 → 待办 +1


def test_inbox_drop_increases_todo_and_tray_counts(desktop):
    session, store, tmp_path = desktop
    tray: TrayController = session.tray

    # 启动扫描：空 inbox → 待办 0
    assert store.list_cases() == []
    assert "待办 0" in tray.toolTip()

    # 投递一例 case_001 形态目录
    shutil.copytree(CASE_DIR, tmp_path / "inbox" / "case_001")

    # 菜单动作「立即扫描 inbox」接真实行为：扫描入待办 + 托盘数值刷新
    tray.scan_inbox_requested.emit()
    assert len(store.list_cases()) == 1
    case = store.get_case(KEY)
    assert case.state == CaseState.PENDING_EVIDENCE.value
    assert "待办 1" in tray.toolTip()
    assert "待办 1" in session.window.status_label.text()
    # 主窗病例列表同步出现该例
    titles = [row["title"] for row in session.window.case_model.rows()]
    assert KEY in titles

    # 菜单其余动作也接真实行为
    tray.open_main_window_requested.emit()
    assert session.window.isVisible()
    tray.refresh_dict_requested.emit()
    assert "字典" in session.workspace.last_toast  # 无凭据 → 显式「本次未刷新」
    fired: list[str] = []
    tray.quit_requested.connect(lambda: fired.append("quit"))
    tray.quit_requested.emit()
    assert fired == ["quit"]


def test_inbox_scan_registers_warnings_and_rejects_bad_dir(desktop):
    session, store, tmp_path = desktop
    bad = tmp_path / "inbox" / "bad_case"
    bad.mkdir()
    (bad / "首页.xlsx").write_text("not a workbook", encoding="utf-8")
    summary = session.workspace.scan_inbox()
    assert summary is not None
    assert summary.registered == []
    assert summary.rejected and summary.rejected[0][1]  # 拒收带错误码
    assert "拒收" in session.workspace.last_toast


# ---------------------------------------------------------------- inbox 监听失败显式提示


def test_inbox_watcher_failure_is_explicit(app, tmp_path):
    """目录不存在 → start() 失败 + watch_failed 信号（不静默）。"""
    missing = str(tmp_path / "no_such_inbox")
    watcher = InboxWatcher(missing)
    messages: list[str] = []
    watcher.watch_failed.connect(messages.append)
    assert watcher.start() is False
    assert messages and "不存在" in messages[0]


def test_desktop_with_missing_inbox_notifies(app, tmp_path):
    """启动时会话级提示：inbox 不存在 → toast + 状态栏标记 + watch_errors。"""
    from settle_evidence.ui.desktop import build_desktop as build

    store = CaseStore(str(tmp_path / "state.db"))
    session = build(app=app, store=store, inbox_dir=str(tmp_path / "gone"))
    try:
        assert session.watch_errors, "监听失败必须留显式记录"
        assert "inbox" in session.workspace.last_toast
        assert "inbox 不可用" in session.window.status_label.text()
    finally:
        session.window.close()
        session.window.deleteLater()
        store.close()


# ---------------------------------------------------------------- 断言 2：doctor 缺哪项列哪项


def _clear_credential_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_doctor_lists_specific_missing_items(app, monkeypatch, tmp_path, capsys):
    """空环境 → 退出码 1 + 按组列出具体缺项（含 EMR_API_TOKEN 等）。"""
    _clear_credential_env(monkeypatch)
    monkeypatch.chdir(tmp_path)  # 无 .env，纯环境自检
    exit_code = main(["doctor"])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "EMR_API_TOKEN" in out
    assert "HIS_DB_PASSWORD" in out
    assert "CODE_REGISTRY_TOKEN" in out
    assert "CODING_API_TOKEN" in out
    assert "LLM_API_KEY" in out
    for group in CREDENTIAL_GROUPS:
        assert group in out


def test_doctor_partial_missing_lists_only_gaps(app, monkeypatch, tmp_path, capsys):
    """部分配置 → 只报缺的组，配齐的组不出现在缺项清单。"""
    _clear_credential_env(monkeypatch)
    monkeypatch.setenv("EMR_BASE_URL", "http://emr.local")
    monkeypatch.setenv("EMR_API_TOKEN", "t")
    monkeypatch.chdir(tmp_path)
    exit_code = main(["doctor"])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "EMR 文书分段只读接口" not in out.split("[缺配置]")[1]
    assert "HIS 只读 SQL 视图" in out


def test_doctor_all_configured_exits_zero(app, monkeypatch, tmp_path, capsys):
    """全配齐 → 退出码 0（不做 --deep 网络探测）。"""
    _clear_credential_env(monkeypatch)
    for key in _ENV_KEYS:
        monkeypatch.setenv(key, "x")
    monkeypatch.setenv("LLM_TIMEOUT", "30")
    monkeypatch.chdir(tmp_path)
    exit_code = main(["doctor"])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "全部配置齐全" in out


# ---------------------------------------------------------------- refresh：结果打印 + 版本落库


def _stub_refresh_result(version: str = "本院字典-2025Q4") -> RefreshResult:
    domains = {
        domain: DomainOutcome(
            domain=domain,
            ok=True,
            version=version,
            version_known=True,
            revision=1,
            summary_hash="h" * 16,
            written=True,
            message=f"域 {domain} 已刷新：版本 {version}，revision 1，条目 2 条",
        )
        for domain in ("icd10", "icd9cm3")
    }
    return RefreshResult(ok=True, version=version, revision=1, domains=domains)


def test_refresh_cli_prints_and_persists_version(app, monkeypatch, tmp_path, capsys):
    """refresh 子命令：结果打印 + 版本落库（audit_events/DICT_REFRESH）。"""
    import settle_evidence.dict.refresh as refresh_mod

    monkeypatch.setattr(refresh_mod, "refresh_dictionary", lambda *a, **k: _stub_refresh_result())
    db_path = str(tmp_path / "state.db")
    exit_code = main(["refresh", "--dict-dir", str(tmp_path / "dict"), "--db", db_path])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "本院字典-2025Q4" in out
    assert "已刷新" in out

    store = CaseStore(db_path)
    try:
        events = store.query_audit_events(event_type="DICT_REFRESH")
        assert len(events) == 1
        assert events[0]["payload"]["version"] == "本院字典-2025Q4"
        assert events[0]["payload"]["ok"] is True
    finally:
        store.close()


def test_refresh_cli_without_credentials_reports_kept_previous(app, monkeypatch, tmp_path, capsys):
    """无注册表凭据 → 真实适配器路径：本次未刷新（保留旧版本），退出码 1。"""
    _clear_credential_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    exit_code = main(["refresh", "--dict-dir", str(tmp_path / "dict"), "--db", ":none"])
    out = capsys.readouterr().out
    assert exit_code == 1
    assert "未刷新" in out


# ---------------------------------------------------------------- 断言 3：replay 不产生第二份修正申请


def test_replay_does_not_create_second_amendment(app, tmp_path, capsys):
    """提交一次 → replay + 再提交 → POST 受理仍 1 次、回执号复用。"""
    db_path = str(tmp_path / "state.db")
    store = CaseStore(db_path)
    machine = StateMachine(store)
    try:
        # 取证 → 全部确认 → 提交（替身 client 计数）
        wiring.run_case_evidence(store, machine, "", CASE_DIR)
        for row in store.list_verdicts(KEY):
            store.confirm_verdict(row["id"], wiring.DEFAULT_ACTOR)
        posts: list = []
        client = _stub_posts_client(posts)
        outcome = wiring.submit_with_receipt_reuse(store, machine, KEY, client=client)
        assert outcome.ok and outcome.receipt_no == "REC-REPLAY-1"
        assert len(posts) == 1
        assert store.get_case(KEY).state == CaseState.SUBMITTED.value
        verdict_rows_before = len(store.list_verdicts(KEY))

        # CLI replay：重跑取证（终态不推进、结论去重）
        exit_code = main(
            ["replay", "--case-dir", CASE_DIR, "--encounter-no", KEY, "--db", db_path]
        )
        out = capsys.readouterr().out
        assert exit_code == 0
        assert "未产生第二份修正申请" in out
        assert len(store.list_verdicts(KEY)) == verdict_rows_before  # 去重不重复落行

        # 再提交：幂等键 + find_reusable_receipt → 复用回执，POST 仍 1 次
        outcome2 = wiring.submit_with_receipt_reuse(store, machine, KEY, client=client)
        assert outcome2.ok and outcome2.reused is True
        assert outcome2.receipt_no == "REC-REPLAY-1"
        assert len(posts) == 1, "replay 后不得产生第二份修正申请"
    finally:
        store.close()


def test_replay_cli_pending_case_runs_chain(app, tmp_path, capsys):
    """待取证例 replay：跑完整链路并推进到待确认（共用编排层）。"""
    db_path = str(tmp_path / "state.db")
    store = CaseStore(db_path)
    try:
        exit_code = main(
            ["replay", "--case-dir", CASE_DIR, "--db", db_path, "--actor", "编码员乙"]
        )
        out = capsys.readouterr().out
        assert exit_code == 0
        assert KEY in out
        case = store.get_case(KEY)
        assert case is not None and case.state == CaseState.PENDING_CONFIRMATION.value
        assert len(store.list_verdicts(KEY)) >= 3
        # 未确认 → 无回执复用提示（提交仍走确认门）
        assert "可复用回执" not in out
    finally:
        store.close()
