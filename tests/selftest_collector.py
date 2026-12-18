#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""collector.py 的离线测试：模拟一个完整的"测试跑完 → 自动采集"过程。

不需要真机。重点验证七件事：
  1. 测试进行中会记下测试号
  2. 状态变成 finish 后会自动采集
  3. 文件按预期落盘（steps.csv / detail.csv）
  4. manifest 记录了条码和派生指标
  5. 心跳 status.json 写了
  6. 幂等 —— 再跑一次不重复采
  7. 通道被复用时能报警

    python selftest_collector.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

import collector as C
import control_queue as CQ
import grid_live as G
from neware_client import NewareError, Transport

BAR = "=" * 66
OUT = TMP / "collector_out"
TESTID = "244"
BARCODE = "D672035TAA112"
# FakeTransport 的 download 节点经 parse_data 产出的字段（XML 属性首见序 + dbc）
DETAIL_HEADER = ("seqid,stepid,cycleid,steptype,testtime,atime,"
                 "volt,curr,cap,eng,CPU,dbc")


# ---------------------------------------------------------------------------
# 模拟客户端
# ---------------------------------------------------------------------------

class FakeTransport(Transport):
    """一台可以改状态的假客户端。"""

    name = "fake"

    def __init__(self) -> None:
        self.status = "working"
        self.testid = TESTID
        self.barcode = BARCODE
        self.uploaded = 1200
        self.complete = True
        self.detail_rows = 30
        # ★ 模拟 BTS 长连接半死：命令发得出去，回包是空的。
        self.empty_status = False
        self.empty_inquire = False
        # 低风险控制的设备回包：默认 ok，可改成 false 测失败路径
        self.ack = "ok"
        self.calls: list[str] = []

    def connect(self) -> None:
        pass

    def send_recv(self, payload: bytes, timeout=None) -> bytes:
        text = payload.decode("utf-8")
        m = re.search(r"<cmd>([^<]+)</cmd>", text)
        cmd = m.group(1) if m else ""
        self.calls.append(cmd)
        if cmd == "getdevinfo":
            body = ('<cmd>getdevinfo_resp</cmd>'
                    '<client version="BTS Client 2025.11.24(R3) (64)" />'
                    '<serverip count="1"><server ip="127.0.0.1" port="3306"/></serverip>'
                    '<middle count="3">'
                    '<channel ip="127.0.0.1" devtype="27" devid="188" subdevid="10" Channelid="1">true</channel>'
                    '<channel ip="127.0.0.1" devtype="27" devid="188" subdevid="10" Channelid="2">true</channel>'
                    '<channel ip="127.0.0.1" devtype="27" devid="188" subdevid="10" Channelid="3">true</channel>'
                    '</middle>')
        elif cmd == "getchlstatus":
            chs = re.findall(r'chlid="(\d+)"', text)
            if self.empty_status:
                chs = []
            rows = "".join(
                f'<status ip="127.0.0.1" devtype="27" devid="188" subdevid="10" '
                f'chlid="{c}" reservepause="0">{self.status}</status>' for c in chs)
            body = f'<cmd>getchlstatus_resp</cmd><list count="{len(chs)}">{rows}</list>'
        elif cmd == "inquire":
            if self.empty_inquire:
                body = '<cmd>inquire_resp</cmd><list count="0"></list>'
            else:
                body = ('<cmd>inquire_resp</cmd><list count="1">'
                        f'<inquire dev="27-188-10-2-0" cycle_id="55" step_id="10" '
                        f'step_type="rest" workstatus="{self.status}" '
                        f'barcode="{self.barcode}" current="0" voltage="1.5" '
                        f'capacity="0" energy="0" totaltime="43726" relativetime="143.9" '
                        f'auxvol="0" open_or_close="0" log_code="0" CPU1="34.7" />'
                        '</list>')
        elif cmd == "inquiredf":
            body = ('<cmd>inquiredf_resp</cmd><list count="1">'
                    f'<chl devtype="27" devid="188" subdevid="10" chlid="2" '
                    f'testid="{self.testid}" count="{self.uploaded}">'
                    f'{"true" if self.complete else "false"}</chl></list>')
        elif cmd in ("light", "clearflag"):
            ch = re.search(r'chlid="(\d+)"', text)
            chlid = ch.group(1) if ch else "6"
            body = (f'<cmd>{cmd}_resp</cmd><list count="1">'
                    f'<{cmd} ip="127.0.0.1" devtype="27" devid="188" subdevid="10" '
                    f'chlid="{chlid}">{self.ack}</{cmd}></list>')
        elif cmd == "resetalarm":
            body = ('<cmd>resetalarm_resp</cmd><list count="1">'
                    '<resetalarm ip="127.0.0.1" devtype="27" devid="188">'
                    f'{self.ack}</resetalarm></list>')
        elif cmd == "downloadStepLayer":
            rows = "".join(
                f'<data startseqid="{i*10}" endseqid="{i*10+9}" stepindex="{i}" '
                f'stepid="{i}" cycleid="{i}" steptype="{"cc" if i % 2 else "dc"}" '
                f'steptime="60000" endatime="2026-09-24 10:00:00" startvolt="3.0" '
                f'endvolt="3.3" startcurr="{"0.2" if i % 2 else "-0.2"}" '
                f'endcurr="0.2" cap="{0.2 - i*0.001:.6f}" eng="{0.8 - i*0.004:.6f}" '
                f'dcir="{1200000 + i*1000}" />' for i in range(1, 6))
            body = ('<cmd>downloadStepLayer_resp</cmd>'
                    f'<list count="5">{rows}</list>')
        elif cmd == "download":
            sp = int(re.search(r'startpos="(\d+)"', text).group(1))
            cnt = int(re.search(r'count="(\d+)"', text).group(1))
            end = min(sp + cnt, self.detail_rows + 1)
            rows = "".join(
                f'<data seqid="{i}" stepid="1" cycleid="1" steptype="cc" '
                f'testtime="{i*1000}" atime="2026-09-24 10:00:{i:02d}" '
                f'volt="3.5" curr="0.2" cap="{i*1e-5:.9f}" eng="{i*2e-5:.9f}" '
                f'CPU="34.7" />' for i in range(sp, end))
            body = f'<cmd>download_resp</cmd><list count="{end-sp}">{rows}</list>'
        else:
            raise NewareError(f"测试未准备该命令：{cmd}")
        return ('<?xml version="1.0" encoding="UTF-8"?><bts version="1.0">'
                + body + '</bts>').encode("utf-8") + b"\n\n#\r\n"


# ---------------------------------------------------------------------------

class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def eq(self, got, want, label: str) -> None:
        self.ok(got == want, label, f"得到 {got!r}，期望 {want!r}")

    def ok(self, cond: bool, label: str, extra: str = "") -> None:
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0


def make_collector(fake: FakeTransport, settle: float = 0.0) -> C.Collector:
    cfg = C.Config(
        host="1.2.3.4",
        channels=["27-188-10-2"],
        data_dir=OUT,
        poll_interval=0,
        settle_seconds=settle,
        max_wait_upload=5,
    )
    col = C.Collector(cfg)
    col.transport = fake
    from neware_client import NewareClient
    col.client = NewareClient(fake, 5.0)
    col.channels = [C.parse_channel("27-188-10-2")]
    col.collected = set()
    return col


