from __future__ import annotations

from report_pack_spec import RATE_PROGRAM_C, BASELINE_CYCLE

def peaks(dq: dict) -> dict:
    """dQ/dV 两分支的主峰位置（幅值最大的点）。"""
    out = {}
    for br in ("chg", "dis"):
        pts = dq.get(br) or []
        if pts:
            v, q = max(pts, key=lambda t: abs(t[1]))
            out[br] = {"voltage_V": round(v, 3), "dQdV": round(q, 3)}
    return out


def rate_label_for(idx: int, measured_c: float | None) -> str:
    """第 idx 个倍率档该叫什么 —— **位置对齐 + 实测复核**（表 4 与图 2 共用这条规则）。

    为什么不用"档数 == 13 才用设定名"：实测末档常少一圈（实验样 73/78），档数对不上
    就整列退回"（实测）"，表头变成 0.19C/0.48C 这种难看的数。改成按位置取设定名，
    但**必须**实测电流与设定档位差 ≤20% 才敢用设定名 —— 万一中间缺档导致错位，
    复核会拦下、老实退回"（实测）"。
    """
    if measured_c is None:
        return f"第 {idx + 1} 档"
    nom = RATE_PROGRAM_C[idx] if idx < len(RATE_PROGRAM_C) else None
    if nom and abs(measured_c - nom) <= max(0.2 * nom, 0.05):
        return f"{nom:g}C"
    return f"{measured_c:g}C（实测）"


def rate_step_stats(cells: dict[str, dict], labels: dict[str, str],
                    chs: list[str], nominal_mah: float | None) -> dict:
    """按倍率档统计 —— ★ 2026-10-12 用户指定口径：每档取**该档最后一圈**的放电比容量。

    分档：每圈平均放电电流 ÷ 标称容量 = 实测 C 倍率，按 **1 位小数**分组 ——
    电流有微抖动（实测 4.84/4.83 mA 交替），按精确值分组会把一个 5C 档拆成 6 个
    "单圈档"（真机上确实这样碎过）。
    档名：分出的档数 == 13 时用**设定程序**的名字（0.2C…5C…0.2C）；否则老实标"（实测）"。

    返回 {"pairs":[实验样名, 对比样名], "steps":[{label,a,b,diff,a_cycle,b_cycle}],
          "retention":{...}}；缺数据的档 a/b 记 None，不猜。
    """
    from itertools import groupby
    keys = [k for k in list(chs)[2:4] if k in labels] or list(chs)[:2]
    names = [labels.get(k, k) for k in keys]
    per: dict = {}
    for k in keys:
        cs = ((cells.get(k) or {}).get("cs_plot") or [])
        gs: list = []
        if nominal_mah:
            for _lab, g in groupby(cs, key=lambda c: round((c.get("ma") or 0.0) / nominal_mah, 1)):
                g = list(g)
                gs.append({"measured": round((g[-1].get("ma") or 0.0) / nominal_mah, 2),
                           "last": g[-1]})
        per[k] = gs
    n = max((len(v) for v in per.values()), default=0)
    steps = []
    for i in range(n):
        gs = [per.get(k, [])[i] if i < len(per.get(k, [])) else None for k in keys]
        label = rate_label_for(i, next((g["measured"] for g in gs if g), None))
        vals = [((g or {}).get("last") or {}).get("dis_sp") for g in gs]
        cycs = [((g or {}).get("last") or {}).get("cycle") for g in gs]
        steps.append({"label": label,
                      "a": vals[0] if vals else None,
                      "b": vals[1] if len(vals) > 1 else None,
                      "diff": (round(vals[0] - vals[1], 2)
                               if len(vals) > 1 and None not in vals[:2] else None),
                      "a_cycle": cycs[0] if cycs else None,
                      "b_cycle": cycs[1] if len(cycs) > 1 else None})
    ret: dict = {}
    if steps:
        def _rate(i: int) -> float:
            return max(((per.get(k, [])[i] or {}).get("measured") or 0)
                       for k in keys if i < len(per.get(k, []))) if keys else 0
        hi = max(range(len(steps)), key=_rate)

        def _pct(i_hi: int, i_lo: int) -> list:
            out = []
            for k in keys:
                gh = per.get(k, [])[i_hi] if i_hi < len(per.get(k, [])) else None
                gl = per.get(k, [])[i_lo] if i_lo < len(per.get(k, [])) else None
                va = ((gh or {}).get("last") or {}).get("dis_sp")
                vb = ((gl or {}).get("last") or {}).get("dis_sp")
                out.append(round(va / vb * 100, 1) if (va and vb) else None)
            return out
        ret["keep_pct"] = _pct(hi, 0)                  # 极限档 / 首档 0.2C
        ret["recover_pct"] = _pct(len(steps) - 1, 0)   # 末档 0.2C / 首档 0.2C
        ret["hi_label"] = steps[hi]["label"]
    return {"pairs": names, "steps": steps, "retention": ret}


def _dim_row(name: str, va, vb, la: str, lb: str, unit: str,
             bigger: str = "略高", ndigits: int = 2) -> dict:
    """一个对比维度：有数 → 方向+幅度；缺数 → 保留行、标（数据未到）（B7：不许砍维度）。"""
    if va is None or vb is None:
        return {"name": name, "direction": "—", "magnitude": "（数据未到）"}
    d = round(va - vb, ndigits)
    if d == 0:
        return {"name": name, "direction": "基本一致", "magnitude": f"0 {unit}"}
    return {"name": name, "direction": f"{la if d > 0 else lb} {bigger}",
            "magnitude": f"{abs(d)} {unit}"}


