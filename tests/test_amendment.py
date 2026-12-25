"""T7 修正申请写入客户端测试（httpx.MockTransport 本地协议替身）。

四条断言对应任务书：
1. 首次提交产出回执号（含 Authorization / Idempotency-Key 头校验）；
2. 重复提交回执号不变（服务端同键只受理一次）；
3. 退避重投后服务端仍只产生一份申请（替身按键计数 POST 次数与受理次数）；
4. 4xx 不重试（尝试次数 = 1）。

替身只进 tests/：本轮院内端点不可实连，正式协议约定见 docs/amendment-api.md。
"""

from __future__ import annotations

import httpx
import pytest

from settle_evidence.adapters.amendment import (
    AMENDMENT_ENDPOINT_PATH,
    AmendmentClient,
    AmendmentConfigError,
    AmendmentItem,
    AmendmentRequest,
    compute_request_key,
)
from settle_evidence.config import AppConfig
from settle_evidence.core.models import BasisRef

ENCOUNTER = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"
DICT_VERSION = "2026-11 版"


def make_request() -> AmendmentRequest:
    item = AmendmentItem(
        field="出院诊断.主要诊断",
        current_value="急性ST段抬高型心肌梗死 / 急性前壁心肌梗死",
        suggested_value="急性ST段抬高型心肌梗死",
        basis_refs=(
            BasisRef(
                record_id="REC-EXAMPLE-CASE-0001",
                para_no=4,
                start_index=128,
                char_len=22,
                quote="……主要诊断……",
            ),
        ),
        rule_id="R4",
    )
    return AmendmentRequest(
        encounter_no=ENCOUNTER, items=(item,), dict_version=DICT_VERSION
    )


class IdempotentServer:
    """按键计数的协议替身：同键只受理一次，重复键回 409 + 原回执号。"""

    def __init__(self, fail_first_n: int = 0) -> None:
        self.posts = 0
        self.accepted = 0
        self.receipts: dict[str, str] = {}
        self.post_counts: dict[str, int] = {}
        self.fail_first_n = fail_first_n

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.posts += 1
        key = request.headers["Idempotency-Key"]
        self.post_counts[key] = self.post_counts.get(key, 0) + 1

        if key in self.receipts:
            # 同键重复提交：复用既有回执，不产生第二份申请。
            return httpx.Response(
                409,
                json={
                    "receipt_no": self.receipts[key],
                    "status": "accepted",
                    "message": "同键申请已存在，复用原回执",
                },
            )
        if self.post_counts[key] <= self.fail_first_n:
            return httpx.Response(500, json={"message": "服务端暂时不可用"})

        self.accepted += 1
        receipt = f"R-{self.accepted:04d}"
        self.receipts[key] = receipt
        return httpx.Response(
            200, json={"receipt_no": receipt, "status": "accepted", "message": "已受理"}
        )


def make_client(server: IdempotentServer) -> AmendmentClient:
    config = AppConfig(
        coding_base_url="http://coding.test", coding_api_token="tok-123"
    )
    return AmendmentClient(
        config=config,
        transport=httpx.MockTransport(server.handler),
        retry_backoff_base=0.0,  # 测试免等待，退避逻辑仍走真实分支
    )


def test_first_submission_produces_receipt(server_headers_capture):
    server, client = server_headers_capture
    result = client.submit(make_request())

    assert result.ok is True
    assert result.status == "accepted"
    assert result.receipt_no == "R-0001"
    assert result.attempts == 1
    assert server.accepted == 1

    # 请求头与端点符合 docs/amendment-api.md 规范（httpx 头名小写化）。
    headers = server.captured_headers
    assert headers["authorization"] == "Bearer tok-123"
    assert headers["idempotency-key"] == compute_request_key(make_request())
    assert len(headers["idempotency-key"]) == 64
    assert server.captured_url == "http://coding.test" + AMENDMENT_ENDPOINT_PATH

    body = server.captured_body
    assert body["encounter_no"] == ENCOUNTER
    assert body["dict_version"] == DICT_VERSION
    item = body["items"][0]
    assert set(item) == {"field", "current_value", "suggested_value", "basis_refs", "rule_id"}
    assert set(item["basis_refs"][0]) == {
        "record_id", "para_no", "start_index", "char_len", "quote",
    }


def test_resubmission_reuses_same_receipt():
    server = IdempotentServer()
    client = make_client(server)
    request = make_request()

    first = client.submit(request)
    second = client.submit(request)

    assert first.receipt_no == second.receipt_no, "重复提交回执号必须不变"
    assert second.reused is True, "第二次应识别为 409 复用"
    assert server.accepted == 1, "服务端同键只受理一次"
    assert server.posts == 2


def test_retry_with_same_key_yields_single_application():
    """5xx 退避重投：最多 3 次尝试，全部复用同一幂等键，服务端只一份申请。"""
    server = IdempotentServer(fail_first_n=2)  # 前两次 500，第三次受理
    client = make_client(server)
    request = make_request()

    result = client.submit(request)

    assert result.ok is True
    assert result.attempts == 3, "5xx 应重试 2 次（共 3 次尝试）"
    assert server.posts == 3
    assert server.accepted == 1, "重投不得产生第二份申请"
    assert len(server.post_counts) == 1, "重试必须复用同一幂等键"


def test_client_4xx_is_not_retried():
    """4xx（除 409）不重试：尝试次数 = 1，返回状态未知结果对象。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": "字段校验失败"})

    config = AppConfig(coding_base_url="http://coding.test", coding_api_token="t")
    client = AmendmentClient(
        config=config,
        transport=httpx.MockTransport(handler),
        retry_backoff_base=0.0,
    )
    result = client.submit(make_request())

    assert result.ok is False
    assert result.attempts == 1, "4xx 不得重试"
    assert result.status == "unknown"
    assert "状态未知" in result.message
    assert result.error_code == "CLIENT_422"


def test_timeout_exhausts_retries_and_reports_unknown():
    """超时同 5xx 档：重投耗尽后返回状态未知。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("连接超时")

    config = AppConfig(coding_base_url="http://coding.test", coding_api_token="t")
    client = AmendmentClient(
        config=config,
        transport=httpx.MockTransport(handler),
        retry_backoff_base=0.0,
    )
    result = client.submit(make_request())

    assert result.ok is False
    assert result.attempts == 3
    assert result.error_code == "TIMEOUT"
    assert result.status == "unknown"


def test_missing_credentials_raises_explicitly():
    """凭据位缺失显式报错，不静默兜底。"""
    with pytest.raises(AmendmentConfigError):
        AmendmentClient(config=AppConfig(), transport=None)


@pytest.fixture()
def server_headers_capture():
    """替身附带请求捕获，供头部/体规范断言。"""

    class CapturingServer(IdempotentServer):
        def __init__(self) -> None:
            super().__init__()
            self.captured_headers: dict[str, str] = {}
            self.captured_body: dict = {}
            self.captured_url = ""

        def handler(self, request: httpx.Request) -> httpx.Response:
            self.captured_headers = dict(request.headers)
            import json

            self.captured_body = json.loads(request.content)
            self.captured_url = str(request.url)
            return super().handler(request)

    server = CapturingServer()
    return server, make_client(server)


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-q"])
