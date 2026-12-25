"""取数适配层失败路径矩阵（T23）。

四条读取路径的失败路径各有断言（共 30+ 条，远超 12 条门槛）：

- file_drop：缺文件 / 编码不可识别 / 缺列 / 缺工作表 / 表头错位 / xlsx 读不动 /
  权威键缺失 / 非法日期 / inbox 缺失 / 单例失败不阻断整批；
- EMR：401 / 404 / 建连超时 / 读取超时 / 分页中断 / 结构漂移 / 无段落降级 /
  凭据缺失 / 不可达 / 上游 5xx；
- SQL：驱动缺失 / 凭据缺失 / 连接失败 / 权限不足 / 字段改名 / 非 UTF-8 /
  非 SELECT / 视图零行 / 视图多行 / 映射表不合法；
- 注册表：不可达保留旧版本 / 5xx 保留旧版本 / 版本缺失 / 分页中断 / 结构漂移 /
  凭据缺失 / 域名缺失。

协议替身（httpx.MockTransport）与数据库替身（sqlite3 工厂）只进 tests/；
错误码断言全部来自各模块 docstring 登记的显式码，不凭空新增。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys

import httpx
import pytest
from openpyxl import load_workbook

from settle_evidence.adapters.code_registry import (
    CodeRegistryError,
    fetch_code_dictionary,
)
from settle_evidence.adapters.emr_records import EmrRecordsError, fetch_records
from settle_evidence.adapters.file_drop import (
    CaseBundleError,
    load_case_bundle,
    scan_inbox,
)
from settle_evidence.adapters.sql_view import (
    SqlViewError,
    load_mapping,
    load_view_bundle,
    validate_readonly_sql,
)
from settle_evidence.config import load_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE_CASE = os.path.join(ROOT, "tests", "samples", "case_001")
CONF_DIR = os.path.join(ROOT, "tests", "conformance")
if CONF_DIR not in sys.path:
    sys.path.insert(0, CONF_DIR)

import make_conformance_fixture as fixture  # noqa: E402

SOURCE = fixture.load_source_case()
CASE_NO = SOURCE["case"]["case_no"]
ENCOUNTER = fixture.encounter_no_of(SOURCE)


def _copy_case_001(tmp_path) -> str:
    """拷一份真实形态样例到 tmp，供破坏性失败路径测试。"""
    target = str(tmp_path / "case_drop")
    shutil.copytree(SAMPLE_CASE, target)
    return target


def _rewrite_charges_csv(case_dir: str, rows: list[list[str]], encoding: str = "utf-8") -> None:
    import csv
    import io

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerows(rows)
    with open(os.path.join(case_dir, "收费明细.csv"), "w", encoding=encoding, newline="") as handle:
        handle.write(buffer.getvalue())


# ---------------------------------------------------------------- file_drop


def test_file_drop_missing_file_is_explicit(tmp_path):
    """缺投递文件 → FILE_MISSING，不静默跳过。"""
    case_dir = _copy_case_001(tmp_path)
    os.remove(os.path.join(case_dir, "住院诊疗过程.txt"))
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "FILE_MISSING"


def test_file_drop_encoding_unrecognizable_is_explicit(tmp_path):
    """CSV 既非 UTF-8 也非 GB18030 → CSV_ENCODING_UNKNOWN。"""
    case_dir = _copy_case_001(tmp_path)
    with open(os.path.join(case_dir, "收费明细.csv"), "wb") as handle:
        handle.write(b"\xff\xff\xff\xfe\x00garbage")
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "CSV_ENCODING_UNKNOWN"


def test_file_drop_missing_column_is_explicit(tmp_path):
    """CSV 缺必需列 → CSV_MISSING_COLUMN。"""
    case_dir = _copy_case_001(tmp_path)
    _rewrite_charges_csv(
        case_dir,
        [
            ["项目码", "项目名称", "金额", "发生日期"],  # 缺「费用类别」
            ["010101001", "床位费", "100.00", "2026-03-01"],
        ],
    )
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "CSV_MISSING_COLUMN"
    assert "费用类别" in excinfo.value.message


def test_file_drop_sheet_missing_is_explicit(tmp_path):
    """工作簿缺「诊断与手术」表 → SHEET_MISSING。"""
    case_dir = _copy_case_001(tmp_path)
    xlsx = os.path.join(case_dir, "首页.xlsx")
    workbook = load_workbook(xlsx)
    del workbook["诊断与手术"]
    workbook.save(xlsx)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "SHEET_MISSING"


def test_file_drop_header_misread_is_explicit(tmp_path):
    """必需字段列出现在别的行（表头行定位错）→ HEADER_MISREAD。"""
    case_dir = _copy_case_001(tmp_path)
    xlsx = os.path.join(case_dir, "首页.xlsx")
    workbook = load_workbook(xlsx)
    sheet = workbook["结算清单"]
    # 把字段表头整体下移一行：第 2 行变空、字段名出现在第 3 行（倒序搬移防覆盖）。
    for row_index in range(sheet.max_row, 0, -1):
        for col_index in range(1, sheet.max_column + 1):
            value = sheet.cell(row=row_index, column=col_index).value
            sheet.cell(row=row_index + 1, column=col_index, value=value)
            sheet.cell(row=row_index, column=col_index, value=None)
    workbook.save(xlsx)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "HEADER_MISREAD"


def test_file_drop_xlsx_unreadable_is_explicit(tmp_path):
    """首页.xlsx 是垃圾字节 → XLSX_UNREADABLE。"""
    case_dir = _copy_case_001(tmp_path)
    with open(os.path.join(case_dir, "首页.xlsx"), "wb") as handle:
        handle.write(b"this is not a workbook")
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "XLSX_UNREADABLE"


def test_file_drop_missing_authoritative_key_is_explicit(tmp_path):
    """病例号为空 → MISSING_AUTHORITATIVE_KEY，权威键缺失拒收。"""
    case_dir = _copy_case_001(tmp_path)
    xlsx = os.path.join(case_dir, "首页.xlsx")
    workbook = load_workbook(xlsx)
    sheet = workbook["结算清单"]
    sheet.cell(row=3, column=1, value="")  # 病例号置空
    workbook.save(xlsx)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "MISSING_AUTHORITATIVE_KEY"


def test_file_drop_invalid_date_is_explicit(tmp_path):
    """入院日期 2026-02-30（日历上不存在）→ INVALID_DATE。"""
    case_dir = _copy_case_001(tmp_path)
    xlsx = os.path.join(case_dir, "首页.xlsx")
    workbook = load_workbook(xlsx)
    sheet = workbook["结算清单"]
    sheet.cell(row=3, column=4, value="2026-02-30")  # 入院日期
    workbook.save(xlsx)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "INVALID_DATE"


def test_scan_inbox_missing_dir_is_explicit(tmp_path):
    """inbox 不存在 → INBOX_MISSING，不返回空列表假装扫过。"""
    with pytest.raises(CaseBundleError) as excinfo:
        scan_inbox(str(tmp_path / "no_such_inbox"))
    assert excinfo.value.code == "INBOX_MISSING"


def test_scan_inbox_single_failure_does_not_block_batch(tmp_path):
    """单例失败不阻断整批：好例出 bundle，坏例收显式错误码。"""
    inbox = tmp_path / "inbox"
    good_dir = inbox / "case_good"
    bad_dir = inbox / "case_bad"
    fixture.build_file_drop_dir(str(good_dir), SOURCE)
    os.makedirs(bad_dir)  # 空目录：缺三个文件
    results = scan_inbox(str(inbox))
    by_name = {os.path.basename(path): (bundle, errors) for path, bundle, errors, _ in results}
    good_bundle, good_errors = by_name["case_good"]
    bad_bundle, bad_errors = by_name["case_bad"]
    assert good_errors == [] and good_bundle is not None
    assert bad_bundle is None
    assert [error["code"] for error in bad_errors] == ["FILE_MISSING"]


# ---------------------------------------------------------------- EMR 只读接口


def _emr_client(pages: list[dict]):
    return httpx.Client(transport=httpx.MockTransport(fixture._emr_handler(pages)))


def _empty_config():
    return load_config(env={}, dotenv=False)


def test_emr_401_maps_to_credential_expired():
    def handler(request):
        return httpx.Response(401, json={"message": "token expired"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert excinfo.value.code == "CREDENTIAL_EXPIRED"


def test_emr_404_maps_to_case_not_found():
    def handler(request):
        return httpx.Response(404, json={"message": "not found"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert excinfo.value.code == "CASE_NOT_FOUND"


def test_emr_connect_timeout_maps_explicitly():
    def handler(request):
        raise httpx.ConnectTimeout("connect timed out")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert excinfo.value.code == "CONNECT_TIMEOUT"


def test_emr_read_timeout_maps_explicitly():
    def handler(request):
        raise httpx.ReadTimeout("read timed out")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert excinfo.value.code == "READ_TIMEOUT"


def test_emr_unreachable_maps_explicitly():
    def handler(request):
        raise httpx.ConnectError("connection refused")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert excinfo.value.code == "UNREACHABLE"


def test_emr_upstream_error_maps_explicitly():
    def handler(request):
        return httpx.Response(503, json={"message": "maintenance"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert excinfo.value.code == "UPSTREAM_ERROR"


def test_emr_pagination_broken_on_page_echo_mismatch():
    pages = fixture.build_emr_pages(SOURCE, page_size=1)

    def handler(request):
        page = int(request.url.params["page"])
        payload = dict(pages[page - 1])
        payload["page"] = page + 100  # 回显页码与请求不一致
        return httpx.Response(200, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client, page_size=1)
    assert excinfo.value.code == "PAGINATION_BROKEN"


def test_emr_pagination_broken_on_total_change():
    pages = fixture.build_emr_pages(SOURCE, page_size=1)

    def handler(request):
        page = int(request.url.params["page"])
        payload = dict(pages[page - 1])
        if page >= 2:
            payload["total"] = payload["total"] + 1  # 分页途中 total 变化
        return httpx.Response(200, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client, page_size=1)
    assert excinfo.value.code == "PAGINATION_BROKEN"


def test_emr_response_drift_on_missing_text():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "encounter_no": ENCOUNTER,
                "total": 1,
                "page": 1,
                "page_size": 50,
                "records": [{"record_id": "R1", "doc_type": "入院记录"}],  # 缺 text
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert excinfo.value.code == "RESPONSE_DRIFT"


def test_emr_response_drift_on_encounter_mismatch():
    pages = fixture.build_emr_pages(SOURCE)
    pages[0]["encounter_no"] = "SOMEONE-ELSE-01"

    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=_emr_client(pages))
    assert excinfo.value.code == "RESPONSE_DRIFT"


def test_emr_zero_paragraphs_degrades_without_error():
    """无段落降级：不抛异常、返回 degraded=True + 显式原因（无法取证）。"""

    def handler(request):
        return httpx.Response(
            200,
            json={"encounter_no": ENCOUNTER, "total": 0, "page": 1, "page_size": 50, "records": []},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_records(ENCOUNTER, config=fixture._EMR_CONFIG, client=client)
    assert result.records == []
    assert result.degraded is True
    assert "无法取证" in result.degrade_reason


def test_emr_credential_missing_is_explicit():
    with pytest.raises(EmrRecordsError) as excinfo:
        fetch_records(ENCOUNTER, config=_empty_config())
    assert excinfo.value.code == "CREDENTIAL_MISSING"


# ---------------------------------------------------------------- HIS 只读 SQL 视图


def _sql_config(db_path: str):
    return load_config(
        env={
            "HIS_DB_DSN": str(db_path),
            "HIS_DB_USER": "readonly",
            "HIS_DB_PASSWORD": "readonly-password",
        },
        dotenv=False,
    )


def _sql_factory(dsn: str, user: str, password: str) -> sqlite3.Connection:
    assert user == "readonly"
    return sqlite3.connect(dsn)


def _valid_sql_db(tmp_path) -> str:
    db_path = str(tmp_path / "his_valid.db")
    fixture.build_sqlite_db(db_path, fixture.build_sql_rows(SOURCE))
    return db_path


def test_sql_driver_missing_is_explicit(monkeypatch):
    """缺省工厂缺 oracledb 驱动 → DRIVER_MISSING，不静默降级。"""
    monkeypatch.setitem(sys.modules, "oracledb", None)
    from settle_evidence.adapters.sql_view import connect

    config = load_config(
        env={
            "HIS_DB_DSN": "his-db:1521/ORCL",
            "HIS_DB_USER": "readonly",
            "HIS_DB_PASSWORD": "x",
        },
        dotenv=False,
    )
    with pytest.raises(SqlViewError) as excinfo:
        connect(factory=None, config=config)
    assert excinfo.value.code == "DRIVER_MISSING"


def test_sql_credential_missing_is_explicit():
    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=_empty_config(), factory=_sql_factory)
    assert excinfo.value.code == "CREDENTIAL_MISSING"


def test_sql_connection_failed_is_explicit():
    def broken_factory(dsn, user, password):
        raise OSError("tns: listener refused")

    config = _sql_config("ignored")
    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=config, factory=broken_factory)
    assert excinfo.value.code == "CONNECTION_FAILED"


def test_sql_permission_denied_on_missing_view(tmp_path):
    """替身库无视图（no such table）→ ORA-00942 类显式错误。"""
    db_path = str(tmp_path / "his_empty.db")
    sqlite3.connect(db_path).close()
    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=_sql_config(db_path), factory=_sql_factory)
    assert excinfo.value.code == "VIEW_PERMISSION_DENIED"


def test_sql_field_renamed_on_missing_column(tmp_path):
    """视图缺列（no such column）→ ORA-00904 类字段改名显式报错。"""
    db_path = str(tmp_path / "his_renamed.db")
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "CREATE TABLE v_ma_homepage (case_no TEXT, main_diag_name TEXT, sex TEXT, age INTEGER)"
        )  # 缺 main_diag_code 列
        connection.execute("INSERT INTO v_ma_homepage VALUES (?,?,?,?)", (CASE_NO, "肺炎", "男", 64))
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=_sql_config(db_path), factory=_sql_factory)
    assert excinfo.value.code == "FIELD_RENAMED"


def test_sql_encoding_not_utf8_is_explicit(tmp_path):
    """取回文本是 GBK 字节 → ENCODING_NOT_UTF8 显式报错。"""
    db_path = str(tmp_path / "his_gbk.db")
    rows = fixture.build_sql_rows(SOURCE)
    rows["v_ma_charges"][0][2] = "麝香注射液".encode("gb18030")  # 项目名以 GBK 字节入库
    fixture.build_sqlite_db(db_path, rows)
    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=_sql_config(db_path), factory=_sql_factory)
    assert excinfo.value.code == "ENCODING_NOT_UTF8"


def test_sql_non_select_statement_rejected():
    """只读校验：非 SELECT / 多语句 / DDL / DML 一律 STATEMENT_NOT_READONLY。"""
    for statement in (
        "DROP TABLE v_ma_homepage",
        "SELECT 1; DROP TABLE v_ma_homepage",
        "UPDATE v_ma_homepage SET sex = '女'",
        "  ",
    ):
        with pytest.raises(SqlViewError) as excinfo:
            validate_readonly_sql(statement)
        assert excinfo.value.code == "STATEMENT_NOT_READONLY"


def test_sql_view_row_missing_is_explicit(tmp_path):
    """标量视图查无该病例 → VIEW_ROW_MISSING。"""
    db_path = str(tmp_path / "his_norow.db")
    rows = fixture.build_sql_rows(SOURCE)
    rows["v_ma_homepage"] = []  # 首页视图无行
    fixture.build_sqlite_db(db_path, rows)
    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=_sql_config(db_path), factory=_sql_factory)
    assert excinfo.value.code == "VIEW_ROW_MISSING"


def test_sql_view_row_ambiguous_is_explicit(tmp_path):
    """标量视图返回多行 → VIEW_ROW_AMBIGUOUS，口径不明拒收。"""
    db_path = str(tmp_path / "his_multirow.db")
    rows = fixture.build_sql_rows(SOURCE)
    rows["v_ma_settlement"].append(list(rows["v_ma_settlement"][0]))  # 同例两行
    fixture.build_sqlite_db(db_path, rows)
    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=_sql_config(db_path), factory=_sql_factory)
    assert excinfo.value.code == "VIEW_ROW_AMBIGUOUS"


def test_sql_mapping_invalid_is_explicit(tmp_path):
    """映射文件缺段 → MAPPING_INVALID。"""
    import yaml

    bad_mapping = tmp_path / "bad_mapping.yaml"
    with open(bad_mapping, "w", encoding="utf-8") as handle:
        yaml.safe_dump({"homepage": {"view": "v_ma_homepage", "key_column": "case_no", "fields": {"性别": "sex"}}}, handle)
    with pytest.raises(SqlViewError) as excinfo:
        load_mapping(str(bad_mapping))
    assert excinfo.value.code == "MAPPING_INVALID"


# ---------------------------------------------------------------- 字典注册表


def _registry_client(payloads: dict):
    return httpx.Client(transport=httpx.MockTransport(fixture._registry_handler(payloads)))


def _valid_registry_payloads():
    return fixture.build_registry_payloads(SOURCE)


def test_registry_unreachable_keeps_previous():
    """不可达：不抛裸异常、不静默沿用——keep_previous=True + 「本次未刷新」。"""

    def handler(request):
        raise httpx.ConnectError("connection refused")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_code_dictionary("icd10", config=fixture._REGISTRY_CONFIG, client=client)
    assert result.success is False
    assert result.keep_previous is True
    assert "本次未刷新" in result.message


def test_registry_http_error_keeps_previous():
    """5xx：同样按「本次未刷新」处理。"""

    def handler(request):
        return httpx.Response(500, json={"message": "boom"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = fetch_code_dictionary("icd10", config=fixture._REGISTRY_CONFIG, client=client)
    assert result.success is False
    assert result.keep_previous is True
    assert "本次未刷新" in result.message


def test_registry_version_missing_marks_unknown():
    """版本号缺失：version_known=False，标「字典版本未知」，不编造。"""
    payloads = _valid_registry_payloads()
    for payload in payloads.values():
        payload.pop("version")

    result = fetch_code_dictionary("icd10", config=fixture._REGISTRY_CONFIG, client=_registry_client(payloads))
    assert result.success is True
    assert result.version_known is False
    assert result.version is None
    assert "字典版本未知" in result.message


def test_registry_pagination_broken_on_page_echo_mismatch():
    payloads = _valid_registry_payloads()

    def handler(request):
        payload = dict(payloads["icd10"])
        payload["page"] = int(request.url.params["page"]) + 7  # 回显页码异常
        return httpx.Response(200, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("icd10", config=fixture._REGISTRY_CONFIG, client=client)
    assert excinfo.value.code == "PAGINATION_BROKEN"


def test_registry_pagination_broken_on_total_change():
    payloads = _valid_registry_payloads()

    def handler(request):
        payload = dict(payloads["icd10"])
        payload["total"] = payload["total"] + 3  # 分页途中 total 变化
        return httpx.Response(200, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("icd10", config=fixture._REGISTRY_CONFIG, client=client)
    assert excinfo.value.code == "PAGINATION_BROKEN"


def test_registry_response_drift_on_bad_items():
    payloads = _valid_registry_payloads()
    payloads["icd10"]["items"] = "not-a-list"

    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("icd10", config=fixture._REGISTRY_CONFIG, client=_registry_client(payloads))
    assert excinfo.value.code == "RESPONSE_DRIFT"


def test_registry_response_drift_on_domain_mismatch():
    payloads = _valid_registry_payloads()
    payloads["icd10"]["domain"] = "icd10-typo"

    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("icd10", config=fixture._REGISTRY_CONFIG, client=_registry_client(payloads))
    assert excinfo.value.code == "RESPONSE_DRIFT"


def test_registry_credential_missing_is_explicit():
    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("icd10", config=_empty_config())
    assert excinfo.value.code == "CREDENTIAL_MISSING"


def test_registry_missing_domain_is_explicit():
    with pytest.raises(CodeRegistryError) as excinfo:
        fetch_code_dictionary("", config=fixture._REGISTRY_CONFIG)
    assert excinfo.value.code == "MISSING_DOMAIN"