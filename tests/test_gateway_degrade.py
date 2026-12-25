"""T45 测试：不可达降级与人工确认点。

三条断言主线（契约写死于 model_gateway/errors.py docstring）：

1. 模型不可达时「确定性结论仍产出」：用 core.engine.evaluate_rule 跑一条
   不依赖模型的规则，证明网关失败不影响硬校验层（R1–R12 照常）；
2. 语义结论被标「待人工判读」：degrade_label() 固定返回该标签，且
   GatewayUnavailableError 携带错误码分类供界面（T15/T37）判断；
3. 状态未推进（不得偷偷推进）：降级发生后不发多余请求、不写审计之外的
   任何状态——用替身把状态机 / 提交 / 修正申请写入入口全部.spy 住，
   一旦被调用立即失败；并结构性断言网关包不 import 状态层。
"""

from __future__ import annotations

import ast
import pathlib

import httpx
import pytest

from engine_support import make_bundle
from protocol.openai_stub import (
    STUB_API_KEY,
    STUB_BASE_URL,
    STUB_MODEL,
    error_response,
    make_stub_transport,
)
from settle_evidence.config import load_config
from settle_evidence.core.engine import evaluate_rule
from settle_evidence.model_gateway import (
    ErrorCode,
    GatewayConfigError,
    GatewayTransportError,
    GatewayUnavailableError,
    OpenAICompatibleGateway,
    degrade_label,
)

PROMPT = "判定首页与清单主诊断不一致是合法口径差还是抄错（测试 prompt）"

ENV = {
    "LLM_BASE_URL": STUB_BASE_URL,
    "LLM_API_KEY": STUB_API_KEY,
    "LLM_MODEL": STUB_MODEL,
    "LLM_TIMEOUT": "30",
}

GATEWAY_DIR = (
    pathlib.Path(__file__).resolve().parents[1]
    / "src"
    / "settle_evidence"
    / "model_gateway"
)


def make_gateway(script, **overrides) -> tuple[OpenAICompatibleGateway, object]:
    transport, state = make_stub_transport(script)
    config = load_config(env=dict(ENV), dotenv=False)
    gateway = OpenAICompatibleGateway(
        config=config,
        transport=transport,
        retry_backoff_base=0.0,
        sleep=lambda _s: None,
        **overrides,
    )
    return gateway, state


# ---------------------------------------------------------------- 确定性层照常

class TestDeterministicLayerUnaffected:
    def test_rule_engine_still_produces_conclusion_when_gateway_down(self):
        # 先证明网关确实不可达（重试耗尽），再跑确定性规则不受影响。
        gateway, _state = make_gateway([error_response(500)] * 5)
        with pytest.raises(GatewayUnavailableError):
            gateway.complete_structured(PROMPT)

        bundle = make_bundle()
        outcome = evaluate_rule(bundle, "R4")  # 主诊断有且只有一个，不依赖模型
        assert outcome.passed is True
        assert outcome.verdict == "一致"
        assert outcome.rule_id == "R4"

    def test_all_deterministic_rules_run_without_gateway(self):
        # 硬校验层全量跑一遍：网关模块根本不在这条路径上。
        from settle_evidence.core.engine import evaluate_all

        outcomes = evaluate_all(make_bundle())
        assert outcomes  # 有结论产出
        assert all(out.rule_id.startswith("R") for out in outcomes)


# ---------------------------------------------------------------- 降级标记

class TestDegradeLabel:
    def test_degrade_label_fixed_text(self):
        assert degrade_label() == "待人工判读"

    def test_degrade_label_with_error_object(self):
        gateway, _state = make_gateway([httpx.ConnectError("refused")])
        with pytest.raises(GatewayTransportError) as excinfo:
            gateway.complete_structured(PROMPT)
        error = excinfo.value
        assert isinstance(error, GatewayUnavailableError)
        assert error.code == ErrorCode.CONNECT_FAILED
        assert degrade_label(error) == "待人工判读"


# ---------------------------------------------------------------- 不得偷偷推进

def _forbid_state_writes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """把状态机 / 提交 / 修正申请写入入口全部 spy 住：被调用即测试失败。"""
    from settle_evidence.adapters.amendment import AmendmentClient
    from settle_evidence.state import submit as submit_mod
    from settle_evidence.state.machine import StateMachine

    calls: list[str] = []

    def forbid(name: str):
        def _boom(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"降级路径不得触发状态写入：{name} 被调用")

        return _boom

    monkeypatch.setattr(StateMachine, "transition", forbid("StateMachine.transition"))
    monkeypatch.setattr(submit_mod, "submit_case", forbid("submit_case"))
    monkeypatch.setattr(
        AmendmentClient, "submit", forbid("AmendmentClient.submit")
    )
    return calls


class TestNoSilentAdvance:
    def test_unavailable_raises_without_side_effects(self, monkeypatch):
        calls = _forbid_state_writes(monkeypatch)
        sink_entries: list = []

        class RecordingSink:
            def record(self, entry):
                sink_entries.append(entry)

        gateway, state = make_gateway(
            [error_response(503)] * 5, audit_sink=RecordingSink()
        )
        with pytest.raises(GatewayUnavailableError) as excinfo:
            gateway.complete_structured(PROMPT)

        # 重试预算内发满 3 次后停止；降级之后不得再发请求。
        assert state.request_count == 3
        assert excinfo.value.code == ErrorCode.SERVER_ERROR
        # 除审计外无任何状态写入（spy 未被触发；触发会直接 AssertionError）。
        assert calls == []
        # 审计恰好一条（T44 口径），不含原文。
        assert len(sink_entries) == 1
        assert PROMPT not in sink_entries[0].to_log_text()

    def test_config_missing_is_degradable_and_stateless(self, monkeypatch):
        calls = _forbid_state_writes(monkeypatch)
        config = load_config(env={}, dotenv=False)
        with pytest.raises(GatewayUnavailableError):
            OpenAICompatibleGateway(config=config)
        with pytest.raises(GatewayConfigError):
            OpenAICompatibleGateway(config=config)
        assert calls == []

    def test_gateway_package_does_not_import_state_or_adapters(self):
        # 结构性断言：网关包源码（含 docstring 之外的代码）不得 import
        # 状态机 / 提交 / 适配层——「不碰状态机」不是口头契约。
        for source_file in sorted(GATEWAY_DIR.glob("*.py")):
            tree = ast.parse(source_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                else:
                    continue
                for module in modules:
                    parts = module.split(".")
                    assert "state" not in parts, (
                        f"{source_file.name} 不得 import 状态层：{module}"
                    )
                    assert "adapters" not in parts, (
                        f"{source_file.name} 不得 import 适配层：{module}"
                    )
                    assert "ui" not in parts, (
                        f"{source_file.name} 不得 import 界面层：{module}"
                    )
