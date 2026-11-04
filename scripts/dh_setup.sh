#!/usr/bin/env bash
# dh_setup.sh —— 东华工作台的盒子依赖（一次性）。
#   Windows(Git Bash):  bash dh_setup.sh --fetch     # 下 cp311 manylinux 轮子到 _dh_bundle/wheels
#   盒子:              bash dh_setup.sh --install   # 装到 ~/batterylab/.dh_pkgs（不动系统 Python）
#   盒子:              bash dh_setup.sh --check
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="$ROOT/vendor/dh_bundle"
PKGS="$ROOT/vendor/dh_pkgs"
MODEL="$ROOT/donghua"
PY_DEPS="numpy scipy matplotlib fastapi uvicorn jinja2 pypdfium2 pillow"
die(){ echo "❌ $*" >&2; exit 1; }
say(){ echo "  $*"; }

fetch(){
  command -v python >/dev/null 2>&1 || command -v python3 >/dev/null 2>&1 || die "需要 python"
  PY=$(command -v python 2>/dev/null || command -v python3)
  mkdir -p "$BUNDLE/wheels"
  say "下载 cp311 manylinux 轮子 → $BUNDLE/wheels"
  "$PY" -m pip download --only-binary=:all: --platform manylinux2014_x86_64 \
      --python-version 311 --implementation cp --abi cp311 --dest "$BUNDLE/wheels" \
      $PY_DEPS || die "pip download 失败"
}

install(){
  [ -d "$BUNDLE/wheels" ] || die "缺少 $BUNDLE/wheels（先在 Windows 跑 --fetch 并传上来）"
  rm -rf "$PKGS"; mkdir -p "$PKGS"
  python3 -m pip install --no-index --no-warn-script-location \
      --find-links "$BUNDLE/wheels" --target "$PKGS" $PY_DEPS || die "装轮子失败"
  mkdir -p "$MODEL/cache" "$MODEL/jobs" "$MODEL/datasets" "$MODEL/logs" "$MODEL/run"
  say "✅ 依赖已装到 $PKGS"
}

check(){
  [ -d "$PKGS" ] || die "依赖目录不存在：$PKGS（先跑 --install）"
  PYTHONPATH="$PKGS" python3 -c "import numpy,scipy,matplotlib,fastapi,uvicorn,jinja2,pypdfium2; print('imports ok')" \
      || die "依赖导入失败"
  MPLCONFIGDIR="$ROOT/runtime/mplconfig" PYTHONPATH="$PKGS" python3 - <<'PY' || die "matplotlib 出图失败"
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.plot([1,2,3],[1,4,9]); plt.savefig("/tmp/mpl_dh_check.png", dpi=80)
print("plot ok")
PY
  [ -f "$MODEL/app/app.py" ] || die "缺 donghua/app/app.py"
  say "✅ 检查通过（没有做任何修改）"
}

case "${1:-}" in
  --fetch) fetch ;;
  --install) install ;;
  --check) check ;;
  *) echo "用法：bash dh_setup.sh --fetch | --install | --check" >&2; exit 2 ;;
esac
