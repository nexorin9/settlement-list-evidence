"""四路取数 conformance 一致性测试（T23）。

同一份脱敏合成源数据（`source_case/source_case.json`）派生的四种形态，走
**file_drop 目录投递 / EMR 只读接口 / HIS 只读 SQL 视图 / 字典注册表** 四条
真实读取路径，产出归一到同一 CaseBundle 结构后逐字段比对：

- encounter_no / settlement 各字段 / homepage / charges（金额 Decimal 规范化
  字符串比对）/ records（text 与 para_no 在文书内帧必须相等；start_index 按
  manifest 的 base_offset 显式换算）/ dict_version（以注册表产出为准）。
- 任一字段不等都会由 `conformance_diff` 报出**字段路径与两侧取值**，测试断言
  差异列表为空——一致性漂移不允许静默取其一。
- EMR 协议替身（httpx.MockTransport）与 SQL 连接工厂替身（sqlite3）只进
  tests/，产品缺省路径分别是真实 HTTP 端点与 oracledb。

已显式钉死的已知路径差异（不是静默吞掉，是写进断言供主 Agent 裁决）：

- file_drop 的「手术操作条目」带「是否主手术操作」键，sql_view 的派生只取
  「名称 + 代码」两键（src/settle_evidence/adapters/sql_view.py 的派生口径与
  其 docstring「与 file_drop 一致」的声明不符）；比对只覆盖四路共有键。
- file_drop 段落 start_index/para_no 是全篇全局偏移，EMR 是文书内偏移；
  换算基准由 make_conformance_fixture.build_manifest 显式落盘并逐条断言。
"""

from __future__ import annotations

import copy
import json
import os

import pytest

import make_conformance_fixture as fixture
from settle_evidence.evidence.splitter import split_records, verify_against_source

SNAPSHOT_PATH = fixture.SNAPSHOT_PATH


@pytest.fixture(scope="session")
def source_case() -> dict:
    return fixture.load_source_case()


@pytest.fixture(scope="session")
def four(source_case, tmp_path_factory):
    """现场生成四形态并走四条读取路径（不依赖 derived/ 是否提交）。"""
    work_dir = str(tmp_path_factory.mktemp("conformance_four"))
    return fixture.run_four_paths(source_case, work_dir)


# ---------------------------------------------------------------- 路径一：目录投递


def test_file_drop_path_reads_generated_fixture(source_case, four):
    """file_drop 读派生目录：字段齐全、切块不变量成立、干净样例无告警。"""
    bundle = four["file_drop"]["bundle"]
    case = source_case["case"]

    assert bundle.encounter_no == fixture.encounter_no_of(source_case)
    assert len(bundle.settlement) == 12
    assert bundle.settlement["病例号"] == case["case_no"]
    assert bundle.settlement["住院流水号"] == case["seq_no"]
    assert bundle.homepage["主诊断"]["代码"] == case["homepage"]["main_diag_code"]
    assert len(bundle.charges) == len(case["charges"])
    assert len(bundle.records) == fixture.build_manifest(source_case)["total_para_count"]
    assert four["file_drop"]["warnings"] == []
    assert bundle.warnings == []

    # 切块器不变量：段落拼接必须逐字符还原住院诊疗过程原文（生成器确定性产物）。
    text = fixture.records_text_of(source_case)
    assert verify_against_source(text, bundle.records) is True


# ---------------------------------------------------------------- 路径二：EMR（偏移换算）


