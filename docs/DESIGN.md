# DESIGN.md · 结算清单填报取证系统 · 设计令牌与样式层

> 硬约束：`uis/UI_BASELINE.md`（令牌先行 / 一屏一个主角 / 七态齐备）。本文件与基线冲突时以基线为准。
> 令牌真源：`src/settle_evidence/ui/theme.py` 的 `TOKENS`；样式模板：`src/settle_evidence/ui/theme.qss`。
> 生成器初稿（只作对照基线，不参与运行时）：`design-system/default/{MASTER.md, tokens.css, tokens.json}`。

---

## 1. 令牌先行：为什么是「字典 + 模板」

QSS 不支持 CSS 变量（`var(--x)` 在 Qt 里无效），所以本项目用两步替代：

```
theme.py 的 TOKENS 字典  ──render_qss()──▶  theme.qss 模板里的双花括号占位符  ──▶  QApplication.setStyleSheet()
```

- **改色 / 改字号 / 改进距只改 `TOKENS`**：`theme.qss` 与业务代码里不出现裸色值、裸字号、裸像素值（`0` / `1px` / `100%` 除外）。
- 模板引用了**未登记**的令牌时，`render_qss()` 抛 `ThemeError` 并点名令牌——宁可启动失败，也不让样式表带着占位符上线。
- `render_qss()` 的输出是唯一进 `setStyleSheet()` 的东西；**不**把渲染结果落盘成第二个 `.qss` 文件，避免两份取值来源。

## 2. 生成器初稿的六处待修正项（已改写）

初稿由 `python3 ../cf_ui_ref.py --design-system -p "结算清单填报取证系统" --query "hospital data verification desktop workbench" --stack pyqt --out .` 生成（密度 7/10、动效 4/10）。按 `uis/UI_BASELINE.md` 逐条改写如下：

| # | 初稿的问题 | 改写后的做法 |
|---|---|---|
| 1 | 中性层是通用 SaaS 蓝灰：背景 `#F8FAFC`、正文 `#1E293B`、边框 `#E2E8F0`、弱面 `#E9EFF8` | 换成基线第四节的中性层：页面 `#F7F8F8`、卡片 `#FFFFFF`、分隔线 `#E3E7EA`、正文 `#1A1F24`、次要 `#5B6670`、占位 `#98A2AC`；另派生 `#EFF2F3`（悬停/斑马纹）与 `#C8D0D6`（强边框）两个填充色，不新增语义色 |
| 2 | 主色 `#2563EB` 与 secondary `#3B82F6` 都是蓝，主色与信息语义撞色 | 主色定为一个深青 `#0E5A6B`（机构识别色方向），把蓝让给语义 `info`——同一屏不出现两个蓝，主按钮与提示才分得开 |
| 3 | 语义色只有 destructive `#DC2626`，另加橙色 accent `#EA580C`，且 `on-accent` 是纯黑 `#000000` | 语义四色按基线取齐：danger `#B42318` / warning `#B54708` / success `#067647` / info `#175CD3`，各配浅底；取消 accent（基线明令语义色不超过 5 个），纯黑文字一律换成白字或主色 |
| 4 | 正文字体 Outfit / Work Sans，且带 `@import url(googleapis)` 联网加载 | 换中文系统栈 `PingFang SC → HarmonyOS Sans SC → Source Han Sans SC → Microsoft YaHei → Noto Sans CJK SC`，**去掉联网字体导入**（院内网出不去）；英数字回退 `system-ui / Segoe UI` |
| 5 | 间距 4/8/16/24/32/48/64（漏 12/20/40），且没有字号阶梯 | 间距按基线第三节改为 4/8/12/16/20/24/32/40；字号阶梯补齐 11/12/13/14/16/20/26/32，字重只留 400/500/600 |
| 6 | 缺 radius / shadow / duration / 焦点环宽度四组令牌 | 补齐：圆角 4/6/8/999、阴影三级、动效四档 120/180/240/320ms 与三条缓动、焦点环 `color_ring` + `size_focus_ring` 2px |

> 初稿文件保留在 `design-system/default/`，只作对照基线。

## 3. 令牌语义表

### 3.1 色彩

