# -*- coding: utf-8 -*-
"""P 块模板库：从 metrics_v2.json 生成所有含数值的事实段和表格。

P 块只做字符串拼装，不做拟合、不改数据。
"""


def _f(x, n=1):
    return f"{x:.{n}f}"


def _sgn(x, n=1):
    return f"{x:+.{n}f}"


def _rng(xs, n=1, sep="~"):
    return f"{min(xs):.{n}f}{sep}{max(xs):.{n}f}"


def _abs_rng(xs, n=1):
    a = sorted(abs(x) for x in xs)
    return f"{a[0]:.{n}f}~{a[-1]:.{n}f}"


# ------------------------------------------------------------------ P 块
def render_all(m):
    cv, fit = m["cv"], m["cv_fit"]
    red, ox = m["lsv"]["red"], m["lsv"]["ox"]
    eis = {s["state"]: s for s in m["eis"]["states"]}
    b = {}

    b["P12B"] = ("<p>样品数不足的项只作趋势，不写“显著”；机制判断均为推测，"
                 "需界面表征验证。</p>")

    b["P21"] = ("<p>CV/EIS 用 Na‖HC 扣电：金属钠为参比/对电极，自制硬碳极片为工作电极，"
                f"负载 {m['project']['hc_mg']} mg，面积 {m['project']['area_cm2']} cm²。"
                "LSV 用 Na‖不锈钢，测电解液本征窗口，不含硬碳。两组仅电解液不同："
                "STD 为基础醚类电解液，实验组加 1 wt% PBSF。</p>")

    b["P22"] = ("<p>东华 DH7006B，25±1 ℃、湿度 &lt;10% RH。CV 0.01~2.0 V；"
                "EIS 100 kHz~0.01 Hz、10 点/十倍频、5 mV RMS、开路电位；LSV 0.5 mV/s。"
                "电流按 1 cm² 归一化。</p>")

    b["P23"] = "<p>测试参数与数据处理口径见表 2。</p>"

    b["P23B"] = ("<p>原始 .dat 为私有格式，用项目内解码器读取，并与软件导出的 .txt 对账："
                 "CV 的 1% PBSF 文件 72,710 个匹配点，电位偏差中位 0.03 mV、99% 分位 0.8 mV；"
                 "LSV 还原文件 2,159 个匹配点，99% 分位 0.5 mV。原始文件只读。</p>")

    n = m["n"]
    b["P24"] = (f"<p>CV 每条件 {n['cv']} 颗、EIS {n['eis']} 颗、LSV {n['lsv']} 颗；"
                f"EIS 四状态各测一次，共 {n['eis_total']} 条谱。"
                "CV/EIS 不足以做统计检验，LSV 可给极差。</p>")

    # 3.1 CV
    dipa = cv["dipa_pct"]
    depa = cv["depa_mV"]
    gap_diff = [round(a) - round(b) for a, b in zip(cv["gap_std_mV"], cv["gap_pbsf_mV"])]
    dipc_last = (abs(cv["ipc_pbsf"][-1]) / abs(cv["ipc_std"][-1]) - 1) * 100
    b["P31"] = (
        f"<p>随扫描速率从 {cv['rates'][0]:g} 升到 {cv['rates'][-1]:g} mV/s，"
        f"STD 峰电流 {_f(cv['ipa_std'][0],2)}→{_f(cv['ipa_std'][-1],2)} mA·cm⁻²、"
        f"峰位 {_f(cv['epa_std'][0],1)}→{_f(cv['epa_std'][-1],1)} mV；"
        f"PBSF {_f(cv['ipa_pbsf'][0],2)}→{_f(cv['ipa_pbsf'][-1],2)} mA·cm⁻²、"
        f"{_f(cv['epa_pbsf'][0],1)}→{_f(cv['epa_pbsf'][-1],1)} mV。"
        f"两组峰电流差 {_sgn(min(dipa))}%~{_sgn(max(dipa))}%，"
        f"峰位差 {_abs_rng(depa)} mV（PBSF 更低），"
        f"峰位差（氧化峰−还原支最低点）小 {_f(min(gap_diff),0)}~{_f(max(gap_diff),0)} mV。"
        "方向一致，但幅度很小。</p>"
        f"<p>还原支 0.01 V 电流：STD {_f(cv['ipc_std'][0],2)}→{_f(cv['ipc_std'][-1],2)} mA·cm⁻²，"
        f"PBSF {_f(cv['ipc_pbsf'][0],2)}→{_f(cv['ipc_pbsf'][-1],2)}；"
        f"1 mV/s 时 PBSF 幅值高 {_f(dipc_last)}%。回线形状未变，说明 PBSF 没有改变主反应路径。</p>")

    # 3.2 Randles-Sevcik
    fa, fc = fit["anodic"], fit["cathodic"]
    dKa = (fa["K_pbsf"] / fa["K_std"] - 1) * 100
    dKc = (abs(fc["K_pbsf"]) / abs(fc["K_std"]) - 1) * 100
    Da_s, Da_p = round(fa["D_std"] * 1e13, 2), round(fa["D_pbsf"] * 1e13, 2)
    Dc_s, Dc_p = round(fc["D_std"] * 1e13, 2), round(fc["D_pbsf"] * 1e13, 2)
    dDa = (Da_p / Da_s - 1) * 100
    dDc = (Dc_p / Dc_s - 1) * 100
    b["P32"] = (
        "<p>图 1c 的 I<sub>p</sub>–v<sup>1/2</sup> 线性良好："
        f"STD 的 K<sub>a</sub>={_f(fa['K_std']) }、K<sub>c</sub>={_f(fc['K_std'])}，"
        f"R²={fa['R2_std']:.3f}/{fc['R2_std']:.3f}；"
        f"PBSF 为 {_f(fa['K_pbsf'])}/{_f(fc['K_pbsf'])}，"
        f"R²={fa['R2_pbsf']:.3f}/{fc['R2_pbsf']:.3f}。"
        f"PBSF 的 K 高 {_f(dKa)}%/{_f(dKc)}%。</p>"
        "<p>按 I<sub>p</sub>=2.69×10⁵ n<sup>3/2</sup>ACD<sup>1/2</sup>v<sup>1/2</sup>，"
        "取 n=1、A=1 cm²、C=1 mol·cm⁻³，得 D<sub>app</sub>："
        f"STD {fa['D_std']*1e13:.2f}/{fc['D_std']*1e13:.2f}×10⁻¹³，"
        f"PBSF {fa['D_pbsf']*1e13:.2f}/{fc['D_pbsf']*1e13:.2f}×10⁻¹³ cm²·s⁻¹，"
        f"高 {_f(dDa)}%/{_f(dDc)}%。C 为参考图折算口径，D<sub>app</sub> 只做相对比较；"
        "CV 仅 1 颗，K/D 差异与样品波动同量级。</p>")

    # 3.3 EIS
    rs_all = [s[g]["Rs"] for s in m["eis"]["states"] for g in ("STD", "PBSF")]
    rf_all = [s[g]["Rf"] for s in m["eis"]["states"] for g in ("STD", "PBSF")]
    rct_all = [s[g]["Rct"] for s in m["eis"]["states"] for g in ("STD", "PBSF")]
    r3_all = [s[g].get("R3") for s in m["eis"]["states"] for g in ("STD", "PBSF") if s[g].get("R3") is not None]
    rmse_all = [s[g]["rmse"] for s in m["eis"]["states"] for g in ("STD", "PBSF")]
    a_all = [s[g]["alpha_ct"] for s in m["eis"]["states"] for g in ("STD", "PBSF")]
    s1, s3, s50 = eis["0.1C-1"], eis["0.1C-3"], eis["1C-50"]
    dRf = [s1["PBSF"]["Rf"] - s1["STD"]["Rf"], s3["PBSF"]["Rf"] - s3["STD"]["Rf"]]
    dRct = [(s1["PBSF"]["Rct"] / s1["STD"]["Rct"] - 1) * 100,
            (s3["PBSF"]["Rct"] / s3["STD"]["Rct"] - 1) * 100]
    b["P33"] = (
        f"<p>图 2 为四个阶段，EIS 采用三元 RQ 模型（R<sub>s</sub> + R<sub>f</sub>Q<sub>f</sub> + R<sub>ct</sub>Q<sub>ct</sub> + R<sub>3</sub>Q<sub>3</sub>）。"
        f"共同特征：高频截距 R<sub>s</sub>≈{_f(min(rs_all),1)}~{_f(max(rs_all),1)} Ω，"
        f"小膜弧 R<sub>f</sub> {_f(min(rf_all),1)}~{_f(max(rf_all),1)} Ω，"
        f"主压扁弧 R<sub>ct</sub> {_f(min(rct_all),0)}~{_f(max(rct_all),0)} Ω"
        + (f"，第三 RQ 的 R<sub>3</sub> {_f(min(r3_all),0)}~{_f(max(r3_all),0)} Ω" if r3_all else "") +
        f"；三元 RQ 相对误差 {_f(min(rmse_all)*100)}%~{_f(max(rmse_all)*100)}%，"
        f"α<sub>ct</sub> {_rng(a_all,2)}。R<sub>3</sub> 只作低频第三过程的经验描述，不单独归因于某一种界面反应。</p>"
        f"<p>化成段（0.1C 第 1/3 圈）PBSF 的 R<sub>f</sub> {_f(s1['PBSF']['Rf'],2)}/{_f(s3['PBSF']['Rf'],2)} Ω、"
        f"R<sub>ct</sub> {_f(s1['PBSF']['Rct'],0)}/{_f(s3['PBSF']['Rct'],0)} Ω，"
        f"比 STD 高 {_f(min(dRf),1)}~{_f(max(dRf),1)} Ω 与 {_f(min(dRct),0)}%~{_f(max(dRct),0)}%。"
        f"1C 第 50 圈 R<sub>ct</sub> {_f(s50['PBSF']['Rct'],0)} vs {_f(s50['STD']['Rct'],0)} Ω、"
        f"R<sub>f</sub> {_f(s50['PBSF']['Rf'],2)} vs {_f(s50['STD']['Rf'],2)} Ω，基本打平。"
        f"R<sub>s</sub> 全程 {_f(min(rs_all),2)}~{_f(max(rs_all),2)} Ω。</p>")

    b["P33B"] = ("<p>四个状态均在开路下测，荷电状态未记录；"
                 "R<sub>ct</sub> 从 0.1C 的千欧级降到 1C 的数百欧，"
                 "R<sub>3</sub> 的平行样波动较大，跨阶段只作趋势，同阶段比较才有效。</p>")

    # 3.4 LSV 还原
    b["P34"] = (
        f"<p>图 3 为还原 LSV。两组在约 {_f(red['STD']['Eh'],2)} V 出还原台阶，"
        f"半波电位 {_f(red['STD']['Eh'],3)} V（STD）vs {_f(red['PBSF']['Eh'],3)} V（PBSF），"
        f"差 {_f(abs(red['dEh_mV']),0)} mV，落在样品极差内。"
        f"平台电流 {_f(red['STD']['Ipl'],4)} vs {_f(red['PBSF']['Ipl'],4)} mA·cm⁻²，"
        f"幅值高 {_f(red['dIpl_pct'],0)}%；0.85 V 处 {_f(red['STD']['I85'],4)} vs {_f(red['PBSF']['I85'],4)}，"
        f"高 {_f(red['dI85_pct'],0)}%。三颗样品方向一致。</p>")

    # 3.5 LSV 氧化
    spike_hi = round(ox["spike_max"] / 10) * 10
    b["P35"] = (
        f"<p>STD 在 4.0 V 前电流 &lt;0.02 mA·cm⁻²，起始 {_f(ox['STD']['Eox'],3)} V；"
        f"4.5/5.0/5.4 V 中位 {_f(ox['STD']['I45'],2)}/{_f(ox['STD']['I50'],2)}/{_f(ox['STD']['I54'],2)} mA·cm⁻²，"
        f"曲线平滑。PBSF 起始 {_f(ox['PBSF']['Eox'],3)} V（早 {_f(abs(ox['dEox_mV']),0)} mV），"
        f"4.5 V {_f(ox['PBSF']['I45'],2)}（约 {_f(ox['ratio45'])} 倍）、"
        f"5.0 V {_f(ox['PBSF']['I50'],2)}、5.4 V {_f(ox['PBSF']['I54'],2)}；"
        f"4.6 V 以上多次出现 {_f(ox['spike_min'],0)}~{_f(spike_hi,0)} mA·cm⁻² 尖峰并伴随骤降，"
        f"三颗离散 {_f(ox['PBSF']['I54_range'][0],2)}~{_f(ox['PBSF']['I54_range'][1],2)}。</p>")

    # 3.6 横向对比
    b["P36"] = (
        f"<p>表 8 把三类测试并在一起。CV/EIS 的差异都很小，且方向随阶段变；"
        f"真正稳的是 LSV：还原平台 +{_f(red['dIpl_pct'],0)}%、"
        f"4.5 V 氧化约 {_f(ox['ratio45'])} 倍，三颗方向一致。"
        "5.4 V 氧化离散太大，不下结论。</p>")

    # 4.1 核心结论
    b["P41"] = (
        "<ul>"
        f"<li><b>CV</b>：峰电流差 {_sgn(min(dipa))}%~{_sgn(max(dipa))}%，"
        f"峰位低 {_abs_rng(depa)} mV，峰位差小 {_f(min(gap_diff),0)}~{_f(max(gap_diff),0)} mV；主反应路径没变。</li>"
        f"<li><b>动力学</b>：K 高 {_f(dKa)}%/{_f(dKc)}%，D<sub>app</sub> 高 {_f(dDa)}%/{_f(dDc)}%；"
        "CV 单颗，只能算趋势。</li>"
        f"<li><b>EIS</b>：化成段 R<sub>f</sub>/R<sub>ct</sub> 略高（{_f(min(dRf),1)}~{_f(max(dRf),1)} Ω、"
        f"{_f(min(dRct),0)}%~{_f(max(dRct),0)}%），1C 50 圈打平"
        f"（{_f(s50['PBSF']['Rct'],0)} vs {_f(s50['STD']['Rct'],0)} Ω）；膜没有持续增厚。</li>"
        f"<li><b>还原 LSV</b>：半波不变，平台电流 +{_f(red['dIpl_pct'],0)}%，三颗一致——最像成膜剂。</li>"
        f"<li><b>氧化 LSV</b>：起始早 {_f(abs(ox['dEox_mV']),0)} mV，4.5 V 约 {_f(ox['ratio45'])} 倍，"
        "4.6 V 以上尖峰；阳极窗口没改善。</li>"
        "<li><b>总评</b>：PBSF 是成膜型添加剂，不是高电压稳定剂；动力学收益很小。</li>"
        "</ul>")

    b["P42D"] = "<p>以上均为推测，缺 XPS/FTIR/TOF-SIMS 与 DRT 证据。</p>"

    b["P51"] = (
        "<p>三类测试、两种电解液：CV 峰电流/峰位基本重合，"
        f"K/D<sub>app</sub> 略高 {_f(min(dKa,dKc,dDa,dDc))}%~{_f(max(dKa,dKc,dDa,dDc))}%；"
        "EIS 化成段略增、1C 50 圈打平；"
        f"还原 LSV +{_f(red['dIpl_pct'],0)}%；氧化 LSV 4.5 V 约 {_f(ox['ratio45'])} 倍、"
        "4.6 V 以上尖峰。结论：PBSF 参与成膜，动力学收益有限，阳极稳定性不足。</p>")

    b["PAPP1"] = "<p>本次分析使用的原始文件见表 A1。</p>"
    b["PAPP2"] = ("<p>.dat 为私有二进制：CV/LSV 每 142 字节一条记录含 2 点；"
                  "EIS 每 584 字节一页含 2 点。解码按“时间连续 + 电位连续”重建扫描链，"
                  "跨过页间填充记录。与软件 txt 对账：CV 72,710 点电位偏差中位 0.03 mV、"
                  "99% 分位 0.8 mV；LSV 2,159 点 99% 分位 0.5 mV。原始文件只读；"
                  "脚本在报告目录 <code>tools/</code> 下。</p>")
    b["PAPP3"] = ("<ul>"
                  "<li><b>CV</b>：氧化峰取 0.05~0.6 V 最大电流，还原支取 0.005~0.6 V 最小电流。</li>"
                  "<li><b>Randles–Sevcik</b>：I<sub>p</sub>=2.69×10⁵ n<sup>3/2</sup>ACD<sup>1/2</sup>v<sup>1/2</sup>；"
                  "n=1、A=1 cm²、C=1 mol·cm⁻³；K 为 I<sub>p</sub>–v<sup>1/2</sup> 斜率，D<sub>app</sub> 由 K 反算。</li>"
                  "<li><b>EIS</b>：Z=R<sub>s</sub>+R<sub>f</sub>/(1+(jωτ<sub>f</sub>)<sup>αf</sup>)+"
                  "R<sub>ct</sub>/(1+(jωτ<sub>ct</sub>)<sup>αct</sup>)，相对误差加权 CNLS。</li>"
                  "<li><b>LSV</b>：半波取平台电流 50%；平台取 0.1~0.3 V 中位数；"
                  "起始取电流首次 &gt;0.5 mA·cm⁻²；特征电流取 ±30 mV 中位数。</li>"
                  "</ul>")
    return b


