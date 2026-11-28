#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BatteryLab 数据控制台 —— 给非技术研究员用的网页界面。

设计原则：

1. **零依赖** —— 盒子外网不通，装不了 pip 包，所以只用 Python 标准库。
2. **只读优先** —— 界面只读数据、展示结果。唯一的"动作"是刷新共享数据，
   它只调用 make_share.py（读 data/ 写共享目录），**完全不碰测试机**。
   故意不提供 启动/停止测试 的按钮：那属于设备控制，风险不对等。
3. **单文件** —— 拷到盒子上就能跑。

用法：

    python3 console.py                                  # 默认 ./data，端口 8090
    python3 console.py --data-dir ~/batterylab/data \\
                       --share-dir /home/admin/jerry/batterylab-data
    python3 console.py --host 0.0.0.0                   # 让同网段的人也能看

然后在浏览器打开 http://<盒子IP>:8090
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import json
import mimetypes
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import paths
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, unquote, urlparse

from figures import (MASS_G, ce_never_healthy, cycles_of, load_steps,
                     sp_implausible)
from make_share import first_cycle_outlier_ratio
from neware_client import STEPTYPE_NAMES
import grid_live
import control_queue
import startstop_queue
from probe import soh_preview, bucket_finished, RETENTION_BASELINE_CYCLE   # 口径都出自 probe
import agent_client
import agent_health       # 助手健康检查（只读；页面上的「助手正常/异常」用它）
import chat_sessions      # 会话落盘（底座不提供列会话接口，历史必须平台自己存）
import mcp_actions
import mcp_auth          # /mcp 的可选共享 token（没有 token 文件时 = 完全开放，旧行为）
import ui_ai
from ui import layout as ui_layout
import ui_analysis       # 数据分析工作台（正式页 /neware/analysis，套 v2 外壳）
import ui_start          # 启动实验任务页（/neware/grid/start，v2 外壳）
VERSION = "1.0"
UI_PREVIEW_ENABLED = False
DEFAULT_PORT = 8090
DEFAULT_DATA_DIR = str(paths.DATA_DIR)
STEPS_PREVIEW_ROWS = 12
CHAT_BODY_LIMIT = 64 * 1024    # 会话接口的 POST 体上限（64KB）

# ECharts 静态库（Apache 2.0）。**不是装包** —— 就是一个本地文件，
# 由本控制台作为静态资源提供，所以打开页面的人不需要外网。
ECHARTS_FILE = paths.ASSETS_DIR / "echarts.min.js"
ECHARTS_ROUTE = "/assets/echarts.min.js"

# 东华 SPA 的静态资源；平台用同源代理提供，避免 HTTPS 页面嵌入 HTTP 8095
# 被浏览器当混合内容拦掉。路径和 ~/batterylab/donghua_report/ 部署结构一致。
DH_STATIC_DIR = paths.DONGHUA_DIR / "app" / "static"
DH_WORK_PREFIX = "/donghua/workbench"
DH_API_PREFIX = DH_WORK_PREFIX + "/api/"
DH_STATIC_PREFIX = DH_WORK_PREFIX + "/static/"

# 指标里我们希望优先展示的几项（顺序即展示顺序）
KEY_METRICS = [
    ("cycle_count", "循环数", ""),
    ("capacity_retention_pct", "容量保持率", " %"),
    ("coulomb_efficiency_last_pct", "库仑效率（末圈）", " %"),
    ("energy_efficiency_last_pct", "能量效率（末圈）", " %"),
    ("dcir_growth_pct", "DCIR 增长率", " %"),
]


# ---------------------------------------------------------------------------
# 读数据
# ---------------------------------------------------------------------------

def load_manifest(root: Path) -> list[dict]:
    """读 manifest.jsonl。坏行跳过，不要让一行脏数据把整个界面搞崩。

    ★ 2026-10-09：**按 key 去重、最后一行算数**。
    水桶模型下同一轮测试会被记多次（第一次加水记一笔、结束时再记一笔更新）；
    不去重的话，数据集列表里会出现几十行重复（用户实测看到一大堆）。
    """
    p = root / "manifest.jsonl"
    if not p.exists():
        return []
    latest: dict[str, dict] = {}
    order: list[str] = []
    for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            k = rec.get("key") or f"#{len(order)}"
            if k not in latest:
                order.append(k)
            latest[k] = rec
    return [latest[k] for k in order]


def load_status(root: Path) -> dict:
    p = root / "status.json"
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except json.JSONDecodeError:
        return {}
    return d if isinstance(d, dict) else {}


def human_size(p: Path) -> str:
    if not p.exists():
        return "—"
    n = float(p.stat().st_size)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return "—"


def find_dataset_dirs(root: Path, rec: dict) -> Path | None:
    """定位某个数据集目录。

    manifest 里的 dir 可能是绝对路径、也可能带/不带数据目录前缀，
    三种都试一遍 —— 换台机器部署就不至于找不到。
    """
    raw = Path(str(rec.get("dir") or ""))
    cands = [raw] if raw.is_absolute() else [root / raw, raw]
    chan, tid = str(rec.get("channel", "")), str(rec.get("testid", ""))
    if chan and tid:
        cands.append(root / f"channel={chan}" / f"testid={tid}")
    for c in cands:
        if c and c.is_dir():
            return c
    return None


def steps_preview(ddir: Path, n: int = STEPS_PREVIEW_ROWS) -> list[dict]:
    """工步层前 n 条（读成 dict，好按字段取名）。"""
    p = ddir / "steps.csv"
    if not p.exists():
        return []
    import csv as _csv
    try:
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            out = []
            for i, row in enumerate(_csv.DictReader(f)):
                if i >= n:
                    break
                out.append(dict(row))
            return out
    except (OSError, UnicodeDecodeError):
        return []


def human_qty(v, base: str, sign: bool = False) -> str:
    """把协议原始值换成人读得懂的单位。

    协议原始单位是 **A / Ah / Wh**（协议文档写的就是这个），
    ×1000 才是 mA/mAh/mWh。这里按量级自动挑：0.000284 A → 284 µA。
    """
    try:
        x0 = float(v)
    except (TypeError, ValueError):
        return "—"
    if x0 == 0:
        return "0"
    a = abs(x0)
    for prefix, mul in (("m", 1e3), ("µ", 1e6), ("n", 1e9)):
        x = a * mul
        if x >= 1:
            sgn = ("+" if x0 > 0 else "−") if sign else ""
            return f"{sgn}{x:.4g} {prefix}{base}"
    return f"{a * 1e12:.3g} p{base}"


def human_dur(ms) -> str:
    """毫秒 → 人读得懂的时长。"""
    try:
        sec = int(float(ms) / 1000)
    except (TypeError, ValueError):
        return "—"
    if sec >= 3600:
        return f"{sec // 3600} 时 {sec % 3600 // 60} 分"
    if sec >= 60:
        return f"{sec // 60} 分 {sec % 60} 秒"
    return f"{sec} 秒"


def resolve_soh(root: Path, rec: dict) -> dict:
    """算这个数据集的 SOH 指标 —— **优先用 steps.csv 现算**。

    为什么不信 manifest 里缓存的 `soh`：那是**采集那一刻**按当时的代码算的。
    口径改过之后（比如分圈逻辑、单位换算），缓存值就过期了 ——
    照抄会让页面显示的数字和当前代码不一致。

    （make_share.py 已经踩过这个坑并改成现算；这里必须保持一致，
      否则同一个数据集在共享目录里显示 576、在控制台显示 575。）
    """
    ddir = find_dataset_dirs(root, rec)
    if ddir:
        sp = ddir / "steps.csv"
        if sp.exists():
            try:
                rows = load_steps(sp)
                if rows:
                    fresh = soh_preview(rows, finished=bucket_finished(ddir))
                    if fresh.get("available"):
                        return fresh
            except (OSError, ValueError):
                pass       # 同上：只吞坏数据，程序写错要炸出来（别悄悄用缓存值）

    return rec.get("soh") or {}


def latest_dataset(root: Path, short: str) -> Path | None:
    """该通道**当前**那个数据集目录。

    ★ 为什么不能"取 manifest 里第一条匹配该通道的"：一个通道历史上跑过很多次测试
      （盒子上 10-1 就有 testid 247 / 263 / 282 三个），第一条是**最老**的那个 ——
      拿它当现状会显示过期数字。2026-10-15 真机实测踩到：新界面上 10-1 显示
      "1 圈 / 0.0009 mAh / 首效 57%"，而当前那份是 92 圈、0.5977 mAh、首效 89.45。
    ★ 规则必须与 `report_pack.load_cell()` 一致（那边也是 live → 正式、同目录取 tids[-1]）——
      否则同一颗电芯会在页面上和报告里有两个说法，而这**从结果上看不出来**。
    """
    full = next((str(r.get("channel") or "") for r in load_manifest(root)
                 if short_channel(str(r.get("channel") or "")) == short), "")
    if not full:
        return None
    for base in (root / "live", root):
        d = base / f"channel={full}"
        if not d.is_dir():
            continue
        tids = sorted(int(x.name.split("=")[1]) for x in d.glob("testid=*")
                      if x.name.split("=")[1].isdigit())
        if tids:
            return d / f"testid={tids[-1]}"
    return None


def channel_soh(root: Path, short: str) -> dict:
    """该通道**当前**数据集的 SOH —— 用 steps.csv **现算**（`probe.soh_preview`），不读缓存值。"""
    d = latest_dataset(root, short)
    sp = (d / "steps.csv") if d else None
    if not sp or not sp.exists():
        return {}
    try:
        rows = load_steps(sp)
        # ★ 进行中的末圈必须剔除（数据还在写）—— 与报告同一口径
        fresh = soh_preview(rows, finished=bucket_finished(d)) if rows else {}
    except (OSError, ValueError):
        return {}          # 数据文件坏了 → 当"没有数据"（页面不崩）
    # ★ 只吞"数据坏了"这一类。**程序写错（NameError/TypeError…）必须炸出来** ——
    #   2026-10-16 实测：新加的 bucket_finished 忘了 import Path，就是这个 `except Exception`
    #   把它吞了、悄悄退回缓存值，页面上显示的是过期数字（"从结果上看不出来"的典型）。
    return fresh if fresh.get("available") else {}


def retention_caveat(soh: dict) -> float | None:
    """首圈是化成（预充）循环时，返回「首圈 ÷ 后续圈中位数」的倍数，否则 None。

    为什么要在网页上显式标出来：这种错**从数字上看不出来**。第 1 圈是化成
    循环时容量比后续大 3~10 倍，而「容量保持率 = 末圈 ÷ 首圈」拿第 1 圈当基准，
    于是算出 17%（实测）—— 曲线从第 2 圈起其实是平的，但读者会以为电池报废了。

    判据**直接复用 make_share 里的那一份**，不在这里重写：
    同一个数据集在共享目录里标了 ⚠️、在控制台上却没标，比不标更糟。
    （基准该用第 1 圈还是第一个正常循环 —— 这是待定问题，要问王涛老师/协会。）
    """
    return first_cycle_outlier_ratio(soh.get("retention_curve") or [])


def latest_status_age(status: dict) -> tuple[str, str]:
    """心跳时间距今多久，以及该用什么颜色。"""
    ts = status.get("updated_at")
    if not ts:
        return "未知", "warn"
    try:
        t = datetime.fromisoformat(str(ts))
    except ValueError:
        return str(ts), "warn"
    # 兼容带时区的 ISO（+08:00）：不能拿 aware 和 naive 直接相减。
    now = datetime.now(t.tzinfo) if t.tzinfo else datetime.now()
    secs = (now - t).total_seconds()
    if secs < 0:
        secs = 0
    if secs < 120:
        return f"{int(secs)} 秒前", "ok"
    if secs < 900:
        return f"{int(secs // 60)} 分钟前", "warn"
    return f"{secs / 3600:.1f} 小时前（服务可能已停）", "bad"


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------

CSS = """
/* 配色取自河海大学校徽本身（#0D71AD，由 assets/生成校徽.py 取样得到）。
   背景不做纯色：一层极淡的蓝→白渐变，加一枚固定的校徽水印。
   水印只在留白处透出来 —— 卡片和表格都是实底，数字照旧好读。 */
:root { --bg:#f7f9fc; --panel:#ffffff; --fg:#1b2430; --mut:#6b7686; --line:#e3e9f0;
        --ok:#1a7f37; --warn:#9a6700; --bad:#b42318;
        --accent:#0d71ad; --tint:#eaf3fa;
        --seal:url("__SEAL__"); }
@media (prefers-color-scheme: dark) {
  :root { --bg:#11161d; --panel:#171e27; --fg:#eef2f7; --mut:#9aa7b6; --line:#28323e;
          --ok:#3fb950; --warn:#d29922; --bad:#f85149;
          --accent:#6cb6e0; --tint:#16222e; } }
* { box-sizing:border-box; }
body { margin:0; padding:0 24px 40px; background:var(--bg); color:var(--fg);
       font:15px/1.65 ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
       background-image:linear-gradient(180deg,var(--tint) 0,transparent 460px); }
/* 校徽水印：固定居中、纯装饰、不挡交互（pointer-events:none） */
.wm { position:fixed; inset:0; z-index:0; pointer-events:none; opacity:.055;
      background:var(--seal) center/620px no-repeat; }
@media (prefers-color-scheme: dark) {
  .wm { opacity:.10; filter:brightness(1.75) saturate(.85); } }
.wrap { position:relative; z-index:1; max-width:1080px; margin:0 auto; }
/* 页头品牌行：校徽 + 标题 */
.brand { display:flex; align-items:center; gap:15px; padding:26px 0 10px; }
.brand .seal { flex:0 0 auto; width:58px; height:58px; border-radius:10px;
               background:var(--seal) center/contain no-repeat; }
@media (prefers-color-scheme: dark) {
  .brand .seal { filter:brightness(1.6) saturate(.85); } }
.brand h1 { margin:0; }
.brand .sub { margin:2px 0 0; }
h1 { font-size:23px; margin:0 0 2px; letter-spacing:.01em; }
h2 { font-size:17px; margin:34px 0 12px; padding-left:11px;
     border-left:4px solid var(--accent); line-height:1.3; }
.sub { color:var(--mut); font-size:13px; margin:0 0 4px; }
.banner { background:var(--line); border-radius:8px; padding:10px 14px;
          font-size:13px; color:var(--mut); margin-bottom:18px; }
/* 数据口径警告 —— 要比普通 banner 显眼，因为它标的是"这个数字别直接用"。
   文字用正常前景色（黄色正文对比度不够），靠左边框和底色提示。 */
.banner.warn { background:color-mix(in srgb, var(--warn) 12%, transparent);
               border-left:4px solid var(--warn); color:var(--fg);
               line-height:1.75; }
.banner.warn b { color:var(--warn); }
.cards { display:flex; flex-wrap:wrap; gap:12px; }
.card { flex:1 1 150px; background:var(--panel); border:1px solid var(--line);
        border-radius:12px; padding:14px 16px; box-shadow:0 1px 2px rgba(16,32,56,.05); }
.card .k { font-size:12px; color:var(--mut); letter-spacing:.04em; }
.card .v { font-size:24px; font-weight:600; margin-top:4px; }
.panel { border:1px solid var(--line); border-radius:12px; padding:16px;
         background:var(--panel); box-shadow:0 1px 2px rgba(16,32,56,.05); }
.ok{color:var(--ok)} .warn{color:var(--warn)} .bad{color:var(--bad)}
table { width:100%; border-collapse:collapse; font-size:14px; }
th,td { text-align:left; padding:9px 10px; border-bottom:1px solid var(--line); }
th { font-size:12px; color:var(--mut); font-weight:600; letter-spacing:.04em;
     background:var(--tint); }
tbody tr:hover td { background:var(--tint); }
a { color:var(--accent); text-decoration:none; }
a:hover { text-decoration:underline; }
code { background:var(--line); padding:2px 6px; border-radius:5px; font-size:13px; }
pre { background:var(--line); padding:12px 14px; border-radius:8px; overflow-x:auto;
      font-size:12.5px; line-height:1.5; }
button { font:inherit; padding:9px 16px; border-radius:8px; cursor:pointer;
         border:1px solid var(--accent); background:var(--accent); color:#fff; }
button:hover:not(:disabled) { filter:brightness(1.08); }
button:disabled { opacity:.45; cursor:default; }
a.btn { display:inline-block; padding:9px 16px; margin:0 10px 8px 0; border-radius:8px;
        border:1px solid var(--accent); background:var(--accent); color:#fff;
        text-decoration:none; font-size:14px; }
a.btn:hover { text-decoration:none; filter:brightness(1.08); }
a.btn.ghost { background:transparent; color:var(--accent); }
/* 深色下 --accent 是**浅**蓝，白字压上去看不清 —— 换成深色字 */
@media (prefers-color-scheme: dark) {
  button, a.btn { color:#0b1a24; } }
footer { display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap;
         margin-top:44px; padding-top:16px; border-top:1px solid var(--line);
         color:var(--mut); font-size:12.5px; }
.muted { color:var(--mut); font-size:13px; }
"""

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BatteryLab 数据控制台</title><style>{css}</style></head>
<body>
<div class="wm" aria-hidden="true"></div>
<div class="wrap">{body}
<footer>
  <span>河海大学 · 电池实验室</span>
  <span>BatteryLab 控制台 v{ver} ｜ 只读界面</span>
