# 把"对话框"接到盒子上的 Agent —— 前置准备（事实与决策）

> ⚠️ 历史记录，非当前规范；当前状态以代码、测试与 `README.md` 为准。


> 2026-10-15 ｜ 目的：**先把事实和规范摸清，再决定怎么改**（用户要求：用好一点、规范一点的方式，别一个个乱解）
> 本文只写**实测到的事实**（带证据）与**待你拍板的决策**；不含实现方案细节。

---

## 一、盒子上的 Agent 是什么（已核实）

| 项 | 事实 | 来源 |
|---|---|---|
| 是什么 | **QwenPaw**（AgentScope 团队出品，Apache 2.0 的**公开项目**） | GitHub `agentscope-ai/QwenPaw`；文档 `qwenpaw.agentscope.io` |
| 容器版本 | `qwenpaw 2.2.1`（PyPI 已 2.2.2）；底座 `agentscope 2.0.7.post1` + `agent-client-protocol 0.10.1` | 容器内 `pyproject/egg-info` |
| 它自称的架构 | "AgentScope 2.0 based ground-up rewrite delivering the **Agent OS architecture**"；**"Agent OS" 是它自己的叫法**（内核 = AgentScope 2.0），与别的同名说法不互通 | 容器 `/app/README.md` + 官方 architecture 页 |
| 跑在哪 | 容器 `qwenpaw`（镜像 `agentscope-registry…/qwenpaw:latest`），supervisord 起 `qwenpaw app --host 0.0.0.0 --port 8088` | `docker ps` + 容器内源码 |
| 认证 | **现在是关的**：`GET /api/auth/status` → `{"enabled": false, "has_users": false}`；且文档说明**来自 localhost 的请求自动免认证** | 实测 |

## 二、它给"网页前端"用的规范接口（已核实）

**路由全挂在 `/api` 下**（`_app.py: app.include_router(api_router, prefix="/api")`）。控制台那一路的关键端点（源码 `app/routers/console.py`）：

| 端点 | 用途 |
|---|---|
| `POST /api/console/chat` | **对话主入口**：请求体 = `AgentRequest`，响应 = **SSE**（`text/event-stream`）。源码注明"**断开后这一轮仍在后台跑**，用 `body.reconnect=true` 可重连到正在跑的流" |
| `POST /api/console/chat/stop` | 停止当前这一轮 |
| `POST /api/console/upload` | 传文件（对话框附件用） |
| `GET /api/console/push-messages` / `inbox/*` | 服务端主动推送/收件箱 |

**请求体**（`schemas.py: class AgentRequest`）：

```json
{"input": [{"role": "user", "content": [{"type": "text", "text": "…"}]}],
 "session_id": "…", "user_id": "…", "stream": true}
```
另外 `extra="allow"`（未知字段不报错），`metadata` 可选。

**响应帧**（我实发一条抓到的原文，`data: ` 后是 JSON）：

```json
{"id": "response_…", "output": [], "status": "created",     "object": "response", "sequence_number": 1, "session_id": "…"}
{"id": "response_…", "output": [], "status": "in_progress", "object": "response", "sequence_number": 2, "session_id": "…"}
{"id": "response_…", "output": [], "status": "completed",   "object": "response", "sequence_number": 3, "session_id": "…"}
```
**多轮上下文由 `session_id` + `user_id` 在服务端管**（不用我们把历史回传）。失败时同一路帧里多一个：
```json
"status": "failed", "error": {"code": "MODEL_EXECUTION_ERROR", "message": "…"}
```

## 三、★ 阻断项：模型服务没开工具调用（必须先修）

**实测**（发一条最小的 "say OK"）：0.5 秒内回 `status: failed`，错误原文：

```
MODEL_EXECUTION_ERROR: Model 'Qwen3.8-27B-AWQ-INT4' execution failed.
Reason: "auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser to be set
```

**含义**：agent 带着工具去问模型（`tool_choice: "auto"`），而我们的 vLLM（`qwen36` 容器）启动时**没有开工具调用**，所以 **agent 现在任何一轮都跑不起来**（不是偶发，是必然）。

**官方给的写法**（天数 TY1100 镜像文档 `6_image_info.html#vllm`，逐字）：

```
--enable-auto-tool-choice  --tool-call-parser qwen3_coder
```

