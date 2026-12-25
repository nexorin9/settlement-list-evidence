"""命令行入口。

现场岗位不开终端，日常用桌面程序；这里的子命令是运维排障与无人值守跑批通道。

T16 运维子命令（与桌面端共用同一套适配层与编排层 ui/wiring.py）：

- ``doctor`` ：配置与凭据自检，缺哪项显式列哪项（按凭据组），--deep 探测端点可达性；
- ``refresh``：字典刷新（refresh_dictionary 五段式），结果打印 + 版本落审计库；
- ``replay`` ：按病例重跑取证（run_case_evidence），幂等键 + 回执复用保证
  **不产生第二份修正申请**。
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Sequence

from .adapters.contract import CaseBundleError
from .adapters.file_drop import load_case_bundle
from .config import CREDENTIAL_GROUPS, load_config
from .evidence.actions import ActionParseError
from .evidence.runtime import DEFAULT_MAX_STEPS, StepLimitExceeded, run_chain
from .reporting import write_verdicts_csv


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="settle_evidence",
        description="结算清单填报取证系统 · 运维排障通道",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="跑一例结算清单取证，产出字段级差异 CSV")
    run.add_argument("--case-dir", required=True, help="投递目录（含首页.xlsx / 收费明细.csv / 住院诊疗过程.txt）")
    run.add_argument("--out", required=True, help="结论 CSV 输出路径")
    run.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS, help="取证步数上限")
    run.add_argument("--quiet", action="store_true", help="只输出结论 CSV 路径")

    doctor = sub.add_parser("doctor", help="配置与连通性自检：缺哪项凭据显式列出")
    doctor.add_argument("--deep", action="store_true", help="追加各 HTTP 端点可达性探测")
    doctor.add_argument("--db", default=None, help="台账库路径（默认取配置）")

    refresh = sub.add_parser("refresh", help="刷新医保编码字典（五段式）并物化")
    refresh.add_argument("--dict-dir", default=None, help="物化目录（默认取配置 data/dict）")
    refresh.add_argument("--db", default=None, help="版本落库的台账库路径（默认取配置；:none 不落库）")

    replay = sub.add_parser("replay", help="按病例重跑取证（不产生第二份修正申请）")
    replay.add_argument("--case-dir", required=True, help="投递目录")
    replay.add_argument("--encounter-no", default=None, help="病例号（缺省取目录里的权威键）")
    replay.add_argument("--actor", default=None, help="操作人（默认 编码员甲）")
    replay.add_argument("--db", default=None, help="台账库路径（默认取配置）")
    return parser


def _cmd_run(args: argparse.Namespace) -> int:
    bundle, warnings = load_case_bundle(args.case_dir)
    result = run_chain(bundle, max_steps=args.max_steps)
    verdicts = list(result.verdicts)
    out_path = write_verdicts_csv(args.out, bundle.encounter_no, verdicts)

    if not args.quiet:
        print(f"病例号：{bundle.encounter_no}")
        print(f"字典版本：{bundle.dict_version}")
        for warning in warnings:
            print(f"[告警] {warning}")
        print(f"取证步数：{len(result.steps)}")
        for step in result.steps:
            summary = step.observation.get("detail") or (
                f"命中 {step.observation.get('命中数', 0)} 段"
            )
            print(f"  第 {step.step_no} 步 · {step.tool} · {summary}")
        if result.skipped:
            print(f"无法判定（缺字段/空值域，不阻断）：{'、'.join(result.skipped)}")
        if not verdicts:
            print("结论：全部确定性规则通过，本例无差异")
        else:
            print(f"结论：共 {len(verdicts)} 条字段级差异")
            for verdict in verdicts:
                print(f"  · {verdict.verdict} · 规则 {verdict.rule_id} · 字段 {verdict.field}")
                print(f"    清单值：{verdict.list_value}")
                print(f"    首页值：{verdict.home_value}")
                for ref in verdict.basis_refs:
                    print(
                        f"    依据：{ref.record_id} 第 {ref.para_no} 段 "
                        f"start_index={ref.start_index} · {ref.quote[:60]}…"
                    )
                if not verdict.basis_refs:
                    print("    依据：条款型结论（依据登记在规则表），未附原文段落")
    print(out_path)
    return 0


# --------------------------------------------------------------------------- T16 运维子命令


def _cmd_doctor(args: argparse.Namespace) -> int:
    """配置与连通性自检：凭据按组报缺，缺哪项列哪项，不静默兜底。"""
    config = load_config()  # 读环境变量 + .env（存在才读）
    print("== settle_evidence doctor ==")
    print(f"台账库：{config.resolve(config.state_db_path)}")
    inbox_path = config.resolve(config.inbox_dir)
    print(f"inbox：{inbox_path}（{'存在' if os.path.isdir(inbox_path) else '不存在'}）")
    print(f"字典物化目录：{config.resolve(config.dict_dir)}")

    missing = config.missing_credentials()
    if missing:
        print(f"[缺配置] {len(missing)} 个凭据组不完整：")
        for group in CREDENTIAL_GROUPS:
            if group in missing:
                print(f"  - {group}：缺 {'、'.join(missing[group])}")
    else:
        print("[凭据] 5 个凭据组全部配置齐全")

    if args.deep:
        print("-- 端点可达性探测 --")
        _probe_endpoints(config)

    if missing:
        print("doctor 结论：缺配置，按上面清单补齐环境变量（见 .env.example）")
        return 1
    print("doctor 结论：配置齐全")
    return 0


def _probe_endpoints(config: object) -> None:
    """各 HTTP 端点可达性：缺配置的组跳过（已在缺项清单里），配置的组短超时探测。"""
    import httpx

    probes = (
        ("EMR 文书分段只读接口", getattr(config, "emr_base_url", None)),
        ("字典注册表只读接口", getattr(config, "code_registry_base_url", None)),
        ("病案修正申请写入接口", getattr(config, "coding_base_url", None)),
        ("模型网关（OpenAI-compatible）", getattr(config, "llm_base_url", None)),
    )
    for name, base_url in probes:
        if not base_url:
            print(f"  - {name}：未配置，跳过探测")
            continue
        try:
            response = httpx.get(str(base_url).rstrip("/") + "/", timeout=5.0)
            print(f"  - {name}：{base_url} → HTTP {response.status_code}（可达）")
        except Exception as exc:  # noqa: BLE001 - 探测失败就是结论之一
            print(f"  - {name}：{base_url} → 不可达（{type(exc).__name__}）")


def _cmd_refresh(args: argparse.Namespace) -> int:
    """字典刷新：refresh_dictionary 五段式；结果打印 + 版本落审计库。"""
    from .dict.refresh import DictionaryRefreshError, refresh_dictionary
    from .state.store import CaseStore

    config = load_config()
    dict_dir = args.dict_dir or config.resolve(config.dict_dir)
    try:
        result = refresh_dictionary(config, dict_dir=dict_dir)
    except DictionaryRefreshError as exc:
        print(f"[{exc.code}] 字典刷新失败：{exc.message}", file=sys.stderr)
        return 2

    print("== settle_evidence refresh ==")
    for domain, outcome in result.domains.items():
        print(f"  - {outcome.message}")
    print(f"刷新结果：{'成功' if result.ok else '部分/全部未刷新（保留旧版本）'}")
    print(f"字典版本：{result.version or '未知（不编造）'}")

    if args.db != ":none":
        # 版本落库：写一条只增不改的审计事件（全局，encounter_no 为空串）。
        db_path = args.db or config.resolve(config.state_db_path)
        store = CaseStore(db_path)
        try:
            store.append_audit_event(
                "",
                "DICT_REFRESH",
                {
                    "version": result.version,
                    "ok": result.ok,
                    "added": result.added,
                    "removed": result.removed,
                    "changed": result.changed,
                    "domains": {
                        name: {"version": outcome.version, "ok": outcome.ok,
                               "kept_previous": outcome.kept_previous}
                        for name, outcome in result.domains.items()
                    },
                },
            )
            print(f"版本已落库：{db_path}（audit_events/DICT_REFRESH）")
        finally:
            store.close()
    return 0 if result.ok else 1


def _cmd_replay(args: argparse.Namespace) -> int:
    """按病例重跑取证：共用 ui/wiring.run_case_evidence；不产生第二份修正申请。"""
    from .state.machine import CaseState, StateMachine
    from .state.store import CaseStore
    from .ui import wiring

    config = load_config()
    db_path = args.db or config.resolve(config.state_db_path)
    store = CaseStore(db_path)
    machine = StateMachine(store)
    actor = args.actor or wiring.DEFAULT_ACTOR

    bundle, _warnings = load_case_bundle(args.case_dir)
    encounter_no = (args.encounter_no or "").strip() or bundle.encounter_no

    print("== settle_evidence replay ==")
    result = wiring.run_case_evidence(
        store, machine, encounter_no, args.case_dir, actor=actor
    )
    case = store.get_case(encounter_no)
    print(f"病例号：{encounter_no}")
    print(f"当前态：{case.state if case else '未登记'}")
    print(f"取证步数：{len(result.steps)}")
    print(f"差异结论（过出处强校验）：{len(result.verdicts)} 条")
    for verdict in result.verdicts:
        print(f"  · 规则 {verdict.rule_id} · 字段 {verdict.field} · {verdict.verdict}")
    if result.skipped:
        print(f"无法判定（不阻断）：{'、'.join(result.skipped)}")

    # 幂等保证：已确认条目若都能复用既有回执，则不再发第二份修正申请。
    confirmed = store.list_verdicts(encounter_no, confirmed_only=True)
    if confirmed:
        receipts = [
            store.find_reusable_receipt(
                encounter_no,
                str(row["rule_id"]),
                str(row["field"]),
                str(row["list_value"]),
                str(row["dict_version"]),
                {"home_value": row["home_value"], "basis_refs": row["basis_refs"]},
            )
            for row in confirmed
        ]
        if all(receipts):
            print(f"已确认 {len(confirmed)} 条均有可复用回执：{receipts[0]}（未产生第二份修正申请）")
        else:
            print(f"已确认 {len(confirmed)} 条中尚有内容变更/未受理条目，重投须走提交通道按幂等键判定")
    if case is not None and CaseState(case.state) in (CaseState.SUBMITTED, CaseState.REJECTED):
        print("终态病例：replay 只刷新结论与出处，不推进状态、不自动提交")
    store.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "doctor":
            return _cmd_doctor(args)
        if args.command == "refresh":
            return _cmd_refresh(args)
        if args.command == "replay":
            return _cmd_replay(args)
    except CaseBundleError as exc:
        print(f"取数失败：{exc}", file=sys.stderr)
        return 2
    except ActionParseError as exc:
        print(f"结构化输出不合约定，停在当前步：{exc}", file=sys.stderr)
        return 3
    except StepLimitExceeded as exc:
        print(f"取证未完成：{exc}", file=sys.stderr)
        return 4
    except Exception as exc:  # noqa: BLE001 - 运维子命令的显式失败通道
        code = getattr(exc, "code", None)
        prefix = f"[{code}] " if code else ""
        print(f"失败：{prefix}{exc}", file=sys.stderr)
        return 5
    parser.error(f"未知命令：{args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
