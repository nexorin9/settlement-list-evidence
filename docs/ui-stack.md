# UI 技术选型 · 结算清单填报取证系统

> **硬约束**：`uis/UI_BASELINE.md`（本文件与其冲突时以基线为准）
> **选型包**：`python3 cf_ui_ref.py --brief "病案室编码岗桌面常驻工具：住院结算清单与病案首页口径互证、病历原文取证、字典版本差分" --stack pyqt --out .` → `docs/ui-brief.md`
> **设计系统**：`python3 cf_ui_ref.py --design-system -p "结算清单填报取证系统" --query "hospital coding desktop workbench audit evidence chain" --stack pyqt --out <round>` → `design-system/default/{MASTER.md, tokens.css, tokens.json}` + `docs/DESIGN.md`
> **交付形态（编排层锁定）**：桌面常驻小工具（窗口 + 托盘），现场岗位不开终端，关键数值当场可见

---

## 0. 一句话选型

**PySide6 桌面常驻程序（主窗口 + 系统托盘）+ 原生控件 + 自建 QSS 令牌层 + Fluent System Icons（SVG）+ `QTableView` 表格为主界面。**

---

## 1. 渲染栈

| 项 | 决策 |
|---|---|
| **栈** | **PySide6**（Python 3.11+，与源仓库 `detected_languages` 一致） |
| **形态** | 主窗口（病例列表 / 取证链 / 差异表 三视图切换）+ 系统托盘常驻；托盘显示三个关键数值：**待确认条数 / 已提交回执数 / 模型可用性** |
| **为什么是 Qt 而不是本地 Web 工作台** | ① `GITHUB_SEED.md`「本轮交付形态」硬锁为桌面常驻小工具，Web 方案要额外起常驻本地服务、占端口，与形态相悖，还多一层进程与端口运维；② 本产品**必须与本地文件系统深度交互**——病案室导出目录 `inbox/<case_no>/` 的多表头 `xlsx`（合并单元格）、GB18030 `csv`（生僻字）、以及本地字典快照目录 `data/dict/` 的**原子写入 + 符号链接防护**（继承源 `model_profiles/cli.py` 的 `_ensure_safe_output_path` / `_write_profiles_file` 语义），符合基线第八节「Qt 只在必须与本地文件系统深度交互时才选」的例外条件 |
| **不做的** | 不做对外 HTTP 服务面、不做账号体系、不做 Web 控制台 |
| **运行形态** | 桌面常驻进程；启动即监听 `inbox/<case_no>/` 目录投递，新病例自动进待办；取数与模型调用在后台线程跑，UI 线程只更新状态（`QAbstractTableModel` 增量刷新） |

## 2. 组件与样式方案

| 项 | 决策 |
|---|---|
| **组件** | **原生 Qt 控件 + 自建令牌层**。**不引重型 UI 框架**——它们的默认皮肤恰恰是「像 demo」的来源 |
| **令牌文件** | **`theme.qss`**（模板 + 启动注入占位符）与 **`theme.py`**（令牌字典 → 生成 QSS）。QSS 不支持 CSS 变量，采用「模板文件 + `{{token}}` 占位符 + 启动时注入」的写法，**QSS 内不出现散落硬编码色值** |
| **基线第八节 7 条承诺** | ① `theme.qss` 覆盖 **≥10 类控件**：`QPushButton` / `QLineEdit` / `QComboBox` / `QTableView` / `QHeaderView` / `QTabBar` / `QScrollBar` / `QToolTip` / `QCheckBox` / `QProgressBar`（另含 `QMainWindow` / `QSplitter` / `QStatusBar` / `QMenu`）；② QSS 变量化；③ 表格用 `QTableView` + `QAbstractTableModel`，**不用 `QTableWidget`**；④ 图标用 SVG；⑤ 高 DPI 保持 Qt6 默认开启，窗口尺寸走布局管理不写死像素；⑥ 深浅两套 `QPalette` 跟随系统（两套 QSS）；⑦ 动效用 `QPropertyAnimation`，时长与令牌对齐 |
| **一屏一个主角** | 三视图各自只有一个主角：① 病例列表 → 「开始取证」；② 取证链 → 「确认并提交修正申请」；③ 差异表 → 「点开出处」。**每屏只有一个主按钮**，同权重的第二个一律降级为次按钮 |
| **七态齐备** | 默认 / 悬停 / 按下 / 焦点可见 / 禁用 / 加载 / 空与错，**每个交互元素**都要有；焦点环用 `:focus-visible` 等价的 `QStyle` 焦点策略 + 令牌 `--color-ring`，**不准 `outline: none` 式地去掉焦点** |

