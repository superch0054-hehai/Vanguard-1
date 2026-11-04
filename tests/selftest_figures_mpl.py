#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""figures_mpl.py（报告图 matplotlib 渲染层）的自检。

为什么单独一套：`selftest_figures.py` 的 229 条断言大量绑在**手写 SVG 的内部结构**
（`<text x=... y=49xx>`、图例 rect 的 fill 等）。换渲染层后那些断言不再是
"测语义"，而是在测旧实现的排版细节。这里改成测**语义**：
颜色、标签、刻度、图例顺序、峰位文字、图注、确定性、引擎开关。

    python3 selftest_figures_mpl.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import warnings
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402
from xml.etree import ElementTree as ET

HERE = ROOT
sys.path.insert(0, str(HERE))

import figures as F
import figures_mpl

BAR = "=" * 66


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
            print("  失败：" + f)
        return 1 if self.failed else 0


def _cs(n: int = 20, base: float = 250.0, bad: bool = False) -> list[dict]:
    if bad:
        return [dict(cycle=i, dis_sp=1e6, chg_sp=1e6, ce=1e6)
                for i in range(1, n + 1)]
    return [dict(cycle=i, dis_sp=base - i * 0.1, chg_sp=base + 5 - i * 0.1,
                 ce=99.5, chg=1.0, dis=0.9, chg_eng=2.0, dis_eng=1.8)
            for i in range(1, n + 1)]


def _run(code: str, **env_extra) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(APP_DIR)
    env.update({k: str(v) for k, v in env_extra.items()})
    return subprocess.run([sys.executable, "-c", code], cwd=str(HERE),
                          env=env, capture_output=True, text=True, timeout=90)


def test_install(c: Checker) -> None:
    print(BAR)
    print("① install：报告链路启动即装 matplotlib 渲染层")
    print(BAR)
    c.ok(not figures_mpl.is_installed(),
         "初始状态：figures.ChartSpec 还是基类（没被 install）")
    figures_mpl.install()
    c.ok(figures_mpl.is_installed(),
         "install() 后 figures.ChartSpec 是 MplCycleChart")
    figures_mpl.install()   # 幂等
    c.ok(figures_mpl.is_installed(), "install() 可重复调用（幂等）")

    r = _run("import report_build, figures; "
             "print(figures.ChartSpec.__name__)")
    c.ok(r.returncode == 0 and r.stdout.strip() == "MplCycleChart",
         "★ report_build 导入时就装好渲染层（调用方不用手动 install）",
         r.stdout.strip() + " " + r.stderr[-200:])


def test_long_chart(c: Checker) -> None:
    print()
    print(BAR)
    print("② 长循环：颜色 / 标签 / 图注 / 说明 / 刻度 / 空样品图例")
    print(BAR)
    fig = F.chart_long_cycle("t", [{"label": "实验样", "cs": _cs()},
                                   {"label": "对比样", "cs": _cs(base=240)}],
                             mass_g=0.002)
    fig.set_caption(["活性物质质量：2 mg（默认假设）"])
    fig.set_notes(["⚠ 测试说明"])
    fig.set_xticks([1, 10, 50, 100, 200, 300], span=True)
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        svg = fig.svg()
    c.ok(svg.startswith("<svg"), "输出是完整 SVG")
    try:
        ET.fromstring(svg)
        c.ok(True, "SVG 可被 XML 解析")
    except ET.ParseError as e:
        c.ok(False, "SVG 可被 XML 解析", str(e))
    c.ok(F.EXP_COLOR in svg and F.CTL_COLOR in svg,
         "两种角色色都在（实验样红 / 对比样蓝）")
    c.ok("实验样 放电" in svg and "对比样 放电" in svg,
         "两个样品的图例标签都在")
    c.ok("放电比容量" in svg and "库仑效率" in svg,
         "左右轴标题都在（比容量 / 库仑效率）")
    c.ok("活性物质质量" in svg, "图注跟着图走")
    c.ok("⚠" in svg and F.C_WARN in svg, "警告说明用警告色")
    c.ok(all(f">{t}</text>" in svg for t in ("1", "10", "50", "100", "200", "300")),
         "固定刻度 1/10/50/100/200/300 都在")
    c.ok(not any("Glyph" in str(x.message) for x in w),
         "没有缺字警告（⁻¹ 走 mathtext，不出方框）",
         "; ".join(str(x.message) for x in w))

    # 整条系列被异常点过滤掉时，图例仍要留它 —— 否则"某颗样品一个点都没画"
    # 在图上完全消失，只剩标题里写着它（旧 SVG 引擎就是这个行为）。
    fig2 = F.chart_long_cycle("t", [{"label": "实验样", "cs": _cs()},
                                    {"label": "对比样", "cs": _cs(bad=True)}],
                              mass_g=0.002)
    svg2 = fig2.svg()
    c.ok(F.CTL_COLOR in svg2 and "对比样 放电" in svg2,
         "★ 全被过滤的样品仍保留图例项（不是静默消失）")


