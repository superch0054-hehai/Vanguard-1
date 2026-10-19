# TDengine 边端落地 POC 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在这台边缘盒子（TY1200）上**用户态**跑起 TDengine TSDB-OSS，把一份真测试数据（41,821 行）幂等地灌进去、能按圈查询、并与项目现有口径逐字对账；全程只动 `~/`，可一条命令回滚。

**Architecture:** TDengine 以**用户态进程**运行在 `~/tdengine/`（不跑 `install.sh`、不加 systemd、不动系统文件），通过 **taosAdapter 的 REST 接口**（`:6041`）读写——我们的代码只用 Python 标准库 `urllib`，零新依赖。入库的**主键毫秒时间戳**用实测验证过的规则 `atime 秒×1000 + 该秒内行序`（见 §背景事实），幂等靠"文件哈希台账 + 按 `(channel,testid)` 去重"。原始 CSV 桶永远是家底，库只是**查询层**。

**Tech Stack:** TDengine TSDB-OSS 3.3.8.8（官方 tar.gz）、Python 3.11 标准库（`urllib`/`csv`/`hashlib`）、项目既有自检框架（`selftest_*.py` + `Checker`）。

---

## 背景事实（全部已在真机/真数据上量过，2026-10-18）

| 事实 | 实测值 | 用途 |
|---|---|---|
| 盒子 | Debian 12 / x86_64 / 16 核 / available **7.5~7.6 G** / `/` 剩 311 G / glibc 2.36 | 满足官方要求（glibc ≥2.17、内核 ≥3.10） |
| 外网 | **完全不通**（registry、harbor、pypi、taosdata 全 000） | 包必须人工搬进来 |
| 安装包（锁这个版本） | `https://downloads.taosdata.com/tdengine-tsdb-oss/3.3.8.8/tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz`<br>**221,995,714 字节**、官方 MD5 `ce3fb17bc0ad9c14d2a21d49cd1c8cb8` | Task 1 直接用（已 HEAD 验过 200） |
| 端口 | 6030、6041（乃至整段 6030-6070）全空 | 无冲突 |
| `detail.csv` 时间语义 | `atime` **秒级字符串**；`testtime` 是**工步内相对 ms**（77.25% 重复、每工步归零） | ★ `testtime` 不能当主键 |
| 直接拿 `atime×1000` 当主键 | 全量 41,821 行 **丢 2,797 点 = 6.69%**（同秒最多 10 行） | 必须用下面的规则 |
| **可用主键规则** | `ts_ms = atime 的秒 × 1000 + 该秒内行序（按 seqid 升序）` → 全量 **重复 0、严格单调**；`seqid` 是 1..N 连续 ⇒ 可重放 | Task 4/5/6 全用它 |
| 现有口径答案（对账基准） | 该桶 **78 圈**；第 4 圈放电 **0.557311 mAh**、末圈 **0.554683 mAh**、**保持率 99.5285%**、首/末 CE **88.47% / 99.68%** | Task 7 逐字对账 |
| `manifest.jsonl` | **391 行只对应 17 个 key**（单 key 最多 58 行） | 必须按 `(channel,testid)` 去重取最后一行 |
| 内存安全线 | vLLM 主机侧 anon 平稳（3.10 GiB，模型/KV 在独立 GPU）⇒ 给库 **0.3~0.5 G** 安全 | Task 8 量它 |

**落地前必须真验的四问**（官方文档没写或本机从未验过，本计划的 Task 2/6/8 逐条回答）：
1. 非 root 用户能不能跑 taosd/taosAdapter？
2. 同一子表**重复 ts** 的默认行为（覆盖？报错？）——幂等重放全靠它。
3. 重启自恢复（本机自 09-17 从未重启过，这条链"配置在、没验过"）。
4. FQDN（`hostname=ty1200` 但 `/etc/hosts` 里没有它）——**优先用 `fqdn localhost` 绕开，避免动系统文件**。

## 文件结构（谁负责什么）

| 文件 | 动作 | 职责 |
|---|---|---|
| `neware_comms/td_ingest.py` | 建 | **纯逻辑 + REST 客户端**（标准库）：主键规则、DDL/INSERT 拼装、REST 解析、台账。可离线单测 |
| `neware_comms/selftest_tdengine.py` | 建 | 第 13 套自检：纯函数 + **假 taosAdapter**（stdlib http.server）端到端；含反证型断言 |
| `neware_comms/td_start.sh` / `td_stop.sh` | 建 | 用户态起停（按 pidfile + `/proc` 核对；**绝不用 `pkill -f`**） |
| `neware_comms/td_common.sh` | 建 | ★ 计划外补上：起与停**共用**的"认进程/认端口"判据（唯一出处，免得两边判据漂移） |
| `neware_comms/部署.sh` | 改 | `RUNTIME_PY` 加 `td_ingest.py`，`TESTS` 加 `selftest_tdengine.py` |
| `AGENTS.md` | 改 | 新增一节：TDengine 怎么起停/在哪/与数据契约的关系；并登记本计划一行 |
| `TDengine落地清单.md`（桌面） | 改 | 回填 §9.5 四问的真实答案 + POC 实测数字 |

**不做什么（本计划边界）**：不改采集器、不动现有"桶+CSV+manifest→页面/报告/Agent"链路、不做中心侧合并（Parquet 导出留到下一份计划）、不碰别人容器、不加 systemd。

---

### Task 0: 记录基线（回滚与对比的凭据）

**Files:** 无（只记录）

- [x] **Step 1: 记录盒子上与本工作相关的基线**

```bash
ssh ty1200 'echo "== 内存 =="; free -m | head -2; echo "== 磁盘 =="; df -h / | tail -1; \
  echo "== 端口 =="; ss -ltn | grep -E ":6030|:6041" || echo "6030/6041 空"; \
  echo "== 有没有 taos =="; ls -d ~/tdengine* 2>/dev/null || echo "无"; \
  echo "== 容器 =="; docker ps --format "{{.Names}} {{.Status}}"'
```
Expected: available ≈ 7500-7600 MB；`/` 剩 ≈311 G；6030/6041 空；无 `~/tdengine*`；三个容器在跑。

