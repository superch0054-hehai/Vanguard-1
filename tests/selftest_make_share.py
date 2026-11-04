#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_share.py 的离线测试。

造一份假的采集数据，验证导出的共享目录内容正确 ——
重点不是"能跑"，而是**给 AI 助手看的说明里，该有的口径规则一条都不能少**。

    python selftest_make_share.py
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

DATA = TMP / "share_data"
SHARE = TMP / "share_out"
BAR = "=" * 66


def make_fake_data() -> None:
    """造两个数据集：一个完整、一个未传完。"""
    if DATA.exists():
        shutil.rmtree(DATA)
    DATA.mkdir(parents=True)

    sets = [
        dict(ch="27-188-10-1", tid="247", bc="D:测试数据黄坤1", cyc=1, ret=100.0,
             rows=1241, complete=True, curve=True, series=True),
        dict(ch="27-188-10-2", tid="244", bc="D672035TAA112", cyc=185, ret=17.24,
             rows=59253, complete=False, curve=False, series=False),
    ]
    recs = []
    for s in sets:
        d = DATA / f"channel={s['ch']}" / f"testid={s['tid']}"
        d.mkdir(parents=True)
        if s["series"]:
            # ★ 造一条"真实形状"的 10 圈序列：前 9 圈平缓衰减，第 10 圈突然掉一大截。
            #   为什么要这么造：make_share 现在**从 steps.csv 现算**（不再照抄 manifest
            #   里采集时缓存的指标），所以步骤数据本身必须足够真实，才能测到
            #   逐圈曲线、单圈衰减率、衰减加速点这些渲染。
            rows = ["startseqid,endseqid,stepindex,stepid,cycleid,steptype,steptime,"
                    "endatime,startvolt,endvolt,startcurr,endcurr,cap,eng,dcir,dbc"]
            dis_caps = [0.0002 - 0.000001 * i for i in range(9)] + [0.000172]
            n = 0
            for i, dcap in enumerate(dis_caps, start=1):
                for st, cap, eng, dcir in (
                        ("cc", "0.0003", "0.0008", str(150000 + i * 1000)),
                        ("rest", "0", "0", "0"),
                        ("dc", repr(dcap), repr(dcap * 2.5), str(160000 + i * 2000)),
                        ("rest", "0", "0", "0")):
                    n += 1
                    rows.append(f"{n},{n},{n},{i},{i},{st},300000,"
                                f"2026-09-23 10:00:00,1.0,2.0,0,0,{cap},{eng},{dcir},[]")
            (d / "steps.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        else:
            (d / "steps.csv").write_text(
                "startseqid,endseqid,stepindex,stepid,cycleid,steptype,steptime,"
                "endatime,startvolt,endvolt,startcurr,endcurr,cap,eng,dcir,dbc\n"
                "1,3,1,2,1,cc,5361900,2026-09-23 09:56:49,0.29,3.30,"
                "0.0000142,0.0000142,0.0000211,0.0000405,1208500,[]\n"
                "4,5,2,3,1,rest,300000,2026-09-23 10:01:49,3.24,2.09,"
                "0,0,0,0,4374836,[]\n"
                "6,7,3,4,1,dc,729600,2026-09-23 10:13:59,2.06,0.50,"
                "-0.0000142,-0.0000142,0.0000029,0.0000026,2400277,[]\n",
                encoding="utf-8")
        (d / "detail.csv").write_text(
            "seqid,stepid,cycleid,steptype,testtime,atime,volt,curr,cap,eng,CPU,dbc\n"
            "1,1,0,cc,0,2026-09-23 10:03:36,0.4932,0.000284,0,0,34.9,[]\n",
            encoding="utf-8")
        recs.append({
            "key": f"{s['ch']}|{s['tid']}", "channel": s["ch"], "devtype": 27,
            "devtype_name": "BTS85", "devid": 188, "subdevid": 10,
            "chlid": int(s["ch"].split("-")[-1]), "testid": s["tid"],
            "barcode": s["bc"], "collected_at": "2026-09-25T13:52:55",
            "upload_complete": s["complete"],
            "step_count": 40 if s["series"] else 3,
            "detail_count": s["rows"], "dir": str(d),
            "parser_version": "collector 1.0",
            # ★ manifest 里的 soh 故意留成一份"过期的缓存值"：
            #   现在 make_share 会拿 steps.csv 现算，不照抄这里 ——
            #   这正是为了修"改了口径、共享目录数字却纹丝不动"的毛病。
            "soh": {
                "available": True, "cycle_count": s["cyc"],
                "cycle_range": [1, s["cyc"]],
                "first_discharge_cap_mah": 0.000947,
                "last_discharge_cap_mah": 0.000947 * s["ret"] / 100,
                "capacity_retention_pct": s["ret"],
                "coulomb_efficiency_first_pct": 57.05,
                "coulomb_efficiency_last_pct": 97.42,
                "energy_efficiency_first_pct": 47.81,
                "energy_efficiency_last_pct": 35.88,
                "dcir_first_mohm": 169166.86,
                "dcir_last_mohm": 158800.47,
                "dcir_growth_pct": 93.87,
                # 只给第一个数据集逐圈曲线；第二个故意不给，
                # 用来覆盖 make_share 里「缺曲线」的回退分支
                **({"retention_curve": [
                    {"cycle": 1, "dis_cap": 0.000947, "retention_pct": 100.0},
                    {"cycle": 2, "dis_cap": 0.000945, "retention_pct": 99.79},
                    {"cycle": 3, "dis_cap": 0.000943, "retention_pct": 99.58},
                    {"cycle": 4, "dis_cap": 0.000941, "retention_pct": 99.37},
                    {"cycle": 5, "dis_cap": 0.000939, "retention_pct": 99.16},
                    {"cycle": 6, "dis_cap": 0.000937, "retention_pct": 98.94},
                    {"cycle": 7, "dis_cap": 0.000935, "retention_pct": 98.73},
                    {"cycle": 8, "dis_cap": 0.000933, "retention_pct": 98.52},
                    {"cycle": 9, "dis_cap": 0.000931, "retention_pct": 98.31},
                    # 第 10 圈故意掉一大截 —— 用来触发「衰减加速点」启发式
                    {"cycle": 10, "dis_cap": 0.000900, "retention_pct": 95.04},
                    {"note": "…其余圈略，完整曲线见 JSON"},
                ]} if s["curve"] else {}),
            },
        })
    (DATA / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n",
        encoding="utf-8")

    # live 区：进行中测试的每日增量。一个正常水位 + 一个损坏的
    # （坏文件必须被跳过 —— 不能拖垮共享，更不能把坏数据当进度共享出去）
    live = DATA / "live" / "channel=27-188-10-2" / "testid=263"
    live.mkdir(parents=True, exist_ok=True)
    (live / "detail.csv").write_text(
        "seqid,stepid,cycleid,steptype,testtime,atime,volt,curr,cap,eng,CPU,dbc\n"
        "1,1,1,cc,1000,2026-09-30 02:00:00,1.919,0,0,0,34.9,[]\n",
        encoding="utf-8")
    (live / "progress.json").write_text(json.dumps({
        "testid": "263", "rows_collected": 6597, "total_on_device": 6597,
        "updated_at": "2026-10-01T02:00:16",
    }, ensure_ascii=False), encoding="utf-8")
    bad = DATA / "live" / "channel=27-188-10-3" / "testid=265"
    bad.mkdir(parents=True, exist_ok=True)
    (bad / "detail.csv").write_text("seqid\n", encoding="utf-8")
    (bad / "progress.json").write_text("{ 这不是 JSON", encoding="utf-8")


class Checker:
    def __init__(self):
        self.passed, self.failed = 0, []

    def ok(self, cond, label, extra=""):
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self):
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0



