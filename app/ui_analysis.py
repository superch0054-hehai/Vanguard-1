# -*- coding: utf-8 -*-
"""数据分析工作台（正式页 `/neware/analysis`）—— 左控制 / 右图表，读真实数据集。

它是什么：把预览版 `/preview/analysis` 的交互方向**落到正式前端**——
  左侧是"选哪份数据、看哪一段、按什么口径"，右侧是证据区（指标卡 + 三张图卡）。
  套平台外壳（208px 侧栏），所以控制面板只有约 280px，不再搬预览版那条 306px 独立栏。

★ 与预览页的关系：只借鉴交互思路，**不 import `ui_preview_analysis`**。
  正式页要能单独下线/单独演进，预览页继续留在 `/preview/analysis` 做对照。

★ 口径（与报告、数据页、详情页同一套，不许在这里另立一套）：
  * 保持率基准圈 = `probe.RETENTION_BASELINE_CYCLE`（第 4 圈，单一出处）；
  * 数据读取统一走 `dataset_access` 只读快照（持锁各取一次 steps/progress，
    锁外算指标），同一份快照里的 finished 与指标一起决定末圈剔除和曲线区间；
  * 圈数/容量一律现算（`cycles_of(snapshot.canonical_steps)` / 快照指标），**不读 manifest
    里缓存的圈数**（那是采集那一刻按当时代码算的，口径改过就过期；下拉框里也不写圈数）；
  * **不传 mass_g**：本页画放电容量（mAh）。比容量要活性物质质量，而质量是"人给"的
    信息（协议报文里没有这个字段），这一页不引入质量假设。

★ 只读：不写数据、不碰测试机、不生成报告。
"""
from __future__ import annotations

import html
import json
from pathlib import Path

import data_contract
import dataset_access
from ui.css import ANALYSIS_CSS
from ui import layout as ui_layout
from ui import view_models as vm
from figures import cycles_of
from probe import RETENTION_BASELINE_CYCLE


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def _short(ch) -> str:
    """`27-188-10-4` → `10-4`（界面上一律用短名，与数据页/报告一致）。"""
    parts = str(ch or "").split("-")
    return "-".join(parts[2:]) if len(parts) == 4 else str(ch or "—")


def _key(rec: dict) -> str:
    """数据集键 = `channel|testid`。

    ★ `testid` 不唯一（同批启动的通道会共用），所以键里必须带 channel ——
      任何按 testid 找数据的代码都要带上它。
    """
    return str(rec.get("channel") or "") + "|" + str(rec.get("testid") or "")


def _label(rec: dict) -> str:
    # 下拉框里**不写圈数**：manifest 里那份是采集时缓存的，可能已经过期；
    # 圈数以右侧现算的指标为准（项目口径：页面数字必须用当前代码算）。
    return f"{_short(rec.get('channel'))} · t{rec.get('testid') or '—'}"


def _num(v, nd: int = 2):
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def _human_time(v) -> str:
    """时间一律 `YYYY-MM-DD HH:MM`（ISO 的 `T` 是给机器看的，界面上不出现）。"""
    s = str(v or "").strip()
    if not s:
        return "—"
    return s.replace("T", " ")[:16]


def _metric(v, nd: int = 2) -> str:
    x = _num(v, nd)
    return "—" if x is None else f"{x:,.{nd}f}"


# ---------------------------------------------------------------------------
# 数据层：列数据集 / 读一份数据集
# ---------------------------------------------------------------------------

def datasets(root: Path) -> list[dict]:
    """只列**真的能画图**的数据集（目录里有 steps.csv），按通道 + 测试号倒序。

    为什么要筛 steps.csv：这一页的每一条曲线都来自工步层；没有 steps.csv 的桶
    点进来只会是一屏空图，不如不列（数据页仍然会列出它们，那是另一件事）。
    """
    from dataset_info import find_dataset_dirs, load_manifest
    from source_binding import table_path

    out = []
    for rec in load_manifest(Path(root)):
        ddir = find_dataset_dirs(Path(root), rec)
        try:
            steps = table_path(ddir, "steps") if ddir else None
            if steps and steps.exists():
                out.append(rec)
        except (ValueError, OSError):
            continue
    out.sort(key=lambda r: (
        _short(r.get("channel")),
        -int(str(r.get("testid"))) if str(r.get("testid") or "").isdigit() else 0,
    ))
    return out


