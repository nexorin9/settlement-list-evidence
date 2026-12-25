"""取数适配层 · 形态一：目录投递。

医院把材料交出来的方式就是「一个目录 + 一个 Excel + 一个 CSV + 一份文书」。
本模块把这种目录读成 CaseBundle；字段缺失、表头识别错、合并单元格错位、
编码不对，都必须显式报错或显式提示，不静默补默认值。

除单目录的 `load_case_bundle` 外，还提供 `scan_inbox`：批量扫描收件箱，
单个目录失败不阻断整批，失败原因以「错误码 + 消息」显式收集，供 GUI
待办与 CLI 使用。
"""

from __future__ import annotations

import csv
import io
import os
from datetime import datetime
from typing import Any

from ..core.models import CaseBundle
from ..evidence.splitter import split_records
from .contract import (
    CaseBundleError,
    build_encounter_no,
    normalize_amount,
    normalize_int,
    normalize_date,
    normalize_sex,
    require_authoritative_key,
)

HOMEBOOK_FILE = "首页.xlsx"
CHARGES_FILE = "收费明细.csv"
RECORDS_FILE = "住院诊疗过程.txt"

SHEET_SETTLEMENT = "结算清单"
SHEET_DIAGNOSIS = "诊断与手术"
SHEET_HOMEPAGE = "病案首页"

_CHARGE_COLUMNS = ("项目码", "项目名称", "金额", "发生日期", "费用类别")

# 三张工作表的必需字段列：表头行定位后缺这些列就是数据不合格，
# 显式报 MISSING_FIELD，不静默补默认值。
_SETTLEMENT_REQUIRED_COLUMNS = ("病例号", "住院流水号", "医保结算等级")
_DIAGNOSIS_REQUIRED_COLUMNS = ("诊断名称", "诊断代码")
_HOMEPAGE_REQUIRED_COLUMNS = ("病例号", "性别", "年龄", "主要诊断名称", "主要诊断代码")

# 「诊断与手术」sheet 里名称→代码的成对列：名称有值而代码为空、
# 且代码格不在合并范围内时，是合并单元格错位的可疑信号，进 warnings。
_NAME_CODE_PAIRS = (("诊断名称", "诊断代码"), ("手术名称", "手术代码"))

# 规则 R2（手术操作条目非空时主手术操作有且只有一个）要用的标识列。
PRIMARY_SURGERY_COLUMN = "是否主手术操作"


def _resolve_merged_values(sheet: Any) -> list[list[Any]]:
    """把合并单元格展开成规则网格。

    只有落在合并范围内的单元格才继承左上角的值；范围之外的空格就是真空值，
    不做「向下补齐」——那会把上一行的手术名称错位填到下一行。
    """
    grid = [
        [cell.value for cell in row]
        for row in sheet.iter_rows()
    ]
    for merged in sheet.merged_cells.ranges:
        top_left = sheet.cell(row=merged.min_row, column=merged.min_col).value
        for row in range(merged.min_row, merged.max_row + 1):
            for col in range(merged.min_col, merged.max_col + 1):
                if grid[row - 1][col - 1] is None:
                    grid[row - 1][col - 1] = top_left
    return grid


def _merged_coverage(sheet: Any) -> set[tuple[int, int]]:
    """合并范围覆盖的 (行, 列) 0-based 坐标集合（含左上角本身）。

    用于区分「真空值」与「合并继承值」：数据区里名称有值而代码为空时，
    只有代码格**不在**任何合并范围内，才算可疑错位。
    """
    covered: set[tuple[int, int]] = set()
    for merged in sheet.merged_cells.ranges:
        for row in range(merged.min_row, merged.max_row + 1):
            for col in range(merged.min_col, merged.max_col + 1):
                covered.add((row - 1, col - 1))
    return covered


