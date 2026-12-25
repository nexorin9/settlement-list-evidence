"""取数适配层 · 形态三：HIS 只读 SQL 视图。

用只读账号（$HIS_DB_DSN / $HIS_DB_USER / $HIS_DB_PASSWORD）连 HIS 视图，
**只发 SELECT**，把各院不同的视图名与列名归一成与目录投递（file_drop）
同一结构的 CaseBundle homepage / settlement / charges 字段集。

只读保证（三层，缺一不可）：

1. 语句校验 `validate_readonly_sql`：必须以 SELECT 开头、禁分号多语句、
   禁 DDL/DML 关键字；本模块自建的每一条 SQL 与外部传入的 SQL 都要过这一关。
2. 连接工厂可注入：`connect(factory=None)`，缺省工厂 `import oracledb`；
   驱动缺失显式报 DRIVER_MISSING，不静默降级成别的库。
3. 参数化查询：病例号一律走绑定参数，绝不拼进 SQL 文本。

视图名与字段映射可配置：`load_mapping(path)` 读 YAML 映射表；不传路径用
内置默认映射（与随包的 sql_view_mapping.example.yaml 一致）。各院视图名
不同（如 v_ma_settlement / 视图改名 / 列改名）都能落到同一内部结构。

失败路径显式错误码（SqlViewError，与 CaseBundleError 同风格：code + message）：

- DRIVER_MISSING            缺省工厂 import oracledb 失败（驱动未安装）
- CREDENTIAL_MISSING        环境里没配 HIS_DB_DSN / HIS_DB_USER / HIS_DB_PASSWORD
- CONNECTION_FAILED         连接不可达（工厂调用或 oracledb.connect 抛错）
- VIEW_PERMISSION_DENIED    只读账号无该视图权限或视图不存在
                            （ORA-00942 / ORA-01031 类；按异常消息文本归类，
                            sqlite 替身的 "no such table" 同归此类）
- FIELD_RENAMED             字段被改名（ORA-00904 类；"no such column" 同归此类）
- ENCODING_NOT_UTF8         取回的文本不是 UTF-8（对字节值做解码校验）
- STATEMENT_NOT_READONLY    语句未通过只读校验
- VIEW_ROW_MISSING          视图里查无该病例数据
- VIEW_ROW_AMBIGUOUS        标量视图返回多行，口径不明，拒收
- SQL_QUERY_FAILED          其余数据库错误（消息原文带上，不猜）
- MAPPING_INVALID           映射表结构不合法

内部结构（与 file_drop 对齐）：

- homepage：{"主诊断": {"名称","代码"}, "性别", "年龄"}
- settlement：病例号 / 住院流水号 / 医保结算等级 / 入院日期 / 出院日期 /
  金额合计 / 医保统筹基金支付 / 离院方式 / 拟接收机构名称 /
  出院诊断条目 / 主诊断条目 / 手术操作条目
- charges：[{"项目码","名称","金额","发生日期","费用类别"}, ...]
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable

import yaml

from ..config import AppConfig, load_config
from ..core.models import CaseBundle
from .contract import (
    build_encounter_no,
    normalize_amount,
    normalize_date,
    normalize_int,
    normalize_sex,
    require_authoritative_key,
)

# 内置默认映射：与 sql_view_mapping.example.yaml 同构，随包参照。
DEFAULT_MAPPING: dict[str, Any] = {
    "homepage": {
        "view": "v_ma_homepage",
        "key_column": "case_no",
        "fields": {
            "主诊断名称": "main_diag_name",
            "主诊断代码": "main_diag_code",
            "性别": "sex",
            "年龄": "age",
        },
    },
    "settlement": {
        "view": "v_ma_settlement",
        "key_column": "case_no",
        "fields": {
            "病例号": "case_no",
            "住院流水号": "seq_no",
            "医保结算等级": "settle_level",
            "入院日期": "admit_date",
            "出院日期": "discharge_date",
            "金额合计": "total_amount",
            "医保统筹基金支付": "fund_pay",
            "离院方式": "discharge_mode",
            "拟接收机构名称": "target_org",
        },
        "entries": {
            "出院诊断条目": {
                "view": "v_ma_diagnosis",
                "key_column": "case_no",
                "fields": {
                    "诊断类别": "diag_category",
                    "名称": "diag_name",
                    "代码": "diag_code",
                    "是否主诊断": "is_main_diag",
                    "手术名称": "opera_name",
                    "手术代码": "opera_code",
                    "是否主手术操作": "is_main_opera",
                },
            }
        },
    },
    "charges": {
        "view": "v_ma_charges",
        "key_column": "case_no",
        "fields": {
            "项目码": "item_code",
            "名称": "item_name",
            "金额": "amount",
            "发生日期": "charge_date",
            "费用类别": "charge_category",
        },
    },
}

_REQUIRED_SECTIONS = ("homepage", "settlement", "charges")

# 视图名 / 键列 / 列名必须是常规标识符：既防映射表内容注入 SQL，
# 也保证 Oracle（缺列报 ORA-00904）与本地替身（缺列报 no such column）
# 都能显式暴露「字段被改名」——不用引号包裹，避免 SQLite 把未知
# 双引号列名回退成字符串字面量而静默吞掉缺列错误。
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# DDL / DML / 事务与执行类关键字：只读通道一个都不许出现。
_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|TRUNCATE|GRANT|REVOKE|MERGE|"
    r"EXEC|EXECUTE|CALL|REPLACE|SAVEPOINT|SET|COMMIT|ROLLBACK|ATTACH|DETACH|"
    r"PRAGMA|ANALYZE|VACUUM)\b",
    re.IGNORECASE,
)


class SqlViewError(Exception):
    """HIS 只读视图取数失败（显式错误码，不静默兜底）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