- [x] **Step 2: 把输出存进日志（供 Task 8 对比）**

保存到 `neware_comms/logs/tdengine_poc.md` 的「基线」小节（`logs/` 已在 `.gitignore`，不进库）。

**实测（2026-10-18）**：available **7788 MB**；`/` 剩 **311 G**；6030/6041 **全空**；
无 `~/tdengine*`；容器 qwen36 Up 3 days / dh-collect Up 5 days / qwenpaw Up 4 weeks。
原始输出在 `logs/tdengine_poc.md`「Task 0 基线」。

---

### Task 1: 取包并校验（在能上网的机器上）

**Files:** 无（产物是盒子上的 `~/tdengine_pkg/`）

- [x] **Step 1: 下载（本工作机；Bash 需 `dangerouslyDisableSandbox: true` 才有网）**

```bash
mkdir -p /c/Users/gzz25/Desktop/tdengine_pkg && cd /c/Users/gzz25/Desktop/tdengine_pkg
curl -# -L -o tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz \
  "https://downloads.taosdata.com/tdengine-tsdb-oss/3.3.8.8/tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz"
```
Expected: 约 211.7 MB（实测带宽 ~220 KB/s ⇒ 约 16 分钟；支持断点续传，断了可加 `-C -` 续）。

- [x] **Step 2: 校验大小与 MD5（官方值：221,995,714 B / ce3fb17bc0ad9c14d2a21d49cd1c8cb8）**

```bash
stat -c "%s %n" tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz
md5sum tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz
```
Expected: `221995714` 与 `ce3fb17bc0ad9c14d2a21d49cd1c8cb8`。**对不上就停下重下**（别往下走）。

- [x] **Step 3: 传到盒子**

```bash
ssh ty1200 'mkdir -p ~/tdengine_pkg'
scp tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz ty1200:~/tdengine_pkg/
ssh ty1200 'stat -c "盒子: %s %n" ~/tdengine_pkg/tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz'
```
Expected: 盒子上的字节数 = 221995714（与本机一致）。

**实测（2026-10-18）**：`221,995,714 B`、MD5 `ce3fb17bc0ad9c14d2a21d49cd1c8cb8`（与官方值逐字相等）；
盒子上的字节数 `221,995,714`（与本机一致）。⚠ 拉包时把包留在了**工作机桌面**
`C:\Users\gzz25\Desktop\tdengine_pkg\`（与盒子上那份同名），没进 git。

---

### Task 2: 用户态起 taosd（★ 回答四问之一：非 root 能不能跑）

**Files:**
- Create: 盒子 `~/tdengine/`（解压产物）、`~/tdengine/cfg/taos.cfg`

- [x] **Step 1: 解压（不跑 install.sh）**

```bash
ssh ty1200 'cd ~ && tar -xzf ~/tdengine_pkg/tdengine-tsdb-oss-3.3.8.8-linux-x64.tar.gz && \
  mv tdengine-tsdb-oss-3.3.8.8 tdengine 2>/dev/null || true; ls ~/tdengine | head; which ls'
```
Expected: 看到 `bin/ cfg/ lib/ include/ examples/ install.sh` 等；**我们不用 install.sh**。

- [x] **Step 2: 写最小 `taos.cfg`（全部落在 `~/` 下，fqdn 用 localhost 绕开 /etc/hosts）**

```bash
ssh ty1200 'mkdir -p ~/tdengine/data ~/tdengine/log && cat > ~/tdengine/cfg/taos.cfg <<EOF
fqdn            localhost
serverPort      6030
dataDir         /home/admin/tdengine/data
logDir          /home/admin/tdengine/log
numOfLogLines   100000
supportVnodes   8
EOF
cat ~/tdengine/cfg/taos.cfg'
```
Expected: 文件写出，5 行键值。★ `supportVnodes 8` 是**故意的**（默认 2×CPU+5 = 37）。

- [x] **Step 3: 起 taosd 并看它活着**

```bash
ssh ty1200 'cd ~/tdengine && LD_LIBRARY_PATH=$PWD/lib nohup bin/taosd -c $PWD/cfg > $PWD/log/taosd.stdout 2>&1 & sleep 6; \
  pgrep -af "taosd -c" | head -3; ss -ltn | grep ":6030" || echo "6030 还没监听"; \
  tail -5 ~/tdengine/log/taosd.stdout'
```
Expected: 进程在；**6030 监听**；stdout 里没有 `failed`/`Permission denied`。

- [x] **Step 4: 回答四问之一（非 root）**

在 `logs/tdengine_poc.md` 写一行结论：`非 root 跑 taosd：<能/不能>｜证据：<上面哪一行>`。
⚠ 若报权限错（例如要写 `/var/lib/taos`），**说明某个键没生效**——检查 `dataDir/logDir` 路径是否为绝对路径、目录是否已建（Step 2 已建），改完重来；仍失败则记录报错原文（这就是答案）。

- [x] **Step 5: 提交（本任务不改仓库文件，跳过 git）**

无提交；把证据写进 `logs/tdengine_poc.md`。

**实测（2026-10-18，四问之一 = ✓ 能）**：进程属主 `admin`（uid 1000）、数据/日志落在
`/home/admin/tdengine/{data,log}`、stdout **0 条 Permission denied**、`bin/taos` 建库/插入/查询全通。
⚠ 两个计划外的坑：① 外层 tar 是"包中包"，`bin/` 不在最外层 —— 不跑 `install.sh` 就必须先
`tar -xzf package.tar.gz`；② 发行包**没有 `lib/`**，`bin/taos` 需要的 `libtaos.so` 要自己从
`driver/` 建软链（`taosd` 只用系统库）。另：`bin/taos` 会在家目录写 `~/.taos_history`（已删，别污染 `~/tdengine*` 之外）。

---

### Task 3: 起 taosAdapter + REST 冒烟

**Files:**
- Create: 盒子 `~/tdengine/cfg/taosadapter.toml`

- [x] **Step 1: 写 `taosadapter.toml`（把 taos 配置目录指到我们这份）**

```bash
ssh ty1200 'cat > ~/tdengine/cfg/taosadapter.toml <<EOF
taosConfigDir = "/home/admin/tdengine/cfg"
port          = 6041
logLevel      = "info"
EOF
cat ~/tdengine/cfg/taosadapter.toml'
```

- [x] **Step 2: 起 taosadapter**

```bash
ssh ty1200 'cd ~/tdengine && LD_LIBRARY_PATH=$PWD/lib nohup bin/taosadapter -c $PWD/cfg/taosadapter.toml > $PWD/log/taosadapter.stdout 2>&1 & sleep 4; \
  ss -ltn | grep ":6041" || echo "6041 还没监听"; tail -5 ~/tdengine/log/taosadapter.stdout'
