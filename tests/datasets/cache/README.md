# tests/datasets/cache/ — 本地缓存快照（断网降级用）

本目录预置公开数据集的本地缓存快照，供 `scripts/fetch_public_datasets.py`
在断网/候选源不可达时降级使用（manifest 显式标注「本次未获取新数据」）。

布局：`cache/<候选源 id>/<filename>`，与候选源常量里的 `id` / `filename` 对应
（见脚本 `CANDIDATE_SOURCES`）。本目录默认不预置任何文件——院内环境需要离线
运行时，由运维把已校验通过的下载件拷贝到对应子目录。