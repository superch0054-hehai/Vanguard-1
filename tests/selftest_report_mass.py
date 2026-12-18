#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""活性物质质量的**来源溯源**（2026-10-29）—— 离线断言。

为什么单开一套：质量是比容量的分母（mAh·g⁻¹ = mAh ÷ g），而默认 2 mg 只是
**假设值**。分母错了整条比容量曲线就整体错一个比例，图、表、正文却全都"正常"
—— 正是本项目最贵的那类错（从结果上看不出来）。所以这里钉三件事：

  ① 优先级：`--mass-map` 精确 key > `--mass-mg` 按位置 > 默认 2 mg；
  ② 实际用到的质量**真的进了计算**（不只是上下文里多一句字）；
  ③ 质量表本身坏了要当场 rc=2，绝不静默回退默认 2 mg。

    python selftest_report_mass.py
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

HERE = ROOT
TMP = TMP / "report_mass"
DATA = TMP / "data"
SCAFFOLD = SCAFFOLD_DIR

sys.path.insert(0, str(HERE))
import report_build as RB          # noqa: E402  —— 纯函数要直接单测
import report_pack as RP           # noqa: E402


# ---------------------------------------------------------------------------
# 夹具：两颗合成电芯（明细层，cycleid 从 0 起 —— 比人话圈号小 1）
# ---------------------------------------------------------------------------
def make_fake_data() -> None:
    """★ 测试号写死 263/264：mass-map 的 `通道|测试号` 精确 key 要按真值写，
    否则这条用例会"永远不命中"却照样绿（假绿）。"""
    if TMP.exists():
        shutil.rmtree(TMP)
    for ch, tid, chg, dis in (("27-188-10-1", "263", 0.0010, 0.00090),
                              ("27-188-10-2", "264", 0.0011, 0.00095)):
        d = DATA / "live" / f"channel={ch}" / f"testid={tid}"
        d.mkdir(parents=True)
        rows = ["seqid,stepid,cycleid,steptype,testtime,atime,volt,curr,cap,eng,CPU,dbc"]
        n = 0
        for cyc in range(4):
            # 容量逐圈略降（第 4 圈砍半 —— 模拟"进行中、末圈被截断"，与真机同形）
            scale = 0.4 if cyc == 3 else 1.0 - 0.02 * cyc
            for st, cap0, v0, v1, cur in (("cc", chg * scale, 1.0, 3.3, 1.42e-5),
                                          ("dc", dis * scale, 3.3, 1.0, -1.42e-5)):
                for i in range(6):
                    n += 1
                    rows.append(
                        f"{n},{cyc * 2 + (1 if st == 'cc' else 2)},{cyc},{st},"
                        f"{i * 1000},2026-10-01 00:00:00,{v0 + (v1 - v0) * i / 5:.4f},{cur},"
                        f"{cap0 * i / 5:.6f},{cap0 * i / 5 * 2.5:.6f},34.9,[]")
        (d / "detail.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
        (d / "progress.json").write_text(
            json.dumps({"testid": tid, "rows_collected": n, "total_on_device": n,
                        "updated_at": "2026-10-02T02:00:29"}, ensure_ascii=False),
            encoding="utf-8")


def run_build(extra: list, out: Path) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(APP_DIR / "report_build.py"),
           "--ch-a", "10-1", "--label-a", "STD",
           "--ch-b", "10-2", "--label-b", "1%Q④",
           "--data-dir", str(DATA), "--out", str(out),
           "--scaffold-dir", str(SCAFFOLD)] + list(extra)
    env = dict(os.environ)
    # 子进程的编码不能靠运气：Windows 上它默认走 locale，解码就会乱码
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)


def ctx_of(out: Path) -> dict:
    return json.loads((out / "global_context.json").read_text(encoding="utf-8-sig"))


def per_channel(ctx: dict) -> dict:
    return {e["short"]: e for e in (ctx.get("mass") or {}).get("per_channel") or []}


def s32a_first(ctx_out: Path, label: str) -> float | None:
    """S32A 的 groups[样品]["discharge_sp"] —— 首圈放电**比容量**，
    质量的函数（q_dis ÷ mass_g），用来证明"质量真的进了计算"。"""
    d = json.loads((ctx_out / "block_data" / "S32A.json").read_text(encoding="utf-8-sig"))
    return (d.get("groups", {}).get(label) or {}).get("discharge_sp")


