"""取证链前钩子 middleware 回归（T35）。

三条硬断言：白名单外工具被拒、超时被拦、段落数超限被拦。
钩子拒绝必须显式说明是哪一条守卫拦的（错误码），不静默跳过。
"""

from __future__ import annotations

import pytest

from engine_support import make_bundle
from settle_evidence.evidence.middleware import (
    GUARD_PARAGRAPH_LIMIT,
    GUARD_TOOL_NOT_READONLY,
    GUARD_TOOL_TIMEOUT,
    GuardRejection,
    PreHookConfig,
    PreToolHook,
)


def test_whitelist_rejects_non_readonly_tool():
    """白名单外工具被拒：错误码 TOOL_NOT_READONLY，原因带工具名与白名单。"""
    hook = PreToolHook()
    bundle = make_bundle()
    with pytest.raises(GuardRejection) as exc_info:
        hook.check("submit_amendment", {"item": "x"}, bundle)
    assert exc_info.value.code == GUARD_TOOL_NOT_READONLY
    assert "submit_amendment" in exc_info.value.reason
    assert "search_records" in exc_info.value.reason  # 原因里能看到白名单


def test_whitelist_accepts_four_readonly_tools():
    hook = PreToolHook(PreHookConfig(max_paragraphs_per_case=100))
    bundle = make_bundle()
    for tool in ("search_records", "lookup_dictionary", "query_charges", "check_rule"):
        hook.check(tool, {"top_k": 1}, bundle)  # 不抛即通过


def test_timeout_blocked_by_executor():
    """取数超时：执行方抛 TimeoutError → GUARD_TOOL_TIMEOUT 终止该步。"""
    from settle_evidence.evidence.middleware import EvidenceMiddleware

    mw = EvidenceMiddleware()
    bundle = make_bundle()

    def slow_executor(tool, tool_input, case):
        raise TimeoutError("EMR 响应超时")

    with pytest.raises(GuardRejection) as exc_info:
        mw.guarded_run("search_records", {"query_terms": ["x"], "top_k": 3}, bundle, executor=slow_executor)
    assert exc_info.value.code == GUARD_TOOL_TIMEOUT
    assert "超时" in exc_info.value.reason


def test_timeout_enforced_on_elapsed():
    """耗时超预算 → enforce_timeout 按超时错误码拦截。"""
    hook = PreToolHook(PreHookConfig(tool_timeout_seconds=0.05))
    with pytest.raises(GuardRejection) as exc_info:
        hook.enforce_timeout(0.2, "search_records")
    assert exc_info.value.code == GUARD_TOOL_TIMEOUT
    # 预算内不拦
    hook.enforce_timeout(0.01, "search_records")


def test_paragraph_limit_blocked():
    """单例段落数超限：累计检索超上限 → GUARD_PARAGRAPH_LIMIT 终止该步。"""
    hook = PreToolHook(PreHookConfig(max_paragraphs_per_case=5))
    bundle = make_bundle()
    hook.check("search_records", {"top_k": 3}, bundle)  # 预占 3
    with pytest.raises(GuardRejection) as exc_info:
        hook.check("search_records", {"top_k": 3}, bundle)  # 3+3 > 5
    assert exc_info.value.code == GUARD_PARAGRAPH_LIMIT
    assert "上限" in exc_info.value.reason
    # 校正：真实命中少于预占时释放预算
    hook.reconcile(bundle.encounter_no, actual_hits=1, reserved=3)
    assert hook.searched_count(bundle.encounter_no) == 1
    hook.check("search_records", {"top_k": 3}, bundle)  # 1+3 ≤ 5 通过


def test_rejection_reason_not_silent():
    """拒绝原因显式：GuardRejection 携带 code + reason， str() 可见。"""
    hook = PreToolHook()
    with pytest.raises(GuardRejection) as exc_info:
        hook.check("delete_everything", {}, make_bundle())
    message = str(exc_info.value)
    assert GUARD_TOOL_NOT_READONLY in message
    assert "拒绝执行" in message


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
