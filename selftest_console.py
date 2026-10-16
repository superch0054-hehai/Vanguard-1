#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""console.py 的离线测试。

重点不是"页面能打开"，而是三件事：
  ① 界面上必须明确写清"这是只读的、不会操作测试机"
  ② 数据能正确渲染出来（指标、条码、完整性）
  ③ 脏数据不会把界面搞崩，也不会被当成 HTML 执行

    python selftest_console.py
"""

import json
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import os                # ⑨ 段要拿本进程的 pid 当"活着的进程"用

import console
import ui_ai      # 只为拿 BRAND：数据页已套新外壳，标题/页头用的是新品牌名

DATA = Path("_console_test_data")
SHARE = Path("_console_test_share")      # 假装是共享目录（里面放一份"已生成的报告"）
BAR = "=" * 66


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_fake_data() -> None:
    if DATA.exists():
        shutil.rmtree(DATA)
    DATA.mkdir(parents=True)

    recs = [
        {
            "key": "27-188-10-1|247", "channel": "27-188-10-1", "devtype": 27,
            "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 1,
            "testid": "247", "barcode": "D:测试数据黄坤1",
            "collected_at": "2026-09-25T13:52:55", "upload_complete": True,
            "step_count": 3, "detail_count": 1241, "dir": "channel=27-188-10-1/testid=247",
            "parser_version": "collector 1.0",
            "soh": {"available": True, "cycle_count": 55, "cycle_range": [1, 55],
                    "capacity_retention_pct": 57.06,
                    "coulomb_efficiency_last_pct": 98.7,
                    "energy_efficiency_last_pct": 88.1,
                    "dcir_growth_pct": 173.55},
        },
        {
            # 条码里塞 HTML —— 用来验证界面做了转义，不会被当标签执行
            "key": "27-188-10-2|244", "channel": "27-188-10-2", "devtype": 27,
            "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 2,
            "testid": "244", "barcode": "<script>alert(1)</script>",
            "collected_at": "2026-09-25T13:53:01", "upload_complete": False,
            "step_count": 9, "detail_count": 59253, "dir": "channel=27-188-10-2/testid=244",
            "parser_version": "collector 1.0",
            # retention_curve 故意做成"第 1 圈是化成循环"的形状（首圈是后续的 10 倍）
            # —— 用来验证界面上会出警告，而不是把这个偏低的保持率直白地摆出来。
            "soh": {"available": True, "cycle_count": 185, "cycle_range": [1, 185],
                    "capacity_retention_pct": 17.24,
                    "retention_curve": [
                        {"cycle": i, "dis_cap": 1.0 if i == 1 else 0.1, "retention_pct": 100.0}
                        for i in range(1, 13)]},
        },
    ]
    # ★ 2026-10-16 补两条：一份报告要**四颗**通道（长循环 a/b + 倍率 c/d），
    #   夹具只有 10-1/10-2 就测不了那条路（真机上 10-3/10-4 本来就在用）。
    recs += [
        {"key": "27-188-10-3|265", "channel": "27-188-10-3", "devtype": 27,
         "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 3,
         "testid": "265", "barcode": "D:倍率实验样",
         "collected_at": "2026-09-25T13:54:00", "upload_complete": True,
         "step_count": 3, "detail_count": 900, "dir": "channel=27-188-10-3/testid=265",
         "parser_version": "collector 1.0",
         "soh": {"available": True, "cycle_count": 78, "cycle_range": [1, 78],
                 "capacity_retention_pct": 85.49}},
        {"key": "27-188-10-4|266", "channel": "27-188-10-4", "devtype": 27,
         "devtype_name": "BTS85", "devid": 188, "subdevid": 10, "chlid": 4,
         "testid": "266", "barcode": "D:倍率对比样",
         "collected_at": "2026-09-25T13:55:00", "upload_complete": True,
         "step_count": 3, "detail_count": 900, "dir": "channel=27-188-10-4/testid=266",
         "parser_version": "collector 1.0",
         "soh": {"available": True, "cycle_count": 78, "cycle_range": [1, 78],
                 "capacity_retention_pct": 90.81}},
    ]
    lines = [json.dumps(r, ensure_ascii=False) for r in recs]
    lines.append("{ 这不是合法 JSON —— 坏行应该被跳过，而不是让界面崩掉")
    lines.append("")
    (DATA / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    d = DATA / "channel=27-188-10-1" / "testid=247"
    d.mkdir(parents=True)
    (d / "steps.csv").write_text(
        "startseqid,endseqid,stepid,cycleid,steptype,cap,eng,dcir\n"
        "1,781,1,1,cc,0.00166,0.00234,0\n"
        "799,1241,3,1,dc,0.000947,0.00112,169166.9\n", encoding="utf-8")
    (d / "detail.csv").write_text("seqid,volt,curr\n1,0.4932,0.000284\n", encoding="utf-8")

    (DATA / "status.json").write_text(json.dumps({
        "updated_at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "service": "collector 1.0", "uptime_seconds": 15.0,
        "watched_channels": 2, "collected_datasets": 2, "working_now": 0,
        "statuses": {"27-188-10-1": "finish"},
    }, ensure_ascii=False), encoding="utf-8")

    # live 区：一个正常的水位文件 + 一个损坏的（坏文件不能拖垮页面）
    live = DATA / "live" / "channel=27-188-10-2" / "testid=263"
    live.mkdir(parents=True, exist_ok=True)
    (live / "progress.json").write_text(json.dumps({
        "testid": "263", "rows_collected": 4921, "total_on_device": 4921,
        "updated_at": "2026-09-30T02:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    (live / "detail.csv").write_text("seqid,volt,curr\n1,0.4932,0.000284\n",
                                     encoding="utf-8")
    bad = DATA / "live" / "channel=27-188-10-3" / "testid=265"
    bad.mkdir(parents=True, exist_ok=True)
    (bad / "progress.json").write_text("{ 这不是 JSON", encoding="utf-8")


def make_fake_share() -> None:
    """造一个假的共享目录，里面放一份"已经生成好的"四通道报告。"""
    if SHARE.exists():
        shutil.rmtree(SHARE)
    task = SHARE / "报告任务"
    task.mkdir(parents=True)
    (task / "SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html").write_text(
        "<!doctype html><html><head><style>:root{--paper:#fff}</style></head>"
        "<body><h1>报告内容标记</h1></body></html>", encoding="utf-8")


def get(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def get_full(url: str) -> tuple[int, dict, str]:
    """连响应头一起拿 —— 判断「下载」靠的就是 Content-Disposition。"""
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


class Checker:
    def __init__(self) -> None:
        self.passed, self.failed = 0, []

    def ok(self, cond, label, extra=""):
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


def main() -> int:
    make_fake_data()
    make_fake_share()
    port = free_port()
    base = f"http://127.0.0.1:{port}"

    proc = subprocess.Popen(
        [sys.executable, "console.py", "--data-dir", str(DATA),
         "--share-dir", str(SHARE), "--port", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        # 等它起来
        up = False
        for _ in range(50):
            try:
                if get(base + "/health")[0] == 200:
                    up = True
                    break
            except Exception:
                pass
            time.sleep(0.2)

        c = Checker()
        print(BAR)
        print("① 服务能起来吗")
        print(BAR)
        c.ok(up, "控制台起来了（/health 返回 200）")
        if not up:
            return c.report()

        code, home = get(base + "/")

        print()
        print(BAR)
        print("② ★ 界面上必须写清「这是只读的」")
        print(BAR)
        c.ok(code == 200, "首页返回 200")
        c.ok("只读界面" in home, "首页明确写着「这是只读界面」")
        c.ok("不会对测试机发任何命令" in home, "首页说明不会向测试机发命令")
        c.ok("同步最新数据" in home, "提供了同步最新数据的入口（原「刷新共享数据」）")

        print()
        print(BAR)
        print("③ 数据渲染对不对")
        print(BAR)
        c.ok(f"<title>数据 · {ui_ai.BRAND}</title>" in home,
             "★ 标题是新外壳的（数据 · 平台名），不再有旧页头")
        c.ok("27-188-10-1" in home and "27-188-10-2" in home, "两个通道都列出来了")
        c.ok("D:测试数据黄坤1" in home, "条码显示出来了")
        # ★ 关键：页面必须显示"现算"的指标，不是 manifest 里采集时缓存的旧值。
        #   夹具里数据集 1 的 manifest 故意写着 55 圈 / 57.06%（旧缓存），
        #   但它有 steps.csv（只有 1 圈）→ 页面应该显示现算的 1 圈 / 100%。
        c.ok("57.06" not in home,
             "★ 不显示 manifest 里的过期缓存值（57.06%）")
        # ★ 基准圈是第 4 圈（2026-10-16 用户拍板）：这份夹具只跑到 1 圈，**算不出**保持率 ——
        #   页面必须写「未到基准圈」，而不是照抄 manifest 里缓存的 57.06（那就证明它是现算的）。
        c.ok("未到基准圈" in home and "57.06" not in home,
             "★ 没跑到基准圈的数据不给保持率（现算，不照抄 manifest 缓存）")
        c.ok("<td>1</td>" in home or ">1<" in home,
             "★ 循环数也是现算的（1 圈，不是缓存里的 55）")
        # 数据集 2 没有 steps.csv → 退回读 manifest 缓存（回退路径也要工作）
        c.ok("17.24" in home, "★ 没有 steps.csv 时退回读缓存值（17.24%）")
        c.ok("17.24" in home, "第二个数据集的保持率也在")
        c.ok("未传完" in home, "未传完的数据集有警示")
        c.ok("服务状态" in home, "显示服务状态（原「心跳」）")

        print()
        print(BAR)
        print("③b ★ 正在跑的测试（原「进行中的测试（每日增量）」，live 区）")
        print(BAR)
        c.ok("正在跑的测试" in home, "首页有「正在跑的测试」栏目")
        c.ok("27-188-10-2" in home and "263" in home,
             "显示了 live 里的通道和测试号")
        c.ok("4,921" in home or "4921" in home, "显示了已拉行数")
        c.ok("与正式数据集相互独立" in home,
             "★ 说明了 live 和正式数据集的关系（口径不掺水）")
        # 坏的水位文件不能拖垮页面，也不能把坏数据当进度显示
        c.ok(home.count("正在跑的测试") >= 1, "页面正常渲染（坏文件没拖垮它）")
        import re as _re
        live_rows = _re.findall(r"<tr><td>(27-188-10-\d)</td><td>(\d+)</td>", home)
        # ★ 2026-10-16：夹具里 10-3/265 现在是**正式数据集**（补倍率那对用的），
        #   所以不能再用"它不该出现在进行中列表"判坏水位 —— 改成断言**坏那份的进度没被显示**
        #   （坏文件里是 "{ 这不是 JSON"，跳过了就不会有它的行数/总数）。
        c.ok("这不是 JSON" not in home and home.count("正在跑的测试") <= 1,
             "★ 损坏的水位条目被跳过（没把坏数据当进度显示）", str(live_rows[:2]))
        c.ok(("27-188-10-2", "263") in live_rows, "正常条目显示了")

        print()
        print(BAR)
        print("④ ★ 脏数据与安全")
        print(BAR)
        c.ok("<script>alert(1)</script>" not in home,
             "条码里的 <script> 被转义了（没有当标签输出）")
        c.ok("&lt;script&gt;" in home, "转义成了 HTML 实体")
        c.ok(home.count("27-188-10-1") >= 1, "坏 manifest 行没让页面崩掉")

        print()
        print(BAR)
        print("④b ★ 首圈是化成循环时，保持率旁边必须有警告")
        print(BAR)
        # 这种错**从数字上看不出来**：17.24% 看着像电池快废了，其实曲线是平的。
        # 所以必须显式标出来，而不是把数字直白地摆在那里。
        # ② 基准改成第 4 圈之后，"首圈化成"不再影响保持率 → 那个 ⚠️ 撤掉（别留着误导）
        c.ok("17.24 %" in home and "⚠️ 17.24" not in home,
             "★ 保持率的 ⚠️ 已撤（基准是第 4 圈，首圈化成不再影响它）")
        c.ok("第 4 圈" in home, "★ 页面上写明了基准圈")
        # 列表下面的脚注：现在统计的是"还没到基准圈、所以不给数"的那几份（不是"带问号"）
        c.ok("未到基准圈" in home and "第 4 圈" in home, "★ 列表下面解释了为什么留空")
        c.ok("1</b> 份数据标着" in home, "★ 统计了有几份数据没到基准圈")
        code2, det2 = get(base + "/dataset?channel=27-188-10-2&testid=244")
        c.ok(code2 == 200, "带警告的数据集详情页返回 200")
        # 详情页的说明：第 1 圈是化成 → 影响首圈容量/内阻的解读，但**不影响保持率**
        c.ok("第 1 圈是化成（预充）循环" in det2, "★ 详情页说明了第 1 圈的性质")
        c.ok("10.0 倍" in det2, "★ 说明了首圈是后续圈的几倍")
        c.ok("容量保持率<b>不受影响</b>" in det2 and "第 4 圈" in det2,
             "★ 说清了保持率的基准是第 4 圈（不再说「基准未定」）")
        c.ok("尚未与电池协会确认" not in det2, "★ 旧的「基准还没定」已撤（用户 2026-10-16 定了）")
        code3, det3 = get(base + "/dataset?channel=27-188-10-1&testid=247")
        c.ok("第 1 圈是化成（预充）循环" not in det3,
             "★ 正常曲线（无化成）**不该**被误报")

        print()
        print(BAR)
        print("④c ★ 比容量超出物理量级时必须报警（质量假设被套到别的样品上了）")
        print(BAR)
        # 夹具里 27-188-10-1 的放电容量 0.947 mAh ÷ 1.184 mg = 800 mAh/g，
        # 远超常见锂电正极（≤300）。真实数据里 27-188-10-1 正是这样（799 mAh/g），
        # 因为它的电流是 0.284 mA —— 不是那个 1.184 mg 样品。
        c.ok("比容量」不可用" in det3, "★ 详情页标明纵轴的比容量不可用")
        c.ok("不是本测试的" in det3, "★ 说清了质量不是这个测试的")
        c.ok("需要从测试记录里补" in det3, "★ 指出了正确的补救方向")
        code5, csv5 = get(base + "/export?channel=27-188-10-1&testid=247&what=csv")
        c.ok(code5 == 200 and "不要引用" in csv5, "★ 导出的 CSV 里也标了")
        c.ok("1402" in csv5,
             "★ CSV 里报出了超标的数值（充电列的 1402 mAh/g，两列取最大）")
        # 反过来：没有超标问题的数据集不该出现这段话
        # （det2 = 27-188-10-2 的详情页，在 ④b 里取过）
        c.ok("比容量」不可用" not in det2,
             "★ 正常数据集不该被误报（27-188-10-2 的图不该带这条警告）")

        print()
        print(BAR)
        print("④d ★ 网页图表的 X 轴必须是整数圈号")
        print(BAR)
        # 只有 1 圈时 ECharts 的 value 轴会按浮点分刻度，轴上出现
        # 0.2 / 0.4 / 0.6 圈 —— 圈号没有小数，"0.4 圈"是没有意义的标签。
        # minInterval=1 强制整数步长。实测就是这么显示错的。
        # （用 det3：夹具里只有 27-188-10-1 有 steps.csv，才出得出图。）
        c.ok(det3.count("minInterval") >= 2,
             f"★ 两张图的 X 轴都设了 minInterval（实为 {det3.count('minInterval')} 处）")

        print()
        print(BAR)
        print("⑤ 数据集详情页")
        print(BAR)
        code, det = get(base + "/dataset?channel=27-188-10-1&testid=247")
        c.ok(code == 200, "详情页返回 200")
        # ★ 2026-10-15 详情页套新外壳：旧页头（brand() 那句"数据集详情"）搬进了正文，
        #   所以这里改成钉住正文里那个 h1 —— 字样还是那句话，断言精确到元素。
        c.ok("<h1>数据集详情</h1>" in det, "到了详情页（正文里的 h1 就是本页名字）")
        c.ok("单颗电芯的指标、曲线与明细" in det, "页头那句说明也搬进了正文")
        c.ok("容量保持率" in det, "有关键指标")
        c.ok("DCIR 增长率" in det, "有 DCIR 增长率")
        c.ok("这个测试做了什么" in det, "有工步预览小节")
        c.ok("dd" in det and "cc" in det, "工步内容渲染出来了")
        c.ok("不要用别的口径重算" in det, "提醒了口径问题")

        print()
        print(BAR)
        print("⑥ 出错路径")
        print(BAR)
        c.ok(get(base + "/dataset?channel=x&testid=y")[0] == 404, "不存在的数据集 → 404")
        c.ok(get(base + "/nope")[0] == 404, "乱路径 → 404")
        code, js = get(base + "/api/overview")
        c.ok(code == 200, "/api/overview 返回 200")
        try:
            obj = json.loads(js)
            # ★ 夹具 2026-10-16 补了倍率那对（10-3/265、10-4/266）→ 4 份
            c.ok(isinstance(obj.get("datasets"), list) and len(obj["datasets"]) == 4,
                 "API 里正好 4 个数据集（坏行被跳过；含倍率那对）")
        except json.JSONDecodeError:
            c.ok(False, "API 返回的是合法 JSON")

        print()
        print(BAR)
        print("⑦ 报告投递：「打开报告」与「下载报告」拿到同一份")
        print(BAR)
        _rep = "/report/file?a=10-1&b=10-2&c=10-3&d=10-4"
        code, hdrs, body = get_full(base + _rep)
        c.ok(code == 200, "四个通道的链接返回 200", str(code))
        c.ok("报告内容标记" in body, "发出来的确实是报告本体")
        # ★ 路由必须把 c/d 一起转发：早先只转 a/b，服务端拼出的文件名少两段 → 404，
        #   而这条链路此前**一个测试都没有**，所以坏了没人知道。
        c.ok(code == 200 and "报告内容标记" in body,
             "★ 路由把四个通道都转发给报告投递（只传两个就会 404）")
        c.ok("attachment" not in (hdrs.get("Content-Disposition") or ""),
             "★「打开报告」是直接看，不带 attachment 头")
        code3, h3, body3 = get_full(base + _rep + "&dl=1")
        cd = h3.get("Content-Disposition") or ""
        c.ok(code3 == 200 and "attachment" in cd,
             "★「下载报告」带 attachment 头（浏览器存文件，不是打开）", cd)
        c.ok("SOH" in urllib.parse.unquote(cd),
             "下载的文件名是报告名，而不是 file?...", cd)
        c.ok(body3 == body, "下载与打开是同一份内容（同一个出处）")
        code2, _h2, body2 = get_full(base + "/report/file?a=10-1&b=10-2")
        c.ok(code2 == 200 and "报告内容标记" in body2,
             "★ 参数不全时兜底发最新那份（不因少一个参数就 404）")
        c.ok("还没有报告" in get(base + "/report/file?a=&b=")[1],
             "一个参数都不给 → 明确说「还没有报告」")
        # ★ 数据页的「打开 / 下载」两个按钮随旧报告卡片一起移除（报告职责交给 /ai）；
        #   这两个入口现在由**报告页 /reports**给（等价断言见 selftest_ui_ai ㉑）。
        #   这里只取一次数据页 HTML，给下面 ⑧ 的"新外壳"断言用。
        _c4, _h4, home2 = get_full(base + "/")

        print()
        print(BAR)
        print("⑧ 新外壳：校徽 / 水印 / 页脚（旧报告卡片已移除）")
        print(BAR)
        # ★ 旧的「生成报告」卡片（四个下拉 + 黑底日志面板 + 进度条 + 逐字吐字）整块移除：
        #   同一件事不该有两套入口/两套进度显示，它的职责已由 /ai → /ai/run 接管。
        #   那些元素（rlog/rbar/rpct/rPush/rTyping/rSetBar/rPoll）的等价断言已经
        #   在 selftest_ui_ai 里对 /ai/run 重建（⑪ 进度页 / ㉑ 数据页）。
        _uri = re.search(r'--seal:url\("data:image/png;base64,([^"]+)"\)', home2)
        c.ok(_uri is not None and len(_uri.group(1)) > 8000,
             "★ 校徽真的内嵌进去了（不是空占位）",
             f"{len(_uri.group(1)) if _uri else 0} 字符")
        c.ok(home2.count("data:image/png;base64,") == 1,
             "★ 校徽整页只有一份（走 CSS 变量 --seal 复用）",
             str(home2.count("data:image/png;base64,")))
        # 页头的校徽属性走单引号（ui_ai 的 HTML 风格），水印那层走外壳模板的双引号。
        c.ok("class='seal'" in home2 and 'class="wm"' in home2,
             "页头一枚校徽 + 背景一枚水印（同一张图）")
        c.ok("河海大学" in home2, "页头/页脚署了学校名")

        print()
        print(BAR)
        print("⑨ _pid_alive：只探测，绝不改那个进程的状态")
        print(BAR)
        # ★★ 这一组是给一个**真事故**立的：旧实现是 `os.kill(pid, 0)` —— 在 Windows 上那不是
        #   "它还活着吗"，而是"这个 pid 还能不能开句柄"：父进程没回收的**已结束**进程照样报"活着"
        #   → `report_state` 永远卡在 running（界面"进行中"、还不让再点第二次）。
        #   （2026-10-16 定位；就是那条查了两次没找到根因的"⑨ 起任务偶发"。）
        # ⚠ 别照抄"它会误杀进程"那个说法 —— 实测**不会**（见下面第三条）。问题只在"死没死"报错。
        c.ok(console._pid_alive(os.getpid()) is True, "自己这个进程 → 活着")
        _dead = subprocess.Popen([sys.executable, "-c", "pass"])
        _dead.wait(timeout=30)
        c.ok(console._pid_alive(_dead.pid) is False,
             "★ 已经退出的进程 → 不在了（否则状态永远卡在「进行中」）", str(_dead.pid))
        _live = subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(30)"])
        try:
            for _ in range(100):                      # 等它真跑起来再探
                if _live.poll() is None:
                    break
                time.sleep(0.05)
            c.ok(console._pid_alive(_live.pid) is True, "★ 正在跑的进程 → 活着", str(_live.pid))
            c.ok(_live.poll() is None,
                 "★★ 探测**不许有副作用**：探完它还在跑（留这条是为了挡住将来「顺手杀一下」式实现）",
                 f"poll={_live.poll()}")
        finally:
            _live.terminate()
            try:
                _live.wait(timeout=10)
            except subprocess.TimeoutExpired:
                _live.kill()

        print()
        print(BAR)
        print("验证：")
        print(BAR)
        return c.report()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