```
Expected: **6041 监听**。

- [x] **Step 3: REST 冒烟：查版本**

```bash
ssh ty1200 'curl -s -u root:taosdata -d "SELECT SERVER_VERSION()" http://127.0.0.1:6041/rest/sql; echo'
```
Expected: JSON 形如 `{"code":0,"column_meta":[["server_version()","BINARY",...]],"data":[["3.3.8.8"]],"rows":1}`。

- [x] **Step 4: 改默认口令（安全底线，`root/taosdata` 不许留着）**

```bash
ssh ty1200 'curl -s -u root:taosdata -d "ALTER USER root PASS '"'"'<新口令>'"'"'" http://127.0.0.1:6041/rest/sql; echo; \
  curl -s -u root:<新口令> -d "SELECT 1" http://127.0.0.1:6041/rest/sql; echo'
```
Expected: 第一条 `code:0`；第二条用新口令仍 `code:0`，用旧口令应报错。
★ 新口令写进 `~/batterylab/td.env`（`chmod 600`），**不进 git**。

**实测（2026-10-18）**：6041 监听；REST 返回 `{"code":0,…"data":[["3.3.8.8"]]}`；默认口令已改，
新口令只在 `~/batterylab/td.env`（23 B / 600，内容形如 `TD_PW=…`，本文件与日志都不记明文）。
⚠ 计划里那三行 toml **不够**：taosAdapter 的 `[log] path` 默认 `/var/log/taos` ⇒ 首次启动直接
`panic: make dir for /var/log/taos fail: permission denied`；补 `[log] path` 指到用户目录才起来
（另加 `[monitor] disable`、`[uploadKeeper] enable=false` 免得每 15 s 报连不上 keeper）。
起 adapter 用的是 `setsid … </dev/null`（会话独立、PPID=1，不留被 init 收养的 bash 父进程）。

---

### Task 4: `td_ingest.py` 纯逻辑 + 第 13 套自检（TDD）

**Files:**
- Create: `neware_comms/td_ingest.py`
- Create: `neware_comms/selftest_tdengine.py`
- Modify: `neware_comms/部署.sh`（`RUNTIME_PY` 加 `td_ingest.py`；`TESTS` 加 `selftest_tdengine.py`）

- [x] **Step 1: 写失败的测试（真实夹具 + 假 taosAdapter）**

```python
# selftest_tdengine.py（片段：先写这三组）
from selftest_console import Checker
import td_ingest as T

def test_ts_rule():
    c = Checker()
    # 同一秒 3 行 → 主键必须相差 1 ms 且严格递增
    got = [T.ts_ms("2026-10-04 20:45:24", 0), T.ts_ms("2026-10-04 20:45:24", 1), T.ts_ms("2026-10-04 20:45:24", 2)]
    c.ok(got[1] - got[0] == 1 and got[2] - got[1] == 1 and got[0] % 1000 == 0,
         "★ 同秒内 3 行 → ts 相差 1 ms、且落在整秒上", str(got))
    # 真实样品（13,436 行）上必须零重复、严格单调
    rows = T.bucket_rows(Path("dev_data/channel=27-188-10-4/testid=266"))
    ts = T.build_ts_list(rows)
    c.ok(len(set(ts)) == len(ts), "★★ 真样品 13,436 行 → ts 零重复", f"{len(ts)-len(set(ts))} 重复")
    c.ok(all(ts[i] < ts[i+1] for i in range(len(ts)-1)), "★★ ts 严格单调")
    return c.report()

def test_rest_client_against_fake_adapter():
    # 起一个假 taosAdapter（stdlib http.server），只实现 POST /rest/sql
    # 断言：① 认证头是 Basic；② BODY 就是那条 SQL；③ code!=0 → 抛 TdError；④ 返回 rows/data 解析正确
    ...
```

- [x] **Step 2: 跑一遍，确认它**因为函数不存在而失败**

```bash
cd neware_comms && python selftest_tdengine.py
```
Expected: `AttributeError: module 'td_ingest' has no attribute 'ts_ms'`（**这就是"红"**）。

- [x] **Step 3: 写最小实现**

```python
# td_ingest.py（核心，全部标准库）
import csv, json, urllib.request, urllib.error
from pathlib import Path

class TdError(RuntimeError):
    pass

def ts_ms(atime: str, seq_in_second: int) -> int:
    """主键毫秒：atime（秒级）→ epoch 秒×1000 + 该秒内行序。

    ★ 为什么不是 testtime：实测它是"工步内相对 ms"（77% 重复、每工步归零）。
    ★ 为什么不用 atime×1000 直接当键：全量 41,821 行里同秒最多 10 行 ⇒ 会丢 6.69% 的点。
    ★ 亚秒位是"行序"，不是真实采样时刻（设备只给到秒）——这条要写进数据契约。
    """
    import datetime
    ep = int(datetime.datetime.strptime(atime.strip(), "%Y-%m-%d %H:%M:%S").timestamp())
    if seq_in_second >= 1000:
        raise TdError(f"同一秒超过 1000 行（{seq_in_second}），本规则失效")
    return ep * 1000 + seq_in_second

