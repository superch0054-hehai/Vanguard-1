# -*- coding: utf-8 -*-
"""四方一致性检查：结构化模板 / 提示词规格 / 运行手册 / 渲染外壳。

用法：python check_consistency.py
退出码 0 = 一致；1 = 有缺失。
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

TEMPLATE = os.path.join(HERE, "测试数据分析报告通用结构化模板_东华版.md")
SPEC = os.path.join(HERE, "电池测试数据分析Agent提示词体系_东华版.md")
MANUAL = os.path.join(HERE, "本地小模型适配版_东华版.md")
SHELL = os.path.join(HERE, "报告渲染模板.html")


def read(p):
    return open(p, encoding="utf-8").read()


def main():
    tpl = read(TEMPLATE)
    spec = read(SPEC)
    man = read(MANUAL)
    shell = read(SHELL)

    shell_blocks = set(re.findall(r"<!--BLOCK:([A-Z0-9]+)-->", shell))
    shell_figs = sorted(set(re.findall(r"<!--FIGURE:([0-9]+)-->", shell)))
    shell_tabs = sorted(set(re.findall(r"<!--TABLE:([A-Z0-9]+)-->", shell)))

    tpl_blocks = set(re.findall(r"\| `([LP][A-Z0-9]+)` \|", tpl))
    spec_l = set(re.findall(r"### (L[0-9A-Z]+) ·", spec))
    man_l = set(re.findall(r"\| `(L[0-9A-Z]+)` \|", man))

    print("shell blocks:", len(shell_blocks), "| template blocks:", len(tpl_blocks))
    print("shell figures:", shell_figs, "| shell tables:", shell_tabs)
    print("spec L blocks:", len(spec_l), "| manual L blocks:", len(man_l))

    ok = True

    missing_tpl = sorted(shell_blocks - tpl_blocks)
    if missing_tpl:
        ok = False
        print("FAIL 外壳有、模板清单没有:", missing_tpl)

    extra_tpl = sorted(tpl_blocks - shell_blocks)
    if extra_tpl:
        ok = False
        print("FAIL 模板清单有、外壳没有:", extra_tpl)

    tpl_l = {b for b in tpl_blocks if b.startswith("L")}
    if tpl_l != spec_l:
        ok = False
        print("FAIL 模板 L 块与规格 L 块不一致")
        print("  模板有、规格没有:", sorted(tpl_l - spec_l))
        print("  规格有、模板没有:", sorted(spec_l - tpl_l))
    if tpl_l != man_l:
        ok = False
        print("FAIL 模板 L 块与运行手册 L 块不一致")
        print("  模板有、手册没有:", sorted(tpl_l - man_l))
        print("  手册有、模板没有:", sorted(man_l - tpl_l))

    expected_figs = {"1", "2", "3", "4"}
    if set(shell_figs) != expected_figs:
        ok = False
        print("FAIL 图号不完整:", shell_figs)

    expected_tabs = {"1", "2", "3", "4", "5", "6", "7", "8", "A1"}
    if set(shell_tabs) != expected_tabs:
        ok = False
        print("FAIL 表号不完整:", shell_tabs)
    if not ok:
        sys.exit(1)
    print("OK：四方一致（37 块、4 图、9 表）")


if __name__ == "__main__":
    main()
