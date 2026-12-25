"""T46 测试：OpenAI-compatible 协议兼容性（替身驱动真实客户端）。

覆盖：

1. 结构化输出正常路径：请求体契约（model / messages / temperature /
   response_format.json_schema）+ 响应解析成 EvidenceVerdict；
2. 六类场景各一断言：正常 / 5xx 重试 / 429 重试 / 4xx 不重试 /
   结构化校验失败 / 超时；
3. 「替身不进产品」自检：产品源码（docstring 之外）无 localhost /
   127.0.0.1 / MockTransport / stub 字样，默认端点只从环境变量读；
4. 超时分离：connect_timeout 与 read_timeout 独立配置、可覆盖。
"""

from __future__ import annotations

import ast
import dataclasses
import pathlib

import httpx
import pytest

from protocol.openai_stub import (
    STUB_API_KEY,
    STUB_BASE_URL,
    STUB_MODEL,
    bad_json_response,
    error_response,
    make_stub_transport,
    ok_verdict_response,
    sample_verdict_payload,
)
from settle_evidence.config import load_config
from settle_evidence.core.models import EvidenceVerdict
from settle_evidence.core.schema import REQUIRED_FIELDS, VERDICT_VALUES
from settle_evidence.model_gateway import (
    CHAT_COMPLETIONS_PATH,
    VERDICT_SCHEMA_NAME,
    ErrorCode,
    GatewayClientError,
    GatewayConfigError,
    GatewayStructureError,
    GatewayTransportError,
    ModelGatewayProtocol,
    OpenAICompatibleGateway,
    build_verdict_schema,
)

PROMPT = "判定结算清单主诊断是否符合 34 号说明一选择原则（测试 prompt）"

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


def make_gateway(script, **overrides):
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


# ---------------------------------------------------------------- 正常路径

class TestStructuredHappyPath:
    def test_request_body_contract(self):
        gateway, state = make_gateway([ok_verdict_response(usage={"total_tokens": 7})])
        gateway.complete_structured(PROMPT)
        body = state.last_body
        assert body is not None
        assert body["model"] == STUB_MODEL
        assert body["messages"] == [{"role": "user", "content": PROMPT}]
        assert body["temperature"] == 0.0
        response_format = body["response_format"]
        assert response_format["type"] == "json_schema"
        json_schema = response_format["json_schema"]
        assert json_schema["name"] == VERDICT_SCHEMA_NAME
        assert json_schema["schema"] == build_verdict_schema()

    def test_request_url_and_auth_header(self):
        gateway, state = make_gateway([ok_verdict_response()])
        gateway.complete_structured(PROMPT)
        assert state.last_request.url.path == "/v1" + CHAT_COMPLETIONS_PATH
        assert state.last_headers["authorization"] == f"Bearer {STUB_API_KEY}"

    def test_verdict_schema_derived_from_core_contract(self):
        schema = build_verdict_schema()
        assert schema["required"] == list(REQUIRED_FIELDS)
        assert schema["properties"]["verdict"]["enum"] == list(VERDICT_VALUES)
        ref_props = schema["properties"]["basis_refs"]["items"]["properties"]
        assert set(ref_props) == {"record_id", "para_no", "start_index", "char_len", "quote"}

    def test_response_parsed_into_evidence_verdict(self):
        payload = sample_verdict_payload(rule_id="R14")
        gateway, _state = make_gateway([ok_verdict_response(payload)])
        verdict = gateway.complete_structured(PROMPT)
        assert isinstance(verdict, EvidenceVerdict)
        assert verdict.field == "主要诊断"
        assert verdict.rule_id == "R14"
        assert verdict.verdict == "一致"
        assert verdict.basis_refs[0].para_no == 3
        assert verdict.basis_refs[0].quote == "急性ST段抬高型心肌梗死"

    def test_gateway_implements_protocol(self):
        gateway, _state = make_gateway([ok_verdict_response()])
        assert isinstance(gateway, ModelGatewayProtocol)

    def test_custom_schema_passthrough(self):
        gateway, state = make_gateway([ok_verdict_response()])
        custom = {"type": "object", "properties": {"x": {"type": "string"}}}
        gateway.complete_structured(PROMPT, custom)
        assert state.last_body["response_format"]["json_schema"]["schema"] == custom


# ---------------------------------------------------------------- 六类场景

