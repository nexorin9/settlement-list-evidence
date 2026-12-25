# 四路一致性比对源数据（T23）

`source_case.json` 是「四路同源性」夹具的**唯一源数据**：人工编写的脱敏合成病例，
**不是真实医院数据**，也不得被任何报告表述为来自真实医院。

同一份源数据派生四种读取形态（由 `tests/conformance/make_conformance_fixture.py` 生成）：

| 形态 | 派生产物 | 读取路径 |
|---|---|---|
| 目录投递 | `derived/file_drop/`（首页.xlsx + 收费明细.csv + 住院诊疗过程.txt） | `adapters/file_drop.load_case_bundle` |
| EMR 规范响应 | `derived/emr_pages.json`（分页响应体） | `adapters/emr_records.fetch_records`（httpx.MockTransport 替身） |
| HIS 只读 SQL 视图行 | `derived/sql_rows.json`（v_ma_* 各表行） | `adapters/sql_view.load_view_bundle`（sqlite3 工厂替身） |
| 字典注册表条目 | `derived/registry_payloads.json`（版本号 + 条目码表） | `adapters/code_registry.fetch_code_dictionary`（httpx.MockTransport 替身） |

`derived/` 与 `snapshots/conformance_four_paths.json` 是生成物：测试永远从源数据现场重新生成，
不依赖 `derived/` 是否提交；快照用于漂移审计（重跑生成器结果必须与快照一致）。

编码口径：疾病诊断 = 医保版 ICD-10 6 位结构（1 位大写字母 + 5 位数字），手术操作 =
ICD-9-CM-3 医保版 6 位全数字（参照医保发〔2019〕55 号附件的公开编码结构，见
`domain/dictionaries/医保编码规则_ICD与药品.md`）。条目码为合成占位，只保证结构合法。