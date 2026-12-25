# 结算清单填报取证系统

> 病案室编码员把一例住院结算清单与病案首页放进 `inbox/` 目录，工具自己翻住院诊疗过程原文与医保字典，把每处对不上的地方连同「依据在哪一段、该按哪个口径填、字典是哪个版本」一起列出；编码员勾掉误报后，按幂等键把结论提交成院内病案系统的修正申请并带回执号。

结算清单和病案首页是同一场住院的两套表。规范、字典、病历又分在三处，谁都对不上号。现状是「两套表人工对读」：能看出**哪里不一样**，说不出**为什么不一样、依据在哪一段**。本工具接管的就是这一段——它把差异、依据、口径、字典版本绑在一起交付，让编码员点结论就能跳回原文核对。

## 适用场景 / 目标岗位

| 岗位 | 什么时候用 | 得到什么 |
|------|------------|----------|
| 病案室编码员（经办） | 一例出院病案要填医保结算清单时（日频 3–8 例/人，月底约 20 例） | 一份字段级差异清单：每条差异带病历原文段落出处、该按的口径、字典版本号 |
| 病案室质控员（复核） | 对编码员提交的差异与修正申请复核时 | 每条差异都能点回原文段落、逐级回指到规则依据与字典版本，可导出审计记录 |
| 病案室主任（主管） | 月底批次质量通报时 | 只读消费结论与回执台账：同一条规则在历史病例里被改成什么，一眼可比 |
| 医院信息科（对接） | 把院内 EMR、HIS 只读视图、字典服务接进来时 | 统一的取数契约：四条取数路径产出同一份内部结构，失败各有明确错误码 |

## 能力要点

- **差异带出处，不只是带数值**：每条差异都写明「病历第几段、原文第几个字符起」，点开就能看到那句话本身并高亮区间，不是让人再去翻病历。
- **依据可溯源到条款**：每条判定都挂的依据是「文件 + 文号 + 条款」（如医保办发〔2021〕34 号《填写规范》），没依据的规则进待确认清单，产品不假装能判。
- **规则判得了的先判，判不了的才叫模型**：12 条填报硬校验由确定性规则判定，模型只负责「首页主诊断与清单主诊断不一致是合法口径差还是抄错」这一处跨段落语义判断；模型不可达时硬校验层照常出结论，语义结论标「待人工判读」。
- **脏数据不吞账**：合并单元格错位、GB18030 生僻字、缺金额、越界日期、汇总行混入，逐条显式报出来，不静默跳过、不补默认值。
- **提交带幂等键，重复点不会多出一份申请**：幂等键由「病例号 + 规则 + 字段 + 取值 + 字典版本」算出，与时间戳、重试次数、窗口会话无关；同键重投复用原回执号。
- **模型只提议，人来确认**：每条结论默认不勾选，未勾选的条目不进提交集，出处不成立的条目作废并禁用勾选，模型不得越过确认门推进状态。

## 快速开始

### 启动桌面程序（首屏）

```bash
python -m settle_evidence          # 等价控制台入口：settle-evidence
```

首屏是三视图工作台：**左列病例列表**（按 待取证/取证中/待确认/已提交/已驳回 分组）、
**中列取证链**（每步工具/入参/回填摘要/进度）、**右列差异表**（字段级差异，占最大
视觉权重）。把一例导出目录放进 `inbox/`（含 `首页.xlsx`、`收费明细.csv`、
`住院诊疗过程.txt`）即自动进待办；点病例 → 「开始取证」→ 差异表逐条勾选 →
「提交修正申请」→ 回执号回流台账。托盘常驻显示三关键数值（待办/待确认/本周已提交）。

### 依赖

- Python ≥ 3.10
- 运行时：PySide6（桌面界面）、httpx（院内接口）、openpyxl（读院内导出工作簿）、PyYAML（视图映射）
- 开发：pytest ≥ 8

### 安装

```bash
python -m venv .venv && .venv\Scripts\activate   # Windows；POSIX 用 source .venv/bin/activate
pip install -r requirements.txt
pip install -e .          # 让 `python -m settle_evidence` 直接可用
```

不想装包时也可以直接跑：`PYTHONPATH=src python -m settle_evidence --help`。

### 配置

凭据一律从环境变量读，仓库里只留 `.env.example`（无真实值）。复制成 `.env` 由院内信息科按本院地址与只读账号填写：

