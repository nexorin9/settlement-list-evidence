"""生成真实形态样例目录 tests/samples/case_001/。

样例不是随手捏的理想数据：Excel 两行表头 + 合并单元格、CSV 用 GB18030 编码且
含生僻字与脏行、文书是多段住院诊疗过程。脚本可重跑，产物可复现。

    python3 scripts/make_sample_case.py
"""

from __future__ import annotations

import os

from openpyxl import Workbook

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)
CASE_DIR = os.path.join(PROJECT_ROOT, "tests", "samples", "case_001")

CASE_NO = "EXAMPLE-CASE-0001"
SEQ_NO = "EXAMPLE-SEQ-01"

LONG_ITEM_NAME = (
    "一次性使用无菌中心静脉导管(带连接器)"
    + "·" * 3
    + "加压注射延长管(一次性)"
    + "·" * 3
    + "微量泵延长管(一次性)"
    + "·" * 3
    + "桡动脉压迫器(可调节型)"
    + "·" * 3
    + "医用制氧雾化吸入器(成人型)"
    + "·" * 3
    + "一次性使用心电电极片(5导联)"
) * 6

CHARGE_ROWS = [
    ("010101001", "床位费(普通病房)", "450.00", "2026-03-01", "床位费"),
    ("010101002", "诊察费(住院每日一次)", "180.00", "2026-03-01", "诊察费"),
    ("010302001", "心电图检查费", "45.00", "2026-03-01", "检查费"),
    ("010401001", "心肌酶谱测定", "156.00", "2026-03-01", "化验费"),
    ("010501001", "静脉输液(含药物配置)", "320.00", "2026-03-02", "治疗费"),
    ("030101001", "冠状动脉造影术", "4200.00", "2026-03-05", "手术费"),
    ("030101002", "经皮冠状动脉腔内血管成形术", "18600.00", "2026-03-05", "手术费"),
    ("030201001", "心脏重症监护床位护理", "2160.00", "2026-03-06", "护理费"),
    ("020101001", "一次性使用无菌注射器(带针)", "96.00", "2026-03-01", "卫生材料费"),
    ("010501002", "麝香注射液", "88.60", "2026-03-03", "西药费"),
    ("010501003", "蟾酥注射液", "72.30", "2026-03-03", "西药费"),
    ("010501004", "蕲蛇注射液", "64.80", "2026-03-04", "西药费"),
    ("010501005", "复方苦参注射液", "58.20", "2026-03-04", "西药费"),
    ("010601001", "中药饮片(配方颗粒)", "268.00", "2026-03-07", "中药饮片费"),
    ("010701001", "中成药费", "312.00", "2026-03-07", "中成药费"),
    ("010801001", "一般诊疗费", "540.00", "2026-03-12", "一般诊疗费"),
    ("010901001", "住院挂号费", "15.00", "2026-03-01", "挂号费"),
    ("020101002", LONG_ITEM_NAME, "1288.00", "2026-03-08", "卫生材料费"),
    ("010501006", "静脉高营养液治疗(部分医嘱缺金额)", "", "2026-03-09", "治疗费"),
    ("010501007", "心电监护(收费日期待核对)", "120.00", "2026-02-30", "治疗费"),
]


