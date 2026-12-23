#!/usr/bin/env bash
# check.sh —— 跑 tests/selftest*.py，只打印每套 PASS/FAIL + 失败套件的最后 20 行。
# 用法：
#   bash scripts/check.sh                           # 全量（默认）
#   bash scripts/check.sh --quiet                   # 兼容旧参数（默认就是紧凑输出）
#   bash scripts/check.sh --only selftest_a.py [selftest_b.py ...]
#   bash scripts/check.sh --changed                 # 按 git 改动映射相关套件；映射不到则全量
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
# Windows 的 python3 常是 Microsoft Store 别名；优先用真正能 import sys 的那个。
if command -v python >/dev/null 2>&1 && python -c "import sys" >/dev/null 2>&1; then
  PY=python
elif command -v python3 >/dev/null 2>&1 && python3 -c "import sys" >/dev/null 2>&1; then
  PY=python3
else
  echo "❌ 找不到可用的 python/python3"; exit 2
fi

MODE=all
ONLY=()
while [ $# -gt 0 ]; do
  case "$1" in
    --quiet) shift ;;
    --only)
      MODE=only
      shift
      if [ $# -eq 0 ] || [ "${1#--}" != "$1" ]; then
        echo "❌ --only 后需要测试文件名（如 selftest_ui_ai.py）" >&2; exit 2
      fi
      while [ $# -gt 0 ] && [ "${1#--}" = "$1" ]; do
        ONLY+=("$1"); shift
      done
      ;;
    --changed) MODE=changed; shift ;;
    -h|--help)
      sed -n '2,9p' "$0"; exit 0 ;;
    *)
      echo "❌ 未知参数：$1" >&2
      echo "用法：bash scripts/check.sh [--only <selftest...> | --changed]" >&2
      exit 2 ;;
  esac
done

shopt -s nullglob
ALL=("$ROOT"/tests/selftest*.py)
shopt -u nullglob
[ "${#ALL[@]}" -gt 0 ] || { echo "❌ 找不到 tests/selftest*.py" >&2; exit 2; }

