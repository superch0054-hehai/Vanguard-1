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
from urllib.parse import parse_qs, quote, unquote, unquote_plus, urlparse

from figures import (MASS_G, ce_never_healthy, cycles_of, load_steps,
                     sp_implausible)
from make_share import first_cycle_outlier_ratio
from neware_client import STEPTYPE_NAMES
import grid_live
import control_queue
import startstop_queue
from probe import (soh_preview, bucket_finished, cycle_series,
                   RETENTION_BASELINE_CYCLE)   # 口径都出自 probe
import agent_client
import agent_health       # 助手健康检查（只读；页面上的「助手正常/异常」用它）
import chat_sessions      # 会话落盘（底座不提供列会话接口，历史必须平台自己存）
import mcp_actions
import mcp_auth          # /mcp 的共享 token（fail-closed：token 不可用一律拒绝）
import write_auth        # 写操作认证（fail-closed：独立 token + HMAC cookie + 同源证明）
import ui_ai
from ui import layout as ui_layout
import ui_analysis       # 数据分析工作台（正式页 /neware/analysis，套 v2 外壳）
import ui_analysis_donghua  # 东华分析页（/neware/analysis/donghua + /data）
import ui_start          # 启动实验任务页（/neware/grid/start，v2 外壳）
from ui.css import DATA_CSS, DETAIL_CSS
from ui.donghua_pages import (render_donghua, render_donghua_chat,
                              render_donghua_reports, render_donghua_workbench)
from ui.figures import fig_ordered, figure_rel
from ui.reports_page import REPORT_DIRS
from ui.run_page import render_ai_run
from ui.shell import bind as ui_bind, human_ts
from dataset_info import (
    CSS, PAGE, STEPS_PREVIEW_ROWS, VERSION, brand, channel_soh, esc,
    find_dataset_dirs, human_dur, human_qty, human_size, latest_dataset,
    latest_status_age, load_manifest, load_status, page, resolve_soh,
    retention_caveat, seal_uri, short_channel, short_channels, steps_preview,
)
from reports_service import (
    AI_LIVE_REL, ARCHIVE_TS_FMT, CANCEL_MARK, LIVE_FRESH_SECONDS, LIVE_MAX_CHARS,
    REPORT_LOG_NAME, REPORT_SOURCES, REPORT_STAGES, REPORT_STALL_S,
    REPORT_STATE_NAME, REPORT_TASK_DIR, archive_existing_reports, find_report,
    live_text, report_cancel, report_dirs, report_paths, report_start,
    report_state, report_status, validate_report_choice, _archive_dest_dir,
    _kill_group, _pid_alive, _pid_alive_win, _pid_is_report_task,
)
from views_home import (
    ECHARTS_ROUTE, KEY_METRICS, live_progress, render_dataset, render_home,
    run_make_share,
)
from donghua_proxy import (
    DH_API_PREFIX, DH_STATIC_DIR, DH_STATIC_PREFIX, DH_WORK_PREFIX,
    _donghua_json, _donghua_post, proxy_donghua_api, serve_donghua_form,
    serve_donghua_frame, serve_donghua_start, serve_donghua_static,
    serve_donghua_workbench, serve_donghua_workbench_error,
)
from control_routes import (
    grid_snapshots, serve_control_config, serve_control_result,
    serve_control_submit, serve_startparams, serve_startstop_config,
    serve_startstop_result, serve_startstop_submit,
)
from step_routes import (
    serve_analyze as serve_step_analyze, serve_catalog as serve_step_catalog,
    serve_compute as serve_step_compute, serve_export as serve_step_export,
    serve_revise as serve_step_revise, serve_xml as serve_step_xml,
)
from reports_service import serve_report, serve_report_raw
from views_home import show_dataset
from chat_routes import (
    AGENT_HEALTH_AGENT, AGENT_HEALTH_BASE, AGENT_HEALTH_MODEL_BASE,
    ASR_LOCK, ASR_MAX_BYTES, ASR_MAX_SECONDS, ASR_WAIT_S, CHAT_BODY_LIMIT,
    HEALTH_HTTP_TIMEOUT, HEALTH_LOCK, HEALTH_LOCK_WAIT, HEALTH_PROBE_TIMEOUT,
    _asr_check_wav, _asr_debug, _asr_paths, _asr_transcribe, _warn_chat_save,
    agent_health_snapshot, ai_ask_events, chat_store, read_json_object,
    serve_ai_figure, serve_asr, serve_sessions_create, serve_sessions_delete,
    serve_sessions_list, serve_sessions_messages, serve_sessions_rename,
    validate_ask_input,
)
UI_PREVIEW_ENABLED = False
DEFAULT_PORT = 8090
DEFAULT_DATA_DIR = str(paths.DATA_DIR)