def bucket_rows(ddir: Path) -> list[dict]:
    """读一个桶的 detail.csv；**按 seqid 升序**（= 文件顺序），并断言 seqid 连续。"""
    rows = list(csv.DictReader(open(Path(ddir) / "detail.csv", encoding="utf-8-sig", newline="")))
    seq = [int(r["seqid"]) for r in rows]
    if seq != list(range(1, len(rows) + 1)):
        raise TdError("seqid 不是 1..N 连续：这份桶不能按行序做可重放主键")
    return rows

def build_ts_list(rows: list[dict]) -> list[int]:
    seen, out = {}, []
    for r in rows:
        k = seen.get(r["atime"], 0)
        out.append(ts_ms(r["atime"], k))
        seen[r["atime"]] = k + 1
    return out

def rest_sql(base: str, sql: str, user: str, password: str, timeout: float = 30) -> list:
    """POST /rest/sql；code!=0 抛 TdError（不许静默）。返回 data 二维数组。"""
    import base64
    req = urllib.request.Request(base.rstrip("/") + "/rest/sql", data=sql.encode("utf-8"),
                                 method="POST",
                                 headers={"Authorization": "Basic " + base64.b64encode(
                                     f"{user}:{password}".encode()).decode()})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError) as exc:
        raise TdError(f"连不上 taosAdapter：{type(exc).__name__}") from exc
    if body.get("code") != 0:
        raise TdError(f"SQL 失败 code={body.get('code')}: {body.get('desc')}")
    return body.get("data") or []
```

- [x] **Step 4: 再跑，确认**绿

```bash
cd neware_comms && python selftest_tdengine.py; echo "rc=$?"
```
Expected: `rc=0`。

- [x] **Step 5: 反证（技能/项目双重要求：每条断言都要能失败）**

```bash
python - <<'PY'
import td_ingest as T
orig = T.ts_ms
T.ts_ms = lambda a, k: 0            # 把规则弄坏
import selftest_tdengine as S
print("反证 rc =", S.test_ts_rule(), "（应为 1）")
T.ts_ms = orig
PY
```
Expected: 反证 `rc=1`（断言真的在测东西）。

- [x] **Step 6: 改部署清单并提交**

```bash
# 部署.sh: RUNTIME_PY 末尾加 td_ingest.py；TESTS 末尾加 selftest_tdengine.py
bash 部署.sh --check        # 应提示这两个新文件（本地有、盒子上还没有）
git add neware_comms/td_ingest.py neware_comms/selftest_tdengine.py neware_comms/部署.sh
git commit -m "td_ingest: 主键规则/REST 客户端 + 第 13 套自检（含反证）"
```

**实测（2026-10-18）**：第 13 套自检起步 **69 项**（①②=13、③=6、④=8、⑤⑥⑦⑧=31、⑨⑩=11）；
实际分成 4 个提交落地：`7236ca8`（主键规则 + 客户端 + 第 13 套）→ `97886ad`（UTC+8 写死）
→ `df11df0`（同秒计数键归一 + 兜底）→ `2965fe4`（建库建表 + 分批 + 台账 + CLI）。
反证真跑过：`T.ts_ms = lambda a,k: 0` 时那组断言当场红。**Task 8 又加了 ⑪ 段 12 项**（起停脚本），
全套总数见 Task 9。

---

### Task 5: 真机入库 41,821 行（量耗时）

**Files:** 无（数据落进 TDengine；台账落 `~/batterylab/td_ledger.json`）

- [x] **Step 1: 加"建库 + 灌一个桶"的入口（TDD 先写测试）**

```python
# selftest_tdengine.py 增：假 adapter 上验证 ingest() 会先建库建表、再分批 INSERT、最后写台账
def test_ingest_flow_on_fake():
    ...  # 断言：① 收到的 SQL 里有 CREATE DATABASE ... VGROUPS 2 ... BUFFER 64 / CREATE STABLE / INSERT INTO ... USING
         # ② 台账文件里出现 file_hash 与 parser_version；③ 同样的哈希再来一次 → 不发 INSERT（幂等）
```
Expected: 先红（`ingest` 不存在）→ 实现 → 绿。

- [x] **Step 2: 实现 `ensure_schema()` / `ingest()`（分批 5000 行一条 INSERT）**

```python
DDL_DB = ("CREATE DATABASE IF NOT EXISTS batterylab "
          "VGROUPS 2 REPLICA 1 BUFFER 64 PAGES 256 PAGESIZE 4 CACHEMODEL 'none' CACHESIZE 1")
DDL_STABLE = ("CREATE STABLE IF NOT EXISTS batterylab.points (ts TIMESTAMP, volt FLOAT, curr FLOAT, "
              "cap FLOAT, eng FLOAT, dcir FLOAT, temp FLOAT) TAGS (box_id NCHAR(32), devtype INT, "
              "tester INT, subdev INT, slot INT, test_run NCHAR(32))")
```
（子表名与 TAG 值按 `27-188-10-4`/`266` 生成：`batterylab.<box>_ch_27_188_10_4_t266`；TAG 里**必须有 devtype/subdevid**，见背景事实。）

- [x] **Step 3: 在盒子上灌真数据，记耗时**

```bash
ssh ty1200 'cd ~/batterylab && time python3 td_ingest.py --bucket data/channel=27-188-10-4/testid=266 \
  --base http://127.0.0.1:6041 --user root --password-file td.env'
