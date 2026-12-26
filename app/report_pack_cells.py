from __future__ import annotations

import json
from pathlib import Path

from analysis_data import value as measurement_value
import data_contract
import figures as F
from report_pack_spec import BASELINE_CYCLE, DQDV_CYCLES
from report_pack_stats import peaks

def load_cell(data_dir: Path, channel: str, mass_mg: float,
              dqdv_cycles: list[int] | None = None,
              source: str = "auto", testid: int | None = None) -> dict:
    """兼容旧通道入口，也接受已登记 dataset_id；读取异常不泄漏来源路径。"""
    try:
        return _load_cell(data_dir, channel, mass_mg, dqdv_cycles, source, testid)
    except (OSError, ValueError, TypeError) as exc:
        return {"error": f"数据无法用于报告分析：{type(exc).__name__}"}


def load_cell_v2(data_dir: Path, channel: str, mass_mg: float, **kwargs) -> dict:
    """Versioned report evidence; absolute retention never borrows a local baseline."""
    legacy = load_cell(data_dir, channel, mass_mg, **kwargs)
    if "error" in legacy:
        return {"version": "report-evidence-v2", "legacy": legacy, "absolute": None}
    from normalized import open_dataset
    dataset = open_dataset(Path(legacy["dir"]))
    # Recompute within the standard input signature window, so both modes share evidence.
    legacy = load_cell(data_dir, channel, mass_mg, **kwargs)
    if "error" in legacy or Path(legacy["dir"]) != dataset.source.root:
        raise ValueError("来源在报告证据读取期间不可用或已改变")
    absolute = dataset.analyze(["capacity", "ce", "energy_efficiency", "retention"], table="points")
    dataset._assert_snapshot()
    return {"version": "report-evidence-v2", "legacy": legacy, "absolute": absolute,
            "legacy_coordinates": {"cycle_basis": "window_local", "baseline_cycle": BASELINE_CYCLE,
                                   "baseline_basis": "window_local"}}


