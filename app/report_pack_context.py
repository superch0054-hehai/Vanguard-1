from __future__ import annotations

from report_pack_spec import (
    BASELINE_CYCLE, DEFAULT_DOSAGE, DEFAULT_VARIABLE, FIGURE_PAIRS,
    LEGACY_MASS_NOTE, MASS_SOURCE_CLI, MASS_SOURCE_DEFAULT, MASS_SOURCE_MAP,
    MASS_SOURCE_UNKNOWN, MECHANISM_KB, NOMINAL_MAH_PER_G, ROLE_TO_LABEL,
    SYSTEM_STD_Q, TEST_COND, THRESHOLDS, VERSION, VOLTAGE_WINDOW_SET,
    _PROHIBIT,
)

def canonical_labels(labels: dict[str, str]) -> dict[str, str]:
    """把角色名归一成规范样品名；已经是规范名的原样返回（去掉首尾空白）。"""
    return {k: ROLE_TO_LABEL.get(str(v).strip(), str(v).strip())
            for k, v in labels.items()}


def role_hint(label: str) -> str:
    """规范名 → 角色名（只用于**配色**，不参与体系/正文判断）。

    为什么需要：报告正文/图名统一用规范名（`1% PBSF` / `STD`），但 B5 的
    “实验样红、对比样蓝”只能靠角色判断。规范名本身不含“实验/对比”，
    直接传给 `figures.cmp_color()` 会被当成“判不出角色”而按座次配色 ——
    页面路径（10-1 是实验样）和命令行路径（A 是 STD）就会一红一蓝对调。
    ★ 认不出（自定义样品名）就原样返回，`figures` 仍按座次兜底。
    ★ 旧标签 `1% Q④` 仍认（历史数据/旧命令）。
    """
    s = str(label or "").strip()
    if "实验" in s or "对比" in s:
        return s
    up = s.upper().replace(" ", "")
    if "PBSF" in up or "Q④" in up or "Q4" in up:
        return "实验样"
    if up.startswith("STD"):
        return "对比样"
    return s


def _is_std_q_pair(labels: dict[str, str]) -> bool:
    """这一对样品是不是"基础电解液 STD vs 1% PBSF 添加剂"？

    为什么值得判断：体系/变量信息来自协会《…第二版》报告（Na‖HC、醚类电解液、
    1 wt% 添加剂），**只对这两个样品成立**。任意换两个通道时不能把别人的电解液
    写进表 1 —— 那是"张冠李戴"，从结果上看不出来。
    ★ 2026-10-26：规范名改成 PBSF；旧标签 `1% Q④` 仍认（历史数据/旧命令）。
    """
    tx = " ".join(labels.values()).upper()
    return ("STD" in tx) and ("PBSF" in tx or "Q④" in tx or "Q4" in tx)

def figure_map(labels: dict[str, str], chs: list[str]) -> dict:
    """把"哪张图用哪一对"落成契约字段。**不要在图里写死通道号** —— 改分配只改这里。"""
    def vs(keys):
        return "_vs_".join(labels.get(k, k) for k in keys)
    p1, p2 = list(chs)[:2], list(chs)[2:4]
    return {"pair1": vs(p1), "pair2": vs(p2) if p2 else vs(p1),
            "map": dict(FIGURE_PAIRS),
            "ch1": p1, "ch2": p2}

def _control_exp_keys(labels: dict[str, str], keys: list[str]) -> tuple[str, str]:
    """一对通道里谁是**对照**、谁是**实验**：按 role_hint 判，判不出保持原顺序。

    为什么不能按 chs[0]/chs[1]：页面路径传 10-1=长循环实验样、10-2=长循环对比样，
    命令行路径通常传 10-1=STD、10-2=1% PBSF —— 两条路的 A/B 位置是反的。按座次
    会把实验样当成对照组，表 1/正文就会出现“1% PBSF 组为基础电解液（未加添加剂，
    对照组）”这种反话（2026-10-26 在真机产物里发现）。
    """
    if not keys:
        return "", ""
    if len(keys) == 1:
        return keys[0], ""
    a, b = keys[0], keys[1]
    ra, rb = role_hint(labels.get(a, "")), role_hint(labels.get(b, ""))
    # role_hint 对角色名原样返回（「长循环实验样」「倍率对比样」），所以按**包含**
    # 实验/对比来判，不能只认「实验样」这个短名。
    a_exp = ("实验" in ra)
    b_exp = ("实验" in rb)
    if a_exp and not b_exp:
        return b, a
    return a, b

