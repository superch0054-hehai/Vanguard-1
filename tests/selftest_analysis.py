#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据分析工作台（正式页 `/neware/analysis`）的离线自检。

测四层，每层坏法不同、互不覆盖：
  ① 数据层：只列有 steps.csv 的桶、键是 `channel|testid`、基准圈来自 probe、
     **不读 manifest 里缓存的圈数**、进行中的末圈被剔除且页面上有说明；
  ② 页面渲染：套平台外壳、4 张指标卡、3 张图卡、范围预设/曲线开关/PNG、
     本地 ECharts、载荷里的对比数据集、相同对比被忽略、空目录给空状态；
  ③ 路由：真起一个控制台子进程，`GET /neware/analysis` 200，
     详情页里那条「分析工作台」链接带 `channel|testid`；
  ④ 静态：`ui_ai.ANALYSIS_CSS` 的每个选择器都带 `.analysis-page`、
     body 里没有内联 `<style>`、脚本里确实有联动/下载/范围那几段。

★ 用**临时合成夹具**（不依赖盒子、也不依赖 dev_data 的字节数）：
  测试要能在任何机器上跑，而且"缓存圈数"这类断言必须自己造一份**缓存值与现算值不同**
  的数据才验得出来。
★ 复用 `selftest_console` 的 Checker / free_port / get / start_console / wait_up ——
  起服务与判失败的口径全项目只有一份。
"""
import ast
import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

import console                # ★ import 它顺带完成 ui_ai.bind(console)（渲染外壳需要）
import data_contract
import dataset_access
import dataset_info
import figures
import probe
import ui_ai
import ui_analysis
from probe import RETENTION_BASELINE_CYCLE
from selftest_console import Checker, free_port, get, start_console, wait_up

REAL_244 = TEST_DIR / "fixtures" / "real_244_steps.csv"
ERROR_TEXTS = {
    "busy": "数据集正在被采集器写入，请稍后重试。",
    "unavailable": "数据集暂时无法读取，请稍后重试。",
    "corrupt": "数据文件损坏或格式不正确，无法进行分析。",
    "generic": "数据分析暂时无法使用，请稍后重试。",
}
_NO_SOH = object()

BAR = "=" * 66


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------

def _bucket(data: Path, channel: str, testid: str, cycles: int,
            finished: bool) -> Path:
    """造一个桶：每圈一充一放，带内阻。

    ★ 每圈放电容量逐圈下降 —— 这样"基准圈是不是第 4 圈""末圈有没有被剔"
      在数字上分得出来（全等的话任何口径都看着对）。
    """
    d = data / f"channel={channel}" / f"testid={testid}"
    d.mkdir(parents=True)
    rows = ["cycleid,stepid,steptype,cap,eng,dcir"]
    for cyc in range(1, cycles + 1):
        chg = 0.00060 - cyc * 0.000005
        dis = 0.00055 - cyc * 0.000010
        rows.append(f"{cyc},1,cc,{chg:.9f},{chg:.9f},0")
        rows.append(f"{cyc},2,dc,{dis:.9f},{dis:.9f},{100 + cyc}")
    (d / "steps.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (d / "detail.csv").write_text("seqid,volt,curr\n1,0.49,0.0002\n", encoding="utf-8")
    (d / "progress.json").write_text(json.dumps({"finished": finished}),
                                    encoding="utf-8")
    return d


def _fixture(root: Path) -> Path:
    """三份数据：A 已结束（6 圈）、B 进行中（5 圈，末圈要被剔）、C 没有 steps.csv。

    manifest 里的 `soh.cycle_count` 故意写成**过期的缓存值**（55/77/78），
    而现算是 6/4/—：页面只要照抄缓存，① 那几条就会当场红。
    """
    data = root / "data"
    data.mkdir(parents=True)
    a = _bucket(data, "27-188-10-4", "266", 6, True)
    b = _bucket(data, "27-188-10-2", "264", 5, False)
    c = data / "channel=27-188-10-3" / "testid=265"
    c.mkdir(parents=True)
    (c / "detail.csv").write_text("seqid,volt,curr\n1,0.49,0.0002\n", encoding="utf-8")

    # dir 故意写成**另一台机器的绝对路径**（真 manifest 就长这样）：
    # find_dataset_dirs 必须能退回 root/channel=/testid= 找到本地那份。
    # ⚠ 不能用盒子上的真实路径：那台机器上它就存在，测试会读到真桶（本地 6 圈、
    #   盒子 78 圈），变成"只在盒子红"。用一个两台机器都不可能存在的路径。
    recs = [
        {"key": "27-188-10-4|266", "channel": "27-188-10-4", "testid": "266",
         "dir": "/nonexistent-machine/batterylab/data/channel=27-188-10-4/testid=266",
         "collected_at": "2026-10-29T12:00:00", "parser_version": "selftest",
         "step_count": 12, "detail_count": 999,
         "soh": {"available": True, "cycle_count": 55, "cycle_range": [1, 55],
                 "capacity_retention_pct": 57.06}},
        {"key": "27-188-10-2|264", "channel": "27-188-10-2", "testid": "264",
         "dir": str(b), "collected_at": "2026-10-29T12:30:00",
         "parser_version": "selftest", "step_count": 10, "detail_count": 999,
         "soh": {"available": True, "cycle_count": 77, "cycle_range": [1, 77]}},
        {"key": "27-188-10-3|265", "channel": "27-188-10-3", "testid": "265",
         "dir": str(c), "collected_at": "2026-10-29T13:00:00",
         "parser_version": "selftest", "step_count": 0, "detail_count": 1,
         "soh": {"available": True, "cycle_count": 78, "cycle_range": [1, 78]}},
    ]
    (data / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n",
        encoding="utf-8")
    assert a.is_dir()
    return data


def _payload(html: str) -> dict:
    m = re.search(r"var DATA = (\{.*?\});\n", html, re.S)
    if not m:
        return {}
    return json.loads(m.group(1).replace("<\\/", "</"))


def _body(html: str) -> str:
    """只取 <body> 之后的部分：CSS 在 <head>，裸串会先命中样式块（那样等于恒真）。"""
    return html[html.index("<body"):]


def _visible_text(html: str) -> str:
    """页面正文（去掉脚本与所有标签）：href 等属性不算“页面上写着”。"""
    body = re.sub(r"<script.*?</script>", " ", _body(html), flags=re.S)
    return re.sub(r"<[^>]+>", " ", body)


# ---------------------------------------------------------------------------
# 批次4（T1）夹具与工具：只用系统临时目录 + real_244 夹具
# ---------------------------------------------------------------------------

def _num(v, nd: int = 2):
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def _has_abs_path(text, root: Path | None = None) -> bool:
    s = str(text)
    if root is not None:
        for v in {str(root), str(root.resolve())}:
            if v and v.lower() in s.lower():
                return True
            if v and v.replace("\\", "/").lower() in s.replace("\\", "/").lower():
                return True
    return bool(re.search(r"(?i)\b[a-z]:[\\/]", s))


@contextmanager
def _patched(obj, name: str, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


def _capture_call(fn):
    try:
        return fn(), None
    except Exception as exc:  # noqa: BLE001
        return None, exc


def _steps_text(cycles: int, *, chg_start: float = 0.00060,
                chg_step: float = 0.000005, dis_start: float = 0.00055,
                dis_step: float = 0.000010) -> str:
    rows = ["cycleid,stepid,steptype,cap,eng,dcir"]
    for cyc in range(1, cycles + 1):
        chg = chg_start - cyc * chg_step
        dis = dis_start - cyc * dis_step
        rows.append(f"{cyc},1,cc,{chg:.9f},{chg:.9f},0")
        rows.append(f"{cyc},2,dc,{dis:.9f},{dis:.9f},{100 + cyc}")
    return "\n".join(rows) + "\n"


def _write_bucket(data: Path, channel: str, testid: str, *,
                  steps_text: str | None = None,
                  steps_bytes: bytes | None = None,
                  progress_bytes: bytes | None = b'{"finished": true}',
                  lock: bytes | None = None) -> Path:
    d = data / f"channel={channel}" / f"testid={testid}"
    d.mkdir(parents=True, exist_ok=True)
    if steps_bytes is not None:
        (d / "steps.csv").write_bytes(steps_bytes)
    elif steps_text is not None:
        (d / "steps.csv").write_text(steps_text, encoding="utf-8")
    if progress_bytes is not None:
        (d / "progress.json").write_bytes(progress_bytes)
    if lock is not None:
        (d / "collector.lock").write_bytes(lock)
    return d


def _record(channel: str, testid: str, *, soh=_NO_SOH,
            collected_at: str = "2026-12-17T00:00:00") -> dict:
    rec = {
        "key": f"{channel}|{testid}", "channel": channel, "testid": testid,
        "devtype": 27, "devid": 188, "subdevid": 10,
        "chlid": int(channel.rsplit("-", 1)[-1]) if channel[-1:].isdigit() else 0,
        "dir": f"channel={channel}/testid={testid}",
        "collected_at": collected_at, "parser_version": "selftest",
        "step_count": 12, "detail_count": 0,
    }
    if soh is not _NO_SOH:
        rec["soh"] = soh
    return rec


def _write_manifest(data: Path, records: list[dict]) -> None:
    data.mkdir(parents=True, exist_ok=True)
    (data / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8")


def _boom(*args, **kwargs):
    raise AssertionError("legacy_reader_called")


class _ApiServer:
    """把 console.Handler 绑到本机临时端口（同进程，便于 monkeypatch）。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.srv = None
        self.thread = None
        self.base = ""
        self._old = (getattr(console.Handler, "data_dir", None),
                     getattr(console.Handler, "share_dir", None),
                     getattr(console.Handler, "log_message", None))

    def __enter__(self):
        console.Handler.data_dir = self.data_dir
        console.Handler.share_dir = None
        console.Handler.log_message = lambda *a, **k: None
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), console.Handler)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.srv.server_address[:2]
        self.base = f"http://{host}:{port}"
        return self

    def __exit__(self, *exc):
        if self.srv is not None:
            self.srv.shutdown()
            self.srv.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)
        (console.Handler.data_dir, console.Handler.share_dir,
         console.Handler.log_message) = self._old
        return False


