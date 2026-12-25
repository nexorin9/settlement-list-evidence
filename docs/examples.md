# 输出样例（docs/examples.md）

> 以下样例全部来自目标环境真跑（脱敏样例 case_001 与合成数据），不是手写示意。
> 复现命令见每条样例前的说明。回执号、机构名等敏感位一律用占位或类目标识。

## 1. 端到端竖切：`run` 的终端输出

```bash
python -m settle_evidence run --case-dir tests/samples/case_001 --out out/verdicts.csv
```

```text
病例号：EXAMPLE-CASE-0001-EXAMPLE-SEQ-01
字典版本：未刷新
[告警] 收费明细.csv 表头前有 1 行非表头行，已按表头定位跳过
[告警] 收费明细.csv 第 21 行金额为空，按空值保留
[告警] 收费明细.csv 第 22 行发生日期 '2026-02-30' 不是合法日期，按原值保留
[告警] 收费明细.csv 第 23 行是汇总行，已按汇总行跳过
取证步数：15
  第 1 步 · check_rule · 诊断与手术操作的名称与代码均已同时填报
  第 2 步 · check_rule · 必填项有则必填、无则空项，手术操作联动成立
  第 3 步 · check_rule · 住院诊疗信息已占用、门诊慢特病未占用（住院医疗类型未显式声明，按隐含住院口径）
  第 4 步 · check_rule · 结算清单主诊断条目计数 = 2（应为 1）：急性ST段抬高型心肌梗死 / 急性前壁心肌梗死 同时被标为主诊断
  第 5 步 · check_rule · 离院方式=1（非 2/3），无接收机构联动要求
  第 6 步 · check_rule · 无法判定（缺字段）：勾稽所需金额字段缺失：个人支付、个人负担、其他支付、医疗救助支付、补充医疗保险支付
  第 7 步 · check_rule · 14 类费用求和 29033.90 ⊆ 金额合计 128640.55（容差 0.01 元）
  第 8 步 · check_rule · 无法判定：该字段本例为空，无法判定值域
  第 9 步 · check_rule · 编码位结构不合：I21.0（急性ST段抬高型心肌梗死）不符合 icd10 医保版 6位结构；…（共 4 个诊断码带点写法）
  第 10 步 · check_rule · 编码位结构不合：36.0701（冠状动脉造影及经皮冠状动脉腔内血管成形术）不符合 icd9cm3 医保版 6位结构
  第 11 步 · check_rule · 全部收费明细日期落在住院区间 [2026-03-01, 2026-03-12] 内；1 行日期无法归一已显式报告
  第 12 步 · check_rule · 诊断编码章节与性别（男）/年龄（67）章节级相容
  第 13 步 · search_records · 命中 3 段
  第 14 步 · search_records · 命中 3 段
  第 15 步 · search_records · 命中 3 段
无法判定（缺字段/空值域，不阻断）：R6、R8
结论：共 3 条字段级差异
  · 差异 · 规则 R4 · 字段 出院诊断.主要诊断
    清单值：急性ST段抬高型心肌梗死 / 急性前壁心肌梗死
    首页值：急性ST段抬高型心肌梗死
    依据：REC-EXAMPLE-CASE-0001 第 4 段 start_index=444 · 【出院记录】出院诊断：1. 急性ST段抬高型心肌梗死（主要诊断） …
  · 差异 · 规则 R9 · 字段 出院诊断.诊断代码位结构
    依据：REC-EXAMPLE-CASE-0001 第 4 段 start_index=444 · 【出院记录】…
  · 差异 · 规则 R10 · 字段 手术操作.手术代码位结构
    依据：REC-EXAMPLE-CASE-0001 第 3 段 start_index=328 · 【手术记录】…
out/verdicts.csv
```

要点：12 条确定性规则逐条校验（判定次序 R1→R12），3 条差异各带可点回的
原文段落出处；R6/R8「无法判定」显式报告不阻断；脏数据 4 条告警逐条带行号。

## 2. `out/verdicts.csv` 片段（3 行差异）

```csv
encounter_no,field,list_value,home_value,verdict,rule_id,rule_basis,dict_version,basis_refs
EXAMPLE-CASE-0001-EXAMPLE-SEQ-01,出院诊断.主要诊断,急性ST段抬高型心肌梗死 / 急性前壁心肌梗死,急性ST段抬高型心肌梗死,差异,R4,domain/dictionaries/医保结算清单字段规范.md · 医保办发〔2021〕34 号《填写规范》11(1) + 说明一 §3 第 4 条,未刷新,"[{""record_id"": ""REC-EXAMPLE-CASE-0001"", ""para_no"": 4, ""start_index"": 444, …}]"
EXAMPLE-CASE-0001-EXAMPLE-SEQ-01,出院诊断.诊断代码位结构,I21.0 / I21.1 / E11.9 / I10.05,I21.0,差异,R9,domain/dictionaries/医保编码规则_ICD与药品.md · 医保发〔2019〕55 号附件 §1,未刷新,"[…""start_index"": 444…]"
EXAMPLE-CASE-0001-EXAMPLE-SEQ-01,手术操作.手术代码位结构,36.0701,,差异,R10,domain/dictionaries/医保编码规则_ICD与药品.md · 医保发〔2019〕55 号附件 §2,未刷新,"[…""start_index"": 328…]"
```