def test_dqdv(c: Checker) -> None:
    print()
    print(BAR)
    print("③ dQ/dV：圈号 / 颜色阶 / 峰位 / 图例顺序")
    print(BAR)
    cycles = (1, 10, 50, 100, 200, 300)
    dm = {c: {"chg": [(0.1, 1.0), (0.2, 5.0), (0.3, 1.0)],
              "dis": [(0.1, -1.0), (0.2, -5.0), (0.3, -1.0)]}
          for c in cycles}
    fig = F.chart_dqdv_sample("t", {"label": "实验样", "dqdv_multi": dm}, idx=0)
    fig.set_caption(["符号口径：还原（嵌入/放电）为正峰"])
    svg = fig.svg()
    c.ok(svg.startswith("<svg"), "输出是完整 SVG")
    c.ok(all(f"第 {c} 圈" in svg for c in cycles), "六个圈号都在图例里")
    c.ok(F.EXP_RAMP[0] in svg and F.EXP_RAMP[-1] in svg,
         "实验样用红系渐变色阶（浅→深都在）")
    c.ok("0.20 V" in svg, "★ 第 1 圈主峰电压标在图上")
    pos = [svg.find(f"第 {c} 圈") for c in cycles]
    c.ok(pos == sorted(pos), "★ 图例按圈号升序（不是按列填充的错位顺序）", str(pos))
    c.ok("符号口径" in svg, "口径说明跟着图走")


def test_deterministic(c: Checker) -> None:
    print()
    print(BAR)
    print("④ 确定性：同一份数据两次出图逐字节一致")
    print(BAR)
    fig = F.chart_long_cycle("t", [{"label": "A", "cs": _cs()}], mass_g=0.002)
    s1, s2 = fig.svg(), fig.svg()
    c.ok(s1 == s2, "两次 svg() 逐字节相同")
    c.ok(len(s1) > 5000, "图不是空架子", str(len(s1)))


def test_smoke(c: Checker) -> None:
    """六张图都能出合法 SVG；转义与退化输入不崩。"""
    print()
    print(BAR)
    print("⑤ 六张图 smoke / XML 转义 / 退化输入")
    print(BAR)
    cs = _cs()
    cs1 = _cs(n=1)
    curves = {"charge": [(0.1, 2.5), (0.2, 3.0)],
              "discharge": [(0.1, 3.0), (0.2, 2.5)], "ice": 90.0}
    dq = [(0.1, 1.0), (0.2, 5.0), (0.3, 1.0)]
    dm = {1: {"chg": dq, "dis": [(v, -q) for v, q in dq]},
          10: {"chg": dq, "dis": [(v, -q) for v, q in dq]}}
    charts = {
        "长循环": F.chart_long_cycle("t", [{"label": "A", "cs": cs}],
                                    mass_g=0.002),
        "倍率": F.chart_rate("t", [{"label": "A", "cs": cs,
                                    "rates": [{"cycle": 1, "label": "0.2"},
                                              {"cycle": 2, "label": "0.2"}]}],
                             mass_g=0.002),
        "首效VQ": F.chart_vq("t", [{"label": "A", "curves": curves}]),
        "平均电压": F.chart_avgv("t", [{"label": "A", "cs": cs}]),
        "dQdV": F.chart_dqdv("t", [{"label": "A", "curves": {1: dq}}]),
        "dQdV逐圈": F.chart_dqdv_sample("t", {"label": "A", "dqdv_multi": dm}),
    }
    for name, fig in charts.items():
        svg = fig.svg()
        try:
            ET.fromstring(svg)
            ok = len(svg) > 1000
        except ET.ParseError:
            ok = False
        c.ok(ok, f"{name}：合法 SVG 且非空", str(len(svg)))

    # 特殊字符必须转义，不能把 SVG 变成非法 XML
    fig = F.chart_long_cycle("含 <b> & 符号", [{"label": "A", "cs": cs}],
                             mass_g=0.002)
    fig.set_notes(["<script>alert(1)</script>"])
    svg = fig.svg()
    c.ok("alert(1)" in svg and "<script>" not in svg,
         "★ 说明里的 <script> 被转义，不执行")
    try:
        ET.fromstring(svg)
        c.ok(True, "带特殊字符的输出仍是合法 XML")
    except ET.ParseError as e:
        c.ok(False, "带特殊字符的输出仍是合法 XML", str(e))

    for name, fig in (
        ("空样品集", F.chart_long_cycle("空", [])),
        ("V-Q 空曲线", F.chart_vq("空", [{"label": "A", "curves": {}}])),
        ("dQ/dV 空曲线", F.chart_dqdv("空", [{"label": "A", "curves": {}}])),
        ("只有 1 圈", F.chart_long_cycle("t", [{"label": "A", "cs": cs1}])),
    ):
        try:
            svg = fig.svg()
            ET.fromstring(svg)
            c.ok(True, f"{name}：不崩、仍是合法 SVG")
        except Exception as e:  # noqa: BLE001
            c.ok(False, f"{name}：不崩、仍是合法 SVG", f"{type(e).__name__}: {e}")


def main() -> int:
    c = Checker()
    test_install(c)
    test_long_chart(c)
    test_dqdv(c)
    test_deterministic(c)
    test_smoke(c)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