def test_incremental(c: Checker) -> None:
    """每日增量读取的离线测试 —— **水桶**、水位、边界全在这里。"""
    import csv as _csv
    # ★ 2026-10-06：水桶模型下**只有一个位置**，所以这个测试必须先清干净 ——
    #   否则前面几节写进同一个桶的数据会污染水位，第 1 轮就变成「没有新增」。
    #   （以前增量写在独立的 live/ 区，天然隔离；合并之后必须显式清。）
    bkt = OUT / "channel=27-188-10-2" / f"testid={TESTID}"
    if bkt.exists():
        import shutil as _sh
        _sh.rmtree(bkt)      # 只清这一个桶 —— status.json 等别的东西后面还要用

    def csv_rows(p: Path) -> int:
        if not p.exists():
            return 0
        with p.open(encoding="utf-8-sig", newline="") as fh:
            return sum(1 for _ in _csv.reader(fh)) - 1     # 去掉表头

    # ---- 第 1 轮：从 0 拉 ----
    fake = FakeTransport()
    fake.status = "working"
    fake.complete = False            # 测试还在跑
    fake.uploaded = 30
    fake.detail_rows = 30
    col = make_collector(fake)
    col.last_status = {"27-188-10-2": "working"}

    added = col.incremental_pass(col.channels)
    c.eq(added, 30, "第 1 轮：从 0 拉到 30，新增 30 行")
    d = col.bucket_dir(col.channels[0], TESTID)
    c.ok((d / "detail.csv").exists(), "桶里的 detail.csv 落盘了")
    c.eq(csv_rows(d / "detail.csv"), 30, "桶里 30 行数据")
    prog = json.loads((d / "progress.json").read_text(encoding="utf-8-sig"))
    c.eq(prog["rows_collected"], 30, "★ 水位记到了 30")
    c.eq(prog["testid"], TESTID, "水位记着测试号")
    c.ok("total_on_device" in prog, "水位里记了设备端总数（下次对比用）")

    # ---- 第 2 轮：只拉新增 ----
    n_dl_before = fake.calls.count("download")
    fake.uploaded = 45
    fake.detail_rows = 45
    added = col.incremental_pass(col.channels)
    c.eq(added, 15, "★ 第 2 轮：只拉新增的 15 行（不是从头重拉）")
    c.eq(fake.calls.count("download") - n_dl_before, 1,
         "只发了一次 download（分块没拆多余的）")
    prog = json.loads((d / "progress.json").read_text(encoding="utf-8-sig"))
    c.eq(prog["rows_collected"], 45, "水位推进到 45")
    c.eq(csv_rows(d / "detail.csv"), 45, "文件里 45 行（30 旧 + 15 新，无重复）")

    # ---- 第 3 轮：没涨 → 什么都不做 ----
    n_dl_before = fake.calls.count("download")
    added = col.incremental_pass(col.channels)
    c.eq(added, 0, "没有新增 → 0 行")
    c.eq(fake.calls.count("download") - n_dl_before, 0, "★ 没涨就一次 download 都不发")

    # ---- 第 4 轮：count 比水位还小 → 拒绝（宁缺勿乱）----
    fake.uploaded = 10
    before = csv_rows(d / "detail.csv")
    added = col.incremental_pass(col.channels)
    c.eq(added, 0, "★ count 回退 → 拒绝拉取，0 行")
    c.eq(csv_rows(d / "detail.csv"), before, "桶文件没被写乱")
    prog = json.loads((d / "progress.json").read_text(encoding="utf-8-sig"))
    c.eq(prog["rows_collected"], 45, "水位也没动")

    # ---- 第 5 轮：传完了 → **不跳过，把最后一段也加进桶**（水桶的最后一勺）----
    #    ★ 2026-10-06：原来是"已传完 → 跳过，等正式采集接住"。水桶模型下那是错的：
    #      "传完了"恰恰是**最该补上最后一段**的时刻。
    fake.uploaded = 60
    fake.detail_rows = 60
    fake.complete = True
    n_dl_before = fake.calls.count("download")
    added = col.incremental_pass(col.channels)
    c.eq(added, 15, "★ 已传完 → 把最后 15 行也补进桶（不再跳过）")
    c.eq(csv_rows(d / "detail.csv"), 60, "桶满：60 行")
    prog = json.loads((d / "progress.json").read_text(encoding="utf-8-sig"))
    c.ok(prog.get("finished") is True,
         "★ 状态标记为「已结束」—— 报告据此决定要不要剔除被截断的末圈")

    # ---- 第 6 轮：换了测试号 → 另起新文件、水位清零 ----
    fake.testid = "266"
    fake.complete = False
    fake.uploaded = 20
    fake.detail_rows = 20
    added = col.incremental_pass(col.channels)
    c.eq(added, 20, "换了测试号 → 从 0 拉 20 行")
    d2 = col.bucket_dir(col.channels[0], "266")
    c.ok((d2 / "detail.csv").exists(), "新测试有自己的桶（按测试号分目录）")
    prog2 = json.loads((d2 / "progress.json").read_text(encoding="utf-8-sig"))
    c.eq(prog2["rows_collected"], 20, "新测试的水位从 20 开始（与旧测试无关）")
    c.eq(csv_rows(d / "detail.csv"), 60, "旧测试的桶原封不动（第 5 轮把尾巴补进去了，所以是 60）")

    # ---- 第 7 轮：水位文件坏了 → 拒绝（不能从头重拉造成重复）----
    (d2 / "progress.json").write_text("{ 这不是 JSON", encoding="utf-8")
    fake.uploaded = 25
    fake.detail_rows = 25
    before = csv_rows(d2 / "detail.csv")
    added = col.incremental_pass(col.channels)
    c.eq(added, 0, "★ 水位损坏 → 拒绝拉取（绝不从头重拉造成重复行）")
    c.eq(csv_rows(d2 / "detail.csv"), before, "文件没被写乱")

    # ---- ★ 只有一个桶：不再有 live / 正式 两个位置 ----
    #    以前这里比的是"live 文件 vs 正式 detail.csv"；现在两处合一，
    #    改成断言"根本没有 live/ 这一层"—— 这才是本轮改动的核心。
    c.ok(not (OUT / "live").exists(),
         "★ 数据目录下不再有 live/ 这一层（增量与整采写同一个桶）")
    c.eq(col.bucket_dir(col.channels[0], TESTID),
         OUT / "channel=27-188-10-2" / f"testid={TESTID}",
         "桶就是 channel=/testid=/（与原来的「正式数据集」同一个位置）")

    # ---- BOM 只在文件头出现一次（utf-8-sig 的 append 坑）----
    raw = (d / "detail.csv").read_bytes()
    BOM = b"\xef\xbb\xbf"
    c.ok(raw.startswith(BOM), "桶文件头带 BOM（Excel 打开不乱码）")
    c.eq(raw.count(BOM), 1, "★ 追加没有再塞 BOM 进文件中间")

    # ---- 调度：下次时间点的算法 ----
    from datetime import datetime as _dt
    n1 = col._next_incremental_time(_dt(2026, 9, 29, 23, 30))
    c.ok(n1 == _dt(2026, 9, 30, 2, 0), "23:30 → 明天 02:00")
    n2 = col._next_incremental_time(_dt(2026, 9, 29, 1, 0))
    c.ok(n2 == _dt(2026, 9, 29, 2, 0), "01:00 → 今天 02:00（还没到）")
    n3 = col._next_incremental_time(_dt(2026, 9, 29, 2, 0))
    c.ok(n3 == _dt(2026, 9, 30, 2, 0), "正好 02:00 → 明天（今天已经跑过）")

    print()
    print(f"  （live 区结构：{d.parent}）")