# ---------------------------------------------------------------------------
# Checker（与 selftest_report 同款：PASS/FAIL 逐条打印，rc 由失败数决定）
# ---------------------------------------------------------------------------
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

    def report(self) -> int:
        print()
        if self.failed:
            print(f"通过 {self.passed} 项，失败 {len(self.failed)} 项")
            for f in self.failed:
                print("  失败：" + f)
            return 1
        print(f"通过 {self.passed} 项，失败 0 项")
        return 0


# ---------------------------------------------------------------------------
# ① 质量表解析：坏输入必须抛错（不许静默回退默认 2 mg）
# ---------------------------------------------------------------------------
def test_load_mass_map(c: Checker) -> None:
    print("\n[1] --mass-map 的解析与校验")
    good = TMP / "map_good.json"
    good.write_text(json.dumps({"10-1": 1.8, "27-188-10-2": 2,
                                "10-1|282": 1.75}, ensure_ascii=False), encoding="utf-8")
    m = RB.load_mass_map(str(good))
    c.ok(m == {"10-1": 1.8, "27-188-10-2": 2.0, "10-1|282": 1.75},
         "正常文件 → 四种 key 都读出来、值统一成 float", str(m))
    c.ok(isinstance(m["27-188-10-2"], float), "整数值也被规范成 float（不做整数/浮点两套）")
    c.ok(RB.load_mass_map(None) == {} and RB.load_mass_map("") == {},
         "没给 --mass-map → 空表（不是默认 2 mg 偷偷塞进去）")

    def expect_err(text, path, label):
        try:
            RB.load_mass_map(str(path))
        except RB.MassMapError as e:
            c.ok(True, label + f"（{text}）")
            return str(e)
        except Exception as e:                      # noqa: BLE001
            c.ok(False, label, f"抛了别的异常 {type(e).__name__}: {e}")
            return ""
        c.ok(False, label, "没有抛错 —— 会被静默当成没给质量表")
        return ""

    p = TMP / "map_missing.json"
    if p.exists():
        p.unlink()
    expect_err("文件不存在", p, "文件不存在 → MassMapError")
    bad = TMP / "map_badjson.json"
    bad.write_text("{ 这不是 JSON", encoding="utf-8")
    expect_err("JSON 坏", bad, "JSON 解析不了 → MassMapError")
    arr = TMP / "map_array.json"
    arr.write_text("[1.8, 2.0]", encoding="utf-8")
    expect_err("顶层是数组", arr, "顶层不是对象 → MassMapError")

    cases = {
        "值是字符串": {"10-1": "1.8"},
        "值是布尔": {"10-1": True},
        "值是 0": {"10-1": 0},
        "值是负数": {"10-1": -1.5},
    }
    for i, (name, payload) in enumerate(cases.items()):
        p = TMP / f"map_bad{i}.json"
        p.write_text(json.dumps(payload), encoding="utf-8")
        expect_err(name, p, f"value {name} → MassMapError")
    p = TMP / "map_nan.json"
    p.write_text('{"10-1": NaN}', encoding="utf-8")      # json 模块默认认 NaN
    expect_err("NaN", p, "value 是 NaN → MassMapError")
    p = TMP / "map_emptykey.json"
    p.write_text('{"  ": 1.8}', encoding="utf-8")
    expect_err("空 key", p, "key 去空白后为空 → MassMapError")
    p = TMP / "map_dup.json"
    p.write_text('{" 10-1 ": 1.8, "10-1": 1.9}', encoding="utf-8")
    expect_err("重名", p, "key 去空白后重名 → MassMapError（不许后者悄悄覆盖前者）")