def _http_get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def _analysis_url(base: str, ds: str, cmp: str = "") -> str:
    q = {"ds": ds}
    if cmp:
        q["cmp"] = cmp
    return base + "/neware/analysis?" + urllib.parse.urlencode(q)


def _check_error_page(c: Checker, text: str, kind: str, label: str,
                      root: Path, *, forbidden: tuple[str, ...] = ()) -> None:
    body = _body(text)
    visible = _visible_text(text)
    c.ok("<h1>分析暂不可用</h1>" in text,
         f"{label}：固定错误页标题「分析暂不可用」", text[:160])
    c.ok(ERROR_TEXTS[kind] in text,
         f"{label}：固定文案（{kind}）", text[:240])
    c.ok("var DATA" not in text and "/assets/echarts.min.js" not in text
         and "an-toolbar" not in body and 'class="an-kpi ' not in body
         and "an-card-" not in body and 'id="an-ch-' not in body
         and "an-head" not in body,
         f"{label}：无 DATA/脚本/工具栏/KPI/图卡/半页")
    c.ok('class="analysis-page"' in body
         and 'class="an-empty-box"' in body and 'class="an-btn"' in body,
         f"{label}：复用 analysis-page / an-empty-box / an-btn")
    c.ok("ui-topbar" in text and "ui-rail" in text
         and "<style" not in body,
         f"{label}：套平台外壳且 body 无内联样式")
    c.ok(not _has_abs_path(text, root)
         and not any(tok in text for tok in (
             "legacy_reader_called", "JSONDecodeError", "PermissionError",
             "RuntimeError", "mystery_status", "secret",
             "Traceback")),
         f"{label}：无绝对路径/异常原文")
    c.ok("数据分析工作台" not in visible
         and "当前数据集" not in visible
         and "循环数" not in visible and "容量保持率" not in visible
         and "末圈库仑效率" not in visible and "DCIR 增长" not in visible,
         f"{label}：无成功页数据标签")
    for bad in forbidden:
        c.ok(bad not in text and bad not in visible,
             f"{label}：不出现另一数据集/标签 {bad}")


# ---------------------------------------------------------------------------
# ① 数据层
# ---------------------------------------------------------------------------

def test_data_layer() -> int:
    c = Checker()
    print(BAR); print("① 数据层：列哪些 / 键 / 基准圈 / 不读缓存圈数"); print(BAR)
    with tempfile.TemporaryDirectory() as td:
        data = _fixture(Path(td))
        recs = ui_analysis.datasets(data)
        keys = [ui_analysis._key(r) for r in recs]
        c.ok(sorted(keys) == ["27-188-10-2|264", "27-188-10-4|266"],
             "★ 只列有 steps.csv 的桶（没有工步层的 10-3/265 被排除）", str(keys))
        c.ok(all(ui_analysis._key(r) == f"{r.get('channel')}|{r.get('testid')}"
                 for r in recs),
             "★ 键的形状是 `channel|testid`（testid 不唯一，必须带通道）")
        c.ok(all("圈" not in ui_analysis._label(r) for r in recs),
             "★ 下拉框标签里不写圈数（那是采集时缓存的，可能过期）",
             str([ui_analysis._label(r) for r in recs]))

        rec_a = next(r for r in recs if r["testid"] == "266")
        a = ui_analysis.read_dataset(data, rec_a)
        c.ok(a["baseline"] == RETENTION_BASELINE_CYCLE == 4,
             "★ 保持率基准圈 = probe.RETENTION_BASELINE_CYCLE（第 4 圈）",
             str(a["baseline"]))
        c.ok(a["key"] == "27-188-10-4|266", "read_dataset 的 key 也是 channel|testid")
        c.ok(a["metrics"]["cycleCount"] == 6,
             "★★ 圈数是现算的 6，不是 manifest 缓存里的 55",
             str(a["metrics"]["cycleCount"]))
        c.ok(a["range"] == [1, 6], "有效区间 = 1–6", str(a["range"]))
        c.ok(a["status"] == "已结束" and a["statusClass"] == "ended",
             "finished=true → 已结束", a["status"])
        ret = {cyc: v for cyc, v in a["series"]["ret"]}
        c.ok(ret.get(4) == 100.0, "★ 第 4 圈在保持率序列里正好是 100%", str(ret.get(4)))
        c.ok(a["metrics"]["retention"] is not None and a["metrics"]["retention"] < 100,
             "★ 保持率是末圈 ÷ 第 4 圈（本夹具逐圈下降 ⇒ < 100）",
             str(a["metrics"]["retention"]))
        c.ok(bool(a["series"]["dcir"]) and bool(a["series"]["ce"])
             and bool(a["series"]["cap"]), "容量/效率/内阻三条序列都有数据")

        rec_b = next(r for r in recs if r["testid"] == "264")
        b = ui_analysis.read_dataset(data, rec_b)
        c.ok(b["metrics"]["cycleCount"] == 4 and b["range"] == [1, 4],
             "★★ 进行中的末圈被剔除（5 圈 → 有效 1–4）",
             f'{b["metrics"]["cycleCount"]} {b["range"]}')
        c.ok(any("第 5 圈" in n and "剔除" in n for n in b["notes"]),
             "★ notes 里写明剔了哪一圈（否则读者对不上圈数）", str(b["notes"]))
        c.ok(b["status"] == "进行中" and b["statusClass"] == "running",
             "finished=false → 进行中", b["status"])

        empty = Path(td) / "empty"
        empty.mkdir()
        c.ok(ui_analysis.datasets(empty) == [], "★ 空目录 → 数据集列表为空")
    return c.report()