# 改动文件 → 相关测试套件。返回 1 表示无法可靠映射（调用方退化为全量）。
map_changed() {
  local p="$1" base
  case "$p" in
    tests/selftest*.py)
      base="$(basename "$p")"
      [ -f "$ROOT/tests/$base" ] && { echo "$base"; return 0; }
      return 1 ;;
    app/ui_ai.py)
      echo "selftest_ui_ai.py selftest_ui_routes.py selftest_ui_layout.py" ;;
    app/agent_client.py|app/agent_prompt.py|app/agent_transport.py|app/agent_guard.py|app/agent_trace.py)
      echo "selftest_agent_client.py selftest_agent_transport.py selftest_ui_ai.py" ;;
    app/agent_health.py) echo "selftest_agent_health.py selftest_observability.py" ;;
    app/agent_facts.py) echo "selftest_ui_ai.py selftest_agent_eval.py" ;;
    app/agent_evals.py) echo "selftest_agent_eval.py" ;;
    app/mcp_actions.py|app/mcp_sync.py|app/mcp_auth.py)
      echo "selftest_mcp_auth.py selftest_ui_ai.py selftest_observability.py selftest_agent_health.py" ;;
    app/chat_routes.py|app/chat_sessions.py|app/answer_receipt.py)
      echo "selftest_chat_sessions.py selftest_ui_ai.py selftest_answer_receipt.py selftest_write_auth.py" ;;
    app/console.py)
      echo "selftest_console.py selftest_console_snapshot.py selftest_ui_ai.py selftest_ui_routes.py selftest_ui_layout.py selftest_write_auth.py" ;;
    app/ui/pages/steps.py) echo "selftest_step_routes.py selftest_ui_layout.py selftest_ui_routes.py" ;;
    app/ui/*) echo "selftest_ui_layout.py selftest_ui_models.py selftest_ui_routes.py selftest_ui_ai.py" ;;
    app/collector.py)
      echo "selftest_collector.py selftest_collector_state.py selftest_channel_ledger.py selftest_grid_live_v2.py selftest_live_aggregator.py selftest_control_queue.py selftest_startstop.py" ;;
    app/control.py|app/control_routes.py|app/control_queue.py)
      echo "selftest_control.py selftest_control_queue.py selftest_write_auth.py" ;;
    app/startstop_queue.py) echo "selftest_startstop.py" ;;
    app/probe.py|app/analysis_data.py|app/figures.py|app/figures_mpl.py|app/report_pack.py|app/report_build.py|app/validate.py)
      echo "selftest_analysis.py selftest_analysis_pipeline.py selftest_report.py selftest_report_safety.py selftest_figures.py selftest_figures_mpl.py selftest_validate.py" ;;
    app/normalized.py|app/measurement_contract.py|app/adapters/*|app/data_contract.py|app/data_quality.py|app/dataset_access.py)
      echo "selftest_measurement_contract.py selftest_normalized.py selftest_analysis.py selftest_analysis_pipeline.py selftest_snapshot_mapping.py selftest_data_quality.py selftest_dataset_access.py selftest_console_snapshot.py selftest_detail_snapshot.py" ;;
    app/td_*.py) echo "selftest_tdengine.py selftest_export.py selftest_observability.py" ;;
    app/guard.py) echo "selftest_guard.py" ;;
    app/soh_view.py|app/dataset_info.py|app/views_home.py)
      echo "selftest_soh_display.py selftest_ui_ai.py" ;;
    app/donghua_proxy.py) echo "selftest_donghua.py" ;;
    app/instruments.py|app/grid_live.py|app/live_aggregator.py)
      echo "selftest_instruments.py selftest_grid_live_v2.py selftest_live_aggregator.py" ;;
    app/context_budget.py) echo "selftest_ui_ai.py selftest_agent_health.py" ;;
    app/write_auth.py) echo "selftest_write_auth.py selftest_console.py selftest_ui_ai.py" ;;
    app/make_share.py) echo "selftest_make_share.py selftest_deploy.py" ;;
    app/reports_service.py|app/report_lease.py|app/export_review.py|app/reconcile.py)
      echo "selftest_report.py selftest_report_history.py selftest_report_safety.py selftest_observability.py" ;;
    app/asr_once.py) echo "selftest_ui_ai.py" ;;
    app/paths.py)
      echo "selftest_runtime.py selftest_console.py selftest_ui_models.py" ;;
    scripts/check.sh|部署.sh)
      echo "selftest_check_sh.py selftest_deploy.py selftest_delivery.py selftest_repo_rules.py" ;;
    README.md|docs/*|config/README.md|model_ops/README.md|.gitignore)
      echo "selftest_repo_rules.py" ;;
    scripts/*.sh|scripts/check_delivery.py)
      echo "selftest_service.py selftest_runtime.py selftest_deploy.py selftest_delivery.py selftest_repo_rules.py" ;;
    config/mappings/*)
      echo "selftest_measurement_contract.py selftest_normalized.py selftest_analysis_pipeline.py selftest_snapshot_mapping.py" ;;
    config/step_library/*)
      echo "selftest_step_library.py selftest_step_routes.py selftest_deploy.py" ;;
    config/devices.json)
      echo "selftest_instruments.py selftest_deploy.py selftest_ui_models.py" ;;
    assets/battery_grid_web.html|assets/ui/*)
      echo "selftest_battery_grid_web.py selftest_ui_layout.py selftest_ui_routes.py selftest_ui_ai.py" ;;
    scaffold/*)
      echo "selftest_report.py selftest_report_safety.py selftest_report_history.py selftest_report_mass.py selftest_analysis_pipeline.py" ;;
    model_ops/*)
      echo "selftest_agent_config.py selftest_agent_health.py selftest_observability.py" ;;
    donghua/*)
      echo "selftest_donghua.py selftest_delivery.py selftest_deploy.py" ;;
    VERSION) echo "selftest_runtime.py selftest_deploy.py" ;;
    app/*.py)
      base="$(basename "$p" .py)"
      [ -f "$ROOT/tests/selftest_${base}.py" ] && { echo "selftest_${base}.py"; return 0; }
      return 1 ;;
    *) return 1 ;;
  esac
  return 0
}

SELECTED=()
case "$MODE" in
  all)
    SELECTED=("${ALL[@]}")
    ;;
  only)
    declare -A PICK=()
    for pat in "${ONLY[@]}"; do
      matched=0
      for f in "${ALL[@]}"; do
        name="$(basename "$f")"
        case "$name" in
          "$pat"|"$pat.py"|$pat) PICK["$name"]=1; matched=1 ;;
        esac
      done
      [ "$matched" = 1 ] || { echo "❌ --only 没有匹配到套件：$pat" >&2; exit 2; }
    done
    for f in "${ALL[@]}"; do
      name="$(basename "$f")"
      [ -n "${PICK[$name]:-}" ] && SELECTED+=("$f")
    done
    ;;
  changed)
    git rev-parse --git-dir >/dev/null 2>&1 || { echo "❌ --changed 需要在 git 仓库里运行" >&2; exit 2; }
    CHANGED="$( { git diff --name-only HEAD -- 2>/dev/null; git ls-files --others --exclude-standard 2>/dev/null; } | sort -u )"
    [ -n "$CHANGED" ] || { echo "❌ 没有检测到改动；全量检查请直接运行 bash scripts/check.sh" >&2; exit 2; }
    declare -A PICK=()
    need_all=0
    while IFS= read -r p; do
      [ -n "$p" ] || continue
      if mapped="$(map_changed "$p")"; then
        for n in $mapped; do
          if [ -f "$ROOT/tests/$n" ]; then PICK["$n"]=1; else need_all=1; fi
        done
      else
        echo "→ 改动无法精确映射到单测：$p"
        need_all=1
      fi
    done <<< "$CHANGED"
    if [ "$need_all" = 1 ]; then
      echo "→ 退化为全量检查"
      SELECTED=("${ALL[@]}")
    else
      for f in "${ALL[@]}"; do
        name="$(basename "$f")"
        [ -n "${PICK[$name]:-}" ] && SELECTED+=("$f")
      done
      echo "改动文件：$(printf '%s' "$CHANGED" | tr '\n' ' ')"
      echo "按改动选择套件：${#SELECTED[@]} 个"
    fi
    ;;
esac

TMP="$ROOT/runtime/tmp"
mkdir -p "$TMP"
n=0; fail=0; skip_records=0; skip_suites=0
SKIP_RE='^[[:space:]]*SKIP|\.\.\. skipped|^[[:space:]]*OK \(skipped=[0-9]+\)|^[[:space:]]*跳过：'
for f in "${SELECTED[@]}"; do
  [ -f "$f" ] || continue
  n=$((n + 1))
  name="$(basename "$f")"
  out="$TMP/check_$name.log"
  if "$PY" "$f" >"$out" 2>&1; then
    printf "PASS %s\n" "$name"
    if grep -aqE "$SKIP_RE" "$out"; then
      skip_suites=$((skip_suites + 1))
      while IFS= read -r line; do
        line="${line%$'\r'}"
        [ -n "$line" ] || continue
        printf "SKIP %s: %s\n" "$name" "$line"
        skip_records=$((skip_records + 1))
      done <<< "$(grep -aE "$SKIP_RE" "$out")"
    fi
    rm -f "$out"
  else
    printf "FAIL %s\n" "$name"
    tail -n 20 "$out" | sed 's/^/    /'
    fail=$((fail + 1))
  fi
done
echo "--------------------------------"
printf "SKIP 输出记录 %d 条，含SKIP套件 %d 个\n" "$skip_records" "$skip_suites"
echo "套件 $n，失败 $fail"
[ "$fail" -eq 0 ]
