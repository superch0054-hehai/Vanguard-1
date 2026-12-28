#!/usr/bin/env bash
# 部署.sh —— 本地开发目录 → 盒子 ~/batterylab 的**唯一上传入口**。
#
# 目录布局：
#   ~/batterylab/app         Python 运行模块
#   ~/batterylab/tests       selftest_*.py
#   ~/batterylab/scripts     service.sh / dh_*.sh / td_*.sh / asr_setup.sh
#   ~/batterylab/scaffold    报告任务_脚手架（唯一权威；共享目录里那份是派生副本）
#   ~/batterylab/model_ops   模型运维
#   ~/batterylab/donghua     东华工作台
#   ~/batterylab/assets      echarts.min.js / battery_grid_web.html
#   ~/batterylab/config      证书 / token / td.env（运行时由管理员放，不进 git）
#   ~/batterylab/runtime     data / logs / state / backups / run
#   ~/batterylab/vendor      .dh_pkgs / .asr_pkgs / .asr_bundle / _dh_bundle / asr
#   /home/admin/jerry/batterylab-data/  共享目录（数据/报告/报告工具副本；不改结构）
#
# 用法：
#   bash 部署.sh              # 部署（只传变更文件）并按需刷新共享目录
#   bash 部署.sh --check      # 只核对，不写
#   bash 部署.sh --with-tests # 先跑本地 selftest 再部署
#   bash 部署.sh --share      # 强制刷新共享目录（make_share）
#   bash 部署.sh --no-share   # 强制跳过 make_share
#   bash 部署.sh --dirty-ok   # 允许带未提交改动部署（默认拒绝）
#   bash 部署.sh --fast       # 当前干净 commit 已完整通过 check.sh 时，复用通过戳跳过重复全量
#
# 批量远端 md5（路径清单走 stdin），减少 SSH 次数；
#   * 只 scp 缺失/内容不同的文件；全部一致时不上传；
#   * make_share 只在共享相关内容变更时跑（盒子 /refresh 与出报告闸门可另行刷新）；
#   * 部署前后各一次批量核对，判定口径不变（忽略行尾符）。
set -u
cd "$(dirname "$0")" || exit 1

BOX="${BOX:-ty1200}"
RHOME="${REMOTE_HOME:-/home/admin}"
LAB="$RHOME/batterylab"
SHARE="$RHOME/jerry/batterylab-data"
APP="$LAB/app"
TESTS_DIR="$LAB/tests"
SCRIPTS_DIR="$LAB/scripts"
ASSETS_DIR="$LAB/assets"
SCAFFOLD_DIR="$LAB/scaffold"
SHARE_SCAFFOLD="$SHARE/报告任务_脚手架"
OPS_DIR="$LAB/model_ops"
DONGHUA_DIR="$LAB/donghua"
CONFIG_DIR="$LAB/config"
RUNTIME_DIR="$LAB/runtime"
VENDOR_DIR="$LAB/vendor"
TOOLS="$SHARE/报告工具"
ENTRY="换通道出报告.sh"
STAMP="$(date +%Y%m%d_%H%M%S)"
BK="$RUNTIME_DIR/backups/deploy/_backup_${STAMP}_部署"
T0=$SECONDS

CHECK_ONLY=0
RUN_TESTS=1
FAST=0
SHARE_MODE=auto      # auto | yes | no
DIRTY_OK=0
for a in "$@"; do
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    --with-tests) RUN_TESTS=1 ;;
    --fast) FAST=1 ;;
    --share) SHARE_MODE=yes ;;
    --no-share) SHARE_MODE=no ;;
    --dirty-ok) DIRTY_OK=1 ;;
    *) echo "未知参数：$a"; exit 2 ;;
  esac
done

