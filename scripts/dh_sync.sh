#!/usr/bin/env bash
# dh_sync.sh —— 东华数据源同步包装（cron / 手动执行）。
# 自动 cd 到仓库根，调用本仓库 python 执行 app/dh_sync.py --once；
# 日志追加 runtime/logs/dh_sync.log；退出码透传；只调用本仓库 python 与配置。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

# 与 scripts/check.sh 相同的 python 探测：Windows 的 python3 常是 Store 别名。
if command -v python >/dev/null 2>&1 && python -c "import sys" >/dev/null 2>&1; then
  PY=python
elif command -v python3 >/dev/null 2>&1 && python3 -c "import sys" >/dev/null 2>&1; then
  PY=python3
else
  echo "❌ 找不到可用的 python/python3" >&2
  exit 2
fi

LOGS_DIR="${BATTERYLAB_LOGS_DIR:-$ROOT/runtime/logs}"
mkdir -p "$LOGS_DIR" || exit 1
LOG="$LOGS_DIR/dh_sync.log"

"$PY" "$ROOT/app/dh_sync.py" --once "$@" >> "$LOG" 2>&1
rc=$?
exit $rc
