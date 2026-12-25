# CLI 与接口参考（docs/cli.md）

> 本文件是「命令 / API / 配置说明」的完整参考。日常使用以桌面程序为准
> （`python -m settle_evidence` 启动后看首屏）；CLI 只作**运维排障与无人值守
> 跑批通道**，不做第二套完整入口。

## 子命令

### `run` —— 跑一例取证，产出字段级差异 CSV

```bash
python -m settle_evidence run --case-dir <投递目录> --out <CSV路径> [--max-steps N] [--quiet]
```

| 参数 | 说明 |
|------|------|
| `--case-dir` | 投递目录，须含 `首页.xlsx`、`收费明细.csv`、`住院诊疗过程.txt` |
| `--out` | 结论 CSV 输出路径（UTF-8-SIG，可直接用 Excel 打开筛选） |
| `--max-steps` | 取证步数上限（缺省从配置 `EVIDENCE_MAX_STEPS` 读，默认 32；触达上限显式报「本例结论不完整」） |
| `--quiet` | 只输出结论 CSV 路径，不打印过程 |

退出码：`0` 成功 / `2` 取数失败（CaseBundleError）/ `3` 结构化输出不合约定
（ActionParseError）/ `4` 取证未完成（StepLimitExceeded）。

### `doctor` —— 配置与连通性自检

```bash
python -m settle_evidence doctor
```

按凭据组列出缺失项（EMR / HIS 只读视图 / 字典注册表 / 修正申请写入 / 模型网关），
并报台账库、inbox、字典物化目录的当前路径与存在性。缺配置时退出码 `1`，
结论行给出补齐指引（见 `.env.example`）。

### `refresh` —— 刷新医保编码字典（五段式）

```bash
python -m settle_evidence refresh
```

拉取 → 结构校验 → 合并本地增补 → 规范化 → 原子物化到 `data/dict/`。
注册表不可达时**保留旧版本**并显式提示「本次未刷新（保留版本 X）」；
同版本同内容幂等（不产生第二份物化文件）；同版本内容变更升 revision 并出差异摘要。
刷新**不推进任何病例状态**。版本落库走审计链（DICT_REFRESH 事件）。

### `replay` —— 按病例重跑取证

```bash
python -m settle_evidence replay --encounter-no <病例号>
```

复用与 GUI 同一套编排层（`ui/wiring.run_case_evidence`）：结论按内容哈希去重
落库，**已提交/已驳回的终态病例只刷新结论、不推进状态、不再提交**；
重复提交由幂等键 + 回执复用保证不产生第二份修正申请。

## 接口端点（出站）

| 端点 | 方向 | 协议与凭据 | 契约要点 |
|------|------|-----------|----------|
| `GET {emr_base_url}/api/v1/encounters/{encounter_no}/records` | 读 | `Authorization: Bearer $EMR_API_TOKEN`；query `page`（从 1 起）/`page_size` | 响应 `{encounter_no,total,page,page_size,records[{record_id,doc_type,text}]}`；适配层切段产出 `para_no/start_index/char_len`（文书内偏移，record_id 区分文书）；0 段落 → 显式降级「无法取证」 |
| `SELECT … FROM v_ma_*`（HIS 只读视图） | 读 | `$HIS_DB_DSN` / `$HIS_DB_USER` / `$HIS_DB_PASSWORD` 只读账号 | 只发 `SELECT`（语句校验：SELECT 开头/禁多语句/禁 DDL/DML）；病例号绑定参数；视图名与字段映射可按院覆盖（YAML，见 `adapters/sql_view_mapping.example.yaml`） |
| `GET {code_registry_base_url}/api/v1/code-dictionaries?domain=icd10\|icd9cm3` | 读 | `Authorization: Bearer $CODE_REGISTRY_TOKEN`；分页 | 响应 `{domain,version,total,page,items[{code,name}]}`；domain 参数化不写死；不可达 → keep_previous + 「本次未刷新」；版本缺失 → 「字典版本未知」不编造 |
| `POST {coding_base_url}/api/v1/amendment-requests` | **写（唯一写通道）** | `Authorization: Bearer $CODING_API_TOKEN` + `Idempotency-Key` 头 | 请求体 `{encounter_no, items[{field,current_value,suggested_value,basis_refs[],rule_id}], dict_version}`；字段规范见 `docs/amendment-api.md`；409 → 复用既有回执；5xx/超时 → 退避重投 ≤2 次（同键）；其余 4xx → 不重试，状态置「状态未知」待人工核对 |

入站：`inbox/<case_no>/` 目录投递（`首页.xlsx` 多表头 + 合并单元格、
`收费明细.csv` GB18030 生僻字、`住院诊疗过程.txt` 多段文书），投放即进待办。

## 配置项（环境变量）

凭据一律从环境变量读（`.env.example` 为模板，`.env` 不入库）：

| 配置项 | 缺省 | 说明 |
|--------|------|------|
| `EMR_BASE_URL` / `EMR_API_TOKEN` | 空 | EMR 文书分段只读接口 |
| `HIS_DB_DSN` / `HIS_DB_USER` / `HIS_DB_PASSWORD` | 空 | HIS 只读视图（只发 SELECT） |
| `CODE_REGISTRY_BASE_URL` / `CODE_REGISTRY_TOKEN` | 空 | 字典注册表只读接口 |
| `CODING_BASE_URL` / `CODING_API_TOKEN` | 空 | 修正申请写入接口 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` / `LLM_TIMEOUT` | 空 / `30` | OpenAI-compatible 模型网关；不可达降级「待人工判读」 |
| `EVIDENCE_MAX_STEPS` | `32` | 取证步数上限 |
| `UI_REDUCED_MOTION` / `QT_REDUCED_MOTION` | 空 | 减少动效开关（Qt 无 prefers-reduced-motion 的等价降级） |

本地路径（有默认值，非凭据）：台账库 `data/state.db`、inbox `inbox/`、
字典物化目录 `data/dict/`。

## 降级码（界面错态与横幅的文案来源）

| 码 | 触发 | 结论标签 | 状态影响 | 进提交集 |
|----|------|----------|----------|----------|
| `BASIS_REJECT` | 出处不成立（basis_guard 作废） | 出处不成立，本条作废 | 不推进 | 否 |
| `DICT_CODE_MISSING` | 字典版本内无此码 | 字典版本 X 无此码（不判违规） | 不推进 | 否 |
| `EMR_NO_RECORDS` | EMR 取不到文书段落 | 无法取证 | 不推进 | 否 |
| `MODEL_UNREACHABLE` | 模型不可达 | 待人工判读（硬校验层照常） | 不推进 | 否 |

## 验证脚本

`sh scripts/verify.sh`：安装依赖 → pytest 全量 → `eval_gold.py --check-thresholds`
（precision ≥ 0.90 / recall ≥ 0.85，不达标非零码退出）→ `eval_retrieval.py`
（Recall@3/5）→ 端到端竖切 → 打印产物路径。全绿才算通过。