def read_dataset(root: Path, rec: dict) -> dict:
    """读一个数据集 → 只给页面用的结构（序列 + 指标 + 说明）。

    ★ 统一走 `dataset_access` 只读快照：ID 派生 → resolve_run → open_snapshot
      → snapshot_metrics；指标与曲线来自同一份 steps/progress 快照。
    """
    root = Path(root)
    dataset_id = data_contract.dataset_id_for_record(rec)
    if not dataset_id:
        raise dataset_access.DatasetAccessError(
            "data_unavailable", "数据集暂时无法读取")
    run = dataset_access.resolve_run(root, dataset_id)
    if run is None:
        raise dataset_access.DatasetAccessError(
            "data_unavailable", "数据集暂时无法读取")

    cycles: list[dict] = []
    try:
        snapshot = dataset_access.open_snapshot(run)
    except dataset_access.DatasetAccessError as exc:
        if exc.status != "no_steps":
            raise
        # 取锁成功但没有可解析的工步层：保持旧空图降级，不解析 progress。
        cached = rec.get("soh") if isinstance(rec, dict) else None
        soh = cached if isinstance(cached, dict) else {}
        fin = None
    else:
        snap_metrics = dataset_access.snapshot_metrics(snapshot)
        soh_raw = snap_metrics.get("soh") if isinstance(snap_metrics, dict) else None
        soh = soh_raw if isinstance(soh_raw, dict) else {}
        fin = snapshot.finished
        try:
            # ★ 不传 mass_g：只画放电容量（mAh），不引入活性物质质量的假设。
            cycles = cycles_of(snapshot.canonical_steps)
        except (OSError, ValueError, TypeError):
            cycles = []          # 坏文件当"没有数据"，页面不许 500

        # 末圈剔除口径来自同一份快照的指标；按有效区间对齐 CE / 容量 / 内阻，
        # 保证同一页上的曲线和保持率是同一批圈（否则末圈半圈会把图拉出一个假的坑）。
        rng = soh.get("cycle_range") if soh.get("available") else None
        if rng and len(rng) == 2:
            lo, hi = int(rng[0]), int(rng[1])
            cycles = [c for c in cycles if lo <= int(c.get("cycle") or 0) <= hi]

    status, status_cls = _status(fin)

    # 基准圈只认 probe 那个常量（单一出处）。不读 soh 里可能被改过的同名字段，
    # 也不在页面上另开一个"基准圈"配置。
    base = int(RETENTION_BASELINE_CYCLE)

    base_cap = None
    for c in cycles:
        if int(c.get("cycle") or 0) == base and c.get("dis"):
            base_cap = float(c["dis"])
            break

    ret = []
    if base_cap:
        for c in cycles:
            dis = c.get("dis")
            ret.append([int(c["cycle"]),
                        round(float(dis) / base_cap * 100, 3) if dis else None])

    cap = [[int(c["cycle"]), _num(c.get("dis"), 4)] for c in cycles]
    ce = [[int(c["cycle"]), _num(c.get("ce"), 2)] for c in cycles]
    dcir = [[int(c["cycle"]), _num(c.get("dcir_mohm"), 1)]
            for c in cycles if c.get("dcir_mohm")]

    first = int(cycles[0]["cycle"]) if cycles else 1
    last = int(cycles[-1]["cycle"]) if cycles else 1

    notes = []
    dropped = soh.get("dropped_last_cycle")
    if dropped:
        notes.append(f"进行中的末圈（第 {dropped} 圈）已剔除，避免把半圈当成衰减。")
    if not base_cap:
        notes.append(f"还没跑到第 {base} 圈（保持率基准圈），保持率暂不计算。")
    if not dcir:
        notes.append("没有有效内阻数据；内阻图会显示为空。")
    if not cycles:
        notes.append("工步层没有可画的圈（steps.csv 为空，或没有完整的充放电对）。")
    if not soh.get("available") and soh.get("reason"):
        notes.append(str(soh["reason"]))

    # ★ 圈数用**现算的**：有 cycles 就以它为准（与曲线逐点同源）。
    #   没有 cycles 时才退回 soh 的计数（此时通常也是 None）—— 绝不读 manifest 缓存。
    cycle_count = len(cycles) if cycles else soh.get("cycle_count")

    metrics = {
        "cycleCount": cycle_count,
        "retention": _num(soh.get("capacity_retention_pct")),
        "ceLast": _num(soh.get("coulomb_efficiency_last_pct")),
        "dcirGrowth": _num(soh.get("dcir_growth_pct")),
        "retentionNote": soh.get("retention_note") or "",
    }
    return {
        "key": _key(rec),
        "label": _label(rec),
        "short": _short(rec.get("channel")),
        "channel": str(rec.get("channel") or ""),
        "testid": str(rec.get("testid") or ""),
        "status": status,
        "statusClass": status_cls,
        "range": [first, last],
        "baseline": base,
        "series": {"ret": ret, "cap": cap, "ce": ce, "dcir": dcir},
        "metrics": metrics,
        "notes": notes,
        "meta": {
            "collectedAt": _human_time(rec.get("collected_at")),
            "parserVersion": str(rec.get("parser_version") or "—"),
        },
    }


