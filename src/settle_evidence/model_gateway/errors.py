"""模型网关的错误码语义、退避策略与降级契约。

错误分六类（`ErrorCode`），每类的重试与降级语义写死如下，业务层只认这张表：

| 错误码            | 触发条件                       | 重试            | 终态异常                  | 语义 |
|-------------------|--------------------------------|-----------------|---------------------------|------|
| CONNECT_FAILED    | 建连失败 / 建连超时            | 不重试（1 次）  | GatewayTransportError     | 进降级：模型不可达 |
| READ_TIMEOUT      | 读超时 / 传输中断              | 不重试（1 次）  | GatewayTransportError     | 进降级：模型不可达 |
| SERVER_ERROR      | 5xx                            | 指数退避 ≤2 次  | GatewayRetryExhausted     | 耗尽后进降级 |
| RATE_LIMITED      | 429                            | 指数退避 ≤2 次  | GatewayRetryExhausted     | 耗尽后进降级 |
| CLIENT_ERROR      | 其余 4xx（401/403/404/422…）  | 不重试（1 次）  | GatewayClientError        | 服务端明确拒绝，不猜答案 |
| STRUCTURE_INVALID | 响应 content 不合 schema       | 不重试（1 次）  | GatewayStructureError     | 该条结论作废，不补默认值 |

重试策略：只有 SERVER_ERROR 与 RATE_LIMITED 走指数退避重试，最多 3 次尝试
（`MAX_ATTEMPTS`）；重试耗尽抛 `GatewayRetryExhausted`，携带尝试次数与最后一次
错误码，交由降级路径处理。4xx 与结构化校验失败**不重试**——重试到「猜一个」
比失败更危险。退避间隔基数可注入（测试注入 0 免等待）。

降级契约（写死，语义内核 T12/T39 与接线方 T37 依此实现，网关层自身不碰状态机）：

- 模型不可达（连接失败 / 超时 / 重试耗尽 / 配置缺失）→ 抛
  `GatewayUnavailableError`（或其子类），携带错误码分类；
- 语义内核据此把 R13/R14 结论标「待人工判读」（`degrade_label()`），
  并保留已检索段落索引；
- 确定性层（R1–R12）照常出结论，不受网关失败影响；
- 病例状态**不推进**：不得自动进入提交态、不得覆盖已有结论、
  不得生成修正申请；
- 界面呈现（降级横幅 + 待人工判读标签）由 T15/T37 接线，网关只暴露
  错误分类供其判断。
"""

from __future__ import annotations

from enum import Enum

from ..core.schema import StructuredOutputError

# 最多尝试次数：首试 + ≤2 次退避重试 = 3。
MAX_ATTEMPTS = 3

# 指数退避基数（秒）：0.5 → 1.0；测试可注入 0。
DEFAULT_BACKOFF_BASE = 0.5

# 降级标记文案：模型不可达时 R13/R14 语义结论一律标此标签，交人工判读。
DEGRADE_LABEL = "待人工判读"


class ErrorCode(str, Enum):
    """网关错误码：六类，语义见模块 docstring 的分档表。"""

    CONNECT_FAILED = "CONNECT_FAILED"       # 连接失败（建连错误 / 建连超时）
    READ_TIMEOUT = "READ_TIMEOUT"           # 读超时（含传输中断等读侧 httpx 异常）
    SERVER_ERROR = "SERVER_ERROR"           # 5xx：可重试
    RATE_LIMITED = "RATE_LIMITED"           # 429：可重试
    CLIENT_ERROR = "CLIENT_ERROR"           # 其余 4xx：服务端明确拒绝，不重试
    STRUCTURE_INVALID = "STRUCTURE_INVALID"  # 结构化输出不合 schema：结论作废


# 可重试的错误码集合：仅 5xx 与 429。
RETRYABLE_CODES: frozenset[ErrorCode] = frozenset(
    {ErrorCode.SERVER_ERROR, ErrorCode.RATE_LIMITED}
)