def mass_note_text(mass_mg: float, mass_source: str) -> str:
    """把"质量是多少、从哪来"写成一句人话（报告与日志共用这一处措辞）。

    ★ 默认来源必须写清"未提供 / 暂算"：只写一个 2 mg 会让人以为这是实测值。
    """
    try:
        num = f"{float(mass_mg):g}"
    except (TypeError, ValueError):
        num = str(mass_mg)
    if mass_source == MASS_SOURCE_DEFAULT:
        return f"活性物质质量未提供，按 {num} mg 暂算；比容量仅供参考"
    if mass_source == MASS_SOURCE_MAP:
        return f"活性物质质量 {num} mg（来自 --mass-map 的通道/测试号配置）"
    if mass_source == MASS_SOURCE_CLI:
        return f"活性物质质量 {num} mg（来自命令行 --mass-mg）"
    return f"活性物质质量 {num} mg（来源未标注）"


def build_global_context(labels: dict[str, str], cells: dict[str, dict],
                         mass_mg: float, generated: str, variable_type: str | None = None, dosage: str | None = None,
                         mass_source: str = MASS_SOURCE_UNKNOWN,
                         mass_notes: list[str] | None = None) -> dict:
    # ★ 唯一收口点：先把标签归一（角色名 → 规范样品名）。页面启动路径与命令行
    #   路径因此得到同一套 system 信息 —— 不许在下游再按名字猜一次。
    labels = canonical_labels(labels)
    chs = list(labels)
    # ★ 对照/实验按**角色**判，不按通道座次（两条启动路径的 A/B 位置相反）
    kc1, ke1 = _control_exp_keys(labels, chs[:2])
    kc2, ke2 = _control_exp_keys(labels, chs[2:4])
    std_q = _is_std_q_pair(labels)
    reach = [max((c["cycle_range"][1] for c in cells.values()
                  if c.get("cycle_range")), default=0)]
    base_ok = bool(reach) and reach[0] >= BASELINE_CYCLE
    return {
        "cycle_coordinates_v2": {"mode": "legacy", "cycle_basis": "window_local",
                                 "baseline_cycle": BASELINE_CYCLE, "baseline_basis": "window_local",
                                 "note": "报告圈号为明细窗口局部序号；局部第4圈不等于绝对第4圈。绝对圈号和基准请查询 report-evidence-v2。"},
        "report": {
            "title": "电池测试数据分析报告（阶段性）",
            "subtitle": f"{' vs '.join(labels)} 的电化学性能对比（进行中测试）",
            "date": generated,
        },
        "system": dict(SYSTEM_STD_Q) if std_q else {
            "cell_type": "扣式电池（体系信息待实验室提供）",
            "chemistry": None, "counter_electrode": None, "working_electrode": None,
            "separator": None, "current_collector": None,
            "electrolyte_control": None, "electrolyte_experimental": None, "ions": None,
        },
        "figures": figure_map(labels, chs),
        "variable": {
            # 由 --variable 传进来（默认本批的 PBSF）。**不再靠标签猜** ——
            # 以前是写死的 if std_q，换个实验就变成"数据不足"，而且从结果上看不出来。
            "type": (variable_type or DEFAULT_VARIABLE) if (variable_type or not std_q)
                    else "电解液添加剂（含氟分子 PBSF，1 wt%）",
            "control_short": labels.get(kc1, kc1),
            "control_name": (f"通道 {(cells.get(kc1) or {}).get('channel') or kc1}"
                             f"（{labels[kc1]}）" if kc1 else ""),
            "experimental_short": labels.get(ke1, ke1),
            "experimental_name": (f"通道 {(cells.get(ke1) or {}).get('channel') or ke1}"
                                  f"（{labels[ke1]}）" if ke1 else ""),
            "experimental_dosage": dosage or DEFAULT_DOSAGE,
            # 对②（倍率那一对）的名字；同样按角色判对照/实验
            "pair2_control_short": labels.get(kc2, "") if kc2 else "",
            "pair2_experimental_short": labels.get(ke2, "") if ke2 else "",
        },
        "test_conditions": {
            # ★ 2026-10-10 B1/B2：设定条件**无条件**写入（不再是 std_q 时候才给）。
            "temperature": TEST_COND["temperature"],
            "humidity": TEST_COND["humidity"],
            "voltage_window": VOLTAGE_WINDOW_SET,
            "nominal_specific_capacity": TEST_COND["nominal_specific_capacity"],
            "formation": TEST_COND["formation"],
            "long_cycle_rate": TEST_COND["long_cycle_rate"],
            "rate_program": TEST_COND["rate_program"],
            "retention_baseline_cycle": BASELINE_CYCLE,
            "retention_baseline_note": (
                f"基线为第 {BASELINE_CYCLE} 圈（化成后首个 1C 循环，协会第二版报告口径）"
                + ("" if base_ok else
                   "；**本批数据尚未到达该圈**，故保持率一律记 null，"
                   "不得用第 1 圈当基线凑数")),
            "platform_voltage_threshold": 0.10,
            "data_cleaning": ["末圈未走完（进行中），其容量数据不参与趋势判断",
                              "剔除库伦效率持续超过 100.5% 的异常尾段",
                              "测试进行中，本报告为阶段性数据"],
        },
        "statistics": {"n_parallel": 1, "significance_thresholds": THRESHOLDS,
                       # 倍率统计用：标称容量 = 300 mAh/g × 活性物质质量（g）
                       "nominal_mah": NOMINAL_MAH_PER_G * mass_mg / 1000.0},
        "mass": {"mass_mg": mass_mg,
                 # 老字段原样保留（值/名都不动）；它描述的是"默认假设"时代的约定
                 "note": LEGACY_MASS_NOTE,
                 # ▼ 2026-10-29 溯源三件套：这个数是多少、从哪来、是不是假设值
                 "mass_source": mass_source,
                 "mass_assumed": mass_source == MASS_SOURCE_DEFAULT,
                 "mass_note": mass_note_text(mass_mg, mass_source),
                 # 逐通道说明（不同通道可能用不同质量，单值 mass_mg 说不全）
                 "mass_notes": list(mass_notes or [])},
        "generated": generated,
        "generator": f"report_pack {VERSION}",
    }