```bash
cp .env.example .env
# EMR_BASE_URL / EMR_API_TOKEN
# HIS_DB_DSN / HIS_DB_USER / HIS_DB_PASSWORD
# CODE_REGISTRY_BASE_URL / CODE_REGISTRY_TOKEN
# CODING_BASE_URL / CODING_API_TOKEN
# LLM_BASE_URL / LLM_API_KEY / LLM_MODEL / LLM_TIMEOUT
```

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `EMR_BASE_URL` | 空 | 院内 EMR 文书分段只读接口根地址 |
| `EMR_API_TOKEN` | 空 | EMR 只读令牌，随请求 `Authorization: Bearer` 头发出 |
| `HIS_DB_DSN` | 空 | 院内 HIS 只读视图连接串；本产品只发 `SELECT` |
| `HIS_DB_USER` / `HIS_DB_PASSWORD` | 空 | 只读账号；权限不足要显式报错，不静默降级 |
| `CODE_REGISTRY_BASE_URL` | 空 | 医保编码字典注册表只读接口 |
| `CODE_REGISTRY_TOKEN` | 空 | 字典服务令牌 |
| `CODING_BASE_URL` | 空 | 院内病案系统修正申请写入接口 |
| `CODING_API_TOKEN` | 空 | 写入令牌；提交时另带 `Idempotency-Key` 头 |
| `LLM_BASE_URL` / `LLM_API_KEY` | 空 | OpenAI-compatible 模型端点与密钥 |
| `LLM_MODEL` / `LLM_TIMEOUT` | 空 / `30` | 模型名与单步超时秒数；不可达时降级为待人工判读 |
| `EVIDENCE_MAX_STEPS` | `32` | 取证步数上限；触达上限显式报「本例结论不完整」 |

完整配置与端点契约见 [docs/cli.md](docs/cli.md)。

### 构建与验证

```bash
# 一键验证：装依赖 → 全量回归 → 金标准评测（门槛退出码）→ 检索评测 → 端到端竖切
sh scripts/verify.sh

# 或分步：
python -m pytest tests/ -q                                  # 全量回归（570+ 条）
python tools/eval_gold.py --check-thresholds                # precision≥0.90 / recall≥0.85
PYTHONPATH=src python -m settle_evidence run --case-dir tests/samples/case_001 --out out/verdicts.csv
```

竖切产物 `out/verdicts.csv` 应有 **3 行差异**（R4 主诊断计数 / R9 诊断码位结构 /
R10 手术码位结构），每行 `basis_refs` 带 `start_index` 可点回原文。

### 主命令速查

```bash
python -m settle_evidence                                   # 启动桌面程序（首屏）
python -m settle_evidence run --case-dir <投递目录> --out out/verdicts.csv   # 跑一例取证落 CSV
python -m settle_evidence doctor                            # 配置与连通性自检（缺哪项显式列出）
python -m settle_evidence refresh                           # 刷新字典（五段式 + 原子物化）
python -m settle_evidence replay --encounter-no <病例号>    # 按病例重跑取证（不产生第二份申请）
python scripts/make_sample_case.py                          # 重新生成脱敏样例（可复现）
```

子命令全参数与接口端点契约见 [docs/cli.md](docs/cli.md)。

## 命令 / API / 配置说明

### 关键配置项

运行时配置项见上文「快速开始 → 配置」表与 [docs/cli.md](docs/cli.md)。取数与写回遵守三条硬纪律：凭据只从环境变量读、只读接口只发读请求、写入只发生在修正申请通道。

### CLI 子命令 / 接口端点

| 命令或路径 | 用途 | 关键参数 |
|------------|------|----------|
| `python -m settle_evidence` | 启动桌面程序（三视图 + 托盘常驻） | 无（inbox/字典库路径走配置） |
| `run` | 跑一例取证并落 CSV | `--case-dir`、`--out`、`--max-steps`、`--quiet` |
| `doctor` | 配置与连通性自检 | 无；缺配置退出码 1 并列出缺项 |
| `refresh` | 字典刷新（五段式） | 无；不可达保留旧版本并显式提示 |
| `replay` | 按病例重跑取证 | `--encounter-no`；终态不推进、不再提交 |
| `inbox/<case_no>/` | 目录投递入口：投放即进待办 | 须含 `首页.xlsx`、`收费明细.csv`、`住院诊疗过程.txt` |
| `GET {emr_base_url}/api/v1/encounters/{no}/records` | 读住院诊疗过程分段（只读） | Bearer 令牌；分页；段号与起点索引 |
| `SELECT … FROM v_ma_*` | 读 HIS 只读视图（只读） | 只读账号；映射可按院覆盖（YAML） |
| `GET {code_registry_base_url}/api/v1/code-dictionaries?domain=…` | 读字典版本（只读） | Bearer 令牌；分页；条目码/名称/版本号 |
| `POST {coding_base_url}/api/v1/amendment-requests` | 提交修正申请（唯一写通道） | Bearer + `Idempotency-Key`；体规范见 docs/amendment-api.md |

