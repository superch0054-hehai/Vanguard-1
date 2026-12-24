from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from neware_client import Channel, MAX_DOWNLOAD_COUNT, NewareClient, NewareError

from collector_base import log
from collector_store import BucketBusy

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


class FinishMixin:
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
