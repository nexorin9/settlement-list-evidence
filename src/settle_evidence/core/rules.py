"""规则表与依据登记。

每条判定规则都要说得出依据（文件 + 文号 + 条款）。依据缺失的规则不冒充硬规则，
进待确认清单；明确判不了的规则（本仓库无权威原文）单列，产品不假装能判。

规则分三类（`Rule.kind`）：

- `deterministic`：R1–R12，纯确定性判定，由 `core/engine.py` 出结论，
  模型不可达时照常工作；
- `semantic`：R13–R14，需模型 + 人工确认，由语义内核出结论，
  确定性引擎不判（`evaluate_rule` 显式拒绝）；
- 待确认（`PENDING_RULES`）：本仓库无权威原文或无量化口径，
  **不进硬规则集合、不出结论、不进提交集**，只在报告里显式列为「待确认」。

依据登记口径（spec.md §3 规则表）：

- 医保办发〔2021〕34 号《填写规范》(五)(七)(九)、11(1)、33(2)(3)、说明一；
- domain/dictionaries/医保结算清单字段规范.md §3/§4；
- domain/dictionaries/医保编码规则_ICD与药品.md（医保发〔2019〕55 号附件）§1/§2/§5；
- domain/rules/医保违规负面清单.md §4 第 6 条；
- 苏医保办发〔2021〕38 号（金额勾稽同口径，domain/corpus/settlement/）。
"""

from __future__ import annotations

from dataclasses import dataclass

# 规则种类
KIND_DETERMINISTIC = "deterministic"
KIND_SEMANTIC = "semantic"


@dataclass(frozen=True)
class Rule:
    """一条可判定规则及其依据。"""

    rule_id: str
    name: str
    basis_file: str
    basis_doc_no: str
    basis_clause: str
    operator: str
    kind: str = KIND_DETERMINISTIC
    decidable: bool = True
    pending_reason: str = ""
    # 依据不完整（章节级词表、中间码名称等由经验推断而来）：
    # 推断部分进待确认清单，不伪装成可判定。
    experience_inferred: bool = False

    @property
    def basis(self) -> str:
        """可读依据串：文件 · 文号 条款。"""
        return f"{self.basis_file} · {self.basis_doc_no} {self.basis_clause}"

    @property
    def in_pending_list(self) -> bool:
        return not self.decidable or self.experience_inferred


