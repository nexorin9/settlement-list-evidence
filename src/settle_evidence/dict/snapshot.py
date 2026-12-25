"""字典版本模块 · 字典版本供给取证链（T55）。

DictStore 读取 dict_dir 下的物化文件，为 core.engine.evaluate_rule 的
dict_lookup 接口提供三态查询（True=在版本内 / False=不在该版本 /
None=字典不可用或版本未知）——**这就是该接口的生产实现**，签名兼容
``(code, domain) -> bool | None``，可直接 ``dict_lookup=store.lookup`` 接入。

record_case_snapshot / get_case_snapshot 让版本快照随病例落库：取证链落病例
时（主 Agent 的 T34 调用）把本例结论所用的字典版本与摘要哈希写进
``dict_dir/snapshots/<病例号>.json``，结论即可回指「本例当时用的是哪一版字典」。
快照只是引用记录，**不推进病例状态**、不写 state.db。

版本未知的物化文件（version=None）：lookup 一律给 None——结论的 dict_version
落款必须可回指，无版本的字典撑不起「字典版本 X 无此码」的判定；
has_domain / version / summary_hash 仍可如实反映「有文件、版本未知」。
"""

from __future__ import annotations

import json
import os
from typing import Any

from .refresh import (
    DictionaryRefreshError,
    _atomic_write_json,
    _is_reparse_point,
    _now_iso,
    _validate_dict_dir,
)
from .summary import normalize_code, summarize

# 病例版本快照的存放目录名（物化目录下）。
SNAPSHOTS_DIRNAME = "snapshots"


def _safe_snapshot_name(encounter_no: Any) -> str:
    """校验病例号能安全落成快照文件名：拒绝空值、路径分隔符与 .. 逃逸。"""
    text = str(encounter_no or "").strip()
    if not text:
        raise DictionaryRefreshError("PATH_INVALID", "病例号为空，拒绝写快照")
    if "/" in text or "\\" in text or ".." in text:
        raise DictionaryRefreshError(
            "PATH_OUT_OF_BOUNDS", f"病例号含非法字符或 .. 逃逸，拒绝写快照：{encounter_no!r}"
        )
    return text