def test_append_header_guard(c: Checker) -> None:
    """追加表头守卫：既有表头权威 / 新列拒绝 / 缺列补空 / 0 字节补表头 / 坏表头拒绝。"""
    import contextlib
    import io
    import csv as _csv

    root = OUT / "append_guard"
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)

    def read_csv(p: Path) -> tuple[list[str], list[dict]]:
        with p.open(encoding="utf-8-sig", newline="") as fh:
            rd = _csv.DictReader(fh)
            rows = list(rd)
            return list(rd.fieldnames or []), rows

    def expect_value_error(fn):
        try:
            fn()
        except ValueError as exc:
            return exc
        except Exception as exc:      # noqa: BLE001
            return exc
        return None

    # ---- ① 新列拒绝：既有 seqid,cap,volt 表头，追加批含 newcol ----
    p = root / "newcol" / "detail.csv"
    p.parent.mkdir(parents=True)
    before = b"seqid,cap,volt\n1,2,3\n"
    p.write_bytes(before)
    err = expect_value_error(lambda: C.Collector._append_rows(
        [{"seqid": "4", "cap": "5", "volt": "6", "newcol": "x"}], p))
    c.ok(isinstance(err, ValueError),
         "★★ 既有表头遇新列 newcol → 抛 ValueError（不静默写新列）", repr(err))
    msg = str(err) if err is not None else ""
    c.ok("detail.csv" in msg and "newcol" in msg,
         "★ 新列错误信息含文件名与新增列名", msg)
    c.ok(str(p.parent) not in msg,
         "★ 新列错误信息不含绝对路径", msg)
    c.ok(p.read_bytes() == before,
         "★★ 新列被拒绝后 detail.csv 字节不变（零写入）")

    # ---- ② 列序打乱：行键序 volt,seqid,cap 必须按旧表头列名对齐 ----
    p = root / "reorder" / "detail.csv"
    p.parent.mkdir(parents=True)
    hdr = b"\xef\xbb\xbfseqid,cap,volt\n1,2,3\n"
    p.write_bytes(hdr)
    n = C.Collector._append_rows([{"volt": "3.3", "seqid": "10", "cap": "2.2"}], p)
    c.eq(n, 1, "列序打乱：追加 1 行返回 1")
    raw = p.read_bytes()
    c.ok(raw.startswith(hdr), "★★ 列序打乱：既有表头字节（含 BOM）不变")
    c.eq(raw.count(b"\xef\xbb\xbf"), 1, "★ 列序打乱：追加后 BOM 仍只有一次")
    fields, got = read_csv(p)
    c.eq(fields, ["seqid", "cap", "volt"], "列序打乱：表头仍是 seqid,cap,volt")
    c.eq(len(got), 2, "列序打乱：文件共 2 行数据")
    c.eq(got[-1] if got else None,
         {"seqid": "10", "cap": "2.2", "volt": "3.3"},
         "★★ 列序打乱：按旧表头列名对齐，没有错位")

    # ---- ③ 缺列兼容：行只有 seqid,cap → volt 按旧表头位置补空 ----
    p = root / "missing" / "detail.csv"
    p.parent.mkdir(parents=True)
    before = b"seqid,cap,volt\n1,2,3\n"
    p.write_bytes(before)
    n = C.Collector._append_rows([{"seqid": "5", "cap": "6"}], p)
    c.eq(n, 1, "缺列：追加 1 行返回 1")
    raw = p.read_bytes()
    c.ok(raw.startswith(before), "缺列：既有表头字节不变")
    fields, got = read_csv(p)
    c.eq(got[-1] if got else None,
         {"seqid": "5", "cap": "6", "volt": ""},
         "★★ 缺列：volt 按旧表头位置补空字符串（不挤占列）")

    # ---- ④ 0 字节文件：补一次 BOM+表头再写数据 ----
    p = root / "zero" / "detail.csv"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"")
    n = C.Collector._append_rows(
        [{"seqid": "1", "cap": "2"}, {"volt": "9", "seqid": "3", "cap": "4"}], p)
    c.eq(n, 2, "0 字节文件：追加 2 行返回 2")
    raw = p.read_bytes()
    first_line = raw.decode("utf-8-sig").splitlines()[:1]
    c.ok(raw.startswith(b"\xef\xbb\xbf") and first_line == ["seqid,cap,volt"],
         "★★ 0 字节 detail.csv 补写 BOM+表头（当前批键并集首见序）", str(first_line))
    c.eq(raw.count(b"\xef\xbb\xbf"), 1, "0 字节补表头后 BOM 只出现一次")
    fields, got = read_csv(p)
    c.eq(fields, ["seqid", "cap", "volt"], "0 字节补表头：表头列正确")
    c.eq(got, [{"seqid": "1", "cap": "2", "volt": ""},
               {"seqid": "3", "cap": "4", "volt": "9"}],
         "★★ 0 字节补表头：数据行按表头对齐可读回")

    # ---- ⑤ 新文件 / 空行：新文件写一次表头；rows 为空不建/不改文件 ----
    p = root / "fresh" / "detail.csv"
    p.parent.mkdir(parents=True)
    n = C.Collector._append_rows([{"seqid": "1", "cap": "2"}], p)
    c.eq(n, 1, "新文件：追加 1 行返回 1")
    raw = p.read_bytes()
    first_line = raw.decode("utf-8-sig").splitlines()[:1]
    c.ok(raw.startswith(b"\xef\xbb\xbf") and first_line == ["seqid,cap"],
         "★ 新文件：写一次 BOM+表头", str(first_line))
    c.eq(raw.count(b"\xef\xbb\xbf"), 1, "新文件：BOM 只出现一次")

    p_empty = root / "empty_rows" / "detail.csv"
    p_empty.parent.mkdir(parents=True)
    n = C.Collector._append_rows([], p_empty)
    c.eq(n, 0, "空行：返回 0")
    c.ok(not p_empty.exists(), "★★ 空行：不创建文件")
    p_zero = root / "empty_rows_zero" / "detail.csv"
    p_zero.parent.mkdir(parents=True)
    p_zero.write_bytes(b"")
    n = C.Collector._append_rows([], p_zero)
    c.eq(n, 0, "空行 + 0 字节：返回 0")
    c.ok(p_zero.exists() and p_zero.stat().st_size == 0,
         "★★ 空行：0 字节文件保持 0 字节（不补表头）")
    p_keep = root / "empty_rows_keep" / "detail.csv"
    p_keep.parent.mkdir(parents=True)
    before_keep = b"seqid,cap\n1,2\n"
    p_keep.write_bytes(before_keep)
    n = C.Collector._append_rows([], p_keep)
    c.eq(n, 0, "空行 + 已有文件：返回 0")
    c.ok(p_keep.read_bytes() == before_keep, "★★ 空行：已有文件字节不变")

    # ---- ⑥ 坏表头：重复列 / 空行 / Unicode 错 / CSV 解析错 → ValueError 且文件不变 ----
    bad_cases = [
        ("duplicate", b"seqid,cap,cap\n1,2,3\n", "重复列"),
        ("blank", b"\n1,2,3\n", "空表头"),
        ("badutf8", b"\xff\xfe,cap\n1,2\n", "Unicode 错"),
        ("badcsv", b'"seqid,cap\n1,2\n', "CSV 解析错"),
    ]
    for name, content, what in bad_cases:
        p = root / f"bad_{name}" / "detail.csv"
        p.parent.mkdir(parents=True)
        p.write_bytes(content)
        err = expect_value_error(lambda p=p: C.Collector._append_rows(
            [{"seqid": "1", "cap": "2", "volt": "3"}], p))
        c.ok(isinstance(err, ValueError),
             f"★★ 坏表头（{what}）→ 抛 ValueError", repr(err))
        msg = str(err) if err is not None else ""
        c.ok("detail.csv" in msg and str(p.parent) not in msg,
             f"坏表头（{what}）：错误信息含文件名、不含绝对路径", msg)
        c.ok(p.read_bytes() == content,
             f"★★ 坏表头（{what}）：异常后文件字节不变（零写入）")

    # ---- ⑦ 正常追加回归：表头字节/BOM 不变，逐列值 DictReader 读回正确 ----
    p = root / "normal" / "detail.csv"
    p.parent.mkdir(parents=True)
    before = b"\xef\xbb\xbfseqid,cap,volt\n1,2,3\n"
    p.write_bytes(before)
    n = C.Collector._append_rows(
        [{"seqid": "2", "cap": "3", "volt": "4"},
         {"seqid": "3", "cap": "4", "volt": "5"}], p)
    c.eq(n, 2, "正常追加：返回 2 行")
    raw = p.read_bytes()
    c.ok(raw.startswith(before), "★ 正常追加：表头首行字节不变")
    c.eq(raw.count(b"\xef\xbb\xbf"), 1, "★ 正常追加：BOM 仍只有一次（不重复写）")
    fields, got = read_csv(p)
    c.eq(fields, ["seqid", "cap", "volt"], "正常追加：表头不变")
    c.eq(got[-2:], [{"seqid": "2", "cap": "3", "volt": "4"},
                    {"seqid": "3", "cap": "4", "volt": "5"}],
         "★ 正常追加：逐列值可用 DictReader 读回")

    p2 = root / "nobom" / "detail.csv"
    p2.parent.mkdir(parents=True)
    before2 = b"seqid,cap,volt\n1,2,3\n"
    p2.write_bytes(before2)
    n2 = C.Collector._append_rows([{"seqid": "4", "cap": "5", "volt": "6"}], p2)
    c.eq(n2, 1, "无 BOM 既有文件：返回 1 行")
    raw2 = p2.read_bytes()
    c.ok(raw2.startswith(before2) and not raw2.startswith(b"\xef\xbb\xbf"),
         "★★ 无 BOM 既有文件：表头字节不变且不额外加 BOM")
    fields2, got2 = read_csv(p2)
    c.eq(got2[-1] if got2 else None,
         {"seqid": "4", "cap": "5", "volt": "6"},
         "无 BOM 既有文件：追加行可读回")

    # ---- ⑧ 集成：既有表头遇新列 → incremental_pass 返回 0，水位/steps/manifest 不变 ----
    fake = FakeTransport()
    fake.testid = "intnewcol"
    fake.uploaded = 10
    fake.detail_rows = 10
    fake.complete = False
    col = make_collector(fake)
    bkt = col.bucket_dir(col.channels[0], "intnewcol")
    if bkt.exists():
        shutil.rmtree(bkt)
    bkt.mkdir(parents=True)
    detail_p = bkt / "detail.csv"
    detail_before = b"seqid,cap,volt\n1,1,1\n2,2,2\n"
    detail_p.write_bytes(detail_before)
    steps_p = bkt / "steps.csv"
    steps_before = b"seqid,cycleid\n1,1\n2,1\n"
    steps_p.write_bytes(steps_before)
    prog_before = json.dumps(
        {"testid": "intnewcol", "rows_collected": 2, "last_seqid": 2,
         "steps_rows": 2}, ensure_ascii=False)
    (bkt / "progress.json").write_text(prog_before, encoding="utf-8")
    mpath = col.manifest.path
    manifest_before = mpath.read_bytes() if mpath.exists() else None

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col.incremental_pass(col.channels)
    out = buf.getvalue()
    c.eq(added, 0, "★★ 集成：既有表头遇新列 → incremental_pass 返回 0")
    c.ok(detail_p.read_bytes() == detail_before,
         "★★ 集成：detail.csv 字节不变（零写入）")
    c.ok(steps_p.read_bytes() == steps_before,
         "★★ 集成：steps.csv 不变（未刷工步层）")
    c.ok((bkt / "progress.json").read_text(encoding="utf-8") == prog_before,
         "★★ 集成：progress.json 不变（水位未推进）")
    c.ok((mpath.read_bytes() if mpath.exists() else None) == manifest_before,
         "★★ 集成：manifest 不变（没记这一笔）")
    c.ok("ERROR" in out and "detail.csv" in out and "dbc" in out,
         "★ 集成：日志可见错误、文件名与新增列名", out)
    c.ok(str(bkt) not in out, "★ 集成：日志错误信息不含绝对路径", out)
    c.ok(not (bkt / "collector.lock").exists(), "★ 集成：失败后桶锁已释放")


