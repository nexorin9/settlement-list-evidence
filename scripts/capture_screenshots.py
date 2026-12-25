"""T58 真实运行截图采集：离屏真渲染（QT_QPA_PLATFORM=offscreen），不是设计稿。

采集内容（全部落 docs/screenshots/）：

- 主屏满数据 × 三档宽度（1600×1000 / 1280×800 / 1024×768）：
  case_001 真实取证（3 条差异过出处强校验）后的病例列表 + 取证链 + 差异表；
- 空态：inbox 无病例 → 下一步行动入口（打开 inbox 目录）；
- 错态：残缺病例（缺 收费明细.csv）取证失败 → 错误码 + DEGRADE_MATRIX 提示 + 重试；
- 加载态：取证链加载面板 + 进度「第 N/M 步 · 工具」（与取证进度路径同一组件）；
- 出处高亮对话框（附加）：差异行出处点开 → 原文段落 + start_index 区间高亮。

前置门禁（T58 STEP 1）：金标准夹具自检 + 确定性引擎回归必须全绿，否则不出图。
命令与时间戳记入轮次根 logs/task58-capture.log。

用法：python scripts/capture_screenshots.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("UI_REDUCED_MOTION", "1")  # 截图用减少动效档，渲染确定

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "src"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

SHOT_DIR = os.path.join(ROOT, "docs", "screenshots")
LOG_DIR = os.path.normpath(os.path.join(ROOT, "..", "logs"))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")

_log_lines: list[str] = []


def log(message: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}"
    _log_lines.append(line)
    print(line)


def write_log() -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, "task58-capture.log"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(_log_lines) + "\n")


def gate_check() -> None:
    """T58 STEP 1：金标准 + 引擎回归全绿才出图。"""
    log("前置门禁：python tools/gold_fixture.py")
    result = subprocess.run(
        [sys.executable, "tools/gold_fixture.py"], cwd=ROOT, capture_output=True, text=True
        , encoding="utf-8", errors="replace"
    )
    log(result.stdout.strip().splitlines()[-1] if result.stdout else result.stderr.strip())
    if result.returncode != 0:
        raise SystemExit("金标准夹具自检未通过，拒绝出图（T58 STEP 1）")

    log("前置门禁：pytest 金标准 + 引擎回归")
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest",
            "tests/test_gold_fixture.py", "tests/test_gold_semantic.py",
            "tests/test_gold_negative.py", "tests/test_eval_gold.py",
            "tests/test_gold_matrix.py", "tests/test_engine_r1_r4.py",
            "tests/test_engine_r5_r7.py", "tests/test_engine_r8_r10.py",
            "tests/test_engine_r11_r12.py", "tests/test_engine_boundaries.py",
            "-q", "--tb=no",
        ],
        cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    tail = [line for line in result.stdout.splitlines() if "passed" in line or "failed" in line]
    log(tail[-1] if tail else result.stdout.strip()[-200:])
    if result.returncode != 0:
        raise SystemExit("金标准/引擎回归未全绿，拒绝出图（T58 STEP 1）")


def capture(app, window, path: str, width: int, height: int) -> None:
    window.resize(width, height)
    window.show()
    for _ in range(5):
        app.processEvents()
    window.grab().save(path)
    log(f"截图：{os.path.relpath(path, ROOT)}（{width}×{height}）")


def build_session(inbox_dir: str, tmp_root: str, store_name: str = "state.db"):
    from settle_evidence.state.store import CaseStore
    from settle_evidence.ui.desktop import build_desktop

    # 每个会话独立台账库：会话间不串状态（错态/空态截图各自干净）。
    store = CaseStore(os.path.join(tmp_root, store_name))
    session = build_desktop(store=store, inbox_dir=inbox_dir)
    return session


def main() -> int:
    gate_check()
    os.makedirs(SHOT_DIR, exist_ok=True)
    tmp_root = tempfile.mkdtemp(prefix="settle-evidence-shots-")

    try:
        # ---------------- 主屏满数据 × 三档宽度
        inbox_full = os.path.join(tmp_root, "inbox-full")
        os.makedirs(inbox_full)
        shutil.copytree(CASE_DIR, os.path.join(inbox_full, "case_001"))

        session = build_session(inbox_full, tmp_root)
        app = session.app
        workspace = session.workspace
        window = session.window

        summary = workspace.scan_inbox()
        log(f"scan_inbox：{summary}")
        cases = session.store.list_cases()
        assert cases, "inbox 扫描后应有 1 例"
        encounter = cases[0].encounter_no
        workspace.select_case(encounter)
        workspace.start_evidence_selected()  # 同步取证：3 条差异过出处强校验
        app.processEvents()
        verdicts = session.store.list_verdicts(encounter)
        log(f"取证完成：{len(verdicts)} 条结论落库（{encounter}）")
        assert len(verdicts) >= 3, "case_001 应产出 ≥3 条差异"

        for width, height in ((1600, 1000), (1280, 800), (1024, 768)):
            capture(
                app, window,
                os.path.join(SHOT_DIR, f"main-full-data-{width}x{height}.png"),
                width, height,
            )

        # ---------------- 出处高亮对话框（附加：核心可见价值）
        from settle_evidence.ui.source_view import SourceQuoteDialog

        rows = window.verdict_model.page_rows()
        refs_payload = rows[0].get("basis_refs") or []
        records_text = open(
            os.path.join(CASE_DIR, "住院诊疗过程.txt"), encoding="utf-8"
        ).read()
        dialog = SourceQuoteDialog(records_text, refs_payload, parent=window)
        dialog.resize(900, 600)
        dialog.show()
        for _ in range(5):
            app.processEvents()
        dialog.grab().save(os.path.join(SHOT_DIR, "source-quote-highlight.png"))
        log("截图：docs/screenshots/source-quote-highlight.png（900×600 出处高亮）")
        dialog.close()
        dialog.deleteLater()

        # ---------------- 空态（独立台账 + 空 inbox）
        os.makedirs(os.path.join(tmp_root, "inbox-empty"), exist_ok=True)
        empty_session = build_session(
            os.path.join(tmp_root, "inbox-empty"), tmp_root, store_name="state-empty.db"
        )
        empty_session.workspace.scan_inbox()
        empty_session.app.processEvents()
        capture(
            empty_session.app, empty_session.window,
            os.path.join(SHOT_DIR, "empty-state.png"), 1280, 800,
        )
        empty_session.window.close()

        # ---------------- 错态（真实失败路径：扫描登记后病例目录被移走，
        # 取证时 load_case_bundle 显式失败 → _show_evidence_error 渲染错态。
        # 错误码与提示文本走 wiring.describe_error → DEGRADE_MATRIX.ui_hint，
        # 不是注入的假状态。）
        inbox_bad = os.path.join(tmp_root, "inbox-bad")
        os.makedirs(inbox_bad)
        bad_case = os.path.join(inbox_bad, "case-race")
        shutil.copytree(CASE_DIR, bad_case)
        bad_session = build_session(inbox_bad, tmp_root, store_name="state-bad.db")
        bad_session.workspace.scan_inbox()  # 登记 case-race（待取证）
        bad_cases = bad_session.store.list_cases()
        assert bad_cases, "case-race 应已登记"
        bad_session.workspace.select_case(bad_cases[0].encounter_no)
        shutil.rmtree(bad_case)  # 模拟真实竞态：目录在取证前被移走
        bad_session.workspace.start_evidence_selected()  # → 真实取证失败 → 错态
        bad_session.app.processEvents()
        capture(
            bad_session.app, bad_session.window,
            os.path.join(SHOT_DIR, "error-state.png"), 1280, 800,
        )
        bad_session.window.close()

        # ---------------- 加载态（与取证进度路径同一组件）
        from settle_evidence.evidence.runtime import DEFAULT_MAX_STEPS
        from settle_evidence.ui.main_window import STATE_LOADING

        window.set_pane_state("chain", STATE_LOADING)
        panel = window.chain_pane.loading_panel
        panel.desc_label.setText(f"正在取证 第 3/{DEFAULT_MAX_STEPS} 步 · check_rule")
        panel.progress.setRange(0, DEFAULT_MAX_STEPS)
        panel.progress.setValue(3)
        app.processEvents()
        capture(app, window, os.path.join(SHOT_DIR, "loading-state.png"), 1280, 800)

        # 恢复满数据态（最终窗口状态与首图一致）：重选病例按数据重置窗格。
        workspace.select_case(encounter)
        app.processEvents()
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        write_log()

    log("截图采集完成：docs/screenshots/ 共 "
        f"{len([n for n in os.listdir(SHOT_DIR) if n.endswith('.png')])} 张 PNG")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
