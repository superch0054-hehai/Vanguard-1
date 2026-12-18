#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Neware 数据采集服务 —— 交付物的主体。

职责：**把测试跑完的数据完整、正确地拿到并落盘，并关联到具体电池。**

它做四件事
----------
1. **盯着测试**：定时查通道状态，发现哪些测试跑完了
2. **抓身份**：拿条码和测试号 —— ★ 必须在通道被复用之前抓到，否则永久丢失
3. **拉数据**：等上传完整 → 拉工步层 + 明细 → 落盘
4. **记元数据**：哪份数据对应哪颗电池、什么时候采的、用什么版本解析的

设计要点（都是从现场教训来的）
------------------------------
* **状态变化触发**，不是无脑全量轮询 —— 省资源，也不给客户端添压力
* **拉之前先等上传完整**（`inquiredf`）—— 没传完就拉会缺尾部数据
* **条码只在"测试结束后、下次测试开始前"这个窗口内有效** ——
  所以测试还在跑的时候就要把 `(通道, testid)` 记下来，结束时校验一致才采
* **幂等**：同一 `(通道, testid)` 只采一次，重启后不重复采
* **数据一律落盘到 DATA_DIR**，容器化时把这个目录挂出来就行
* **心跳写 status.json** —— 否则服务静默卡死你发现不了
* **连接状态是一个显式状态机**（`CONNECTING / READY / DEGRADED / RECONNECTING /
  STOPPED`）：每次**变化**打一行 `[连接状态] OLD -> NEW（原因）`，稳态不打 ——
  这样"现在连没连上、在不在恢复"一眼可读，而不是只能翻几条日志去猜

用法
----
    # 最简单：自动发现所有通道，用默认参数
    python3 collector.py --host 10.201.47.169

    # 只盯三个通道，每 20 秒轮询一次
    python3 collector.py --host 10.201.47.169 \
        --channels 27-188-10-1,27-188-10-2,27-188-10-3 --interval 20

    # 试跑一次（不落盘，只看会发现什么）
    python3 collector.py --host 10.201.47.169 --dry-run --once

环境变量也可以（容器里更方便）：
    BTS_HOST, BTS_PORT, BTS_CHANNELS, DATA_DIR, POLL_INTERVAL
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path

import data_quality
import paths
from typing import Any

from neware_client import (
    NewareClient,
    NewareError,
    Channel,
    TcpTransport,
    PipeTransport,
    DEVTYPE_NAMES,
    STATUS_NAMES,
    STEPTYPE_NAMES,
    MAX_DOWNLOAD_COUNT,
    parse_channel,
    write_rows,
)
from probe import soh_preview
import grid_live
import guard
import control_queue
import startstop_queue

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
#   长期有效的指引写在 AGENTS.md §五之三（故障速查），一次性的处理记录在桶内 `_repair/`。
BUCKET_REPAIR_HINT = ("先按 AGENTS.md §五之三 故障速查核对"
                      "（桶内 _repair/ 有 10-2/264 那次的处理记录）")


class BucketBusy(Exception):
    """桶正被另一个进程写（`collector.lock` 新鲜）。本轮跳过，不是错误数据。"""


@dataclass
class _CatchUp:
    """一个通道的"补这一段"任务：下载分片跨 tick 进行，提交时再持锁复核。

    为什么要跨 tick：旧版在水位检查通过后一口气下完（大桶 40 万行 = 几分钟），
    期间 live/control/startstop 全部等待。现在每 tick 只搬一小段，
    搬完再落盘 —— 落盘前必须重新读水位，确认期间没有别的进程写过。
    """
    ch: Any
    testid: str
    count: int
    wm: int
    complete: bool
    pos: int
    rows: list[dict[str, Any]] = field(default_factory=list)
    added: int = 0

    @property
    def done(self) -> bool:
        return self.pos > self.count


@dataclass
class _PendingFinish:
    """待办"测试结束补最后一段"：先探上传，再分片补尾，最后核对。

    旧版这一段是同步的（等上传最长 900s + 尾段整段下载），
    用户暂停/停止时看到的"平台没反应"就卡在这里。
    """
    ch: Any
    testid: str
    total: int
    complete: bool
    deadline: float
    next_probe: float = 0.0
    last_count: int = -1
    phase: str = "upload"          # upload → download → done
    catchup: "_CatchUp | None" = None


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

@dataclass
class Config:
    host: str = "10.201.47.169"
    port: int = 502
    transport: str = "tcp"
    pipe: str | None = None
    channels: list[str] = field(default_factory=list)   # 空 = 自动发现全部
    data_dir: Path = paths.DATA_DIR
    poll_interval: float = 30.0      # 轮询间隔，协议实时性不优于 5 秒
    # ★ 八通道看板的实时快照：**只有采集器连 BTS**，每 5 秒写一次快照；
    #   页面只读文件。5 秒是协议实时性下限，不要再调低。设 0 可关闭（排障/离线环境）。
    live_interval: float = 5.0
    settle_seconds: float = 30.0     # 发现结束后先等一会儿，给中位机时间
    max_wait_upload: float = 900.0   # 等上传完整的最长秒数
    reconnect_delay: float = 15.0    # 断线后重连间隔
    timeout: float = 30.0
    detail_enabled: bool = True      # 是否拉明细（数据量大，可按需关）
    dry_run: bool = False
    once: bool = False
    backfill: bool = False      # 启动时补采"已结束但没采过"的测试
    backfill_max: int = 5       # 一次最多补采几个通道，防止一上来拉爆
    log_json: bool = False
    # ---- 每日增量读取（live 区）----
    # 需求："一天能更新一次数据就行，不要等电池停下来才能读取数据"。
    # 增量数据写 live 区，**绝不混进正式数据集** —— 结束时那次正式采集照旧，
    # 口径、对账结果、已有报告都不受影响。
    incremental_enabled: bool = True
    incremental_hour: int = 2       # 每天几点跑一轮（失败则每 30 分钟重试到当天成功）
    incremental_now: bool = False   # 手动跑一轮就退出（验收 / 临时用）
    # ---- 多设备（2026-11-25 起）----
    # 设备注册表描述"平台里有哪些设备、哪些通道"。**文件缺失时只跑老 8 路**，
    # 行为与 v1.8 完全一致；`--no-instruments` 是回到 v1.8 的排障开关。
    devices_config: Path = paths.CONFIG_DIR / "devices.json"
    instruments_enabled: bool = True

    @classmethod
    def from_args(cls, args: argparse.Namespace) -> "Config":
        env = os.environ
        cfg = cls()
        cfg.host = args.host or env.get("BTS_HOST", cfg.host)
        cfg.port = args.port or int(env.get("BTS_PORT", cfg.port))
        cfg.transport = args.transport or env.get("BTS_TRANSPORT", cfg.transport)
        cfg.pipe = args.pipe or env.get("BTS_PIPE")

        # ★ 不填 --channels / 环境变量时，只用本项目的 8 路（见 WATCH_CHANNELS）：
        #   以前这里是"空 → 自动发现设备上全部通道"，2026-10-03 因此误拉了别人 58 个通道。
        raw_channels = (args.channels or env.get("BTS_CHANNELS")
                        or WATCH_CHANNELS)
        cfg.channels = [c.strip() for c in raw_channels.split(",") if c.strip()]
        if raw_channels == WATCH_CHANNELS and not args.channels:
            print(f"  通道未指定 → 只采集本项目通道：{WATCH_CHANNELS}"
                  "（要别的通道请显式给 --channels）")

        cfg.data_dir = Path(args.data_dir or env.get("DATA_DIR", cfg.data_dir))
        cfg.poll_interval = args.interval or float(
            env.get("POLL_INTERVAL", cfg.poll_interval))
        cfg.live_interval = (args.live_interval
                             if getattr(args, "live_interval", None) is not None
                             else float(env.get("GRID_LIVE_INTERVAL", cfg.live_interval)))
        cfg.settle_seconds = float(env.get("SETTLE_SECONDS", cfg.settle_seconds))
        cfg.max_wait_upload = float(
            env.get("MAX_WAIT_UPLOAD", cfg.max_wait_upload))
        cfg.timeout = args.timeout or cfg.timeout
        cfg.dry_run = args.dry_run
        cfg.once = args.once
        cfg.backfill = args.backfill
        cfg.backfill_max = args.backfill_max
        cfg.detail_enabled = not args.no_detail
        cfg.incremental_enabled = not args.no_incremental
        cfg.incremental_hour = getattr(args, "incremental_hour", 2)
        cfg.incremental_now = args.incremental_now
        cfg.instruments_enabled = not getattr(args, "no_instruments", False)
        cfg.devices_config = Path(
            getattr(args, "devices_config", None)
            or env.get("DEVICES_CONFIG", cfg.devices_config))
        return cfg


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


def dedupe_detail_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict]:
    """按 seqid 保**第一份**：恢复「文件顺序 = seqid 顺序」这个只追加前提。

    两道保险：① 同一 seqid 的两份必须逐字段相同，不同就整体拒绝（不猜该留哪份）；
    ② 保留下来的 seqid 必须严格递增。返回 (保留行, 说明)。
    ★ 解析与 `Collector._as_int` 同一套：不截断 2.5、不接受 Inf，整数 0 是合法 seqid。
    ★ 拒绝时返回的键集与成功时恒定（`dropped` 三项为零值），调用方不必分支取键。
    """
    def fail(reason: str) -> tuple[list[dict[str, Any]], dict]:
        return [], {"ok": False, "reason": reason, "dropped": 0,
                    "dropped_first": None, "dropped_last": None}

    def seqid_of(row: dict[str, Any]) -> int:
        raw = "" if row.get("seqid") is None else str(row.get("seqid")).strip()
        return Collector._as_int(raw)      # 坏值抛 ValueError，由调用处拒绝

    seen: dict[int, dict[str, Any]] = {}
    kept: list[dict[str, Any]] = []
    dropped: list[int] = []
    for i, row in enumerate(rows, start=2):
        try:
            sid = seqid_of(row)
        except (TypeError, ValueError, OverflowError):
            raw = "" if row.get("seqid") is None else str(row.get("seqid")).strip()
            return fail(f"第 {i} 行 seqid 不是整数：{raw!r}")
        first = seen.get(sid)
        if first is not None:
            if first != row:
                fields = sorted(k for k in set(first) | set(row) if first.get(k) != row.get(k))
                return fail(f"seqid {sid} 的两份不相同（字段 {fields[:5]}），拒绝去重")
            dropped.append(sid)
        else:
            seen[sid] = row
            kept.append(row)               # ★ 保留第一次出现的对象本身（不复制、不替换）
    try:
        ids = [seqid_of(r) for r in kept]
    except (TypeError, ValueError, OverflowError) as exc:
        return fail(f"保留行的 seqid 无法解析：{exc}")
    if ids != sorted(set(ids)):
        return fail("保留下来的 seqid 不是严格递增")
    return kept, {"ok": True, "reason": "", "dropped": len(dropped),
                  "dropped_first": dropped[0] if dropped else None,
                  "dropped_last": dropped[-1] if dropped else None}