def _field_map(grid: list[list[Any]], header_row: int) -> dict[str, Any]:
    """把两行表头下的数据行读成「字段名 → 取值」。"""
    if len(grid) < header_row + 1:
        raise CaseBundleError("MISSING_HEADER", "表头行或数据行缺失")
    headers = grid[header_row - 1]
    values = grid[header_row]
    mapping: dict[str, Any] = {}
    for index, header in enumerate(headers):
        if header is None or str(header).strip() == "":
            continue
        mapping[str(header).strip()] = values[index] if index < len(values) else None
    return mapping


def _validate_header(
    sheet: dict[str, Any], sheet_name: str, required: tuple[str, ...], header_row: int = 2
) -> list[str]:
    """校验表头行定位与必需字段列，失败一律显式报错。

    两种失败要分得清：
    - 必需字段列在整张表里都找不到 → MISSING_FIELD（表样缺列）；
    - 必需字段列出现在别的行（表头行定位错）→ HEADER_MISREAD。
    """
    grid: list[list[Any]] = sheet["grid"]
    if len(grid) < header_row:
        raise CaseBundleError(
            "HEADER_MISREAD",
            f"{HOMEBOOK_FILE} 工作表「{sheet_name}」不足 {header_row} 行，无法定位表头行",
        )
    headers = [
        str(cell).strip() if cell is not None else "" for cell in grid[header_row - 1]
    ]
    missing = [name for name in required if name not in headers]
    if not missing:
        return headers
    # 缺的字段名是否出现在**其他行**：出现 → 表头行定位错；没出现 → 表样真缺列。
    found_elsewhere = any(
        str(cell).strip() in missing
        for row_index, row in enumerate(grid)
        if row_index != header_row - 1
        for cell in row
        if cell is not None and str(cell).strip()
    )
    if found_elsewhere:
        raise CaseBundleError(
            "HEADER_MISREAD",
            f"{HOMEBOOK_FILE} 工作表「{sheet_name}」表头行定位错："
            f"必需字段 {'、'.join(missing)} 未出现在第 {header_row} 行，而在其他行出现",
        )
    raise CaseBundleError(
        "MISSING_FIELD",
        f"{HOMEBOOK_FILE} 工作表「{sheet_name}」缺必需字段列：{'、'.join(missing)}",
    )


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _read_workbook_sheets(path: str) -> dict[str, dict[str, Any]]:
    """读工作簿，每张表给「展开后的网格 + 合并覆盖坐标」。

    网格供取值，覆盖坐标供错位检查：名称有值而代码为空时，
    要能认出这个代码格是不是本来就该被合并继承的。
    """
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(path, data_only=True)
    except Exception as exc:  # noqa: BLE001 - 读不动就显式报错
        raise CaseBundleError("XLSX_UNREADABLE", f"读不了 {HOMEBOOK_FILE}：{exc}") from exc
    try:
        return {
            ws.title: {
                "grid": _resolve_merged_values(ws),
                "covered": _merged_coverage(ws),
            }
            for ws in workbook.worksheets
        }
    finally:
        workbook.close()


