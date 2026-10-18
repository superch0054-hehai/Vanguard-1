#!/usr/bin/env bash
# td_common.sh —— td_start.sh / td_stop.sh 共用的"认进程 / 认端口"判据（**唯一出处**）。
#
# 为什么单独一处：起与停必须用**同一套**判据。否则会出现"start 说已在跑、stop 说没在跑"
# 这种从结果上看不出来、又永远停不掉的局面。
#
# 判据只有一条（严格）：
#   /proc/<pid>/exe == 我们这份二进制（$TD/bin/<name>）
#   且 argv 里带着我们这份配置路径（taosd 是 $TD/cfg、taosAdapter 是 $TD/cfg/taosadapter.toml）
# 绝不按进程名 / 命令行片段批量匹配 —— 那会命中 `bash -c "... taosd ..."` 这类包装器，
# 甚至命中自己的 ssh 会话（项目里为"按命令行模式批量杀"踩过两次）。
#
# 调用方必须先定义（本文件不自己猜路径）：
#   TD   = TDengine 安装目录（默认调用方给 ~/tdengine）
#   LOG  = $TD/log（pidfile 与 stdout 都在这）
#
# 说明：僵尸进程（state=Z/X）不算"活着" —— 它没有端口、也没法再干活；
# 但它的 /proc/<pid> 会留到父进程回收为止，不排除就会误报"停不下来"。

[ -n "${TD:-}" ] || { echo "❌ td_common.sh：调用方没定义 TD" >&2; exit 9; }
[ -n "${LOG:-}" ] || { echo "❌ td_common.sh：调用方没定义 LOG" >&2; exit 9; }

# 端口**只有这一处**（起与停、以及文档里的排查命令都认这里；可用环境变量覆盖）
TD_TAOSD_PORT="${TD_TAOSD_PORT:-6030}"       # taosd 原生协议
TD_ADAPTER_PORT="${TD_ADAPTER_PORT:-6041}"   # taosAdapter REST

die() { echo "❌ $*" >&2; exit 1; }
say() { echo "  $*"; }

# 进程存在且不是僵尸（Z = 僵尸，X = 正在消失）
alive() {
  local p="$1" st
  [ -r "/proc/$p/stat" ] || return 1
  st=$(sed 's/^.*) //' "/proc/$p/stat" 2>/dev/null | cut -d' ' -f1)
  [ -n "$st" ] && [ "$st" != "Z" ] && [ "$st" != "X" ]
}

# 这个 pid 是不是"我们这份"的 <name>：exe 路径 + argv 里的配置路径都要对得上
proc_of() {   # $1=pid  $2=二进制名(taosd/taosadapter)  $3=必须出现的那个参数（配置路径）
  local p="$1" exe
  alive "$p" || return 1
  exe=$(readlink "/proc/$p/exe" 2>/dev/null) || return 1
  [ "$exe" = "$TD/bin/$2" ] || return 1
  tr '\0' '\n' < "/proc/$p/cmdline" 2>/dev/null | grep -Fxq -- "$3"
}

# 找**唯一**活着的进程：先信 pidfile（且要核对），pidfile 缺失/过期就扫 /proc 认领。
#   返回 0 → 全局 LIVE_PID 有值
#   返回 1 → 没在跑
#   返回 2 → 发现多个（有歧义）—— 调用方必须停下并大声报错，不许替人挑
LIVE_PID=""
find_live() {   # $1=二进制名  $2=配置路径
  local n="$1" cfg="$2" pidfile="$LOG/$1.pid" p pids=""
  LIVE_PID=""
  if [ -f "$pidfile" ]; then
    p=$(tr -dc '0-9' < "$pidfile" 2>/dev/null)
    if [ -n "$p" ] && proc_of "$p" "$n" "$cfg"; then LIVE_PID="$p"; return 0; fi
  fi
  for p in /proc/[0-9]*; do
    p="${p#/proc/}"
    if proc_of "$p" "$n" "$cfg"; then pids="$pids $p"; fi
  done
  pids=$(echo $pids)          # 去首尾/折叠空白
  [ -z "$pids" ] && return 1
  case "$pids" in
    *" "*)
      echo "❌ 发现 $n 有多个活进程：$pids —— 先人工确认（本脚本不替你挑）" >&2
      return 2 ;;
    *) LIVE_PID="$pids"; return 0 ;;
  esac
}

# 本机有没有进程在 LISTEN 这个端口（ss -ltnH：-H 去掉表头，免得空输出时错位一行）
listening() {   # $1=端口号
  ss -ltnH 2>/dev/null | awk -v p=":$1" '$4 ~ (p "$") { hit = 1 } END { exit !hit }'
}

# 等端口开始监听：$1=端口 $2=最多秒 $3=给人看的标签
wait_port() {
  local port="$1" limit="$2" label="$3" i=0
  while [ "$i" -lt "$limit" ]; do
    listening "$port" && return 0
    sleep 1
    i=$((i + 1))
    if [ $((i % 5)) -eq 0 ] && [ "$i" -lt "$limit" ]; then
      say "还在等 $label（已 ${i}s / 上限 ${limit}s）…"
    fi
  done
  listening "$port"
}

# 等端口释放（stop 收尾用）：$1=端口 $2=最多秒
wait_port_free() {
  local port="$1" limit="$2" i=0
  while [ "$i" -lt "$limit" ]; do
    listening "$port" || return 0
    sleep 1
    i=$((i + 1))
  done
  ! listening "$port"
}

# 起进程后按**同一套判据**把真 pid 认回来（setsid 会 fork，`$!` 不可信）。
#   0 → LIVE_PID 已认到；1 → 超时没认到；2 → 有歧义（多个，调用方必须停下）
wait_live() {   # $1=二进制名  $2=配置路径  $3=最多等秒
  local n="$1" cfg="$2" limit="$3" i=0 rc=0
  while [ "$i" -lt "$limit" ]; do
    # ★ 必须"紧接着就取 $?"：写成 `find_live … || rc=$?` 的话成功时**不赋值**，
    #   rc 会一直是上一次的失败码（终审抓到的 bug：冷启动每次白等满 WAIT_LIVENESS）。
    find_live "$n" "$cfg"
    rc=$?
    [ "$rc" = "0" ] && return 0
    [ "$rc" = "2" ] && return 2
    sleep 1
    i=$((i + 1))
  done
  return 1
}

# 端口必须真在监听：否则"进程在、端口没监听"会被当成起好了（起停最怕的静默降级）
require_listening() {   # $1=端口  $2=说明（谁）
  listening "$1" || die "$2：进程在，但端口 $1 没监听 —— 不当成功（看 $LOG 下对应 stdout）"
}
