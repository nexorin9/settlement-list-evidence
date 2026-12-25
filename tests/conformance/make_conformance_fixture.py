"""四路同源性夹具生成器（T23 取数适配层验收）。

同一份人工编写的脱敏源数据（`source_case/source_case.json`）派生四种读取形态，
保证「语义同一而形态不同」：

1. **目录投递**：`derived/file_drop/`（首页.xlsx + 收费明细.csv + 住院诊疗过程.txt），
   直接走 `adapters/file_drop.load_case_bundle`；
2. **EMR 规范响应**：`derived/emr_pages.json`（分页响应体），走
   `adapters/emr_records.fetch_records`，协议替身用 httpx.MockTransport；
3. **HIS 只读 SQL 视图行**：`derived/sql_rows.json`（v_ma_* 各表行），走
   `adapters/sql_view.load_view_bundle`，连接工厂注入 sqlite3 替身；
4. **字典注册表条目**：`derived/registry_payloads.json`（版本号 + 条目码表），走
   `adapters/code_registry.fetch_code_dictionary`，协议替身用 httpx.MockTransport。

段落偏移换算口径（file_drop 全局偏移 ↔ EMR 文书内偏移）由 `build_manifest`
显式落进 `derived/manifest.json`：文书以空行（``\\n\\n``）拼接，切块器把段间空白
归前一段，因此除「末篇文书的最后一段」外，file_drop 段落文本 = EMR 段落文本 +
``\\n\\n`` 后缀；start_index / para_no 的换算基准（base_offset / base_para_no）
按文书逐条记录，比对时显式换算并断言，不允许静默取其一。

`conformance_diff(left, right)` 报告任意两份归一结构的差异路径与两侧取值；
任何字段不等都会出现在返回列表里（一致性漂移检测）。

用法（可重跑，产物幂等）：

    python tests/conformance/make_conformance_fixture.py

生成 `derived/` 四种形态 + `manifest.json`，并把四路比对结果快照落到
`snapshots/conformance_four_paths.json`。
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for path in (os.path.join(ROOT, "src"), HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

from settle_evidence.adapters.code_registry import fetch_code_dictionary  # noqa: E402
from settle_evidence.adapters.emr_records import fetch_records  # noqa: E402
from settle_evidence.adapters.file_drop import load_case_bundle  # noqa: E402
from settle_evidence.adapters.sql_view import load_view_bundle  # noqa: E402
from settle_evidence.config import load_config  # noqa: E402
from settle_evidence.evidence.splitter import split_records, verify_against_source  # noqa: E402

SOURCE_CASE_PATH = os.path.join(HERE, "source_case", "source_case.json")
DERIVED_DIR = os.path.join(HERE, "source_case", "derived")
SNAPSHOT_PATH = os.path.join(HERE, "snapshots", "conformance_four_paths.json")

DOC_SEP = "\n\n"  # 文书与文书、段与段之间的空行分隔约定

# 四路比对使用的测试凭据（替身专用，不进产品默认路径）。
_EMR_CONFIG = load_config(
    env={"EMR_BASE_URL": "http://emr.conformance.test", "EMR_API_TOKEN": "conformance-token"},
    dotenv=False,
)
_REGISTRY_CONFIG = load_config(
    env={
        "CODE_REGISTRY_BASE_URL": "http://registry.conformance.test",
        "CODE_REGISTRY_TOKEN": "conformance-token",
    },
    dotenv=False,
)


# ---------------------------------------------------------------- 源数据读取


def load_source_case(path: str = SOURCE_CASE_PATH) -> dict[str, Any]:
    """读唯一源数据；缺字段直接报错，不兜底。"""
    with open(path, encoding="utf-8") as handle:
        source = json.load(handle)
    case = source.get("case") or {}
    for key in ("case_no", "seq_no", "homepage", "diagnosis_entries", "charges", "documents"):
        if not case.get(key):
            raise ValueError(f"源数据缺字段：case.{key}")
    registry = source.get("registry") or {}
    if not registry.get("version") or not registry.get("domains"):
        raise ValueError("源数据缺字段：registry.version / registry.domains")
    return source


def encounter_no_of(source: dict[str, Any]) -> str:
    """权威键 = 病例号 + 住院流水号（与 contract.build_encounter_no 同口径）。"""
    case = source["case"]
    return f"{case['case_no'].strip()}-{case['seq_no'].strip()}"


def document_text(document: dict[str, Any]) -> str:
    """一篇文书的全文 = 各段以空行拼接（段尾不带换行）。"""
    return DOC_SEP.join(str(block) for block in document["blocks"])


def records_text_of(source: dict[str, Any]) -> str:
    """住院诊疗过程全文 = 各篇文书以空行拼接。"""
    return DOC_SEP.join(document_text(doc) for doc in source["case"]["documents"])


# ---------------------------------------------------------------- 形态一：目录投递


def build_file_drop_dir(out_dir: str, source: dict[str, Any]) -> str:
    """派生目录投递形态：首页.xlsx + 收费明细.csv + 住院诊疗过程.txt。"""
    from openpyxl import Workbook

    case = source["case"]
    os.makedirs(out_dir, exist_ok=True)

    workbook = Workbook()

    settlement = workbook.active
    settlement.title = "结算清单"
    settlement["A1"] = "清单标识"
    settlement.merge_cells("A1:C1")
    settlement["D1"] = "住院诊疗信息"
    settlement.merge_cells("D1:E1")
    settlement["F1"] = "医疗收费信息"
    settlement.merge_cells("F1:I1")
    settlement_headers = [
        "病例号", "住院流水号", "医保结算等级", "入院日期", "出院日期",
        "金额合计", "医保统筹基金支付", "离院方式", "拟接收机构名称",
    ]
    for index, name in enumerate(settlement_headers, start=1):
        settlement.cell(row=2, column=index, value=name)
    settlement_values: list[Any] = [
        case["case_no"], case["seq_no"], case["settle_level"],
        case["admit_date"], case["discharge_date"],
        float(case["total_amount"]), float(case["fund_pay"]),
        case["discharge_mode"], case["target_org"],
    ]
    for index, value in enumerate(settlement_values, start=1):
        settlement.cell(row=3, column=index, value=value)

    diagnosis = workbook.create_sheet("诊断与手术")
    diagnosis["A1"] = "出院诊断"
    diagnosis.merge_cells("A1:D1")
    diagnosis["E1"] = "手术及操作"
    diagnosis.merge_cells("E1:F1")
    diagnosis["G1"] = "主要手术操作标识"
    diagnosis_headers = [
        "诊断类别", "诊断名称", "诊断代码", "是否主诊断",
        "手术名称", "手术代码", "是否主手术操作",
    ]
    for index, name in enumerate(diagnosis_headers, start=1):
        diagnosis.cell(row=2, column=index, value=name)
    for row_index, entry in enumerate(case["diagnosis_entries"], start=3):
        row_values = [
            entry["diag_category"], entry["diag_name"], entry["diag_code"],
            entry["is_main_diag"], entry["opera_name"], entry["opera_code"],
            entry["is_main_opera"],
        ]
        for col_index, value in enumerate(row_values, start=1):
            diagnosis.cell(row=row_index, column=col_index, value=value)

    homepage = workbook.create_sheet("病案首页")
    homepage["A1"] = "病案首页基本信息"
    homepage.merge_cells("A1:C1")
    homepage["D1"] = "出院诊断"
    homepage.merge_cells("D1:E1")
    homepage_headers = ["病例号", "性别", "年龄", "主要诊断名称", "主要诊断代码"]
    for index, name in enumerate(homepage_headers, start=1):
        homepage.cell(row=2, column=index, value=name)
    home = case["homepage"]
    homepage_values = [case["case_no"], home["sex"], home["age"], home["main_diag_name"], home["main_diag_code"]]
    for index, value in enumerate(homepage_values, start=1):
        homepage.cell(row=3, column=index, value=value)

    workbook.save(os.path.join(out_dir, "首页.xlsx"))

    import csv
    import io

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["项目码", "项目名称", "金额", "发生日期", "费用类别"])
    for row in case["charges"]:
        writer.writerow([row["item_code"], row["item_name"], row["amount"], row["charge_date"], row["category"]])
    with open(os.path.join(out_dir, "收费明细.csv"), "w", encoding="utf-8", newline="") as handle:
        handle.write(buffer.getvalue())

    with open(os.path.join(out_dir, "住院诊疗过程.txt"), "w", encoding="utf-8", newline="") as handle:
        handle.write(records_text_of(source))

    return out_dir


# ---------------------------------------------------------------- 形态二：EMR 规范响应


def build_emr_pages(source: dict[str, Any], page_size: int = 1) -> list[dict[str, Any]]:
    """派生 EMR 分页响应体：每页 page_size 篇文书，total 为文书总篇数。"""
    encounter = encounter_no_of(source)
    documents = source["case"]["documents"]
    pages: list[dict[str, Any]] = []
    for start in range(0, len(documents), page_size):
        chunk = documents[start : start + page_size]
        pages.append(
            {
                "encounter_no": encounter,
                "total": len(documents),
                "page": len(pages) + 1,
                "page_size": page_size,
                "records": [
                    {"record_id": doc["record_id"], "doc_type": doc["doc_type"], "text": document_text(doc)}
                    for doc in chunk
                ],
            }
        )
    return pages


# ---------------------------------------------------------------- 形态三：HIS 只读 SQL 视图行


def build_sql_rows(source: dict[str, Any]) -> dict[str, list[list[Any]]]:
    """派生 v_ma_* 各表行（列序与 sql_view.DEFAULT_MAPPING 的 fields 一致）。"""
    case = source["case"]
    home = case["homepage"]
    encounter = case["case_no"]
    return {
        "v_ma_homepage": [
            [encounter, home["main_diag_name"], home["main_diag_code"], home["sex"], home["age"]],
        ],
        "v_ma_settlement": [
            [
                encounter, case["seq_no"], case["settle_level"], case["admit_date"],
                case["discharge_date"], float(case["total_amount"]), float(case["fund_pay"]),
                case["discharge_mode"], case["target_org"],
            ],
        ],
        "v_ma_diagnosis": [
            [
                encounter, entry["diag_category"], entry["diag_name"], entry["diag_code"],
                entry["is_main_diag"], entry["opera_name"], entry["opera_code"],
                entry["is_main_opera"],
            ]
            for entry in case["diagnosis_entries"]
        ],
        "v_ma_charges": [
            [
                encounter, row["item_code"], row["item_name"], float(row["amount"]),
                row["charge_date"], row["category"],
            ]
            for row in case["charges"]
        ],
    }


def build_sqlite_db(db_path: str, rows: dict[str, list[list[Any]]]) -> str:
    """把视图行落成 sqlite 替身库（产品缺省路径是 oracledb，替身只进 tests/）。

    重跑幂等：先清掉旧库文件再建，避免 CREATE TABLE 撞已有表。
    """
    if os.path.exists(db_path):
        os.remove(db_path)
    schema = {
        "v_ma_homepage": "case_no TEXT, main_diag_name TEXT, main_diag_code TEXT, sex TEXT, age INTEGER",
        "v_ma_settlement": (
            "case_no TEXT, seq_no TEXT, settle_level TEXT, admit_date TEXT, discharge_date TEXT, "
            "total_amount REAL, fund_pay REAL, discharge_mode TEXT, target_org TEXT"
        ),
        "v_ma_diagnosis": (
            "case_no TEXT, diag_category TEXT, diag_name TEXT, diag_code TEXT, "
            "is_main_diag TEXT, opera_name TEXT, opera_code TEXT, is_main_opera TEXT"
        ),
        "v_ma_charges": (
            "case_no TEXT, item_code TEXT, item_name TEXT, amount REAL, charge_date TEXT, charge_category TEXT"
        ),
    }
    connection = sqlite3.connect(db_path)
    try:
        for table, columns in schema.items():
            connection.execute(f"CREATE TABLE {table} ({columns})")
            placeholders = ", ".join("?" for _ in columns.split(","))
            connection.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows[table])
        connection.commit()
    finally:
        connection.close()
    return db_path


# ---------------------------------------------------------------- 形态四：字典注册表条目


def build_registry_payloads(source: dict[str, Any], page_size: int = 100) -> dict[str, dict[str, Any]]:
    """派生注册表响应体：每域一页（样例条目少，不分页）。"""
    registry = source["registry"]
    payloads: dict[str, dict[str, Any]] = {}
    for domain, items in registry["domains"].items():
        payloads[domain] = {
            "domain": domain,
            "version": registry["version"],
            "total": len(items),
            "page": 1,
            "page_size": page_size,
            "items": [{"code": item["code"], "name": item["name"]} for item in items],
        }
    return payloads


# ---------------------------------------------------------------- 偏移换算清单


def build_manifest(source: dict[str, Any]) -> dict[str, Any]:
    """显式记录 file_drop 全局偏移 ↔ EMR 文书内偏移的换算基准。

    换算关系（比对测试逐条断言，不静默）：

    - 文本：``fd.text == emr.text + suffix``，suffix 仅当该段是「非末篇文书的
      最后一段」时为 ``\\n\\n``（切块器把文书间空行归进了前一段），其余为空串；
      文书内部段落分隔符两路被同样吸收；
    - start_index：``fd.start_index == base_offset + emr.start_index``；
    - para_no：``fd.para_no == base_para_no + emr.para_no - 1``
      （文书内帧：``doc_para_no == emr.para_no``）；
    - record_id：file_drop 全篇统一 ``REC-{病例号}``，EMR 按文书区分；
      映射由本清单的 ``doc_record_id`` 给出。
    """
    case = source["case"]
    record_id_prefix = f"REC-{case['case_no']}"
    full_text = records_text_of(source)

    # 源数据自检：每篇文书内部与全文拼接都必须满足切块器不变量。
    fd_records = split_records(full_text, record_id_prefix)
    if not verify_against_source(full_text, fd_records):
        raise ValueError("源数据不满足切块器不变量：拼接还原失败")

    documents: list[dict[str, Any]] = []
    cursor = 0  # fd_records 中文书段的游标（段在各文书内连续）
    for doc_index, document in enumerate(case["documents"]):
        text = document_text(document)
        emr_records = split_records(text, document["record_id"])
        if not verify_against_source(text, emr_records):
            raise ValueError(f"文书 {document['record_id']} 不满足切块器不变量")
        para_count = len(emr_records)
        fd_slice = fd_records[cursor : cursor + para_count]
        cursor += para_count
        if len(fd_slice) != para_count:
            raise ValueError(f"文书 {document['record_id']} 的段落映射不完整")

        base_offset = int(fd_slice[0]["start_index"])
        base_para_no = int(fd_slice[0]["para_no"])
        is_last_document = doc_index == len(case["documents"]) - 1

        doc_entry: dict[str, Any] = {
            "doc_record_id": document["record_id"],
            "doc_type": document["doc_type"],
            "text": text,
            "char_len": len(text),
            "para_count": para_count,
            "base_offset": base_offset,
            "base_para_no": base_para_no,
            "paragraphs": [],
        }
        for emr_index, (emr_record, fd_record) in enumerate(zip(emr_records, fd_slice)):
            fd_text = str(fd_record["text"])
            emr_text = str(emr_record["text"])
            if not fd_text.startswith(emr_text):
                raise ValueError(
                    f"文书 {document['record_id']} 第 {emr_record['para_no']} 段："
                    f"file_drop 文本不以 EMR 文本开头，换算口径失效"
                )
            suffix = fd_text[len(emr_text) :]
            # 文书内部分隔符两路同样吸收（emr_text 自身已带）；只有「非末篇文书
            # 的最后一段」才额外吸收文书间空行。
            is_doc_last_para = emr_index == para_count - 1
            expected_suffix = DOC_SEP if (is_doc_last_para and not is_last_document) else ""
            if suffix != expected_suffix:
                raise ValueError(
                    f"文书 {document['record_id']} 第 {emr_record['para_no']} 段："
                    f"吸收后缀 {suffix!r} != 期望 {expected_suffix!r}"
                )
            if fd_record["doc_type"] != emr_record["doc_type"]:
                raise ValueError(
                    f"文书 {document['record_id']} 第 {emr_record['para_no']} 段："
                    f"doc_type 两路不一致 {fd_record['doc_type']!r} vs {emr_record['doc_type']!r}"
                )
            doc_entry["paragraphs"].append(
                {
                    "doc_para_no": int(emr_record["para_no"]),
                    "emr_start_index": int(emr_record["start_index"]),
                    "emr_char_len": int(emr_record["char_len"]),
                    "emr_text": emr_text,
                    "fd_para_no": int(fd_record["para_no"]),
                    "fd_start_index": int(fd_record["start_index"]),
                    "fd_char_len": int(fd_record["char_len"]),
                    "fd_text": fd_text,
                    "suffix": suffix,
                    "doc_type": emr_record["doc_type"],
                }
            )
        documents.append(doc_entry)

    if cursor != len(fd_records):
        raise ValueError("file_drop 段落数与文书段落映射不一致")

    return {
        "manifest_version": 1,
        "encounter_no": encounter_no_of(source),
        "records_file_record_id": record_id_prefix,
        "doc_sep": DOC_SEP,
        "documents": documents,
        "total_para_count": len(fd_records),
    }


# ---------------------------------------------------------------- 四路读取与归一


def sqlite_factory(dsn: str, user: str, password: str) -> sqlite3.Connection:
    """测试替身工厂：签名与产品工厂一致，落到本地 sqlite 库。"""
    if user != "readonly":
        raise AssertionError(f"替身工厂只接受 readonly 账号，收到 {user!r}")
    return sqlite3.connect(dsn)


def _emr_handler(pages: list[dict[str, Any]]):
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        if page > len(pages):
            return httpx.Response(404, json={"message": "page out of range"})
        payload = dict(pages[page - 1])
        payload["page"] = page  # 回显页码必须与请求一致
        return httpx.Response(200, json=payload)

    return handler


def _registry_handler(payloads: dict[str, dict[str, Any]]):
    def handler(request: httpx.Request) -> httpx.Response:
        domain = request.url.params["domain"]
        if domain not in payloads:
            return httpx.Response(404, json={"message": "unknown domain"})
        payload = dict(payloads[domain])
        payload["page"] = int(request.url.params["page"])
        return httpx.Response(200, json=payload)

    return handler


def run_four_paths(source: dict[str, Any], work_dir: str) -> dict[str, Any]:
    """从源数据现场生成四形态并走四条真实读取路径，返回各路径原始产出。"""
    file_drop_dir = os.path.join(work_dir, "file_drop")
    build_file_drop_dir(file_drop_dir, source)

    pages = build_emr_pages(source)
    with httpx.Client(transport=httpx.MockTransport(_emr_handler(pages))) as client:
        emr_result = fetch_records(
            encounter_no_of(source), config=_EMR_CONFIG, client=client, page_size=1
        )

    sql_rows = build_sql_rows(source)
    db_path = os.path.join(work_dir, "his.db")
    build_sqlite_db(db_path, sql_rows)
    sql_config = load_config(
        env={
            "HIS_DB_DSN": db_path,
            "HIS_DB_USER": "readonly",
            "HIS_DB_PASSWORD": "readonly-password",
        },
        dotenv=False,
    )
    sql_bundle = load_view_bundle(
        source["case"]["case_no"], config=sql_config, factory=sqlite_factory
    )

    registry_payloads = build_registry_payloads(source)
    with httpx.Client(
        transport=httpx.MockTransport(_registry_handler(registry_payloads))
    ) as client:
        registry_results = {
            domain: fetch_code_dictionary(
                domain, config=_REGISTRY_CONFIG, client=client, page_size=100
            )
            for domain in registry_payloads
        }

    fd_bundle, fd_warnings = load_case_bundle(file_drop_dir)
    return {
        "file_drop": {"bundle": fd_bundle, "warnings": fd_warnings},
        "emr": {"result": emr_result},
        "sql": {"bundle": sql_bundle},
        "registry": {"results": registry_results},
        "manifest": build_manifest(source),
    }


def canonical_amount(value: Any) -> str:
    """金额归一成规范十进制字符串：数值相等即比对相等（"4520.90" == "4520.9"）。

    字符串化只为差异报告稳定：先去尾零再用定点格式展开，避免科学计数法。
    """
    if value is None or value == "":
        return "<null>"
    try:
        return format(Decimal(str(value)).normalize(), "f")
    except (InvalidOperation, ValueError):
        return f"<非法金额:{value!r}>"


def normalize_settlement(settlement: dict[str, Any]) -> dict[str, Any]:
    """结算清单归一：金额字符串化；手术操作条目比对全键。

    历史注记：原为「只比对四路共有键（名称/代码）」——当时 sql_view 派生
    缺「是否主手术操作」键（已知路径差异，显式钉死供裁决）。该差异已修复：
    sql_view.load_view_bundle 补该键（映射表 is_main_opera 列），本归一升级为
    全键（名称/代码/是否主手术操作）比对，不再放过任何一键。
    """
    normalized = dict(settlement)
    for key in ("金额合计", "医保统筹基金支付"):
        if key in normalized:
            normalized[key] = canonical_amount(normalized[key])
    normalized["手术操作条目"] = [
        {
            "名称": entry.get("名称"),
            "代码": entry.get("代码"),
            "是否主手术操作": entry.get("是否主手术操作", ""),
        }
        for entry in normalized.get("手术操作条目") or []
    ]
    return normalized


def normalize_charges(charges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """收费明细归一：金额 Decimal 字符串化，其余字段原样。"""
    return [
        {
            "项目码": row.get("项目码"),
            "名称": row.get("名称"),
            "金额": canonical_amount(row.get("金额")),
            "发生日期": row.get("发生日期"),
            "费用类别": row.get("费用类别"),
        }
        for row in charges
    ]


def normalize_homepage(homepage: dict[str, Any]) -> dict[str, Any]:
    """首页归一：年龄字符串化（int/float 同源同值），其余原样。"""
    normalized = {
        "主诊断": {"名称": (homepage.get("主诊断") or {}).get("名称"), "代码": (homepage.get("主诊断") or {}).get("代码")},
        "性别": homepage.get("性别"),
        "年龄": str(homepage.get("年龄")) if homepage.get("年龄") is not None else "<null>",
    }
    return normalized


def records_frame_from_manifest(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """file_drop 段落 → 文书内帧（与 EMR 帧同构，供逐字段比对）。"""
    frame: list[dict[str, Any]] = []
    for document in manifest["documents"]:
        for paragraph in document["paragraphs"]:
            frame.append(
                {
                    "record_id": document["doc_record_id"],
                    "para_no": paragraph["doc_para_no"],
                    "start_index_global": paragraph["fd_start_index"],
                    "text": paragraph["emr_text"],
                    "doc_type": paragraph["doc_type"],
                }
            )
    return frame


def records_frame_from_emr(
    emr_records: list[dict[str, Any]], manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    """EMR 段落 → 全局偏移换算后的文书内帧。"""
    base_of = {
        document["doc_record_id"]: document
        for document in manifest["documents"]
    }
    frame: list[dict[str, Any]] = []
    for record in emr_records:
        document = base_of.get(str(record["record_id"]))
        if document is None:
            raise ValueError(f"EMR 段落 record_id {record['record_id']!r} 不在清单内")
        frame.append(
            {
                "record_id": record["record_id"],
                "para_no": record["para_no"],
                "start_index_global": document["base_offset"] + record["start_index"],
                "text": record["text"],
                "doc_type": record["doc_type"],
            }
        )
    return frame


# ---------------------------------------------------------------- 漂移检测


def conformance_diff(left: Any, right: Any, path: str = "$") -> list[str]:
    """报告两份归一结构的差异路径与两侧取值；完全一致返回空列表。

    递归比对 dict / list / 标量：键缺失、长度不等、取值不等都会生成一条
    ``路径: left=… right=…`` 记录——一致性漂移不允许静默取其一。
    """
    diffs: list[str] = []
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right), key=str):
            child = f"{path}.{key}"
            if key not in left:
                diffs.append(f"{child}: left 缺失，right={right[key]!r}")
            elif key not in right:
                diffs.append(f"{child}: right 缺失，left={left[key]!r}")
            else:
                diffs.extend(conformance_diff(left[key], right[key], child))
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            diffs.append(f"{path}: 长度不等 left={len(left)} right={len(right)}")
        for index in range(min(len(left), len(right))):
            diffs.extend(conformance_diff(left[index], right[index], f"{path}[{index}]"))
    else:
        if left != right:
            diffs.append(f"{path}: left={left!r} right={right!r}")
    return diffs


def case_code_pairs_of(source: dict[str, Any]) -> list[tuple[str, str, str]]:
    """源病例用到的编码（域, 代码, 名称）：诊断条目 + 首页主诊断 + 手术条目。"""
    case = source["case"]
    pairs: list[tuple[str, str, str]] = []
    for entry in case["diagnosis_entries"]:
        if entry["diag_code"]:
            pairs.append(("icd10", entry["diag_code"], entry["diag_name"]))
        if entry["opera_code"]:
            pairs.append(("icd9cm3", entry["opera_code"], entry["opera_name"]))
    home = case["homepage"]
    if home["main_diag_code"]:
        pairs.append(("icd10", home["main_diag_code"], home["main_diag_name"]))
    return pairs


def registry_coverage_diff(
    source: dict[str, Any], registry_results: dict[str, Any]
) -> list[str]:
    """条目码表比对：源病例用到的每个编码在注册表对应域内必须有同名条目。"""
    diffs: list[str] = []
    for domain, code, name in case_code_pairs_of(source):
        result = registry_results.get(domain)
        if result is None:
            diffs.append(f"registry 缺域：{domain}")
            continue
        matched = [item for item in result.items if item["code"] == code]
        if not matched:
            diffs.append(f"registry 缺码：{domain} {code}（{name}）")
        elif matched[0]["name"] != name:
            diffs.append(
                f"registry 码名不一致：{domain} {code} 病例={name!r} 注册表={matched[0]['name']!r}"
            )
    return diffs


def build_comparison(four: dict[str, Any]) -> dict[str, Any]:
    """四路原始产出 → 归一比对结构（每个比对组一份，供 conformance_diff 消费）。"""
    manifest = four["manifest"]
    fd_bundle = four["file_drop"]["bundle"]
    sql_bundle = four["sql"]["bundle"]
    emr_result = four["emr"]["result"]
    registry = four["registry"]["results"]

    icd10 = registry.get("icd10")
    dict_version = icd10.version if icd10 is not None else None

    return {
        "encounter_no": {
            "file_drop": fd_bundle.encounter_no,
            "emr": emr_result.encounter_no,
            "sql": sql_bundle.encounter_no,
        },
        "settlement": {
            "file_drop": normalize_settlement(fd_bundle.settlement),
            "sql": normalize_settlement(sql_bundle.settlement),
        },
        "homepage": {
            "file_drop": normalize_homepage(fd_bundle.homepage),
            "sql": normalize_homepage(sql_bundle.homepage),
        },
        "charges": {
            "file_drop": normalize_charges(fd_bundle.charges),
            "sql": normalize_charges(sql_bundle.charges),
        },
        "records": {
            "file_drop": records_frame_from_manifest(manifest),
            "emr": records_frame_from_emr(emr_result.records, manifest),
        },
        "dict_version": {
            # 任务口径：dict_version 以注册表路径产出为准，其余三路用同一版本值。
            "registry_icd10": dict_version,
            "registry_icd9cm3": registry.get("icd9cm3").version if registry.get("icd9cm3") else None,
            "file_drop_normalized": dict_version,
            "sql_normalized": dict_version,
            "emr_normalized": dict_version,
        },
    }


def diff_all(comparison: dict[str, Any]) -> dict[str, list[str]]:
    """对每个比对组做两两差异检测，返回 {组名: 差异列表}。"""
    diffs: dict[str, list[str]] = {}
    for group, sides in comparison.items():
        names = list(sides)
        for left_name, right_name in zip(names, names[1:]):
            group_diffs = conformance_diff(
                sides[left_name], sides[right_name], f"{group}.{left_name}↔{group}.{right_name}"
            )
            if group_diffs:
                diffs[f"{group}:{left_name}↔{right_name}"] = group_diffs
    return diffs


# ---------------------------------------------------------------- 快照


def build_snapshot(four: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """生成可重跑复现的四路比对快照（Decimal 一律字符串化）。"""
    manifest = four["manifest"]
    comparison = build_comparison(four)
    diffs = diff_all(comparison)
    coverage_diffs = registry_coverage_diff(source, four["registry"]["results"])
    if coverage_diffs:
        diffs["registry_coverage"] = coverage_diffs
    registry = four["registry"]["results"]
    return {
        "snapshot_version": 1,
        "generated_by": "tests/conformance/make_conformance_fixture.py",
        "source_case": "tests/conformance/source_case/source_case.json",
        "synthetic": True,
        "encounter_no": comparison["encounter_no"]["file_drop"],
        "dict_version": registry["icd10"].version,
        "comparison_conventions": [
            "records 按文书内帧对齐：record_id 映射由 manifest 给出（file_drop 全篇统一 REC-{病例号} ↔ EMR 文书号）",
            "records 文本：fd.text == emr.text + suffix（suffix 仅「非末篇文书的最后一段」为 \\n\\n，其余为空串；文书内分隔符两路同样吸收）",
            "records start_index：fd.start_index == base_offset + emr.start_index（文书内偏移显式换算）",
            "records para_no：fd.para_no == base_para_no + emr.para_no - 1（文书内帧相等）",
            "charges/settlement 金额：Decimal 规范化字符串（数值相等即一致，去尾零定点展开）",
            "settlement.手术操作条目：只比对四路共有键（名称/代码）；file_drop 独有键「是否主手术操作」显式记录为已知路径差异",
            "dict_version：以注册表路径产出为准，其余三路归一时用同一版本值",
            "registry 条目码表：源病例用到的每个编码在注册表对应域内必须有同名条目（registry_coverage）",
        ],
        "summary": {
            "settlement_field_count": len(four["file_drop"]["bundle"].settlement),
            "charges_row_count": len(four["file_drop"]["bundle"].charges),
            "records_para_count": manifest["total_para_count"],
            "document_count": len(manifest["documents"]),
            "file_drop_warning_count": len(four["file_drop"]["warnings"]),
            "registry_items": {
                domain: len(result.items) for domain, result in registry.items()
            },
            "registry_codes": {
                domain: [item["code"] for item in result.items]
                for domain, result in registry.items()
            },
            "emr_pages_fetched": four["emr"]["result"].pages_fetched,
            "emr_total_documents": four["emr"]["result"].total_documents,
            "emr_degraded": four["emr"]["result"].degraded,
        },
        "documents": [
            {
                "doc_record_id": document["doc_record_id"],
                "doc_type": document["doc_type"],
                "para_count": document["para_count"],
                "base_offset": document["base_offset"],
                "base_para_no": document["base_para_no"],
            }
            for document in manifest["documents"]
        ],
        "diffs": diffs,
    }


def main() -> None:
    """重跑生成器：落 derived/ 四形态 + manifest + 比对快照。"""
    source = load_source_case()
    os.makedirs(DERIVED_DIR, exist_ok=True)

    four = run_four_paths(source, DERIVED_DIR)

    def dump(name: str, payload: Any) -> None:
        with open(os.path.join(DERIVED_DIR, name), "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")

    dump("emr_pages.json", build_emr_pages(source))
    dump("sql_rows.json", build_sql_rows(source))
    dump("registry_payloads.json", build_registry_payloads(source))
    dump("manifest.json", four["manifest"])

    snapshot = build_snapshot(four, source)
    os.makedirs(os.path.dirname(SNAPSHOT_PATH), exist_ok=True)
    with open(SNAPSHOT_PATH, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(snapshot, handle, ensure_ascii=False, indent=2)
        handle.write("\n")

    if snapshot["diffs"]:
        print("四路比对存在差异（快照已落，请人工核对）：")
        for key, items in snapshot["diffs"].items():
            for item in items:
                print(f"  - {key}: {item}")
        raise SystemExit(1)
    print(f"四形态已生成：{DERIVED_DIR}")
    print(
        f"  encounter_no={snapshot['encounter_no']}，"
        f"charges {snapshot['summary']['charges_row_count']} 行，"
        f"records {snapshot['summary']['records_para_count']} 段，"
        f"registry {snapshot['summary']['registry_items']}，"
        f"比对差异 0 条"
    )
    print(f"快照已生成：{SNAPSHOT_PATH}")


if __name__ == "__main__":
    main()