class TestSixScenarios:
    def test_ok_one_request(self):
        gateway, state = make_gateway([ok_verdict_response()])
        gateway.complete_structured(PROMPT)
        assert state.request_count == 1

    def test_server_error_retries_three(self):
        gateway, state = make_gateway([error_response(500)] * 5)
        with pytest.raises(Exception) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 3
        assert excinfo.value.code == ErrorCode.SERVER_ERROR

    def test_rate_limited_retries_three(self):
        gateway, state = make_gateway([error_response(429)] * 5)
        with pytest.raises(Exception) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 3
        assert excinfo.value.code == ErrorCode.RATE_LIMITED

    def test_client_error_one_request(self):
        gateway, state = make_gateway([error_response(401)] * 5)
        with pytest.raises(GatewayClientError):
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1

    def test_structure_invalid_one_request(self):
        gateway, state = make_gateway([bad_json_response()] * 5)
        with pytest.raises(GatewayStructureError):
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1

    def test_timeout_one_request(self):
        gateway, state = make_gateway([httpx.ReadTimeout("read timed out")] * 5)
        with pytest.raises(GatewayTransportError) as excinfo:
            gateway.complete_structured(PROMPT)
        assert state.request_count == 1
        assert excinfo.value.code == ErrorCode.READ_TIMEOUT


# ---------------------------------------------------------------- 替身不进产品

def _code_tokens(source_file: pathlib.Path) -> set[str]:
    """收集源码中 docstring 之外的全部字符串常量与标识符（小写）。"""
    tree = ast.parse(source_file.read_text(encoding="utf-8"))
    docstring_nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                docstring_nodes.add(id(body[0]))
    tokens: set[str] = set()
    for node in ast.walk(tree):
        if id(node) in docstring_nodes:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            tokens.add(node.value.lower())
        elif isinstance(node, ast.Name):
            tokens.add(node.id.lower())
        elif isinstance(node, ast.Attribute):
            tokens.add(node.attr.lower())
    return tokens


class TestStubNotInProduct:
    @pytest.mark.parametrize("forbidden", ["localhost", "127.0.0.1", "mocktransport", "stub"])
    def test_no_stub_endpoints_in_product_code(self, forbidden):
        source_files = sorted(GATEWAY_DIR.glob("*.py"))
        assert source_files  # 自检对象存在
        for source_file in source_files:
            tokens = _code_tokens(source_file)
            joined = "\n".join(tokens)
            assert forbidden not in joined, (
                f"{source_file.name} 的产品代码（docstring 之外）不得出现 {forbidden!r}"
            )

    def test_no_default_endpoint_field(self):
        # 客户端没有写死的 base_url 字段：默认端点只能来自注入的 config（环境变量）。
        field_names = {f.name for f in dataclasses.fields(OpenAICompatibleGateway)}
        assert "base_url" not in field_names

    def test_empty_env_raises_config_error_not_default(self):
        config = load_config(env={}, dotenv=False)
        with pytest.raises(GatewayConfigError):
            OpenAICompatibleGateway(config=config)

    def test_endpoint_taken_only_from_config(self):
        gateway, _state = make_gateway([ok_verdict_response()])
        assert gateway.base_url == STUB_BASE_URL.rstrip("/")
        assert gateway.model == STUB_MODEL


# ---------------------------------------------------------------- 超时分离

class TestTimeoutSeparation:
    def test_defaults_from_config_llm_timeout(self):
        config = load_config(
            env={**ENV, "LLM_TIMEOUT": "12.5"}, dotenv=False
        )
        gateway = OpenAICompatibleGateway(config=config)
        assert gateway.connect_timeout == 12.5
        assert gateway.read_timeout == 12.5

    def test_constructor_overrides_are_independent(self):
        gateway, _state = make_gateway(
            [ok_verdict_response()],
            connect_timeout=2.0,
            read_timeout=9.0,
        )
        assert gateway.connect_timeout == 2.0
        assert gateway.read_timeout == 9.0
        http_timeout = gateway._http().timeout
        assert http_timeout.connect == 2.0
        assert http_timeout.read == 9.0

    def test_default_step_timeout_is_30s(self):
        config = load_config(env=dict(ENV), dotenv=False)
        gateway = OpenAICompatibleGateway(config=config)
        assert config.llm_timeout == 30.0
        assert gateway.connect_timeout == 30.0
        assert gateway.read_timeout == 30.0