def test_emr_path_paragraph_offsets_convert_explicitly(source_case, four):
    """EMR 文书内偏移 ↔ file_drop 全局偏移：显式换算并逐条断言。"""
    manifest = four["manifest"]
    emr_records = four["emr"]["result"].records
    case = source_case["case"]
    uniform_record_id = f"REC-{case['case_no']}"

    # file_drop 全篇统一记录号；EMR 按文书区分，映射由 manifest 给出。
    fd_bundle = four["file_drop"]["bundle"]
    assert {record["record_id"] for record in fd_bundle.records} == {uniform_record_id}
    doc_ids = [document["doc_record_id"] for document in manifest["documents"]]
    assert {record["record_id"] for record in emr_records} == set(doc_ids)
    assert four["emr"]["result"].degraded is False
    assert four["emr"]["result"].total_documents == len(case["documents"])
    assert four["emr"]["result"].pages_fetched == len(fixture.build_emr_pages(source_case))

    docs_by_id = {document["doc_record_id"]: document for document in manifest["documents"]}
    converted = 0
    for record in emr_records:
        document = docs_by_id[record["record_id"]]
        paragraph = next(
            para for para in document["paragraphs"] if para["doc_para_no"] == record["para_no"]
        )
        # 文本：fd.text == emr.text + suffix（文书间空行归前一段的显式换算）。
        assert paragraph["fd_text"] == paragraph["emr_text"] + paragraph["suffix"]
        assert record["text"] == paragraph["emr_text"]
        # start_index：全局偏移 = 文书基准偏移 + 文书内偏移。
        assert record["start_index"] == paragraph["emr_start_index"]
        assert paragraph["fd_start_index"] == document["base_offset"] + record["start_index"]
        # para_no：全局段号 = 文书基准段号 + 文书内段号 - 1（文书内帧相等）。
        assert paragraph["fd_para_no"] == document["base_para_no"] + record["para_no"] - 1
        # doc_type 两路一致（段首【文书类型】派生口径相同）。
        assert record["doc_type"] == paragraph["doc_type"]
        converted += 1

    assert converted == manifest["total_para_count"] == len(emr_records)

    # 每篇文书自身满足切块器不变量（EMR 路径的段落拼接还原整篇文书）。
    for document in manifest["documents"]:
        text = document["text"]
        doc_records = split_records(text, document["doc_record_id"])
        assert verify_against_source(text, doc_records) is True


# ---------------------------------------------------------------- 路径三：SQL 视图（逐字段）


def test_sql_path_matches_file_drop_field_by_field(source_case, four):
    """SQL 视图产出的 settlement/homepage/charges 与 file_drop 逐字段相等。"""
    fd_bundle = four["file_drop"]["bundle"]
    sql_bundle = four["sql"]["bundle"]

    assert sql_bundle.encounter_no == fd_bundle.encounter_no

    settlement_diffs = fixture.conformance_diff(
        fixture.normalize_settlement(fd_bundle.settlement),
        fixture.normalize_settlement(sql_bundle.settlement),
        "settlement",
    )
    assert settlement_diffs == [], f"settlement 一致性漂移：{settlement_diffs}"

    homepage_diffs = fixture.conformance_diff(
        fixture.normalize_homepage(fd_bundle.homepage),
        fixture.normalize_homepage(sql_bundle.homepage),
        "homepage",
    )
    assert homepage_diffs == [], f"homepage 一致性漂移：{homepage_diffs}"

    charges_diffs = fixture.conformance_diff(
        fixture.normalize_charges(fd_bundle.charges),
        fixture.normalize_charges(sql_bundle.charges),
        "charges",
    )
    assert charges_diffs == [], f"charges 一致性漂移：{charges_diffs}"

    # 金额是 Decimal 规范化字符串：两路同值（"4520.90" 与 4520.9 归一后相等）。
    assert fd_bundle.settlement["金额合计"] == pytest.approx(4520.90)
    assert fixture.canonical_amount(fd_bundle.settlement["金额合计"]) == "4520.9"
    assert fixture.canonical_amount(sql_bundle.settlement["金额合计"]) == "4520.9"


def test_surgery_entry_full_equality_across_paths(source_case, four):
    """手术操作条目四路全键相等（含「是否主手术操作」）。

    历史注记：本断言原为「已知路径差异钉死」——file_drop 带「是否主手术操作」
    键而 sql_view 派生只取名称+代码两键（R2 判定输入会在 SQL 路径误判
    「主手术操作缺失」）。主 Agent 裁决后已修复：sql_view 派生补该键
    （视图列经映射表 is_main_opera 取回；缺列时补空串+显式告警），
    比对从「共有键」升级为全键逐字段相等——适配层只隔离差异、不改变语义。
    """
    fd_ops = four["file_drop"]["bundle"].settlement["手术操作条目"]
    sql_ops = four["sql"]["bundle"].settlement["手术操作条目"]

    assert fd_ops and sql_ops
    assert all("是否主手术操作" in entry for entry in fd_ops)
    assert all("是否主手术操作" in entry for entry in sql_ops)
    # 全键（名称/代码/是否主手术操作）逐字段相等，不再放过任何一键。
    assert fixture.conformance_diff(fd_ops, sql_ops, "手术操作条目.全键") == []


# ---------------------------------------------------------------- 路径四：注册表（版本供给）