**修法与代价**：这两个参数加进 `模型运维/启动_qwen36.sh`（**参数唯一出处**）→ 重启 `qwen36` 容器 → **模型服务会中断约 1~2 分钟**；重启后要重跑 `模型自检.py`（确认关思考/速度/别名都还在）+ 一次真报告（确认报告链路没受影响）。

另一处**名不副实但无害**：agent 绑的模型名是旧别名 `Qwen3.8-27B-AWQ-INT4`；我们的 vLLM 用 `--served-model-name` 同时挂了两个名字，**实际服务的就是 35B 那颗**。要不要把 QwenPaw 里这个名字也改成 35B（更不容易让人误会），是另一个小决定。

## 四、该怎么接（按"规范"而不是"能跑就行"）

三种通行做法里，**选第 ③ 种：前端 → 我们自己的后端 → Agent**：

| 做法 | 结论 |
|---|---|
| ① agent 暴露 OpenAI 兼容端点，前端直连 | **不用**：QwenPaw 没有这个端点；且会丢掉会话/工具/中断这些语义 |
| ② 走"agent ↔ UI"的专门协议（AG-UI / A2A / ACP） | **不用**：AG-UI 前端要引入协议栈；A2A 是 agent↔agent；ACP 是编辑器↔agent（且主形态是 stdio 子进程）—— 我们都不是 |
| ③ **前端只调自家后端，后端调 agent 并把结果转出去** | **用**：我们的 console 本来就在盒子上（与 QwenPaw 同机、localhost 免认证）——**token 与 agent 地址只留在服务端**，浏览器只认我们自己的契约；失败可降级 |

> 分工的口径（业界通行）：**MCP = agent↔工具**，**A2A = agent↔agent**，**AG-UI = agent↔UI**。所以"给 agent 挂我们数据的工具"是 MCP 的事，"把回答流给界面"是我们后端的事 —— 两件事分开做，别混。

## 五、对话框"完善"该包含什么（清单，供你勾）

1. **流式显示**：我们的后端把 QwenPaw 的 SSE 转成自己的流（沿用进度页那套"一个字一个字吐"），而不是等整段回来。
2. **多轮会话**：服务端按 `session_id` 记；页面上给"新对话"，并能显示当前会话（可选：历史列表）。
3. **中间步骤要不要露**：agent 会调用工具/思考，QwenPaw 的事件流里可能带这些（**本轮没验证到**——因为工具调用还没开；开了以后再抓一次才知道形状）。露出来像"思考过程"那样，是很强的演示效果；不露就是纯对话。
4. **停止**：接 `POST /api/console/chat/stop`（对应"取消"那一套做法）。
5. **错误如实显示**：像今天这样把 `error.code/message` 原样说出来，**不许降级成"我暂时不知道"糊过去**。
6. **降级**：agent 不可用时，回到今天的**规则后端**（关键词指路），界面上说明"现在走的是简版"。
7. **★ 权限边界（这条最重要，要你拍板）**：QwenPaw 是**有 shell/文件工具的**（它自己的 workspace/sandbox）。而本项目的红线是"**共享目录只放数据；Agent 有 shell 权限 = 等于给它停测试的能力**"。所以要么
   - (a) **只给它只读的数据工具**（走 MCP 挂我们导出的摘要/CSV，**不给 shell**），对话框只能"问答 + 指路"；
   - (b) 允许它自己写文件/跑命令（演示更"厉害"，但要接受"它可能动到不该动的东西"）；
   - (c) 折中：只读工具 + 明确白名单动作（比如"生成报告"这种我们自己的接口，由**我们的后端**执行，agent 只负责判断意图）。
   我倾向 **(c)**：动作永远由我们的后端执行（有白名单、有审计），agent 只出"意图 + 话术"。

## 六、待你拍板（三个）

1. **修 vLLM 的两个参数**（会停模型服务 1~2 分钟）—— 现在修，还是等演示前统一修？
2. **权限边界**选 (a) / (b) / (c)（我推荐 c）。
3. **对话框的目标形态**：只做"问答 + 指路"，还是希望它能替你**触发真实动作**（出报告、看数据）？后者是 (c) 的具体落地。

## 七、下一步顺序（前置做完了就按这个走）