# ---------------------------------------------------------------------------
# ② 页面渲染
# ---------------------------------------------------------------------------

def test_render() -> int:
    c = Checker()
    print(BAR); print("② 页面：外壳 / 指标卡 / 图卡 / 控件 / 载荷"); print(BAR)
    with tempfile.TemporaryDirectory() as td:
        data = _fixture(Path(td))
        html = ui_analysis.render_analysis(data, "27-188-10-4|266").decode("utf-8")
        body = _body(html)
        c.ok(html.startswith("<!doctype html>"), "整页 HTML")
        c.ok(f"<title>数据分析工作台 · {ui_ai.BRAND}</title>" in html,
             "★ 标题走平台那套（数据分析工作台 · 平台名）")
        c.ok('class="ui-topbar"' in body and 'class="ui-rail"' in body,
             "★ 套 v2 外壳：顶栏 + 统一侧栏（不再是旧 famside）")
        c.ok("famside" not in body, "★ 旧家族侧栏已不存在")
        c.ok("an-toolbar" in body and "an-panel" not in body
             and 'grid-template-columns:280px' not in html,
             "★★ 控制项整合进页内顶部控制条：不再有第二条 280px 左栏")
        c.ok(".analysis-page{display:block}" in html,
             "★ 分析页单列布局（导航只留平台那一条侧栏）")
        c.ok("<h1>数据分析工作台</h1>" in body and "当前数据集" in body,
             "★ 页头：标题 + 当前数据集")
        c.ok("10-4 · t266" in body, "当前数据集显示短名 + 测试号")
        c.ok('class="an-chip ended"' in body and "已结束" in body,
             "★ 状态 badge 在（已结束）")
        c.ok('href="/neware/datasets/neware"' in body
             and "/neware/dataset?channel=27-188-10-4" in body,
             "★ 返回数据集（v2）/ 数据集详情 两个入口都在")
        c.ok(body.count('class="an-kpi ') == 4,
             "★ 4 张指标卡", str(body.count('class="an-kpi ')))
        for label in ("循环数", "容量保持率", "末圈库仑效率", "DCIR 增长"):
            c.ok(label in body, f"指标卡：{label}")
        for i in range(3):
            c.ok(f'id="an-ch-{i}"' in body and f'id="an-card-{i}"' in body,
                 f"★ 图卡 {i} 的画布与卡片 ID 都在")
        c.ok(body.count('data-dl="') == 3 and ">PNG<" in body,
             "★ 三张图各有一个 PNG 下载按钮", str(body.count('data-dl="')))
        c.ok('id="an-range"' in body and body.count('data-range="') == 4,
             "★ 范围预设四个按钮（全部 / 最近20圈 / 基准圈附近 / 自定义）",
             str(body.count('data-range="')))
        c.ok('id="an-from"' in body and 'id="an-to"' in body and 'id="an-apply"' in body,
             "★ 自定义 from-to + 应用按钮在")
        for cid in ("an-ret", "an-ce", "an-cap", "an-dcir", "an-linked"):
            c.ok(f'id="{cid}"' in body, f"曲线开关：{cid}")
        c.ok('id="an-cmp"' in body and 'id="an-cmp" disabled' in body,
             "★ 没选对比时「显示对比」开关在但被禁用（不隐藏，说明能力在）")
        c.ok('src="/assets/echarts.min.js"' in body, "★ 图表用本地 ECharts（已有路由）")
        # 2026-12-11：主题的噪点纹理是内联 data:image/svg+xml，SVG 规范要求带
        # xmlns="http://www.w3.org/2000/svg"；那是命名空间标识，不是网络请求。
        # 先剔除它再扫，断言的仍是"没有外链资源"。
        _no_svg_ns = html.replace("http://www.w3.org/2000/svg", "")
        c.ok("http://" not in _no_svg_ns and "https://" not in _no_svg_ns,
             "★ 页面不引任何外部资源（盒子外网不通）")
        c.ok("<style" not in body, "★★ body 里没有内联 <style>（样式只进 ui_ai.ANALYSIS_CSS）")
        c.ok("echarts.connect" in body and "getDataURL" in body,
             "★ 脚本里有联动缩放与 PNG 导出（不是只放按钮）")
        c.ok('renderer: "canvas"' in body,
             "★★ 用 canvas 渲染器：SVG 渲染器的 getDataURL 返回的是 SVG，"
             "「PNG」按钮会名不副实（真机实测）")
        js_ids = set(re.findall(r'\$\("([a-z0-9-]+)"\)', body))
        missing = sorted(i for i in js_ids if f'id="{i}"' not in body)
        c.ok(bool(js_ids) and not missing,
             "★★ 脚本引用的每个元素 ID 在页面里都存在（改坏一个 ID 就红）",
             str(missing))

        d = _payload(html)
        main = d.get("main") or {}
        c.ok(bool(d), "真实数据载荷已嵌入（var DATA）")
        c.ok(main.get("testid") == "266" and main.get("short") == "10-4",
             "载荷里是选中的那份数据集", str(main.get("label")))
        c.ok(main.get("baseline") == RETENTION_BASELINE_CYCLE,
             "★ 载荷里的基准圈 = 4", str(main.get("baseline")))
        c.ok(main.get("metrics", {}).get("cycleCount") == 6,
             "★ 载荷里的圈数是现算的 6", str(main.get("metrics", {}).get("cycleCount")))
        c.ok(d.get("cmp") is None, "没选对比时 cmp = null")

        # ---- 对比：不同数据集叠加 ----
        cmp_html = ui_analysis.render_analysis(
            data, "27-188-10-4|266", "27-188-10-2|264").decode("utf-8")
        cmp_payload = _payload(cmp_html)
        c.ok((cmp_payload.get("cmp") or {}).get("testid") == "264",
             "★ 选了对比 → 载荷里有 cmp 且是那份数据集",
             str((cmp_payload.get("cmp") or {}).get("testid")))
        c.ok("对比 1 组" in cmp_html and "t264" in cmp_html,
             "★ 页面上出现对比徽标与对比数据集名")
        c.ok('id="an-cmp"' in cmp_html, "★ 对比曲线开关出现（选对比才有）")
        c.ok(bool(((cmp_payload.get("cmp") or {}).get("series") or {}).get("ret")),
             "对比数据集也有保持率序列")

        # ---- 相同对比被忽略（自己和自己比没有意义，也不该 500） ----
        same_html = ui_analysis.render_analysis(
            data, "27-188-10-4|266", "27-188-10-4|266").decode("utf-8")
        same_payload = _payload(same_html)
        c.ok(same_payload.get("cmp") is None and "对比 1 组" not in same_html,
             "★ cmp 与 ds 相同 → 当成不对比（忽略，不报错）")
        c.ok('id="an-cmp" disabled' in same_html and "显示对比（未选择" in same_html,
             "★ 忽略后对比开关回到禁用态（不是勾着却画不出来）")

        # ---- ds 明确给了但不存在 → 空状态页，绝不退回第一个 ----
        missing_html = ui_analysis.render_analysis(
            data, "27-214-1-1|332").decode("utf-8")
        missing_text = _visible_text(missing_html)
        c.ok("没有这份数据集" in missing_html,
             "★★ 不存在的 ds → 明确的空状态页（旧实现静默换成第一个数据集）")
        c.ok("27-214-1-1|332" in missing_text and 'class="an-empty-box"' in missing_html,
             "★ 原样显示请求里缺失的 ds")
        c.ok("214 本期只实时看、不建数据集（S2 白名单建桶后才会出现）"
             in missing_html,
             "★ 214 的缺失 key 额外说明本期不建桶")
        c.ok("var DATA" not in missing_html,
             "★★ 不嵌任何数据集载荷（旧实现在这里会画 10-2/t264）")
        c.ok("当前数据集" not in missing_text and "10-2 · t264" not in missing_text,
             "★★ 页面正文没有换成另一份数据集")
        c.ok("27-188-10-" not in missing_text,
             "★★ 正文不出现长通道名（候选只显示 10-2 这种短名）")
        # 候选入口**应当**指向真实数据集：出现完整通道串是正常的，防的是画错数据。
        candidate_hrefs = re.findall(r'href="(/neware/analysis\?ds=[^"]*)"',
                                     missing_html)
        decoded = [(parse_qs(urlparse(h).query).get("ds") or [""])[0]
                   for h in candidate_hrefs]
        c.ok(sorted(decoded) == ["27-188-10-2|264", "27-188-10-4|266"],
             "★★ 候选入口指向真实数据集、用正常编码（不是 %2D 躲检查）",
             str(decoded))
        c.ok(missing_html.count('class="an-link"') == 2,
             "最多列 20 个候选数据集（本夹具 2 个）",
             str(missing_html.count('class="an-link"')))
        c.ok("ui-rail" in missing_html and "<style" not in _body(missing_html),
             "★ 缺失数据集页也套 v2 外壳、不写内联样式")

        # 非 214 的缺失 key → 不写 214 那句
        missing188 = ui_analysis.render_analysis(
            data, "27-188-99-9|1").decode("utf-8")
        c.ok("没有这份数据集" in missing188 and "本期只实时看" not in missing188,
             "★ 非 214 的缺失 key 不写 214 说明")

        # ---- ds 为空 → 仍默认第一份（无参进入工作台的老行为） ----
        default_html = ui_analysis.render_analysis(data).decode("utf-8")
        default_payload = _payload(default_html)
        c.ok(bool(default_payload) and "10-2 · t264" in default_html,
             "★★ ds 为空 → 仍取第一个数据集（10-2/t264）",
             str((default_payload.get("main") or {}).get("label")))

        # ---- 空目录：空状态（不是 500、也不是空白页） ----
        empty = Path(td) / "empty"
        empty.mkdir()
        empty_html = ui_analysis.render_analysis(empty).decode("utf-8")
        c.ok("还没有可分析的数据集" in empty_html and "打开数据集页" in empty_html,
             "★ 一个数据集都没有 → 空状态，写明去哪儿看")
        c.ok("ui-rail" in empty_html and "<style" not in _body(empty_html),
             "★ 空状态也套 v2 外壳、也不写内联样式")
    return c.report()