```
（★ 2026-10-19 终审整理：手工命令统一用 `--password-file td.env` —— `--password` 会进 `ps`/shell 历史。）
Expected: 输出 `rows=41821 batches=9 elapsed=…s`；`time` 的 real 值记进 `logs/tdengine_poc.md`。

- [x] **Step 4: 记账核对**

```bash
ssh ty1200 'curl -s -u root:<pw> -d "SELECT COUNT(*) FROM batterylab.points" http://127.0.0.1:6041/rest/sql'
```
Expected: `41821`（与 CSV 行数**逐字相等**；少一条都要查）。

**实测（2026-10-18 23:52，盒子）**：`{"rows": 41821, "batches": 9, "skipped": false,
"elapsed_s": 0.9, "db_count": 41821}`，`time` 墙钟 ~1 s；台账落 `~/batterylab/td_ledger.json`。
`db_count` 是它灌完自己发的 `COUNT(*)`（不是我们另算的）；DDL 两条在所有 INSERT 之前。

---

### Task 6: 幂等与"同 ts 覆盖行为"（★ 回答四问之二）

**Files:** 无

- [x] **Step 1: 再灌一次同一个桶（期望：跳过）**

```bash
ssh ty1200 'cd ~/batterylab && time python3 td_ingest.py --bucket data/channel=27-188-10-4/testid=266 …'
# 再查 COUNT(*)
```
Expected: 第二次输出 `skip (already ingested, hash=…)`，耗时 <1 s，COUNT 仍 **41821**。

- [x] **Step 2: 实测"同 ts 覆盖还是报错"（把规则故意弄成 atime×1000，看 TDengine 的真实行为）**

```bash
ssh ty1200 'python3 td_ingest.py --bucket … --force --ts-mode naive  # 故意不加秒内行序
# 查 COUNT(*)：若变成 39024 ⇒ 覆盖；若报错 ⇒ 拒绝'
```
Expected: 二者之一，**如实记录**（这决定了将来"重放同一个桶会不会悄悄丢点"这个问题的答案；也解释了我们为什么必须用行序规则）。

- [x] **Step 3: 把两条结论写进 `logs/tdengine_poc.md`**

**实测（2026-10-19 00:0x，四问之二 = ✓ 静默覆盖）**：① 同一桶第二遍 → `skipped=true`、`batches=0`、
**一个请求都不发**、COUNT 仍 41821（幂等成立）。② `--force --ts-mode naive`（只用 `atime×1000`）
→ 灌完 COUNT(*) = **39,024**，即**丢 2,797 点 = 6.69%**，TDengine 既不报错也不拒绝
（last-write-wins）；而 `td_ingest` 的自核当场抛 `TdError` 并**没写台账** —— "naive 会丢点"
由程序大声挡住，不靠人记得。③ 恢复 `--force --ts-mode rule` → 41821、重复 0。
④ 第二个桶 `27-188-10-2/244`：**117,440 行 / 24 批 / 1.381 s**（≈8.5 万行/s），
两桶合计 **159,261 行**，`GROUP BY tbname` 逐表一致。全程 `~/batterylab/data` 只读。

---

### Task 7: 三类查询 + 与现有口径对账

**Files:** 无（SQL 与断言留档）

- [x] **Step 1: 三类查询计时（门槛：①<1s ②<1s ③<3s）**

```bash
ssh ty1200 'time curl -s -u root:<pw> -d "SELECT ts,volt,curr FROM batterylab.<子表> LIMIT 20000" http://127.0.0.1:6041/rest/sql > /dev/null
time curl -s -u root:<pw> -d "SELECT _wstart, AVG(cap) FROM batterylab.<子表> PARTITION BY …" http://127.0.0.1:6041/rest/sql > /dev/null'
```
（① 某颗全部逐点；② 按圈聚合；③ 与另一颗对齐曲线。三条的 real 值都记下来。）

- [x] **Step 2: 算"第 4 圈 / 末圈 / 保持率"并与 `probe` 对账**

```bash
# 用明细点重建：cap 是工步内累计 ⇒ 每个工步取 MAX，再按"重算圈号"求和（SQL 版本见清单 §5.2）
# 期望（已实测的基准）：第 4 圈 0.557311 mAh、末圈 0.554683 mAh、保持率 99.5285%（probe 报 99.53%）
```
Expected: 与上表**逐字对上差 ≤0.01%**；对不上就停下查（这是本项目"两套对账"的硬要求）。

- [x] **Step 3: 内存与磁盘放大率**

```bash
ssh ty1200 'docker stats --no-stream | head -1; ps -o rss= -C taosd | awk "{s+=\$1} END {print \"taosd RSS(MB):\", s/1024}"; \
  du -sh ~/tdengine/data; du -sh ~/batterylab/data/channel=27-188-10-4/testid=266/detail.csv'
