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
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import data_quality
import paths
from neware_client import (
    NewareClient, NewareError, Channel, TcpTransport, PipeTransport,
    DEVTYPE_NAMES, STATUS_NAMES, STEPTYPE_NAMES, MAX_DOWNLOAD_COUNT,
    parse_channel, write_rows,
)
from probe import soh_preview

from collector_base import (
    ANOMALY_LIMIT, BUCKET_REPAIR_HINT, CONN_CONNECTING, CONN_DEGRADED,
    CONN_READY, CONN_RECONNECTING, CONN_STATES, CONN_STOPPED, DONE_STATUSES,
    VERSION, WATCH_CHANNELS, channel_dir, dataset_dir, log,
)
from collector_state import ConnectionStateMixin
from collector_store import (
    BucketBusy, BucketStoreMixin, Manifest, dedupe_detail_rows,
)
from collector_finish import FinishMixin, _CatchUp, _PendingFinish
from collector_live import LiveSnapshotMixin
from collector_control import ControlMixin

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



class Collector(ConnectionStateMixin, BucketStoreMixin, FinishMixin,
                LiveSnapshotMixin, ControlMixin):
    ANOMALY_LIMIT = ANOMALY_LIMIT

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