def _status(fin) -> tuple[str, str]:
    """桶的 finished 三态：True 已结束 / False 进行中 / None 老数据集没标记。

    ★ 第三态必须单独说（"状态未标记"），不能猜成"进行中"或"已结束"——
      老桶没有 progress.json，猜错会让"末圈剔没剔"变成一笔糊涂账。
    """
    if fin is False:
        return "进行中", "running"
    if fin is True:
        return "已结束", "ended"
    return "状态未标记", "unknown"


# ---------------------------------------------------------------------------
# 页面片段
# ---------------------------------------------------------------------------

def _options(recs: list[dict], selected: str, blank: str | None = None) -> str:
    out = []
    if blank is not None:
        out.append(f'<option value="">{_esc(blank)}</option>')
    for rec in recs:
        k = _key(rec)
        sel = " selected" if k == selected else ""
        out.append(f'<option value="{_esc(k)}"{sel}>{_esc(_label(rec))}</option>')
    return "".join(out)


def _panel(main: dict, recs: list[dict], cmp_data: dict | None,
           others: list[dict]) -> str:
    """页内控制条：选数据 / 范围 / 曲线开关 + 数据来源。

    ★ 2026-10-29 用户反馈：平台本身已有 208px 导航侧栏，这里再做一条 280px
      左栏会形成"双左栏"。所以控制项**整合进页面顶部**（`.an-toolbar`），
      页面保持单列；导航只留平台那一条。
    ★ 所有控件都**立刻生效**（select 提交、勾选框重画），不放一个"应用"总按钮：
      这一页的动作都便宜（本地现算），多一步确认只会让人以为没生效。
    ★ 只有一个数据集时，"对比数据集"下拉与"显示对比"开关都**禁用而不是隐藏**：
      隐藏会让人以为这一页没有对比能力，禁用才说得清"能力在、缺一份数据"。
    """
    cmp_options = _options(others, _key(cmp_data) if cmp_data else "", "不对比")
    if cmp_data:
        cmp_check = (f'<label class="an-check"><input type="checkbox" id="an-cmp" checked> '
                     f'显示对比（{_esc(cmp_data["short"])}/t{_esc(cmp_data["testid"])}）'
                     '</label>')
    elif others:
        cmp_check = ('<label class="an-check an-check-off">'
                     '<input type="checkbox" id="an-cmp" disabled> '
                     '显示对比（未选择对比数据集）</label>')
    else:
        cmp_check = ('<label class="an-check an-check-off">'
                     '<input type="checkbox" id="an-cmp" disabled> '
                     '显示对比（只有这一份数据集）</label>')

    return (
        '<div class="an-tool an-tool-select">'
        '<form class="an-form" id="an-form" method="get" action="/neware/analysis">'
        '<div class="an-field"><label for="an-ds">数据集</label>'
        f'<select id="an-ds" name="ds" onchange="this.form.submit()">'
        f'{_options(recs, main["key"])}</select></div>'
        '<div class="an-field"><label for="an-cmp-sel">对比数据集 '
        '<span>可选</span></label>'
        f'<select id="an-cmp-sel" name="cmp" onchange="this.form.submit()"'
        f'{" disabled" if not others else ""}>{cmp_options}</select></div>'
        '<button class="an-ghost" type="submit">重新读取</button>'
        '</form></div>'

        '<div class="an-tool an-tool-range">'
        '<div class="an-group-title">显示范围</div>'
        '<div class="an-seg" id="an-range" role="group" aria-label="显示范围">'
        '<button type="button" data-range="all" class="on">全部</button>'
        '<button type="button" data-range="recent">最近 20 圈</button>'
        '<button type="button" data-range="base">基准圈附近</button>'
        '<button type="button" data-range="custom">自定义</button></div>'
        '<div class="an-custom" id="an-custom" hidden>'
        '<input id="an-from" type="number" inputmode="numeric" aria-label="起始圈">'
        '<span>–</span>'
        '<input id="an-to" type="number" inputmode="numeric" aria-label="结束圈">'
        '<button type="button" id="an-apply">应用</button></div>'
        '<div class="an-range-note" id="an-range-note"></div></div>'

        '<div class="an-tool an-tool-curves">'
        '<div class="an-group-title">曲线</div>'
        '<div class="an-curve-grid">'
        '<label class="an-check"><input type="checkbox" id="an-ret" checked> 容量保持率</label>'
        '<label class="an-check"><input type="checkbox" id="an-ce" checked> 库仑效率</label>'
        '<label class="an-check"><input type="checkbox" id="an-cap" checked> 放电容量</label>'
        '<label class="an-check"><input type="checkbox" id="an-dcir" checked> DCIR</label>'
        + cmp_check +
        '<label class="an-check"><input type="checkbox" id="an-linked" checked> '
        '两图联动缩放</label>'
        '</div></div>'

        '<div class="an-tool an-tool-meta">'
        '<div class="an-meta-title">数据来源：</div><dl>'
        f'<dt>数据集</dt><dd>{_esc(main["short"])} / t{_esc(main["testid"])}</dd>'
        f'<dt>状态</dt><dd>{_esc(main["status"])}</dd>'
        f'<dt>采集时间</dt><dd>{_esc(main["meta"]["collectedAt"])}</dd>'
        f'<dt>数据版本</dt><dd>{_esc(main["meta"]["parserVersion"])}</dd>'
        '</dl></div>'
    )


