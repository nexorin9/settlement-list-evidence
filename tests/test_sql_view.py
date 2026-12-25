"""HIS 只读 SQL 视图适配层测试。

本地替身库用 sqlite3（连接工厂注入）——替身只进 tests/，产品缺省路径是
oracledb；缺驱动时显式报 DRIVER_MISSING。

覆盖：正常查询（homepage 字段与目录投递 case_001 逐项相等）、视图无权限
（ORA-00942 类 → VIEW_PERMISSION_DENIED）、字段被改名（ORA-00904 类 →
FIELD_RENAMED）、非 SELECT 语句被拒、驱动缺失显式报错、非 UTF-8 编码、
随包映射示例可加载且与内置默认映射同构。
"""

from __future__ import annotations

import os
import sqlite3
import sys

import pytest

from settle_evidence.adapters.file_drop import load_case_bundle
from settle_evidence.adapters.sql_view import (
    DEFAULT_MAPPING,
    SqlViewError,
    build_select_sql,
    connect,
    load_mapping,
    load_view_bundle,
    validate_readonly_sql,
)
from settle_evidence.config import load_config

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
EXAMPLE_MAPPING = os.path.join(
    ROOT, "src", "settle_evidence", "adapters", "sql_view_mapping.example.yaml"
)

CASE_NO = "EXAMPLE-CASE-0001"

_SCHEMA = """
CREATE TABLE v_ma_homepage (case_no TEXT, main_diag_name TEXT, main_diag_code TEXT, sex TEXT, age INTEGER);
CREATE TABLE v_ma_settlement (case_no TEXT, seq_no TEXT, settle_level TEXT, admit_date TEXT, discharge_date TEXT, total_amount REAL, fund_pay REAL, discharge_mode TEXT, target_org TEXT);
CREATE TABLE v_ma_diagnosis (case_no TEXT, diag_category TEXT, diag_name TEXT, diag_code TEXT, is_main_diag TEXT, opera_name TEXT, opera_code TEXT, is_main_opera TEXT);
CREATE TABLE v_ma_charges (case_no TEXT, item_code TEXT, item_name TEXT, amount REAL, charge_date TEXT, charge_category TEXT);
"""

_HOMEPAGE_ROW = (CASE_NO, "急性ST段抬高型心肌梗死", "I21.0", "男", 67)
_SETTLEMENT_ROW = (
    CASE_NO, "EXAMPLE-SEQ-01", "职工医保", "2026-03-01", "2026-03-12",
    45000.5, 30000.25, "1", "",
)
_DIAGNOSIS_ROWS = [
    (CASE_NO, "主要诊断", "急性ST段抬高型心肌梗死", "I21.0", "是", "", "", ""),
    (CASE_NO, "其他诊断", "冠状动脉粥样硬化性心脏病", "I25.1", "否", "经皮冠状动脉介入治疗", "36.07", "是"),
]
_CHARGES_ROW = (CASE_NO, "010101001", "床位费(普通病房)", 450.0, "2026-03-01", "床位费")


def build_db(path: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO v_ma_homepage VALUES (?,?,?,?,?)", _HOMEPAGE_ROW)
        conn.execute("INSERT INTO v_ma_settlement VALUES (?,?,?,?,?,?,?,?,?)", _SETTLEMENT_ROW)
        conn.executemany("INSERT INTO v_ma_diagnosis VALUES (?,?,?,?,?,?,?,?)", _DIAGNOSIS_ROWS)
        conn.execute("INSERT INTO v_ma_charges VALUES (?,?,?,?,?,?)", _CHARGES_ROW)
        conn.commit()
    finally:
        conn.close()


def make_config(db_path: str):
    return load_config(
        env={
            "HIS_DB_DSN": str(db_path),
            "HIS_DB_USER": "readonly",
            "HIS_DB_PASSWORD": "readonly-password",
        },
        dotenv=False,
    )


def sqlite_factory(dsn: str, user: str, password: str) -> sqlite3.Connection:
    """测试替身工厂：签名与产品工厂一致，落到本地 sqlite 库。"""
    assert user == "readonly"
    return sqlite3.connect(dsn)


def test_homepage_matches_file_drop_case_001(tmp_path):
    """替身库产出与目录投递同一结构：homepage 字段逐项相等。"""
    db_path = str(tmp_path / "his.db")
    build_db(db_path)

    bundle = load_view_bundle(
        CASE_NO, config=make_config(db_path), factory=sqlite_factory
    )
    filedrop_bundle, _ = load_case_bundle(CASE_DIR)

    assert bundle.homepage == filedrop_bundle.homepage
    assert bundle.encounter_no == filedrop_bundle.encounter_no
    # settlement / charges 字段集与目录投递同构。
    assert bundle.settlement["病例号"] == CASE_NO
    assert bundle.settlement["住院流水号"] == "EXAMPLE-SEQ-01"
    assert len(bundle.settlement["出院诊断条目"]) == 2
    # 主诊断条目保留整条 entry（与 file_drop 派生口径一致）。
    assert bundle.settlement["主诊断条目"] == [
        {
            "诊断类别": "主要诊断",
            "名称": "急性ST段抬高型心肌梗死",
            "代码": "I21.0",
            "是否主诊断": "是",
            "手术名称": "",
            "手术代码": "",
        }
    ]
    # 手术操作条目与 file_drop 同键集（名称/代码/是否主手术操作——R2 判定输入；
    # 历史注记：旧派生只取两键，已在主 Agent 裁决后修复为全键相等）。
    assert bundle.settlement["手术操作条目"] == [
        {"名称": "经皮冠状动脉介入治疗", "代码": "36.07", "是否主手术操作": "是"}
    ]
    assert len(bundle.charges) == 1
    assert bundle.charges[0]["项目码"] == "010101001"


def test_missing_view_maps_to_permission_denied(tmp_path):
    """替身库无视图（no such table）→ ORA-00942 类显式错误。"""
    db_path = str(tmp_path / "empty.db")
    sqlite3.connect(db_path).close()

    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=make_config(db_path), factory=sqlite_factory)
    assert excinfo.value.code == "VIEW_PERMISSION_DENIED"