# ---------------------------------------------------------------------------
# ③ 路由
# ---------------------------------------------------------------------------

def test_routes() -> int:
    c = Checker()
    print(BAR); print("③ 路由 /neware/analysis + 详情页入口"); print(BAR)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = _fixture(root)
        share = root / "share"
        share.mkdir()
        # token 指向一个**不存在**的文件：盒子上真 token 不能被这套用例碰到
        proc = start_console(port, data, share,
                             {"MCP_TOKEN_FILE": str(root / "_no_token")})
        try:
            if not wait_up(base, proc):
                c.ok(False, "控制台起不来")
                return c.report()
            code, html = get(base + "/neware/analysis?ds=27-188-10-4%7C266")
            c.ok(code == 200 and "var DATA" in html and "数据分析工作台" in html,
                 "★ GET /neware/analysis?ds=… → 200 且是真分析页", str(code))
            c.ok('id="an-ch-2"' in html and "/assets/echarts.min.js" in html,
                 "★ 路由发出来的是完整页面（图卡 + 本地 ECharts）")
            code2, html2 = get(base + "/neware/analysis")
            c.ok(code2 == 200 and "10-2 · t264" in html2,
                 "★ 不带 ds → 取第一个数据集（10-2/t264），200", str(code2))
            code6, miss = get(base + "/neware/analysis?ds=27-214-1-1%7C332")
            miss_text = _visible_text(miss) if code6 == 200 else ""
            c.ok(code6 == 200 and "没有这份数据集" in miss,
                 "★★ 生产复现：ds=27-214-1-1|332（无桶）→ 200 空状态，"
                 "不是别人的数据", str(code6))
            # 要防的是"画错数据"，不是"名字出现"：空状态页**应当**列出候选数据集，
            # 所以这里断言的是"没有数据载荷"，不是"源码里没有别的通道串"。
            c.ok("var DATA" not in miss and "10-2 · t264" not in miss_text,
                 "★★ 该响应不嵌任何数据集载荷（正文也没有另一份数据集）")
            code7, enc = get(base + "/neware/analysis?ds=27-188-10-2%7C264")
            c.ok(code7 == 200 and "var DATA" in enc and "10-2 · t264" in enc,
                 "★★ 候选入口指向的真实数据集点进去可用（正常编码，非 %2D 规避）",
                 str(code7))
            code3, html3 = get(base + "/neware/analysis?ds=27-188-10-4%7C266"
                                    "&cmp=27-188-10-2%7C264")
            c.ok(code3 == 200 and "对比 1 组" in html3,
                 "★ 带 cmp → 页面上有对比", str(code3))
            code4, ech = get(base + "/assets/echarts.min.js")
            c.ok(code4 == 200 and "echarts" in ech[:2000].lower(),
                 "★ /assets/echarts.min.js 路由仍在（图表不依赖外网）", str(code4))

            code5, det = get(base + "/neware/dataset?channel=27-188-10-4&testid=266")
            c.ok(code5 == 200, "数据集详情页仍是 200", str(code5))
            c.ok('href="/neware/analysis?ds=27-188-10-4%7C266"' in det,
                 "★★ 详情页有「分析工作台」链接，且带 channel|testid",
                 str(re.search(r'href="/neware/analysis[^"]*"', det)))
            c.ok("分析工作台" in det, "链接文字是「分析工作台」")
            # 现有详情页内容不许被这条改动碰到
            c.ok("这个测试做了什么" in det and 'id="ch-main"' in det,
                 "★ 详情页原有的工步表与图表容器都还在")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
    return c.report()


# ---------------------------------------------------------------------------
# ④ 静态
# ---------------------------------------------------------------------------

def _selectors(css: str) -> list[str]:
    """把 CSS 拆成选择器列表（去注释、去 @media 前奏，保留块内规则）。"""
    text = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    text = re.sub(r"@media[^{]*\{", "", text)
    out = []
    for chunk in text.split("}"):
        if "{" not in chunk:
            continue
        for sel in chunk.split("{", 1)[0].split(","):
            sel = sel.strip()
            if sel:
                out.append(sel)
    return out


def test_static() -> int:
    c = Checker()
    print(BAR); print("④ 静态：样式前缀 / 不写全局 / 脚本关键段"); print(BAR)
    css = ui_ai.ANALYSIS_CSS
    sels = _selectors(css)
    c.ok(len(sels) >= 40, "★ ANALYSIS_CSS 存在且有内容", str(len(sels)))
    bad = [s for s in sels if not s.startswith(".analysis-page")]
    c.ok(not bad, "★★ 每个选择器都带 .analysis-page 前缀（不污染侧栏/页头/其它页）",
         str(bad[:5]))
    c.ok("body{" not in css and ":root{" not in css and "html{" not in css
         and "*{" not in css,
         "★ 没有 body / :root / html / * 这类全局规则")
    c.ok("<style" not in css, "样式常量里没有 <style> 标签（由外壳统一拼）")
    c.ok("@media (prefers-color-scheme:dark)" in css and "--accent" in css,
         "深色模式用局部覆盖 + 外壳变量（不写死颜色）")

    src = Path(ui_analysis.__file__).read_text(encoding="utf-8")
    c.ok("import ui_preview_analysis" not in src and "from ui_preview_analysis" not in src,
         "★★ 正式页**不 import** 预览页（两者可分别下线）")
    c.ok("dataset_access" in src and "resolve_run" in src
         and "open_snapshot" in src and "snapshot_metrics" in src
         and "dataset_id_for_record" in src,
         "★★ 数据层迁移到 dataset_access 快照链（ID→resolve_run→open_snapshot→snapshot_metrics）")
    tree = ast.parse(src)
    read_node = next((n for n in tree.body
                      if isinstance(n, ast.FunctionDef)
                      and n.name == "read_dataset"), None)
    read_src = ast.get_source_segment(src, read_node) if read_node else ""
    read_calls = set()
    if read_node is not None:
        for node in ast.walk(read_node):
            if isinstance(node, ast.Call):
                fn = node.func
                if isinstance(fn, ast.Name):
                    read_calls.add(fn.id)
                elif isinstance(fn, ast.Attribute):
                    read_calls.add(fn.attr)
    legacy_calls = read_calls & {"resolve_soh", "load_steps", "bucket_finished"}
    c.ok(read_node is not None and "dataset_info" not in read_src
         and not legacy_calls,
         "★★ read_dataset 不再走 dataset_info 读盘 / 旧 bucket_finished / load_steps",
         f"legacy_calls={sorted(legacy_calls)}")
    c.ok("RETENTION_BASELINE_CYCLE" in src
         and "cycles_of(snapshot.canonical_steps)" in src and "mass_g=" not in src,
         "★ 基准圈仍单一出处；曲线按 snapshot.canonical_steps 现算且不传 mass_g")
    return c.report()