### 错误与降级

| 场景 | 表现 | 处理方式 |
|------|------|----------|
| 病例号为空 | 拒收该例，不进待办 | 报「权威键缺失」，不猜、不用文件名兜底 |
| 投递目录缺文件 | 该例不进入取证 | 报缺哪个文件，停在取数步 |
| 表头识别不到 / 缺列 | 显式错误码 | 不静默补默认值，不跳列接着读 |
| 合并单元格错位 | 合并范围内空值继承左上角值 | 合并范围外的真空值保持为空，不被上一行错位填上 |
| 编码非 UTF-8 且非 GB18030 | 显式错误码 | 编码探测顺序 UTF-8 → GB18030，都不成立即报错 |
| 字典版本取不到 | 结论标「字典版本未知」，保留旧版本 | 显式提示「本次未刷新」，不静默沿用旧版本 |
| 字典版本内无此码 | 结论「无法判定（字典版本 X 无此码）」 | **不判违规**、不当成一致；先刷新字典或核对写法 |
| 原文段落取不到 | 该条结论标「无法取证」 | 不判违规、不当成一致；本例停当前状态 |
| 出处不成立（声称有出处、原文不支持） | 该条结论作废 | 不计入判定、不进提交集；勾选框禁用并说明原因 |
| 模型不可达 / 超时 | 语义结论标「待人工判读」 | 确定性规则层照常出结论；状态不推进、不自动提交 |
| 结构化输出不合约定 | 抛本地解析错误 | 停在当前步并上报，不猜一个动作继续跑 |
| 取证步数触达上限 | 显式报「本例结论不完整」 | 停在当前步，不静默截断、不假装完成 |
| 提交返回 409 | 复用既有回执号 | 不产生第二份申请 |
| 提交 5xx / 超时 | 指数退避重投（≤2 次） | 复用同一幂等键；仍失败则状态置「状态未知」待人工核对 |
| 提交 4xx | 不重试 | 状态置「状态未知」，不擅自改成已提交或已驳回 |

### 对接现有系统

本产品是**被调方 + 桌面端**，不对外开端口、不进 HIS 主流程：

- **读**：EMR 文书分段接口、HIS 只读 SQL 视图、医保编码字典注册表接口，三者互为备份，任一可用即可取证；四路产出同一份 CaseBundle（conformance 测试逐字段锁死）。
- **写**：只写院内病案系统的修正申请通道，提交后由院内既有会签流程承接。
- **凭据**：全部来自环境变量，不入库、不落日志；审计链只落段落 id 与摘要，不落患者可识别原文。
- **验证**：接口未实连时用协议兼容性测试与代表性样例验证，替身只出现在测试数据层，产品默认路径始终指向真实端点。

## 典型场景

### 场景 1：编码员接一例刚出院的病案

把导出目录放进 `inbox/` → 该例自动进待办 → 点「开始取证」：先跑 12 条确定性规则，再回原文找依据段落 → 差异表出字段级差异，每条带原文出处与字典版本；点出处跳回原文并高亮区间。
等价 CLI：`python -m settle_evidence run --case-dir inbox/<病例目录> --out out/verdicts.csv`

### 场景 2：编码员勾掉误报后提交修正申请

逐条看差异、勾掉误报（出处取不到的条目勾选框禁用并说明原因）→ 点「提交修正申请」（未全部确认时按钮禁用并提示还有几条）→ 回执号回流台账并在界面可见；同一例重复提交只拿到同一回执号。
等价 CLI：提交后 `python -m settle_evidence replay --encounter-no <病例号>` 确认状态与回执。

### 场景 3：质控员复核一批差异

