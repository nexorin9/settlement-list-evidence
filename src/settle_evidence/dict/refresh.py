"""字典版本模块 · 注册表刷新五段式（T52 / T54）。

照搬源产品注册表刷新主路径（spec.md §9，model_profiles/cli.py refresh()）：
httpx.get → raise_for_status → isinstance 校验 → 合并 TOML 增补 → 临时文件 +
replace 原子写、拒符号链接/越界。这里把注册表换成医保 ICD 字典，五段式原样
继承，每段一个函数、段段显式：

1. **拉取**——缺省走 adapters/code_registry.py 只读适配器
   （fetch_code_dictionary 分页拉取注册表条目 + 版本号）；``fetcher`` 可注入
   便于测试，协议为 ``fetcher(domain) -> RegistryFetchResult``；
2. **结构校验**——条目 code/name 字段齐全非空、version 与 version_known 一致、
   结果域名与请求一致；漂移显式抛 DictionaryRefreshError，不静默兜底；
3. **合并本地增补**——医院自补码表 ``local_supplements.json``（物化目录下），
   本地增补优先于注册表同名码，逐条目标注来源 origin=local/registry；
4. **规范化**——编码去空白、大写，按域（icd10/icd9cm3）分组，按 code 排序，
   同一份数据永远得到同一份文件内容；
5. **原子物化**——写入前校验路径合法性（拒绝符号链接/重解析点目标、拒绝
   ``..`` 越界逃逸），临时文件 + ``os.replace`` 原子写；同版本同内容（内容
   哈希一致）跳过写入（幂等），同版本内容变更升 revision 并产出差分摘要。

失败纪律（T54）：fetcher 不可达（success=False / keep_previous，或抛网络异常）
时**保留旧版本物化文件不动**，RefreshResult.message 显式
「本次未刷新（保留版本 X）」。界面横幅接线在主 Agent 的 T15，本模块只暴露
结果对象，不画界面、不弹窗。

**刷新不推进状态**：refresh_dictionary 只更新物化文件与差分结果，不推进任何
病例状态、不自动重跑取证链、不自动提交，也不读不写 state.db。

凭据只读环境变量（CODE_REGISTRY_BASE_URL / CODE_REGISTRY_TOKEN，经配置模块），
本模块不碰凭据；物化写入必须原子，路径校验在写入之前。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

import httpx

from ..adapters.code_registry import (
    KNOWN_DOMAINS,
    CodeRegistryError,
    RegistryFetchResult,
    fetch_code_dictionary,
)
from ..config import AppConfig, load_config
from .diff import diff_versions
from .summary import content_hash, normalize_code, summarize

# 本地增补码表文件名（物化目录下）。
SUPPLEMENTS_FILENAME = "local_supplements.json"

# 拉取失败但「保留旧版本」的显式错误码（与 code_registry 适配器的失败语义对齐：
# 凭据缺失 / 域名为空 / 不可达都按本次未刷新处理，不抛裸异常、不静默沿用）。
_KEEP_PREVIOUS_CODES = frozenset({"CREDENTIAL_MISSING", "MISSING_DOMAIN", "UNREACHABLE"})

# 物化文件内容契约的字段（generated_at / revision 之外的部分参与内容哈希）。
_CORE_FIELDS = ("domain", "version", "source", "entries")


class DictionaryRefreshError(Exception):
    """字典刷新显式错误：结构漂移 / 路径不合法 / 写入失败，绝不静默兜底。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass
class DomainOutcome:
    """一个域的刷新结果。"""

    domain: str
    ok: bool
    kept_previous: bool = False          # 本次未刷新、保留旧版本
    version: str | None = None           # 刷新后（或保留的）版本号；None=版本未知
    version_known: bool = False
    revision: int | None = None          # 内容修订号；本次未刷新时为旧值或 None
    summary_hash: str | None = None      # 该域条目摘要哈希（确定性，可由 DictStore 复算）
    added: int = 0                       # 相对旧版新增条数
    removed: int = 0                     # 相对旧版删除条数
    changed: int = 0                     # 相对旧版变更条数（名称变更 + 位结构迁移）
    written: bool = False                # 本次是否实际写了物化文件（False=幂等跳过/未刷新）
    message: str = ""
    diff: dict[str, Any] | None = None   # diff_versions 输出（内容有变化时）

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "ok": self.ok,
            "kept_previous": self.kept_previous,
            "version": self.version,
            "version_known": self.version_known,
            "revision": self.revision,
            "summary_hash": self.summary_hash,
            "added": self.added,
            "removed": self.removed,
            "changed": self.changed,
            "written": self.written,
            "message": self.message,
            "diff": self.diff,
        }