```
Expected: RSS **<1 G**（应落在 0.3~0.8 G）；放大率 = `du(data)/5.4 MB` ≤1.5。

**实测（2026-10-19，三类查询各跑 3 次）**：① 逐点全量 `ts,volt,curr`（41,821 行，不加 LIMIT）
**0.031~0.060 s**；② 按圈聚合 `GROUP BY cycleid`（66 组）**0.004~0.006 s**；③ 跨颗对齐
**0.009~0.013 s**（门槛 3 s）。⚠ ③ 的"0 行"其实是两轮测试墙钟不重叠（10-4 是 09-28~10-08、
10-2 是 09-23~09-27）—— 按各自起点平移后复测 **2,446 对 / 0.013 s** 才算数；
另实测**聚合结果之间不能直接 JOIN**（`code=9828`：JOIN 必须以 ts 等值为条件）。
口径对账**差 0**（78 圈 / 第 4 圈 0.557311 / 末圈 0.554683 / 99.5285% / CE 88.47 与 99.68，
四个期望值全中；工步级 `cap` 最大差 2.87e-11 只是 FLOAT32 舍入）。
资源：常驻 **taosd 145.4 + taosAdapter 152.1 = 297.4 MiB**；放大率 **1.089×**；available 7788→7498 MB。
补充：两桶都哈希进了同一个 vnode（`VGROUPS 2` 但另一组是空的）—— 当前是单 vnode 热点，量大时要重测。

---

### Task 8: 回滚与"要不要常驻"的结论（★ 回答四问之三）

**Files:**
- Create: `neware_comms/td_start.sh`、`neware_comms/td_stop.sh`、`neware_comms/td_common.sh`（★ 计划外多一个：起与停共用的"认进程"判据，避免两边判据逐渐不一致）
- Create: 盒子 `~/batterylab/td.env`（口令，`chmod 600`，不进 git）
- Modify: `neware_comms/部署.sh`（`ROOT_SH` 加这三个 `.sh`）

- [x] **Step 1: 写起停脚本（按 pidfile；**绝不用 `pkill -f`**）**

计划里的骨架对，但**判据要更严**（实测形态：设备上有 `bash -c "… bin/taosd …"` 这种包装器，
按名字/片段匹配会命中它，甚至命中自己的 ssh 会话）。落地版：
- 判据收在 `td_common.sh` 唯一出处 = `/proc/<pid>/exe` **等于我们这份二进制** 且
  `cmdline` 里带着**我们这份 `-c` 配置**；pidfile 缺失/过期就扫 `/proc` **用同一套判据认领**；
  发现多个就报错退出（不替人挑）。
- `td_start.sh`：`setsid env LD_LIBRARY_PATH=$TD/lib:$TD/driver nohup … </dev/null &`，
  再按上面的判据把真 pid 认回来写 pidfile（setsid 会 fork，`$!` 不可信），等 6030（≤30 s）→ 起 adapter → 等 6041；
  收尾还做一次 REST 冒烟（有 `td.env` 时），失败大声报错。
- `td_stop.sh`：先 adapter 再 taosd；**SIGTERM 最多等 15 s**；停不下来就报失败并退出 1，
  **不自动改用强制终止**（硬杀可能把元数据/落盘丢在半路）。

- [x] **Step 2: 实测"回滚到底干不干净" —— ★ 本步骤相对计划有意的改动：不执行删除**

原步骤里有一条 `rm -rf ~/tdengine ~/tdengine_pkg`。**没有执行**（删除不可逆；这套库还要留着继续用，
用户也没要求删）：改成"停掉 + 把回滚配方原样写下来，只写不删"（配方落 `AGENTS.md` §五之四）。已验证的部分：

```bash
ssh ty1200 'bash ~/batterylab/td_stop.sh; ss -ltn | grep -E ":6030|:6041" || echo "两个端口都放了"'
ssh ty1200 'bash ~/batterylab/td_start.sh; ss -ltn | grep -E ":6030|:6041"'
```
Expected: 停完两个端口都不监听；起回来两个端口都在。

**回滚配方（写下来，不在任何时候自动执行）**：先 `bash ~/batterylab/td_stop.sh`，然后
（路径与体积 2026-10-19 实测）`~/tdengine` **758 MB**（含 bin/taosd 100 MB、包内 package.tar.gz 168 MB、data 21 MB）、
`~/tdengine_pkg` **212 MB**、`~/batterylab/td.env` **23 B**、`~/batterylab/td_ledger.json` **812 B**：

```bash
ssh ty1200 'rm -rf ~/tdengine ~/tdengine_pkg ~/batterylab/td_ledger.json ~/batterylab/td.env'
# 更彻底的一条（连台账副本一起清）：
#   ssh ty1200 'rm -rf ~/tdengine ~/tdengine_pkg ~/batterylab/td_ledger*.json ~/batterylab/td.env'
```

- [x] **Step 3: 回答四问之三（重启自恢复）**

结论写法（如实）：**tar.gz 用户态路线不会自恢复**（与现在的 `console.py`/`collector.py` 一样）；要自恢复有两条：① 让 admin 的 crontab 加 `@reboot bash ~/batterylab/td_start.sh`（crontab 现在只有一条 dh-lab 任务）；② 改用 docker（dockerd 已 `enabled`，但**本机自 09-17 从未重启过**，这条链也没被验证）。**推荐 ①**：与现有服务形态一致、回滚仍是删目录。
⚠ 加 crontab 属改系统配置 ⇒ **要用户批准**。

**实测（2026-10-19，四问之三 = ❌ 用户态不会自恢复）**：`uptime -s = 2026-09-17 17:03:24`
（此后没重启过）；`systemctl is-enabled docker` = `enabled`；三个容器 `RestartPolicy` =
qwen36 `always` / dh-collect `unless-stopped` / qwenpaw `always`，但 `StartedAt` 全都晚于开机
（qwenpaw 09-17T11:28Z、dh-collect 10-13T10:39Z、qwen36 10-15T14:04Z）⇒ **docker 那条链
"配置在、从未被重启验证过"**。`crontab -l`（admin）现况：**只有一条** dh-lab 的
`* * * * * … dh_pull.py …` ⇒ 加 `@reboot` 行可选但**属改系统配置，本次没加**（等用户批准）。

- [x] **Step 4: 提交脚本**

```bash
git add neware_comms/td_start.sh neware_comms/td_stop.sh neware_comms/td_common.sh \
        neware_comms/selftest_tdengine.py neware_comms/部署.sh
