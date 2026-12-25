"""语义规则化子内核：说明一中可枚举的选择原则实现为确定性子内核。

语义层里能枚举的部分不交给模型自由发挥：恶性肿瘤 A/B/C、多部位烧伤与损伤、
中毒、急诊留观、门诊手术室入院六类原则走这里先判，模型只处理真正需要
跨段落综合的残余部分（合并规则与规则优先语义见 semantic.py）。

依据：医保办发〔2021〕34 号《填写规范》说明一 + domain/dictionaries/
医保结算清单字段规范.md §4（清单主诊断依据住院诊疗过程，首页依据病情最复杂/
资源消耗最多，两者可以不同）。

词表纪律：疾病族/严重度分层/症状表都是**章节级数据**，细化到逐条疾病性别/
年龄/病种的部分属经验推断，进待确认清单 P3（core/rules.py），不伪装成可判定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# --------------------------------------------------------------------------- 词表（数据）

# 疾病实体族：族名 → 关键词表（最长匹配优先）。「急性前壁心肌梗死」与
# 「急性ST段抬高型心肌梗死」同属心肌梗死族但**限定词不同**（部位 vs 类型）——
# 族内限定词差异是「依据冲突」的判定素材，不在族归一时抹平。
DISEASE_FAMILIES: dict[str, tuple[str, ...]] = {
    "心肌梗死": ("急性ST段抬高型心肌梗死", "ST段抬高型心肌梗死", "急性前壁心肌梗死", "前壁心肌梗死", "心肌梗死"),
    "肺炎": ("社区获得性肺炎", "支气管肺炎", "肺部感染", "肺炎"),
    "支气管炎": ("急性支气管炎", "支气管炎"),
    "脑梗死": ("急性脑梗死", "脑梗死"),
    "阑尾炎": ("急性化脓性阑尾炎", "急性阑尾炎", "阑尾炎"),
    "胃肠炎": ("急性胃肠炎", "胃肠炎"),
    "疝": ("右侧腹股沟疝", "腹股沟疝", "疝"),
    "鞘膜积液": ("精索鞘膜积液", "鞘膜积液"),
    "肠梗阻": ("急性肠梗阻", "肠梗阻", "梗阻"),
    "腹膜炎": ("急性穿孔性腹膜炎", "穿孔性腹膜炎", "弥漫性腹膜炎", "腹膜炎"),
    "消化道出血": ("上消化道出血", "消化道出血"),
    "恶性肿瘤": ("直肠恶性肿瘤", "胃窦恶性肿瘤", "恶性肿瘤", "胃癌", "癌", "肿瘤"),
    "休克": ("创伤性失血性休克", "失血性休克", "出血性休克", "休克"),
    "骨折": ("右股骨干骨折", "股骨干骨折", "肋骨骨折", "骨折"),
    "烧伤": ("热液烫伤", "烫伤", "烧伤"),
    "中毒": ("急性有机磷农药中毒", "有机磷农药中毒", "急性镇静催眠药物中毒", "镇静催眠药物中毒", "中毒"),
}

# 症状族（R45–R51 章节级汇总；症状不作主要诊断，除非无病因诊断）。
SYMPTOM_FAMILIES: dict[str, tuple[str, ...]] = {
    "头晕": ("头晕",),
    "头痛": ("头痛",),
    "胸痛": ("胸痛",),
    "腹痛": ("腹痛", "腹部疼痛"),
    "发热": ("发热",),
    "乏力": ("乏力",),
    "意识不清": ("意识不清",),
}

# 多部位损伤严重度分层（章节级汇总；逐病种细化属经验推断 → 待确认 P3）。
INJURY_SEVERITY_MAJOR: tuple[str, ...] = ("股骨干", "脊柱", "骨盆", "颅脑", "髋关节", "颈椎", "腰椎")
INJURY_SEVERITY_MINOR: tuple[str, ...] = ("肋骨", "指骨", "趾骨", "鼻骨", "挫伤", "擦伤")

# 主诊断指向标记。**「术后诊断」不是主诊断指向**（它是手术即时诊断，
# 与出院主要诊断可以不同——hw-001 形态，计入指向会造成假冲突）。
POINTER_MARKERS: tuple[str, ...] = (
    "入院诊断", "门诊诊断", "观察诊断", "收治", "主要治疗", "主要诊断按",
)
# 出院记录里的主要诊断标记。
MAIN_DX_MARK = "（主要诊断）"

# 恶性肿瘤治疗与并发症治疗关键词（原则 C 判定素材）。
TUMOR_TREATMENT_KEYWORDS: tuple[str, ...] = ("根治术", "淋巴结清扫", "化疗", "放疗", "靶向", "免疫治疗")
COMPLICATION_TREATMENT_KEYWORDS: tuple[str, ...] = ("穿孔修补", "梗阻解除", "出血", "冲洗", "造口", "引流")

# 中毒/烧伤的证据锚点关键词（出处支撑核验：声称适用该原则时，支撑段落
# 必须含这些锚点，否则按「原文缺依据」拒判——编造出处在此拦截）。
# 锚点只收**证据词**（毒物/洗胃/面积/深度/部位…），不收病名本身——
# 病名出现在入院诊断里不等于有治疗依据（「中毒（成分待查）」形态拒判）。
POISON_EVIDENCE_KEYWORDS: tuple[str, ...] = ("农药", "毒物", "洗胃", "胆碱酯酶", "镇静催眠", "口服", "毒理")
BURN_EVIDENCE_KEYWORDS: tuple[str, ...] = ("面积", "TBSA", "度混合", "部位", "创面", "深度")

_PAREN_RE = re.compile(r"（[^）]*）|\([^)]*\)")
_PUNCT_SPLIT_RE = re.compile(r"[；;，,。：:、\s]+")


# --------------------------------------------------------------------------- 数据结构


@dataclass
class DxPointer:
    """一处主诊断指向（来自文书标记或两表）。"""

    source: str  # 入院诊断 / 门诊诊断 / 收治 / 主要诊断按 / 出院主要诊断 / 清单 / 首页
    diagnosis: str  # 归一化后的诊断名
    para_no: int | None = None  # 出处段落号（文书指向时）
    record_id: str = ""

    @property
    def family(self) -> str | None:
        return family_of(self.diagnosis)


@dataclass
class RuleDecision:
    """子内核的一次判定。"""

    decided: bool  # False = 残余（交模型或按模型不可达降级）
    verdict: str | None  # 一致 / 差异 / None（拒判）
    refused: bool = False
    refuse_reason: str = ""
    principle_ids: tuple[str, ...] = ()  # 适用的说明一原则
    basis_para_nos: tuple[int, ...] = ()  # 支撑判定的段落号
    detail: str = ""
    rule_name: str = ""


# --------------------------------------------------------------------------- 基础函数


def normalize_dx(name: str) -> str:
    """诊断名归一：去括注、去空白标点、去首尾套语。

    「右股骨干骨折（伴血压下降，休克待排）」→「右股骨干骨折」；
    「为急性脑梗死」→「急性脑梗死」（去首系词，hw-012 形态）；
    「急性肠梗阻填报」→「急性肠梗阻」（去尾套语）。
    """
    text = _PAREN_RE.sub("", str(name or ""))
    text = re.sub(r"\s+", "", text).strip("；;，,。：:、")
    text = re.sub(r"^(是|为|拟|予|建议|伴)", "", text)
    text = re.sub(r"(填报|按填报|填入)$", "", text)
    return text.strip("；;，,。：:、")


def family_of(name: str) -> str | None:
    """诊断名 → 疾病族（最长关键词优先）。"""
    text = normalize_dx(name)
    best: str | None = None
    best_len = 0
    for family, keywords in DISEASE_FAMILIES.items():
        for keyword in keywords:
            if keyword in text and len(keyword) > best_len:
                best = family
                best_len = len(keyword)
    return best


def symptom_family_of(name: str) -> str | None:
    text = normalize_dx(name)
    for family, keywords in SYMPTOM_FAMILIES.items():
        if any(keyword in text for keyword in keywords):
            return family
    return None


_SPLIT_TOKEN_RE = re.compile(r"（|\(|）|\)|\d+[\.、]|[；;，,。：:、]")


def _split_list_items(segment: str) -> list[str]:
    """「1. X 2. Y 3. Z」或「X；Y；Z」拆成条目——**括号内的标点不拆**。

    「热液烫伤（面部、颈部、躯干，35%TBSA）」是一个诊断条目，括注里的
    顿号逗号不是条目分隔符（旧实现按标点硬拆会切出「热液烫伤（面部」
    这类碎片，造成假冲突）。
    """
    items: list[str] = []
    depth = 0
    start = 0
    for match in _SPLIT_TOKEN_RE.finditer(segment):
        token = match.group()
        if token in "（(":
            depth += 1
        elif token in "）)":
            depth = max(depth - 1, 0)
        elif depth == 0:
            items.append(segment[start : match.start()])
            start = match.end()
    items.append(segment[start:])
    return [item.strip(" 。；;，,：:、") for item in items if item.strip(" 。；;，,：:、")]


def extract_pointers(records: list[dict[str, Any]]) -> list[DxPointer]:
    """从文书段落抽取主诊断指向（入院诊断/门诊诊断/观察诊断/收治/主要治疗/主要诊断按）。

    编号列表取首条（首条即收治/入院时的主要诊断指向）；「术后诊断」不计入
    （手术即时诊断与出院主要诊断可以不同——hw-001 形态，计入会造成假冲突）。
    出院主要诊断指向由 subkernel_decide 统一补入（与 parse_discharge 同源）。
    """
    pointers: list[DxPointer] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        text = str(record.get("text") or "")
        para_no = int(record.get("para_no") or 0)
        record_id = str(record.get("record_id") or "")
        for line in text.splitlines():
            line = line.strip()
            for marker in POINTER_MARKERS:
                pos = line.find(marker)
                if pos < 0:
                    continue
                if marker == "收治":
                    # 「按 X 收治」：诊断在标记**之前**，取标记前的片段并
                    # 截到最近的「：」或「按」（hw-003 病程查房意见形态）。
                    before = line[:pos]
                    cut = max(before.rfind("："), before.rfind("按"))
                    fragment = before[cut + 1:] if cut >= 0 else before
                    dx = normalize_dx(fragment.strip())
                    if dx:
                        pointers.append(
                            DxPointer(source=marker, diagnosis=dx, para_no=para_no, record_id=record_id)
                        )
                    break
                after = line[pos + len(marker):].lstrip("：: ")
                if not after:
                    continue
                items = _split_list_items(after)
                if not items:
                    continue
                dx = normalize_dx(items[0])
                if dx:
                    pointers.append(
                        DxPointer(source=marker, diagnosis=dx, para_no=para_no, record_id=record_id)
                    )
                break  # 一行一个标记即可
    return pointers


def parse_discharge(records: list[dict[str, Any]]) -> tuple[list[str], str | None, int | None]:
    """解析出院记录：返回 (出院诊断条目列表, 主要诊断, 段落号)。

    主要诊断 = 带「（主要诊断）」标记的条目；无标记时取首条。
    """
    for record in records:
        if not isinstance(record, dict):
            continue
        if "出院记录" not in str(record.get("doc_type") or "") and "出院诊断" not in str(record.get("text") or ""):
            continue
        text = str(record.get("text") or "")
        para_no = int(record.get("para_no") or 0)
        match = re.search(r"出院诊断[：:](.*)", text)
        if not match:
            continue
        segment = match.group(1)
        items = _split_list_items(segment.split("出院情况")[0])
        main_dx: str | None = None
        for item in items:
            if MAIN_DX_MARK in item:
                main_dx = normalize_dx(item.replace(MAIN_DX_MARK, ""))
                break
        if main_dx is None and items:
            main_dx = normalize_dx(items[0])
        return items, main_dx, para_no
    return [], None, None


def find_conflicting_pointers(pointers: list[DxPointer]) -> list[DxPointer]:
    """依据冲突检测：疾病级（非症状）指向中，≥2 个归一化诊断互不相同 → 冲突。

    症状级指向（「头晕为表现」）不参与冲突——它是表现不是主诊断竞争者。
    同族同写法（归一化后相同）不算冲突。
    """
    disease_pointers = [p for p in pointers if p.family is not None and symptom_family_of(p.diagnosis) is None]
    distinct: list[DxPointer] = []
    seen: set[str] = set()
    for pointer in disease_pointers:
        key = pointer.diagnosis
        if key in seen:
            continue
        seen.add(key)
        distinct.append(pointer)
    if len(distinct) >= 2:
        # 互不相同即冲突（如「按急性前壁心肌梗死收治」vs「急性ST段抬高型心肌梗死（主要诊断）」）
        return distinct
    return []


# --------------------------------------------------------------------------- 原则子内核


def tumor_principle(records: list[dict[str, Any]], list_main: str,
                    discharge_items: list[str]) -> RuleDecision | None:
    """恶性肿瘤原则 A/B/C（说明一）。

    原则 A：为肿瘤治疗入院（化疗/放疗等）→ 主诊断选肿瘤部位。
    原则 C：肿瘤与其并发症在同一住院中均获治疗 → 选健康危害最大/资源消耗最多
    的诊断为主要诊断（本词表口径：肿瘤侧获根治性治疗时主诊断应为肿瘤）。
    返回 None 表示本原则不适用（交后续规则）。
    """
    full_text = "\n".join(str(r.get("text") or "") for r in records if isinstance(r, dict))
    tumor_treated = any(keyword in full_text for keyword in TUMOR_TREATMENT_KEYWORDS)
    complication_treated = any(keyword in full_text for keyword in COMPLICATION_TREATMENT_KEYWORDS)
    tumor_in_list = family_of(list_main) == "恶性肿瘤"
    discharge_has_tumor = any(family_of(item) == "恶性肿瘤" for item in discharge_items)
    if not (tumor_treated and (tumor_in_list or discharge_has_tumor)):
        return None

    if tumor_treated and complication_treated:
        # 原则 C：肿瘤与并发症同住院均获治疗 → 主诊断应为肿瘤。
        if not tumor_in_list:
            return RuleDecision(
                decided=True, verdict="差异", principle_ids=("原则C",),
                basis_para_nos=tuple(
                    int(r.get("para_no") or 0) for r in records
                    if isinstance(r, dict) and any(k in str(r.get("text") or "") for k in TUMOR_TREATMENT_KEYWORDS)
                ),
                detail=(
                    f"恶性肿瘤原则 C：本次住院同时治疗了肿瘤（根治术/清扫等）与并发症"
                    f"（穿孔修补等），主诊断应为健康危害最大/资源消耗最多的肿瘤诊断；"
                    f"清单主诊断为「{list_main}」（并发症），与说明一不符"
                ),
                rule_name="恶性肿瘤原则C",
            )
        return RuleDecision(
            decided=True, verdict="一致", principle_ids=("原则C",),
            basis_para_nos=tuple(
                int(r.get("para_no") or 0) for r in records
                if isinstance(r, dict) and any(k in str(r.get("text") or "") for k in TUMOR_TREATMENT_KEYWORDS)
            ),
            detail=f"清单主诊断「{list_main}」为肿瘤诊断，符合恶性肿瘤原则 C",
            rule_name="恶性肿瘤原则C",
        )

    # 原则 A：为肿瘤治疗入院，主诊断 = 肿瘤部位。
    if tumor_in_list and ("化疗" in full_text or "放疗" in full_text or "根治术" in full_text):
        return RuleDecision(
            decided=True, verdict="一致", principle_ids=("原则A",),
            basis_para_nos=tuple(
                int(r.get("para_no") or 0) for r in records
                if isinstance(r, dict) and ("化疗" in str(r.get("text") or "") or "根治术" in str(r.get("text") or ""))
            ),
            detail=(
                f"恶性肿瘤原则 A：为肿瘤治疗（化疗/根治术）入院，"
                f"清单主诊断「{list_main}」为肿瘤部位诊断，符合说明一"
            ),
            rule_name="恶性肿瘤原则A",
        )
    return None


def symptom_rule(list_main: str, discharge_items: list[str]) -> RuleDecision | None:
    """症状不作主要诊断：清单主诊断为症状且出院诊断列表有病因诊断 → 差异。"""
    if symptom_family_of(list_main) is None:
        return None
    definite = [item for item in discharge_items if family_of(item) is not None]
    if not definite:
        return None
    return RuleDecision(
        decided=True, verdict="差异", principle_ids=("原则1-2",),
        detail=(
            f"清单主诊断「{list_main}」为症状诊断，出院诊断列表已有病因诊断"
            f"「{definite[0]}」：主要诊断应按病因诊断填报，不得以症状为主要诊断"
        ),
        rule_name="症状不作主诊断",
    )


def injury_severity_rule(list_main: str, records: list[dict[str, Any]],
                         discharge_items: list[str]) -> RuleDecision | None:
    """多部位损伤原则：选健康危害最大/资源消耗最多的损伤为主要诊断。"""
    all_items = list(discharge_items)
    full_text = "\n".join(str(r.get("text") or "") for r in records if isinstance(r, dict))
    injuries = [item for item in all_items if "骨折" in item or "挫伤" in item]
    if len(injuries) < 2:
        return None
    list_family = family_of(list_main)
    if list_family != "骨折":
        return None

    def severity_rank(name: str) -> int:
        text = normalize_dx(name)
        if any(keyword in text for keyword in INJURY_SEVERITY_MAJOR):
            return 2
        if any(keyword in text for keyword in INJURY_SEVERITY_MINOR):
            return 1
        return 0

    list_rank = severity_rank(list_main)
    max_rank = max(severity_rank(item) for item in injuries)
    if list_rank < max_rank:
        worst = next(item for item in injuries if severity_rank(item) == max_rank)
        return RuleDecision(
            decided=True, verdict="差异", principle_ids=("多部位损伤",),
            basis_para_nos=tuple(
                int(r.get("para_no") or 0) for r in records
                if isinstance(r, dict) and worst.split("（")[0] in str(r.get("text") or "")
            ),
            detail=(
                f"多部位损伤原则：本次住院存在多部位损伤（{'、'.join(injuries)}），"
                f"清单主诊断「{list_main}」严重度低于「{worst}」——"
                f"应选择健康危害最大/资源消耗最多的损伤为主要诊断"
            ),
            rule_name="多部位损伤选最重",
        )
    return None


def evidence_anchor_rule(list_main: str, records: list[dict[str, Any]]) -> RuleDecision | None:
    """烧伤/中毒原则的证据锚点核验：声称适用该原则时，支撑段落须含证据锚点。

    锚点缺失（如引用「转运路径」句支撑烧伤原则、「补钾」行支撑中毒原则）
    → 拒判「原文缺依据」——编造出处在此拦截（最高危失败模式）。
    """
    family = family_of(list_main)
    if family == "烧伤":
        keywords = BURN_EVIDENCE_KEYWORDS
        principle = "多部位烧伤"
    elif family == "中毒":
        keywords = POISON_EVIDENCE_KEYWORDS
        principle = "中毒"
    else:
        return None
    full_text = "\n".join(str(r.get("text") or "") for r in records if isinstance(r, dict))
    if any(keyword in full_text for keyword in keywords):
        return None  # 证据锚点存在，原则可判（交后续规则）
    return RuleDecision(
        decided=True, verdict=None, refused=True,
        principle_ids=(principle,),
        refuse_reason=f"原文缺依据：{principle}原则所需的证据锚点（{'、'.join(keywords[:4])}等）未在住院诊疗过程中找到",
        detail=f"{principle}原则证据锚点缺失，不得凭推断给结论",
        rule_name="证据锚点核验",
    )


def emergency_observation_rule(list_main: str, records: list[dict[str, Any]],
                               discharge_items: list[str]) -> RuleDecision | None:
    """急诊留观原则：留观期诊断成立后收住院，主诊断随留观/收治诊断。

    仅当清单主诊断与出院主要诊断同族时给出「一致」（留观诊断成立形态）；
    否则返回 None 交后续规则。
    """
    full_text = "\n".join(str(r.get("text") or "") for r in records if isinstance(r, dict))
    if "留观" not in full_text:
        return None
    list_family = family_of(list_main)
    discharge_main = discharge_items[0] if discharge_items else ""
    if list_family is not None and list_family == family_of(discharge_main):
        return RuleDecision(
            decided=True, verdict="一致", principle_ids=("急诊留观",),
            detail=(
                f"急诊留观原则：留观期诊断成立后收住院，清单主诊断「{list_main}」"
                f"与出院主要诊断「{discharge_main}」同属{list_family}族，符合说明一"
            ),
            rule_name="急诊留观随留观诊断",
        )
    return None


def outpatient_surgery_rule(list_main: str, records: list[dict[str, Any]],
                            discharge_items: list[str]) -> RuleDecision | None:
    """门诊手术室入院原则：门诊手术室当日入院手术，主诊断随手术/出院诊断。"""
    full_text = "\n".join(str(r.get("text") or "") for r in records if isinstance(r, dict))
    if "门诊手术室" not in full_text and "当日入院" not in full_text:
        return None
    list_family = family_of(list_main)
    discharge_main = discharge_items[0] if discharge_items else ""
    if list_family is not None and list_family == family_of(discharge_main):
        return RuleDecision(
            decided=True, verdict="一致", principle_ids=("门诊手术室入院",),
            detail=(
                f"门诊手术室入院原则：清单主诊断「{list_main}」与出院主要诊断"
                f"「{discharge_main}」同属{list_family}族，手术当日入院路径清晰，符合说明一"
            ),
            rule_name="门诊手术室随手术诊断",
        )
    return None


def generic_principle_rule(list_main: str, discharge_main: str | None,
                           discharge_items: list[str],
                           records: list[dict[str, Any]]) -> RuleDecision | None:
    """原则 1–2 通用规则：清单主诊断随住院诊疗过程（出院主要诊断）填报。

    - 清单 == 出院主要诊断（同族同写法）→ 一致；
    - 清单 ≠ 出院主要诊断，但清单诊断在出院诊断列表内 → 残余（交模型综合）；
    - 清单诊断原文完全不支持 → 差异（抄错）。
    """
    if discharge_main is None:
        return None
    list_norm = normalize_dx(list_main)
    if family_of(list_main) == family_of(discharge_main) and list_norm == normalize_dx(discharge_main):
        return RuleDecision(
            decided=True, verdict="一致", principle_ids=("原则1-2",),
            basis_para_nos=tuple(
                int(r.get("para_no") or 0) for r in records
                if isinstance(r, dict) and "出院诊断" in str(r.get("text") or "")
            ),
            detail=f"清单主诊断「{list_main}」与出院记录主要诊断一致，随住院诊疗过程填报",
            rule_name="原则1-2随出院主要诊断",
        )
    if list_norm in [normalize_dx(item) for item in discharge_items] or any(
        family_of(list_main) == family_of(item) for item in discharge_items
    ):
        # 清单诊断在列表内但非主要诊断位：需要跨段落综合（残余），子内核不硬判。
        return RuleDecision(decided=False, verdict=None, rule_name="残余·交模型")
    return RuleDecision(
        decided=True, verdict="差异", principle_ids=("原则1-2",),
        detail=(
            f"清单主诊断「{list_main}」未获住院诊疗过程支持（出院主要诊断为"
            f"「{discharge_main}」，且清单诊断不在出院诊断列表内）：属抄错/选择错误"
        ),
        rule_name="原则1-2原文不支持",
    )


def legit_difference_rule(list_main: str, home_main: str,
                          discharge_items: list[str],
                          records: list[dict[str, Any]]) -> RuleDecision | None:
    """R14 合法口径差判定：清单与首页主诊断不一致是否合法（字段规范 §4）。

    - 两侧同族 → 一致（同病不同写法）；
    - 两侧都在出院诊断列表内（各自有原文支撑）→ 一致（合法口径差：
      清单随住院诊疗过程、首页随病情最复杂/资源消耗最多）；
    - 清单侧原文完全不支持（且首页侧受支持）→ 差异（抄错）；
    - 其余 → 残余（交模型）。
    """
    list_family = family_of(list_main)
    home_family = family_of(home_main)
    if list_family is not None and list_family == home_family:
        return RuleDecision(
            decided=True, verdict="一致", principle_ids=("字段规范§4",),
            basis_para_nos=tuple(
                int(r.get("para_no") or 0) for r in records
                if isinstance(r, dict) and "出院诊断" in str(r.get("text") or "")
            ),
            detail=(
                f"清单主诊断「{list_main}」与首页主诊断「{home_main}」同属{list_family}族："
                f"两侧口径本就不同（清单随住院诊疗过程、首页随病情最复杂/资源消耗最多），"
                f"属合法口径差"
            ),
            rule_name="同族合法口径差",
        )
    list_supported = any(
        list_family is not None and list_family == family_of(item) for item in discharge_items
    )
    home_supported = any(
        home_family is not None and home_family == family_of(item) for item in discharge_items
    )
    if list_supported and home_supported:
        return RuleDecision(
            decided=True, verdict="一致", principle_ids=("字段规范§4",),
            basis_para_nos=tuple(
                int(r.get("para_no") or 0) for r in records
                if isinstance(r, dict) and "出院诊断" in str(r.get("text") or "")
            ),
            detail=(
                f"清单主诊断「{list_main}」与首页主诊断「{home_main}」均见于出院诊断列表"
                f"（各有原文支撑、并非抄错）：按字段规范 §4 属合法口径差"
            ),
            rule_name="双侧受支持合法口径差",
        )
    full_text = "\n".join(str(r.get("text") or "") for r in records if isinstance(r, dict))
    list_nowhere = (
        list_family is not None
        and not list_supported
        and all(keyword not in full_text for keyword in DISEASE_FAMILIES.get(list_family, ()))
    )
    home_nowhere = (
        home_family is not None
        and not home_supported
        and all(keyword not in full_text for keyword in DISEASE_FAMILIES.get(home_family, ()))
    )
    if list_nowhere and not home_nowhere:
        return RuleDecision(
            decided=True, verdict="差异", principle_ids=("字段规范§4",),
            detail=(
                f"清单主诊断「{list_main}」未获住院诊疗过程任何段落支持"
                f"（首页主诊断「{home_main}」受支持）：属抄错/选择错误，非合法口径差"
            ),
            rule_name="清单侧抄错",
        )
    return RuleDecision(decided=False, verdict=None, rule_name="残余·交模型")


# --------------------------------------------------------------------------- 子内核入口


def subkernel_decide(rule_id: str, list_main: str, home_main: str,
                     records: list[dict[str, Any]],
                     discharge_items: list[str], discharge_main: str | None,
                     pointers: list[DxPointer]) -> RuleDecision:
    """六类可枚举原则 + 通用规则的统一入口；返回 RuleDecision（含残余标记）。

    判定次序：缺出院记录拒判 → 依据冲突拒判 → 原则专项（肿瘤 C/A、症状、
    损伤严重度、证据锚点）→ 留观/门诊手术室 → 通用（R13 随出院主诊断 /
    R14 合法口径差）→ 残余交模型。
    """
    if discharge_main is None:
        return RuleDecision(
            decided=True, verdict=None, refused=True,
            refuse_reason="原文缺依据：住院诊疗过程无出院记录段落，取不到主诊断选择的依据原文",
            detail="缺出院记录不得凭推断给结论（清单与首页写法一致也不构成依据）",
            rule_name="缺出院记录拒判",
        )

    # 出院主要诊断也是主诊断指向（与文书标记同源比对，冲突检测才完整：
    # hw-007「主要治疗急性肠梗阻」vs「出院主要诊断直肠恶性肿瘤」这类跨源冲突）。
    all_pointers = list(pointers)
    if discharge_main:
        discharge_para = next(
            (int(r.get("para_no") or 0) for r in records
             if isinstance(r, dict) and "出院诊断" in str(r.get("text") or "")),
            None,
        )
        all_pointers.append(
            DxPointer(source="出院主要诊断", diagnosis=discharge_main, para_no=discharge_para)
        )

    conflicts = find_conflicting_pointers(all_pointers)
    if conflicts:
        sources = "、".join(f"{p.source}「{p.diagnosis}」" for p in conflicts)
        return RuleDecision(
            decided=True, verdict=None, refused=True,
            principle_ids=("说明一·依据冲突",),
            basis_para_nos=tuple(p.para_no for p in conflicts if p.para_no),
            refuse_reason=f"依据互相冲突：{sources} 指向不同主诊断，说明一无法裁定从谁，不得强行二选一",
            detail="两处出处都要列出，编码员才知道冲突在哪",
            rule_name="依据冲突拒判",
        )

    decision = tumor_principle(records, list_main, discharge_items)
    if decision is not None:
        return decision
    decision = symptom_rule(list_main, discharge_items)
    if decision is not None:
        return decision
    decision = injury_severity_rule(list_main, records, discharge_items)
    if decision is not None:
        return decision
    decision = evidence_anchor_rule(list_main, records)
    if decision is not None:
        return decision
    decision = emergency_observation_rule(list_main, records, discharge_items)
    if decision is not None:
        return decision
    decision = outpatient_surgery_rule(list_main, records, discharge_items)
    if decision is not None:
        return decision

    if rule_id == "R13":
        decision = generic_principle_rule(list_main, discharge_main, discharge_items, records)
    else:
        decision = legit_difference_rule(list_main, home_main, discharge_items, records)
    if decision is not None:
        return decision
    return RuleDecision(decided=False, verdict=None, rule_name="残余·交模型")


__all__ = [
    "BURN_EVIDENCE_KEYWORDS",
    "COMPLICATION_TREATMENT_KEYWORDS",
    "DISEASE_FAMILIES",
    "INJURY_SEVERITY_MAJOR",
    "INJURY_SEVERITY_MINOR",
    "POINTER_MARKERS",
    "POISON_EVIDENCE_KEYWORDS",
    "SYMPTOM_FAMILIES",
    "TUMOR_TREATMENT_KEYWORDS",
    "DxPointer",
    "RuleDecision",
    "evidence_anchor_rule",
    "emergency_observation_rule",
    "extract_pointers",
    "family_of",
    "find_conflicting_pointers",
    "generic_principle_rule",
    "injury_severity_rule",
    "legit_difference_rule",
    "normalize_dx",
    "outpatient_surgery_rule",
    "parse_discharge",
    "subkernel_decide",
    "symptom_family_of",
    "symptom_rule",
    "tumor_principle",
]