# ── 清单（显式；app 下所有 .py、tests 下所有 selftest + bootstrap） ───────────
APP_PY="$(ls app/*.py 2>/dev/null)"
# 子目录模块（如 app/adapters/）：上面的 ls app/*.py 收不到子目录，必须单独 find，
# 否则盒子上 import 失败，而 --check 还会报“两边一致”。
APP_ADAPTERS="$(find app/adapters -name '*.py' 2>/dev/null | sort)"
TESTS="$(ls tests/_bootstrap.py tests/selftest*.py 2>/dev/null)"
# 夹具除 .xml 外还有 .json（grid_live v1 冻结基线）与 .csv（真实 244 golden），
# 盒子上的自检要读它们。
TEST_FIXTURES="$(ls tests/fixtures/*.xml tests/fixtures/*.json tests/fixtures/*.csv 2>/dev/null)"
# 按设备分目录的夹具放子目录：同名文件将来会有多台设备，不能平铺到 fixtures/ 根。
TEST_FIXTURES_214="$(find tests/fixtures/neware214 -type f 2>/dev/null | sort)"
TEST_FIXTURES_DATA="$(find tests/fixtures/dev_data -type f 2>/dev/null | sort)"
# config/ 以前从不部署。devices.json 不含密钥，但盒子没有它就只能看到老 8 路。
CONFIG_FILES="$(ls config/devices.json config/donghua_sync.example.json 2>/dev/null)"
MAPPING_FILES="$(find config/mappings -maxdepth 1 -name '*.json' -type f 2>/dev/null | sort)"
STEP_LIBRARY_FILES="$(find config/step_library -type f 2>/dev/null | sort)"
SCRIPTS="$(ls scripts/*.sh scripts/check_delivery.py 2>/dev/null)"
ASSETS="$(ls assets/echarts.min.js assets/battery_grid_web.html 2>/dev/null)"
# v2 整站前端：页面模块（app/ui/**/*.py）和静态资源（assets/ui/*）。
APP_UI="$(find app/ui -name '*.py' 2>/dev/null | sort)"
ASSETS_UI="$(find assets/ui -type f 2>/dev/null | sort)"
ROOT_FILES="VERSION"
SHARE_TOOLS_PY="app/analysis_profile.py app/analysis_v2.py app/source_coverage.py app/source_binding.py app/data_paths.py app/probe.py app/figures.py app/figures_spec.py app/figures_data.py app/figures_charts.py app/figures_mpl.py app/report_datasets.py app/report_pack.py app/report_pack_spec.py app/report_pack_context.py app/report_pack_stats.py app/report_pack_cells.py app/report_pack_blocks.py app/report_build.py app/paths.py app/analysis_data.py app/measurement_contract.py app/normalized.py app/data_contract.py app/data_quality.py app/validate.py"
# 共享报告工具使用离线标准读取；不复制设备连接与控制模块。
SHARE_ADAPTERS="app/adapters/__init__.py app/adapters/base.py app/adapters/mapping.py app/adapters/neware_csv.py app/adapters/registry.py"
# 递归实际上传的源目录/文件；清单同时用于核对，避免整目录 scp 留下未核对的深层文件。
SCAFFOLD_FILES="$(find scaffold -type f ! -path '*/__pycache__/*' ! -name '*.pyc' 2>/dev/null | sort)"
SCAFFOLD_PROMPT_FILES="$(find scaffold/提示词 -type f ! -path '*/__pycache__/*' ! -name '*.pyc' 2>/dev/null | sort)"
DONGHUA_FILES="$(find donghua/app donghua/datasets donghua/samples -type f ! -path '*/__pycache__/*' ! -name '*.pyc' 2>/dev/null | sort
printf '%s\n' donghua/requirements.txt donghua/config.report-pc.example.json)"
DONGHUA_PIPELINE_FILES="$(find donghua/app/pipeline -type f ! -path '*/__pycache__/*' ! -name '*.pyc' 2>/dev/null | sort)"
REQUIRED_FILES="VERSION tests/_bootstrap.py config/devices.json scripts/check_delivery.py
assets/echarts.min.js assets/battery_grid_web.html $SHARE_TOOLS_PY $SHARE_ADAPTERS
$MAPPING_FILES $STEP_LIBRARY_FILES $TEST_FIXTURES_DATA scaffold/$ENTRY
donghua/requirements.txt donghua/config.report-pc.example.json"
# 报告脚本唯一出处 = scaffold；任务包/共享目录里的副本是构建产物，不算第二份。
SINGLE_HOME_PY="compose_paragraphs.py render.py validate_paragraphs.py"

die() { echo "❌ $*" >&2; exit 1; }
step() { printf '\n── %s ── [%ss]\n' "$*" "$((SECONDS - T0))"; }

# 完整自检通过戳：只记录“干净提交 + 完整全量 check.sh 通过”。--fast 只信这张戳。
STAMP_FILE="runtime/tmp/check_stamp.json"
deploy_scope_dirty() {
  git status --porcelain -- VERSION app tests scripts scaffold model_ops donghua config \
    assets/echarts.min.js assets/battery_grid_web.html assets/ui 部署.sh 2>/dev/null
}
stamp_valid() {
  [ -f "$STAMP_FILE" ] || return 1
  git rev-parse --git-dir >/dev/null 2>&1 || return 1
  [ -z "$(deploy_scope_dirty)" ] || return 1
  python - "$STAMP_FILE" <<'PY'
import json, subprocess, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    py = f"{sys.version_info.major}.{sys.version_info.minor}"
    ok = (d.get("full") is True and d.get("commit") == commit and d.get("python") == py)
    raise SystemExit(0 if ok else 1)
except SystemExit:
    raise
except Exception:
    raise SystemExit(1)
PY
}
write_stamp() {
  git rev-parse --git-dir >/dev/null 2>&1 || return 1
  [ -z "$(deploy_scope_dirty)" ] || return 1
  mkdir -p runtime/tmp
  python - "$STAMP_FILE" <<'PY'
import json, platform, subprocess, sys, time
commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
data = {
    "full": True,
    "commit": commit,
    "python": f"{sys.version_info.major}.{sys.version_info.minor}",
    "platform": platform.system(),
    "passed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
}
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2)
PY
}

