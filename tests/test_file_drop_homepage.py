"""T5 回归：file_drop 首页路径（两行表头 + 合并单元格）的正常与失败路径。

约定：
- 正常路径用真实形态样例 case_001 做字段断言；
- 失败路径全部用 tmp_path 现构坏样例，每条断言显式错误码；
- 一律不静默兜底、不补默认值——错误码清单见各用例。
"""

from __future__ import annotations

import os

import pytest
from openpyxl import Workbook

from settle_evidence.adapters.contract import (
    CaseBundleError,
    normalize_date,
    normalize_sex,
)
from settle_evidence.adapters.file_drop import (
    CHARGES_FILE,
    load_case_bundle,
    scan_inbox,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")


# --------------------------------------------------------------------------
# 坏样例构造工具：按「第 1 行分类表头 + 第 2 行字段表头 + 数据行」的真实形态
# --------------------------------------------------------------------------

def _default_settlement_rows():
    return [
        ["清单标识", None, None, "住院诊疗信息", None, "医疗收费信息", None],
        ["病例号", "住院流水号", "医保结算等级", "入院日期", "出院日期", "金额合计", "医保统筹基金支付"],
        ["C-001", "S-01", "三级甲等", "2026-03-01", "2026-03-12", 100.0, 50.0],
    ]


def _default_diagnosis_rows():
    return [
        ["出院诊断", None, None, None, "手术及操作", None],
        ["诊断类别", "诊断名称", "诊断代码", "是否主诊断", "手术名称", "手术代码"],
        ["出院诊断", "急性心肌梗死", "I21.0", "是", None, None],
    ]


def _default_homepage_rows():
    return [
        ["病案首页基本信息", None, None, "出院诊断", None],
        ["病例号", "性别", "年龄", "主要诊断名称", "主要诊断代码"],
        ["C-001", "男", 67, "急性心肌梗死", "I21.0"],
    ]


def _build_homebook(
    path,
    settlement_rows=None,
    diagnosis_rows=None,
    homepage_rows=None,
    omit_sheets=(),
):
    """构造首页.xlsx；rows 为 None 的表用默认合法内容，omit_sheets 可抽表。"""
    wb = Workbook()
    specs = [
        (SHEET_SETTLEMENT, settlement_rows, _default_settlement_rows),
        (SHEET_DIAGNOSIS, diagnosis_rows, _default_diagnosis_rows),
        (SHEET_HOMEPAGE, homepage_rows, _default_homepage_rows),
    ]
    first = True
    for title, rows, default in specs:
        if title in omit_sheets:
            if first:
                # 第一张表被抽掉时，把后续表提前顶上，避免空工作簿
                continue
            continue
        ws = wb.active if first else wb.create_sheet()
        ws.title = title
        first = False
        for row in (rows if rows is not None else default()):
            ws.append(row)
    wb.save(path)


SHEET_SETTLEMENT = "结算清单"
SHEET_DIAGNOSIS = "诊断与手术"
SHEET_HOMEPAGE = "病案首页"


def _make_case(tmp_path, name="case_x", **homebook_kwargs):
    """拼一个完整投递目录：首页.xlsx 可按 kwargs 做坏，CSV/文书给最小合法内容。"""
    case_dir = tmp_path / name
    case_dir.mkdir()
    _build_homebook(str(case_dir / "首页.xlsx"), **homebook_kwargs)
    (case_dir / "收费明细.csv").write_text(
        "项目码,项目名称,金额,发生日期,费用类别\n"
        "010101001,床位费(普通病房),450.00,2026-03-01,床位费\n",
        encoding="utf-8",
    )
    (case_dir / "住院诊疗过程.txt").write_text(
        "【入院记录】\n患者男，67岁。因胸痛入院。\n", encoding="utf-8"
    )
    return str(case_dir)


# --------------------------------------------------------------------------
# 正常路径：case_001 首页字段断言
# --------------------------------------------------------------------------

def test_case_001_homepage_fields():
    bundle, warnings = load_case_bundle(CASE_DIR)

    assert bundle.encounter_no == "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01"
    assert bundle.dict_version == "未刷新"

    settlement = bundle.settlement
    assert settlement["病例号"] == "EXAMPLE-CASE-0001"
    assert settlement["住院流水号"] == "EXAMPLE-SEQ-01"
    assert settlement["医保结算等级"] == "三级甲等"
    assert settlement["入院日期"] == "2026-03-01"
    assert settlement["出院日期"] == "2026-03-12"
    assert settlement["金额合计"] == pytest.approx(128640.55)
    assert settlement["医保统筹基金支付"] == pytest.approx(72310.4)
    assert settlement["离院方式"] == "1"
    assert settlement["拟接收机构名称"] == ""
    assert len(settlement["出院诊断条目"]) == 4
    assert len(settlement["主诊断条目"]) == 2

    homepage = bundle.homepage
    assert homepage["主诊断"]["名称"] == "急性ST段抬高型心肌梗死"
    assert homepage["主诊断"]["代码"] == "I21.0"
    assert homepage["性别"] == "男"
    assert homepage["年龄"] == 67

    # 样例本身干净：合并单元格继承正确，不得出现错位告警
    assert not any("错位" in item for item in warnings)


def test_case_001_primary_surgery_column_carried():
    """case_001 的诊断与手术 sheet 带「是否主手术操作」列：
    手术条目原样带入 "是"，不得出现缺列告警。"""
    bundle, warnings = load_case_bundle(CASE_DIR)
    assert not any("主手术操作标识缺失" in item for item in warnings)
    surgery = bundle.settlement["手术操作条目"]
    assert surgery == [
        {
            "名称": "冠状动脉造影及经皮冠状动脉腔内血管成形术",
            "代码": "36.0701",
            "是否主手术操作": "是",
        }
    ]


def test_missing_primary_surgery_column_warns(tmp_path):
    """诊断与手术 sheet 没有「是否主手术操作」列：
    手术条目补 "" 并显式告警，不静默当它不存在。"""
    case_dir = _make_case(tmp_path, name="case_no_marker")
    bundle, warnings = load_case_bundle(case_dir)
    joined = "；".join(warnings)
    assert "是否主手术操作" in joined
    assert "主手术操作标识缺失" in joined
    for entry in bundle.settlement["手术操作条目"]:
        assert entry["是否主手术操作"] == ""


def test_primary_surgery_column_carried_when_present(tmp_path):
    """有「是否主手术操作」列时原样带入手术操作条目（"是"/"" 不加工）。"""
    diagnosis_rows = [
        ["出院诊断", None, None, None, "手术及操作", None, None],
        ["诊断类别", "诊断名称", "诊断代码", "是否主诊断", "手术名称", "手术代码", "是否主手术操作"],
        ["出院诊断", "急性心肌梗死", "I21.0", "是", "冠状动脉造影术", "36.0701", "是"],
        ["出院诊断", "高血压3级", "I10.05", "否", "阑尾切除术", "47.0900", ""],
    ]
    case_dir = _make_case(tmp_path, diagnosis_rows=diagnosis_rows)
    bundle, warnings = load_case_bundle(case_dir)

    assert not any("主手术操作标识缺失" in item for item in warnings)
    surgery = bundle.settlement["手术操作条目"]
    assert surgery == [
        {"名称": "冠状动脉造影术", "代码": "36.0701", "是否主手术操作": "是"},
        {"名称": "阑尾切除术", "代码": "47.0900", "是否主手术操作": ""},
    ]


# --------------------------------------------------------------------------
# 失败路径：每个错误码至少一条断言
# --------------------------------------------------------------------------

def test_missing_required_column_raises_missing_field(tmp_path):
    """结算清单 sheet 缺「医保结算等级」列 → MISSING_FIELD。"""
    settlement_rows = [
        ["清单标识", None, None],
        ["病例号", "住院流水号", "入院日期"],
        ["C-001", "S-01", "2026-03-01"],
    ]
    case_dir = _make_case(tmp_path, settlement_rows=settlement_rows)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "MISSING_FIELD"
    assert "医保结算等级" in excinfo.value.message


def test_header_misread_raises_header_misread(tmp_path):
    """字段表头落在第 1 行、代码按第 2 行读 → 表头行定位错 → HEADER_MISREAD。"""
    settlement_rows = [
        ["病例号", "住院流水号", "医保结算等级", "入院日期", "出院日期", "金额合计", "医保统筹基金支付"],
        ["C-001", "S-01", "三级甲等", "2026-03-01", "2026-03-12", 100.0, 50.0],
    ]
    case_dir = _make_case(tmp_path, settlement_rows=settlement_rows)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "HEADER_MISREAD"
    assert "表头行定位错" in excinfo.value.message


def test_missing_case_no_value_rejects(tmp_path):
    """「病例号」列在但取值为空 → MISSING_AUTHORITATIVE_KEY（列缺失才是 MISSING_FIELD）。"""
    settlement_rows = [
        ["清单标识", None, None, "住院诊疗信息", None, "医疗收费信息", None],
        ["病例号", "住院流水号", "医保结算等级", "入院日期", "出院日期", "金额合计", "医保统筹基金支付"],
        [None, "S-01", "三级甲等", "2026-03-01", "2026-03-12", 100.0, 50.0],
    ]
    case_dir = _make_case(tmp_path, settlement_rows=settlement_rows)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "MISSING_AUTHORITATIVE_KEY"


def test_homebook_is_csv_text_raises_xlsx_unreadable(tmp_path):
    """首页.xlsx 实为 csv 文本 → XLSX_UNREADABLE，不装 read 不动就过。"""
    case_dir = tmp_path / "case_csv"
    case_dir.mkdir()
    (case_dir / "首页.xlsx").write_text("病例号,性别\nC-001,男\n", encoding="utf-8")
    (case_dir / "收费明细.csv").write_text(
        "项目码,项目名称,金额,发生日期,费用类别\n", encoding="utf-8"
    )
    (case_dir / "住院诊疗过程.txt").write_text("【入院记录】\n患者男。\n", encoding="utf-8")
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(str(case_dir))
    assert excinfo.value.code == "XLSX_UNREADABLE"


def test_homebook_corrupted_bytes_raises_xlsx_unreadable(tmp_path):
    """首页.xlsx 是损坏的二进制 → XLSX_UNREADABLE。"""
    case_dir = _make_case(tmp_path, name="case_corrupt")
    with open(os.path.join(case_dir, "首页.xlsx"), "wb") as handle:
        handle.write(b"\x00\x01\x02 not a zip at all")
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "XLSX_UNREADABLE"


def test_sheet_missing_raises(tmp_path):
    """首页.xlsx 缺「病案首页」工作表 → SHEET_MISSING。"""
    case_dir = _make_case(tmp_path, omit_sheets=(SHEET_HOMEPAGE,))
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "SHEET_MISSING"
    assert SHEET_HOMEPAGE in excinfo.value.message


def test_merged_misalignment_writes_warning(tmp_path):
    """名称有值而代码为空、且不在合并范围 → 可疑错位进 warnings（含行号与原因）。"""
    diagnosis_rows = [
        ["出院诊断", None, None, None, "手术及操作", None],
        ["诊断类别", "诊断名称", "诊断代码", "是否主诊断", "手术名称", "手术代码"],
        ["出院诊断", "高血压3级（极高危）", None, "是", None, None],
    ]
    case_dir = _make_case(tmp_path, diagnosis_rows=diagnosis_rows)
    bundle, warnings = load_case_bundle(case_dir)
    joined = "；".join(warnings)
    assert "第 3 行" in joined
    assert "疑似合并单元格错位" in joined
    assert "诊断代码" in joined
    # 告警不拒收：该例仍然读得出来
    assert bundle.encounter_no == "C-001-S-01"


def test_invalid_admission_date_raises_invalid_date(tmp_path):
    """入院日期不是 YYYY-MM-DD → INVALID_DATE，不静默保留原值。"""
    settlement_rows = [
        ["清单标识", None, None, "住院诊疗信息", None, "医疗收费信息", None],
        ["病例号", "住院流水号", "医保结算等级", "入院日期", "出院日期", "金额合计", "医保统筹基金支付"],
        ["C-001", "S-01", "三级甲等", "2026/03/01", "2026-03-12", 100.0, 50.0],
    ]
    case_dir = _make_case(tmp_path, settlement_rows=settlement_rows)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "INVALID_DATE"
    assert "入院日期" in excinfo.value.message


def test_invalid_sex_raises_invalid_sex(tmp_path):
    """性别认不得的取值 → INVALID_SEX，不猜。"""
    homepage_rows = [
        ["病案首页基本信息", None, None, "出院诊断", None],
        ["病例号", "性别", "年龄", "主要诊断名称", "主要诊断代码"],
        ["C-001", "未知", 67, "急性心肌梗死", "I21.0"],
    ]
    case_dir = _make_case(tmp_path, homepage_rows=homepage_rows)
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "INVALID_SEX"


# --------------------------------------------------------------------------
# contract 归一化工具单测（file_drop 与后续适配层共用）
# --------------------------------------------------------------------------

def test_normalize_date_accepts_valid_and_rejects_invalid():
    assert normalize_date("2026-03-01", "入院日期") == "2026-03-01"
    assert normalize_date(" 2026-03-01 ", "入院日期") == "2026-03-01"
    assert normalize_date(None) == ""
    assert normalize_date("") == ""
    for bad in ("2026/03/01", "2026-02-30", "2026-3-1", "昨天", "20260301"):
        with pytest.raises(CaseBundleError) as excinfo:
            normalize_date(bad, "入院日期")
        assert excinfo.value.code == "INVALID_DATE"


def test_normalize_date_accepts_datetime_objects():
    from datetime import datetime

    assert normalize_date(datetime(2026, 3, 1), "入院日期") == "2026-03-01"


def test_normalize_sex_maps_aliases():
    assert normalize_sex("男") == "男"
    assert normalize_sex("男性") == "男"
    assert normalize_sex("m") == "男"
    assert normalize_sex("女") == "女"
    assert normalize_sex(" 女性 ") == "女"
    assert normalize_sex(None) == ""
    assert normalize_sex("") == ""
    with pytest.raises(CaseBundleError) as excinfo:
        normalize_sex("未知")
    assert excinfo.value.code == "INVALID_SEX"


# --------------------------------------------------------------------------
# scan_inbox：批量扫描，单目录失败不阻断整批
# --------------------------------------------------------------------------

def test_scan_inbox_missing_dir_raises(tmp_path):
    with pytest.raises(CaseBundleError) as excinfo:
        scan_inbox(str(tmp_path / "no_such_inbox"))
    assert excinfo.value.code == "INBOX_MISSING"


def test_scan_inbox_does_not_block_batch(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    _make_case(inbox, name="case_good")
    _make_case(
        inbox,
        name="case_bad",
        settlement_rows=[
            ["清单标识", None, None],
            ["病例号", "住院流水号", "入院日期"],
            ["C-002", "S-02", "2026-03-01"],
        ],
    )
    # 收件箱根下的散文件不是病例目录，跳过
    (inbox / "readme.txt").write_text("这不是病例", encoding="utf-8")

    results = scan_inbox(str(inbox))

    assert [os.path.basename(case_dir) for case_dir, *_ in results] == [
        "case_bad",
        "case_good",
    ]
    bad_dir, bad_bundle, bad_errors, bad_warnings = results[0]
    assert bad_bundle is None
    assert bad_errors and bad_errors[0]["code"] == "MISSING_FIELD"
    assert "医保结算等级" in bad_errors[0]["message"]
    assert bad_warnings == []

    good_dir, good_bundle, good_errors, good_warnings = results[1]
    assert good_bundle is not None
    assert good_bundle.encounter_no == "C-001-S-01"
    assert good_errors == []


def test_scan_inbox_empty_dir_returns_empty_list(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    assert scan_inbox(str(inbox)) == []


def test_case_dir_missing_raises(tmp_path):
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(str(tmp_path / "no_such_case"))
    assert excinfo.value.code == "CASE_DIR_MISSING"


def test_file_missing_raises(tmp_path):
    """投递目录缺收费明细.csv → FILE_MISSING，不静默当空清单。"""
    case_dir = _make_case(tmp_path, name="case_no_csv")
    os.remove(os.path.join(case_dir, "收费明细.csv"))
    with pytest.raises(CaseBundleError) as excinfo:
        load_case_bundle(case_dir)
    assert excinfo.value.code == "FILE_MISSING"
    assert CHARGES_FILE in excinfo.value.message


def test_scan_inbox_unexpected_error_does_not_block(monkeypatch, tmp_path):
    """非 CaseBundleError 的意外异常也收进 errors（UNEXPECTED_ERROR），不阻断整批。"""
    import settle_evidence.adapters.file_drop as file_drop

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    _make_case(inbox, name="case_ok")

    real_load = file_drop.load_case_bundle

    def flaky_load(case_dir):
        if os.path.basename(case_dir) == "case_ok":
            raise RuntimeError("模拟意外崩溃")
        return real_load(case_dir)

    monkeypatch.setattr(file_drop, "load_case_bundle", flaky_load)
    results = scan_inbox(str(inbox))
    assert len(results) == 1
    _, bundle, errors, _ = results[0]
    assert bundle is None
    assert errors[0]["code"] == "UNEXPECTED_ERROR"
    assert "模拟意外崩溃" in errors[0]["message"]
