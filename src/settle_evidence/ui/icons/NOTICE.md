# 图标资源来源与许可

本目录只放 **SVG 资源文件**，不引入任何界面库代码。

## 来源

Microsoft **Fluent System Icons**（<https://github.com/microsoft/fluentui-system-icons>），
MIT 许可，© Microsoft Corporation。本目录收录其中 12 个图标文件，
按产品语义重命名为逻辑名（注册表见 `src/settle_evidence/ui/theme.py` 的 `ICONS`）：

| 逻辑名 | 用途 |
|--------|------|
| `case-file` | 病例 / 病案首页 |
| `evidence-chain` | 取证链 |
| `diff-list` | 差异清单 |
| `source-quote` | 检索原文段落 |
| `dict-version` | 字典版本 |
| `verdict-pass` | 判定一致 |
| `verdict-diff` | 存在差异 |
| `pending-review` | 待人工判读 |
| `submit-request` | 提交修正申请 |
| `refresh-dict` | 刷新字典 |
| `audit-chain` | 审计链 |
| `copy-value` | 复制取值 |

## 着色约定

SVG 文件里的填色统一写作占位值 `#000000`，运行期由 `theme.icon_svg()`
替换成设计令牌里的色值（如 `color_text_primary`、`color_danger`）。
因此**图标颜色同样走令牌**，改主题不必重新导出图标。

## 许可文本

MIT License

Copyright (c) Microsoft Corporation

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
