# 架构与目录结构（docs/architecture.md）

> README「项目结构」的完整逐行注释版 + 审计链/状态机说明。日常使用以 README 为准；
> 本文件供信息科对接与内审导出时查阅。

## 完整目录树（逐行注释）

```
settlement-list-evidence/
├── README.md                     # 面向医院用户的产品说明（≤350 行，细节外移本文件与 cli/examples）
├── qrcode.jpg                    # 公众号二维码（关注区块引用）
├── requirements.txt              # 运行与测试依赖（PySide6/httpx/openpyxl/PyYAML/pytest）
├── pyproject.toml                # 打包与 pytest 配置（src 布局；样式与图标随包发布）
├── .env.example                  # 凭据位清单（13 项），无真实值
├── .gitignore                    # 运行时产物与缓存的排除清单（data/out/logs/数据集大产物）
├── docs/
│   ├── concepts/visual-target.md # 结构化视觉目标卡（起始态/首个可用瞬间/成形态）
│   ├── screenshots/              # 真实运行截图（7 张，README 实测证据逐张引用）
│   ├── cli.md                    # CLI 子命令全参数 + 接口端点契约 + 配置 + 降级码
│   ├── examples.md               # 完整输出样例（终端/CSV/回执占位/矩阵/benchmark）
│   ├── DESIGN.md                 # 设计令牌语义表 + 控件七态映射 + 图标许可
│   ├── ui-stack.md               # UI 六项决策（渲染栈/组件/图标/动效/可视化/验收）
│   ├── adapters.md               # 四路取数能力矩阵（来源/协议/凭据/失败码/降级）+ 差异处置记录
│   ├── amendment-api.md          # 修正申请写入接口规范（请求/响应/幂等键/重试策略）
│   ├── gold-annotation.md        # 金标准标注协议（双人标注 + 第三人仲裁 + 扩写现状）
│   ├── eval-notes.md             # 评测口径、三指标数字、错例归因、压力集性能
│   └── architecture.md           # 本文件
├── scripts/
│   ├── make_sample_case.py       # 脱敏样例生成脚本（可重跑，产物可复现）
│   ├── verify.sh                 # 一键验证：装依赖→回归→评测→竖切→产物路径
│   ├── capture_screenshots.py    # 真实运行截图采集（离屏真渲染 + 前置门禁）
│   ├── fetch_public_datasets.py  # 公开数据集获取（完整性校验 + 断网降级 + 幂等）
│   └── gen_synthea.py            # 合成住院诊疗过程生成（≥500 例/≥5000 段，骨架参照公开编码标准）
├── tools/
│   ├── gold_fixture.py           # 金标准夹具加载与自检（字段完整性 + 出处偏移 + 隔离纪律）
│   ├── gold_offsets.py           # 夹具偏移回填辅助（按原文回填 start_index/char_len，不产结论）
│   ├── eval_gold.py              # 金标准评测（三指标 + 3×3 混淆矩阵 + 语义层 + 合并矩阵 + 门槛退出码）
│   ├── eval_retrieval.py         # 检索 Recall@K 评测（支撑段落为真值 + miss 三类归因）
│   └── benchmark.py              # 人工基线 vs 本产品（中位耗时 + 召回 + 基线来源标注）
├── src/settle_evidence/
│   ├── __main__.py               # `python -m settle_evidence` 入口
│   ├── cli.py                    # 运维排障通道：run / doctor / refresh / replay（共用适配层与编排层）
│   ├── config.py                 # 配置与凭据位装配（环境变量；缺项按组显式报；.env 本地模板）
│   ├── reporting.py              # 字段级差异导出 CSV（rule_basis 依据串 + basis_refs JSON）
│   ├── core/
│   │   ├── models.py             # CaseBundle / BasisRef / EvidenceVerdict / EvidenceStep 数据契约
│   │   ├── rules.py              # 规则表与依据登记（R1–R14 + 待确认清单 R15/P1–P4 + 自检）
│   │   ├── engine.py             # 确定性规则判定（R1–R12 三态 + decimal 容差 + 缺字段降级 + 字典次序）
│   │   ├── schema.py             # 结论结构校验与作废语义（StructuredOutputError）
│   │   └── degrade.py            # 拒判与降级矩阵（四类降级码 + 标签 + 提交集/状态语义 + ui_hint）
│   ├── evidence/
│   │   ├── actions.py            # 结构化动作解析（动作与终答互斥；失败带片段+位置报错）
│   │   ├── tools.py              # 只读工具目录与执行边界（检索/字典/收费/规则四类）
│   │   ├── runtime.py            # 取证链主循环（多步 + 多结论 + 步数上限 + _for_rule cause 绑定）
│   │   ├── middleware.py         # 前钩子（白名单/超时/段落上限）+ 后钩子（审计元数据/确认门）
│   │   ├── splitter.py           # 段落切块与起点索引（拼接逐字符对齐原文）
│   │   ├── retriever.py          # 关键词 + BM25 检索与出处回指（同义归并 + 显式空结果）
│   │   ├── basis_guard.py        # 出处强校验（三元组命中 + 越界/跨段 + 引文核验 + 作废留痕）
│   │   ├── semantic.py           # 语义判定内核（R13/R14 + 提示契约 + 拒判 + 模型不可达降级）
│   │   └── semantic_rules.py     # 语义规则化子内核（六类可枚举原则 + 规则优先合并）
│   ├── adapters/
│   │   ├── contract.py           # CaseBundle 契约与归一化（日期/性别/金额/权威键）
│   │   ├── file_drop.py          # 目录投递取数（xlsx 多表头/合并单元格 + GB18030 CSV + 文书切块）
│   │   ├── emr_records.py        # EMR 文书分段只读接口（Bearer + 分页 + 无段落降级标记）
│   │   ├── sql_view.py           # HIS 只读 SQL 视图（SELECT 校验 + 绑定参数 + YAML 映射可覆盖）
│   │   ├── sql_view_mapping.example.yaml  # 视图列映射示例（各院覆盖参照，随包发布）
│   │   ├── code_registry.py      # 字典注册表只读接口（domain 参数化 + keep_previous + 版本未知显式）
│   │   └── amendment.py          # 病案修正申请写入（幂等键 + 回执复用 + 409/5xx/4xx 分档）
│   ├── state/
│   │   ├── store.py              # SQLite 台账（病例/取证步骤/结论/台账/审计五表 + 事务）
│   │   ├── machine.py            # 五态机 + 合法迁移表 + 非法迁移拒绝记审计 + CAS 并发保护
│   │   ├── idempotency.py        # 幂等键 sha256(五字段) + 内容哈希双重判重
│   │   ├── submit.py             # 提交编排（确认门 + 失败分档映射 + 重投安全边界）
│   │   ├── ledger.py             # 回执回流 + 同类差异历史回填（只参考、不预填、不代勾选）
│   │   └── audit_chain.py        # 只增不改审计链（9 类事件 + 逐级回指 + replay 回放）
│   ├── dict/
│   │   ├── refresh.py            # 字典刷新五段式（拉取→校验→合并增补→规范化→原子物化 + 路径防护）
│   │   ├── summary.py            # 确定性摘要（条目数/首字母分布/版本/变更数/内容哈希）
│   │   ├── diff.py               # 版本差分四类 + 失效码清单 + 预筛（供取证链）
│   │   └── snapshot.py           # DictStore.lookup（引擎会员查询生产实现）+ 病例版本快照
│   ├── model_gateway/
│   │   ├── client.py             # OpenAI-compatible 客户端 + json_schema 结构化请求/响应 + 超时分离
│   │   ├── errors.py             # 错误码六类 + 异常层级 + 退避重试语义（5xx/429 ≤2 次）
│   │   └── audit.py              # 可审计调用元数据（prompt 哈希/段落 id/usage/耗时/request_id）
│   └── ui/
│       ├── theme.py              # 设计令牌真源（80 项）+ QSS 渲染 + 图标注册表 + 减少动效开关
│       ├── theme.qss             # QSS 模板（{{token}} 占位注入；19 类控件；七态伪类）
│       ├── icons/                # 12 个 MIT SVG 图标资源 + NOTICE.md 许可说明
│       ├── models.py             # 表格模型（VerdictTableModel 分页/tabular-nums/勾选列 + 视图工厂）
│       ├── main_window.py        # 三视图主屏 + 七态面板（加载/空/错）+ 状态栏三关键数值
│       ├── source_view.py        # 原文出处高亮对话框（start_index 区间 + 摘要行）
│       ├── wiring.py             # 取证编排层（GUI 与 CLI replay 单一出口；失败回退 + 降级审计）
│       ├── workspace.py          # 界面接线控制器（选择/取证/勾选/确认门/提交/toast/横幅）+ inbox 监听
│       ├── tray.py               # 托盘常驻（三关键数值 tooltip + 菜单信号 + 监听接线点）
│       └── desktop.py            # 桌面装配入口（build_desktop / run_desktop：主题→主窗→接线→托盘→监听）
├── tests/
│   ├── conftest.py               # 测试公共配置 + 金标准夹具加载（夹具错误不进判定）
│   ├── gold/                     # 人工标注金标准 72 例（确定性 50 + 语义 22；判定可证伪的唯一依据）
│   ├── gold/dicts/               # 金标准字典摘录（人工整理；会员查询/缺码次序用）
│   ├── samples/case_001/         # 脱敏真实形态样例（目录投递：多表头/合并单元格/GB18030/脏行）
│   ├── stress/                   # 压力集生成器 + README（只做鲁棒性与性能，不参与准确率）
│   ├── datasets/                 # 公开数据集与合成数据落点（大产物 gitignore；manifest 保留）
│   ├── conformance/              # 四路取数一致性（同源派生 + 全键比对 + 漂移报告 + 快照）
│   ├── protocol/openai_stub.py   # 模型网关协议替身（只进测试层；产品默认端点只读环境变量）
│   └── test_*.py                 # 各模块回归（引擎/取证链/中间件/降级/状态机/字典/网关/UI/评测/竖切）
└── reports/                      # 评测产物（gold-matrix.* / retrieval-recall / benchmark，清理阶段保留）
```

