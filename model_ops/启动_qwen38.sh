#!/bin/bash
# Qwen3.8-27B-AWQ-INT4 的 vLLM 启动脚本（旧模型，容器名 qwen38，**保留可回退**）。
#
# 这份参数是 27B 容器 qwen38 长期在跑的原始参数，原样搬进仓库当"唯一出处"——
# 以后再切回 27B 时，`模型切换.sh to-27b` 执行的就是这一份，不再有"盒子上那份是不是最新的"。
#
# ⚠️ 与 35B 那份的差别（都是有原因的，别"顺手统一"）：
#   · max-model-len 120000（27B 支持更长上下文；35B 那份是 65536）
#   · 带 --enable-auto-tool-choice / --tool-call-parser qwen3_coder / --reasoning-parser qwen3
#   · 没有 --default-chat-template-kwargs：27B 的"关思考"当年是在 QwenPaw 那层配的
#     （见 AGENTS.md §四），**换 35B 后改成写在 vLLM 启动参数里**了。
#   · LD_PRELOAD 那条路径在镜像里不存在（实际叫 libgomp-a34b3233.so.1.0.0），
#     一直 preload 失败 —— 保留原样只为"回退时与当年一致"，不修。
set -u
D27=/home/admin/jerry/Qwen3.8-27B-AWQ-INT4
LD_PRELOAD_OLD='/usr/local/lib/python3.10/site-packages/scikit_learn.libs/libgomp-d22c30c5.so.1.0.0'

export VLLM_KV_DISABLE_CROSS_GROUP_SHARE=1
export VLLM_ENFORCE_CUDA_GRAPH=1
export LD_PRELOAD="$LD_PRELOAD_OLD"

exec python3 -m vllm.entrypoints.openai.api_server \
  --model "$D27" \
  --served-model-name Qwen3.8-27B-AWQ-INT4 \
  --trust-remote-code \
  --max-model-len 120000 \
  --max-num-seqs 1 \
  --host 0.0.0.0 --port 12345 \
  --compilation_config '{"cudagraph_mode": "FULL_DECODE_ONLY", "mode": 0}' \
  --enable-prefix-caching \
  --enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser qwen3 \
  --enable-chunked-prefill \
  -tp 1