def _kpi(label: str, value: str, unit: str, sub: str, cls: str) -> str:
    unit_html = f"<span>{_esc(unit)}</span>" if unit else ""
    return (f'<div class="an-kpi {cls}"><div class="an-kpi-k">{_esc(label)}</div>'
            f'<div class="an-kpi-v">{_esc(value)}{unit_html}</div>'
            f'<div class="an-kpi-s">{_esc(sub)}</div></div>')


def _kpis(main: dict, cmp_data: dict | None) -> str:
    m = main["metrics"]
    mc = (cmp_data or {}).get("metrics") or {}
    ret, ce, dg = m.get("retention"), m.get("ceLast"), m.get("dcirGrowth")

    if cmp_data:
        cmp_name = f"{cmp_data['short']}/t{cmp_data['testid']}"
        cycle_sub = f"对比 {cmp_name}：{mc.get('cycleCount') or '—'} 圈"
        ret_sub = (f"对比 {cmp_name}：{_metric(mc.get('retention'))} %"
                   if mc.get("retention") is not None else f"对比 {cmp_name}：—")
        ce_sub = "对比曲线见下图"
        dcir_sub = "对比曲线见下图"
    else:
        cycle_sub = f"有效区间 {main['range'][0]}–{main['range'][1]}"
        ret_sub = f"以第 {main['baseline']} 圈为基准"
        ce_sub = "充电 ÷ 放电"
        dcir_sub = "首圈 → 末圈"

    return (
        '<section class="an-kpis" aria-label="关键指标">'
        + _kpi("循环数", str(m.get("cycleCount") if m.get("cycleCount") is not None else "—"),
               "圈", cycle_sub, "an-kpi-cycle")
        + _kpi("容量保持率", "—" if ret is None else _metric(ret, 2), "%",
               (m.get("retentionNote") or ret_sub) if ret is None else ret_sub,
               "an-kpi-ret")
        + _kpi("末圈库仑效率", "—" if ce is None else _metric(ce, 2), "%",
               ce_sub, "an-kpi-ce")
        + _kpi("DCIR 增长", "—" if dg is None else _metric(dg, 2), "%",
               dcir_sub, "an-kpi-dcir")
        + "</section>"
    )


def _chart_card(idx: int, title: str, subtitle: str, badges: str,
                empty: str, note: str = "") -> str:
    """一张图卡：标题 + 徽标 + PNG 下载 + 画布 + 空状态。

    ★ 画布与空状态是**两个节点**：没有数据时把画布藏起来、显式写一句人话，
      而不是留一块空白（空白会让人以为"图在加载"）。
    """
    note_html = f'<p class="an-card-note">{_esc(note)}</p>' if note else ""
    return (
        f'<section class="an-card" id="an-card-{idx}" aria-labelledby="an-t-{idx}">'
        f'<div class="an-card-head"><div><h2 id="an-t-{idx}">{_esc(title)}</h2>'
        f'<p>{_esc(subtitle)}</p></div><div class="an-tools">{badges}'
        f'<button type="button" class="an-mini" data-dl="{idx}" '
        f'title="下载当前图 PNG">PNG</button></div></div>{note_html}'
        f'<div class="an-canvas" id="an-ch-{idx}" role="img" '
        f'aria-label="{_esc(title)}"></div>'
        f'<div class="an-empty" id="an-empty-{idx}" hidden>{_esc(empty)}</div>'
        '</section>'
    )


def _head_html(main: dict, cmp_data: dict | None) -> str:
    """页头：标题 + 当前数据集 + 状态/返回入口。控制条在页头下面、图表在上面。"""
    chip = (f'<span class="an-chip {main["statusClass"]}">{_esc(main["status"])}</span>')
    cmp_line = (f"对比 {cmp_data['short']}/t{cmp_data['testid']}" if cmp_data
                else "单数据集视图")
    ctx = (f"{main['metrics'].get('cycleCount') or '—'} 圈 · "
           f"基准圈 {main['baseline']} · {cmp_line}")
    detail = (f"/neware/dataset?channel={_esc(main['channel'])}"
              f"&amp;testid={_esc(main['testid'])}")
    return (
        '<header class="an-head"><div class="an-head-row"><div>'
        '<h1>数据分析工作台</h1>'
        f'<p class="an-sub">当前数据集 <b>{_esc(main["label"])}</b> ｜ {_esc(ctx)}</p>'
        '</div><div class="an-head-side">' + chip +
        '<a class="an-link" href="/neware/datasets/neware">← 返回数据集</a>'
        f'<a class="an-link" href="{detail}">数据集详情</a>'
        '</div></div></header>'
    )