`basis_refs` 列是 JSON 数组，每项含 `record_id` / `para_no` / `start_index` /
`char_len` / `quote`，可直接定位回原文；`rule_basis` 列是「文件 · 文号 条款」
的可读依据串；`dict_version` 未刷新时显式标「未刷新」，不编造版本号。

## 3. `doctor` 空环境输出（缺配置显式列出）

```bash
python -m settle_evidence doctor    # 退出码 1
```

```text
== settle_evidence doctor ==
台账库：<项目根>/data/state.db
inbox：<项目根>/inbox（不存在）
字典物化目录：<项目根>/data/dict
[缺配置] 5 个凭据组不完整：
  - EMR 文书分段只读接口：缺 EMR_BASE_URL、EMR_API_TOKEN
  - HIS 只读 SQL 视图：缺 HIS_DB_DSN、HIS_DB_USER、HIS_DB_PASSWORD
  - 字典注册表只读接口：缺 CODE_REGISTRY_BASE_URL、CODE_REGISTRY_TOKEN
  - 病案修正申请写入接口：缺 CODING_BASE_URL、CODING_API_TOKEN
  - 模型网关（OpenAI-compatible）：缺 LLM_BASE_URL、LLM_API_KEY、LLM_MODEL
doctor 结论：缺配置，按上面清单补齐环境变量（见 .env.example）
```

## 4. `refresh` 无凭据输出（保留旧版本 + 显式提示）

```bash
python -m settle_evidence refresh   # 退出码 1（无凭据）
```

```text
  - 域 icd10 本次未刷新（保留版本 无既往版本）：CREDENTIAL_MISSING：…
字典版本：未知（不编造）
```

配齐凭据后：五段式刷新 → 物化 `data/dict/icd10.json` / `icd9cm3.json` →
版本与摘要哈希落审计链（DICT_REFRESH 事件）；同版本重复刷新幂等。

## 5. `replay` 输出（终态病例不产生第二份申请）

```bash
python -m settle_evidence replay --encounter-no EXAMPLE-CASE-0001-EXAMPLE-SEQ-01
```

```text
当前态：待确认／取证步数：15／差异结论（过出处强校验）：3 条
  · 规则 R4 · 字段 出院诊断.主要诊断 · 差异 …
  · 规则 R9 · 字段 出院诊断.诊断代码位结构 · 差异 …
  · 规则 R10 · 字段 手术操作.手术代码位结构 · 差异 …
```

已提交例重跑时打印「未产生第二份修正申请」+ 复用回执号（幂等键命中）。

## 6. 修正申请回执（占位标识，非真实数据）

```json
{
  "receipt_no": "<RECEIPT-PLACEHOLDER-0001>",
  "status": "accepted",
  "message": "修正申请已受理，由院内既有会签流程承接",
  "encounter_no": "EXAMPLE-CASE-0001-EXAMPLE-SEQ-01",
  "items": [
    {"field": "出院诊断.主要诊断", "current_value": "…", "suggested_value": "…",
     "rule_id": "R4", "basis_refs": [{"record_id": "REC-EXAMPLE-CASE-0001", "para_no": 4, "start_index": 444}]}
  ],
  "dict_version": "未刷新",
  "idempotency_key": "<sha256(encounter_no|rule_id|field|list_value|dict_version)>"
}
```

字段规范全文见 `docs/amendment-api.md`。回执号回流本地台账后，
界面与台账均显式可见；同键重复提交返回原回执号。

## 7. 金标准评测矩阵（确定性层 50 例）

```bash
python tools/eval_gold.py --check-thresholds
```

```text
计分队列：50 例（待确认/语义 22 例不计分）
precision = 1.0000（门槛 ≥ 0.9）
recall    = 1.0000（门槛 ≥ 0.85）
拒判率    = 0.1800（单独报告，不计入 recall）
正确拒判  = 9/9 · 期望拒判却判差异 = 0
```

混淆矩阵（行=期望，列=引擎）：TP 20 / FN 0 / FP 0 / 一致命中 21/21 /
无法判定 9（全部正确拒判）。语义层 19 例计分：precision 1.0 / recall 1.0 /
拒判率 0.3158（依据冲突 4 + 缺出院记录 2）；最高危编造出处组 3 例单独报告。
产物：`reports/gold-matrix.json` / `gold-matrix.md` / `gold-errors.csv` /
`gold-matrix-semantic.json` / `gold-matrix-combined.json`。

## 8. benchmark（人工基线 vs 本产品）

```bash
python tools/benchmark.py
```

```text
n_cases = 851（case_001 真实装载 1 + 金标准 input 50 + 合成批 800）× 3 次重复取中位数
单例端到端耗时：中位 0.64ms（p95 0.9ms / min 0.549ms / max 8.064ms）
recall_vs_gold = 1.0（precision 1.0，计分队列 50 例）
人工基线：20–40 分钟/例（来源：立项研究 status_quo 口径，spec.md §1/ideas.md Q1；
         本轮无真人计时抽样，sample_size=0，报告显式标注）
步骤压缩：两表对读 → 翻规范 → 手工对账 → 抄修正申请，四步压成一步
```

产物：`reports/benchmark.json`。压力集（`tests/stress/`，300 例 × 12 规则）
裸异常 0、单例中位 0.044ms——只用于鲁棒性与性能，不声明准确率。