@dataclass
class RefreshResult:
    """一次 refresh_dictionary 调用的总结果（覆盖全部已知域）。

    顶层字段是聚合摘要，逐域权威数据在 ``domains``：

    - ``ok``：仅当所有已知域都刷新成功才为 True；任何域「本次未刷新」都为
      False（旧版本文件保留不动，message 逐域显式说明）；
    - ``version``：各刷新成功域版本一致时取该值，否则拼 ``域=版本`` 清单；
      版本未知为 None / 「未知」，不编造；
    - ``revision`` / ``summary_hash``：聚合口径同上（逐域见 domains）；
    - ``added`` / ``removed`` / ``changed``：各域相对旧版的条数合计；
    - ``diffs``：内容有变化的域的 diff_versions 输出（同版本内容变更时
      也在此产出差异摘要）。
    """

    ok: bool
    version: str | None = None
    revision: int | None = None
    summary_hash: str | None = None
    added: int = 0
    removed: int = 0
    changed: int = 0
    message: str = ""
    domains: dict[str, DomainOutcome] = field(default_factory=dict)
    diffs: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "version": self.version,
            "revision": self.revision,
            "summary_hash": self.summary_hash,
            "added": self.added,
            "removed": self.removed,
            "changed": self.changed,
            "message": self.message,
            "domains": {name: outcome.to_dict() for name, outcome in self.domains.items()},
            "diffs": self.diffs,
        }


# ---------------------------------------------------------------- 路径防护

def _is_reparse_point(path: str) -> bool:
    """路径是否为符号链接或重解析点（Windows junction 也含在内）。

    用 lstat 不跟随链接；路径不存在 → False（交由后续创建）。物化目录与
    目标文件都过这一关：字典物化必须是真实本地目录里的真实文件，写穿链接
    目标（例如预置 symlink 指向系统目录）一律拒绝。
    """
    if os.path.islink(path):
        return True
    try:
        stat_result = os.lstat(path)
    except OSError:
        return False
    file_attributes = getattr(stat_result, "st_file_attributes", 0) or 0
    reparse_tag = getattr(stat_result, "st_reparse_tag", 0) or 0
    return bool(file_attributes & 0x400) or bool(reparse_tag)


def _validate_dict_dir(dict_dir: Any) -> str:
    """校验物化目录路径合法性（必须在任何写入之前完成）。

    - 拒绝含 ``..`` 组件的相对逃逸（如 ``../../etc``）；
    - 拒绝符号链接 / 重解析点（含 junction）目录本身；
    - 返回绝对路径。只检查目录自身这一级：其祖先是否经重解析点到达属运行
      环境部署问题，不在本模块边界内。
    """
    text = str(dict_dir or "").strip()
    if not text:
        raise DictionaryRefreshError("PATH_INVALID", "物化目录为空，拒绝刷新")
    if ".." in re.split(r"[\\/]+", text):
        raise DictionaryRefreshError(
            "PATH_OUT_OF_BOUNDS", f"物化目录含 .. 相对逃逸，拒绝：{dict_dir!r}"
        )
    base = os.path.abspath(text)
    if _is_reparse_point(base):
        raise DictionaryRefreshError(
            "SYMLINK_REJECTED", f"物化目录是符号链接/重解析点，拒绝写入：{base}"
        )
    return base