按规则筛出本月「主诊断相关」差异，逐条点开出处核对原文；需要外部说明时导出带依据、字典版本、确认人与回执号的审计记录交内审。
等价 CLI：`out/verdicts.csv` 可直接用 Excel 筛选；审计链按病例号回放（replay）。

### 场景 4：信息科新接一家院区，先做连通性自检

`python -m settle_evidence doctor` 按凭据组列出缺失项（EMR/HIS/字典/修正申请/模型网关），补齐 `.env` 后 `refresh` 拉字典版本物化到本地；哪一项不通显式报哪一项，不静默降级。

### 场景 5：病案室主任月底看批次质量通报

只读消费台账：待办/待确认/已提交三关键数值（托盘与状态栏同源），「同类差异此前被改成什么」按 规则+字段+值型 自动带出既往改法作参考（只参考、不预填、不代勾选）。

### 场景 6：语义判定降级时编码员怎么处理

模型不可达时顶部横幅常驻「语义判定已降级为待人工判读」（不静默隐藏）：R1–R12 硬校验结论照常可用，R13/R14 两条语义差异标「待人工判读」并保留已检索段落索引，状态不推进；模型恢复后重跑该例即可刷新结论。

## 输出样例

完整样例（竖切终端输出 / verdicts.csv 三行 / doctor / refresh / replay / 修正申请回执占位 / 金标准矩阵 / benchmark）见 [docs/examples.md](docs/examples.md)。速览：

```text
结论：共 3 条字段级差异
  · 差异 · 规则 R4 · 字段 出院诊断.主要诊断
    清单值：急性ST段抬高型心肌梗死 / 急性前壁心肌梗死
    依据：REC-EXAMPLE-CASE-0001 第 4 段 start_index=444 · 【出院记录】…
```

`basis_refs` 列每项含 `record_id` / `para_no` / `start_index` / `char_len` / `quote`，可直接定位回原文；回执号等敏感位一律占位标识，不编造真实住院号与批号。

## 概念 / 实测对照

### 视觉目标

视觉目标写在 `docs/concepts/visual-target.md`：以「病案纸质交班本」为参照——左列病例、中列取证步骤、右列差异表，三栏结构对齐交班本的「病人 / 情况 / 处理」；最显眼的一栏永远是差异表，因为编码员要看的就是差异；每条差异行的出处是「可点回原文」的那一下。配色以中性灰底 + 单一主色 + 四色语义色收敛，数字列等宽右对齐。本环境不具备图像生成能力，因此只保留结构化视觉目标卡，不放任何示意图。

### 实测证据

以下截图全部由 `python scripts/capture_screenshots.py` 在目标环境真跑采集（离屏真渲染，非设计稿、非示意图）；采集前置门禁：金标准夹具自检通过 + 金标准/引擎回归 98 条全绿（命令与时间戳见轮次日志 logs/task58-capture.log）。

![主屏满数据 1600×1000](docs/screenshots/main-full-data-1600x1000.png)

![主屏满数据 1280×800](docs/screenshots/main-full-data-1280x800.png)

![主屏满数据 1024×768](docs/screenshots/main-full-data-1024x768.png)

![空态：下一步行动入口](docs/screenshots/empty-state.png)

![错态：错误码 + 降级提示 + 重试](docs/screenshots/error-state.png)

![加载态：取证进度](docs/screenshots/loading-state.png)

![出处点开：原文段落高亮 start_index 区间](docs/screenshots/source-quote-highlight.png)

- **主屏满数据（三档宽度）**：case_001 真实取证后 3 条差异过出处强校验落库；差异表占最大视觉权重（一屏一个主角）；数值列右对齐 tabular-nums；提交按钮在可勾选条目全部确认前禁用并给出说明。
- **空态**：inbox 无病例，给「打开 inbox 目录」行动入口，不是空白壳。
- **错态**：真实失败路径（病例目录在取证前被移走）→ 错误码 + 降级提示（文案源 DEGRADE_MATRIX）+ 重试入口。
- **加载态**：取证链进度「第 N/M 步 · 工具」（与取证进度路径同一组件；截图以减少动效档渲染）。
- **出处高亮**：点出处计数列打开原文段落并高亮 start_index 区间——「点回原文」的那一下。

