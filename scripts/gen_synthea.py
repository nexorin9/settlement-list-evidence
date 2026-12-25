"""Synthea 合成数据生成脚本（T56 数据获取）。

目标规模（写进验收）：**≥500 例就诊、≥5000 段文书**。生成物落
`tests/datasets/synthea/`（cases.json + manifest.json），是**结构化合成数据**，
不得冒充「来自真实医院」；合成属性与许可证口径写进 manifest 并在
`tests/datasets/README.md` 注明。

两条路径（Synthea 本体是 Java 工具，本轮环境不强制安装）：

(a) **检测到 Synthea**：环境变量 `SYNTHEA_JAR` 或 `--synthea-jar` 给出 jar 路径
    且 `java` 可用 → 配置化调用，参数（写死于本注释，便于现场改）：

        java -jar $SYNTHEA_JAR \
          --output=<导出目录> \
          --exporter.csv.yes \
          --exporter.csv.export_to=out \
          --patient_count=<目标就诊数>

    随后 `convert_synthea_export` 按 Synthea CSV 导出的标准列名
    （conditions.csv / procedures.csv / encounters.csv 等）转成本产品
    CaseBundle 同构的病例；**必需列缺失显式报错**（不猜、不静默降级）。
    不同 Synthea 版本导出列名有漂移时，以显式报错为准，由现场调整参数。

(b) **无 Synthea 环境**（本轮默认路径）：配置化合成生成器——以公开编码结构
    （ICD-10 章节 / ICD-9-CM-3 类目骨架，参照 `domain/dictionaries/医保编码规则_ICD与药品.md`
    即医保发〔2019〕55 号附件的公开结构；脚本会尝试只读加载 domain 文件做结构交叉核对）
    + 文书模板（入院记录/病程记录/手术记录/出院记录四段式，临床过程合理、
    脱敏「患者某，N岁」式）生成目标规模。编码条目为**合成占位**：只保证 6 位
    位结构合法与章节/类目归属合理，不保证与官方码表逐码一致。

降级语义（断网硬要求）：生成失败时若已有历史产物（cases.json + manifest.json）
→ 继续用既有产物并显式标注「本次未生成新数据」；既无产物又失败 → 退出码 2 显式失败，
不抛裸异常、不空转。

产物隔离（写死路径校验）：只写 `tests/datasets/` 与 `tests/stress/` 之下，
**拒绝写入 `tests/gold/`** 及任何 datasets/stress 之外的路径。

用法：

    python scripts/gen_synthea.py                      # 默认 800 例、种子 20261124
    python scripts/gen_synthea.py --encounters 600 --seed 42
    python scripts/gen_synthea.py --synthea-jar D:\\tools\\synthea.jar   # 路径 (a)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
from datetime import date, timedelta
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)
ROUND_ROOT = os.path.dirname(PROJECT_ROOT)
DATASETS_ROOT = os.path.join(PROJECT_ROOT, "tests", "datasets")
SYNTHEA_OUT_DIR = os.path.join(DATASETS_ROOT, "synthea")

# 切块器复用产品代码（段落偏移口径与 file_drop/EMR 一致）。
SRC = os.path.join(PROJECT_ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

# 验收规模（T56 要求 2）。
MIN_ENCOUNTERS = 500
MIN_PARAGRAPHS = 5000
MAX_ENCOUNTERS_GUARD = 4000

# 产物隔离：允许写入的根（T56 要求 4，写死在代码里）。
ALLOWED_WRITE_ROOTS = (
    os.path.realpath(os.path.join(PROJECT_ROOT, "tests", "datasets")),
    os.path.realpath(os.path.join(PROJECT_ROOT, "tests", "stress")),
)

# 编码骨架（参照公开编码结构：医保发〔2019〕55 号附件；合成占位条目）。
# ICD-10 医保版：1 位大写字母 + 5 位数字；ICD-9-CM-3 医保版：6 位全数字。
ICD10_POOL: list[dict[str, Any]] = [
    {"code": "J18900", "name": "肺炎", "department": "呼吸内科", "gender": None},
    {"code": "J44900", "name": "慢性阻塞性肺疾病", "department": "呼吸内科", "gender": None},
    {"code": "I10900", "name": "高血压", "department": "心内科", "gender": None},
    {"code": "I21900", "name": "急性心肌梗死", "department": "心内科", "gender": None},
    {"code": "E11900", "name": "2型糖尿病", "department": "内分泌科", "gender": None},
    {"code": "E78500", "name": "高脂血症", "department": "内分泌科", "gender": None},
    {"code": "K35900", "name": "急性阑尾炎", "department": "普外科", "gender": None},
    {"code": "N39000", "name": "尿路感染", "department": "肾内科", "gender": None},
    {"code": "M54500", "name": "下背痛", "department": "骨科", "gender": None},
    {"code": "O80900", "name": "单胎顺产", "department": "产科", "gender": "女"},
    {"code": "N80900", "name": "子宫内膜异位症", "department": "妇科", "gender": "女"},
    {"code": "N40900", "name": "前列腺增生", "department": "泌尿外科", "gender": "男"},
]
ICD9CM3_POOL: list[dict[str, Any]] = [
    {"code": "332200", "name": "纤维支气管镜检查术"},
    {"code": "360100", "name": "经皮冠状动脉腔内血管成形术"},
    {"code": "470100", "name": "阑尾切除术"},
    {"code": "470900", "name": "其他阑尾切除术"},
    {"code": "512300", "name": "腹腔镜下胆囊切除术"},
]

FEE_CATEGORIES = (
    "床位费", "诊察费", "检查费", "化验费", "治疗费",
    "护理费", "西药费", "卫生材料费", "一般诊疗费",
)

DEPT_CHIEF_COMPLAINTS = {
    "呼吸内科": ["发热伴咳嗽3天", "反复气促2周加重3天", "咳嗽咳痰1周"],
    "心内科": ["反复胸痛3小时", "心悸气促1周", "血压控制不佳伴头晕3天"],
    "内分泌科": ["多饮多尿1周", "血糖控制不佳伴乏力3天", "无症状体检发现血糖升高"],
    "普外科": ["转移性右下腹痛2天", "上腹疼痛1天加重", "腹壁包块伴疼痛3天"],
    "肾内科": ["尿频尿急尿痛2天", "眼睑水肿1周", "腰痛伴发热2天"],
    "骨科": ["腰部扭伤后疼痛3天", "膝关节疼痛活动受限1周", "跌倒后腕部疼痛1天"],
    "产科": ["规律宫缩10小时", "停经伴下腹阵痛2小时"],
    "妇科": ["下腹疼痛伴月经紊乱2周", "体检发现盆腔包块1周"],
    "泌尿外科": ["排尿困难伴夜尿增多2周", "腰腹部绞痛2小时"],
}


class SyntheaGenerationError(Exception):
    """合成数据生成的受控失败（显式原因，不是裸异常）。"""


def assert_isolated_write(path: str) -> str:
    """产物隔离硬校验：只允许写 tests/datasets/ 与 tests/stress/，绝不沾 tests/gold/。"""
    real = os.path.realpath(path)
    normalized = real.replace("\\", "/")
    if "tests/gold" in normalized:
        raise SyntheaGenerationError(f"拒绝写入金标准目录：{path}")
    if not any(real == root or real.startswith(root + os.sep) for root in ALLOWED_WRITE_ROOTS):
        raise SyntheaGenerationError(f"拒绝写出 tests/datasets/ 与 tests/stress/ 之外：{path}")
    return real


# ---------------------------------------------------------------- domain 骨架交叉核对


def _domain_candidate_paths() -> list[str]:
    """domain/ 的只读参照位置（项目内 → 轮次根 → 仓库根）。"""
    return [
        os.path.join(PROJECT_ROOT, "domain", "dictionaries", "医保编码规则_ICD与药品.md"),
        os.path.join(ROUND_ROOT, "domain", "dictionaries", "医保编码规则_ICD与药品.md"),
        r"D:\Agent-CFRS4\domain\dictionaries\医保编码规则_ICD与药品.md",
    ]


def crosscheck_skeleton_against_domain() -> dict[str, Any]:
    """尝试只读加载 domain 编码规则文件，核对骨架的位结构口径；不可得显式记录。"""
    import re

    result: dict[str, Any] = {"domain_file_found": False, "pattern_checked": False, "note": ""}
    for path in _domain_candidate_paths():
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            result["note"] = f"domain 文件读不了：{exc}"
            return result
        result["domain_file_found"] = True
        result["domain_file"] = os.path.relpath(path, PROJECT_ROOT)
        icd10_ok = bool(re.search(r"1\s*位大写英文字母\s*\+\s*5\s*位阿拉伯数字", text)) or "A00-Z99" in text
        icd9_ok = bool(re.search(r"全部由阿拉伯数字组成的\s*6\s*位码", text))
        result["pattern_checked"] = icd10_ok and icd9_ok
        result["note"] = (
            "已按 domain 编码规则文件核对位结构口径（ICD-10：1 字母+5 数字；ICD-9-CM-3：6 位全数字）"
            if result["pattern_checked"]
            else "domain 文件可读但未匹配到预期位结构表述，骨架仍按内置公开口径生成"
        )
        return result
    result["note"] = "未找到 domain 编码规则文件（只读参照不可得），骨架按内置公开口径生成"
    return result


def validate_skeleton_structure() -> list[str]:
    """骨架自身位结构校验：不合公开结构口径的条目显式报错，不静默混入。"""
    import re

    failures: list[str] = []
    for entry in ICD10_POOL:
        if not re.match(r"^[A-Z]\d{5}$", entry["code"]):
            failures.append(f"ICD-10 骨架位结构不合：{entry['code']}")
    for entry in ICD9CM3_POOL:
        if not re.match(r"^\d{6}$", entry["code"]):
            failures.append(f"ICD-9-CM-3 骨架位结构不合：{entry['code']}")
    return failures


# ---------------------------------------------------------------- 路径 (b)：合成生成器


def _pick(rng: random.Random, pool: list[dict], gender: str | None = None) -> dict:
    compatible = [item for item in pool if gender is None or item.get("gender") in (None, gender)]
    return rng.choice(compatible)


def _make_case(rng: random.Random, index: int) -> dict[str, Any]:
    """造一例合成住院病例：结构化字段 + 四段式文书段落（脱敏「患者某，N岁」式）。"""
    sex = rng.choice(["男", "女"])
    age = rng.randint(18, 90)
    case_no = f"SYN-CASE-{index:05d}"
    seq_no = f"{index % 7 + 1:02d}"
    encounter_no = f"{case_no}-{seq_no}"

    main_diag = _pick(rng, ICD10_POOL, sex)
    department = main_diag["department"]
    extra_count = rng.randint(0, 3)
    extra_diags: list[dict] = []
    used_codes = {main_diag["code"]}
    for _ in range(extra_count):
        candidate = _pick(rng, ICD10_POOL, sex)
        if candidate["code"] in used_codes:
            continue
        used_codes.add(candidate["code"])
        extra_diags.append(candidate)

    has_surgery = rng.random() < 0.6
    surgery = _pick(rng, ICD9CM3_POOL) if has_surgery else None

    admit = date(2026, 1, 1) + timedelta(days=rng.randint(0, 270))
    stay_days = rng.randint(3, 21)
    discharge = admit + timedelta(days=stay_days)
    discharge_mode = "3" if rng.random() < 0.1 else "1"
    target_org = "某康复医院（合成）" if discharge_mode == "3" else ""

    # 收费明细：类别/金额/日期都在住院区间内，金额合计 ≥ 明细求和（口径合理）。
    charge_rows: list[dict[str, Any]] = []
    charge_sum = 0.0
    n_rows = rng.randint(5, 15)
    for _ in range(n_rows):
        category = rng.choice(FEE_CATEGORIES)
        amount = round(rng.uniform(15.0, 3000.0), 2)
        charge_sum += amount
        charge_rows.append(
            {
                "项目码": f"{rng.randint(1, 9):01d}{rng.randint(100, 999)}{rng.randint(100, 999)}",
                "名称": f"{category}（合成项目 {rng.randint(1, 999):03d}）",
                "金额": f"{amount:.2f}",
                "发生日期": (admit + timedelta(days=rng.randint(0, stay_days - 1))).isoformat(),
                "费用类别": category,
            }
        )
    if surgery:
        opera_amount = round(rng.uniform(800.0, 12000.0), 2)
        charge_sum += opera_amount
        charge_rows.append(
            {
                "项目码": "030201001",
                "名称": surgery["name"],
                "金额": f"{opera_amount:.2f}",
                "发生日期": (admit + timedelta(days=rng.randint(0, stay_days - 1))).isoformat(),
                "费用类别": "手术费",
            }
        )
    total_amount = round(charge_sum * rng.uniform(1.05, 1.4), 2)
    fund_pay = round(total_amount * rng.uniform(0.55, 0.85), 2)

    diagnosis_entries: list[dict[str, Any]] = []
    for entry in [main_diag] + extra_diags:
        diagnosis_entries.append(
            {
                "诊断类别": "出院诊断" if entry is main_diag else "其他诊断",
                "名称": entry["name"],
                "代码": entry["code"],
                "是否主诊断": "是" if entry is main_diag else "否",
                "手术名称": surgery["name"] if (surgery and entry is main_diag) else "",
                "手术代码": surgery["code"] if (surgery and entry is main_diag) else "",
            }
        )
    main_entries = [entry for entry in diagnosis_entries if entry["是否主诊断"] == "是"]
    surgery_entries = (
        [{"名称": surgery["name"], "代码": surgery["code"], "是否主手术操作": "是"}]
        if surgery
        else []
    )

    # 四段式文书：入院记录 / 病程记录 /（手术记录）/ 出院记录，脱敏合成文本。
    chief = rng.choice(DEPT_CHIEF_COMPLAINTS.get(department, ["身体不适伴乏力数天"]))
    diag_line = " ".join(
        f"{i}. {entry['name']}" for i, entry in enumerate([main_diag] + extra_diags, start=1)
    )
    admission_blocks = [
        (
            f"【入院记录】\n"
            f"患者某，{sex}，{age}岁。因「{chief}」由门诊收入{department}。"
            f"查体：T {rng.uniform(36.3, 39.2):.1f}℃，P {rng.randint(62, 110)}次/分，"
            f"R {rng.randint(14, 26)}次/分，BP {rng.randint(110, 165)}/{rng.randint(65, 100)}mmHg。"
            f"神志清楚，精神{rng.choice(['可', '倦', '差'])}，"
            f"{rng.choice(['心肺腹查体未见明显异常', '相应部位查体有阳性体征，详见病程'])}。\n"
            f"入院诊断：{diag_line}"
        ),
        (
            f"初步处理：{rng.choice(['抗感染', '对症支持', '完善术前检查', '调控血糖血压'])}治疗；"
            f"尽快完善血常规、生化与相应影像检查；"
            f"心电监护观察生命体征，如病情变化及时评估转重症监护病房指征。"
        ),
    ]
    progress_blocks = [
        (
            f"【病程记录·首次】\n"
            f"入院第{rng.randint(1, 3)}天，患者{rng.choice(['一般情况可', '诉症状较前减轻', '仍发热，峰值未降'])}。"
            f"复查回报：{rng.choice(['白细胞与炎症指标较前变化', '影像学病灶范围较前吸收或未进展', '血糖血压波动，已调整用药'])}。"
            f"主治医师查房意见：{main_diag['name']}诊断成立，按{department}常规处理，"
            f"{rng.choice(['继续原治疗方案', '调整抗感染或对症治疗', '评估手术指征'])}。"
        ),
        (
            f"【病程记录·{rng.choice(['第2次', '病情稳定'])}】\n"
            f"入院第{rng.randint(3, max(4, stay_days - 1))}天，"
            f"患者{rng.choice(['体温正常超过48小时', '主诉明显缓解', '复查指标趋于稳定'])}，"
            f"生命体征平稳，{rng.choice(['可评估出院指征', '继续观察病情变化', '待复查结果后决定下一步'])}。"
        ),
    ]
    surgery_blocks: list[str] = []
    if surgery:
        surgery_blocks.append(
            f"【手术记录】\n"
            f"手术名称：{surgery['name']}\n"
            f"手术日期：{(admit + timedelta(days=rng.randint(0, max(0, stay_days - 2)))).isoformat()}\n"
            f"手术方式：{rng.choice(['常规入路', '微创入路', '局麻下操作'])}，"
            f"{rng.choice(['术程顺利，出血少', '术中依据探查结果调整操作范围', '术后安返病房'])}。\n"
            f"术后诊断：{main_diag['name']}"
        )
    discharge_blocks = [
        (
            f"【出院记录】\n"
            f"出院诊断：{diag_line}（主要诊断：{main_diag['name']}）\n"
            f"出院情况：患者{rng.choice(['无发热', '症状明显缓解', '生命体征平稳'])}，"
            f"查体{rng.choice(['相应体征较前好转', '未闻及明显异常体征'])}，"
            f"今日{rng.choice(['临床好转出院', '自动出院要求回家继续用药', '转康复继续治疗'])}。"
        ),
        (
            f"出院医嘱：{rng.choice(['继续口服药物治疗', '按医嘱用药并定期复查', '院外延续治疗'])}；"
            f"{rng.choice(['注意饮食与休息', '控制基础疾病', '适度活动'])}；"
            f"{rng.randint(1, 4)}周后{department}门诊复查；如再发热或症状加重及时就诊。"
        ),
    ]

    documents: list[dict[str, Any]] = [
        {"record_id": f"SYN-REC-{index:05d}-01", "doc_type": "入院记录", "blocks": admission_blocks},
        {"record_id": f"SYN-REC-{index:05d}-02", "doc_type": "病程记录", "blocks": progress_blocks},
    ]
    if surgery_blocks:
        documents.append(
            {"record_id": f"SYN-REC-{index:05d}-03", "doc_type": "手术记录", "blocks": surgery_blocks}
        )
    documents.append(
        {"record_id": f"SYN-REC-{index:05d}-04", "doc_type": "出院记录", "blocks": discharge_blocks}
    )

    # 段落索引用产品切块器生成：偏移口径与 file_drop/EMR 完全一致（可点回原文）。
    from settle_evidence.evidence.splitter import split_records

    records: list[dict[str, Any]] = []
    for document in documents:
        text = "\n\n".join(document["blocks"])
        records.extend(split_records(text, document["record_id"]))

    return {
        "encounter_no": encounter_no,
        "settlement": {
            "病例号": case_no,
            "住院流水号": seq_no,
            "医保结算等级": rng.choice(["三级甲等", "二级甲等", "职工医保", "居民医保"]),
            "入院日期": admit.isoformat(),
            "出院日期": discharge.isoformat(),
            "金额合计": f"{total_amount:.2f}",
            "医保统筹基金支付": f"{fund_pay:.2f}",
            "离院方式": discharge_mode,
            "拟接收机构名称": target_org,
            "出院诊断条目": diagnosis_entries,
            "主诊断条目": main_entries,
            "手术操作条目": surgery_entries,
        },
        "homepage": {
            "主诊断": {"名称": main_diag["name"], "代码": main_diag["code"]},
            "性别": sex,
            "年龄": age,
        },
        "charges": charge_rows,
        "records": records,
        "dict_version": "未刷新",
    }


def generate_synthetic_cases(
    encounters: int, seed: int, min_thresholds: bool = True
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """生成合成病例批；规模不足阈值时显式报错，不静默缩水。

    `min_thresholds=False` 只生成请求的例数（测试小批量用）；默认 True 时
    循环加例直到同时满足 ≥500 例与 ≥5000 段的验收阈值。
    """
    failures = validate_skeleton_structure()
    if failures:
        raise SyntheaGenerationError(f"编码骨架位结构校验不过：{'；'.join(failures)}")

    skeleton_check = crosscheck_skeleton_against_domain()
    rng = random.Random(seed)
    cases: list[dict[str, Any]] = []
    paragraph_count = 0
    document_count = 0
    index = 0
    while len(cases) < encounters or (min_thresholds and paragraph_count < MIN_PARAGRAPHS):
        if len(cases) >= MAX_ENCOUNTERS_GUARD:
            raise SyntheaGenerationError(
                f"达到生成上限 {MAX_ENCOUNTERS_GUARD} 例仍不足 {MIN_PARAGRAPHS} 段，显式失败"
            )
        case = _make_case(rng, index)
        index += 1
        cases.append(case)
        paragraph_count += len(case["records"])
        document_count += len({record["record_id"] for record in case["records"]})

    if min_thresholds and (len(cases) < MIN_ENCOUNTERS or paragraph_count < MIN_PARAGRAPHS):
        raise SyntheaGenerationError(
            f"规模未达验收阈值：就诊 {len(cases)} < {MIN_ENCOUNTERS} 或 段落 {paragraph_count} < {MIN_PARAGRAPHS}"
        )

    stats = {
        "encounters": len(cases),
        "documents": document_count,
        "paragraphs": paragraph_count,
        "skeleton_crosscheck": skeleton_check,
    }
    return cases, stats


# ---------------------------------------------------------------- 路径 (a)：Synthea 配置化调用


def run_synthea(jar_path: str, output_dir: str, patient_count: int) -> None:
    """配置化调用 Synthea（参数见模块头部注释）；失败显式报错。"""
    java = shutil.which("java")
    if not java:
        raise SyntheaGenerationError("指定了 --synthea-jar 但环境里没有 java 命令")
    if not os.path.isfile(jar_path):
        raise SyntheaGenerationError(f"Synthea jar 不存在：{jar_path}")
    assert_isolated_write(output_dir)
    command = [
        java, "-jar", jar_path,
        f"--output={output_dir}",
        "--exporter.csv.yes",
        f"--patient_count={patient_count}",
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=3600)
    if completed.returncode != 0:
        raise SyntheaGenerationError(
            f"Synthea 调用失败（退出码 {completed.returncode}）：{completed.stderr[-500:]}"
        )


def convert_synthea_export(export_dir: str, cases_limit: int | None = None) -> list[dict[str, Any]]:
    """把 Synthea CSV 导出转成 CaseBundle 同构病例；必需列缺失显式报错。"""
    required = {
        "conditions.csv": ("ENCOUNTERID", "CODE", "DESCRIPTION"),
        "procedures.csv": ("ENCOUNTERID", "CODE", "DESCRIPTION"),
    }
    grouped: dict[str, dict[str, Any]] = {}
    for filename, columns in required.items():
        path = os.path.join(export_dir, filename)
        if not os.path.isfile(path):
            raise SyntheaGenerationError(f"Synthea 导出缺文件：{filename}（列名口径随版本漂移，显式报错）")
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = [column for column in columns if column not in (reader.fieldnames or [])]
            if missing:
                raise SyntheaGenerationError(
                    f"{filename} 缺必需列：{'、'.join(missing)}；实际列：{reader.fieldnames}"
                )
            for row in reader:
                encounter_id = str(row["ENCOUNTERID"]).strip()
                bucket = grouped.setdefault(encounter_id, {"diagnoses": [], "procedures": []})
                target = "diagnoses" if filename == "conditions.csv" else "procedures"
                bucket[target].append(
                    {"code": str(row["CODE"]).strip(), "name": str(row["DESCRIPTION"]).strip()}
                )
        if cases_limit and len(grouped) >= cases_limit:
            break

    cases: list[dict[str, Any]] = []
    for index, (encounter_id, bucket) in enumerate(sorted(grouped.items())[: cases_limit]):
        diagnoses = bucket["diagnoses"]
        procedures = bucket["procedures"]
        if not diagnoses:
            continue  # 无诊断的就诊不进合成批（显式跳过，不猜）
        main_diag = diagnoses[0]
        case_no = f"SYNTH-Enc-{encounter_id[:8]}"
        records = [
            {
                "record_id": f"SYNTH-REC-{encounter_id[:8]}",
                "doc_type": "住院诊疗过程",
                "para_no": 1,
                "start_index": 0,
                "char_len": 0,
                "text": "",
            }
        ]
        # Synthea 导出无中文四段式文书；records 留空并显式标注（不冒充有文书）。
        cases.append(
            {
                "encounter_no": f"{case_no}-01",
                "settlement": {
                    "病例号": case_no,
                    "住院流水号": "01",
                    "医保结算等级": "",
                    "入院日期": "",
                    "出院日期": "",
                    "金额合计": None,
                    "医保统筹基金支付": None,
                    "离院方式": "",
                    "拟接收机构名称": "",
                    "出院诊断条目": [
                        {
                            "诊断类别": "出院诊断",
                            "名称": entry["name"],
                            "代码": entry["code"],
                            "是否主诊断": "是" if entry is main_diag else "否",
                            "手术名称": "",
                            "手术代码": "",
                        }
                        for entry in diagnoses
                    ],
                    "主诊断条目": [
                        {
                            "诊断类别": "出院诊断",
                            "名称": main_diag["name"],
                            "代码": main_diag["code"],
                            "是否主诊断": "是",
                            "手术名称": "",
                            "手术代码": "",
                        }
                    ],
                    "手术操作条目": [
                        {"名称": entry["name"], "代码": entry["code"], "是否主手术操作": ""}
                        for entry in procedures
                    ],
                },
                "homepage": {"主诊断": {"名称": main_diag["name"], "代码": main_diag["code"]}, "性别": "", "年龄": None},
                "charges": [],
                "records": records,
                "dict_version": "未刷新",
                "note": "由 Synthea CSV 导出转换；无四段式文书文本（显式标注，不冒充）",
            }
        )
    if not cases:
        raise SyntheaGenerationError("Synthea 导出转换后无可用病例")
    return cases


# ---------------------------------------------------------------- 落盘与主流程


def write_outputs(
    cases: list[dict[str, Any]], stats: dict[str, Any], out_dir: str, seed: int, source: str
) -> dict[str, str]:
    """落 cases.json + manifest.json；路径隔离硬校验。"""
    assert_isolated_write(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    cases_path = os.path.join(out_dir, "cases.json")
    manifest_path = os.path.join(out_dir, "manifest.json")
    assert_isolated_write(cases_path)
    assert_isolated_write(manifest_path)

    payload_text = json.dumps(cases, ensure_ascii=False)
    manifest = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "generator": "scripts/gen_synthea.py",
        "source": source,
        "seed": seed,
        "synthetic": True,
        "synthetic_notice": (
            "本产物是配置化生成的**结构化合成数据**，不是真实医院数据，不得在报告或"
            "界面中表述为来自真实医院；病例号/流水号/编码条目均为合成占位。"
        ),
        "license": (
            "合成数据自产，无第三方许可；参照的编码骨架属国家医保局公开编码标准"
            "（医保发〔2019〕55 号附件，见 domain/dictionaries/医保编码规则_ICD与药品.md）。"
        ),
        "encounters": stats["encounters"],
        "documents": stats["documents"],
        "paragraphs": stats["paragraphs"],
        "thresholds": {"min_encounters": MIN_ENCOUNTERS, "min_paragraphs": MIN_PARAGRAPHS},
        "thresholds_met": stats["encounters"] >= MIN_ENCOUNTERS and stats["paragraphs"] >= MIN_PARAGRAPHS,
        "cases_sha256": hashlib.sha256(payload_text.encode("utf-8")).hexdigest(),
        "skeleton_crosscheck": stats.get("skeleton_crosscheck", {}),
    }
    with open(cases_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload_text)
    with open(manifest_path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"cases": cases_path, "manifest": manifest_path}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthea 合成数据生成（T56，可重跑、断网降级）")
    parser.add_argument("--encounters", type=int, default=800, help="目标就诊数（≥500 验收）")
    parser.add_argument("--seed", type=int, default=20261124, help="随机种子（默认轮次日期）")
    parser.add_argument("--out", default=SYNTHEA_OUT_DIR, help="输出目录（只允许 tests/datasets/ 与 tests/stress/）")
    parser.add_argument("--synthea-jar", default=os.environ.get("SYNTHEA_JAR", ""), help="Synthea jar 路径（配置化调用）")
    args = parser.parse_args(argv)

    out_dir = assert_isolated_write(args.out)
    use_synthea = bool(args.synthea_jar)
    try:
        if use_synthea:
            export_dir = os.path.join(out_dir, "synthea_export")
            run_synthea(args.synthea_jar, export_dir, args.encounters)
            cases = convert_synthea_export(export_dir, cases_limit=args.encounters)
            stats = {
                "encounters": len(cases),
                "documents": 0,
                "paragraphs": sum(len(case["records"]) for case in cases),
                "skeleton_crosscheck": {"note": "Synthea 本体路径，未用内置骨架"},
            }
            source = f"synthea:{args.synthea_jar}"
        else:
            cases, stats = generate_synthetic_cases(args.encounters, args.seed)
            source = "builtin_synthetic_generator"
        paths = write_outputs(cases, stats, out_dir, args.seed, source)
    except (SyntheaGenerationError, subprocess.TimeoutExpired, OSError) as exc:
        # 降级：生成失败但已有历史产物 → 继续用既有产物并显式标注。
        manifest_path = os.path.join(out_dir, "manifest.json")
        cases_path = os.path.join(out_dir, "cases.json")
        if os.path.isfile(manifest_path) and os.path.isfile(cases_path):
            print(
                f"[t56-synthea] 本次生成失败（{type(exc).__name__}: {exc}）；"
                "降级：沿用既有产物继续（本次未生成新数据）",
                file=sys.stderr,
            )
            return 0
        print(f"[t56-synthea] 显式失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print(
        f"[t56-synthea] 生成完成：就诊 {stats['encounters']} 例、"
        f"文书 {stats['documents']} 篇、段落 {stats['paragraphs']} 段"
        f"（阈值 ≥{MIN_ENCOUNTERS} 例 / ≥{MIN_PARAGRAPHS} 段：{'达标' if stats['encounters'] >= MIN_ENCOUNTERS and stats['paragraphs'] >= MIN_PARAGRAPHS else '未达标'}）"
    )
    print(f"[t56-synthea] 产物：{paths['cases']}")
    print(f"[t56-synthea] 清单：{paths['manifest']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
