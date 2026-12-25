"""模型网关（OpenAI-compatible）：R13/R14 语义判定走模型的唯一出口。

公共 API：

- `OpenAICompatibleGateway`：聊天补全 + 结构化输出客户端，实现
  `ModelGatewayProtocol`；语义内核只依赖该协议，不认实现、不 import 厂商 SDK。
- `build_verdict_schema()`：字段级差异结论 JSON Schema（从 core/schema.py
  的 REQUIRED_FIELDS / VERDICT_VALUES 派生）。
- 错误分档（errors.py）：`ErrorCode` 六类 + `GatewayConfigError` /
  `GatewayTransportError` / `GatewayRetryExhausted` / `GatewayClientError` /
  `GatewayStructureError` / `GatewayUnavailableError`（降级基类）；
  `degrade_label()` 返回降级标记「待人工判读」。
- 审计（audit.py）：`GatewayAuditEntry` / `AuditSink` / `ListAuditSink` /
  `hash_prompt`；每次调用产生且仅产生一条元数据，不含 prompt 原文。

降级契约（写死于 errors.py docstring）：模型不可达 → 抛
`GatewayUnavailableError`；R13/R14 标「待人工判读」并保留已检索段落索引；
确定性层（R1–R12）照常出结论；病例状态不推进。网关层不碰状态机。
凭据只从环境变量读（LLM_BASE_URL / LLM_API_KEY / LLM_MODEL / LLM_TIMEOUT），
产品代码无任何默认端点；测试替身只进 tests/。
"""

from .audit import AuditSink, GatewayAuditEntry, ListAuditSink, hash_prompt
from .client import (
    CHAT_COMPLETIONS_PATH,
    DEFAULT_TEMPERATURE,
    VERDICT_SCHEMA_NAME,
    ModelGatewayProtocol,
    OpenAICompatibleGateway,
    build_verdict_schema,
)
from .errors import (
    DEGRADE_LABEL,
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
    degrade_label,
)

__all__ = [
    "CHAT_COMPLETIONS_PATH",
    "DEGRADE_LABEL",
    "DEFAULT_BACKOFF_BASE",
    "DEFAULT_TEMPERATURE",
    "MAX_ATTEMPTS",
    "RETRYABLE_CODES",
    "VERDICT_SCHEMA_NAME",
    "AuditSink",
    "ErrorCode",
    "GatewayAuditEntry",
    "GatewayClientError",
    "GatewayConfigError",
    "GatewayError",
    "GatewayRetryExhausted",
    "GatewayStructureError",
    "GatewayTransportError",
    "GatewayUnavailableError",
    "ListAuditSink",
    "ModelGatewayProtocol",
    "OpenAICompatibleGateway",
    "build_verdict_schema",
    "classify_http_status",
    "degrade_label",
    "hash_prompt",
]