def _write_homebook(path: str) -> None:
    workbook = Workbook()

    settlement = workbook.active
    settlement.title = "结算清单"
    settlement["A1"] = "清单标识"
    settlement.merge_cells("A1:C1")
    settlement["D1"] = "住院诊疗信息"
    settlement.merge_cells("D1:E1")
    settlement["F1"] = "医疗收费信息"
    settlement.merge_cells("F1:G1")
    headers = [
        "病例号",
        "住院流水号",
        "医保结算等级",
        "入院日期",
        "出院日期",
        "金额合计",
        "医保统筹基金支付",
        "离院方式",
        "住院医疗类型",
        "拟接收机构名称",
    ]
    for index, name in enumerate(headers, start=1):
        settlement.cell(row=2, column=index, value=name)
    values = [
        CASE_NO,
        SEQ_NO,
        "三级甲等",
        "2026-03-01",
        "2026-03-12",
        128640.55,
        72310.4,
        "1",
        "1",
        "",
    ]
    for index, value in enumerate(values, start=1):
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
    diagnosis_rows = [
        [
            "出院诊断",
            "急性ST段抬高型心肌梗死",
            "I21.0",
            "是",
            "冠状动脉造影及经皮冠状动脉腔内血管成形术",
            "36.0701",
            "是",
        ],
        ["出院诊断", "急性前壁心肌梗死", "I21.1", "是", None, None, None],
        ["其他诊断", "2型糖尿病", "E11.9", "否", None, None, None],
        ["其他诊断", "高血压3级（极高危）", "I10.05", None, None, None, None],
    ]
    for row_index, row in enumerate(diagnosis_rows, start=3):
        for col_index, value in enumerate(row, start=1):
            diagnosis.cell(row=row_index, column=col_index, value=value)
    # 导出工具把相同取值的相邻格合并了，D6 因此是空单元格，读的时候要认出来。
    diagnosis.merge_cells("D5:D6")

    homepage = workbook.create_sheet("病案首页")
    homepage["A1"] = "病案首页基本信息"
    homepage.merge_cells("A1:C1")
    homepage["D1"] = "出院诊断"
    homepage.merge_cells("D1:E1")
    homepage_headers = ["病例号", "性别", "年龄", "主要诊断名称", "主要诊断代码"]
    for index, name in enumerate(homepage_headers, start=1):
        homepage.cell(row=2, column=index, value=name)
    homepage_values = [CASE_NO, "男", 67, "急性ST段抬高型心肌梗死", "I21.0"]
    for index, value in enumerate(homepage_values, start=1):
        homepage.cell(row=3, column=index, value=value)

    workbook.save(path)


def _write_charges(path: str) -> None:
    lines = ["住院收费明细", "项目码,项目名称,金额,发生日期,费用类别"]
    for code, name, amount, date, category in CHARGE_ROWS:
        lines.append(f"{code},{name},{amount},{date},{category}")
    lines.append("合计")
    with open(path, "w", encoding="gb18030", newline="") as handle:
        handle.write("\n".join(lines) + "\n")


def _write_records(path: str) -> None:
    content = """【入院记录】
患者男，67岁。因“反复胸痛3小时，气促1天”急诊入院。查体：BP 138/82mmHg，心率96次/分，心律齐，双肺呼吸音粗，未闻及干湿性啰音。
入院诊断：1. 急性ST段抬高型心肌梗死 2. 高血压3级（极高危） 3. 2型糖尿病
初步处理：心电监护、吸氧，双联抗血小板治疗，急诊行冠状动脉造影。

【病程记录·首次】
患者入院第1天，一般情况可，诉胸痛较前减轻，心电监护示窦性心律，ST段较入院时回落。心肌酶谱回报CK-MB 68U/L、CK-MB/总CK 0.09，肌钙蛋白I 3.2ng/mL升高。
查房意见：急性ST段抬高型心肌梗死诊断成立，按急性ST段抬高型心肌梗死常规处理，择期行冠状动脉造影及经皮冠状动脉腔内血管成形术。

【手术记录】
手术名称：冠状动脉造影及经皮冠状动脉腔内血管成形术
手术日期：2026-03-05
手术方式：经皮冠状动脉腔内血管成形术，左前降支病变置入药物洗脱支架一枚。
术后诊断：急性前壁心肌梗死，术后转入心内科监护病房观察。

【出院记录】
出院诊断：1. 急性ST段抬高型心肌梗死（主要诊断） 2. 急性前壁心肌梗死 3. 2型糖尿病 4. 高血压3级（极高危）
出院情况：患者无胸痛发作，生命体征平稳，心电图示窦性心律，ST段基本回复基线。
出院医嘱：低盐低脂饮食，糖尿病饮食宣教；口服抗血小板药物，2周后心内科门诊复查心电图与心肌酶；如再发胸痛及时就诊。
"""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


def main() -> None:
    os.makedirs(CASE_DIR, exist_ok=True)
    _write_homebook(os.path.join(CASE_DIR, "首页.xlsx"))
    _write_charges(os.path.join(CASE_DIR, "收费明细.csv"))
    _write_records(os.path.join(CASE_DIR, "住院诊疗过程.txt"))
    print(f"样例已生成：{CASE_DIR}")


if __name__ == "__main__":
    main()