def test_bucket_invariant(c: Checker) -> None:
    """开工前的不变量：文件与水位必须是同一件事（10-2/264 的重复块就发生在这里）。"""
    import contextlib
    import io

    d = OUT / "channel=27-188-10-2" / "testid=inv"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    col = make_collector(FakeTransport())

    def put(rows=2, last=None, steps=1, wm=2, extra=None, seqids=None):
        """造一个桶。rows=明细行数；seqids=逐行 seqid（默认 1..rows）；
        last=水位里的末行 seqid（默认取 seqids[-1]，避免"行数"与"seqid"被写成同一个数）。"""
        seqids = list(range(1, rows + 1)) if seqids is None else list(seqids)
        if last is None:
            last = seqids[-1] if seqids else None
        (d / "detail.csv").write_text(
            "seqid,cap\n" + "".join(f"{s},{i}\n" for i, s in enumerate(seqids, 1)),
            encoding="utf-8")
        (d / "steps.csv").write_text(
            "seqid,cycleid\n" + "".join(f"{i},1\n" for i in range(1, steps + 1)), encoding="utf-8")
        prog = {"rows_collected": wm, "last_seqid": last, "steps_rows": steps}
        prog.update(extra or {})
        (d / "progress.json").write_text(json.dumps(prog), encoding="utf-8")

    put()
    c.ok(col.bucket_invariant(d)["ok"], "不变量：行数 / 末行 seqid / 工步行数全对上 → 放行")

    put(wm=1)
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "明细" in r["reason"], "★★ 文件 2 行 ≠ 水位 1 → 拒绝（消息点名行数）", str(r))
    c.ok("故障速查" in r["reason"], "★ 拒绝时给长期有效的指引（不是只说'不一致'）", str(r))

    # ★ seqid 不连续：行数 2、末行 seqid 205 ——「行数」与「末行 seqid」必须真区分开
    put(seqids=[100, 205])
    c.ok(col.bucket_invariant(d)["ok"],
         "★ seqid 不连续（100,205）：行数 2 ≠ 末行 205，但水位对得上 → 放行")

    put(seqids=[100, 205], last=150)
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "seqid" in r["reason"],
         "★★ 末行 seqid 205 ≠ 水位 150（既不等于行数 2、也不是最大 seqid）→ 拒绝", str(r))

    # ★ 重复行检测：只追加的桶里「末行 seqid < 行数」不可能出现
    #   （10-2/264 修复前正是 96,281 < 99,243 的那 2,962 行重复）
    put(wm=3, seqids=[1, 2, 2])
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "疑似重复" in r["reason"],
         "★★ 3 行但末行 seqid=2（< 行数）→ 拒绝（疑似重复行）", str(r))

    # ★ 水位记着 last_seqid，但明细取不到 seqid → 拒绝（不许当"不知道"放行）
    put(rows=0, wm=0, last=5)
    (d / "detail.csv").unlink()
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "seqid" in r["reason"],
         "★★ 明细文件缺失但水位记着 last_seqid → 拒绝", str(r))

    put(rows=0, wm=0, last=5)
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "seqid" in r["reason"],
         "★★ 明细只有表头（没有数据行）但水位记着 last_seqid → 拒绝", str(r))

    # ★ 水位记着 last_seqid，但末行 seqid 是**空的** → 拒绝。
    #   水位取 1：旧实现跳过空值、沿用上一行的 1 会**放行**；新实现必须拒绝。
    put(rows=2, last=1)
    (d / "detail.csv").write_text("seqid,cap\n1,1\n,2\n", encoding="utf-8")
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "seqid" in r["reason"],
         "★★ 明细末行 seqid 为空、水位有 last_seqid → 拒绝（不沿用上一行的值）", str(r))

    # ★ 明细里的 seqid 坏掉 → 解析失败即拒绝（不当 0、不截断）
    put(rows=2, last=2)
    (d / "detail.csv").write_text("seqid,cap\n1,1\nabc,2\n", encoding="utf-8")
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "seqid" in r["reason"],
         "★★ 明细末行 seqid=abc → 拒绝（解析失败不能当 0）", str(r))

    # ★ rows_collected 缺失不是"不用检查"：文件有行 → 拒绝；空文件才放行
    put(extra={"rows_collected": None})
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "rows_collected" in r["reason"],
         "★★ 水位缺 rows_collected 但明细有 2 行 → 拒绝", str(r))

    put(rows=0, extra={"rows_collected": None, "last_seqid": None})
    c.ok(col.bucket_invariant(d)["ok"], "★ 水位缺 rows_collected 且明细 0 行 → 放行")

    # ★ 水位值是坏值（"abc" / NaN / 2.7）→ 拒绝并点名字段；浮点不许静默截断
    put(extra={"rows_collected": "abc"})
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "rows_collected" in r["reason"],
         "★★ rows_collected='abc' → 拒绝并点名字段", str(r))

    put(extra={"last_seqid": float("nan")})
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "last_seqid" in r["reason"],
         "★★ last_seqid=NaN → 拒绝并点名字段", str(r))

    # ★ steps_rows=2.7：旧实现 int(2.7)==2 会放行（文件就是 2 行），新实现必须拒绝
    put(steps=2, extra={"steps_rows": 2.7})
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "steps_rows" in r["reason"],
         "★★ steps_rows=2.7 → 拒绝（旧实现 int(2.7)=2 会放行）", str(r))
    put(steps=2, extra={"steps_rows": 2.0})
    c.ok(col.bucket_invariant(d)["ok"],
         "★ steps_rows=2.0 → 放行（整值浮点不误伤）")

    put(steps=1, extra={"steps_rows": 2})
    r = col.bucket_invariant(d)
    c.ok(not r["ok"] and "工步" in r["reason"], "★★ 工步层 1 行 ≠ 水位 2 → 拒绝", str(r))
    c.ok("故障速查" in r["reason"], "★ 工步层不符也给同样的长期指引（与明细消息一致）", str(r))

    # 老桶：没有新字段 → 视为"不知道"，不猜不拦
    (d / "progress.json").write_text(json.dumps({"rows_collected": 2}), encoding="utf-8")
    c.ok(col.bucket_invariant(d)["ok"], "★ 老桶缺 last_seqid/steps_rows → 跳过对应检查（兼容优先）")

    (d / "progress.json").write_text("{坏了", encoding="utf-8")
    c.ok(not col.bucket_invariant(d)["ok"], "★ 水位文件损坏 → 拒绝追加")

    # _write_progress：以文件实际为准，并把两个新字段写进去；传错要在日志里喊出来
    put()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        col._write_progress(d, "inv", 999, 999, False)
    logged = buf.getvalue()
    c.ok("[桶]" in logged and "按实际写" in logged,
         "★ 传错行数（999）→ 日志里有 [桶] +「按实际写」（不是静默改正）", logged)
    prog = json.loads((d / "progress.json").read_text(encoding="utf-8"))
    c.eq(prog["rows_collected"], 2, "★★ 传错行数（999）→ 按文件实际 2 写")
    c.eq(prog["last_seqid"], 2, "★ progress 记下末行 seqid")
    c.eq(prog["steps_rows"], 1, "★ progress 记下工步层行数")

    # ---- 集成：不变量不合格 → incremental_pass 真的不追加（不只是打日志）----
    fake = FakeTransport()
    fake.testid = "invpass"
    fake.uploaded = 10
    fake.detail_rows = 10
    fake.complete = False
    col2 = make_collector(fake)
    bkt = col2.bucket_dir(col2.channels[0], "invpass")
    if bkt.exists():
        shutil.rmtree(bkt)
    bkt.mkdir(parents=True)
    (bkt / "detail.csv").write_text("seqid,cap\n1,1\n2,2\n", encoding="utf-8")
    (bkt / "steps.csv").write_text("seqid,cycleid\n1,1\n", encoding="utf-8")
    (bkt / "progress.json").write_text(json.dumps(
        {"rows_collected": 1, "last_seqid": 2, "steps_rows": 1}), encoding="utf-8")
    n_dl = fake.calls.count("download")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col2.incremental_pass(col2.channels)
    out = buf.getvalue()
    c.eq(added, 0, "★★ 文件 2 行、水位 1 → incremental_pass 返回 0（拒绝追加）")
    c.eq(fake.calls.count("download") - n_dl, 0, "★★ 拒绝追加时一次 download 都没发")
    # ★ 必须是「不变量拒绝」，不能是"被任何异常打断也返回 0"（否则这条用例是自证的）
    c.ok("拒绝追加" in out, "★★ 日志明确说「拒绝追加」", out)
    c.ok("未预期异常" not in out, "★★ 不是被异常打断（日志里没有「未预期异常」）", out)
    c.ok("明细" in out, "★ 拒绝日志点名明细行数", out)
    rows_now = len((bkt / "detail.csv").read_text(
        encoding="utf-8").strip().splitlines()) - 1
    c.eq(rows_now, 2, "★★ 明细仍是 2 行（没有被写乱）")

    # ---- 集成：水位里 rows_collected 是 JSON null → 不能 int(None) 崩掉 ----
    #   （`.get("rows_collected", 0)` 在键存在但值为 null 时返回 None，int(None) 是 TypeError，
    #     那个通道会永远不采、而且只在"未预期异常"里一闪而过。）
    fake = FakeTransport()
    fake.testid = "nullwm"
    fake.uploaded = 4
    fake.detail_rows = 4
    fake.complete = False
    col3 = make_collector(fake)
    bkt3 = col3.bucket_dir(col3.channels[0], "nullwm")
    if bkt3.exists():
        shutil.rmtree(bkt3)
    bkt3.mkdir(parents=True)
    (bkt3 / "detail.csv").write_text(DETAIL_HEADER + "\n", encoding="utf-8")   # 空明细（只有表头）
    (bkt3 / "progress.json").write_text(json.dumps({"rows_collected": None}),
                                        encoding="utf-8")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col3.incremental_pass(col3.channels)
    out = buf.getvalue()
    c.ok(added == 4, "★★ 水位 rows_collected=null + 空明细 → 不抛异常，照常从 0 拉 4 行", out)
    c.ok("未预期异常" not in out, "★★ 没有 TypeError 被吞进「未预期异常」", out)
    prog = json.loads((bkt3 / "progress.json").read_text(encoding="utf-8"))
    c.eq(prog["rows_collected"], 4, "★ 水位被改写成实际行数")


