#!/usr/bin/env bash
# 部署.sh —— 本地开发目录 → 盒子 ~/batterylab 的**唯一上传入口**。
#
# 目录整理（2026-11-04）后的布局：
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
#   bash 部署.sh              # 部署并刷新共享目录
#   bash 部署.sh --check      # 只核对，不写
#   bash 部署.sh --with-tests # 先跑本地 29 套再部署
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

CHECK_ONLY=0
RUN_TESTS=0
for a in "$@"; do
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    --with-tests) RUN_TESTS=1 ;;
    *) echo "未知参数：$a"; exit 2 ;;
  esac
done

# ── 清单（显式；app 下所有 .py、tests 下所有 selftest + bootstrap） ───────────
APP_PY="$(ls app/*.py 2>/dev/null)"
TESTS="$(ls tests/_bootstrap.py tests/selftest*.py 2>/dev/null)"
TEST_FIXTURES="$(ls tests/fixtures/*.xml 2>/dev/null)"
SCRIPTS="$(ls scripts/*.sh 2>/dev/null)"
ASSETS="$(ls assets/echarts.min.js assets/battery_grid_web.html 2>/dev/null)"
ROOT_FILES="VERSION"
SHARE_TOOLS_PY="app/probe.py app/figures.py app/figures_mpl.py app/report_pack.py app/report_build.py app/paths.py"
# 报告脚本唯一出处 = scaffold；任务包/共享目录里的副本是构建产物，不算第二份。
SINGLE_HOME_PY="compose_paragraphs.py render.py validate_paragraphs.py"

die() { echo "❌ $*" >&2; exit 1; }
step() { echo; echo "── $* ──"; }

# ── 0. 本地自检（可选） ─────────────────────────────────────────────────────
if [ "$RUN_TESTS" = "1" ]; then
  step "0. 本地跑全套 selftest"
  bad=0
  for f in $TESTS; do
    if python "$f" >/dev/null 2>&1; then printf "  ✅ %s\n" "$f"; else printf "  ❌ %s\n" "$f"; bad=1; fi
  done
  [ "$bad" = "0" ] || die "本地自检有红的，先修再部署"
fi

# ── 1. 清点 ─────────────────────────────────────────────────────────────────
step "1. 清点要部署的文件"
missing=""
for f in $APP_PY $TESTS $TEST_FIXTURES $SCRIPTS $ASSETS $ROOT_FILES; do [ -f "$f" ] || missing="$missing $f"; done
[ -d scaffold ] || die "缺少 scaffold/"
[ -d model_ops ] || die "缺少 model_ops/"
[ -d donghua ] || die "缺少 donghua/"
[ -z "$missing" ] || echo "  ⚠️ 本地缺少（跳过）：$missing"

ssh -o ConnectTimeout=12 "$BOX" true 2>/dev/null || die "连不上 $BOX（ssh 配好了吗）"