def _parse_charges(path: str, warnings: list[str]) -> list[dict[str, Any]]:
    """读收费明细 CSV：编码探测 UTF-8 → GB18030；脏行显式标注。"""
    try:
        raw = open(path, "rb").read()
    except OSError as exc:
        raise CaseBundleError("CSV_UNREADABLE", f"读不了 {CHARGES_FILE}：{exc}") from exc

    text: str | None = None
    for encoding in ("utf-8", "gb18030"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise CaseBundleError(
            "CSV_ENCODING_UNKNOWN", f"{CHARGES_FILE} 既不是 UTF-8 也不是 GB18030"
        )

    rows = list(csv.reader(io.StringIO(text)))
    header_index = next(
        (index for index, row in enumerate(rows) if "项目码" in row),
        None,
    )
    if header_index is None:
        raise CaseBundleError("CSV_HEADER_NOT_FOUND", f"{CHARGES_FILE} 找不到表头行（项目码）")
    if header_index:
        warnings.append(
            f"{CHARGES_FILE} 表头前有 {header_index} 行非表头行，已按表头定位跳过"
        )

    header = [cell.strip() for cell in rows[header_index]]
    missing = [name for name in _CHARGE_COLUMNS if name not in header]
    if missing:
        raise CaseBundleError(
            "CSV_MISSING_COLUMN", f"{CHARGES_FILE} 缺列：{'、'.join(missing)}"
        )
    index_of = {name: header.index(name) for name in _CHARGE_COLUMNS}

    # 多表头错位检查：表头前若还有「与表头等宽、且含表头字段名」的行，
    # 说明文件里存在多行长得像表头的内容，表头定位可能认错了行。
    if header_index:
        for offset, preamble in enumerate(rows[:header_index], start=1):
            hits = [
                name
                for name in _CHARGE_COLUMNS
                if name in [cell.strip() for cell in preamble]
            ]
            if hits and len(preamble) == len(header):
                raise CaseBundleError(
                    "CSV_HEADER_MISREAD",
                    f"{CHARGES_FILE} 第 {offset} 行与表头等宽且含表头字段名"
                    f"（{'、'.join(hits)}），疑似多表头错位，拒绝该例",
                )

    charges: list[dict[str, Any]] = []
    for offset, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        if not row or all(not cell.strip() for cell in row):
            continue
        if "合计" in row[0] and len(row) != len(header):
            warnings.append(f"{CHARGES_FILE} 第 {offset} 行是汇总行，已按汇总行跳过")
            continue
        if row[0].strip() == "项目码":
            raise CaseBundleError(
                "CSV_HEADER_MISREAD",
                f"{CHARGES_FILE} 第 {offset} 行在数据区再次出现表头字段名「项目码」，"
                f"疑似表头错位或表头重复，拒绝该例",
            )
        if len(row) != len(header):
            raise CaseBundleError(
                "CSV_COLUMN_COUNT_MISMATCH",
                f"{CHARGES_FILE} 第 {offset} 行列数 {len(row)}，表头 {len(header)} 列",
            )

        raw_date = row[index_of["发生日期"]].strip()
        try:
            datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError:
            warnings.append(
                f"{CHARGES_FILE} 第 {offset} 行发生日期 {raw_date!r} 不是合法日期，按原值保留"
            )

        amount_text = row[index_of["金额"]].strip()
        if not amount_text:
            warnings.append(f"{CHARGES_FILE} 第 {offset} 行金额为空，按空值保留")

        charges.append(
            {
                "项目码": row[index_of["项目码"]].strip(),
                "名称": row[index_of["项目名称"]],
                "金额": normalize_amount(amount_text),
                "发生日期": raw_date,
                "费用类别": row[index_of["费用类别"]].strip(),
            }
        )
    return charges


def _parse_records(path: str, record_id: str) -> list[dict[str, Any]]:
    try:
        text = open(path, encoding="utf-8").read()
    except OSError as exc:
        raise CaseBundleError("RECORDS_UNREADABLE", f"读不了 {RECORDS_FILE}：{exc}") from exc
    return split_records(text, record_id)


def load_case_bundle(case_dir: str) -> tuple[CaseBundle, list[str]]:
    """读一个投递目录，归一成 CaseBundle。

    返回 (CaseBundle, 告警列表)。告警不是静默吞掉，而是随产物一起交回。
    """
    if not os.path.isdir(case_dir):
        raise CaseBundleError("CASE_DIR_MISSING", f"投递目录不存在：{case_dir}")

    warnings: list[str] = []
    homebook = os.path.join(case_dir, HOMEBOOK_FILE)
    charges_path = os.path.join(case_dir, CHARGES_FILE)
    records_path = os.path.join(case_dir, RECORDS_FILE)
    for path, name in (
        (homebook, HOMEBOOK_FILE),
        (charges_path, CHARGES_FILE),
        (records_path, RECORDS_FILE),
    ):
        if not os.path.isfile(path):
            raise CaseBundleError("FILE_MISSING", f"投递目录缺文件：{name}")

    sheets = _read_workbook_sheets(homebook)
    for required in (SHEET_SETTLEMENT, SHEET_DIAGNOSIS, SHEET_HOMEPAGE):
        if required not in sheets:
            raise CaseBundleError(
                "SHEET_MISSING", f"{HOMEBOOK_FILE} 缺工作表：{required}"
            )

    settlement_sheet = sheets[SHEET_SETTLEMENT]
    diagnosis_sheet = sheets[SHEET_DIAGNOSIS]
    homepage_sheet = sheets[SHEET_HOMEPAGE]

    _validate_header(settlement_sheet, SHEET_SETTLEMENT, _SETTLEMENT_REQUIRED_COLUMNS)
    _validate_header(diagnosis_sheet, SHEET_DIAGNOSIS, _DIAGNOSIS_REQUIRED_COLUMNS)
    _validate_header(homepage_sheet, SHEET_HOMEPAGE, _HOMEPAGE_REQUIRED_COLUMNS)

    settlement_raw = _field_map(settlement_sheet["grid"], 2)
    diagnosis_grid: list[list[Any]] = diagnosis_sheet["grid"]
    homepage_raw = _field_map(homepage_sheet["grid"], 2)

    case_no = _clean(settlement_raw.get("病例号"))
    seq_no = _clean(settlement_raw.get("住院流水号"))
    if not case_no:
        raise CaseBundleError("MISSING_AUTHORITATIVE_KEY", "病例号为空，拒绝该例")
    encounter_no = build_encounter_no(case_no, seq_no)

    # 「是否主手术操作」是 R2 的判定输入：有列就原样带入（"是"/""），
    # 缺列补 "" 并显式提示，不静默当它不存在。
    has_primary_surgery_column = (
        PRIMARY_SURGERY_COLUMN
        in [
            str(cell).strip() if cell is not None else ""
            for cell in diagnosis_grid[1]
        ]
        if len(diagnosis_grid) >= 2
        else False
    )
    if not has_primary_surgery_column:
        warnings.append(
            f"{HOMEBOOK_FILE} 工作表「{SHEET_DIAGNOSIS}」无「{PRIMARY_SURGERY_COLUMN}」列，"
            f"主手术操作标识缺失"
        )

    entries: list[dict[str, Any]] = []
    surgery_rows: list[dict[str, Any]] = []
    if len(diagnosis_grid) >= 3:
        headers = [str(cell).strip() if cell is not None else "" for cell in diagnosis_grid[1]]
        covered: set[tuple[int, int]] = diagnosis_sheet["covered"]
        column_index_of = {name: index for index, name in enumerate(headers) if name}
        for row_offset, row in enumerate(diagnosis_grid[2:], start=3):
            if not row or all(cell is None or str(cell).strip() == "" for cell in row):
                continue
            padded = list(row) + [None] * (len(headers) - len(row))
            record = {
                headers[index]: padded[index]
                for index in range(len(headers))
                if headers[index]
            }
            # 合并单元格错位哨兵：名称有值而代码为空、且代码格不在合并
            # 范围内——这种「半截行」不拒收，但必须显式写进 warnings。
            for name_field, code_field in _NAME_CODE_PAIRS:
                name_value = _clean(record.get(name_field))
                code_value = _clean(record.get(code_field))
                if name_value and not code_value:
                    code_col = column_index_of.get(code_field)
                    if code_col is None or (row_offset - 1, code_col) not in covered:
                        warnings.append(
                            f"{HOMEBOOK_FILE} 工作表「{SHEET_DIAGNOSIS}」第 {row_offset} 行："
                            f"{name_field}「{name_value}」有值而{code_field}为空，"
                            f"且该格不在合并范围内，疑似合并单元格错位，请人工复核"
                        )
            entries.append(
                {
                    "诊断类别": _clean(record.get("诊断类别")),
                    "名称": _clean(record.get("诊断名称")),
                    "代码": _clean(record.get("诊断代码")),
                    "是否主诊断": _clean(record.get("是否主诊断")),
                    "手术名称": _clean(record.get("手术名称")),
                    "手术代码": _clean(record.get("手术代码")),
                }
            )
            surgery_name = _clean(record.get("手术名称"))
            if surgery_name:
                surgery_rows.append(
                    {
                        "名称": surgery_name,
                        "代码": _clean(record.get("手术代码")),
                        # 缺列时已在上面显式告警，这里按 "" 带入，不猜值。
                        "是否主手术操作": (
                            _clean(record.get(PRIMARY_SURGERY_COLUMN))
                            if has_primary_surgery_column
                            else ""
                        ),
                    }
                )

    main_entries = [entry for entry in entries if entry["是否主诊断"] == "是"]
    surgery_entries = surgery_rows

    settlement = {
        "病例号": case_no,
        "住院流水号": seq_no,
        "医保结算等级": _clean(settlement_raw.get("医保结算等级")),
        # 日期口径统一走 normalize_date：格式对 + 日历上真实存在，非法显式拒收。
        "入院日期": normalize_date(settlement_raw.get("入院日期"), "入院日期"),
        "出院日期": normalize_date(settlement_raw.get("出院日期"), "出院日期"),
        "金额合计": normalize_amount(settlement_raw.get("金额合计")),
        "医保统筹基金支付": normalize_amount(settlement_raw.get("医保统筹基金支付")),
        "离院方式": _clean(settlement_raw.get("离院方式")),
        "拟接收机构名称": _clean(settlement_raw.get("拟接收机构名称")),
        "出院诊断条目": entries,
        "主诊断条目": main_entries,
        "手术操作条目": surgery_entries,
    }

    homepage = {
        "主诊断": {
            "名称": _clean(homepage_raw.get("主要诊断名称")),
            "代码": _clean(homepage_raw.get("主要诊断代码")),
        },
        "性别": normalize_sex(homepage_raw.get("性别")),
        "年龄": normalize_int(homepage_raw.get("年龄"), "年龄"),
    }

    charges = _parse_charges(charges_path, warnings)
    records = _parse_records(records_path, f"REC-{case_no}")

    bundle = CaseBundle(
        encounter_no=encounter_no,
        settlement=settlement,
        homepage=homepage,
        charges=charges,
        records=records,
        dict_version="未刷新",
        warnings=warnings,
    )
    require_authoritative_key(bundle)
    return bundle, warnings


def scan_inbox(
    inbox_dir: str,
) -> list[tuple[str, CaseBundle | None, list[dict[str, str]], list[str]]]:
    """扫描投递收件箱：inbox/ 下每个子目录是一个病例投递例。

    返回 [(case_dir, CaseBundle|None, errors, warnings)]：
    - 读成功的例：bundle 非 None，errors 为空，warnings 随产物交回；
    - 读失败的例：bundle 为 None，errors 收集显式错误码+消息
      （CaseBundleError 的 code/message；其他异常归为 UNEXPECTED_ERROR）。

    单个目录失败**不阻断**整批扫描——GUI 待办与 CLI 都靠这份清单
    把「哪几例收了、哪几例为什么没收」讲清楚。inbox 本身不存在
    则显式报 INBOX_MISSING，不返回空列表假装扫过了。
    """
    if not os.path.isdir(inbox_dir):
        raise CaseBundleError("INBOX_MISSING", f"inbox 目录不存在：{inbox_dir}")

    results: list[tuple[str, CaseBundle | None, list[dict[str, str]], list[str]]] = []
    for name in sorted(os.listdir(inbox_dir)):
        case_dir = os.path.join(inbox_dir, name)
        if not os.path.isdir(case_dir):
            continue  # 收件箱根下的散文件不是病例目录，跳过
        try:
            bundle, warnings = load_case_bundle(case_dir)
            results.append((case_dir, bundle, [], list(bundle.warnings or warnings)))
        except CaseBundleError as exc:
            results.append(
                (case_dir, None, [{"code": exc.code, "message": exc.message}], [])
            )
        except Exception as exc:  # noqa: BLE001 - 单例失败不阻断整批
            results.append(
                (
                    case_dir,
                    None,
                    [
                        {
                            "code": "UNEXPECTED_ERROR",
                            "message": f"{type(exc).__name__}: {exc}",
                        }
                    ],
                    [],
                )
            )
    return results
