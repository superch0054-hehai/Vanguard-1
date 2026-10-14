# 模型运维（vLLM 容器）

盒子上那个**本地大模型**的启停、切换与自检。报告链路（`报告任务_脚手架/write_ai_sections.py`）
写那 21 段判断正文时，调的就是它。

## 现状（2026-10-13）

| 项 | 值 |
|---|---|
| 在服务的模型 | **`Qwen3.6-35B-A3B-W4A8`**（新，容器 `qwen36`） |
| 旧模型 | `Qwen3.8-27B-AWQ-INT4`（容器 `qwen38`，已停但**保留**，随时可回退） |
| 端口 | `12345`（`http://<盒子>:12345/v1`），前端协议与 OpenAI 兼容 |
| 别名 | 服务端**同时挂旧名** `Qwen3.8-27B-AWQ-INT4` → 报告链路不改也能用 |
| 关思考 | 关在**服务端**：`--default-chat-template-kwargs '{"enable_thinking": false}'` |
| 同一时刻只跑一个 | 卡 32 GB，27B 权重就占 19 GB + KV 7.7 GB，两个放不下 |

## 这里的四个文件

| 文件 | 干什么 |
|---|---|
| `启动_qwen36.sh` | **启动参数的唯一出处**（35B）。容器就是 `docker run … bash 这个脚本` |
| `启动_qwen38.sh` | 同上，27B 那份（回退用；参数保持当年原样，含那条无效的 LD_PRELOAD） |
| `模型切换.sh` | `check` / `to-35b` / `to-27b` / `status` —— 停一个、起一个 |
| `模型核对.py` | 权重完整性（分片数 + 每片**自校验** + 必需文件）—— 切换前闸门 |
| `模型自检.py` | 服务起来后能不能用：在服务什么 / 旧名别名 / **关思考** / 速度 / 长提示首字 |

## 常用两条

```bash
# 切换（会自动先核对权重；权重没传完就拒绝切）
bash ~/batterylab/模型运维/模型切换.sh to-35b

# 切完或换完模型，确认它真能用
python3 ~/batterylab/模型运维/模型自检.py
```

## 参数依据（别凭感觉改）

天数官方镜像说明 `6_image_info.html#vllm`：
<https://ty-support.iluvatar.com.cn:10011/sol/TY/TY1100_NX/doc/html/6_image_info.html#vllm>

从那份文档落到我们脚本里的四条：
1. 三个环境变量 `VLLM_ENFORCE_CUDA_GRAPH=1`、`VLLM_KV_DISABLE_CROSS_GROUP_SHARE=1`、
   `VLLM_W8A8_MOE_USE_W4A8=1`（最后一条**只对 W4A8 模型**）；
2. `--compilation_config '{"cudagraph_mode": "FULL_DECODE_ONLY", "mode": 0}'`
   —— 不关编译时 torch/dynamo 会在 kv-cache 初始化阶段炸 `ArgsMismatchError`（实测崩过 8 次）；
3. `--enable-prefix-caching`、`--gpu-memory-utilization 0.9`（文档示例口径）；
4. 文档示例镜像 tag 是 **aarch64** 版；我们机器是 x86_64，用的是
   `mr-bi150-4.4.0-x86-ubuntu20.04-py3.10-poc-vllm-omni:v1.1.1`。

**可选提速（未启用）**：文档说 W4A8 **支持 MTP 投机解码** —— 在 `启动_qwen36.sh` 里加
`--speculative-config '{"method":"qwen3_5_mtp","num_speculative_tokens": 4}'`，
用 `模型自检.py bench` 对比前后 tok/s 再决定要留不要留（`35B-A3B-AWQ` 不支持 MTP，别照抄）。

## 边界（重要）

- **容器是 jerry 那边的资产**：这里的脚本只做 `docker stop/run/start/inspect`，
  不动镜像、不动别的容器、不删权重目录。回退随时可用（`to-27b`）。
- **不进共享目录**：`部署.sh` 只把本目录送到 `~/batterylab/模型运维/`。
  共享目录（`/home/admin/jerry/batterylab-data/`）按约定**只放数据**，
  不放能操作设备/容器的代码。
- **报告链路只认 HTTP**：它不需要知道容器叫什么。改模型名只改
  `write_ai_sections.py` 的 `MODEL_NAME` 默认值（或设环境变量）；
  服务端挂的别名保证旧名也能用。