# ---------------------------------------------------------------------------
# ⑤ 批次4 最终 Spec R5：旧实现必红 / 新快照契约
# ---------------------------------------------------------------------------

def _case_cross_time(c: Checker) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "data"
        data.mkdir()
        v1_steps = _steps_text(6)
        v2_steps = _steps_text(5, dis_start=0.00040)
        bucket = _write_bucket(
            data, "27-188-10-4", "266", steps_text=v1_steps,
            progress_bytes=b'{"finished": true}')
        rec = _record(
            "27-188-10-4", "266",
            soh={"available": True, "cycle_count": 55,
                 "cycle_range": [1, 55], "capacity_retention_pct": 57.06})
        _write_manifest(data, [rec])

        orig_resolve = dataset_info.resolve_soh
        calls = {"n": 0}

        def swapped_resolve_soh(root_arg, rec_arg):
            res = orig_resolve(root_arg, rec_arg)
            if calls["n"] == 0:
                calls["n"] += 1
                (bucket / "steps.csv").write_text(v2_steps, encoding="utf-8")
                (bucket / "progress.json").write_text(
                    '{"finished": false}', encoding="utf-8")
            return res

        with _patched(dataset_info, "resolve_soh", swapped_resolve_soh):
            got, err = _capture_call(
                lambda: ui_analysis.read_dataset(data, rec))
        c.ok(err is None and isinstance(got, dict),
             "R5-1 read_dataset 成功（旧入口包装不导致崩溃）",
             f"{type(err).__name__ if err else None}: {err}")
        c.ok(calls["n"] == 0,
             "R5-1 新实现不再经过旧 resolve_soh 入口（不会中途换盘混用）",
             f"calls={calls['n']}")
        if not isinstance(got, dict):
            return
        ret_map = {cyc: val for cyc, val in got["series"]["ret"]}
        c.ok(got["metrics"]["cycleCount"] == 6 and got["range"] == [1, 6],
             "R5-1 ★ 新结果全为 v1：6 圈 / range[1,6]（旧会混成 v2 的 5 圈）",
             f'count={got["metrics"]["cycleCount"]} range={got["range"]}')
        c.ok(got["status"] == "已结束" and got["statusClass"] == "ended",
             "R5-1 ★ 状态为 v1 完成态「已结束」（旧混入 v2 finished=false）",
             str(got["status"]))
        c.ok(ret_map.get(4) == 100.0,
             "R5-1 ★ 第 4 圈保持率 = 100", str(ret_map.get(4)))
        c.ok(got["series"]["cap"][0] == [1, 0.54]
             and got["series"]["cap"][-1] == [6, 0.49],
             "R5-1 ★ 容量曲线全为 v1（不是 v2 的不同容量）",
             str([got["series"]["cap"][0], got["series"]["cap"][-1]]))
        c.ok(got["metrics"]["retention"] == 96.08
             and got["series"]["ret"][-1] == [6, 96.078],
             "R5-1 ★ 曲线保持率与 soh 指标同为 v1 口径",
             f'metric={got["metrics"]["retention"]} last={got["series"]["ret"][-1]}')
        c.ok(all(len(got["series"][k]) == 6 for k in ("ret", "cap", "ce", "dcir")),
             "R5-1 四条曲线均为 v1 的 6 圈",
             str({k: len(v) for k, v in got["series"].items()}))