def test_collect_empty_detail(c: Checker) -> None:
    """设备说有条数、明细却一行没拿到 → collect 必须拒绝落盘。

    否则 `_write_progress` 会拿桶里**旧文件**的行数写 `finished=True`，
    把一份不完整的桶标成"已结束"——从结果上看不出来。
    """
    import contextlib
    import io

    fake = FakeTransport()
    fake.testid = "empty"
    fake.status = "finish"
    fake.uploaded = 30
    fake.detail_rows = 0          # download 一条都不给
    fake.complete = True
    col = make_collector(fake)
    col._wait_upload_complete = lambda ch, tid: True      # 只验落盘闸门，不白等上传
    ch = col.channels[0]
    bkt = col.bucket_dir(ch, "empty")
    if bkt.exists():
        shutil.rmtree(bkt)
    bkt.mkdir(parents=True)
    # 桶里已有**旧**数据：一旦被骗着写 finished=True，就会拿旧行数冒充这轮
    (bkt / "detail.csv").write_text("seqid,cap\n1,1\n", encoding="utf-8")
    (bkt / "steps.csv").write_text("seqid,cycleid\n1,1\n", encoding="utf-8")
    (bkt / "progress.json").write_text(json.dumps(
        {"rows_collected": 1, "last_seqid": 1, "steps_rows": 1, "finished": False}),
        encoding="utf-8")
    manifest_before = len(col.manifest.load_all())

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok = col.collect(ch)
    out = buf.getvalue()

    c.ok(ok is False, "★★ 明细 0 行、设备 30 行 → collect 返回 False（不落盘）", out)
    c.ok("ERROR" in out, "★ 日志里有 ERROR（不是静默返回）", out)
    prog = json.loads((bkt / "progress.json").read_text(encoding="utf-8"))
    c.ok(prog.get("finished") is False,
         "★★ 水位没被改成 finished=True（没拿旧文件冒充这轮完成）")
    c.eq(prog.get("rows_collected"), 1, "★ 水位也没被改写")
    rows_now = len((bkt / "detail.csv").read_text(encoding="utf-8").strip().splitlines()) - 1
    c.eq(rows_now, 1, "★★ 旧明细没被覆盖/追加")
    c.eq(len(col.manifest.load_all()), manifest_before, "★ manifest 没记这一笔")


def test_bucket_lock(c: Checker) -> None:
    """桶级互斥：服务与 `--incremental-now` 同时跑，只能有一个进程在写同一个桶。"""
    import contextlib
    import io

    # ---- ① 锁的持有者是**活进程**（当前进程）→ 必忙，本轮跳过 ----
    fake = FakeTransport()
    fake.testid = "locked"
    fake.uploaded = 10
    fake.detail_rows = 10
    fake.complete = False
    col = make_collector(fake)
    bkt = col.bucket_dir(col.channels[0], "locked")
    if bkt.exists():
        shutil.rmtree(bkt)
    bkt.mkdir(parents=True)
    (bkt / "detail.csv").write_text(DETAIL_HEADER + "\n1,1\n", encoding="utf-8")
    (bkt / "steps.csv").write_text("seqid,cycleid\n1,1\n", encoding="utf-8")
    (bkt / "progress.json").write_text(json.dumps(
        {"rows_collected": 1, "last_seqid": 1, "steps_rows": 1}), encoding="utf-8")
    (bkt / "collector.lock").write_text(str(os.getpid()), encoding="utf-8")   # 活进程持锁

    n_dl = fake.calls.count("download")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col.incremental_pass(col.channels)
    out = buf.getvalue()
    c.eq(added, 0, "★★ 锁的持有者（当前 pid）还活着 → 本轮返回 0")
    c.eq(fake.calls.count("download") - n_dl, 0, "★★ 拿不到锁时一次 download 都没发")
    c.ok("另一个进程" in out, "★★ 日志写明「另一个进程正在写这个桶」", out)
    c.ok(str(os.getpid()) in out, "★ 忙日志里带上持有者 pid", out)
    c.ok((bkt / "collector.lock").exists(), "★ 别人的锁没被删掉")
    c.eq(C.Collector._count_rows(bkt / "detail.csv"), 1, "★ 明细没被追加")

    # ---- ② 锁的持有者 pid 已经不在 → 视为陈旧锁，清理后正常拉数 ----
    #   ★ 用**真死**进程的 pid：起一个 python 子进程并回收掉（不写 999999 这种魔法数字
    #     —— Debian 12 的 pid_max 是 4194304，它可能恰好是个活进程，盒子上会偶发假红）。
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    (bkt / "collector.lock").write_text(str(dead.pid), encoding="utf-8")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col.incremental_pass(col.channels)
    out = buf.getvalue()
    c.ok(added == 9, "★★ 死 pid 锁 → 清理后正常拉 9 行", out)
    c.eq(C.Collector._count_rows(bkt / "detail.csv"), 10, "★ 明细推进到 10 行")
    c.ok(not (bkt / "collector.lock").exists(), "★★ 本轮结束后锁已释放（锁文件被清掉）")

    # ---- ③ 空锁且新鲜（对方刚创建、pid 还没写进去）→ 按忙处理 ----
    #   设备端先涨到 12 行：锁要是被误清理，这条会拉走 2 行而变红。
    fake.uploaded = 12
    fake.detail_rows = 12
    (bkt / "collector.lock").write_text("", encoding="utf-8")
    n_dl = fake.calls.count("download")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col.incremental_pass(col.channels)
    out = buf.getvalue()
    c.eq(added, 0, "★★ 空锁且新鲜 → 按忙处理（返回 0）")
    c.eq(fake.calls.count("download") - n_dl, 0, "★★ 空锁且新鲜 → 一次 download 都没发")
    c.ok("另一个进程" in out, "★ 空锁也走「另一个进程正在写这个桶」", out)
    c.ok((bkt / "collector.lock").exists(), "★ 空锁没被误删")

    # ---- ④ 空锁且 2 分钟没动 → "创建后没写进 pid 就崩了"，清理后恢复 ----
    old = time.time() - 120
    os.utime(bkt / "collector.lock", (old, old))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col.incremental_pass(col.channels)
    out = buf.getvalue()
    c.ok(added == 2, "★★ 空锁 2 分钟没动 → 清理后正常拉 2 行", out)
    c.ok(not (bkt / "collector.lock").exists(), "★★ 本轮结束后锁已释放")

    # ---- ③ 无水位 + 桶里有旧数据（对不上）→ 锁内整份重拉，不许自锁 ----
    fake = FakeTransport()
    fake.testid = "migrate"
    fake.uploaded = 5
    fake.detail_rows = 5
    fake.complete = False
    col2 = make_collector(fake)
    col2._wait_upload_complete = lambda ch, tid: True   # 只验锁，不白等上传
    bkt2 = col2.bucket_dir(col2.channels[0], "migrate")
    if bkt2.exists():
        shutil.rmtree(bkt2)
    bkt2.mkdir(parents=True)
    (bkt2 / "detail.csv").write_text("seqid,cap\n1,1\n2,2\n", encoding="utf-8")
    # 故意没有 progress.json → 走"无水位但桶里有数据、对不上 → 整份重拉"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col2.incremental_pass(col2.channels)
    out = buf.getvalue()
    c.eq(added, 0, "★ 迁移分支：整份重拉不计入「新增行数」")
    c.ok("另一个进程" not in out,
         "★★ 持锁调用 collect(_bucket_locked=True) 不会把自己挡在门外", out)
    c.eq(C.Collector._count_rows(bkt2 / "detail.csv"), 5, "★ 整份重拉后明细 5 行")
    prog = json.loads((bkt2 / "progress.json").read_text(encoding="utf-8"))
    c.eq(prog["rows_collected"], 5, "★ 水位按重拉结果写入")
    c.ok(not (bkt2 / "collector.lock").exists(), "★ 外层锁最后被释放")

    # ---- ⑤ dry-run：不取锁、不建目录（空桶目录会被 td_export.scan_buckets 记成失败桶）----
    fake = FakeTransport()
    fake.testid = "dryrun"
    fake.uploaded = 3
    fake.detail_rows = 3
    col3 = make_collector(fake)
    col3.cfg.dry_run = True
    bkt3 = col3.bucket_dir(col3.channels[0], "dryrun")
    if bkt3.exists():
        shutil.rmtree(bkt3)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        added = col3.incremental_pass(col3.channels)
    out = buf.getvalue()
    c.eq(added, 0, "★ dry-run 增量返回 0")
    c.ok(not bkt3.exists(),
         "★★ dry-run 没创建桶目录（不取锁、不落盘 —— 空桶会被导出记成失败桶）", out)
    c.ok("dry-run" in out, "★ 日志说明这是 dry-run", out)


