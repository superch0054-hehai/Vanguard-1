#!/usr/bin/env bash
# td_start.sh —— 以**用户态**启动 TDengine（taosd :6030 → taosAdapter :6041）
#
#   bash td_start.sh                 # 用默认 ~/tdengine
#   TD=/别的/路径 bash td_start.sh   # 换一份安装目录（不常改）
#
# 规矩（与本项目既有服务一致）：
#   · 全部落在 ~/tdengine/ 下；不跑 install.sh、不加 systemd、不改任何系统文件；
#   · 可重复执行：已在跑就只提示"已在跑"，不重复起第二个；
#   · pidfile 写在 $TD/log/<名字>.pid；进程判据与 td_stop.sh **共用** td_common.sh
#     （exe + `-c 我们这份配置` 双重核对）；
#   · 起不来要**大声报错**（打印 stdout 尾部 + 端口/pid 状态，退出码 1），
#     不许"看着起来了"就报成功。
set -u

TD="${TD:-$HOME/tdengine}"
CFG="$TD/cfg"
LOG="$TD/log"
TD_TAOSD_PORT=6030
TD_ADAPTER_PORT=6041
WAIT_TAOSD="${WAIT_TAOSD:-30}"        # 等 6030 监听，最多 30 s
WAIT_ADAPTER="${WAIT_ADAPTER:-20}"    # 等 6041 监听
WAIT_LIVENESS="${WAIT_LIVENESS:-10}"  # 起进程后，按 /proc 把真 pid 认回来，最多 10 s
TDENV="$HOME/batterylab/td.env"       # 口令文件（chmod 600，不进 git）

HERE=$(cd "$(dirname "$0")" && pwd)
[ -f "$HERE/td_common.sh" ] || { echo "❌ 找不到 $HERE/td_common.sh（起停脚本必须一起部署）" >&2; exit 1; }
# shellcheck source=td_common.sh
. "$HERE/td_common.sh"

[ -x "$TD/bin/taosd" ] || die "找不到可执行的 $TD/bin/taosd（TD=$TD）"
[ -x "$TD/bin/taosadapter" ] || die "找不到可执行的 $TD/bin/taosadapter（TD=$TD）"
[ -f "$CFG/taos.cfg" ] || die "找不到 $CFG/taos.cfg（用户态运行必须 -c 指向它；默认配置在 /etc/taos 需要 root）"
[ -f "$CFG/taosadapter.toml" ] || die "找不到 $CFG/taosadapter.toml"
mkdir -p "$TD/data" "$LOG" || die "建不了目录（$TD/data、$LOG）"

# 起一个守护进程：$1=名字 $2=配置 $3=端口 $4=端口等待上限
launch_one() {
  local n="$1" cfg="$2" port="$3" limit="$4"
  local pidfile="$LOG/$n.pid" out="$LOG/$n.stdout" i=0 rc=0

  find_live "$n" "$cfg" || rc=$?
  [ "$rc" = "2" ] && exit 1
  if [ "$rc" = "0" ]; then
    echo "$LIVE_PID" > "$pidfile"      # pidfile 缺失/过期时补记：stop 只信 pidfile + 核对
    echo "✅ $n 已在跑（pid $LIVE_PID，端口 $port）—— 不重复启动"
    return 0
  fi
  if listening "$port"; then
    die "端口 $port 已被别的进程占用，但 /proc 里找不到我们这份 $n（$TD/bin/$n）—— 先查清楚，本脚本不抢端口"
  fi

  echo "── 起 $n ──（配置 $cfg）"
  # setsid：新会话、脱离 ssh 会话（断开不带走）；nohup + </dev/null 保证后台且不写终端。
  # ★ setsid 会 fork，`$!` 不一定是最终进程 ⇒ 下面按"同一套判据"从 /proc 里把真 pid 认回来。
  setsid env LD_LIBRARY_PATH="$TD/lib:$TD/driver" nohup "$TD/bin/$n" -c "$cfg" \
    > "$out" 2>&1 < /dev/null &
  i=0
  while [ "$i" -lt "$WAIT_LIVENESS" ]; do
    find_live "$n" "$cfg" || rc=$?
    [ "$rc" = "2" ] && exit 1
    [ "$rc" = "0" ] && break
    sleep 1
    i=$((i + 1))
  done
  if [ -z "$LIVE_PID" ]; then
    echo "---- $out 尾部 ----" >&2
    tail -20 "$out" >&2 2>/dev/null
    die "$n 起不来：${WAIT_LIVENESS}s 内 /proc 里没有它（看上面 stdout 尾部）"
  fi
  echo "$LIVE_PID" > "$pidfile"
  say "pid $LIVE_PID（pidfile: $pidfile）"

  if ! wait_port "$port" "$limit" "$n 的 $port"; then
    echo "---- $out 尾部 ----" >&2
    tail -20 "$out" >&2 2>/dev/null
    die "$n 进程在（pid $LIVE_PID），但 ${limit}s 内端口 $port 没监听 —— 失败，不当成功"
  fi
  echo "✅ $n 就绪：$port 已监听（pid $LIVE_PID）"
}

# 收尾冒烟：端口开着但查不了（口令/内部错）等于没起好。没有 td.env 就明说跳过，不去猜口令。
smoke_rest() {
  local pw resp ver
  if [ ! -f "$TDENV" ]; then
    echo "ℹ️  没有 $TDENV，跳过 REST 冒烟（起停本身已完成）"
    return 0
  fi
  pw=$(sed -n 's/^TD_PW=//p' "$TDENV" | head -1 | tr -d '\r')
  [ -n "$pw" ] || die "$TDENV 里没有 TD_PW=… —— 不去猜口令"
  resp=$(curl -s --max-time 10 -u "root:$pw" -d "SELECT SERVER_VERSION()" \
    "http://127.0.0.1:$TD_ADAPTER_PORT/rest/sql" 2>/dev/null) || true
  case "$resp" in
    *'"code":0'*) ;;
    *) die "6041 在监听，但 REST 查不了（口令不对或 adapter 内部出错）：${resp:-无返回}（看 $LOG/taosadapter.stdout）" ;;
  esac
  ver=$(printf '%s' "$resp" | sed -n 's/.*"data":\[\["\([^"]*\)"\].*/\1/p' | head -1)
  echo "✅ REST 冒烟通过：SERVER_VERSION = ${ver:-?}"
}

echo "TDengine 安装目录：$TD"
launch_one taosd "$CFG" "$TD_TAOSD_PORT" "$WAIT_TAOSD"
launch_one taosadapter "$CFG/taosadapter.toml" "$TD_ADAPTER_PORT" "$WAIT_ADAPTER"
smoke_rest
echo
echo "✅ TDengine 就绪：taosd :$TD_TAOSD_PORT、taosAdapter :$TD_ADAPTER_PORT"
echo "   停：bash $(dirname "$0")/td_stop.sh"