# ── 1b. 本地 .sh 行尾符归一（LF） ───────────────────────────────────────────
step "1b. 本地 .sh 行尾符归一（LF）"
fixed=""
for f in scripts/*.sh scaffold/*.sh model_ops/*.sh; do
  [ -f "$f" ] || continue
  if file "$f" | grep -q CRLF; then sed -i 's/\r$//' "$f"; fixed="$fixed $f"; fi
done
[ -n "$fixed" ] && echo "  🔧 已转 LF：$fixed" || echo "  ✅ 本地 .sh 都已是 LF"
find app tests scripts scaffold model_ops donghua -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true

lhash() { tr -d '\r' < "$1" | md5sum | cut -d' ' -f1; }
rhash() { ssh "$BOX" "if [ -f '$1' ]; then tr -d '\r' < '$1' | md5sum | cut -d' ' -f1; fi"; }
rexists() { ssh "$BOX" "[ -e '$1' ] && echo yes || echo no"; }

# ── 2. --check ──────────────────────────────────────────────────────────────
if [ "$CHECK_ONLY" = "1" ]; then
  step "2. 只核对（不写）"
  fail=0
  check_one() {   # $1=本地文件  $2=盒子文件  $3=显示名
    local lmd rmd
    lmd=$(lhash "$1"); rmd=$(rhash "$2")
    if [ -z "$rmd" ]; then printf "  ❓ %-34s 盒子上没有\n" "${3:-$1}"; fail=1
    elif [ "$lmd" = "$rmd" ]; then printf "  ✅ %-34s %s\n" "${3:-$1}" "${lmd:0:8}"
    else printf "  ❌ %-34s 内容不同 %s vs %s\n" "${3:-$1}" "${lmd:0:8}" "${rmd:0:8}"; fail=1
    fi
  }
  for f in $APP_PY; do [ -f "$f" ] && check_one "$f" "$APP/$(basename "$f")" "app/$(basename "$f")"; done
  for f in $TESTS; do [ -f "$f" ] && check_one "$f" "$TESTS_DIR/$(basename "$f")" "tests/$(basename "$f")"; done
  for f in $TEST_FIXTURES; do [ -f "$f" ] && check_one "$f" "$TESTS_DIR/fixtures/$(basename "$f")" "tests/fixtures/$(basename "$f")"; done
  for f in $SCRIPTS; do [ -f "$f" ] && check_one "$f" "$SCRIPTS_DIR/$(basename "$f")" "scripts/$(basename "$f")"; done
  for f in $ASSETS; do [ -f "$f" ] && check_one "$f" "$ASSETS_DIR/$(basename "$f")" "assets/$(basename "$f")"; done
  for f in $ROOT_FILES; do [ -f "$f" ] && check_one "$f" "$LAB/$f" "$f"; done
  for f in $SHARE_TOOLS_PY; do [ -f "$f" ] && check_one "$f" "$TOOLS/$(basename "$f")" "报告工具/$(basename "$f")"; done
  for f in scaffold/*; do [ -f "$f" ] && check_one "$f" "$SCAFFOLD_DIR/$(basename "$f")" "scaffold/$(basename "$f")"; done
  for f in scaffold/*; do [ -f "$f" ] && check_one "$f" "$SHARE_SCAFFOLD/$(basename "$f")" "共享脚手架/$(basename "$f")"; done
  for f in model_ops/*; do [ -f "$f" ] && check_one "$f" "$OPS_DIR/$(basename "$f")" "model_ops/$(basename "$f")"; done
  [ -f "scaffold/$ENTRY" ] && check_one "scaffold/$ENTRY" "$SHARE/$ENTRY" "共享根/$ENTRY"
  echo
  [ "$fail" = "0" ] && echo "✅ 两边一致" || echo "⚠️ 有不一致 —— 跑 bash 部署.sh 同步"
  exit "$fail"
fi

# ── 3. 备份盒子上将被覆盖的文件 ─────────────────────────────────────────────
step "3. 备份盒子上将被覆盖的文件 → $BK"
{
  echo "mkdir -p '$BK/app' '$BK/tests' '$BK/tests/fixtures' '$BK/scripts' '$BK/assets' '$BK/报告工具' '$BK/脚手架' '$BK/model_ops' '$BK/donghua' '$BK/legacy_flat'"
  for f in $APP_PY; do echo "[ -f '$APP/$(basename "$f")' ] && cp -a '$APP/$(basename "$f")' '$BK/app/'"; done
  for f in $TESTS; do echo "[ -f '$TESTS_DIR/$(basename "$f")' ] && cp -a '$TESTS_DIR/$(basename "$f")' '$BK/tests/'"; done
  for f in $TEST_FIXTURES; do echo "[ -f '$TESTS_DIR/fixtures/$(basename "$f")' ] && cp -a '$TESTS_DIR/fixtures/$(basename "$f")' '$BK/tests/fixtures/'"; done
  for f in $SCRIPTS; do echo "[ -f '$SCRIPTS_DIR/$(basename "$f")' ] && cp -a '$SCRIPTS_DIR/$(basename "$f")' '$BK/scripts/'"; done
  for f in $ASSETS; do echo "[ -f '$ASSETS_DIR/$(basename "$f")' ] && cp -a '$ASSETS_DIR/$(basename "$f")' '$BK/assets/'"; done
  for f in $SHARE_TOOLS_PY; do echo "[ -f '$TOOLS/$(basename "$f")' ] && cp -a '$TOOLS/$(basename "$f")' '$BK/报告工具/'"; done
  echo "[ -d '$SCAFFOLD_DIR' ] && cp -a '$SCAFFOLD_DIR/.' '$BK/脚手架/'"
  echo "[ -d '$OPS_DIR' ] && cp -a '$OPS_DIR/.' '$BK/model_ops/'"
  echo "[ -d '$DONGHUA_DIR' ] && cp -a '$DONGHUA_DIR/.' '$BK/donghua/' 2>/dev/null || true"
  for f in $ROOT_FILES; do echo "[ -f '$LAB/$f' ] && cp -a '$LAB/$f' '$BK/'"; done
  echo "[ -f '$SHARE/$ENTRY' ] && cp -a '$SHARE/$ENTRY' '$BK/入口脚本.sh'"
  # 过渡期：旧扁平目录里的同名 .py/.sh 也留一份，回滚时不用找
  echo "for f in '$LAB'/*.py '$LAB'/*.sh; do [ -f \"\$f\" ] && cp -a \"\$f\" '$BK/legacy_flat/'; done 2>/dev/null || true"
} | ssh "$BOX" bash
ssh "$BOX" "ls '$BK' 2>/dev/null | head -20" | sed 's/^/  /'

# 备份轮转：只留最近 3 个
ssh "$BOX" "n=\$(ls -d '$RUNTIME_DIR/backups/deploy'/_backup_* 2>/dev/null | wc -l)
if [ \"\$n\" -gt 3 ]; then
  ls -d '$RUNTIME_DIR/backups/deploy'/_backup_* | sort | head -n \$((n-3)) | while read d; do rm -rf \"\$d\"; done
  echo \"  🧹 备份轮转：\$n → \$(ls -d '$RUNTIME_DIR/backups/deploy'/_backup_* 2>/dev/null | wc -l) 个\"
fi"

# ── 4. 传文件 ───────────────────────────────────────────────────────────────
step "4. 传文件"
ssh "$BOX" "mkdir -p '$APP' '$TESTS_DIR' '$TESTS_DIR/fixtures' '$SCRIPTS_DIR' '$ASSETS_DIR' '$CONFIG_DIR' '$RUNTIME_DIR/data' '$RUNTIME_DIR/logs' '$RUNTIME_DIR/state' '$RUNTIME_DIR/run' '$RUNTIME_DIR/backups' '$VENDOR_DIR' '$SCAFFOLD_DIR' '$OPS_DIR' '$DONGHUA_DIR' '$TOOLS' '$SHARE_SCAFFOLD'"
scp -q $APP_PY "$BOX:$APP/" || die "传 app/ 失败"
scp -q $TESTS "$BOX:$TESTS_DIR/" || die "传 tests/ 失败"
[ -n "$TEST_FIXTURES" ] && { scp -q $TEST_FIXTURES "$BOX:$TESTS_DIR/fixtures/" || die "传 tests/fixtures/ 失败"; }
scp -q $SCRIPTS "$BOX:$SCRIPTS_DIR/" || die "传 scripts/ 失败"
scp -q $ASSETS "$BOX:$ASSETS_DIR/" || die "传 assets/ 失败"
scp -q $ROOT_FILES "$BOX:$LAB/" || die "传 VERSION 失败"
scp -q $SHARE_TOOLS_PY "$BOX:$TOOLS/" || die "传共享 报告工具/ 失败"
scp -q -r scaffold/. "$BOX:$SCAFFOLD_DIR/" || die "传 scaffold/ 失败"
scp -q -r model_ops/. "$BOX:$OPS_DIR/" || die "传 model_ops/ 失败"
scp -q -r donghua/app donghua/datasets donghua/samples donghua/requirements.txt donghua/config.report-pc.example.json "$BOX:$DONGHUA_DIR/" || die "传 donghua/ 失败"
scp -q "scaffold/$ENTRY" "$BOX:$SHARE/$ENTRY" || die "传共享入口失败"
echo "  → app/ tests/ scripts/ assets/ scaffold/ model_ops/ donghua/"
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

# ── 5. 行尾符归一（盒子） ───────────────────────────────────────────────────
step "5. 行尾符归一（.sh 必须 LF）"
ssh "$BOX" "bad=0
for f in '$SCRIPTS_DIR'/*.sh '$SCAFFOLD_DIR'/*.sh '$OPS_DIR'/*.sh '$SHARE'/*.sh; do
  [ -f \"\$f\" ] || continue
  if file \"\$f\" | grep -q CRLF; then sed -i 's/\r\$//' \"\$f\"; echo \"  🔧 已转 LF: \$f\"; bad=1; fi
done
[ \"\$bad\" = 0 ] && echo '  ✅ 所有 .sh 都是 LF'
find '$APP' '$TESTS_DIR' '$SCRIPTS_DIR' '$SCAFFOLD_DIR' '$OPS_DIR' '$DONGHUA_DIR' -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true"

# ── 6. 逐项核对 ─────────────────────────────────────────────────────────────
step "6. 内容核对（忽略行尾符）"
fail=0
for f in $APP_PY; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$APP/$(basename "$f")")" ] || { echo "  ❌ app/$(basename "$f")"; fail=1; }; }; done
for f in $TESTS; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$TESTS_DIR/$(basename "$f")")" ] || { echo "  ❌ tests/$(basename "$f")"; fail=1; }; }; done
for f in $TEST_FIXTURES; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$TESTS_DIR/fixtures/$(basename "$f")")" ] || { echo "  ❌ tests/fixtures/$(basename "$f")"; fail=1; }; }; done
for f in $SCRIPTS; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$SCRIPTS_DIR/$(basename "$f")")" ] || { echo "  ❌ scripts/$(basename "$f")"; fail=1; }; }; done
for f in $ASSETS; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$ASSETS_DIR/$(basename "$f")")" ] || { echo "  ❌ assets/$(basename "$f")"; fail=1; }; }; done
for f in $ROOT_FILES; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$LAB/$f")" ] || { echo "  ❌ $f"; fail=1; }; }; done
for f in $SHARE_TOOLS_PY; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$TOOLS/$(basename "$f")")" ] || { echo "  ❌ 报告工具/$(basename "$f")"; fail=1; }; }; done
for f in scaffold/*; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$SCAFFOLD_DIR/$(basename "$f")")" ] || { echo "  ❌ scaffold/$(basename "$f")"; fail=1; }; }; done
for f in scaffold/*; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$SHARE_SCAFFOLD/$(basename "$f")")" ] || { echo "  ❌ 共享脚手架/$(basename "$f")"; fail=1; }; }; done
for f in model_ops/*; do [ -f "$f" ] && { [ "$(lhash "$f")" = "$(rhash "$OPS_DIR/$(basename "$f")")" ] || { echo "  ❌ model_ops/$(basename "$f")"; fail=1; }; }; done
[ -f "scaffold/$ENTRY" ] && { [ "$(lhash "scaffold/$ENTRY")" = "$(rhash "$SHARE/$ENTRY")" ] || { echo "  ❌ 共享根/$ENTRY"; fail=1; }; }
[ "$fail" = "0" ] && echo "  ✅ 全部一致" || die "核对不过 —— 上面的文件没传对，别继续"

# ── 7. 清理多余副本（只挪进备份） ───────────────────────────────────────────
step "7. 清理真正多余的副本（只挪进备份，不删）"
ssh "$BOX" "mkdir -p '$BK/多余副本'; moved=0
for f in $SINGLE_HOME_PY; do
  for p in '$APP/'\$f '$LAB/'\$f; do
    if [ -f \"\$p\" ]; then mv \"\$p\" '$BK/多余副本/'\$(basename \$p) && echo \"  📦 \$p → 备份\"; moved=1; fi
  done
done
if [ -f '$LAB/split_batch.py' ]; then mv '$LAB/split_batch.py' '$BK/多余副本/~/batterylab_split_batch.py' && echo '  📦 ~/batterylab/split_batch.py → 备份'; moved=1; fi
[ \"\$moved\" = 0 ] && echo '  ✅ 没有多余副本'"

# ── 8. 刷新共享目录 ─────────────────────────────────────────────────────────
step "8. 刷新共享目录（make_share）"
ssh "$BOX" "cd '$LAB' && python3 app/make_share.py --data-dir runtime/data --share-dir '$SHARE' --force" \
  | tail -4 | sed 's/^/  /'

echo
echo "✅ 部署完成"
echo "   备份：$BK"
echo "   下一步出报告： ssh $BOX 'cd $SHARE && bash $ENTRY 10-1 10-2'"
echo "   （体系/变量要填对时，先看 LABEL_A/LABEL_B 环境变量，见 AGENTS.md 七之三）"