def test_agent_entry(c: Checker) -> None:
    """共享目录**根**必须有一页纸，把"要出报告走哪条路"写死。

    实测病根（2026-10-03）：`报告任务`/`任务说明` 在整个共享目录里 grep 命中 0 次，
    Agent 于是自己找 CSV 写了一份报告，还用错数据集（同通道的旧测试 247/244）。
    路由只能写进它一进门就会读的文件里。
    """
    # ★ 2026-10-09 改：报告链路不再经过 Agent，所以共享目录**不再生成**入口页
    #   （AGENTS.md / 00-先读我.md）。原来这段断言"入口页存在且指向任务说明.md"，
    #   现在反过来断言"不再生成"，并确认给人和 Agent 的路由改由 README/datasets 承担。
    for fn in ("AGENTS.md", "00-先读我.md"):
        c.ok(not (SHARE / fn).exists(),
             f"★ 不再生成 Agent 入口页 {fn}（报告链路不经过 Agent）")

    idx = (SHARE / "datasets.md").read_text(encoding="utf-8")
    c.ok("换通道出报告.sh" in idx, "★ 索引顶部指向了报告入口（换通道出报告.sh）")
    c.ok("已结束的正式数据集" in idx, "★ 索引把正式数据集标成「已结束」")
    c.ok("已被 live/testid=" not in idx,
         "★ 索引里不再出现「已被 live 取代」（没有 live 区了）")
    c.ok("live/" not in idx, "★ 索引里不再提 live/")

    rd = (SHARE / "README.md").read_text(encoding="utf-8")
    c.ok("要出分析报告（SOH 报告）" in rd, "★ README 第一屏就有报告路由段")
    c.ok("报告任务/" in rd, "README 目录结构里有 报告任务/")
    # 夹具里 live 挂在 channel 27-188-10-2，所以同通道的正式数据集 244 应被标注
    sm = next(SHARE.glob("channel=27-188-10-2/testid=244/summary.md"), None)
    # ★ 2026-10-06：这条横幅原来靠 live 区判断；live 取消后不再出现。
    #   "旧测试"提示待改成按数据集列表推导（后续小活）。
    c.ok(sm is not None, "同通道的旧数据集 summary 仍在")
    sm2 = next(SHARE.glob("channel=27-188-10-1/testid=247/summary.md"), None)
    c.ok(sm2 is not None and "这是旧测试" not in sm2.read_text(encoding="utf-8"),
         "同通道没有 live 的数据集不加该横幅（别误标）")