## 3. 图标与字体

| 项 | 决策 |
|---|---|
| **图标库** | **Fluent System Icons（MIT）的 SVG**。从 `uis/pyqt-fluent-widgets/qfluentwidgets/_rc/images/icons/` **只取图标资源**，**不引入该库的 GPL-3.0 代码**（许可在 `spec.md` → `## 开源对照` 注明）。图标尺寸跟字号走（14 / 16 / 20），与文字并排留 4px |
| **禁止** | **emoji 一律不作图标**（这是「像 demo」的最强信号）；不用 PNG 缩放；不用 Qt 内置方块图标 |
| **中文字体栈** | `PingFang SC → HarmonyOS Sans SC → Source Han Sans SC → Microsoft YaHei`（`QFontDatabase` 依序探测，取第一个可用）；**不联网加载中文字体**（院内网通常出不去）；英文字体回退 `system-ui / Segoe UI` |
| **数字对齐** | 所有表格数值列、金额、计数启用 `tabular-nums`：`QFont.setFeature(QFont.Tag("tnum"), 1)`（Qt 6.7+）；不可用时回退等宽数字字体 |
| **字号阶梯** | 11 / 12 / 13 / 14 / 16 / 20 / 26 / 32（基线第二节，正文 14px 起步，正文不小于 12px）；字重只用 400 / 500 / 600 |

## 4. 动效

| 档位 | 时长 | 用在哪（**只此四处，其余静态**） |
|---|---|---|
| `--dur-1` | 120ms | 按钮按下位移 1px + 阴影收紧 |
| `--dur-2` | 180ms | 行悬停背景、tooltip 出现、差异行展开 |
| `--dur-3` | 240ms | 取证链面板进出、抽屉展开 |
| `--dur-4` | 320ms | 视图切换（病例列表 ↔ 取证链 ↔ 差异表） |

- **缓动**：入场 `cubic-bezier(.2,.8,.2,1)`，出场 `cubic-bezier(.4,0,1,1)`，位移 `ease-in-out`；位移幅度 ≤ 24px，且配透明度变化。
- **降级**：`prefers-reduced-motion` 的 Qt 对应物：提供「减少动效」开关，**默认跟随系统**（读 `QT_REDUCED_MOTION` / `UI_REDUCED_MOTION`）。降级后所有时长置 0、位移取消、只保留透明度；`QPropertyAnimation.setDuration(0)` 由令牌层统一控制，**业务代码不写死时长**。
- **禁止**：无限循环装饰动效、用动效掩盖加载慢、每个元素都加动效、动 `width/height/top/left`（只动 `transform` 等价属性与 `opacity` 等价属性）。
- **进度**：取证链单次运行常超过 400ms → 状态栏 `QProgressBar` + 分步日志（超过 2s 给进度条，超过 10s 给分步日志）；**不用动效假装在忙**。

## 5. 数据可视化

