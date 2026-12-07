#!/usr/bin/env bash
# 模型切换：Qwen3.6-35B-A3B-W4A8（新，容器 qwen36） ↔ Qwen3.8-27B-AWQ-INT4（旧，容器 qwen38）
#
#   bash 模型切换.sh check     只核对 35B 权重是否传完（不碰任何容器）
#   bash 模型切换.sh to-35b    停 27B → 起 35B（先自动 check，权重不完整就拒绝切换）
#   bash 模型切换.sh to-27b    切回 27B（容器不在就按原参数重建）
#   bash 模型切换.sh status    看容器状态 + 12345 端口在服务哪个模型
#
# ★ 2026-10-13 修正（这次最要紧的一处）：
#   原来这里把一长串 vLLM 参数**内联**在 docker run 里，而实际在跑的 qwen36 容器是用
#   启动_qwen36.sh 起的 —— 两处参数**不一致**（内联那份少了 --served-model-name 的旧名
#   别名、也少了 --default-chat-template-kwargs 关思考）。用内联那条路切一次，就会
#   退化成"思考不关（content 空）+ 报告链路按旧模型名请求 404"。
#   现在：**docker run 只负责挂目录 + 执行脚本**，参数只在 启动_qwen36.sh / 启动_qwen38.sh
#   里（唯一出处）—— 两条路天然一致，不会再漂。
#
# 为什么"同一时刻只跑一个"：卡是 32 GB，27B 权重就占 19 GB + KV 7.7 GB，两个放不下
# （用户 2026-10-13 拍板：换成新模型常驻）。两个容器都不删 —— 切换就是 stop/run，随时可回退。
# ★ 2026-12-04：OPS 由 `模型运维` 改为 `model_ops` —— 盒子上目录已是英文名，旧路径会让
#   to-35b/to-27b 报"找不到启动脚本"（qwen36 容器的 Cmd 仍指着旧路径，重建时才暴露）。
set -u

IMG='harbor.iluvatar.com.cn:10443/saas/mr-bi150-4.4.0-x86-ubuntu20.04-py3.10-poc-vllm-omni:v1.1.1'
PORT=12345
JERRY=/home/admin/jerry
LAB=/home/admin/batterylab
OPS="$LAB/model_ops"                    # 本脚本与两个启动脚本的家（由 部署.sh 送上来的英文目录名）
D35="$JERRY/Qwen3.6-35B-A3B-W4A8"
NAME35=qwen36
NAME27=qwen38

say() { printf '%s\n' "$*"; }

wait_model() {   # 等 /v1/models 起来（最长 12 分钟）
  say "  等模型加载（装 11 GB MoE 大约 2-4 分钟）…"
  for _ in $(seq 1 72); do
    if curl -s -m 5 "http://127.0.0.1:${PORT}/v1/models" 2>/dev/null | grep -q '"id"'; then
      say "  ✅ 已就绪：$(curl -s -m 5 "http://127.0.0.1:${PORT}/v1/models" | head -c 200)"
      return 0
    fi
    sleep 10
  done
  say "  ❌ 12 分钟还没起来，看日志： docker logs --tail 60 $1"
  return 1
}

# 起容器：**只挂目录 + 执行启动脚本**（参数不在这里，避免两处漂）
run_ctr() {   # $1=容器名 $2=启动脚本 $3=权重目录
  local name="$1" script="$2" dir="$3"
  [ -f "$script" ] || { say "❌ 找不到启动脚本 $script（先跑 部署.sh）"; return 1; }
  [ -d "$dir" ]    || { say "❌ 找不到权重目录 $dir"; return 1; }
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker run -d --name "$name" --network host --privileged \
    -v /dev:/dev -v "$JERRY:$JERRY" -v "$LAB:$LAB" \
    --shm-size=16g \
    --restart=always "$IMG" /bin/bash "$script" >/dev/null
  wait_model "$name"
}

case "${1:-status}" in
  check)
    python3 "$(dirname "$0")/模型核对.py" "$D35"
    ;;

  to-35b)
    python3 "$(dirname "$0")/模型核对.py" "$D35" || {
      say "❌ 权重不完整，先把权重传完再切（反复跑 `模型切换.sh check` 直到通过）"; exit 1; }
    say "① 停 27B（先摘掉 always 重启策略，免得 Docker 把它又拉起来）"
    docker update --restart=no "$NAME27" >/dev/null 2>&1 || true
    docker stop "$NAME27" >/dev/null 2>&1 || true
    say "② 起 35B（同一个天数镜像、host 网络 + /dev 挂载，端口 ${PORT}）"
    run_ctr "$NAME35" "$OPS/启动_qwen36.sh" "$D35"
    ;;

  to-27b)
    say "① 停 35B"
    docker rm -f "$NAME35" >/dev/null 2>&1 || true
    say "② 起回 27B（恢复 always 重启策略）"
    docker start "$NAME27" >/dev/null 2>&1 && wait_model "$NAME27" || {
      say "  容器不在了 / 起不来，按 启动_qwen38.sh 重建："
      docker update --restart=always "$NAME27" >/dev/null 2>&1 || true
      run_ctr "$NAME27" "$OPS/启动_qwen38.sh" "$JERRY/Qwen3.8-27B-AWQ-INT4"
    }
    ;;

  status)
    docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Image}}' | grep -E 'qwen|NAME' || true
    say "12345 端口正在服务："
    curl -s -m 6 "http://127.0.0.1:${PORT}/v1/models" | head -c 300 || say "  （没起来 / 连不上）"
    say ""
    say "自检（别名 / 关思考 / 速度）：python3 $(dirname "$0")/模型自检.py"
    ;;

  *)
    say "用法：bash 模型切换.sh {check|to-35b|to-27b|status}"; exit 2 ;;
esac
