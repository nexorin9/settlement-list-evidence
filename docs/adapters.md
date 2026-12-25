# 取数适配层能力矩阵（T23）

> 本文从各适配模块的 docstring 与错误码定义汇总而成（`src/settle_evidence/adapters/`
> 下 file_drop.py / emr_records.py / sql_view.py / code_registry.py / contract.py），
> 不凭空新增能力或错误码。凭据位与 `src/settle_evidence/config.py` 的
> `CREDENTIAL_GROUPS` / `.env.example` 一一对应，一律从环境变量读取，不入库、不硬编码。

## 1. 矩阵总表

| 读取路径 | 现场来源 | 协议 | 凭据位（环境变量） | 失败路径错误码 | 降级语义 |
|---|---|---|---|---|---|
| 目录投递（file_drop） | 病案室/医保办文件投递：一个目录 + 首页.xlsx + 收费明细.csv + 住院诊疗过程.txt（共享目录/拷贝/U 盘均可） | 本地文件系统（openpyxl 读 xlsx；CSV 编码探测 UTF-8 → GB18030；文书按空行切段） | 无（本地目录路径由调用方给出） | `CaseBundleError`：CASE_DIR_MISSING / FILE_MISSING / XLSX_UNREADABLE / SHEET_MISSING / MISSING_FIELD / HEADER_MISREAD / MISSING_HEADER / CSV_UNREADABLE / CSV_ENCODING_UNKNOWN / CSV_HEADER_NOT_FOUND / CSV_MISSING_COLUMN / CSV_HEADER_MISREAD / CSV_COLUMN_COUNT_MISMATCH / INVALID_AMOUNT / INVALID_DATE / INVALID_INT_FIELD / INVALID_SEX / MISSING_AUTHORITATIVE_KEY / INVALID_AUTHORITATIVE_KEY / INBOX_MISSING / UNEXPECTED_ERROR（scan_inbox 归类） | 拒收即显式报错（错误码 + 消息），不静默补默认值；可疑数据进 `warnings` 随产物交回（表头前行、空金额、非法日期、汇总行、合并单元格错位嫌疑、缺「是否主手术操作」列）；`scan_inbox` 单个目录失败不阻断整批 |
| EMR 文书分段只读接口（emr_records） | 院内 EMR 系统文书分段只读端点 | HTTP `GET {EMR_BASE_URL}/api/v1/encounters/{encounter_no}/records?page&page_size`，请求头 `Authorization: Bearer $EMR_API_TOKEN`，响应 JSON 分页（encounter_no/total/page/page_size/records[{record_id,doc_type,text}]） | EMR_BASE_URL / EMR_API_TOKEN | `EmrRecordsError`：CREDENTIAL_MISSING / MISSING_AUTHORITATIVE_KEY / INVALID_PAGE_SIZE / CONNECT_TIMEOUT / READ_TIMEOUT / UNREACHABLE / CREDENTIAL_EXPIRED（401）/ CASE_NOT_FOUND（404）/ UPSTREAM_ERROR（其余非 2xx）/ PAGINATION_BROKEN / RESPONSE_DRIFT | 请求全部成功但 0 段落（无文书或文书全文皆空）：不抛异常、不判违规、不静默当成一致——返回 `EmrFetchResult(degraded=True, degrade_reason="EMR 无文书段落，无法取证")`，由上层取证链透传「无法取证」 |
| HIS 只读 SQL 视图（sql_view） | 院内 HIS/病案数仓的只读视图（v_ma_homepage / v_ma_settlement / v_ma_diagnosis / v_ma_charges，各院视图名与列名可经 YAML 映射覆盖） | 数据库连接（产品缺省 oracledb；`connect(factory=...)` 可注入），**只发 SELECT**、禁分号多语句、禁 DDL/DML 关键字；病例号一律绑定参数 | HIS_DB_DSN / HIS_DB_USER / HIS_DB_PASSWORD | `SqlViewError`：DRIVER_MISSING / CREDENTIAL_MISSING / CONNECTION_FAILED / VIEW_PERMISSION_DENIED（ORA-00942/ORA-01031/no such table 类）/ FIELD_RENAMED（ORA-00904/no such column 类）/ ENCODING_NOT_UTF8 / STATEMENT_NOT_READONLY / VIEW_ROW_MISSING / VIEW_ROW_AMBIGUOUS / SQL_QUERY_FAILED / MAPPING_INVALID / MISSING_AUTHORITATIVE_KEY（另经 contract 归一可报 INVALID_AMOUNT / INVALID_INT_FIELD） | 只读三层保证（语句校验 / 工厂可注入 / 参数化）；标量视图零行或多行都拒收不猜；字节值非 UTF-8 显式报错；映射表结构不合法显式 MAPPING_INVALID |
| 医保编码字典注册表只读接口（code_registry） | 院内字典注册表 / 医保编码平台（domain=icd10 / icd9cm3 等，不写死） | HTTP `GET {CODE_REGISTRY_BASE_URL}/api/v1/code-dictionaries?domain&page&page_size`，请求头 `Authorization: Bearer $CODE_REGISTRY_TOKEN`，响应 JSON 分页（domain/version/total/page/page_size/items[{code,name}]） | CODE_REGISTRY_BASE_URL / CODE_REGISTRY_TOKEN | `CodeRegistryError`：CREDENTIAL_MISSING / MISSING_DOMAIN / INVALID_PAGE_SIZE / PAGINATION_BROKEN / RESPONSE_DRIFT | **版本供给而非病例字段供给**：不可达（网络异常/非 2xx）不抛裸异常也不静默沿用——返回 `RegistryFetchResult(success=False, keep_previous=True, message="本次未刷新…")`，上层保留旧版本字典并显式提示；版本号缺失 → `version_known=False`，结论落款标「字典版本未知」，不编造版本号 |

