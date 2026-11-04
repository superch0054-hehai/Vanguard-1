#!/usr/bin/env bash
# td_stop.sh —— 停 TDengine（先 taosAdapter :6041，再 taosd :6030）
#
#   bash td_stop.sh
#
# 硬规矩（都是踩过才写下的）：
#   · **只按 pidfile + /proc/<pid>/cmdline 核对之后 `kill <pid>`**（判据与 td_start.sh 共用
#     td_common.sh）。绝不按进程名/命令行片段批量杀 —— 那会把启动它的 ssh 会话一起杀掉
#     （本项目踩过两次）。
#   · 先 **SIGTERM**，最多等 15 s。**不自动改用强制终止**：硬杀可能让元数据/落盘停在
#     半路；等不到就如实报"没停下来"并返回失败（退出码 1），请人看日志后决定。
#   · 可重复执行：没在跑就提示"没在跑"；pidfile 过期/缺失会先按 /proc 认领再停。
set -u

TD="${TD:-$HOME/tdengine}"
CFG="$TD/cfg"
LOG="$TD/log"
STOP_WAIT="${STOP_WAIT:-15}"   # SIGTERM 后最多等这么久（秒）

HERE=$(cd "$(dirname "$0")" && pwd)
[ -f "$HERE/td_common.sh" ] || { echo "❌ 找不到 $HERE/td_common.sh（起停脚本必须一起部署）" >&2; exit 1; }
# shellcheck source=td_common.sh
. "$HERE/td_common.sh"     # ← 端口号（TD_TAOSD_PORT / TD_ADAPTER_PORT）只在那里定义

[ -d "$TD/bin" ] || die "找不到 $TD/bin（TD=$TD）"

# 停一个：$1=名字 $2=配置 $3=端口
stop_one() {
  local n="$1" cfg="$2" port="$3"
  local pidfile="$LOG/$n.pid" rc=0 i=0

  find_live "$n" "$cfg" || rc=$?
  [ "$rc" = "2" ] && exit 1
  if [ "$rc" != "0" ]; then
    rm -f "$pidfile"
    if listening "$port"; then
      die "$n 没找到我们的进程（pidfile/核对都没命中），但端口 $port 仍在监听 —— 那不是我们的，别动它"
    fi
    echo "ℹ️  $n 没在跑（端口 $port 也空）"
    return 0
  fi

  echo "── 停 $n（pid $LIVE_PID）──"
  kill "$LIVE_PID" 2>/dev/null || die "kill $LIVE_PID 失败（权限？进程已成僵尸？）"
  while alive "$LIVE_PID" && [ "$i" -lt "$STOP_WAIT" ]; do
    sleep 1
    i=$((i + 1))
  done
  if alive "$LIVE_PID"; then
    echo "  ⚠️  $n 还在（pid $LIVE_PID），已等 ${STOP_WAIT}s。本脚本**不自动强制终止** ——" >&2
    echo "      硬杀可能让元数据/落盘停在半路；请先看 $LOG/ 下日志，再人工决定。" >&2
    exit 1
  fi
  rm -f "$pidfile"
  echo "✅ $n 已停（pid $LIVE_PID，${i}s）"

  if ! wait_port_free "$port" 5; then
    die "$n 进程没了，但端口 $port 还在监听 —— 有别的进程接手了，查一下"
  fi
}

echo "TDengine 安装目录：$TD"
# 先停 adapter（它依赖 taosd），再停 taosd
stop_one taosadapter "$CFG/taosadapter.toml" "$TD_ADAPTER_PORT"
stop_one taosd "$CFG" "$TD_TAOSD_PORT"
echo
echo "✅ TDengine 已停：$TD_TAOSD_PORT / $TD_ADAPTER_PORT 都不再监听"
echo "   起：bash $(dirname "$0")/td_start.sh"
