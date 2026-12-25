"""EMR 文书分段只读接口适配层测试。

协议替身只用 httpx.MockTransport 注入测试客户端——替身不进产品默认路径；
产品代码的 base_url / token 只从配置（环境变量）读。

覆盖：正常分页（≥2 页拼装完整、段落六字段齐全、偏移与原文切片一致）、
5 条失败路径（401 / 404 / 建连超时 / 读取超时 / 分页中断 / 结构漂移）、
无段落降级语义。
"""

from __future__ import annotations

import httpx
import pytest

from settle_evidence.adapters.emr_records import (
    EmrFetchResult,
    EmrRecordsError,
    fetch_records,
)
from settle_evidence.config import load_config
from settle_evidence.evidence.splitter import verify_against_source

ENCOUNTER = "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"

DOC_A = (
    "【入院记录】\n患者男性，67 岁，因胸痛入院。\n\n"
    "【主治医师查房记录】\n急性ST段抬高型心肌梗死诊断明确。\n"
)
DOC_B = "【出院记录】\n病情好转，今日出院。\n"
DOCUMENTS = [
    {"record_id": "REC-A", "doc_type": "入院记录", "text": DOC_A},
    {"record_id": "REC-B", "doc_type": "出院记录", "text": DOC_B},
]


def make_config() -> "object":
    return load_config(
        env={"EMR_BASE_URL": "http://emr.test", "EMR_API_TOKEN": "test-token"},
        dotenv=False,
    )


def page_response(page: int, docs: list[dict], total: int = 2) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "encounter_no": ENCOUNTER,
            "total": total,
            "page": page,
            "page_size": 1,
            "records": docs,
        },
    )


def test_two_pages_assembled_with_full_paragraph_offsets():
    """两页拼装完整；每段六字段齐全；文书内偏移与原文切片逐字符一致。"""
    seen_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_pages.append(request.url.params["page"])
        # 凭据头只来自配置（环境变量注入的测试值）。
        assert request.headers["authorization"] == "Bearer test-token"
        assert request.url.params["page_size"] == "1"
        page = int(request.url.params["page"])
        return page_response(page, DOCUMENTS[page - 1 : page])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_records(ENCOUNTER, config=make_config(), client=client, page_size=1)

    assert isinstance(result, EmrFetchResult)
    assert seen_pages == ["1", "2"]
    assert result.pages_fetched == 2
    assert result.total_documents == 2
    assert result.degraded is False
    assert result.degrade_reason == ""

    # 段落六字段齐全；DOC_A 切 2 段、DOC_B 切 1 段，共 3 段。
    assert len(result.records) == 3
    for record in result.records:
        assert set(record.keys()) == {
            "record_id",
            "doc_type",
            "para_no",
            "start_index",
            "char_len",
            "text",
        }

    # 偏移是文书内偏移：切片必须等于原文对应区间，拼接必须还原整篇文书。
    by_doc: dict[str, list[dict]] = {}
    for record in result.records:
        by_doc.setdefault(record["record_id"], []).append(record)
    assert set(by_doc) == {"REC-A", "REC-B"}
    source_of = {doc["record_id"]: doc["text"] for doc in DOCUMENTS}
    for record_id, records in by_doc.items():
        text = source_of[record_id]
        assert verify_against_source(text, records) is True
        for record in records:
            start = record["start_index"]
            assert text[start : start + record["char_len"]] == record["text"]
        # para_no 从 1 起连续编号。
        assert [record["para_no"] for record in records] == list(
            range(1, len(records) + 1)
        )


def test_401_maps_to_credential_expired():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "token expired"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=make_config(), client=client)
    assert excinfo.value.code == "CREDENTIAL_EXPIRED"


def test_404_maps_to_case_not_found():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "not found"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=make_config(), client=client)
    assert excinfo.value.code == "CASE_NOT_FOUND"


def test_connect_timeout_maps_explicitly():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect timed out")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=make_config(), client=client)
    assert excinfo.value.code == "CONNECT_TIMEOUT"


def test_read_timeout_maps_explicitly():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=make_config(), client=client)
    assert excinfo.value.code == "READ_TIMEOUT"


def test_page_number_echo_mismatch_maps_to_pagination_broken():
    """第 2 页回显页码不是 2 → 分页中断，不猜、不继续。"""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        if page == 1:
            return page_response(1, DOCUMENTS[:1])
        return page_response(5, DOCUMENTS[1:])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=make_config(), client=client, page_size=1)
    assert excinfo.value.code == "PAGINATION_BROKEN"


def test_missing_page_maps_to_pagination_broken():
    """total=2 但第 2 页空手而归 → 页缺失，显式报错。"""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        if page == 1:
            return page_response(1, DOCUMENTS[:1])
        return page_response(2, [])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=make_config(), client=client, page_size=1)
    assert excinfo.value.code == "PAGINATION_BROKEN"


def test_record_missing_text_maps_to_response_drift():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "encounter_no": ENCOUNTER,
                "total": 1,
                "page": 1,
                "page_size": 50,
                "records": [{"record_id": "REC-A", "doc_type": "入院记录"}],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=make_config(), client=client)
    assert excinfo.value.code == "RESPONSE_DRIFT"


def test_zero_documents_degrades_without_error():
    """接口通了但 0 段落：返回空列表 + 显式降级标记，不判违规、不静默当一致。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return page_response(1, [], total=0)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_records(ENCOUNTER, config=make_config(), client=client)

    assert result.records == []
    assert result.degraded is True
    assert "无文书段落" in result.degrade_reason
    assert "无法取证" in result.degrade_reason


def test_documents_with_empty_text_also_degrade():
    """total>0 但文书全文皆空 → 同样落到降级标记，不抛异常。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "encounter_no": ENCOUNTER,
                "total": 1,
                "page": 1,
                "page_size": 50,
                "records": [{"record_id": "REC-A", "doc_type": "入院记录", "text": "   \n"}],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_records(ENCOUNTER, config=make_config(), client=client)

    assert result.records == []
    assert result.degraded is True