def classify_http_status(status_code: int) -> ErrorCode | None:
    """HTTP 状态码 → 错误码。2xx/3xx 返回 None（由客户端按成功/异常另判）。"""
    if 500 <= status_code <= 599:
        return ErrorCode.SERVER_ERROR
    if status_code == 429:
        return ErrorCode.RATE_LIMITED
    if 400 <= status_code <= 499:
        return ErrorCode.CLIENT_ERROR
    return None


class GatewayError(Exception):
    """网关错误基类；`code` 携带错误码分类（配置缺失类为 None）。"""

    code: ErrorCode | None = None


class GatewayUnavailableError(GatewayError):
    """模型不可达 → 降级路径的基类异常（契约见模块 docstring）。

    携带错误码分类（`code`，配置缺失时为 None）、已尝试次数（`attempts`）
    与最后错误详情（`detail`）。抛出即意味着：R13/R14 本条语义结论
    标「待人工判读」、保留已检索段落索引、病例状态不推进。
    """

    def __init__(
        self,
        code: ErrorCode | None,
        message: str,
        attempts: int = 1,
        detail: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.attempts = attempts
        self.detail = detail


class GatewayConfigError(GatewayUnavailableError):
    """凭据位缺失：LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 任一为空即显式报错。

    不静默兜底、不用默认端点。属降级触发条件之一（模型不可用），
    故继承 `GatewayUnavailableError`，语义内核捕降级基类即可覆盖。
    `missing` 列出缺哪些环境变量名。
    """

    def __init__(self, message: str, missing: tuple[str, ...] = ()) -> None:
        super().__init__(None, message)
        self.missing = tuple(missing)


class GatewayTransportError(GatewayUnavailableError):
    """连接失败 / 读超时：不重试，直接进降级。"""

    def __init__(self, code: ErrorCode, message: str, detail: str = "") -> None:
        # 传输类失败只发了一次请求，attempts 恒为 1。
        super().__init__(code, message, attempts=1, detail=detail)


class GatewayRetryExhausted(GatewayUnavailableError):
    """重试耗尽（SERVER_ERROR / RATE_LIMITED 最多 3 次尝试）。

    携带尝试次数（`attempts`）与最后一次错误码（`code`），
    交由降级路径处理，不再发起请求。
    """


class GatewayClientError(GatewayError):
    """其余 4xx：服务端明确拒绝（凭据错 / schema 不合 / 路径错），不重试。

    不属「不可达降级」，但同样出不了机器结论；语义内核应一并标
    「待人工判读」并把错误详情交人工核对，绝不猜一个答案。
    """

    def __init__(self, status_code: int, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.code = ErrorCode.CLIENT_ERROR
        self.status_code = status_code
        self.detail = detail


class GatewayStructureError(StructuredOutputError, GatewayError):
    """结构化输出不合 schema：该条结论作废，不补默认值、不重试。

    同时继承 `core.schema.StructuredOutputError`——业务层既可按网关错误码
    分档，也可按 core 的「结构校验失败」语义捕获，两处 isinstance 都成立。
    """

    code = ErrorCode.STRUCTURE_INVALID


def degrade_label(error: GatewayUnavailableError | None = None) -> str:  # noqa: ARG001
    """降级标记函数：模型不可达时 R13/R14 语义结论的固定标签。

    返回「待人工判读」。参数保留错误对象仅为接线方便（日志/界面可附分类），
    标签本身与错误码无关——凡走降级路径，一律此标签。
    """
    return DEGRADE_LABEL


__all__ = [
    "DEGRADE_LABEL",
    "DEFAULT_BACKOFF_BASE",
    "MAX_ATTEMPTS",
    "RETRYABLE_CODES",
    "ErrorCode",
    "GatewayClientError",
    "GatewayConfigError",
    "GatewayError",
    "GatewayRetryExhausted",
    "GatewayStructureError",
    "GatewayTransportError",
    "GatewayUnavailableError",
    "classify_http_status",
    "degrade_label",
]
