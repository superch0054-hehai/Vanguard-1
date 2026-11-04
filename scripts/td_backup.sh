#!/usr/bin/env bash
# td_backup.sh —— 用 taosdump 备份 TDengine 的 batterylab 库，并只保留最近 4 份。
#
#   bash td_backup.sh            # 备份一次；成功后再轮转旧备份
#   bash td_backup.sh --check    # 只验证前置条件并打印将执行的命令（口令写 ***），不备份
#
# 为什么要有它：盒子上 ~/tdengine/bin/taosdump 早就装好了，但**没有任何备份自动化**。
# TDengine 里的数据是长期资产（见 AGENTS.md 宗旨），备份要能一条命令跑，
# 也要能**无副作用地先看一眼它能不能跑**（--check：不满足就 rc≠0 并说清原因）。
#
# 硬规矩：
#   · 口令只从 td.env 的 TD_PW= 读，**不打印、不进日志**；
#   · 备份根目录默认 ~/batterylab/backups/td（可用 TD_BACKUP_DIR 覆盖），每次 mkdir -p；
#   · 轮转**只碰** $ROOT/td_backup_* 且是目录的条目，按名字（= 时间）排序后删最旧的，
#     绝不删 $ROOT 以外的东西；删之前把删了哪个打印出来；
#   · set -u；关键失败 exit 1，宁可大声报错，不许静默成功。
set -u

BASE=$(cd "$(dirname "$0")/.." && pwd)
# 口令文件：优先脚本同目录（盒子上脚本与 td.env 都在 ~/batterylab），可用 TDENV 覆盖；
# 脚本不在 td.env 旁边时退回当前目录的 ./td.env。
ENV_FILE="${TDENV:-$BASE/config/td.env}"
[ -f "$ENV_FILE" ] || ENV_FILE="./td.env"

TD_DUMP="${TD_DUMP:-$HOME/tdengine/bin/taosdump}"
TD_CFG="${TD_CFG:-$HOME/tdengine/cfg}"
TD_PORT="${TD_PORT:-6030}"
ROOT="${TD_BACKUP_DIR:-$BASE/runtime/backups/td}"
KEEP="${TD_BACKUP_KEEP:-4}"

CHECK_ONLY=0
for a in "$@"; do
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "未知参数：$a" >&2; exit 2 ;;
  esac
done

case "$KEEP" in
  ''|*[!0-9]*) echo "❌ TD_BACKUP_KEEP 必须是正整数（现在是：$KEEP）" >&2; exit 2 ;;
esac
[ "$KEEP" -ge 1 ] || { echo "❌ TD_BACKUP_KEEP 至少为 1（现在是：$KEEP）" >&2; exit 2; }

die() { echo "❌ $*" >&2; exit 1; }
say() { echo "  $*"; }

# 读口令：只取第一行 TD_PW=…，去掉可能的 CR（td.env 可能被 Windows 编辑过）。
read_pw() {
  PW=""
  [ -f "$ENV_FILE" ] || return 1
  PW=$(sed -n 's/^TD_PW=//p' "$ENV_FILE" | head -1 | tr -d '\r')
  [ -n "$PW" ]
}

# 打印「将要执行」的命令（口令一律 ***）。★ 任何输出里都不许出现真实口令。
print_cmd() {   # $1 = 输出目录
  printf 'LD_LIBRARY_PATH="%s" "%s" -c "%s" -h 127.0.0.1 -P %s -u root -p"***" -D batterylab -o "%s"\n' \
    "$HOME/tdengine/lib:$HOME/tdengine/driver" "$TD_DUMP" "$TD_CFG" "$TD_PORT" "$1"
}

# 真正执行；口令只在这个函数的参数里出现，不出现在任何 echo 里。
# ★ 必须带 `-c`：taosdump 默认找 /etc/taos（非 root 读不了，实测 "Create taoslog failed"），
#   而我们的配置在 ~/tdengine/cfg；`-P` 显式给 6030（实测不带时 port 显示 0、连接重试后失败）。
run_dump() {   # $1 = 输出目录
  LD_LIBRARY_PATH="$HOME/tdengine/lib:$HOME/tdengine/driver" \
    "$TD_DUMP" -c "$TD_CFG" -h 127.0.0.1 -P "$TD_PORT" -u root -p"$PW" -D batterylab -o "$1"
}

