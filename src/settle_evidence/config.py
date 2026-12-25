"""配置与凭据位：一律从环境变量读取，不入库、不硬编码。

13 个凭据位与 .env.example 一一对应（EMR / HIS 只读库 / 字典注册表 /
病案修正写入 / 模型网关）。本地路径类配置（台账库、inbox、字典物化目录）
有默认值，凭据类没有默认值——缺就显式报缺哪一项，不静默兜底。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Mapping

# 环境变量名 → 配置字段名。凭据位与 .env.example 保持一致。
_ENV_KEYS: dict[str, str] = {
    "EMR_BASE_URL": "emr_base_url",
    "EMR_API_TOKEN": "emr_api_token",
    "HIS_DB_DSN": "his_db_dsn",
    "HIS_DB_USER": "his_db_user",
    "HIS_DB_PASSWORD": "his_db_password",
    "CODE_REGISTRY_BASE_URL": "code_registry_base_url",
    "CODE_REGISTRY_TOKEN": "code_registry_token",
    "CODING_BASE_URL": "coding_base_url",
    "CODING_API_TOKEN": "coding_api_token",
    "LLM_BASE_URL": "llm_base_url",
    "LLM_API_KEY": "llm_api_key",
    "LLM_MODEL": "llm_model",
    "LLM_TIMEOUT": "llm_timeout",
}

# 三组 HTTP 端点各自的凭据位，doctor 自检按组报缺。
CREDENTIAL_GROUPS: dict[str, tuple[str, ...]] = {
    "EMR 文书分段只读接口": ("EMR_BASE_URL", "EMR_API_TOKEN"),
    "HIS 只读 SQL 视图": ("HIS_DB_DSN", "HIS_DB_USER", "HIS_DB_PASSWORD"),
    "字典注册表只读接口": ("CODE_REGISTRY_BASE_URL", "CODE_REGISTRY_TOKEN"),
    "病案修正申请写入接口": ("CODING_BASE_URL", "CODING_API_TOKEN"),
    "模型网关（OpenAI-compatible）": ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"),
}


@dataclass(frozen=True)
class AppConfig:
    """一份配置快照。凭据字段为 None 表示环境里没配。"""

    emr_base_url: str | None = None
    emr_api_token: str | None = None
    his_db_dsn: str | None = None
    his_db_user: str | None = None
    his_db_password: str | None = None
    code_registry_base_url: str | None = None
    code_registry_token: str | None = None
    coding_base_url: str | None = None
    coding_api_token: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout: float = 30.0
    # 取证链步数上限（默认 32：12 条规则校验 + 每条差异规则至多一次检索 + 余量）。
    max_evidence_steps: int = 32
    # 本地路径类（有默认值，不算凭据）
    state_db_path: str = os.path.join("data", "state.db")
    inbox_dir: str = "inbox"
    dict_dir: str = os.path.join("data", "dict")
    project_root: str = field(default=os.getcwd())

    def resolve(self, relative: str) -> str:
        """把相对路径落到项目根下。"""
        if os.path.isabs(relative):
            return relative
        return os.path.join(self.project_root, relative)

    def missing_credentials(self) -> dict[str, list[str]]:
        """按组列出缺失的凭据位；全配齐的组不出现在结果里。"""
        missing: dict[str, list[str]] = {}
        for group, keys in CREDENTIAL_GROUPS.items():
            absent = [
                key
                for key in keys
                if not str(getattr(self, _ENV_KEYS[key], "") or "").strip()
            ]
            if absent:
                missing[group] = absent
        return missing


def load_dotenv(path: str | None = None) -> dict[str, str]:
    """读 .env（存在才读）：KEY=VALUE 行，不覆盖已有环境变量。

    只支持最常见的 KEY=VALUE 与 # 注释；.env 是凭据位模板的本地实例，
    不进版本库（.gitignore 已排除）。
    """
    target = path or os.path.join(os.getcwd(), ".env")
    loaded: dict[str, str] = {}
    if not os.path.isfile(target):
        return loaded
    with open(target, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
                loaded[key] = value
    return loaded


def load_config(env: Mapping[str, Any] | None = None, dotenv: bool = True) -> AppConfig:
    """从环境变量装配配置；env 可注入（测试用），缺省读 os.environ。"""
    if dotenv:
        load_dotenv()
    source: Mapping[str, Any] = env if env is not None else os.environ

    def pick(name: str) -> str | None:
        value = source.get(name)
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    timeout_raw = pick("LLM_TIMEOUT")
    timeout = 30.0
    if timeout_raw is not None:
        try:
            timeout = float(timeout_raw)
        except ValueError:
            timeout = 30.0
    steps_raw = pick("EVIDENCE_MAX_STEPS")
    max_steps = 32
    if steps_raw is not None:
        try:
            parsed_steps = int(steps_raw)
            if parsed_steps > 0:
                max_steps = parsed_steps
        except ValueError:
            max_steps = 32
    return AppConfig(
        emr_base_url=pick("EMR_BASE_URL"),
        emr_api_token=pick("EMR_API_TOKEN"),
        his_db_dsn=pick("HIS_DB_DSN"),
        his_db_user=pick("HIS_DB_USER"),
        his_db_password=pick("HIS_DB_PASSWORD"),
        code_registry_base_url=pick("CODE_REGISTRY_BASE_URL"),
        code_registry_token=pick("CODE_REGISTRY_TOKEN"),
        coding_base_url=pick("CODING_BASE_URL"),
        coding_api_token=pick("CODING_API_TOKEN"),
        llm_base_url=pick("LLM_BASE_URL"),
        llm_api_key=pick("LLM_API_KEY"),
        llm_model=pick("LLM_MODEL"),
        llm_timeout=timeout,
        max_evidence_steps=max_steps,
    )


__all__ = [
    "AppConfig",
    "CREDENTIAL_GROUPS",
    "load_config",
    "load_dotenv",
]