</footer>
</div></body></html>
"""


def esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def brand(title: str = "BatteryLab 数据控制台",
          sub: str = "河海大学 · 电池实验室") -> str:
    """旧外壳的页头：校徽 + 标题。校徽走 CSS 变量 --seal（整个页面只内嵌一份），不发额外请求。

    ⚠ 2026-10-15 起**没有调用方了**：最后一个用它的页面（数据集详情）也搬到了
      ui_ai.shell + ui_ai.DETAIL_CSS。留着是与 page()/CSS/PAGE 做一整套 ——
      404 与出错页还在用那套旧外壳（要清就整套一起清，别只摘一个，否则旧外壳会半残）。
    """
    return ('<div class="brand">'
            '<div class="seal" role="img" aria-label="河海大学校徽"></div>'
            f'<div><h1>{esc(title)}</h1><div class="sub">{esc(sub)}</div></div></div>')


def page(title: str, body: str) -> bytes:
    return PAGE.format(css=CSS.replace("__SEAL__", seal_uri()),
                       body=body, ver=VERSION).encode("utf-8")


def live_progress(root: Path) -> list[dict]:
    """读 live 区的水位文件，给「进行中的测试」栏目用。

    live 区由采集器每日增量填充（跑着的测试也能拿到数据，不用等结束）。
    通道和测试号以**路径**为准（权威），progress 内容为辅；
    坏了的条目跳过，不让一个坏文件拖垮整个页面。
    """
    live_root = root / "live"
    if not live_root.is_dir():
        return []
    out: list[dict] = []
    for pj in sorted(live_root.glob("channel=*/testid=*/progress.json")):
        ch = pj.parts[-3].split("=", 1)[1]
        tid = pj.parts[-2].split("=", 1)[1]
        try:
            prog = json.loads(pj.read_text(encoding="utf-8-sig"))
        except (json.JSONDecodeError, OSError):
            continue        # 坏条目跳过 —— 显示一行全是"—"的假进度比不显示更糟
        if not isinstance(prog, dict):
            continue
        out.append({
            "channel": ch, "testid": tid,
            "rows": prog.get("rows_collected"),
            "total": prog.get("total_on_device"),
            "updated_at": prog.get("updated_at"),
        })
    return out


def _donghua_json(path: str):
    """读本地东华服务（8095）的 JSON；连不上返回 None（页面显示"服务未启动"）。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8095" + path, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _donghua_post(path: str, payload: dict):
    """POST 到本地东华服务；返回 (json, 错误人话)。HTTPError 的 detail 原样带出。"""
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request("http://127.0.0.1:8095" + path, data=data,
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8")), ""
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("detail") or ""
        except Exception:
            pass
        return None, str(detail or f"东华服务返回 HTTP {e.code}")
    except Exception as e:
        return None, f"东华表征服务未启动（{type(e).__name__}）"


def render_home(root: Path, share_dir: Path | None, msg: str = "") -> bytes:
    recs = load_manifest(root)
    st = load_status(root)
    age_txt, age_cls = latest_status_age(st)

    rows = []
    n_flagged = 0
    for r in recs:
        soh = resolve_soh(root, r)
        ret = soh.get("capacity_retention_pct")
        # ★ 2026-10-16 起基准圈是**第 4 圈**（用户拍板）：分子末圈 ÷ **第 4 圈**。
        #   没跑到第 4 圈就明确写"未到基准圈"，**不许**拿第 1 圈凑一个数出来。
        #   （原来这里给"首圈化成"的保持率打 ⚠️ —— 那个坑已经被基准圈解决了，
        #     现在需要说明的是"还没到基准圈"。）
        if ret is None:
            n_flagged += 1
            ret_cell = ("<span class='muted' title='还没跑到第 4 圈（基准圈），"
                        "暂不计算容量保持率'>未到基准圈</span>")
        else:
            ret_cell = f"{esc(ret)} %"
        chan, tid = esc(r.get("channel")), esc(r.get("testid"))
        rows.append(
            "<tr>"
            f"<td>{chan}</td>"
            f"<td>{tid}</td>"
            f"<td><code>{esc(r.get('barcode') or '（空）')}</code></td>"
            f"<td>{esc(soh.get('cycle_count', '—'))}</td>"
            f"<td>{ret_cell}</td>"
            f"<td>{esc(r.get('detail_count', 0))}</td>"
            f"<td>{'✅' if r.get('upload_complete') else '⚠️ 未传完'}</td>"
            f"<td>{esc(ui_ai.human_ts(r.get('collected_at')))}</td>"
            f"<td><a href='/dataset?channel={chan}&testid={tid}'>查看</a></td>"
            "</tr>")

    table = ("<table><tr><th>通道</th><th>测试编号</th><th>电池条码</th><th>循环数</th>"
             "<th>容量保持率</th><th>数据行数</th><th>数据已传完</th><th>采集时间</th>"
             "<th></th></tr>" + "".join(rows) + "</table>") if rows else \
            "<p class='muted'>还没有采集到任何数据集。等测试跑完一轮，或检查采集服务是否在运行。</p>"

    if n_flagged:
        table += (
            "<p class='muted'>有 "
            f"<b>{n_flagged}</b> 份数据标着「未到基准圈」：它们还没跑到<b>第 4 圈</b>，"
            "还不够算容量保持率，所以留空而不是给个偏高的数。"
            "容量保持率的口径 = 末圈 ÷ <b>第 4 圈</b>（化成 0.1C×3 圈之后的首个 1C 循环）。</p>")

    n_incomplete = sum(1 for r in recs if not r.get("upload_complete"))
    incomplete_cls = "bad" if n_incomplete else "ok"

    # ---- 进行中的测试（每日增量，live 区）----
    # 增量由采集器每天自动跑；这里只读水位文件展示进度。
    live = live_progress(root)
    working_n = sum(1 for v in (st.get("statuses") or {}).values() if v == "working")
    if live:
        live_rows = "".join(
            "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
                esc(r["channel"]), esc(r["testid"]),
                esc(r["rows"] if r["rows"] is not None else "—"),
                esc(r["total"] if r["total"] is not None else "—"),
                esc(ui_ai.human_ts(r["updated_at"])))
            for r in live)
        live_html = (
            "<h2 id='live'>正在跑的测试（每天自动补一次）</h2>"
            "<div class='sub'>采集器每天自动从<b>跑着的测试</b>里追加一次明细，"
            "存放在 live/ 区 —— <b>与正式数据集相互独立</b>，"
            "测试结束后仍会做一次完整采集作为正式数据。</div>"
            "<table><tr><th>通道</th><th>测试编号</th><th>已取回行数</th>"
            "<th>设备上一共</th><th>最近更新</th></tr>" + live_rows + "</table>")
    elif working_n:
        live_html = (
            "<h2 id='live'>正在跑的测试（每天自动补一次）</h2>"
            f"<p class='muted'>有 {working_n} 个通道正在跑测试，"
            "但还没有增量数据 —— 等采集器的下一次节拍"
            "（每天 02:00），或在盒子上手动跑 "
            "<code>python3 collector.py --incremental-now</code>。</p>")
    else:
        # ★ 这一段**永远要渲染**：首页那张「进行中的测试」卡片链接的是 `/#live`，
        #   没有这个锚点，点卡片就只会停在页面顶部（用户 2026-10-15 终审抓到）。
        live_html = (
            "<h2 id='live'>正在跑的测试（每天自动补一次）</h2>"
            "<p class='muted'>现在没有在跑的测试。</p>")

    body = f"""
<div class="sub">数据目录 <code>{esc(root)}</code> ｜ 界面 v{VERSION}</div>

<div class="banner">
  <b>这是只读界面。</b>它只读取已采集的数据并展示结果，
  <b>不会对测试机发任何命令</b> —— 没有"启动/停止测试"这类按钮，是刻意不做。
</div>

{"<div class='banner'>" + esc(msg) + "</div>" if msg else ""}

<h2>采集服务状态</h2>
<div class="cards">
  <div class="card"><div class="k">服务状态</div>
    <div class="v {age_cls}">{esc(age_txt)}</div></div>
  <div class="card"><div class="k">正在跑测试的通道</div>
    <div class="v">{esc(st.get('working_now', '—'))}</div></div>
  <div class="card"><div class="k">已采集的数据</div>
    <div class="v">{esc(st.get('collected_datasets', len(recs)))}</div></div>
  <div class="card"><div class="k">有数据没传完</div>
    <div class="v {incomplete_cls}">{n_incomplete}</div></div>
</div>
<div class="sub" style="margin-top:10px">
  采集程序 {esc(st.get('service', '—'))} ｜ 已运行 {esc(st.get('uptime_seconds', '—'))} 秒
  ｜ 正在监视 {esc(st.get('watched_channels', '—'))} 个通道
</div>

<h2>已采集的数据（{len(recs)} 份）</h2>
{table}

{live_html}
<h2>报告用到的数据</h2>
<div class="sub">
  数据放在 <code>{esc(share_dir or '（未配置）')}</code>。
  重新生成后，出报告那一步就能读到最新的数据摘要。
</div>
<form method="post" action="/refresh">
  <button type="submit" {"disabled" if not share_dir else ""}>同步最新数据</button>
  <span class="muted" style="margin-left:10px">
    只读数据重新生成一份摘要；不重启任何服务、不碰测试机
  </span>
</form>
"""
    # ★ 数据页套 v2 外壳：内容一字未动，只换页头/外壳。
    #   旧页头（brand()）与那张「生成报告」卡片都去掉了 —— 报告职责已交给 /ai → /ai/run。
    return ui_layout.page(root, "数据", body, "/neware/datasets/neware",
                          extra_css=ui_ai.DATA_CSS)


