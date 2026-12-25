"""OpenAI-compatible 协议替身：按契约实现的最小服务端（只进 tests/）。

用 httpx.MockTransport 驱动**真实客户端**（产品代码不改）：解析请求体、
按脚本返回结构化响应 / 5xx / 429 / 4xx / 坏 JSON，并记录请求次数与
最后一次请求内容供断言。

脚本（script）形态：

- list：第 n 次请求取 script[n-1]，越界取最后一项（用于「持续失败」场景）；
- callable(request, attempt) -> Response | BaseException：动态脚本。

列表项可以是：

- `httpx.Response`：直接返回；
- 异常实例（如 `httpx.ConnectError(...)`）：由 transport 抛出；
- callable(request) -> Response：动态生成。

产品默认端点只从环境变量读；本替身地址（https 示例主机）仅存在于测试。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

import httpx

# 替身服务地址：示例主机名，仅测试使用，产品代码不得引用。
STUB_BASE_URL = "https://model-gateway.stub.invalid/v1"

# 替身默认凭据位（测试注入环境变量用）。
STUB_API_KEY = "stub-key-not-real"
STUB_MODEL = "stub-model"


@dataclass
class StubState:
    """替身收到的请求台账：次数、最后一次请求与其请求体。"""

    request_count: int = 0
    last_request: httpx.Request | None = None
    last_body: dict[str, Any] | None = None
    last_headers: dict[str, str] = field(default_factory=dict)


def sample_verdict_payload(rule_id: str = "R13") -> dict[str, Any]:
    """一条合规的字段级差异结论（过 core.schema.validate_verdict）。"""
    return {
        "field": "主要诊断",
        "list_value": "I21000",
        "home_value": "I21000",
        "verdict": "一致",
        "basis_refs": [
            {
                "record_id": "REC-STUB-0001",
                "para_no": 3,
                "start_index": 12,
                "char_len": 12,
                "quote": "急性ST段抬高型心肌梗死",
            }
        ],
        "dict_version": "本院字典-2025Q1",
        "rule_id": rule_id,
    }


def ok_verdict_response(
    payload: dict[str, Any] | None = None,
    *,
    usage: dict[str, Any] | None = None,
    request_id: str | None = "req-stub-0001",
) -> httpx.Response:
    """合规的结构化响应：choices[0].message.content = JSON 字符串。"""
    content = json.dumps(
        sample_verdict_payload() if payload is None else payload, ensure_ascii=False
    )
    body: dict[str, Any] = {
        "choices": [{"message": {"role": "assistant", "content": content}}],
    }
    if usage is not None:
        body["usage"] = usage
    headers = {"X-Request-Id": request_id} if request_id else {}
    return httpx.Response(200, json=body, headers=headers)


def bad_json_response() -> httpx.Response:
    """content 不是合法 JSON 的响应（结构校验失败场景）。"""
    body = {"choices": [{"message": {"role": "assistant", "content": "{坏 JSON"}}]}
    return httpx.Response(200, json=body)


def error_response(status_code: int, message: str = "stub error") -> httpx.Response:
    """非 2xx 响应（5xx / 429 / 4xx 场景）。"""
    return httpx.Response(status_code, json={"error": {"message": message}})


ScriptItem = "httpx.Response | BaseException | Callable[[httpx.Request], httpx.Response]"


def make_stub_transport(
    script: Sequence[Any] | Callable[[httpx.Request, int], Any],
) -> tuple[httpx.MockTransport, StubState]:
    """把脚本包成 httpx.MockTransport；返回 (transport, 状态台账)。

    台账记录每次请求（计数 / 最后一次请求体 / 头），供断言重试次数与
    请求体契约。异常实例会被抛出，模拟连接失败 / 超时。
    """
    state = StubState()

    def handler(request: httpx.Request) -> httpx.Response:
        state.request_count += 1
        state.last_request = request
        state.last_headers = {key.lower(): value for key, value in request.headers.items()}
        try:
            state.last_body = json.loads(request.content.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            state.last_body = None

        if callable(script) and not isinstance(script, (list, tuple)):
            item = script(request, state.request_count)
        elif isinstance(script, (list, tuple)):
            item = script[min(state.request_count - 1, len(script) - 1)]
        else:  # pragma: no cover - 脚本形态错误属测试自身 bug
            raise TypeError(f"无法识别的替身脚本项：{item!r}")

        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(request)
        return item

    return httpx.MockTransport(handler), state


__all__ = [
    "STUB_API_KEY",
    "STUB_BASE_URL",
    "STUB_MODEL",
    "StubState",
    "bad_json_response",
    "error_response",
    "make_stub_transport",
    "ok_verdict_response",
    "sample_verdict_payload",
]