## 2. 失败路径错误码明细

### 2.1 目录投递（file_drop.load_case_bundle / scan_inbox）

| 错误码 | 触发条件 |
|---|---|
| CASE_DIR_MISSING | 投递目录不存在 |
| FILE_MISSING | 目录缺 首页.xlsx / 收费明细.csv / 住院诊疗过程.txt 之一 |
| XLSX_UNREADABLE | 工作簿读不动（损坏/非 xlsx） |
| SHEET_MISSING | 缺「结算清单 / 诊断与手术 / 病案首页」工作表之一 |
| MISSING_FIELD | 表头行定位正确但表样真缺必需字段列 |
| HEADER_MISREAD | 必需字段列出现在别的行（表头行定位错）；或 CSV 数据区再现行首「项目码」/多表头等宽行 |
| MISSING_HEADER | 表头行或数据行缺失 |
| CSV_UNREADABLE | 收费明细 CSV 读不动 |
| CSV_ENCODING_UNKNOWN | 既不是 UTF-8 也不是 GB18030 |
| CSV_HEADER_NOT_FOUND | 找不到表头行（项目码） |
| CSV_MISSING_COLUMN | 缺 项目码/项目名称/金额/发生日期/费用类别 之一 |
| CSV_COLUMN_COUNT_MISMATCH | 数据行列数与表头不一致 |
| INVALID_AMOUNT / INVALID_DATE / INVALID_INT_FIELD / INVALID_SEX | contract 归一化拒收（金额非十进制、日期非真实存在、年龄非整数、性别非男/女） |
| MISSING_AUTHORITATIVE_KEY / INVALID_AUTHORITATIVE_KEY | 病例号为空 / 权威键不是「病例号-住院流水号」 |
| INBOX_MISSING | scan_inbox 时 inbox 目录不存在（不返回空列表假装扫过） |
| UNEXPECTED_ERROR | scan_inbox 中非 CaseBundleError 的异常归类（单例失败不阻断整批） |

### 2.2 EMR 只读接口（emr_records.fetch_records）