def test_dedupe_rows(c: Checker) -> None:
    """去重判据：保第一份、两份必须逐字段相同、结果严格递增、幂等。"""
    rows = [{"seqid": str(i), "cap": str(i)} for i in range(1, 11)]
    rows += [{"seqid": str(i), "cap": str(i)} for i in range(4, 16)]
    kept, info = C.dedupe_detail_rows(rows)
    c.eq(len(kept), 15, "去重：[1..10]+[4..15] → 保留 15 行")
    c.eq(info["dropped"], 7, "去掉 7 行重复（4..10 各两份）")
    c.eq([r["seqid"] for r in kept], [str(i) for i in range(1, 16)],
         "★★ 保第一份：seqid 1..15，顺序不变")
    c.ok(kept[3] is rows[3], "★★ 保第一份：保留第一次出现的对象")
    c.eq((info["dropped_first"], info["dropped_last"]), (4, 10),
         "重复 seqid 的首末 = 4..10")
    c.eq(len(kept) + info["dropped"], len(rows), "总账：保留 + 删除 = 原行数")
    kept2, info2 = C.dedupe_detail_rows(kept)
    c.eq(info2["dropped"], 0, "幂等：再跑一次不再删")

    bad = [dict(r) for r in rows]
    bad[10]["cap"] = "999"          # 第二份 seqid=4 与第一份不同
    kept3, info3 = C.dedupe_detail_rows(bad)
    c.ok((not info3["ok"]) and kept3 == [], "★★ 两份不相同 → 整体拒绝，一行都不删", str(info3))
    c.eq(set(info3), set(info2), "失败返回与成功返回键集恒定（dropped 三项恒在）")

    bad_id = [{"seqid": "1", "cap": "1"}, {"seqid": "x", "cap": "2"}]
    _, info4 = C.dedupe_detail_rows(bad_id)
    c.ok((not info4["ok"]) and info4["dropped"] == 0
         and info4["dropped_first"] is None and info4["dropped_last"] is None,
         "坏 seqid → 拒绝，dropped 三项为零值", str(info4))

    bad_order = [{"seqid": "5", "cap": "5"}, {"seqid": "3", "cap": "3"}]
    _, info5 = C.dedupe_detail_rows(bad_order)
    c.ok((not info5["ok"]) and info5["dropped"] == 0
         and info5["dropped_first"] is None and info5["dropped_last"] is None,
         "seqid 回跳（非严格递增）→ 拒绝，dropped 三项为零值", str(info5))


def test_finish_pass_invariant(c: Checker) -> None:
    """`finish_pass` 的写序：先刷 steps、再写水位 —— 写完立刻跑不变量必须 ok。

    写反了（先写水位、再覆盖 steps.csv）时，水位里的 `steps_rows` 记的是**旧**工步行数，
    下一轮 `bucket_invariant` 就会"工步行数 ≠ 水位"把整桶停采 —— 从结果上看不出来。
    """
    fake = FakeTransport()
    fake.testid = "fin"
    fake.status = "finish"
    fake.uploaded = 6
    fake.detail_rows = 6
    fake.complete = True
    col = make_collector(fake)
    col._wait_upload_complete = lambda ch, tid: True      # 不等上传，只验写序
    ch = col.channels[0]
    bkt = col.bucket_dir(ch, "fin")
    if bkt.exists():
        shutil.rmtree(bkt)
    bkt.mkdir(parents=True)
    # 桶已满（6 行），但工步层只有 2 行 —— 与 fake 会刷出的 5 行**不同**
    (bkt / "detail.csv").write_text(
        "seqid,cap\n" + "".join(f"{i},{i}\n" for i in range(1, 7)), encoding="utf-8")
    (bkt / "steps.csv").write_text("seqid,cycleid\n1,1\n2,1\n", encoding="utf-8")
    (bkt / "progress.json").write_text(json.dumps(
        {"rows_collected": 6, "last_seqid": 6, "steps_rows": 2}), encoding="utf-8")

    ok = col.finish_pass(ch)
    c.ok(ok is True, "finish_pass：桶已满 → 标记为已结束")
    inv = col.bucket_invariant(bkt)
    c.ok(inv["ok"],
         "★★ finish_pass 之后立刻跑不变量必须 ok（老 steps 行数不同也一样）", str(inv))
    prog = json.loads((bkt / "progress.json").read_text(encoding="utf-8"))
    c.eq(prog["steps_rows"], 5, "★ 水位里的 steps_rows = 新刷的 5 行（不是旧的 2）")
    c.eq(C.Collector._count_rows(bkt / "steps.csv"), 5, "★ steps.csv 被刷成 5 行")
    c.ok(prog.get("finished") is True, "★ 标记 finished=True")
    c.ok(not (bkt / "collector.lock").exists(), "★ 锁已释放")


def test_watch_channels(c: Checker) -> None:
    """不填 --channels 时**只准扫本项目这六颗**。

    钉住的事故（2026-10-03）：手动跑 `--incremental-now` 不带 `--channels`，
    旧默认是「自动发现设备上全部通道」，于是把**别人 58 个通道**的测试数据
    全拉进了 data/live/（255 MB）。别人的测试一概不该碰。
    """
    import collector as COL
    c.ok(COL.WATCH_CHANNELS == "27-188-10-1,27-188-10-2,27-188-10-3,27-188-10-4,"
                               "27-188-10-5,27-188-10-6,27-188-10-7,27-188-10-8",
         "★ 默认通道清单就是本项目 8 路专属通道（10-5 于 2026-11-11 补齐）",
         COL.WATCH_CHANNELS)
    ns = COL.build_parser().parse_args(["--incremental-now"])
    c.ok(getattr(ns, "channels", None) is None,
         "解析后 channels 为空 → 由 WATCH_CHANNELS 兜底（不是「全部通道」）")
    raw = ns.channels or COL.WATCH_CHANNELS
    c.ok([x.strip() for x in raw.split(",") if x.strip()] == COL.WATCH_CHANNELS.split(","),
         "★ 实际生效的通道 = 六颗（1/2/3 + 6/7/8）")


def test_collect_atomic_rewrite(c: Checker) -> None:
    """整份重拉（force=True）的落盘必须是「临时文件 → os.replace」。

    钉住的事故：`collect()` 原来直接 `write_rows` 覆盖 steps.csv / detail.csv，
    崩在中间会留下**半份明细**，而桶目录和水位仍指向这一轮 —— 从结果上看不出来。
    本组用例同时给出反证：把 detail 改回直接覆盖，第二条（原文件字节不变）必须红。
    """
    import contextlib
    import io

    fake = FakeTransport()
    fake.testid = "atomic"
    fake.status = "finish"
    fake.uploaded = 30
    fake.detail_rows = 30
    fake.complete = True
    col = make_collector(fake)
    col._wait_upload_complete = lambda ch, tid: True      # 只验落盘，不白等上传
    ch = col.channels[0]
    bkt = col.bucket_dir(ch, "atomic")
    if bkt.exists():
        shutil.rmtree(bkt)
    bkt.mkdir(parents=True)
    # 先放一份「旧桶」：整份重拉必须把它整体替换掉
    (bkt / "detail.csv").write_text("seqid,cap\n1,1\n2,2\n", encoding="utf-8")
    (bkt / "steps.csv").write_text("seqid,cycleid\n9,9\n", encoding="utf-8")

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok = col.collect(ch, force=True)
    out = buf.getvalue()
    c.ok(ok is True, "整份重拉返回 True", out)
    c.eq(C.Collector._count_rows(bkt / "detail.csv"), fake.detail_rows,
         "★ 重拉后明细 = 设备那份（30 行，旧 2 行被整体替换）")
    c.eq(C.Collector._count_rows(bkt / "steps.csv"), 5,
         "★ 重拉后工步层 = 设备那份（5 行）")
    c.ok((bkt / "detail.csv").read_text(encoding="utf-8-sig").startswith("seqid"),
         "★ 明细带表头（与 write_rows 的格式一致）")
    leftover = sorted(p.name for p in bkt.iterdir() if p.name.endswith(".tmp"))
    c.eq(leftover, [], "★★ 正常重拉后桶里没有 *.tmp 残留")

    # ---- 失败路径：写 detail 的临时文件时崩 —— 原 detail.csv 一个字节都不许动 ----
    original = b"seqid,cap\n7,777\n8,888\n"
    (bkt / "detail.csv").write_bytes(original)
    before = (bkt / "detail.csv").read_bytes()
    real_write = C.write_rows

    def boom(rows, path, fmt="csv"):
        """只让 detail.csv 那次抛；且先把「半份」真写出去，模拟写到一半崩掉。

        只按键名判断（detail.csv / detail.csv.<pid>.tmp），steps 走真实写入。
        """
        name = Path(path).name
        if name.startswith("detail.csv"):
            real_write(rows, path, fmt)
            raise OSError("模拟：写 detail 临时文件时失败")
        real_write(rows, path, fmt)

    raised = None
    C.write_rows = boom
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            col.collect(ch, force=True)
    except OSError as exc:
        raised = exc
    finally:
        C.write_rows = real_write
    c.ok(raised is not None, "★★ 落盘失败时异常向上抛（不静默吞掉）", repr(raised))
    after = (bkt / "detail.csv").read_bytes()
    c.ok(after == before,
         "★★ 抛异常后原 detail.csv 字节与调用前完全相同（半份只留在 .tmp 里）",
         f"{len(before)} → {len(after)} 字节")
    c.ok(after == original, "★ 原 detail.csv 仍是调用前那份内容（没被写坏的半份顶替）")