# ---------------------------------------------------------------------------
# ② 查表优先级：全名|testid > 短名|testid > 全名 > 短名
# ---------------------------------------------------------------------------
def test_lookup_priority(c: Checker) -> None:
    print("\n[2] 查表优先级（精确 key 先赢）")
    full = "27-188-10-1"
    m = {full + "|282": 1.75, "10-1|282": 1.7, full: 1.6, "10-1": 1.5}
    c.ok(RB.mass_map_lookup(m, full, 282) == (1.75, full + "|282"),
         "全名|testid 命中时赢过其余三种", str(RB.mass_map_lookup(m, full, 282)))
    c.ok(RB.mass_map_lookup(m, full, 283) == (1.6, full),
         "testid 对不上 → 退到全名（不拿别的测试的质量凑）",
         str(RB.mass_map_lookup(m, full, 283)))
    m2 = {"10-1|282": 1.7, "10-1": 1.5}
    c.ok(RB.mass_map_lookup(m2, full, 282) == (1.7, "10-1|282"),
         "短名|testid 也能命中全名通道", str(RB.mass_map_lookup(m2, full, 282)))
    c.ok(RB.mass_map_lookup({"10-1": 1.5}, full, 282) == (1.5, "10-1"),
         "只给短名 → 短名兜底")
    c.ok(RB.mass_map_lookup({full: 1.6}, full, None) == (1.6, full),
         "只给全名 → 全名兜底")
    c.ok(RB.mass_map_lookup({"10-2": 2}, full, 282) == (None, None),
         "别的通道的 key 不会串到这颗上", str(RB.mass_map_lookup({"10-2": 2}, full, 282)))
    c.ok(RB.mass_map_lookup({}, full, 282) == (None, None), "空表 → 没命中")


def test_resolve_priority(c: Checker) -> None:
    print("\n[3] 取值优先级：map 精确 key > --mass-mg > 默认 2 mg")
    full = "27-188-10-1"
    c.ok(RB.resolve_channel_mass({"10-1|282": 1.7}, full, 282, 2.0, True)
         == (1.7, "map", "10-1|282"), "map 命中 → 用 map（哪怕 --mass-mg 也给了）")
    c.ok(RB.resolve_channel_mass({}, full, 282, 1.5, True) == (1.5, "cli", None),
         "没命中 + 给了 --mass-mg → cli")
    c.ok(RB.resolve_channel_mass({}, full, 282, 2.0, False) == (2.0, "default-2mg", None),
         "没命中 + 没给 --mass-mg → default-2mg")
    c.ok(RB.resolve_channel_mass({"10-1|999": 1.7}, full, 282, 2.0, False)
         == (2.0, "default-2mg", None),
         "★ 测试号不同的 map key 不算命中（换了测试不沿用上一轮载量）")


# ---------------------------------------------------------------------------
# ③ build_global_context 的四个新字段（旧调用必须还能用）
# ---------------------------------------------------------------------------
def test_context_fields(c: Checker) -> None:
    print("\n[4] build_global_context 的质量溯源字段")
    labels = {"27-188-10-1": "STD", "27-188-10-2": "1% PBSF"}
    cells = {"27-188-10-1": {"cycle_range": [1, 4]},
             "27-188-10-2": {"cycle_range": [1, 4]}}

    d = RP.build_global_context(labels, cells, 2.0, "2026-10-29 10:00",
                                mass_source=RP.MASS_SOURCE_DEFAULT)["mass"]
    c.ok(d["mass_source"] == "default-2mg", "默认来源标成 default-2mg", str(d))
    c.ok(d["mass_assumed"] is True, "★ 默认来源 → mass_assumed 为 True")
    c.ok(d["mass_mg"] == 2.0, "mass_mg 仍是传进去的那个数（数值没动）", str(d.get("mass_mg")))
    c.ok("未提供" in d["mass_note"] and "2 mg" in d["mass_note"],
         "★ mass_note 写明「未提供 + 2 mg」（不能只写一个 2）", d["mass_note"])

    d = RP.build_global_context(labels, cells, 1.5, "t",
                                mass_source=RP.MASS_SOURCE_CLI)["mass"]
    c.ok(d["mass_source"] == "cli" and d["mass_assumed"] is False,
         "--mass-mg 给的 → cli / assumed False", str(d))
    c.ok("命令行" in d["mass_note"], "cli 的 note 指向命令行", d["mass_note"])

    d = RP.build_global_context(labels, cells, 1.7, "t",
                                mass_source=RP.MASS_SOURCE_MAP)["mass"]
    c.ok(d["mass_source"] == "map" and d["mass_assumed"] is False,
         "质量表给的 → map / assumed False", str(d))
    c.ok("--mass-map" in d["mass_note"], "map 的 note 指向 --mass-map", d["mass_note"])

    d = RP.build_global_context(labels, cells, 2.0, "t")["mass"]
    c.ok(d["mass_source"] == "unknown" and d["mass_assumed"] is False,
         "★ 老调用（不传来源）仍能用 → unknown / assumed False", str(d))
    c.ok("来源未标注" in d["mass_note"], "unknown 的 note 如实写「来源未标注」", d["mass_note"])

    ctx = RP.build_global_context(labels, cells, 2.0, "t",
                                  mass_source=RP.MASS_SOURCE_MAP,
                                  mass_notes=["通道 10-1（测试 263）：1.7 mg"])
    c.ok(ctx["mass"]["mass_notes"] == ["通道 10-1（测试 263）：1.7 mg"],
         "mass_notes 原样落进契约（逐通道说明不丢）", str(ctx["mass"].get("mass_notes")))
    c.ok(ctx["mass"]["note"] == "暂定值（2026-10-01 用户给定），待测试记录确认",
         "★ 老字段 mass.note 原样保留（没改名、没改值）", ctx["mass"]["note"])
    c.ok(abs(ctx["statistics"]["nominal_mah"] - 300.0 * 2.0 / 1000.0) < 1e-12,
         "statistics.nominal_mah 仍按 mass_mg 算（口径没动）",
         str(ctx["statistics"]["nominal_mah"]))
    try:
        RP.build_global_context(labels, cells, 2.0, "t")
        c.ok(True, "老的四位置参数调用不抛错（向后兼容）")
    except TypeError as e:
        c.ok(False, "老的四位置参数调用不抛错（向后兼容）", str(e))