| 令牌 | 值 | 语义 | 用在哪 |
|------|----|------|--------|
| `color_page_bg` | `#F7F8F8` | 页面底 | 窗口背景、空白区 |
| `color_surface` | `#FFFFFF` | 卡片面 | 卡片、输入框、表格底 |
| `color_surface_subtle` | `#EFF2F3` | 次级面（派生） | 表头底、斑马纹、禁用底 |
| `color_surface_hover` | `#EDEFF0` | 悬停面（派生） | 表格行悬停、次按钮悬停 |
| `color_pressed_bg` | `#E3E7EA` | 按下面 | 按钮按下、拖拽把手 |
| `color_border` | `#E3E7EA` | 分隔线 | 1px 描边 |
| `color_border_strong` | `#C8D0D6` | 强边框（派生） | 输入框、按钮描边 |
| `color_text_primary` | `#1A1F24` | 主文字 | 正文、表格数字 |
| `color_text_secondary` | `#5B6670` | 次要文字 | 说明、时间、来源、状态栏 |
| `color_text_placeholder` | `#98A2AC` | 占位文字 | placeholder、禁用文字 |
| `color_text_on_primary` | `#FFFFFF` | 主色上的文字 | 主按钮文字 |
| `color_primary` | `#0E5A6B` | 主色 | 主按钮、选中态、焦点环、关键数字 |
| `color_primary_hover` / `_pressed` / `_subtle` | `#0B4A58` / `#083B47` / `#E7F0F1` | 主色三态 | 主按钮悬停 / 按下 / 选中行底 |
| `color_ring` | `#0E5A6B` | 焦点环 | 所有可交互元素的焦点可见态 |
| `color_danger` / `_hover` / `_subtle` | `#B42318` / `#8F1D14` / `#FEF3F2` | 危险 | 差异、违规、必须处理 |
| `color_warning` / `_subtle` | `#B54708` / `#FFFAEB` | 警告 | 待确认、临界、待人工判读 |
| `color_success` / `_subtle` | `#067647` / `#ECFDF3` | 成功 | 判定一致、已闭环 |
| `color_info` / `_subtle` | `#175CD3` / `#EFF8FF` | 信息 | 说明、字典版本、去向提示 |

**对比度抽检**（正文 4.5:1、焦点环与相邻色 3:1）：主色 `#0E5A6B` 上白字 7.8:1；danger 6.6:1、warning 5.4:1、success 5.7:1、info 6.0:1——均达标。语义色一律**配文字或图标**，颜色不单独承载含义（WCAG 1.4.1）。

### 3.2 间距 / 字号 / 圆角 / 阴影 / 动效 / 尺寸

| 组 | 令牌 | 值 |
|----|------|-----|
| 间距（4 基数，8 主格） | `space_1 … space_10` | 4 / 8 / 12 / 16 / 20 / 24 / 32 / 40 px |
| 字号阶梯 | `font_size_2xs … font_size_3xl` | 11 / 12 / 13 / 14 / 16 / 20 / 26 / 32 px |
| 字重 | `font_weight_regular / medium / semibold` | 400 / 500 / 600（不用 700 以上，中文会糊） |
| 行高 | `line_height_heading / body / table / number` | 1.25 / 1.5 / 1.35 / 1.1 |
| 圆角 | `radius_sm / md / lg / full` | 4 / 6 / 8 / 999 px（按钮 6px，见基线第五节） |
| 阴影 | `shadow_1 / 2 / 3` | `0 1px 2px` / `0 2px 8px` / `0 8px 24px`，均为 `rgba(16,24,40,…)` |
| 动效 | `duration_1 … duration_4` | 120 / 180 / 240 / 320 ms |
| 缓动 | `easing_enter / exit / standard` | `cubic-bezier(.2,.8,.2,1)` / `cubic-bezier(.4,0,1,1)` / `ease-in-out` |
| 尺寸 | `size_control_height_*`、`size_row_height*`、`size_header_height`、`size_sidebar_width`、`size_icon_*`、`size_checkbox`、`size_scrollbar_thin`、`size_hairline`、`size_focus_ring` | 28/32/36、36/32/44、40、240、16/20/24、16、8、1px、2px |

> **QSS 不支持 `box-shadow`**：阴影令牌供代码侧 `QGraphicsDropShadowEffect` 使用；样式表里靠 1px hairline + 轻底色分层，不靠大色块与重阴影。

## 4. 控件状态映射

每个可交互控件都覆盖四态；加载态、空态、错态由视觉骨架任务（T4）在具体控件上落地，规则在此定死：

| 状态 | 触发 | 视觉规则 | 令牌 |
|------|------|----------|------|
| 默认 | 常态 | 白底 + 1px 强边框描边，正文色 | `color_surface` / `color_border_strong` |
| 悬停 | 鼠标落在控件上 | 底色转浅灰，描边转主色 | `color_surface_hover` / `color_primary` |
| 按下 | 鼠标按住 | 底色转分隔线色；主按钮再收一档 | `color_pressed_bg` / `color_primary_pressed` |
| 焦点可见 | 键盘 Tab 到位 | 2px 主色焦点环，**不得**用 `outline:none` 顶掉 | `color_ring` / `size_focus_ring` |
| 禁用 | 不可操作 | 浅底 + 占位文字色 + 无悬停反馈 | `color_surface_subtle` / `color_text_placeholder` |
| 加载 | 取证链在跑 | 状态栏 `QProgressBar` + 步骤文本（>2s 给进度条，>10s 给分步日志） | `color_primary` 块 |
| 空 / 错 | 无待办 / 取数失败 | 空态给下一步动作文案；错态给错误码与降级说明，三类错误（模型不可达 / EMR 取不到段落 / 字典缺条目）各一句 | `color_text_secondary` / `color_danger` |

