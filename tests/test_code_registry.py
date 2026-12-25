"""医保编码字典注册表只读接口适配层测试。

协议替身只用 httpx.MockTransport 注入测试客户端——替身不进产品默认路径；
base_url / token 只从配置（环境变量）读。

覆盖：分页拉取拼装完整（两页 → 条目数与版本号正确）、不可达保留旧版本并
给「本次未刷新」提示、版本号缺失被显式标出、结构漂移、分页中断。
"""

from __future__ import annotations

import httpx
import pytest

from settle_evidence.adapters.code_registry import (
    CodeRegistryError,
    RegistryFetchResult,
    fetch_code_dictionary,
)
from settle_evidence.config import load_config

ICD10_ITEMS = [
    {"code": "I21.0", "name": "急性ST段抬高型心肌梗死"},
    {"code": "I25.1", "name": "冠状动脉粥样硬化性心脏病"},
    {"code": "I10", "name": "原发性高血压"},
]


def make_config():
    return load_config(
        env={
            "CODE_REGISTRY_BASE_URL": "http://registry.test",
            "CODE_REGISTRY_TOKEN": "registry-token",
        },
        dotenv=False,
    )


def registry_page(page: int, items: list[dict], total: int = 3, version="2026Q4"):
    payload: dict = {
        "domain": "icd10",
        "total": total,
        "page": page,
        "items": items,
    }
    if version is not None:
        payload["version"] = version
    return httpx.Response(200, json=payload)


def test_two_pages_assembled_with_correct_count_and_version():
    seen_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_pages.append(request.url.params["page"])
        assert request.headers["authorization"] == "Bearer registry-token"
        assert request.url.params["domain"] == "icd10"
        assert request.url.params["page_size"] == "2"
        page = int(request.url.params["page"])
        return registry_page(page, ICD10_ITEMS[(page - 1) * 2 : page * 2])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_code_dictionary(
        "icd10", config=make_config(), client=client, page_size=2
    )

    assert isinstance(result, RegistryFetchResult)
    assert seen_pages == ["1", "2"]
    assert result.success is True
    assert result.keep_previous is False
    assert len(result.items) == 3
    assert result.version == "2026Q4"
    assert result.version_known is True
    assert result.pages_fetched == 2
    assert result.items[0]["code"] == "I21.0"


def test_unreachable_keeps_previous_with_explicit_message():
    """不可达：不抛裸异常、不静默沿用——保留旧版本 + 显式「本次未刷新」。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("name or service not known")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_code_dictionary("icd10", config=make_config(), client=client)

    assert result.success is False
    assert result.keep_previous is True
    assert "本次未刷新" in result.message
    assert result.version is None


def test_server_error_also_keeps_previous():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="service unavailable")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_code_dictionary("icd9cm3", config=make_config(), client=client)

    assert result.success is False
    assert result.keep_previous is True
    assert "本次未刷新" in result.message


def test_missing_version_is_flagged_not_fabricated():
    """版本号缺失：version=None + 显式「字典版本未知」，不编造版本号。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return registry_page(1, ICD10_ITEMS, total=3, version=None)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_code_dictionary("icd10", config=make_config(), client=client)

    assert result.success is True
    assert result.version is None
    assert result.version_known is False
    assert "字典版本未知" in result.message
    assert len(result.items) == 3


def test_response_drift_is_explicit():
    """条目缺 name 字段 → 结构漂移显式报错。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return registry_page(
            1, [{"code": "I21.0"}, {"code": "I25.1", "name": "x"}], total=2
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("icd10", config=make_config(), client=client)
    assert excinfo.value.code == "RESPONSE_DRIFT"


def test_pagination_broken_is_explicit():
    """total=3 但第 2 页空手而归 → 分页中断显式报错。"""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        if page == 1:
            return registry_page(1, ICD10_ITEMS[:2], total=3)
        return registry_page(2, [], total=3)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("icd10", config=make_config(), client=client, page_size=2)
    assert excinfo.value.code == "PAGINATION_BROKEN"