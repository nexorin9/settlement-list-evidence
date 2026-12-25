"""取数适配层 · 形态二：EMR 文书分段只读接口。

院内 EMR 系统对外暴露文书分段只读接口。本模块按住院就诊号分页拉取该例
全部文书，再对每篇文书调用 evidence.splitter.split_records 切段，产出与
目录投递（file_drop）相同的段落索引结构，归一进同一个 CaseBundle。

对接契约（本模块按此契约对接，院内端点结构漂移按 RESPONSE_DRIFT 拒收）：

    GET {emr_base_url}/api/v1/encounters/{encounter_no}/records
    请求头：Authorization: Bearer $EMR_API_TOKEN
    查询参数：page（从 1 起）、page_size
    响应体（JSON）：
        {"encounter_no": str,
         "total": int,            # 该例文书总篇数
         "page": int,             # 当前页码，回显须与请求一致
         "page_size": int,
         "records": [{"record_id": str, "doc_type": str, "text": str}, ...]}

段落约定：EMR 返回的是**整篇文书**的 text；适配层用 split_records 按文书
切段。因此 `para_no` / `start_index` 是**文书内偏移**（不是全就诊偏移），
`record_id` 区分文书——一条段落出处由 `record_id + para_no + start_index`
三元组定位，编码员点结论就能跳回对应文书的对应区间。

凭据只从配置模块读（环境变量 EMR_BASE_URL / EMR_API_TOKEN），不硬编码、
不落库；缺凭据显式报 CREDENTIAL_MISSING。

失败路径显式错误码（EmrRecordsError，与 CaseBundleError 同风格：code + message）：

- CREDENTIAL_EXPIRED    401，凭据过期或无效
- CASE_NOT_FOUND        404，无此病例或只读账号权限不足
- CONNECT_TIMEOUT       建连超时（httpx.ConnectTimeout）
- READ_TIMEOUT          读取超时（httpx.ReadTimeout 及其他 httpx 超时）
- PAGINATION_BROKEN     分页中断：页缺失、页码不回显、total 前后对不上
- RESPONSE_DRIFT        厂商返回结构漂移：缺字段、类型错、就诊号不一致
- UPSTREAM_ERROR        其余非 2xx 响应
- UNREACHABLE           连接被拒、DNS 失败等非超时网络错误
- CREDENTIAL_MISSING    环境里没配 EMR_BASE_URL / EMR_API_TOKEN

降级语义：请求全部成功但 0 段落（无文书，或文书全文皆空）——不抛异常、
不判违规、不静默当成一致；返回 EmrFetchResult(degraded=True) 并带显式
degrade_reason，供上层（T37 取证链）透传「无法取证」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from ..config import AppConfig, load_config
from ..evidence.splitter import split_records

DEFAULT_PAGE_SIZE = 50
_MAX_PAGES = 10000
_DEGRADE_REASON = "EMR 无文书段落，无法取证"
_REQUIRED_DOC_FIELDS = ("record_id", "doc_type", "text")


class EmrRecordsError(Exception):
    """EMR 文书分段接口取数失败（显式错误码，不静默兜底）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass
class EmrFetchResult:
    """一次 EMR 拉取的结果：段落索引 + 分页审计 + 降级标记。

    degraded=True 表示接口通了但该例拿不到任何文书段落；上层必须把这个
    标记透传出去（该例「无法取证」），不得当成「文书与清单一致」。
    """

    encounter_no: str
    records: list[dict[str, Any]] = field(default_factory=list)
    pages_fetched: int = 0
    total_documents: int = 0
    degraded: bool = False
    degrade_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "encounter_no": self.encounter_no,
            "records": self.records,
            "pages_fetched": self.pages_fetched,
            "total_documents": self.total_documents,
            "degraded": self.degraded,
            "degrade_reason": self.degrade_reason,
        }


