from __future__ import annotations

import re

from report_pack_context import _phenomena, mechanism_for, split_notes
from report_pack_spec import (
    BLOCK_REFS, NEXT_STEPS, OUTLOOK, SUGGESTIONS, TEST_COND,
)
from report_pack_stats import dimension_summary, peaks, rate_step_stats, verdict_for

def build_block_data(block_id: str, cells: dict[str, dict],
                     ctx: dict, labels: dict[str, str]) -> dict:
    """按体系文档第 3 章的输入字段，构建各块的数据包。

    缺数据一律 null + notes 说明 —— 模型按铁律写"（该项数据未提供）"，
    这比编一个数诚实得多（体系文档第 2.2 节的规定）。
    """
    chs = sorted(cells)
    a, b = (chs + [None, None])[:2]
    ca, cb = cells.get(a, {}), cells.get(b, {})
    la, lb = labels.get(a, a), labels.get(b, b)
    base = {"block_id": block_id, "groups": {}, "notes": []}

    if block_id == "S11":
        # 体系背景来自协会《…第二版》1.1 节（同一体系时才有；换通道时如实置空）
        if ctx["variable"].get("type"):
            base["background_points"] = {
                "体系优势": "醚类电解液电化学窗口宽、离子电导率高",
                "现存短板": "在硬碳负极表面界面稳定性差、循环寿命不足",
                "变量作用路径": "引入含氟添加剂构建稳定的电极/电解液界面膜（SEI）",
            }
        else:
            base["background_points"] = {"体系优势": None, "现存短板": None,
                                         "变量作用路径": None}
            base["notes"].append("样品体系信息未提供")
    elif block_id == "S12":
        if ctx["variable"].get("type"):
            base["test_items"] = ["长循环稳定性", "倍率性能", "首圈库伦效率",
                                  "平均电压与极化", "dQ/dV 反应特征"]
            base["statement_goal"] = ("量化两组在各指标上的差异幅度、判断是否超出"
                                      "单颗电芯的个体波动范围，不做显著性判定")
        else:
            base["test_items"] = None
            base["statement_goal"] = None
            base["notes"].append("实验变量未提供")
    elif block_id == "S31A":
        base["rate"] = TEST_COND["long_cycle_rate"]   # 设定条件 2026-10-10 起无条件提供（B1/B2）
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                base["groups"][labels[key]] = {
                    "effective_cycles": cell["effective_cycles"],
                    "capacity_trend": ("先降后趋稳" if cell["effective_cycles"] >= 3
                                       else "圈数尚少"),
                    "fade_rate_linear_fit": cell["fade_rate_linear_fit"],
                    "fade_rate_unit": "mAh·g⁻¹·百圈⁻¹",
                    "capacity_level": None,
                }
        ma = next((c["ma"] for c in (ca.get("cs") or []) if c.get("ma")), None)
        if ma:
            base["notes"].append(
                f"★ 本批实测平均电流约 {ma:.4g} mA —— 处于**小电流活化阶段**，"
                f"1C 长循环段尚未开始；衰减速率只是活化段的数值，不代表长循环性能")
        base["notes"].append("圈数尚少，衰减速率仅供参考")
    elif block_id == "S31B":
        base["baseline_cycle"] = ctx["test_conditions"]["retention_baseline_cycle"]
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                rel = cell.get("retention_rel_base") or {}
                base["groups"][labels[key]] = {
                    "retention_baseline": rel.get(base["baseline_cycle"]),
                    "retention_last": rel.get(max(rel)) if rel else None,
                    "baseline_is_first_plotted": base["baseline_cycle"] in rel,
                }
        if len(base["groups"]) == 2:
            vs = list(base["groups"].values())
            r1, r2 = vs[0]["retention_last"], vs[1]["retention_last"]
            if r1 is not None and r2 is not None:
                base["diff_pp"] = round(r1 - r2, 2)
                base["crossing"] = False
        # 基线圈（第 4 圈）还没到 → 保持率一律 null，正文必须写"未提供"
        reached = max((c["cycle_range"][1] for c in cells.values()
                       if c.get("cycle_range")), default=0)
        if reached < base["baseline_cycle"]:
            base["notes"].append(
                f"★ 数据仅到第 {reached} 圈，未到达基线圈（第 {base['baseline_cycle']} 圈）："
                "保持率与保持率差一律记 null，正文写「（该项数据未提供）」，"
                "不得改用第 1 圈当基线")
            base["groups"] = {k: {"retention_baseline": None, "retention_last": None}
                              for k in base["groups"]}
    elif block_id == "S31C":
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                base["groups"][labels[key]] = {
                    "CE_steady_mean": cell["ce_steady_mean"],
                    "CE_fluctuation": cell["ce_fluctuation"],
                    "CE_anomaly": cell["ce_anomaly"],
                    "curve_smoothness": "圈数尚少，无法判断" if cell["effective_cycles"] < 5
                                        else "基本平滑",
                }
        base["notes"].append("★ 效率口径：设备导出的充放电效率为容量比，放电端提前触及 "
                             "0.01 V 截止电压时该值会超过 100%；协会口径为剔除"
                             "库伦效率持续超过 100.5% 的异常尾段。效率数值由程序给出、"
                             "模型只引用，不得据此判断电池好坏")
    elif block_id == "S32A":
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                base["groups"][labels[key]] = cell["first"]
        base["curve_feature"] = "V 形（充电上升、放电下降）"
        if len(base["groups"]) == 2:
            g1, g2 = list(base["groups"].values())
            if g1.get("ce") is not None and g2.get("ce") is not None:
                base["ce_diff_pp"] = round(g2["ce"] - g1["ce"], 2)
            if (g1.get("discharge_sp") is not None
                    and g2.get("discharge_sp") is not None):
                base["discharge_sp_diff"] = round(
                    g2["discharge_sp"] - g1["discharge_sp"], 2)
    elif block_id == "S32B":
        # 3.3 首圈库伦效率 · 第 2 段：不可逆容量与损失定位
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                base["groups"][labels[key]] = dict(cell["first"])
        if len(base["groups"]) == 2:
            vs = list(base["groups"].values())
            if vs[0].get("irreversible_sp") is not None and vs[1].get("irreversible_sp") is not None:
                base["irreversible_diff_sp"] = round(
                    vs[1]["irreversible_sp"] - vs[0]["irreversible_sp"], 4)
        base["loss_location"] = "充电曲线低于放电起始平台之间的斜坡段（SEI 成膜耗钠）"
        base["protocol_note"] = "两组电压窗口与化成工步完全一致，首效具备可比性"
        base["notes"].append("首效对充放电截止电压与化成协议高度敏感")
        base["notes"].append("不得据此判定添加剂改善了首效")
    elif block_id == "S32C":
        # 3.4 平均电压曲线分析 · 第 1 段：平均放电电压（能量平均电压口径）
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                base["groups"][labels[key]] = {
                    "avg_v_first": (round(cell["dis_v_first"], 4)
                                    if cell.get("dis_v_first") is not None else None),
                    "avg_v_last": (round(cell["dis_v_last"], 4)
                                   if cell.get("dis_v_last") is not None else None),
                    "avg_v_fade_mv_100c": cell.get("avgv_slope_mv_100c"),
                    "avg_v_trend": cell.get("avg_v_trend"),
                }
        base["avg_v_basis"] = "能量平均电压口径（放电比能量 ÷ 放电比容量）"
        base["notes"].append("圈数尚少，电压衰减速率仅供参考")
    elif block_id == "S32D":
        # 3.4 · 第 2 段：ΔV 极化、能量效率、平台容量占比
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                base["groups"][labels[key]] = {
                    "dV_mean_mv": cell["dv_mean"], "dV_last_mv": cell["dv_last"],
                    "EE_first_pct": (round(cell["ee_first"], 2)
                                     if cell.get("ee_first") is not None else None),
                    "EE_last_pct": (round(cell["ee_last"], 2)
                                    if cell.get("ee_last") is not None else None),
                    "platform_share_last_pct": (round(cell["platform_last"] * 100, 2)
                                                if cell["platform_last"] is not None else None),
                    "dV_trend": cell.get("dv_trend"),
                }
                base["groups"][labels[key]]["EE_vs_CE"] = cell.get("ee_vs_ce")
        if len(base["groups"]) == 2:
            vs = list(base["groups"].values())
            if vs[0]["dV_mean_mv"] is not None and vs[1]["dV_mean_mv"] is not None:
                base["dV_diff_mv"] = round(vs[0]["dV_mean_mv"] - vs[1]["dV_mean_mv"], 1)
            # 平台容量占比的差值也由程序给（原来模型自己减出 3.59 个百分点）
            ps = [v.get("platform_share_last_pct") for v in vs]
            if all(x is not None for x in ps):
                base["platform_share_diff_pct"] = round(ps[1] - ps[0], 2)
        base["notes"].append("EE 与 CE 的下降幅度要分别陈述，不得混为一谈")
    elif block_id in ("S33A", "S33B"):
        # ★ 2026-10-12：原来这里无条件写"尚未进入倍率段" —— 实测**倍率段早就跑完了**
        #   （对比样 13 档 × 6 圈 = 78 圈齐），于是 3.2 与表 4 一整套结论都是错的
        #   （用户实指出）。现在按数据算：每档取**末圈**放电比容量 + 差值 + 保持率。
        base["rate_stats"] = rate_step_stats(cells, labels, chs,
                                            ctx["statistics"].get("nominal_mah"))
        _rs = base["rate_stats"]
        base["notes"].append("★ 倍率口径（用户 2026-10-12 指定）：每档取**该档最后一圈**"
                             "的放电比容量，两样品同档相减得差值；倍率档位按设定程序"
                             "0.2C→5C→0.2C（13 档 × 6 圈 = 78 圈），分档以实测电流为准")
        _r = _rs.get("retention") or {}
        if _r.get("keep_pct"):
            base["notes"].append(f"倍率相关保持率 = 极限档 {_r.get('hi_label')} 末圈 ÷ "
                                 "首档 0.2C 末圈；恢复率 = 末档 0.2C 末圈 ÷ 首档 0.2C 末圈")
        base["notes"].append("每档末圈容量用于消除初圈活化影响，不得改用档内均值或首圈")
    elif block_id == "S34A":
        for key, cell in ((a, ca), (b, cb)):
            if cell:
                base["groups"][labels[key]] = {
                    "peak_positions": peaks(cell["dqdv"]),
                    "peak_positions_by_cycle": cell.get("peaks_multi") or {},
                    "cycles_drawn": cell.get("dqdv_cycles_drawn") or [],
                    "peak_gap_mv_by_cycle": cell.get("peak_gaps_mv") or {},
                    "peak_gap_first_mv": cell.get("peak_gap_first_mv"),
                    "peak_gap_last_mv": cell.get("peak_gap_last_mv"),
                    "peak_gap_trend": cell.get("peak_gap_trend"),
                }
        drawn_txt = "、".join(f"第 {c} 圈" for c in (ca.get("dqdv_cycles_drawn") or []))
        miss = ca.get("dqdv_cycles_missing") or []
        # 可引用的口径事实与"不许外推"的约束分两行写 —— 前者能进正文，后者不能（P1a）
        base["notes"].append(f"dQ/dV 逐圈图已画圈：{drawn_txt or '无'}")
        if miss:
            base["notes"].append("报告要求的第 " + "、".join(str(c) for c in miss)
                                 + " 圈数据尚未到达（测试进行中）")
            base["notes"].append("未到达的圈不得外推")
        base["notes"].append("图 5/6 是每个样品一张、同圈次氧化与还原同图的多圈叠加图")
    elif block_id == "S34B":
        base["platform_voltage_threshold"] = ctx["test_conditions"]["platform_voltage_threshold"]
        base["notes"].append("平台区分界 0.10 V 为协会第二版报告口径（已确认）；"
                             "峰宽 FWHM、放电峰高、峰面积占比需要更多圈次的峰分析，"
                             "本轮数据未到，如实写「（该项数据未提供）」")
    elif block_id in ("S35A", "S35B", "S35C", "S41A", "S41B", "S41C", "S41D",
                      "S51A", "S51B", "S51C"):
        base["dimension_summary"] = dimension_summary(
            cells, labels, chs, nominal_mah=ctx["statistics"].get("nominal_mah"))
        base["notes"].append("n_parallel = 1，所有差异幅度需与个体波动范围阈值对照")
        if block_id in ("S41A", "S41B", "S41C"):
            base["cross_check"] = None
            base["verdict"] = verdict_for(block_id, cells, labels, chs)
    elif block_id.startswith("S42"):
        base["mechanism_kb"] = mechanism_for(ctx["variable"].get("type"), cells, labels)
        base["phenomena_available"] = {k: v for k, v in _phenomena(cells, labels).items()}
        if not base["mechanism_kb"]:
            base["notes"].append("实验变量未提供 → 机制段无法取材，按降级标记输出")
        # ★ 2026-10-13 用户指出 4.2.1 与 4.2.4 **整段重复**。根因：知识库 4 条机制里
        #   "含氟"那条被变量类型过滤掉（本批 type 串里没有"含氟"），只剩 3 条，而模板
        #   固定 4 个小节（S42A~D）→ 模型被要求写 4 段，只好把第 1 条复制一遍充数。
        #   现在**按数据出小节**：没有对应机制的那一节整节不生成（skip），也不发给模型。
        #   宁可少一小节，也不编造第 4 条机制、更不许重复别的条目。
        _m = re.match(r"S42([A-D])$", block_id)
        if _m:
            _idx = "ABCD".index(_m.group(1))
            base["mechanism_index"] = _idx
            if _idx < len(base["mechanism_kb"]):
                # ★ 2026-10-13：**本节只写这一条**。原来每节都拿到整张 mechanism_kb，
                #   提示词让模型"用 mechanism_kb 的 title"，于是模型自己挑 —— 实测把
                #   第 1 条写了两遍（4.2.1 == 4.2.2）、漏掉第 2 条。现在钉死映射。
                base["mechanism"] = base["mechanism_kb"][_idx]
                # ⚠ 这里**不要**再加含"不要"的 note：split_notes 会把它归到 instructions
                #   （给模型的约束），而校验器拿 instructions 去正文里比对 —— note 里若写了
                #   机制标题（正文里必然有），就会被误判成"instructions 泄漏"（实测踩到）。
                #   "本节只写这一条"这条要求写在 提示词/S42?.txt 里就够了。
            if _idx >= len(base["mechanism_kb"]):
                base["skip"] = True
                base["notes"].append(
                    f"★ 本批变量的知识库里只有 {len(base['mechanism_kb'])} 条机制，"
                    f"没有第 {_idx + 1} 条 → **本节整节不生成**"
                    "（不许把别的机制重复一遍充数，也不许编新机制）")
    elif block_id == "S43A":
        base["suggestions"] = {"formulation_validation": SUGGESTIONS["formulation_validation"]}
    elif block_id == "S43B":
        base["suggestions"] = {"characterization": SUGGESTIONS["characterization"]}
    elif block_id == "S43C":
        base["suggestions"] = {"application": SUGGESTIONS["application"]}
    elif block_id == "S43D":
        base["next_steps"] = NEXT_STEPS
    elif block_id == "S34C":
        base["cycles_used"] = (ca.get("dqdv_cycles_drawn") or [])
        base["cycles_missing"] = (ca.get("dqdv_cycles_missing") or [])
        base["notes"].append("微分容量分析只取数据包给出的圈次，未做全循环连续追踪")
    elif block_id == "S52A":
        base["outlook"] = {"system_iteration": OUTLOOK["system_iteration"]}
    elif block_id == "S52B":
        base["outlook"] = {"industrialization": OUTLOOK["industrialization"]}
    elif block_id == "S52C":
        base["outlook"] = {"deep_research": OUTLOOK["deep_research"]}
    elif block_id == "S52D":
        # ★ 2026-10-12：additive 名字必须跟着 variable 走 —— 写死 Q④ 会在 PBSF 批次里
        #   把"别的添加剂"的结论印进报告（用户实指出）。
        _v = (ctx.get("variable") or {}).get("type") or "本批添加剂"
        base["closing"] = f"{_v} 在醚类电解液中具备进一步研究的价值"

    # ---- P1b：图号/表号由**数据包**给出（不写死在提示词里）----
    base["figure_ref"], base["table_ref"] = BLOCK_REFS.get(block_id, (None, None))

    # ---- P1a：分离"可引用口径"与"给模型的约束"（后者绝不能进正文）----
    base["notes"], base["instructions"] = split_notes(base.get("notes") or [])
    return base