| 错误码 | 触发条件 |
|---|---|
| CREDENTIAL_MISSING | 环境未配 EMR_BASE_URL / EMR_API_TOKEN |
| MISSING_AUTHORITATIVE_KEY | 就诊号为空 |
| INVALID_PAGE_SIZE | page_size 非正整数 |
| CONNECT_TIMEOUT | 建连超时（httpx.ConnectTimeout） |
| READ_TIMEOUT | 读取超时（httpx.ReadTimeout 及其他 httpx 超时） |
| UNREACHABLE | 连接被拒、DNS 失败等非超时网络错误 |
| CREDENTIAL_EXPIRED | 401，凭据过期或无效 |
| CASE_NOT_FOUND | 404，无此病例或只读账号权限不足 |
| UPSTREAM_ERROR | 其余非 2xx 响应 |
| PAGINATION_BROKEN | 页缺失、页码不回显、total 前后对不上、拼装不完整、超页数上限 |
| RESPONSE_DRIFT | 厂商返回结构漂移：缺字段、类型错、就诊号不一致、非合法 JSON |

降级（不抛异常）：0 段落 → `EmrFetchResult(degraded=True)` + 显式 degrade_reason，
上层必须透传「无法取证」，不得当成「文书与清单一致」。

### 2.3 HIS 只读 SQL 视图（sql_view.load_view_bundle）

| 错误码 | 触发条件 |
|---|---|
| DRIVER_MISSING | 缺省工厂 `import oracledb` 失败（驱动未安装），不静默降级成别的库 |
| CREDENTIAL_MISSING | 环境未配 HIS_DB_DSN / HIS_DB_USER / HIS_DB_PASSWORD |
| CONNECTION_FAILED | 连接不可达（工厂调用或 oracledb.connect 抛错） |
| VIEW_PERMISSION_DENIED | 只读账号无视图权限或视图不存在（ORA-00942/ORA-01031 类；sqlite 替身 "no such table" 同归此类） |
| FIELD_RENAMED | 字段被改名或缺失（ORA-00904 类；"no such column" 同归此类） |
| ENCODING_NOT_UTF8 | 取回的文本不是 UTF-8（对字节值做解码校验） |
| STATEMENT_NOT_READONLY | 语句未通过只读校验（非 SELECT 开头/含分号多语句/含 DDL/DML 关键字/空语句） |
| VIEW_ROW_MISSING | 标量视图查无该病例数据 |
| VIEW_ROW_AMBIGUOUS | 标量视图返回多行，口径不明，拒收 |
| SQL_QUERY_FAILED | 其余数据库错误（消息原文带上，不猜） |
| MAPPING_INVALID | 映射表结构不合法（缺段/缺键/标识符非常规/文件读不动） |

### 2.4 字典注册表（code_registry.fetch_code_dictionary）

| 错误码 / 结果形态 | 触发条件 |
|---|---|
| CREDENTIAL_MISSING | 环境未配 CODE_REGISTRY_BASE_URL / CODE_REGISTRY_TOKEN |
| MISSING_DOMAIN | domain 参数为空 |
| INVALID_PAGE_SIZE | page_size 非正整数 |
| PAGINATION_BROKEN（抛出） | 页缺失、页码不回显、total 前后对不上、拼装不完整、超页数上限 |
| RESPONSE_DRIFT（抛出） | 域名不一致、缺字段、类型错、非合法 JSON、version 非字符串 |
| keep_previous=True（不抛） | 网络层不可达（httpx.HTTPError）或响应非 2xx：message 显式「本次未刷新…」，上层保留旧版本字典 |
| version_known=False（不抛） | 响应未给版本号：结论落款标「字典版本未知」，不编造版本号 |

## 3. 四路一致性比对口径（tests/conformance/）

同一份脱敏合成源数据（`tests/conformance/source_case/source_case.json`）派生四形态，
走四条真实读取路径后归一比对（`tests/conformance/make_conformance_fixture.py` 提供
`conformance_diff(left, right) -> list[str]`，任一字段不等即报出字段路径与两侧取值，
不静默取其一）：

