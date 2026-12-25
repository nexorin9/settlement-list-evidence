"""模型网关的可审计调用元数据。

每次 `complete_structured` 调用（成功或失败）产生且仅产生一条
`GatewayAuditEntry`，经注入的 `AuditSink` 回调交给调用方
（取证链 T36 后钩子，主 Agent 负责）落到审计链；网关本身不写 SQLite、
不落任何本地文件。

隐私边界（写死）：审计落盘内容**不得包含患者可识别明细**——
- prompt 只留 sha256 哈希（`hash_prompt`），原文一个字不进审计记录；
- 依据原文只留段落 id（`para_ids`，调用方传入的已检索段落索引）；
- token 数只取响应 `usage` 字段的计数（缺失记 None），不含任何文本。

元数据字段清单：model / base_url host（只取主机名，不带路径与凭据）/
prompt sha256 / para_ids / token 数 / 耗时 ms / request_id（响应头
X-Request-Id 优先，缺失时本地生成 uuid）/ attempt 序号（是否重试）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence, runtime_checkable


def hash_prompt(prompt: str) -> str:
    """prompt 的 sha256 十六进制摘要：审计只留哈希，不留原文。"""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class GatewayAuditEntry:
    """一次网关调用的审计元数据（隐私安全：无 prompt 原文、无患者明细）。"""

    model: str
    base_url_host: str
    prompt_sha256: str
    para_ids: tuple[str, ...] = ()          # 已检索段落 id；只留 id 不留原文
    token_usage: dict[str, Any] | None = None  # 响应 usage 字段；缺失记 None
    elapsed_ms: int = 0                     # 本次调用耗时（毫秒，含重试）
    request_id: str = ""                    # 响应头 X-Request-Id 或本地生成 uuid
    attempts: int = 1                       # 实际尝试次数（1 = 未重试）
    retried: bool = False                   # 是否发生过重试
    status: str = "ok"                      # "ok" | "failed"
    error_code: str | None = None           # 失败时的错误码（ErrorCode 值）

    def to_dict(self) -> dict[str, Any]:
        """可序列化形态：审计链落盘用；不含任何原文片段。"""
        return {
            "model": self.model,
            "base_url_host": self.base_url_host,
            "prompt_sha256": self.prompt_sha256,
            "para_ids": list(self.para_ids),
            "token_usage": dict(self.token_usage) if self.token_usage else None,
            "elapsed_ms": self.elapsed_ms,
            "request_id": self.request_id,
            "attempts": self.attempts,
            "retried": self.retried,
            "status": self.status,
            "error_code": self.error_code,
        }

    def to_log_text(self) -> str:
        """审计落盘文本：调用方 sink 直接写这一行；内容已过隐私边界。"""
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


@runtime_checkable
class AuditSink(Protocol):
    """审计接收方协议：由调用方注入（列表 / 审计链钩子），网关只回调。"""

    def record(self, entry: GatewayAuditEntry) -> None: ...


@dataclass
class ListAuditSink:
    """内存列表 sink：测试与本地取证用；正式落审计链由 T36 钩子实现。"""

    entries: list[GatewayAuditEntry] = field(default_factory=list)

    def record(self, entry: GatewayAuditEntry) -> None:
        self.entries.append(entry)


__all__ = [
    "AuditSink",
    "GatewayAuditEntry",
    "ListAuditSink",
    "hash_prompt",
]