def _main_html(main: dict, cmp_data: dict | None) -> str:
    notes = "".join(f"<span>{_esc(n)}</span>" for n in main["notes"])

    badges = f'<span class="an-badge">{main["metrics"].get("cycleCount") or "—"} 圈</span>'
    if cmp_data:
        badges += '<span class="an-badge an-badge-alt">对比 1 组</span>'
    c1_note = "" if main["series"]["ret"] else "没有可画的保持率数据（未到基准圈或缺少有效放电容量）。"
    c2_note = "" if main["series"]["cap"] else "没有可画的放电容量数据。"
    c3_note = "" if main["series"]["dcir"] else "没有有效内阻数据。"

    return (
        (f'<div class="an-notice">{notes}</div>' if notes else "")
        + _kpis(main, cmp_data)
        + _chart_card(0, "容量保持率与库仑效率",
                      "同一张图里看衰减和效率；竖虚线是保持率基准圈。",
                      badges + f'<span class="an-badge">基准 {main["baseline"]}</span>',
                      c1_note, main["metrics"].get("retentionNote") or "")
        + _chart_card(1, "逐圈放电容量",
                      "容量的绝对变化；对比数据集用虚线叠加。", badges, c2_note)
        + _chart_card(2, "内阻趋势",
                      "DCIR 的变化；首圈化成内阻很大，纵轴用对数。", badges, c3_note)
        + '<div class="an-foot">数据来自边缘端的工步层（steps.csv），'
        '所有指标按当前口径现算；这一页只读，不生成报告也不碰测试机。</div>'
    )


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

_ANALYSIS_ERROR_TEXTS = {
    "busy": "数据集正在被采集器写入，请稍后重试。",
    "unavailable": "数据集暂时无法读取，请稍后重试。",
    "corrupt": "数据文件损坏或格式不正确，无法进行分析。",
    "generic": "数据分析暂时无法使用，请稍后重试。",
}

_ANALYSIS_ERROR_BY_STATUS = {
    "snapshot_busy": "busy",
    "data_unavailable": "unavailable",
    "data_corrupt": "corrupt",
}


def _analysis_error_kind(exc: BaseException) -> str:
    if isinstance(exc, dataset_access.DatasetAccessError):
        status = getattr(exc, "status", "")
        return _ANALYSIS_ERROR_BY_STATUS.get(status, "generic")
    return "generic"


def _analysis_error_page(root: Path, kind: str) -> bytes:
    """分析页读取失败时的固定整页错误页（HTTP 200；不泄路径/异常/半页）。"""
    msg = _ANALYSIS_ERROR_TEXTS.get(kind, _ANALYSIS_ERROR_TEXTS["generic"])
    body = (
        '<div class="analysis-page"><section class="an-empty-box">'
        '<h1>分析暂不可用</h1>'
        f'<p>{_esc(msg)}</p>'
        '<p><a class="an-btn" href="/neware/datasets/neware">打开数据集页</a></p>'
        '</section></div>'
    )
    return ui_layout.page(root, "分析暂不可用", body,
                          "/neware/datasets/neware", extra_css=ANALYSIS_CSS)


def render_analysis(data_dir: Path, ds: str = "", cmp: str = "") -> bytes:
    """渲染整页。`ds` / `cmp` 都是 `channel|testid`；`cmp` 与 `ds` 相同则忽略。"""
    root = Path(data_dir)
    recs = datasets(root)
    if not recs:
        return _empty_page(root)

    by_key = {_key(r): r for r in recs}
    key = str(ds or "").strip()
    # ★ 2026-11-26 生产事故：ds 找不到时静默退回 recs[0]，214 的链接打开了
    #   188 的 10-1/t282 —— 用户看到的不是自己点的那份数据。明确给了却不存在
    #   就渲染空状态，**绝不**拿别人的数据集顶替；只有没给 ds 才默认第一份。
    if key and key not in by_key:
        return _missing_dataset(root, key, recs)
    main_rec = by_key.get(key) or recs[0]
    main_key = _key(main_rec)
    cmp_rec = by_key.get(str(cmp or "").strip())
    if cmp_rec is not None and _key(cmp_rec) == main_key:
        cmp_rec = None          # 自己和自己比没有意义：当成"不对比"，不报错

    try:
        main = read_dataset(root, main_rec)
        cmp_data = read_dataset(root, cmp_rec) if cmp_rec else None
    except Exception as exc:  # noqa: BLE001 - 任何读取失败都转固定错误页
        return _analysis_error_page(root, _analysis_error_kind(exc))
    # 对比下拉里排除主数据集本身（选它等于没选，不如不列）
    others = [r for r in recs if _key(r) != main_key]

    payload = json.dumps({"main": main, "cmp": cmp_data}, ensure_ascii=False,
                         separators=(",", ":"))
    # `</` 必须转义：载荷里只要出现 `</script>` 就会把脚本提前截断
    js = _JS.replace("__PAYLOAD__", payload.replace("</", "<\\/"))

    body = (
        '<div class="analysis-page">'
        f'{_head_html(main, cmp_data)}'
        f'<section class="an-toolbar" aria-label="分析设置">'
        f'{_panel(main, recs, cmp_data, others)}</section>'
        f'<section class="an-main">{_main_html(main, cmp_data)}</section>'
        '</div>'
        '<script src="/assets/echarts.min.js"></script>'
        f'<script>{js}</script>'
    )
    return ui_layout.page(root, "数据分析工作台", body,
                          "/neware/datasets/neware", extra_css=ANALYSIS_CSS)