class Manifest:
    """索引：每份数据集一行 JSON，方便后续检索和追溯。

    用 JSONL（每行一个 JSON）而不是一个大 JSON —— 追加安全，
    服务被强杀也不会把整个索引写坏。
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: dict[str, Any]) -> None:
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def load_all(self, dedupe: bool = True) -> list[dict[str, Any]]:
        """读出索引。

        ★ 2026-10-06：默认**按 key 去重、后来的那一行算数**。
        为什么：水桶模型下同一轮测试会被记多次（第一次加水时记一笔、
        结束时再记一笔更新），JSONL 只能追加。不去重的话，
        "数据集清单"里同一份数据会重复出现好几次。
        """
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        if not dedupe:
            return out
        latest: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for r in out:
            k = r.get("key") or f"#{len(order)}"
            if k not in latest:
                order.append(k)
            latest[k] = r          # 后来的覆盖先前的
        return [latest[k] for k in order]

    def collected_keys(self) -> set[str]:
        """已经采过的 (通道|测试号)，用来做幂等。"""
        return {r.get("key", "") for r in self.load_all() if r.get("key")}


# ---------------------------------------------------------------------------
# 采集器
# ---------------------------------------------------------------------------

class Collector:
    ANOMALY_LIMIT = ANOMALY_LIMIT      # 类属性：测试与运维读同一个数（不硬编码 2）

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.root: Path = cfg.data_dir
        self.manifest = Manifest(self.root / "manifest.jsonl")
        self.status_path = self.root / "status.json"
        self.collected: set[str] = set()
        self.channels: list[Channel] = []
        self.last_status: dict[str, str] = {}
        # ★ 测试进行中记录的 (通道 -> 测试号)，用于结束后校验没有被复用
        self.running_testid: dict[str, str] = {}
        self.client: NewareClient | None = None
        self.transport: Any = None
        self._started_at = time.monotonic()
        # 每日增量读取：下一次该跑的时间点。None = 还没排过（启动时先立即补拉一轮）。
        self.next_incremental: datetime | None = None
        # 实时快照：只在错误内容变化时打日志，避免设备断线时每 10 秒刷屏。
        self._last_live_error: str = ""
        # ★ 2026-11-22 分片/让步状态：
        #   _last_live_rows 保留最近一份完整快照，状态段先写时用它合并旧数值；
        #   _catchups 是按通道的增量任务（每 tick 搬一批）；
        #   _pending_finish 是"测试结束"待办（等上传/补尾段分多轮做）。
        self._last_live_rows: list[dict[str, Any]] = []
        self._last_live_at: float = 0.0
        self._catchups: dict[str, _CatchUp] = {}
        self._pending_finish: dict[str, _PendingFinish] = {}
        self._incremental_errors: int = 0
        # 守卫提示（只提示、不发设备命令）：每通道的连续命中计数 + 上次告警文本
        self._guard_state: dict[str, dict[str, int]] = {}
        self._guard_last: dict[str, tuple[str, ...]] = {}
        # ★ 连接状态机（2026-10-29）：纯观测，不参与业务分支（见文件头常量注释）。
        #   初始 CONNECTING —— 进程刚起来、还没有可用连接。
        self.conn_state: str = CONN_CONNECTING
        # 连续异常轮数**按证据来源分开数**：状态轮询 30 秒一轮、看板快照 10 秒一轮。
        # 共用一本账时，一次成功的轮询会把两次快照异常“洗白”，
        # “连续两轮异常就断开重连”这条自愈路径就永远走不到（2026-10-23 真机教训）。
        self._poll_anomalies: int = 0
        # BTS 长连接超时后可能进入“每条命令都收到空响应”的半死状态
        # （2026-10-23 实测 02:23 超时后一直空白，重启才恢复）。
        self._live_anomalies: int = 0

    # -- 连接状态机 --------------------------------------------------------

    @staticmethod
    def _why_brief(text: str, limit: int = 80) -> str:
        """状态原因只留一句话：折掉换行、超长截断。

        状态日志会被反复读，也可能被贴进工单；协议帧里可能带几百字节原始报文，
        不许整段塞进来（本项目本来也不打印任何凭证）。
        """
        one = " ".join(str(text).split())
        return one if len(one) <= limit else one[:limit - 1] + "…"

    def _set_state(self, new: str, why: str) -> bool:
        """切连接状态，**只在真的变化时**打一行日志。返回是否发生了转换。

        稳态不打印是刻意的：轮询 30 秒一次、快照 10 秒一次，每轮都打一句会把日志
        淹掉，反而看不出“哪一刻开始不对劲”。
        """
        if new not in CONN_STATES:
            raise ValueError(f"未知连接状态：{new!r}")
        if new == self.conn_state:
            return False
        old = self.conn_state
        self.conn_state = new
        log(f"[连接状态] {old} -> {new}（{self._why_brief(why)}）")
        return True

    def _mark_healthy(self, kind: str) -> None:
        """这一路证据（poll / live）本轮正常：清掉它的连续异常计数。

        DEGRADED 只有在**两本账都清零**时才回 READY：只清一本的话，30 秒一次的
        健康轮询会周期性把 10 秒一次的故障刷成“正常”，日志上就再也看不出
        “其实一直没好”。
        """
        if kind == "poll":
            self._poll_anomalies = 0
        elif kind == "live":
            self._live_anomalies = 0
        else:
            raise ValueError(f"未知的异常来源：{kind!r}")
        if (self.conn_state == CONN_DEGRADED
                and not (self._poll_anomalies or self._live_anomalies)):
            self._set_state(CONN_READY, "设备回答恢复正常")

    def _note_anomaly(self, kind: str, why: str) -> bool:
        """记一轮“设备没有正常回答”，到阈值就主动断开。返回是否已断开。

        ★ 计数单位是**轮**，不是“每条失败的命令”：同一轮里 8 路全空也只算一次。
          否则一次半死连接会在同一轮里瞬间凑够阈值，把“两轮确认”变成“立刻断开”。
        """
        if kind == "poll":
            self._poll_anomalies += 1
            count = self._poll_anomalies
        elif kind == "live":
            self._live_anomalies += 1
            count = self._live_anomalies
        else:
            raise ValueError(f"未知的异常来源：{kind!r}")
        brief = self._why_brief(why)
        self._set_state(CONN_DEGRADED, f"{brief}（连续第 {count} 轮）")
        if count >= self.ANOMALY_LIMIT:
            self._reconnect(f"连续 {count} 轮异常：{brief}")
            return True
        return False

    def _degrade(self, why: str) -> None:
        """标 DEGRADED，但**不计入**断开重连的连续轮数。

        用在“某一条命令 / 某一个通道出错、本轮其余部分仍然正常”的地方
        （例如每日增量里某个通道 inquiredf 报错）：状态要如实变差，
        但不能因为一次局部失败就把大家共用的那条连接拆掉 —— 那会改业务结果。
        """
        self._set_state(CONN_DEGRADED, why)

    def _reconnect(self, why: str) -> None:
        """主动断开，交给主循环下一轮 `connect()`。

        只关传输层，**不动桶 / 水位 / 锁**：恢复连接不该让已经落盘的数据有任何变化
        （下一轮增量按水位续拉，不会重复）。
        """
        changed = self._set_state(CONN_RECONNECTING, why)
        if changed:
            log(f"主动断开连接，准备重连：{self._why_brief(why)}", "WARN")
        self.disconnect()
        # 新连接从零开始数：不清零的话，重连后的第一轮异常会立刻二次断开。
        self._poll_anomalies = 0
        self._live_anomalies = 0

    # -- 基础 -------------------------------------------------------------

    def _build_transport(self):
        if self.cfg.transport == "pipe":
            return PipeTransport(self.cfg.pipe or "", self.cfg.timeout)
        return TcpTransport(self.cfg.host, self.cfg.port, self.cfg.timeout)

    def connect(self) -> None:
        self.transport = self._build_transport()
        self.transport.connect()
        self.client = NewareClient(self.transport, self.cfg.timeout)
        self.collected = self.manifest.collected_keys() if not self.cfg.dry_run else set()
        log(f"已连接 {self.cfg.transport}"
            + (f" {self.cfg.host}:{self.cfg.port}" if self.cfg.transport == "tcp" else "")
            + f"，历史已采 {len(self.collected)} 份数据集")
        # 新连接从零开始数异常轮：留旧账会让重连后的第一轮异常立刻二次断开。
        self._poll_anomalies = 0
        self._live_anomalies = 0
        self._set_state(CONN_READY, f"{self.cfg.transport} 连接已建立")

    def disconnect(self, why: str = "") -> None:
        """关闭传输层。`why` 只在**主动收工**时给（服务退出 / 一轮跑完）。

        通讯失败后的重连状态由调用方先 `_reconnect()` 设好，这里不猜 ——
        同一个方法既被“恢复连接”用、也被“正常退出”用，混在一起就会把
        一次正常收工记成故障。
        """
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
        self.transport = None
        self.client = None
        if why:
            self._set_state(CONN_STOPPED, why)

    def discover(self) -> None:
        """确定要盯哪些通道。"""
        assert self.client is not None
        if self.cfg.channels:
            self.channels = [parse_channel(s) for s in self.cfg.channels]
            log(f"按参数指定，盯 {len(self.channels)} 个通道")
            return
        info = NewareClient.parse_devinfo(self.client.getdevinfo())
        self.channels = [
            Channel(c["devtype"], c["devid"], c["subdevid"], c["chlid"], c["ip"])
            for c in info["channels"]
        ]
        log(f"自动发现 {len(self.channels)} 个通道"
            f"（客户端 {info.get('client_version')}）")
        if not self.channels:
            raise NewareError("没有发现任何通道 —— 检查客户端是否连上了设备")

    # -- 轮询 -------------------------------------------------------------

    def poll_once(self, defer_finish: bool = False) -> int:
        """跑一轮：查状态、找出刚结束的测试、采集。返回本轮采集数量。

        `defer_finish=True`（主循环用）：只登记"测试结束"待办，由 `finish_tick()`
        分多轮推进——等上传/补尾段不再把整个线程（含 live/控制）占住。
        默认 False 保持旧语义（同步补完），测试与命令行依赖这一点。
        """
        assert self.client is not None
        rows = NewareClient.parse_status(self.client.getchlstatus(self.channels))
        now: dict[str, str] = {}
        barcode_by_ch: dict[str, str] = {}

        # ★ 2026-10-23：长连接超时后可能进入“命令能发、回包是空”的半死状态。
        #   以前这里会把空结果当成“所有通道都没状态”，心跳 working_now=0，
        #   却既不报错也不重连；现在把它当通讯异常，交给主循环断开重连。
        #   ★ 2026-10-29：先记一次异常轮（状态 → DEGRADED）再抛 —— 让“这一轮
        #     为什么被判成异常”在日志里有据可查，而不是只有主循环那句通讯出错。
        if not rows:
            self._note_anomaly("poll", "状态查询返回空（连接可能已错位）")
            raise NewareError("状态查询返回空（连接可能已错位）")
        for r in rows:
            key = f"{r['devtype']}-{r['devid']}-{r['subdevid']}-{r['chlid']}"
            now[key] = r["status"]
        if self.channels and not any(ch.key in now for ch in self.channels):
            self._note_anomaly("poll", "状态查询没有返回本项目的任何通道")
            raise NewareError("状态查询没有返回本项目的任何通道（连接可能已错位）")

        # 找出"从测试中变成结束"的通道
        finished: list[tuple[Channel, str]] = []
        for ch in self.channels:
            prev = self.last_status.get(ch.key)
            cur = now.get(ch.key, "")
            if prev == "working" and cur in DONE_STATUSES:
                finished.append((ch, cur))
            if prev != cur and prev is not None:
                log(f"通道 {ch.key} 状态变化：{prev}({STATUS_NAMES.get(prev,'')}) "
                    f"→ {cur}({STATUS_NAMES.get(cur,'')})")

        # ★ 测试进行中就记下测试号 —— 结束后才能确认通道没被复用
        working = [ch for ch in self.channels if now.get(ch.key) == "working"]
        if working:
            self._note_running_testids(working)

        self.last_status = now
        # 状态查询拿到了、也覆盖了本项目的通道 —— 这一路证据算健康
        # （后面的 finish_pass 是单通道业务，成功与否不改“连接好不好”的结论）。
        self._mark_healthy("poll")

        count = 0
        for ch, status in finished:
            if defer_finish:
                try:
                    # 登记待办：真正的补采由主循环 finish_tick() 分轮推进。
                    pending = self._finish_begin(
                        ch, expected_testid=self.running_testid.get(ch.key))
                    if pending is not None:
                        self._pending_finish[ch.key] = pending
                        log(f"通道 {ch.key} 状态 {status}：已排队补最后一段（分轮执行）")
                except NewareError as exc:
                    log(f"通道 {ch.key} 补最后一段登记失败：{exc}", "ERROR")
                continue
            try:
                # ★ 水桶模型：结束时**不是**"整采一份到另一个位置"，
                #   而是把"上一次加水 → 结束"这最后一段补进同一个桶（finish_pass）
                if self.finish_pass(ch, expected_testid=self.running_testid.get(ch.key)):
                    count += 1
            except NewareError as exc:
                log(f"通道 {ch.key} 补最后一段失败：{exc}", "ERROR")

        # 心跳放在本轮**最后**写 —— 否则里面的"已采数据集数"是上一轮的旧值
        self._write_heartbeat(now)
        return count

    def backfill(self) -> int:
        """补采"已经结束但还没采过"的测试。

        为什么需要：collector 平时只在"看着测试从 working 变成结束"时才采。
        但服务刚启动时，通道上可能已经有一个跑完的测试 —— 那个就永远采不到了。

        限制：`inquire`/`inquiredf` 只能拿到通道**最近一次**测试，
        所以补采最多只能补到每个通道的最后一个测试，更早的历史拿不到
        （那些要靠 NDA 文件或 BTSDA 导出）。

        `backfill_max` 用来兜住"通道很多、全是已完成"的情况，
        免得服务一启动就把几百个通道的测试全拉下来。
        """
        assert self.client is not None
        rows = NewareClient.parse_status(self.client.getchlstatus(self.channels))
        done = [r for r in rows if r["status"] in DONE_STATUSES]
        if not done:
            log("补采检查：没有已结束的测试")
            return 0

        todo = []
        for r in done:
            ch = Channel(r["devtype"], r["devid"], r["subdevid"], r["chlid"], r["ip"])
            todo.append(ch)
        if len(todo) > self.cfg.backfill_max:
            log(f"补采检查：发现 {len(todo)} 个已结束的通道，"
                f"按 backfill_max={self.cfg.backfill_max} 只补前几个")
            todo = todo[:self.cfg.backfill_max]

        log(f"补采检查：{len(todo)} 个通道有已结束的测试，开始补采")
        count = 0
        for ch in todo:
            try:
                # ★ 已经建过桶（我们盯着它跑过）→ 只需补最后一勺，不必整份重拉；
                #   完全没见过的已结束测试 → 只能整份拉一次。
                # ★ 2026-11-22：桶已存在的补尾**排队**（finish_tick 分轮做），
                #   否则服务一启动就被"等上传 15s×N + 尾段下载"挡住，快照迟迟不出。
                tid = self._current_testid(ch)
                if tid and self._count_rows(self.bucket_dir(ch, tid) / "detail.csv") > 0:
                    pending = self._finish_begin(ch)
                    if pending is not None:
                        self._pending_finish[ch.key] = pending
                        count += 1
                elif self.collect(ch):
                    count += 1
            except NewareError as exc:
                log(f"  通道 {ch.key} 补采失败：{exc}", "ERROR")
        return count

    def _current_testid(self, ch: Channel) -> str:
        """问设备：这个通道上现在是哪个测试号。拿不到就返回空。"""
        assert self.client is not None
        checks = NewareClient.parse_inquiredf(self.client.inquiredf([ch], 0))
        return str(checks[0].get("testid") or "") if checks else ""

    def _barcode_of(self, ch: Channel) -> str:
        """问设备：这个通道的条码（样品身份挂在这儿）。

        拿不到就返回空串 —— 条码本来就是可空的（这批测试一直是空的），
        但**不能因为拿不到就整个记录失败**：那会把这条测试从索引里弄丢。
        """
        assert self.client is not None
        try:
            rt = NewareClient.parse_inquire(self.client.inquire([ch], barcode=True))
            return (rt[0].get("barcode") if rt else "") or ""
        except (NewareError, Exception):      # noqa: BLE001
            return ""

    def _note_running_testids(self, working: list[Channel]) -> None:
        """测试还在跑的时候，把 (通道 -> 测试号) 记下来。

        为什么必须这么做：条码和测试号只在**通道被下一次测试复用之前**有效。
        等测试结束了再去查，如果通道已经被复用，查到的就是新测试的身份 ——
        而旧测试的数据会变成"没有归属的孤儿"。所以进行中就要盯住。
        """
        assert self.client is not None
        try:
            checks = NewareClient.parse_inquiredf(
                self.client.inquiredf(working, 0))
        except NewareError:
            return
        for c in checks:
            key = f"{c['devtype']}-{c['devid']}-{c['subdevid']}-{c['chlid']}"
            tid = str(c["testid"])
            if self.running_testid.get(key) != tid:
                self.running_testid[key] = tid
                log(f"通道 {key} 正在跑测试 {tid}")

    # -- 采集 -------------------------------------------------------------

    def collect(self, ch: Channel, expected_testid: str | None = None,
                force: bool = False, _bucket_locked: bool = False) -> bool:
        """**整份重拉**一个通道刚结束的测试（覆盖写进同一个桶）。返回是否真的拉了。

        ★ 2026-10-06 起它不再是常态：常态是"天天往桶里加水 + 结束时补最后一勺"。
        它现在只在两种情况下被调用：
          ① 兜底：`finish_pass` 补完发现"桶里条数 ≠ 设备条数"（宁缺勿乱，重来一遍）
          ② 补采：启动时发现某个通道上有个**我们没见过的**已结束测试（`backfill`）

        ★ `_bucket_locked=True` = 调用方**已经持有**这个桶的锁（`_bucket_lock` 不可重入，
          O_EXCL 会把自己挡在门外）。增量里"无水位但桶里有数据 → 整份重拉"那条就走这个。
        """
        assert self.client is not None
        log(f"开始整份采集 通道 {ch.key}（状态已结束）")

        # ---- 1. 先抓身份（最时间敏感的一步）----
        # 条码和测试号只在"通道被下一次测试复用之前"有效，所以第一件事就是抓它，
        # 不能先去睡几十秒 —— 万一期间通道被复用，这个测试的身份就永久丢了。
        rt = NewareClient.parse_inquire(self.client.inquire([ch], barcode=True))
        barcode = (rt[0].get("barcode") if rt else "") or ""
        checks = NewareClient.parse_inquiredf(self.client.inquiredf([ch], 0))
        if not checks:
            log("  inquiredf 没返回，跳过", "WARN")
            return False
        testid = str(checks[0]["testid"])

        # ---- 2. 幂等检查（放在等上传之前，免得白等）----
        key = f"{ch.key}|{testid}"
        if key in self.collected and not force:
            log(f"  测试 {testid} 已经采过了（条码 `{barcode or '（空）'}`），跳过")
            return False

        # ★ 校验：通道有没有在我们眼皮底下被复用
        if expected_testid and expected_testid != testid:
            log(f"  ⚠️ 通道已被复用！测试中记录的是 {expected_testid}，"
                f"现在查到的是 {testid}。测试 {expected_testid} 的数据很可能没采到",
                "ERROR")
        log(f"  测试号 {testid}，条码 `{barcode or '（空）'}`")

        # ---- 3. 等上传完整（这一步本身就包含了必要的等待）----
        if self.cfg.settle_seconds > 0:
            time.sleep(self.cfg.settle_seconds)
        complete = self._wait_upload_complete(ch, testid)
        if not complete:
            log(f"  等上传完整超时（{self.cfg.max_wait_upload:g}s），"
                f"仍按现有数据采集，但会标记 validation 不完整", "WARN")

        # ---- 3. 拉数据 ----
        steps = NewareClient.parse_data(
            self.client.download_steplayer(ch, int(testid) if testid.isdigit() else 0,
                                           dcir=1))
        log(f"  工步层 {len(steps)} 行")

        detail: list[dict] = []
        if self.cfg.detail_enabled:
            for batch in self.client.iter_download(
                    ch, testid=int(testid) if testid.isdigit() else 0):
                detail.extend(batch)
            log(f"  明细 {len(detail)} 行")

        # ★ 设备说有条数、我们一条也没拿到 → 内存里有问题（解析/通讯），**不许落盘**：
        #   否则 _write_progress 会拿桶里**旧文件**的行数写 finished=True，
        #   把一份不完整的桶标成"已结束"——从结果上看不出来。
        if self.cfg.detail_enabled and not detail:
            uploaded = int(checks[0].get("uploaded") or 0)
            if uploaded > 0:
                log(f"  [桶] 明细 0 行、设备 {uploaded} 行 —— 拒绝落盘"
                    "（避免拿旧文件行数冒充这轮完成）", "ERROR")
                return False

        if self.cfg.dry_run:
            log("  （dry-run：不落盘）")
            return True

        # ---- 4. 落盘 ----
        # ★ 写桶必须持锁：collect 也可能与增量 / 另一个 `--incremental-now` 撞上。
        #   `_bucket_locked=True` = 调用方已经持有这个桶的锁（O_EXCL 不可重入）。
        ddir = dataset_dir(self.root, ch, testid)
        lock_cm = contextlib.nullcontext() if _bucket_locked else self._bucket_lock(ddir)
        record: dict[str, Any] | None = None
        try:
            with lock_cm:
                ddir.mkdir(parents=True, exist_ok=True)
                # ★ 整份重拉是**覆盖写**：先写 `<文件名>.<pid>.tmp` 再 os.replace。
                #   原来直接 write_rows 覆盖，崩在中间会留下半份文件，而下游可能
                #   仍把它当成本轮数据读（增量路径本来就是追加 + 原子水位，没这个洞）。
                #   os.replace 保证读者要么看到旧文件、要么看到完整的新文件；
                #   tmp 名带 pid，两个进程同时写同一个桶（外层锁失效时）不会互踩临时文件。
                if steps:
                    tmp_steps = ddir / f"steps.csv.{os.getpid()}.tmp"
                    write_rows(steps, str(tmp_steps))
                    os.replace(tmp_steps, ddir / "steps.csv")
                if detail:
                    tmp_detail = ddir / f"detail.csv.{os.getpid()}.tmp"
                    write_rows(detail, str(tmp_detail))
                    os.replace(tmp_detail, ddir / "detail.csv")

                # ---- 5. 算派生指标 + 记元数据 ----
                # 这一趟把设备上的数据全拉下来了（下面 _write_progress 就写 finished=True）
                # → 末圈是完整的，不用剔（口径见 probe.soh_preview 第 5 条）。
                soh = soh_preview(steps, finished=True) if steps else {
                    "available": False, "reason": "无工步层数据"}
                record = {
                    "key": key,
                    "channel": ch.key,
                    "devtype": ch.devtype,
                    "devtype_name": DEVTYPE_NAMES.get(ch.devtype, "?"),
                    "devid": ch.devid,
                    "subdevid": ch.subdevid,
                    "chlid": ch.chlid,
                    "testid": testid,
                    "barcode": barcode,
                    "collected_at": datetime.now().isoformat(timespec="seconds"),
                    "upload_complete": complete,
                    "step_count": len(steps),
                    "detail_count": len(detail),
                    "dir": str(ddir),
                    "parser_version": f"collector {VERSION}",
                    # retention_curve（逐圈容量+保持率）保留：SOH 报告的衰减趋势分析要用它，
                    # 丢掉就只能回头从 steps.csv 重算。曲线在 soh_preview 里已截断为前 20 圈。
                    "soh": soh,
                }
                # 指纹与体检**并入同一条记录**（不再追加第二行）：
                #   manifest 的不变量是"一次采集一条记录"，多写一行会让
                #   `len(manifest.load_all())` 之类的既有判断变形（首次实现被
                #   selftest_collector 当场抓到）。代价是哈希/体检在锁内做一次，
                #   只发生在"这轮结束"时，且体检有行数上限兜底。
                # 体检读取 progress，先发布本轮水位，再分析；避免首次采集读不到
                # 或重拉时沿用上一轮的 finished/total。既有 finished 口径不变。
                self._write_progress(ddir, testid, len(detail),
                                     int(checks[0].get("uploaded") or 0), finished=True)
                record.update(self._annotate_record(ddir))
                self.manifest.append(record)
                self.collected.add(key)
        except BucketBusy as exc:
            log(f"  [桶] {ch.key}（测试 {testid}）：另一个进程正在写这个桶"
                f"（{exc}），本轮跳过", "ERROR")
            return False
        log(f"  已落盘 → {ddir}"
            + (f"  容量保持率 {soh.get('capacity_retention_pct')}%"
               if soh.get("available") else ""))
        return True

    def _annotate_record(self, ddir: Path) -> dict[str, Any]:
        """算这个桶的**短指纹 + 体检摘要**，供并入 manifest 那一条记录。

        ★ 只返回、不写 manifest：记录由调用方写，保证"一次采集一条"。
        ★ 任何异常都返回空 dict 并记 WARN —— 指纹/体检是增强信息，
          绝不能因为它把采集搞失败。
        """
        if data_quality.disabled():
            return {}
        try:
            return data_quality.analyze_for_record(ddir)
        except Exception as exc:                    # noqa: BLE001 - 增强信息不许拖垮采集
            log(f"  [指纹] {ddir.name}：分析失败（{type(exc).__name__}: {exc}），跳过", "WARN")
            return {}

    def _wait_upload_complete(self, ch: Channel, testid: str,
                              interval: float = 15.0) -> bool:
        """等中位机把数据传完。没传完就拉会缺尾部数据。"""
        assert self.client is not None
        deadline = time.monotonic() + self.cfg.max_wait_upload
        last_count = -1
        while True:
            try:
                checks = NewareClient.parse_inquiredf(
                    self.client.inquiredf([ch],
                                          int(testid) if testid.isdigit() else 0))
            except NewareError as exc:
                log(f"  inquiredf 出错：{exc}", "WARN")
                return False
            if not checks:
                return False
            c = checks[0]
            count = c["uploaded"]
            if c["complete"] and count == last_count:
                log(f"  上传完整（{count} 条）")
                return True
            if count != last_count:
                log(f"  上传中… 已上传 {count} 条"
                    f"{'（已完整）' if c['complete'] else ''}")
                last_count = count
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)

    # -- 数据桶：一个测试 = 一个目录，天天往里加水 ------------------------
    #
    # ★ 2026-10-06 改（用户的"水桶模型"）：以前是**两个位置**——
    #   天天增量写 `live/`，测试结束时再整采一份到 `channel=/testid=`，
    #   同一轮测试的数据会存在两处，报告还要选 "live 还是正式"。
    #   现在合成**一个桶**：
    #     · 每天 02:00 往里追加一段（incremental_pass）
    #     · 实验人员在 BTS 上点结束时，把"上一次加水 → 结束"这最后一段也加进去（finish_pass）
    #     · 加完**核对总条数**；对不上就整份重拉一次（collect）—— 宁可重来，不留半桶
    #   桶里除数据外还有两样东西：
    #     · progress.json —— 水位（取到第几条）+ 这轮跑完没有（finished）
    #     · steps.csv     —— 工步层，每次加水都整份刷新（它很小）

    def bucket_dir(self, ch: Channel, testid: str) -> Path:
        """这一轮测试的"桶"。数据天天往里加，结束时补齐，始终只有这一份。"""
        return dataset_dir(self.root, ch, testid)

    @staticmethod
    def _count_rows(path: Path) -> int:
        """CSV 的数据行数（不含表头）。文件不在就是 0。"""
        if not path.exists():
            return 0
        with open(path, encoding="utf-8-sig", newline="") as fh:
            return max(0, sum(1 for _ in fh) - 1)

    @staticmethod
    def _as_int(v: Any) -> int:
        """水位里的整数值 —— 坏值一律抛 ValueError（调用方据此拒绝追加）。

        为什么不直接 `int(v)`：`"abc"`/`NaN` 会抛（还算好），但 **2.7 会被静默截断成 2**
        —— 那正是"从结果上看不出来"的一类错。所以浮点必须自身是整数才收。
        """
        if isinstance(v, bool):          # bool 是 int 的子类，但它不是"行数"
            raise ValueError(f"布尔值 {v!r} 不是整数")
        if isinstance(v, int):
            return v
        if isinstance(v, float):
            if not v.is_integer():       # NaN/Inf 也在这里被挡掉
                raise ValueError(f"浮点 {v!r} 不是整数（拒绝截断）")
            return int(v)
        if isinstance(v, str):
            try:
                return int(v.strip())
            except ValueError:
                raise ValueError(f"字符串 {v!r} 不是整数") from None
        raise ValueError(f"{type(v).__name__} 类型 {v!r} 不是整数")

    @staticmethod
    def _last_seqid(path: Path) -> int | None:
        """CSV 末行的 seqid（没有文件/没有数据行/末行 seqid 为空 → None）。

        整份顺序扫：10 万行约 0.4 秒，比"记住上次位置"多一个会错的状态便宜。
        ★ 空 seqid 会把结果**重置**为 None —— 不能沿用上一个非空值，
          否则"末行是空的"会被上一行冒充过去。
        ★ 坏值（`abc`、`2.7`）抛 ValueError —— 不当 0、不截断。
        """
        import csv as _csv
        if not path.exists():
            return None
        last: int | None = None
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for row in _csv.DictReader(fh):
                raw = row.get("seqid")
                if raw is None or not str(raw).strip():
                    last = None
                    continue
                last = Collector._as_int(raw)
        return last

    def bucket_invariant(self, ddir: Path) -> dict:
        """追加前核对：**文件与水位必须是同一件事**。

        2026-10-19 的事故：`_append_rows` 之后、`_write_progress` 之前被打断，
        下一轮从旧水位重拉 —— detail.csv 里多了 2,962 行重复，而且从结果上看不出来。
        三条检查都只读文件/水位，不猜：
          · 老桶缺 `last_seqid` / `steps_rows` → 跳过该项（兼容优先）；
          · **`rows_collected` 缺失且明细有行 → 拒绝**（那是"不知道"，不是"没数据"）；
          · 水位值坏掉（`"abc"`、`NaN`、`2.7`）→ 拒绝，不截断、不当 0；
          · 末行 seqid < 行数 → 疑似重复行（只追加的桶不可能出现），拒绝。
        """
        ppath = ddir / "progress.json"
        prog = self._read_progress(ppath)
        if prog is None:
            return {"ok": False, "reason": "水位文件损坏，拒绝追加（修好或删除后从头拉）"}
        rows_file = self._count_rows(ddir / "detail.csv")
        rows_wm = prog.get("rows_collected")
        if rows_wm is not None:
            try:
                rows_wm = self._as_int(rows_wm)
            except (TypeError, ValueError, OverflowError) as exc:
                return {"ok": False,
                        "reason": f"水位字段 rows_collected 的值 {prog.get('rows_collected')!r} "
                                  f"不是整数（{exc}）—— 拒绝追加；{BUCKET_REPAIR_HINT}"}
        if rows_wm is None:
            # ★ 水位里连行数都没有、文件里却有数据 —— 这是"不知道"而不是"没数据"，
            #   不能猜 0（猜 0 就会从头发一遍，多出重复行）。空文件才放行。
            if rows_file > 0:
                return {"ok": False,
                        "reason": f"水位缺 rows_collected（明细 {rows_file} 行），拒绝追加；"
                                  f"{BUCKET_REPAIR_HINT}"}
        elif rows_wm != rows_file:
            return {"ok": False,
                    "reason": f"明细 {rows_file} 行 ≠ 水位 {rows_wm} 行；该桶可能被中断过，"
                              f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        last_wm = prog.get("last_seqid")
        if last_wm is not None:
            try:
                last_wm = self._as_int(last_wm)
            except (TypeError, ValueError, OverflowError) as exc:
                return {"ok": False,
                        "reason": f"水位字段 last_seqid 的值 {prog.get('last_seqid')!r} "
                                  f"不是整数（{exc}）—— 拒绝追加；{BUCKET_REPAIR_HINT}"}
        try:
            last_file = self._last_seqid(ddir / "detail.csv")
        except (TypeError, ValueError, OverflowError) as exc:
            return {"ok": False,
                    "reason": f"明细末行 seqid 无法解析（{exc}）—— 拒绝追加；"
                              f"{BUCKET_REPAIR_HINT}"}
        # ★ 只追加的桶里**行数不可能超过末行 seqid**（seqid 单调递增）：
        #   last_file < rows_file ⇒ 里面必然有重复行。
        #   10-2/264 修复前正是 96,281 < 99,243（多出来的 2,962 行重复）。
        if last_file is not None and rows_file > 0 and last_file < rows_file:
            return {"ok": False,
                    "reason": f"末行 seqid {last_file} < 行数 {rows_file}，疑似重复行；"
                              f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        # ★ 水位记着 last_seqid 时就必须比出个结果：明细缺失/为空/末行 seqid 为空
        #   一律算不一致（`last_wm is None` 是写入端对"没有可用 seqid"的明确记号，才跳过）。
        if last_wm is not None:
            if last_file is None:
                return {"ok": False,
                        "reason": f"明细取不到末行 seqid（文件缺失/为空/末行为空），"
                                  f"水位记着 {last_wm} —— 拒绝追加；{BUCKET_REPAIR_HINT}"}
            if last_wm != last_file:
                return {"ok": False,
                        "reason": f"末行 seqid {last_file} ≠ 水位 {last_wm}（回跳）；"
                                  f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        steps_file = self._count_rows(ddir / "steps.csv")
        steps_wm = prog.get("steps_rows")
        if steps_wm is not None:
            try:
                steps_wm = self._as_int(steps_wm)
            except (TypeError, ValueError, OverflowError) as exc:
                return {"ok": False,
                        "reason": f"水位字段 steps_rows 的值 {prog.get('steps_rows')!r} "
                                  f"不是整数（{exc}）—— 拒绝追加；{BUCKET_REPAIR_HINT}"}
            if steps_wm != steps_file:
                return {"ok": False,
                        "reason": f"工步层 {steps_file} 行 ≠ 水位 {steps_wm} 行；"
                                  f"拒绝追加；{BUCKET_REPAIR_HINT}"}
        return {"ok": True, "reason": ""}

    @staticmethod
    def _try_create_lock(path: Path) -> bool:
        """用 O_CREAT|O_EXCL 原子创建锁文件并写入 pid。已存在 → False。"""
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        finally:
            # ★ 必须立刻关闭：Windows 上打开着的文件删不掉，finally 里的 unlink 会失败。
            os.close(fd)
        return True

    @staticmethod
    def _read_lock_pid(path: Path) -> int | None:
        """读锁文件里的 pid。读不到/不是整数 → None（视为"没有可解析的 pid"）。"""
        try:
            return int(path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError, TypeError):
            return None

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """pid 还活着吗（只探测，无副作用）。

        ★ Windows 不能直接用 `os.kill(pid, 0)`：它问的是"还能不能开句柄"，
          父进程没回收的**已结束**进程照样报活着（2026-10-16 console.py 踩过）。
          那边走 OpenProcess + GetExitCodeProcess（STILL_ACTIVE=259），与 console.py 同一套。
        ★ Linux（盒子）`os.kill(pid, 0)` 语义正确：PermissionError 说明进程在（只是不是我的）。
        """
        try:
            pid = int(pid)
        except (TypeError, ValueError, OverflowError):
            return False
        if pid <= 0:
            return False
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            _SYNCHRONIZE = 0x00100000
            _STILL_ACTIVE = 259
            _ERROR_ACCESS_DENIED = 5
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            ctypes.set_last_error(0)
            h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
            if not h:
                # ★ 拒绝访问 = 进程在、只是跨用户不让我开 → 视为活着（别抢活锁）；
                #   无效参数（进程真的没了）才是 False。
                return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == _STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False

    @contextlib.contextmanager
    def _bucket_lock(self, ddir: Path):
        """桶级互斥：整段"读水位 → 不变量 → 下载 → 追加 → 水位 → manifest"只许一个进程写。

        锁 = 桶内 `collector.lock`（O_EXCL 创建，内容写 pid，正常结束 unlink）。
        ★ 已存在时**按持有者 pid 判活**（不看时间）：pid 活着 → `BucketBusy`；
          pid 已死 → 视为上次进程崩了，清理后重试一次。
        ★ 锁里**没有可解析的 pid**（空文件/坏内容）：可能只是另一个进程刚创建、
          正在写 pid 的路上 —— 只有 mtime 超过 60 秒（"创建后没写进 pid 就崩了"）
          才敢清理，否则按忙处理。
        ★ 为什么不用全局 mtime 阈值：活进程写大文件可能超过阈值而被判成"陈旧锁"抢走，
          抢锁者的 finally 还会把原持有者的锁删掉 —— 两个进程就同时写同一个桶了。
        """
        ddir.mkdir(parents=True, exist_ok=True)
        lpath = ddir / "collector.lock"
        if not Collector._try_create_lock(lpath):
            held = Collector._read_lock_pid(lpath)
            if held is None:
                try:
                    age = time.time() - lpath.stat().st_mtime
                except FileNotFoundError:
                    age = 61.0      # 对方刚释放 → 允许立刻重试一次
                if age <= 60.0:
                    raise BucketBusy(f"{lpath}（锁里没有可解析的 pid，且刚创建）")
                log(f"  [桶] 空锁 {lpath.name} 已 {age:.0f} 秒没动 —— 清理后重试", "WARN")
            elif Collector._pid_alive(held):
                raise BucketBusy(f"{lpath}（持有者 pid {held}）")
            else:
                log(f"  [桶] 锁的持有者 pid {held} 已不在 —— 清理陈旧锁 {lpath.name}", "WARN")
            try:
                os.unlink(lpath)
            except FileNotFoundError:
                pass
            if not Collector._try_create_lock(lpath):
                raise BucketBusy(f"{lpath}（清理陈旧锁后仍被占用）")
        try:
            yield
        finally:
            try:
                os.unlink(lpath)
            except FileNotFoundError:
                pass

    def _download_steps(self, ch: Channel, testid: str) -> list[dict[str, Any]]:
        """只把工步层**下载解析到内存**（网络 IO），不碰磁盘。"""
        assert self.client is not None
        return NewareClient.parse_data(
            self.client.download_steplayer(ch, int(testid) if testid.isdigit() else 0, dcir=1))

    @staticmethod
    def _write_steps(steps: list[dict[str, Any]], ddir: Path) -> None:
        """把工步层原子写进桶（tmp 名带 pid，防两个进程互相抢临时文件）。"""
        if not steps:
            return
        tmp = ddir / f"steps.csv.{os.getpid()}.tmp"
        write_rows(steps, str(tmp))
        os.replace(tmp, ddir / "steps.csv")

    def _refresh_steps(self, ch: Channel, testid: str,
                       ddir: Path) -> list[dict[str, Any]]:
        """下载 + 原子落盘工步层，**返回工步行**（调用方只关心结果时用这个）。

        为什么每次加水都刷：报告/自检在**任何时刻**都可能读这个桶，
        工步层缺了它们就只能等"结束"—— 那就又回到"必须等结束"的老路了。
        返回值用来算 soh（索引记录里要有它，否则下游 KeyError）。
        """
        steps = self._download_steps(ch, testid)
        self._write_steps(steps, ddir)
        return steps

    @staticmethod
    def _read_progress(path: Path) -> dict[str, Any] | None:
        """读水位。返回 None 表示水位文件坏了 —— 这时**拒绝拉取**。

        为什么不当作 0：当 0 会从头重拉并追加，live 文件里全是重复行。
        宁可缺一天，不可写乱数据。
        """
        if not path.exists():
            return {}
        try:
            d = json.loads(path.read_text(encoding="utf-8-sig"))
            return d if isinstance(d, dict) else None
        except (json.JSONDecodeError, OSError) as exc:
            log(f"  [live] 水位文件损坏（{path.name}：{exc}），本轮跳过该通道。"
                "修复或删除后下轮会重新从头拉。", "ERROR")
            return None

    @staticmethod
    def _append_rows(rows: list[dict[str, Any]], path: Path) -> int:
        """追加写 CSV。既有非空文件以**首行表头为权威**（列名/列序/BOM 不改写）。

        ★ 编码的坑：write_rows 用 utf-8-sig（文件头带 BOM，Excel 才不乱码）。
        但 utf-8-sig 在 **append 模式**下每次写入都会再吐一个 BOM 到文件中间，
        所以这里新文件/空文件才用 utf-8-sig，追加必须用 utf-8。

        ★ 表头守卫：校验（读表头/新列拒绝）必须在打开 append 文件之前完成，
        失败零写入（不改水位/工步/manifest）：
          · 既有非空文件：空表头/空列名/重复列名/读取解析失败 → ValueError；
          · 本批任一行有表头之外的键（新列）→ ValueError（含文件名与列名）；
          · 缺列按旧表头列序补空串；行键序与表头不同时按列名对齐；
          · 不存在或 0 字节文件：按新文件模式写一次 BOM+表头（批内键并集首见序）。
        """
        import csv as _csv
        if not rows:
            return 0
        flat = [{k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                 for k, v in row.items()} for row in rows]
        if not path.exists() or path.stat().st_size == 0:
            fieldnames: list[str] = []
            for row in flat:
                for key in row:
                    if key not in fieldnames:
                        fieldnames.append(key)
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                writer = _csv.DictWriter(fh, fieldnames=fieldnames,
                                         restval="", extrasaction="raise")
                writer.writeheader()
                writer.writerows(flat)
            return len(flat)

        try:
            with open(path, encoding="utf-8-sig", newline="") as fh:
                reader = _csv.reader(fh, strict=True)
                header = next(reader, None)
        except (UnicodeError, _csv.Error) as exc:
            raise ValueError(f"{path.name}：既有表头读取/解析失败（{exc}）—— 拒绝追加") from None
        if not header or all(name == "" for name in header):
            raise ValueError(f"{path.name}：既有表头为空 —— 拒绝追加")
        if any(name == "" for name in header):
            raise ValueError(f"{path.name}：既有表头含空列名 —— 拒绝追加")
        if len(set(header)) != len(header):
            dups = [name for i, name in enumerate(header) if name in header[:i]]
            raise ValueError(f"{path.name}：既有表头有重复列名 {', '.join(dups)} —— 拒绝追加")
        known = set(header)
        extras: list[str] = []
        for row in flat:
            for key in row:
                if key not in known and key not in extras:
                    extras.append(key)
        if extras:
            raise ValueError(f"{path.name}：出现表头之外的新列 {', '.join(extras)}"
                             " —— 拒绝追加（既有表头不改写）")
        with open(path, "a", encoding="utf-8", newline="") as fh:
            writer = _csv.DictWriter(fh, fieldnames=header, restval="",
                                     extrasaction="raise")
            writer.writerows(flat)
        return len(flat)

    @staticmethod
    def _write_progress(pdir: Path, testid: str, rows_collected: int,
                        total_on_device: int, finished: bool) -> None:
        """落水位 + **"这轮跑完没有"**。

        ★ finished 是水桶模型的关键：它替代了原来靠"数据在哪个目录"
        （`live/` = 进行中、`channel=/` = 已结束）来判断状态的做法。
        报告要靠它决定"要不要剔除被截断的末圈"，判错了就会出现
        "最新比容量骤降"的假象（实测踩过）。
        """
        actual = Collector._count_rows(pdir / "detail.csv")
        if int(rows_collected) != actual:
            log(f"  [桶] 水位参数 {rows_collected} ≠ 明细实际 {actual} 行 —— 按实际写", "ERROR")
        seqid_err = ""
        try:
            last_seqid = Collector._last_seqid(pdir / "detail.csv")
        except (TypeError, ValueError, OverflowError) as exc:
            last_seqid = None
            seqid_err = f"（解析失败：{exc}）"
        if actual > 0 and last_seqid is None:
            # 记 None 是**明确记号**：下一轮 bucket_invariant 会跳过 seqid 检查，
            # 所以这里必须喊出来 —— 否则"检查失效"和"检查通过"从结果上看不出区别。
            log(f"  [桶] 明细 {actual} 行但取不到末行 seqid{seqid_err} —— "
                f"该桶的 seqid 检查暂时失效", "ERROR")
        prog = {
            "testid": testid,
            "rows_collected": actual,
            "total_on_device": total_on_device,
            "finished": bool(finished),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "last_seqid": last_seqid,
            "steps_rows": Collector._count_rows(pdir / "steps.csv"),
        }
        tmp = pdir / f"progress.json.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(prog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, pdir / "progress.json")

    def _manifest_upsert(self, ch: Channel, testid: str, ddir: Path,
                         steps: list[dict[str, Any]], barcode: str,
                         complete: bool,
                         detail_count: int | None = None,
                         annotation: dict[str, Any] | None = None) -> dict[str, Any]:
        """在索引（manifest.jsonl）里记一笔 —— **字段与 collect() 的记录完全一致**。

        为什么必须同格式：下游（make_share 的 summary、报告）会读 `soh`、`barcode`
        这些字段，缺一个就是 KeyError。2026-10-06 第一版就漏了 `soh`，测试当场抓到。

        JSONL 只能追加，所以同一 key 会出现多行；**读的一侧按 key 取最后一行**（= 更新）。
        """
        key = f"{ch.key}|{testid}"
        # ★ `complete` 就是"这轮测试跑完没有"：**没跑完就剔末圈**（数据还在写、容量偏小），
        #   与报告、页面同一口径。增量那条路（complete 可能为 False）也走这里。
        soh = soh_preview(steps, finished=complete) if steps else {"available": False,
                                                                  "reason": "无工步层数据"}
        record = {
            "key": key, "channel": ch.key, "testid": testid,
            "devtype": ch.devtype, "devid": ch.devid,
            "subdevid": ch.subdevid, "chlid": ch.chlid,
            "devtype_name": DEVTYPE_NAMES.get(ch.devtype, "?"),
            "barcode": barcode,
            "collected_at": datetime.now().isoformat(timespec="seconds"),
            "upload_complete": bool(complete),
            "step_count": len(steps),
            "detail_count": (detail_count if detail_count is not None
                             else self._count_rows(ddir / "detail.csv")),
            "dir": str(ddir),
            "parser_version": f"collector {VERSION}",
            "soh": soh,
        }
        if annotation:
            record.update(annotation)
        self.manifest.append(record)
        self.collected.add(key)
        return record

    def finish_pass(self, ch: Channel, expected_testid: str | None = None) -> bool:
        """通道上的测试**跑完了**：把最后一段水加进桶 → 核对 → 标记完成。

        这就是"水桶的最后一勺"：实验人员在 BTS 上点结束 → 这里把
        "上一次加水 → 结束"那一段也加进去，桶就满了。

        兜底：加完**核对总条数**；对不上就整份重拉一次（`collect(force=True)`）
        —— 宁可重来，也不留半桶。原来"结束时整采一份到另一个位置"那条路，
        现在降级成这里的兜底，不再是常态。
        """
        assert self.client is not None
        log(f"测试结束：通道 {ch.key} —— 补最后一段")
        checks = NewareClient.parse_inquiredf(self.client.inquiredf([ch], 0))
        if not checks:
            log("  inquiredf 没返回，跳过", "WARN")
            return False
        testid = str(checks[0].get("testid") or "")
        if not testid:
            log("  拿不到测试号，跳过", "WARN")
            return False
        if expected_testid and expected_testid != testid:
            log(f"  ⚠️ 通道已被复用！测试中记录的是 {expected_testid}，"
                f"现在查到的是 {testid} —— 那一轮的数据可能已经拿不到了", "ERROR")

        # 结束瞬间可能还在传，先等它传完（否则拿到的是偏小的总条数）
        complete = self._wait_upload_complete(ch, testid)
        # 把尾巴加进去：和日常增量**同一套水位逻辑**，所以不会重复加
        self.incremental_pass([ch])

        total = int(checks[0].get("uploaded") or 0)
        return self._finish_verify(ch, testid, total, complete)

    def _finish_verify(self, ch: Channel, testid: str, total: int,
                       complete: bool) -> bool:
        """尾段补完后核对条数：满 → 标 finished；对不上 → 整份重拉（同步兜底）。"""
        pdir = self.bucket_dir(ch, testid)
        got = self._count_rows(pdir / "detail.csv")     # 锁外初判：只用于分支/日志
        if total > 0 and got >= total:
            # ★ 写水位/manifest 必须持锁（别的进程可能正在增量写这个桶）。
            #   锁内**重新数** got —— 锁外那次只是初判，别让旧值写进水位。
            rec: dict[str, Any] | None = None
            try:
                with self._bucket_lock(pdir):
                    got = self._count_rows(pdir / "detail.csv")
                    # ★ 先刷工步层、再写水位（_write_progress 会记 steps_rows）。
                    #   反过来的顺序（先写水位、再覆盖 steps.csv）会让下一轮的
                    #   bucket_invariant 看到"工步行数 ≠ 水位"—— 整桶被停采，
                    #   而且从结果上看不出来（正是 2026-10-19 那一类错的形状）。
                    steps = self._refresh_steps(ch, testid, pdir)
                    self._write_progress(pdir, testid, got, total, finished=True)
                    rec = self._manifest_upsert(ch, testid, pdir, steps,
                                                self._barcode_of(ch), complete=complete,
                                                detail_count=got,
                                                annotation=self._annotate_record(pdir))
            except BucketBusy as exc:
                log(f"  [桶] {ch.key}（测试 {testid}）：另一个进程正在写这个桶"
                    f"（{exc}），本轮跳过", "ERROR")
                return False
            log(f"  ✅ 桶已满：测试 {testid} 共 {got} 行（设备 {total}），标记为已结束")
            return True
        log(f"  ⚠️ 桶里 {got} 行、设备 {total} 行 —— 对不上，整份重拉一次", "WARN")
        # 兜底不持锁调用：collect 自己取锁（O_EXCL 不可重入，别把自家人挡在门外）
        return self.collect(ch, expected_testid=testid, force=True)

    # -- 结束路径的非阻塞版本（主循环用） ---------------------------------
    #
    # 旧版 finish_pass 同步等上传（最长 900s）+ 整段下载尾巴，期间 live/控制全停。
    # 现在拆成 _finish_begin / _finish_step：
    #   upload  每轮问一次 inquiredf（15s 节流、900s 死线），不再 sleep 死等；
    #   download 复用 _CatchUp 分片，每 tick 搬一小段；
    #   最后 _finish_verify 照旧核对。finish_pass 仍是同步包装，测试/命令行不变。

    def _finish_begin(self, ch: Channel,
                      expected_testid: str | None = None) -> _PendingFinish | None:
        assert self.client is not None
        log(f"测试结束：通道 {ch.key} —— 补最后一段")
        checks = NewareClient.parse_inquiredf(self.client.inquiredf([ch], 0))
        if not checks:
            log("  inquiredf 没返回，跳过", "WARN")
            return None
        testid = str(checks[0].get("testid") or "")
        if not testid:
            log("  拿不到测试号，跳过", "WARN")
            return None
        if expected_testid and expected_testid != testid:
            log(f"  ⚠️ 通道已被复用！测试中记录的是 {expected_testid}，"
                f"现在查到的是 {testid} —— 那一轮的数据可能已经拿不到了", "ERROR")
        return _PendingFinish(
            ch=ch, testid=testid,
            total=int(checks[0].get("uploaded") or 0),
            complete=bool(checks[0].get("complete")),
            deadline=time.monotonic() + self.cfg.max_wait_upload)

    def _upload_probe(self, ch: Channel, testid: str) -> tuple[bool, int] | None:
        """问一次"传完了吗"。返回 (complete, uploaded)；通讯失败返回 None。"""
        assert self.client is not None
        try:
            checks = NewareClient.parse_inquiredf(
                self.client.inquiredf([ch], int(testid) if testid.isdigit() else 0))
        except NewareError as exc:
            log(f"  inquiredf 出错：{exc}", "WARN")
            return None
        if not checks:
            return None
        c = checks[0]
        return bool(c.get("complete")), int(c.get("uploaded") or 0)

    def _finish_step(self, pf: _PendingFinish) -> str:
        """推进一步。返回 'more'（还没完）或 'done'。"""
        now = time.monotonic()
        if pf.phase == "upload":
            if now < pf.next_probe:
                return "more"
            probe = self._upload_probe(pf.ch, pf.testid)
            if probe is not None:
                complete, uploaded = probe
                pf.complete = pf.complete or complete
                if complete and uploaded == pf.last_count:
                    log(f"  上传完整（{uploaded} 条）")
                    pf.total = max(pf.total, uploaded)
                    pf.phase = "download"
                    return "more"
                if uploaded != pf.last_count:
                    log(f"  上传中… 已上传 {uploaded} 条"
                        f"{'（已完整）' if complete else ''}")
                    pf.last_count = uploaded
            pf.next_probe = now + 15.0
            if now >= pf.deadline:
                log(f"  等上传完整超时（{self.cfg.max_wait_upload:g}s），"
                    "仍按现有数据采集，但会标记 validation 不完整", "WARN")
                pf.phase = "download"
            return "more"

        if pf.phase == "download":
            if pf.catchup is None:
                pf.catchup = self._catchup_begin(pf.ch)
                if pf.catchup is None:
                    # 没有可补的尾段（水位已满）→ 直接核对
                    pf.phase = "done"
                    self._finish_verify(pf.ch, pf.testid, pf.total, pf.complete)
                    return "done"
            state = self._catchup_step(pf.catchup)
            if state == "more":
                return "more"
            pf.phase = "done"
            self._finish_verify(pf.ch, pf.testid, pf.total, pf.complete)
            return "done"

        return "done"

    def finish_tick(self, max_items: int = 1) -> int:
        """主循环每轮推进 pending finish（一次一个通道一步）。返回完成数。"""
        if not self._pending_finish:
            return 0
        done = 0
        for key in list(self._pending_finish)[:max_items]:
            pf = self._pending_finish[key]
            try:
                if self._finish_step(pf) == "done":
                    del self._pending_finish[key]
                    done += 1
            except NewareError as exc:
                log(f"通道 {pf.ch.key} 补最后一段失败：{exc}", "ERROR")
                del self._pending_finish[key]
            except Exception as exc:      # noqa: BLE001
                log(f"通道 {pf.ch.key} 补最后一段未预期异常：{exc}", "ERROR")
                del self._pending_finish[key]
        return done


    # -- 分片增量（主循环每 tick 搬一批） ----------------------------------

    def _catchup_begin(self, ch: Channel) -> _CatchUp | None:
        """检查该补多少（水位/不变量），返回分片任务；无事可做返回 None。

        下载在后续 tick 进行；提交时会再持锁复核水位 —— 期间别的进程写过，
        就丢弃本轮下载、下轮按新水位重来（宁缺勿乱，绝不重复追加）。
        """
        assert self.client is not None
        checks = NewareClient.parse_inquiredf(self.client.inquiredf([ch], 0))
        if not checks:
            log(f"  [live] {ch.key}：inquiredf 没返回，跳过", "WARN")
            # 只标状态、不计轮数：这是单通道的空回包，本轮其他通道照走；
            # 要不要断开重连由 30 秒那轮状态查询来判（它才是连接健康的裁决者）。
            self._degrade(f"增量读取 {ch.key}：inquiredf 没返回")
            return None
        c = checks[0]
        testid = str(c.get("testid") or "")
        count = int(c.get("uploaded") or 0)
        if not testid or count <= 0:
            log(f"  [live] {ch.key}：还没有可读的测试数据，跳过")
            return None
        complete = bool(c.get("complete"))
        # ★ 2026-10-06：这里原来有一条 `if complete: 跳过，等正式采集接住`。
        #   水桶模型下它是错的 —— "传完了"恰恰是**最该把最后一段加进去**的时刻。
        #   现在不跳：结束那一勺由 finish 系列补，水位保证不会重复加。

        pdir = self.bucket_dir(ch, testid)
        prog_path = pdir / "progress.json"

        if self.cfg.dry_run:
            # dry-run 不取锁、不建目录、不下载；只报告会补多少
            prog = self._read_progress(prog_path)
            wm = int((prog or {}).get("rows_collected") or 0)
            if count > wm:
                log(f"  [桶] {ch.key}：dry-run，本应新增 {count - wm} 行")
            return None

        # ★ 桶级互斥：服务进程与手动 `--incremental-now` 可能同时跑；
        #   两边从**同一个旧水位**各拉一遍，就又是一个"看起来正常"的重复块。
        #   锁只覆盖"读水位 → 不变量 → 水位判定"这一小段（提交时会再取一次）。
        try:
            with self._bucket_lock(pdir):
                # ★ 没有水位记录、但桶里已经有数据 —— 绝不能假定水位是 0！
                #   那种桶是"迁移过来的老正式数据集"或"手工拷进来的"，按 0 从头追加
                #   会把已有的行再来一遍（重复行，且从结果上看不出来）。
                #   已有行数 == 设备条数 → 只补一条水位记录，一行都不拉；
                #   对不上 → 交给整份重拉（覆盖写，最安全）。
                if not prog_path.exists() and self._count_rows(pdir / "detail.csv") > 0:
                    have = self._count_rows(pdir / "detail.csv")
                    if have == count:
                        self._write_progress(pdir, testid, have, count,
                                             finished=complete)
                        log(f"  [桶] {ch.key}：桶已有 {have} 行、与设备一致 "
                            "→ 只补水位，不重复拉")
                    else:
                        log(f"  [桶] {ch.key}：桶有 {have} 行、设备 {count} 行、且无水位记录 "
                            "→ 整份重拉（覆盖写）", "WARN")
                        # 已在 _bucket_lock 内 —— 别让它再取一次（O_EXCL 不可重入）
                        self.collect(ch, force=True, _bucket_locked=True)
                    return None

                prog = self._read_progress(prog_path)
                if prog is None:
                    return None
                # ★ 追加前不变量：文件与水位必须是同一件事。
                #   2026-10-19 的事故就发生在这里：append 之后、写水位之前被打断，
                #   下一轮从旧水位重拉 → detail.csv 多出 2,962 行重复，且从结果上看不出来。
                inv = self.bucket_invariant(pdir)
                if not inv["ok"]:
                    # reason 里已经写着「拒绝追加」，这里不再重复；带上 testid 便于对账
                    log(f"  [桶] {ch.key}（测试 {testid}）：{inv['reason']}", "ERROR")
                    return None
                # ★ `or 0` 不能省：JSON 里的 `null` 会让 .get 返回 None，
                #   `int(None)` 直接 TypeError ⇒ 这个通道以后永远不采（从日志上看不出来）。
                wm = int(prog.get("rows_collected") or 0)
                old_testid = prog.get("testid")
                if old_testid and old_testid != testid:
                    # 通道被复用了：换了一个桶（按 testid 分目录），水位从 0 起
                    log(f"  [桶] {ch.key}：测试号变了（{old_testid} → {testid}），"
                        "另起一个桶、水位清零")
                    wm = 0
                if count < wm:
                    log(f"  [桶] {ch.key}：设备端条数 {count} 比水位 {wm} 还小 —— "
                        "数据异常，拒绝拉取（宁缺勿乱）", "ERROR")
                    return None
                if count == wm:
                    return None        # 没有新增，什么都不做
        except BucketBusy as exc:
            log(f"  [桶] {ch.key}（测试 {testid}）：另一个进程正在写这个桶"
                f"（{exc}），本轮跳过", "ERROR")
            return None
        return _CatchUp(ch=ch, testid=testid, count=count, wm=wm,
                        complete=complete, pos=wm + 1)

    def _catchup_step(self, cu: _CatchUp, budget_s: float = 0.4) -> str:
        """搬一小段（最多约 budget_s 秒）然后落盘。返回 'more' / 'done'。"""
        assert self.client is not None
        started = time.monotonic()
        first = True
        while cu.pos <= cu.count and (first or time.monotonic() - started < budget_s):
            first = False
            n = min(MAX_DOWNLOAD_COUNT, cu.count - cu.pos + 1)
            cu.rows.extend(self.client.parse_data(
                self.client.download(cu.ch, auxid=0, testid=0,
                                     startpos=cu.pos, count=n)))
            cu.pos += n
        if cu.pos <= cu.count:
            return "more"

        pdir = self.bucket_dir(cu.ch, cu.testid)
        rec: dict[str, Any] | None = None
        try:
            # ★ 提交前复核：下载期间可能有别的进程写同一个桶。
            #   水位/测试号和开始时不一致 → 丢弃本轮下载（重来比重复追加安全）。
            with self._bucket_lock(pdir):
                prog = self._read_progress(pdir / "progress.json")
                if prog is None:
                    log(f"  [桶] {cu.ch.key}：提交时水位不见了，丢弃本轮下载", "WARN")
                    return "done"
                now_wm = int(prog.get("rows_collected") or 0)
                other_testid = str(prog.get("testid") or "")
                if now_wm != cu.wm or (other_testid and other_testid != cu.testid):
                    log(f"  [桶] {cu.ch.key}：下载期间水位变了"
                        f"（{cu.wm} → {now_wm}），丢弃本轮下载、下轮重来", "WARN")
                    return "done"
                # ★ 顺序：先下载工步层（网络，失败则一个字节都不写）→ append 明细
                #   → 原子写 steps.csv → 水位。网络失败不会留下"明细多了、水位没动"；
                #   磁盘失败会留下明细比水位多，下一轮不变量会大声拦住。
                steps = self._download_steps(cu.ch, cu.testid)
                n_added = self._append_rows(cu.rows, pdir / "detail.csv")
                cu.added = n_added
                self._write_steps(steps, pdir)
                self._write_progress(pdir, cu.testid, cu.wm + n_added, cu.count,
                                     finished=cu.complete)
                # 桶一出现就要在索引里 —— 否则报告/Agent 看不到这轮测试
                rec = self._manifest_upsert(
                    cu.ch, cu.testid, pdir, steps, self._barcode_of(cu.ch),
                    complete=cu.complete, detail_count=cu.wm + n_added,
                    annotation=(self._annotate_record(pdir) if cu.complete else None))
                log(f"  [桶] {cu.ch.key}：测试 {cu.testid} 新增 {n_added} 行"
                    f"（{cu.wm} → {cu.count}）"
                    + ("　已传完" if cu.complete else ""))
        except BucketBusy as exc:
            log(f"  [桶] {cu.ch.key}（测试 {cu.testid}）：另一个进程正在写这个桶"
                f"（{exc}），本轮跳过", "ERROR")
        return "done"

    def incremental_pass(self, channels: list[Channel]) -> int:
        """同步版增量：每个通道一直搬到完（测试 / `--incremental-now` / 启动补调用）。

        主循环走 `incremental_tick()`，每 tick 只搬一批，避免占住 live/控制。
        单个通道出错只影响它自己，不抛出 —— 调用方靠返回值和日志感知。
        """
        assert self.client is not None
        added_total = 0
        for ch in channels:
            try:
                cu = self._catchup_begin(ch)
                if cu is None:
                    continue
                while self._catchup_step(cu) != "done":
                    pass
                added_total += cu.added
            except NewareError as exc:
                log(f"  [live] {ch.key}：增量读取失败（{exc}），下轮重试", "ERROR")
                # 只标状态、不计轮数：一次单通道通讯失败不该把其他通道共用的
                # 那条连接拆掉（那会改业务结果）。连接是否真的坏了由状态轮询判。
                self._degrade(f"增量读取 {ch.key} 通讯失败")
            except Exception as exc:      # noqa: BLE001
                log(f"  [live] {ch.key}：未预期异常 {exc}，下轮重试", "ERROR")
        return added_total

    def _seed_incrementals(self) -> int:
        """把"正在跑测试"的通道排进分片队列（已排队/正在收尾的跳过）。

        返回排上的通道数；`self._incremental_errors` 记本轮排队失败数，
        供调度方决定 30 分钟后重试还是排到明天。
        """
        seeded = 0
        self._incremental_errors = 0
        for ch in self.channels:
            if self.last_status.get(ch.key) != "working":
                continue
            if ch.key in self._pending_finish or ch.key in self._catchups:
                continue
            try:
                cu = self._catchup_begin(ch)
            except NewareError as exc:
                log(f"  [live] {ch.key}：增量排队失败（{exc}），下轮重试", "ERROR")
                self._degrade(f"增量排队 {ch.key} 通讯失败")
                self._incremental_errors += 1
                continue
            except Exception as exc:      # noqa: BLE001
                log(f"  [live] {ch.key}：增量排队未预期异常 {exc}", "ERROR")
                self._incremental_errors += 1
                continue
            if cu is not None:
                self._catchups[ch.key] = cu
                seeded += 1
        return seeded

    def incremental_tick(self) -> int:
        """主循环每轮推进一个分片任务（一次一个通道）。返回本 tick 落盘行数。"""
        if not self._catchups:
            return 0
        key = next(iter(self._catchups))
        cu = self._catchups[key]
        try:
            state = self._catchup_step(cu)
        except NewareError as exc:
            log(f"  [live] {cu.ch.key}：增量分片失败（{exc}），下轮重试", "ERROR")
            self._degrade(f"增量读取 {cu.ch.key} 通讯失败")
            del self._catchups[key]
            return 0
        except Exception as exc:      # noqa: BLE001
            log(f"  [live] {cu.ch.key}：增量分片未预期异常 {exc}", "ERROR")
            del self._catchups[key]
            return 0
        if state == "done":
            del self._catchups[key]
            return cu.added
        # 轮转：这一步没搬完就挪到队尾，多个通道轮流推进（避免饿死后来的通道）。
        self._catchups[key] = self._catchups.pop(key)
        return 0

    def _next_incremental_time(self, now: datetime) -> datetime:
        """下一次增量时间点：今天（或明天）的 incremental_hour 点整。"""
        nxt = now.replace(hour=self.cfg.incremental_hour, minute=0,
                          second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        return nxt

    def _run_incremental_safely(self) -> None:
        """包一层安全：增量失败绝不影响 30 秒轮询主流程。"""
        now = datetime.now()
        try:
            working = [c for c in self.channels
                       if self.last_status.get(c.key) == "working"]
            if not working:
                log("增量读取：当前没有正在跑测试的通道，跳过")
            else:
                added = self.incremental_pass(working)
                log(f"增量读取完成：本轮新增 {added} 行")
            self.next_incremental = self._next_incremental_time(now)
            log(f"下一次增量读取：{self.next_incremental:%Y-%m-%d %H:%M}")
        except Exception as exc:      # noqa: BLE001
            log(f"增量读取失败（{exc}），30 分钟后重试", "ERROR")
            self.next_incremental = now + timedelta(minutes=30)

    def _maybe_incremental(self) -> None:
        if not self.cfg.incremental_enabled:
            return
        now = datetime.now()
        if self.next_incremental is not None and now < self.next_incremental:
            return
        # 启动补拉/每日增量：只**排队**，真正的下载由 incremental_tick()
        # 每轮搬一批 —— 大桶补采不再把快照和控制请求一起堵住。
        seeded = self._seed_incrementals()
        if seeded:
            log(f"增量读取：已排队 {seeded} 个通道（分片执行，不阻塞快照/控制）")
        else:
            log("增量读取：当前没有正在跑测试的通道，跳过")
        if self._incremental_errors:
            # 排队就失败的（多半是通讯抖动）：30 分钟后重试，不拖到明天。
            self.next_incremental = now + timedelta(minutes=30)
            log(f"增量读取：{self._incremental_errors} 个通道排队失败，"
                "30 分钟后重试")
        else:
            self.next_incremental = self._next_incremental_time(now)
            log(f"下一次增量读取：{self.next_incremental:%Y-%m-%d %H:%M}")

    # -- 实时快照（八通道看板） -------------------------------------------

    @staticmethod
    def _snapshot_problem(rows: list[dict[str, Any]]) -> str:
        """整份快照“设备根本没回答”的判据 —— 返回原因，空串 = 这份快照有效。

        判据（与原来的布尔版完全一致，只是把原因说出来，好让状态日志一眼看出
        是哪一条命令没回来）：
        * 不是八行 → 状态查询没结果；
        * 八行连 `deviceStatus` 都是 unknown → 状态查询没结果；
        * 八行都没有 `updateAt` → 实时值查询没结果。
        只缺一两路（例如某通道真离线）仍是有效快照，照常写，页面会单独标警告。
        """
        if len(rows) != len(grid_live.LIVE_CHANNELS):
            return f"只拿到 {len(rows)} 路通道（应为 {len(grid_live.LIVE_CHANNELS)} 路）"
        if all(str(row.get("deviceStatus") or "unknown") == "unknown"
               for row in rows):
            return "8 路 deviceStatus 全 unknown（状态查询没结果）"
        if all(row.get("updateAt") is None for row in rows):
            return "8 路 updateAt 全空（实时值查询没结果）"
        return ""

    def _live_failed(self, message: str) -> bool:
        """快照异常：不写空白快照；连续两轮就断开重连（修长连接半死）。"""
        self._note_live_error(message)
        self._note_anomaly("live", message)
        return False

    def _publish_live(self, rows: list[dict[str, Any]]) -> None:
        """发布实时快照。聚合器可用就走聚合器，任何异常回退单设备写入。

        告警只打一次（`_agg_warned`）：聚合器长期不可用时不要每 5 秒刷一行，
        恢复后清掉标志，下次故障再提示。
        """
        try:
            import live_aggregator
            live_aggregator.publish_rows(self.root, rows)
            self._agg_warned = False
            return
        except Exception as exc:      # noqa: BLE001
            if not getattr(self, "_agg_warned", False):
                self._agg_warned = True
                log(f"聚合器发布失败，回退单设备快照：{type(exc).__name__}", "WARN")
        grid_live.write_snapshot(self.root, rows)

    def live_pass(self) -> bool:
        """写一份四通道实时快照。只读设备，不改变采集状态。

        ★ 它和 poll_once / 增量 / 结束补采在**同一个线程**里串行执行。
        这是“采集器是唯一 502 客户端”的实现方式 —— 不新开连接、不引入并发。
        ★ 2026-10-23：空响应**不写快照**。BTS 长连接超时后可能进入“每条命令
          都收到空包”的半死状态，写出去会变成一份“新鲜但全空”的快照，页面看
          起来像设备没数据；现在保留上一份好快照，并在连续两轮异常后主动重连。
        """
        if self.cfg.dry_run or self.cfg.live_interval <= 0:
            return False
        if self.client is None:
            # 连接正在恢复（重连由主循环负责）。这里既不写快照也不记异常 ——
            # 把“正在重连”再算成一次故障，会让连续异常计数失真。
            return False
        try:
            rows = grid_live.build_snapshot(self.client, self.root,
                                            on_status=self._write_status_snapshot)
        except Exception as exc:      # noqa: BLE001
            return self._live_failed(f"实时快照生成失败：{type(exc).__name__}")
        problem = self._snapshot_problem(rows)
        if problem:
            return self._live_failed(f"{problem}，保留上一份快照")
        self._attach_alerts(rows)
        try:
            self._publish_live(rows)
        except OSError as exc:
            # 写盘失败是磁盘的事，不是连接的 —— 只提示，不计异常轮。
            self._note_live_error(f"快照写入失败：{exc}")
            return False
        self._last_live_rows = rows
        self._last_live_at = time.monotonic()
        self._mark_healthy("live")
        problem = next((str(row.get("message")) for row in rows
                        if row.get("message")), "")
        self._note_live_error(problem)
        return True

    def _attach_alerts(self, rows: list[dict[str, Any]]) -> None:
        """给快照挂"建议人工暂停"的提示。只读本地桶，不发设备命令。"""
        for row in rows:
            row["alerts"] = []
            row["retention"] = None
            if row.get("deviceStatus") != "working":
                continue
            testid = row.get("testId")
            if not testid:
                continue
            try:
                ctx = guard.context_for(self.root, row["channel"], str(testid),
                                        finished_hint=False)
                state = self._guard_state.setdefault(row["channel"], {})
                row["retention"] = ctx.retention
                row["alerts"] = guard.evaluate(row, ctx, state)
            except Exception as exc:      # noqa: BLE001 —— 守卫不能影响采集
                log(f"守卫规则评估失败（{row.get('channel')}）：{exc}", "WARN")
        self._log_alerts(rows)

    def _log_alerts(self, rows: list[dict[str, Any]]) -> None:
        """告警出现/解除各写一行，不每 5 秒刷屏。"""
        for row in rows:
            key = row.get("channel")
            texts = tuple(str(a.get("text")) for a in (row.get("alerts") or []))
            prev = self._guard_last.get(key)
            if prev == texts:
                continue
            self._guard_last[key] = texts
            if texts:
                log(f"守卫提示 {key}：{'；'.join(texts)}", "WARN")
            elif prev:
                log(f"守卫提示 {key}：已解除")

    def _write_status_snapshot(self, partial: list[dict[str, Any]]) -> None:
        """状态段先落盘：保留上一份快照的数值，只更新状态字段。

        build_snapshot 一读完 getchlstatus 就回调这里；随后 inquire/inquiredf
        再慢（协议单条上限 30s）也拖不住"暂停/停止"这类状态变化。
        数值的新鲜度由 `valuesAt` 单独记，绝不用状态时间冒充。
        """
        prev = {row.get("channel"): row for row in self._last_live_rows}
        merged: list[dict[str, Any]] = []
        changed = False
        for row in partial:
            key = row["channel"]
            old = prev.get(key)
            base = dict(old or grid_live.empty_snapshot(key))
            new_dev = row.get("deviceStatus")
            # 只在**设备状态本身**变化时先写：设备状态没变就保留上一份
            # （含"缺实时值→warn"这类派生状态），避免把好快照改成假的 running。
            if old is None or old.get("deviceStatus") != new_dev:
                changed = True
                base["status"] = row.get("status")
                base["deviceStatus"] = new_dev
                base["statusAt"] = row.get("statusAt")
                base["reservepause"] = row.get("reservepause")
                if row.get("message"):
                    base["message"] = row["message"]
            merged.append(base)
        # 状态没变就不写：实时值全空这类"半死连接"轮次不能覆盖上一份好快照。
        if not changed:
            return
        try:
            self._publish_live(merged)
            # 记住这次状态：下一轮状态没再变就不重复写（数值仍是旧的，靠 valuesAt 区分）。
            self._last_live_rows = merged
        except OSError as exc:
            self._note_live_error(f"快照写入失败：{exc}")

    def _note_live_error(self, message: str) -> None:
        """只在状态变化时打日志：设备长时间断线时不要每 10 秒刷一行。"""
        if message == self._last_live_error:
            return
        if message:
            log(f"实时快照：{message}", "WARN")
        elif self._last_live_error:
            log("实时快照已恢复")
        self._last_live_error = message

    # -- 低风险控制队列 -----------------------------------------------------

    def control_pass(self, max_items: int = 5) -> int:
        """执行控制队列。**只用 self.client**，不新开 BTS 连接。

        与实时快照/状态轮询/数据采集同一个线程串行执行。控制失败不影响采集：
        每条请求都会得到一个结果文件（done/refused/expired/failed）。
        """
        requests = control_queue.pending_requests(self.root)
        if not requests:
            return 0

        if self.cfg.dry_run:
            for req in requests:
                result = self._control_result(
                    req, "refused", ok=False, error="dry-run：控制请求不执行")
                self._control_finish(req, result)
                self._control_audit("refused", req, reason="dry-run")
            return len(requests)

        # 连接断了就让请求等下一轮重连；超过 60 秒会由过期分支作废。
        if self.client is None:
            return 0

        handled = 0
        for req in requests:
            if handled >= max_items:
                break

            if (req.get("_invalid")
                    or req.get("channel") not in control_queue.CONTROL_CHANNELS
                    or req.get("action") not in control_queue.CONTROL_ACTIONS):
                reason = str(req.get("_invalid") or "通道或动作不在白名单")
                result = self._control_result(req, "refused", ok=False,
                                              error=reason)
                self._control_finish(req, result)
                self._control_audit("refused", req, reason=reason)
                handled += 1
                continue

            if not control_queue.is_enabled():
                result = self._control_result(
                    req, "refused", ok=False, error="控制功能未使能")
                self._control_finish(req, result)
                self._control_audit("refused", req, reason="not enabled")
                handled += 1
                continue

            if control_queue.is_expired(req):
                result = self._control_result(req, "expired", ok=False,
                                              error="请求已超过 60 秒，作废")
                self._control_finish(req, result)
                self._control_audit("expired", req)
                handled += 1
                continue

            try:
                assert self.client is not None
                ch = parse_channel(str(req["channel"]))
                action = str(req["action"])
                if action == "light_on":
                    resp = self.client.light([ch], on=True)
                elif action == "light_off":
                    resp = self.client.light([ch], on=False)
                elif action == "clearflag":
                    resp = self.client.clearflag([ch])
                elif action == "resetalarm":
                    resp = self.client.resetalarm([ch])
                else:  # 白名单已挡住；这里防御式兜底
                    raise control_queue.ControlRequestError(f"未知动作 {action}")
                ack = NewareClient.parse_ack(resp)
                ok = bool(ack) and all(row.get("ok") for row in ack)
                result = self._control_result(
                    req, "done", ok=ok,
                    ack=[{"tag": row.get("tag"), "ack": row.get("ack"),
                          "ok": row.get("ok")} for row in ack],
                    error=None if ok else "设备回包为 false")
                self._control_audit("executed", req, ok=ok)
            except Exception as exc:  # noqa: BLE001
                result = self._control_result(
                    req, "failed", ok=False,
                    error=f"{type(exc).__name__}: {exc}"[:300])
                self._control_audit("failed", req, error=result["error"])
                if isinstance(exc, NewareError):
                    # 只标状态、不计轮数：一条控制命令失败不等于连接坏了，
                    # 但它确实说明“这条连接现在不干净”，日志里不该是空白。
                    self._degrade(f"控制命令 {req.get('action')} 通讯失败")

            self._control_finish(req, result)
            handled += 1

        control_queue.prune_results(self.root)
        return handled

    def _control_finish(self, req: dict[str, Any],
                        result: dict[str, Any]) -> None:
        """结果写不进去也只能记日志，绝不让主循环崩、更不允许下一轮重发命令。"""
        try:
            control_queue.finish_request(self.root, req, result)
        except Exception as exc:      # noqa: BLE001
            log(f"控制结果写入失败（请求 {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _control_audit(event: str, req: dict[str, Any], **detail: Any) -> None:
        try:
            control_queue.audit(event, req, **detail)
        except Exception as exc:      # noqa: BLE001
            log(f"控制审计写入失败（{event} / {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _control_result(req: dict[str, Any], state: str, *, ok: bool,
                        ack: list[dict[str, Any]] | None = None,
                        error: str | None = None) -> dict[str, Any]:
        return {
            "id": req.get("id"),
            "channel": req.get("channel"),
            "action": req.get("action"),
            "state": state,
            "ok": ok,
            "ack": ack or [],
            "executed_at": datetime.now().isoformat(timespec="seconds"),
            "created_at": req.get("created_at"),
            "expires_after_s": (req.get("expires_after_s")
                                or control_queue.EXPIRES_AFTER_S),
            "source": req.get("source"),
            "client": req.get("client"),
            "error": error,
        }

    # -- 启动/停止设备命令（高风险，独立队列） -----------------------------

    @staticmethod
    def _row_key(row: dict[str, Any]) -> str:
        return "-".join(str(row.get(k)) for k in
                        ("devtype", "devid", "subdevid", "chlid"))

    def startstop_pass(self, max_items: int = 1) -> int:
        """执行启动/停止队列。本地闸 + 设备闸，全程只用 self.client。

        与低风险 `control_pass` 分开：start/stop 会改变测试本身，
        过期时间、审计文件、结果目录都独立。
        """
        requests = startstop_queue.pending_requests(self.root)
        if not requests:
            return 0
        if self.cfg.dry_run:
            for req in requests:
                result = self._startstop_result(req, "refused", ok=False,
                                                error="dry-run：设备命令不执行")
                self._startstop_finish(req, result)
                self._startstop_audit("refused", req, reason="dry-run")
            return len(requests)
        if self.client is None:
            return 0

        handled = 0
        for req in requests:
            if handled >= max_items:
                break
            if (req.get("_invalid")
                    or req.get("channel") not in startstop_queue.CHANNELS
                    or req.get("action") not in startstop_queue.ACTIONS):
                reason = str(req.get("_invalid") or "通道或动作不在白名单")
                result = self._startstop_result(req, "refused", ok=False, error=reason)
                self._startstop_finish(req, result)
                self._startstop_audit("refused", req, reason=reason)
                handled += 1
                continue
            if not startstop_queue.is_enabled():
                result = self._startstop_result(
                    req, "refused", ok=False, error="启动/停止未使能")
                self._startstop_finish(req, result)
                self._startstop_audit("refused", req, reason="not enabled")
                handled += 1
                continue
            if startstop_queue.is_expired(req):
                result = self._startstop_result(
                    req, "expired", ok=False,
                    error=f"请求已超过 {startstop_queue.EXPIRES_AFTER_S} 秒，作废")
                self._startstop_finish(req, result)
                self._startstop_audit("expired", req)
                handled += 1
                continue

            self._startstop_audit("requested", req)
            try:
                assert self.client is not None
                ch = parse_channel(str(req["channel"]))
                if req["action"] == "start":
                    acks = self._startstop_start(ch, req)
                elif req["action"] == "stop":
                    acks = self._startstop_stop(ch, req)
                elif req["action"] == "continue":
                    acks = self._startstop_continue(ch, req)
                else:
                    acks = self._startstop_pause(ch, req)
                ok = bool(acks) and all(row.get("ok") for row in acks)
                result = self._startstop_result(
                    req, "done", ok=ok, ack=acks,
                    error=None if ok else "设备回包为 false")
                self._startstop_audit("executed", req, ok=ok)
            except startstop_queue.StartStopError as exc:
                result = self._startstop_result(
                    req, "refused", ok=False, error=str(exc)[:300])
                self._startstop_audit("refused", req, reason=result["error"])
            except NewareError as exc:
                # 协议层 assert_startable 的拒绝也是 refused；通讯错误才是 failed。
                state = "refused" if "拒绝启动" in str(exc) else "failed"
                result = self._startstop_result(
                    req, state, ok=False,
                    error=f"{type(exc).__name__}: {exc}"[:300])
                self._startstop_audit(state, req, error=result["error"])
                if state == "failed":
                    self._degrade(f"设备命令 {req.get('action')} 通讯失败")
            except Exception as exc:  # noqa: BLE001
                result = self._startstop_result(
                    req, "failed", ok=False,
                    error=f"{type(exc).__name__}: {exc}"[:300])
                self._startstop_audit("failed", req, error=result["error"])

            if req["action"] == "start" and result.get("ok"):
                try:
                    startstop_queue.record_start(self.root, req)
                except Exception as exc:      # noqa: BLE001
                    log(f"启动参数记录失败（{req.get('id')}）：{exc}", "ERROR")

            self._startstop_finish(req, result)
            handled += 1

        startstop_queue.prune_results(self.root)
        return handled

    def _startstop_start(self, ch: Any, req: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝启动")
        status = str(rows[0].get("status") or "").lower()
        if status not in ("finish", "stop", "protect"):
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只允许在 finish/stop/protect 启动")
        backup = None
        if req.get("backupDir"):
            backup = {"backupdir": req["backupDir"],
                      "filetype": int(req.get("fileType") or 0)}
        response = self.client.start([(ch, req["stepFile"], req["barcode"])],
                                     backup=backup)
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "start" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 start 回执")
        return [{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                for r in acks]

    def _startstop_stop(self, ch: Any, req: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝停止")
        status = str(rows[0].get("status") or "").lower()
        if status not in ("working", "pause"):
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只有 working/pause 允许停止")
        tests = [r for r in self.client.parse_inquiredf(self.client.inquiredf([ch]))
                 if self._row_key(r) == req["channel"]]
        expected = str(req.get("expectedTestId") or "")
        if len(tests) != 1 or not expected or \
                str(tests[0].get("testid") or "") != expected:
            raise startstop_queue.StartStopError("测试号已变化或无法确认，请刷新页面后重试")
        response = self.client.stop([ch])
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "stop" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 stop 回执")
        return [{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                for r in acks]

    def _startstop_continue(self, ch: Any,
                            req: dict[str, Any]) -> list[dict[str, Any]]:
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝接续")
        status = str(rows[0].get("status") or "").lower()
        if status != "pause":
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只有 pause 允许接续")
        tests = [r for r in self.client.parse_inquiredf(self.client.inquiredf([ch]))
                 if self._row_key(r) == req["channel"]]
        expected = str(req.get("expectedTestId") or "")
        if len(tests) != 1 or not expected or \
                str(tests[0].get("testid") or "") != expected:
            raise startstop_queue.StartStopError("测试号已变化或无法确认，请刷新页面后重试")
        response = self.client.continue_run([ch])
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "continue" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 continue 回执")
        return [{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                for r in acks]

    @staticmethod
    def _pause_reservations(ch: Any, resp: Any) -> int:
        """数 getpause 回包里该通道的预约条数（协议：<getpause count=N><data …/>）。"""
        total = 0
        for el in resp.root.iter("getpause"):
            key = "-".join(str(el.get(k)) for k in
                           ("devtype", "devid", "subdevid", "chlid"))
            if key != ch.key:
                continue
            try:
                count = int(el.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            total += max(count, len(list(el.iter("data"))))
        return total

    def _startstop_pause(self, ch: Any, req: dict[str, Any]) -> list[dict[str, Any]]:
        """预约暂停：到当前工步/圈边界才生效，**不是立即断流**。

        BTS 没有 pause 命令，只有 setpause(cycleid/stepid)，-1 = 当前工步/圈。
        发完用 **getpause** 回读（`<getpause count=N><data …/>`）—— 协议里
        `getchlstatus.reservepause` 在这台设备上 8 路都返回 1，不能拿来当证据。
        """
        rows = [r for r in self.client.parse_status(self.client.getchlstatus([ch]))
                if self._row_key(r) == req["channel"]]
        if len(rows) != 1:
            raise startstop_queue.StartStopError("无法确认目标通道的状态，拒绝预约暂停")
        status = str(rows[0].get("status") or "").lower()
        if status != "working":
            raise startstop_queue.StartStopError(
                f"通道状态为 {status or 'unknown'}，只有 working 允许预约暂停")
        tests = [r for r in self.client.parse_inquiredf(self.client.inquiredf([ch]))
                 if self._row_key(r) == req["channel"]]
        expected = str(req.get("expectedTestId") or "")
        if len(tests) != 1 or not expected or \
                str(tests[0].get("testid") or "") != expected:
            raise startstop_queue.StartStopError("测试号已变化或无法确认，请刷新页面后重试")
        response = self.client.setpause([ch], cycleid=-1, stepid=-1)
        acks = [r for r in NewareClient.parse_ack(response)
                if r.get("tag") == "setpause" and self._row_key(r) == req["channel"]]
        if not acks:
            raise startstop_queue.StartStopError("设备没有返回 setpause 回执")
        count = self._pause_reservations(ch, self.client.getpause([ch]))
        if count <= 0:
            raise startstop_queue.StartStopError(
                "设备回执 ok，但 getpause 回读没有预约记录，请到 BTS 上核对")
        return ([{"tag": r.get("tag"), "ack": r.get("ack"), "ok": r.get("ok")}
                 for r in acks]
                + [{"tag": "readback", "ack": f"getpause count={count}", "ok": True}])

    def _startstop_finish(self, req: dict[str, Any],
                          result: dict[str, Any]) -> None:
        try:
            startstop_queue.finish_request(self.root, req, result)
        except Exception as exc:      # noqa: BLE001
            log(f"设备命令结果写入失败（请求 {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _startstop_audit(event: str, req: dict[str, Any], **detail: Any) -> None:
        try:
            startstop_queue.audit(event, req, **detail)
        except Exception as exc:      # noqa: BLE001
            log(f"设备命令审计写入失败（{event} / {req.get('id')}）：{exc}", "ERROR")

    @staticmethod
    def _startstop_result(req: dict[str, Any], state: str, *, ok: bool,
                          ack: list[dict[str, Any]] | None = None,
                          error: str | None = None) -> dict[str, Any]:
        return {
            "id": req.get("id"),
            "channel": req.get("channel"),
            "action": req.get("action"),
            "state": state,
            "ok": ok,
            "ack": ack or [],
            "executed_at": datetime.now().isoformat(timespec="seconds"),
            "created_at": req.get("created_at"),
            "expires_after_s": (req.get("expires_after_s")
                                or startstop_queue.EXPIRES_AFTER_S),
            "source": req.get("source"),
            "client": req.get("client"),
            "error": error,
        }

    # -- 心跳 -------------------------------------------------------------

    def _write_heartbeat(self, statuses: dict[str, str]) -> None:
        """写一个"当前状态快照"。

        它比翻日志有用得多：如果 updated_at 停在几小时前，
        说明服务卡死了 —— 这是发现"静默卡死"的唯一办法。
        """
        if self.cfg.dry_run:
            return
        payload = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "service": f"collector {VERSION}",
            "uptime_seconds": round(time.monotonic() - self._started_at, 1),
            "watched_channels": len(self.channels),
            "collected_datasets": len(self.collected),
            "working_now": sum(1 for v in statuses.values() if v == "working"),
            # 连接状态跟着心跳走：运维不必翻日志就能看出“连没连上、在不在恢复”。
            "conn_state": self.conn_state,
            "consecutive_anomalies": {"poll": self._poll_anomalies,
                                      "live": self._live_anomalies},
            "statuses": statuses,
        }
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(self.status_path)     # 原子替换，避免读到半个文件
        except OSError as exc:
            log(f"心跳写入失败：{exc}", "WARN")

    # -- 主循环 -----------------------------------------------------------

    def run(self) -> int:
        self._started_at = time.monotonic()
        log(f"=== Neware 采集服务 v{VERSION} ===")
        log(f"测试机 {self.cfg.host}:{self.cfg.port}  "
            f"数据目录 {self.root.resolve()}  "
            f"轮询间隔 {self.cfg.poll_interval:g}s  "
            f"看板快照 {self.cfg.live_interval:g}s"
            + ("  【dry-run】" if self.cfg.dry_run else ""))

        if self.cfg.incremental_now:
            # 手动跑一轮增量就退出（--incremental-now，验收 / 临时补拉用）
            self.connect()
            self.discover()
            self.poll_once()          # 先拿一次状态，last_status 就绪
            self.live_pass()          # 顺手刷新看板快照（dry-run 时自动跳过）
            self._run_incremental_safely()
            # 手动一轮跑完是**主动收工**，不是故障：状态记 STOPPED 而不是 RECONNECTING。
            self.disconnect("一轮增量跑完，退出")
            return 0

        next_poll = 0.0
        next_live = 0.0
        while True:
            tick_start = time.monotonic()
            try:
                if self.client is None:
                    self.connect()
                    self.discover()
                    if self.cfg.backfill:
                        b = self.backfill()
                        if b:
                            log(f"启动补采：{b} 个通道已排队（分轮补尾，先出快照）")
                # ★ 2026-11-22：先听指挥 —— 控制/启停队列排在轮询、快照、搬运之前。
                #   任何一条真的执行了，就让下一次快照立刻跑（不额外加查询频率）。
                handled = self.control_pass()
                handled += self.startstop_pass()
                if handled:
                    next_live = 0.0
                # ★ 状态轮询仍按 poll_interval（默认 30s），并且**排在快照前**：
                #   它是连接健康的唯一裁决者（空回包 → DEGRADED/重连）。
                if time.monotonic() >= next_poll:
                    n = self.poll_once(defer_finish=not self.cfg.once)
                    if n:
                        log(f"本轮采集了 {n} 份数据集")
                    self._maybe_incremental()
                    next_poll = time.monotonic() + max(0.2, self.cfg.poll_interval)
                # ★ 看板快照排在分片搬运之前：5s 节拍到点时优先出快照，
                #   不会被 finish 探测/增量批次挤到 7s 以后。
                if time.monotonic() >= next_live:
                    if self._last_live_at:
                        gap = time.monotonic() - self._last_live_at
                        if (self.cfg.live_interval > 0
                                and gap > self.cfg.live_interval * 2 + 1):
                            log(f"perf: 快照间隔 {gap:.1f}s"
                                f"（配置 {self.cfg.live_interval:g}s）", "WARN")
                    live_started = time.monotonic()
                    self.live_pass()
                    live_cost = time.monotonic() - live_started
                    if live_cost > 1.0:
                        log(f"perf: live {live_cost:.1f}s（3 条设备查询）")
                    if self.cfg.live_interval > 0:
                        # ★ 按**开始时刻**排下一次，而不是"跑完再 +5 秒"：
                        #   设备单条命令本身要几百毫秒，旧写法会把 5s 节拍拖成 7–8s。
                        next_live = max(live_started + self.cfg.live_interval,
                                        time.monotonic() + 0.2)
                    else:
                        next_live = float("inf")
                # 分片推进：结束待办 / 增量补采，每轮各推一步，绝不整段占住线程。
                self.finish_tick()
                self.incremental_tick()
                if self.cfg.once:
                    log("--once：本轮结束，退出")
                    return 0
                elapsed = time.monotonic() - tick_start
                if elapsed > 2.0:
                    log(f"perf: tick {elapsed:.2f}s "
                        f"pending_finish={len(self._pending_finish)} "
                        f"catchups={len(self._catchups)}")
                wait = min(next_poll, next_live) - time.monotonic()
                if self._pending_finish or self._catchups:
                    wait = min(wait, 0.05)      # 有分片任务：尽快续搬
                # ★ 睡眠封顶 0.5s：控制请求最多等约半秒，而不是 10–30 秒。
                #   空闲时每秒醒两次只做几次本地判断，不碰设备。
                time.sleep(max(0.05, min(wait, 0.5)))
            except KeyboardInterrupt:
                log("收到中断，退出")
                return 0
            except NewareError as exc:
                log(f"通讯出错：{exc}", "ERROR")
                # 先记状态再断开：日志顺序就是事故事实顺序
                # （READY -> DEGRADED 在 poll_once 里已经记过，这里是 -> RECONNECTING）。
                self._reconnect(f"通讯出错：{exc}")
                log(f"  {self.cfg.reconnect_delay:g} 秒后重连…")
                time.sleep(self.cfg.reconnect_delay)
            except Exception as exc:      # noqa: BLE001
                import traceback
                log(f"未预期异常：{exc}\n{traceback.format_exc()}", "ERROR")
                self._reconnect(f"未预期异常 {type(exc).__name__}")
                time.sleep(self.cfg.reconnect_delay)


# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Neware 数据采集服务",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", help="测试机客户端 IP（默认 10.201.47.169）")
    p.add_argument("--port", type=int, help="端口（默认 502）")
    p.add_argument("--transport", choices=["tcp", "pipe"], help="连接方式")
    p.add_argument("--pipe", help="管道名（transport=pipe 时用）")
    p.add_argument("--channels",
                   help="要盯的通道，逗号分隔；不填=只扫本项目自己的通道"
                        f"（{WATCH_CHANNELS}），**不会**再去扫设备上别人的测试")
    p.add_argument("--data-dir", help="数据落盘根目录（默认 runtime/data）")
    p.add_argument("--interval", type=float, help="轮询间隔秒（默认 30）")
    p.add_argument("--live-interval", type=float,
                   help="八通道看板快照间隔秒（默认 10；0=关闭）")
    p.add_argument("--timeout", type=float, help="单条命令超时秒（默认 30）")
    p.add_argument("--no-detail", action="store_true",
                   help="只采工步层，不采明细（明细数据量大）")
    p.add_argument("--dry-run", action="store_true",
                   help="试跑：只打印会发现什么，不落盘")
    p.add_argument("--once", action="store_true",
                   help="只跑一轮就退出（配合 --dry-run 用来验证）")
    p.add_argument("--backfill", action="store_true",
                   help="启动时补采通道上「已结束但没采过」的测试（首次运行建议加）")
    p.add_argument("--backfill-max", type=int, default=5,
                   help="一次最多补采几个通道（默认 5，防止一上来拉爆）")
    p.add_argument("--no-incremental", action="store_true",
                   help="关闭每日增量读取（live 区）")
    p.add_argument("--incremental-hour", type=int, default=2,
                   help="每天几点跑一轮增量读取（默认 2 点；失败每 30 分钟重试）")
    p.add_argument("--incremental-now", action="store_true",
                   help="立即手动跑一轮增量读取然后退出（验收 / 临时补拉用）")
    p.add_argument("--no-instruments", action="store_true",
                   help="不起多设备适配器（回到 v1.8：只采老 8 路；排障用）")
    p.add_argument("--devices-config",
                   help="设备注册表路径（默认 config/devices.json；缺失=只有老 8 路）")
    return p


def main() -> int:
    args = build_parser().parse_args()
    cfg = Config.from_args(args)
    collector = Collector(cfg)
    runtime = None
    try:
        # 多设备适配器（214 等）与主采集同进程、各自一线程一连接。
        # --once / --incremental-now 是"跑一轮就退"的临时模式，不起常驻线程。
        if not (cfg.once or cfg.incremental_now):
            from instruments import start_runtime
            runtime = start_runtime(cfg)
        return collector.run()
    finally:
        if runtime is not None:
            runtime.stop()
        # 进程要退出了：不管上一刻是 READY 还是 RECONNECTING，最后的状态都是 STOPPED
        # —— 已经没有“下一轮重连”了，日志不该留下一个会被误读成“还在恢复”的状态。
        collector.disconnect("服务退出")


if __name__ == "__main__":
    raise SystemExit(main())