def _validate_target_path(base_dir: str, domain: Any) -> str:
    """校验物化目标文件路径：必须在 base_dir 之内、无逃逸、无符号链接目标。"""
    domain_text = str(domain or "").strip()
    if not domain_text:
        raise DictionaryRefreshError("PATH_INVALID", "字典域名为空，拒绝物化")
    if re.search(r"[\\/]", domain_text) or ".." in re.split(r"[\\/]+", domain_text):
        raise DictionaryRefreshError(
            "PATH_OUT_OF_BOUNDS", f"域名含路径分隔符或 .. 逃逸，拒绝物化：{domain!r}"
        )
    target = os.path.join(base_dir, f"{domain_text}.json")
    if _is_reparse_point(target):
        raise DictionaryRefreshError(
            "SYMLINK_REJECTED", f"物化目标是符号链接/重解析点，拒绝写入：{target}"
        )
    try:
        if os.path.commonpath([os.path.abspath(base_dir), os.path.abspath(target)]) != os.path.abspath(base_dir):
            raise DictionaryRefreshError(
                "PATH_OUT_OF_BOUNDS", f"物化目标越出物化目录：{target}"
            )
    except ValueError as exc:  # 跨盘符等无法比较的情形：按越界拒绝，不放行
        raise DictionaryRefreshError(
            "PATH_OUT_OF_BOUNDS", f"物化目标路径无法校验在目录内：{exc}"
        ) from exc
    return target