def test_retention_baseline() -> int:
    """★ 容量保持率的**基准圈 = 第 4 圈**（用户 2026-10-16 拍板）—— 直接喂合成工步验。

    为什么单独测：这条口径同时决定「页面上那个数」「agent 答的数」「报告里的数」，
    而它曾经是**第 1 圈**（于是首圈化成会把保持率压到 17% 那种假低值，实测误导过 agent）。
    这里用"第 1 圈是化成、后续正常"的合成数据，把三种情形一次钉住。
    """
    c = Checker()
    print(BAR); print("容量保持率的基准圈（第 4 圈）"); print(BAR)
    import probe
    import report_pack

    c.ok(probe.RETENTION_BASELINE_CYCLE == report_pack.BASELINE_CYCLE == 4,
         "★ 页面/工具与报告**用同一个基准圈**（不然同一颗电芯两个数）",
         f"probe={probe.RETENTION_BASELINE_CYCLE} report_pack={report_pack.BASELINE_CYCLE}")

    def steps(caps):
        """每圈 rest→dc→rest→cc（先放后充，与本批工步一致）；caps = 各圈放电容量（Ah）。"""
        rows, seq = [], 1
        for cap in caps:
            for st, v in (("rest", 0.0), ("dc", cap), ("rest", 0.0), ("cc", cap * 1.1)):
                rows.append({"startseqid": seq, "endseqid": seq + 9, "stepid": seq,
                             "cycleid": 0, "steptype": st, "cap": v, "eng": v, "dcir": 0})
                seq += 10
        return rows

    # ② 口径之二：**进行中的末圈要剔除**（与报告同一句话："这个桶 finished 了吗"）。
    #    实测事故：10-1/282 末圈 0.233 mAh 而前五圈 0.501 ⇒ 保持率 43.95% vs 真实 ~94%。
    _live = probe.soh_preview(steps([0.1, 0.1, 0.1, 0.1, 0.03]), finished=False)
    c.ok(_live["dropped_last_cycle"] == 5 and _live["cycle_count"] == 4
         and _live["capacity_retention_pct"] == 100.0,
         "★★ 进行中 → 剔掉末圈（不然「最新骤降」是假象）",
         str((_live["dropped_last_cycle"], _live["cycle_count"], _live["capacity_retention_pct"])))
    _done = probe.soh_preview(steps([0.1, 0.1, 0.1, 0.1, 0.03]), finished=True)
    c.ok(_done["dropped_last_cycle"] is None and _done["capacity_retention_pct"] == 30.0,
         "★ 已结束 → 一圈都不剔（真正的末圈衰减要算进去）", str(_done["capacity_retention_pct"]))
    _unk = probe.soh_preview(steps([0.1, 0.1, 0.1, 0.1, 0.03]))
    c.ok(_unk["dropped_last_cycle"] is None and _unk["capacity_retention_pct"] == 30.0,
         "★ 不知道（老数据集没标记）→ 不猜、不剔", str(_unk["capacity_retention_pct"]))
    _few = probe.soh_preview(steps([0.1, 0.1, 0.1, 0.1]), finished=False)
    c.ok(_few["cycle_count"] == 3 and _few["capacity_retention_pct"] is None,
         "★ 4 圈且进行中 → 剔完只剩 3 圈，保持率照样记 None（不许拿第 1 圈凑）",
         str((_few["cycle_count"], _few["capacity_retention_pct"])))

    # ① 第 1 圈化成（容量是后续的 10 倍）→ 基准必须是第 4 圈，不是首圈
    soh = probe.soh_preview(steps([1.0, 0.1, 0.1, 0.1, 0.09]))
    c.ok(soh["retention_baseline_cycle"] == 4, "结果里写明基准圈 = 4", str(soh.get("retention_baseline_cycle")))
    c.ok(soh["capacity_retention_pct"] == 90.0,
         "★ 末圈 ÷ 第 4 圈 = 90%（**不是** 末圈 ÷ 首圈 = 9%）",
         str(soh["capacity_retention_pct"]))
    c.ok(soh["first_discharge_cap_mah"] == 1000.0,
         "首圈放电容量照旧是首圈的值（它是事实，不随基准变）", str(soh["first_discharge_cap_mah"]))
    _curve = [p for p in soh["retention_curve"] if "cycle" in p]
    c.ok([p["retention_pct"] for p in _curve[:5]] == [1000.0, 100.0, 100.0, 100.0, 90.0],
         "★ 曲线以第 4 圈为 1.000（基准圈自己 = 100%；它之前的圈 >100%）",
         str([p["retention_pct"] for p in _curve[:5]]))
    c.ok([p["dis_cap"] for p in _curve[:2]] == [1000.0, 100.0],
         "★ 曲线里的 dis_cap 仍是**原始容量**（判「首圈是不是化成」要靠它，不能归一）",
         str([p["dis_cap"] for p in _curve[:2]]))
    from make_share import first_cycle_outlier_ratio   # 判据在 make_share（probe 不管它）
    c.ok(first_cycle_outlier_ratio(_curve) == 10.0,
         "★ 化成判据仍认得出第 1 圈（10 倍）", str(first_cycle_outlier_ratio(_curve)))

    # ② 只跑到 3 圈 → 明确"暂不计算"，**不许**拿第 1 圈凑
    s3 = probe.soh_preview(steps([0.1, 0.1, 0.1]))
    c.ok(s3["capacity_retention_pct"] is None and "还没跑到第 4 圈" in (s3["retention_note"] or ""),
         "★★ 没跑到第 4 圈 → 保持率记 None 并说明原因（不许拿第 1 圈凑）",
         str((s3["capacity_retention_pct"], s3["retention_note"])))
    c.ok(all(p.get("retention_pct") is None for p in s3["retention_curve"]),
         "此时曲线上的保持率也是空（不给半真半假的曲线）", "")

    # ③ 正巧第 5 圈才是首个正常循环（化成 4 圈）→ 仍按"第 4 圈"这个**圈号**取基准
    s4 = probe.soh_preview(steps([1.0, 1.0, 1.0, 1.0, 0.1]))
    c.ok(s4["capacity_retention_pct"] == 10.0,
         "基准是**圈号 4**（不随数据情形漂移）", str(s4["capacity_retention_pct"]))
    return c.report()


