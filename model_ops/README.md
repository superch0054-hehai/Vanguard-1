# 模型运维（vLLM 容器）

盒子上本地大模型的启停、核对与自检。报告链路（`报告任务_脚手架/write_ai_sections.py`）
写判断正文时调的就是它。

## 现状

| 项 | 值 |
|---|---|
| 在服务的模型 | **`Qwen3.6-35B-A3B-W4A8`**（容器 `qwen36`） |
| 端口 | `12345`（`http://127.0.0.1:12345/v1`），OpenAI 兼容 |
| 镜像 | `harbor.iluvatar.com.cn:10443/saas/mr-bi150-5.0.1-x86-ubuntu24.04-py3.12-poc-vllm:0.31.0.qwen4-202612100002`（已实测兼容 Qwen3.6；旧 4.4.0 镜像不再需要） |
| 权重目录 | `/home/admin/jerry/Qwen3.6-35B-A3B-W4A8` |
| 思考 | 服务端默认开启：`--default-chat-template-kwargs '{"enable_thinking": true}'`；Qwen3.6 模板只支持开/关，没有 low/high 档位 |
| 上下文 | `--max-model-len 131072` |
| 并发 | `--max-num-seqs 1` |
| 其他模型 | Qwen3.8-27B（`qwen38`）与 Qwen4（`vllm4`）均已不再使用 |

> 说明：Qwen3.6 的 Jinja 模板只识别 `enable_thinking`（布尔），不支持 Qwen4 那种
> `reasoning_effort=low/high/xhigh`。因此这里只能“开/关思考”；当前保持开启，
> 并用 `max_tokens=4096` 防止答案被截断。

## 这里的文件

| 文件 | 干什么 |
|---|---|
| `启动_qwen36.sh` | **启动参数的唯一出处**；容器 `qwen36` 由 `模型切换.sh` 启动它就位 |
| `模型切换.sh` | `check` / `start` / `stop` / `restart` / `status`（兼容旧 `to-35b`） |
| `模型核对.py` | 权重完整性（分片数 + 每片自校验 + 必需文件）—— 启动前闸门 |
| `模型自检.py` | 服务起来后能不能用：模型列表 / 模型名 / 思考 / 速度 / 长提示首字 |

## 常用命令

```bash
bash ~/batterylab/model_ops/模型切换.sh check
bash ~/batterylab/model_ops/模型切换.sh restart
python3 ~/batterylab/model_ops/模型自检.py
```

## 参数依据

天数官方镜像说明 `6_image_info.html#vllm`：
<https://ty-support.iluvatar.com.cn:10011/sol/TY/TY1100_NX/doc/html/6_image_info.html#vllm>

- 模型来源：`https://modelscope.cn/models/iluvatar-corex/Qwen3.6-35B-A3B-W4A8`
- 三个环境变量：`VLLM_ENFORCE_CUDA_GRAPH=1`、`VLLM_KV_DISABLE_CROSS_GROUP_SHARE=1`、
  `VLLM_W8A8_MOE_USE_W4A8=1`（仅 W4A8 模型）
- `--compilation_config '{"cudagraph_mode": "FULL_DECODE_ONLY", "mode": 0}'`
- `--enable-prefix-caching`、`--gpu-memory-utilization 0.9`
- 工具调用：`--enable-auto-tool-choice --tool-call-parser qwen3_coder`
- 镜像文档示例是 aarch64；本机是 x86_64，使用上面 4.4.0 x86 镜像 tag

## 边界

- 脚本只做 `docker run/rm/inspect`，不删权重目录、不动其他容器；
- 不把模型运维文件放进共享目录（共享目录只放数据/报告工具）；
- 报告链路只认 HTTP；改模型名同步改 `scaffold/write_ai_sections.py` 默认值或设 `MODEL_NAME`。