def _retention_last(cell: dict):
    rel = (cell or {}).get("retention_rel_base") or {}
    return rel.get(max(rel)) if rel else None


def dimension_summary(cells: dict[str, dict], labels: dict[str, str],
                      chs: list[str], nominal_mah: float | None = None) -> list[dict]:
    """台账：每个维度的方向与幅度（S35/S41/S51 的输入 + 报告表 9）。

    ★ 2026-10-10 修改清单 B7：扩成**全维度** —— 数据没到的维度**保留行**、
    标「（数据未到）」，不许砍（协会报告的表 9 就是全维度对齐）。
    ⚠ 两个"速率"维度（容量衰减速率 / 平均放电电压衰减速率）目前都是在
    小电流活化段上拟合的，数值无意义 —— 与 A3 同一结论，先按"暂不统计"呈现，
    等 1C 段开始后由 A3 的拍板方案统一接上。
    ⚠ 维度名会被 compose._verdict_block 按关键词（"容量"/"库伦"/"极化"）匹配。
      ★ 2026-10-12：全文统一用**"库伦"**（正文 3.3 与表 5 一直是"库伦"，只有这里写
      "库仑"，用户指出不一致）—— compose 的匹配键必须**同时**改成"库伦"，否则会
      静默失配（历史踩过："库仑/库伦"配不上 → 整段输出"相关维度数据本次未取得"）。
    """
    a, b = (chs + [None, None])[:2]
    ca, cb = cells.get(a, {}), cells.get(b, {})
    la, lb = labels.get(a, a), labels.get(b, b)
    fa, fb = ca.get("first") or {}, cb.get("first") or {}
    out = [
        # 两样品的有效圈数不同（各自最新圈不等于同圈龄），行名如实写出来
        _dim_row("放电比容量（各自最新圈）", ca.get("dis_sp_last"), cb.get("dis_sp_last"),
                 la, lb, "mAh·g⁻¹"),
        _dim_row("首圈放电比容量", fa.get("discharge_sp"), fb.get("discharge_sp"),
                 la, lb, "mAh·g⁻¹"),
        _dim_row("首圈不可逆容量", fa.get("irreversible_sp"), fb.get("irreversible_sp"),
                 la, lb, "mAh·g⁻¹", bigger="略大"),
        _dim_row("首次库伦效率", fa.get("ce"), fb.get("ce"), la, lb, "%"),
        _dim_row("容量保持率（基线第 4 圈→最新）", _retention_last(ca), _retention_last(cb),
                 la, lb, "%"),
        # 两个"速率"维度：活化段拟合无意义（同 A3），先不统计
        {"name": "容量衰减速率", "direction": "—",
         "magnitude": "（1C 长循环段未开始，暂不统计）"},
        _dim_row("稳态平均库伦效率", ca.get("ce_steady_mean"), cb.get("ce_steady_mean"),
                 la, lb, "%"),
        _dim_row("极化 ΔV", ca.get("dv_mean"), cb.get("dv_mean"),
                 la, lb, "mV", bigger="略大", ndigits=1),
        {"name": "平均放电电压衰减速率", "direction": "—",
         "magnitude": "（1C 长循环段未开始，暂不统计）"},
    ]
    # 倍率相关保持率（★ 2026-10-12：倍率段跑完后不再是"数据未到"，从实测算）
    _rs = rate_step_stats(cells, labels, chs, nominal_mah)
    _keep = (_rs.get("retention") or {}).get("keep_pct") or []
    if len(_keep) >= 2 and None not in _keep[:2]:
        _hi = (_rs.get("retention") or {}).get("hi_label") or "极限档"
        _pn = _rs.get("pairs") or [la, lb]
        out.append(_dim_row(f"倍率相关保持率（{_hi}/0.2C）", _keep[0], _keep[1],
                            _pn[0], _pn[1], "%", ndigits=1))
    else:
        out.append({"name": "倍率相关保持率", "direction": "—", "magnitude": "（数据未到）"})
    # dQ/dV 峰特征：主峰位置有数（第 1 圈），峰宽/峰高/面积占比待更多圈次
    pa = peaks(ca["dqdv"]) if ca.get("dqdv") else {}
    pb = peaks(cb["dqdv"]) if cb.get("dqdv") else {}
    va = (pa.get("dis") or {}).get("voltage_V")
    vb = (pb.get("dis") or {}).get("voltage_V")
    if va is not None and vb is not None:
        ddis = round((va - vb) * 1000)
        vca = (pa.get("chg") or {}).get("voltage_V")
        vcb = (pb.get("chg") or {}).get("voltage_V")
        dchg = round((vca - vcb) * 1000) if (vca is not None and vcb is not None) else None
        mag = f"放电主峰差 {abs(ddis)} mV"
        if dchg is not None:
            mag += f"、充电主峰差 {abs(dchg)} mV"
        out.append({"name": "dQ/dV 主峰位置（充电/放电）",
                    "direction": "基本一致" if ddis == 0 else f"{la if ddis > 0 else lb} 略高",
                    "magnitude": mag})
    else:
        out.append({"name": "dQ/dV 主峰位置（充电/放电）",
                    "direction": "—", "magnitude": "（数据未到）"})
    out.append({"name": "dQ/dV 峰宽/峰高/面积占比",
                "direction": "—", "magnitude": "（数据未到）"})
    return out


def verdict_for(block_id: str, cells: dict[str, dict], labels: dict[str, str],
                chs: list[str]) -> str:
    """S41A/B/C 的结论词（只能取体系文档给的五选一）。"""
    return "基本相当"      # n=1 且圈数少，demo 阶段的诚实结论
