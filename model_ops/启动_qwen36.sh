#!/bin/bash
# Qwen3.6-35B-A3B-W4A8 的 vLLM 启动脚本 —— 启动参数的唯一出处。
# 容器 qwen36 由 `模型切换.sh` 通过 docker run 调本脚本启动。
#
# 外部参数依据（天数 TY1100/TY-BI150 官方镜像说明）：
#   https://ty-support.iluvatar.com.cn:10011/sol/TY/TY1100_NX/doc/html/6_image_info.html#vllm
#   - --tool-call-parser qwen3_coder：工具调用 tool_choice=auto 的上游要求
#   - --compilation_config mode=0：避免 kv-cache 初始化阶段 ArgsMismatchError
#   - enable_thinking 由 --default-chat-template-kwargs 统一控制
#   - 不要在续行参数中间插入 `#` 注释（会截断命令）
set -u
D35=/home/admin/jerry/Qwen3.6-35B-A3B-W4A8

exec python3 -m vllm.entrypoints.openai.api_server \
  --model "$D35" \
  --served-model-name Qwen3.6-35B-A3B-W4A8 \
  --default-chat-template-kwargs '{"enable_thinking": true}' \
  --trust-remote-code \
  --max-model-len 131072 \
  --max-num-seqs 1 \
  --gpu-memory-utilization 0.9 \
  --host 0.0.0.0 --port 12345 \
  --compilation_config '{"cudagraph_mode": "FULL_DECODE_ONLY", "mode": 0}' \
  --enable-prefix-caching \
  --enable-chunked-prefill \
  --enable-auto-tool-choice \
  --tool-call-parser qwen3_coder \
  --reasoning-parser qwen3 \
  -tp 1