def test_registry_supplies_dict_version_and_covers_case_codes(source_case, four):
    """字典注册表是版本供给：版本号已知、与源数据一致，条目码表覆盖病例用码。"""
    registry = four["registry"]["results"]
    expected_version = source_case["registry"]["version"]

    for domain, result in registry.items():
        assert result.success is True
        assert result.keep_previous is False
        assert result.version_known is True
        assert result.version == expected_version

    coverage_diffs = fixture.registry_coverage_diff(source_case, registry)
    assert coverage_diffs == [], f"注册表条目码表漂移：{coverage_diffs}"

    # dict_version 口径：注册表产出为准，其余三路原始值「未刷新」、归一后同值。
    assert four["file_drop"]["bundle"].dict_version == "未刷新"
    assert four["sql"]["bundle"].dict_version == "未刷新"
    comparison = fixture.build_comparison(four)
    version_group = comparison["dict_version"]
    assert len(set(version_group.values())) == 1
    assert version_group["registry_icd10"] == expected_version


# ---------------------------------------------------------------- 四路归一总比对


def test_four_path_normalized_diffs_empty(four):
    """全部比对组两两差异为空——四路同源性成立。"""
    comparison = fixture.build_comparison(four)
    diffs = fixture.diff_all(comparison)
    assert diffs == {}, f"四路一致性漂移：{diffs}"


def test_conformance_diff_reports_injected_drift_with_both_values(four):
    """漂移检测不静默：注入差异必须报出字段路径与两侧取值。"""
    comparison = fixture.build_comparison(four)

    # 注入 1：改一行收费金额。
    drifted = copy.deepcopy(comparison)
    drifted["charges"]["file_drop"][2]["金额"] = "999"
    diffs = fixture.conformance_diff(
        drifted["charges"]["file_drop"], drifted["charges"]["sql"], "charges"
    )
    assert len(diffs) == 1
    assert "charges[2].金额" in diffs[0]
    assert "left='999'" in diffs[0] and "right='320'" in diffs[0]

    # 注入 2：改一段文书文本。
    drifted = copy.deepcopy(comparison)
    drifted["records"]["emr"][1]["text"] = drifted["records"]["emr"][1]["text"] + "漂移"
    diffs = fixture.conformance_diff(
        drifted["records"]["file_drop"], drifted["records"]["emr"], "records"
    )
    assert diffs and any("records[1].text" in item for item in diffs)

    # 注入 3：键缺失也要报（left 缺 / right 缺）。
    diffs = fixture.conformance_diff({"a": 1}, {"a": 1, "b": 2}, "$")
    assert diffs == ["$.b: left 缺失，right=2"]
    diffs = fixture.conformance_diff({"a": 1, "b": 2}, {"a": 1}, "$")
    assert diffs == ["$.b: right 缺失，left=2"]


def test_snapshot_regenerates_stably(source_case, four, tmp_path):
    """快照可重跑复现：重新生成四路比对快照与已提交快照逐字段一致。"""
    work_dir = str(tmp_path / "rerun")
    os.makedirs(work_dir, exist_ok=True)
    four_rerun = fixture.run_four_paths(source_case, work_dir)
    regenerated = fixture.build_snapshot(four_rerun, source_case)

    assert regenerated["diffs"] == {}
    with open(SNAPSHOT_PATH, encoding="utf-8") as handle:
        committed = json.load(handle)
    assert regenerated == committed, "快照漂移：重跑生成结果与已提交快照不一致"


def test_generator_reproduces_equivalent_file_drop_dir(source_case, four, tmp_path):
    """生成器重跑产物语义稳定：重新派生的目录读出的 bundle 与现场一致。"""
    work_dir = str(tmp_path / "filedrop_rerun")
    fixture.build_file_drop_dir(work_dir, source_case)
    bundle_rerun, warnings_rerun = fixture.load_case_bundle(work_dir)
    bundle = four["file_drop"]["bundle"]

    assert bundle_rerun.encounter_no == bundle.encounter_no
    assert fixture.conformance_diff(
        fixture.normalize_settlement(bundle_rerun.settlement),
        fixture.normalize_settlement(bundle.settlement),
        "settlement",
    ) == []
    assert fixture.conformance_diff(
        fixture.normalize_charges(bundle_rerun.charges),
        fixture.normalize_charges(bundle.charges),
        "charges",
    ) == []
    assert bundle_rerun.records == bundle.records
    assert warnings_rerun == four["file_drop"]["warnings"]
