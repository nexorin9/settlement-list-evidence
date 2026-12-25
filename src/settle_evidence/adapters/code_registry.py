"""取数适配层 · 形态四：医保编码字典注册表只读接口。

从院内字典注册表拉取医保编码字典条目（码 + 名称 + 版本号），供取证链
「字典查询」一步与字段级结论的 dict_version 落款使用。

对接契约（本模块按此契约对接，响应结构漂移按 RESPONSE_DRIFT 拒收）：

    GET {code_registry_base_url}/api/v1/code-dictionaries?domain=icd10|icd9cm3
    请求头：Authorization: Bearer $CODE_REGISTRY_TOKEN
    查询参数：domain、page（从 1 起）、page_size
    响应体（JSON）：
        {"domain": str,
         "version": str,          # 字典版本号；缺失/为 null → 「字典版本未知」
         "total": int,            # 该域条目总数
         "page": int,             # 当前页码，回显须与请求一致
         "items": [{"code": str, "name": str}, ...]}

域名不写死：`domain` 是函数参数；"icd10" / "icd9cm3" 是已知两域，其余值
原样透传由注册表判定。官方编码平台只是语义参照，本模块不作任何硬依赖。

凭据只从配置模块读（环境变量 CODE_REGISTRY_BASE_URL / CODE_REGISTRY_TOKEN），
不硬编码、不落库；缺凭据显式报 CREDENTIAL_MISSING。

失败语义（CodeRegistryError / RegistryFetchResult 两条路，都不静默）：

- 不可达（网络异常 / 非 2xx）：不抛裸异常、也不静默沿用旧数据——返回
  RegistryFetchResult(success=False, keep_previous=True,
  message="本次未刷新…")，由上层保留旧版本字典并显式提示。
- 版本号缺失：version=None、version_known=False，显式标「字典版本未知」，
  不编造版本号。
- 分页中断（页缺失 / 页码不回显 / total 对不上）：CodeRegistryError("PAGINATION_BROKEN")
- 返回结构漂移（缺字段 / 类型错 / 域名不一致）：CodeRegistryError("RESPONSE_DRIFT")
- 其余显式码：CREDENTIAL_MISSING / MISSING_DOMAIN / UNREACHABLE 归入保留旧版本。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from ..config import AppConfig, load_config

DEFAULT_PAGE_SIZE = 100
_MAX_PAGES = 10000
KNOWN_DOMAINS = ("icd10", "icd9cm3")


class CodeRegistryError(Exception):
    """字典注册表接口取数失败（显式错误码，不静默兜底）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass
class RegistryFetchResult:
    """一次字典拉取的结果。

    - success=False 且 keep_previous=True：本次未刷新，上层必须保留旧版本
      字典并显式提示，不得当成刷新成功。
    - version_known=False：响应没给版本号，结论落款标「字典版本未知」，
      不编造版本号。
    """

    domain: str
    success: bool
    keep_previous: bool = False
    version: str | None = None
    version_known: bool = False
    items: list[dict[str, str]] = field(default_factory=list)
    pages_fetched: int = 0
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "success": self.success,
            "keep_previous": self.keep_previous,
            "version": self.version,
            "version_known": self.version_known,
            "items": self.items,
            "pages_fetched": self.pages_fetched,
            "message": self.message,
        }


def _request_page(
    client: httpx.Client,
    base_url: str,
    token: str,
    domain: str,
    page: int,
    page_size: int,
) -> httpx.Response:
    url = base_url.rstrip("/") + "/api/v1/code-dictionaries"
    return client.get(
        url,
        params={"domain": domain, "page": page, "page_size": page_size},
        headers={"Authorization": f"Bearer {token}"},
    )