def _case_existing_lock(c: Checker) -> None:
    lock_bytes = b"writer-pid-4321"
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "data"
        data.mkdir()
        bucket = _write_bucket(
            data, "27-188-10-4", "266", steps_text=_steps_text(6),
            progress_bytes=b'{"finished": true}', lock=lock_bytes)
        rec = _record("27-188-10-4", "266")
        _write_manifest(data, [rec])

        got, err = _capture_call(lambda: ui_analysis.read_dataset(data, rec))
        old_cycle = (got.get("metrics", {}).get("cycleCount")
                     if isinstance(got, dict) else None)
        c.ok(isinstance(err, dataset_access.DatasetAccessError)
             and getattr(err, "status", "") == "snapshot_busy",
             "R5-2 ★ 预存 collector.lock → 新 read_dataset 抛 snapshot_busy（旧仍返回数据）",
             f"err={type(err).__name__ if err else None} "
             f"status={getattr(err, 'status', None)!r} old_cycle={old_cycle}")
        c.ok((bucket / "collector.lock").exists()
             and (bucket / "collector.lock").read_bytes() == lock_bytes,
             "R5-2 预存锁字节/存在不变（读取未删改）")

        html_res, herr = _capture_call(
            lambda: ui_analysis.render_analysis(data, "27-188-10-4|266"))
        c.ok(herr is None and isinstance(html_res, (bytes, bytearray)),
             "R5-2 render_analysis 返回页面而不抛错",
             f"{type(herr).__name__ if herr else None}: {herr}")
        if isinstance(html_res, (bytes, bytearray)):
            _check_error_page(
                c, html_res.decode("utf-8", "replace"), "busy",
                "R5-2 预存锁 busy 页", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266"))
        c.ok((bucket / "collector.lock").exists()
             and (bucket / "collector.lock").read_bytes() == lock_bytes,
             "R5-2 渲染后预存锁仍原样保留")


def _case_bad_progress(c: Checker) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "data"
        data.mkdir()
        bucket = _write_bucket(
            data, "27-188-10-4", "266", steps_text=_steps_text(6),
            progress_bytes=b"{bad json")
        rec = _record("27-188-10-4", "266")
        _write_manifest(data, [rec])

        got, err = _capture_call(lambda: ui_analysis.read_dataset(data, rec))
        old_status = got.get("status") if isinstance(got, dict) else None
        c.ok(isinstance(err, dataset_access.DatasetAccessError)
             and getattr(err, "status", "") == "data_corrupt",
             "R5-3 ★ 坏 progress → 新 read_dataset 抛 data_corrupt"
             "（旧显示状态未标记+数据）",
             f"err={type(err).__name__ if err else None} "
             f"status={getattr(err, 'status', None)!r} old_status={old_status!r}")
        c.ok(not (bucket / "collector.lock").exists(),
             "R5-3 read_dataset 失败后无本次锁残留")

        html_res, herr = _capture_call(
            lambda: ui_analysis.render_analysis(data, "27-188-10-4|266"))
        c.ok(herr is None and isinstance(html_res, (bytes, bytearray)),
             "R5-3 render_analysis 返回页面而不抛错",
             f"{type(herr).__name__ if herr else None}: {herr}")
        if isinstance(html_res, (bytes, bytearray)):
            _check_error_page(
                c, html_res.decode("utf-8", "replace"), "corrupt",
                "R5-3 坏 progress corrupt 页", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266", "状态未标记"))
        c.ok(not (bucket / "collector.lock").exists(),
             "R5-3 渲染后无本次锁残留")


def _case_old_entries_and_counts(c: Checker) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "data"
        data.mkdir()
        _write_bucket(
            data, "27-188-10-4", "266", steps_text=_steps_text(6),
            progress_bytes=b'{"finished": true}')
        _write_bucket(
            data, "27-188-10-2", "264",
            steps_text=_steps_text(5, dis_start=0.00040),
            progress_bytes=b'{"finished": false}')
        rec_main = _record(
            "27-188-10-4", "266",
            soh={"available": True, "cycle_count": 55,
                 "cycle_range": [1, 55], "capacity_retention_pct": 57.06})
        rec_cmp = _record("27-188-10-2", "264")
        _write_manifest(data, [rec_main, rec_cmp])

        targets = [
            (dataset_info, "resolve_soh"),
            (dataset_info, "load_steps"),
            (dataset_info, "bucket_finished"),
            (probe, "bucket_finished"),
            (figures, "load_steps"),
        ]
        ui_names = [n for n in ("load_steps", "bucket_finished", "resolve_soh")
                    if hasattr(ui_analysis, n)]

        orig_did = data_contract.dataset_id_for_record
        orig_resolve = dataset_access.resolve_run
        orig_open = dataset_access.open_snapshot
        orig_metrics = dataset_access.snapshot_metrics
        counts: dict[str, int] = {}

        def reset_counts():
            counts.clear()
            counts.update({"dataset_id_direct": 0, "resolve_run": 0,
                           "open_snapshot": 0, "snapshot_metrics": 0})

        def spy_dataset_id(rec, devices=None):
            if devices is None:
                counts["dataset_id_direct"] += 1
            return orig_did(rec, devices=devices)

        def spy_resolve(root_arg, dataset_id):
            counts["resolve_run"] += 1
            return orig_resolve(root_arg, dataset_id)

        def spy_open(run):
            counts["open_snapshot"] += 1
            return orig_open(run)

        def spy_metrics(snapshot):
            counts["snapshot_metrics"] += 1
            return orig_metrics(snapshot)

        with ExitStack() as stack:
            for obj, name in targets:
                stack.enter_context(_patched(obj, name, _boom))
            for name in ui_names:
                stack.enter_context(_patched(ui_analysis, name, _boom))
            stack.enter_context(
                _patched(data_contract, "dataset_id_for_record", spy_dataset_id))
            stack.enter_context(
                _patched(dataset_access, "resolve_run", spy_resolve))
            stack.enter_context(
                _patched(dataset_access, "open_snapshot", spy_open))
            stack.enter_context(
                _patched(dataset_access, "snapshot_metrics", spy_metrics))

            reset_counts()
            single, err1 = _capture_call(
                lambda: ui_analysis.read_dataset(data, rec_main))
            c.ok(err1 is None and isinstance(single, dict)
                 and single.get("metrics", {}).get("cycleCount") == 6,
                 "R5-4 ★ 旧入口全部抛错时新 read_dataset 仍成功（6 圈）",
                 f"err={type(err1).__name__ if err1 else None}: {err1}")
            c.ok(dict(counts) == {
                "dataset_id_direct": 1, "resolve_run": 1,
                "open_snapshot": 1, "snapshot_metrics": 1},
                "R5-4 单次 read_dataset：ID→resolve_run→open_snapshot→snapshot_metrics 各 1 次",
                str(counts))

            reset_counts()
            html_main, err2 = _capture_call(
                lambda: ui_analysis.render_analysis(data, "27-188-10-4|266"))
            text_main = (html_main.decode("utf-8", "replace")
                         if isinstance(html_main, (bytes, bytearray)) else "")
            c.ok(err2 is None and "var DATA" in text_main
                 and "10-4 · t266" in text_main,
                 "R5-4 旧入口抛错时 main 页仍成功",
                 f"err={type(err2).__name__ if err2 else None}: {err2}")
            c.ok(dict(counts) == {
                "dataset_id_direct": 1, "resolve_run": 1,
                "open_snapshot": 1, "snapshot_metrics": 1},
                "R5-4 main 单数据集页面：快照入口各 1 次", str(counts))

            reset_counts()
            html_cmp, err3 = _capture_call(
                lambda: ui_analysis.render_analysis(
                    data, "27-188-10-4|266", "27-188-10-2|264"))
            text_cmp = (html_cmp.decode("utf-8", "replace")
                        if isinstance(html_cmp, (bytes, bytearray)) else "")
            c.ok(err3 is None and "var DATA" in text_cmp
                 and "10-4 · t266" in text_cmp and "10-2 · t264" in text_cmp,
                 "R5-4 旧入口抛错时 main+cmp 页面仍成功",
                 f"err={type(err3).__name__ if err3 else None}: {err3}")
            c.ok(dict(counts) == {
                "dataset_id_direct": 2, "resolve_run": 2,
                "open_snapshot": 2, "snapshot_metrics": 2},
                "R5-4 main+cmp 页面：快照入口各 2 次", str(counts))


def _case_error_matrix(c: Checker) -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "data"
        data.mkdir()
        b_main = _write_bucket(
            data, "27-188-10-4", "266", steps_text=_steps_text(6),
            progress_bytes=b'{"finished": true}')
        cmp_lock = b"cmp-lock-4321"
        b_cmp_lock = _write_bucket(
            data, "27-188-10-2", "264", steps_text=_steps_text(5),
            progress_bytes=b'{"finished": false}', lock=cmp_lock)
        busy_lock = b"main-busy-lock-1111"
        b_busy = _write_bucket(
            data, "27-188-10-1", "260", steps_text=_steps_text(4),
            progress_bytes=b'{"finished": true}', lock=busy_lock)
        b_corrupt = _write_bucket(
            data, "27-188-10-5", "267", steps_text=_steps_text(6),
            progress_bytes=b"{bad json")
        b_header = _write_bucket(
            data, "27-188-10-6", "268",
            steps_text="cycleid,steptype,cap,eng,dcir\n",
            progress_bytes=b'{"finished": true}')
        b_empty = _write_bucket(
            data, "27-188-10-7", "269", steps_text="",
            progress_bytes=b'{"finished": true}')
        b_missing = _write_bucket(
            data, "27-188-10-8", "270", steps_bytes=None, steps_text=None,
            progress_bytes=b'{"finished": false}')
        priority_lock = b"nosteps-lock-7777"
        b_priority = _write_bucket(
            data, "27-188-10-3", "265",
            steps_text="cycleid,steptype,cap,eng,dcir\n",
            progress_bytes=b'{"finished": true}', lock=priority_lock)

        rec_main = _record(
            "27-188-10-4", "266",
            soh={"available": True, "cycle_count": 55,
                 "cycle_range": [1, 55], "capacity_retention_pct": 57.06})
        rec_cmp_lock = _record("27-188-10-2", "264")
        rec_busy = _record("27-188-10-1", "260")
        rec_corrupt = _record("27-188-10-5", "267")
        rec_header = _record(
            "27-188-10-6", "268",
            soh={"available": True, "cycle_count": 55,
                 "cycle_range": [1, 55], "capacity_retention_pct": 57.06})
        rec_empty = _record("27-188-10-7", "269", soh="not-a-dict")
        rec_missing = _record("27-188-10-8", "270", soh="not-a-dict")
        rec_priority = _record(
            "27-188-10-3", "265",
            soh={"available": True, "cycle_count": 55,
                 "cycle_range": [1, 55]})
        _write_manifest(data, [
            rec_main, rec_cmp_lock, rec_busy, rec_corrupt,
            rec_header, rec_empty, rec_missing, rec_priority])

        with _ApiServer(data) as srv:
            # main 失败：busy（预存锁）
            code, text = _http_get(
                _analysis_url(srv.base, "27-188-10-1|260"))
            c.ok(code == 200, "R5-5 main busy 错误页 HTTP 200", str(code))
            _check_error_page(
                c, text, "busy", "R5-5 main busy", root,
                forbidden=("10-1 · t260", "27-188-10-1", "t260",
                           "10-4 · t266"))
            c.ok((b_busy / "collector.lock").exists()
                 and (b_busy / "collector.lock").read_bytes() == busy_lock,
                 "R5-5 main busy 预存锁原样")

            # main 失败：corrupt
            code, text = _http_get(
                _analysis_url(srv.base, "27-188-10-5|267"))
            c.ok(code == 200, "R5-5 main corrupt 错误页 HTTP 200", str(code))
            _check_error_page(
                c, text, "corrupt", "R5-5 main corrupt", root,
                forbidden=("10-5 · t267", "27-188-10-5", "t267"))
            c.ok(not (b_corrupt / "collector.lock").exists(),
                 "R5-5 main corrupt 无锁残留")

            # main 失败：unavailable（真实读取权限失败链路）
            steps_path = b_main / "steps.csv"
            orig_read_bytes = Path.read_bytes

            def deny_steps(self):
                if self == steps_path:
                    raise PermissionError("secret-permission")
                return orig_read_bytes(self)

            with _patched(Path, "read_bytes", deny_steps):
                got, err = _capture_call(
                    lambda: ui_analysis.read_dataset(data, rec_main))
                code, text = _http_get(
                    _analysis_url(srv.base, "27-188-10-4|266"))
            c.ok(isinstance(err, dataset_access.DatasetAccessError)
                 and getattr(err, "status", "") == "data_unavailable",
                 "R5-5 读取失败 → read_dataset 抛 data_unavailable",
                 f"err={type(err).__name__ if err else None} "
                 f"status={getattr(err, 'status', None)!r}")
            c.ok(code == 200, "R5-5 main unavailable 错误页 HTTP 200", str(code))
            _check_error_page(
                c, text, "unavailable", "R5-5 main unavailable", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266"))
            c.ok(not (b_main / "collector.lock").exists(),
                 "R5-5 unavailable 失败后无锁残留")

            # main 失败：未知 DatasetAccessError 状态 → generic
            def unknown_open(run):
                raise dataset_access.DatasetAccessError(
                    "mystery_status", f"secret {root}")

            with _patched(dataset_access, "open_snapshot", unknown_open):
                code, text = _http_get(
                    _analysis_url(srv.base, "27-188-10-4|266"))
            c.ok(code == 200, "R5-5 未知状态错误页 HTTP 200", str(code))
            _check_error_page(
                c, text, "generic", "R5-5 未知状态 generic", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266"))

            # main 失败：非 DatasetAccessError → generic
            def boom_open(run):
                raise RuntimeError(f"secret boom {root}")

            with _patched(dataset_access, "open_snapshot", boom_open):
                code, text = _http_get(
                    _analysis_url(srv.base, "27-188-10-4|266"))
            c.ok(code == 200, "R5-5 非 DatasetAccessError 错误页 HTTP 200",
                 str(code))
            _check_error_page(
                c, text, "generic", "R5-5 非 DatasetAccessError generic", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266"))

            # main 成功但 cmp 锁 → 丢弃 main 内容，渲染 busy 整页错误页
            code, text = _http_get(_analysis_url(
                srv.base, "27-188-10-4|266", "27-188-10-2|264"))
            c.ok(code == 200, "R5-5 main 成功 cmp 锁 → HTTP 200", str(code))
            _check_error_page(
                c, text, "busy", "R5-5 main成功 cmp锁", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266",
                           "10-2 · t264", "27-188-10-2", "t264"))
            c.ok((b_cmp_lock / "collector.lock").exists()
                 and (b_cmp_lock / "collector.lock").read_bytes() == cmp_lock,
                 "R5-5 cmp 预存锁原样")
            c.ok(not (b_main / "collector.lock").exists(),
                 "R5-5 main 已读内容丢弃且无锁残留")

            # ID 为空 / resolve_run None → data_unavailable 上抛 → unavailable 页
            orig_did = data_contract.dataset_id_for_record

            def empty_id(rec, devices=None):
                if devices is None:
                    return ""
                return orig_did(rec, devices=devices)

            with _patched(data_contract, "dataset_id_for_record", empty_id):
                got, err = _capture_call(
                    lambda: ui_analysis.read_dataset(data, rec_main))
                code, text = _http_get(
                    _analysis_url(srv.base, "27-188-10-4|266"))
            c.ok(isinstance(err, dataset_access.DatasetAccessError)
                 and getattr(err, "status", "") == "data_unavailable",
                 "R5-5 ID 为空 → read_dataset 抛 data_unavailable",
                 f"err={type(err).__name__ if err else None} "
                 f"status={getattr(err, 'status', None)!r}")
            c.ok(code == 200, "R5-5 ID 为空错误页 HTTP 200", str(code))
            _check_error_page(
                c, text, "unavailable", "R5-5 ID 为空", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266"))

            with _patched(dataset_access, "resolve_run",
                          lambda root_arg, dataset_id: None):
                got, err = _capture_call(
                    lambda: ui_analysis.read_dataset(data, rec_main))
                code, text = _http_get(
                    _analysis_url(srv.base, "27-188-10-4|266"))
            c.ok(isinstance(err, dataset_access.DatasetAccessError)
                 and getattr(err, "status", "") == "data_unavailable",
                 "R5-5 resolve_run None → read_dataset 抛 data_unavailable",
                 f"err={type(err).__name__ if err else None} "
                 f"status={getattr(err, 'status', None)!r}")
            c.ok(code == 200, "R5-5 resolve_run None 错误页 HTTP 200", str(code))
            _check_error_page(
                c, text, "unavailable", "R5-5 resolve_run None", root,
                forbidden=("10-4 · t266", "27-188-10-4", "t266"))

            # no_steps 降级：仅表头 steps 保留空图页面（200），不解析 progress
            code, text = _http_get(
                _analysis_url(srv.base, "27-188-10-6|268"))
            payload = _payload(text)
            main = (payload or {}).get("main") or {}
            c.ok(code == 200 and "var DATA" in text
                 and "数据分析工作台" in text,
                 "R5-5 no_steps 仅表头 → 200 空图页面", str(code))
            c.ok(main.get("status") == "状态未标记"
                 and main.get("statusClass") == "unknown",
                 "R5-5 no_steps 不解析 progress：finished=None → 状态未标记",
                 str(main.get("status")))
            c.ok(main.get("range") == [1, 1]
                 and main.get("series") == {"ret": [], "cap": [],
                                            "ce": [], "dcir": []},
                 "R5-5 no_steps 降级为空序列/range[1,1]",
                 str(main.get("range")))
            c.ok(main.get("metrics", {}).get("cycleCount") == 55
                 and main.get("metrics", {}).get("retention") == 57.06,
                 "R5-5 no_steps 时 soh 回退 rec 缓存 dict",
                 str(main.get("metrics")))
            c.ok(not (b_header / "collector.lock").exists(),
                 "R5-5 no_steps 仅表头无锁残留")

            # no_steps：空 steps + 非 dict 缓存 soh → {} 不抛错
            got, err = _capture_call(
                lambda: ui_analysis.read_dataset(data, rec_empty))
            c.ok(err is None and isinstance(got, dict),
                 "R5-5 no_steps 空 steps 降级不抛错",
                 f"{type(err).__name__ if err else None}: {err}")
            if isinstance(got, dict):
                c.ok(got.get("status") == "状态未标记"
                     and got.get("statusClass") == "unknown",
                     "R5-5 空 steps 状态未标记", str(got.get("status")))
                c.ok(got.get("series") == {"ret": [], "cap": [],
                                           "ce": [], "dcir": []}
                     and got.get("range") == [1, 1],
                     "R5-5 空 steps 序列为空/range[1,1]",
                     str(got.get("range")))
                c.ok(got.get("metrics", {}).get("cycleCount") is None
                     and got.get("metrics", {}).get("retention") is None,
                     "R5-5 空 steps 非 dict soh 缓存按 {} 处理",
                     str(got.get("metrics")))
            c.ok(not (b_empty / "collector.lock").exists(),
                 "R5-5 空 steps 无锁残留")

            # no_steps：steps 文件缺失（直接 read_dataset）
            got, err = _capture_call(
                lambda: ui_analysis.read_dataset(data, rec_missing))
            c.ok(err is None and isinstance(got, dict)
                 and got.get("status") == "状态未标记"
                 and got.get("series") == {"ret": [], "cap": [],
                                           "ce": [], "dcir": []},
                 "R5-5 steps 缺失时监听 no_steps 降级为空图（非 dict soh 不崩）",
                 f"err={type(err).__name__ if err else None}: {err}")
            c.ok(not (b_missing / "collector.lock").exists(),
                 "R5-5 steps 缺失无锁残留")

            # no_steps + 预存锁 → busy 优先，不降级为数据页
            got, err = _capture_call(
                lambda: ui_analysis.read_dataset(data, rec_priority))
            c.ok(isinstance(err, dataset_access.DatasetAccessError)
                 and getattr(err, "status", "") == "snapshot_busy",
                 "R5-5 no_steps + 预存锁 → busy 优先于 no_steps 降级",
                 f"err={type(err).__name__ if err else None} "
                 f"status={getattr(err, 'status', None)!r}")
            code, text = _http_get(
                _analysis_url(srv.base, "27-188-10-3|265"))
            c.ok(code == 200, "R5-5 no_steps+锁 → HTTP 200", str(code))
            _check_error_page(
                c, text, "busy", "R5-5 no_steps+锁 busy", root,
                forbidden=("10-3 · t265", "27-188-10-3", "t265"))
            c.ok((b_priority / "collector.lock").exists()
                 and (b_priority / "collector.lock").read_bytes() == priority_lock,
                 "R5-5 no_steps+锁 预存锁原样")


def _case_real_244(c: Checker) -> None:
    ref_rows = figures.load_steps(REAL_244)
    ref_cycles = figures.cycles_of(ref_rows)
    base = int(RETENTION_BASELINE_CYCLE)
    base_cap = next((float(c["dis"]) for c in ref_cycles
                     if int(c.get("cycle") or 0) == base and c.get("dis")),
                    None)
    ref_ret = []
    if base_cap:
        for c_row in ref_cycles:
            dis = c_row.get("dis")
            ref_ret.append([
                int(c_row["cycle"]),
                round(float(dis) / base_cap * 100, 3) if dis else None])
    ref_series = {
        "ret": ref_ret,
        "cap": [[int(c_row["cycle"]), _num(c_row.get("dis"), 4)]
                for c_row in ref_cycles],
        "ce": [[int(c_row["cycle"]), _num(c_row.get("ce"), 2)]
               for c_row in ref_cycles],
        "dcir": [[int(c_row["cycle"]), _num(c_row.get("dcir_mohm"), 1)]
                 for c_row in ref_cycles if c_row.get("dcir_mohm")],
    }

    raw = REAL_244.read_bytes()
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        data = root / "data"
        data.mkdir()
        bucket = _write_bucket(
            data, "27-188-10-2", "244", steps_bytes=raw,
            progress_bytes=json.dumps(
                {"finished": True, "steps_rows": 2305}).encode("utf-8"))
        rec = _record(
            "27-188-10-2", "244",
            soh={"available": True, "cycle_count": 55,
                 "cycle_range": [1, 55], "capacity_retention_pct": 57.06})
        _write_manifest(data, [rec])

        targets = [
            (dataset_info, "resolve_soh"),
            (dataset_info, "load_steps"),
            (dataset_info, "bucket_finished"),
            (probe, "bucket_finished"),
            (figures, "load_steps"),
        ]
        ui_names = [n for n in ("load_steps", "bucket_finished", "resolve_soh")
                    if hasattr(ui_analysis, n)]
        with ExitStack() as stack:
            for obj, name in targets:
                stack.enter_context(_patched(obj, name, _boom))
            for name in ui_names:
                stack.enter_context(_patched(ui_analysis, name, _boom))
            got, err = _capture_call(
                lambda: ui_analysis.read_dataset(data, rec))
            html_res, herr = _capture_call(
                lambda: ui_analysis.render_analysis(data, "27-188-10-2|244"))

        c.ok(err is None and isinstance(got, dict),
             "R5-6 ★ 真实 244 在旧入口抛错时新实现仍成功",
             f"{type(err).__name__ if err else None}: {err}")
        if isinstance(got, dict):
            ret_map = {cyc: val for cyc, val in got["series"]["ret"]}
            c.ok(got["metrics"]["cycleCount"] == 576
                 and got["range"] == [1, 576],
                 "R5-6 ★ 真实 244：576 圈全量、range[1,576]（不截 300）",
                 f'count={got["metrics"]["cycleCount"]} range={got["range"]}')
            c.ok(got["status"] == "已结束" and got["statusClass"] == "ended",
                 "R5-6 真实 244 状态 finished=true → 已结束",
                 str(got["status"]))
            c.ok(got["metrics"]["retention"] == 77.5,
                 "R5-6 ★ 真实 244 保持率 = 77.5", str(got["metrics"]["retention"]))
            c.ok(ret_map.get(4) == 100.0,
                 "R5-6 ★ 真实 244 第 4 圈保持率 = 100", str(ret_map.get(4)))
            c.ok(all(len(got["series"][k]) == 576
                     for k in ("ret", "cap", "ce", "dcir")),
                 "R5-6 ★ 四条曲线全量 576 圈（不截断）",
                 str({k: len(v) for k, v in got["series"].items()}))
            c.ok(all(got["series"][k][-1][0] == 576
                     for k in ("ret", "cap", "ce", "dcir")),
                 "R5-6 ★ 真实 244 末圈 = 576",
                 str({k: got["series"][k][-1][0]
                      for k in ("ret", "cap", "ce", "dcir")}))
            c.ok(got["series"] == ref_series,
                 "R5-6 ★ 真实 244 曲线与旧口径逐项一致",
                 f'ret_last={got["series"]["ret"][-1]}')
        else:
            c.ok(False, "R5-6 真实 244：576 圈全量 / 77.5 / 第4圈100 / 曲线旧口径一致",
                 "no read_dataset result")

        text = (html_res.decode("utf-8", "replace")
                if isinstance(html_res, (bytes, bytearray)) else "")
        payload = _payload(text) if text else {}
        main = (payload or {}).get("main") or {}
        c.ok(herr is None and main.get("metrics", {}).get("cycleCount") == 576
             and all(len((main.get("series") or {}).get(k) or []) == 576
                     for k in ("ret", "cap", "ce", "dcir")),
             "R5-6 ★ 真实 244 页面载荷也是 576 圈全量",
             f"herr={type(herr).__name__ if herr else None} "
             f'count={main.get("metrics", {}).get("cycleCount")}')
        c.ok(not (bucket / "collector.lock").exists(),
             "R5-6 ★ 真实 244 读取/渲染后无锁残留")


def test_migration_contract() -> int:
    c = Checker()
    print(BAR)
    print("⑤ 批次4 Spec R5：跨时刻 / 锁 / 坏 progress / 旧入口 / 错误页 / 244")
    print(BAR)
    _case_cross_time(c)
    _case_existing_lock(c)
    _case_bad_progress(c)
    _case_old_entries_and_counts(c)
    _case_error_matrix(c)
    _case_real_244(c)
    return c.report()


def main() -> int:
    a = test_data_layer()
    b = test_render()
    d = test_routes()
    e = test_static()
    f = test_migration_contract()
    ok = (a == 0 and b == 0 and d == 0 and e == 0 and f == 0)
    print(BAR)
    print(f"合计：{'通过' if ok else '失败'}"
          f"（data={a}, render={b}, routes={d}, static={e}, spec={f}）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