def main() -> int:
    make_fake_data()
    if SHARE.exists():
        shutil.rmtree(SHARE)

    print(BAR)
    print("运行 make_share.py")
    print(BAR)
    r = subprocess.run([sys.executable, str(APP_DIR / "make_share.py"),
                        "--data-dir", str(DATA), "--share-dir", str(SHARE)],
                       capture_output=True, text=True)
    print(r.stdout)
    if r.returncode != 0:
        print(r.stderr)
        return 1

    c = Checker()
    readme = SHARE / "README.md"
    index = SHARE / "datasets.md"

    print()
    print(BAR)
    print("① 文件都在吗")
    print(BAR)
    c.ok(readme.exists(), "README.md 生成了")
    c.ok(index.exists(), "datasets.md 生成了")
    d1 = SHARE / "channel=27-188-10-1" / "testid=247"
    c.ok((d1 / "summary.md").exists(), "summary.md 生成了")
    c.ok((d1 / "steps.csv").exists(), "steps.csv 复制过去了")
    c.ok((d1 / "detail.csv").exists(), "detail.csv 复制过去了")
    c.ok((d1 / "meta.json").exists(), "meta.json 生成了")

    print()
    print(BAR)
    print("② ★ README 里的口径规则 —— 一条都不能少")
    print(BAR)
    text = readme.read_text(encoding="utf-8")
    must_have = [
        ("圈号差 1", "明细和工步层差 1"),
        ("容量是工步内累计", "该工步内"),
        ("不要对全表取最大值", "不要对全表取最大值"),
        ("★ 单位：协议文档是对的（A / Ah / Wh）", "协议文档 v1.19 写的就是 A / Ah / Wh"),
        ("★ 原始值要 ×1000 才等于 BTSDA 的 mAh", "×1000"),
        ("★ 提醒 CSV 与 summary 差 1000 倍是正常的", "差 1000 倍是正常的"),
        ("★ cycleid 不能用来数圈数", "不能用来数圈数"),
        ("★ 多段循环会少 N−1 个号", "少 N−1 个号"),
        ("内阻单位 mΩ", "mΩ"),
        ("testtime 是毫秒", "毫秒"),
        ("每个工步归零", "每个工步归零"),
        ("电流符号 充电正/放电负", "充电为正、放电为负"),
        ("算 SOH 优先用工步层", "优先用它算指标"),
        ("明细不要整份读", "不要整份读"),
        ("摘要里的指标不要重算", "不要重算"),
        ("testid 不唯一", "testid` 不是唯一的"),
        ("放电类工步清单", "cccd"),
        ("放电类工步清单 dc", "dc"),
        ("辅助通道 CPU 不是电池温度", "不是电池温度"),
        ("上传完整性要看 upload_complete", "upload_complete"),
        ("省事规则一节", "省事规则"),
        ("heredoc 会执行失败", "会失败"),
        ("不要 pip install（不通外网）", "不通外网"),
        ("不要读自己的 memory/chats", "不要读你自己"),
        ("目录结构是固定的", "channel=<通道>/testid=<测试号>"),
    ]
    for label, needle in must_have:
        c.ok(needle in text, f"README 提到：{label}")

    print()
    print(BAR)
    print("③ README 里有可执行的示例代码")
    print(BAR)
    c.ok("pandas" in text, "给了 pandas 示例")
    c.ok("isin(DIS)" in text or "isin([" in text, "示例里正确用了放电类筛选")
    c.ok("别用 cycleid 分组" in text, "★ 示例里明确警告不要用 cycleid 分组")
    c.ok("cycle_no" in text, "示例里按工步序列切圈（不是按 cycleid 分组）")
    c.ok("per_cycle = per_cycle * 1000" in text, "★ 示例里做了 ×1000 换成 mAh")
    c.ok(".sum()" in text, "示例里正确求和（不是取最大值）")
    # ★ 2026-10-04 反转：原来这里断言"示例里标注了明细圈号要 -1 对齐"（`cycleid'] == 54`）。
    #   那条指引本身就是错的 —— 圈号必须按**工步序列**重算；拿明细 cycleid 减 1 去对齐，
    #   在一个 cycleid 塞了两对充放时会指到别的圈上。现在断言反过来：不许再教它，
    #   并且必须点明"领头方向"这个套错就会**静默失效**的坑。
    c.ok("cycleid'] == 54" not in text,
         "★ 示例不再教「明细 cycleid 减 1 对齐」（那是错的）")
    c.ok("cyc'] == 55" in text, "示例演示按重算的圈号取圈（第 55 圈）")
    c.ok("领头方向" in text and "先放后充" in text,
         "★ 示例点明了领头方向（本项目先放后充；套错方向会静默失效）")

    print()
    print(BAR)
    print("④ 索引和摘要")
    print(BAR)
    idx = index.read_text(encoding="utf-8")
    c.ok("27-188-10-1" in idx and "27-188-10-2" in idx, "索引列了两个数据集")
    c.ok("D672035TAA112" in idx, "索引里有条码")
    c.ok("未传完" in idx, "索引标出了未传完的数据集")
    # ★ 2026-10-16 基准圈改成第 4 圈：末圈 0.000172 ÷ 第 4 圈 0.000197 = 87.31%
    #   （旧口径是 ÷ 首圈 0.000200 = 86.0%）—— 仍要求"索引与 summary 一致、都现算"。
    c.ok("87.31" in idx and "86.0" not in idx,
         "★ 索引里的保持率按第 4 圈现算（87.31%，不是旧口径的 86.0%）", )

    s1 = (d1 / "summary.md").read_text(encoding="utf-8")
    c.ok("D:测试数据黄坤1" in s1, "摘要里有条码")
    c.ok("1.6200e+05" in s1, "摘要里有 DCIR（现算出来的值）")
    c.ok("直接引用，不要重算" in s1, "摘要里提醒不要重算")
    c.ok("不要整份读" in s1, "摘要里提醒别整份读明细")
    c.ok("恒流充电" in s1 or "cc" in s1, "摘要里带了工步预览")

    print()
    print(BAR)
    print("④b DCIR 增长率 + 逐圈衰减曲线（SOH 报告要用）")
    print(BAR)
    c.ok("DCIR 增长率" in s1, "摘要里有 DCIR 增长率")
    c.ok("+111.1 %" in s1, "DCIR 增长率渲染成 111.1（不是 9e+01 那种科学计数）")
    c.ok("逐圈容量衰减" in s1, "摘要里有逐圈衰减小节")
    c.ok("| 循环 | 放电容量 (mAh) | 容量保持率 (%) | 单圈衰减率 (%) |" in s1,
         "衰减表有「单圈衰减率」列")
    c.ok("| 2 |" in s1 and "0.500" in s1, "曲线数据逐行渲染出来了（含量化后的单圈衰减率）")
    c.ok("工步层 40 行" in s1, "「数据文件」一节的行数没被循环变量遮蔽搞成 0")
    c.ok("明细 1241 行" in s1, "明细行数也正确（这是被 r 遮蔽坑过的地方）")
    c.ok("衰减加速点（启发式）" in s1, "给出了衰减加速点")
    c.ok("**10**" in s1, "加速点定位到第 10 圈（夹具里故意掉在那一圈）")
    c.ok("不是唯一判据" in s1, "标注了这是启发式、不是定论")
    c.ok("| 10 |" in s1 and "10.000" in s1, "10 圈全部渲染出来（没被截断）")
    c.ok("现算" in s1, "★ 指标是拿 steps.csv 现算的，不是照抄 manifest 的缓存值")
    s2 = (SHARE / "channel=27-188-10-2" / "testid=244" / "summary.md").read_text(
        encoding="utf-8")
    c.ok("逐圈容量衰减" in s2, "第二个数据集也有这一节")
    c.ok("现算" in s2, "第二个数据集同样现算（不再照抄缓存）")

    print()
    print(BAR)
    print("④c 逐圈分析用的三个纯函数（直接调，不走子进程）")
    print(BAR)
    import make_share as M

    # with_decay：第一圈没有「上一圈」，衰减率应为 None；之后按首圈容量折算
    rows = M.with_decay([{"cycle": 1, "dis_cap": 100.0, "retention_pct": 100.0},
                         {"cycle": 2, "dis_cap": 99.0, "retention_pct": 99.0},
                         {"cycle": 3, "dis_cap": 97.0, "retention_pct": 97.0}])
    c.ok(rows[0]["decay_pct"] is None, "首圈不报衰减率（没有上一圈可比）")
    c.ok(abs(rows[1]["decay_pct"] - 1.0) < 1e-9, "第 2 圈衰减率 = 1.0%")
    c.ok(abs(rows[2]["decay_pct"] - 2.0) < 1e-9, "第 3 圈衰减率 = 2.0%")

    # knee_point：平缓然后突然掉一截 → 应指出那一圈
    flat = [{"cycle": i, "dis_cap": 100.0 - 0.2 * (i - 1), "retention_pct": 0}
            for i in range(1, 10)]
    flat.append({"cycle": 10, "dis_cap": 95.0, "retention_pct": 95.0})
    k = M.knee_point(M.with_decay(flat))
    c.ok(k is not None and k["cycle"] == 10, "突然掉一截时定位到那一圈")
    c.ok(k and k["ratio"] > 3, "并给出相对基线的倍数")
    c.ok(M.knee_point(M.with_decay(
        [{"cycle": i, "dis_cap": 100.0 - 0.2 * (i - 1), "retention_pct": 0}
         for i in range(1, 12)])) is None, "匀速衰减时不硬报一个加速点")
    c.ok(M.knee_point([]) is None, "空输入不炸")

    # thin_rows：长了要抽稀，且首尾必须保留
    long = [{"cycle": i} for i in range(1, 201)]
    picked, stride = M.thin_rows(long, limit=40)
    c.ok(stride > 1 and len(picked) <= 42, f"200 行抽稀成 {len(picked)} 行（步长 {stride}）")
    c.ok(picked[0]["cycle"] == 1 and picked[-1]["cycle"] == 200, "抽稀后首尾都在")
    short = [{"cycle": i} for i in range(1, 11)]
    c.ok(M.thin_rows(short) == (short, 1), "行数不多时原样返回、不抽稀")

    # backfill_curve：目录不存在 / steps.csv 缺失时都要安静返回空，不能抛
    c.ok(M.backfill_curve(Path("_no_such_dir_xyz")) == [],
         "目录不存在时补算返回空，不抛异常")
    empty = TMP / "backfill_test_empty"
    if empty.exists():
        shutil.rmtree(empty)
    empty.mkdir()
    c.ok(M.backfill_curve(empty) == [], "没有 steps.csv 时补算返回空")
    shutil.rmtree(empty)

    # first_cycle_outlier_ratio：化成（预充）循环会把首圈基准撑大，必须能识别
    plain = [{"cycle": i, "dis_cap": 100.0 - i, "retention_pct": 0} for i in range(1, 11)]
    c.ok(M.first_cycle_outlier_ratio(plain) is None, "正常曲线不误报首圈异常")
    formed = [{"cycle": 1, "dis_cap": 1000.0, "retention_pct": 100.0}] + \
             [{"cycle": i, "dis_cap": 100.0 - i, "retention_pct": 0} for i in range(2, 12)]
    ratio = M.first_cycle_outlier_ratio(formed)
    c.ok(ratio is not None and ratio > 2,
         f"化成循环被识别出来（首圈是后续的 {ratio:.1f} 倍）" if ratio else "没识别出来")
    c.ok(M.first_cycle_outlier_ratio([]) is None, "空曲线不炸")
    c.ok(M.first_cycle_outlier_ratio([{"cycle": 1, "dis_cap": 5.0}]) is None,
         "只有一圈时谈不上异常")

    # 渲染层回归：识别出来了，摘要里就必须出现警示 ——
    # 否则算错的保持率会照原样流到报告里（这正是我们想避免的）
    rec = {"channel": "X", "testid": "1", "barcode": "B", "dir": "_no_such_dir_xyz",
           "soh": {"available": True, "cycle_count": 12, "cycle_range": [1, 12],
                   "first_discharge_cap_mah": 1000.0, "last_discharge_cap_mah": 88.0,
                   "capacity_retention_pct": 8.8,
                   "retention_curve": formed}}
    txt = M.build_summary(rec, Path("_no_such_dir_xyz"), "2026-01-01 00:00")
    # ★ 2026-10-16 基准圈改成第 4 圈之后，这段话的**结论变了**：
    #   首圈化成不再让保持率偏低 → 警示改成"首圈容量/内阻按化成解读、保持率不受影响"。
    c.ok("第 1 圈是化成（预充）循环" in txt, "化成循环时，摘要里说明第 1 圈的性质")
    c.ok("容量保持率不受影响" in txt, "并说明它不影响容量保持率（基准是第 4 圈）")
    c.ok("打个问号" not in txt, "★ 旧的「保持率要打个问号」已撤（那个坑被基准圈解决了）")
    txt2 = M.build_summary({**rec, "soh": {**rec["soh"], "retention_curve": plain}},
                           Path("_no_such_dir_xyz"), "2026-01-01 00:00")
    c.ok("第 1 圈是化成（预充）循环" not in txt2, "正常曲线不会乱报警示")

    # 容量小幅回升时，衰减率是极小的负数 —— 不能印成 "-0.000"（看着像 bug）
    bump = [{"cycle": 1, "dis_cap": 100.0, "retention_pct": 100.0},
            {"cycle": 2, "dis_cap": 99.0, "retention_pct": 99.0},
            {"cycle": 3, "dis_cap": 99.000001, "retention_pct": 99.0},
            {"cycle": 4, "dis_cap": 99.000002, "retention_pct": 99.0},
            {"cycle": 5, "dis_cap": 99.000003, "retention_pct": 99.0}]
    txt3 = M.build_summary({**rec, "soh": {**rec["soh"], "retention_curve": bump}},
                           Path("_no_such_dir_xyz"), "2026-01-01 00:00")
    c.ok("-0.000" not in txt3, "容量微升时不印出 -0.000")
    c.ok("0.000" in txt3, "而是印成 0.000")

    print()
    print(BAR)
    print("⑤ 安全阀：共享目录非空时应拒绝（防误覆盖）")
    print(BAR)
    r2 = subprocess.run([sys.executable, str(APP_DIR / "make_share.py"),
                         "--data-dir", str(DATA), "--share-dir", str(SHARE)],
                        capture_output=True, text=True)
    c.ok(r2.returncode != 0, "目录非空时拒绝执行")
    c.ok("--force" in (r2.stderr + r2.stdout), "提示了 --force")

    print()
    print(BAR)
    print("⑥ 水桶：Agent 看得到的应该是「桶」，不是 live 区")
    print(BAR)
    # ★ 2026-10-06 改：原来这里断言"live 的 detail.csv 与水位被拷进共享目录"。
    #   水桶模型下没有 live 区了 —— 桶本身（channel=/testid=/）就在数据集列表里，
    #   所以改成断言"源里有 live 也不会被拷出去"。
    c.ok(not (SHARE / "live").exists(),
         "★ 源里就算有 live/，也不会再拷进共享目录（没有 live 区这个概念了）")
    # ★ 2026-10-06 改：水桶模型下**不再有 live/ 区**（"进行中/已结束"由每个桶自己的
    #   progress.json 表达）。这一段原来测的是"把 live 拷进共享目录"那套 ——
    #   现在改成断言"共享目录里根本不生成 live/"，这正是本轮的改动要点。
    c.ok(not (SHARE / "live").exists(),
         "★ 共享目录里不再生成 live/（水桶模型：一个测试一个桶）")
    test_agent_entry(c)
    main_readme = (SHARE / "README.md").read_text(encoding="utf-8")
    c.ok("progress.json" in main_readme,
         "主 README 的目录树改成了「桶」（提到了 progress.json）")

    # 红线：共享目录里永远不该有能执行的代码（Agent 有 shell 权限）
    execs = [str(p.relative_to(SHARE)) for p in SHARE.rglob("*")
             if p.suffix in (".py", ".sh") or (p.is_file() and p.stat().st_mode & 0o111
                                               and p.suffix not in (".csv", ".json", ".md"))]
    c.ok(not execs, "★ 共享目录里没有任何可执行代码（红线）", str(execs[:3]))

    print()
    print(BAR)
    print("验证：")
    rc = test_retention_baseline() | c.report()

    print()
    print("--- 生成的目录结构 ---")
    for p in sorted(SHARE.rglob("*")):
        if p.is_file():
            print(f"  {p.relative_to(SHARE)}  ({p.stat().st_size:,} 字节)")

    print()
    print("--- README.md 开头 40 行（给 AI 助手看的第一屏）---")
    print("\n".join(text.splitlines()[:40]))

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
