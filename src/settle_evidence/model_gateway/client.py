"""OpenAI-compatible 模型网关客户端：R13/R14 语义判定走模型的唯一出口。

协议面（院内科普兼容层暴露面最广，业务层不 import 任何厂商 SDK）：

- POST `{llm_base_url}/chat/completions`，头 `Authorization: Bearer $LLM_API_KEY`；
- 请求体 `{model, messages, temperature, response_format:{type:"json_schema",
  json_schema:{name, schema}}}`；schema 由 `build_verdict_schema()` 从
  `core/schema.py` 的 REQUIRED_FIELDS / VERDICT_VALUES 派生（写死在模块内）；
- 响应解析：`choices[0].message.content` → JSON → `validate_verdict` 校验；
  不合 schema 抛 `GatewayStructureError`（复用 core.schema 的
  `StructuredOutputError` 语义），不补默认值。

超时分离：`connect_timeout` 与 `read_timeout` 分开配置，缺省都取
`config.llm_timeout`（单步 30 秒），client 构造参数可覆盖。

凭据只从环境变量读（经 `config.load_config`）：LLM_BASE_URL / LLM_API_KEY /
LLM_MODEL 任一为空 → 显式 `GatewayConfigError`，不静默、无默认端点。
本轮院内模型端点不可实连：客户端只认 httpx.Client 接口，测试用本地协议替身
（替身只进 tests/，产品默认端点只从环境变量读）。

对业务层的唯一出口是 `ModelGatewayProtocol`：语义内核（T12/T39，主 Agent
负责）只依赖 `complete_structured(prompt, schema) -> EvidenceVerdict`；
本模块的 `OpenAICompatibleGateway` 实现它。降级契约见 `errors.py` 模块
docstring——网关层不碰状态机、不写业务状态，失败只抛带错误码分类的异常。
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable
from urllib.parse import urlparse

import httpx

from ..config import AppConfig, load_config
from ..core.models import EvidenceVerdict
from ..core.schema import (
    REQUIRED_FIELDS,
    VERDICT_VALUES,
    StructuredOutputError,
    validate_verdict,
)
from .audit import AuditSink, GatewayAuditEntry, hash_prompt
from .errors import (
    DEFAULT_BACKOFF_BASE,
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
    classify_http_status,
)

# 协议常量：端点路径与结构化输出名写死。
CHAT_COMPLETIONS_PATH = "/chat/completions"
VERDICT_SCHEMA_NAME = "evidence_verdict"
# 语义判定要稳：温度缺省 0，不由模型「发挥」。
DEFAULT_TEMPERATURE = 0.0


def build_verdict_schema() -> dict[str, Any]:
    """字段级差异结论的 JSON Schema，从 core/schema.py 契约派生。

    required 与枚举值直接取自 `REQUIRED_FIELDS` / `VERDICT_VALUES`，
    core 契约变了这里跟着变，不维护第二份字段清单。
    """
    return {
        "type": "object",
        "properties": {
            "field": {"type": "string", "description": "被判定字段名"},
            "list_value": {"type": "string", "description": "结算清单侧取值"},
            "home_value": {"type": "string", "description": "病案首页侧取值"},
            "verdict": {"type": "string", "enum": list(VERDICT_VALUES)},
            "basis_refs": {
                "type": "array",
                "description": "可点回原文的出处列表；空数组的结论作废",
                "items": {
                    "type": "object",
                    "properties": {
                        "record_id": {"type": "string"},
                        "para_no": {"type": "integer"},
                        "start_index": {"type": "integer"},
                        "char_len": {"type": "integer"},
                        "quote": {"type": "string"},
                    },
                    "required": [
                        "record_id",
                        "para_no",
                        "start_index",
                        "char_len",
                        "quote",
                    ],
                },
            },
            "dict_version": {"type": "string", "description": "字典版本"},
            "rule_id": {"type": "string", "description": "规则号（R13/R14）"},
        },
        "required": list(REQUIRED_FIELDS),
    }


@runtime_checkable
class ModelGatewayProtocol(Protocol):
    """网关对业务层的唯一出口；语义内核只依赖此接口，不认实现。"""

    def complete_structured(
        self,
        prompt: str,
        schema: Mapping[str, Any] | None = None,
    ) -> EvidenceVerdict: ...


def _extract_message_content(payload: Any) -> str:
    """从响应信封取 choices[0].message.content；信封不合约定即结构错误。"""
    if not isinstance(payload, dict):
        raise GatewayStructureError("响应顶层不是对象")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise GatewayStructureError("响应缺 choices[0]")
    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else None
    if not isinstance(message, dict):
        raise GatewayStructureError("响应缺 choices[0].message")
    content = message.get("content")
    if not isinstance(content, str):
        raise GatewayStructureError("choices[0].message.content 不是字符串")
    return content


def _default_request_id() -> str:
    """缺省 request_id 生成器：uuid4 十六进制（32 位）。"""
    return uuid.uuid4().hex


@dataclass
class OpenAICompatibleGateway:
    """OpenAI-compatible 聊天补全 + 结构化输出客户端（实现 ModelGatewayProtocol）。

    可注入面（全部为测试/接线用，产品缺省路径不依赖它们）：

    - `config`：缺省 `load_config()`（环境变量）；
    - `transport`：httpx 传输层注入（测试替身用）；
    - `connect_timeout` / `read_timeout`：缺省取 `config.llm_timeout`；
    - `max_attempts` / `retry_backoff_base` / `sleep`：退避重试策略；
    - `audit_sink`：审计接收方（列表 / 审计链钩子）；
    - `request_id_factory`：request_id 生成（缺省 uuid4）。
    """

    config: AppConfig | None = None
    transport: Any = None
    connect_timeout: float | None = None
    read_timeout: float | None = None
    temperature: float = DEFAULT_TEMPERATURE
    max_attempts: int = MAX_ATTEMPTS
    retry_backoff_base: float = DEFAULT_BACKOFF_BASE
    sleep: Callable[[float], None] = time.sleep
    audit_sink: AuditSink | None = None
    request_id_factory: Callable[[], str] = field(default_factory=lambda: _default_request_id)
    _client: httpx.Client | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.config is None:
            self.config = load_config()
        base_url = str(getattr(self.config, "llm_base_url", "") or "").strip()
        api_key = str(getattr(self.config, "llm_api_key", "") or "").strip()
        model = str(getattr(self.config, "llm_model", "") or "").strip()
        missing = tuple(
            name
            for name, value in (
                ("LLM_BASE_URL", base_url),
                ("LLM_API_KEY", api_key),
                ("LLM_MODEL", model),
            )
            if not value
        )
        if missing:
            # 显式报缺哪一项，不静默兜底、无默认端点。
            raise GatewayConfigError(
                f"模型网关凭据位缺失：{'、'.join(missing)} 未配置"
                "（只从环境变量读，见 .env.example）",
                missing=missing,
            )
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        # 超时分离：connect 与 read 独立配置，缺省同取 config.llm_timeout。
        step_timeout = float(getattr(self.config, "llm_timeout", 30.0) or 30.0)
        self.connect_timeout = (
            step_timeout if self.connect_timeout is None else float(self.connect_timeout)
        )
        self.read_timeout = (
            step_timeout if self.read_timeout is None else float(self.read_timeout)
        )
        # 审计只留主机名，不带路径、不带凭据。
        self._host = urlparse(self.base_url).hostname or self.base_url

    # ------------------------------------------------------------ HTTP 层

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                transport=self.transport,
                timeout=httpx.Timeout(self.read_timeout, connect=self.connect_timeout),
            )
        return self._client

    def close(self) -> None:
        """关闭自建客户端；注入 transport 的替身客户端同样经此释放。"""
        if self._client is not None:
            self._client.close()
            self._client = None

    def __enter__(self) -> "OpenAICompatibleGateway":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    # ------------------------------------------------------------ 主入口

    def complete_structured(
        self,
        prompt: str,
        schema: Mapping[str, Any] | None = None,
        *,
        para_ids: Sequence[str] | None = None,
    ) -> EvidenceVerdict:
        """跑一次结构化语义判定，返回一条字段级差异结论。

        - `schema` 缺省用 `build_verdict_schema()`；
        - `para_ids` 为本次判定引用的已检索段落 id（只进审计，不进请求体）；
        - 成功返回 `EvidenceVerdict`；不合 schema 抛 `GatewayStructureError`
          （即 core 的 `StructuredOutputError`），不补默认值；
        - 5xx/429 指数退避重试 ≤2 次（最多 3 次尝试），耗尽抛
          `GatewayRetryExhausted`；其余失败抛对应错误类（见 errors.py 分档表）。
        - 无论成败，本次调用向 `audit_sink` 产生且仅产生一条审计元数据。

        失败即降级：本方法不写任何业务状态、不推进病例——契约见 errors.py。
        """
        schema_obj = build_verdict_schema() if schema is None else dict(schema)
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": VERDICT_SCHEMA_NAME, "schema": schema_obj},
            },
        }
        url = self.base_url + CHAT_COMPLETIONS_PATH
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        request_id = self.request_id_factory()
        started = time.monotonic()
        attempts = 0

        while True:
            attempts += 1
            try:
                response = self._http().post(url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                code = (
                    ErrorCode.CONNECT_FAILED
                    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                    else ErrorCode.READ_TIMEOUT
                )
                self._emit_audit(
                    prompt=prompt,
                    para_ids=para_ids,
                    request_id=request_id,
                    attempts=attempts,
                    started=started,
                    token_usage=None,
                    status="failed",
                    error_code=code.value,
                )
                raise GatewayTransportError(
                    code,
                    f"模型网关连接/读取失败：{type(exc).__name__}: {exc}",
                    detail=str(exc),
                ) from exc

            code = classify_http_status(response.status_code)
            if code is None and 200 <= response.status_code < 300:
                break  # 2xx：进入结构化解析
            if code is None:
                code = ErrorCode.CLIENT_ERROR  # 3xx 等：按服务端拒绝处理

            detail = response.text[:200]
            if code in RETRYABLE_CODES:
                if attempts < self.max_attempts:
                    # 指数退避：base × 2^(已试次数-1)；间隔基数可注入。
                    self.sleep(self.retry_backoff_base * (2 ** (attempts - 1)))
                    continue
                self._emit_audit(
                    prompt=prompt,
                    para_ids=para_ids,
                    request_id=request_id,
                    attempts=attempts,
                    started=started,
                    token_usage=None,
                    status="failed",
                    error_code=code.value,
                )
                raise GatewayRetryExhausted(
                    code,
                    f"模型网关重试耗尽：{attempts} 次尝试，"
                    f"最后状态 {response.status_code}",
                    attempts=attempts,
                    detail=detail,
                )
            self._emit_audit(
                prompt=prompt,
                para_ids=para_ids,
                request_id=request_id,
                attempts=attempts,
                started=started,
                token_usage=None,
                status="failed",
                error_code=code.value,
            )
            raise GatewayClientError(
                response.status_code,
                f"模型网关被服务端拒绝（{response.status_code}），不重试",
                detail=detail,
            )

        # ---- 2xx：结构化输出解析（不合 schema 一律作废，不补默认值）----
        final_request_id = (
            str(response.headers.get("X-Request-Id") or "").strip() or request_id
        )
        try:
            payload = response.json()
        except ValueError as exc:
            self._emit_audit(
                prompt=prompt,
                para_ids=para_ids,
                request_id=final_request_id,
                attempts=attempts,
                started=started,
                token_usage=None,
                status="failed",
                error_code=ErrorCode.STRUCTURE_INVALID.value,
            )
            raise GatewayStructureError("响应体不是合法 JSON") from exc

        raw_usage = payload.get("usage") if isinstance(payload, dict) else None
        token_usage = dict(raw_usage) if isinstance(raw_usage, dict) else None

        try:
            content = _extract_message_content(payload)
            verdict_payload = json.loads(content)
            verdict = validate_verdict(verdict_payload)
        except (GatewayStructureError, StructuredOutputError, ValueError) as exc:
            self._emit_audit(
                prompt=prompt,
                para_ids=para_ids,
                request_id=final_request_id,
                attempts=attempts,
                started=started,
                token_usage=token_usage,
                status="failed",
                error_code=ErrorCode.STRUCTURE_INVALID.value,
            )
            if isinstance(exc, GatewayStructureError):
                raise
            raise GatewayStructureError(f"结构化输出不合约定：{exc}") from exc

        self._emit_audit(
            prompt=prompt,
            para_ids=para_ids,
            request_id=final_request_id,
            attempts=attempts,
            started=started,
            token_usage=token_usage,
            status="ok",
            error_code=None,
        )
        return verdict

    # ------------------------------------------------------------ 审计

    def _emit_audit(
        self,
        *,
        prompt: str,
        para_ids: Sequence[str] | None,
        request_id: str,
        attempts: int,
        started: float,
        token_usage: dict[str, Any] | None,
        status: str,
        error_code: str | None,
    ) -> None:
        """每次调用产生且仅产生一条审计元数据；sink 未注入则跳过。

        隐私边界：prompt 只留 sha256 哈希，原文只留段落 id（para_ids），
        审计内容不含任何患者可识别明细。
        """
        if self.audit_sink is None:
            return
        entry = GatewayAuditEntry(
            model=self.model,
            base_url_host=self._host,
            prompt_sha256=hash_prompt(prompt),
            para_ids=tuple(str(item) for item in (para_ids or ())),
            token_usage=token_usage,
            elapsed_ms=max(0, int((time.monotonic() - started) * 1000)),
            request_id=request_id,
            attempts=attempts,
            retried=attempts > 1,
            status=status,
            error_code=error_code,
        )
        self.audit_sink.record(entry)


__all__ = [
    "CHAT_COMPLETIONS_PATH",
    "DEFAULT_TEMPERATURE",
    "VERDICT_SCHEMA_NAME",
    "GatewayError",
    "GatewayUnavailableError",
    "ModelGatewayProtocol",
    "OpenAICompatibleGateway",
    "build_verdict_schema",
]