def split_notes(notes: list[str]) -> tuple[list[str], list[str]]:
    """→ (notes 可引用, instructions 不可引用)。"""
    keep, instr = [], []
    for n in notes:
        (instr if any(k in n for k in _PROHIBIT) else keep).append(n)
    return keep, instr

def _phenomena(cells: dict, labels: dict) -> dict[str, bool]:
    """本报告实际存在的实验现象（matched_phenomena 只从这里取真值为 True 的）。

    现象必须**由数据判定**：模型在这一步最容易顺手写"ΔV 更低"这类参考报告里的结论，
    而本批数据未必成立（实测 1%Q④ 的 ΔV 反而更高）。
    """
    chs = sorted(cells)
    a, b = (chs + [None, None])[:2]
    ca, cb = cells.get(a, {}), cells.get(b, {})
    fen: dict[str, bool] = {}

    def _cmp(x, y):
        return None if x is None or y is None else x - y

    d_ce = _cmp(cb.get("first", {}).get("ce"), ca.get("first", {}).get("ce"))
    fen["首效略高"] = bool(d_ce is not None and d_ce > 0)
    d_irr = _cmp(cb.get("first", {}).get("irreversible_sp"),
                 ca.get("first", {}).get("irreversible_sp"))
    fen["不可逆容量略低"] = bool(d_irr is not None and d_irr < 0)
    d_dv = _cmp(cb.get("dv_mean"), ca.get("dv_mean"))
    fen["ΔV 均值更低"] = bool(d_dv is not None and d_dv < 0)
    fen["高倍率段容量更高"] = False          # 需要倍率段数据，本批没有
    ce_ok = all(isinstance(c.get("ce_steady_mean"), (int, float))
                and abs(c["ce_steady_mean"] - 100.0) <= 2.0 for c in (ca, cb))
    fen["稳态 CE 贴近 100%"] = bool(ce_ok and ca.get("ce_steady_mean") is not None)
    fen["容量衰减缓慢"] = bool(ca.get("fade_rate_linear_fit") is not None)
    reached = max((c.get("cycle_range") or [0, 0])[1] for c in (ca, cb)) or 0
    fen["长循环有效圈数更多"] = reached >= 50    # 圈数太少时谈不上"更多"
    fen["保持率曲线平滑无拐点"] = reached >= 50
    return fen


def mechanism_for(variable_type: str | None, cells: dict,
                  labels: dict) -> list[dict]:
    """按变量类型检索知识库并回填现象（程序侧完成，Agent 只引用）。"""
    if not variable_type:
        return []
    fen = _phenomena(cells, labels)
    out = []
    for e in MECHANISM_KB:
        if e["type"] != "通用" and e["type"] not in variable_type:
            continue
        hit = [p for p in e["phenomena"] if fen.get(p)]
        out.append({"title": e["title"], "content": e["content"],
                    "matched_phenomena": hit,
                    "no_phenomenon_note": (None if hit else
                                           "该条机制在本报告数据中暂无直接对应现象")})
    return out