def test_live_snapshot(c: Checker) -> None:
    """四通道看板：采集器写快照，页面读快照 —— 采集器仍是唯一 502 客户端。"""
    fake = FakeTransport()
    col = make_collector(fake)
    c.ok(col.live_pass(), "live_pass 成功写出一份快照")
    path = OUT / G.LIVE_REL
    c.ok(path.is_file(), "★ data/grid_live.json 已落盘")
    payload = json.loads(path.read_text(encoding="utf-8"))
    c.eq(payload["source"], "collector", "快照标明来源是采集器")
    rows = {row["channel"]: row for row in payload["channels"]}
    c.eq(len(rows), 8, "★ 快照固定包含八个通道")
    ch = rows["27-188-10-2"]
    c.eq(ch["status"], "running", "设备 working → 页面 running")
    c.eq(ch["deviceStatus"], "working", "保留设备原始状态")
    c.eq(ch["testId"], TESTID, "测试号来自 inquiredf")
    c.eq(ch["volt"], 1.5, "电压来自 inquire")
    c.eq(ch["curr"], 0.0, "电流来自 inquire（0 → 0.0，不当成缺失）")
    c.eq(ch["cycleId"], "55", "圈号来自 inquire")
    c.eq(ch["stepType"], "rest", "工步类型来自 inquire")
    c.eq(ch["stepTimeS"], 143.9, "★ 工步时间来自 inquire.relativetime（秒）")
    c.eq(ch["barcode"], BARCODE, "条码来自 inquire")
    c.ok(bool(ch["updateAt"]), "带采集器读取时刻")
    missing = rows["27-188-10-1"]
    c.eq(missing["status"], "warn", "★ 缺实时值的通道不冒充正常")
    c.ok("实时数据暂不可读" in (missing["message"] or ""),
         "缺实时值时写明原因（不填模拟值）", str(missing.get("message")))
    fresh = G.read_snapshots(OUT)
    c.ok(len(fresh) == 8 and not any(row["stale"] for row in fresh),
         "刚写的快照不算过期")
    old = (datetime.now().astimezone() - timedelta(seconds=120)).isoformat(timespec="seconds")
    G.write_snapshot(OUT, list(rows.values()), updated_at=old)
    stale = G.read_snapshots(OUT)
    c.ok(len(stale) == 8 and all(row["stale"] and row["status"] == "offline"
                                      for row in stale),
         "★★ 超过 30 秒的快照一律按离线处理")
    c.ok("过期" in (stale[0]["message"] or ""), "过期时写明采集器最近一次读取时间",
         str(stale[0].get("message")))
    absent = G.read_snapshots(OUT / "no_snapshot_here")
    c.ok(len(absent) == 8 and all(row["stale"] and row["status"] == "offline"
                                       for row in absent),
         "★ 没有快照文件时也按离线/过期（不冒充“连接正常”）")
    G.write_snapshot(OUT, list(rows.values()))


def test_live_snapshot_failure(c: Checker) -> None:
    """★ 2026-10-23 真机：长连接半死后每条命令回空包，别写成“新鲜但全空”的快照。"""
    fake = FakeTransport()
    col = make_collector(fake)
    path = OUT / G.LIVE_REL
    c.ok(col.live_pass(), "先写一份正常快照")
    good = path.read_bytes()
    fake.empty_status = True
    c.ok(not col.live_pass(), "空状态轮次不写快照")
    c.ok(path.read_bytes() == good, "★★ 空状态不覆盖上一份好快照")
    c.ok(col.client is not None, "第一轮只记异常，不立刻断开")
    c.ok(not col.live_pass(), "连续第二轮仍是空状态")
    c.ok(col.client is None, "★★ 连续两轮异常 → 主动断开重连")

    fake2 = FakeTransport()
    col2 = make_collector(fake2)
    c.ok(col2.live_pass(), "另一个连接先写正常快照")
    good2 = path.read_bytes()
    fake2.empty_inquire = True
    c.ok(not col2.live_pass(), "实时值全空也不写快照")
    c.ok(path.read_bytes() == good2, "★★ 实时值全空不覆盖上一份好快照")

    fake3 = FakeTransport()
    fake3.empty_status = True
    col3 = make_collector(fake3)
    raised = None
    try:
        col3.poll_once()
    except Exception as exc:      # noqa: BLE001
        raised = exc
    c.ok(isinstance(raised, NewareError),
         "★★ poll_once 空状态报通讯异常（交给主循环重连）", repr(raised))


def test_yield_and_pending(c: Checker) -> None:
    """2026-11-22：大下载分片让位 + 结束收尾非阻塞（暂停后平台不再整段卡住）。"""
    # ---- A. 分片：一批一 tick，批次之间 live 能读状态 ----
    fake = FakeTransport()
    fake.status = "working"
    fake.testid = "777"
    fake.complete = False
    fake.uploaded = 2500
    fake.detail_rows = 2500
    col = make_collector(fake)
    col.last_status = {"27-188-10-2": "working"}
    bkt = col.bucket_dir(col.channels[0], "777")
    if bkt.exists():
        shutil.rmtree(bkt)
    cu = col._catchup_begin(col.channels[0])
    c.ok(cu is not None, "分片任务已建立（2500 行待补）")
    if cu is None:
        return
    before = len(fake.calls)
    state = col._catchup_step(cu, budget_s=0.0)
    c.eq(state, "more", "★ 单次 tick 只搬一批（2500 行 → 还有剩余）")
    downloads = [x for x in fake.calls[before:] if x == "download"]
    c.eq(len(downloads), 1, "★ 单次 tick 只发一条 download（旧版一口气发 3 条）")
    col.live_pass()
    c.ok("getchlstatus" in fake.calls[before:],
         "★★ 批次之间快照仍能读状态（让位生效）")
    ticks = 0
    while col._catchup_step(cu, budget_s=0.0) != "done":
        ticks += 1
        if ticks > 10:
            break
    c.eq(cu.added, 2500, "分片搬完后新增 2500 行")
    prog = json.loads((bkt / "progress.json").read_text(encoding="utf-8-sig"))
    c.eq(prog["rows_collected"], 2500, "水位随之更新")

    # ---- B. 结束收尾非阻塞：等上传期间不落盘，但 live 照跑 ----
    fake2 = FakeTransport()
    fake2.status = "finish"
    fake2.testid = "778"
    fake2.complete = False
    fake2.uploaded = 1200
    fake2.detail_rows = 30
    col2 = make_collector(fake2)
    col2._wait_upload_complete = lambda ch, tid: True   # 兜底 collect 不白等
    col2.last_status = {"27-188-10-2": "working"}
    n = col2.poll_once(defer_finish=True)
    c.eq(n, 0, "defer_finish：不再同步补采")
    c.ok("27-188-10-2" in col2._pending_finish, "★ 结束待办已登记")
    before2 = len(fake2.calls)
    col2.finish_tick()
    col2.live_pass()
    c.ok("getchlstatus" in fake2.calls[before2:],
         "★★ 等上传期间快照仍能读状态（旧版这里会卡最长 900s）")
    bkt2 = col2.bucket_dir(col2.channels[0], "778")
    c.ok(not (bkt2 / "detail.csv").exists()
         or C.Collector._count_rows(bkt2 / "detail.csv") == 0,
         "★ 上传未完成时不落盘")
    fake2.complete = True
    for _ in range(12):
        pf = col2._pending_finish.get("27-188-10-2")
        if pf is not None:
            pf.next_probe = 0.0
        col2.finish_tick()
        if not col2._pending_finish:
            break
    c.ok(not col2._pending_finish, "上传完成后待办收尾（不需要第二次手动触发）")
    c.ok((bkt2 / "progress.json").exists(), "收尾后水位已写")


def test_status_segment_first(c: Checker) -> None:
    """状态段先落盘：实时值全空时，状态与 statusAt 仍要写出去（数值不冒充）。"""
    path = OUT / G.LIVE_REL
    if path.exists():
        path.unlink()
    fake = FakeTransport()
    fake.empty_inquire = True
    col = make_collector(fake)
    c.ok(not col.live_pass(), "实时值全空 → 整份快照判失败（不冒充）")
    c.ok(path.exists(), "★ 但状态段已经先落盘（不等慢数值）")
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = {row["channel"]: row for row in payload["channels"]}
    row = rows["27-188-10-2"]
    c.ok(bool(row.get("statusAt")), "★ 状态段带 statusAt（状态的新鲜度单独记）")
    c.eq(row.get("valuesAt"), None, "★ 数值没有假装新鲜（valuesAt 仍为空）")
    c.ok(row.get("status") in ("running", "warn"),
         "状态段如实反映设备状态", str(row.get("status")))