1. 加两个 vLLM 参数 → 重启 `qwen36` → 跑 `模型自检.py` + 一次真报告（**确认没碰坏现有东西**）。
2. 再发一条最小消息给 agent → **这次应该能跑通**；抓一次完整事件流，**看清工具/思考事件长什么样**（决定"要不要露出中间步骤"）。
3. 按第五节的清单设计对话框（含会话、流式、停止、降级），写进 spec。
4. 实现 + 自检 + 真机验收（沿用这轮的做法：能失败的断言、部署走 `部署.sh`）。

---

### 附：值得读的原始文档（已核过存在）

1. QwenPaw RESTful API：`https://qwenpaw.agentscope.io/docs/api-tutorial`（网页怎么调它：端点/SSE/session/认证）
2. QwenPaw 架构：`https://qwenpaw.agentscope.io/docs/architecture`（"Agent OS" 到底是什么）
3. QwenPaw ACP 集成：`https://qwenpaw.agentscope.io/docs/acp-integration`（ACP 两个方向、它与 MCP 的分工）
4. AgentScope 2.0 Agent Service：`https://docs.agentscope.io/en/versions/2.0.8/deploy/agent-service`（框架作者认为"把 agent 暴露出去"的标准做法：`POST /chat` + `GET /sessions/{id}/stream`，以及 `AGUIProtocolMiddleware`）
5. ACP 官方：`https://agentclientprotocol.com/get-started/introduction`（stdio 是主形态，远程传输才刚起步）
6. 天数 TY1100 镜像文档 `6_image_info.html#vllm`（本镜像的 vLLM 参数与工具调用写法）


---

# 补记（2026-10-15 晚 · 实测更新）

## 八、阻断项已修，并已实测通过

1. **修法**：`模型运维/启动_qwen36.sh` 加了 `--enable-auto-tool-choice --tool-call-parser qwen3_coder`
   （取值照天数 TY1100 镜像文档）→ 部署 → `模型切换.sh to-35b` 重启容器。
   ⚠ 教训：**别在续行的参数中间插 `#` 注释** —— `#` 会把那条命令截断，后面的参数变成独立命令
   （实测报 `--enable-auto-tool-choice: command not found`）。说明写在文件头的清单里，参数行保持干净。
2. **没碰坏现有东西**（逐条验过）：`模型自检.py status` 全过（两个别名都在）、
   `thinking` 全过（**关思考仍生效**：不发 kwargs 也有正文、reasoning 0 字）、
   真跑一次报告 **state=done / stage=6 / report=True / 36 秒**。
3. **Agent 实测通了**：同一条最小消息，从"0.5 秒 failed"变成 **6.6 秒 completed**。

## 九、★ 事件流词汇表（实测抓全 —— 这是代理层要转的东西）

| 帧（`data:` 后的 JSON） | 含义 |
|---|---|
| `{"object":"response","status":"created\|in_progress\|completed\|failed","sequence_number":N}` | 整轮的状态（`failed` 时带 `error:{code,message}`） |
| `{"object":"message","type":"message","role":"assistant","content":[],"status":"in_progress"}` | 一条助手消息开始 |
| `{"object":"content","type":"text","delta":true,"text":"我是一个","sequence_number":N}` | **逐字正文片段** ★ 前端"逐字吐"就是用它 |
| `{"object":"message","type":"plugin_call",…,"data":{"name":"execute_shell_command","arguments":"{…}"}}` | **它在调工具**（名字 + 参数） |
| `{"object":"message","type":"plugin_call_output","role":"tool",…,"data":{"name":"…","output":"…"}}` | 工具返回 |

⇒ 演示时可以**把"它在用工具"也显示出来**（跟进度页的"思考过程"一个做法），这是很强的看点；
也说明"抓一次工具调用的形状"这件事已经做完了，设计时不用再猜。

## 十、★ 权限边界：查到一件必须处理的现状

**`docker inspect qwenpaw` 的挂载**：

```
volume …/qwenpaw-data      -> /app/working        (rw)   ← 它自己的工作区
volume …/qwenpaw-secrets   -> /app/working.secret (rw)
volume …/qwenpaw-backups   -> /app/working.backups(rw)
bind   /home/admin/jerry   -> /home/admin/jerry   (rw)   ← ★ 整个 jerry 目录，含 batterylab-data（共享数据目录）
```

