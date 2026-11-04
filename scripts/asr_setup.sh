#!/usr/bin/env bash
# asr_setup.sh —— 一次性安装本地语音识别（OpenVINO Whisper base int8）。
#   Windows(Git Bash):  bash asr_setup.sh --fetch     # 下轮子+模型到 _asr_bundle/
#   盒子:              bash asr_setup.sh --install   # 建 .venv_asr、装轮子、放模型、自检
#   盒子:              bash asr_setup.sh --check
#
# ★ 为什么分两段：盒子对 pypi/HuggingFace 的 HTTPS 不通（证书校验失败/超时），
#   只能在 Windows 下好再传；模型从 ModelScope 取（Windows 可达）。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUNDLE="$ROOT/vendor/asr_bundle"
PKGS="$ROOT/vendor/asr_pkgs"
MODEL_NAME="${ASR_MODEL_NAME:-whisper-small-int8-ov}"
MODEL="$ROOT/vendor/asr/$MODEL_NAME"
MODEL_REPO="OpenVINO/$MODEL_NAME"
BUNDLE_MODEL="$BUNDLE/model_$MODEL_NAME"

die(){ echo "❌ $*" >&2; exit 1; }
say(){ echo "  $*"; }

fetch(){
  command -v python >/dev/null 2>&1 || command -v python3 >/dev/null 2>&1 \
    || die "需要 python（Windows 上装 Python 后重试）"
  PY=$(command -v python 2>/dev/null || command -v python3)
  mkdir -p "$BUNDLE/wheels" "$BUNDLE_MODEL"
  say "下载 cp311 manylinux 轮子 → $BUNDLE/wheels"
  "$PY" -m pip download --only-binary=:all: --platform manylinux2014_x86_64 \
      --python-version 311 --implementation cp --abi cp311 --dest "$BUNDLE/wheels" \
      openvino openvino-genai openvino-tokenizers numpy || die "pip download 失败"
  say "从 ModelScope 取 $MODEL_NAME → $BUNDLE_MODEL"
  "$PY" - "$BUNDLE_MODEL" "$MODEL_REPO" <<'PY' || die "模型下载失败"
import json, sys, urllib.request
from pathlib import Path

out, repo = Path(sys.argv[1]), sys.argv[2]
api = f"https://modelscope.cn/api/v1/models/{repo}/repo/files?Revision=master"
req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
data = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
files = (data.get("Data") or {}).get("Files") or []
if not files:
    raise SystemExit("ModelScope 返回的文件列表是空的（API 形状变了？）")
for f in files:
    p = f.get("Path") or ""
    if not p or f.get("Type") == "tree" or p.startswith("."):
        continue
    url = f"https://modelscope.cn/models/{repo}/resolve/master/{p}"
    dst = out / p
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(r, timeout=180) as src, open(dst, "wb") as dstf:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            dstf.write(chunk)
    print("  ", p, dst.stat().st_size)
PY
  say "完成：把整个 vendor/asr_bundle/ 与 scripts/asr_setup.sh、app/asr_once.py 一起传上盒子"
}

install(){
  [ -d "$BUNDLE/wheels" ] || die "缺少 $BUNDLE/wheels（先在 Windows 跑 --fetch 并传上来）"
  [ -d "$BUNDLE_MODEL" ] || die "缺少 $BUNDLE_MODEL（先跑 --fetch）"
  # ★ 盒子没有 python3-venv（ensurepip 不可用，也不能 sudo）：
  #   用系统 pip 的 --target 装到独立目录，**不动系统 site-packages**。
  rm -rf "$PKGS"; mkdir -p "$PKGS"
  python3 -m pip install --no-index --no-warn-script-location --find-links "$BUNDLE/wheels" --target "$PKGS" openvino openvino-genai openvino-tokenizers numpy || die "装轮子失败"
  mkdir -p "$(dirname "$MODEL")"
  rm -rf "$MODEL"
  cp -a "$BUNDLE_MODEL" "$MODEL"
  say "自检（1 秒静音，只证明管线能跑）"
  OMP_NUM_THREADS=2 python3 "$ROOT/app/asr_once.py" --selftest --model "$MODEL" || die "自检失败：看上面的 JSON error（模型 layout 不兼容就按 spec §4.5 换导出方式）"
}

check(){
  [ -d "$PKGS" ] || die "依赖目录不存在：$PKGS（先跑 --install）"
  PYTHONPATH="$PKGS" python3 -c "import openvino_genai as g; print('openvino_genai', getattr(g,'__version__','?'))" || die "openvino_genai 导入失败"
  [ -d "$MODEL" ] || die "模型目录不存在：$MODEL"
  find "$MODEL" -maxdepth 1 -name 'openvino_*' | grep -q . || die "模型目录里没有 openvino_* 文件"
  [ -f "$HERE/asr_once.py" ] || die "缺 app/asr_once.py"
  say "✅ 检查通过（没有做任何修改）"
}

case "${1:-}" in
  --fetch) fetch ;;
  --install) install ;;
  --check) check ;;
  *) echo "用法：bash asr_setup.sh --fetch | --install | --check" >&2; exit 2 ;;
esac