def test_renamed_field_maps_explicitly(tmp_path):
    """替身表缺列（no such column）→ ORA-00904 类字段改名显式报错。"""
    db_path = str(tmp_path / "renamed.db")
    conn = sqlite3.connect(db_path)
    try:
        # v_ma_homepage 缺 main_diag_code 列。
        conn.executescript(
            "CREATE TABLE v_ma_homepage (case_no TEXT, main_diag_name TEXT, sex TEXT, age INTEGER);"
        )
        conn.execute(
            "INSERT INTO v_ma_homepage VALUES (?,?,?,?)", (CASE_NO, "急性ST段抬高型心肌梗死", "男", 67)
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=make_config(db_path), factory=sqlite_factory)
    assert excinfo.value.code == "FIELD_RENAMED"


def test_non_select_statements_are_rejected():
    """只读校验：非 SELECT / 多语句 / DDL / DML 一律拒收。"""
    bad_statements = [
        "DROP TABLE v_ma_homepage",
        "SELECT 1; DROP TABLE v_ma_homepage",
        "UPDATE v_ma_homepage SET sex = '女'",
        "INSERT INTO v_ma_homepage VALUES ('x','y','z',1,'男')",
        "DELETE FROM v_ma_homepage",
        "  ",
    ]
    for statement in bad_statements:
        with pytest.raises(SqlViewError) as excinfo:
            validate_readonly_sql(statement)
        assert excinfo.value.code == "STATEMENT_NOT_READONLY"

    # 本模块自建的查询必须通过校验且只发 SELECT。
    sql = build_select_sql(DEFAULT_MAPPING["homepage"])
    assert validate_readonly_sql(sql) == sql
    assert sql.upper().startswith("SELECT")
    assert "?" in sql  # 病例号走绑定参数，不拼 SQL 文本


def test_driver_missing_is_reported_explicitly(monkeypatch):
    """缺省工厂缺 oracledb 驱动：显式 DRIVER_MISSING，不静默。"""
    monkeypatch.setitem(sys.modules, "oracledb", None)  # 让 import oracledb 必失败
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


def test_non_utf8_text_is_rejected(tmp_path):
    """取回的文本不是 UTF-8（GBK 字节）→ ENCODING_NOT_UTF8 显式报错。"""
    db_path = str(tmp_path / "gbk.db")
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO v_ma_homepage VALUES (?,?,?,?,?)", _HOMEPAGE_ROW)
        conn.execute("INSERT INTO v_ma_settlement VALUES (?,?,?,?,?,?,?,?,?)", _SETTLEMENT_ROW)
        conn.executemany("INSERT INTO v_ma_diagnosis VALUES (?,?,?,?,?,?,?,?)", _DIAGNOSIS_ROWS)
        # 项目名以 GBK 字节入库：产品通道要求 UTF-8，解码失败必须显式报。
        conn.execute(
            "INSERT INTO v_ma_charges VALUES (?,?,?,?,?,?)",
            (CASE_NO, "010101001", "麝香注射液".encode("gb18030"), 450.0, "2026-03-01", "中成药"),
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(SqlViewError) as excinfo:
        load_view_bundle(CASE_NO, config=make_config(db_path), factory=sqlite_factory)
    assert excinfo.value.code == "ENCODING_NOT_UTF8"


def test_example_mapping_loads_and_matches_default_shape():
    """随包映射示例不是空壳：可加载，且与内置默认映射同构。"""
    loaded = load_mapping(EXAMPLE_MAPPING)
    assert loaded["homepage"]["view"] == DEFAULT_MAPPING["homepage"]["view"] == "v_ma_homepage"
    assert loaded["settlement"]["view"] == "v_ma_settlement"
    assert loaded["charges"]["view"] == "v_ma_charges"
    assert loaded["settlement"]["entries"]["出院诊断条目"]["view"] == "v_ma_diagnosis"
    # 内置默认映射同样可过校验。
    assert load_mapping(None)["charges"]["fields"]["项目码"] == "item_code"
