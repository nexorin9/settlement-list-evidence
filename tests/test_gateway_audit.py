"""T44 测试：可审计调用元数据。

三条断言主线：

1. 每次调用产生且仅产生一条元数据（成功 / 失败 / 重试耗尽都算「一次调用」）；
2. 落盘内容不含 prompt 原文片段（隐私边界：只留 sha256 哈希与段落 id）；
3. request_id 可回指（响应头 X-Request-Id 优先；缺失时本地生成 uuid）。
"""

from __future__ import annotations

import hashlib
import json
import uuid

import httpx
import pytest

from protocol.openai_stub import (
    STUB_API_KEY,
    STUB_BASE_URL,
    STUB_MODEL,
    error_response,
    make_stub_transport,
    ok_verdict_response,
)
from settle_evidence.config import load_config
from settle_evidence.model_gateway import (
    AuditSink,
    ErrorCode,
    GatewayRetryExhausted,
    ListAuditSink,
    OpenAICompatibleGateway,
    hash_prompt,
)

PROMPT = (
    "住院诊疗过程第 3 段记载患者因急性胸痛入院，行冠状动脉造影，"
    "术中发现前降支近段完全闭塞。请判定主诊断选择原则符合性。"
    "（AUDIT-PRIVACY-CANARY-9527：审计落盘不得出现此片段）"
)
CANARY = "AUDIT-PRIVACY-CANARY-9527"
USAGE = {"prompt_tokens": 128, "completion_tokens": 64, "total_tokens": 192}

ENV = {
    "LLM_BASE_URL": STUB_BASE_URL,
    "LLM_API_KEY": STUB_API_KEY,
    "LLM_MODEL": STUB_MODEL,
    "LLM_TIMEOUT": "30",
}


def make_gateway(script, sink: ListAuditSink | None = None):
    transport, state = make_stub_transport(script)
    config = load_config(env=dict(ENV), dotenv=False)
    gateway = OpenAICompatibleGateway(
        config=config,
        transport=transport,
        retry_backoff_base=0.0,
        sleep=lambda _s: None,
        audit_sink=sink if sink is not None else ListAuditSink(),
    )
    return gateway, state


# ---------------------------------------------------------------- 每调用一条

class TestOneEntryPerCall:
    def test_success_produces_exactly_one_entry(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway([ok_verdict_response(usage=USAGE)], sink=sink)
        gateway.complete_structured(PROMPT, para_ids=("para-3", "para-7"))
        assert len(sink.entries) == 1

    def test_entry_fields_complete(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway([ok_verdict_response(usage=USAGE)], sink=sink)
        gateway.complete_structured(PROMPT, para_ids=("para-3",))
        entry = sink.entries[0]
        assert entry.model == STUB_MODEL
        assert entry.base_url_host == "model-gateway.stub.invalid"  # 只留主机名
        assert entry.prompt_sha256 == hashlib.sha256(PROMPT.encode("utf-8")).hexdigest()
        assert entry.para_ids == ("para-3",)  # 段落 id 进审计，原文不进
        assert entry.token_usage == USAGE      # 响应 usage 字段
        assert entry.elapsed_ms >= 0
        assert entry.request_id == "req-stub-0001"
        assert entry.attempts == 1
        assert entry.retried is False
        assert entry.status == "ok"
        assert entry.error_code is None

    def test_missing_usage_recorded_as_none(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway([ok_verdict_response(usage=None)], sink=sink)
        gateway.complete_structured(PROMPT)
        assert sink.entries[0].token_usage is None

    def test_retry_exhausted_still_one_entry_with_attempt_count(self):
        sink = ListAuditSink()
        gateway, state = make_gateway([error_response(500)] * 5, sink=sink)
        with pytest.raises(GatewayRetryExhausted):
            gateway.complete_structured(PROMPT)
        assert state.request_count == 3
        assert len(sink.entries) == 1  # 三次尝试仍只记一条「调用」元数据
        entry = sink.entries[0]
        assert entry.attempts == 3
        assert entry.retried is True
        assert entry.status == "failed"
        assert entry.error_code == ErrorCode.SERVER_ERROR.value

    def test_transport_failure_recorded(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway([httpx.ReadTimeout("read timed out")], sink=sink)
        with pytest.raises(Exception):
            gateway.complete_structured(PROMPT)
        assert len(sink.entries) == 1
        assert sink.entries[0].status == "failed"
        assert sink.entries[0].error_code == ErrorCode.READ_TIMEOUT.value

    def test_no_sink_no_error(self):
        # 未注入 sink：调用照常，不因为审计缺位而报错。
        transport, _state = make_stub_transport([ok_verdict_response()])
        config = load_config(env=dict(ENV), dotenv=False)
        gateway = OpenAICompatibleGateway(
            config=config,
            transport=transport,
            retry_backoff_base=0.0,
            sleep=lambda _s: None,
            audit_sink=None,
        )
        assert gateway.complete_structured(PROMPT).verdict == "一致"


# ---------------------------------------------------------------- 隐私边界

class TestPrivacyBoundary:
    def test_audit_text_contains_no_prompt_fragment(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway([ok_verdict_response(usage=USAGE)], sink=sink)
        gateway.complete_structured(PROMPT)
        entry = sink.entries[0]
        audit_text = entry.to_log_text() + json.dumps(
            entry.to_dict(), ensure_ascii=False
        )
        assert CANARY not in audit_text
        assert "急性胸痛" not in audit_text
        assert PROMPT not in audit_text
        assert "住院诊疗过程" not in audit_text

    def test_prompt_only_as_sha256(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway([ok_verdict_response()], sink=sink)
        gateway.complete_structured(PROMPT)
        entry = sink.entries[0]
        assert entry.prompt_sha256 == hash_prompt(PROMPT)
        # 哈希之外不得有任何 prompt 形态字段。
        assert not hasattr(entry, "prompt")
        assert "prompt" not in entry.to_dict()

    def test_list_sink_implements_audit_sink_protocol(self):
        assert isinstance(ListAuditSink(), AuditSink)


# ---------------------------------------------------------------- request_id 回指

class TestRequestId:
    def test_request_id_from_response_header(self):
        # 替身回 X-Request-Id: req-stub-42 → 审计记同一个，可回指服务端日志。
        sink = ListAuditSink()
        gateway, _state = make_gateway(
            [ok_verdict_response(request_id="req-stub-42")], sink=sink
        )
        gateway.complete_structured(PROMPT)
        assert sink.entries[0].request_id == "req-stub-42"

    def test_request_id_locally_generated_uuid_when_header_missing(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway(
            [ok_verdict_response(request_id=None)], sink=sink
        )
        gateway.complete_structured(PROMPT)
        recorded = sink.entries[0].request_id
        assert recorded  # 非空
        uuid.UUID(recorded)  # 本地生成的是合法 uuid（hex）
        assert len(recorded) == 32

    def test_request_id_injectable_factory(self):
        sink = ListAuditSink()
        gateway, _state = make_gateway(
            [ok_verdict_response(request_id=None)], sink=sink
        )
        gateway.request_id_factory = lambda: "req-fixed-0001"
        gateway.complete_structured(PROMPT)
        assert sink.entries[0].request_id == "req-fixed-0001"