def validate_readonly_sql(sql: str) -> str:
    """只读语句校验：SELECT 开头、无分号多语句、无 DDL/DML 关键字。

    通过返回去首尾空白后的原句；不通过抛 SqlViewError("STATEMENT_NOT_READONLY")。
    """
    text = str(sql or "").strip()
    if not text:
        raise SqlViewError("STATEMENT_NOT_READONLY", "空语句，拒绝执行")
    if not text.upper().startswith("SELECT"):
        raise SqlViewError("STATEMENT_NOT_READONLY", f"只允许 SELECT 语句：{text[:80]!r}")
    if ";" in text:
        raise SqlViewError("STATEMENT_NOT_READONLY", "禁止分号拼接多语句")
    match = _FORBIDDEN_KEYWORDS.search(text)
    if match:
        raise SqlViewError(
            "STATEMENT_NOT_READONLY", f"语句含禁止关键字 {match.group(0)!r}"
        )
    return text


def _validate_view_spec(spec: Any, section: str) -> dict[str, Any]:
    """校验映射表里一个视图段的形状。"""
    if not isinstance(spec, dict):
        raise SqlViewError("MAPPING_INVALID", f"映射段 {section} 不是对象")
    for key in ("view", "key_column"):
        if not str(spec.get(key) or "").strip():
            raise SqlViewError("MAPPING_INVALID", f"映射段 {section} 缺 {key}")
    if not isinstance(spec.get("fields"), dict):
        raise SqlViewError("MAPPING_INVALID", f"映射段 {section} 缺 fields")
    if not spec["fields"]:
        raise SqlViewError("MAPPING_INVALID", f"映射段 {section} 的 fields 为空")
    return spec


