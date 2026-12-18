#!/usr/bin/env bash
# check.sh —— 跑全部 tests/selftest*.py，只打印每套 PASS/FAIL + 失败套件的最后 20 行。
# 用法：bash scripts/check.sh            # 本地或盒子当前目录
#       bash scripts/check.sh --quiet    # 只打印失败与汇总（默认就是紧凑的）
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

TMP="$ROOT/runtime/tmp"
mkdir -p "$TMP"
n=0; fail=0; skip_records=0; skip_suites=0
SKIP_RE='^[[:space:]]*SKIP|\.\.\. skipped|^[[:space:]]*OK \(skipped=[0-9]+\)|^[[:space:]]*跳过：'
for f in "$ROOT"/tests/selftest*.py; do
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