TMP_D="$(mktemp -d "${TMPDIR:-/tmp}/deploy.XXXXXX")" || die "mktemp 失败"
PAIRS="$TMP_D/pairs.tsv"     # 本地文件<TAB>远端路径<TAB>显示名（比对实例，可重复）
RHASH="$TMP_D/rhash.txt"     # 远端路径 → md5 / MISSING
LHASH="$TMP_D/lhash.txt"     # 本地文件 → md5（忽略 \r）
CHANGED="$TMP_D/changed.txt" # 缺失或内容不同的远端路径
trap 'rm -rf "$TMP_D"' EXIT

# 哈希表（纯 bash 比对，避免每文件起 awk/grep 子进程 —— Windows 上进程开销比计算还大）
declare -A RH=() LH=() CHG_SET=()

# ── 0. 本地自检（正式部署必须通过；--check 不跑；--fast 只复用干净 commit 的通过戳） ──
if [ "$CHECK_ONLY" = "0" ]; then
  if [ "$FAST" = "1" ]; then
    if stamp_valid; then
      step "0. 复用完整检查通过戳（--fast）"
      RUN_TESTS=0
    else
      die "--fast 需要当前干净提交已有完整 check.sh 通过戳；先跑 bash scripts/check.sh"
    fi
  fi
  if [ "$RUN_TESTS" = "1" ]; then
    step "0. 本地跑全套 selftest"
    bash scripts/check.sh || die "本地自检有红的，先修再部署"
    if write_stamp; then
      echo "  ✅ 已记录完整检查通过戳：$STAMP_FILE"
    else
      echo "  ⚠ 工作区不干净或不是 git 仓库，未写通过戳"
    fi
  fi
fi

# ── 1. 清点 ─────────────────────────────────────────────────────────────────
step "1. 清点要部署的文件"
missing=""
for f in $REQUIRED_FILES; do [ -f "$f" ] || missing="$missing $f"; done
[ -d scaffold ] || die "缺少 scaffold/"
[ -d model_ops ] || die "缺少 model_ops/"
[ -d donghua ] || die "缺少 donghua/"
[ -z "$missing" ] || die "本地缺少必需文件：$missing"
require_nonempty() { [ -n "$2" ] || die "必需清单为空：$1"; }
require_nonempty "APP_PY" "$APP_PY"
require_nonempty "APP_ADAPTERS" "$APP_ADAPTERS"
require_nonempty "APP_UI" "$APP_UI"
require_nonempty "TESTS" "$TESTS"
require_nonempty "TEST_FIXTURES" "$TEST_FIXTURES"
require_nonempty "TEST_FIXTURES_214" "$TEST_FIXTURES_214"
require_nonempty "TEST_FIXTURES_DATA" "$TEST_FIXTURES_DATA"
require_nonempty "MAPPING_FILES" "$MAPPING_FILES"
require_nonempty "STEP_LIBRARY_FILES" "$STEP_LIBRARY_FILES"
require_nonempty "SHARE_ADAPTERS" "$SHARE_ADAPTERS"
require_nonempty "SCRIPTS" "$SCRIPTS"
require_nonempty "ASSETS" "$ASSETS"
require_nonempty "ASSETS_UI" "$ASSETS_UI"
require_nonempty "SCAFFOLD_FILES" "$SCAFFOLD_FILES"
require_nonempty "SCAFFOLD_PROMPT_FILES" "$SCAFFOLD_PROMPT_FILES"
require_nonempty "DONGHUA_FILES" "$DONGHUA_FILES"
require_nonempty "DONGHUA_PIPELINE_FILES" "$DONGHUA_PIPELINE_FILES"

ssh -o ConnectTimeout=12 "$BOX" true 2>/dev/null || die "连不上 $BOX（ssh 配好了吗）"

lhash_all() {
  cut -f1 "$PAIRS" | sort -u | PYTHONUTF8=1 python -c '
import hashlib, sys
for p in sys.stdin:
    p = p.rstrip("\n")
    try:
        print(hashlib.md5(open(p, "rb").read().replace(b"\r", b"")).hexdigest() + "\t" + p)
    except OSError:
        pass' > "$LHASH" || die "本地取哈希失败"
}

# 一次 SSH 批量算远端 md5：stdin 每行一个远端路径，stdout 每行 "hash path" 或 "MISSING path"。
# 路径走 stdin 而不是命令行参数，中文/空格/引号都不用转义。
remote_hash_batch() {
  ssh "$BOX" 'while IFS= read -r p; do
    [ -n "$p" ] || continue
    if [ -f "$p" ]; then
      printf "%s %s\n" "$(tr -d "\\r" < "$p" | md5sum | cut -d" " -f1)" "$p"
    else
      printf "MISSING %s\n" "$p"
    fi
  done'
}

