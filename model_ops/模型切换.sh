#!/usr/bin/env bash
# vllm4（Qwen4-35B-A3B-W4A8-E8H8）启停：容器名 vllm4，端口 12345。
#
#   bash 模型切换.sh start    启动 vllm4（先核对权重）
#   bash 模型切换.sh stop     停止并删除 vllm4 容器
#   bash 模型切换.sh restart  重建并启动
#   bash 模型切换.sh status   看容器状态 + 12345 端口在服务什么模型
#   bash 模型切换.sh check    只核对权重是否传完
set -u

IMG='harbor.iluvatar.com.cn:10443/saas/mr-bi150-5.0.1-x86-ubuntu24.04-py3.12-poc-vllm:0.31.0.qwen4-202612100002'
NAME=vllm4
PORT=12345
JERRY=/home/admin/jerry
LAB=/home/admin/batterylab
OPS="$LAB/model_ops"
D4="$JERRY/Qwen4-35B-A3B-W4A8-E8H8"
MOUNT_MODEL=/model/Qwen4-35B-A3B-W4A8-E8H8

say() { printf '%s\n' "$*"; }

wait_model() {
  say "  等模型加载（Qwen4 35B，可能需要数分钟）…"
  for _ in $(seq 1 120); do
    if curl -s -m 5 "http://127.0.0.1:${PORT}/v1/models" 2>/dev/null | grep -q '"id"'; then
      say "  ✅ 已就绪：$(curl -s -m 5 "http://127.0.0.1:${PORT}/v1/models" | head -c 300)"
      return 0
    fi
    sleep 10
  done
  say "  ❌ 20 分钟还没起来，看日志： docker logs --tail 80 $NAME"
  return 1
}

stop_ctr() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
}

run_ctr() {
  local script="$OPS/启动_qwen4.sh"
  [ -f "$script" ] || { say "❌ 找不到启动脚本 $script（先跑 部署.sh）"; return 1; }
  [ -d "$D4" ] || { say "❌ 找不到权重目录 $D4"; return 1; }
  docker inspect "$IMG" >/dev/null 2>&1 || { say "❌ 本地没有镜像 $IMG（先 docker load）"; return 1; }
  stop_ctr
  docker run -d --name "$NAME" --restart=always \
    --privileged --cap-add=ALL --net=host --pid=host \
    -v /dev:/dev \
    -v /usr/local/corex/lib64/libcuda.so.1:/usr/local/corex/lib64/libcuda.so.1:ro \
    -v /usr/local/corex/lib64/libcuda.so:/usr/local/corex/lib64/libcuda.so:ro \
    -v /usr/local/corex/lib64/libixml.so:/usr/local/corex/lib64/libixml.so:ro \
    -v /usr/local/corex/bin/ixsmi:/usr/local/corex/bin/ixsmi:ro \
    -v "$D4":"$MOUNT_MODEL":ro \
    -v "$LAB":"$LAB" \
    --shm-size=32g \
    --entrypoint bash "$IMG" "$script" >/dev/null
  wait_model
}

case "${1:-status}" in
  check)
    python3 "$(dirname "$0")/模型核对.py" "$D4"
    ;;
  start|restart)
    python3 "$(dirname "$0")/模型核对.py" "$D4" || {
      say "❌ 权重不完整，先把权重传完再启动（反复跑 模型切换.sh check 直到通过）"; exit 1; }
    run_ctr
    ;;
  stop)
    stop_ctr
    say "已停止 $NAME"
    ;;
  status)
    docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}' | grep -E "NAMES|$NAME" || true
    say "12345 端口正在服务："
    curl -s -m 6 "http://127.0.0.1:${PORT}/v1/models" | head -c 400 || say "  （没起来 / 连不上）"
    say ""
    say "自检：python3 $OPS/模型自检.py"
    ;;
  *)
    say "用法：bash 模型切换.sh {start|stop|restart|status|check}"; exit 2 ;;
esac
