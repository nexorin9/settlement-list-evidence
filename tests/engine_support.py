"""规则引擎测试的共享样例工厂。

 synthetic bundle：一份「大部分规则通过」的住院结算清单，各测试按规则需要
 覆写局部字段。样例形态对齐 tests/gold/deterministic.json 的 input 契约。
"""

from __future__ import annotations

from typing import Any

from settle_evidence.core.models import CaseBundle

BASE_SETTLEMENT: dict[str, Any] = {
    "病例号": "ENG-TEST-0001",
    "住院流水号": "01",
    "医保结算等级": "三级",
    "入院日期": "2026-05-01",
    "出院日期": "2026-05-10",
    "金额合计": "10000.00",
    "医保统筹基金支付": "7000.00",
    "离院方式": "1",
    "拟接收机构名称": "",
    "住院医疗类型": "1",
    "出院诊断条目": [
        {
            "诊断类别": "出院诊断",
            "名称": "急性ST段抬高型心肌梗死",
            "代码": "I21000",
            "是否主诊断": "是",
            "手术名称": "",
            "手术代码": "",
        },
        {
            "诊断类别": "其他诊断",
            "名称": "2型糖尿病",
            "代码": "E11900",
            "是否主诊断": "否",
            "手术名称": "",
            "手术代码": "",
        },
    ],
    "主诊断条目": [
        {
            "诊断类别": "出院诊断",
            "名称": "急性ST段抬高型心肌梗死",
            "代码": "I21000",
            "是否主诊断": "是",
            "手术名称": "",
            "手术代码": "",
        },
    ],
    "手术操作条目": [],
}

BASE_HOMEPAGE: dict[str, Any] = {
    "主诊断": {"名称": "急性ST段抬高型心肌梗死", "代码": "I21000"},
    "性别": "男",
    "年龄": 62,
}


def make_bundle(
    settlement: dict[str, Any] | None = None,
    homepage: dict[str, Any] | None = None,
    charges: list[dict[str, Any]] | None = None,
    records: list[dict[str, Any]] | None = None,
    dict_version: str = "本院字典-2025Q1",
    encounter_no: str = "ENG-TEST-0001-01",
) -> CaseBundle:
    """构造测试用 CaseBundle：深拷贝基底后按入参覆写。"""
    import copy

    settled = copy.deepcopy(BASE_SETTLEMENT)
    if settlement is not None:
        settled.update(copy.deepcopy(settlement))
    home = copy.deepcopy(BASE_HOMEPAGE)
    if homepage is not None:
        home.update(copy.deepcopy(homepage))
    return CaseBundle(
        encounter_no=encounter_no,
        settlement=settled,
        homepage=home,
        charges=copy.deepcopy(charges or []),
        records=copy.deepcopy(records or []),
        dict_version=dict_version,
    )


def surgery_entry(name: str = "冠状动脉造影及经皮冠状动脉腔内血管成形术",
                  code: str = "360701", main: str = "是") -> dict[str, str]:
    return {"名称": name, "代码": code, "是否主手术操作": main}


def charge_row(name: str = "床位费", amount: str = "100.00",
               date: str = "2026-05-02", category: str = "床位费",
               item_code: str = "010101001") -> dict[str, Any]:
    return {"项目码": item_code, "名称": name, "金额": amount,
            "发生日期": date, "费用类别": category}