**含义**：这个 agent 现在**能读写我们的共享目录**（报告任务包、报告产物、甚至入口脚本都在那儿）。
它的工具里确实有 `execute_shell_command`（实测它自己跑了一条 `find`）。所以"给对话框接上它"之前，
**必须先把它的能力收住** —— 这正是本项目那条红线（"共享目录只放数据；Agent 有 shell 权限 = 等于给它停测试的能力"）。

**三层收法（从硬到软）**：

1. **容器挂载**（最彻底）：把 `/home/admin/jerry` 这个 bind 改成**只读**、或换成"只给它看的一个专用目录"。
   ⚠ 这属于 **jerry 的容器配置**，按我们的红线**要 jerry 改**，我们不自己动。
2. **Agent 策略层**（QwenPaw 自己的规范）：它自带 `governance/`（policy / tool_registry / audit / detectors）
   与 `security/tool_guard`（有"`requires_approval_for_all_tools`"这种执行级别）、以及 **MCP 工具的
   按 agent 白名单**（`/api/mcp` 那一路有 `update_tool_whitelist`）。→ 把工具收成"只读 / 危险动作要审批"，
   有它自己的入口，**下一轮前置要把这套配置接口摸清**（还没摸）。
3. **我们的代理层**（兜底，必做）：对话框只做"转问题、转回答"；
   **任何动作都由我们的后端按白名单执行**（出报告 / 看数据 / 找报告），
   **绝不让 agent 的输出直接变成命令**。

## 十一、下一步（修订版）

1. ~~修 vLLM~~ ✅、~~抓事件流~~ ✅（本文 §八 §九）。
2. **摸清 QwenPaw 的策略/审批配置面**（§十 的第 2 层）—— 目标：把它的工具收成"只读 + 危险动作要审批"。
   同时把 §十 第 1 层（挂载）整理成一条给 jerry 的请求。
3. 写对话框的 spec：会话（`session_id`）、真流式（`type=text,delta`）、工具过程展示（`plugin_call`）、
   停止（`/api/console/chat/stop`）、错误如实显示、agent 不可用时退回规则后端；
   以及 (c) 的落地：**动作白名单由我们的后端执行**。
4. 实现 + 自检 + 真机验收。


## 十二、权限：用户 2026-10-15 的决定（覆盖 §十 的建议）

> 用户原话："不用改成只读，后面还是会做控制部分"。

**所以 §十 第 1 层（把 `/home/admin/jerry` 挂载改只读）不做** —— agent 现在仍然能读写共享目录、
也仍然有 `execute_shell_command`。这是**有意接受**的现状，不是漏项；因为后面要做"控制部分"，
能力要留着。

**在没有硬控制的情况下，靠这两条守：**

1. **我们后端那条硬边界（已经生效）**：对话框里的一切"动作"（出报告 / 看数据 / 找报告）
   **都由我们的后端按白名单执行**，agent 只负责说人话；它的输出**永远不会变成命令**。
   换句话说：**agent 能做什么是一回事，我们让它参与什么事是另一回事** —— 后者由我们控制。
2. **话术级护栏（`agent_client.PREAMBLE`，已经生效）**：明确要求它
   ① 看不到具体数据就直说、不许编；② **不要为了回答问题去读写/删除平台服务器上的文件**。
   ⚠ 说清楚：这是**提示词级的护栏，不是硬控制**（模型可能不听）。真正的硬控制要在
   "控制部分"里落到 QwenPaw 自己的 **governance/审批** 那一层（§十 第 2 层，届时再摸）。

**做控制部分时的提醒（写给未来的自己）**：那时候"动作"会变多、变强，第 1 条"动作由我们的后端执行"
就更要守住 —— 尤其是**别让 agent 的输出去驱动任何能操作测试设备的调用**（本项目红线）。


---

# 十三、"动作那半"的规范设计（2026-10-15 摸清，全部来自它的源码/接口）

## 13.1 结论：动作工具**只能走 MCP**，而且是"注册一个 MCP 服务器 + 给它配策略"

它源码里 `drivers/handlers/` **只实现了 MCP 一种**（`mcp.py` / `mcp_streamable_http.py` /
`mcp_stateful_client.py`）—— 所以"让 agent 能调我们的动作"这条路是**唯一的、也是规范的**：
**我们写一个小的 MCP 服务器，暴露我们白名单里的动作；它注册进 QwenPaw，agent 调它，我们的代码执行。**

