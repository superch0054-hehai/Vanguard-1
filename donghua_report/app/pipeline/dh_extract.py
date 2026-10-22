# -*- coding: utf-8 -*-
"""东华 DH7006B 数据抽取（CV / EIS / LSV）

数据来源有两个通道，互相独立：
  1) 软件导出的 txt（含参数头，数值带 SI 词头，如 -205.07nA）
  2) 仪器私有 .dat（142 字节/2 点记录；EIS 为 584 字节/2 点分页）
.dat 解码复用仓库 box/parse_dat.py，并用 txt 做过逐点对账（E 偏差中位数 0.03 mV）。

本模块只读取原始文件，不写回、不改动任何源数据。
"""
import os
import re
import sys
import math
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
# 工作台副本自带 parse_dat.py / parse_dh_txt.py；只有本地缺失时才回退到盒子或仓库。
BOX = HERE
try:
    import parse_dat as P              # noqa: E402  .dat 解码器
    import parse_dh_txt as TXT         # noqa: E402  txt 解析器
except ImportError:
    CANDIDATES = [
        os.environ.get("DH_BOX_DIR"),
        os.path.abspath(os.path.join(HERE, "..", "..", "..", "通讯协议", "box")),
    ]
    for cand in CANDIDATES:
        if cand and os.path.isdir(cand):
            sys.path.insert(0, cand)
            BOX = cand
            break
    import parse_dat as P              # noqa: E402
    import parse_dh_txt as TXT         # noqa: E402

ROOT = os.environ.get("DH_DATA_ROOT") or HERE


def set_root(path):
    """数据集根目录：.dat 的绝对路径都按它解析。"""
    global ROOT
    ROOT = os.path.abspath(path)
    return ROOT
SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6, "": 1.0}


def si_value(text):
    """'−205.07nA' / '1.871V' / '10mA' → 数值（SI 词头已展开）"""
    m = re.match(r"^\s*(-?[\d.]+(?:[eE][+-]?\d+)?)\s*([a-zA-ZμΩ]*)\s*$", text or "")
    if not m:
        return np.nan
    v = float(m.group(1))
    unit = m.group(2)
    return v * SI.get(unit[0] if unit else "", 1.0)


# ---------------------------------------------------------------- txt
def parse_txt(path):
    """复用 box/parse_dh_txt.py；返回 [{name, header, columns, rows(ndarray)}]"""
    segs, _enc = TXT.parse_file(TXT.Path(path))
    out = []
    for s in segs:
        rows = np.array(s["rows"], dtype=float) if s["rows"] else np.empty((0, len(s["columns"])))
        out.append({"name": f"Segment{s['index']}({s['method']})",
                    "header": s["params"], "columns": s["columns"], "rows": rows})
    return out


def txt_cv_cycles(path):
    """CV txt → 每个扫描速率一条代表曲线（取该速率最后一圈完整循环）

    返回 {rate_mV_s: {"E_up","I_up","E_dn","I_dn"}}（E 单位 V，I 单位 A）
    """
    segs = parse_txt(path)
    rates = []
    for s in segs:
        r = s["header"].get("扫描速率(V/s)")
        rates.append(si_value(r) * 1000 if r else np.nan)  # mV/s
    out = {}
    # 每个 CV 段单独拆上下支（E 单调下降 / 上升）
    for s, rate in zip(segs, rates):
        if not np.isfinite(rate) or rate <= 0 or len(s["rows"]) < 50:
            continue
        down, up = split_branches(s["rows"])
        cand = {"rate": rate, "down": down, "up": up}
        out.setdefault(rate, []).append(cand)
    # 组内拼出完整循环：一个 down + 紧随的 up
    cycles = {}
    for rate, items in out.items():
        best = None
        for it in items:
            for d in it["down"]:
                if len(d) < 100:
                    continue
                for u in it["up"]:
                    if len(u) >= 100 and abs(u[0, 1] - d[-1, 1]) < 0.15 and u[-1, 1] > d[0, 1]:
                        cand = (d, u)
                        best = cand
        if best:
            d, u = best
            # 以 up 为准保证作图连续：down 反向 + up
            cycles[rate] = {
                "E": np.concatenate([d[::-1, 1], u[:, 1]]),
                "I": np.concatenate([d[::-1, 2], u[:, 2]]),
            }
    return cycles


def split_branches(rows):
    """按 E 的单调方向切分扫描支（rows: t, E, I）"""
    E = rows[:, 1]
    # 三点滑动判定方向变化
    n = len(E)
    d = np.sign(np.diff(E))
    d[d == 0] = 1
    turns = np.where(np.diff(d) != 0)[0] + 1
    idx = [0] + list(turns) + [n - 1]
    down, up = [], []
    for a, b in zip(idx[:-1], idx[1:]):
        if b - a < 20:
            continue
        seg = rows[a:b + 1]
        slope = np.median(np.diff(seg[:, 1]))
        (down if slope < 0 else up).append(seg)
    return down, up


# ---------------------------------------------------------------- dat
def dat_rows(path):
    """按文件顺序返回 .dat 的所有记录行 [t, E_mV, I_mA, IRand, Ewe]

    使用 parse_dat 的链式扫描（跨块重同步），再按偏移排序保证时间顺序。
    """
    buf = open(path, "rb").read()
    chains = P.scan_lsv(buf)
    recs = []
    for off, lst in chains:
        for r in lst:
            recs.append((off, r))
    recs.sort(key=lambda x: x[0])
    rows = []
    for _, r in recs:
        rows.append([r[0], r[1], r[2], r[3], r[4]])
        rows.append([r[5], r[6], r[7], r[8], r[9]])
    a = np.array(rows, dtype=float)
    # 物理过滤：去掉块间错位产生的 denormal / 越界记录
    ok = (a[:, 0] > 1) & (np.abs(a[:, 2]) < 100) & (a[:, 1] > -50) & (a[:, 1] < 6500)
    return a[ok]


def dat_eis(path):
    """EIS .dat → (freq, Zre, Zim, |Z|, phase)"""
    s = P.decode_summary(path)
    if not s or s.get("kind") != "eis":
        return None
    a = np.array(s["rows"], dtype=float)  # Zre, Zim, |Z|, f, phase, |Zim|, E
    order = np.argsort(-a[:, 3])
    a = a[order]
    return a[:, 3], a[:, 0], a[:, 1], a[:, 2], a[:, 4]


def txt_eis(path):
    segs = parse_txt(path)
    for s in segs:
        cols = [c.strip() for c in s["columns"]]
        if "Freq" in cols and "Zre" in cols and "Zim" in cols:
            a = s["rows"]
            i_f, i_re, i_im = cols.index("Freq"), cols.index("Zre"), cols.index("Zim")
            i_z = cols.index("Z") if "Z" in cols else None
            i_p = cols.index("phase") if "phase" in cols else None
            z = a[:, i_z] if i_z is not None else np.hypot(a[:, i_re], a[:, i_im])
            ph = a[:, i_p] if i_p is not None else np.degrees(np.arctan2(a[:, i_im], a[:, i_re]))
            return a[:, i_f], a[:, i_re], a[:, i_im], z, ph
    return None


def lsv_curve_txt(path):
    segs = parse_txt(path)
    out = []
    for s in segs:
        if len(s["rows"]) > 20:
            out.append(s["rows"])
    return out
