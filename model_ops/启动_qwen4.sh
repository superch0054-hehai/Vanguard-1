#!/bin/bash
# Qwen4-35B-A3B-W4A8-E8H8 的 vLLM 启动脚本 —— **启动参数的唯一出处**。
# 容器 vllm4 由 `模型切换.sh` 按这里的参数启动（docker run 只挂目录 + 执行本脚本）。
# 依据：天数智芯技术人员提供的 Qwen4 服务启动命令；端口统一为平台约定的 12345。
set -u
export VLLM_ILU_PLE_TABLE_DEVICE=cpu

MODEL_DIR=/model/Qwen4-35B-A3B-W4A8-E8H8

exec vllm serve \
  --model "$MODEL_DIR" \
  --served-model-name Qwen4-35B-A3B-W4A8-E8H8 \
  --default-chat-template-kwargs '{"enable_thinking": false}' \
  --trust-remote-code \
  --max-model-len 102400 \
  --gpu-memory-utilization 0.95 \
  --max-num-seqs 1 \
  --host 0.0.0.0 --port 12345 \
  --compilation-config '{"cudagraph_mode":"FULL_DECODE_ONLY","mode":0}' \
  --speculative-config '{"method":"mtp","num_speculative_tokens":3,"index_share_for_mtp_iteration":true}' \
  --enable-auto-tool-choice \
  --tool-call-parser qwen4 \
  --reasoning-parser qwen4 \
  --mm-encoder-tp-mode data \
  --enable-chunked-prefill \
  -tp 1 \
  --limit-mm-per-prompt '{"image": 1}'
