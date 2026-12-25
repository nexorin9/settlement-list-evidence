"""字典版本模块：注册表刷新 → 结构校验 → 合并本地增补 → 规范化 → 原子物化。

在此之上提供确定性摘要（summary.summarize）、版本差分与失效码预筛
（diff.diff_versions / invalid_codes / prefilter_invalid），以及供给取证链的
DictStore（snapshot.DictStore，engine.evaluate_rule 的 dict_lookup 生产实现）
与病例版本快照（record_case_snapshot / get_case_snapshot）。

公共 API（对外只认这些名字）：

- ``refresh_dictionary(config, fetcher, dict_dir) -> RefreshResult``：五段式刷新；
- ``load_local_supplements(dict_dir)``：医院自补码表读取；
- ``summarize(entries, domain, version, changed)``：确定性摘要；
- ``diff_versions(old_entries, new_entries)``：四类版本差分；
- ``invalid_codes(current_version_entries, retired_codes)``：失效码清单；
- ``prefilter_invalid(case_codes, dict_store)``：取证链失效码预筛；
- ``DictStore(dict_dir)``：物化字典三态查询 + 病例版本快照；
- ``DictionaryRefreshError``：刷新/快照路径上的显式错误（不静默兜底）。

纪律：摘要与差分全部由数据确定性生成，模型不描述数据；物化写入必须原子
（临时文件 + replace）且路径校验在写入之前；刷新不推进任何病例状态。
"""

from .diff import diff_versions, invalid_codes, prefilter_invalid
from .refresh import (
    SUPPLEMENTS_FILENAME,
    DictionaryRefreshError,
    DomainOutcome,
    RefreshResult,
    load_local_supplements,
    refresh_dictionary,
)
from .snapshot import SNAPSHOTS_DIRNAME, DictStore
from .summary import canonical_json, content_hash, normalize_code, summarize

__all__ = [
    "SNAPSHOTS_DIRNAME",
    "SUPPLEMENTS_FILENAME",
    "DictionaryRefreshError",
    "DictStore",
    "DomainOutcome",
    "RefreshResult",
    "canonical_json",
    "content_hash",
    "diff_versions",
    "invalid_codes",
    "load_local_supplements",
    "normalize_code",
    "prefilter_invalid",
    "refresh_dictionary",
    "summarize",
]