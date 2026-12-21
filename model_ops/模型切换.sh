#!/usr/bin/env bash
# Qwen3.6-35B-A3B-W4A8（容器 qwen36）启停；仅保留这一套模型，不再维护 27B。
#   bash 模型切换.sh check    核对 35B 权重是否完整（不碰容器）
#   bash 模型切换.sh start    启动 qwen36（等价旧 to-35b）
#   bash 模型切换.sh stop     停止并删除 qwen36 容器
#   bash 模型切换.sh restart  重建并启动 qwen36
#   bash 模型切换.sh status   看容器 + 12345 端口当前服务模型
set -u

IMG='harbor.iluvatar.com.cn:10443/saas/mr-bi150-5.0.1-x86-ubuntu24.04-py3.12-poc-vllm:0.31.0.qwen4-202612100002'
PORT=12345
JERRY=/home/admin/jerry
LAB=/home/admin/batterylab
OPS="$LAB/model_ops"
D36="$JERRY/Qwen3.6-35B-A3B-W4A8"
NAME=qwen36

say() { printf '%s\n' "$*"; }

wait_model() {
  say "  等模型加载（Qwen3.6-35B，约 2~4 分钟）…"
  for _ in $(seq 1 72); do
    if curl -s -m 5 "http://127.0.0.1:${PORT}/v1/models" 2>/dev/null | grep -q '"id"'; then
      say "  ✅ 已就绪：$(curl -s -m 5 "http://127.0.0.1:${PORT}/v1/models" | head -c 300)"
      return 0
    fi
    sleep 10
  done
  say "  ❌ 12 分钟还没起来，看日志： docker logs --tail 60 $NAME"
  return 1
}

stop_ctr() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
}

run_ctr() {
  local script="$OPS/启动_qwen36.sh"
  [ -f "$script" ] || { say "❌ 找不到启动脚本 $script（先跑 部署.sh）"; return 1; }
  [ -d "$D36" ] || { say "❌ 找不到权重目录 $D36"; return 1; }
  docker inspect "$IMG" >/dev/null 2>&1 || { say "❌ 本地没有镜像 $IMG（先 docker load）"; return 1; }
  stop_ctr
  docker run -d --name "$NAME" --network host --privileged \
    -v /dev:/dev \
    -v /usr/local/corex/lib64/libcuda.so.1:/usr/local/corex/lib64/libcuda.so.1:ro \
    -v /usr/local/corex/lib64/libcuda.so:/usr/local/corex/lib64/libcuda.so:ro \
    -v /usr/local/corex/lib64/libixml.so:/usr/local/corex/lib64/libixml.so:ro \
    -v /usr/local/corex/bin/ixsmi:/usr/local/corex/bin/ixsmi:ro \
    -v "$JERRY:$JERRY" -v "$LAB:$LAB" \
    --shm-size=16g \
    --restart=always --entrypoint bash "$IMG" "$script" >/dev/null
  wait_model
}

case "${1:-status}" in
  check)
    python3 "$(dirname "$0")/模型核对.py" "$D36"
    ;;
  start|to-35b|restart)
    python3 "$(dirname "$0")/模型核对.py" "$D36" || {
      say "❌ 权重不完整，先把权重传完再启动（反复跑 模型切换.sh check 直到通过）"; exit 1; }
    run_ctr
    ;;
  stop)
    stop_ctr
    say "已停止 $NAME"
    ;;
  status)
    docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}' | grep -E 'NAMES|qwen' || true
    say "12345 端口正在服务："
    curl -s -m 6 "http://127.0.0.1:${PORT}/v1/models" | head -c 400 || say "  （没起来 / 连不上）"
    say ""
    say "自检：python3 $OPS/模型自检.py"
    ;;
  *)
    say "用法：bash 模型切换.sh {check|start|stop|restart|status}"; exit 2 ;;
esac