> **诚实标注**：左侧是结构化视觉目标，右侧是真实运行截图。目标描述最终成形态；当前实测覆盖桌面三视图主屏、空/错/加载三态、出处点回高亮与 1600/1280/1024 三档宽度，**差距在**：托盘常驻气泡与 inbox 实时监听未体现在静态截图（行为由 test_tray_and_cli 断言）；院内 EMR/HIS 视图/字典注册表/修正申请端点本轮未实连（正式协议 + 环境变量凭据位 + 失败路径已落地，验证用本地协议替身）；语义层在模型不可达时呈「待人工判读」降级形态。两侧必然有差距，不声称一致。

## 架构与数据流

```
投递目录 inbox/<case_no>/            院内只读接口              字典服务
  首页.xlsx                             EMR 分段接口             字典注册表
  收费明细.csv    ──┐                    HIS 只读视图              （只读）
  住院诊疗过程.txt ─┤                          │                     │
                     ▼                          ▼                     ▼
             ┌───────────────────────────────────────────────────────────┐
             │  取数适配层（目录投递 / EMR 接口 / HIS 视图 / 字典注册表）   │
             │  隔离各院差异，产出同一份内部结构 CaseBundle                 │
             └───────────────────────────┬───────────────────────────────┘
                                         ▼
                           ┌───────────────────────────┐
                           │  取证链运行时               │
                           │  结构化动作 → 只读工具       │
                           │  → observation 回填         │
                           │  → 下一步动作 → 取证结论     │
                           └───────────┬───────────────┘
                                       ▼
         ┌──────────────┐   ┌──────────────────┐   ┌────────────────────┐
         │ 确定性规则层   │   │ 语义判定（模型）   │   │ 出处强校验          │
         │ R1–R12       │   │ R13/R14          │   │ basis_refs 必须命中 │
         │ 12 条硬校验   │   │ 仅跨段落语义      │   │ 已检索段落+起点     │
         └──────┬───────┘   └────────┬─────────┘   └─────────┬──────────┘
                └────────────┬───────┘                         │
                             ▼                                 ▼
                   ┌───────────────────────┐        ┌──────────────────────┐
                   │ 字段级差异（schema 校验）│───────▶│ 人工确认门（逐条勾选）│
                   │ field/list/home/…     │        └─────────┬────────────┘
                   └───────────┬───────────┘                  │
                               ▼                              ▼
                      out/verdicts.csv            POST 修正申请（幂等键）
                      + 本地台账                   ──▶ 回执号回流台账
```

### 关键不变量

- **出处不成立即作废**：`basis_refs` 未命中已检索段落的 `record_id + para_no + start_index`，或引文不被原文支持，该条结论作废，不计入判定、不进提交集。
- **动作与终答互斥**：一次结构化输出要么是「下一步调哪个工具」，要么是「取证结论」，同时出现或都不出现都算不合约定，停在当前步报错。
- **确定性优先、拒判优先**：R1–R12 由规则判定；R13/R14 模型不可达时标「待人工判读」而不是硬给答案；状态不推进、不自动提交。
- **幂等键与时间无关**：`sha256(病例号 | 规则 | 字段 | 取值 | 字典版本)`，同键重投复用原回执号，不产生第二份申请。
- **失败不静默改数据**：取不到、缺字段、编码不对、模型不可达——各自显式报错或显式标注，不补默认值、不悄悄当成一致。
- **审计链只增不改**：结论 → 工具调用 → 段落出处 → 规则依据 → 字典版本 → 确认人 → 回执号逐级可回指，更正以新记录追加。

## 安全与合规边界

- 本产品**不做诊断、不给治疗建议、不代签**，只输出「清单与首页哪里对不上、依据在哪一段、该按哪个口径填」。
- 模型输出仅为**待确认的差异结论**：不改字段、不推进业务状态，必须经编码员逐条勾选并显式提交。
- 审计链只落段落 id、摘要、哈希与字典版本，**不落患者可识别原文**。
- 只读院内 EMR 文书与字典；只写病案系统的修正申请通道；**不改 EMR、不做 DRG 分组、不动 HIS 主流程**。

## 验收与自检