def _load_cell(data_dir: Path, channel: str, mass_mg: float,
              dqdv_cycles: list[int] | None = None,
              source: str = "auto",
              testid: int | None = None) -> dict:
    """找该通道的数据目录并算出报告需要的全部指标。

    source：auto=live 优先（进行中测试的新数据）；live=只取进行中；
    official=只取已结束的正式数据集（两套报告都出，来源必须写明，见 report_build --source）。
    testid：指定用哪一个测试。不给就取**最新的那个**（= 该通道当前在跑的测试）。
    """
    mass_g = mass_mg / 1000.0
    requested_dataset_id = ""
    parsed_ds = data_contract.parse_dataset_id(channel)
    if parsed_ds:
        requested_dataset_id = channel
        channel = parsed_ds["channel"]
        if testid is None:
            testid = parsed_ds["testid"]
        elif str(testid) != parsed_ds["testid"]:
            return {"error": "数据集 ID 与 testid 参数不一致"}
    if testid is not None and str(testid).strip().isdigit():
        testid = int(str(testid).strip())
    # 先按来源筛掉不看的那些根，再在剩下的根里找 —— 否则会出现
    # "live 里明明有 264、却因为在 official 里找不到而误报没有"（2026-10-04 实测踩到）。
    from source_binding import read_binding, table_path, registered_records, registered_directory
    if requested_dataset_id:
        registered = [r for r in registered_records(data_dir)
                      if r.get("source_binding") and r.get("dataset_id") == requested_dataset_id]
    else:
        registered = [r for r in registered_records(data_dir) if r.get("source_binding")
                      and (r.get("dataset_id") == channel or
                           (str(r.get("channel")) == channel and
                            (testid is None or str(r.get("testid")) == str(testid))))]
    if registered:
        registered.sort(key=lambda r: str(r.get("collected_at") or ""), reverse=True)
        rec = registered[0]
        dd = registered_directory(data_dir, rec)
        if dd is None:
            return {"error": "已登记来源目录不可用"}
        binding = read_binding(dd)
        if (not binding or binding["dataset_id"] != rec["dataset_id"]
                or binding["mapping_sha256"] != rec.get("mapping_sha256")):
            return {"error": "来源绑定与索引不一致"}
        tid = rec["testid"]
        from normalized import open_dataset
        status = open_dataset(dd, table="steps").metadata()["acquisition"]["finished"]
        kind = "live" if status is False else "official"
        if source in ("live", "official") and source != kind:
            return {"error": "来源采集状态不符合筛选条件"}
        cands = [(dd, kind, tid)]
    else:
        cands = []
        avail: list[int] = []
        for root, root_kind in ((data_dir / "live", "live"), (data_dir, "official")):
            d = root / f"channel={channel}"
            if not d.is_dir():
                continue
            tids = sorted(int(x.parts[-1].split("=")[1]) for x in d.glob("testid=*")
                          if x.parts[-1].split("=")[1].isdigit())
            if not tids:
                continue
            avail += tids
            pick = testid if testid is not None else tids[-1]
            if pick not in tids:
                continue
            dd = d / f"testid={pick}"
            # ★ 2026-10-09 修：合并成一个位置后，**"进行中 / 已结束"由桶自己的
            #   progress.json 决定，不能靠"在哪个目录"来判断**。
            #   上一版把 --source 的筛选加在"目录"上，于是 --source live 把真正的桶
            #   整个排除了 → 报告报"找不到数据目录"（真机验证当场抓到）。
            kind = root_kind
            pj = dd / "progress.json"
            if pj.exists():
                try:
                    if "finished" in json.loads(pj.read_text(encoding="utf-8-sig")):
                        kind = ("official" if json.loads(
                            pj.read_text(encoding="utf-8-sig"))["finished"] else "live")
                except (OSError, ValueError):
                    pass
            cands.append((dd, kind, pick))
        # 按来源筛的是**候选**（状态），不是目录
        if source in ("live", "official"):
            cands = [c for c in cands if c[1] == source]
        if testid is not None and not cands:
            if requested_dataset_id:
                return {"error": f"数据集不存在或已不可用：{requested_dataset_id}"}
            return {"error": f"该通道没有 testid={testid}（可选：{sorted(set(avail))}）"}
        if not cands:
            if requested_dataset_id:
                return {"error": f"数据集不存在或已不可用：{requested_dataset_id}"}
            return {}
        # live（进行中的新数据）优先；否则正式
        dd = next((c[0] for c in cands if c[1] == "live"), cands[0][0])
        kind = next((c[1] for c in cands if c[0] == dd))
        tid = next((c[2] for c in cands if c[0] == dd))

        # ★ 2026-10-06：**"是不是还在跑"改从桶里的 progress.json 读**，不再靠"数据在哪个目录"。
        #   水桶模型下只有一个位置，靠目录已经分不出进行中/已结束了 ——
        #   而下游要靠它决定"要不要剔除被截断的末圈"（判错就会出现
        #   "最新比容量骤降"的假象，实测踩过）。老数据集没有这个标记，退回按目录判断。
        _prog = dd / "progress.json"
        if _prog.exists():
            try:
                _pj = json.loads(_prog.read_text(encoding="utf-8-sig"))
                if "finished" in _pj:
                    kind = "official" if _pj["finished"] else "live"
            except (OSError, ValueError):
                pass

    try:
        detail_file = table_path(dd, "points")
        if detail_file is None or not detail_file.is_file():
            return {"error": f"测试 {tid} 缺少报告所需的逐点数据；工步指标仍可独立查询"}
        detail = F.load_analysis_detail(detail_file)
        cs = F.cycles_of_detail(detail, mass_g)
    except (OSError, ValueError) as exc:
        return {"error": f"测试 {tid} 数据无法用于分析：{type(exc).__name__}"}
    # ★ 最新那个测试可能**才刚起、一圈都没跑完**。以前这里取了 tids[-1] 就往下走，
    #   于是出一份全空的报告（图上没有点、表里没有数，却看着像"报告出来了"）。
    #   实测 2026-10-04：10-1 换了新测试 282（0 圈），报告全空。
    #   现在**明说"没有可报告的圈"**，并把可选的测试号列出来 —— 宁可报错，不交空报告。
    if not cs:
        have = sorted(int(x.parts[-1].split("=")[1]) for x in dd.parent.glob("testid=*")
                      if x.parts[-1].split("=")[1].isdigit())
        return {"error": f"测试 {tid} 还没有跑完任何一圈（0 圈），出不了报告。"
                         f"要么等它跑出圈来，要么显式指定另一个测试"
                         f"（该通道有：{have}）"}

    cur1 = F.vq_curves(detail, cycle=1)

    # ---- 有效圈（有放电容量的圈）----
    done = [c for c in cs if (c.get("dis") or 0) > 0]
    # ★ 体系文档 §2.3 第 7 条：剔除末圈被截断的循环。live（进行中）的最后一圈
    #   必然是被截断的 —— 不剔除的话，"最新比容量骤降"的假象会进报告
    #   （实测 264 末圈 32 mAh/g，剔除后恢复正常水平）。
    trend = done[:-1] if kind == "live" and len(done) >= 2 else done
    effective = [c["cycle"] for c in trend]

    # ---- 衰减速率：放电比容量 vs 圈号的最小二乘斜率（每百圈）----
    # 跳变兜底：某圈容量突然涨三成以上就不给速率。
    # 以前这是**主力**规避 —— 明细层一个 cycleid 里塞两对充放时，按 cycleid 累加
    # 会让某圈容量凭空翻倍，线性拟合就给出 +12523 这种荒唐速率（实测）。
    # 那个根因 2026-10-04 已在 `figures.cycles_of_detail` 修掉（圈号按工步序列重算），
    # 但这条兜底留着：真出现容量跳变（活化、重新装夹、换工步）时同样不该给速率。
    jump = None
    for p, q in zip(trend, trend[1:]):
        if p.get("dis") and q.get("dis") and q["dis"] > p["dis"] * 1.3:
            jump = (p["cycle"], q["cycle"])
            break
    slope = 0.0
    if jump is None and len(trend) >= 2:
        xs = [c["cycle"] for c in trend]
        ys = [c["dis_sp"] for c in trend]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        denom = sum((x - mx) ** 2 for x in xs)
        slope = (sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom * 100.0) if denom else 0.0

    # ---- 库仑效率统计（剔除首圈；CE>100.5% 记为异常段——体系文档的剔除口径）----
    ces = [c["ce"] for c in cs if c.get("ce") is not None][1:] or []
    ce_anomaly = None
    if ces:
        bad = [i + 1 for i, v in enumerate(ces) if v > 100.5]
        if bad:
            ce_anomaly = {"from_cycle": bad[0], "to_cycle": bad[-1],
                          "max": round(max(ces), 2)}
    ce_steady = [v for v in ces if v <= 100.5]

    # ---- ΔV 极化（充电平均电压 − 放电平均电压，mV）与平台容量占比 ----
    # ★ 平台占比**先一次遍历算完所有圈**（原来是在下面这个循环里逐圈调，每圈重读整份
    #   明细 ⇒ 169 圈要 38 秒）。口径没动，只是不再重复算。
    plat_by_cycle = platform_share_by_cycle(detail, 0.10)
    dvs, plat, dis_v = [], [], []
    for c in cs:
        if not c.get("chg") or not c.get("dis"):
            dvs.append(None)
            plat.append(None)
            dis_v.append(None)
            continue
        chg_v = c["chg_eng"] / c["chg"] if c.get("chg_eng") is not None else None
        discharge_v = c["dis_eng"] / c["dis"] if c.get("dis_eng") is not None else None
        dvs.append((chg_v - discharge_v) * 1000.0
                   if chg_v is not None and discharge_v is not None else None)
        dis_v.append(discharge_v)
        # 平台占比仅依赖电压/容量，不因缺能量而一起降级。
        plat.append(plat_by_cycle.get(c["cycle"]))
    plat_vals = [v for v in plat if v is not None]

    # ---- 平均放电电压的衰减速率（mV/百圈，只对有效的圈拟合）----
    avgv_slope = None
    pairs = [(c["cycle"], dis_v[i]) for i, c in enumerate(cs)
             if i < len(dis_v) and dis_v[i] is not None and c["cycle"] in set(effective)]
    if len(pairs) >= 2:
        mx = sum(p[0] for p in pairs) / len(pairs)
        my = sum(p[1] for p in pairs) / len(pairs)
        den = sum((p[0] - mx) ** 2 for p in pairs)
        if den:
            avgv_slope = round(
                sum((p[0] - mx) * (p[1] - my) for p in pairs) / den * 100.0 * 1000.0, 2)
    ce_eff = [c["ce"] for c in cs
              if c.get("ce") is not None and c["cycle"] in set(effective)]
    ee_vals = [(c["cycle"], c["ee"]) for c in cs
               if c.get("ee") is not None and c["cycle"] in set(effective)]

    # ---- 方向词（3.4 / 3.5 节用）：模型只念方向，不自己比较首末值 ----
    def _trend(first, last, tol):
        if first is None or last is None:
            return None
        d = last - first
        return "上升" if d > tol else ("下降" if d < -tol else "基本持平")

    avg_v_trend = _trend(cell_first(dis_v), cell_last(dis_v), 0.0005)      # 单位 V
    dv_eff = [dvs[i] for i, c in enumerate(cs)
              if i < len(dvs) and dvs[i] is not None and c["cycle"] in set(effective)]
    if len(dv_eff) >= 2 and dv_eff[-1] - dv_eff[0] > 1.0:
        dv_trend = "增大"
    elif len(dv_eff) >= 2 and dv_eff[0] - dv_eff[-1] > 1.0:
        dv_trend = "减小"
    else:
        dv_trend = "基本持平" if dv_eff else None

    # ---- 保持率序列（基线 = 首个完成放电的圈）与两电池交叉检测 ----
    # 保持率只看有效圈：把没走完的末圈排除掉，否则"最新保持率"会取到截断圈的假数
    ret = {c["cycle"]: c["retention"] for c in cs
           if c.get("retention") is not None and c["cycle"] in set(effective)}
    # ★ 内部序列是"相对第 1 圈"的；报告口径的基线是第 4 圈 → 必须**重新归一**，
    #   否则表 4 的"保持率-基线"会写成 84.94% 而不是 100%（看着像已经衰减了）。
    ret_rel = {}
    if BASELINE_CYCLE in ret and ret[BASELINE_CYCLE]:
        b = ret[BASELINE_CYCLE]
        ret_rel = {k: round(v / b * 100.0, 2) for k, v in ret.items()}

    # ---- dQ/dV 两分支（第 1 圈）与峰位 ----
    cur1 = F.vq_curves(detail, cycle=1)
    dq = {"chg": F.dqdv_curve(cur1["charge"]) if cur1 else [],
          "dis": F.dqdv_curve(cur1["discharge"]) if cur1 else []}

    # ---- 多圈 dQ/dV（报告图 5/6：每样品一张、氧化+还原同图、按圈号配色）----
    want = list(dqdv_cycles) if dqdv_cycles else list(DQDV_CYCLES)
    drawn, missing = F.pick_dqdv_cycles(want, effective)
    dqdv_multi = F.dqdv_per_cycle(detail, drawn)
    peaks_multi = {c: peaks(v) for c, v in sorted(dqdv_multi.items())}

    # 峰间距（充电峰位 − 放电峰位，mV）逐圈 + 方向。原来要模型自己相减，还得照着
    # 提示词里那句写死的"由首圈 X 增大至第 Y 圈以后的 Z"——数据变小时就写成反的。
    peak_gaps = {}
    for cyc, pk in sorted(peaks_multi.items()):
        c_v = (pk.get("chg") or {}).get("voltage_V")
        d_v = (pk.get("dis") or {}).get("voltage_V")
        if c_v is not None and d_v is not None:
            peak_gaps[cyc] = round((c_v - d_v) * 1000.0, 1)
    gap_keys = sorted(peak_gaps)
    peak_gap_trend = None
    if len(gap_keys) >= 2:
        delta = peak_gaps[gap_keys[-1]] - peak_gaps[gap_keys[0]]
        peak_gap_trend = "增大" if delta > 2 else ("减小" if delta < -2 else "基本不变")


    # ---- 数据截止时间（live 的 progress.json；正式数据集用采集时间）----
    prog = dd / "progress.json"
    data_cutoff = None
    if prog.exists():
        try:
            data_cutoff = json.loads(prog.read_text(encoding="utf-8-sig")).get("updated_at")
        except (json.JSONDecodeError, OSError):
            pass
    if not data_cutoff:
        # 正式数据集没有 progress.json：改读 meta.json 的采集时间，
        # 让报告横幅能写"采集于 2026-09-25T13:52"，而不是"测试 247 的数据"这种糊话
        meta = dd / "meta.json"
        if meta.exists():
            try:
                data_cutoff = json.loads(
                    meta.read_text(encoding="utf-8-sig")).get("collected_at")
            except (json.JSONDecodeError, OSError):
                data_cutoff = None
    if not data_cutoff:
        data_cutoff = f"测试 {cands[0][2]}（采集时间未记录）" if cands else None

    # ---- 实测电压窗口（从明细层现算）----
    # ★ 这里原来是写死的 "0.02~3.31 V"。那是另一批数据（正极 3.3 V 体系）的范围；
    #   现在这几颗是 2 V 体系（实测 0.01~2.14 V），写死就把别的实验的窗口
    #   抄进了报告的表 3 —— 数据口径错，从结果上看不出来。所以现算。
    vv = []
    for r in detail:
        try:
            vv.append(float(measurement_value(r, "voltage_v")))
        except (TypeError, ValueError):
            continue
    v_min = min(vv) if vv else None
    v_max = max(vv) if vv else None

    return {
        "dir": str(dd), "kind": kind, "testid": cands[0][2] if cands else None,
        "channel": channel, "dataset_id": requested_dataset_id,
        "v_min": v_min, "v_max": v_max,
        "cs": cs, "effective_cycles": len(trend),
        # 画图用的逐圈序列：**与趋势/指标同一套圈**（进行中数据的末圈被截断，
        # 已经剔掉）。图和数据包用两套圈的话，图上那个掉到 0 的末点会被当成真数据。
        "cs_plot": [c for c in cs if c["cycle"] in set(effective)],
        "dropped_cycles": [c["cycle"] for c in cs if c["cycle"] not in set(effective)],
        "cycle_range": [effective[0], effective[-1]] if effective else None,
        "dis_sp_last": trend[-1]["dis_sp"] if trend else None,
        "fade_rate_linear_fit": (round(slope, 2)
                                 if len(trend) >= 2 and jump is None else None),
        "fade_rate_unreliable": ("逐圈容量在 第 %d→%d 圈 出现非单调跳变"
                                "（明细层圈号合并口径所致），衰减速率不给出"
                                % jump) if jump else None,
        "progress_updated": data_cutoff,
        "ce_steady_mean": round(sum(ce_steady) / len(ce_steady), 2) if ce_steady else None,
        "ce_fluctuation": round(max(ce_steady) - min(ce_steady), 2) if ce_steady else None,
        "ce_anomaly": ce_anomaly,
        "first": first_cycle(cur1, cs, mass_g),
        "dv_series": dvs, "dv_mean": round(sum(v for v in dvs if v is not None)
                                           / len([v for v in dvs if v is not None]), 1)
        if any(v is not None for v in dvs) else None,
        "dv_last": (round(cell_last(dvs), 2) if cell_last(dvs) is not None else None),
        "dv_trend": dv_trend,
        "avg_v_trend": avg_v_trend,
        "peak_gaps_mv": peak_gaps,
        "peak_gap_trend": peak_gap_trend,
        "peak_gap_first_mv": peak_gaps[gap_keys[0]] if gap_keys else None,
        "peak_gap_last_mv": peak_gaps[gap_keys[-1]] if gap_keys else None,
        "dis_v_series": dis_v,
        "dis_v_first": (round(cell_first(dis_v), 4) if cell_first(dis_v) is not None else None),
        "dis_v_last": (round(cell_last(dis_v), 4) if cell_last(dis_v) is not None else None),
        # 与容量衰减速率同一条护栏：逐圈电压序列里有"圈号合并"造成的跳变时，
        # 拟合出来的速率没有意义（实测算出 -2034 mV·百圈⁻¹），一律不给出
        "avgv_slope_mv_100c": (avgv_slope if jump is None else None),
        "ee_vs_ce": _ee_vs_ce(ee_vals, ce_eff),
        "ee_first": ee_vals[0][1] if ee_vals else None,
        "ee_last": ee_vals[-1][1] if ee_vals else None,
        "platform_last": plat_vals[-1] if plat_vals else None,
        "retention": ret, "retention_rel_base": ret_rel,
        "dqdv": dq,
        "dqdv_multi": dqdv_multi,
        "dqdv_cycles_drawn": sorted(dqdv_multi),
        "dqdv_cycles_missing": missing,
        "peaks_multi": peaks_multi,
        "vq1": cur1,
    }