def _empty_page(root: Path) -> bytes:
    """一个带 steps.csv 的数据集都没有时的空状态（仍然套平台外壳，不 500）。"""
    body = (
        '<div class="analysis-page"><section class="an-empty-box">'
        '<h1>还没有可分析的数据集</h1>'
        '<p>当前数据目录里没有带工步层（steps.csv）的数据集。'
        '等采集完成一轮之后再来，或先到数据集页确认采集是否正常。</p>'
        '<p><a class="an-btn" href="/neware/datasets/neware">打开数据集页</a></p>'
        '</section></div>'
    )
    return ui_layout.page(root, "数据分析工作台", body,
                          "/neware/datasets/neware", extra_css=ANALYSIS_CSS)


def _missing_dataset(root: Path, missing_key: str, recs: list[dict]) -> bytes:
    """`ds` 明确给了但不存在时的空状态：**绝不**换成别的数据集。

    页面不读任何桶、不嵌 DATA 载荷，只原样显示缺失的 key 和最多 20 个候选入口
    —— 静默降级会让用户把别人的曲线当成自己的（2026-11-26 生产事故）。
    214 本期 `collect=none`，一个桶都没有，额外写一句说明免得反复点。
    """
    # 候选入口用正常的 `analysis_href`（`-` 就写 `-`）。曾经为了"源码里不出现
    # 别的通道串"把 `-` 编码成 `%2D`，那是为了讨好断言而写的代码 —— 撤掉：
    # 这一页出现别的数据集的名字是**正常的**（它们就是可选入口），
    # 要防的是"把别人的数据画出来"，不是"名字出现"。
    links = [
        f'<a class="an-link" href="{_esc(vm.analysis_href(rec))}">'
        f'{_esc(vm.dataset_name(rec))}</a>'
        for rec in recs[:20]
    ]
    choices = ("<p>可选数据集：" + " · ".join(links) + "</p>") if links else ""
    note_214 = ""
    if missing_key.startswith("27-214-"):
        note_214 = ("<p>214 本期只实时看、不建数据集"
                    "（S2 白名单建桶后才会出现）。</p>")
    body = (
        '<div class="analysis-page"><section class="an-empty-box">'
        '<h1>没有这份数据集</h1>'
        f'<p>请求的数据集 <code>{_esc(missing_key)}</code> 不在当前数据目录里。'
        '为避免看错数据，这里不会自动换成别的数据集。</p>'
        f'{note_214}'
        f'{choices}'
        '<p><a class="an-btn" href="/neware/datasets/neware">打开数据集页</a></p>'
        '</section></div>'
    )
    return ui_layout.page(root, "数据分析工作台", body,
                          "/neware/datasets/neware", extra_css=ANALYSIS_CSS)


