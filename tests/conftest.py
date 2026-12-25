"""pytest 公共配置：导入路径 + 金标准夹具加载。

两件事：

1. 把 `src/` 放进导入路径，使 `pytest` 开箱可跑；
2. 加载 `tests/gold/` 的金标准夹具并做**字段完整性校验**——缺字段的样例
   判为**夹具错误**，不进判定（既不计入命中，也不计入误判）。

夹具错误必须显式暴露，不能悄悄混进准确率分子分母里：夹具坏了要修夹具。
"""

from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
TOOLS = os.path.join(ROOT, "tools")
for path in (SRC, TOOLS, ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from tools.gold_fixture import (  # noqa: E402  - 需先补好导入路径
    FixtureError,
    GoldCase,
    load_gold_report,
    split_by_implemented,
)


@pytest.fixture(scope="session")
def gold_report():
    """金标准夹具自检结果（含夹具错误清单）。"""
    return load_gold_report()


@pytest.fixture(scope="session")
def gold_cases(gold_report) -> list[GoldCase]:
    """合格的金标准样例；夹具错误已被剔除。"""
    return gold_report.cases


@pytest.fixture(scope="session")
def gold_errors(gold_report) -> list[str]:
    """夹具错误清单：样例本身不合格，不进判定。"""
    return gold_report.errors


@pytest.fixture(scope="session")
def gold_case_ids(gold_cases) -> list[str]:
    return [case.case_id for case in gold_cases]


@pytest.fixture(scope="session")
def scorable_gold_cases(gold_cases) -> list[GoldCase]:
    """规则算子已实现、可参与计分的样例。

    规则算子还没写出来的样例**不删**（它们是金标准的一部分），只是暂时
    不参与计分——否则会把「引擎还没做这条规则」误伤成「引擎判错了」。
    """
    from settle_evidence.core.engine import IMPLEMENTED_RULES

    scorable, _pending = split_by_implemented(gold_cases, IMPLEMENTED_RULES)
    return scorable


def pytest_report_header(config) -> list[str]:  # noqa: ARG001
    """pytest 头部报出金标准现状，避免「跑绿了但金标准是空的」。"""
    report = load_gold_report()
    kinds = "、".join(f"{k}={v}" for k, v in sorted(report.kind_counts().items()))
    return [
        f"金标准：{len(report.cases)} 例，负样本 {len(report.negative_cases)} 例"
        f"（{report.negative_ratio:.0%}），负样本类别 {kinds or '无'}",
        f"夹具错误：{len(report.errors)} 条",
    ]


__all__ = ["FixtureError", "GoldCase", "load_gold_report", "split_by_implemented"]