# 34 号《填写规范》与本地字典资产的规则登记（R1–R14）。
RULES: dict[str, Rule] = {
    "R1": Rule(
        rule_id="R1",
        name="名称与代码同时填报",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》(五)",
        basis_clause="诊断与手术操作的名称和代码同时填报；另见 domain/dictionaries/医保结算清单字段规范.md §3 第 2 条",
        operator="名称非空 XOR 代码非空 → 失败",
    ),
    "R2": Rule(
        rule_id="R2",
        name="必填项有则必填、无则空项",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》(七)",
        basis_clause="必填项「有则必填、无则空项」；手术操作不为空时主手术操作有且只有一个（字段规范 §3 第 3/4 条）",
        operator="住院必填结构字段缺失 → 差异；手术操作条目非空且主手术操作标记数 ≠ 1 → 差异；应空项被填 → 差异",
    ),
    "R3": Rule(
        rule_id="R3",
        name="住院 / 门诊慢特病分区互斥",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》(九)",
        basis_clause="住院医疗类型（1 住院 / 2 日间手术）↔ 住院诊疗信息 / 门诊慢特病诊疗信息 分区占用互斥；字段规范 §2",
        operator="住院医疗类型 ↔ 分区占用互斥校验",
    ),
    "R4": Rule(
        rule_id="R4",
        name="主诊断有且只有一个",
        basis_file="domain/dictionaries/医保结算清单字段规范.md",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》11(1) + 说明一",
        basis_clause="§3 第 4 条：主诊断有且只有一个，否则校验不通过",
        operator="结算清单主诊断条目计数 == 1",
    ),
    "R5": Rule(
        rule_id="R5",
        name="离院方式 2/3 联动",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》33(2)(3)",
        basis_clause="离院方式为 2 或 3 时拟接收机构名称、代码必有值；字段规范 §2/§3 第 4 条同口径",
        operator="离院方式 ∈ {2,3} → 拟接收机构名称非空",
    ),
    "R6": Rule(
        rule_id="R6",
        name="金额合计勾稽",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》医疗收费信息「勾稽关系」",
        basis_clause="金额合计 = 医保统筹基金支付 + 补充医疗保险支付 + 医疗救助支付 + 个人负担；个人负担 = 其他支付 + 个人支付；同口径见苏医保办发〔2021〕38 号（domain/corpus/settlement/settlement_list_js_江苏省贯彻结算清单修订通知含修订要点.txt）",
        operator="两组等式数值相等（容差 0.01 元，decimal 比较）",
    ),
    "R7": Rule(
        rule_id="R7",
        name="14 类费用求和 ⊆ 合计",
        basis_file="domain/dictionaries/医保结算清单字段规范.md",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》医疗收费信息第 5 项",
        basis_clause="14 类费用（床位/诊察/检查/化验/治疗/手术/护理/卫生材料/西药/中药饮片/中成药/一般诊疗/挂号/其他）求和包含于金额合计；14 类清单见字段规范 §1 医疗收费信息",
        operator="14 类费用行求和 ≤ 金额合计 + 0.01 元",
    ),
    "R8": Rule(
        rule_id="R8",
        name="重症监护病房类型值域",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》25",
        basis_clause="重症监护病房类型值域白名单（1 CCU / 2–6 中间码 / 7 ICU 综合 / 9 其他）；2–6 的名称本仓库语料未登记，进待确认清单 P4",
        operator="值域白名单 {1,2,3,4,5,6,7,9}",
    ),
    "R9": Rule(
        rule_id="R9",
        name="ICD-10 医保版 6 位结构",
        basis_file="domain/dictionaries/医保编码规则_ICD与药品.md",
        basis_doc_no="医保发〔2019〕55 号附件 §1",
        basis_clause="ICD-10 医保版 6 位结构：第 1 位大写英文字母 + 第 2–6 位阿拉伯数字（类目 3 位 / 亚目 1 位 / 区分码 2 位）",
        operator="正则 ^[A-Z]\\d{5}$；字典版本可用性先于位结构判定（判定次序见 docs/gold-annotation.md §4）",
    ),
    "R10": Rule(
        rule_id="R10",
        name="ICD-9-CM-3 医保版 6 位数字",
        basis_file="domain/dictionaries/医保编码规则_ICD与药品.md",
        basis_doc_no="医保发〔2019〕55 号附件 §2",
        basis_clause="ICD-9-CM-3 医保版全部由阿拉伯数字组成的 6 位码（类目 2 位 / 亚目 1 位 / 细目 1 位 / 区分码 2 位）",
        operator="正则 ^\\d{6}$；字典版本可用性先于位结构判定",
    ),
    "R11": Rule(
        rule_id="R11",
        name="费用日期落在住院期间",
        basis_file="domain/rules/医保违规负面清单.md",
        basis_doc_no="医保违规负面清单 §4 第 6 条",
        basis_clause="费用发生日期超出住院日期范围（或一次性补传费用明细）；边界含入院当日与出院当日",
        operator="明细日期 ∈ [入院日期, 出院日期]（decimal 日期比较）",
    ),
    "R12": Rule(
        rule_id="R12",
        name="诊断与性别 / 年龄章节级匹配",
        basis_file="domain/dictionaries/医保编码规则_ICD与药品.md",
        basis_doc_no="医保发〔2019〕55 号附件 §5 第三层",
        basis_clause="业务校验：性别与诊断匹配、年龄限定（章节级词表）；细化到逐条疾病性别/年龄的部分超出可判定范围，标经验推断并进待确认清单 P3",
        operator="章节级性别限定词表 + 年龄限定词表相容性匹配",
        experience_inferred=True,
    ),
    "R13": Rule(
        rule_id="R13",
        name="清单主诊断是否符合说明一的选择原则",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》说明一",
        basis_clause="主要诊断选择原则（原则 1–2 / 恶性肿瘤 A/B/C / 多部位烧伤 / 多部位损伤 / 中毒 / 急诊留观 / 门诊手术室入院）× 本例住院诊疗过程原文",
        operator="自然语言原则 × 具体病历 → 语义判定 + 人工确认",
        kind=KIND_SEMANTIC,
    ),
    "R14": Rule(
        rule_id="R14",
        name="首页与清单主诊断不一致是否合法",
        basis_file="domain/dictionaries/医保结算清单字段规范.md",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》说明一 + 字段规范 §4",
        basis_clause="清单主诊断依据住院诊疗过程、首页主诊断依据病情最复杂/资源消耗最多，两者可以不同（字段规范 §4）；不一致是合法口径差还是抄错需语义判定 + 原文取证",
        operator="语义判定 + 原文取证 + 人工确认",
        kind=KIND_SEMANTIC,
    ),
}