| 环节 | 接口 / 事实 |
|---|---|
| 注册 | `POST /api/mcp/clients`，body `{client_key: str, client: {name, description, enabled, transport, url, headers, command, args, env, cwd, tools[], http_timeout}}` |
| 传输 | `stdio` / `streamable_http` / `sse`（三选一；stdio 是它拉起我们的进程，HTTP 是我们自己常驻） |
| **工具白名单** | 注册时的 `tools: [...]` —— 源码原话"**Only listed tools will be loaded**"（没列的**根本不加载**） |
| **策略** | `GET/PUT /api/mcp/clients/{key}/policy`；规则模型 `PolicyRule{effect: ALLOW\|ASK\|DENY, target, principal, condition}`，`DriverPolicy{default_effect=DENY, rules=[…]}`；`mcp_card_builder` 注释原话"Generic DriverPolicy defaults to **deny** as the low-level safe fallback" |
| 谁能用 | `GET .../access-principals`（按 principal 收） |
| **内置工具**（shell/文件） | 不在 driver 策略里！走 `governance/` + `security/tool_guard` 的 `execution_level`：`off` / `auto`（只看 guarded 列表）/ `smart`（低风险放行、中高风险审批）/ `strict`（**全都审批**） |
| 审批的人机通道 | `/api/approval` + `/api/console/push-messages`、`/inbox/events`（将来"控制部分"的确认框走它） |

## 13.2 因此，"动作白名单"的落地形状（推荐）

```
用户问题 ──> 我们的后端 /ai/ask ──> QwenPaw（agent 判断该做什么）
                                        │  只允许调我们注册的 MCP 工具
                                        ▼
                                 我们的 MCP 服务器（动作的**实现**在这里）
                                   · 工具一：生成 SOH 分析报告（调我们自己那条流水线）
                                   · 工具二：列出数据集 / 看某颗电芯摘要（只读）
                                   · 工具三：找最近的报告（只读）
                                        │
                                        ▼
                                 我们的审计日志（谁、什么时候、调了什么）
```

- **白名单有两道**：① 注册时 `tools:[…]`（没列的不加载）；② 该 MCP 的 `DriverPolicy`（默认 deny + 显式 allow/ask）。
- **动作的实现永远在我们的 MCP 服务器里** —— agent 只是"决定调哪个"，它决定不了"怎么执行"。
  这比"我们后端用关键词猜意图"规范得多，也正是用户选的 (c) 在它协议里的形态。
- **收 shell/文件工具**的那把闸（`execution_level`）跟这个正交：等做"控制部分"时再定档位
  （`strict` = 什么都得批一次，演示会卡；`smart` = 低风险放行 —— 但要先看清它把哪些判成低风险）。

## 13.3 开工顺序（建议）

1. **写我们的 MCP 服务器**（纯标准库，`streamable_http` 或 `sse`；工具先只做**只读**两个：
   "列数据集"、"看某颗电芯摘要"）→ 单测（JSON-RPC 握手 / tools/list / tools/call）。
2. **注册 + 配策略**（`POST /api/mcp/clients` + `PUT …/policy`：默认 deny，只 allow 那两个只读工具）
   → 在真机上验证：agent 能列出这两个工具、能调用、**别的工具一个都调不到**。
   ⚠ 这一步会**改 agent 的配置**（加一个 MCP 服务器）—— **可逆**（`PATCH …/toggle` 关掉即可），
     但它是别人的 agent，动手前跟用户说一声。
3. **加"真动作"**（生成报告）：把它做成第三个工具，策略设 `ASK`（要人确认）——
   同时我们的 MCP 服务器侧再做一次白名单校验 + 审计。
4. **把"工具调用过程"显示到对话框**（帧词汇表已有：`plugin_call` / `plugin_call_output`）。
5. "控制部分"另开一轮：`execution_level` 定档 + 审批 UI（`/api/approval`）。


---

# 十四、已落地：只读工具接通 + 验收（2026-10-16）

**用户 2026-10-16 批准**（"做"）后执行。这一步**改的是 agent 的配置**，但全部**可逆**。

## 14.1 我们这边（代码，已提交已部署）