WRITE_UNAUTH_JSON = {"ok": False, "msg": "写操作未解锁：请先打开 /write 输入写操作口令。"}
WRITE_UNLOCK_FAIL_JSON = {"ok": False, "msg": "写操作口令不正确，或写认证不可用。"}
WRITE_UNLOCK_MAX_BODY = 8 * 1024

# ECharts 静态库（Apache 2.0）。**不是装包** —— 就是一个本地文件，
# 由本控制台作为静态资源提供，所以打开页面的人不需要外网。
ECHARTS_FILE = paths.ASSETS_DIR / "echarts.min.js"

# 东华 SPA 的静态资源；平台用同源代理提供，避免 HTTPS 页面嵌入 HTTP 8095
# 被浏览器当混合内容拦掉。路径和 ~/batterylab/donghua_report/ 部署结构一致。

# 指标里我们希望优先展示的几项（顺序即展示顺序）


# ---------------------------------------------------------------------------
# 读数据
# ---------------------------------------------------------------------------

























# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------




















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





    # -- 启动/停止：独立高风险队列（默认未使能） ---------------------------





    # -- 东华运行台：同源代理 8095 SPA（HTTPS 平台里不嵌入 HTTP 页面） --------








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
        what = q.get("what")
        if what in (None, ""):
            what = "svg"                 # 缺省/空值保持旧默认（SVG）
        if what not in ("csv", "svg"):
            self._send(page("参数不对", "<h1>导出格式只能是 csv 或 svg</h1>"), 400)
            return
        import data_contract
        import dataset_access

        channel = q.get("channel", "")
        testid = q.get("testid", "")

        not_found_page = page("没找到", "<h1>没有这个数据集</h1>")
        no_steps_file_page = page("没找到", "<h1>这个数据集没有 steps.csv</h1>")
        no_cycles_page = page(
            "没找到", "<h1>算不出逐圈数据（可能没有完整的充放电对）</h1>")
        corrupt_page = page(
            "出错", "<h1>算不出逐圈数据</h1>"
                    "<p>数据文件损坏或格式不正确，无法生成导出文件。</p>")
        compute_error_page = page(
            "出错", "<h1>算不出逐圈数据</h1>"
                    "<p>计算逐圈数据时出错，请稍后重试。</p>")
        busy_page = page(
            "出错", "<h1>数据集正在被采集器写入，请稍后重试</h1>")
        unavailable_page = page(
            "出错", "<h1>数据集暂时无法读取，请稍后重试</h1>")

        def send_access_error(exc) -> None:
            status = str(getattr(exc, "status", "") or "")
            if status == "snapshot_busy":
                self._send(busy_page, 503)
            elif status == "data_unavailable":
                self._send(unavailable_page, 503)
            elif status == "no_steps":
                self._send(no_cycles_page, 404)
            elif status == "data_corrupt":
                self._send(corrupt_page, 500)
            elif status in ("dataset_not_found", "invalid_argument"):
                self._send(not_found_page, 404)
            else:
                self._send(compute_error_page, 500)

        rec = next((r for r in load_manifest(self.data_dir)
                    if str(r.get("channel")) == channel
                    and str(r.get("testid")) == testid), None)
        if rec is None:
            self._send(not_found_page, 404)
            return
        ddir = find_dataset_dirs(self.data_dir, rec)
        from source_binding import table_path
        try:
            sp = table_path(ddir, "steps") if ddir else None
        except (ValueError, OSError):
            self._send(corrupt_page, 500)
            return
        if not sp or not sp.exists():
            self._send(no_steps_file_page, 404)
            return

        try:
            dataset_id = data_contract.dataset_id_for_record(rec)
        except Exception:
            self._send(compute_error_page, 500)
            return
        if not dataset_id:
            self._send(not_found_page, 404)
            return
        try:
            run = dataset_access.resolve_run(self.data_dir, dataset_id)
        except dataset_access.DatasetAccessError as exc:
            send_access_error(exc)
            return
        except Exception:
            self._send(compute_error_page, 500)
            return
        if run is None:
            self._send(not_found_page, 404)
            return
        try:
            snapshot = dataset_access.open_snapshot(run)
            metrics = dataset_access.snapshot_metrics(snapshot)
        except dataset_access.DatasetAccessError as exc:
            send_access_error(exc)
            return
        except Exception:
            self._send(compute_error_page, 500)
            return

        try:
            cs = cycles_of(snapshot.canonical_steps, mass_g=MASS_G)
            if not cs:
                self._send(no_cycles_page, 404)
                return
            sp_bad = sp_implausible(cs)
            ce_bad = ce_never_healthy(cs)

            base = f"{channel}_test{testid}"
            # 导出的文件会**离开网页**（贴进 Word、发给别人），所以警告必须跟着文件走：
            # SVG 写进图里的说明框，CSV 写进表头注释。页面上的提示救不了别处的读者。
            outlier = retention_caveat(metrics["soh"])
            caveat: list[str] = []
            if outlier:
                caveat = [f"注：第 1 圈疑似化成（预充）循环（容量是后续圈的 {outlier:.0f} 倍）",
                          "    首圈放电容量与首圈内阻要按化成解读",
                          f"    （容量保持率不受影响：它的基准是第 {RETENTION_BASELINE_CYCLE} 圈）"]

            if what == "csv":
                series = metrics["series"]
                ret_by_cycle = {c["cycle"]: c.get("retention_pct")
                                for c in (series.get("cycles") or [])}
                buf = io.StringIO()
                buf.write(f"# 通道 {channel} / 测试 {testid} ｜ 逐圈指标 ｜ "
                          f"导出时间 {datetime.now().isoformat(timespec='seconds')}\n")
                buf.write("# 口径：容量/能量按圈把工步层的累计值求和；本表单位已换算为 mAh / mWh；"
                          "充电为正、放电为负。\n")
                buf.write(f"# 容量保持率 = 本圈放电容量 ÷ 第 {RETENTION_BASELINE_CYCLE} 圈放电容量 × 100。\n")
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
                            f"容量保持率(% 基准=第{RETENTION_BASELINE_CYCLE}圈)"])
                for r in cs:
                    retention = ret_by_cycle.get(r["cycle"])
                    w.writerow([
                        r["cycle"], f"{r['chg']:.6g}", f"{r['dis']:.6g}",
                        f"{r['chg_sp']:.6g}", f"{r['dis_sp']:.6g}",
                        "" if r["ce"] is None else f"{r['ce']:.4g}",
                        "" if r["ee"] is None else f"{r['ee']:.4g}",
                        "" if r["dcir_mohm"] is None else f"{r['dcir_mohm']:.6g}",
                        "" if retention is None else f"{retention:.4g}",
                    ])
                # BOM 开头，Excel 打开不乱码
                payload = ("﻿" + buf.getvalue()).encode("utf-8")
                filename = f"{base}_逐圈指标.csv"
                ctype = "text/csv; charset=utf-8"
            else:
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
                payload = fig.svg().encode("utf-8")
                filename = f"{base}_容量与效率.svg"
                ctype = "image/svg+xml; charset=utf-8"
        except Exception:
            self._send(compute_error_page, 500)
            return
        self._download(payload, filename, ctype)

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
        ★ 鉴权在最前面（见下）：**fail-closed —— token 不可用（缺失/空/不可读/
          非法 UTF-8）时拒绝所有请求**；合法 token 则必须带 `X-Lab-Token`。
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

    # -- 写操作认证 / 解锁页（批次 7） ----------------------------------------

    def _write_unauthorized(self):
        self._json(dict(WRITE_UNAUTH_JSON), 401)

    def _write_allowed(self, path: str) -> bool:
        """所有 POST/DELETE 的统一写认证闸门（豁免见 Spec R2）。"""
        if (path == "/mcp" or path in ("/write/unlock", "/write/lock")
                or path.startswith("/neware/grid/api/channels/")
                or path.startswith("/neware/steps/api/")):
            return True  # 工步库接口只做本地计算与导出，不写数据或设备。
        if write_auth.check(self.headers):
            return True
        self._write_unauthorized()
        return False

    def _write_page(self):
        unlocked = write_auth.check(self.headers)
        unlock_form = (
            "<form method=\"post\" action=\"/write/unlock\">"
            "<label>写操作口令 "
            "<input type=\"password\" name=\"token\" autocomplete=\"off\" required>"
            "</label>"
            "<button type=\"submit\">解锁</button></form>"
        )
        if unlocked:
            panel = (
                "<h1>写操作已解锁</h1>"
                "<p>当前浏览器会话已解锁写操作。完成操作后建议点「锁定」。</p>"
                "<form method=\"post\" action=\"/write/lock\">"
                "<button type=\"submit\">锁定</button></form>"
                + unlock_form
            )
        else:
            panel = (
                "<h1>写操作未解锁</h1>"
                "<p>请输入写操作口令以解锁本浏览器的写操作。</p>"
                + unlock_form
            )
        body = ("<section class=\"write-auth\">" + panel
                + "<p class=\"muted\">口令保存在服务器配置文件中，本页不会显示或回传口令。</p>"
                "</section>")
        self._send(ui_layout.page(Path(self.data_dir), "写操作解锁", body, "/write"))

    def _write_status(self):
        available = bool(write_auth.read_token())
        unlocked = write_auth.check(self.headers)
        self._json({"available": available, "unlocked": unlocked})

    def _write_unlock(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:
            self._json({"ok": False, "msg": "请求体长度不合法。"}, 400)
            return
        if n > WRITE_UNLOCK_MAX_BODY:
            # ★ 先看声明的长度再读：超限时一个字节都不读、不解析
            self._json({"ok": False, "msg": "请求体太大（最多 8KB）。"}, 413)
            return
        raw = self.rfile.read(n) if n > 0 else b""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        is_json = ctype == "application/json"
        token_got = ""
        if is_json:
            try:
                obj = json.loads(raw.decode("utf-8")) if raw else {}
                if not isinstance(obj, dict):
                    raise ValueError("json object required")
                token_got = obj.get("token")
                if not isinstance(token_got, str):
                    token_got = ""
            except (UnicodeDecodeError, ValueError):
                self._json({"ok": False, "msg": "请求格式不对。"}, 400)
                return
        else:
            try:
                form = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
                token_got = (form.get("token") or [""])[-1]
            except UnicodeDecodeError:
                self._json({"ok": False, "msg": "请求格式不对。"}, 400)
                return
        if not write_auth.check_value(token_got):
            self._json(dict(WRITE_UNLOCK_FAIL_JSON), 401)
            return
        try:
            tok = write_auth.require_token()
        except write_auth.TokenUnavailable:
            self._json(dict(WRITE_UNLOCK_FAIL_JSON), 401)
            return
        cookie = write_auth.cookie_header(tok)
        if is_json:
            self._send(json.dumps({"ok": True}).encode("utf-8"), 200,
                       "application/json; charset=utf-8", {"Set-Cookie": cookie})
        else:
            self._send(b"", 303, "text/plain; charset=utf-8",
                       {"Location": "/write", "Set-Cookie": cookie})

    def _write_lock(self):
        self._send(b"", 303, "text/plain; charset=utf-8",
                   {"Location": "/write",
                    "Set-Cookie": write_auth.clear_cookie_header()})


    # -- 智能问答：会话（P1 纯后端；页面在 P2 接） ---------------------------









    def do_GET(self):
        u = urlparse(self.path)
        path, q = u.path, {}
        if u.query:
            for kv in u.query.split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    q[k] = unquote_plus(v)

        if path == "/write":
            self._write_page()
        elif path == "/write/status":
            self._write_status()
        elif path == "/":
            # 平台默认入口为实验室总览；旧智能问答地址仍保留兼容。
            self._redirect("/today")
        elif path == "/today":
            dong = _donghua_json("/api/health")
            cat = _donghua_json("/api/catalog") if dong else None
            _sum = (cat or {}).get("summary") or {}
            from ui.pages import today as ui_today
            self._send(ui_today.render(Path(self.data_dir), self.share_dir,
                       {"online": bool(dong), "roots": _sum.get("roots") or 0,
                        "scanned_at": _sum.get("scanned_at")}))
        elif path in ("/neware", "/neware/ai"):
            from ui.pages import qa as ui_qa
            question = q.get("q", "")
            if isinstance(question, list):
                question = question[-1] if question else ""
            self._send(ui_qa.render(Path(self.data_dir), self.share_dir,
                                    initial_question=question[:1200]))
        elif path == "/neware/experiments":
            from ui.pages import experiments as ui_exp
            self._send(ui_exp.render(Path(self.data_dir), self.share_dir))
        elif path == "/neware/steps":
            from ui.pages import steps as ui_steps
            self._send(ui_steps.render(Path(self.data_dir)))
        elif path == "/neware/steps/api/catalog":
            serve_step_catalog(self)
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
            # 设备→东华入口已移除；旧地址保留并重定向到数据集页。
            self._redirect("/neware/datasets/donghua")
        elif path == "/neware/datasets/neware":
            from ui.pages import datasets_neware
            self._send(datasets_neware.render(Path(self.data_dir), self.share_dir,
                                              q.get("state", "")))
        elif path == "/neware/datasets/neware214":
            # 214 是独立板块：只列 27-214-* 的归档数据（本期 collect=none，通常为空）。
            from ui.pages import datasets_neware214
            self._send(datasets_neware214.render(Path(self.data_dir), self.share_dir))
        elif path == "/neware/datasets/donghua":
            from ui.pages import datasets_donghua
            self._send(datasets_donghua.render(Path(self.data_dir),
                                               q.get("state", "")))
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
        elif path == "/neware/analysis/donghua":
            # 东华分析页：读本地 donghua_store，不依赖 8095。
            self._send(ui_analysis_donghua.render(
                Path(self.data_dir), q.get("exp", "")))
        elif path == "/neware/analysis/donghua/data":
            # 东华图数据 + 指标 JSON：错误也返回结构化 JSON，不抛 HTML 500。
            try:
                payload, code = ui_analysis_donghua.chart_data(
                    Path(self.data_dir), q.get("exp", ""))
            except Exception:  # noqa: BLE001
                payload, code = {
                    "ok": False,
                    "experiment_id": q.get("exp", "") or None,
                    "kind": None,
                    "state": None,
                    "error": "internal",
                    "message": "分析数据生成失败，请稍后重试。",
                    "meta": {},
                    "metrics": {},
                    "charts": [],
                    "experiment": {},
                }, 200
            self._json(payload, code)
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
            self._json(grid_snapshots(self, (q.get("instrument") or "").strip() or None))
        elif path == "/neware/grid/api/config":
            self._json({"channels": list(grid_live.LIVE_CHANNELS),
                        "controlEnabled": False, "refreshMs": 1000,
                        "source": "collector", "staleAfterS": grid_live.STALE_AFTER_S})
        elif path == "/neware/grid/api/control/config":
            serve_control_config(self)
        elif path == "/neware/grid/api/control/result":
            serve_control_result(self, q.get("id", ""))
        elif path == "/neware/grid/api/startstop/config":
            serve_startstop_config(self)
        elif path == "/neware/grid/api/startstop/result":
            serve_startstop_result(self, q.get("id", ""))
        elif path == "/neware/grid/api/startparams":
            serve_startparams(self, q.get("channel", ""))
        elif path == "/neware/reports/donghua":
            from ui.pages import reports_donghua
            jobs = _donghua_json("/api/jobs")
            self._send(reports_donghua.render(Path(self.data_dir),
                                              jobs is not None, jobs))
        elif path == "/neware/reports/new":
            from ui import report_new
            _inst = (q.get("instrument") or "").strip()
            _mode = (q.get("mode") or "").strip().lower()
            if _mode == "soh" or _inst in ("neware_bts_188", "neware_bts_214"):
                # 旧入口保留：新威 8 通道 / 214 仍走旧设备页（214 给出不可用原因）。
                self._send(report_new.render_device(
                    Path(self.data_dir), self.share_dir, _inst))
            else:
                # W3：无参 / instrument=donghua / 其它 → 1–2 设备槽位构建器
                from ui.pages import fusion_report_page
                self._send(fusion_report_page.render_builder(
                    Path(self.data_dir), self.share_dir, q))
        elif path == "/neware/reports/fusion":
            from ui.pages import fusion_report_page
            self._send(fusion_report_page.render_library(
                Path(self.data_dir), self.share_dir))
        elif path == "/neware/reports/fusion/job":
            from ui.pages import fusion_report_page
            self._send(fusion_report_page.render_job(
                Path(self.data_dir), q.get("id", "")))
        elif path == "/report/fusion/status":
            import fusion_report
            try:
                _since = int(q.get("since") or 0)
                if _since < 0:
                    _since = 0
            except (TypeError, ValueError):
                _since = 0
            try:
                _payload = fusion_report.status(
                    Path(self.data_dir), q.get("id", ""), _since)
            except Exception as exc:  # noqa: BLE001 - 状态接口不 500
                _payload = {"ok": False, "msg": "状态查询失败：%s" % exc}
            self._json(_payload)
        elif path == "/report/fusion/report":
            import fusion_report
            _dl = (q.get("dl") or "").strip().lower() in ("1", "true", "yes")
            _res = fusion_report.serve_report(
                Path(self.data_dir), q.get("id", ""), download=_dl)
            if not _res.get("ok"):
                self._send(
                    page("没找到",
                         "<h1>报告尚未生成或已删除</h1>"
                         "<p><a href='/neware/reports/fusion'>返回报告库</a></p>"),
                    404)
            elif _dl:
                self._download(_res["bytes"], _res.get("filename") or "report.html",
                               _res.get("content_type") or "text/html; charset=utf-8")
            else:
                self._send(_res["bytes"], 200,
                           _res.get("content_type") or "text/html; charset=utf-8")
        elif path == "/neware/reports":
            from ui.pages import reports as ui_reports
            self._send(ui_reports.render(Path(self.data_dir), self.share_dir))
        elif path == "/donghua/chat":
            self._send(render_donghua_chat(
                Path(self.data_dir), _donghua_json("/api/datasets")))
        elif path in (DH_WORK_PREFIX, DH_WORK_PREFIX + "/"):
            serve_donghua_workbench(self, q.get("job", ""))
        elif path == DH_WORK_PREFIX + "/frame":
            serve_donghua_frame(self)
        elif path.startswith(DH_STATIC_PREFIX):
            serve_donghua_static(self, path[len(DH_STATIC_PREFIX):])
        elif path.startswith(DH_API_PREFIX):
            proxy_donghua_api(self, u, "GET")
        elif path == "/donghua/reports":
            jobs = _donghua_json("/api/jobs")
            self._send(render_donghua_reports(self.data_dir, self.share_dir, jobs))
        elif path == "/donghua":
            # 旧东华入口保留，直接重定向到东华数据集页。
            self._redirect("/neware/datasets/donghua")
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
            show_dataset(self, q.get("channel", ""), q.get("testid", ""))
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
            #   ?q= 按标题/会话号子串过滤，?limit= 控制条数（由 ChatStore.list clamp）。
            serve_sessions_list(self, q)
        elif path == "/ai/sessions/messages":
            # ★ 某个会话的全部消息（历史回放）。
            serve_sessions_messages(self, q)
        elif path == "/ai/ask":
            # ★ 真问答：转给盒子上的 agent，把它的回答**逐字**流回来（只读问答，不触发动作）。
            #   ★ P1：服务端同时把这一问/这一答落盘（浏览器不用 POST 消息）。
            #   ★ 批次 7：会落盘/调模型 → 同样要求写认证（失败在解析/落盘/调模型前）。
            if not write_auth.check(self.headers):
                self._write_unauthorized()
                return
            why = validate_ask_input(q.get("q", ""), q.get("device", ""))
            if why:
                self._json({"ok": False, "error": why}, 400)
                return
            self._sse(ai_ask_events(q.get("q", ""), q.get("sid", ""),
                                    store=chat_store(self),
                                    device=q.get("device", "")))
        elif path == "/ai/run":
            # ★ 只读页面：进度页骨架（Task 6 填内容）。**起任务**是 POST 那条。
            self._send(render_ai_run(self.data_dir, self.share_dir, q))
        elif path == "/ai/fig":
            # ★ 转发报告图（只读，白名单在 figure_rel：只能读 图/ 底下的 .svg）。
            serve_ai_figure(self, q.get("name", ""))
        elif path == "/ai/figs":
            # ★ 当前有哪些图 + **中文图题**，而且按报告里的图序排好 ——
            #   原来只回文件名（页面用文件名当图注、还按字母序排，跟报告对不上）。
            self._json({"figs": fig_ordered(self.share_dir)})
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
            if _deep and not write_auth.check(self.headers):
                self._write_unauthorized()
                return
            self._json(agent_health_snapshot(deep=_deep))
        elif path == "/report/status":
            try:
                _since = int(q.get("since") or 0)
                if _since < 0:
                    _since = 0
            except (TypeError, ValueError):
                _since = 0
            self._json(report_status(self.data_dir, self.share_dir, _since))
        elif path == "/report/file":
            # ★ 四个通道都要转发 —— 早先这里只传 a/b，服务端拼出的文件名少两段，
            #   于是链接明明带了 c/d 却报 404（查了半天才发现是路由把它们吃了）。
            serve_report(self, q.get("a", ""), q.get("b", ""),
                               q.get("c", ""), q.get("d", ""),
                               dl=bool(q.get("dl")))
        elif path == "/report/raw":
            # ★ 历史归档**按文件名直开**：归档名带时间戳，通道还原不回去 ——
            #   走 /report/file 会掉进"退最新一份"，点历史却打开最新（正是要修的毛病）。
            serve_report_raw(self, q.get("name", ""), dl=bool(q.get("dl")))
        else:
            self._send(page("没找到", "<h1>404</h1><p><a href='/ai'>回到首页</a></p>"), 404)




    def do_POST(self):
        u0 = urlparse(self.path)
        q0 = {}
        if u0.query:
            for kv in u0.query.split("&"):
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    q0[k] = unquote(v)
        # ★ 批次 7：所有 POST（除明确豁免）最前统一写认证 —— 失败时不读/解析 body、
        #   不产生队列/文件/进程/模型副作用。
        if not self._write_allowed(u0.path):
            return
        # W3 报告层：融合/单设备报告任务 + 报告集草稿/保存（必须在统一写认证之后）
        if u0.path == "/report/fusion/start":
            import fusion_report
            fusion_report.http_start(self)
            return
        if u0.path == "/report/fusion/cancel":
            import fusion_report
            fusion_report.http_cancel(self)
            return
        if u0.path == "/report-sets/draft":
            import fusion_report
            fusion_report.http_report_sets_draft(self)
            return
        if u0.path == "/report-sets/save":
            import fusion_report
            fusion_report.http_report_sets_save(self)
            return
        if u0.path == "/write/unlock":
            self._write_unlock()
            return
        if u0.path == "/write/lock":
            self._write_lock()
            return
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
        if u0.path == "/neware/steps/api/analyze":
            serve_step_analyze(self)
            return
        if u0.path == "/neware/steps/api/compute":
            serve_step_compute(self)
            return
        if u0.path == "/neware/steps/api/revise":
            serve_step_revise(self)
            return
        if u0.path == "/neware/steps/api/export":
            serve_step_export(self)
            return
        if u0.path == "/neware/steps/api/xml":
            serve_step_xml(self)
            return
        if u0.path == "/neware/grid/api/control":
            serve_control_submit(self)
            return
        if u0.path == "/neware/grid/api/startstop":
            serve_startstop_submit(self)
            return
        if u0.path == DH_WORK_PREFIX + "/start":
            serve_donghua_start(self)
            return
        if u0.path.startswith(DH_API_PREFIX):
            proxy_donghua_api(self, u0, "POST")
            return
        if u0.path == "/donghua/preview":
            serve_donghua_form(self, False)
            return
        if u0.path == "/donghua/build":
            serve_donghua_form(self, True)
            return
        if u0.path == "/ai/run":
            _ds = [q0.get(k, "").strip() for k in ("ds_a", "ds_b", "ds_c", "ds_d")]
            _allow = q0.get("confirm_unfinished", "").strip().lower() in ("1", "true", "yes")
            _vok, _vmsg = validate_report_choice(
                self.data_dir, *_ds, allow_unfinished=_allow)
            if not _vok:
                self._json({"ok": False, "msg": _vmsg})
                return
            ok, msg = report_start(self.data_dir, self.share_dir,
                                   _ds[0], _ds[1], "auto", _ds[2], _ds[3],
                                   allow_unfinished=_allow)
            payload = {"ok": ok, "msg": msg}
            if ok:
                payload.update({"ds_a": _ds[0], "ds_b": _ds[1],
                                "ds_c": _ds[2], "ds_d": _ds[3]})
            self._json(payload)
            return
        if u0.path == "/ai/report-approve":
            pend = mcp_actions.read_pending(self.data_dir)
            if not pend:
                self._json({"ok": False, "msg": "这个请求已经处理过了（或已过期）。"})
                return
            four = [str(pend.get(k, "")).strip() for k in ("ds_a", "ds_b", "ds_c", "ds_d")]
            _allow = q0.get("confirm_unfinished", "").strip().lower() in ("1", "true", "yes")
            _vok, _vmsg = validate_report_choice(
                self.data_dir, *four, require_four=True, allow_unfinished=_allow)
            if not _vok:
                if pend.get("unfinished") and not _allow:
                    self._json({"ok": False, "msg": _vmsg, "need_confirm": True})
                    return
                mcp_actions.clear_pending(self.data_dir)
                self._json({"ok": False, "msg": _vmsg})
                return
            ok, msg = report_start(self.data_dir, self.share_dir, four[0], four[1], "auto",
                                   ds_c=four[2], ds_d=four[3], requested_by="agent",
                                   allow_unfinished=_allow)
            payload = {"ok": ok, "msg": msg}
            if ok:
                mcp_actions.clear_pending(self.data_dir)
                payload.update({"ds_a": four[0], "ds_b": four[1],
                                "ds_c": four[2], "ds_d": four[3]})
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
            serve_asr(self)
            return
        if u0.path == "/ai/sessions":
            serve_sessions_create(self)
            return
        if u0.path == "/ai/sessions/rename":
            serve_sessions_rename(self)
            return
        if u0.path == "/ai/sessions/delete":
            serve_sessions_delete(self)
            return
        if u0.path == "/mcp":
            self._mcp()
            return
        if u0.path == "/report/start":
            _ds = [q0.get(k, "").strip() for k in ("ds_a", "ds_b", "ds_c", "ds_d")]
            _allow = q0.get("confirm_unfinished", "").strip().lower() in ("1", "true", "yes")
            _vok, _vmsg = validate_report_choice(
                self.data_dir, *_ds, allow_unfinished=_allow)
            if not _vok:
                self._json({"ok": False, "msg": _vmsg})
                return
            ok, msg = report_start(self.data_dir, self.share_dir, _ds[0], _ds[1],
                                   q0.get("source", "auto").strip() or "auto",
                                   _ds[2], _ds[3], allow_unfinished=_allow)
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
        # ★ 批次 7：DELETE 同样在解析/代理之前统一写认证（channels 豁免与 POST 一致）。
        if not self._write_allowed(u.path):
            return
        if u.path.startswith(DH_API_PREFIX):
            proxy_donghua_api(self, u, "DELETE")
            return
        self._json({"error": "not found"}, 404)






# ---------------------------------------------------------------------------
# 生成报告：起一个后台任务 + 跟读它的日志（网页上点按钮用）
#
# ★ 这里**只起进程、只读日志**，报告链路本身一个字不改。
#   进度靠日志里的阶段标记点亮 —— 那些标记是 换通道出报告.sh / 出报告.sh
#   自己打印的，所以进度显示和报告逻辑天然同步，不会"改了一边忘另一边"。
# ---------------------------------------------------------------------------
# ★ 这两个文件**不能放在 报告任务/ 里面** —— 报告程序第一步就是 rmtree 重建那个目录，
#   会把它们清掉（实测：任务在跑、日志和状态却查不到）。放数据目录外面的 logs/。
#   （产物目录名不在这里写死 —— 唯一出处是 REPORT_DIRS，见 report_dirs()。）

# 报告"停滞"阈值（秒）：任务还写着 running、日志却这么久没更新，就当它卡住了。
# ★ 为什么用环境变量：35B 只有一条执行槽，模型排队时间会随别人的请求变长；
#   阈值要能按现场调整，不该为了改一个数去改代码、重新部署。
# ★ 它只产出"提示"，**绝不改 state / rc / finished** —— 判死仍由进程探活与日志收尾标记负责。

# ⚠ 元组第二个字段（"人话标签"）**已经没人消费**了：进度页的模块名现在来自
#   `ui_ai.MODULE_BY_MARK`（那边才是唯一出处），`report_status` 只回 stage 索引与日志行。
#   别拿这里的标签去显示 —— 它还写着旧说法（"AI 撰写判断正文"等），一用就把旧词带回界面。




# ---------------------------------------------------------------------------
# 「正在写」：AI 那一步的正文，边收边写进任务包里的一个小文件
#
#   ★ 写入端在 `报告任务_脚手架/write_ai_sections.py`，那边叫 LIVE_REL，是**相对任务包**
#     的（`段落/_正在写.txt`）；这里要的是**相对共享目录**，所以前面接上任务包目录名。
#     两处必须对得上，否则页面**永远不出字**，而且从别处看不出来 ——
#     selftest_ui_ai 有一条断言钉住 "AI_LIVE_REL == (REPORT_TASK_DIR,) + LIVE_REL"。
# ---------------------------------------------------------------------------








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
#   REPORT_DIRS 里（报告库的 glob 扫得到），又不会被这条流水线重建。
# ---------------------------------------------------------------------------






# ★ 取消任务的收尾标记。report_cancel() 写完它才算"取消完成"；
#   report_state() **优先**认它 —— 见 report_state 里那段注释（僵尸进程的坑）。














# 入口脚本只认这三个来源（实测：传别的它当场 rc=2 退出 —— 2026-10-16 把 "agent-request"
# 传进去就被拒了）。所以"谁提的"**不能塞进这个参数**，要另记（见 requested_by）。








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
# 预算：4 项配置 × 0.8 + 深探针 1.6 = 4.8 秒 ≤ 5 秒（selftest_observability 钉着这条算术）
# ★ 注意是 Lock 而不是 RLock：体检函数不会重入；锁只在短超时窗口内持有。





# ---------------------------------------------------------------------------

def main() -> int:
    p = argparse.ArgumentParser(description="电研智枢 数据控制台（只读网页界面）")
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
    print(f"电研智枢 数据控制台 v{VERSION}")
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
# SEAL_B64_END




# ★ ui_ai 不反向 import 本模块 —— 由这里把**当前模块对象**递给它。
#   直接让 ui_ai `import console` 的话，在"以 __main__ 运行"时会把本文件当另一个模块再执行一遍
#   （于是存在两份 REPORT_STAGES，进度条与自检各看一份）。
ui_bind(sys.modules[__name__])


# ★ 入口守卫必须放在**文件最后**：main() 会一直阻塞在 HTTP 服务上，
#   写在它后面的定义永远不会执行（2026-10-10 就这么把 seal_uri 弄丢过一次）。
if __name__ == "__main__":
    raise SystemExit(main())