# 比对实例：与旧版逐项核对完全一致（同一文件可能出现在多个远端位置）。
# 每行：本地文件<TAB>远端路径<TAB>显示名
build_pairs() {
  local f
  for f in $APP_PY; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$APP/${f##*/}" "app/${f##*/}"; done
  for f in $APP_ADAPTERS; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$APP/adapters/${f##*/}" "app/adapters/${f##*/}"; done
  for f in $TESTS; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$TESTS_DIR/${f##*/}" "tests/${f##*/}"; done
  for f in $TEST_FIXTURES; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$TESTS_DIR/fixtures/${f##*/}" "tests/fixtures/${f##*/}"; done
  for f in $TEST_FIXTURES_214; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$TESTS_DIR/fixtures/neware214/${f##*/}" "tests/fixtures/neware214/${f##*/}"; done
  for f in $TEST_FIXTURES_DATA; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$TESTS_DIR/fixtures/${f#tests/fixtures/}" "tests/fixtures/${f#tests/fixtures/}"; done
  for f in $CONFIG_FILES; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$CONFIG_DIR/${f##*/}" "config/${f##*/}"; done
  for f in $MAPPING_FILES; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$CONFIG_DIR/mappings/${f##*/}" "config/mappings/${f##*/}"; done
  for f in $STEP_LIBRARY_FILES; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$CONFIG_DIR/step_library/${f#config/step_library/}" "config/step_library/${f#config/step_library/}"; done
  for f in $SCRIPTS; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$SCRIPTS_DIR/${f##*/}" "scripts/${f##*/}"; done
  for f in $ASSETS; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$ASSETS_DIR/${f##*/}" "assets/${f##*/}"; done
  for f in $APP_UI; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$APP/ui/${f#app/ui/}" "app/ui/${f#app/ui/}"; done
  for f in $ASSETS_UI; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$ASSETS_DIR/ui/${f##*/}" "assets/ui/${f##*/}"; done
  for f in $ROOT_FILES; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$LAB/$f" "$f"; done
  for f in $SHARE_ADAPTERS; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$TOOLS/adapters/${f##*/}" "报告工具/adapters/${f##*/}"; done
  for f in $MAPPING_FILES; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$TOOLS/mappings/${f##*/}" "报告工具/mappings/${f##*/}"; done
  for f in $SHARE_TOOLS_PY; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$TOOLS/${f##*/}" "报告工具/${f##*/}"; done
  for f in $SCAFFOLD_FILES; do
    rel="${f#scaffold/}"
    printf '%s\t%s\t%s\n' "$f" "$SCAFFOLD_DIR/$rel" "scaffold/$rel"
    printf '%s\t%s\t%s\n' "$f" "$SHARE_SCAFFOLD/$rel" "共享脚手架/$rel"
  done
  for f in $DONGHUA_FILES; do
    [ -f "$f" ] || continue
    rel="${f#donghua/}"
    printf '%s\t%s\t%s\n' "$f" "$DONGHUA_DIR/$rel" "donghua/$rel"
  done
  for f in model_ops/*; do [ -f "$f" ] && printf '%s\t%s\t%s\n' "$f" "$OPS_DIR/${f##*/}" "model_ops/${f##*/}"; done
  [ -f "scaffold/$ENTRY" ] && printf '%s\t%s\t%s\n' "scaffold/$ENTRY" "$SHARE/$ENTRY" "共享根/$ENTRY"
}

# 取远端哈希到 RHASH（一次 SSH）。
fetch_hashes() {
  cut -f2 "$PAIRS" | sort -u | remote_hash_batch > "$RHASH" || die "批量取远端哈希失败"
}

# 比对：verbose=1 打印每一行（--check），verbose=0 只报不同（部署核对）。返回失败数。
compare_all() {   # $1=verbose
  local verbose="${1:-0}" lf rf name lmd rmd bad=0
  : > "$CHANGED"
  CHG_SET=()
  while IFS=$'\t' read -r lmd lf; do lmd="${lmd%$'\r'}"; lf="${lf%$'\r'}"; LH["$lf"]="$lmd"; done < "$LHASH"
  while read -r rmd rf; do RH["$rf"]="$rmd"; done < "$RHASH"
  while IFS=$'\t' read -r lf rf name; do
    [ -f "$lf" ] || continue
    lmd="${LH[$lf]:-}"; rmd="${RH[$rf]:-}"
    if [ -z "$rmd" ] || [ "$rmd" = "MISSING" ]; then
      printf '%s\n' "$rf" >> "$CHANGED"; CHG_SET["$rf"]=1
      printf "  ❓ %-34s 盒子上没有\n" "${name:-$rf}"; bad=$((bad + 1))
    elif [ "$lmd" = "$rmd" ]; then
      [ "$verbose" = "1" ] && printf "  ✅ %-34s %s\n" "${name:-$rf}" "${rmd:0:8}"
    else
      printf '%s\n' "$rf" >> "$CHANGED"; CHG_SET["$rf"]=1
      printf "  ❌ %-34s 内容不同 %s vs %s\n" "${name:-$rf}" "${lmd:0:8}" "${rmd:0:8}"
      bad=$((bad + 1))
    fi
  done < "$PAIRS"
  return "$bad"
}

# 某组里需要上传的本地文件（远端路径在 CHANGED 里）。
chg_files() {   # $1=远端目录，其余=本地文件
  local dir="$1" f; shift
  for f in "$@"; do
    [ -f "$f" ] || continue
    [ -n "${CHG_SET["$dir/${f##*/}"]:-}" ] && printf '%s\n' "$f"
  done
  return 0
}

# ── 2. 差异（一次 SSH 批量取哈希） ──────────────────────────────────────────
step "2. 差异（批量取远端 md5）"
build_pairs > "$PAIRS"
fetch_hashes
lhash_all
n_pairs=$(wc -l < "$PAIRS" | tr -d ' ')
echo "  → 比对 $n_pairs 项（1 次 SSH + 1 次本地批量 md5）"

if [ "$CHECK_ONLY" = "1" ]; then
  step "2b. 只核对（不写）"
  compare_all 1
  fail=$?
  echo
  [ "$fail" = "0" ] && echo "✅ 两边一致" || echo "⚠️ 有不一致 —— 跑 bash 部署.sh 同步"
  exit "$fail"
fi

# ── 1b. 本地 .sh 行尾符归一（LF） ───────────────────────────────────────────
step "1b. 本地 .sh 行尾符归一（LF）"
fixed=""
for f in scripts/*.sh scaffold/*.sh model_ops/*.sh; do
  [ -f "$f" ] || continue
  if file "$f" | grep -q CRLF; then sed -i 's/\r$//' "$f"; fixed="$fixed $f"; fi
done
[ -n "$fixed" ] && echo "  🔧 已转 LF：$fixed" || echo "  ✅ 本地 .sh 都已是 LF"
find app tests scripts scaffold model_ops donghua -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true

step "2b. 本次差异"
compare_all 0
n_diff=$?
if [ "$n_diff" = "0" ]; then echo "  ✅ 无需上传（两边一致）"; else echo "  → 将上传 $n_diff 项变更"; fi

# ── 3. 脏树闸（部署只从干净提交跑） ────────────────────────────────────────
step "3. 脏树闸"
if [ "$DIRTY_OK" = "1" ]; then
  echo "  ⏭ --dirty-ok：跳过检查"
elif git rev-parse --git-dir >/dev/null 2>&1; then
  DIRTY="$(git status --porcelain -- VERSION app/*.py app/adapters app/ui tests scripts scaffold model_ops donghua config \
           assets/echarts.min.js assets/battery_grid_web.html assets/ui 2>/dev/null)"
  if [ -n "$DIRTY" ]; then
    printf '%s\n' "$DIRTY" | head -12 | sed 's/^/    /'
    die "部署范围内有未提交改动 —— 先 commit，或加 --dirty-ok（旧版曾因脏树部署把盒子弄坏）"
  fi
  echo "  ✅ 部署范围内无未提交改动"
else
  echo "  ⚠️ 不是 git 仓库，跳过脏树检查"
fi

# ── 4. 备份盒子上将被覆盖的文件 ────────────────────────────────────────────
step "4. 备份盒子上将被覆盖的文件 → $BK"
{
  echo 'backup_cp() { [ -e "$1" ] || return 0; cp -a "$1" "$2" || exit 1; }'
  echo "mkdir -p '$BK/app' '$BK/app/ui' '$BK/app/adapters' '$BK/config' '$BK/config/mappings' '$BK/config/step_library' '$BK/assets' '$BK/assets/ui' '$BK/tests' '$BK/tests/fixtures' '$BK/tests/fixtures/neware214' '$BK/tests/fixtures/dev_data' '$BK/scripts' '$BK/报告工具' '$BK/报告工具/adapters' '$BK/报告工具/mappings' '$BK/脚手架' '$BK/共享脚手架' '$BK/model_ops' '$BK/donghua' '$BK/legacy_flat'"
  for f in $APP_PY; do echo "backup_cp '$APP/$(basename "$f")' '$BK/app/'"; done
  for f in $TESTS; do echo "backup_cp '$TESTS_DIR/$(basename "$f")' '$BK/tests/'"; done
  for f in $TEST_FIXTURES; do echo "backup_cp '$TESTS_DIR/fixtures/$(basename "$f")' '$BK/tests/fixtures/'"; done
  for f in $TEST_FIXTURES_214; do echo "backup_cp '$TESTS_DIR/fixtures/neware214/$(basename "$f")' '$BK/tests/fixtures/neware214/'"; done
  echo "backup_cp '$TESTS_DIR/fixtures/dev_data/.' '$BK/tests/fixtures/dev_data/'"
  for f in $APP_ADAPTERS; do echo "backup_cp '$APP/adapters/$(basename "$f")' '$BK/app/adapters/'"; done
  for f in $CONFIG_FILES; do echo "backup_cp '$CONFIG_DIR/$(basename "$f")' '$BK/config/'"; done
  for f in $MAPPING_FILES; do echo "backup_cp '$CONFIG_DIR/mappings/$(basename "$f")' '$BK/config/mappings/'"; done
  echo "backup_cp '$CONFIG_DIR/step_library/.' '$BK/config/step_library/'"
  for f in $SCRIPTS; do echo "backup_cp '$SCRIPTS_DIR/$(basename "$f")' '$BK/scripts/'"; done
  for f in $ASSETS; do echo "backup_cp '$ASSETS_DIR/$(basename "$f")' '$BK/assets/'"; done
  for f in $SHARE_TOOLS_PY; do echo "backup_cp '$TOOLS/$(basename "$f")' '$BK/报告工具/'"; done
  for f in $SHARE_ADAPTERS; do echo "backup_cp '$TOOLS/adapters/$(basename "$f")' '$BK/报告工具/adapters/'"; done
  for f in $MAPPING_FILES; do echo "backup_cp '$TOOLS/mappings/$(basename "$f")' '$BK/报告工具/mappings/'"; done
  echo "backup_cp '$SCAFFOLD_DIR/.' '$BK/脚手架/'"
  echo "backup_cp '$SHARE_SCAFFOLD/.' '$BK/共享脚手架/'"
  echo "backup_cp '$APP/ui/.' '$BK/app/ui/'"
  echo "backup_cp '$ASSETS_DIR/ui/.' '$BK/assets/ui/'"
  echo "backup_cp '$OPS_DIR/.' '$BK/model_ops/'"
  echo "backup_cp '$DONGHUA_DIR/.' '$BK/donghua/'"
  for f in $ROOT_FILES; do echo "backup_cp '$LAB/$f' '$BK/'"; done
  echo "backup_cp '$SHARE/$ENTRY' '$BK/入口脚本.sh'"
  # 过渡期：旧扁平目录里的同名 .py/.sh 也留一份，回滚时不用找
  echo "for f in '$LAB'/*.py '$LAB'/*.sh; do backup_cp \"\$f\" '$BK/legacy_flat/'; done"
} | ssh "$BOX" bash || die "盒子上备份失败：$BK（不上传）"
ssh "$BOX" "ls '$BK' 2>/dev/null | head -20" | sed 's/^/  /'

# 备份轮转：只留最近 3 个
ssh "$BOX" "n=\$(ls -d '$RUNTIME_DIR/backups/deploy'/_backup_* 2>/dev/null | wc -l)
if [ \"\$n\" -gt 3 ]; then
  ls -d '$RUNTIME_DIR/backups/deploy'/_backup_* | sort | head -n \$((n-3)) | while read d; do rm -rf \"\$d\"; done
  echo \"  🧹 备份轮转：\$n → \$(ls -d '$RUNTIME_DIR/backups/deploy'/_backup_* 2>/dev/null | wc -l) 个\"
fi"

# ── 5. 传文件（只传变更） ───────────────────────────────────────────────────
step "5. 传文件（只传变更）"
ssh "$BOX" "mkdir -p '$APP' '$APP/ui' '$APP/ui/pages' '$APP/adapters' '$TESTS_DIR' '$TESTS_DIR/fixtures' '$TESTS_DIR/fixtures/neware214' '$TESTS_DIR/fixtures/dev_data' '$SCRIPTS_DIR' '$ASSETS_DIR' '$ASSETS_DIR/ui' '$CONFIG_DIR' '$CONFIG_DIR/mappings' '$CONFIG_DIR/step_library' '$CONFIG_DIR/step_library/xml' '$RUNTIME_DIR/data' '$RUNTIME_DIR/logs' '$RUNTIME_DIR/state' '$RUNTIME_DIR/run' '$RUNTIME_DIR/backups' '$VENDOR_DIR' '$SCAFFOLD_DIR' '$OPS_DIR' '$DONGHUA_DIR' '$TOOLS' '$TOOLS/adapters' '$TOOLS/mappings' '$SHARE_SCAFFOLD'"

up_app="$(chg_files "$APP" $APP_PY)"
# 下面三组是子目录/单文件，**必须单独上传**：只加进 PAIRS 只能让核对发现它，
# 上传是逐目录 scp 的，漏一条就会出现"核对说盒子上没有、但永远传不上去"。
up_adapters="$(chg_files "$APP/adapters" $APP_ADAPTERS)"
up_fixtures214="$(chg_files "$TESTS_DIR/fixtures/neware214" $TEST_FIXTURES_214)"
up_config="$(chg_files "$CONFIG_DIR" $CONFIG_FILES)"
up_mappings="$(chg_files "$CONFIG_DIR/mappings" $MAPPING_FILES)"
up_tests="$(chg_files "$TESTS_DIR" $TESTS)"
up_fixtures="$(chg_files "$TESTS_DIR/fixtures" $TEST_FIXTURES)"
up_scripts="$(chg_files "$SCRIPTS_DIR" $SCRIPTS)"
up_assets="$(chg_files "$ASSETS_DIR" $ASSETS)"
up_root="$(chg_files "$LAB" $ROOT_FILES)"
up_tools="$(chg_files "$TOOLS" $SHARE_TOOLS_PY)"
up_tool_adapters="$(chg_files "$TOOLS/adapters" $SHARE_ADAPTERS)"
up_tool_mappings="$(chg_files "$TOOLS/mappings" $MAPPING_FILES)"
up_n=0
for grp in "$up_app" "$up_adapters" "$up_tests" "$up_fixtures" "$up_fixtures214" \
           "$up_config" "$up_mappings" "$up_scripts" "$up_assets" "$up_root" "$up_tools" "$up_tool_adapters" "$up_tool_mappings"; do
  [ -n "$grp" ] && up_n=$((up_n + $(printf '%s\n' "$grp" | wc -l)))
done

[ -n "$up_app" ] && { scp -q $up_app "$BOX:$APP/" || die "传 app/ 失败"; }
[ -n "$up_adapters" ] && { scp -q $up_adapters "$BOX:$APP/adapters/" || die "传 app/adapters/ 失败"; }
[ -n "$up_fixtures214" ] && { scp -q $up_fixtures214 "$BOX:$TESTS_DIR/fixtures/neware214/" || die "传 214 夹具 失败"; }
[ -n "$up_config" ] && { scp -q $up_config "$BOX:$CONFIG_DIR/" || die "传 config/ 失败"; }
[ -n "$up_mappings" ] && { scp -q $up_mappings "$BOX:$CONFIG_DIR/mappings/" || die "传 config/mappings/ 失败"; }
[ -n "$up_tests" ] && { scp -q $up_tests "$BOX:$TESTS_DIR/" || die "传 tests/ 失败"; }
[ -n "$up_fixtures" ] && { scp -q $up_fixtures "$BOX:$TESTS_DIR/fixtures/" || die "传 tests/fixtures/ 失败"; }
[ -n "$up_scripts" ] && { scp -q $up_scripts "$BOX:$SCRIPTS_DIR/" || die "传 scripts/ 失败"; }
[ -n "$up_assets" ] && { scp -q $up_assets "$BOX:$ASSETS_DIR/" || die "传 assets/ 失败"; }
[ -n "$up_root" ] && { scp -q $up_root "$BOX:$LAB/" || die "传 VERSION 失败"; }
[ -n "$up_tools" ] && { scp -q $up_tools "$BOX:$TOOLS/" || die "传共享 报告工具/ 失败"; }
[ -n "$up_tool_adapters" ] && { scp -q $up_tool_adapters "$BOX:$TOOLS/adapters/" || die "传共享适配器失败"; }
[ -n "$up_tool_mappings" ] && { scp -q $up_tool_mappings "$BOX:$TOOLS/mappings/" || die "传共享映射失败"; }
# 标准化测试的真实尾部切片夹具保留 channel/testid 目录，不能平铺。
[ -d tests/fixtures/dev_data ] && { scp -q -r tests/fixtures/dev_data/. "$BOX:$TESTS_DIR/fixtures/dev_data/" || die "传数据夹具 失败"; }
# 目录型（子目录多、体积小）：仍整目录同步，保证新增子目录不丢
scp -q -r app/ui/. "$BOX:$APP/ui/" || die "传 app/ui/ 失败"
scp -q -r config/step_library/. "$BOX:$CONFIG_DIR/step_library/" || die "传 config/step_library/ 失败"
scp -q -r assets/ui/. "$BOX:$ASSETS_DIR/ui/" || die "传 assets/ui/ 失败"
scp -q -r scaffold/. "$BOX:$SCAFFOLD_DIR/" || die "传 scaffold/ 失败"
scp -q -r model_ops/. "$BOX:$OPS_DIR/" || die "传 model_ops/ 失败"
scp -q -r donghua/app donghua/datasets donghua/samples donghua/requirements.txt donghua/config.report-pc.example.json "$BOX:$DONGHUA_DIR/" || die "传 donghua/ 失败"
scp -q "scaffold/$ENTRY" "$BOX:$SHARE/$ENTRY" || die "传共享入口失败"
echo "  → 变更文件 $up_n 个；app/ui/ assets/ui/ config/step_library/ scaffold/ model_ops/ donghua/ 整目录同步"
echo "  → 共享目录/报告工具/、共享目录/报告任务_脚手架/、共享根/$ENTRY"

# 脚手架同步到共享目录（先同步，再清掉共享里本地已删的文件）
ssh "$BOX" "cp -a '$SCAFFOLD_DIR/.' '$SHARE_SCAFFOLD/' && echo '  -> 共享目录/报告任务_脚手架/ 已同步'"
scaffold_keep=$(ls -1 scaffold | tr '\n' ' ')
ssh "$BOX" "cd '$SHARE_SCAFFOLD' || exit 0
for f in *; do
  case ' $scaffold_keep ' in
    *\" \$f \"*) ;;
    *) rm -rf \"\$f\"; echo \"  🧹 共享脚手架删掉（本地已无）：\$f\";;
  esac
done"
ops_keep=$(ls -1 model_ops | tr '\n' ' ')
ssh "$BOX" "cd '$OPS_DIR' || exit 0
for f in *; do
  case ' $ops_keep ' in
    *\" \$f \"*) ;;
    *) rm -rf \"\$f\"; echo \"  🧹 model_ops 里删掉（本地已无）：\$f\";;
  esac
done"

# ── 6. 行尾符归一（盒子） ───────────────────────────────────────────────────
step "6. 行尾符归一（.sh 必须 LF）"
ssh "$BOX" "bad=0
for f in '$SCRIPTS_DIR'/*.sh '$SCAFFOLD_DIR'/*.sh '$OPS_DIR'/*.sh '$SHARE'/*.sh; do
  [ -f \"\$f\" ] || continue
  if file \"\$f\" | grep -q CRLF; then sed -i 's/\r\$//' \"\$f\"; echo \"  🔧 已转 LF: \$f\"; bad=1; fi
done
[ \"\$bad\" = 0 ] && echo '  ✅ 所有 .sh 都是 LF'
find '$APP' '$TESTS_DIR' '$SCRIPTS_DIR' '$SCAFFOLD_DIR' '$OPS_DIR' '$DONGHUA_DIR' -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true"

# ── 7. 核对（重新批量取哈希） ───────────────────────────────────────────────
step "7. 内容核对（忽略行尾符）"
fetch_hashes
compare_all 0
fail=$?
if [ "$fail" != "0" ]; then
  die "核对不过（$fail 项）—— 上面的文件没传对，别继续"
fi
echo "  ✅ 全部一致"

# ── 8. 清理多余副本（只挪进备份） ───────────────────────────────────────────
step "8. 清理真正多余的副本（只挪进备份，不删）"
ssh "$BOX" "mkdir -p '$BK/多余副本'; moved=0
for f in $SINGLE_HOME_PY; do
  for p in '$APP/'\$f '$LAB/'\$f; do
    if [ -f \"\$p\" ]; then mv \"\$p\" '$BK/多余副本/'\$(basename \$p) && echo \"  📦 \$p → 备份\"; moved=1; fi
  done
done
if [ -f '$LAB/split_batch.py' ]; then mv '$LAB/split_batch.py' '$BK/多余副本/~/batterylab_split_batch.py' && echo '  📦 ~/batterylab/split_batch.py → 备份'; moved=1; fi
[ \"\$moved\" = 0 ] && echo '  ✅ 没有多余副本'"

# ── 9. 刷新共享目录（按需） ─────────────────────────────────────────────────
step "9. 刷新共享目录（make_share，按需）"
share_why="$(awk -v a="$APP/make_share.py" -v t="$TOOLS/" -v s="$SCAFFOLD_DIR/" \
                  -v e="$SHARE/$ENTRY" -v ss="$SHARE_SCAFFOLD/" \
  '$0==a || index($0,t)==1 || index($0,s)==1 || $0==e || index($0,ss)==1 {print; exit}' "$CHANGED" 2>/dev/null)"
if [ "$SHARE_MODE" = "no" ]; then
  echo "  ⏭ --no-share：跳过（共享目录由 /refresh 或出报告闸门另行刷新）"
elif [ "$SHARE_MODE" = "yes" ] || [ -n "$share_why" ]; then
  [ -n "$share_why" ] && echo "  → 共享相关内容有变更：$share_why"
  [ "$SHARE_MODE" = "yes" ] && echo "  → --share 强制刷新"
  ssh "$BOX" "cd '$LAB' && python3 app/make_share.py --data-dir runtime/data --share-dir '$SHARE' --force" \
    | tail -4 | sed 's/^/  /'
else
  echo "  ⏭ 本次无共享相关变更，跳过（要强制刷新加 --share）"
fi

echo
echo "✅ 部署完成（耗时 $((SECONDS - T0)) 秒）"
echo "   备份：$BK"
echo "   下一步出报告： ssh $BOX 'cd $SHARE && bash $ENTRY 10-1 10-2'"
echo "   （体系/变量要填对时，先看 LABEL_A/LABEL_B 环境变量）"
