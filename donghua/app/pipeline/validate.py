# -*- coding: utf-8 -*-
"""L 块 8 条校验规则。"""
import re

BANNED = ["显著", "证明", "表明", "最优", "完美", "大幅", "完全"]
MECH = ("可能", "推测", "提示", "倾向")
N1 = ("趋势", "波动范围", "复测", "可能", "不确定")
META = ("输入", "数据包", "提示词", "JSON", "作为 AI", "作为AI")

# 允许出现的数字形态：表/图号、1 wt%、n=1、公式里的 ^1/2
ALLOW = [
    r"表\s*\d+", r"图\s*\d+", r"1\s*wt%", r"n\s*=\s*\d+",
    r"\^1/2", r"I_p", r"10\^?[⁵5]", r"2\.69",
]

LENGTH = {
    "L11": (70, 160), "L12": (100, 200), "L31": (50, 130), "L31B": (60, 130),
    "L32": (60, 130), "L33": (60, 140), "L34": (60, 140), "L35": (60, 140),
    "L36": (50, 110), "L42A": (40, 100), "L42B": (40, 100), "L42C": (40, 100),
    "L43A": (25, 80), "L43B": (25, 80), "L43C": (25, 80), "L43D": (25, 80),
    "L51": (50, 110), "L52": (50, 120),
}
N1_BLOCKS = {"L31B", "L32", "L33", "L36", "L51"}
MECH_BLOCKS = {"L42A", "L42B", "L42C"}


def validate(block_id, text, inp):
    errs = []
    if not text or not text.strip():
        return ["空文本"]
    t = text.strip()

    # 1 数值
    s = t
    for pat in ALLOW:
        s = re.sub(pat, "", s)
    if re.search(r"\d", s):
        errs.append("rule1 出现测试数值")

    # 2 禁用词
    for w in BANNED:
        if w in t:
            errs.append(f"rule2 禁用词：{w}")

    # 3 机制措辞
    if block_id in MECH_BLOCKS and not any(w in t for w in MECH):
        errs.append("rule3 机制段缺“可能/推测/提示”")

    # 4 n 感知
    n_cv = inp.get("n_cv", 3)
    n_eis = inp.get("n_eis", 3)
    if block_id in N1_BLOCKS and (n_cv < 3 or n_eis < 3):
        if not any(w in t for w in N1):
            errs.append("rule4 n<3 缺“趋势/波动范围/复测/可能”")

    # 5 长度
    lo, hi = LENGTH.get(block_id, (0, 10000))
    if not (lo <= len(t) <= hi):
        errs.append(f"rule5 长度 {len(t)} 不在 {lo}~{hi}")

    # 6 图表引用
    for m in re.finditer(r"表\s*(\d+)", t):
        if not (1 <= int(m.group(1)) <= 8):
            errs.append(f"rule6 表号不存在：表 {m.group(1)}")
    for m in re.finditer(r"图\s*(\d+)", t):
        if not (1 <= int(m.group(1)) <= 4):
            errs.append(f"rule6 图号不存在：图 {m.group(1)}")

    # 7 指令泄漏
    for w in META:
        if w in t:
            errs.append(f"rule7 指令泄漏：{w}")

    # 8 方向一致（仅当输入显式给 direction）
    direction = inp.get("direction")
    if direction == "down":
        if ("升高" in t or "增大" in t) and not ("降低" in t or "减小" in t):
            errs.append("rule8 方向与输入相反")
    elif direction == "up":
        if ("降低" in t or "减小" in t) and not ("升高" in t or "增大" in t):
            errs.append("rule8 方向与输入相反")

    return errs
