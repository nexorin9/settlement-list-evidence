"""T20 回归：收费明细 CSV 路径（GB18030 生僻字 + 脏行 + 超长字段）。

四条正常断言：生僻字原样读回、脏行显式报错（告警含行号与原因）、
金额精度是 Decimal 而非浮点、超长字段不截断。
失败路径：编码不可识别、缺列、多表头错位、列数不符、非法金额，
每条断言显式错误码。坏样例全部 tmp_path 现构，不动样例源文件。
"""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from settle_evidence.adapters.contract import CaseBundleError
from settle_evidence.adapters.file_drop import (
    CHARGES_FILE,
    _parse_charges,
    load_case_bundle,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASE_DIR = os.path.join(ROOT, "tests", "samples", "case_001")
SAMPLE_CSV = os.path.join(CASE_DIR, CHARGES_FILE)

HEADER = "项目码,项目名称,金额,发生日期,费用类别"


def _write_csv(tmp_path, text, encoding="utf-8"):
    """在 tmp_path 下写一个 CSV，返回路径。"""
    path = os.path.join(str(tmp_path), CHARGES_FILE)
    with open(path, "wb") as handle:
        handle.write(text.encode(encoding))
    return path


def _parse(path):
    warnings: list[str] = []
    charges = _parse_charges(path, warnings)
    return charges, warnings


# --------------------------------------------------------------------------
# 正常路径四条断言（前三条用现构样例，第四条用真实形态样例 case_001）
# --------------------------------------------------------------------------

def test_rare_characters_roundtrip_intact():
    """GB18030 生僻字麝香/蟾酥/蕲蛇原样读回，不丢字、不改字。"""
    charges, _ = _parse(SAMPLE_CSV)
    names = {str(row["名称"]) for row in charges}
    assert "麝香注射液" in names
    assert "蟾酥注射液" in names
    assert "蕲蛇注射液" in names


def test_dirty_rows_reported_with_lineno_and_reason():
    """脏行不静默跳过：告警文案带行号与原因。"""
    _, warnings = _parse(SAMPLE_CSV)
    joined = "；".join(warnings)
    # 样例里：第 21 行金额为空、第 22 行日期 2026-02-30 不合法、第 23 行汇总行
    assert "第 21 行" in joined and "金额为空" in joined
    assert "第 22 行" in joined and "不是合法日期" in joined
    assert "第 23 行" in joined and "汇总行" in joined


def test_amount_is_decimal_not_float(tmp_path):
    """金额归一成 Decimal('1234.56')，不得是浮点近似；五字段齐全。"""
    path = _write_csv(
        tmp_path,
        f"{HEADER}\n"
        "010101001,床位费(普通病房),1234.56,2026-03-01,床位费\n"
        "010101002,诊察费,0.1,2026-03-01,诊察费\n",
    )
    charges, _ = _parse(path)
    assert isinstance(charges[0]["金额"], Decimal)
    assert charges[0]["金额"] == Decimal("1234.56")
    assert charges[1]["金额"] == Decimal("0.1")
    assert set(charges[0].keys()) == {"项目码", "名称", "金额", "发生日期", "费用类别"}


def test_long_field_not_truncated():
    """600 字级超长项目名称不截断。"""
    charges, _ = _parse(SAMPLE_CSV)
    longest = max(len(str(row["名称"])) for row in charges)
    assert longest > 500, f"超长字段被截断了，实际最长 {longest}"
    assert any(str(row["名称"]).startswith("一次性使用无菌中心静脉导管") for row in charges)


# --------------------------------------------------------------------------
# 失败路径：编码不可识别 / 缺列 / 多表头错位 / 列数不符 / 非法金额
# --------------------------------------------------------------------------

def test_encoding_unknown_raises(tmp_path):
    """既不是 UTF-8 也不是 GB18030（UTF-16 带 BOM）→ CSV_ENCODING_UNKNOWN。"""
    path = os.path.join(str(tmp_path), CHARGES_FILE)
    with open(path, "wb") as handle:
        handle.write(f"{HEADER}\n0101,床位费,450.00,2026-03-01,床位费\n".encode("utf-16"))
    with pytest.raises(CaseBundleError) as excinfo:
        _parse(path)
    assert excinfo.value.code == "CSV_ENCODING_UNKNOWN"


def test_missing_column_raises(tmp_path):
    """缺「费用类别」列 → CSV_MISSING_COLUMN，不补默认值。"""
    path = _write_csv(
        tmp_path,
        "项目码,项目名称,金额,发生日期\n0101,床位费,450.00,2026-03-01\n",
    )
    with pytest.raises(CaseBundleError) as excinfo:
        _parse(path)
    assert excinfo.value.code == "CSV_MISSING_COLUMN"
    assert "费用类别" in excinfo.value.message


def test_preamble_header_like_row_raises_header_misread(tmp_path):
    """表头前存在与表头等宽、且含表头字段名的行 → CSV_HEADER_MISREAD。"""
    path = _write_csv(
        tmp_path,
        "项目名称,金额,发生日期,费用类别,备注\n"  # 5 列、含字段名、无项目码
        f"{HEADER}\n"
        "0101,床位费,450.00,2026-03-01,床位费\n",
    )
    with pytest.raises(CaseBundleError) as excinfo:
        _parse(path)
    assert excinfo.value.code == "CSV_HEADER_MISREAD"
    assert "多表头错位" in excinfo.value.message


def test_repeated_header_in_data_raises_header_misread(tmp_path):
    """数据区再次出现「项目码」表头行 → CSV_HEADER_MISREAD，不当数据收。"""
    path = _write_csv(
        tmp_path,
        f"{HEADER}\n"
        "0101,床位费,450.00,2026-03-01,床位费\n"
        f"{HEADER}\n"  # 误重复的表头
        "0102,诊察费,180.00,2026-03-01,诊察费\n",
    )
    with pytest.raises(CaseBundleError) as excinfo:
        _parse(path)
    assert excinfo.value.code == "CSV_HEADER_MISREAD"
    assert "数据区" in excinfo.value.message


def test_column_count_mismatch_raises(tmp_path):
    """数据行列数与表头不符 → CSV_COLUMN_COUNT_MISMATCH，带行号。"""
    path = _write_csv(
        tmp_path,
        f"{HEADER}\n"
        "0101,床位费,450.00\n",  # 只有 3 列
    )
    with pytest.raises(CaseBundleError) as excinfo:
        _parse(path)
    assert excinfo.value.code == "CSV_COLUMN_COUNT_MISMATCH"
    assert "第 2 行" in excinfo.value.message


def test_invalid_amount_text_raises_invalid_amount(tmp_path):
    """非法金额文本报错（INVALID_AMOUNT）；空金额才是保留 None + 告警。"""
    path = _write_csv(
        tmp_path,
        f"{HEADER}\n"
        "0101,床位费,待定,2026-03-01,床位费\n",
    )
    with pytest.raises(CaseBundleError) as excinfo:
        _parse(path)
    assert excinfo.value.code == "INVALID_AMOUNT"


def test_empty_amount_kept_as_none_with_warning(tmp_path):
    """空金额保留为 None + 告警，不拒收、不补 0。"""
    path = _write_csv(
        tmp_path,
        f"{HEADER}\n"
        "0101,静脉高营养液治疗,,2026-03-01,治疗费\n",
    )
    charges, warnings = _parse(path)
    assert charges[0]["金额"] is None
    assert any("金额为空" in item for item in warnings)


def test_load_case_bundle_charges_five_fields_via_full_path():
    """整目录路径下 charges 五字段齐全（项目码/名称/金额/发生日期/费用类别）。"""
    bundle, _ = load_case_bundle(CASE_DIR)
    assert bundle.charges
    for row in bundle.charges:
        assert set(row.keys()) == {"项目码", "名称", "金额", "发生日期", "费用类别"}
    assert all(
        row["金额"] is None or isinstance(row["金额"], (Decimal, int, float))
        for row in bundle.charges
    )