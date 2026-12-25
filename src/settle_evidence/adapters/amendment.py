"""病案修正申请写入：POST + Bearer + Idempotency-Key 的正式协议客户端。

端点与字段规范落盘在 docs/amendment-api.md。凭据只读配置
（AppConfig.coding_base_url / coding_api_token，环境变量 CODING_BASE_URL /
CODING_API_TOKEN），不硬编码、不落库。

失败分档（与 state/submit.py 的映射约定一致）：
- 409 回执冲突 → 复用既有回执（响应体含原 receipt_no），不算失败；
- 5xx 与超时 → 指数退避重投（≤2 次重试，即最多 3 次尝试），
  **复用同一幂等键**；耗尽后返回「状态未知」结果对象；
- 其余 4xx → 不重试，直接返回「状态未知」结果对象（服务端已明确拒绝，
  但本地无法确证未产生副作用，交人工核对）。

本轮院内端点不可实连：客户端只认 httpx.Client 接口，测试用
httpx.MockTransport 本地协议替身（替身只进 tests/）。
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

import httpx

from ..core.models import BasisRef

# 协议常量：端点路径与重试上限写死，与 docs/amendment-api.md 一致。
AMENDMENT_ENDPOINT_PATH = "/api/v1/amendment-requests"
MAX_RETRIES = 2  # 5xx/超时最多重投 2 次，即最多 3 次尝试
RETRY_BACKOFF_BASE = 0.5  # 指数退避基数（秒）：0.5 → 1.0


class AmendmentConfigError(Exception):
    """凭据位缺失：CODING_BASE_URL / CODING_API_TOKEN 没配，显式报错。"""


@dataclass(frozen=True)
class AmendmentItem:
    """请求体里的一条修正项；字段规范见 docs/amendment-api.md。"""

    field: str
    current_value: str
    suggested_value: str
    basis_refs: tuple[BasisRef, ...]
    rule_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "current_value": self.current_value,
            "suggested_value": self.suggested_value,
            "basis_refs": [ref.to_dict() for ref in self.basis_refs],
            "rule_id": self.rule_id,
        }


@dataclass(frozen=True)
class AmendmentRequest:
    """一份完整的修正申请：一次 POST 的语义单位。"""

    encounter_no: str
    items: tuple[AmendmentItem, ...]
    dict_version: str

    def to_body(self) -> dict[str, Any]:
        """请求体字段规范：encounter_no / items[] / dict_version。"""
        return {
            "encounter_no": self.encounter_no,
            "items": [item.to_dict() for item in self.items],
            "dict_version": self.dict_version,
        }


@dataclass
class AmendmentResult:
    """一次提交的结果对象；ok=False 时 message 携带「状态未知」语义。"""

    ok: bool
    receipt_no: str | None
    status: str  # "accepted" | "rejected" | "unknown"
    attempts: int
    error_code: str | None = None
    message: str = ""
    reused: bool = False  # True 表示 409 复用既有回执，非本次新受理


def item_idempotency_key(
    encounter_no: str,
    item: AmendmentItem,
    dict_version: str,
) -> str:
    """单条修正项的幂等键：sha256(encounter_no|rule_id|field|list_value|dict_version)。

    list_value 即请求体里的 current_value（清单侧当前值）。
    """
    # 延迟导入：state 包的 __init__ 会经 submit 引回本模块，
    # 模块级 import 会成环；幂等键本身是纯函数，取用无副作用。
    from ..state.idempotency import compute_idempotency_key

    return compute_idempotency_key(
        encounter_no,
        item.rule_id,
        item.field,
        item.current_value,
        dict_version,
    )


def compute_request_key(request: AmendmentRequest) -> str:
    """请求级幂等键：条目键排序去重后拼接，再整体 sha256。

    排序保证与条目顺序无关；任一条目内容变更都会改变请求级键。
    """
    keys = sorted(
        {
            item_idempotency_key(request.encounter_no, item, request.dict_version)
            for item in request.items
        }
    )
    joined = "|".join(keys)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def build_request_payload(request: AmendmentRequest) -> dict[str, Any]:
    """组装请求体并附带幂等键；与 docs/amendment-api.md 的字段规范一一对应。"""
    return {
        "body": request.to_body(),
        "headers": {
            "Idempotency-Key": compute_request_key(request),
            "Content-Type": "application/json",
        },
    }


class Transport(Protocol):
    """只依赖 post 一个方法，便于注入 MockTransport 替身。"""

    def post(
        self,
        url: str,
        *,
        json: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response: ...


@dataclass
class AmendmentClient:
    """修正申请写入客户端。config 缺省走 load_config（环境变量）。"""

    config: Any = None
    transport: Transport | None = None
    timeout: float = 30.0
    retry_backoff_base: float = RETRY_BACKOFF_BASE
    _client: httpx.Client | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.config is None:
            from ..config import load_config

            self.config = load_config()
        base_url = str(getattr(self.config, "coding_base_url", "") or "").strip()
        token = str(getattr(self.config, "coding_api_token", "") or "").strip()
        if not base_url or not token:
            raise AmendmentConfigError(
                "病案修正写入凭据位缺失：请配置 CODING_BASE_URL 与 CODING_API_TOKEN"
            )
        self.base_url = base_url.rstrip("/")
        self.token = token

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(transport=self.transport, timeout=self.timeout)
        return self._client

    def submit(self, request: AmendmentRequest) -> AmendmentResult:
        """提交一份修正申请；按失败分档返回结果对象，不抛网络异常。

        5xx/超时：指数退避重投 ≤2 次，复用同一幂等键；
        409：复用既有回执号；其余 4xx：不重试，返回状态未知。
        """
        payload = build_request_payload(request)
        url = self.base_url + AMENDMENT_ENDPOINT_PATH
        headers = dict(payload["headers"])
        headers["Authorization"] = f"Bearer {self.token}"
        idempotency_key = headers["Idempotency-Key"]

        attempts = 0
        last_status: int | None = None
        last_detail = ""
        while True:
            attempts += 1
            try:
                response = self._http().post(
                    url, json=payload["body"], headers=headers
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_status = None
                last_detail = f"{type(exc).__name__}: {exc}"
                if attempts > MAX_RETRIES:
                    return AmendmentResult(
                        ok=False,
                        receipt_no=None,
                        status="unknown",
                        attempts=attempts,
                        error_code="TIMEOUT",
                        message=f"状态未知：网络超时/传输错误，已重试 {MAX_RETRIES} 次",
                    )
                time.sleep(self._backoff(attempts))
                continue

            if response.status_code == 409:
                # 回执冲突：服务端已有同键申请，复用原回执号，不产生第二份。
                body = _safe_json(response)
                receipt = str(body.get("receipt_no") or "")
                return AmendmentResult(
                    ok=True,
                    receipt_no=receipt or None,
                    status=str(body.get("status") or "accepted"),
                    attempts=attempts,
                    error_code=None,
                    message="409 回执冲突：复用既有回执号",
                    reused=True,
                )

            if 500 <= response.status_code < 600:
                last_status = response.status_code
                last_detail = response.text[:200]
                if attempts > MAX_RETRIES:
                    return AmendmentResult(
                        ok=False,
                        receipt_no=None,
                        status="unknown",
                        attempts=attempts,
                        error_code="SERVER_ERROR",
                        message=(
                            f"状态未知：服务端 {last_status}，"
                            f"已重试 {MAX_RETRIES} 次（{last_detail}）"
                        ),
                    )
                time.sleep(self._backoff(attempts))
                continue

            if 400 <= response.status_code < 500:
                # 其余 4xx：不重试，直接状态未知，交人工核对。
                body = _safe_json(response)
                return AmendmentResult(
                    ok=False,
                    receipt_no=None,
                    status="unknown",
                    attempts=attempts,
                    error_code=f"CLIENT_{response.status_code}",
                    message=(
                        f"状态未知：服务端拒绝（{response.status_code}）"
                        f"{('：' + str(body.get('message'))) if body.get('message') else ''}"
                    ),
                )

            # 2xx：成功受理或院内驳回，回执号回流。
            body = _safe_json(response)
            status = str(body.get("status") or "")
            if status not in ("accepted", "rejected"):
                return AmendmentResult(
                    ok=False,
                    receipt_no=None,
                    status="unknown",
                    attempts=attempts,
                    error_code="BAD_RESPONSE",
                    message=f"状态未知：响应 status 非法（{status!r}）",
                )
            return AmendmentResult(
                ok=True,
                receipt_no=str(body.get("receipt_no") or "") or None,
                status=status,
                attempts=attempts,
                error_code=None,
                message=str(body.get("message") or ""),
            )

    def _backoff(self, attempts: int) -> float:
        """指数退避时长：base × 2^(已试次数-1)；测试可注入 0 免等待。"""
        return self.retry_backoff_base * (2 ** (attempts - 1))


def _safe_json(response: httpx.Response) -> dict[str, Any]:
    """响应体解析失败不炸：返回空 dict，由调用方按缺失处理。"""
    try:
        data = response.json()
    except Exception:  # noqa: BLE001 - 非 JSON 响应体按空处理
        return {}
    return data if isinstance(data, dict) else {}


__all__ = [
    "AMENDMENT_ENDPOINT_PATH",
    "MAX_RETRIES",
    "AmendmentClient",
    "AmendmentConfigError",
    "AmendmentItem",
    "AmendmentRequest",
    "AmendmentResult",
    "build_request_payload",
    "compute_request_key",
    "item_idempotency_key",
]
