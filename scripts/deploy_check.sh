#!/usr/bin/env bash
# deploy_check.sh —— 只跑 部署.sh --check，并过滤成十几行（本地工具；盒子上没有 部署.sh）。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
if [ ! -f "$ROOT/部署.sh" ]; then
  echo "仅本地可用：盒子上没有 部署.sh"
  exit 0
fi
TMP="$ROOT/runtime/tmp"
mkdir -p "$TMP"
out="$TMP/deploy_check.log"
if bash "$ROOT/部署.sh" --check >"$out" 2>&1; then rc=0; else rc=$?; fi
if [ "$rc" -eq 0 ]; then
  tail -n 1 "$out"
else
  grep -E "❌|⚠️|有不一致" "$out" | head -30
  tail -n 1 "$out"
fi
exit "$rc"