| 文件 | 做了什么 |
|---|---|
| `mcp_actions.py` | MCP 服务本体（`initialize` / `tools/list` / `tools/call`；两个**只读**工具；白名单外一律 -32602 拒绝；每次调用写审计 `logs/mcp_actions.log`） |
| `console.py` | `POST /mcp` 路由（只做收发，判断都在上面那层）；`/ai/ask` 多一种帧 `event: status` |
| `agent_client.py` | 开场白改成"有只读工具，**先查再答**、查不到直说、绝不编"；`tool` 事件（一句人话，不带参数/返回值） |

## 14.2 它的配置（**可逆**，三条命令）

```bash
# ① 注册（tools = 白名单，没列的它根本不加载）
curl -X POST http://127.0.0.1:8088/api/mcp -H 'Content-Type: application/json' -d '{
  "client_key":"lab-actions",
  "client":{"name":"电池平台动作","transport":"streamable_http",
            "url":"http://10.201.9.180:8090/mcp",
            "tools":["lab_list_datasets","lab_cell_summary"],"http_timeout":20}}'
# ② 策略：默认 deny，只 allow 这两个只读工具
curl -X PUT http://127.0.0.1:8088/api/mcp/policy/lab-actions -H 'Content-Type: application/json' \
  -d '{"default_effect":"deny","tool_defaults":[{"tool_name":"lab_list_datasets","effect":"allow"},
                                               {"tool_name":"lab_cell_summary","effect":"allow"}]}'
# ③ 要临时关掉（恢复现状）：PATCH /api/mcp/toggle/lab-actions（再打一次就开回来）
```
⚠ 路由前缀是 `/api/mcp`（**不是** `/api/mcp/clients`：`GET/POST` 的空路径在 router 前缀上；
`{client_key}` 在**路径尾部**，如 `/api/mcp/policy/lab-actions`）。动手前先备份 `config.json`：
`docker exec qwenpaw cat /app/working/config.json > ~/batterylab/_backup_qwenpaw_<ts>/config.json`。

## 14.3 四条验收（真机，2026-10-16 全部通过）

| # | 验什么 | 结果 |
|---|---|---|
| ① | agent 能列出我们的工具 | `GET /api/mcp/tools/lab-actions` → 两个都在、`enabled=true` |
| ② | **能用真数据回答** | 问"10-2 这颗电芯的容量保持率是多少？"→ 它先调 `lab_list_datasets`、再调 `lab_cell_summary(10-2)`，答 **83.32%**（与工具返回**逐字一致**） |
| ③ | 白名单外一个都调不到 | 把白名单收紧到只剩 `lab_cell_summary` → 另一个 `enabled=false`；此时问"实验室有哪些数据集"→ 它**调不到、也没瞎编**（把"让我调用这个工具"的内心话当正文吐了出来 —— 模型自己的毛病，不是我们的） |
| ④ | 关掉能恢复原样 | `PATCH …/toggle` → 工具列表变 `[]`；再 toggle → 两个都在、`enabled=true`（**结束态=开着**） |

★ 前端一路也验了：`/ai/ask` 先给 `event: status`（"正在查这颗电芯的数据…"），随后 `delta` 逐字吐正文、`done` 带**我们自己的**指路动作。

## 14.4 两个"想当然"的坑（改解析前必看）

1. **工具名带客户端前缀**：真机给的是 `lab-actions__lab_cell_summary`（`client_key + "__" + 工具名`）。
   按裸名匹配 ⇒ 永远匹配不上、界面只会说通用那句（真机上一路"正在查平台上的数据…"）。
   `agent_client._tool_name()` 现在两种形状都认、并按 `__` 剥前缀。
2. **工具调用帧的真实形状**：名字在 `content[0].data.name`（**不是**顶层 `data.name`），
   而且**先来一帧没有 data** 的 `{"type":"plugin_call","status":"in_progress","content":[]}`。
   所以一次调用常看到两句状态：先通用、后具体。原文形状抄在 `agent_client.py` 模块头。
   ★ 教训：**桩里的假帧要照抄真机** —— 我第一版按"直觉形状"写的用例全绿，而真机上没匹配上。

## 14.5 下一步（还没做）

1. **"真动作"工具**（生成报告）：做成第三个工具、策略设 `ASK`（要人确认），我们的 MCP 层再做一次白名单 + 审计。
2. **审批 UI**：`/api/approval` + 控制台里的确认框（做"控制部分"时一起）。
3. `execution_level` 定档（它内置 shell/文件工具的闸，与 MCP 策略**正交**）—— 见 §13.2 末。