# ------------------------------------------------------------------ 表格
def tables(m):
    cv, fit = m["cv"], m["cv_fit"]
    red, ox = m["lsv"]["red"], m["lsv"]["ox"]
    eis = {s["state"]: s for s in m["eis"]["states"]}
    t = {}

    t["1"] = ("<table><thead><tr><th>项目</th><th>CV / EIS</th><th>LSV</th></tr></thead><tbody>"
              "<tr><td class=\"l\">电池</td><td class=\"c\">Na‖HC 扣电</td><td class=\"c\">Na‖不锈钢</td></tr>"
              "<tr><td class=\"l\">工作电极</td><td class=\"c\">硬碳，6.78 mg</td><td class=\"c\">不锈钢片</td></tr>"
              "<tr><td class=\"l\">面积</td><td class=\"c\">1 cm²</td><td class=\"c\">1 cm²</td></tr>"
              "<tr><td class=\"l\">电解液</td><td class=\"c\">醚类 + 钠盐（STD）/ +1 wt% PBSF</td><td class=\"c\">同左</td></tr>"
              "<tr><td class=\"l\">目的</td><td class=\"c\">界面与动力学</td><td class=\"c\">电解液稳定性</td></tr>"
              "</tbody></table>")

    t["2"] = ("<table><colgroup><col style=\"width:14%\"><col style=\"width:40%\"><col style=\"width:46%\"></colgroup>"
              "<thead><tr><th>项目</th><th>参数</th><th>口径</th></tr></thead><tbody>"
              "<tr><td class=\"l\">CV</td><td class=\"c\">六档扫描速率；每档 2 个完整循环</td>"
              "<td class=\"c\">取最后一圈；氧化峰取 0.05~0.6 V 最大电流，还原支取 0.005~0.6 V 最小电流</td></tr>"
              "<tr><td class=\"l\">EIS</td><td class=\"c\">100 kHz~0.01 Hz；5 mV RMS</td>"
              "<td class=\"c\">R<sub>s</sub>+R<sub>f</sub>Q<sub>f</sub>+R<sub>ct</sub>Q<sub>ct</sub>，CNLS 相对误差加权</td></tr>"
              "<tr><td class=\"l\">LSV-还原</td><td class=\"c\">OCV→0.01 V；0.5 mV/s；n=3</td>"
              "<td class=\"c\">半波电位取平台电流 50%；平台电流取 0.1~0.3 V 中位数</td></tr>"
              "<tr><td class=\"l\">LSV-氧化</td><td class=\"c\">OCV→5.5 V；0.5 mV/s；n=3</td>"
              "<td class=\"c\">起始电位取电流首次 &gt;0.5 mA·cm⁻²；特征电流取 ±30 mV 中位数</td></tr>"
              "</tbody></table>")

    t["3"] = ("<table><thead><tr><th>样品</th><th>电解液</th><th>CV</th><th>EIS</th><th>LSV 还原</th><th>LSV 氧化</th></tr></thead><tbody>"
              "<tr><td class=\"l\">STD</td><td class=\"c\">基础</td><td class=\"c\">1</td><td class=\"c\">2</td><td class=\"c\">3</td><td class=\"c\">3</td></tr>"
              "<tr><td class=\"l\">1% PBSF</td><td class=\"c\">基础 + 1 wt% PBSF</td><td class=\"c\">1</td><td class=\"c\">2</td><td class=\"c\">3</td><td class=\"c\">3</td></tr>"
              "</tbody></table>")

    rows = []
    for i, r in enumerate(cv["rates"]):
        rows.append(f"<tr><td class=\"l\">{r:.1f}</td>"
                    f"<td class=\"c\">{cv['ipa_std'][i]:.3f}</td><td class=\"c\">{cv['epa_std'][i]:.1f}</td>"
                    f"<td class=\"c\">{cv['ipa_pbsf'][i]:.3f}</td><td class=\"c\">{cv['epa_pbsf'][i]:.1f}</td>"
                    f"<td class=\"c\">{cv['dipa_pct'][i]:+.1f}</td><td class=\"c\">{cv['depa_mV'][i]:+.1f}</td></tr>")
    t["4"] = ("<table><thead><tr><th>扫描速率 / (mV·s⁻¹)</th><th>STD I<sub>pa</sub></th><th>STD E<sub>pa</sub> / mV</th>"
              "<th>PBSF I<sub>pa</sub></th><th>PBSF E<sub>pa</sub> / mV</th><th>ΔI<sub>pa</sub> / %</th><th>ΔE<sub>pa</sub> / mV</th>"
              "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>")

    fa, fc = fit["anodic"], fit["cathodic"]
    t["5"] = ("<table><thead><tr><th>参数</th><th>STD</th><th>1% PBSF</th><th>差异</th></tr></thead><tbody>"
              f"<tr><td class=\"l\">K<sub>a</sub> / (mA·(V·s⁻¹)<sup>−1/2</sup>)</td><td class=\"c\">{fa['K_std']:.1f}</td><td class=\"c\">{fa['K_pbsf']:.1f}</td><td class=\"c\">+{(fa['K_pbsf']/fa['K_std']-1)*100:.1f}%</td></tr>"
              f"<tr><td class=\"l\">R²<sub>a</sub></td><td class=\"c\">{fa['R2_std']:.3f}</td><td class=\"c\">{fa['R2_pbsf']:.3f}</td><td class=\"c\">—</td></tr>"
              f"<tr><td class=\"l\">K<sub>c</sub> / (mA·(V·s⁻¹)<sup>−1/2</sup>)</td><td class=\"c\">{fc['K_std']:.1f}</td><td class=\"c\">{fc['K_pbsf']:.1f}</td><td class=\"c\">+{(abs(fc['K_pbsf'])/abs(fc['K_std'])-1)*100:.1f}%</td></tr>"
              f"<tr><td class=\"l\">R²<sub>c</sub></td><td class=\"c\">{fc['R2_std']:.3f}</td><td class=\"c\">{fc['R2_pbsf']:.3f}</td><td class=\"c\">—</td></tr>"
              f"<tr><td class=\"l\">D<sub>app,a</sub> / (10⁻¹³ cm²·s⁻¹)</td><td class=\"c\">{fa['D_std']*1e13:.2f}</td><td class=\"c\">{fa['D_pbsf']*1e13:.2f}</td><td class=\"c\">+{(round(fa['D_pbsf']*1e13,2)/round(fa['D_std']*1e13,2)-1)*100:.1f}%</td></tr>"
              f"<tr><td class=\"l\">D<sub>app,c</sub> / (10⁻¹³ cm²·s⁻¹)</td><td class=\"c\">{fc['D_std']*1e13:.2f}</td><td class=\"c\">{fc['D_pbsf']*1e13:.2f}</td><td class=\"c\">+{(round(fc['D_pbsf']*1e13,2)/round(fc['D_std']*1e13,2)-1)*100:.1f}%</td></tr>"
              "</tbody></table>")

    names = {"0.1C-1": "0.1C 第 1 圈", "0.1C-3": "0.1C 第 3 圈",
             "1C-1": "1C 第 1 圈", "1C-50": "1C 第 50 圈"}
    rows = []
    for st, label in names.items():
        s = eis[st]
        for i, (key, unit) in enumerate([("Rs", "R<sub>s</sub>"), ("Rf", "R<sub>f</sub>"),
                                         ("Rct", "R<sub>ct</sub>"), ("R3", "R<sub>3</sub>")]):
            a, b = s["STD"][key], s["PBSF"][key]
            if key in ("Rct", "R3"):
                a, b = round(a), round(b)
                fmt = ".0f"
            else:
                fmt = ".2f"
            diff = f"{b - a:+.2f}" if key not in ("Rct", "R3") else f"{b - a:+.0f}"
            first = f"<td class=\"l\" rowspan=\"4\">{label}</td>" if i == 0 else ""
            rows.append(f"<tr>{first}<td class=\"c\">{unit} / Ω</td>"
                        f"<td class=\"c\">{a:{fmt}}</td><td class=\"c\">{b:{fmt}}</td>"
                        f"<td class=\"c\">{diff}</td></tr>")
    t["6"] = ("<table><thead><tr><th>状态</th><th>参数</th><th>STD</th><th>1% PBSF</th><th>差异</th></tr></thead><tbody>"
              + "".join(rows) + "</tbody></table>")

    t["7"] = ("<table><thead><tr><th>指标</th><th>STD</th><th>1% PBSF</th><th>差异</th></tr></thead><tbody>"
              f"<tr><td class=\"l\">还原半波电位 / V</td><td class=\"c\">{red['STD']['Eh']:.3f}</td><td class=\"c\">{red['PBSF']['Eh']:.3f}</td><td class=\"c\">{red['dEh_mV']:+.0f} mV</td></tr>"
              f"<tr><td class=\"l\">还原平台电流 / (mA·cm⁻²)</td><td class=\"c\">{red['STD']['Ipl']:.4f}</td><td class=\"c\">{red['PBSF']['Ipl']:.4f}</td><td class=\"c\">+{red['dIpl_pct']:.0f}%</td></tr>"
              f"<tr><td class=\"l\">0.85 V 还原电流 / (mA·cm⁻²)</td><td class=\"c\">{red['STD']['I85']:.4f}</td><td class=\"c\">{red['PBSF']['I85']:.4f}</td><td class=\"c\">+{red['dI85_pct']:.0f}%</td></tr>"
              f"<tr><td class=\"l\">氧化起始电位 / V</td><td class=\"c\">{ox['STD']['Eox']:.3f}</td><td class=\"c\">{ox['PBSF']['Eox']:.3f}</td><td class=\"c\">{ox['dEox_mV']:+.0f} mV</td></tr>"
              f"<tr><td class=\"l\">4.5 V 氧化电流 / (mA·cm⁻²)</td><td class=\"c\">{ox['STD']['I45']:.2f}</td><td class=\"c\">{ox['PBSF']['I45']:.2f}</td><td class=\"c\">+{(ox['ratio45']-1)*100:.0f}%</td></tr>"
              f"<tr><td class=\"l\">5.0 V 氧化电流 / (mA·cm⁻²)</td><td class=\"c\">{ox['STD']['I50']:.2f}</td><td class=\"c\">{ox['PBSF']['I50']:.2f}</td><td class=\"c\">+{(ox['ratio50']-1)*100:.0f}%</td></tr>"
              f"<tr><td class=\"l\">5.4 V 氧化电流 / (mA·cm⁻²)</td><td class=\"c\">{ox['STD']['I54']:.2f}</td><td class=\"c\">{ox['PBSF']['I54']:.2f}</td><td class=\"c\">+{(ox['ratio54']-1)*100:.0f}%</td></tr>"
              "</tbody></table>")

    s50 = eis["1C-50"]
    t["8"] = ("<table><thead><tr><th>指标</th><th>STD</th><th>1% PBSF</th><th>差异</th><th>判断</th></tr></thead><tbody>"
              f"<tr><td class=\"l\">CV 峰电流（1 mV/s）</td><td class=\"c\">{cv['ipa_std'][-1]:.3f}</td><td class=\"c\">{cv['ipa_pbsf'][-1]:.3f}</td><td class=\"c\">{cv['dipa_pct'][-1]:+.1f}%</td><td class=\"c\">持平</td></tr>"
              f"<tr><td class=\"l\">CV 峰位（1 mV/s）/ mV</td><td class=\"c\">{cv['epa_std'][-1]:.1f}</td><td class=\"c\">{cv['epa_pbsf'][-1]:.1f}</td><td class=\"c\">{cv['depa_mV'][-1]:+.1f} mV</td><td class=\"c\">PBSF 略低</td></tr>"
              f"<tr><td class=\"l\">K<sub>a</sub></td><td class=\"c\">{fa['K_std']:.1f}</td><td class=\"c\">{fa['K_pbsf']:.1f}</td><td class=\"c\">+{(fa['K_pbsf']/fa['K_std']-1)*100:.1f}%</td><td class=\"c\">略高</td></tr>"
              f"<tr><td class=\"l\">D<sub>app,a</sub> / 10⁻¹³ cm²·s⁻¹</td><td class=\"c\">{fa['D_std']*1e13:.2f}</td><td class=\"c\">{fa['D_pbsf']*1e13:.2f}</td><td class=\"c\">+{(round(fa['D_pbsf']*1e13,2)/round(fa['D_std']*1e13,2)-1)*100:.1f}%</td><td class=\"c\">略高</td></tr>"
              f"<tr><td class=\"l\">EIS R<sub>ct</sub>（1C 50 圈）/ Ω</td><td class=\"c\">{s50['STD']['Rct']:.0f}</td><td class=\"c\">{s50['PBSF']['Rct']:.0f}</td><td class=\"c\">{(round(s50['PBSF']['Rct'])/round(s50['STD']['Rct'])-1)*100:+.1f}%</td><td class=\"c\">持平</td></tr>"
              f"<tr><td class=\"l\">EIS R<sub>f</sub>（1C 50 圈）/ Ω</td><td class=\"c\">{s50['STD']['Rf']:.2f}</td><td class=\"c\">{s50['PBSF']['Rf']:.2f}</td><td class=\"c\">{s50['PBSF']['Rf']-s50['STD']['Rf']:+.2f}</td><td class=\"c\">略低</td></tr>"
              f"<tr><td class=\"l\">EIS R<sub>3</sub>（1C 50 圈）/ Ω</td><td class=\"c\">{s50['STD'].get('R3',0):.0f}</td><td class=\"c\">{s50['PBSF'].get('R3',0):.0f}</td><td class=\"c\">{s50['PBSF'].get('R3',0)-s50['STD'].get('R3',0):+.0f}</td><td class=\"c\">经验项</td></tr>"
              f"<tr><td class=\"l\">还原平台电流 / (mA·cm⁻²)</td><td class=\"c\">{red['STD']['Ipl']:.4f}</td><td class=\"c\">{red['PBSF']['Ipl']:.4f}</td><td class=\"c\">+{red['dIpl_pct']:.0f}%</td><td class=\"c\">成膜增强</td></tr>"
              f"<tr><td class=\"l\">4.5 V 氧化电流 / (mA·cm⁻²)</td><td class=\"c\">{ox['STD']['I45']:.2f}</td><td class=\"c\">{ox['PBSF']['I45']:.2f}</td><td class=\"c\">+{(ox['ratio45']-1)*100:.0f}%</td><td class=\"c\">更易氧化</td></tr>"
              "</tbody></table>")

    t["A1"] = ("<table><colgroup><col style=\"width:13%\"><col style=\"width:60%\"><col style=\"width:27%\"></colgroup>"
               "<thead><tr><th>类型</th><th>目录 / 文件</th><th>说明</th></tr></thead><tbody>"
               "<tr><td class=\"l\">CV</td><td class=\"c\">CV-自做HC（PBSF）/…/STD 的 3.dat；1%PBSF 的 1.dat 与 .txt</td><td class=\"c\">每条件 1 颗；六档扫描速率</td></tr>"
               "<tr><td class=\"l\">EIS</td><td class=\"c\">EIS-PBSF/PBSF/2026.9.29/ 下 16 个 .dat</td><td class=\"c\">四状态 × 2 电解液 × 2 平行样</td></tr>"
               "<tr><td class=\"l\">LSV</td><td class=\"c\">LSV-PBSF/PBSF/2026.9.28/ 下 12 个 .dat</td><td class=\"c\">还原/氧化 × 2 电解液 × 3 颗</td></tr>"
               "</tbody></table>")
    return t
