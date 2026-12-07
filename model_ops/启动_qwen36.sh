#!/bin/bash
# Qwen3.6-35B-A3B-W4A8 的 vLLM 启动脚本 —— **启动参数的唯一出处**。
#
# 谁在用：容器 qwen36 就是这么起的（`模型切换.sh to-35b` → docker run … bash 本脚本）。
# 想在前台/调试，直接进容器跑它也一样。
#
# 依据：天数 TY1100/TY-BI150 官方镜像说明（doc 6_image_info.html#vllm）——
#   https://ty-support.iluvatar.com.cn:10011/sol/TY/TY1100_NX/doc/html/6_image_info.html#vllm
#   与本脚本的对应关系：
#     ① 三个环境变量取自该文档（VLLM_W8A8_MOE_USE_W4A8 只对 W4A8 模型）；
#     ② --compilation_config …"mode": 0 —— 不关编译时 torch/dynamo 会在 kv-cache
#        初始化阶段炸 ArgsMismatchError（我们实测崩过 8 次）；
#     ③ --enable-prefix-caching —— 文档每个示例都带；--gpu-memory-utilization 0.9
#        也是文档给的（不写默认也是 0.9，写出来免得以后猜）。
#
# ⚠️ 四个"踩过，别改回去"的点：
#   · **不要设 LD_PRELOAD**：老 27B 那条路径写的 libgomp-d22c30c5.so.1.0.0 在镜像里
#     根本不存在（实际叫 libgomp-a34b3233.so.1.0.0），一直 preload 失败（27B 日志里
#     181 条 ld.so 报错），既没生效也不影响运行 —— 去掉是净化，不是降级。
#   · **--served-model-name 同时挂两个名字**：报告链路（write_ai_sections.py）请求的是
#     旧名 Qwen3.8-27B-AWQ-INT4。等确认报告改口用新名字后，可以去掉这个别名。
#   · **enable_thinking 关在服务端**：本模型默认开着思考，实测每次请求把预算烧在思考上、
#     content 为空（finish_reason=length）。服务端全局关掉，调用方一个字都不用改
#     （写法必须是 --default-chat-template-kwargs，见 模型自检.py 的 thinking 探针）。
#   · **max-num-seqs 1**：单用户场景够用；文档示例写 8，那是给多并发用的。
#   · **★ 工具调用必须开着**（2026-10-15 加）：Agent（QwenPaw，8088 那个）带工具去问模型时
#     用的是 `tool_choice: "auto"`，服务端少这两个参数就**每一轮都当场失败**，错误原文
#     `"auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser to be set`
#     （agent 那边表现为 status=failed / MODEL_EXECUTION_ERROR，看起来像"模型坏了"）。
#     取值照天数 TY1100 镜像文档：`--tool-call-parser qwen3_coder`。
#     ⚠️ 别用"在续行的参数中间插一行 # 注释"的写法 —— `#` 会把那条命令**截断**，
#        后面的参数会变成独立命令（`--enable-auto-tool-choice: command not found`）。
#        说明写在这里，参数行保持干净。
#
# ★ 2026-12-04 扩窗口（用户拍板）：--max-model-len 65536 → 131072。
#   依据：/metrics 实测 KV 池 285,888 token（kv_cache_size_tokens），131072 只占 46%，
#   不加显存；QwenPaw 账面 max_input_length=131072，压缩点 0.8×≈104,858，正好对齐。
#   回滚：把下面参数改回 65536，再 `bash 模型切换.sh to-35b` 重建容器。
#
# 可选提速（未启用，要用先量）：文档说 W4A8 **支持 MTP 投机解码**，可加
#   --speculative-config '{"method":"qwen3_5_mtp","num_speculative_tokens": 4}'
#   用 `python3 模型自检.py bench` 对比前后 tok/s 再决定（35B-A3B-**AWQ** 不支持，别照抄）。
set -u
D35=/home/admin/jerry/Qwen3.6-35B-A3B-W4A8

export VLLM_ENFORCE_CUDA_GRAPH=1
export VLLM_KV_DISABLE_CROSS_GROUP_SHARE=1
export VLLM_W8A8_MOE_USE_W4A8=1     # ★ 文档：W4A8 模型专用（2026-10-13 补上）

exec python3 -m vllm.entrypoints.openai.api_server \
  --model "$D35" \
  --served-model-name Qwen3.6-35B-A3B-W4A8 Qwen3.8-27B-AWQ-INT4 \
  --default-chat-template-kwargs '{"enable_thinking": false}' \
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
  -tp 1