def platform_share_by_cycle(detail: list[dict], threshold_v: float) -> dict[int, float | None]:
    """**所有圈**的平台容量占比 {圈号: 份额(0~1)} —— 一次遍历算完。

    口径与 `platform_share_of_cycle()` **逐字相同**（按逐条记录的容量增量累计、
    按 stepid 分别累计、只有电压低于阈值的记录计入平台区），只是不再一圈一遍。

    ★ 2026-10-15：原来 `load_cell` 是在**逐圈循环里**调单圈版的，而单圈版每次都要
      把整份 detail.csv 重新读一遍 + 重新算一次圈号 —— 实测单次 0.224 秒，
      169 圈的样品就要 38 秒（"读取数据"那一步总共才 74 秒）。同一个数字算 170 遍，
      纯浪费。改成一次遍历后，这一段基本为零。
    """
    if not detail:
        return {}
    # ★ 圈号按工步序列重算，**不按 cycleid**（一个 cycleid 里可能塞两对充放，
    #   按它筛会把两圈的放电行一起算进来 → 份额算到另一圈的数据上）。
    idx = F.cycle_index_of(detail)
    if idx is None:                     # 切不出合格块 → 退回 cycleid 口径
        idx = []
        for r in detail:
            try:
                idx.append(int(measurement_value(r, "source_cycle")) + 1)
            except (TypeError, ValueError):
                idx.append(-1)

    total: dict[int, float] = {}
    below: dict[int, float] = {}
    # 增量要按 (圈号, stepid) 分别累计 —— 同一个 stepid 在别的圈里也出现，
    # 混在一起就跨圈串了（原来的单圈版靠"先按圈筛掉再累计"躲开这件事）。
    prev: dict[tuple[int, str], float] = {}
    for r, cyc in zip(detail, idx):
        if measurement_value(r, "kind") not in ("dc", "dv"):
            continue
        try:
            cap = float(measurement_value(r, "capacity_ah") or 0)
            volt = float(measurement_value(r, "voltage_v") or 0)
        except ValueError:
            continue
        key = (cyc, measurement_value(r, "step") or "")
        inc = cap - prev.get(key, 0.0)
        prev[key] = cap
        if inc <= 0:
            continue
        total[cyc] = total.get(cyc, 0.0) + inc
        if volt < threshold_v:
            below[cyc] = below.get(cyc, 0.0) + inc
    return {c: (round(below.get(c, 0.0) / t, 4) if t > 0 else None)
            for c, t in total.items()}