def _parse_items(payload: dict[str, Any], domain: str, page: int) -> list[dict[str, str]]:
    """校验并抽取一页条目；结构漂移显式报 RESPONSE_DRIFT。"""
    returned_domain = payload.get("domain")
    if not isinstance(returned_domain, str) or returned_domain != domain:
        raise CodeRegistryError(
            "RESPONSE_DRIFT",
            f"注册表响应域名与请求不一致：期望 {domain!r}，收到 {returned_domain!r}",
        )

    total = payload.get("total")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise CodeRegistryError("RESPONSE_DRIFT", f"注册表响应 total 不是非负整数：{total!r}")

    returned_page = payload.get("page")
    if isinstance(returned_page, bool) or not isinstance(returned_page, int) or returned_page != page:
        raise CodeRegistryError(
            "PAGINATION_BROKEN", f"注册表第 {page} 页回显页码异常：{returned_page!r}"
        )

    items = payload.get("items")
    if not isinstance(items, list):
        raise CodeRegistryError("RESPONSE_DRIFT", f"注册表响应 items 不是列表：{items!r}")

    checked: list[dict[str, str]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise CodeRegistryError("RESPONSE_DRIFT", f"第 {page} 页第 {index} 条不是对象")
        missing = [name for name in ("code", "name") if name not in item]
        if missing:
            raise CodeRegistryError(
                "RESPONSE_DRIFT", f"第 {page} 页第 {index} 条缺字段：{'、'.join(missing)}"
            )
        for name in ("code", "name"):
            if not isinstance(item[name], str):
                raise CodeRegistryError(
                    "RESPONSE_DRIFT",
                    f"第 {page} 页第 {index} 条 {name} 不是字符串：{item[name]!r}",
                )
        checked.append({"code": item["code"], "name": item["name"]})
    return checked


def fetch_code_dictionary(
    domain: str,
    *,
    config: AppConfig | None = None,
    client: httpx.Client | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> RegistryFetchResult:
    """分页拉取一个域的字典条目与版本号。

    - `domain` 是参数，不写死；"icd10" / "icd9cm3" 为已知两域。
    - `config` 缺省从环境变量装配；base_url 与 token 只从这里读。
    - `client` 可注入（测试用 httpx.MockTransport 替身）；缺省自建，自建自关。
    - 不可达不抛裸异常：返回 keep_previous=True 的结果，message 显式
      「本次未刷新」；版本号缺失显式标「字典版本未知」。
    """
    domain_text = str(domain or "").strip()
    if not domain_text:
        raise CodeRegistryError("MISSING_DOMAIN", "字典域名（domain）为空，拒绝拉取")
    if page_size <= 0:
        raise CodeRegistryError("INVALID_PAGE_SIZE", f"page_size 须为正整数：{page_size}")

    cfg = config if config is not None else load_config()
    base_url = str(cfg.code_registry_base_url or "").strip()
    token = str(cfg.code_registry_token or "").strip()
    if not base_url or not token:
        raise CodeRegistryError(
            "CREDENTIAL_MISSING",
            "字典注册表未配置：请设置环境变量 CODE_REGISTRY_BASE_URL / CODE_REGISTRY_TOKEN",
        )

    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=httpx.Timeout(30.0))

    collected: list[dict[str, str]] = []
    pages_fetched = 0
    version: str | None = None
    version_known = False
    expected_total: int | None = None
    page = 1
    try:
        while True:
            if page > _MAX_PAGES:
                raise CodeRegistryError(
                    "PAGINATION_BROKEN", f"分页超过上限 {_MAX_PAGES} 页，停止拉取"
                )
            try:
                response = _request_page(client, base_url, token, domain_text, page, page_size)
            except httpx.HTTPError as exc:
                # 网络层不可达（连接被拒 / DNS / 超时等）：保留旧版本 + 显式提示。
                return RegistryFetchResult(
                    domain=domain_text,
                    success=False,
                    keep_previous=True,
                    version=None,
                    version_known=False,
                    items=[],
                    pages_fetched=pages_fetched,
                    message=f"本次未刷新：字典注册表接口不可达（{exc}），请沿用旧版本字典并尽快排查",
                )

            if response.status_code >= 400:
                # 401/403 凭据问题与 5xx 服务问题都按「本次未刷新」处理，
                # 不抛裸异常、也不静默沿用。
                return RegistryFetchResult(
                    domain=domain_text,
                    success=False,
                    keep_previous=True,
                    version=None,
                    version_known=False,
                    items=[],
                    pages_fetched=pages_fetched,
                    message=f"本次未刷新：字典注册表接口返回 {response.status_code}，请沿用旧版本字典",
                )

            try:
                payload = response.json()
            except ValueError as exc:
                raise CodeRegistryError(
                    "RESPONSE_DRIFT", f"注册表响应不是合法 JSON：{exc}"
                ) from exc
            if not isinstance(payload, dict):
                raise CodeRegistryError("RESPONSE_DRIFT", "注册表响应顶层不是 JSON 对象")

            items = _parse_items(payload, domain_text, page)

            raw_version = payload.get("version", None)
            if raw_version is None:
                # 版本号缺失：不编造，显式标「字典版本未知」。
                version = None
                version_known = False
            elif isinstance(raw_version, str) and raw_version.strip():
                version = raw_version.strip()
                version_known = True
            else:
                raise CodeRegistryError(
                    "RESPONSE_DRIFT", f"注册表响应 version 不是字符串：{raw_version!r}"
                )

            total = payload["total"]
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                raise CodeRegistryError(
                    "PAGINATION_BROKEN", f"分页途中 total 变化：{expected_total} → {total}"
                )

            pages_fetched += 1
            collected.extend(items)

            if len(collected) >= expected_total:
                break
            if not items:
                raise CodeRegistryError(
                    "PAGINATION_BROKEN",
                    f"第 {page} 页无条目但 total={expected_total}，页缺失",
                )
            page += 1

        if len(collected) != expected_total:
            raise CodeRegistryError(
                "PAGINATION_BROKEN",
                f"分页拼装不完整：拿到 {len(collected)} 条，total={expected_total}",
            )
    finally:
        if owns_client:
            client.close()

    if version_known:
        message = f"已刷新：域 {domain_text}，版本 {version}，条目 {len(collected)} 条"
    else:
        message = (
            f"域 {domain_text} 条目已拉取（{len(collected)} 条），"
            "但响应未给版本号：字典版本未知，结论落款不得编造版本号"
        )
    return RegistryFetchResult(
        domain=domain_text,
        success=True,
        keep_previous=False,
        version=version,
        version_known=version_known,
        items=collected,
        pages_fetched=pages_fetched,
        message=message,
    )


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "KNOWN_DOMAINS",
    "CodeRegistryError",
    "RegistryFetchResult",
    "fetch_code_dictionary",
]