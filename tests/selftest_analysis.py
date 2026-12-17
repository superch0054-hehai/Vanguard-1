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
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

import console                # ★ import 它顺带完成 ui_ai.bind(console)（渲染外壳需要）
import ui_ai
import ui_analysis
from probe import RETENTION_BASELINE_CYCLE
from selftest_console import Checker, free_port, get, start_console, wait_up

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
    c.ok("RETENTION_BASELINE_CYCLE" in src and "resolve_soh" in src
         and "bucket_finished" in src,
         "★ 数据层复用的是 probe/console 那几个口径函数")
    c.ok("cycles_of(load_steps(" in src and "mass_g=" not in src,
         "★ 不传 mass_g（本页不画比容量，不引入质量假设）")
    return c.report()


def main() -> int:
    a = test_data_layer()
    b = test_render()
    d = test_routes()
    e = test_static()
    ok = (a == 0 and b == 0 and d == 0 and e == 0)
    print(BAR)
    print(f"合计：{'通过' if ok else '失败'}"
          f"（data={a}, render={b}, routes={d}, static={e}）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