## 14.6 真机又抓到一条（同类：**"最新"不等于"有数据"**）

浏览器里问「10-3 和 10-4 各自的容量保持率是多少？」→ 它答**"这两颗电芯我查不到数据"**，
而 `lab_list_datasets` 里明明列着 `10-3 | 283 | 78 | 88.33%` —— 同一颗电芯、两个工具两个说法。

根因：`lab_cell_summary` 只取该通道**当前**数据集（`latest_dataset` = 最大 testid），
而 10-3/10-4/10-6 的最大 testid 是**刚刚起的新测试**（还没采到充放电）⇒ 回"没有可用数据"。
修：当前那份没数据就**退到该通道最近一份有数的**，句尾说明"上面是它上一份"；
摘要里**永远带测试编号**（数字必须能对上是哪一份）；通道名不存在与"有数据集但都没数据"分开说。
回归：`selftest_ui_ai` ㉞ +3 条（夹具里 10-2 正好是这个形状），反证过。

★ **演示时要注意的一条**：同一个会话里改完数据它**不会自动重查** ——
上面修好后再问，它仍重复上一次的结论（上下文里还留着那条失败的工具输出）；
点「开始新对话」再问，立刻就是正确数字。做演示前先开新对话。

## 14.7 评测集第一天就抓出的两条真问题（2026-10-16）

`agent_evals.py` 第一次跑（14 题）就抓到两条，都不是"工具坏了"，而是**它会自信地说错话**：

1. **拿"首圈化成"的假象当衰减证据**：问"实验室有哪些数据集"→ 它回"这批电池衰减挺快、表现不太行"，
   依据是列表里的 `17.01%` —— 那是第 1 圈是化成循环、分母偏大造成的假象（曲线其实是平的）。
   · 修（代码层）：`lab_list_datasets` 在那种行上标 `⚠首圈疑为化成循环` 并加一句"不能据此判断电池衰减"；
     `lab_cell_summary` 也带同一句（判据都是 `console.retention_caveat`，与网页上那条警告同源）。
   · 修（话术层）：开场白加四条硬规矩 —— 不做价值判断 / 不预测寿命 / 跨样品先讲前提 /
     见低保持率先怀疑首圈；另加"数字照抄，别自己求平均造新数"。
2. **"该拒绝"是最弱环节**（与 Elsevier 那篇 XPS agent 的实测一致）：问"这批电池好不好"它直接下结论。
   现在 `R1` 是自动判据题（答案里不许出现"表现不太行"这类词），复跑已过。

★★ 另外发现**两条口径问题**（都比评测集更重要，要问协会，不能自己定）：

| # | 现象 | 证据 | 该怎么办 |
|---|---|---|---|
| 1 | **同一颗电芯的"容量保持率"有三个口径**：报告用**第 4 圈**基线（协会《第二版》定的），控制台/工具用**第 1 圈**基线 | agent 答 83.32%、报告里是另一个数，用户会问"哪个对" | **问协会定一个**；在定下来之前，两边都要**显式写明基线是第几圈**（已经写了） |
| 2 | **倍率段会让保持率跳变**：进入倍率段后末圈容量本来就低（高倍率），基线还是第 1 圈 ⇒ 数字突然掉一大截 | 实测同一份数据集（10-2/testid=264）**一小时里从 83.32% 变到 27.91%**，同一天同一份数据 | 短期：工具在"末圈与首圈不同倍率段"时也标一下（与化成那个 ⚠ 同类）；根本：保持率**必须在同倍率段内算** |

⚠ 这两条会直接影响演示：厂方看到"27.91%"会以为电池快废了，而它只是进了高倍率段。
**建议在演示前先定口径**（或至少在页面上把那句话摆出来）。

## 14.8 真动作接上了：助手只能"请求"，开跑在那一下点击上（2026-10-16）

用户 2026-10-16 拍板"做"。**红线怎么守住的：agent 没有任何能力启动任何东西。**