# ---------------------------------------------------------------------------
# ④ 端到端：report_build 真的把质量用到计算里，并把来源写进契约
# ---------------------------------------------------------------------------
def test_end_to_end(c: Checker) -> None:
    print("\n[5] 端到端：report_build 的实际取值与落盘")

    # ---- A：完全不传 --mass-mg → 默认 2 mg（假设值），且大声写出来 ----
    out_a = TMP / "out_default"
    a = run_build([], out_a)
    c.ok(a.returncode == 0, "不传 --mass-mg 能正常出包", (a.stderr or "")[-400:])
    if a.returncode == 0:
        ctx = ctx_of(out_a)
        m = ctx["mass"]
        c.ok(m["mass_mg"] == 2.0 and m["mass_source"] == "default-2mg",
             "★ 默认来源 → mass_mg=2 / mass_source=default-2mg", str(m))
        c.ok(m["mass_assumed"] is True, "★ 默认来源 → mass_assumed True")
        c.ok("未提供" in m["mass_note"] and "2 mg" in m["mass_note"],
             "mass_note 写明未提供真实质量", m["mass_note"])
        pc = per_channel(ctx)
        c.ok(set(pc) == {"10-1", "10-2"} and all(e["source"] == "default-2mg"
                                                for e in pc.values()),
             "per_channel 逐通道都记 default-2mg", str(pc))
        c.ok("默认 2 mg（未提供真实质量）" in (a.stdout + a.stderr),
             "★ 日志里写明「默认 2 mg（未提供真实质量）」，不只写 2",
             (a.stdout or "")[-300:])
        sp2_a = s32a_first(out_a, "STD")
        c.ok(isinstance(sp2_a, (int, float)), "S32A 首圈放电比容量有值（基准）", str(sp2_a))

    # ---- B：--mass-mg 1.5 → cli，且比容量按 1.5 mg 真的重算了 ----
    out_b = TMP / "out_cli"
    b = run_build(["--mass-mg", "1.5"], out_b)
    c.ok(b.returncode == 0, "--mass-mg 1.5 能正常出包", (b.stderr or "")[-400:])
    if b.returncode == 0 and a.returncode == 0:
        ctx = ctx_of(out_b)
        m = ctx["mass"]
        c.ok(m["mass_mg"] == 1.5 and m["mass_source"] == "cli",
             "★ --mass-mg 1.5 → mass_mg=1.5 / mass_source=cli", str(m))
        c.ok(m["mass_assumed"] is False, "cli 来源 → mass_assumed False")
        sp = s32a_first(out_b, "STD")
        ratio = (sp / sp2_a) if (sp and sp2_a) else 0
        # q 不变、分母 2 → 1.5：比容量应变成 2/1.5 倍（只改上下文里的字不会变这个数）
        c.ok(abs(ratio - 2.0 / 1.5) < 1e-3,
             "★ 比容量按 1.5 mg 真的重算了（比值 2/1.5）",
             f"sp={sp} sp2={sp2_a} ratio={ratio:.4f}")

    # ---- B2：--mass-mg 2,1.8（两个值按位置）→ 老行为不变 ----
    out_b2 = TMP / "out_cli_two"
    b2 = run_build(["--mass-mg", "2,1.8"], out_b2)
    c.ok(b2.returncode == 0, "--mass-mg 2,1.8（两个值）能正常出包", (b2.stderr or "")[-400:])
    if b2.returncode == 0:
        pc = per_channel(ctx_of(out_b2))
        c.ok(pc["10-1"]["mass_mg"] == 2.0 and pc["10-1"]["source"] == "cli",
             "★ 第 1 个值给第一颗（2 mg / cli）", str(pc.get("10-1")))
        c.ok(pc["10-2"]["mass_mg"] == 1.8 and pc["10-2"]["source"] == "cli",
             "★ 第 2 个值给第二颗（1.8 mg / cli）—— 老的按位置行为没变",
             str(pc.get("10-2")))

    # ---- C：质量表（--mass-mg 也给了）→ 表里精确 key 赢，且真进计算 ----
    map1 = TMP / "map_priority.json"
    map1.write_text(json.dumps({"10-1|263": 1.7, "10-1": 1.5,
                                "27-188-10-2|264": 1.9, "27-188-10-2": 1.8},
                               ensure_ascii=False), encoding="utf-8")
    out_c = TMP / "out_map"
    cv = run_build(["--mass-mg", "2", "--mass-map", str(map1)], out_c)
    c.ok(cv.returncode == 0, "带 --mass-map 能正常出包", (cv.stderr or "")[-400:])
    if cv.returncode == 0 and a.returncode == 0:
        ctx = ctx_of(out_c)
        pc = per_channel(ctx)
        c.ok(pc["10-1"]["mass_mg"] == 1.7 and pc["10-1"]["source"] == "map"
             and pc["10-1"]["map_key"] == "10-1|263",
             "★ 10-1 用「短名|testid」精确 key = 1.7（赢过 10-1 与 --mass-mg 2）",
             str(pc.get("10-1")))
        c.ok(pc["10-2"]["mass_mg"] == 1.9 and pc["10-2"]["map_key"] == "27-188-10-2|264",
             "★ 10-2 用「全名|testid」精确 key = 1.9（赢过全名 1.8）",
             str(pc.get("10-2")))
        c.ok(ctx["mass"]["mass_mg"] == 1.7 and ctx["mass"]["mass_source"] == "map",
             "契约的单值 mass_mg 取第一颗实际用的质量（1.7 / map）", str(ctx["mass"]))
        c.ok("--mass-map 键 10-1|263" in (cv.stdout + cv.stderr),
             "日志里写明命中哪个 map key", (cv.stdout or "")[-300:])
        sp_c = s32a_first(out_c, "STD")
        ratio = (sp_c / sp2_a) if (sp_c and sp2_a) else 0
        c.ok(abs(ratio - 2.0 / 1.7) < 1e-3,
             "★ 比容量按 1.7 mg 真的重算了（比值 2/1.7）",
             f"sp={sp_c} sp2={sp2_a} ratio={ratio:.4f}")
        sp2_c = s32a_first(out_c, "1%Q④")
        sp2_a2 = s32a_first(out_a, "1%Q④")
        ratio2 = (sp2_c / sp2_a2) if (sp2_c and sp2_a2) else 0
        c.ok(abs(ratio2 - 2.0 / 1.9) < 1e-3,
             "★ 第二颗按自己的 1.9 mg 算（逐通道质量互不串）",
             f"sp={sp2_c} sp={sp2_a2} ratio={ratio2:.4f}")
        svg = (out_c / "图" / "对比_长循环_STD_vs_1%Q④.svg").read_text(encoding="utf-8")
        c.ok("1.7 mg" in svg and "1.9 mg" in svg,
             "★ 图注写的是每颗**实际用的**质量（不是命令行里那个 2）")

    # ---- D：只给一部分通道 + 一个谁都不命中的 key → 不报错，但日志要列出来 ----
    map2 = TMP / "map_partial.json"
    map2.write_text(json.dumps({"27-188-10-2": 1.9, "10-9": 1.8},
                               ensure_ascii=False), encoding="utf-8")
    out_d = TMP / "out_partial"
    d = run_build(["--mass-map", str(map2)], out_d)
    c.ok(d.returncode == 0, "★ 质量表只命中一部分通道 → 不报错（rc=0）",
         (d.stderr or "")[-400:])
    if d.returncode == 0:
        ctx = ctx_of(out_d)
        pc = per_channel(ctx)
        c.ok(pc["10-2"]["mass_mg"] == 1.9 and pc["10-2"]["source"] == "map",
             "命中的通道用 map（10-2 = 1.9，仅全名 key）", str(pc.get("10-2")))
        c.ok(pc["10-1"]["mass_mg"] == 2.0 and pc["10-1"]["source"] == "default-2mg",
             "未命中的通道退回默认（10-1 = 2 / default-2mg）", str(pc.get("10-1")))
        c.ok("10-1" in d.stdout and "未在 --mass-map 中命中" in d.stdout,
             "★ 日志列出未命中的通道", (d.stdout or "")[-300:])
        c.ok("10-9" in d.stdout and "没有任何通道命中" in d.stdout,
             "★ 日志也列出质量表里没人用的 key（防止 key 写错却没人发现）",
             (d.stdout or "")[-300:])


