"""T43 测试：错误码语义与退避重试。

用 httpx.MockTransport 协议替身（tests/protocol/openai_stub.py）计数请求
次数，断言各类错误的重试语义：

- 5xx / 429：指数退避重试 ≤2 次（最多 3 次尝试），耗尽抛 GatewayRetryExhausted；
- 4xx / 结构化校验失败：不重试（1 次尝试）；
- 连接失败 / 读超时：不重试，直接进降级（GatewayTransportError）。

退避间隔注入 0（sleep 替身 + base=0），测试不等真实时间。
"""

from __future__ import annotations

import httpx
import pytest

from protocol.openai_stub import (
    STUB_API_KEY,
    STUB_BASE_URL,
    STUB_MODEL,
    StubState,
    bad_json_response,
    error_response,
    make_stub_transport,
    ok_verdict_response,
    sample_verdict_payload,
)
from settle_evidence.config import load_config
from settle_evidence.core.schema import StructuredOutputError
from settle_evidence.model_gateway import (
    MAX_ATTEMPTS,
    RETRYABLE_CODES,
    ErrorCode,
    GatewayClientError,
    GatewayConfigError,
    GatewayError,
    GatewayRetryExhausted,
    GatewayStructureError,
    GatewayTransportError,
    GatewayUnavailableError,
    OpenAICompatibleGateway,
    classify_http_status,
)

PROMPT = "判定结算清单主诊断是否符合 34 号说明一选择原则（测试 prompt，非真实患者数据）"

ENV = {
    "LLM_BASE_URL": STUB_BASE_URL,
    "LLM_API_KEY": STUB_API_KEY,
    "LLM_MODEL": STUB_MODEL,
    "LLM_TIMEOUT": "30",
}


def make_gateway(
    script,
    *,
    sleep_log: list[float] | None = None,
    **overrides,
) -> tuple[OpenAICompatibleGateway, StubState]:
    """构造走替身的网关；退避 sleep 缺省为 no-op（可传列表记录间隔）。"""
    transport, state = make_stub_transport(script)
    config = load_config(env=dict(ENV), dotenv=False)
    gateway = OpenAICompatibleGateway(
        config=config,
        transport=transport,
        retry_backoff_base=0.0,
        sleep=(sleep_log.append if sleep_log is not None else (lambda _s: None)),
        **overrides,
    )
    return gateway, state


# ---------------------------------------------------------------- 重试次数

class TestRetryCounts:
    """五类错误各自的尝试次数断言（MockTransport 计数请求次数）。"""

    def test_server_error_retries_up_to_three_attempts(self):
        gateway, state = make_gateway([error_response(500)] * 5)
        with pytest.raises(GatewayRetryExhausted) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 3  # 首试 + ≤2 次重试
        assert excinfo.value.attempts == 3
        assert excinfo.value.code == ErrorCode.SERVER_ERROR

    def test_rate_limited_retries_up_to_three_attempts(self):
        gateway, state = make_gateway([error_response(429)] * 5)
        with pytest.raises(GatewayRetryExhausted) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 3
        assert excinfo.value.code == ErrorCode.RATE_LIMITED

    def test_client_error_not_retried(self):
        gateway, state = make_gateway([error_response(400)] * 5)
        with pytest.raises(GatewayClientError) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1  # 4xx 不重试
        assert excinfo.value.code == ErrorCode.CLIENT_ERROR
        assert excinfo.value.status_code == 400

    def test_structure_invalid_not_retried(self):
        # 响应合信封但 content 缺必填字段 → 结构校验失败，不重试、不补默认值。
        gateway, state = make_gateway([ok_verdict_response({"field": "主要诊断"})] * 5)
        with pytest.raises(GatewayStructureError):
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1

    def test_bad_json_content_not_retried(self):
        gateway, state = make_gateway([bad_json_response()] * 5)
        with pytest.raises(GatewayStructureError):
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1

    def test_connect_failed_not_retried(self):
        gateway, state = make_gateway([httpx.ConnectError("connection refused")] * 5)
        with pytest.raises(GatewayTransportError) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1
        assert excinfo.value.code == ErrorCode.CONNECT_FAILED

    def test_connect_timeout_classified_as_connect_failed(self):
        gateway, state = make_gateway([httpx.ConnectTimeout("connect timed out")] * 5)
        with pytest.raises(GatewayTransportError) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1
        assert excinfo.value.code == ErrorCode.CONNECT_FAILED

    def test_read_timeout_not_retried(self):
        gateway, state = make_gateway([httpx.ReadTimeout("read timed out")] * 5)
        with pytest.raises(GatewayTransportError) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1
        assert excinfo.value.code == ErrorCode.READ_TIMEOUT

    def test_retry_then_success_within_budget(self):
        # 前两次 503、第三次成功：退避重投在预算内恢复，不抛错。
        gateway, state = make_gateway(
            [error_response(503), error_response(503), ok_verdict_response()]
        )
        verdict = gateway.complete_structured(PROMPT)
        assert state.request_count == 3
        assert verdict.rule_id == "R13"