| 项 | 决策 |
|---|---|
| **表格（主界面）** | `QTableView` + `QAbstractTableModel`。粘性表头（`QHeaderView` 固定）、行悬停高亮、选中态与悬停态可区分、数值列右对齐 + `tabular-nums`、长文本截断加 `QToolTip`、**空态给文案与下一步动作**（不给空白页）、**>200 行分页**（`QAbstractTableModel` 分页 + `fetchMore`） |
| **图表** | `QChart`（Qt 自带）。只画两张：**版本差异分布条形图**、**判定结果分布**。一张图只表达一个结论，**标题写结论**（例：「本月 37 例中有 12 例主诊断与首页口径不同」而不是「主诊断差异趋势」）；颜色不单独承载含义（配图例 + 文字标签） |
| **色彩** | 语义四色**专用不挪用**：danger `#B42318`（违规 / 失败 / 必须处理）、warning `#B54708`（待确认 / 临界）、success `#067647`（通过 / 已闭环）、info `#175CD3`（提示 / 说明）。中性色：页面背景 `#F7F8F8`、卡片 `#FFFFFF`、分隔线 `#E3E7EA`、主文字 `#1A1F24`、次文字 `#5B6670`、占位 `#98A2AC`。主色一个（机构识别色，深青或深蓝），只用于主按钮 / 选中态 / 关键数据 |
| **空态文案** | 「还没有待检病例。把病案室导出的目录放到 `inbox/`，或点『选择目录』指定」+ 一个主动作按钮 |
| **错态文案** | 三类独立文案：**模型不可达**（硬校验结论照常出，取证结论标「待人工判读」，按钮降级但不清空既有结果）、**EMR 取不到段落**（该条结论降级为「无法取证」，给出接口与病例号）、**字典缺条目**（标注「字典版本 X 无此码」，**不判违规**） |
| **空数据 / 加载骨架 / 精度说明 / 导出** | 四项齐备（基线第七节） |

## 6. 视觉验收方式

| 项 | 决策 |
|---|---|
| **截图工具** | `QWidget.grab()` 落 PNG（跨平台可复现，不依赖外部截图工具）；产物落 `docs/screenshots/` |
| **尺寸清单** | 1440×900 / 1280×800 / 1024×768 / 768×1024（四档窗口尺寸，验证不塌） |
| **必备状态截图** | **空态**（未选病例）、**错态**（模型不可达横幅 + 降级提示）、**加载态**（取证链进行中 + 分步日志 + 进度条）、**满数据态**（差异表满数据 + 悬停 + 焦点态）、另加 **托盘图标态** 与 **深色模式**各一档 |
| **截图纪律** | 必须在目标环境**真跑出来**（`python -m <pkg>` 起应用后抓），**禁止用设计稿 / 概念图冒充实测截图**；截图前金标准回归必须全绿 |
| **对比度抽检** | 正文与按钮文字 ≥ 4.5:1；焦点环与相邻色 ≥ 3:1 |
| **机检** | `python3 cf_ui_ref.py --audit <项目目录>` → 0 error（令牌先行、无裸色值、无 emoji 图标、焦点态可见） |

---

## 7. 自动生成令牌的**待修正项**（Phase 3 令牌任务必须改写）

`design-system/default/tokens.css` 为生成器初稿，**不得直接使用**。按 `uis/UI_BASELINE.md` 至少改写以下六处：

| 令牌 | 生成初稿 | 应改为 | 理由 |
|---|---|---|---|
| `--font-body` | `"Playfair Display", serif` | 中文系统栈 `PingFang SC / HarmonyOS Sans SC / Source Han Sans SC / Microsoft YaHei` | 衬线体 + 英文优先字体不适合中文医院工具；基线明确「不引入需联网加载的中文字体」 |
| `--font-heading` | `Inter, sans-serif` | 同中文系统栈 + `system-ui` 回退 | 同上 |
| `--color-destructive` | `#DC2626` | `#B42318` | 基线语义四色取值；另需补 `warning #B54708` / `success #067647` / `info #175CD3` 三色 |
| `--color-background` | `#F8FAFC` | `#F7F8F8` | 基线页面底色（比纯白柔和，长时间看不刺眼） |
| `--color-foreground` | `#0F172A` | `#1A1F24` | 基线主文字（不用纯黑）；`--color-muted-foreground` → `#5B6670`、占位 → `#98A2AC`、分隔线 → `#E3E7EA` |
| 缺失组 | 无 | **补齐 `radius / shadow / duration / ring` 四组令牌** | 基线「令牌先行」：圆角 6px（按钮 32/36/44 三档）、阴影仅一处 hairline + 轻阴影、四档时长 120/180/240/320ms、焦点环 2px + offset 2px |

> **令牌落点**：本项目是 Qt，令牌真源是 `theme.py`（字典）+ `theme.qss`（注入产物），`design-system/default/tokens.css` 作为**设计意图留档**与对照基线，Phase 3 令牌任务须把两者对齐并产出 `docs/DESIGN.md`。