def _atomic_write_json(target: str, payload: dict[str, Any]) -> None:
    """临时文件 + os.replace 原子写（调用前目标路径必须已通过校验）。

    临时文件建在目标同目录（同目录 rename 才具备原子性）；写失败清理临时
    文件并抛错——旧目标文件在 replace 发生前始终完好，不产生半写文件。
    """
    directory = os.path.dirname(target) or "."
    os.makedirs(directory, exist_ok=True)
    handle_fd, tmp_path = tempfile.mkstemp(
        dir=directory, prefix=os.path.basename(target) + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _now_iso() -> str:
    """物化文件生成时间（本地时区 ISO-8601，秒级）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_materialized(target: str) -> dict[str, Any] | None:
    """读取既有物化文件；不存在 / 损坏 / 是链接目标都返回 None（显式不兜底）。"""
    try:
        if not os.path.isfile(target) or _is_reparse_point(target):
            return None
        with open(target, encoding="utf-8") as handle:
            payload = json.load(handle)
        return payload if isinstance(payload, dict) else None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- 第 1、2 段：拉取与结构校验

def _default_fetcher(config: AppConfig | None) -> Callable[[str], RegistryFetchResult]:
    """缺省拉取器：走 code_registry 只读适配器（凭据从配置/环境变量读）。"""

    def fetch(domain: str) -> RegistryFetchResult:
        return fetch_code_dictionary(domain, config=config)

    return fetch


def _validate_fetch_result(domain: str, result: Any) -> None:
    """第 2 段·结构校验：isinstance + 字段齐全，漂移显式报错。"""
    if not isinstance(result, RegistryFetchResult):
        raise DictionaryRefreshError(
            "RESPONSE_DRIFT", f"域 {domain} 拉取结果不是 RegistryFetchResult：{type(result).__name__}"
        )
    if result.domain != domain:
        raise DictionaryRefreshError(
            "RESPONSE_DRIFT",
            f"域 {domain} 拉取结果域名不一致：收到 {result.domain!r}",
        )
    if not isinstance(result.items, list):
        raise DictionaryRefreshError(
            "RESPONSE_DRIFT", f"域 {domain} 拉取结果 items 不是列表：{result.items!r}"
        )
    for index, item in enumerate(result.items):
        if not isinstance(item, dict):
            raise DictionaryRefreshError(
                "RESPONSE_DRIFT", f"域 {domain} 第 {index} 条条目不是对象：{item!r}"
            )
        missing = [name for name in ("code", "name") if name not in item]
        if missing:
            raise DictionaryRefreshError(
                "RESPONSE_DRIFT", f"域 {domain} 第 {index} 条条目缺字段：{'、'.join(missing)}"
            )
        if not isinstance(item["code"], str) or not isinstance(item["name"], str):
            raise DictionaryRefreshError(
                "RESPONSE_DRIFT", f"域 {domain} 第 {index} 条条目 code/name 不是字符串"
            )
        if not normalize_code(item["code"]):
            raise DictionaryRefreshError(
                "RESPONSE_DRIFT", f"域 {domain} 第 {index} 条条目 code 为空"
            )
        if not str(item["name"]).strip():
            raise DictionaryRefreshError(
                "RESPONSE_DRIFT", f"域 {domain} 第 {index} 条条目 name 为空"
            )
    # 版本号与 version_known 必须一致：未知就是未知，不编造；谎报就是漂移。
    if result.version_known:
        if not isinstance(result.version, str) or not result.version.strip():
            raise DictionaryRefreshError(
                "RESPONSE_DRIFT", f"域 {domain} version_known=True 但版本号为空"
            )
    elif result.version not in (None, ""):
        raise DictionaryRefreshError(
            "RESPONSE_DRIFT",
            f"域 {domain} version_known=False 但带了版本号 {result.version!r}",
        )


# ---------------------------------------------------------------- 第 3 段：本地增补

def load_local_supplements(dict_dir: str) -> dict[str, list[dict[str, str]]]:
    """读取医院自补码表 ``local_supplements.json``；文件不存在返回 {}。

    支持两种形态（都逐条校验 code/name，漂移显式报错）：

    - ``{"icd10": [{"code": ..., "name": ...}, ...], "icd9cm3": [...]}``；
    - ``[{"domain": "icd10", "code": ..., "name": ...}, ...]``。

    编码在合并时统一走规范化口径（去空白、大写）。非已知域的增补原样返回，
    刷新时只合并已知域（注册表没有的域不参与物化）。
    """
    path = os.path.join(dict_dir, SUPPLEMENTS_FILENAME)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as exc:
        raise DictionaryRefreshError(
            "SUPPLEMENT_DRIFT", f"本地增补码表读取/解析失败：{exc}"
        ) from exc

    supplements: dict[str, list[dict[str, str]]] = {}

    def _append(domain: Any, item: Any, position: str) -> None:
        domain_text = str(domain or "").strip()
        if not domain_text:
            raise DictionaryRefreshError(
                "SUPPLEMENT_DRIFT", f"本地增补 {position} 缺 domain"
            )
        if not isinstance(item, dict):
            raise DictionaryRefreshError(
                "SUPPLEMENT_DRIFT", f"本地增补 {position} 不是对象"
            )
        missing = [name for name in ("code", "name") if name not in item]
        if missing:
            raise DictionaryRefreshError(
                "SUPPLEMENT_DRIFT", f"本地增补 {position} 缺字段：{'、'.join(missing)}"
            )
        if not isinstance(item["code"], str) or not isinstance(item["name"], str):
            raise DictionaryRefreshError(
                "SUPPLEMENT_DRIFT", f"本地增补 {position} code/name 不是字符串"
            )
        if not normalize_code(item["code"]) or not str(item["name"]).strip():
            raise DictionaryRefreshError(
                "SUPPLEMENT_DRIFT", f"本地增补 {position} code/name 为空"
            )
        supplements.setdefault(domain_text, []).append(
            {"code": item["code"], "name": str(item["name"]).strip()}
        )

    if isinstance(payload, dict):
        for domain, items in payload.items():
            if not isinstance(items, list):
                raise DictionaryRefreshError(
                    "SUPPLEMENT_DRIFT", f"域 {domain} 的本地增补不是列表"
                )
            for position, item in enumerate(items):
                _append(domain, item, f"第 {position} 条（域 {domain}）")
    elif isinstance(payload, list):
        for position, item in enumerate(payload):
            domain = item.get("domain") if isinstance(item, dict) else None
            _append(domain, item, f"第 {position} 条")
    else:
        raise DictionaryRefreshError(
            "SUPPLEMENT_DRIFT", f"本地增补码表顶层不是对象/列表：{type(payload).__name__}"
        )
    return supplements


def _merge_entries(
    fetched_items: list[dict[str, Any]],
    supplement_items: list[dict[str, str]],
) -> tuple[list[dict[str, str]], bool]:
    """合并注册表条目与本地增补（第 3 段），返回 (条目, 增补是否有贡献)。

    合并规则：注册表条目 origin=registry；本地增补**优先于注册表同名码**——
    同码时名称以本地为准且 origin=local；仅本地有的码 origin=local。同码重复
    按首次出现保留（注册表内重复保留第一条，增补内重复保留第一条），保证确定性。
    """
    merged: dict[str, dict[str, str]] = {}
    for item in fetched_items:
        code = normalize_code(item["code"])
        if code in merged:
            continue
        merged[code] = {"code": code, "name": str(item["name"]).strip(), "origin": "registry"}
    supplement_contributed = False
    for item in supplement_items:
        supplement_contributed = True
        code = normalize_code(item["code"])
        existing = merged.get(code)
        if existing is not None and existing["origin"] == "local":
            continue  # 本地增补内部同码：保留首条
        merged[code] = {"code": code, "name": str(item["name"]).strip(), "origin": "local"}
    entries = sorted(merged.values(), key=lambda entry: entry["code"])
    return entries, supplement_contributed


# ---------------------------------------------------------------- 第 5 段：物化

def _materialize_domain(
    base_dir: str,
    domain: str,
    entries: list[dict[str, str]],
    version: str | None,
    source: str,
) -> DomainOutcome:
    """物化一个域：幂等判断 → revision 决策 → 原子写 → 摘要与差分。"""
    target = _validate_target_path(base_dir, domain)
    core: dict[str, Any] = {
        "domain": domain,
        "version": version,
        "source": source,
        "entries": entries,
    }
    new_hash = content_hash(core)
    old_payload = _read_materialized(target)

    old_entries: list[dict[str, Any]] = []
    old_version: Any = None
    old_revision: Any = None
    if old_payload is not None:
        raw_entries = old_payload.get("entries")
        old_entries = [entry for entry in raw_entries if isinstance(entry, dict)] if isinstance(raw_entries, list) else []
        old_version = old_payload.get("version")
        old_revision = old_payload.get("revision")

    diff_result: dict[str, Any] | None = None
    if old_payload is not None and _core_matches(old_payload, core):
        # 同版本同内容（内容哈希一致）：跳过写入——不产生第二份文件、
        # revision 与摘要哈希都不变（幂等）。
        revision = old_revision if isinstance(old_revision, int) and not isinstance(old_revision, bool) else 1
        written = False
        message = f"域 {domain} 幂等跳过：版本 {version or '未知'} 内容未变（revision {revision}）"
    else:
        if old_payload is not None and old_version == version:
            # 同版本号内容变更：revision +1，并产出差异摘要（diff_versions）。
            base_revision = old_revision if isinstance(old_revision, int) and not isinstance(old_revision, bool) else 0
            revision = base_revision + 1
            diff_result = diff_versions(old_entries, entries)
        else:
            # 首次物化 / 新版本号：revision 从 1 起。
            revision = 1
            if old_payload is not None:
                diff_result = diff_versions(old_entries, entries)
        payload = dict(core)
        payload["revision"] = revision
        payload["generated_at"] = _now_iso()
        try:
            _atomic_write_json(target, payload)
        except DictionaryRefreshError:
            raise
        except OSError as exc:
            raise DictionaryRefreshError("WRITE_FAILED", f"域 {domain} 物化写入失败：{exc}") from exc
        written = True
        if version:
            message = f"域 {domain} 已刷新：版本 {version}，revision {revision}，条目 {len(entries)} 条"
        else:
            message = (
                f"域 {domain} 已刷新：字典版本未知（响应未给版本号，不编造），"
                f"revision {revision}，条目 {len(entries)} 条"
            )

    added = len(diff_result["added"]) if diff_result else (len(entries) if old_payload is None else 0)
    removed = len(diff_result["removed"]) if diff_result else 0
    changed = (
        len(diff_result["renamed"]) + len(diff_result["structure"]) if diff_result else 0
    )
    summary = summarize(entries, domain=domain, version=version, changed=changed)
    if diff_result and written:
        message += (
            f"；内容变化：新增 {added}、删除 {removed}、"
            f"变更 {changed}（名称 {len(diff_result['renamed'])} + 位结构 {len(diff_result['structure'])}）"
        )
    return DomainOutcome(
        domain=domain,
        ok=True,
        version=version,
        version_known=version is not None,
        revision=revision,
        summary_hash=summary["summary_hash"],
        added=added,
        removed=removed,
        changed=changed,
        written=written,
        message=message,
        diff=diff_result,
    )


def _core_matches(old_payload: dict[str, Any], core: dict[str, Any]) -> bool:
    """旧文件的核心内容（domain/version/source/entries）是否与本次一致。"""
    old_core = {key: old_payload.get(key) for key in _CORE_FIELDS}
    try:
        return content_hash(old_core) == content_hash(core)
    except TypeError:
        return False


def _not_refreshed_outcome(base_dir: str, domain: str, detail: str) -> DomainOutcome:
    """本次未刷新：保留旧版本物化文件不动，message 显式「本次未刷新（保留版本 X）」。"""
    target = os.path.join(base_dir, f"{domain}.json")
    old_payload = _read_materialized(target)
    old_version = (old_payload or {}).get("version")
    old_version_text = str(old_version).strip() if isinstance(old_version, str) and old_version.strip() else (
        "无既往版本" if old_payload is None else "版本未知"
    )
    old_revision = (old_payload or {}).get("revision")
    summary_hash = None
    if old_payload is not None:
        raw_entries = old_payload.get("entries")
        if isinstance(raw_entries, list):
            summary_hash = summarize(
                [entry for entry in raw_entries if isinstance(entry, dict)],
                domain=domain,
                version=old_version if isinstance(old_version, str) else None,
            )["summary_hash"]
    return DomainOutcome(
        domain=domain,
        ok=False,
        kept_previous=True,
        version=old_version if isinstance(old_version, str) and old_version.strip() else None,
        version_known=bool(isinstance(old_version, str) and old_version.strip()),
        revision=old_revision if isinstance(old_revision, int) and not isinstance(old_revision, bool) else None,
        summary_hash=summary_hash,
        written=False,
        message=f"域 {domain} 本次未刷新（保留版本 {old_version_text}）：{detail}",
    )


def _aggregate(outcomes: dict[str, DomainOutcome]) -> RefreshResult:
    """把逐域结果聚合为 RefreshResult（口径见 RefreshResult docstring）。"""
    ordered = [outcomes[domain] for domain in KNOWN_DOMAINS if domain in outcomes]
    ok_domains = [outcome for outcome in ordered if outcome.ok]
    ok = len(ok_domains) == len(ordered) and bool(ordered)

    versions = {outcome.version for outcome in ok_domains}
    if not ok_domains:
        version: str | None = None
    elif len(versions) == 1:
        version = next(iter(versions))
    else:
        version = "; ".join(
            f"{outcome.domain}={outcome.version or '未知'}" for outcome in ok_domains
        )

    revisions = [
        outcome.revision
        for outcome in ok_domains
        if isinstance(outcome.revision, int)
    ]
    revision = max(revisions) if revisions else None

    hashes = [outcome.summary_hash for outcome in ok_domains if outcome.summary_hash]
    if not ok_domains:
        summary_hash: str | None = None
    elif len(hashes) == 1 and len(ok_domains) == 1:
        summary_hash = hashes[0]
    else:
        summary_hash = "; ".join(
            f"{outcome.domain}={outcome.summary_hash or '无'}" for outcome in ok_domains
        )

    message = "；".join(outcome.message for outcome in ordered)
    diffs = {
        outcome.domain: outcome.diff
        for outcome in ordered
        if outcome.diff is not None
    }
    return RefreshResult(
        ok=ok,
        version=version,
        revision=revision,
        summary_hash=summary_hash,
        added=sum(outcome.added for outcome in ordered),
        removed=sum(outcome.removed for outcome in ordered),
        changed=sum(outcome.changed for outcome in ordered),
        message=message,
        domains=outcomes,
        diffs=diffs,
    )


# ---------------------------------------------------------------- 主入口


def refresh_dictionary(
    config: AppConfig | None = None,
    fetcher: Callable[[str], RegistryFetchResult] | None = None,
    dict_dir: str | os.PathLike[str] | None = None,
) -> RefreshResult:
    """刷新医保编码字典并原子物化到 dict_dir（五段式，见模块 docstring）。

    参数：
        config:   配置快照；缺省从环境变量装配（凭据只读 CODE_REGISTRY_*）。
        fetcher:  拉取器注入点，协议 ``fetcher(domain) -> RegistryFetchResult``；
                  缺省走 code_registry 适配器。
        dict_dir: 物化目录；缺省取 ``config.dict_dir``（默认 data/dict）并落到
                  项目根下。测试一律注入 tmp_path。

    失败语义：
        - 结构漂移 / 路径不合法 → 抛 DictionaryRefreshError（写入前拦截，
          磁盘上的旧文件不受影响）；
        - 某域不可达（success=False / keep_previous / 网络异常）→ 不抛裸异常，
          该域保留旧版本，结果 ok=False，message 显式「本次未刷新（保留版本 X）」；
        - 版本号缺失 → version=None，显式「字典版本未知」，不编造。

    **刷新不推进状态**：本函数只更新物化文件，不推进任何病例状态、不自动
    重跑取证链、不自动提交，也不读不写 state.db。
    """
    cfg: AppConfig | None = None
    if fetcher is None or dict_dir is None:
        cfg = config if config is not None else load_config()
    if dict_dir is not None:
        base = _validate_dict_dir(dict_dir)
    else:
        # dict_dir 缺省必伴随 cfg 装配（上面已保证），落到 config.dict_dir（默认 data/dict）。
        base = _validate_dict_dir(cfg.resolve(cfg.dict_dir))  # type: ignore[union-attr]
    do_fetch = fetcher if fetcher is not None else _default_fetcher(cfg)

    # 第 3 段的本地增补先读：本地码表坏了要在碰网络之前就显式报错。
    supplements = load_local_supplements(base)

    outcomes: dict[str, DomainOutcome] = {}
    prepared: list[tuple[str, list[dict[str, str]], str | None, str]] = []
    for domain in KNOWN_DOMAINS:
        try:
            result = do_fetch(domain)
        except CodeRegistryError as exc:
            if exc.code in _KEEP_PREVIOUS_CODES:
                outcomes[domain] = _not_refreshed_outcome(base, domain, f"{exc.code}：{exc.message}")
                continue
            # 漂移 / 分页中断：显式报错，不静默兜底（此时尚未写任何文件）。
            raise DictionaryRefreshError(exc.code, f"域 {domain} 拉取失败：{exc}") from exc
        except (httpx.HTTPError, ConnectionError, TimeoutError, OSError) as exc:
            outcomes[domain] = _not_refreshed_outcome(base, domain, f"网络异常：{exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - 拉取器抛出的其他异常按不可达处理
            outcomes[domain] = _not_refreshed_outcome(base, domain, f"拉取异常：{exc}")
            continue

        _validate_fetch_result(domain, result)  # 第 2 段：漂移在此显式抛出
        if not result.success or result.keep_previous:
            outcomes[domain] = _not_refreshed_outcome(
                base, domain, result.message or "拉取结果标记保留旧版本"
            )
            continue

        version = result.version.strip() if result.version_known and result.version else None
        domain_supplements = supplements.get(domain, [])
        entries, supplement_contributed = _merge_entries(result.items, domain_supplements)
        if supplement_contributed and entries:
            has_registry = any(entry["origin"] == "registry" for entry in entries)
            source = "code_registry+local_supplements" if has_registry else "local_supplements"
        else:
            source = "code_registry"
        prepared.append((domain, entries, version, source))

    # 第 5 段：全部域的结构校验都过了才动磁盘（逐域原子写）。
    for domain, entries, version, source in prepared:
        outcomes[domain] = _materialize_domain(base, domain, entries, version, source)

    return _aggregate(outcomes)


__all__ = [
    "SUPPLEMENTS_FILENAME",
    "DictionaryRefreshError",
    "DomainOutcome",
    "RefreshResult",
    "load_local_supplements",
    "refresh_dictionary",
]