| 比对项 | 口径 |
|---|---|
| encounter_no | 三路病例供给路径（file_drop / EMR / SQL）必须相等；权威键 = 病例号 + 住院流水号 |
| settlement 标量字段 | 逐字段相等；日期为 YYYY-MM-DD 字符串 |
| settlement 金额 | Decimal 规范化字符串比对（`format(Decimal(str(v)).normalize(), "f")`）：数值相等即一致（"4520.90" 与 "4520.9" 同值），字符串化只为差异报告稳定 |
| 出院诊断条目 / 主诊断条目 | 六键（诊断类别/名称/代码/是否主诊断/手术名称/手术代码）逐字段相等 |
| 手术操作条目 | 只比对四路共有键（名称/代码）；已知路径差异见 §4 |
| homepage | 主诊断名称/代码、性别、年龄逐字段相等 |
| charges | 五行键（项目码/名称/金额/发生日期/费用类别）逐字段相等；金额同上 Decimal 规范化 |
| records 对齐 | 按文书内帧对齐：record_id 映射由 manifest 给出（file_drop 全篇统一 `REC-{病例号}` ↔ EMR 按文书区分）；text 与 para_no 在文书内帧必须相等 |
| records start_index 换算 | file_drop 是**全篇全局偏移**，EMR 是**文书内偏移**；显式换算 `fd.start_index == base_offset + emr.start_index`，基准 `base_offset`/`base_para_no` 由 `build_manifest` 按文书落盘并逐条断言 |
| records 文本后缀 | 切块器把段间空白归前一段：`fd.text == emr.text + suffix`，suffix 仅「非末篇文书的最后一段」为 `\n\n`（文书间空行），其余为空串；文书内部段落分隔符两路同样吸收 |
| para_no 换算 | `fd.para_no == base_para_no + emr.para_no - 1`（全局段号 ↔ 文书内段号） |
| dict_version | 以注册表路径产出为准（版本供给）；其余三路原始值「未刷新」，归一比对时用同一版本值 |
| 注册表条目码表 | 源病例用到的每个编码在注册表对应域内必须有同名条目（`registry_coverage_diff`） |

## 4. 路径差异处置记录（含主 Agent 裁决后的修平）

1. **手术操作条目键集不一致——已修平**：原 `sql_view.load_view_bundle` 派生只取
   「名称 + 代码」两键，与 `file_drop`（带「是否主手术操作」，R2 判定输入）不符，
   SQL 路径会误判「主手术操作缺失」。主 Agent 裁决修平：默认映射与示例 YAML 增
   `是否主手术操作: is_main_opera` 列映射；派生升级为全键（名称/代码/是否主手术操作），
   映射未挂该列时补 "" 并显式告警（与 file_drop 缺列行为一致）；出院诊断条目键集
   同步对齐 file_drop 的 6 个清洗键。conformance 比对从「共有键」升级为**全键逐字段
   相等**（`test_surgery_entry_full_equality_across_paths`），快照重生成、漂移 0 条。
2. **性别归一不对称——已修平**：`sql_view` 的 homepage 性别改走
   `contract.normalize_sex`（「男/男性/M/1」收敛、认不得的拒收），与 file_drop 同口径。
3. **日期归一不对称——已修平**：`sql_view` 的入院/出院日期改走
   `contract.normalize_date`（格式对 + 日历真实存在，2026-02-30 拒收），与 file_drop 同口径。
4. **records 偏移口径差**（设计内差异，非缺陷，保留）：file_drop 全局偏移 vs EMR 文书内
   偏移，见 §3 换算口径；出处三元组（record_id + para_no + start_index）在各自路径
   内都可点回原文，跨路径引用需经 manifest 换算（`fd.start_index == base_offset + emr.start_index`
   已显式断言）。

修平后全量回归 570 passed / 0 failed；四条读路径产出同一 CaseBundle 的纪律
（「适配层只隔离差异、不改变语义」）由 conformance 全键比对锁住。