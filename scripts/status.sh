#!/usr/bin/env bash
# status.sh —— 一眼看当前边端状态（约 12 行），不刷服务日志。
# 本地/盒子通用；盒子上没有 .git 时 commit 显示 "-"。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1

ver="$(cat VERSION 2>/dev/null || echo unknown)"
commit="$(git -C "$ROOT" describe --tags --always --dirty 2>/dev/null || echo -)"
echo "版本: $ver  (git $commit)"

pid_of() { [ -f "$1" ] && cat "$1" 2>/dev/null; }
alive() { local p="$1"; [ -n "$p" ] && kill -0 "$p" 2>/dev/null; }

for name in collector console dh; do
  case "$name" in
    collector) label="采集"; pidfile="runtime/run/collector.pid" ;;
    console)   label="控制台"; pidfile="runtime/run/console.pid" ;;
    dh)        label="东华"; pidfile="runtime/run/dh.pid" ;;
  esac
  p="$(pid_of "$pidfile")"
  if alive "$p"; then echo "$label: OK (pid $p)"; else echo "$label: 停止"; fi
done

ports=""
for port in 8090 8091 8095 6030 6041; do
  if command -v ss >/dev/null 2>&1; then
    ss -ltn 2>/dev/null | grep -q ":$port " && ports="$ports $port"
  else
    netstat -an 2>/dev/null | grep -q "[:.]$port .*LISTEN" && ports="$ports $port"
  fi
done
echo "端口:${ports:- 无}"

snap="runtime/data/grid_live.json"
if [ -f "$snap" ]; then
  now="$(date +%s)"
  mt="$(stat -c %Y "$snap" 2>/dev/null || python3 -c "import os,sys;print(int(os.path.getmtime(sys.argv[1])))" "$snap" 2>/dev/null || echo 0)"
  [ "$mt" -gt 0 ] 2>/dev/null && echo "快照: $((now - mt)) 秒前" || echo "快照: 存在但读不到时间"
else
  echo "快照: 无"
fi

if [ -f "runtime/state/report_lease.json" ]; then
  echo "报告租约: 有（正在写 AI）"
else
  echo "报告租约: 无"
fi

df -h "$ROOT" 2>/dev/null | tail -1 | awk '{print "磁盘: "$3" 已用 / "$2" ("$5")"}'
if command -v free >/dev/null 2>&1; then
  free -h | awk 'NR==2{print "内存: "$3" 已用 / "$2"（可用 "$7"）"}'
fi