# ---------------------------------------------------------------- 退避策略

class TestBackoff:
    def test_backoff_intervals_are_exponential_and_injectable(self):
        sleeps: list[float] = []
        gateway, state = make_gateway(
            [error_response(500)] * 3, sleep_log=sleeps
        )
        gateway.retry_backoff_base = 0.25
        with pytest.raises(GatewayRetryExhausted):
            gateway.complete_structured(PROMPT)
        # base × 2^(已试次数-1)：0.25 → 0.5；最后一次尝试耗尽后不再 sleep。
        assert sleeps == [0.25, 0.5]
        assert state.request_count == MAX_ATTEMPTS

    def test_only_server_error_and_rate_limited_retryable(self):
        assert RETRYABLE_CODES == frozenset(
            {ErrorCode.SERVER_ERROR, ErrorCode.RATE_LIMITED}
        )
        for code in (
            ErrorCode.CONNECT_FAILED,
            ErrorCode.READ_TIMEOUT,
            ErrorCode.CLIENT_ERROR,
            ErrorCode.STRUCTURE_INVALID,
        ):
            assert code not in RETRYABLE_CODES


# ---------------------------------------------------------------- 错误分类

class TestClassification:
    @pytest.mark.parametrize(
        "status,expected",
        [
            (500, ErrorCode.SERVER_ERROR),
            (502, ErrorCode.SERVER_ERROR),
            (503, ErrorCode.SERVER_ERROR),
            (429, ErrorCode.RATE_LIMITED),
            (400, ErrorCode.CLIENT_ERROR),
            (401, ErrorCode.CLIENT_ERROR),
            (404, ErrorCode.CLIENT_ERROR),
            (422, ErrorCode.CLIENT_ERROR),
            (200, None),
            (302, None),
        ],
    )
    def test_classify_http_status(self, status, expected):
        assert classify_http_status(status) == expected

    def test_exception_hierarchy(self):
        # 降级基类覆盖：不可达 / 超时 / 重试耗尽 / 配置缺失都走 GatewayUnavailableError。
        assert issubclass(GatewayTransportError, GatewayUnavailableError)
        assert issubclass(GatewayRetryExhausted, GatewayUnavailableError)
        assert issubclass(GatewayConfigError, GatewayUnavailableError)
        assert issubclass(GatewayUnavailableError, GatewayError)
        assert issubclass(GatewayClientError, GatewayError)
        # 结构校验失败复用 core.schema 的异常语义。
        assert issubclass(GatewayStructureError, StructuredOutputError)
        assert issubclass(GatewayStructureError, GatewayError)
        assert GatewayStructureError.code == ErrorCode.STRUCTURE_INVALID


# ---------------------------------------------------------------- 配置缺失

class TestConfigError:
    def test_missing_all_credentials_raises_explicitly(self):
        config = load_config(env={}, dotenv=False)
        with pytest.raises(GatewayConfigError) as excinfo:
            OpenAICompatibleGateway(config=config)
        assert set(excinfo.value.missing) == {
            "LLM_BASE_URL",
            "LLM_API_KEY",
            "LLM_MODEL",
        }
        assert "LLM_BASE_URL" in str(excinfo.value)

    def test_missing_single_credential_names_it(self):
        config = load_config(
            env={"LLM_API_KEY": STUB_API_KEY, "LLM_MODEL": STUB_MODEL},
            dotenv=False,
        )
        with pytest.raises(GatewayConfigError) as excinfo:
            OpenAICompatibleGateway(config=config)
        assert excinfo.value.missing == ("LLM_BASE_URL",)

    def test_blank_credentials_treated_as_missing(self):
        config = load_config(
            env={
                "LLM_BASE_URL": "   ",
                "LLM_API_KEY": "",
                "LLM_MODEL": STUB_MODEL,
            },
            dotenv=False,
        )
        with pytest.raises(GatewayConfigError):
            OpenAICompatibleGateway(config=config)
