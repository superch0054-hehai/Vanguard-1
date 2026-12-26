"""数据页 / 数据集详情页（从 console.py 原样抽出，2026-12-05，逻辑未改）。"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import paths
import data_contract
import dataset_access
from soh_view import display_soh, display_note
from figures import MASS_G, ce_never_healthy, cycles_of, sp_implausible
from neware_client import STEPTYPE_NAMES
from dataset_info import (
    STEPS_PREVIEW_ROWS, VERSION, bucket_only_records, esc, find_dataset_dirs,
    human_dur, human_qty, human_size, latest_status_age, load_manifest,
    load_status, page, resolve_soh, retention_caveat,
)
from ui import layout as ui_layout
from ui.shell import human_ts
from ui.css import DATA_CSS, DETAIL_CSS


KEY_METRICS = [
    ("cycle_count", "循环数", ""),
    ("capacity_retention_pct", "容量保持率", " %"),
    ("coulomb_efficiency_last_pct", "库仑效率（末圈）", " %"),
    ("energy_efficiency_last_pct", "能量效率（末圈）", " %"),
    ("dcir_growth_pct", "DCIR 增长率", " %"),
]


def _fmt_metric(value) -> str:
    try:
        return f"{float(value):.4g}"
    except (TypeError, ValueError):
        return ""


def _nice_axis_max(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(v) or v <= 0:
        return None
    step = 10 ** (math.floor(math.log10(v)) - 1)
    return round(math.ceil(v * 1.05 / step) * step, 6)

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

def render_home(root: Path, share_dir: Path | None, msg: str = "") -> bytes:
    recs = load_manifest(root)
    st = load_status(root)
    age_txt, age_cls = latest_status_age(st)

    rows = []
    n_flagged = 0
    for r in recs:
        soh = display_soh(root, r)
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
            f"<td><code>{esc(r.get('barcode') or '（空）')}</code> {esc(display_note(soh))}</td>"
            f"<td>{esc(soh.get('cycle_count', '—'))}</td>"
            f"<td>{ret_cell}</td>"
            f"<td>{esc(r.get('detail_count', 0))}</td>"
            f"<td>{'✅' if r.get('upload_complete') else '⚠️ 未传完'}</td>"
            f"<td>{esc(human_ts(r.get('collected_at')))}</td>"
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
                esc(human_ts(r["updated_at"])))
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
                          extra_css=DATA_CSS)

DETAIL_ERROR_TITLE = "数据详情暂不可用"
DETAIL_ERROR_TEXTS = {
    "snapshot_busy": "数据集正在被采集器写入，请稍后重试。",
    "data_unavailable": "数据集暂时无法读取，请稍后重试。",
    "data_corrupt": "数据文件损坏或格式不正确，无法查看详情。",
    "generic": "数据详情暂时无法使用，请稍后重试。",
}
_DETAIL_ERROR_BY_STATUS = {
    "snapshot_busy": "snapshot_busy",
    "data_unavailable": "data_unavailable",
    "data_corrupt": "data_corrupt",
}

def _detail_error_kind(exc: BaseException) -> str:
    if isinstance(exc, dataset_access.DatasetAccessError):
        status = getattr(exc, "status", "")
        return _DETAIL_ERROR_BY_STATUS.get(status, "generic")
    return "generic"

def _detail_error_page(root: Path, kind: str) -> bytes:
    """详情页读取失败时的固定整页错误页（HTTP 200；不泄路径/异常/数据）。"""
    key = kind if kind in DETAIL_ERROR_TEXTS else "generic"
    msg = DETAIL_ERROR_TEXTS[key]
    body = (
        '<div class="banner">'
        f'<h1>{DETAIL_ERROR_TITLE}</h1>'
        f'<p>{esc(msg)}</p>'
        '<p><a class="btn" href="/neware/datasets/neware">打开数据集页</a></p>'
        '</div>'
    )
    return ui_layout.page(root, DETAIL_ERROR_TITLE, body,
                          "/neware/datasets/neware", extra_css=DETAIL_CSS)

def render_dataset(root: Path, rec: dict) -> bytes:
    """单颗电芯的详情页（从数据页那行的「查看」进来）。

    ★ 已套新外壳（ui.shell + DETAIL_CSS）：**内容与图表逻辑一字未动**，只换了
      页头/页脚/水印。改动面仅三处：
        ① 旧页头 brand() 那两行搬进正文（h1 + .sub）—— 外壳的页头只放平台名，
           不放本页名字（否则页面上就没有块地方写"这是哪一页"了）；
        ② 正文里两个"共享目录"、一个"数据完整性"改成了人话（"数据目录"/"数据是否传完"）
           —— 界面文案不许有计算机味的词，详情页也要过那一关（见 selftest_ui_ai ㉙）。
        ③ 返回改 ui.shell。
      ⚠ 旧外壳 page()/CSS/PAGE 仍留着 —— 404 与出错页还在用（本页 404 也走那边）。
    """
    ddir = find_dataset_dirs(root, rec)
    soh = rec.get("soh") if isinstance(rec.get("soh"), dict) else {}

    # 逐圈数据**先算一次**：下面指标表那两颗 ⚠ 要不要显示，取决于 sp_bad / ce_bad。
    # （踩过：在指标表里用了 ce_bad，而它要到后面的图表段才赋值 —— 详情页直接 500，
    #   而且只有真去点页面才看得出来。静态检查不报，测试不跑也发现不了。）
    sp_bad = None       # 比容量超出合理量级时的最大值（质量假设用错了）
    ce_bad = None       # 整段测试的放电/充电容量比最大值（低于 50% = 电芯没在放电）
    cs: list[dict] = []
    steps: list[dict] = []
    if ddir is not None:
        try:
            dataset_id = data_contract.dataset_id_for_record(rec)
            if not dataset_id:
                return _detail_error_page(root, "data_unavailable")
            run = dataset_access.resolve_run(root, dataset_id)
            if run is None:
                return _detail_error_page(root, "data_unavailable")
            snapshot = dataset_access.open_snapshot(run)
            metrics = dataset_access.snapshot_metrics(snapshot)
            soh_value = metrics["soh"] if isinstance(metrics, dict) else None
        except dataset_access.DatasetAccessError as exc:
            if getattr(exc, "status", "") == "no_steps":
                # 目录在但还没有有效工步层：按旧空图路径降级（缓存 soh、空 cs/steps）
                soh = rec.get("soh") if isinstance(rec.get("soh"), dict) else {}
            else:
                return _detail_error_page(root, _detail_error_kind(exc))
        except Exception:
            return _detail_error_page(root, "generic")
        else:
            soh = soh_value if isinstance(soh_value, dict) else {}
            try:
                cs = cycles_of(snapshot.canonical_steps, mass_g=MASS_G)
            except (OSError, ValueError, TypeError):
                cs = []
            except Exception:
                return _detail_error_page(root, "generic")
            steps = snapshot.steps[:STEPS_PREVIEW_ROWS]
        if cs:
            sp_bad = sp_implausible(cs)
            ce_bad = ce_never_healthy(cs)

    outlier = retention_caveat(soh)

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
    first_cap = soh.get("first_discharge_cap_mah")
    if first_cap is not None:
        metrics.append(f"<tr><td>首圈放电容量</td><td><b>{esc(_fmt_metric(first_cap))} mAh</b></td></tr>")
    if cs and cs[0].get("dis_sp") is not None:
        metrics.append("<tr><td>首圈放电比容量</td>"
                       f"<td><b>{esc(_fmt_metric(cs[0]['dis_sp']))} mAh/g</b></td></tr>")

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
            cap_vals = [float(r["dis_sp"]) for r in cs
                        if isinstance(r.get("dis_sp"), (int, float))]
            later_rows = [r for r in cs if int(r.get("cycle") or 0) > 1
                          and isinstance(r.get("dis_sp"), (int, float))]
            cap_max_all = _nice_axis_max(max(cap_vals)) if cap_vals else None
            cap_max_later = (_nice_axis_max(max(float(r["dis_sp"]) for r in later_rows))
                             if later_rows else None)
            later_from = int(later_rows[0]["cycle"]) if later_rows else None
            scale_cfg = {"all": cap_max_all, "later": cap_max_later,
                         "laterFrom": later_from}
            later_disabled = "" if cap_max_later is not None else " disabled"
            y_cap = {"type": "value", "name": "放电比容量 (mAh/g)",
                     "nameLocation": "middle", "nameGap": 56,
                     "min": 0,
                     "splitLine": {"lineStyle": {"color": "#eeeeee"}}}
            if cap_max_all is not None:
                y_cap["max"] = cap_max_all
            opt_main = {
                "tooltip": {"trigger": "axis"},
                "legend": {"data": ["放电比容量", "库仑效率"], "top": 6, "right": 10},
                "grid": {"left": 76, "right": 92, "top": 44, "bottom": 86},
                # minInterval=1：圈号只能是整数。否则**只有 1 圈**时 ECharts 会按浮点分刻度，
                # 轴上出现 0.2 / 0.4 / 0.6 圈这种没意义的标签（实测就是这么显示的）。
                "xAxis": {"type": "value", "name": "循环号", "minInterval": 1,
                          "nameLocation": "middle", "nameGap": 32},
                "yAxis": [
                    y_cap,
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
   <label class="chart-scale">容量轴
    <select id="chart-scale" aria-label="容量轴量程">
     <option value="all">全部（含首圈）</option>
     <option value="later"{later_disabled}>第 2 圈起</option>
    </select></label>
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
  const scaleCfg = {json.dumps(scale_cfg, ensure_ascii=False)};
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
      if (!i) {{
        const sel = document.getElementById('chart-scale');
        const mode = sel ? sel.value : 'all';
        const capMax = mode === 'later' && scaleCfg.later != null ? scaleCfg.later : scaleCfg.all;
        if (capMax != null) axes[0].max = capMax;
      }}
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
  const scaleSel = document.getElementById('chart-scale');
  function applyScale(silent) {{
    const mode = scaleSel ? scaleSel.value : 'all';
    const later = mode === 'later' && scaleCfg.later != null && scaleCfg.laterFrom != null;
    const max = later ? scaleCfg.later : scaleCfg.all;
    if (max != null) charts[0].setOption({{yAxis:[{{max:max}}]}});
    const lo = later ? scaleCfg.laterFrom : minCycle;
    charts.forEach(c=>c.dispatchAction({{type:'dataZoom',startValue:lo,endValue:maxCycle}}));
    updateRange();
    if (!silent) status.textContent = later
      ? '容量轴已切到第 '+scaleCfg.laterFrom+' 圈起；切回「全部」可查看首圈容量。'
      : '容量轴已包含全部圈（含首圈）。';
  }}
  if (scaleSel) scaleSel.onchange = () => applyScale(false);
  document.getElementById('chart-reset').onclick = () => {{
    if (scaleSel) scaleSel.value = 'all';
    applyScale(true);
    charts.forEach(c=>c.dispatchAction({{type:'dataZoom',start:0,end:100}}));
    updateRange();
    status.textContent = '已恢复全部循环；图例选择保持不变。';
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
  <tr><td>采集时间</td><td>{esc(human_ts(rec.get('collected_at')))}</td></tr>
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
                          extra_css=DETAIL_CSS)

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

ECHARTS_ROUTE = "/assets/echarts.min.js"


def show_dataset(h, channel: str, testid: str):
    rec = next((r for r in load_manifest(h.data_dir)
                if str(r.get("channel")) == channel
                and str(r.get("testid")) == testid), None)
    if rec is None:
        rec = next((r for r in bucket_only_records(Path(h.data_dir))
                    if str(r.get("channel")) == channel
                    and str(r.get("testid")) == testid), None)
    if rec is None:
        h._send(page("没找到", "<h1>没有这个数据集</h1>"
                                   "<p><a href='/ai'>回到首页</a></p>"), 404)
        return
    h._send(render_dataset(h.data_dir, rec))