| 验收项 | 命令 | 期望结果 |
|--------|------|----------|
| 全部回归通过 | `python -m pytest tests/ -q` | 570+ 条全部通过，无失败 |
| 金标准夹具自检通过 | `python tools/gold_fixture.py` | 72 例、负样本 78%、夹具错误 0 条 |
| 确定性层达门槛 | `python tools/eval_gold.py --check-thresholds` | precision=1.0 / recall=1.0 / 拒判率 0.18（退出码 0） |
| 语义层达门槛 | `python tools/eval_gold.py --layer semantic` | precision=1.0 / recall=1.0 / 拒判 6/6 正确（最高危组 3 例单独报告） |
| 检索召回达口径 | `python tools/eval_retrieval.py` | Recall@3 / Recall@5 = 1.0（金标准支撑段落为真值） |
| 端到端竖切可复现 | `PYTHONPATH=src python -m settle_evidence run --case-dir tests/samples/case_001 --out out/verdicts.csv` | 退出码 0，产出 3 条带出处的差异（R4/R9/R10） |
| 出处能点回原文 | `python -m pytest tests/test_vertical_slice.py tests/test_basis_guard.py -q` | 出处切片与原文逐字相符，`start_index` 精确 |
| 脏数据不吞账 | `python -m pytest tests/test_vertical_slice.py -q` | 合并单元格、生僻字、脏行、超长字段四类断言全绿 |
| 四路取数一致 | `python -m pytest tests/conformance/test_conformance.py -q` | 同一源数据四路径产出逐字段相等，漂移 0 条 |
| 桌面程序可启动 | `python -m settle_evidence`（离屏 `QT_QPA_PLATFORM=offscreen` 可自动化） | 三视图 + 托盘首屏渲染，七态齐备 |
| UI 审计零错误 | `python ../cf_ui_ref.py --audit .` | 0 error（令牌/焦点态/emoji 清零；截图证据齐全） |
| 一键验证全绿 | `sh scripts/verify.sh` | 安装→回归→评测→竖切→产物路径，全绿退出 |

## 项目结构

完整逐行注释版（含审计链、状态机、代码级不变量落点）见
[docs/architecture.md](docs/architecture.md)。速览：

```
settlement-list-evidence/
├── README.md / qrcode.jpg / requirements.txt / pyproject.toml / .env.example / .gitignore
├── docs/          # concepts 视觉目标卡 · screenshots 实测截图 · cli/examples/architecture
│                  # · DESIGN/ui-stack 令牌与选型 · adapters 能力矩阵 · amendment-api 写入规范
│                  # · gold-annotation 标注协议 · eval-notes 评测口径
├── scripts/       # make_sample_case 样例 · verify.sh 一键验证 · capture_screenshots 截图
│                  # · fetch_public_datasets 公开数据 · gen_synthea 合成数据
├── tools/         # gold_fixture 夹具自检 · gold_offsets 偏移回填 · eval_gold 金标准评测
│                  # · eval_retrieval 检索评测 · benchmark 基线对比
├── src/settle_evidence/
│   ├── cli.py / config.py / reporting.py / __main__.py    # 入口 · 凭据位 · CSV 导出
│   ├── core/        # models 契约 · rules 规则表 · engine R1–R12 · schema 校验 · degrade 降级矩阵
│   ├── evidence/    # actions 动作解析 · tools 工具目录 · runtime 主循环 · middleware 钩子
│   │                # · splitter 切块 · retriever 检索 · basis_guard 出处强校验
│   │                # · semantic 语义内核 · semantic_rules 子内核
│   ├── adapters/    # contract 契约 · file_drop 目录投递 · emr_records EMR 接口
│   │                # · sql_view HIS 视图 · code_registry 字典注册表 · amendment 修正申请写入
│   ├── state/       # store 台账 · machine 五态机 · idempotency 幂等键 · submit 提交编排
│   │                # · ledger 回执与历史回填 · audit_chain 只增审计链
│   ├── dict/        # refresh 五段式刷新 · summary 确定性摘要 · diff 版本差分 · snapshot 版本快照
│   ├── model_gateway/ # client OpenAI-compatible · errors 错误分档 · audit 调用元数据
│   └── ui/          # theme 令牌 · main_window 三视图 · models 表格模型 · source_view 出处高亮
│                    # · wiring 取证编排 · workspace 接线 · tray 托盘 · desktop 装配入口
├── tests/           # gold 金标准 72 例 · samples 真实形态样例 · stress 压力集 · datasets 数据获取
│                    # · conformance 四路一致性 · protocol 网关替身 · test_*.py 各模块回归
└── reports/         # gold-matrix.* / retrieval-recall / benchmark（清理阶段保留）
```

## License

MIT

---

## 关注我们

欢迎扫码关注公众号，获取项目更新与交流加群：

![关注我们](qrcode.jpg)