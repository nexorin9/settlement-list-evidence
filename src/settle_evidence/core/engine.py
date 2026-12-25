"""确定性规则引擎。

R1–R12 共 12 条纯确定性判定都在这里出结论，不依赖模型：模型不可达时
这一层照常工作。语义类判定（R13/R14）不在本模块——`evaluate_rule` 对
它们显式抛 `SemanticRuleError`；待确认清单（R15/P1–P4）不出结论，
显式抛 `PendingRuleError`，由报告层列为「待确认」。

三态结论（`RuleOutcome.verdict`，与 core.schema.VERDICT_VALUES 对齐）：

- `一致`：判定通过；
- `差异`：判定不通过（含「字段缺失」类负样本——必填填报字段空缺是填报错）；
- `无法判定`：判定输入缺失或不可归一（缺字段 / 空值域 / 字典缺码 /
  口径未声明），**不计入失败也不计入通过**，显式给出原因。

拒判优先于给错答案：宁可「无法判定」，不猜、不静默兜底、不抛裸异常。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from .models import CaseBundle
from .rules import KIND_SEMANTIC, RULES, Rule, deterministic_rules, get_rule

# 已写出判定算子的规则（评测计分口径；金标准样例按此分组，见 tools/gold_fixture.py）。
IMPLEMENTED_RULES: frozenset[str] = frozenset(
    rule.rule_id for rule in deterministic_rules()
)

VERDICT_PASS = "一致"
VERDICT_FAIL = "差异"
VERDICT_UNKNOWN = "无法判定"

# 金额比较容差：0.01 元（R6/R7 一律 decimal + 容差，禁止 float 相等比较）。
AMOUNT_TOLERANCE = Decimal("0.01")

# R8 重症监护病房类型值域白名单（34 号《填写规范》25）。
# 2–6 为白名单中间码；其名称本仓库语料未登记，进待确认清单 P4。
ICU_TYPE_NAMES: dict[str, str] = {"1": "CCU", "7": "ICU 综合", "9": "其他"}
ICU_TYPE_CODES: frozenset[str] = frozenset({"1", "2", "3", "4", "5", "6", "7", "9"})

# R12 章节级性别 / 年龄限定词表。
# 依据：医保发〔2019〕55 号附件 §5 第三层「业务校验（性别与诊断匹配、年龄限定）」
# 的章节级汇总；细化到逐条疾病的部分属经验推断，进待确认清单 P3，不伪装成可判定。
FEMALE_ONLY_PREFIXES: tuple[str, ...] = ("O", "N7", "N8", "N9")  # 产科；女性生殖系统
MALE_ONLY_PREFIXES: tuple[str, ...] = ("N4", "N5")  # 男性生殖系统
AGE_LIMITED_PREFIXES: dict[str, str] = {"P": "围生期疾病（P00–P96），年龄须 < 1 岁"}

ICD10_PATTERN = re.compile(r"^[A-Z]\d{5}$")
ICD9CM3_PATTERN = re.compile(r"^\d{6}$")

# 离院方式 2/3 时拟接收机构必有值（34 号 33(2)(3)）。
DISCHARGE_WITH_INSTITUTION: frozenset[str] = frozenset({"2", "3"})

# R7 的 14 类费用（字段规范 §1 医疗收费信息）。
FOURTEEN_FEE_CATEGORIES: tuple[str, ...] = (
    "床位", "诊察", "检查", "化验", "治疗", "手术", "护理",
    "卫生材料", "西药", "中药饮片", "中成药", "一般诊疗", "挂号", "其他",
)

# 字典会员查询：(code, domain) -> True 在版本内 / False 不在 / None 字典不可用。
DictLookup = Callable[[str, str], "bool | None"]


class SemanticRuleError(Exception):
    """语义规则（R13/R14）不在确定性引擎判定范围。"""


class PendingRuleError(Exception):
    """待确认清单条目（R15/P1–P4）不出结论，只进报告。"""


@dataclass
class RuleOutcome:
    """一条规则的判定结果。

    `passed` 三态：True=一致 / False=差异 / None=无法判定。
    `missing_fields` 列出缺了哪些判定输入（无法判定时必填原因可核）。
    """

    rule_id: str
    passed: bool | None
    detail: str
    list_value: str = ""
    home_value: str = ""
    evidence_query: list[str] = field(default_factory=list)
    extras: dict[str, Any] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        if self.passed is None:
            return VERDICT_UNKNOWN
        return VERDICT_PASS if self.passed else VERDICT_FAIL

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "passed": self.passed,
            "verdict": self.verdict,
            "detail": self.detail,
            "list_value": self.list_value,
            "home_value": self.home_value,
            "evidence_query": list(self.evidence_query),
            "extras": dict(self.extras),
            "missing_fields": list(self.missing_fields),
        }


# ---------------------------------------------------------------- 工具函数


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _entries(case: CaseBundle, key: str) -> list[dict[str, Any]]:
    raw = case.settlement.get(key)
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, dict)]


def _parse_decimal(value: Any) -> tuple[Decimal | None, bool]:
    """金额/数值解析。返回 (值, 是否非法)。空 → (None, False)；非法 → (None, True)。"""
    if value is None or _text(value) == "":
        return None, False
    if isinstance(value, Decimal):
        return value, False
    if isinstance(value, bool):
        return None, True
    if isinstance(value, (int, float)):
        return Decimal(str(value)), False
    text = _text(value).replace(",", "").replace("￥", "").replace("元", "")
    if not text:
        return None, False
    try:
        return Decimal(text), False
    except InvalidOperation:
        return None, True


def _parse_date(value: Any) -> tuple[date | None, bool]:
    """日期解析（YYYY-MM-DD）。返回 (值, 是否非法)。"""
    if value is None or _text(value) == "":
        return None, False
    try:
        return date.fromisoformat(_text(value)), False
    except ValueError:
        return None, True


def _is_inpatient_basis(case: CaseBundle) -> bool:
    """住院口径判定：住院医疗类型 1/2 → 住院；门诊慢特病已填 → 非住院；
    两者皆未声明但有住院诊疗信息 → 按住院（隐含）。"""
    inpatient_type = _text(case.settlement.get("住院医疗类型"))
    if inpatient_type in ("1", "2"):
        return True
    outpatient = _text(case.settlement.get("门诊慢特病诊疗信息"))
    if outpatient == "已填":
        return False
    return True


def _diagnosis_codes(case: CaseBundle) -> list[tuple[str, str]]:
    """(名称, 代码) 对：出院诊断条目 + 首页主诊断。"""
    pairs: list[tuple[str, str]] = []
    for entry in _entries(case, "出院诊断条目"):
        pairs.append((_text(entry.get("名称")), _text(entry.get("代码"))))
    home = case.homepage.get("主诊断") or {}
    if isinstance(home, dict):
        pairs.append((_text(home.get("名称")), _text(home.get("代码"))))
    return pairs


def _surgery_codes(case: CaseBundle) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for entry in _entries(case, "手术操作条目"):
        pairs.append((_text(entry.get("名称")), _text(entry.get("代码"))))
    return pairs


def _unknown(
    rule_id: str,
    detail: str,
    missing: list[str] | None = None,
    extras: dict[str, Any] | None = None,
) -> RuleOutcome:
    return RuleOutcome(
        rule_id=rule_id,
        passed=None,
        detail=detail,
        missing_fields=list(missing or []),
        extras=dict(extras or {}),
    )


def _fail(rule_id: str, detail: str, list_value: str = "", home_value: str = "",
          evidence_query: list[str] | None = None,
          extras: dict[str, Any] | None = None,
          missing_fields: list[str] | None = None) -> RuleOutcome:
    return RuleOutcome(
        rule_id=rule_id,
        passed=False,
        detail=detail,
        list_value=list_value,
        home_value=home_value,
        evidence_query=list(evidence_query or []),
        extras=dict(extras or {}),
        missing_fields=list(missing_fields or []),
    )


def _pass(rule_id: str, detail: str, list_value: str = "", home_value: str = "",
          extras: dict[str, Any] | None = None) -> RuleOutcome:
    return RuleOutcome(
        rule_id=rule_id,
        passed=True,
        detail=detail,
        list_value=list_value,
        home_value=home_value,
        extras=dict(extras or {}),
    )


# ---------------------------------------------------------------- R1–R4


def _evaluate_r1(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R1 名称与代码同时填报：名称非空 XOR 代码非空 → 失败。"""
    list_violations: list[str] = []
    for label, entries in (("出院诊断", _entries(case, "出院诊断条目")),
                           ("手术操作", _entries(case, "手术操作条目"))):
        for index, entry in enumerate(entries, start=1):
            name = _text(entry.get("名称"))
            code = _text(entry.get("代码"))
            if bool(name) != bool(code):
                missing = "代码" if name and not code else "名称"
                list_violations.append(
                    f"{label}第 {index} 条缺{missing}（名称={name or '空'}，代码={code or '空'}）"
                )
    home = case.homepage.get("主诊断") or {}
    home_violations: list[str] = []
    if isinstance(home, dict):
        home_name = _text(home.get("名称"))
        home_code = _text(home.get("代码"))
        if bool(home_name) != bool(home_code):
            missing = "代码" if home_name and not home_code else "名称"
            home_violations.append(f"首页主诊断缺{missing}（名称={home_name or '空'}，代码={home_code or '空'}）")

    if list_violations or home_violations:
        detail = "；".join(list_violations + home_violations)
        return _fail(
            rule.rule_id,
            detail,
            list_value="；".join(list_violations),
            home_value="；".join(home_violations),
            evidence_query=[v.split("（")[0] for v in list_violations + home_violations],
            extras={"违规条数": len(list_violations) + len(home_violations)},
        )
    return _pass(rule.rule_id, "诊断与手术操作的名称与代码均已同时填报",
                 extras={"检查条目数": len(_entries(case, "出院诊断条目")) + len(_entries(case, "手术操作条目"))})


