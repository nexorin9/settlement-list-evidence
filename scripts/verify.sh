#!/usr/bin/env sh
# 结算清单填报取证系统 · 可复现验证脚本
#
# 安装依赖 → 跑全量回归 → 跑金标准评测（门槛：precision≥0.90 / recall≥0.85）
# → 跑检索评测 → 跑一条端到端竖切命令 → 打印产物路径。全绿才算通过。
#
# 用法：sh scripts/verify.sh   （Windows 可用 Git Bash / WSL；或逐条执行下列命令）
set -eu
cd "$(dirname "$0")/.."

# 解释器解析：PYTHON 环境变量 > python3 > python（Windows/WSL 混布环境可显式指定）。
PYTHON="${PYTHON:-$(command -v python3 || command -v python || true)}"
if [ -z "$PYTHON" ]; then
  echo "未找到 python 解释器：请先装 Python ≥ 3.10，或用 PYTHON=<解释器路径> 显式指定" >&2
  exit 127
fi
echo "解释器：$PYTHON"

echo "[1/5] 安装依赖"
"$PYTHON" -m pip install -r requirements.txt -q

echo "[2/5] 全量回归（pytest tests/）"
"$PYTHON" -m pytest tests/ -q

echo "[3/5] 金标准评测（混淆矩阵 + 三指标 + 门槛退出码）"
"$PYTHON" tools/eval_gold.py --check-thresholds

echo "[4/5] 检索评测（Recall@3/5）"
"$PYTHON" tools/eval_retrieval.py

echo "[5/5] 端到端竖切（case_001 → out/verdicts.csv）"
PYTHONPATH=src "$PYTHON" -m settle_evidence run --case-dir tests/samples/case_001 --out out/verdicts.csv

echo ""
echo "验证通过。产物："
echo "  out/verdicts.csv                 # 字段级差异（每条带出处与字典版本）"
echo "  reports/gold-matrix.json         # 混淆矩阵 + precision/recall/拒判率"
echo "  reports/gold-matrix.md           # 人读版矩阵"
echo "  reports/gold-errors.csv          # 错例明细（可点回 case_id）"
echo "  reports/retrieval-recall.json    # Recall@K + miss 归因"