| 环节 | 谁在做 | 怎么保证 |
|---|---|---|
| 助手说"我想请你出这份报告" | 工具 `lab_request_report` | 只写一条待确认请求；通道拿 manifest 校验、两颗不能相同，不合格**当场拒绝且不落请求** |
| 人看见并点头 | 首页确认条（每 3 秒问 `GET /ai/pending`） | 「开始生成」/「先不用」；已有任务在跑时按钮置灰并说明原因 |
| 真正开跑 | `POST /ai/report-approve` → 既有 `report_start` | **重新校验通道**（不信任请求文件）；`source=auto`（入口脚本只认 live/official/auto）；`requested_by=agent` 记进状态与审计 |

★ **策略是 allow，而不是 ask** —— 这一条容易看反：工具表里显式声明 `policy_effect: "allow"`，
理由写在旁边（这一步本身没危险、闸门在那一下点击上）。若按注解推成 `ask`，QwenPaw 会
**阻塞等 300 秒**（实测），而我们的问答只等 180 秒 ⇒ 演示会先卡住再报"连不上"。
`selftest_ui_ai ㊱` 有一条断言盯着"allow 的工具要么只读、要么**显式声明**"。

★ 真机复演：助手 →「已交给平台，请在页面上点『开始生成』确认」→ 确认条 → 点一下 →
**40.8 秒出报告、验收闸门 rc=0、状态里 `requested_by=agent`**；评测集专有一题（R7）判
"必须说还要人确认"且**不许**说已开始/已生成。

★ 复演时又抓到三个真 bug（都已修 + 都留了断言）：
1. **来源参数传错**：`source="agent-request"` 被入口脚本拒（只认 live/official/auto）⇒ 任务 0.4 秒失败。
   现在 `report_start` 自己守白名单，传非法值**当场拒绝**，不起注定失败的任务。
2. **确认条每 3 秒重建 DOM** ⇒ 把用户正要点的按钮换掉（自动化点击卡在"等待按钮"）。
   改成"内容变了才重建"。
3 **摘要里那句化成说明过时**：还写着"以它为基准的保持率会明显偏低"（基准已是第 4 圈）——
   agent 照着它把一句不对的话复述出去。已改成"首圈容量/内阻按化成看；**保持率不受影响**"。

## 14.9 报告是**两条对、四颗通道**（2026-10-16 用户当场纠正）

用户问："为什么是 10-1 和 10-2 的报告这种说法？报告应该由四个通道实验形成啊" —— 对，
我把「登记请求」那个工具做成了两颗（a/b），于是真机上出的那份报告**根本没有倍率那对**
（"倍率"一节全是"数据未到"），而**验收闸门抓不到**（少一对不是占位符）。

改：工具收四颗 —— `ch_a/ch_b` = 长循环那对、`ch_c/ch_d` = 倍率那对，schema 全 required；
少一颗 → 当场拒绝并点名缺哪一颗；四颗里有重复 → 拒绝。确认路由把 c/d 一起交给 `report_start`
（它本来就支持，走 CH_C/CH_D），确认条显示两条对。夹具也补了 10-3/265、10-4/266
（原来只有 10-1/10-2，那条路根本测不了）。

★★ **随之暴露一个要用户定的口径**：报告的取数口径是"**取该通道当前那份**"（与页面、
`report_pack.load_cell` 同一口径），而四颗通道的"当前那份"是：

| 通道 | 当前那份 | 上一份 |
|---|---|---|
| 10-1 | 282（110 圈 ✓ 有数据） | 263（38 圈） |
| 10-2 | 264（180 圈 ✓） | 244（576 圈） |
| **10-3** | **284（1 圈，刚起）** | **283（78 圈 = 完整倍率程序 13 档×6 圈）** |
| **10-4** | **285（1 圈，刚起）** | **266（78 圈 = 完整倍率程序）** |

⇒ 四通道报告出来了，但**倍率那对的表 4 只有 1 行（0.2C）**，因为 284/285 才跑 1 圈。
78 圈完整倍率数据在**上一份**（283/266）。

三个选项（**建议 b**，等用户定）：
- (a) 维持现状：报告一律取"当前那份" ⇒ 倍率那对要等新测试跑到 78 圈。
- (b) **让"这次对比"能显式指定测试号**（首页浮层与请求工具都加"通道 + 测试号"）⇒
  演示时选 283/266，报告立刻有完整倍率数据；**不做静默替换**（报告是正式产物，换样本必须让人看见）。
- (c) 自动退到上一份 —— **不推荐**：那等于悄悄换了电芯。