def _evaluate_r2(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R2 必填有则必填、无则空项：手术联动 + 住院必填结构字段 + 应空项校验。"""
    failures: list[str] = []
    missing_fields: list[str] = []

    # A. 手术操作联动：条目非空 → 主手术操作有且只有一个（34 号 §3 第 4 条）。
    surgeries = _entries(case, "手术操作条目")
    if surgeries:
        marked = [
            entry for entry in surgeries
            if _text(entry.get("是否主手术操作")) == "是"
        ]
        explicit_main = _text(case.settlement.get("主要手术操作"))
        if len(marked) == 0 and not explicit_main:
            failures.append(
                f"手术操作条目 {len(surgeries)} 条但无「是否主手术操作=是」的条目：主手术操作缺失"
            )
            missing_fields.append("手术操作条目.是否主手术操作")
        elif len(marked) > 1:
            failures.append(f"主手术操作不唯一：{len(marked)} 条被标为「是」")

    # B. 住院口径的必填结构字段：空缺即填报错（字段缺失类负样本期望「差异」）。
    if _is_inpatient_basis(case):
        required = ("医保结算等级", "入院日期", "出院日期", "金额合计", "离院方式")
        absent = [name for name in required if not _text(case.settlement.get(name))]
        if absent:
            failures.append(f"住院必填字段空缺：{'、'.join(absent)}")
            missing_fields.extend(absent)

    # C. 无则空项：离院方式非 2/3 时拟接收机构应为空项。
    discharge = _text(case.settlement.get("离院方式"))
    if discharge and discharge not in DISCHARGE_WITH_INSTITUTION:
        if _text(case.settlement.get("拟接收机构名称")):
            failures.append(
                f"离院方式={discharge}（非 2/3）但拟接收机构名称被填：{_text(case.settlement.get('拟接收机构名称'))}"
            )

    if failures:
        return _fail(rule.rule_id, "；".join(failures), missing_fields=missing_fields,
                     extras={"失败项数": len(failures)})
    return _pass(rule.rule_id, "必填项有则必填、无则空项，手术操作联动成立")


def _evaluate_r3(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R3 住院 / 门诊慢特病分区互斥（34 号 (九)）。"""
    inpatient_type = _text(case.settlement.get("住院医疗类型"))
    zy_marker = case.settlement.get("住院诊疗信息")
    mz_marker = case.settlement.get("门诊慢特病诊疗信息")
    diagnoses = _entries(case, "出院诊断条目")

    # 分区占用：显式标记优先；标记缺失（旧契约）时按出院诊断条目推断住院占用。
    zy_occupied = _text(zy_marker) == "已填" or (zy_marker is None and bool(diagnoses))
    mz_occupied = _text(mz_marker) == "已填"

    if inpatient_type in ("1", "2"):
        if zy_occupied and not mz_occupied:
            return _pass(rule.rule_id, f"住院医疗类型={inpatient_type}，住院诊疗信息已占用、门诊慢特病未占用，互斥成立")
        detail = "住院医疗类型已声明但分区互斥不成立"
        if not zy_occupied:
            detail += "：住院诊疗信息为空"
        if mz_occupied:
            detail += "：门诊慢特病诊疗信息同时被填"
        return _fail(rule.rule_id, detail,
                     list_value=f"住院医疗类型={inpatient_type}",
                     extras={"分区占用": {"住院": zy_occupied, "门诊慢特病": mz_occupied}})

    if mz_occupied and not zy_occupied:
        return _pass(rule.rule_id, "门诊慢特病口径：门诊慢特病诊疗信息已填、住院诊疗信息未占用，互斥成立")

    if zy_occupied and mz_occupied:
        return _fail(rule.rule_id, "住院诊疗信息与门诊慢特病诊疗信息同时被填：分区互斥不成立",
                     extras={"分区占用": {"住院": zy_occupied, "门诊慢特病": mz_occupied}})

    if not zy_occupied and not mz_occupied:
        if inpatient_type == "":
            return _unknown(rule.rule_id, "无法判定（缺字段）：住院医疗类型与分区占用标记均为空，无法确定口径",
                            missing=["住院医疗类型", "住院诊疗信息", "门诊慢特病诊疗信息"])
        return _fail(rule.rule_id, f"住院医疗类型={inpatient_type} 但无任何诊疗信息分区被占用")

    # zy_occupied 且 inpatient_type 为空：隐含住院口径，互斥成立。
    return _pass(rule.rule_id, "住院诊疗信息已占用、门诊慢特病未占用（住院医疗类型未显式声明，按隐含住院口径）",
                 extras={"警告": "住院医疗类型字段为空，建议补填"})


def _evaluate_r4(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R4 主诊断有且只有一个：结算清单主诊断条目计数 == 1。"""
    if "主诊断条目" in case.settlement:
        mains_raw = case.settlement["主诊断条目"] or []
    else:
        # 旧契约兜底推断：从出院诊断条目派生（显式标记优先，不改写入参）。
        mains_raw = [
            entry for entry in _entries(case, "出院诊断条目")
            if _text(entry.get("是否主诊断")) == "是"
        ]
    mains = [
        entry for entry in mains_raw
        if isinstance(entry, dict) and entry.get("名称")
    ]
    count = len(mains)
    names = " / ".join(str(entry.get("名称") or "") for entry in mains)
    home_name = _home_diagnosis(case)

    if count == 1:
        return _pass(rule.rule_id, f"结算清单主诊断条目计数 = 1（{names}），唯一性成立",
                     list_value=names, home_value=home_name,
                     extras={"主诊断条目计数": count})

    if count == 0:
        detail = "结算清单主诊断条目计数 = 0（应为 1）：主诊断缺失"
    else:
        detail = (
            f"结算清单主诊断条目计数 = {count}（应为 1）："
            f"{names} 同时被标为主诊断"
        )

    query: list[str] = ["主要诊断"]
    if mains:
        query.append(str(mains[0].get("名称") or ""))
    if home_name:
        query.append(home_name)

    return _fail(rule.rule_id, detail, list_value=names, home_value=home_name,
                 evidence_query=[term for term in query if term],
                 extras={"主诊断条目计数": count})


def _home_diagnosis(case: CaseBundle) -> str:
    home = case.homepage.get("主诊断") or {}
    return str(home.get("名称") or "")


# ---------------------------------------------------------------- R5–R7


def _evaluate_r5(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R5 离院方式 2/3 联动：拟接收机构名称（与代码）必有值。"""
    discharge = _text(case.settlement.get("离院方式"))
    if not discharge:
        return _unknown(rule.rule_id, "无法判定（缺字段）：离院方式为空", missing=["离院方式"])
    if discharge in DISCHARGE_WITH_INSTITUTION:
        failures: list[str] = []
        if not _text(case.settlement.get("拟接收机构名称")):
            failures.append("拟接收机构名称为空")
        if "拟接收机构代码" in case.settlement and not _text(case.settlement.get("拟接收机构代码")):
            failures.append("拟接收机构代码为空")
        if failures:
            return _fail(rule.rule_id,
                         f"离院方式={discharge}（转院/其他须填接收机构）但{'、'.join(failures)}",
                         list_value=f"离院方式={discharge}，拟接收机构名称={_text(case.settlement.get('拟接收机构名称')) or '空'}",
                         missing_fields=["拟接收机构名称"] if "拟接收机构名称为空" in failures else ["拟接收机构代码"],
                         evidence_query=["离院方式", "转院", "接收机构"])
        return _pass(rule.rule_id, f"离院方式={discharge}，拟接收机构已填",
                     list_value=_text(case.settlement.get("拟接收机构名称")))
    return _pass(rule.rule_id, f"离院方式={discharge}（非 2/3），无接收机构联动要求")


def _evaluate_r6(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R6 金额合计勾稽：两组等式，容差 0.01 元，decimal 比较。"""
    eq1_fields = ("金额合计", "医保统筹基金支付", "补充医疗保险支付", "医疗救助支付", "个人负担")
    eq2_fields = ("个人负担", "其他支付", "个人支付")

    def collect(names: tuple[str, ...]) -> tuple[dict[str, Decimal], list[str], list[str]]:
        values: dict[str, Decimal] = {}
        missing: list[str] = []
        invalid: list[str] = []
        for name in names:
            parsed, bad = _parse_decimal(case.settlement.get(name))
            if bad:
                invalid.append(name)
            elif parsed is None:
                missing.append(name)
            else:
                values[name] = parsed
        return values, missing, invalid

    v1, m1, i1 = collect(eq1_fields)
    v2, m2, i2 = collect(eq2_fields)

    failures: list[str] = []
    evaluated: list[str] = []
    warnings: list[str] = []
    for name in i1 + i2:
        warnings.append(f"字段 {name} 的值不是合法十进制数，无法参与勾稽")

    if len(v1) == len(eq1_fields):
        lhs = v1["金额合计"]
        rhs = v1["医保统筹基金支付"] + v1["补充医疗保险支付"] + v1["医疗救助支付"] + v1["个人负担"]
        evaluated.append("金额合计 = 统筹 + 补充 + 救助 + 个人负担")
        if abs(lhs - rhs) > AMOUNT_TOLERANCE:
            failures.append(
                f"金额勾稽不等：金额合计={lhs}，分项之和={rhs}，差={abs(lhs - rhs)}（容差 {AMOUNT_TOLERANCE}）"
            )
    if len(v2) == len(eq2_fields):
        lhs = v2["个人负担"]
        rhs = v2["其他支付"] + v2["个人支付"]
        evaluated.append("个人负担 = 其他支付 + 个人支付")
        if abs(lhs - rhs) > AMOUNT_TOLERANCE:
            failures.append(
                f"个人负担勾稽不等：个人负担={lhs}，其他+个人={rhs}，差={abs(lhs - rhs)}（容差 {AMOUNT_TOLERANCE}）"
            )

    if failures:
        return _fail(rule.rule_id, "；".join(failures),
                     list_value=str(case.settlement.get("金额合计") or ""),
                     extras={"已校验等式": evaluated, "警告": warnings})
    if not evaluated:
        missing = sorted(set(m1) | set(m2))
        return _unknown(rule.rule_id,
                        f"无法判定（缺字段）：勾稽所需金额字段缺失：{'、'.join(missing)}",
                        missing=missing)
    detail = f"勾稽成立（容差 {AMOUNT_TOLERANCE} 元）：{'；'.join(evaluated)}"
    if warnings:
        detail += "；" + "；".join(warnings)
    return _pass(rule.rule_id, detail, extras={"已校验等式": evaluated, "警告": warnings})


def _evaluate_r7(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R7 14 类费用求和 ⊆ 金额合计（容差 0.01 元）。"""
    total, total_bad = _parse_decimal(case.settlement.get("金额合计"))
    if total_bad:
        return _unknown(rule.rule_id, "无法判定（字段无法归一）：金额合计不是合法十进制数",
                        missing=["金额合计"])
    if total is None:
        return _unknown(rule.rule_id, "无法判定（缺字段）：金额合计为空", missing=["金额合计"])

    fee_sum = Decimal("0")
    unclassifiable: list[str] = []
    empty_amount_rows = 0
    for row in case.charges:
        if not isinstance(row, dict):
            continue
        category = _text(row.get("费用类别"))
        matched = any(base in category for base in FOURTEEN_FEE_CATEGORIES) if category else False
        if not matched:
            if category:
                unclassifiable.append(category)
            continue
        amount, bad = _parse_decimal(row.get("金额"))
        if bad or amount is None:
            empty_amount_rows += 1
            continue
        fee_sum += amount

    extras: dict[str, Any] = {
        "14类费用求和": str(fee_sum),
        "金额合计": str(total),
        "无法归类的费用类别": sorted(set(unclassifiable)),
        "金额为空跳过的行数": empty_amount_rows,
    }
    if unclassifiable:
        extras["警告"] = f"费用类别不在 14 类清单内、无法归一（显式报告，不静默计入）：{'、'.join(sorted(set(unclassifiable)))}"
    if fee_sum > total + AMOUNT_TOLERANCE:
        return _fail(rule.rule_id,
                     f"14 类费用求和 {fee_sum} 超出金额合计 {total}（容差 {AMOUNT_TOLERANCE} 元）",
                     list_value=str(fee_sum), home_value=str(total), extras=extras)
    detail = f"14 类费用求和 {fee_sum} ⊆ 金额合计 {total}（容差 {AMOUNT_TOLERANCE} 元）"
    if not case.charges:
        detail += "；收费明细为空，求和为 0"
    if unclassifiable:
        detail += "；" + extras["警告"]
    return _pass(rule.rule_id, detail, extras=extras)


# ---------------------------------------------------------------- R8–R10


def _evaluate_r8(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R8 重症监护病房类型值域白名单。"""
    icu = _text(case.settlement.get("重症监护病房类型"))
    if not icu:
        return _unknown(rule.rule_id, "无法判定：该字段本例为空，无法判定值域",
                        missing=["重症监护病房类型"])
    if icu in ICU_TYPE_CODES:
        name = ICU_TYPE_NAMES.get(icu, "值域成员（名称待确认，见 P4）")
        return _pass(rule.rule_id, f"重症监护病房类型={icu}（{name}），在值域白名单内",
                     list_value=icu, extras={"值域名": name})
    return _fail(rule.rule_id,
                 f"重症监护病房类型={icu} 不在值域白名单 {sorted(ICU_TYPE_CODES)} 内",
                 list_value=icu, extras={"白名单": sorted(ICU_TYPE_CODES)})


def _evaluate_code_structure(
    case: CaseBundle,
    rule: Rule,
    pairs: list[tuple[str, str]],
    pattern: re.Pattern[str],
    domain: str,
    dict_lookup: DictLookup | None,
) -> RuleOutcome:
    """R9/R10 共用：编码位结构判定，字典版本可用性先于位结构判定。"""
    checked = [(name, code) for name, code in pairs if code]
    if not checked:
        return _unknown(rule.rule_id, "无法判定：本例无已填代码可校验", missing=["代码"])

    failures: list[str] = []
    unknowns: list[str] = []
    warnings: list[str] = []
    if dict_lookup is None and case.dict_version == "未刷新":
        warnings.append("字典版本未刷新，仅做位结构判定（不做字典会员校验）")

    for name, code in checked:
        member: bool | None = None
        if dict_lookup is not None:
            try:
                member = dict_lookup(code, domain)
            except Exception as exc:  # noqa: BLE001 - 字典查询失败不抛裸异常，降级显式报告
                member = None
                warnings.append(f"字典查询 {code} 失败（{exc}），降级为仅位结构判定")
        if member is False:
            # 判定次序（docs/gold-annotation.md §4）：字典缺码 → 无法判定，不判违规、不再进位结构判定。
            unknowns.append(f"字典版本 {case.dict_version} 无此码：{code}（{name or '名称空'}）")
            continue
        if not pattern.match(code):
            failures.append(f"编码位结构不合：{code}（{name or '名称空'}）不符合 {domain} 医保版 6位结构")
            continue
        if member is None and dict_lookup is not None:
            warnings.append(f"编码 {code} 的字典会员状态未知（字典不可用），仅位结构判定")

    if failures:
        return _fail(rule.rule_id, "；".join(failures),
                     list_value="；".join(code for _, code in checked),
                     evidence_query=[name for name, _ in checked if name],
                     extras={"警告": warnings, "已校验代码数": len(checked)})
    if unknowns:
        return _unknown(rule.rule_id, "无法判定（字典缺码）：" + "；".join(unknowns),
                        extras={"警告": warnings, "已校验代码数": len(checked)})
    detail = f"{domain} 编码位结构校验通过（{len(checked)} 条）"
    if warnings:
        detail += "；" + "；".join(warnings)
    return _pass(rule.rule_id, detail, extras={"警告": warnings, "已校验代码数": len(checked)})


def _evaluate_r9(case: CaseBundle, rule: Rule, dict_lookup: DictLookup | None) -> RuleOutcome:
    """R9 ICD-10 医保版 6 位结构（1 位大写字母 + 5 位数字）。"""
    return _evaluate_code_structure(case, rule, _diagnosis_codes(case), ICD10_PATTERN, "icd10", dict_lookup)


def _evaluate_r10(case: CaseBundle, rule: Rule, dict_lookup: DictLookup | None) -> RuleOutcome:
    """R10 ICD-9-CM-3 医保版 6 位全数字。"""
    return _evaluate_code_structure(case, rule, _surgery_codes(case), ICD9CM3_PATTERN, "icd9cm3", dict_lookup)


# ---------------------------------------------------------------- R11–R12


def _evaluate_r11(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R11 费用日期落在住院期间 [入院日期, 出院日期]（边界含当日）。"""
    admit, admit_bad = _parse_date(case.settlement.get("入院日期"))
    discharge, dis_bad = _parse_date(case.settlement.get("出院日期"))
    missing = []
    if admit_bad or admit is None:
        missing.append("入院日期")
    if dis_bad or discharge is None:
        missing.append("出院日期")
    if missing:
        return _unknown(rule.rule_id, f"无法判定（缺字段）：{'、'.join(missing)} 为空或非法，无法确定住院区间",
                        missing=missing)

    violations: list[str] = []
    unparseable: list[str] = []
    for index, row in enumerate(case.charges, start=1):
        if not isinstance(row, dict):
            continue
        row_date, bad = _parse_date(row.get("发生日期"))
        if bad or row_date is None:
            unparseable.append(
                f"第 {index} 行（{_text(row.get('名称')) or _text(row.get('项目码')) or '无名'}）发生日期 {_text(row.get('发生日期')) or '空'} 无法归一，不参与本条判定（显式报告）"
            )
            continue
        if row_date < admit or row_date > discharge:
            violations.append(
                f"第 {index} 行 {_text(row.get('名称')) or _text(row.get('项目码'))}：发生日期 {row_date} 越出住院区间 [{admit}, {discharge}]"
            )

    extras: dict[str, Any] = {
        "住院区间": f"[{admit}, {discharge}]",
        "越界行数": len(violations),
        "无法归一行数": len(unparseable),
    }
    if unparseable:
        extras["无法归明细目"] = unparseable
    if violations:
        return _fail(rule.rule_id,
                     "；".join(violations),
                     list_value=f"住院区间 [{admit}, {discharge}]",
                     evidence_query=["费用发生日期", "入院日期", "出院日期"],
                     extras=extras)
    detail = f"全部收费明细日期落在住院区间 [{admit}, {discharge}] 内"
    if unparseable:
        detail += f"；{len(unparseable)} 行日期无法归一已显式报告"
    return _pass(rule.rule_id, detail, extras=extras)


def _evaluate_r12(case: CaseBundle, rule: Rule) -> RuleOutcome:
    """R12 诊断与性别 / 年龄章节级匹配（词表见模块头部；逐条疾病细化进 P3）。"""
    gender = _text(case.homepage.get("性别"))
    age_raw = case.homepage.get("年龄")
    age: int | None = age_raw if isinstance(age_raw, int) and not isinstance(age_raw, bool) else None

    pairs = [(name, code) for name, code in _diagnosis_codes(case) if code]
    if not pairs:
        return _unknown(rule.rule_id, "无法判定：本例无已填诊断代码可校验", missing=["代码"])

    gender_ok = gender in ("男", "女")
    age_ok = age is not None
    if not gender_ok and not age_ok:
        return _unknown(
            rule.rule_id,
            "无法判定（缺字段）：首页性别与年龄均缺失或非法，性别/年龄相容性无从判定",
            missing=["首页性别", "首页年龄"],
        )

    warnings: list[str] = []
    if not gender_ok:
        warnings.append(
            f"首页性别 {_text(case.homepage.get('性别')) or '空'} 非「男/女」，性别相容性部分无法判定（显式降级）"
        )
    if not age_ok:
        warnings.append("首页年龄缺失或非整数，年龄限定部分跳过（显式降级）")

    violations: list[str] = []
    for name, code in pairs:
        upper = code.upper()
        if gender_ok:
            if any(upper.startswith(p) for p in FEMALE_ONLY_PREFIXES) and gender == "男":
                violations.append(f"{code}（{name}）：女性限定章节，首页性别为男")
            if any(upper.startswith(p) for p in MALE_ONLY_PREFIXES) and gender == "女":
                violations.append(f"{code}（{name}）：男性限定章节，首页性别为女")
        if age_ok and any(upper.startswith(p) for p in AGE_LIMITED_PREFIXES) and age >= 1:
            violations.append(f"{code}（{name}）：{AGE_LIMITED_PREFIXES['P']}，首页年龄={age}")

    extras: dict[str, Any] = {
        "判定层级": "章节级（逐条疾病细化见待确认 P3）",
        "警告": warnings,
        "已校验代码数": len(pairs),
    }
    if violations:
        return _fail(rule.rule_id, "；".join(violations),
                     list_value="；".join(code for _, code in pairs),
                     home_value=f"性别={gender or '空'}，年龄={age if age is not None else '空'}",
                     evidence_query=[name for name, _ in pairs if name],
                     extras=extras)
    detail = f"诊断编码章节与性别（{gender or '未声明'}）/年龄（{age if age is not None else '未声明'}）章节级相容"
    if warnings:
        detail += "；" + "；".join(warnings)
    return _pass(rule.rule_id, detail, extras=extras)


# ---------------------------------------------------------------- 调度


_HANDLERS: dict[str, Callable[..., RuleOutcome]] = {
    "R1": _evaluate_r1,
    "R2": _evaluate_r2,
    "R3": _evaluate_r3,
    "R4": _evaluate_r4,
    "R5": _evaluate_r5,
    "R6": _evaluate_r6,
    "R7": _evaluate_r7,
    "R8": _evaluate_r8,
    "R9": _evaluate_r9,
    "R10": _evaluate_r10,
    "R11": _evaluate_r11,
    "R12": _evaluate_r12,
}


def evaluate_rule(
    case: CaseBundle,
    rule_id: str,
    dict_lookup: DictLookup | None = None,
) -> RuleOutcome:
    """跑一条规则，返回判定结果。

    - 未登记的规则显式报错，不静默跳过；
    - 语义规则（R13/R14）抛 `SemanticRuleError`，由语义内核负责；
    - 待确认清单（R15/P1–P4）抛 `PendingRuleError`，不出结论、不进提交集；
    - 判定输入缺失/不可归一 → `无法判定` 三态，不抛裸异常。
    """
    if rule_id not in RULES:
        from .rules import get_pending

        pending = get_pending(rule_id)
        if pending is not None:
            raise PendingRuleError(
                f"规则 {rule_id}（{pending.name}）在待确认清单：{pending.pending_reason}"
            )
        raise KeyError(f"规则 {rule_id} 未登记在规则表")

    rule: Rule = RULES[rule_id]
    if rule.kind == KIND_SEMANTIC:
        raise SemanticRuleError(
            f"规则 {rule_id}（{rule.name}）是语义规则，须由语义内核判定并人工确认，确定性引擎不判"
        )
    if rule_id not in IMPLEMENTED_RULES:
        raise KeyError(
            f"规则 {rule_id} 尚未实现判定算子（已实现：{'、'.join(sorted(IMPLEMENTED_RULES))}）"
        )

    handler = _HANDLERS[rule_id]
    if rule_id in ("R9", "R10"):
        return handler(case, rule, dict_lookup)
    return handler(case, rule)


def evaluate_all(
    case: CaseBundle,
    rule_ids: list[str] | None = None,
    dict_lookup: DictLookup | None = None,
) -> list[RuleOutcome]:
    """按规则表顺序跑一组规则（缺省跑全部已实现的确定性规则）。"""
    ids = rule_ids or [rule.rule_id for rule in deterministic_rules()]
    return [evaluate_rule(case, rule_id, dict_lookup=dict_lookup) for rule_id in ids]


__all__ = [
    "AMOUNT_TOLERANCE",
    "DictLookup",
    "ICU_TYPE_CODES",
    "ICU_TYPE_NAMES",
    "IMPLEMENTED_RULES",
    "PendingRuleError",
    "RuleOutcome",
    "SemanticRuleError",
    "VERDICT_FAIL",
    "VERDICT_PASS",
    "VERDICT_UNKNOWN",
    "evaluate_all",
    "evaluate_rule",
]