def _request_page(
    client: httpx.Client,
    base_url: str,
    token: str,
    encounter_no: str,
    page: int,
    page_size: int,
) -> dict[str, Any]:
    """拉一页文书列表；网络与超时错误在此归类成显式错误码。"""
    url = (
        base_url.rstrip("/")
        + "/api/v1/encounters/"
        + quote(str(encounter_no), safe="")
        + "/records"
    )
    try:
        response = client.get(
            url,
            params={"page": page, "page_size": page_size},
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.ConnectTimeout as exc:
        raise EmrRecordsError("CONNECT_TIMEOUT", f"EMR 接口建连超时：{exc}") from exc
    except httpx.TimeoutException as exc:
        # ReadTimeout / PoolTimeout 等其余超时统一按读取超时归类。
        raise EmrRecordsError("READ_TIMEOUT", f"EMR 接口读取超时：{exc}") from exc
    except httpx.HTTPError as exc:
        raise EmrRecordsError("UNREACHABLE", f"EMR 接口不可达：{exc}") from exc

    if response.status_code == 401:
        raise EmrRecordsError(
            "CREDENTIAL_EXPIRED", "EMR 凭据过期或无效（401），请检查 EMR_API_TOKEN"
        )
    if response.status_code == 404:
        raise EmrRecordsError(
            "CASE_NOT_FOUND", f"EMR 无此病例或只读账号权限不足（404）：{encounter_no}"
        )
    if response.status_code >= 400:
        raise EmrRecordsError(
            "UPSTREAM_ERROR", f"EMR 接口返回 {response.status_code}"
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise EmrRecordsError("RESPONSE_DRIFT", f"EMR 响应不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise EmrRecordsError("RESPONSE_DRIFT", "EMR 响应顶层不是 JSON 对象")
    return payload


def _validate_payload(
    payload: dict[str, Any], encounter_no: str, page: int
) -> tuple[list[dict[str, str]], int]:
    """校验一页响应结构与分页契约，返回 (文书列表, total)。"""
    returned_encounter = payload.get("encounter_no")
    if not isinstance(returned_encounter, str) or returned_encounter != str(encounter_no):
        raise EmrRecordsError(
            "RESPONSE_DRIFT",
            f"EMR 响应就诊号与请求不一致：期望 {encounter_no!r}，收到 {returned_encounter!r}",
        )

    total = payload.get("total")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise EmrRecordsError("RESPONSE_DRIFT", f"EMR 响应 total 不是非负整数：{total!r}")

    returned_page = payload.get("page")
    if isinstance(returned_page, bool) or not isinstance(returned_page, int) or returned_page != page:
        raise EmrRecordsError(
            "PAGINATION_BROKEN", f"EMR 第 {page} 页回显页码异常：{returned_page!r}"
        )

    documents = payload.get("records")
    if not isinstance(documents, list):
        raise EmrRecordsError("RESPONSE_DRIFT", f"EMR 响应 records 不是列表：{documents!r}")

    checked: list[dict[str, str]] = []
    for index, doc in enumerate(documents):
        if not isinstance(doc, dict):
            raise EmrRecordsError(f"RESPONSE_DRIFT", f"第 {page} 页第 {index} 篇文书不是对象")
        missing = [name for name in _REQUIRED_DOC_FIELDS if name not in doc]
        if missing:
            raise EmrRecordsError(
                "RESPONSE_DRIFT",
                f"第 {page} 页第 {index} 篇文书缺字段：{'、'.join(missing)}",
            )
        for name in _REQUIRED_DOC_FIELDS:
            if not isinstance(doc[name], str):
                raise EmrRecordsError(
                    "RESPONSE_DRIFT",
                    f"第 {page} 页第 {index} 篇文书 {name} 不是字符串：{doc[name]!r}",
                )
        if not doc["record_id"].strip():
            raise EmrRecordsError(
                "RESPONSE_DRIFT", f"第 {page} 页第 {index} 篇文书 record_id 为空"
            )
        checked.append({name: doc[name] for name in _REQUIRED_DOC_FIELDS})
    return checked, total


def fetch_records(
    encounter_no: str,
    *,
    config: AppConfig | None = None,
    client: httpx.Client | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> EmrFetchResult:
    """分页拉取一个就诊号的全部 EMR 文书并切成段落索引。

    - `config` 缺省从环境变量装配（load_config）；base_url 与 token 只从这里读。
    - `client` 可注入（测试用 httpx.MockTransport 替身）；缺省自建，自建自关。
      无论客户端由谁提供，Authorization 头都按本次配置的 token 显式携带。
    - 0 段落不抛异常：返回 degraded=True 的 EmrFetchResult，由上层透传。
    """
    if not str(encounter_no or "").strip():
        raise EmrRecordsError("MISSING_AUTHORITATIVE_KEY", "就诊号为空，拒绝拉取")

    cfg = config if config is not None else load_config()
    base_url = str(cfg.emr_base_url or "").strip()
    token = str(cfg.emr_api_token or "").strip()
    if not base_url or not token:
        raise EmrRecordsError(
            "CREDENTIAL_MISSING",
            "EMR 接口未配置：请设置环境变量 EMR_BASE_URL / EMR_API_TOKEN",
        )
    if page_size <= 0:
        raise EmrRecordsError("INVALID_PAGE_SIZE", f"page_size 须为正整数：{page_size}")

    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=httpx.Timeout(30.0))

    collected: list[dict[str, Any]] = []
    pages_fetched = 0
    documents_seen = 0
    expected_total: int | None = None
    page = 1
    try:
        while True:
            if page > _MAX_PAGES:
                raise EmrRecordsError(
                    "PAGINATION_BROKEN", f"分页超过上限 {_MAX_PAGES} 页，停止拉取"
                )
            payload = _request_page(client, base_url, token, encounter_no, page, page_size)
            documents, total = _validate_payload(payload, encounter_no, page)

            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                raise EmrRecordsError(
                    "PAGINATION_BROKEN",
                    f"分页途中 total 变化：{expected_total} → {total}",
                )

            pages_fetched += 1
            documents_seen += len(documents)
            for doc in documents:
                # para_no / start_index 是文书内偏移；record_id 区分文书。
                collected.extend(split_records(doc["text"], doc["record_id"]))

            if documents_seen >= total:
                break
            if not documents:
                raise EmrRecordsError(
                    "PAGINATION_BROKEN",
                    f"第 {page} 页无文书但 total={total}，页缺失",
                )
            page += 1

        if expected_total is not None and documents_seen != expected_total:
            raise EmrRecordsError(
                "PAGINATION_BROKEN",
                f"分页拼装不完整：拿到 {documents_seen} 篇，total={expected_total}",
            )
    finally:
        if owns_client:
            client.close()

    degraded = not collected
    return EmrFetchResult(
        encounter_no=str(encounter_no),
        records=collected,
        pages_fetched=pages_fetched,
        total_documents=documents_seen,
        degraded=degraded,
        degrade_reason=_DEGRADE_REASON if degraded else "",
    )


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "EmrFetchResult",
    "EmrRecordsError",
    "fetch_records",
]