def platform_share_of_cycle(dd: Path, cycle_no: int, threshold_v: float) -> float | None:
    """某圈放电容量中、电压低于 threshold_v 的份额（0~1）。

    口径：按**逐条记录的容量增量**累计 —— 只有电压低于阈值的那些记录，
    其容量才算进"平台区"。**不能用工步末值**：末值只有一行，放电一路走到
    0.01 V，那一行必然低于阈值，份额会永远算出 100%（协会报告同体系给出的是
    68% 量级，所以这个口径明显不对）。

    ⚠ 它得读**整份** detail.csv 才算得出**一圈** —— 要好几圈就用
      `platform_share_by_cycle()`（一次遍历），**别在循环里调这个**。
    """
    from source_binding import table_path
    detail_path = table_path(dd, "points")
    if detail_path is None or not detail_path.exists():
        return None
    rows = F.load_analysis_detail(detail_path)
    return platform_share_by_cycle(rows, threshold_v).get(cycle_no)



def _ee_vs_ce(ee_vals: list, ce_eff: list) -> str | None:
    """能量效率与库仑效率谁下降更快（3.4 节用，模型不再自己比）。

    为什么值得算：EE 反映的是能量损耗，CE 反映的是容量损耗；"EE 比 CE 下降更快"
    说明极化对能量损耗的影响比对容量损耗更早显现 —— 这是参考报告里的一个结论句，
    以前要靠模型自己相减比较，现在由程序给。
    """
    if len(ee_vals) < 2 or len(ce_eff) < 2:
        return None
    ee_drop = ee_vals[0][1] - ee_vals[-1][1]
    ce_drop = ce_eff[0] - ce_eff[-1]
    if ee_drop > ce_drop + 1.0:
        return "EE 下降更快"
    if ce_drop > ee_drop + 1.0:
        return "CE 下降更快"
    return "两者相当"