class DictStore:
    """字典物化文件读取器（取证链的字典版本供给面）。

    只读：构造时校验物化目录路径合法性（与刷新同一套防护：拒绝 .. 逃逸、
    拒绝符号链接/重解析点目录），之后所有查询都按域加载并缓存物化 JSON。
    """

    def __init__(self, dict_dir: str | os.PathLike[str]) -> None:
        self.dict_dir = _validate_dict_dir(dict_dir)
        self._payloads: dict[str, dict[str, Any] | None] = {}
        self._code_sets: dict[str, frozenset[str]] = {}

    # ---------------------------------------------------------------- 读取

    def _load(self, domain: str) -> dict[str, Any] | None:
        """加载一个域的物化文件；不存在 / 损坏 / 链接目标 → None（不可用）。"""
        domain_text = str(domain or "").strip()
        if (
            not domain_text
            or "/" in domain_text
            or "\\" in domain_text
            or ".." in domain_text
        ):
            return None  # 非法域名按「字典不可用」处理，查询面不抛错
        if domain_text not in self._payloads:
            payload: dict[str, Any] | None = None
            target = os.path.join(self.dict_dir, f"{domain_text}.json")
            try:
                if (
                    os.path.isfile(target)
                    and not _is_reparse_point(target)
                ):
                    with open(target, encoding="utf-8") as handle:
                        loaded = json.load(handle)
                    if isinstance(loaded, dict) and isinstance(loaded.get("entries"), list):
                        payload = loaded
                        self._code_sets[domain_text] = frozenset(
                            normalize_code(entry.get("code"))
                            for entry in loaded["entries"]
                            if isinstance(entry, dict) and normalize_code(entry.get("code"))
                        )
            except (OSError, ValueError):
                payload = None  # 损坏文件按不可用处理，不静默当空字典
            self._payloads[domain_text] = payload
        return self._payloads[domain_text]

    def has_domain(self, domain: str) -> bool:
        """该域是否有可读的物化文件（tools.py 接线点据此决定真实查询还是未建立提示）。"""
        return self._load(domain) is not None

    def version(self, domain: str) -> str | None:
        """该域的字典版本号；无文件或版本未知 → None（不编造）。"""
        payload = self._load(domain)
        if payload is None:
            return None
        version = payload.get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
        return None

    def lookup(self, code: str, domain: str) -> bool | None:
        """(code, domain) -> True=在版本内 / False=不在该版本 / None=字典不可用或版本未知。

        签名与 core.engine.DictLookup 兼容，生产接线：
        ``evaluate_rule(case, rule_id, dict_lookup=store.lookup)``。
        编码按规范化口径查询（去空白、大写）；空编码给 None（无从判定）。
        """
        payload = self._load(domain)
        if payload is None:
            return None
        if self.version(domain) is None:
            return None  # 版本未知：会员结论落不了款，不给 True/False
        code_text = normalize_code(code)
        if not code_text:
            return None
        return code_text in self._code_sets.get(domain, frozenset())

    def summary_hash(self, domain: str) -> str | None:
        """该域条目的确定性摘要哈希（与刷新时同口径：由数据算出，无模型参与）。

        物化文件不存哈希，这里按 summarize 的内容口径现场复算——同版本同
        内容永远同哈希，病例快照回指时可直接比对。无文件 → None。
        """
        payload = self._load(domain)
        if payload is None:
            return None
        entries = [entry for entry in payload.get("entries", []) if isinstance(entry, dict)]
        return summarize(
            entries,
            domain=str(payload.get("domain") or domain),
            version=self.version(domain),
        )["summary_hash"]

    # ---------------------------------------------------------------- 病例快照

    def record_case_snapshot(
        self,
        encounter_no: str,
        version: str | None,
        summary_hash: str | None,
    ) -> dict[str, Any]:
        """版本快照随病例落库（原子写，路径防护与物化同一套）。

        由取证链在病例落库时调用（T34）：把本例结论所用的字典版本与摘要哈希
        写进 ``dict_dir/snapshots/<病例号>.json``。快照只是引用记录，不推进
        病例状态、不写 state.db。重复调用同病例号 = 覆盖更新（原子替换）。
        """
        safe = _safe_snapshot_name(encounter_no)
        snapshots_dir = os.path.join(self.dict_dir, SNAPSHOTS_DIRNAME)
        if _is_reparse_point(snapshots_dir):
            raise DictionaryRefreshError(
                "SYMLINK_REJECTED", f"快照目录是符号链接/重解析点，拒绝写入：{snapshots_dir}"
            )
        target = os.path.join(snapshots_dir, f"{safe}.json")
        try:
            if os.path.commonpath([os.path.abspath(self.dict_dir), os.path.abspath(target)]) != os.path.abspath(self.dict_dir):
                raise DictionaryRefreshError(
                    "PATH_OUT_OF_BOUNDS", f"快照目标越出物化目录：{target}"
                )
        except ValueError as exc:
            raise DictionaryRefreshError(
                "PATH_OUT_OF_BOUNDS", f"快照目标路径无法校验：{exc}"
            ) from exc
        payload = {
            "encounter_no": safe,
            "version": version if isinstance(version, str) and version.strip() else None,
            "summary_hash": summary_hash if isinstance(summary_hash, str) and summary_hash.strip() else None,
            "recorded_at": _now_iso(),
        }
        try:
            _atomic_write_json(target, payload)
        except DictionaryRefreshError:
            raise
        except OSError as exc:
            raise DictionaryRefreshError("WRITE_FAILED", f"病例快照写入失败：{exc}") from exc
        return payload

    def get_case_snapshot(self, encounter_no: str) -> dict[str, Any] | None:
        """回指某病例的版本快照；无快照 → None（显式，不抛裸异常）。

        快照文件是符号链接/重解析点时拒绝读取（与写入同一防护口径）。
        """
        safe = _safe_snapshot_name(encounter_no)
        target = os.path.join(self.dict_dir, SNAPSHOTS_DIRNAME, f"{safe}.json")
        if _is_reparse_point(target):
            raise DictionaryRefreshError(
                "SYMLINK_REJECTED", f"病例快照是符号链接/重解析点，拒绝读取：{target}"
            )
        try:
            with open(target, encoding="utf-8") as handle:
                loaded = json.load(handle)
            return loaded if isinstance(loaded, dict) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            return None


__all__ = ["SNAPSHOTS_DIRNAME", "DictStore"]