## 审计链（只增不改）

每条结论可逐级回指：**结论 → cause（哪次工具调用/哪个段落）→ 调用元数据
（model/prompt 哈希/段落 id/耗时/request_id）→ 段落出处（record_id + para_no +
start_index）→ 规则依据（文件 + 文号 + 条款）→ 字典版本（版本号 + 摘要哈希快照）→
确认人/时刻 → 回执号**。事件类型：CASE_CREATED / STATE_TRANSITION /
STATE_TRANSITION_REJECTED / EVIDENCE_STEP / VERDICT_PRODUCED / CONFIRM /
SUBMIT_ATTEMPT / RECEIPT_RETURNED / DEGRADE / TOOL_CALL_AUDIT / DICT_REFRESH /
DICT_SNAPSHOT_RECORDED / REPLAY / UNCONFIRM。任何更正以新记录追加，不覆盖旧记录；
`replay(store, encounter_no)` 按病例号回放整条链，供界面展示与内审导出。

## 状态机（五态）

待取证 → 取证中 → 待确认 → 已提交 / 已驳回。已提交、已驳回为终态；
已驳回是院内结论，原样记录不覆盖。非法迁移抛错并记审计；状态推进带版本号 CAS
（冲突报错而非覆盖）。提交失败分档：accepted→已提交 / rejected→已驳回 /
409→复用回执→已提交 / 5xx 与超时→「状态未知」（保持待确认，待人工核对）/
其余 4xx→「失败」（不重试）。**模型与降级路径一律不推进状态**。

## 关键不变量（代码级落点）

- 出处不成立即作废：`evidence/basis_guard.py`（三元组 + 引文核验）→ 作废条不落库不进提交集（`ui/wiring.py` 落库前过滤 + DEGRADE 审计）。
- 动作与终答互斥：`evidence/actions.py`（同现/皆无 → ActionParseError，停在当前步）。
- 确定性优先、拒判优先：`core/engine.py`（R1–R12 不依赖模型）+ `core/degrade.py`（四类降级不推进）+ `evidence/semantic.py`（模型不可达→待人工判读）。
- 幂等键与时间无关：`state/idempotency.py`（sha256 五字段固定序）+ `adapters/amendment.py`（409 复用回执、退避同键）。
- 失败不静默改数据：各适配层显式错误码 + `ui/wiring.py` 失败回退待取证 + 审计留痕。
- 审计链只增不改：`state/audit_chain.py`（无 update/delete 接口）。