git commit -m "td: 起停脚本 + 自检 + AGENTS.md/清单/计划回填实测"
```

**实测（2026-10-19，真机 stop→start）**：`td_stop.sh` → `ss -ltn` 里 6030/6041 **消失**、
`pgrep` 无进程、pidfile 清掉；`td_start.sh` → 两个端口**回来**、新进程 SID=自身（setsid 生效）、
`SELECT COUNT(*) FROM batterylab.points` 仍 **159,261**（**自愈式重启不丢数据**）。
两个方向各连跑两次都幂等（"已在跑" / "没在跑"）。★ 第一次停机时**还没有 pidfile**
⇒ 走的就是"扫 `/proc` 按 exe+cmdline 认领"那条路，实测有效。
自检 ⑪ 段 **12 项**（含"脚本里不含 pkill"的禁止项，反证：临时给 `td_start.sh` 塞一行
`pkill -f taosd` → 该项当场红，删掉即绿）。

---

### Task 9: 文档（数据契约 + 清单四问 + AGENTS.md）

**Files:**
- Modify: `AGENTS.md`（§五之二 数据契约：加"两套编号映射 + 中心怎么读"；并**登记本计划一行**）
- Modify: `C:\Users\gzz25\Desktop\TDengine落地清单.md`（§9.5 四问回填 + POC 实测数字）
- Modify: `neware_comms/docs/superpowers/plans/2026-10-18-tdengine-poc.md`（勾掉 checkbox、补实测值）

- [x] **Step 1: 数据契约加两条**

```markdown
**两套编号的映射**：通道全名 `27-188-10-4` = `devtype-devid-subdevid-chlid`
⇒ `channel ↔ devtype + tester(devid) + subdev(subdevid) + slot(chlid)`；`testid ↔ test_run`（**会重复**，同批启动的通道共用）。
**库里的主键**：`ts_ms = atime 秒×1000 + 该秒内行序`（亚秒位是行序、不是采样时刻；设备只给到秒）。
```

- [x] **Step 2: 回填清单 §9.5 四问 + POC 数字**（写入实测值，不写"感觉"）

**实测（2026-10-19）**：清单 §9.5 四条全部替换成已验结论（非 root ✓ / 同 ts 静默覆盖 ✓ /
自恢复 ❌ 不会自恢复 + 两条选项 / FQDN 用 `localhost` 绕开 ✓）；§8 的 POC 表补上我方数字
（写入 0.90 s 与 1.38 s、三类查询 0.031~0.060 / 0.004~0.006 / 0.009~0.013 s、
常驻 297 MB、放大率 1.089×、对账差 0）。

- [x] **Step 3: 跑全套自检（本地 + 盒子），确认第 13 套进去了且全绿**

```bash
cd neware_comms && for f in selftest_*.py; do python $f >/dev/null 2>&1; echo "$f=$?"; done
```
Expected: 13 套全 0。

**实测（2026-10-19）**：本地 **13 套 rc=0**；盒子上跑一遍也 **13 套 rc=0**
（盒子没 node，⑬/㉟ 两组 JS 用例按惯例 SKIP、不算失败）。
第 13 套 `selftest_tdengine.py` 经终审两轮补强后 **135 项**（九段：13/6/8/32/11/29/14/16/6）。

- [x] **Step 4: 提交**

```bash
git add -A && git commit -m "docs: TDengine POC 实测结论 + 数据契约补两套编号映射"
```

**实测（2026-10-19）**：实际提交信息 `td: 起停脚本 + 自检 + AGENTS.md/清单/计划回填实测`
（含三个起停 `.sh`、`selftest_tdengine.py` ⑪ 段、`部署.sh` 的 `ROOT_SH` 清单、
`AGENTS.md` §五之二/§五之四/六套自检计数、桌面清单 §8/§9.5、本计划回填）。

---

## 终审修正（2026-10-19，五条必须修 + 三条建议）

| # | 终审判定 | 改法 | 覆盖它的断言 / 反证（临时改坏 → 必须红） |
|---|---|---|---|
| 1 | 台账 key 太弱 + `--ledger` 相对路径 ⇒ **两条静默路径**（换目录/换 `--box-id` 静默多一张子表；同一个 key 换另一份桶 ⇒ DROP 掉真桶装小桶还报成功） | ① key 改 `box_id\|channel\|testid`（旧键 `ledger_load` 就地升级）；② 台账记**桶的绝对路径**，同 key 换桶**拒绝**（老条目没记桶路径的也拒绝 —— 没法确认就不猜）；③ 台账没这条 key 而库里已有行 **拒绝**；④ 同一份字节已在别的 key 下灌过 **拒绝**；⑤ `--ledger` 默认绝对路径 + `Path(...).resolve()` 并打进输出 JSON | ⑫(a~f)：库里 7 行/桶路径不同/老条目/同字节另一 key 各断言"抛 TdError 且**一条 INSERT 都没发**"；⑬：`--ledger` 默认绝对、相对路径被 resolve；**反证 7 条全红** |
| 2 | 灌到一半失败后重跑永远不成功，错误文案也没出路 | ① 错误文案补"台账已记 pending ⇒ 直接重跑（要强灌用 --force）"；② **第一批 INSERT 之前先写 `state="pending"`**，下轮见到 pending 就**先 DROP 再重灌**，成功后改写成 `done` | ⑫(a)：第 2 批失败 → 台账 pending + 库里半份 5000；**不带 force 重跑** → DROP 在 INSERT 之前、最终 12000、state=done。反证（删掉 pending 写入）红了 |
| 3 | `td_start.sh` 等待循环 `find_live … \|\| rc=$?` 成功时不刷新 rc ⇒ 冷启动每次白等满 | 循环收进 `td_common.sh` 的 `wait_live`：`find_live; rc=$?` 紧挨着取状态码 | ⑭：打桩让 `find_live` 第 2 次成功 → 断言 `calls=2 / slept=1`（**提前 break**）；另有等满返回 1、有歧义立刻返回 2。反证（写回 `\|\| rc=$?`）红了 |
| 4 | "已在跑"分支不验端口，末尾却无条件打"就绪"；`td.env` 不在时冒烟静默跳过 | ① 已在一跑的进程也走 `require_listening`（端口不在监听就 die）；② 没有 `td.env` 时**明说"没做 REST 冒烟"**（不许静默） | ⑪：断言 `td_start.sh` 里 `require_listening "$port"` 存在；⑭：打桩 `listening` 返回 1 → `require_listening` rc=1 且消息带"没监听"（端口在监听则放行，不是恒失败）。反证 2 条都红了 |
| 5 | 活文档缺"时间基准"（REST 读回 `…Z`，SQL 字面量按 +08 解析，差 8 小时） | `AGENTS.md` §五之四 补两句（读侧带 `?tz=Asia/Shanghai` 或明确接受 Z；字面量按 +08）；`td_ingest.py` 模块头记同一句 | 真机实测四条 SQL 并列（`21:50:01` 命中 / `13:50:01` 不命中 / `…Z` 命中 / `+08:00` 命中），数字写进文档 |
| 建议 | 端口号两处各写一份 | 收进 `td_common.sh`（`TD_TAOSD_PORT` / `TD_ADAPTER_PORT`） | ⑪：解析 td_common 的定义 + 断言两个入口脚本**不再赋值**；⑭：source 出来就是 `6030/6041`。反证红了 |
| 建议 | `--password` 只能走命令行（进 ps/历史） | 新增 `--password-file`（认 `TD_PW=…`，也认整个文件一行口令）；文档手工命令改用它 | ⑬：CRLF/注释/引号/缺文件/没有 TD_PW 五种；`main()` 打桩断言口令真的传下去了。反证 2 条红了 |
| 建议 | ROOT_SH 断言是子串匹配（注释里出现也算过） | 改成**解析 `ROOT_SH="…"` 那一行的取值**再比；备份环节的断言改成**只看备份那一段** | ⑪：两条都解析/限定范围。反证：把 `ROOT_SH` 改回只剩 `service.sh`（另一处注释里仍提到 td_start.sh）→ 红 ✅ |
| 建议 | 缺两条测试：CLI argparse 行为、COUNT 自核本身会抛 | ⑬ 覆盖 argparse（口令二选一、rc=2、BOX_ID 默认、ledger 绝对化）；⑫(e) 造"库里少一行" → 必须抛且台账停在 pending，修好后重跑自愈 | 反证：把 COUNT 比较改成 `if False` → 红 ✅；把 `ap.error` 删掉 → 红 ✅ |
| 建议 | `部署.sh` 备份清单漏了 `ROOT_SH` | 备份命令里加 `for f in $ROOT_SH; do cp -a …` | ⑪：断言备份那一段含 `$ROOT_SH`。反证：删掉那一行 → 红 ✅（且这条反证第一次**没红**，因为断言按全文匹配被别处的同名字样蒙过 —— 顺手把断言收紧到备份段） |

反证合计 **18 条**（脚本逐条改坏→跑对应测试函数→还原），全部当场红 —— 其中一条**第一次没红**：
"部署.sh 备份含 ROOT_SH" 原来按全文子串匹配，被别处的同名字样蒙过；把断言收紧到**只看备份那一段**之后才红
（这正好说明"能失败的断言"要自己先反证一遍）。真机复跑：`--force` 重灌 10-4/266
（41,821 行 / 0.539 s / `db_count=41821`）+ 不带 force 再跑一次（`skipped=true`、零请求），
`COUNT(*)` 仍 159,261；另在**真机上复现了两处拒绝**：① 换工作目录 + 换 `--box-id` ⇒ 同字节不同 key，拒绝；
② 换一份台账路径 ⇒ 库里已有 41821 行而台账没记录，拒绝且**一份台账都没写**（`ls` 证实文件不存在）。
`--force` 那一次顺手把盒子上的老台账**升级成了新键**（10-2/244 那条带 `upgraded_from`）。

### 复审残留三条（2026-10-19，第二轮；结论是"可合入，三条不阻塞但都在本项目最忌讳的类别里"）

1. **`--force` 的窄窗口（静默丢数）**：原顺序是 `DROP` → 写 `pending`；"DROP 已生效、pending 还没写盘"
   之间死掉 ⇒ 台账仍是 `done` + 同哈希 ⇒ 原样重跑返回 `skipped=True, rows=N`，而库里其实 0 行。
   → **pending 挪到 DROP 之前**（无副作用，一行位置调整）。测试：假 adapter 加 `fail_after_drop`
   （DROP 照做、然后才报错）→ 断言台账**已经是 pending**、库里那表**真是 0 行**、不带 force 重跑自愈（非 skipped）。
2. **守卫放行 pending**：桶灌失败留下 pending 后，换个 `--box-id` 重跑会被放行 ⇒ 库里"半份 A + 全份 B"
   两张同内容子表。→ **选①：让守卫对 pending 也生效**（要求 `--force`）——理由：同 key 的续灌路径由
   `k != key` 排除，不受影响；"半份 + 全份"和"两份全份"一样是对不上账的状态，放行只会更难查。
   消息里点名那份是 pending（`…（pending）`）。
3. **假绿断言**：⑪ 里 `require_listening` 那条原来是**全文子串匹配** —— 把调用那行注释掉、字面量还在，
   全套仍绿。→ 改成**从锚点注释 `TD-ALREADY-RUNNING` 截出"已在跑"分支、去掉注释行后只认可执行行**
   （`td_start.sh` 里该锚点已写明"改这段别删锚点"）。反证：注释掉调用 → 必须红。

反证 3 条全红；第 13 套 `selftest_tdengine.py` 增至 **135 项**（九段：13/6/8/32/11/29/14/16/6）。

---

## 自查（写完对一遍）

- **覆盖**：背景表里的 7 条事实 → 各自落在 Task 2/3/5/6/7；四问 → Task 2（非 root）、Task 6（同 ts 行为）、Task 8（自恢复）、Task 2 Step 2（FQDN 用 `localhost` 绕开，避免动系统文件）。清单 §1/§3/§7 的修正 → 已在本计划起草前写回清单。
- **无占位**：每个改动步骤都有可直接粘的命令或代码；无 TBD/TODO。
- **命名一致**：`ts_ms / bucket_rows / build_ts_list / rest_sql / TdError / td_start.sh / td_stop.sh` 全计划统一；`ingest()` 在两处出现且参数一致。
- **风险**：下载 ~16 分钟是本计划最长的一段（可断点续传）；Task 2 是全计划最大不确定点（非 root + FQDN），最坏结果是"官方不支持用户态" —— 那时退回 docker 路线（注意：官方也提供 **docker 镜像 tar.gz**，`tdengine-tsdb-oss-docker-3.3.8.8-linux-x64.tar.gz`，252.07 MB，可 `docker load`，无需 Docker Hub）。

---

## 收尾（2026-10-19 用户决定）

1. **自恢复：已加** —— admin crontab 加 `@reboot /bin/bash ~/batterylab/td_start.sh >> ~/batterylab/logs/td_start_cron.log 2>&1`（别人的 dh-lab 行保留）；**cron 裸环境冷启动实测 rc=0、端口回来、REST 冒烟过、159,261 行不丢**。⚠ 真重启未验（盒子自 09-17 未重启），下次维护重启时看日志。
2. **端口暴露：暂不收紧**（用户：目前没有安全问题、也没有防火墙）—— 6030/6041 仍绑 `0.0.0.0`，口令已改。
3. **回滚：不执行删除**（用户：效果不错，保留）—— 配方仍在 `AGENTS.md §五之四`。
4. **分支：留在 `feat/ai-console-frontend` 继续开发**（不合 main）。