# 待确认清单：本仓库无权威原文、无量化口径或仅经验推断，
# 不参与判定、不出结论、不进提交集，只在报告里显式列为「待确认」。
PENDING_RULES: tuple[Rule, ...] = (
    Rule(
        rule_id="R15",
        name="首页主要诊断选择规则本身",
        basis_file="本仓库无权威原文",
        basis_doc_no="—",
        basis_clause="—",
        operator="—",
        decidable=False,
        pending_reason="本仓库无「主要诊断选择」权威原文（domain/corpus/records/mr_writing_spec_2010_病历书写基本规范.txt 无「主要诊断」条目），明确判不了",
    ),
    Rule(
        rule_id="P1",
        name="离院方式「接收机构明确」的判定条件",
        basis_file="本仓库无权威原文",
        basis_doc_no="—",
        basis_clause="—",
        operator="—",
        decidable=False,
        pending_reason="「明确」无量化口径，需质控员判断",
    ),
    Rule(
        rule_id="P2",
        name="清单与首页差异的业务合理性",
        basis_file="本仓库无权威原文",
        basis_doc_no="—",
        basis_clause="—",
        operator="—",
        decidable=False,
        pending_reason="两侧口径本就不同（字段规范 §4），是否合理须质控员判断",
    ),
    Rule(
        rule_id="P3",
        name="诊断与性别 / 年龄限定的逐条疾病细化",
        basis_file="domain/dictionaries/医保编码规则_ICD与药品.md",
        basis_doc_no="医保发〔2019〕55 号附件 §5 第三层",
        basis_clause="章节级词表之外的逐条疾病性别/年龄限定",
        operator="—",
        decidable=False,
        experience_inferred=True,
        pending_reason="本仓库只有章节级词表依据；逐条疾病限定属经验推断，不伪装成可判定",
    ),
    Rule(
        rule_id="P4",
        name="重症监护病房类型 2–6 中间码的名称",
        basis_file="domain/corpus/settlement/settlement_list_34_医疗保障基金结算清单及填写规范修订版.pdf",
        basis_doc_no="医保办发〔2021〕34 号《填写规范》25",
        basis_clause="值域白名单含 2–6 中间码，但其名称本仓库语料未登记",
        operator="—",
        decidable=False,
        experience_inferred=True,
        pending_reason="白名单码值可判（34 号 25），中间码名称无原文依据，进待确认",
    ),
)

PENDING_INDEX: dict[str, Rule] = {rule.rule_id: rule for rule in PENDING_RULES}


def get_rule(rule_id: str) -> Rule:
    """取硬规则；未登记显式报错，不静默放行。"""
    try:
        return RULES[rule_id]
    except KeyError as exc:
        raise KeyError(f"规则 {rule_id} 未登记在规则表") from exc


def get_pending(rule_id: str) -> Rule | None:
    """取待确认清单条目；不在清单返回 None。"""
    return PENDING_INDEX.get(rule_id)


def deterministic_rules() -> list[Rule]:
    """R1–R12：确定性引擎负责的规则。"""
    return [rule for rule in RULES.values() if rule.kind == KIND_DETERMINISTIC]


def semantic_rules() -> list[Rule]:
    """R13–R14：语义内核负责、须人工确认的规则。"""
    return [rule for rule in RULES.values() if rule.kind == KIND_SEMANTIC]


def hard_rule_ids() -> frozenset[str]:
    """硬规则集合（确定性引擎可判定且已登记的 rule_id）。"""
    return frozenset(rule.rule_id for rule in deterministic_rules())


def registry_self_check() -> list[str]:
    """规则表自检：每条规则依据齐全，或显式标经验推断并进待确认清单。

    返回问题清单（空 = 自检通过）。评测脚本与 CI 都应跑这一条。
    """
    problems: list[str] = []
    for rule in RULES.values():
        if rule.in_pending_list and not rule.experience_inferred:
            problems.append(f"{rule.rule_id}：decidable=False 的规则不应留在硬规则表")
        if not rule.experience_inferred:
            for attr in ("basis_file", "basis_doc_no", "basis_clause", "operator"):
                if not str(getattr(rule, attr)).strip():
                    problems.append(f"{rule.rule_id}：依据字段 {attr} 为空")
    for rule in PENDING_RULES:
        if not rule.pending_reason.strip():
            problems.append(f"{rule.rule_id}：待确认条目缺 pending_reason")
    overlap = set(RULES) & set(PENDING_INDEX)
    if overlap:
        problems.append(f"规则 id 同时出现在硬规则表与待确认清单：{sorted(overlap)}")
    return problems


__all__ = [
    "KIND_DETERMINISTIC",
    "KIND_SEMANTIC",
    "PENDING_INDEX",
    "PENDING_RULES",
    "RULES",
    "Rule",
    "deterministic_rules",
    "get_pending",
    "get_rule",
    "hard_rule_ids",
    "registry_self_check",
    "semantic_rules",
]