def render_dataset(root: Path, rec: dict) -> bytes:
    """单颗电芯的详情页（从数据页那行的「查看」进来）。

    ★ 已套新外壳（ui_ai.shell + DETAIL_CSS）：**内容与图表逻辑一字未动**，只换了
      页头/页脚/水印。改动面仅三处：
        ① 旧页头 brand() 那两行搬进正文（h1 + .sub）—— 外壳的页头只放平台名，
           不放本页名字（否则页面上就没有块地方写"这是哪一页"了）；
        ② 正文里两个"共享目录"、一个"数据完整性"改成了人话（"数据目录"/"数据是否传完"）
           —— 界面文案不许有计算机味的词，详情页也要过那一关（见 selftest_ui_ai ㉙）。
        ③ 返回改 ui_ai.shell。
      ⚠ 旧外壳 page()/CSS/PAGE 仍留着 —— 404 与出错页还在用（本页 404 也走那边）。
    """
    soh = resolve_soh(root, rec)
    ddir = find_dataset_dirs(root, rec)

    outlier = retention_caveat(soh)

    # 逐圈数据**先算一次**：下面指标表那两颗 ⚠ 要不要显示，取决于 sp_bad / ce_bad。
    # （踩过：在指标表里用了 ce_bad，而它要到后面的图表段才赋值 —— 详情页直接 500，
    #   而且只有真去点页面才看得出来。静态检查不报，测试不跑也发现不了。）
    sp_bad = None       # 比容量超出合理量级时的最大值（质量假设用错了）
    ce_bad = None       # 整段测试的放电/充电容量比最大值（低于 50% = 电芯没在放电）
    cs: list[dict] = []
    if ddir and (ddir / "steps.csv").exists():
        try:
            cs = cycles_of(load_steps(ddir / "steps.csv"), mass_g=MASS_G)
        except Exception:
            cs = []
        if cs:
            sp_bad = sp_implausible(cs)
            ce_bad = ce_never_healthy(cs)

    metrics = []
    for key, label, unit in KEY_METRICS:
        v = soh.get(key)
        if key == "capacity_retention_pct" and v is None:
            # 没跑到基准圈 → 保留这一行并**说明为什么空**（别让它整行消失，那样看不出缺什么）
            metrics.append(f"<tr><td>{esc(label)}</td>"
                           f"<td class='muted'>{esc(soh.get('retention_note') or '暂不计算')}</td></tr>")
            continue
        if v is not None:
            metrics.append(f"<tr><td>{esc(label)}</td><td><b>{esc(v)}{unit}</b></td></tr>")

    steps = steps_preview(ddir) if ddir else []
    if steps:
        rows_html = []
        for i, r in enumerate(steps, 1):
            st = (r.get("steptype") or "").strip().lower()
            v1, v2 = r.get("startvolt"), r.get("endvolt")
            try:
                vr = f"{float(v1):.3f} → {float(v2):.3f}"
            except (TypeError, ValueError):
                vr = "—"
            rows_html.append(
                "<tr>"
                f"<td>{i}</td>"
                f"<td>{esc(STEPTYPE_NAMES.get(st, st) or '—')}"
                f"<span class='muted'>（{esc(st)}）</span></td>"
                f"<td>{esc(human_dur(r.get('steptime')))}</td>"
                f"<td>{esc(vr)}</td>"
                f"<td>{esc(human_qty(r.get('startcurr'), 'A', sign=True))}</td>"
                f"<td>{esc(human_qty(r.get('cap'), 'Ah'))}</td>"
                f"<td>{esc(human_qty(r.get('eng'), 'Wh'))}</td>"
                "</tr>")
        total = rec.get("step_count") or len(steps)
        steps_html = (
            "<table><tr><th>#</th><th>工步类型</th><th>时长</th>"
            "<th>电压区间 (V)</th><th>电流</th><th>容量</th><th>能量</th></tr>"
            + "".join(rows_html) + "</table>"
            f"<p class='muted'>共 {total} 个工步，这里只列前 {len(steps)} 个。"
            "原始数据在 <code>steps.csv</code>（单位 A / Ah / Wh），"
            "本表已换算成 mA / mAh / mWh 方便阅读。</p>")
    else:
        steps_html = "<p class='muted'>找不到 steps.csv。</p>"

    files = []
    if ddir:
        for name in ("steps.csv", "detail.csv", "meta.json"):
            f = ddir / name
            if f.exists():
                files.append(f"<tr><td><code>{name}</code></td><td>{human_size(f)}</td></tr>")

    avail = soh.get("available")
    soh_html = ("<table><tr><th>指标</th><th>值</th></tr>" + "".join(metrics) + "</table>") \
        if avail and metrics else \
        f"<p class='muted'>算不出 SOH 指标：{esc(soh.get('reason', '原因未知'))}</p>"

    # 第 1 圈是化成循环这件事**仍然要说**（看网页的人不会去翻共享目录的 README）——
    # 但说法变了：它影响的是**首圈容量/首圈内阻**的解读，
    # 而容量保持率自 2026-10-16 起以**第 4 圈**为基准（用户拍板），不再被它带偏。
    if outlier and ce_bad is None:
        soh_html += (
            "<div class='banner'>"
            f"<b>第 1 圈是化成（预充）循环。</b>"
            f"（它的放电容量是后续圈中位数的 <b>{outlier:.1f} 倍</b>，测试条件与后续不同。）"
            "<br>所以「首圈放电容量」「首圈内阻」要按化成值解读，<b>别当成正常循环</b>。"
            "<br>容量保持率<b>不受影响</b>：它的基准圈是<b>第 4 圈</b>"
            "（化成 0.1C×3 圈之后的首个 1C 循环），与报告同一口径。"
            "</div>")

    # ---------- 图表数据 ----------
    # cs / sp_bad / ce_bad 已在函数开头算好，这里**不要**再重置成 None
    # （重置会把上面算好的值清掉，指标表那两颗 ⚠ 就永远显示不出来）。
    # 这里只从 cs 派生画图要用的序列。
    chart_html = ""
    if ddir:
        if cs:
            cap = [[r["cycle"], round(r["dis_sp"], 6)] for r in cs]
            ce = [[r["cycle"], (round(r["ce"], 2) if r["ce"] is not None else None)]
                  for r in cs]
            dcir = [[r["cycle"], round(r["dcir_mohm"], 1)]
                    for r in cs if r.get("dcir_mohm")]
            opt_main = {
                "tooltip": {"trigger": "axis"},
                "legend": {"data": ["放电比容量", "库仑效率"], "top": 6, "right": 10},
                "grid": {"left": 76, "right": 92, "top": 44, "bottom": 86},
                # minInterval=1：圈号只能是整数。否则**只有 1 圈**时 ECharts 会按浮点分刻度，
                # 轴上出现 0.2 / 0.4 / 0.6 圈这种没意义的标签（实测就是这么显示的）。
                "xAxis": {"type": "value", "name": "循环号", "minInterval": 1,
                          "nameLocation": "middle", "nameGap": 32},
                "yAxis": [
                    {"type": "value", "name": "放电比容量 (mAh/g)",
                     "nameLocation": "middle", "nameGap": 56,
                     "splitLine": {"lineStyle": {"color": "#eeeeee"}}},
                    {"type": "value", "name": "库仑效率 (%)",
                     "nameLocation": "middle", "nameGap": 56, "min": 0, "max": 110},
                ],
                "series": [
                    {"name": "放电比容量", "type": "line", "data": cap,
                     "yAxisIndex": 0, "symbol": "circle", "symbolSize": 5,
                     "showSymbol": len(cs) <= 120,
                     "lineStyle": {"width": 2, "color": "#d62728"},
                     "itemStyle": {"color": "#d62728"}},
                    {"name": "库仑效率", "type": "line", "data": ce,
                     "yAxisIndex": 1, "symbol": "rect", "symbolSize": 5,
                     "showSymbol": len(cs) <= 120,
                     "lineStyle": {"width": 1.5, "color": "#1f77b4"},
                     "itemStyle": {"color": "#1f77b4"}},
                ],
                "backgroundColor": "transparent",
                # 右上角一个下载小图标 —— 存 PNG 用（浏览器里直接生成，不需要服务端）
                "toolbox": {"right": 10, "top": 4, "feature": {
                    "saveAsImage": {"name": f"{rec.get('channel')}_{rec.get('testid')}_容量与效率",
                                    "pixelRatio": 2, "backgroundColor": "#fff"}}},
                "dataZoom": [{"type": "inside"},
                             {"type": "slider", "height": 18, "bottom": 8}],
                "animation": False,
            }
            opt_dcir = {
                "tooltip": {"trigger": "axis"},
                "grid": {"left": 88, "right": 30, "top": 34, "bottom": 68},
                # minInterval=1：圈号只能是整数。否则**只有 1 圈**时 ECharts 会按浮点分刻度，
                # 轴上出现 0.2 / 0.4 / 0.6 圈这种没意义的标签（实测就是这么显示的）。
                "xAxis": {"type": "value", "name": "循环号", "minInterval": 1,
                          "nameLocation": "middle", "nameGap": 30},
                "yAxis": {"type": "value", "name": "DCIR (mΩ)",
                          "nameLocation": "middle", "nameGap": 66,
                          "splitLine": {"lineStyle": {"color": "#eeeeee"}}},
                "backgroundColor": "transparent",
                "toolbox": {"right": 10, "top": 2, "feature": {
                    "saveAsImage": {"name": f"{rec.get('channel')}_{rec.get('testid')}_DCIR",
                                    "pixelRatio": 2, "backgroundColor": "#fff"}}},
                "series": [{"name": "DCIR", "type": "line", "data": dcir,
                            "showSymbol": False,
                            "lineStyle": {"width": 1.8, "color": "#2ca02c"},
                            "itemStyle": {"color": "#2ca02c"}}],
                "animation": False,
            }
            chart_html = f"""
<h2>图表　<span class="muted">（两图联动 · 支持框选与触摸）</span></h2>"""
            if ce_bad is not None:
                chart_html += (
                    "<div class='banner warn'>"
                    f"<b>⚠️ 这颗电芯本身有问题（已确认），放电一直出不来。</b>"
                    f"整段测试的放电/充电容量比最高只有 <b>{ce_bad:.1f} %</b>，"
                    "下面那条红线的放电容量几乎贴着 0。"
                    "<br>这种情况下的<b>「容量保持率」没有意义</b>"
                    "—— 0.88 % 和 100 % 这两个数都不能用来评价这颗电芯。"
                    "<br><span class='muted'>曲线形状是真实的：它老实地反映了"
                    "「这颗电芯没在工作」。报告里应据此排除它，而不是报一个保持率。</span>"
                    "</div>")
            if sp_bad is not None:
                chart_html += (
                    "<div class='banner warn'>"
                    f"<b>⚠️ 纵轴的「比容量」不可用。</b>"
                    f"它按<b>活性物质 {MASS_G * 1000:g} mg</b> 换算，"
                    f"本数据集算出的最大比容量是 <b>{sp_bad:.0f} mAh/g</b> —— "
                    "超过常见锂电正极的量级（一般 ≤ 300 mAh/g），"
                    "说明这个质量<b>不是本测试的</b>。"
                    "<br>质量是<b>每个测试一份</b>的信息，而采集到的数据里没有这个字段，"
                    "所以只能用别的样品的值去套 —— 这一条<b>需要从测试记录里补</b>。"
                    "<br><span class='muted'>看待这张图时请只看曲线<b>形状</b>和"
                    "库仑效率，不要引用比容量的绝对数值。</span>"
                    "</div>")
            chart_html += f"""

<div class="chart-panel">
 <div id="chart-controls" hidden>
  <div class="chart-toolbar" role="group" aria-label="图表缩放控制">
   <button id="chart-select" type="button" aria-pressed="false">框选缩放</button>
   <button id="chart-reset" type="button">恢复全部循环</button>
   <span id="chart-range" class="muted"></span>
  </div>
  <div class="chart-toolbar" role="group" aria-label="显示或隐藏曲线">
   <button type="button" data-chart="0" data-series="放电比容量" aria-pressed="true"><span class="chart-dot" style="background:#d04b42"></span>放电比容量</button>
   <button type="button" data-chart="0" data-series="库仑效率" aria-pressed="true"><span class="chart-dot" style="background:#1674bf"></span>库仑效率</button>
   <button type="button" data-chart="1" data-series="DCIR" aria-pressed="true"><span class="chart-dot" style="background:#28875b"></span>DCIR</button>
  </div>
 </div>
 <p id="chart-status" class="muted" role="status" aria-live="polite">正在加载本地图表资源…</p>
 <noscript><p class="chart-empty">请启用 JavaScript 查看交互图表，也可下载下方 CSV / SVG。</p></noscript>
 <div class="chart-title"><strong>容量与效率</strong><div class="chart-toolbar"><button type="button" data-download="0">下载 PNG</button></div></div>
 <div id="ch-main" class="chart-canvas" role="img" aria-label="放电比容量与库仑效率趋势"></div>
 <div class="chart-title"><strong>内阻趋势</strong><div class="chart-toolbar"><button type="button" data-download="1" {'disabled' if not dcir else ''}>下载 PNG</button></div></div>
 <div id="ch-dcir" class="chart-canvas" role="img" aria-label="DCIR 内阻趋势"></div>
 <p id="dcir-empty" class="chart-empty" hidden>暂无有效内阻数据。容量与效率图仍可正常查看。</p>
</div>
<script src="{ECHARTS_ROUTE}"></script>
<script>
// Local-only chart interactions; all plotted values come from the existing options.
(function () {{
  const status = document.getElementById('chart-status');
  const controls = document.getElementById('chart-controls');
  const nodes = ['ch-main', 'ch-dcir'].map(id => document.getElementById(id));
  if (!window.echarts) {{
    nodes.forEach(n => {{ n.textContent = '图表资源加载失败，请刷新页面；仍可下载下方 CSV / SVG。'; }});
    status.textContent = '图表未加载';
    return;
  }}
  const mainOption = {json.dumps(opt_main, ensure_ascii=False)};
  const dcirOption = {json.dumps(opt_dcir, ensure_ascii=False)};
  const charts = nodes.map(n => echarts.init(n, null, {{renderer:'svg'}}));
  const colors = ['#d04b42', '#1674bf', '#28875b'];
  const units = {{'放电比容量':'mAh/g', '库仑效率':'%', 'DCIR':'mΩ'}};
  const fmt = value => value == null || !Number.isFinite(Number(value)) ? '—' : Number(value).toLocaleString('zh-CN', {{maximumFractionDigits:3}});
  const safe = text => String(text).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
  const darkMode = matchMedia('(prefers-color-scheme: dark)');
  const options = [mainOption, dcirOption];
  const minCycle = mainOption.series[0].data[0][0];
  const maxCycle = mainOption.series[0].data.slice(-1)[0][0];
  const hasDcir = dcirOption.series[0].data.length > 0;
  function decorate(option, index) {{
    option.color = index ? [colors[2]] : colors.slice(0,2);
    option.aria = {{enabled:true, decal:{{show:false}}}};
    option.tooltip = {{
      trigger:'axis', confine:true, backgroundColor:darkMode.matches?'#202c38':'#fff',
      textStyle:{{color:darkMode.matches?'#eef2f7':'#1b2430',fontSize:12}},
      axisPointer:{{type:'line',snap:true}},
      formatter:params => {{
        const rows = Array.isArray(params) ? params : [params];
        return '循环 '+safe(fmt(rows[0]?.value?.[0]))+rows.map(p => '<br>'+p.marker+safe(p.seriesName)+'：<b>'+safe(fmt(p.value?.[1]))+'</b> '+safe(units[p.seriesName]||'')).join('');
      }}
    }};
    option.legend = {{show:false}};
    option.toolbox = {{show:true,right:10,top:0,feature:{{dataZoom:{{yAxisIndex:'none',title:{{zoom:'框选缩放',back:'撤销缩放'}}}}}}}};
    option.dataZoom = [
      {{type:'inside',xAxisIndex:0,filterMode:'none',zoomOnMouseWheel:'ctrl',moveOnMouseWheel:false,preventDefaultMouseMove:false}},
      {{type:'slider',xAxisIndex:0,filterMode:'none',height:22,bottom:12,showDetail:true,brushSelect:false}}
    ];
    option.xAxis.min = minCycle;
    option.xAxis.max = maxCycle === minCycle ? maxCycle+1 : maxCycle;
    option.series.forEach((s,i) => {{
      s.connectNulls = false;
      s.lineStyle = {{width:2,color:colors[index?2:i]}};
      s.itemStyle = {{color:colors[index?2:i]}};
      s.symbolSize = 5;
      s.showSymbol = s.data.length <= 60;
      s.emphasis = {{focus:'series'}};
    }});
  }}
  options.forEach(decorate);
  function layout() {{
    const narrow = nodes[0].clientWidth < 600;
    options.forEach((o,i) => {{
      o.textStyle = {{color:darkMode.matches?'#c8d5e2':'#44556a'}};
      o.grid = {{left:narrow?54:78,right:narrow?54:80,top:52,bottom:86}};
      const axes = Array.isArray(o.yAxis)?o.yAxis:[o.yAxis];
      axes.forEach((a,j) => {{
        a.name = narrow ? (i?'DCIR (mΩ)':j?'效率 (%)':'比容量 (mAh/g)') : (i?'DCIR (mΩ)':j?'库仑效率 (%)':'放电比容量 (mAh/g)');
        a.nameLocation = 'end'; a.nameGap = 20;
        a.nameTextStyle = {{fontSize:11,align:j?'right':'left'}};
        a.axisLabel = {{fontSize:11,formatter:v=>Math.abs(v)>=10000?Number(v).toExponential(1):fmt(v)}};
        a.splitLine = {{lineStyle:{{color:darkMode.matches?'#2c3b49':'#e8edf3'}}}};
      }});
      o.xAxis.axisLabel = {{fontSize:11,hideOverlap:true}};
      charts[i].setOption(o);
      charts[i].resize();
      charts[i].dispatchAction({{type:'hideTip'}});
    }});
  }}
  layout();
  echarts.connect(charts);
  if (!hasDcir) {{
    nodes[1].hidden = true;
    document.getElementById('dcir-empty').hidden = false;
  }}
  controls.hidden = false;
  const range = document.getElementById('chart-range');
  function updateRange() {{
    const z = charts[0].getOption().dataZoom[0];
    const lo = z.startValue ?? Math.ceil(minCycle+(maxCycle-minCycle)*(z.start||0)/100);
    const hi = z.endValue ?? Math.floor(minCycle+(maxCycle-minCycle)*(z.end??100)/100);
    range.textContent = '当前范围：第 '+fmt(lo)+'–'+fmt(hi)+' 圈';
  }}
  charts.forEach(c=>c.on('datazoom',updateRange));
  updateRange();
  document.getElementById('chart-reset').onclick = () => {{
    charts.forEach(c=>c.dispatchAction({{type:'dataZoom',start:0,end:100}}));
    status.textContent = '已恢复全部循环；图例选择保持不变。';
    updateRange();
  }};
  let selecting = false;
  const selectButton = document.getElementById('chart-select');
  selectButton.onclick = () => {{
    selecting = !selecting;
    charts.forEach(c=>c.dispatchAction({{type:'takeGlobalCursor',key:'dataZoomSelect',dataZoomSelectActive:selecting}}));
    selectButton.setAttribute('aria-pressed',String(selecting));
    status.textContent = selecting?'在任一图表内拖动框选循环范围；再次点击可退出。':'已退出框选。';
  }};
  // ECharts needs the zoom feature model even with its default toolbar hidden.
  charts.forEach(c=>c.setOption({{toolbox:{{show:true,right:10,top:0,feature:{{dataZoom:{{yAxisIndex:'none',title:{{zoom:'框选缩放',back:'撤销缩放'}}}}}}}}}}));
  document.querySelectorAll('[data-series]').forEach(button => {{
    const index = Number(button.dataset.chart);
    button.disabled = index === 1 && !hasDcir;
    button.onclick = () => {{
      const selected = button.getAttribute('aria-pressed') !== 'true';
      charts[index].dispatchAction({{type:selected?'legendSelect':'legendUnSelect',name:button.dataset.series}});
      button.setAttribute('aria-pressed',String(selected));
      const visible = [...document.querySelectorAll('[data-series]')].some(b=>Number(b.dataset.chart)===index && b.getAttribute('aria-pressed')==='true');
      status.textContent = visible?'已更新显示曲线。':'当前图的曲线已全部隐藏，点击图例可重新显示。';
    }};
  }});
  document.querySelectorAll('[data-download]').forEach(button=>button.onclick=()=>{{
    const index=Number(button.dataset.download);
    const link=document.createElement('a');
    link.download=(index?'内阻趋势':'容量与效率')+'.png';
    link.href=charts[index].getDataURL({{type:'png',pixelRatio:2,backgroundColor:darkMode.matches?'#171e27':'#fff'}});
    link.click();
  }});
  new ResizeObserver(()=>{{ charts.forEach(c=>c.resize()); layout(); }}).observe(nodes[0].parentElement);
  darkMode.addEventListener('change',layout);
  status.textContent='图表已就绪。悬停或轻触查看数值；Ctrl + 滚轮缩放，滑块拖动范围。';
}})();

</script>
<p class="muted">⚠️ DCIR 那一栏的「单位存疑」：协议标称 mΩ，但实测值在 10⁶ 量级、
按 mΩ 算相当于上万欧姆，明显不合理。详见数据目录里 README 的字段字典。</p>
"""
        else:
            chart_html = '<h2>图表</h2><p class="panel muted" role="status">暂无有效逐圈数据。请确认本地数据集包含完整的充放电工步；可在下方检查和下载数据文件。</p>'

    if not ddir:
        chart_html = '<h2>图表</h2><p class="panel muted" role="status">本地数据目录不存在，暂无可显示的图表。</p>'

    steps_html = '<div class="dataset-table-scroll" tabindex="0" aria-label="工步明细，可横向滚动">' + steps_html + '</div>'
    band = soh.get("cycle_range") or ["—", "—"]
    # 「分析工作台」入口：键是 `channel|testid` —— testid 不唯一（同批启动的通道会共用），
    # 所以链接里必须带上通道全名，否则点进去可能落到别人的数据集上。
    analysis_href = ("/neware/analysis?ds="
                     + quote(f"{rec.get('channel')}|{rec.get('testid')}"))
    body = f"""
<h1>数据集详情</h1>
<div class="sub">河海大学 · 电池实验室 ｜ 单颗电芯的指标、曲线与明细</div>
<div class="sub">
  <a href="/">← 返回列表</a> ｜ 通道 <code>{esc(rec.get('channel'))}</code>
  ｜ 测试编号 <b>{esc(rec.get('testid'))}</b>
  ｜ <a href="{analysis_href}">分析工作台</a>
</div>

<h2>基本信息</h2>
<table>
  <tr><td>电池条码</td><td><code>{esc(rec.get('barcode') or '（空）')}</code></td></tr>
  <tr><td>设备</td><td>{esc(rec.get('devtype_name'))}（设备号 {esc(rec.get('devid'))}）</td></tr>
  <tr><td>采集时间</td><td>{esc(ui_ai.human_ts(rec.get('collected_at')))}</td></tr>
  <tr><td>数据是否传完</td><td>{"✅ 客户端确认已传完" if rec.get("upload_complete") else "⚠️ <b>未传完</b>，数据可能不完整"}
      （逐条数据 {esc(rec.get('detail_count', 0))} 行，工步 {esc(rec.get('step_count', 0))} 条）</td></tr>
  <tr><td>数据由哪个版本写入</td><td>{esc(rec.get('parser_version'))}</td></tr>
</table>

<h2>关键指标</h2>
{soh_html}
<div class="sub">循环数范围 {esc(band[0])} → {esc(band[1])}。
  口径见数据目录里的 README.md，<b>不要用别的口径重算</b>。</div>

{chart_html}

<h2>这个测试做了什么</h2>
{steps_html}

<h2>导出　<span class="muted">（点一下就下载，不用敲命令）</span></h2>
<p>
  <a class="btn" href="/export?channel={esc(rec.get('channel'))}&testid={esc(rec.get('testid'))}&what=svg">下载图片（SVG，报告用）</a>
  <a class="btn ghost" href="/export?channel={esc(rec.get('channel'))}&testid={esc(rec.get('testid'))}&what=csv">下载逐圈数据（CSV）</a>
</p>
<p class="muted">想存 PNG：点击图表标题旁的 <b>下载 PNG</b> 按钮（保存当前显示范围与曲线）。
SVG 是矢量图，放大不失真，推荐嵌进 Word 报告；CSV 是本页那些逐圈指标，
可以直接拿去当报告附表。两张图都用和本页同一套口径算的，<b>不会出现"网页和文件对不上"</b>。</p>

<h2>数据文件</h2>
{"<table><tr><th>文件</th><th>大小</th></tr>" + "".join(files) + "</table>" if files else "<p class='muted'>找不到数据集目录。</p>"}
"""
    # ★ 套 v2 外壳：旧页头那两行原样搬进正文（h1 = 本页名字，.sub = 原来那句说明）。
    #   外壳页头只放平台名 —— 本页名字留在正文里，页面上才有"这是哪一页"。
    return ui_layout.page(root, "数据详情", body, "/neware/datasets/neware",
                          extra_css=ui_ai.DETAIL_CSS)


# ---------------------------------------------------------------------------
# 语音输入（POST /ai/asr）—— 识别全程在盒子本地，声音不出网
#
#   浏览器把 16k / 单声道 / PCM16 的 WAV 原样 POST 上来；这里只做四件事：
#     ① 先校验（类型 → 长度 → WAV 参数）—— 不合格的**连临时文件都不落**；
#     ② 加一把进程内的锁：同一时刻只跑一个识别（盒子是 4 核小机器，
#        两个 Whisper 一起跑只会两个都慢）；等不到就明确说「忙」；
#     ③ 落临时文件 → 子进程跑 asr_once.py → 解析它 stdout 的**最后一行** JSON；
#     ④ 临时文件无论成功/失败/超时都删掉。
#   ★ 失败一律给「人话原因 + 明确状态码」，不许裸 traceback 回给浏览器。
# ---------------------------------------------------------------------------
ASR_MAX_BYTES = 4_000_000       # 60 秒 16k/16bit 单声道约 1.9 MB，留双倍余量
ASR_MAX_SECONDS = 60.0          # 与前端那个 60 秒上限一致（两处要一起改）
ASR_LOCK = threading.Lock()
ASR_WAIT_S = 10                 # 等锁上限：等不到就回 503「忙」，别让请求挂住


def _asr_paths() -> tuple[Path, Path, Path]:
    """识别用的三个路径（python / 脚本 / 模型），**全部可用环境变量覆盖**。

    ★ 默认 python 就是本进程的 `sys.executable`：盒子上缺 python3-venv，
      依赖装在 `~/batterylab/.asr_pkgs/`、由 asr_once.py 自己加 sys.path，
      所以**没有 venv**，用系统 python3 直接跑（2026-10-20 实测）。
    """
    return (Path(os.environ.get("ASR_PYTHON") or sys.executable),
            Path(os.environ.get("ASR_SCRIPT") or paths.APP_DIR / "asr_once.py"),
            Path(os.environ.get("ASR_MODEL")
                 or paths.VENDOR_DIR / "asr" / "whisper-small-int8-ov"))


def _asr_check_wav(body: bytes) -> str:
    """合法返回空串，不合法返回人话原因（用 `wave` 真解析，不靠 RIFF 魔数猜）。"""
    import io
    import wave
    try:
        with wave.open(io.BytesIO(body), "rb") as w:
            if w.getnchannels() != 1:
                return "只支持单声道录音"
            if w.getsampwidth() != 2:
                return "只支持 16 位 PCM 录音"
            if w.getframerate() != 16000:
                return "采样率必须是 16000"
            if w.getnframes() / float(w.getframerate()) > ASR_MAX_SECONDS:
                return "录音太长了（最多 60 秒）"
    except Exception:
        return "这不是一个能读的 WAV 文件"
    return ""


def _asr_debug(wav_path: str) -> None:
    """调试留存：只有设了 `ASR_DEBUG_DIR` 才保存最近 5 段录音 + 音量统计。

    ★ 默认关闭（不设环境变量就什么都不留）；调试完把变量去掉即可。
      音频只落在盒子本地，供人工试听/对比模型，不写日志、不外发。
    """
    root = os.environ.get("ASR_DEBUG_DIR")
    if not root:
        return
    try:
        import array
        import wave
        d = Path(root).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dst = d / f"asr_{stamp}.wav"
        shutil.copyfile(wav_path, dst)
        with wave.open(str(dst), "rb") as w:
            n, rate, ch, sw = w.getnframes(), w.getframerate(), w.getnchannels(), w.getsampwidth()
            data = w.readframes(n)
        stats = {"seconds": round(n / rate, 2), "rate": rate, "channels": ch, "width": sw}
        if sw == 2 and data:
            a = array.array("h")
            a.frombytes(data)
            peak = max(abs(x) for x in a) / 32768.0
            rms = (sum(x * x for x in a) / len(a)) ** 0.5 / 32768.0
            stats.update({"peak": round(peak, 3), "rms": round(rms, 4)})
        (d / f"asr_{stamp}.json").write_text(
            json.dumps(stats, ensure_ascii=False), encoding="utf-8")
        # 只留最近 5 组（wav + json），避免越攒越多
        wavs = sorted(d.glob("asr_*.wav"))
        for old in wavs[:-5]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)
    except Exception:
        pass          # ★ 调试留存绝不影响识别本身