# 轮转：只认 $ROOT/td_backup_* 且是目录的条目；按名字排序，保留最后 $KEEP 份。
# 名字是 td_backup_YYYYmmdd_HHMM，按名字排序即按时间排序。
prune_old() {
  local -a dirs=()
  local n i d
  # 用数组收集，避免把路径再交给 shell 做一次展开。
  mapfile -t dirs < <(for d in "$ROOT"/td_backup_*; do
                        [ -d "$d" ] || continue
                        # glob 保证了名字里没有 /，只可能落在 $ROOT 的直接子目录；
                        # 符号链接不碰 —— 它的目标可能在 $ROOT 之外。
                        [ -L "$d" ] && continue
                        printf '%s\n' "$d"
                      done | LC_ALL=C sort)
  n=${#dirs[@]}
  [ "$n" -gt 0 ] || { say "（还没有旧备份，无需轮转）"; return 0; }
  if [ "$n" -le "$KEEP" ]; then
    say "现有 $n 份（≤ $KEEP），无需轮转"
    return 0
  fi
  for ((i = 0; i < n - KEEP; i++)); do
    d=${dirs[$i]}
    rm -rf -- "$d" || die "删不掉旧备份：$d"
    say "🧹 删掉旧备份：$d"
  done
}

echo "TDengine 备份"
say "安装目录：$HOME/tdengine"
say "备份根目录：$ROOT"
say "口令文件：$ENV_FILE"

# ── --check：只验证，不备份 ─────────────────────────────────────────────────
if [ "$CHECK_ONLY" = "1" ]; then
  fail=0
  if [ ! -x "$TD_DUMP" ]; then
    echo "❌ 找不到可执行的 taosdump：$TD_DUMP" >&2
    echo "   （盒子上应是 ~/tdengine/bin/taosdump；本地没有属正常）" >&2
    fail=1
  else
    say "✅ taosdump 可用：$TD_DUMP"
  fi
  if read_pw; then
    say "✅ 已从 $ENV_FILE 读到 TD_PW（口令不显示）"
  else
    echo "❌ 读不到口令：$ENV_FILE 不存在，或其中没有非空的 TD_PW=…（不猜口令）" >&2
    fail=1
  fi
  if mkdir -p "$ROOT" 2>/dev/null && [ -w "$ROOT" ]; then
    say "✅ 备份根目录可写：$ROOT"
  else
    echo "❌ 备份根目录不可写：$ROOT" >&2
    fail=1
  fi
  # 下面两条只提醒、不改判定：硬条件仍是上面三项。
  for d in "$HOME/tdengine/lib" "$HOME/tdengine/driver"; do
    [ -d "$d" ] || say "⚠️  缺少 $d（taosdump 可能起不来，请顺手确认）"
  done
  echo
  echo "将执行的命令："
  print_cmd "$ROOT/td_backup_$(date +%Y%m%d_%H%M)"
  echo
  if [ "$fail" = "0" ]; then
    echo "✅ --check 通过（未做任何备份）"
    exit 0
  fi
  echo "❌ --check 未通过 —— 先修上面的原因，再真正备份" >&2
  exit 1
fi

# ── 默认：备份一次 ──────────────────────────────────────────────────────────
[ -x "$TD_DUMP" ] || die "找不到可执行的 taosdump：$TD_DUMP（盒子上应是 ~/tdengine/bin/taosdump）"
read_pw || die "读不到口令：$ENV_FILE 不存在，或其中没有非空的 TD_PW=…（不猜口令）"
mkdir -p "$ROOT" || die "建不了备份根目录：$ROOT"
[ -w "$ROOT" ] || die "备份根目录不可写：$ROOT"

OUT="$ROOT/td_backup_$(date +%Y%m%d_%H%M)"
echo
echo "── 开始备份 → $OUT ──"
print_cmd "$OUT"
# ★ taosdump 要求 -o 的目录**已经存在**（3.3.8.8 实测：不存在会直接报
#   "is not exist!" 并以 rc=1 退出）—— 先建好，否则备份永远失败。
mkdir -p "$OUT" || die "建不出备份目录：$OUT"
if ! run_dump "$OUT"; then
  echo "❌ taosdump 失败（rc≠0）—— 不轮转旧备份；半成品可能留在 $OUT，请人工确认后再处理" >&2
  exit 1
fi
# 退出码为 0 但什么都没产出，同样不算成功。
if [ ! -d "$OUT" ] || [ -z "$(ls -A "$OUT" 2>/dev/null)" ]; then
  die "taosdump 报成功，但 $OUT 不存在或是空的 —— 不当成功"
fi
echo "✅ 备份完成：$OUT"

echo
echo "── 轮转（保留最近 $KEEP 份） ──"
prune_old
echo
echo "✅ 完成"