# ---------------------------------------------------------------------------
# 前端脚本
#   ★ 只用本地 ECharts（/assets/echarts.min.js，盒子外网不通），不引任何外部库。
#   ★ 所有数值都来自上面那份载荷；这里只负责"选范围 / 开关曲线 / 联动 / 存 PNG"。
# ---------------------------------------------------------------------------
_JS = r"""
(function(){
  "use strict";
  var DATA = __PAYLOAD__;
  var $ = function(id){ return document.getElementById(id); };
  var charts = [];
  var chartDefs = [];
  var preset = "all";
  var BASELINE = Number(DATA.main.baseline || 4);
  var MIN = Number(DATA.main.range[0] || 1);
  var MAX = Number(DATA.main.range[1] || MIN);
  var CMP = DATA.cmp || null;
  var lastRange = {from: MIN, to: MAX};
  var GROUP = "analysis-workbench";

  function hasData(rows){
    if (!rows || !rows.length) return false;
    for (var i = 0; i < rows.length; i++) {
      if (rows[i][1] !== null && rows[i][1] !== undefined) return true;
    }
    return false;
  }
  function line(name, rows, color, dashed, axis){
    return {
      name: name, type: "line", data: rows || [], yAxisIndex: axis || 0,
      showSymbol: false, connectNulls: false, animation: false,
      lineStyle: {width: dashed ? 1.6 : 2.2, color: color,
                  type: dashed ? "dashed" : "solid"},
      itemStyle: {color: color}, emphasis: {focus: "series"}
    };
  }
  function mainRows(k){ return DATA.main.series[k] || []; }
  function cmpRows(k){ return CMP ? (CMP.series[k] || []) : []; }
  function cmpOn(){ return !!(CMP && $("an-cmp") && $("an-cmp").checked); }

  function axisBase(){
    // 只有 1 圈时 x 轴上限 +1：否则轴上只剩一个刻度点，看着像"图画坏了"
    // （详情页同一个坑，处理方式保持一致）。
    return {
      type: "value", name: "循环号", nameLocation: "middle", nameGap: 26,
      min: "dataMin", max: (MAX === MIN ? MIN + 1 : "dataMax"), minInterval: 1,
      axisLine: {lineStyle: {color: "#cbd5e1"}},
      axisLabel: {color: "#64748b", fontSize: 11, hideOverlap: true},
      splitLine: {show: false}, axisTick: {show: false}
    };
  }
  function yAxis(name, max, type){
    return {
      type: type || "value", name: name, nameLocation: "middle", nameGap: 50,
      axisLabel: {color: "#64748b", fontSize: 11},
      nameTextStyle: {color: "#64748b", fontSize: 11},
      splitLine: {lineStyle: {color: "#eef3f9"}},
      axisLine: {show: false}, axisTick: {show: false},
      max: max || null
    };
  }
  function baseOption(r, yAxes, series, legend){
    return {
      animation: false,
      textStyle: {fontFamily: "-apple-system,BlinkMacSystemFont,Segoe UI,Microsoft YaHei,sans-serif"},
      grid: {left: 62, right: 28, top: 56, bottom: 38},
      tooltip: {trigger: "axis", confine: true, axisPointer: {type: "line"}},
      legend: {top: 0, left: 0, itemWidth: 14, itemHeight: 8,
               textStyle: {fontSize: 11, color: "#475569"}, data: legend},
      xAxis: axisBase(),
      yAxis: yAxes,
      dataZoom: [{type: "inside", xAxisIndex: 0, startValue: r.from,
                  endValue: (r.to === r.from ? r.from + 1 : r.to),
                  filterMode: "none"}],
      series: series
    };
  }
  // 保持率基准圈画一条竖虚线：读者要知道 100% 是相对哪一圈说的。
  function markBase(series){
    if (!series.length) return;
    if (BASELINE < MIN || BASELINE > MAX) return;
    series[0].markLine = {
      symbol: "none", silent: true,
      lineStyle: {color: "#94a3b8", type: "dashed", width: 1},
      label: {show: false},
      data: [{xAxis: BASELINE}]
    };
  }
  function buildRetention(r){
    var s = [], names = [];
    if ($("an-ret").checked) {
      var m = mainRows("ret");
      if (hasData(m)) { s.push(line("容量保持率", m, "#2563eb", false, 0)); names.push("容量保持率"); }
      if (cmpOn()) {
        var c = cmpRows("ret");
        if (hasData(c)) { s.push(line("容量保持率（对比）", c, "#60a5fa", true, 0)); names.push("容量保持率（对比）"); }
      }
    }
    if ($("an-ce").checked) {
      var m2 = mainRows("ce");
      if (hasData(m2)) { s.push(line("库仑效率", m2, "#0f9d76", false, 1)); names.push("库仑效率"); }
      if (cmpOn()) {
        var c2 = cmpRows("ce");
        if (hasData(c2)) { s.push(line("库仑效率（对比）", c2, "#34d399", true, 1)); names.push("库仑效率（对比）"); }
      }
    }
    markBase(s);
    return baseOption(r, [yAxis("容量保持率 (%)", null), yAxis("库仑效率 (%)", 110)], s, names);
  }
  function buildCapacity(r){
    var s = [], names = [];
    if ($("an-cap").checked) {
      var m = mainRows("cap");
      if (hasData(m)) { s.push(line("放电容量", m, "#d97706", false, 0)); names.push("放电容量"); }
      if (cmpOn()) {
        var c = cmpRows("cap");
        if (hasData(c)) { s.push(line("放电容量（对比）", c, "#f59e0b", true, 0)); names.push("放电容量（对比）"); }
      }
    }
    return baseOption(r, [yAxis("放电容量 (mAh)")], s, names);
  }
  function buildDcir(r){
    var s = [], names = [];
    if ($("an-dcir").checked) {
      var m = mainRows("dcir");
      if (hasData(m)) { s.push(line("DCIR", m, "#7c3aed", false, 0)); names.push("DCIR"); }
      if (cmpOn()) {
        var c = cmpRows("dcir");
        if (hasData(c)) { s.push(line("DCIR（对比）", c, "#a78bfa", true, 0)); names.push("DCIR（对比）"); }
      }
    }
    // 对数轴：首圈是化成循环，内阻比后续大一个量级以上，线性轴会把后面的变化压平。
    return baseOption(r, [yAxis("DCIR (mΩ)", null, "log")], s, names);
  }

  function currentRange(){
    var from = MIN, to = MAX;
    if (preset === "recent") {
      from = Math.max(MIN, MAX - 19);
    } else if (preset === "base") {
      from = Math.max(MIN, BASELINE - 5);
      to = Math.min(MAX, BASELINE + 10);
    } else if (preset === "custom") {
      var a = parseInt($("an-from").value, 10);
      var b = parseInt($("an-to").value, 10);
      if (!isNaN(a)) from = a;
      if (!isNaN(b)) to = b;
      if (from > to) { var t = from; from = to; to = t; }
      from = Math.max(MIN, Math.min(MAX, from));
      to = Math.max(MIN, Math.min(MAX, to));
    }
    return {from: from, to: to};
  }
  function setActive(){
    var btns = document.querySelectorAll("#an-range button");
    Array.prototype.forEach.call(btns, function(b){
      b.classList.toggle("on", b.getAttribute("data-range") === preset);
    });
    $("an-custom").hidden = preset !== "custom";
  }
  function apply(){
    var r = currentRange();
    lastRange = r;
    $("an-range-note").textContent = "当前显示 " + r.from + " – " + r.to + " 圈";
    chartDefs.forEach(function(def, i){
      var opt = def.build(r);
      var any = false;
      for (var k = 0; k < opt.series.length; k++) {
        if (hasData(opt.series[k].data)) { any = true; break; }
      }
      charts[i].setOption(opt, true);
      charts[i].resize();
      var empty = $("an-empty-" + i);
      var canvas = $("an-ch-" + i);
      if (empty) empty.hidden = any;
      if (canvas) canvas.style.display = any ? "" : "none";
    });
    if ($("an-linked").checked) { echarts.connect(GROUP); }
    else { echarts.disconnect(GROUP); }
  }
  function init(){
    if (!window.echarts) {
      Array.prototype.forEach.call(document.querySelectorAll(".an-canvas"), function(n){
        n.textContent = "图表资源未加载，请刷新页面。";
      });
      return;
    }
    chartDefs = [
      {build: buildRetention},
      {build: buildCapacity},
      {build: buildDcir}
    ];
    charts = chartDefs.map(function(def, i){
      // ★ 用 canvas 渲染器：SVG 渲染器下 getDataURL({type:"png"}) 实测返回的是
      //   `data:image/svg+xml` —— 文件扩展名写着 .png、内容其实是 SVG，
      //   拿去做 Word/PPT 会被拒。canvas 渲染器才真的能导出 PNG。
      var c = echarts.init($("an-ch-" + i), null, {renderer: "canvas"});
      c.group = GROUP;
      return c;
    });
    $("an-from").value = MIN;
    $("an-to").value = MAX;
    setActive();
    apply();
  }

  Array.prototype.forEach.call(document.querySelectorAll("#an-range button"), function(b){
    b.addEventListener("click", function(){
      var p = b.getAttribute("data-range");
      if (p === "custom") {
        preset = "custom";
        setActive();
        $("an-from").value = lastRange.from;
        $("an-to").value = lastRange.to;
      } else {
        preset = p;
        setActive();
        apply();
      }
    });
  });
  $("an-apply").addEventListener("click", function(){
    preset = "custom";
    setActive();
    apply();
  });
  ["an-ret", "an-ce", "an-cap", "an-dcir", "an-cmp"].forEach(function(id){
    var el = $(id);
    if (el) el.addEventListener("change", apply);
  });
  $("an-linked").addEventListener("change", function(){
    if ($("an-linked").checked) echarts.connect(GROUP);
    else echarts.disconnect(GROUP);
  });
  Array.prototype.forEach.call(document.querySelectorAll("[data-dl]"), function(btn){
    btn.addEventListener("click", function(){
      var i = parseInt(btn.getAttribute("data-dl"), 10);
      if (!charts[i]) return;
      var a = document.createElement("a");
      // canvas 渲染器下这里才是真的 PNG（SVG 渲染器会返回 svg+xml，见 init 那段注释）。
      a.href = charts[i].getDataURL({type: "png", pixelRatio: 2, backgroundColor: "#fff"});
      a.download = "analysis-" + DATA.main.short + "-t" + DATA.main.testid + "-" + (i + 1) + ".png";
      a.click();
    });
  });
  var timer = null;
  window.addEventListener("resize", function(){
    clearTimeout(timer);
    timer = setTimeout(function(){
      charts.forEach(function(c){ c.resize(); });
    }, 120);
  });
  init();
})();
"""