def test_control_pass(c: Checker) -> None:
    """低风险控制：collector 用现有连接执行队列；未使能/非法/过期全部拒绝。"""
    def with_control(enabled: bool):
        old_enable, old_audit = CQ.ENABLE_FILE, CQ.AUDIT_LOG
        enable = OUT / "_control_enabled"
        audit = OUT / "_control.log"
        CQ.ENABLE_FILE, CQ.AUDIT_LOG = enable, audit
        if enabled:
            enable.touch()
        elif enable.exists():
            enable.unlink()
        return old_enable, old_audit

    def restore(old_enable, old_audit):
        CQ.ENABLE_FILE, CQ.AUDIT_LOG = old_enable, old_audit
        qdir = OUT / CQ.REQUEST_DIR
        if qdir.exists():
            shutil.rmtree(qdir)
        rdir = OUT / CQ.RESULT_DIR
        if rdir.exists():
            shutil.rmtree(rdir)

    # ① 正常执行：点灯
    old_enable, old_audit = with_control(True)
    try:
        fake = FakeTransport()
        col = make_collector(fake)
        req = CQ.submit(OUT, {"channel": "27-188-10-6", "action": "light_on",
                              "confirm": True, "confirmChannel": "27-188-10-6"},
                        client="127.0.0.9")
        c.eq(col.control_pass(), 1, "control_pass 消费了 1 条请求")
        result = CQ.read_result(OUT, req["id"])
        c.ok(result and result["state"] == "done" and result["ok"] is True,
             "★ 点灯请求得到设备确认", str(result))
        c.ok("light" in fake.calls, "用的是现有 NewareClient.light()",
             str(fake.calls[-3:]))
        c.ok(not (OUT / CQ.REQUEST_DIR / f"{req['id']}.json").exists(),
             "执行后请求文件被删掉")
    finally:
        restore(old_enable, old_audit)

    # ② 执行端未使能：请求被拒绝，不碰设备
    old_enable, old_audit = with_control(True)
    fake = FakeTransport()
    col = make_collector(fake)
    req = CQ.submit(OUT, {"channel": "27-188-10-7", "action": "clearflag",
                          "confirm": True, "confirmChannel": "27-188-10-7"})
    with_control(False)
    try:
        c.eq(col.control_pass(), 1, "未使能轮也处理了队列（写拒绝结果）")
        result = CQ.read_result(OUT, req["id"])
        c.ok(result and result["state"] == "refused"
             and "未使能" in str(result.get("error")),
             "★ 执行端未使能会拒绝", str(result))
        c.ok("clearflag" not in fake.calls, "未使能时不发设备命令")
    finally:
        restore(old_enable, old_audit)

    # ③ 请求过期：不执行
    old_enable, old_audit = with_control(True)
    try:
        fake = FakeTransport()
        col = make_collector(fake)
        req = CQ.submit(OUT, {"channel": "27-188-10-8", "action": "resetalarm",
                              "confirm": True, "confirmChannel": "27-188-10-8"})
        p = OUT / CQ.REQUEST_DIR / f"{req['id']}.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["created_at"] = (datetime.now().astimezone()
                              - timedelta(seconds=120)).isoformat(timespec="seconds")
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        col.control_pass()
        result = CQ.read_result(OUT, req["id"])
        c.ok(result and result["state"] == "expired",
             "★ 60 秒未执行的请求会过期", str(result))
        c.ok("resetalarm" not in fake.calls, "过期请求不碰设备")
    finally:
        restore(old_enable, old_audit)

    # ④ 执行端重验通道：console 侧被篡改的请求拒绝
    old_enable, old_audit = with_control(True)
    try:
        fake = FakeTransport()
        col = make_collector(fake)
        req = CQ.submit(OUT, {"channel": "27-188-10-6", "action": "light_off",
                              "confirm": True, "confirmChannel": "27-188-10-6"})
        p = OUT / CQ.REQUEST_DIR / f"{req['id']}.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        data["channel"] = "27-188-10-9"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        col.control_pass()
        result = CQ.read_result(OUT, req["id"])
        c.ok(result and result["state"] == "refused",
             "★ collector 重验白名单，不信任 console 写的文件", str(result))
        c.ok("light" not in fake.calls, "非法通道不发设备命令")
    finally:
        restore(old_enable, old_audit)


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)
    c = Checker()

    fake = FakeTransport()
    col = make_collector(fake)

    print(BAR)
    print("① 测试进行中：应该记下测试号，不采集")
    print(BAR)
    n = col.poll_once()
    c.ok(n == 0, "没结束就不采集")
    c.ok(col.running_testid.get("27-188-10-2") == TESTID,
         f"记下了进行中的测试号（{col.running_testid}）")
    c.ok(col.status_path.exists(), "心跳文件已写")

    print()
    print(BAR)
    print("② 测试结束：应该自动采集")
    print(BAR)
    fake.status = "finish"
    n = col.poll_once()
    c.ok(n == 1, "采集了 1 份数据集", f"实际 {n}")

    ddir = OUT / "channel=27-188-10-2" / f"testid={TESTID}"
    c.ok((ddir / "steps.csv").exists(), "工步层已落盘")
    c.ok((ddir / "detail.csv").exists(), "明细已落盘")

    recs = col.manifest.load_all()
    c.ok(len(recs) == 1, "manifest 有 1 条记录")
    if recs:
        r = recs[0]
        c.ok(r["barcode"] == BARCODE, f"记录了条码（{r['barcode']}）")
        c.ok(r["testid"] == TESTID, "记录了测试号")
        c.ok(r["upload_complete"] is True, "记录了上传完整性")
        c.ok(r["step_count"] == 5, f"工步数正确（{r['step_count']}）")
        c.ok(r["detail_count"] == 30, f"明细行数正确（{r['detail_count']}）")
        c.ok(r["soh"].get("available") is True, "算了 SOH 指标")
        c.ok("retention_curve" in r["soh"],
             "逐圈衰减曲线保留在 manifest 里（SOH 报告的趋势分析要用它）")
        c.ok("collected_at" in r and "parser_version" in r, "元数据字段齐全")

    hb = json.loads(col.status_path.read_text(encoding="utf-8"))
    c.ok(hb["collected_datasets"] == 1, "心跳里数据集数正确")
    c.ok("updated_at" in hb, "心跳有时间戳")

    print()
    print(BAR)
    print("③ 幂等：再跑一轮不应重复采集")
    print(BAR)
    n = col.poll_once()
    c.ok(n == 0, "不重复采集")
    c.ok(len(col.manifest.load_all()) == 1, "manifest 仍只有 1 条")

    print()
    print(BAR)
    print("④ 通道被复用：应报警")
    print(BAR)
    fake.testid = "999"          # 模拟通道被下一次测试占用了
    fake.status = "working"
    col.last_status = {"27-188-10-2": "finish"}
    n = col.poll_once()
    c.ok(col.running_testid.get("27-188-10-2") == "999",
         "识别出新测试 999 开始占用通道")
    c.ok(n == 0, "working 状态不采集")

    print()
    print(BAR)
    print("⑤ 重启后恢复：从 manifest 读回已采记录")
    print(BAR)
    col2 = make_collector(fake)
    col2.collected = col2.manifest.collected_keys()
    c.ok(f"{'27-188-10-2'}|{TESTID}" in col2.collected, "重启后仍知道已采过")

    print()
    print(BAR)
    print("⑥ 已采过的测试：应当立即跳过，不能先白等 settle 时间")
    print(BAR)
    import time as _t
    fake2 = FakeTransport()
    fake2.status = "finish"
    col3 = make_collector(fake2, settle=8.0)
    col3.collected = {f"27-188-10-2|{TESTID}"}      # 假装已经采过
    t0 = _t.monotonic()
    got = col3.collect(C.parse_channel("27-188-10-2"))
    dt = _t.monotonic() - t0
    c.ok(got is False, "返回 False（跳过了）")
    c.ok(dt < 3.0, f"耗时 {dt:.1f}s < 3s（没白等 8s 的 settle）")

    print()
    print(BAR)
    print("⑦ 每日增量读取（live 区）—— 不等测试结束也能拿数据")
    print(BAR)
    test_incremental(c)

    print()
    print(BAR)
    print("⑧ 桶的不变量（文件与水位必须是同一件事）")
    print(BAR)
    test_bucket_invariant(c)

    print()
    print(BAR)
    print("⑨ 空明细兜底（设备有条数、明细一行没拿到 → 拒绝落盘）")
    print(BAR)
    test_collect_empty_detail(c)

    print()
    print(BAR)
    print("⑩ 桶级互斥（服务与 --incremental-now 不许同时写同一个桶）")
    print(BAR)
    test_bucket_lock(c)

    print()
    print(BAR)
    print("⑪ finish_pass 写序（先刷 steps 再写水位 —— 写完不变量必须 ok）")
    print(BAR)
    test_finish_pass_invariant(c)

    print()
    print(BAR)
    print("⑪ 去重判据（保第一份 / 两份逐字段相同 / 严格递增 / 幂等）")
    print(BAR)
    test_dedupe_rows(c)

    print()
    print(BAR)
    print("⑫ 整份重拉的落盘（临时文件 → 原子替换，崩了不许留半份）")
    print(BAR)
    test_collect_atomic_rewrite(c)

    print()
    print(BAR)
    print("⑬ 四通道看板快照（采集器写、页面读；缺值不冒充、过期按离线）")
    print(BAR)
    test_live_snapshot(c)

    print()
    print(BAR)
    print("⑭ 快照异常自愈（空回包不覆盖好快照；连续两轮断开重连）")
    print(BAR)
    test_live_snapshot_failure(c)

    print()
    print(BAR)
    print("⑮ 低风险控制队列（collector 用唯一连接执行）")
    print(BAR)
    test_control_pass(c)

    print()
    print(BAR)
    print("⑯ 分片让位与结束待办（大下载不再占住快照/控制）")
    print(BAR)
    test_yield_and_pending(c)

    print()
    print(BAR)
    print("⑰ 状态段先落盘（慢数值不拖状态变化）")
    print(BAR)
    test_status_segment_first(c)

    print()
    print(BAR)
    print("⑱ 追加表头守卫（既有表头权威 / 新列拒绝 / 缺列补空 / 0 字节补表头 / 坏表头拒绝）")
    print(BAR)
    test_append_header_guard(c)

    print()
    print(BAR)
    print("验证：")
    test_watch_channels(c)
    rc = c.report()

    print()
    print("--- 落盘结构 ---")
    for p in sorted(OUT.rglob("*")):
        if p.is_file():
            print(f"  {p.relative_to(OUT)}  ({p.stat().st_size:,} 字节)")

    print()
    print("--- manifest.jsonl ---")
    print(OUT.joinpath("manifest.jsonl").read_text(encoding="utf-8").strip()[:400])

    print()
    print("--- status.json ---")
    print(OUT.joinpath("status.json").read_text(encoding="utf-8")[:300])

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
