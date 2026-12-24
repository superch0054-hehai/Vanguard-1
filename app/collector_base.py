from __future__ import annotations

from datetime import datetime
from pathlib import Path

from neware_client import Channel

# ★ 本项目 8 路专属通道：10-1~10-4 是实验数据（1/2 长循环、3/4 倍率），10-5~10-8 是专属/控制通道。
# ⚠️ 2026-10-03 踩过：手动跑 `--incremental-now` 没带 `--channels`，旧默认是
#   「自动发现设备上全部通道」，于是把别人 58 个通道的测试数据全拉进了 data/live/。
#   现在不填 `--channels` 就只扫下面这八颗 —— 别人的测试一概不碰。
WATCH_CHANNELS = ("27-188-10-1,27-188-10-2,27-188-10-3,27-188-10-4,"
                  "27-188-10-5,27-188-10-6,27-188-10-7,27-188-10-8")

VERSION = "1.0"

# 认为"测试已经结束"的状态
DONE_STATUSES = {"finish", "stop", "protect"}

# ---------------------------------------------------------------------------
# 连接状态机
# ---------------------------------------------------------------------------
# 为什么要有它：采集器是 BTS 502 的**唯一客户端**，长连接超时后可能进入
# “命令发得出去、回包交替为空”的半死状态。恢复策略本来散在 `poll_once`、
# `live_pass`、主循环三处，排障时只能翻日志猜“现在到底连没连上、在不在恢复”。
# 现在收成一个字段：每次**变化**打一行 `[连接状态] OLD -> NEW（原因）`。
# ★ 状态只用于观测：是否采集、要不要跳过，仍由原有数据判据（空回包、水位、锁）
#   决定，所以行为与改动前等价 —— 状态不参与业务分支。
CONN_CONNECTING = "CONNECTING"      # 还没有可用连接（刚启动 / 首次连接中）
CONN_READY = "READY"                # 连接可用，最近一轮设备回答正常
CONN_DEGRADED = "DEGRADED"          # 收到异常回包（空状态/全 unknown），还没断开
CONN_RECONNECTING = "RECONNECTING"  # 已主动断开，等主循环下一轮重连
CONN_STOPPED = "STOPPED"            # 主动收工（服务退出 / 一轮跑完）
CONN_STATES = (CONN_CONNECTING, CONN_READY, CONN_DEGRADED,
               CONN_RECONNECTING, CONN_STOPPED)

# 连续几轮异常才主动断开重连。2 = "不是一次抖动，但也别等到十分钟"。
ANOMALY_LIMIT = 2

# ★ 桶不一致时的统一处置提示。**不要指向会删掉的临时脚本** ——
# 长期有效的指引走故障速查，一次性处理记录在桶内 `_repair/`。
BUCKET_REPAIR_HINT = ("先按故障速查核对（桶内 _repair/ 有历史处理记录）")


def log(msg: str, level: str = "INFO") -> None:
    """日志走 stdout —— 容器里 journalctl/docker logs 直接收。"""
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {level:<5} {msg}", flush=True)


# ---------------------------------------------------------------------------
# 落盘结构
# ---------------------------------------------------------------------------

def channel_dir(root: Path, ch: Channel) -> Path:
    return root / f"channel={ch.key}"


def dataset_dir(root: Path, ch: Channel, testid: str) -> Path:
    return channel_dir(root, ch) / f"testid={testid}"