**一屏一个主角**：每个视图只保留一个 `variant="primary"` 按钮（病例列表 = 开始取证；取证链 = 确认并提交；差异表 = 点开出处），第二个同权重按钮一律降级。

## 5. 图标资源来源与许可

- 来源：**Microsoft Fluent System Icons（MIT，© Microsoft Corporation）**，**只取 SVG 资源文件**。
- 本项目**不引入**任何界面库代码（参考库中那套 Python 界面库是 GPL-3.0，只能看结构与视觉；本项目只取其中的 MIT 授权图标资源文件）。许可说明见 `src/settle_evidence/ui/icons/NOTICE.md`。
- 注册表：`theme.py` 的 `ICONS`（逻辑名 → 文件名），共 12 个：病例 / 取证链 / 差异清单 / 检索出处 / 字典版本 / 判定一致 / 存在差异 / 待人工判读 / 提交申请 / 刷新字典 / 审计链 / 复制取值。
- **着色走令牌**：SVG 内填色统一写占位值，运行期由 `theme.icon_svg()` 替换成令牌色值（`color_text_primary` / `color_danger` 等），改主题不必重新导出图标。
- **禁用项**：emoji 一律不作图标（这是「像 demo」的最强信号）；不用 PNG 缩放；不用 Qt 内置方块图标。`theme.tinted_icon()` 走 `QSvgRenderer` 渲染透明底位图。

## 6. 动效：只此三处落点

| 落点 | 令牌 | 表现 | 实现 |
|------|------|------|------|
| ① 按钮按下 | `duration_1`（120ms） | 位移 1px + 阴影收紧 | `QPropertyAnimation`，位移 ≤ 24px |
| ② 面板 / 抽屉 / 提示进出 | `duration_2`（180ms）/ `duration_3`（240ms） | 透明度 0→1 + 轻微位移 | `QPropertyAnimation` |
| ③ 视图切换（病例列表 ↔ 取证链 ↔ 差异表） | `duration_4`（320ms） | 淡入淡出，不位移 | `QPropertyAnimation` |

其余一律静态：无限循环装饰动效、用动效掩盖加载慢、给每个元素加动效，全部禁止。

### 减少动效开关（`prefers-reduced-motion` 的 Qt 等价物）

Qt 没有 CSS 的 `@media (prefers-reduced-motion: reduce)` 媒体查询，因此本产品用开关代替：

- 开关来源：环境变量 `UI_REDUCED_MOTION` 或 `QT_REDUCED_MOTION`（取值 `1/true/on/yes/reduce`），**默认跟随系统**。
- 生效方式：`theme.tokens(reduced_motion=True)` 把 `duration_1…duration_4` 全部置 `0ms`；`theme.motion_duration()` 统一返回 0，业务代码**不写死时长**。
- 等价降级：**取消位移，只保留透明度变化**（Qt 侧 `QPropertyAnimation.setDuration(0)`，`easing_enter` 退化为瞬时），不删状态反馈本身——加载态、焦点态、空错态在降级模式下照常出现。

## 7. 自检

```bash
# 令牌层单测（23 条）
python3 -m pytest tests/test_theme_tokens.py -q

# 裸色值 / 裸字号 / emoji 全项目扫描（令牌文件之外必须为 0）
grep -rn --include='*.py' -E '#[0-9a-fA-F]{6}\b' src/ | grep -v 'ui/theme.py'
grep -rn --include='*.qss' -E '#[0-9a-fA-F]{6}\b' src/ | grep -v 'ui/theme.qss'

# 界面体检（error 清零；截图项在视觉骨架与截图任务完成后才满足）
python3 ../cf_ui_ref.py --audit .
```

> 当前体检结果：`1 error / 0 warn`，唯一 error 是 `NO_VISUAL_EVIDENCE`
> （`docs/screenshots/` 实测截图 0 张，要求 ≥2）。令牌、样式表、焦点态、emoji 三项本轮已清零；
> 实测截图由截图任务（T58）采集真实运行画面补齐，**不用设计稿或概念图顶替**。

## 8. 已知边界

- **深色模式**：基线要求深浅两套独立令牌。本轮只落浅色一套，深色令牌与第二套 QSS 排在视觉骨架任务（T4）一并给出，不靠反相实现。
- **加载 / 空 / 错三态**：令牌与状态规则已定，具体控件渲染由 T4 视觉骨架落地。
- **表格分页与虚拟滚动**：行高、粘性表头、数值右对齐 + 等宽数字（`theme.apply_tabular_nums()`，等价 `font-variant-numeric: tabular-nums`）已入令牌；分页由 T4 的 `QAbstractTableModel` 实现。