def cell_first(vals):
    return next((v for v in vals if v is not None), None)


def cell_last(vals):
    return next((v for v in reversed(vals) if v is not None), None)


def first_cycle(cur1: dict | None, cs: list[dict],
                mass_g: float | None = None) -> dict:
    """首圈指标（3.3 节用）：充/放**比容量**、首效、不可逆容量。

    ★ 必须除以质量（g）：这里是比容量口径。原来的 `/1.0` 让首圈比容量直接输出成
    "0.6422 mAh·g⁻¹"，实际是 0.6422 mAh —— 差 1000 倍，而且看图看不出来
    （协会同体系报告给的是 284~296 mAh·g⁻¹，一对就露馅）。
    """
    if not cur1:
        return {"charge_sp": None, "discharge_sp": None, "ce": None,
                "irreversible_sp": None}
    q_chg = max((q for q, _ in cur1["charge"]), default=0.0)
    q_dis = max((q for q, _ in cur1["discharge"]), default=0.0)
    # ★ 首效口径：**充电 ÷ 放电**（负极半电池 Na‖HC，每圈先放电后充电）——
    #   协会《提示词体系》L1 的"防错关键"。原来写成 放电÷充电，得 111.79%（>100%），
    #   正确值应与参考报告同量级（89.95 / 90.83%）。
    ce = F.ce_pct(q_chg, q_dis)
    if not mass_g:
        return {"charge_sp": None, "discharge_sp": None,
                "ce": round(ce, 2) if ce is not None else None,
                "irreversible_sp": None}
    # 不可逆容量按协会术语表定义取**绝对值**（首圈放电与充电比容量之差）
    irr = abs(q_dis - q_chg) / mass_g if (q_chg and q_dis) else None
    return {"charge_sp": round(q_chg / mass_g, 2) if q_chg else None,
            "discharge_sp": round(q_dis / mass_g, 2) if q_dis else None,
            "ce": round(ce, 2) if ce is not None else None,
            "irreversible_sp": round(irr, 2) if irr is not None else None}
