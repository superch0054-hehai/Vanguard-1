# -*- coding: utf-8 -*-
"""东华 CV / LSV 私有 .dat 的稳健抽取。

.dat 的 142 字节记录在文件里按页存储，页间夹有少量 t=0 的填充记录。
这里用"时间连续 + 电位连续"双条件重建扫描链，再按折返点切分扫描支。
"""
import os
import sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import parse_dat as P


def _records(path):
    buf = open(path, "rb").read()
    chains = sorted(P.scan_lsv(buf), key=lambda c: c[0])
    valid = []
    for ci, (off, lst) in enumerate(chains):
        for k, r in enumerate(lst):
            tA, tB = r[0], r[5]
            eA, eB = r[1], r[6]
            iA, iB = r[2], r[7]
            if not (0 <= tA < 1e6 and 0.05 < tB - tA < 20):
                continue
            if abs(iA) > 500 or abs(iB) > 500:
                continue
            if not (-100 < eA < 7000 and -100 < eB < 7000):
                continue
            valid.append((ci * 10 ** 8 + k, r))
    return valid


def dat_points(path):
    """返回按文件顺序排列的 (N,3) 点列 [t(s), E(mV), I(mA)]，已剔除坏记录。"""
    valid = _records(path)
    # 连续性过滤：只保留与前后记录在时间/电位上接得上的记录
    keep = np.zeros(len(valid), dtype=bool)
    for k, (off, r) in enumerate(valid):
        ok_prev = k == 0
        if k > 0:
            p = valid[k - 1][1]
            dt = r[0] - p[5]
            ok_prev = (-1 <= dt <= 60) and abs(r[1] - p[6]) < 50
        ok_next = k == len(valid) - 1
        if k < len(valid) - 1:
            n = valid[k + 1][1]
            dt = n[0] - r[5]
            ok_next = (-1 <= dt <= 60) and abs(n[1] - r[6]) < 50
        keep[k] = ok_prev or ok_next
    recs = [r for (off, r), kp in zip(valid, keep) if kp]
    pts = np.empty((2 * len(recs), 3))
    for j, r in enumerate(recs):
        pts[2 * j] = [r[0], r[1], r[2]]
        pts[2 * j + 1] = [r[5], r[6], r[7]]
    pts = pts[np.argsort(pts[:, 0], kind="stable")]
    # 去掉时间重复的毛刺点
    keep2 = np.ones(len(pts), dtype=bool)
    keep2[1:] = np.diff(pts[:, 0]) > 0
    return pts[keep2]


def split_segments(pts, max_gap=300):
    """按时间回退（新 Segment）或大间隔切段"""
    t = pts[:, 0]
    dt = np.diff(t)
    cuts = np.where((dt < -100) | (dt > max_gap))[0] + 1
    bounds = [0] + list(cuts) + [len(pts)]
    return [pts[a:b] for a, b in zip(bounds[:-1], bounds[1:]) if b - a > 100]


def split_branches(seg, prom_mv=40):
    """用带 prominence 的折返点把一段扫描切成半扫描支"""
    from scipy.signal import find_peaks
    E = seg[:, 1]
    # 中值滤波抑制单点毛刺
    k = 11
    Es = np.array([np.median(E[max(0, i - k):i + k + 1]) for i in range(len(E))])
    pk, _ = find_peaks(Es, prominence=prom_mv, distance=100)
    tr, _ = find_peaks(-Es, prominence=prom_mv, distance=100)
    turns = sorted([0] + list(pk) + list(tr) + [len(seg) - 1])
    out = []
    for a, b in zip(turns[:-1], turns[1:]):
        if b - a < 80:
            continue
        out.append(seg[a:b + 1])
    return out


def cv_branches(path):
    """返回 [(branch_rows, rate_mV_s, direction)]，direction=-1 为阴极（E 下降）"""
    res = []
    for seg in split_segments(dat_points(path)):
        for br in split_branches(seg):
            dt = np.diff(br[:, 0])
            g = dt > 0
            if g.sum() < 50:
                continue
            rate = np.median(np.abs(np.diff(br[:, 1])[g] / dt[g]))
            direction = 1 if br[-1, 1] > br[0, 1] else -1
            res.append((br, rate, direction))
    return res


def cv_cycles(path):
    """把半扫描支配对成一圈一圈的完整 CV（阴极段 + 阳极段）"""
    brs = cv_branches(path)
    cycles = []
    for k in range(len(brs) - 1):
        b0, r0, d0 = brs[k]
        b1, r1, d1 = brs[k + 1]
        if d0 == -1 and d1 == 1 and abs(r0 - r1) < 0.08 * max(r0, r1):
            cycles.append({"rate": 0.5 * (r0 + r1), "down": b0, "up": b1})
    return cycles


def group_cycles(cycles, rates=(0.1, 0.2, 0.4, 0.6, 0.8, 1.0)):
    g = {r: [] for r in rates}
    for c in cycles:
        r = min(rates, key=lambda x: abs(x - c["rate"]))
        if abs(r - c["rate"]) < 0.1 * r:
            g[r].append(c)
    return {k: v for k, v in g.items() if v}
