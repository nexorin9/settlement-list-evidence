"""公开数据集获取脚本（T56 数据获取）。

检索并下载两类公开数据集的**来源文档**：

1. 病案首页 / 医保结算清单**字段级结构样例**（填写规范类公开文档）；
2. 住院诊疗过程**文本样例**（病历书写规范类公开文档）。

候选源按本机实测可达性排序写进 `CANDIDATE_SOURCES`（2026-12 实测：国家医保局
系/政府网/中新网可达；UCI/Kaggle/CHIP 从本机不可达——不可达候选**按设计走降级
路径**，不空转）。逐个做完整性校验（文件大小 / 魔数 / 必需标记 / 结构化数据的
必需字段），校验不过显式报错并记录进 manifest。

降级语义（断网硬要求）：

- 下载或校验失败 → 若 `tests/datasets/cache/<id>/` 有本地缓存快照，用缓存继续，
  日志与 manifest 显式标注「本次未获取新数据」；
- 无缓存且无网络 → 该候选显式记为 failed（带原因），**不抛裸异常、不空转**；
- 全部候选都拿不到（无 fetched/cached/skipped_existing）→ 退出码 2 显式失败。

幂等：目标文件已存在且完整性校验通过 → 跳过下载（status=skipped_existing）；
已存在但校验不过 → 重下一次，仍不过则记 failed。

产物只落 `tests/datasets/public/`（下载件 + manifest.json）与
`tests/datasets/cache/`（本地缓存快照，脚本不自动写入缓存——缓存由院内预置）；
路径校验写死在代码里，拒绝写出 tests/datasets/ 之外。

用法：

    python scripts/fetch_public_datasets.py            # 正常获取（可重跑）
    python scripts/fetch_public_datasets.py --offline  # 强制走降级路径（测试用）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

import httpx

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(HERE)
DATASETS_ROOT = os.path.join(PROJECT_ROOT, "tests", "datasets")
PUBLIC_ROOT = os.path.join(DATASETS_ROOT, "public")
CACHE_ROOT = os.path.join(DATASETS_ROOT, "cache")
MANIFEST_PATH = os.path.join(PUBLIC_ROOT, "manifest.json")

# 允许写入的根：产物隔离硬校验（T56 要求 4）。
ALLOWED_WRITE_ROOTS = (os.path.realpath(DATASETS_ROOT),)
# 明确禁止写入的路径片段（金标准目录绝不沾）。
FORBIDDEN_PATH_TOKENS = ("tests/gold", os.path.join("tests", "gold"))

# 候选源（按本机实测可达性排序）。license 字段写明来源与许可证口径，不冒充。
CANDIDATE_SOURCES: list[dict[str, Any]] = [
    {
        "id": "nhsa_settlement_list_34",
        "title": "医疗保障基金结算清单及填写规范（医保办发〔2021〕34 号修订版）",
        "purpose": "病案首页/结算清单字段级结构样例：结算清单字段集与填写规范原文",
        "kind": "spec_pdf",
        "url": (
            "https://ybj.shandong.gov.cn/module/download/downfile.jsp"
            "?classid=0&filename=17f6629406f343628a1e32a5954f153f.pdf"
        ),
        "filename": "settlement_list_34.pdf",
        "license": (
            "国家医保局公开发布的规范性文件（医保办发〔2021〕34 号），经山东省医保局"
            "公开下载页转发；仅用于内部研究与测试参照，内容版权归发布机关，不主张、"
            "不商业再分发"
        ),
        "integrity": {
            "min_bytes": 1_000_000,
            "magic": b"%PDF",
            "markers": [],
            "note": "PDF 无记录条数口径；以文件大小 + %PDF 魔数 + 来源 URL 校验",
        },
    },
    {
        "id": "govcn_mrq_control_2021",
        "title": "病案管理质量控制指标（2021 年版）（国卫办医函〔2021〕28 号附件）",
        "purpose": "病案首页字段级结构的质控指标口径（主要诊断/手术编码正确率等公式）",
        "kind": "spec_pdf",
        "url": (
            "https://www.gov.cn/zhengce/zhengceku/2021-01/21/5581629/files/"
            "a88cd62807da4feb8c7c52635bff4909.pdf"
        ),
        "filename": "mrq_control_2021.pdf",
        "license": "中国政府网公开发布的规范性文件附件；仅用于内部研究与测试参照",
        "integrity": {
            "min_bytes": 100_000,
            "magic": b"%PDF",
            "markers": [],
            "note": "PDF 无记录条数口径；以文件大小 + %PDF 魔数 + 来源 URL 校验",
        },
    },
    {
        "id": "mr_writing_spec_2010",
        "title": "病历书写基本规范（卫医政发〔2010〕11 号，全文转载）",
        "purpose": "住院诊疗过程文本样例：入院记录/病程记录/手术记录/出院记录的结构要求",
        "kind": "spec_html",
        "url": "https://www.chinanews.com.cn/jk/news/2010/02-04/2110514.shtml",
        "filename": "mr_writing_spec_2010.html",
        "license": (
            "原发布机关为国家卫生计生委（全文经中国新闻网公开转载）；仅用于内部研究"
            "与测试参照，内容版权归发布机关"
        ),
        "integrity": {
            "min_bytes": 20_000,
            "magic": None,
            "markers": ["病历书写", "出院记录", "病程记录"],
            "note": "以文件大小 + 必需标记（规范关键章节名）校验",
        },
    },
    {
        "id": "uci_diabetes_130_readmission",
        "title": "UCI Diabetes 130-US hospitals 1999-2008（结构化住院诊疗公开样例）",
        "purpose": "住院诊疗结构化字段公开样例（候选；本机实测不可达，按设计走降级）",
        "kind": "csv_dataset",
        "url": (
            "https://archive.ics.uci.edu/static/public/296/"
            "diabetes+130ushospitals+for+years+19992008.zip"
        ),
        "filename": "diabetes_130ushospitals.zip",
        "license": (
            "UCI Machine Learning Repository 公开发布；许可证以数据集页面声明为准"
            "（本机未内嵌任何凭据，候选不可达时显式降级）"
        ),
        "integrity": {
            "min_bytes": 500_000,
            "magic": b"PK",
            "markers": [],
            "required_columns": ["encounter_id", "patient_id", "time_in_hospital", "diag_1"],
            "note": "zip 魔数 + 大小；解包后按必需字段列校验（记录条数口径）",
        },
    },
    {
        "id": "chip_evaluation_page",
        "title": "CHIP 中国健康信息处理大会公开评测集说明页",
        "purpose": "CHIP/CBlue 类公开评测集说明页（候选；本机实测不可达，按设计走降级）",
        "kind": "spec_html",
        "url": "http://www.chip-conf.org/",
        "filename": "chip_evaluation_page.html",
        "license": "评测集说明页版权归发布方；仅用于可达性与来源记录",
        "integrity": {
            "min_bytes": 1_000,
            "magic": None,
            "markers": [],
            "note": "说明页只做可达性记录；无结构校验口径",
        },
    },
]


class AcquisitionError(Exception):
    """数据获取的受控失败（带显式原因，不是裸异常）。"""


def assert_isolated_write(path: str) -> str:
    """产物隔离硬校验：只允许写 tests/datasets/ 之下，绝不沾 tests/gold/。"""
    real = os.path.realpath(path)
    if any(token in real.replace("\\", "/") for token in ("tests/gold", "tests\\gold")):
        raise AcquisitionError(f"拒绝写入金标准目录：{path}")
    if not any(real == root or real.startswith(root + os.sep) for root in ALLOWED_WRITE_ROOTS):
        raise AcquisitionError(f"拒绝写出 tests/datasets/ 之外：{path}")
    return real


def download_url(url: str, timeout: float = 30.0) -> bytes:
    """下载一个候选源；网络失败抛 httpx 异常（由调用方归类成显式降级）。"""
    response = httpx.get(
        url,
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": "settle-evidence-t56/1.0 (public dataset fetch)"},
    )
    response.raise_for_status()
    return response.content


def verify_integrity(source: dict[str, Any], payload: bytes) -> list[str]:
    """完整性校验：返回失败原因列表（空 = 通过）。"""
    failures: list[str] = []
    integrity = source.get("integrity") or {}
    min_bytes = int(integrity.get("min_bytes") or 0)
    if len(payload) < min_bytes:
        failures.append(f"文件过小：{len(payload)} < {min_bytes} 字节")
    magic = integrity.get("magic")
    if magic and not payload.startswith(magic):
        failures.append(f"魔数不符：期望 {magic!r} 开头")
    markers = integrity.get("markers") or []
    if markers:
        # 编码探测与 file_drop 读 CSV 同口径：UTF-8 → GB18030 → Big5，
        # 任一编码解出标记即算命中（2010 年的政府网站页面常见 GBK 系编码）。
        decoded_texts: list[str] = []
        for encoding in ("utf-8", "gb18030", "big5"):
            try:
                decoded_texts.append(payload.decode(encoding, errors="ignore"))
            except (UnicodeDecodeError, LookupError):
                continue
        for marker in markers:
            if not any(marker in text for text in decoded_texts):
                failures.append(f"缺必需标记：{marker!r}")
    required_columns = integrity.get("required_columns")
    if required_columns and source.get("kind") == "csv_dataset":
        # zip 内的 CSV 字段校验只在能解包时做；解不开不在此处报错（下载阶段已拦）。
        import io
        import zipfile

        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                csv_names = [name for name in archive.namelist() if name.endswith(".csv")]
                if not csv_names:
                    failures.append("zip 内无 CSV 文件")
                else:
                    head = archive.read(csv_names[0])[:8192].decode("utf-8", errors="ignore")
                    header_cells = [cell.strip() for cell in head.split("\n")[0].split(",")]
                    missing = [name for name in required_columns if name not in header_cells]
                    if missing:
                        failures.append(f"CSV 缺必需字段列：{'、'.join(missing)}")
        except zipfile.BadZipFile:
            failures.append("zip 解包失败（BadZipFile）")
    return failures


@dataclass
class SourceResult:
    """一个候选源的获取结果（显式状态，不静默）。"""

    id: str
    title: str
    status: str  # fetched / cached / skipped_existing / failed
    detail: str = ""
    path: str = ""
    bytes: int = 0
    sha256: str = ""
    integrity_failures: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
            "path": self.path,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "integrity_failures": self.integrity_failures,
        }


@dataclass
class AcquisitionReport:
    """一轮获取的总报告。"""

    generated_at: str
    results: list[SourceResult] = field(default_factory=list)

    @property
    def fresh_or_cached(self) -> list[SourceResult]:
        return [r for r in self.results if r.status in ("fetched", "cached", "skipped_existing")]

    @property
    def degraded(self) -> list[SourceResult]:
        """本次未获取新数据（走缓存）的候选。"""
        return [r for r in self.results if r.status == "cached"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "degraded_note": (
                "以下候选本次未获取新数据（使用本地缓存或获取失败）："
                + "、".join(r.id for r in self.degraded)
                if self.degraded
                else ""
            ),
            "results": [r.to_dict() for r in self.results],
        }


def _cache_file_for(source: dict[str, Any]) -> str:
    return os.path.join(CACHE_ROOT, source["id"], source["filename"])


def fetch_source(
    source: dict[str, Any],
    *,
    offline: bool = False,
    downloader: Callable[[str], bytes] = download_url,
) -> SourceResult:
    """获取一个候选源：幂等 → 下载 → 校验 → 降级缓存 → 显式失败。"""
    source_id = source["id"]
    target_dir = assert_isolated_write(os.path.join(PUBLIC_ROOT, source_id))
    target_path = os.path.join(target_dir, source["filename"])
    os.makedirs(target_dir, exist_ok=True)

    # 幂等：已存在且校验通过 → 跳过下载。
    if os.path.isfile(target_path):
        with open(target_path, "rb") as handle:
            existing = handle.read()
        failures = verify_integrity(source, existing)
        if not failures:
            return SourceResult(
                id=source_id,
                title=source["title"],
                status="skipped_existing",
                detail="已存在且完整性校验通过，跳过下载（幂等）",
                path=target_path,
                bytes=len(existing),
                sha256=hashlib.sha256(existing).hexdigest(),
            )
        # 已存在但校验不过 → 继续走重新下载（下方），失败原因先记着。
        stale_failures = failures
    else:
        stale_failures = []

    if offline:
        network_error = AcquisitionError("--offline 模式：跳过网络下载")
    else:
        try:
            payload = downloader(source["url"])
        except Exception as exc:  # noqa: BLE001 - 网络失败统一归类成显式降级
            payload = b""
            network_error = exc
        else:
            network_error = None

    if network_error is None:
        failures = verify_integrity(source, payload)
        if failures:
            # 校验不过：显式报错并记录；不留半成品冒充成功。
            os.makedirs(target_dir, exist_ok=True)
            with open(target_path + ".rejected", "wb") as handle:
                handle.write(payload)
            return SourceResult(
                id=source_id,
                title=source["title"],
                status="failed",
                detail=(
                    f"下载成功但完整性校验不过（{'；'.join(failures)}）；"
                    f"残件已落 {os.path.basename(target_path)}.rejected 供人工核对"
                ),
                path=target_path,
                bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
                integrity_failures=failures,
            )
        with open(target_path, "wb") as handle:
            handle.write(payload)
        return SourceResult(
            id=source_id,
            title=source["title"],
            status="fetched",
            detail="下载成功且完整性校验通过",
            path=target_path,
            bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
        )

    # 网络/下载失败 → 降级：有缓存快照用缓存，显式标注「本次未获取新数据」。
    cache_path = _cache_file_for(source)
    if os.path.isfile(cache_path):
        with open(cache_path, "rb") as handle:
            cached = handle.read()
        failures = verify_integrity(source, cached)
        if not failures:
            return SourceResult(
                id=source_id,
                title=source["title"],
                status="cached",
                detail=(
                    f"本次未获取新数据（下载失败：{type(network_error).__name__}: {network_error}）；"
                    "使用本地缓存快照继续"
                ),
                path=cache_path,
                bytes=len(cached),
                sha256=hashlib.sha256(cached).hexdigest(),
            )
        return SourceResult(
            id=source_id,
            title=source["title"],
            status="failed",
            detail=(
                f"下载失败且缓存校验不过（下载：{network_error}；缓存：{'；'.join(failures)}）"
            ),
            integrity_failures=failures,
        )

    detail_parts = [f"下载失败：{type(network_error).__name__}: {network_error}"]
    if stale_failures:
        detail_parts.append(f"旧件校验不过：{'；'.join(stale_failures)}")
    detail_parts.append("无本地缓存快照；本次未获取新数据")
    return SourceResult(
        id=source_id,
        title=source["title"],
        status="failed",
        detail="；".join(detail_parts),
    )


def run_acquisition(
    sources: list[dict[str, Any]] | None = None,
    *,
    offline: bool = False,
    downloader: Callable[[str], bytes] = download_url,
) -> AcquisitionReport:
    """跑一轮获取；每个候选的结果都显式记录，不抛裸异常。"""
    sources = sources if sources is not None else CANDIDATE_SOURCES
    results: list[SourceResult] = []
    for source in sources:
        started = time.monotonic()
        result = fetch_source(source, offline=offline, downloader=downloader)
        elapsed_ms = (time.monotonic() - started) * 1000
        print(
            f"[t56] {result.id}: {result.status}（{elapsed_ms:.0f} ms）{result.detail}",
            flush=True,
        )
        results.append(result)

    report = AcquisitionReport(
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        results=results,
    )
    os.makedirs(PUBLIC_ROOT, exist_ok=True)
    with open(MANIFEST_PATH, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(report.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(f"[t56] manifest 已落：{MANIFEST_PATH}")
    if report.degraded:
        print(f"[t56] 降级标注：本次未获取新数据的候选 {len(report.degraded)} 个")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公开数据集获取（T56，可重跑、断网降级）")
    parser.add_argument("--offline", action="store_true", help="跳过网络，强制走缓存/显式失败降级路径")
    args = parser.parse_args(argv)

    report = run_acquisition(offline=args.offline)
    if not report.fresh_or_cached:
        print(
            "[t56] 显式失败：全部候选源均未获取到（无网络且无缓存），本轮数据获取不空转、直接报错",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())