# ---------------------------------------------------------------------------
# ⑤ 质量表文件坏了 → 当场 rc=2（不是 traceback、更不是静默回退）
# ---------------------------------------------------------------------------
def test_bad_map_rc(c: Checker) -> None:
    print("\n[6] 质量表文件坏了 → rc=2")
    empty_out = TMP / "out_bad"

    missing = TMP / "no_such_map.json"
    if missing.exists():
        missing.unlink()
    r = run_build(["--mass-map", str(missing)], empty_out)
    c.ok(r.returncode == 2, "文件不存在 → rc=2", f"rc={r.returncode} {r.stderr[-200:]}")
    c.ok("不存在" in r.stderr, "文件不存在时 stderr 说清原因", r.stderr[-200:])

    bad = TMP / "bad.json"
    bad.write_text("{ 坏 JSON", encoding="utf-8")
    r = run_build(["--mass-map", str(bad)], empty_out)
    c.ok(r.returncode == 2, "JSON 坏 → rc=2", f"rc={r.returncode} {r.stderr[-200:]}")

    badv = TMP / "bad_value.json"
    badv.write_text(json.dumps({"10-1": "1.8"}), encoding="utf-8")
    r = run_build(["--mass-map", str(badv)], empty_out)
    c.ok(r.returncode == 2, "值是字符串 → rc=2（不许当成 1.8 或回退默认）",
         f"rc={r.returncode} {r.stderr[-200:]}")
    c.ok(not (empty_out / "global_context.json").exists(),
         "★ 质量表坏了时**一个任务包都不该生成**（不许带着错分母出半份报告）", str(empty_out))

    r = run_build(["--mass-mg", "两毫克"], empty_out)
    c.ok(r.returncode == 2, "--mass-mg 不是数字 → rc=2（不再抛 traceback）",
         f"rc={r.returncode} {r.stderr[-200:]}")


def test_help(c: Checker) -> None:
    """--help 必须能跑：argparse 的 help 文本里一个裸 `%` 就会让整段 --help 抛异常
    （本项目实际踩过：`1 wt%` 写成 `1 wt%%` 才安全），而没人会天天点 --help。"""
    print("\n[7] --help 可用")
    r = subprocess.run([sys.executable, str(APP_DIR / "report_build.py"), "--help"], cwd=str(HERE),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    c.ok(r.returncode == 0, "--help 正常退出（rc=0）", (r.stderr or "")[-300:])
    c.ok("--mass-map" in (r.stdout or ""), "--help 里列出 --mass-map",
         (r.stdout or "")[-200:])
    c.ok("默认 2 mg" in (r.stdout or ""), "--help 里写明默认 2 mg")


def main() -> int:
    c = Checker()
    print("=" * 66)
    print("活性物质质量的来源溯源（--mass-map / 默认 2 mg 假设值）")
    print("=" * 66)
    make_fake_data()
    test_load_mass_map(c)
    test_lookup_priority(c)
    test_resolve_priority(c)
    test_context_fields(c)
    test_end_to_end(c)
    test_bad_map_rc(c)
    test_help(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
