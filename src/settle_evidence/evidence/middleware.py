"""取证链前钩子 / 后钩子 middleware。

守卫是模型多步跑起来不至于失控的前提（源产品 middleware 机制的融合改写，
spec.md §9 开源对照：HumanInTheLoop → 人工确认门；BaseExecutionPolicy →
取数超时/输出上限；调用审计元数据 → 后钩子）。

**前钩子**（工具调用前）管三件事，拒绝时必须显式说明是哪一条守卫拦的：

1. 只读工具白名单：病历段落检索 / 字典查询 / 收费明细查询 / 规则校验四类之外
   的调用一律拒绝（``TOOL_NOT_READONLY``）；
2. 取数超时：工具执行超出预算（或执行方抛 TimeoutError）→ 按取数超时错误码
   终止该步（``GUARD_TOOL_TIMEOUT``）；
3. 单例段落数上限：同一病例累计检索段落数超上限 → 按上限错误码终止该步
   （``GUARD_PARAGRAPH_LIMIT``）。

**后钩子**（工具调用后）管留痕与人工介入：

1. 每次工具调用写审计元数据（工具 / 入参摘要 / 回填摘要 / 耗时 / 时刻 /
   结果码 / 是否重试）——**只落段落 id 与摘要，不落患者可识别原文**
   （quote 文本不进审计）；
2. 人工确认门改写：提交动作前逐条检查确认标记，缺确认的条目被拦下并给出
   「哪几条未确认」（``CONFIRMATION_GATE``）——模型不得越过确认门推进状态。

钩子拒绝不静默跳过：拒绝原因进入该步记录与审计（由调用方 runtime 落
EvidenceStep.audit_trail 与审计链），结论不得在缺步的情况下宣称完整。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from ..core.models import CaseBundle, EvidenceVerdict
from .tools import READONLY_TOOLS, get_tool

# 守卫错误码（显式区分是哪一条守卫拦的）。
GUARD_TOOL_NOT_READONLY = "TOOL_NOT_READONLY"
GUARD_TOOL_TIMEOUT = "GUARD_TOOL_TIMEOUT"
GUARD_PARAGRAPH_LIMIT = "GUARD_PARAGRAPH_LIMIT"
GUARD_CONFIRMATION_GATE = "CONFIRMATION_GATE"

# 默认预算：取数超时 30 秒（与模型网关单步默认一致）；单例检索段落上限 500。
DEFAULT_TOOL_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_PARAGRAPHS_PER_CASE = 500


class GuardRejection(Exception):
    """守卫拒绝：携带守卫码与可读原因，不静默跳过。"""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"[{code}] {reason}")
        self.code = code
        self.reason = reason


@dataclass
class PreHookConfig:
    """前钩子预算配置（令牌/配置化，不写死在调用点）。"""

    tool_timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS
    max_paragraphs_per_case: int = DEFAULT_MAX_PARAGRAPHS_PER_CASE


@dataclass
class GuardAuditEntry:
    """一次工具调用的审计元数据（后钩子产出，T36/T51 落审计链）。"""

    encounter_no: str
    tool: str
    tool_input_summary: dict[str, Any]
    observation_summary: dict[str, Any]
    elapsed_ms: int
    result_code: str  # OK / GUARD_TOOL_TIMEOUT / TOOL_ERROR ...
    retried: bool = False
    recorded_at: str = ""

    def __post_init__(self) -> None:
        if not self.recorded_at:
            self.recorded_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": "TOOL_CALL_AUDIT",
            "encounter_no": self.encounter_no,
            "tool": self.tool,
            "tool_input_summary": dict(self.tool_input_summary),
            "observation_summary": dict(self.observation_summary),
            "elapsed_ms": self.elapsed_ms,
            "result_code": self.result_code,
            "retried": self.retried,
            "recorded_at": self.recorded_at,
        }


AuditSink = Callable[[dict[str, Any]], None]


def _summarize_input(action_tool: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    """入参摘要：只留可核对的结构信息，不留大段文本。"""
    spec = get_tool(action_tool)
    summary: dict[str, Any] = {"category": spec.category}
    for key in spec.params:
        if key in tool_input:
            value = tool_input[key]
            summary[key] = value if not isinstance(value, str) else value[:60]
    if "_for_rule" in tool_input:
        summary["_for_rule"] = tool_input["_for_rule"]
    return summary


def _summarize_observation(observation: dict[str, Any]) -> dict[str, Any]:
    """回填摘要：**只落段落 id 与计数，不落 quote 原文**（隐私边界）。"""
    summary: dict[str, Any] = {}
    for key in ("候选段落数", "命中数", "总行数", "命中行数", "passed", "verdict", "rule_id"):
        if key in observation:
            summary[key] = observation[key]
    hits = observation.get("命中")
    if isinstance(hits, list):
        summary["hit_paragraph_ids"] = [
            {
                "record_id": hit.get("record_id"),
                "para_no": hit.get("para_no"),
                "start_index": hit.get("start_index"),
                "char_len": hit.get("char_len"),
            }
            for hit in hits[:10]
        ]
    if "无命中原因" in observation:
        summary["无命中原因"] = observation["无命中原因"]
    if "detail" in observation:
        summary["detail"] = str(observation["detail"])[:120]
    if "警告" in observation:
        summary["警告"] = observation["警告"]
    return summary


class PreToolHook:
    """前钩子：白名单 / 取数超时预算 / 单例段落数上限。"""

    def __init__(self, config: PreHookConfig | None = None) -> None:
        self.config = config or PreHookConfig()
        # 单例累计检索段落数：encounter_no → 已检索段落数
        self._searched_paragraphs: dict[str, int] = {}

    def searched_count(self, encounter_no: str) -> int:
        return self._searched_paragraphs.get(encounter_no, 0)

    def check(self, action_tool: str, tool_input: dict[str, Any], case: CaseBundle) -> None:
        """调用前检查；任一守卫拦截即抛 GuardRejection（显式带码与原因）。"""
        # 1. 只读白名单。
        if action_tool not in READONLY_TOOLS:
            raise GuardRejection(
                GUARD_TOOL_NOT_READONLY,
                f"工具 {action_tool} 不在只读白名单 {sorted(READONLY_TOOLS)} 内，拒绝执行",
            )
        # 2. 单例段落数上限（只约束检索类工具：每步最多再检索 top_k 段）。
        if action_tool == "search_records":
            top_k = int(tool_input.get("top_k") or 3)
            current = self.searched_count(case.encounter_no)
            if current + top_k > self.config.max_paragraphs_per_case:
                raise GuardRejection(
                    GUARD_PARAGRAPH_LIMIT,
                    f"单例检索段落数已达上限 {self.config.max_paragraphs_per_case}"
                    f"（已检索 {current}，本步再取 {top_k}），终止该步",
                )
            # 预算通过：先记账（命中数以实际回填为准，这里按 top_k 预占，
            # 后钩子回填真实命中数时校正）。
            self._searched_paragraphs[case.encounter_no] = current + top_k

    def reconcile(self, encounter_no: str, actual_hits: int, reserved: int) -> None:
        """后钩子按真实命中数校正预占的段落预算。"""
        current = self._searched_paragraphs.get(encounter_no, reserved)
        self._searched_paragraphs[encounter_no] = max(current - reserved + actual_hits, 0)

    def enforce_timeout(self, elapsed_seconds: float, action_tool: str) -> None:
        """取数超时守卫：执行耗时超预算 → 按超时错误码终止该步。"""
        if elapsed_seconds > self.config.tool_timeout_seconds:
            raise GuardRejection(
                GUARD_TOOL_TIMEOUT,
                f"工具 {action_tool} 取数超时（{elapsed_seconds:.3f}s > "
                f"预算 {self.config.tool_timeout_seconds}s），终止该步",
            )


class PostToolHook:
    """后钩子：调用审计元数据 + 人工确认门改写。"""

    def __init__(self, audit_sink: AuditSink | None = None) -> None:
        self.audit_sink = audit_sink
        self.audit_entries: list[GuardAuditEntry] = []

    def after_tool(
        self,
        action_tool: str,
        tool_input: dict[str, Any],
        observation: dict[str, Any],
        case: CaseBundle,
        elapsed_ms: int,
        result_code: str = "OK",
        retried: bool = False,
    ) -> GuardAuditEntry:
        """每次工具调用写一条审计元数据（只落段落 id 与摘要，不落患者原文）。"""
        entry = GuardAuditEntry(
            encounter_no=case.encounter_no,
            tool=action_tool,
            tool_input_summary=_summarize_input(action_tool, tool_input),
            observation_summary=_summarize_observation(observation),
            elapsed_ms=elapsed_ms,
            result_code=result_code,
            retried=retried,
        )
        self.audit_entries.append(entry)
        if self.audit_sink is not None:
            self.audit_sink(entry.to_dict())
        return entry

    # ------------------------------------------------------------ 人工确认门

    def confirmation_gate(
        self,
        verdicts: list[EvidenceVerdict],
        confirmed_keys: set[str],
        key_of: Callable[[EvidenceVerdict], str] | None = None,
    ) -> "ConfirmationGateResult":
        """提交动作前逐条检查确认标记：缺确认的条目被拦下并列出「哪几条未确认」。

        模型不得越过确认门推进状态——未勾选条目不进提交集（spec.md §5/§6）。
        """
        resolve = key_of or _default_verdict_key
        unconfirmed = [resolve(v) for v in verdicts if resolve(v) not in confirmed_keys]
        if unconfirmed:
            return ConfirmationGateResult(
                allowed=False,
                unconfirmed=unconfirmed,
                reason=f"人工确认门拦截：{len(unconfirmed)} 条未确认（{('、'.join(unconfirmed[:5]))}）",
            )
        return ConfirmationGateResult(
            allowed=True,
            unconfirmed=[],
            reason=f"全部 {len(verdicts)} 条已确认，放行提交",
        )


@dataclass
class ConfirmationGateResult:
    allowed: bool
    unconfirmed: list[str]
    reason: str


def _default_verdict_key(verdict: EvidenceVerdict) -> str:
    """结论的确认键：rule_id + field（与幂等键同源的可读子集）。"""
    return f"{verdict.rule_id}|{verdict.field}"


class EvidenceMiddleware:
    """前钩子 + 后钩子的链式包装：guarded_run 把一次工具调用包进守卫。"""

    def __init__(
        self,
        pre: PreToolHook | None = None,
        post: PostToolHook | None = None,
    ) -> None:
        self.pre = pre or PreToolHook()
        self.post = post or PostToolHook()

    def guarded_run(
        self,
        action_tool: str,
        tool_input: dict[str, Any],
        case: CaseBundle,
        executor: Callable[[str, dict[str, Any], CaseBundle], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """执行一个工具调用：前钩子 → 执行（计时）→ 后钩子审计。

        守卫拒绝抛 GuardRejection（显式码）；执行方抛 TimeoutError 按取数
        超时守卫处理；其余执行异常记 TOOL_ERROR 审计后原样上抛（不静默）。
        """
        self.pre.check(action_tool, tool_input, case)
        runner = executor or _default_executor
        started = time.monotonic()
        result_code = "OK"
        try:
            observation = runner(action_tool, tool_input, case)
        except TimeoutError as exc:
            result_code = GUARD_TOOL_TIMEOUT
            self.post.after_tool(
                action_tool, tool_input, {"错误": str(exc)}, case,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                result_code=result_code,
            )
            raise GuardRejection(
                GUARD_TOOL_TIMEOUT,
                f"工具 {action_tool} 取数超时：{exc}，终止该步",
            ) from exc
        except Exception:
            result_code = "TOOL_ERROR"
            self.post.after_tool(
                action_tool, tool_input, {}, case,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                result_code=result_code,
            )
            raise
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self.pre.enforce_timeout(elapsed_ms / 1000.0, action_tool)
        if action_tool == "search_records":
            self.pre.reconcile(
                case.encounter_no,
                int(observation.get("命中数") or 0),
                int(tool_input.get("top_k") or 3),
            )
        self.post.after_tool(
            action_tool, tool_input, observation, case,
            elapsed_ms=elapsed_ms, result_code=result_code,
        )
        return observation


def _default_executor(action_tool: str, tool_input: dict[str, Any], case: CaseBundle) -> dict[str, Any]:
    from .tools import run_tool

    return run_tool(action_tool, tool_input, case)


__all__ = [
    "DEFAULT_MAX_PARAGRAPHS_PER_CASE",
    "DEFAULT_TOOL_TIMEOUT_SECONDS",
    "EvidenceMiddleware",
    "GuardAuditEntry",
    "GuardRejection",
    "GUARD_CONFIRMATION_GATE",
    "GUARD_PARAGRAPH_LIMIT",
    "GUARD_TOOL_NOT_READONLY",
    "GUARD_TOOL_TIMEOUT",
    "PostToolHook",
    "PreHookConfig",
    "PreToolHook",
]
