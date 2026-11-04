#!/usr/bin/env bash
# dh_service.sh —— 东华工作台（FastAPI，8095）的起停。独立于 service.sh（采集/平台）。
#   bash dh_service.sh start|stop|restart|status
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/donghua"
PIDFILE="$ROOT/runtime/run/dh.pid"
LOG="$ROOT/runtime/logs/donghua-service.log"
PORT="${DH_PORT:-8095}"
PYTHONPATH="$ROOT/vendor/dh_pkgs:$ROOT/app"
MPLCONFIGDIR="$ROOT/runtime/mplconfig"
OMP_NUM_THREADS=2
export PYTHONPATH MPLCONFIGDIR OMP_NUM_THREADS

die(){ echo "❌ $*" >&2; exit 1; }
pid_of(){ [ -f "$PIDFILE" ] && cat "$PIDFILE" 2>/dev/null; }
is_ours(){   # pid 活着，且 cmdline 里确实是 app/app.py（不按名字批量杀）
  local p="$1"
  [ -n "$p" ] && [ -r "/proc/$p/cmdline" ] || return 1
  tr '\0' ' ' < "/proc/$p/cmdline" | grep -q "app/app.py"
}

start(){
  local p; p=$(pid_of)
  if is_ours "$p"; then echo "  东华工作台已在跑（PID $p）"; return 0; fi
  [ -f "$APP/app/app.py" ] || die "缺 $APP/app/app.py"
  [ -d "$ROOT/vendor/dh_pkgs" ] || die "缺依赖目录 $ROOT/vendor/dh_pkgs（先跑 dh_setup.sh --install）"
  mkdir -p "$ROOT/runtime/run" "$ROOT/runtime/logs"
  # ★ setsid --fork：父进程立刻返回，SSH 会话不会被守护进程挂住
  ( cd "$APP" && setsid --fork nice -n 10 python3 app/app.py >> "$LOG" 2>&1 < /dev/null )
  # ★ setsid/nice 会再 fork 一层，$! 不是真正的 python —— 从进程表里取真正跑 app/app.py、
  #   且工作目录就是这个服务目录的那个 PID（pis 只读，不做批量杀）。
  local i p
  for i in $(seq 1 20); do
    p=$(ps -eo pid=,args= | awk '/[a]pp\/app.py/ {print $1; exit}')
    [ -n "$p" ] && [ "$(readlink -f "/proc/$p/cwd" 2>/dev/null)" = "$(readlink -f "$APP")" ] && break
    p=""
    sleep 0.5
  done
  [ -n "$p" ] && echo "$p" > "$PIDFILE"
  for i in $(seq 1 30); do
    if python3 - "$PORT" <<'PY'
import socket, sys
try:
    socket.create_connection(("127.0.0.1", int(sys.argv[1])), 0.5).close()
except OSError:
    raise SystemExit(1)
PY
    then echo "  ✅ 东华工作台已启动：http://0.0.0.0:$PORT（PID $(pid_of)）"; return 0; fi
    sleep 0.5
  done
  echo "  ⚠️ 8095 没起来，日志：$LOG"; tail -n 15 "$LOG" 2>/dev/null | sed 's/^/     /'
  return 1
}

stop(){
  local p; p=$(pid_of)
  if ! is_ours "$p"; then echo "  东华工作台没在跑"; rm -f "$PIDFILE"; return 0; fi
  kill "$p" 2>/dev/null || true
  local i
  for i in $(seq 1 30); do kill -0 "$p" 2>/dev/null || { rm -f "$PIDFILE"; echo "  ✅ 已停止（PID $p）"; return 0; }; sleep 0.5; done
  echo "  ⚠️ PID $p 15 秒内没退出 —— 不强制 kill，请看日志：$LOG" >&2
  return 1
}

status(){
  local p; p=$(pid_of)
  if is_ours "$p"; then echo "  东华工作台：运行中（PID $p，端口 $PORT）"; else echo "  东华工作台：未运行"; fi
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) status ;;
  *) echo "用法：bash dh_service.sh start|stop|restart|status" >&2; exit 2 ;;
esac