def load_mapping(path: str | None = None) -> dict[str, Any]:
    """读 YAML 视图映射表；path 缺省用内置默认映射。

    映射表描述「内部字段名 → 视图列名」与各段视图名、键列；各院视图名
    不同也能落到同一内部结构。结构不合法显式报 MAPPING_INVALID。
    """
    if path is None:
        # 深拷贝一份，防止调用方改坏模块级默认映射。
        import copy

        return copy.deepcopy(DEFAULT_MAPPING)
    if not os.path.isfile(path):
        raise SqlViewError("MAPPING_INVALID", f"映射文件不存在：{path}")
    try:
        with open(path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise SqlViewError("MAPPING_INVALID", f"读不了映射文件 {path}：{exc}") from exc
    if not isinstance(raw, dict):
        raise SqlViewError("MAPPING_INVALID", f"映射文件顶层不是对象：{path}")
    missing = [name for name in _REQUIRED_SECTIONS if name not in raw]
    if missing:
        raise SqlViewError(
            "MAPPING_INVALID", f"映射文件缺段：{'、'.join(missing)}"
        )
    for section in _REQUIRED_SECTIONS:
        _validate_view_spec(raw[section], section)
    entries = (raw["settlement"] or {}).get("entries")
    if entries is not None:
        if not isinstance(entries, dict):
            raise SqlViewError("MAPPING_INVALID", "settlement.entries 不是对象")
        for name, spec in entries.items():
            _validate_view_spec(spec, f"settlement.entries.{name}")
    return raw


def _check_identifier(name: Any, what: str) -> str:
    text = str(name or "").strip()
    if not _IDENTIFIER.match(text):
        raise SqlViewError(
            "MAPPING_INVALID", f"映射表 {what} 不是常规标识符：{name!r}"
        )
    return text


def build_select_sql(spec: dict[str, Any]) -> str:
    """按映射段生成参数化 SELECT（值一律绑定参数，不拼 SQL 文本）。

    列按映射 fields 的书写顺序选取，取回后按位置对回内部字段名——
    不依赖别名，Oracle 与本地替身行为一致。
    """
    view = _check_identifier(spec["view"], "视图名")
    key_column = _check_identifier(spec["key_column"], "键列")
    columns = ", ".join(
        _check_identifier(column, f"视图列 {column!r}")
        for column in spec["fields"].values()
    )
    sql = f"SELECT {columns} FROM {view} WHERE {key_column} = ?"
    return validate_readonly_sql(sql)


def _classify_db_error(exc: Exception, view: str) -> SqlViewError:
    """按异常消息文本把数据库错误归类成显式错误码。"""
    message = str(exc)
    if any(token in message for token in ("ORA-00942", "ORA-01031", "no such table")):
        return SqlViewError(
            "VIEW_PERMISSION_DENIED",
            f"只读账号无视图 {view} 权限或视图不存在：{message}",
        )
    if any(token in message for token in ("ORA-00904", "no such column")):
        return SqlViewError(
            "FIELD_RENAMED", f"视图 {view} 字段被改名或缺失：{message}"
        )
    return SqlViewError("SQL_QUERY_FAILED", f"查询 {view} 失败：{message}")


def _ensure_utf8(value: Any, field_name: str, view: str) -> Any:
    """对取回的值做 UTF-8 解码校验；字节值解不开即显式报错。"""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SqlViewError(
                "ENCODING_NOT_UTF8",
                f"视图 {view} 字段 {field_name} 返回的文本不是 UTF-8 编码",
            ) from exc
    return value


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    return value


def _fetch_rows(
    connection: Any, spec: dict[str, Any], case_no: str
) -> list[dict[str, Any]]:
    """执行一个视图段的查询，返回「内部字段名 → 值」的行列表。"""
    view = str(spec["view"]).strip()
    sql = build_select_sql(spec)
    cursor = connection.cursor()
    try:
        cursor.execute(sql, (case_no,))
        rows = cursor.fetchall()
    except SqlViewError:
        raise
    except Exception as exc:  # noqa: BLE001 - 数据库错误按消息文本归类
        raise _classify_db_error(exc, view) from exc
    finally:
        cursor.close()

    internal_names = list(spec["fields"].keys())
    result: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for name, value in zip(internal_names, row):
            item[name] = _clean(_ensure_utf8(value, name, view))
        result.append(item)
    return result


def _fetch_scalar(
    connection: Any, spec: dict[str, Any], case_no: str
) -> dict[str, Any]:
    """标量视图段：应当恰好一行；多行或零行都拒收，不猜。"""
    rows = _fetch_rows(connection, spec, case_no)
    view = str(spec["view"]).strip()
    if not rows:
        raise SqlViewError("VIEW_ROW_MISSING", f"视图 {view} 查无病例 {case_no} 的数据")
    if len(rows) > 1:
        raise SqlViewError(
            "VIEW_ROW_AMBIGUOUS", f"视图 {view} 对病例 {case_no} 返回 {len(rows)} 行，口径不明"
        )
    return rows[0]


def connect(
    factory: Callable[[str, str, str], Any] | None = None,
    config: AppConfig | None = None,
) -> Any:
    """建立 HIS 只读连接。

    - `factory` 可注入：签名 (dsn, user, password) → 连接。测试注入 sqlite3
      工厂做本地替身；产品缺省走 oracledb。
    - 缺省工厂 import oracledb 失败时显式报 DRIVER_MISSING，不静默。
    - 连接阶段任何异常归 CONNECTION_FAILED。
    """
    cfg = config if config is not None else load_config()
    dsn = str(cfg.his_db_dsn or "").strip()
    user = str(cfg.his_db_user or "").strip()
    password = str(cfg.his_db_password or "").strip()
    if not dsn or not user or not password:
        raise SqlViewError(
            "CREDENTIAL_MISSING",
            "HIS 只读库未配置：请设置环境变量 HIS_DB_DSN / HIS_DB_USER / HIS_DB_PASSWORD",
        )

    if factory is not None:
        try:
            return factory(dsn, user, password)
        except SqlViewError:
            raise
        except Exception as exc:  # noqa: BLE001 - 连不上就显式报
            raise SqlViewError("CONNECTION_FAILED", f"HIS 只读库连接不可达：{exc}") from exc

    try:
        import oracledb  # noqa: PLC0415 - 缺驱动要在此显式报错
    except ImportError as exc:
        raise SqlViewError(
            "DRIVER_MISSING",
            "未安装 oracledb 驱动，无法连接 HIS 只读库（pip install oracledb）",
        ) from exc
    try:
        return oracledb.connect(user=user, password=password, dsn=dsn)
    except Exception as exc:  # noqa: BLE001
        raise SqlViewError("CONNECTION_FAILED", f"HIS 只读库连接不可达：{exc}") from exc


def load_view_bundle(
    case_no: str,
    *,
    config: AppConfig | None = None,
    factory: Callable[[str, str, str], Any] | None = None,
    mapping_path: str | None = None,
) -> CaseBundle:
    """按只读视图取一例数据，归一成 CaseBundle（homepage/settlement/charges）。

    - `case_no` 是视图键列的绑定参数值；权威键 = 病例号 + 住院流水号，
      流水号从 settlement 视图取回后用 contract.build_encounter_no 拼装。
    - `mapping_path` 缺省用内置默认映射；各院可传自己的 YAML 覆盖视图名与列名。
    - 出院诊断条目 / 主诊断条目 / 手术操作条目的派生口径与 file_drop 一致。
    """
    if not str(case_no or "").strip():
        raise SqlViewError("MISSING_AUTHORITATIVE_KEY", "病例号为空，拒绝取数")

    mapping = load_mapping(mapping_path)
    homepage_spec = _validate_view_spec(mapping["homepage"], "homepage")
    settlement_spec = _validate_view_spec(mapping["settlement"], "settlement")
    charges_spec = _validate_view_spec(mapping["charges"], "charges")

    connection = connect(factory=factory, config=config)
    try:
        homepage_raw = _fetch_scalar(connection, homepage_spec, case_no)
        settlement_raw = _fetch_scalar(connection, settlement_spec, case_no)
        charges = _fetch_rows(connection, charges_spec, case_no)

        entry_maps: dict[str, list[dict[str, Any]]] = {}
        for name, spec in (settlement_spec.get("entries") or {}).items():
            entry_maps[name] = _fetch_rows(connection, _validate_view_spec(spec, name), case_no)
    finally:
        try:
            connection.close()
        except Exception:  # noqa: BLE001 - 关连接失败不该吞掉已取回的数据
            pass

    settlement: dict[str, Any] = dict(settlement_raw)
    raw_diagnosis_entries = entry_maps.get("出院诊断条目", [])
    # 出院诊断条目键集与 file_drop 完全一致（6 个清洗键，不含「是否主手术操作」
    # ——那个键属于手术操作条目）；适配层只隔离差异、不改变语义。
    settlement["出院诊断条目"] = [
        {
            "诊断类别": _clean(entry.get("诊断类别", "")),
            "名称": _clean(entry.get("名称", "")),
            "代码": _clean(entry.get("代码", "")),
            "是否主诊断": _clean(entry.get("是否主诊断", "")),
            "手术名称": _clean(entry.get("手术名称", "")),
            "手术代码": _clean(entry.get("手术代码", "")),
        }
        for entry in raw_diagnosis_entries
    ]
    diagnosis_entries = settlement["出院诊断条目"]
    # 派生口径与 file_drop 一致：主诊断条目保留整条 entry；
    # 手术操作条目取「名称 + 代码 + 是否主手术操作」（R2 判定输入——
    # 缺「是否主手术操作」列时补空串并显式告警，不静默）。
    settlement["主诊断条目"] = [
        entry for entry in diagnosis_entries if entry.get("是否主诊断") == "是"
    ]
    warnings: list[str] = []
    surgery_entries: list[dict[str, Any]] = []
    # 手术操作条目从**原始**视图行派生（含映射取回的「是否主手术操作」）；
    # 映射未挂该列时补 "" 并显式告警，不静默当它不存在。
    has_primary_surgery_column = bool(raw_diagnosis_entries) and all(
        "是否主手术操作" in entry for entry in raw_diagnosis_entries
    )
    for entry in raw_diagnosis_entries:
        surgery_name = _clean(entry.get("手术名称", ""))
        if not surgery_name:
            continue
        surgery_entries.append(
            {
                "名称": surgery_name,
                "代码": _clean(entry.get("手术代码", "")),
                "是否主手术操作": (
                    _clean(entry.get("是否主手术操作", ""))
                    if has_primary_surgery_column
                    else ""
                ),
            }
        )
    if surgery_entries and not has_primary_surgery_column:
        warnings.append("主手术操作标识缺失：视图映射无「是否主手术操作」列，R2 联动判定将按缺标识处理")
    settlement["手术操作条目"] = surgery_entries
    settlement["金额合计"] = normalize_amount(settlement.get("金额合计"))
    settlement["医保统筹基金支付"] = normalize_amount(settlement.get("医保统筹基金支付"))
    # 入院/出院日期与 file_drop 同口径：normalize_date（非法日期显式拒收，
    # 2026-02-30 这类日历上不存在的日期不静默带入）。
    settlement["入院日期"] = normalize_date(settlement.get("入院日期"), "入院日期")
    settlement["出院日期"] = normalize_date(settlement.get("出院日期"), "出院日期")

    homepage = {
        "主诊断": {
            "名称": _clean(homepage_raw.get("主诊断名称", "")),
            "代码": _clean(homepage_raw.get("主诊断代码", "")),
        },
        # 性别归一与 file_drop 同口径：normalize_sex（男/男性/M/1 收敛，
        # 认不得的取值显式拒收，不猜）。
        "性别": normalize_sex(homepage_raw.get("性别")),
        "年龄": normalize_int(homepage_raw.get("年龄"), "年龄"),
    }

    for row in charges:
        row["金额"] = normalize_amount(row.get("金额"))

    bundle = CaseBundle(
        encounter_no=build_encounter_no(
            str(settlement.get("病例号") or ""), str(settlement.get("住院流水号") or "")
        ),
        settlement=settlement,
        homepage=homepage,
        charges=charges,
        records=[],
        dict_version="未刷新",
        warnings=warnings,
    )
    return require_authoritative_key(bundle)


__all__ = [
    "DEFAULT_MAPPING",
    "SqlViewError",
    "build_select_sql",
    "connect",
    "load_mapping",
    "load_view_bundle",
    "validate_readonly_sql",
]
