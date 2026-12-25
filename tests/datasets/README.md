# tests/datasets/ — 数据获取产物（T56）

本目录只放**脚本生成的产物**，不放人工标注；**任何数字都不许用来声明准确率**
（与 `tests/stress/README.md` 同一纪律）。通过判定只认 `tests/gold/`。

| 子目录 | 内容 | 生成方式 | 入库 |
|---|---|---|---|
| `public/` | 公开数据集下载件 + `manifest.json`（逐候选显式状态） | `python scripts/fetch_public_datasets.py` | 产物不入库（.gitignore 排除，manifest 保留） |
| `synthea/` | 合成住院诊疗病例批（`cases.json` + `manifest.json`） | `python scripts/gen_synthea.py` | 产物不入库（.gitignore 排除，manifest 保留） |
| `cache/` | 本地缓存快照（断网降级用，院内预置） | 人工/运维预置 | 仅 README 入库 |

## 合成属性声明（gen_synthea 产物）

`synthea/cases.json` 是**结构化合成数据**：

- 由配置化合成生成器（无 Synthea 本体时）或 Synthea 本体（配置化调用时）产出；
- 病例号/流水号/编码条目均为合成占位——编码只保证医保版 6 位**位结构合法**
  （参照医保发〔2019〕55 号附件的公开编码结构，见
  `domain/dictionaries/医保编码规则_ICD与药品.md`），不保证与官方码表逐码一致；
- 文书为四段式模板（入院记录/病程记录/手术记录/出院记录）填充合成临床过程，
  脱敏「患者某，N岁」式；**不得在报告或界面中表述为来自真实医院**；
- 许可证：合成数据自产，无第三方许可；参照的编码骨架属国家医保局公开编码标准。

## 公开数据集声明（fetch 产物）

`public/manifest.json` 逐候选记录 `fetched / cached / skipped_existing / failed`
与完整性校验结果。下载件版权归各发布机关（规范性文件），仅用于内部研究与测试参照，
不商业再分发；候选源不可达时显式降级（「本次未获取新数据」），不静默、不空转。

## 规模阈值

`synthea/manifest.json` 的 `thresholds_met` 必须为真才算达标：**≥500 例就诊、
≥5000 段文书**。`tests/test_data_acquisition.py` 在产物缺失/不达标时显式 skip
（报「降级：未达规模」），不假绿。