def _asr_transcribe(body: bytes) -> dict:
    """跑一次识别；成功返回 {"text","elapsed_s"}，失败抛 RuntimeError(消息, 状态码)。

    ★ 子进程的输出契约（与 asr_once.py 约定）：stdout **最后一行**是一行 JSON。
      前面多打几行日志不影响；读不出来就当失败（502），别猜。
    """
    py, script, model = _asr_paths()
    for p, what in ((py, "ASR_PYTHON"), (script, "ASR_SCRIPT"), (model, "ASR_MODEL")):
        if not p.exists():
            raise RuntimeError(f"语音识别还没安装好（缺 {what}）", 503)
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".wav")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(body)
        _asr_debug(path)
        # ★ OMP_NUM_THREADS=2：别让一个识别把盒子的核全占了（采集/页面还要跑）
        env = dict(os.environ, OMP_NUM_THREADS="2")
        try:
            cmd = [str(py), str(script), "--wav", path, "--model", str(model)]
            # ★ 别和 35B 抢 CPU：Linux 上降优先级（Windows 没有 nice，跳过；
            #   OMP_NUM_THREADS=2 已经限了线程数）。
            if os.name != "nt":
                _nice = shutil.which("nice")
                if _nice:
                    cmd = [_nice, "-n", "10"] + cmd
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=float(os.environ.get("ASR_TIMEOUT", "60")), env=env)
        except subprocess.TimeoutExpired:
            raise RuntimeError("语音识别超时，请重试", 504) from None
        if r.returncode != 0:
            tail = (r.stderr or "").strip().splitlines()[-1:] or ["识别进程失败"]
            raise RuntimeError(f"没听清，请再说一遍（{tail[0][:120]}）", 502)
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        try:
            got = json.loads(lines[-1])
            return {"text": str(got.get("text") or "").strip(),
                    "elapsed_s": got.get("elapsed_s")}
        except Exception:
            raise RuntimeError("识别结果读不出来", 502) from None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = f"BatteryLabConsole/{VERSION}"
    data_dir: Path
    share_dir: Path | None

    def log_message(self, fmt, *args):  # 少刷屏
        sys.stderr.write("  %s\n" % (fmt % args))

    def _send(self, body: bytes, code: int = 200, ctype="text/html; charset=utf-8",
              headers: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _grid_snapshots(self, instrument: str | None = None):
        """看板快照：**只读采集器写的快照**，平台进程不连接任何 BTS。

        采集器是 502 的唯一所有者；这里连读文件都不做缓存 —— 文件很小，
        而且缓存会让“采集器已经停了”更难看出来。

        `instrument` 为 None 时行为与 v1.8 完全一致（老 8 路）；
        传 `neware_bts_214` 时只返回那 80 路（grid_live v2 的按设备过滤）。
        """
        return grid_live.read_snapshots(Path(self.data_dir),
                                        instrument_id=instrument or None)

    def _serve_control_config(self):
        statuses = load_status(self.data_dir).get("statuses") or {}
        self._json({
            "enabled": control_queue.is_enabled(),
            "channels": list(control_queue.CONTROL_CHANNELS),
            "actions": list(control_queue.CONTROL_ACTIONS),
            "channel_status": {ch: statuses.get(ch, "unknown")
                               for ch in control_queue.CONTROL_CHANNELS},
            "queue_dir": f"data/{control_queue.REQUEST_DIR}",
            "expires_after_s": control_queue.EXPIRES_AFTER_S,
        })

    def _serve_control_result(self, rid: str):
        result = control_queue.status(Path(self.data_dir), rid)
        if result is None:
            self._json({"ok": False, "error": "没有这个控制请求"}, 404)
            return
        self._json(result)

    def _serve_control_submit(self):
        """只写控制队列；这个进程不连接 BTS。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 4096:
            self._json({"ok": False, "error": "请求体必须是 4KB 以内的 JSON"}, 400)
            return
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json({"ok": False, "error": "请求不是合法 JSON"}, 400)
            return
        client = self.client_address[0] if self.client_address else "unknown"
        try:
            req = control_queue.submit(Path(self.data_dir), payload, client=client)
        except control_queue.ControlBusy as exc:
            self._json({"ok": False, "error": str(exc)}, 429)
            return
        except control_queue.ControlRequestError as exc:
            self._json({"ok": False, "error": str(exc)}, 403)
            return
        self._json({"ok": True, "id": req["id"], "msg": "已提交，等待采集器执行"})

    # -- 启动/停止：独立高风险队列（默认未使能） ---------------------------

    def _serve_startstop_config(self):
        self._json({
            "enabled": startstop_queue.is_enabled(),
            "channels": list(startstop_queue.CHANNELS),
            "actions": list(startstop_queue.ACTIONS),
            "expires_after_s": startstop_queue.EXPIRES_AFTER_S,
            "defaultRoot": ui_start.DEFAULT_TEMPLATE_DIR,
        })

    def _serve_startstop_result(self, rid: str):
        result = startstop_queue.status(Path(self.data_dir), rid)
        if result is None:
            self._json({"ok": False, "error": "没有这个设备命令请求"}, 404)
            return
        self._json(result)

    def _serve_startparams(self, channel: str):
        ch = str(channel or "").strip()
        if ch not in startstop_queue.CHANNELS:
            self._json({"ok": False, "error": "通道无效"}, 400)
            return
        record = startstop_queue.read_start(Path(self.data_dir), ch)
        if record is None:
            self._json({"ok": False, "error": "没有通过平台启动的记录"}, 404)
            return
        self._json({"ok": True, "record": record})

    def _serve_startstop_submit(self):
        """只写设备命令队列；这个进程不连接 BTS。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 8192:
            self._json({"ok": False, "error": "请求体必须是 8KB 以内的 JSON"}, 400)
            return
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json({"ok": False, "error": "请求不是合法 JSON"}, 400)
            return
        client = self.client_address[0] if self.client_address else "unknown"
        try:
            req = startstop_queue.submit(Path(self.data_dir), payload, client=client)
        except startstop_queue.StartStopBusy as exc:
            self._json({"ok": False, "error": str(exc)}, 429)
            return
        except startstop_queue.StartStopError as exc:
            self._json({"ok": False, "error": str(exc)}, 403)
            return
        self._json({"ok": True, "id": req["id"], "msg": "已提交，等待采集器执行"})

    # -- 东华运行台：同源代理 8095 SPA（HTTPS 平台里不嵌入 HTTP 页面） --------

    def _serve_donghua_frame(self):
        """给 iframe 的 SPA HTML：资源/API 都改走平台同源前缀，并隐藏自带侧栏。"""
        p = DH_STATIC_DIR / "index.html"
        try:
            text = p.read_text(encoding="utf-8")
        except OSError as exc:
            self._send(f"东华工作台页面缺失：{exc}".encode("utf-8"), 500,
                       "text/plain; charset=utf-8")
            return
        text = text.replace('"/static/', '"' + DH_STATIC_PREFIX)
        text = text.replace("<body>", '<body class="embed">', 1)
        self._send(text.encode("utf-8"), 200, "text/html; charset=utf-8")

    def _serve_donghua_static(self, rest: str):
        rel = unquote(rest).lstrip("/")
        target = (DH_STATIC_DIR / rel).resolve()
        try:
            target.relative_to(DH_STATIC_DIR.resolve())
        except ValueError:
            self._json({"error": "not found"}, 404)
            return
        if not target.is_file():
            self._json({"error": "not found"}, 404)
            return
        data = target.read_bytes()
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if rel.endswith("app.js"):
            text = data.decode("utf-8")
            # SPA 原来把 /api/... 当同源根路径；挂到平台前缀后统一改写。
            text = ('const API_BASE = "' + DH_WORK_PREFIX + '";\n'
                    + text.replace('"/api/', 'API_BASE + "/api/'))
            data = text.encode("utf-8")
            ctype = "application/javascript; charset=utf-8"
        self._send(data, 200, ctype)

    def _proxy_donghua_api(self, u, method: str):
        """把 /donghua/workbench/api/... 原样转给 127.0.0.1:8095/api/...；SSE 流式转发。"""
        sub = u.path[len(DH_API_PREFIX):]
        target = "http://127.0.0.1:8095/api/" + sub
        if u.query:
            target += "?" + u.query
        n = 0
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            pass
        body = self.rfile.read(n) if n > 0 else None
        headers = {"Accept": self.headers.get("Accept") or "*/*"}
        if self.headers.get("Content-Type"):
            headers["Content-Type"] = self.headers["Content-Type"]
        req = urllib.request.Request(target, data=body, method=method, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=300)
        except urllib.error.HTTPError as exc:
            data = exc.read()
            ctype = exc.headers.get("Content-Type") or "text/plain; charset=utf-8"
            self._send(data, exc.code, ctype)
            return
        except Exception as exc:      # noqa: BLE001
            self._json({"error": f"东华服务不可用：{type(exc).__name__}"}, 502)
            return
        ctype = resp.headers.get("Content-Type") or "application/octet-stream"
        if "text/event-stream" in ctype:
            self.send_response(resp.status)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                while True:
                    chunk = resp.read(1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                resp.close()
            return
        data = resp.read()
        if "text/html" in ctype:
            text = data.decode("utf-8", "replace")
            text = text.replace('"/api/', '"' + DH_WORK_PREFIX + "/api/")
            text = text.replace('"/static/', '"' + DH_STATIC_PREFIX)
            data = text.encode("utf-8")
        extra = {}
        if resp.headers.get("Content-Disposition"):
            extra["Content-Disposition"] = resp.headers["Content-Disposition"]
        self._send(data, resp.status, ctype, extra)

    def _serve_donghua_workbench(self, job_id: str):
        ds = _donghua_json("/api/datasets")
        jobs = _donghua_json("/api/jobs")
        self._send(ui_ai.render_donghua_workbench(
            self.data_dir, ds, jobs, job_id=job_id))

    def _serve_donghua_start(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(max(0, n)).decode("utf-8", "replace")
        f = {k: v[-1] for k, v in parse_qs(raw).items()}
        dataset_id = (f.get("dataset_id") or "").strip()
        mock = (f.get("action") or "run") == "mock"
        if not dataset_id:
            self._serve_donghua_workbench_error("请先选择数据集。")
            return
        res, err = _donghua_post("/api/jobs", {"dataset_id": dataset_id, "mock": mock})
        jid = str((res or {}).get("id") or "")
        if err or not jid:
            self._serve_donghua_workbench_error(err or "东华服务没有返回任务号。")
            return
        self._redirect(DH_WORK_PREFIX + "?job=" + quote(jid))

    def _serve_donghua_workbench_error(self, message: str):
        ds = _donghua_json("/api/datasets")
        jobs = _donghua_json("/api/jobs")
        self._send(ui_ai.render_donghua_workbench(
            self.data_dir, ds, jobs, error=message))

    def _serve_donghua_form(self, build: bool):
        """东华数据集页的表单：预检（preview）或保存（build），都代理到 8095。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(max(0, n)).decode("utf-8", "replace")
        f = {k: v[-1] for k, v in parse_qs(raw).items()}
        payload = {"name": f.get("name") or None,
                   "cv_root": f.get("cv") or "",
                   "eis_root": f.get("eis") or "",
                   "lsv_root": f.get("lsv") or ""}
        for k in ("hc_mg", "area_cm2"):
            if f.get(k):
                try:
                    payload[k] = float(f[k])
                except ValueError:
                    pass
        if build:
            _res, err = _donghua_post("/api/datasets/build", payload)
            if not err:
                self._redirect("/donghua")
                return
            preview = None
        else:
            preview, err = _donghua_post("/api/datasets/preview", payload)
        cat = _donghua_json("/api/catalog")
        ds = _donghua_json("/api/datasets")
        self._send(ui_ai.render_donghua(self.data_dir, self.share_dir, cat, ds,
                                        form=f, preview=preview, error=err or ""))

    def _redirect(self, loc: str):
        self._send(b"", 302, "text/plain; charset=utf-8", {"Location": loc})

    def _serve_echarts(self):
        """提供本地 ECharts 库 —— 这样打开页面的人**不需要外网**。"""
        if not ECHARTS_FILE.exists():
            self._send(b"/* echarts.min.js not found */", 404,
                       "application/javascript; charset=utf-8")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript; charset=utf-8")
        self.send_header("Content-Length", str(ECHARTS_FILE.stat().st_size))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(ECHARTS_FILE.read_bytes())

    def _serve_ui_asset(self, name: str):
        """新前端的共享 CSS/JS。白名单，只允许 assets/ui 下的两个文件。"""
        name = name.split("?", 1)[0]
        types = {"app.css": "text/css; charset=utf-8",
                 "app.js": "application/javascript; charset=utf-8"}
        if name not in types:
            self._send(b"not found", 404, "text/plain; charset=utf-8")
            return
        path = paths.ASSETS_DIR / "ui" / name
        try:
            data = path.read_bytes()
        except OSError:
            self._send(b"/* ui asset not found */", 404, types[name])
            return
        # no-store：重构期改样式不用清缓存；稳定后可以换成版本化缓存。
        self._send(data, 200, types[name])

    def _download(self, data: bytes, filename: str, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # filename* 带 UTF-8 —— 中文文件名要这样传，否则浏览器存成乱码
        self.send_header("Content-Disposition",
                         f"attachment; filename*=UTF-8''{quote(filename)}")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _export(self, q: dict):
        """导出图片（SVG）或逐圈数据（CSV）—— **和网页同一套口径**，现算。

        这一步就是把"出图"并进网页：之前要另外跑 figures.py，
        现在点按钮就行。SVG 用 figures_mpl 渲染（与报告同一套），保证口径一致。
        """
        channel = q.get("channel", "")
        testid = q.get("testid", "")
        what = q.get("what", "svg")
        rec = next((r for r in load_manifest(self.data_dir)
                    if str(r.get("channel")) == channel
                    and str(r.get("testid")) == testid), None)
        if rec is None:
            self._send(page("没找到", "<h1>没有这个数据集</h1>"), 404)
            return
        ddir = find_dataset_dirs(self.data_dir, rec)
        sp = (ddir / "steps.csv") if ddir else None
        if not sp or not sp.exists():
            self._send(page("没找到", "<h1>这个数据集没有 steps.csv</h1>"), 404)
            return
        try:
            cs = cycles_of(load_steps(sp), mass_g=MASS_G)
        except Exception as e:
            self._send(page("出错", f"<h1>算不出逐圈数据</h1><pre>{esc(e)}</pre>"), 500)
            return
        if not cs:
            self._send(page("没找到", "<h1>算不出逐圈数据（可能没有完整的充放电对）</h1>"), 404)
            return
        sp_bad = sp_implausible(cs)
        ce_bad = ce_never_healthy(cs)

        base = f"{channel}_test{testid}"
        # 导出的文件会**离开网页**（贴进 Word、发给别人），所以警告必须跟着文件走：
        # SVG 写进图里的说明框，CSV 写进表头注释。页面上的提示救不了别处的读者。
        outlier = retention_caveat(resolve_soh(self.data_dir, rec))
        caveat: list[str] = []
        if outlier:
            caveat = [f"注：第 1 圈疑似化成（预充）循环（容量是后续圈的 {outlier:.0f} 倍）",
                      "    首圈放电容量与首圈内阻要按化成解读",
                      "    （容量保持率不受影响：它的基准是第 4 圈）"]

        if what == "csv":
            buf = io.StringIO()
            buf.write(f"# 通道 {channel} / 测试 {testid} ｜ 逐圈指标 ｜ "
                      f"导出时间 {datetime.now().isoformat(timespec='seconds')}\n")
            buf.write("# 口径：容量/能量按圈把工步层的累计值求和；本表单位已换算为 mAh / mWh；"
                      "充电为正、放电为负。\n")
            buf.write("# 容量保持率 = 本圈放电容量 ÷ 第 1 圈放电容量 × 100。\n")
            buf.write(f"# 比容量 = 容量 ÷ 活性物质质量。质量取 **{MASS_G * 1000:g} mg**"
                      "——这是**某个样品的值，不是本测试实测的**，采集数据里没有质量字段。\n")
            if sp_bad is not None:
                buf.write(f"# ⚠ 本数据集最大比容量 {sp_bad:.0f} mAh/g 超过常见锂电正极量级"
                          "（≤300 mAh/g 左右），说明上面的质量不适用于本测试。\n")
                buf.write("# ⚠ 比容量两列**不要引用**；容量看 mAh 两列，趋势看形状。\n")
            if ce_bad is not None:
                buf.write(f"# ⚠ 整段测试最高库仑效率只有 {ce_bad:.1f}% —— "
                          "这颗电芯本身有问题（已确认），放电一直出不来。\n")
                buf.write("# ⚠ 此时「容量保持率」无论用哪一圈当基准都没有意义 —— "
                          "不要用它评价电芯，报告里应排除这一颗。\n")
            else:
                # 电芯本身有问题的数据集**不叠加**"换个基准就好"那条 ——
                # 后者会让人以为"改用第 2 圈当基准就有 100%，电池是好的"，自相矛盾。
                for line in caveat:
                    buf.write("# " + line + "\n")
            buf.write("# 带 # 的行是说明，不是数据；用 Excel 直接打开即可，"
                      "程序读取时请跳过（pandas 用 comment='#'）。\n")
            w = csv.writer(buf)
            w.writerow(["循环号", "充电容量(mAh)", "放电容量(mAh)",
                        "充电比容量(mAh/g)", "放电比容量(mAh/g)",
                        "库仑效率(%)", "能量效率(%)", "DCIR(mΩ)",
                        "容量保持率(% 基准=第1圈)"])
            for r in cs:
                w.writerow([
                    r["cycle"], f"{r['chg']:.6g}", f"{r['dis']:.6g}",
                    f"{r['chg_sp']:.6g}", f"{r['dis_sp']:.6g}",
                    "" if r["ce"] is None else f"{r['ce']:.4g}",
                    "" if r["ee"] is None else f"{r['ee']:.4g}",
                    "" if r["dcir_mohm"] is None else f"{r['dcir_mohm']:.6g}",
                    f"{r['retention']:.4g}" if r["retention"] is not None else "",
                ])
            # BOM 开头，Excel 打开不乱码
            self._download(("﻿" + buf.getvalue()).encode("utf-8"),
                           f"{base}_逐圈指标.csv", "text/csv; charset=utf-8")
            return

        # SVG：用 figures_mpl 渲染（与报告同一套；lazy import，控制台启动不背 matplotlib）
        import figures_mpl
        fig = figures_mpl.MplCycleChart(
            f"通道 {channel} / 测试 {testid}",
            "放电比容量 (mAh g⁻¹)", "库仑效率 (%)")
        xs = [r["cycle"] for r in cs]
        fig.add_right(xs, [r["ce"] for r in cs], "库仑效率")
        fig.add_left(xs, [r["dis_sp"] for r in cs], "放电比容量")
        # 说明一律放**图下方**（set_caption），不放图里 ——
        # 7 行说明压在图上会把前几十圈的曲线全盖住，而那正是
        # 「首圈是化成循环」这件事最该被看见的地方（实测踩过）。
        cap = [f"Neware BTS85　通道 {channel}",
               f"比容量按活性物质 {MASS_G * 1000:g} mg 换算（假设值，非本测试实测）"
               "　0.1C 化成 3 圈 → 1C 老化　扣式电池  截止 2.5 / 0.5 V  25 ℃"]
        if sp_bad is not None:
            cap.append(f"⚠ 本图最大比容量 {sp_bad:.0f} mAh/g 超出常见正极量级，"
                       "质量假设不适用 —— 只看曲线形状，不要引用比容量的数值")
        if ce_bad is not None:
            cap.append(f"⚠ 整段测试最高库仑效率只有 {ce_bad:.1f}% —— "
                       "这颗电芯本身有问题（已确认），放电一直出不来；"
                       "容量保持率无论用哪一圈当基准都没有意义")
        else:
            # 电芯本身有问题的数据集**不叠加**"换个基准就好"那条 ——
            # 后者会让人以为"改用第 2 圈当基准就有 100%，电池是好的"，自相矛盾。
            cap += caveat
        fig.set_caption(cap)
        self._download(fig.svg().encode("utf-8"), f"{base}_容量与效率.svg",
                       "image/svg+xml; charset=utf-8")

    def _sse(self, events):
        """**真流式**：边收边发（SSE = text/event-stream）。

        ★ 必须 HTTP/1.1 + chunked：HTTP/1.0 那种"读到连接关闭为止"会被浏览器/中间层
          整段缓存住 —— 那就又变回"等整段回来才显示"了。
        ★ 客户端断开（BrokenPipe/Reset）**不算错误**：agent 那一轮会在盒子上继续跑，
          用户再问一次就好（QwenPaw 自己也有 reconnect，将来可以接）。
        """
        self.protocol_version = "HTTP/1.1"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for name, payload in events:
                body = "event: " + name + "\ndata: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
                chunk = body.encode("utf-8")
                self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _mcp(self):
        """MCP（动作工具）入口 —— **协议与工具都在 mcp_actions.py**，这里只做收发。

        ★ 只读、白名单、审计都在那一层；本路由不认识任何"动作"，也不做任何判断。
        ★ 回一个 JSON（MCP 的 streamable HTTP 允许 JSON 响应；我们不用它做流式）。
        ★ 鉴权在最前面（见下）：**没有 token 文件时等同于开放**，旧部署升级代码
          不会突然断；有 token 文件则必须带 `X-Lab-Token`。
        """
        # ------------------------------------------------------------------
        # 可选共享 token（P0-5）。为什么放在解析 JSON **之前**：
        #   鉴权不该依赖请求体是否合法 —— 否则"发一段垃圾就能试出对方在不在"
        #   这类探测会绕过闸门先走到协议层。
        # 为什么**先读掉 body 再回 401**：照 `/neware/grid/api/channels/` 那条的
        #   处理 —— 不读就把连接直接关掉，客户端（QwenPaw / 别人的 MCP 客户端）
        #   只看到"连接被重置"，会误判成我们的服务挂了、进而整条链路重试。
        # ------------------------------------------------------------------
        if not mcp_auth.check(self.headers):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 0:
                    self.rfile.read(min(n, 65536))
            except (ValueError, OSError):
                pass
            self._json({"error": "unauthorized"}, 401)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            msg = json.loads((self.rfile.read(n) or b"{}").decode("utf-8"))
        except (ValueError, OSError):
            self._json({"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "请求体不是合法 JSON"}}, 400)
            return
        # ★ 审计里的"客户端"：只记 User-Agent（MCP 请求里**没有**用户/会话身份，
        #   别把它写成"审计到人"）。它不参与任何判断，取不到也不影响。
        _ua = (self.headers.get("User-Agent") or "").strip()[:60]
        resp = mcp_actions.handle(msg, self.data_dir, client=_ua)
        if resp is None:                     # 通知：按协议不回包（202 Accepted 最省事）
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(resp)

    def _json(self, obj, code: int = 200):
        self._send(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"),
                   code, "application/json; charset=utf-8")

    def _serve_asr(self):
        """POST /ai/asr：一段 WAV → 文字（**只读动作**：不写数据、不动设备）。

        状态码是契约（前端只认这几种）：415 不是 audio/wav｜413 太长｜422 WAV 不合规｜
        503 没安装/忙｜504 超时｜502 识别进程失败｜200 {"text","elapsed_s"}。
        """
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "audio/wav":
            self._json({"error": "只收 audio/wav"}, 415)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        # ★ 先看**声明的**长度再读 body：超限时一个字节都不读
        #   （先读进来再拒绝，等于白扛一份几十 MB 的内存）
        if n < 0 or n > ASR_MAX_BYTES:
            self._json({"error": "录音太长了（最多约 60 秒）"}, 413)
            return
        body = self.rfile.read(n)
        why = _asr_check_wav(body)
        if why:
            self._json({"error": why}, 422)
            return
        if not ASR_LOCK.acquire(timeout=ASR_WAIT_S):
            self._json({"error": "语音识别忙，请稍后再试"}, 503)
            return
        try:
            self._json(_asr_transcribe(body), 200)
        except RuntimeError as exc:
            # RuntimeError(消息, 状态码) —— 两个参数是我们自己的约定，缺了就按 502
            msg, code = exc.args if len(exc.args) == 2 else (str(exc), 502)
            self._json({"error": msg}, code)
        finally:
            ASR_LOCK.release()

    # -- 智能问答：会话（P1 纯后端；页面在 P2 接） ---------------------------

    def _chat_store(self) -> "chat_sessions.ChatStore":
        """会话目录 = `runtime/chat_sessions/`（data_dir 是 `runtime/data`）。

        单独一个目录，不写进 `data/` —— 那里是桶 + manifest + grid_live 的契约。
        """
        return chat_sessions.ChatStore(Path(self.data_dir).parent / "chat_sessions")

    def _read_json_object(self, limit: int = CHAT_BODY_LIMIT) -> dict:
        """读 POST 的 JSON 对象；坏 JSON / 空 body / 超限都抛 ValueError（路由回 400）。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            raise ValueError("请求体是空的")
        # ★ 先看声明的长度再读：超限时一个字节都不读
        if n > limit:
            raise ValueError(f"请求体太大（最多 {limit // 1024}KB）")
        try:
            obj = json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("请求不是合法 JSON") from None
        if not isinstance(obj, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return obj

    def _serve_sessions_create(self):
        """POST /ai/sessions：建会话（sid 由服务端发，标题 = 首问截断）。"""
        try:
            body = self._read_json_object()
            meta = self._chat_store().create(str(body.get("question") or ""),
                                             str(body.get("device") or ""))
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        except OSError as exc:
            self._json({"ok": False, "error": f"会话存不下来：{exc}"}, 500)
            return
        self._json({"ok": True, "sid": meta["sid"], "title": meta["title"],
                    "device": meta["device"], "created_at": meta["created_at"]})

    def _serve_sessions_list(self):
        """GET /ai/sessions：历史会话（updated_at 倒序）。"""
        try:
            sessions = self._chat_store().list()
        except OSError as exc:
            self._json({"ok": False, "error": f"读不了会话目录：{exc}"}, 500)
            return
        self._json({"ok": True, "sessions": sessions})

    def _serve_sessions_rename(self):
        """POST /ai/sessions/rename：改标题（只重写第一行）。"""
        try:
            body = self._read_json_object()
            sess = self._chat_store().rename(str(body.get("sid") or ""),
                                             str(body.get("title") or ""))
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        except OSError as exc:
            self._json({"ok": False, "error": f"改名失败：{exc}"}, 500)
            return
        if sess is None:
            self._json({"ok": False, "error": "没有这个会话"}, 404)
            return
        self._json({"ok": True, "session": sess})

    def _serve_sessions_delete(self):
        """POST /ai/sessions/delete：删会话（unlink）。"""
        try:
            body = self._read_json_object()
            ok = self._chat_store().delete(str(body.get("sid") or ""))
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        except OSError as exc:
            self._json({"ok": False, "error": f"删除失败：{exc}"}, 500)
            return
        self._json({"ok": bool(ok)})

    def _serve_sessions_messages(self, q: dict):
        """GET /ai/sessions/messages?sid=：该会话全部消息。"""
        sid = (q.get("sid") or "").strip()
        if not sid:
            self._json({"ok": False, "error": "缺少 sid"}, 400)
            return
        try:
            msgs = self._chat_store().messages(sid)
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        except OSError as exc:
            self._json({"ok": False, "error": f"读不了会话：{exc}"}, 500)
            return
        self._json({"ok": True, "messages": msgs})

    def _serve_ai_figure(self, name: str):
        """只发图目录底下的 .svg（白名单 / 防穿越全在 ui_ai.figure_rel 里）。

        ★ 越权名字一律 404 —— 这里**绝不**自己去拼路径，只认 figure_rel 解析出来的那个文件。
        """
        p = ui_ai.figure_rel(self.share_dir, name)
        if p is None:
            self._send(page("没找到", "<h1>没有这张图</h1>"), 404)
            return
        try:
            data = p.read_bytes()
        except OSError:
            self._send(page("读不了", "<h1>读不了这张图</h1>"), 404)
            return
        # ★ 直接用浏览器导航到本路由时，SVG 会拿到**顶层上下文、且与控制台同源**。
        #   今天这些 SVG 都是 figures.py 生成的（文本过了 esc），但共享目录可写 ——
        #   nosniff + 关掉脚本/外链，让"将来某个生产者写了裸 SVG"没有立足点。
        self._send(data, 200, "image/svg+xml; charset=utf-8",
                   {"X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    def do_GET(self):
        u = urlparse(self.path)
        path, q = u.path, {}
        if u.query:
            for kv in u.query.split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    q[k] = unquote(v)

        if path == "/":
            dong = _donghua_json("/api/health")
            cat = _donghua_json("/api/catalog") if dong else None
            _sum = (cat or {}).get("summary") or {}
            from ui.pages import portal as ui_portal
            self._send(ui_portal.render(Path(self.data_dir), self.share_dir,
                       {"online": bool(dong), "roots": _sum.get("roots") or 0,
                        "scanned_at": _sum.get("scanned_at")}))
        elif path == "/today":
            dong = _donghua_json("/api/health")
            cat = _donghua_json("/api/catalog") if dong else None
            _sum = (cat or {}).get("summary") or {}
            from ui.pages import today as ui_today
            self._send(ui_today.render(Path(self.data_dir), self.share_dir,
                       {"online": bool(dong), "roots": _sum.get("roots") or 0,
                        "scanned_at": _sum.get("scanned_at")}))
        elif path == "/neware":
            from ui.pages import qa as ui_qa
            self._send(ui_qa.render(Path(self.data_dir), self.share_dir))
        elif path == "/neware/experiments":
            from ui.pages import experiments as ui_exp
            self._send(ui_exp.render(Path(self.data_dir), self.share_dir))
        elif path == "/neware/devices/bts":
            from ui.pages import device_bts
            try:
                self._send(device_bts.render(Path(self.data_dir)))
            except (OSError, ValueError) as exc:
                self._send(f"看板页面缺失：{exc}".encode("utf-8"), 500,
                           "text/plain; charset=utf-8")
        elif path == "/neware/devices/bts214":
            from ui.pages import device_bts214
            try:
                self._send(device_bts214.render(Path(self.data_dir)))
            except (OSError, ValueError) as exc:
                self._send(f"看板页面缺失：{exc}".encode("utf-8"), 500,
                           "text/plain; charset=utf-8")
        elif path == "/neware/devices/dh":
            from ui.pages import device_dh
            self._send(device_dh.render(Path(self.data_dir),
                                        bool(_donghua_json("/api/health"))))
        elif path == "/neware/datasets/neware":
            from ui.pages import datasets_neware
            self._send(datasets_neware.render(Path(self.data_dir), self.share_dir))
        elif path == "/neware/datasets/neware214":
            # 214 是独立板块：只列 27-214-* 的归档数据（本期 collect=none，通常为空）。
            from ui.pages import datasets_neware214
            self._send(datasets_neware214.render(Path(self.data_dir), self.share_dir))
        elif path == "/neware/datasets/donghua":
            from ui.pages import datasets_donghua
            cat = _donghua_json("/api/catalog")
            ds = _donghua_json("/api/datasets") if cat else None
            self._send(datasets_donghua.render(Path(self.data_dir), bool(cat), cat, ds))
        elif path == "/ui-preview" and UI_PREVIEW_ENABLED:
            from ui.pages import preview as ui_preview
            self._send(ui_preview.render(Path(self.data_dir)))
        elif path == "/neware/analysis":
            # ★ 数据分析工作台（正式页）：套平台外壳、保留 208px 侧栏。
            #   数据全部来自桶里的 steps.csv 现算（不读 manifest 缓存的圈数），
            #   只读 —— 不改报告链路、不改数据桶、不碰测试机。
            #   `ds` / `cmp` 都是 `channel|testid`（testid 不唯一，必须带通道）。
            self._send(ui_analysis.render_analysis(
                self.data_dir, q.get("ds", ""), q.get("cmp", "")))
        elif path == "/neware/data":
            # 兼容入口：内容一字未动，外壳换成 v2（不再从导航链接过来）。
            self._send(render_home(self.data_dir, self.share_dir))
        elif path in ("/neware/grid", "/neware/grid/"):
            # 八通道看板已整段内联进 v2 设备页；旧独立页只做重定向。
            self._redirect("/neware/devices/bts")
        elif path in ("/neware/grid/start", "/neware/grid/start/"):
            # ★ 任务页：无侧栏；只配置、不下发（确认启动在 S3 前禁用）。
            try:
                start_page = ui_start.render_start(Path(self.data_dir),
                                                   q.get("channel", ""))
            except ValueError as exc:
                self._send(f"启动页：{exc}。请从运行台的通道卡进入。".encode("utf-8"),
                           400, "text/plain; charset=utf-8")
                return
            self._send(start_page, 200, "text/html; charset=utf-8")
        elif path == "/neware/grid/api/battery-list":
            # 不带 instrument = 老 8 路（与 v1.8 一致）；带 = 只回该设备。
            self._json(self._grid_snapshots((q.get("instrument") or "").strip() or None))
        elif path == "/neware/grid/api/config":
            self._json({"channels": list(grid_live.LIVE_CHANNELS),
                        "controlEnabled": False, "refreshMs": 1000,
                        "source": "collector", "staleAfterS": grid_live.STALE_AFTER_S})
        elif path == "/neware/grid/api/control/config":
            self._serve_control_config()
        elif path == "/neware/grid/api/control/result":
            self._serve_control_result(q.get("id", ""))
        elif path == "/neware/grid/api/startstop/config":
            self._serve_startstop_config()
        elif path == "/neware/grid/api/startstop/result":
            self._serve_startstop_result(q.get("id", ""))
        elif path == "/neware/grid/api/startparams":
            self._serve_startparams(q.get("channel", ""))
        elif path == "/neware/reports/donghua":
            from ui.pages import reports_donghua
            jobs = _donghua_json("/api/jobs")
            self._send(reports_donghua.render(Path(self.data_dir),
                                              jobs is not None, jobs))
        elif path == "/neware/reports":
            from ui.pages import reports as ui_reports
            self._send(ui_reports.render(Path(self.data_dir), self.share_dir))
        elif path == "/donghua/chat":
            self._send(ui_ai.render_donghua_chat(
                Path(self.data_dir), _donghua_json("/api/datasets")))
        elif path in (DH_WORK_PREFIX, DH_WORK_PREFIX + "/"):
            self._serve_donghua_workbench(q.get("job", ""))
        elif path == DH_WORK_PREFIX + "/frame":
            self._serve_donghua_frame()
        elif path.startswith(DH_STATIC_PREFIX):
            self._serve_donghua_static(path[len(DH_STATIC_PREFIX):])
        elif path.startswith(DH_API_PREFIX):
            self._proxy_donghua_api(u, "GET")
        elif path == "/donghua/reports":
            jobs = _donghua_json("/api/jobs")
            self._send(ui_ai.render_donghua_reports(self.data_dir, self.share_dir, jobs))
        elif path == "/donghua":
            # 东华工作台已由 v2 设备页 iframe 承载；旧入口只做重定向。
            self._redirect("/neware/devices/dh")
        elif path == "/reports":
            self._redirect("/neware/reports")
        elif path.startswith("/assets/ui/"):
            self._serve_ui_asset(path[len("/assets/ui/"):])
        elif path == ECHARTS_ROUTE:
            self._serve_echarts()
        elif path == "/health":
            self._json({"ok": True, "version": VERSION})
        elif path == "/api/overview":
            self._json({"status": load_status(self.data_dir),
                        "datasets": load_manifest(self.data_dir)})
        elif path == "/export":
            self._export(q)
        elif path == "/neware/dataset":
            self._show_dataset(q.get("channel", ""), q.get("testid", ""))
        elif path == "/dataset":
            self._redirect("/neware/dataset" + (("?" + u.query) if u.query else ""))
        elif path == "/ai":
            self._redirect("/neware")
        elif path == "/ai/chat":
            # ★ 规则版后端（关键词指路）—— 现在的定位是**降级路径**：
            #   agent 不可用（连不上/它自己失败）时，前端退回到这里，行为一字未改。
            self._json(ui_ai.chat_reply(q.get("q", "")))
        elif path == "/ai/sessions":
            # ★ 历史会话列表（P1 只给接口；P2 侧栏面板来取）。
            self._serve_sessions_list()
        elif path == "/ai/sessions/messages":
            # ★ 某个会话的全部消息（历史回放）。
            self._serve_sessions_messages(q)
        elif path == "/ai/ask":
            # ★ 真问答：转给盒子上的 agent，把它的回答**逐字**流回来（只读问答，不触发动作）。
            #   ★ P1：服务端同时把这一问/这一答落盘（浏览器不用 POST 消息）。
            self._sse(ai_ask_events(q.get("q", ""), q.get("sid", ""),
                                    store=self._chat_store(),
                                    device=q.get("device", "")))
        elif path == "/ai/run":
            # ★ 只读页面：进度页骨架（Task 6 填内容）。**起任务**是 POST 那条。
            self._send(ui_ai.render_ai_run(self.data_dir, self.share_dir, q))
        elif path == "/ai/fig":
            # ★ 转发报告图（只读，白名单在 ui_ai.figure_rel：只能读 图/ 底下的 .svg）。
            self._serve_ai_figure(q.get("name", ""))
        elif path == "/ai/figs":
            # ★ 当前有哪些图 + **中文图题**，而且按报告里的图序排好 ——
            #   原来只回文件名（页面用文件名当图注、还按字母序排，跟报告对不上）。
            self._json({"figs": ui_ai.fig_ordered(self.share_dir)})
        elif path == "/ai/pending":
            # ★ 待确认的"生成报告"请求（agent 只能登记，见 mcp_actions.tool_request_report）。
            #   首页每几秒问一次；有就弹确认条。**这里只读**，什么都不启动。
            pend = mcp_actions.read_pending(self.data_dir)
            st = report_state(self.data_dir)
            self._json({"pending": pend, "running": st.get("state") == "running"})
        elif path == "/ai/agent/health":
            # ★ 助手健康快照（只读）。默认只查配置，**不打扰模型**；
            #   `?deep=1` 才追加工具调用探针（短超时，超时就报 ok=false）。
            #   连不上也返回 200 + ok=false —— 首页要能显示「助手不可达」。
            _deep = (q.get("deep") or "").strip().lower() in ("1", "true", "yes")
            self._json(agent_health_snapshot(deep=_deep))
        elif path == "/report/status":
            self._json(report_status(self.data_dir, self.share_dir, int(q.get("since") or 0)))
        elif path == "/report/file":
            # ★ 四个通道都要转发 —— 早先这里只传 a/b，服务端拼出的文件名少两段，
            #   于是链接明明带了 c/d 却报 404（查了半天才发现是路由把它们吃了）。
            self._serve_report(q.get("a", ""), q.get("b", ""),
                               q.get("c", ""), q.get("d", ""),
                               dl=bool(q.get("dl")))
        elif path == "/report/raw":
            # ★ 历史归档**按文件名直开**：归档名带时间戳，通道还原不回去 ——
            #   走 /report/file 会掉进"退最新一份"，点历史却打开最新（正是要修的毛病）。
            self._serve_report_raw(q.get("name", ""), dl=bool(q.get("dl")))
        else:
            self._send(page("没找到", "<h1>404</h1><p><a href='/ai'>回到首页</a></p>"), 404)

    def _show_dataset(self, channel: str, testid: str):
        rec = next((r for r in load_manifest(self.data_dir)
                    if str(r.get("channel")) == channel
                    and str(r.get("testid")) == testid), None)
        if rec is None:
            self._send(page("没找到", "<h1>没有这个数据集</h1>"
                                       "<p><a href='/ai'>回到首页</a></p>"), 404)
            return
        self._send(render_dataset(self.data_dir, rec))

    def _serve_report(self, a: str, b: str, c: str = "", d: str = "",
                      dl: bool = False):
        """把生成好的报告 HTML 发给浏览器。

        dl=False → 直接在浏览器里看（「打开报告」）；dl=True → 存成文件（「下载报告」）。
        """
        if not self.share_dir or not a or not b:
            self._send(page("没找到", "<h1>还没有报告</h1>"), 404)
            return
        # ★ 找文件的规则与 report_status() **共用同一份**（find_report）——
        #   两边各写一套就会出现"报告出好了、按钮却不出来"（实测踩过）。
        f = find_report(self.share_dir, a, b, c, d)
        if f is None:
            self._send(page("没找到", "<h1>还没有生成过报告</h1>"), 404)
            return
        try:
            data = f.read_bytes()
        except OSError as exc:
            self._send(page("读不了", f"<h1>{exc}</h1>"), 500)
            return
        if dl:
            self._download(data, f.name, "text/html; charset=utf-8")
        else:
            self._send(data, 200, "text/html; charset=utf-8")

    def _serve_report_raw(self, name: str, dl: bool = False):
        """按**文件名**发一份报告（历史归档用；`GET /report/raw?name=…`）。

        ★ 为什么不走 find_report：归档名里带时间戳，通道还原不回去；而 find_report
          找不到精确名会**退最新一份** —— 点历史那份却打开最新的，正是这个功能要修的毛病。
        ★ 安全（`name` 来自查询串，等于用户输入）：
          ① 只认 basename —— 挡住 `../x`、`a/b`、`a\\b`，否则就是一个任意路径参数；
          ② 只认报告名 `SOH分析报告*.html` —— 那片目录里还躺着模板、CSV、日志；
          ③ 只找**报告目录顶层**，且 resolve() 后父目录必须就是其中一个报告目录
             （共享目录可写，一个指到外面的符号链接也不该被发出去）。
        """
        if not self.share_dir:
            self._send(page("没找到", "<h1>还没有报告</h1>"), 404)
            return
        name = (name or "").strip()
        bad = (not name or name != Path(name).name
               or "/" in name or "\\" in name or ".." in name
               or not (name.startswith("SOH分析报告") and name.endswith(".html")))
        if bad:
            # ★ 400 而不是 404：这是"参数不合法"，不是"文件不在这里"。
            self._send(page("打不开", "<h1>文件名不对</h1>"), 400)
            return
        share = Path(self.share_dir)
        bases = {d.resolve() for d in report_dirs(share)}
        f = None
        for dr in report_dirs(share):
            cand = dr / name
            try:
                if cand.is_file():
                    f = cand.resolve()
                    break
            except OSError:
                continue
        if f is None or f.parent not in bases:
            self._send(page("没找到", "<h1>没有这份报告</h1>"), 404)
            return
        try:
            data = f.read_bytes()
        except OSError as exc:
            self._send(page("读不了", f"<h1>{exc}</h1>"), 500)
            return
        if dl:
            self._download(data, f.name, "text/html; charset=utf-8")
        else:
            self._send(data, 200, "text/html; charset=utf-8")

    def do_POST(self):
        u0 = urlparse(self.path)
        q0 = {}
        if u0.query:
            for kv in u0.query.split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    q0[k] = unquote(v)
        # ★ 看板控制：平台里**绝不提供**。显式 404，并先把 body 读掉，
        #   免得客户端只看到连接被重置、误以为服务出了别的问题。
        if u0.path.startswith("/neware/grid/api/channels/"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 0:
                    self.rfile.read(min(n, 4096))
            except (ValueError, OSError):
                pass
            self._json({"error": "not found"}, 404)
            return
        if u0.path == "/neware/grid/api/control":
            self._serve_control_submit()
            return
        if u0.path == "/neware/grid/api/startstop":
            self._serve_startstop_submit()
            return
        if u0.path == DH_WORK_PREFIX + "/start":
            self._serve_donghua_start()
            return
        if u0.path.startswith(DH_API_PREFIX):
            self._proxy_donghua_api(u0, "POST")
            return
        if u0.path == "/donghua/preview":
            self._serve_donghua_form(False)
            return
        if u0.path == "/donghua/build":
            self._serve_donghua_form(True)
            return
        if u0.path == "/ai/run":
            # ★ 首页浮层确认后走这里：与 /report/start 同一个 report_start()，
            #   校验与"一次只准一个"的规矩完全共用（不另起一套）。
            _a, _b = q0.get("a", "").strip(), q0.get("b", "").strip()
            _c, _d = q0.get("c", "").strip(), q0.get("d", "").strip()
            # ★ 两个入口（这里 / 对话确认）共用同一套通道校验；否则同一个请求
            #   走按钮能起、走对话被拒，或者反过来（2026-10-26 用户要求一致）。
            _vok, _vmsg = validate_report_choice(self.data_dir, _a, _b, _c, _d)
            if not _vok:
                self._json({"ok": False, "msg": _vmsg})
                return
            ok, msg = report_start(self.data_dir, self.share_dir,
                                   _a, _b, "auto", _c, _d)
            # ★ 成功时把真正起跑的四个通道回给前端：两个入口都据此拼同一个
            #   /ai/run?a=..&b=..&c=..&d=..，不再各自拼（对话那条曾漏参数）。
            payload = {"ok": ok, "msg": msg}
            if ok:
                payload.update({"a": _a, "b": _b, "c": _c, "d": _d})
            self._json(payload)
            return
        if u0.path == "/ai/report-approve":
            # ★★ 人点了「开始生成」——**这才是真正开跑的唯一入口**（agent 那条路到不了这里）。
            #   通道一律**重新校验**（不信任请求文件里的东西）：拿 mcp_actions 那套规则再验一遍，
            #   通过才交给 report_start（它还有自己的校验 + 一次只准一个）。
            pend = mcp_actions.read_pending(self.data_dir)
            if not pend:
                self._json({"ok": False, "msg": "这个请求已经处理过了（或已过期）。"})
                return
            # ★ 四颗都要：两条对（长循环 a/b、倍率 c/d）—— 只给两颗会出一份**没有倍率那对**
            #   的报告，而闸门抓不到（不是占位符）。实测踩过（用户一眼看出来的）。
            four = [str(pend.get(k, "")).strip() for k in ("ch_a", "ch_b", "ch_c", "ch_d")]
            # ★ 与按钮入口共用同一套校验（四颗、不重复、真存在）。
            _vok, _vmsg = validate_report_choice(self.data_dir, *four, require_four=True)
            if not _vok:
                mcp_actions.clear_pending(self.data_dir)
                self._json({"ok": False, "msg": _vmsg})
                return
            # ★ source 必须是入口脚本认的那三个值之一（否则它当场 rc=2）；谁提的另记
            ok, msg = report_start(self.data_dir, self.share_dir, four[0], four[1], "auto",
                                   ch_c=four[2], ch_d=four[3], requested_by="agent")
            payload = {"ok": ok, "msg": msg}
            if ok:
                mcp_actions.clear_pending(self.data_dir)
                payload.update({"a": four[0], "b": four[1], "c": four[2], "d": four[3]})
            self._json(payload)
            return
        if u0.path == "/ai/report-reject":
            # 人点了「先不用」——把请求删掉，什么都不做
            mcp_actions.clear_pending(self.data_dir)
            self._json({"ok": True, "msg": "已忽略这个请求。"})
            return
        if u0.path == "/ai/cancel":
            # ★ 取消正在跑的报告任务（进度页那个按钮走这里）。核对 + 拒杀 pid<=1
            #   的规矩都在 report_cancel() 里，这里只转发。
            ok, msg = report_cancel(self.data_dir, self.share_dir)
            self._json({"ok": ok, "msg": msg})
            return
        if u0.path == "/ai/asr":
            # ★ 语音输入：一段 WAV → 文字。放在 /mcp 之前 —— 它不碰任何数据/动作。
            self._serve_asr()
            return
        if u0.path == "/ai/sessions":
            self._serve_sessions_create()
            return
        if u0.path == "/ai/sessions/rename":
            self._serve_sessions_rename()
            return
        if u0.path == "/ai/sessions/delete":
            self._serve_sessions_delete()
            return
        if u0.path == "/mcp":
            self._mcp()
            return
        if u0.path == "/report/start":
            ok, msg = report_start(self.data_dir, self.share_dir, q0.get("a", "").strip(),
                                   q0.get("b", "").strip(),
                                   q0.get("source", "auto").strip() or "auto",
                                   q0.get("c", "").strip(), q0.get("d", "").strip())
            self._json({"ok": ok, "msg": msg})
            return
        if urlparse(self.path).path != "/refresh":
            self._send(page("没找到", "<h1>404</h1>"), 404)
            return
        if not self.share_dir:
            self._send(render_home(self.data_dir, None,
                                   "没有配置共享目录，无法刷新。"
                                   "请用 --share-dir 指定后重启。"), 400)
            return
        ok, out = run_make_share(self.data_dir, self.share_dir)
        head = "共享数据已刷新。" if ok else "刷新失败，下面是原始输出："
        self._send(render_home(
            self.data_dir, self.share_dir,
            f"{head}\n\n{out.strip()[:1500]}"))

    def do_DELETE(self):
        u = urlparse(self.path)
        if u.path.startswith(DH_API_PREFIX):
            self._proxy_donghua_api(u, "DELETE")
            return
        self._json({"error": "not found"}, 404)


def run_make_share(data_dir: Path, share_dir: Path) -> tuple[bool, str]:
    """调 make_share.py 重新生成共享目录。

    --force：共享目录本来就是派生产物，刷新就是要覆盖它。
    """
    script = paths.APP_DIR / "make_share.py"
    if not script.exists():
        return False, f"找不到 {script}"
    cmd = [sys.executable, str(script),
           "--data-dir", str(data_dir), "--share-dir", str(share_dir), "--force"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "执行超时（300 秒）"
    return r.returncode == 0, (r.stdout or "") + (r.stderr or "")


def short_channel(key: str) -> str:
    """27-188-10-1 → 10-1（报告脚本与产物名都用短名）。"""
    parts = str(key).split("-")
    return "-".join(parts[2:]) if len(parts) == 4 else str(key)


# ---------------------------------------------------------------------------
# 生成报告：起一个后台任务 + 跟读它的日志（网页上点按钮用）
#
# ★ 这里**只起进程、只读日志**，报告链路本身一个字不改。
#   进度靠日志里的阶段标记点亮 —— 那些标记是 换通道出报告.sh / 出报告.sh
#   自己打印的，所以进度显示和报告逻辑天然同步，不会"改了一边忘另一边"。
# ---------------------------------------------------------------------------
# ★ 这两个文件**不能放在 报告任务/ 里面** —— 报告程序第一步就是 rmtree 重建那个目录，
#   会把它们清掉（实测：任务在跑、日志和状态却查不到）。放数据目录外面的 logs/。
#   （产物目录名不在这里写死 —— 唯一出处是 ui_ai.REPORT_DIRS，见 report_dirs()。）
REPORT_LOG_NAME = "报告生成.log"
REPORT_STATE_NAME = "报告生成.json"

# 报告"停滞"阈值（秒）：任务还写着 running、日志却这么久没更新，就当它卡住了。
# ★ 为什么用环境变量：35B 只有一条执行槽，模型排队时间会随别人的请求变长；
#   阈值要能按现场调整，不该为了改一个数去改代码、重新部署。
# ★ 它只产出"提示"，**绝不改 state / rc / finished** —— 判死仍由进程探活与日志收尾标记负责。
REPORT_STALL_S = int(os.environ.get("REPORT_STALL_S", "300"))

# ⚠ 元组第二个字段（"人话标签"）**已经没人消费**了：进度页的模块名现在来自
#   `ui_ai.MODULE_BY_MARK`（那边才是唯一出处），`report_status` 只回 stage 索引与日志行。
#   别拿这里的标签去显示 —— 它还写着旧说法（"AI 撰写判断正文"等），一用就把旧词带回界面。
REPORT_STAGES = [
    # ★ 2026-10-11：标签说"人话"（演示用），标记串必须与流水线实际打印的一致
    #   （改动任何一边都要同步另一边 —— selftest_console ⑧ 有断言钉着步数与首步）。
    ("✓ 报告工程已同步", "环境自检 · 数据同步"),
    ("── ① 重建任务包", "重建分析任务包"),
    ("── ① 程序段按最新数据重填", "按最新数据重填程序段"),
    ("── ② AI 撰写判断类章节", "AI 撰写判断正文"),
    ("── ③④ 校验", "自动校验 · 不合格回灌"),
    ("── ⑤ 渲染", "渲染报告"),
    ("── ③ 验收闸门", "验收闸门"),
]


def report_paths(data_dir: Path) -> tuple[Path, Path]:
    logs = data_dir.parent / "logs"
    return logs / REPORT_LOG_NAME, logs / REPORT_STATE_NAME


# ---------------------------------------------------------------------------
# 「正在写」：AI 那一步的正文，边收边写进任务包里的一个小文件
#
#   ★ 写入端在 `报告任务_脚手架/write_ai_sections.py`，那边叫 LIVE_REL，是**相对任务包**
#     的（`段落/_正在写.txt`）；这里要的是**相对共享目录**，所以前面接上任务包目录名。
#     两处必须对得上，否则页面**永远不出字**，而且从别处看不出来 ——
#     selftest_ui_ai 有一条断言钉住 "AI_LIVE_REL == (REPORT_TASK_DIR,) + LIVE_REL"。
# ---------------------------------------------------------------------------
REPORT_TASK_DIR = "报告任务"                 # 任务包目录名（report_build 的产物都在这儿）
AI_LIVE_REL = (REPORT_TASK_DIR, "段落", "_正在写.txt")
LIVE_MAX_CHARS = 300          # 只给页面看尾巴，别把整篇正文搬进每一秒的轮询
LIVE_FRESH_SECONDS = 5.0      # 超过这么久没更新就当"没有正在写的"（避免显示陈旧文本）


def live_text(share_dir: Path | None) -> str:
    """AI 那一步"正在写"的正文尾巴（给进度页显示用）。

    ★ 只读**尾部**、限长；文件不存在、或超过 5 秒没更新 → 返回空串。
    ★ 按**字节**读尾部再解码：中文一个字 3 字节，切在半个字上时用 replace 兜住，
      再把开头那个替换符去掉（否则页面会先蹦一个问号方块）。
    """
    if not share_dir:
        return ""
    p = Path(share_dir).joinpath(*AI_LIVE_REL)
    try:
        stt = p.stat()
    except OSError:
        return ""
    if time.time() - stt.st_mtime > LIVE_FRESH_SECONDS:
        return ""
    try:
        with open(p, "rb") as fh:
            if stt.st_size > LIVE_MAX_CHARS * 4:
                fh.seek(-LIVE_MAX_CHARS * 4, os.SEEK_END)
            raw = fh.read(LIVE_MAX_CHARS * 4 + 8)
    except OSError:
        return ""
    txt = raw.decode("utf-8", "replace")[-LIVE_MAX_CHARS:]
    return txt.lstrip("\ufffd")


def report_dirs(share_dir: Path) -> list[Path]:
    """产物可能落在这两个目录里（进行中那份 / 正式数据集那份）。

    ★ 目录名只有一份出处 = ui_ai.REPORT_DIRS（报告页也按它列文件）。
    """
    return [share_dir / d for d in ui_ai.REPORT_DIRS]


def find_report(share_dir: Path | None, a: str, b: str, c: str = "", d: str = "") -> Path | None:
    """按通道拼名字找产物；找不到才退**最新一份**（两处调用必须共用它）。

    ★ 只搜一个目录是不够的：正式数据集那份落在 `报告任务-正式数据集/`，
      进行中那份落在 `报告任务/` —— 只搜前者会 404、只搜后者会打开错的报告。
    ★ 正式数据集那份的文件名带 `-正式数据集` 后缀，光拼裸名找不到 —— 必须**也认带后缀的**，
      否则会掉进"退最新一份"，而最新那份很可能是**另一份**报告（等于又打开错的）。
    ★ a / b 必需（调用方给的名字至少要两颗通道），否则返回 None。
    """
    if not share_dir or not a or not b:
        return None
    nm = "_vs_".join([x for x in (a, b, c, d) if x])
    dirs = report_dirs(share_dir)
    for dr in dirs:
        for cand in (dr / f"SOH分析报告_{nm}.html",
                     dr / f"SOH分析报告_{nm}-正式数据集.html"):
            if cand.exists():
                return cand
    cands = sorted((p for dr in dirs for p in dr.glob("SOH分析报告*.html")),
                   key=lambda x: x.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


# ---------------------------------------------------------------------------
# 历史报告归档（2026-10-29 加）
#
# 为什么需要：产物名是**确定性**的（`SOH分析报告_<通道串>[-正式数据集].html`），同一组
# 通道每跑一次就盖掉上一份 ⇒ 报告库永远只剩最新一份（用户 2026-10-26 问过）。归档 =
# 起新任务**之前**把当前那份复制成带时间戳的文件，库里就能同时列出"当前 + 历史"。
#
# ★★ 为什么归档不写回 canonical 的同一个目录：`换通道出报告.sh` 的 TASK 就是
#   `报告任务/`，而 `report_build.py` 第一步是 `shutil.rmtree(报告任务)` 再重建任务包
#   （render.py 随后把新报告写回这里）。放进 `报告任务/` 的归档会在新任务启动后几秒内
#   被删掉 —— 那样"历史"只剩正式数据集那半，而**从结果上还看不出来**（页面上一切正常）。
#   所以归档统一落到另一个顶层报告目录（`报告任务-正式数据集/`）：它同样在
#   ui_ai.REPORT_DIRS 里（报告库的 glob 扫得到），又不会被这条流水线重建。
# ---------------------------------------------------------------------------
ARCHIVE_TS_FMT = "%Y%m%d_%H%M%S"


def _archive_dest_dir(share_dir: Path) -> Path:
    """归档落到哪个报告目录：**不是**会被报告生成器整目录重建的那一个。

    ★ 报告流水线只有一条（`换通道出报告.sh`），它重建的固定是 `报告任务/`；
      `报告任务-正式数据集/` 里的东西不会被动。
    ★ 万一报告目录只剩一个（配置被改过），退回它 —— 归档仍然写出，只是下次生成会清掉。
    """
    dirs = report_dirs(share_dir)
    for d in dirs:
        if d.name != REPORT_TASK_DIR:
            return d
    return dirs[0] if dirs else share_dir


def archive_existing_reports(share_dir: Path | None, ch_a: str, ch_b: str,
                             ch_c: str = "", ch_d: str = "") -> list[Path]:
    """把这两个/四个通道**当前的 canonical 报告**复制成带时间戳的历史归档。

    返回这次真正写出的归档路径（没有可归档的就返回空列表）。

    ★ **只复制、不删除也不改写 canonical**：新任务跑完会自己写一份新的，
      旧的那份已经在这里留下来了。
    ★ 归档名 = `SOH分析报告_<通道串>_<YYYYmmdd_HHMMSS>[-正式数据集].html`
      （时间戳插在 `.html` 前、`-正式数据集` 仍在最后 —— 与 canonical 同一套命名骨架，
      报告库的 `SOH分析报告*.html` glob 扫得到，ui_ai._report_link 也认得出它该直开）。
    ★ 同一秒内重复调用（理论上不会：一次只准一个任务）→ 追加 `~2`、`~3`…
      **绝不覆盖**已有归档：归档的意义就是不可变。
    ★ 用 copy2 保留原报告的 mtime：报告页那列"生成时间"说的是"这份报告什么时候出的"，
      而文件名里的时间戳说的是"什么时候被归档的"，两者本来就不一定是同一秒。
    ★ 任何一步失败只打警告并跳过 —— 历史是增强，不该挡住出报告。
    """
    if not share_dir or not ch_a or not ch_b:
        return []
    share = Path(share_dir)
    nm = "_vs_".join([x for x in (ch_a, ch_b, ch_c, ch_d) if x])
    stamp = datetime.now().strftime(ARCHIVE_TS_FMT)
    dest = _archive_dest_dir(share)
    made: list[Path] = []
    for src_dir in report_dirs(share):
        for tail in ("", "-正式数据集"):
            src = src_dir / f"SOH分析报告_{nm}{tail}.html"
            if not src.is_file():
                continue
            dst = None
            for i in range(1, 1000):
                sfx = "" if i == 1 else "~" + str(i)
                cand = dest / f"SOH分析报告_{nm}_{stamp}{sfx}{tail}.html"
                if not cand.exists():
                    dst = cand
                    break
            if dst is None:
                print(f"[WARN] 历史报告归档跳过（同名归档已达上限）：{src.name}",
                      file=sys.stderr)
                continue
            try:
                dest.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            except OSError as exc:
                print(f"[WARN] 历史报告归档失败（不影响本次生成）：{src} → {dst}：{exc}",
                      file=sys.stderr)
                continue
            made.append(dst)
    return made


# ★ 取消任务的收尾标记。report_cancel() 写完它才算"取消完成"；
#   report_state() **优先**认它 —— 见 report_state 里那段注释（僵尸进程的坑）。
CANCEL_MARK = "[CANCELLED]"


def _pid_is_report_task(pid: int, share_dir: Path | None, _proc: str = "/proc",
                        _pgid=None) -> bool:
    """这个 pid 到底是不是我们的报告任务？

    ★ 为什么不能用 `pkill -f`：那会连执行它的 ssh 会话一起杀掉（项目里踩过两次）。
    ★ 为什么不能只看 pidfile：pid 会被复用，可能杀到别人的进程。
    ★ 核对两件事（都比"子串命中"强）：
      ① cmdline 里**有一个参数**恰好指向本次那个入口脚本（`share_dir/换通道出报告.sh`）；
      ② 该 pid 是**自己的进程组组长**（`getpgid(pid) == pid`）—— report_start 用
         start_new_session=True 起的，所以成立；这条保证 killpg 打不到别人的组。
    ★ 读不到 /proc（非 Linux）一律 False —— 宁可拒绝取消，也不误杀。
    _proc/_pgid 只为测试注入（造假 /proc、模拟"它是自己进程组组长"）。
    """
    if pid <= 1:
        return False
    try:
        raw = Path(_proc, str(int(pid)), "cmdline").read_bytes()
        argv = [a for a in raw.split(b"\x00") if a]
    except (OSError, ValueError):
        return False
    want = str(Path(share_dir) / "换通道出报告.sh") if share_dir else ""
    if not want or not any(a.decode("utf-8", "replace") == want for a in argv):
        return False
    try:
        return (_pgid or os.getpgid)(pid) == pid   # 非 POSIX 没有 getpgid → 直接判否
    except (AttributeError, OSError):
        return False


def _kill_group(pid: int) -> None:
    """整组杀掉（report_start 用 start_new_session=True 起的，pgid == pid）。

    ★ 非 POSIX 平台**不做兜底**：Windows 上 os.kill 是无条件强杀（TerminateProcess），
      拿它当"退回单进程 kill"会把一个带身份校验的动作变成硬杀 —— 宁可不支持。
      生产是 Linux（Debian 12），这条路走不到。
    """
    if not hasattr(os, "killpg"):
        raise RuntimeError("取消任务需要 POSIX 的 killpg（本机不是 POSIX，已拒绝）")
    os.killpg(pid, signal.SIGTERM)


def report_cancel(data_dir: Path, share_dir: Path | None, _pid=None,
                  _verify=None, _kill=None) -> tuple[bool, str]:
    """取消正在跑的报告任务。_pid/_verify/_kill 只为测试注入，生产走默认。"""
    log_p, _state_p = report_paths(data_dir)
    st = report_state(data_dir)
    if st.get("state") != "running":
        return False, "现在没有任务在跑。"
    try:
        pid = int(_pid if _pid is not None else (st.get("pid") or 0))
    except (TypeError, ValueError, OverflowError):
        # 状态文件里的 pid 是脏值（"abc"/超大浮点/…）：明确拒绝，别让 int() 抛成 HTTP 500。
        return False, "状态文件里的任务 pid 读不出来，为安全起见不杀。"
    if pid <= 1:
        return False, "任务 pid 看着不对，为安全起见不杀。"
    # ★ 注入的 _verify 只吃 pid（"这个 pid 是不是我们的任务？"）；真实的
    #   _pid_is_report_task 还要 share_dir 去比对入口脚本路径，所以两者分开调。
    verified = _verify(pid) if _verify is not None else _pid_is_report_task(pid, share_dir)
    if not verified:
        return False, "这个 pid 不是本次报告任务（可能已经结束或被复用），为安全起见不杀。"
    try:
        (_kill or _kill_group)(pid)
    except (OSError, RuntimeError) as exc:
        return False, f"发信号失败：{exc}"
    # ★ 必须自己写收尾标记：进程被杀后可能变僵尸，而 kill(pid,0) 对僵尸**返回成功**
    #   ⇒ 只看"进程还在不在"会让状态永远卡在 running。日志标记是既有机制里最可靠的那条。
    try:
        with open(log_p, "a", encoding="utf-8") as fh:
            fh.write(f"\n{CANCEL_MARK} 已取消（pid {pid}）\n[DONE] rc=143\n")
    except OSError as exc:
        return False, f"已发取消信号，但写收尾标记失败：{exc}（状态可能仍显示进行中）"
    return True, "已取消本次分析。"


def _pid_alive(pid: int) -> bool:
    """某个 pid 现在还活着吗？（只做探测，**不许有副作用**）

    ★★ 为什么 Windows 要单独一条路：`os.kill(pid, 0)` 在那边**不是**"问内核它还活着吗"，
      它问的是"这个 pid 我还能不能开一个句柄"。父进程没回收的**已结束**进程，句柄照样能开 ——
      于是"已经死了的任务"被报成**活着**，`report_state` 就永远卡在 running
      （界面显示"进行中"、也不让再点第二次）。
      实测（2026-10-16，本地自检）：用旧写法对**已退出**的进程探测，返回 True（用例见
      `selftest_console.py ⑨`）。换成 GetExitCodeProcess 真问内核之后，同一条用例才绿。
      ⚠ 顺带纠正一个**我一开始猜错的机制**：`os.kill(pid, 0)` **并不会**把进程杀掉
        （拿 bash 子进程做心跳实测，kill 之后心跳照跳）—— 问题只在"死没死"报错，
        不在"会不会误杀"。所以别照着"它会误杀"去改别处。
      ⚠ 盒子是 Debian，`os.kill(pid, 0)` 在那边是纯探测、语义正确 —— **不动 Linux 分支**。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        return False                  # 脏 pid：不是"服务出错"，是"不是活着的任务进程"
    if os.name == "nt":
        return _pid_alive_win(pid)
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError, OverflowError, TypeError, ValueError):
        return False


def _pid_alive_win(pid: int) -> bool:
    """Windows 版探活：OpenProcess + GetExitCodeProcess（**只读，不动那个进程**）。

    STILL_ACTIVE(259) = 还在跑；打不开句柄（进程没了 / 没权限）= 不在了。
    """
    import ctypes
    from ctypes import wintypes
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def report_state(data_dir: Path) -> dict:
    """读任务状态。进程已经没了、状态还写着 running → 判为已结束。"""
    _, state_p = report_paths(data_dir)
    if not state_p.exists():
        return {"state": "idle"}
    try:
        st = json.loads(state_p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {"state": "idle"}
    if st.get("state") == "running":
        # ★ 优先看日志里的收尾标记（不依赖 pid —— pid 可能是僵尸，永远"活着"）
        _lp, _ = report_paths(data_dir)
        _tail = ""
        if _lp.exists():
            try:
                _tail = "".join(_lp.read_text(encoding="utf-8", errors="replace").splitlines(True)[-20:])
            except OSError:
                _tail = ""
        # ★ 「停滞」提示：进程还在、日志却很久没动，多半是在等模型排队。
        #   它只加字段，**不动 state 判定** —— 长步骤（比如一次性写完 21 段）也可能静默几分钟，
        #   把"安静"当成"失败"会误杀正常任务；让页面如实说"等了多久"比替用户做决定更稳。
        _stalled, _stalled_for = False, 0
        if _lp.exists():
            try:
                _age = time.time() - _lp.stat().st_mtime
            except OSError:
                _age = 0.0
            if _age >= REPORT_STALL_S:
                _stalled, _stalled_for = True, int(_age)
        if CANCEL_MARK in _tail:
            st["state"] = "cancelled"
            st["finished"] = True
            return st
        if "[DONE] rc=" in _tail:
            _rc = _tail.rsplit("[DONE] rc=", 1)[1].strip().split()[0]
            st["state"] = "done" if _rc == "0" else "failed"
            st["finished"] = True
            st["rc"] = _rc
        else:
            # ★ pid 可能是脏值（状态文件被写坏）：`int()` 会抛 ValueError/OverflowError。
            #   那**不能**把整个接口打崩（HTTP 500）—— 读不出来就"不据此判死"（保持 running），
            #   让 report_cancel 走它那条"pid 读不出来 → 明确拒绝"的路（绝不误杀）。
            try:
                _alive = _pid_alive(int(st.get("pid") or 0))
            except (TypeError, ValueError, OverflowError):
                _alive = True
            if not _alive:
                st["state"] = "done"      # 进程没了 → 就当结束（兜底，不看 rc）
                st["finished"] = True
        # ★ 只有**最终仍是 running** 才带停滞字段：日志里已经写了收尾标记 / 进程已经没了时，
        #   旧日志的年龄说明不了任何事（那是上一轮留下的），套上去就是假提示。
        if st.get("state") == "running":
            st["stalled"] = _stalled
            st["stalled_for_s"] = _stalled_for
            if _stalled:
                _minutes = max(1, _stalled_for // 60)
                st["stall_hint"] = (f"报告进程还在，但日志已 {_minutes} 分钟没更新；"
                                    "可能在等模型排队")
        return st
    # ⚠ 此处**不可达**（上面 `state == "running"` 的分支已经 return 过）。保留只是为了
    #   语义兜底，别当它是活的判断 —— 免得下一个人误以为还有第二条 running 收尾路径。
    if st.get("state") == "running" and not _pid_alive(int(st.get("pid") or 0)):
        st["state"] = "done"
        st["finished"] = True
    return st


# 入口脚本只认这三个来源（实测：传别的它当场 rc=2 退出 —— 2026-10-16 把 "agent-request"
# 传进去就被拒了）。所以"谁提的"**不能塞进这个参数**，要另记（见 requested_by）。
REPORT_SOURCES = ("live", "official", "auto")


def validate_report_choice(data_dir: Path, ch_a: str, ch_b: str,
                           ch_c: str = "", ch_d: str = "",
                           require_four: bool = False) -> tuple[bool, str]:
    """报告四个通道的校验 —— **按钮入口与对话确认共用这一处**。

    为什么要抽出来：原来 `/ai/run` 只查"空/重复/缺一对"，而对话确认还查
    "通道真不真存在"。同一个选择走两条入口会得到不同结果（而且按钮那条会起一个
    注定失败的任务）。现在两条路都先过这里，再看 report_start 的"一次只准一个"。

    `require_four=True`：对话那条必须四颗（agent 登记时也要求四颗）；
    按钮入口保留老的两通道调用（只给 a/b）可用 —— 历史流程仍合法。
    """
    vals = [str(x or "").strip() for x in (ch_a, ch_b, ch_c, ch_d)]
    if not vals[0] or not vals[1]:
        return False, "长循环那一对的两个通道都要选。"
    if bool(vals[2]) != bool(vals[3]):
        return False, "倍率那一对的两个通道要么都选、要么都不选。"
    if require_four and not (vals[2] and vals[3]):
        return False, ("报告要四颗通道：长循环那对（实验样 / 对比样）"
                       "＋ 倍率那对（实验样 / 对比样）。")
    given = [x for x in vals if x]
    dup = sorted({x for x in given if given.count(x) > 1})
    if dup:
        return False, f"四个通道不能重复：{'、'.join(dup)} 重复了。"
    known = short_channels(data_dir)
    bad = [x for x in given if x not in known]
    if bad:
        return False, (f"请求里的通道现在不可用（{'、'.join(bad)}）。"
                       f"本实验室目前在用的通道是："
                       f"{'、'.join(known) if known else '（一份数据都还没有）'}。")
    return True, ""


def short_channels(data_dir: Path) -> list[str]:
    """当前 manifest 里真实存在的通道短名（给报告入口校验用）。"""
    return sorted({short_channel(str(r.get("channel") or ""))
                   for r in load_manifest(data_dir)})


def report_start(data_dir: Path, share_dir: Path | None, ch_a: str, ch_b: str,
                 source: str = "auto", ch_c: str = "", ch_d: str = "",
                 requested_by: str = "") -> tuple[bool, str]:
    """起一次「生成报告」。★ **一次只准一个** —— 它们共用同一个输出目录。

    `requested_by`：这活儿是谁提的（空 = 人点的；"agent" = 首页助手登记、人点确认后才跑）。
    它只写进状态文件（给审计与界面看），**不传给入口脚本**（那个位置只认 live/official/auto）。
    """
    if source not in REPORT_SOURCES:
        # 宁可不跑，也不起一个注定失败的任务（入口脚本会直接 rc=2 退出）
        return False, f"内部错误：来源只能是 {'/'.join(REPORT_SOURCES)}，收到 {source!r}。"
    if not share_dir:
        return False, "没有配置共享目录（--share-dir），生成报告需要它。"
    script = share_dir / "换通道出报告.sh"
    if not script.exists():
        return False, f"找不到 {script}"
    # ★ 服务端不许信任前端：空通道会让入口脚本带着空参数跑（起一个注定失败的任务）。
    #   注意保持老调用方式可用：前两个必填，第三/四个 **要么都给要么都不给**（两通道流程仍然合法）。
    #   文案面向用户，不出现 a/b/c/d 这类内部参数名。
    if not ch_a or not ch_b:
        return False, "至少要先选定两个通道（长循环那一对的实验样与对比样）。"
    if bool(ch_c) != bool(ch_d):
        return False, "倍率那一对的两个通道要么都选、要么都不选（现在只选了一个）。"
    _given = [x for x in (ch_a, ch_b, ch_c, ch_d) if x]
    if len(set(_given)) != len(_given):
        return False, "四个通道不能重复：同一个通道不能既是实验样又是对比样。"
    # TODO（本轮有意未做）：还没校验"通道在不在 manifest 里"。现在只要有 4 个不重复的
    #   非空字符串就放行，于是 a=不存在的通道 也会起一个注定失败的任务。
    #   该补：起进程前用 load_manifest(data_dir) 取真实通道集合（short_channel），
    #   逐个校验 _given ⊆ 该集合，不在就 return False 并点名是哪个通道；
    #   另需挡掉 10 1 这类带空格/分隔符的注入式输入（按 \s 和 & 拒绝或先 normalize）。
    st = report_state(data_dir)
    if st.get("state") == "running":
        return False, (f"已经有一个报告任务在跑（{st.get('ch_a')} vs {st.get('ch_b')}，"
                       f"开始于 {ui_ai.human_ts(st.get('started_at'))}）—— 等它跑完再点。")
    log_p, state_p = report_paths(data_dir)
    log_p.parent.mkdir(parents=True, exist_ok=True)
    # ★ 历史报告：新任务会覆盖同名 canonical，先把**现在这份**留成带时间戳的归档。
    #   放在真正 Popen 之前（覆盖发生在新任务里）；归档失败只告警、不阻止出报告。
    try:
        archive_existing_reports(share_dir, ch_a, ch_b, ch_c, ch_d)
    except Exception as exc:   # 历史是增强，任何意外都不该让"生成报告"起不来
        print(f"[WARN] 历史报告归档异常（不影响本次生成）：{exc}", file=sys.stderr)
    # ★ PYTHONUNBUFFERED：不缓冲，否则日志会憋到最后一次性冒出来，进度就白做了
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    # 对②（倍率那对）用环境变量传下去，不动位置参数
    if ch_c:
        env["CH_C"] = ch_c
    if ch_d:
        env["CH_D"] = ch_d
    # ★ 默认图例名 = 角色名（用户 2026-10-09 拍板）。两对必须不同，否则 vs 名撞车
    env.setdefault("LABEL_A", "长循环实验样")
    env.setdefault("LABEL_B", "长循环对比样")
    env.setdefault("LABEL_C", "倍率实验样")
    env.setdefault("LABEL_D", "倍率对比样")
    with open(log_p, "w", encoding="utf-8") as fh:
        try:
            # ★ 2026-10-09：用一层 shell 包住 —— 跑完把**收尾标记**写进日志。
            #   为什么不用 pid 判断：父进程不回收子进程，子进程会变僵尸，
            #   而 os.kill(pid,0) 对僵尸**返回成功** → 状态永远卡在 running
            #   （实测：报告早跑完了、界面却一直"进行中"、还不让点第二次）。
            cmd = '"$1" "$2" "$3" "$4" ; rc=$? ; printf "\n[DONE] rc=%s\n" "$rc" >> "$5"'
            # ★ 用**绝对路径**的 bash（盒子/Linux 上 which("bash") = /bin/bash，语义不变）。
            #   为什么不能只写 "bash"：在 Windows 上由原生进程按**裸名**拉起 Git-Bash 时，
            #   它会把 `-c` 之后的定位参数整段丢掉（实测 $1..$5 全空 → 脚本根本没被执行、
            #   日志里只有 ": command not found"），于是本地自检永远起不来任务。
            #   给 argv[0] 一个路径就正常了；找不到就退回裸名（与原来一致，不新增失败面）。
            _bash = shutil.which("bash") or "bash"
            proc = subprocess.Popen([_bash, "-c", cmd, "run", str(script),
                                    ch_a, ch_b, source, str(log_p)],
                                    cwd=str(share_dir), stdout=fh,
                                    stderr=subprocess.STDOUT, env=env,
                                    start_new_session=True)
        except OSError as exc:
            return False, f"起不来：{exc}"
    state_p.write_text(json.dumps({
        "state": "running", "pid": proc.pid, "ch_a": ch_a, "ch_b": ch_b,
        "ch_c": ch_c, "ch_d": ch_d,   # 对②（倍率那对）；报告升级成两对后就会用上
        "source": source,
        # 谁提的：空 = 人在页面上点的；"agent" = 首页助手登记、人点确认后才跑
        "requested_by": requested_by,
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return True, f"已开始：{ch_a} vs {ch_b}"


# ---------------------------------------------------------------------------
# /ai/ask：把 agent 的事件转成给浏览器的 SSE
#
#   ★ 契约（前端只认这四种）：
#       event: status data: {"text": "正在查这颗电芯的数据…"}      ← 它去查数据了（正文还没开始）
#       event: delta  data: {"text": "片段"}                    ← 逐字
#       event: done   data: {"text": "整段", "actions": [ … ]}   ← 动作永远是**我们的**指路动作
#       event: error  data: {"code": "…", "message": "给人看的原因"}
#   ★ status 只有一句话、**不带参数与查询结果**；正文一到它就被覆盖（界面不必自己清理）。
#
#   ★ P1 落盘（2026-11-28）：`/ai/ask` 是唯一入口，浏览器**不 POST 消息**。
#     · 开始前 `store.ensure()`：sid 空/不存在就按首问建会话（sid 由服务端发）；
#     · ensure 已把首问作为 user 消息落盘（不重复追加，否则同一问两条）；
#     · 收到 done / error 时先追加 assistant 再转发 —— 页面崩了历史也还在；
#     · 新建会话时，**第一个事件**是 `session`，前端 P2 用它拿到 sid。
# ---------------------------------------------------------------------------
_CHAT_SAVE_WARNED = False


def _warn_chat_save(exc: BaseException) -> None:
    """会话落盘失败：每个进程只喊一次（每条消息都喊会把日志刷满）。"""
    global _CHAT_SAVE_WARNED
    if _CHAT_SAVE_WARNED:
        return
    _CHAT_SAVE_WARNED = True
    print(f"[WARN] 会话历史落盘失败（这一轮不记历史，回答照常）："
          f"{type(exc).__name__}: {exc}", file=sys.stderr)


def ai_ask_events(text: str, session_id: str = "", store=None, device: str = "",
                  on_session=None):
    meta: dict | None = None
    wanted = (session_id or "").strip()
    kind = chat_sessions.classify_sid(wanted)
    if kind == "invalid":
        # 像平台号却形态不对 / 含 `/`、`..`：明确报错，**绝不**拼进文件名或静默换新会话
        yield ("error", {"code": "bad_session", "message": "会话号不合法"})
        return
    # kind == "legacy"：旧前端的 `web-…` 号 —— 不落盘、不建平台会话，原样交给 agent
    # （P1 先上后端、P2 才改页面；这段时间旧页面必须照常能问，行为一字不改）。
    if store is not None and kind in ("empty", "platform"):
        try:
            meta = store.ensure(wanted, text, device)
        except ValueError as exc:
            # 非法 sid（路径穿越等）：明确报错，**绝不**静默换成新会话
            yield ("error", {"code": "bad_session", "message": str(exc)})
            return
        except OSError as exc:
            # 存储坏了不挡问答（这一轮不落盘，照常回答），但要说一次。
            _warn_chat_save(exc)
            meta = None
        else:
            if meta["sid"] != wanted:
                payload = {"sid": meta["sid"], "title": meta["title"],
                           "device": meta["device"]}
                if on_session is not None:
                    on_session(payload)
                yield ("session", payload)

    def _save(role: str, body: str) -> None:
        if store is None or meta is None:
            return
        try:
            store.append(meta["sid"], role, body)
        except (OSError, ValueError) as exc:
            # 落盘失败不该把正在看的回答掐断，但**不许静默**：每个进程只喊一次，
            # 免得每条消息刷一行。
            _warn_chat_save(exc)

    # ★ 新会话把**平台发的 sid** 交给 agent：下一轮带同一个 sid 才接得上上下文
    #   （agent_client 对空 sid 会自己生成 `web-…`，那和平台历史是两套号）。
    agent_sid = meta["sid"] if meta else session_id
    for ev in agent_client.frames(text, agent_sid):
        if ev[0] == "delta":
            yield ("delta", {"text": ev[1]})
        elif ev[0] == "tool":
            yield ("status", {"text": ev[1]})
        elif ev[0] == "done":
            # ★ 先落盘**原文**，再 yield 给前端（actions 是界面附加的，不属于回答正文）
            _save("assistant", ev[1])
            # ★ 指路按钮**只给回答里真提到的那几条**（`actions_for_text`）——
            #   原来是"无条件给全部四条"，于是回答下面又冒出四个按钮、和页面上
            #   "快捷操作"那四张卡重复（用户 2026-10-16 指出）。答完就没下文的那种
            #   （"10-1 跑了 104 圈"）一条都不给。
            yield ("done", {"text": ev[1], "actions": ui_ai.actions_for_text(ev[1])})
        else:
            # 失败也要留痕：历史里写清是哪一类错误，别让这一问凭空消失
            _save("assistant", f"[回答失败] {ev[1]}: {ev[2]}")
            yield ("error", {"code": ev[1], "message": ev[2]})


def report_status(data_dir: Path, share_dir: Path | None, since: int = 0) -> dict:
    """状态 + 当前阶段 + 日志**新增**的行（网页每秒拉一次，不重复传旧行）。"""
    st = report_state(data_dir)
    lines: list[str] = []
    stage = -1
    task = None
    if True:
        log_p, _ = report_paths(data_dir)
        if log_p.exists():
            try:
                all_lines = log_p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                all_lines = []
            lines = all_lines[max(0, int(since)):]
            text = chr(10).join(all_lines)
            for i, (marker, _lab) in enumerate(REPORT_STAGES):
                if marker in text:
                    stage = i
    st["stage"] = stage
    st["lines"] = lines
    st["n"] = int(since) + len(lines)
    st["live"] = live_text(share_dir)
    # 任务用时（秒）：跑着就"到现在"，结束了就拿**日志最后一次写入**当收尾时刻
    # （写下 [DONE] 的那一刻）。页面显示"总用时 N 秒"用它 —— 由服务端算，
    # 刷新页面不会从头计、也不受浏览器与盒子时钟差影响。
    _t0 = st.get("started_at")
    if _t0:
        try:
            _s = datetime.fromisoformat(str(_t0))
            _p, _ = report_paths(data_dir)
            _end = datetime.now() if st.get("state") == "running" else datetime.fromtimestamp(_p.stat().st_mtime)
            st["elapsed_s"] = round((_end - _s).total_seconds(), 1)
        except (ValueError, OSError):
            pass
    # ★ 只有 done（真跑完、rc=0）才算"有报告"。原来是 done **或 failed** —— failed 时那次
    #   根本没产出（或产出是半成品），却会让前端亮出"打开报告"，点开是**上一轮**那份同名旧报告
    #   （演示时会被当成刚生成的）。
    if share_dir and st.get("state") == "done":
        # 与 _serve_report 的兜底保持一致（**同一个 find_report**）：
        # 否则"报告明明出好了、按钮却不出来"（两边规则不一致就会这样）。
        _p = find_report(share_dir, st.get("ch_a") or "", st.get("ch_b") or "",
                         st.get("ch_c") or "", st.get("ch_d") or "")
        st["report"] = _p is not None
    return st


# ---------------------------------------------------------------------------
# 助手健康快照（GET /ai/agent/health）
#
# 为什么要有这一层（不是直接调 agent_health 的 CLI）：
#   · `agent_health.py` 是给运维**手工**跑的：它故意用宽超时（配置 8 秒/项、
#     模型探针 60 秒），因为"慢"本身就是它要报告的一种故障。页面加载不能等
#     8 秒 × 4 项，所以这里只做**薄适配** —— 复用它的检查函数与汇总，不复制
#     任何检查逻辑；只在调用期间把两个模块级超时换成页面能接受的短值。
#   · 体检项是串行读 QwenPaw 的四个接口；同一时刻只允许一份体检处于"短超时"
#     状态（threaded HTTP server 里并发改模块常量会互相踩），用锁串行化。
#   · ★ 连不上 / 任何意外都变成 `ok=false` 的 JSON（HTTP 仍是 200）——
#     首页要能显示「助手不可达」，而不是一个 500 或一片空白。
#   · ★ 默认**不跑模型探针**（等价 `--skip-probe`）：探针会真的让模型生成一次，
#     占住唯一的执行槽；只有显式 `?deep=1` 才跑，而且 UI 永不带它。
# ---------------------------------------------------------------------------
AGENT_HEALTH_BASE = (os.environ.get("AGENT_HEALTH_BASE", "").strip()
                     or agent_health.DEFAULT_BASE)
AGENT_HEALTH_MODEL_BASE = (os.environ.get("AGENT_HEALTH_MODEL_BASE", "").strip()
                           or agent_health.DEFAULT_MODEL_BASE)
AGENT_HEALTH_AGENT = os.environ.get("AGENT_HEALTH_AGENT", "").strip() or "default"
HEALTH_HTTP_TIMEOUT = 0.8      # 每个配置接口最多 0.8 秒（本机/局域网，慢成这样已经算坏了）
HEALTH_PROBE_TIMEOUT = 1.6     # ?deep=1 的探针：1.6 秒没回就当失败，不让页面挂住
# 预算：4 项配置 × 0.8 + 深探针 1.6 = 4.8 秒 ≤ 5 秒（selftest_observability 钉着这条算术）
HEALTH_LOCK_WAIT = 1.0         # 上一次体检还没完就如实说"忙"，不让请求排在后面等
# ★ 注意是 Lock 而不是 RLock：体检函数不会重入；锁只在短超时窗口内持有。
HEALTH_LOCK = threading.Lock()


def agent_health_snapshot(deep: bool = False) -> dict:
    """一次只读健康快照（给 `/ai/agent/health` 用）。

    `deep=False`（默认）只查 QwenPaw 的版本 / 生效模型 / 模型参数 / MCP 工具；
    `deep=True` 才追加工具调用探针（会真请求模型）。**任何异常都不外抛**。
    """
    def _now() -> str:
        # 页面上的时间一律这个形状（与 ui_ai.human_ts 一致，不带 ISO 的 T）
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    out = {"ok": False, "checks": [], "failed": [], "deep": bool(deep),
           "unreachable": False, "generated_at": _now()}

    if not HEALTH_LOCK.acquire(timeout=HEALTH_LOCK_WAIT):
        # 上一次体检还没结束：如实说，不排队等（页面不能因此挂住）
        out["checks"] = [{"name": "体检", "ok": False,
                          "detail": "上一次体检还没结束（助手响应太慢）"}]
        out["failed"] = ["体检"]
        return out
    try:
        old_http, old_probe = agent_health.HTTP_TIMEOUT, agent_health.PROBE_TIMEOUT
        agent_health.HTTP_TIMEOUT = HEALTH_HTTP_TIMEOUT
        agent_health.PROBE_TIMEOUT = HEALTH_PROBE_TIMEOUT
        try:
            res = agent_health.run_checks(
                base=AGENT_HEALTH_BASE, model_base=AGENT_HEALTH_MODEL_BASE,
                agent=AGENT_HEALTH_AGENT, skip_probe=not deep)
        finally:
            # ★ 一定还原：CLI 与将来的其它调用者仍用它们自己的宽超时
            agent_health.HTTP_TIMEOUT = old_http
            agent_health.PROBE_TIMEOUT = old_probe
    except Exception as exc:                                   # noqa: BLE001
        # 体检函数自己承诺不抛；这里再兜一层，保证页面永远拿到一个 JSON
        out["checks"] = [{"name": "体检", "ok": False,
                          "detail": f"{type(exc).__name__}: {exc}"}]
        out["failed"] = ["体检"]
        return out
    finally:
        HEALTH_LOCK.release()

    # `--skip-probe` 会留一条 `ok: None, skipped: true` —— 不是失败，也不是通过，
    # 不放进 checks（否则页面/脚本会把它当成一项结果）。
    checks = [c for c in (res.get("checks") or []) if c.get("ok") is not None]
    if not checks:
        # 体检没给任何一项 = 它的契约变了/坏了 —— 不能因为"没有失败项"就说正常
        out["checks"] = [{"name": "体检", "ok": False,
                          "detail": "体检没有返回任何检查项"}]
        out["failed"] = ["体检"]
        return out
    out["checks"] = [{"name": c.get("name") or "?", "ok": bool(c.get("ok")),
                      "detail": c.get("detail") or ""} for c in checks]
    out["failed"] = [c["name"] for c in out["checks"] if not c["ok"]]
    out["ok"] = not out["failed"]
    # 「不可达」= 连 /api/version 都拿不到（QwenPaw 整个没起来/端口不通）。
    # 页面据此说「助手不可达」，而不是把四项配置错误一口气列出来吓人。
    ver = next((c for c in out["checks"]
                if c["name"] == agent_health.T_VERSION), None)
    out["unreachable"] = bool(ver and not ver["ok"]
                              and "连不上" in (ver.get("detail") or ""))
    out["generated_at"] = _now()
    return out



# ---------------------------------------------------------------------------

def main() -> int:
    p = argparse.ArgumentParser(description="BatteryLab 数据控制台（只读网页界面）")
    p.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="采集服务的数据目录")
    p.add_argument("--share-dir", default=None, help="给 AI 助手读的共享目录（不填则不能刷新）")
    p.add_argument("--ui-preview", action="store_true",
                   help="开发用：开放 /ui-preview 组件预览页")
    p.add_argument("--host", default="127.0.0.1",
                   help="监听地址。默认只允许本机；要让同网段访问用 0.0.0.0")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--tls-cert", default=os.environ.get("CONSOLE_TLS_CERT", ""),
                   help="HTTPS 证书路径（与 --tls-key 同时给才启用）")
    p.add_argument("--tls-key", default=os.environ.get("CONSOLE_TLS_KEY", ""),
                   help="HTTPS 私钥路径")
    p.add_argument("--http-port", type=int, default=int(os.environ.get("CONSOLE_HTTP_PORT", "0") or 0),
                   help="额外的 HTTP 端口（0=不开）。给内置浏览器/旧入口用；语音仍需 HTTPS 或本机访问")
    p.add_argument("--http-host", default=os.environ.get("CONSOLE_HTTP_HOST", "0.0.0.0"),
                   help="额外 HTTP 端口的监听地址")
    args = p.parse_args()
    global UI_PREVIEW_ENABLED
    UI_PREVIEW_ENABLED = bool(args.ui_preview)

    root = Path(args.data_dir).expanduser()
    share = Path(args.share_dir).expanduser() if args.share_dir else None

    if not root.exists():
        print(f"⚠️  数据目录不存在：{root}（界面会显示为空，服务照常启动）")

    Handler.data_dir = root
    Handler.share_dir = share

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    scheme = "http"
    if args.tls_cert and args.tls_key:
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(args.tls_cert, args.tls_key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        scheme = "https"
    elif args.tls_cert or args.tls_key:
        print("⚠️  --tls-cert 与 --tls-key 必须同时给；本次仍按 HTTP 启动")
    if args.http_port and args.http_port != args.port:
        # ★ 兼容入口：内置浏览器过不了自签证书页、旧书签也还是 http://。
        #   它**没有语音**（非安全上下文）；语音走 HTTPS 端口，或 SSH 隧道到本机的这个端口。
        http_srv = ThreadingHTTPServer((args.http_host, args.http_port), Handler)
        threading.Thread(target=http_srv.serve_forever, daemon=True).start()
        print(f"  兼容入口  http://{args.http_host}:{args.http_port}（无语音）")
    print(f"BatteryLab 数据控制台 v{VERSION}")
    print(f"  数据目录  {root}")
    print(f"  共享目录  {share or '（未配置，不能刷新）'}")
    print(f"  监听      {scheme}://{args.host}:{args.port}")
    print("  Ctrl+C 停止")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()
    return 0


# ---------------------------------------------------------------------------
# 河海大学校徽（页头 + 背景水印）
#
#   由 assets/生成校徽.py 从原图生成：抠白底 → 单色蓝（取样自校徽本身 #0D71AD）
#   → 硬边两色调色板 PNG。**1024px 只有约 11 KB**（单色 + 硬边，PNG 压得动），
#   所以直接内嵌在这里 —— 不额外加文件、不加路由，也就没有"盒子上那份是不是最新的"这种问题。
#
#   ★ 下面这个常量由脚本写入，两个都不要手改；要换图就重跑 assets/生成校徽.py。
# ---------------------------------------------------------------------------
# SEAL_B64_BEGIN
_SEAL_PNG_B64 = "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"
# SEAL_B64_END


def seal_uri() -> str:
    """校徽的 data URI（没生成过就返回空串 —— 页面自动退回无校徽的朴素样式）。"""
    return ("data:image/png;base64," + _SEAL_PNG_B64) if _SEAL_PNG_B64 else ""


# ★ ui_ai 不反向 import 本模块 —— 由这里把**当前模块对象**递给它。
#   直接让 ui_ai `import console` 的话，在"以 __main__ 运行"时会把本文件当另一个模块再执行一遍
#   （于是存在两份 REPORT_STAGES，进度条与自检各看一份）。
ui_ai.bind(sys.modules[__name__])


# ★ 入口守卫必须放在**文件最后**：main() 会一直阻塞在 HTTP 服务上，
#   写在它后面的定义永远不会执行（2026-10-10 就这么把 seal_uri 弄丢过一次）。
if __name__ == "__main__":
    raise SystemExit(main())
