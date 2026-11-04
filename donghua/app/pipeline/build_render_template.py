# -*- coding: utf-8 -*-
"""从定稿报告抽取 HTML 外壳，生成带块位的渲染模板。

用法：python build_render_template.py
输入：../report_src.html
输出：报告渲染模板.html
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "report_src.html")
OUT = os.path.join(HERE, "报告渲染模板.html")

BODY = r'''<h1 class="doc-title">{{DOC_TITLE}}</h1>
<p class="doc-sub">{{DOC_SUBTITLE}}</p>
<div class="doc-meta">{{DOC_META_SPANS}}</div>
<div class="note"><b>数据口径　</b>{{DOC_NOTE}}</div>
{{TOC_TREE}}

<h1 id="sec-1" class="first">1　实验目的</h1>
<h2 id="sec-1-1">1.1　整体目标</h2>
<!--BLOCK:L11-->

<h2 id="sec-1-2">1.2　验证项</h2>
<!--BLOCK:L12-->
<!--BLOCK:P12B-->

<h1 id="sec-2">2　实验方法</h1>
<h2 id="sec-2-1">2.1　电池体系与样品</h2>
<!--BLOCK:P21-->
<!--TABLE:1-->  <!-- 电池体系 -->

<h2 id="sec-2-2">2.2　仪器与测试条件</h2>
<!--BLOCK:P22-->

<h2 id="sec-2-3">2.3　工步与数据口径</h2>
<!--BLOCK:P23-->
<!--TABLE:2-->  <!-- 测试项目与口径 -->
<!--BLOCK:P23B-->

<h2 id="sec-2-4">2.4　样品数</h2>
<!--BLOCK:P24-->
<!--TABLE:3-->  <!-- 样品数 -->

<h1 id="sec-3">3　结果与讨论</h1>
<h2 id="sec-3-1">3.1　CV：峰电流与峰位</h2>
<!--BLOCK:L31-->
<!--FIGURE:1-->  <!-- CV 回线 + Randles-Sevcik -->
<!--BLOCK:P31-->
<!--TABLE:4-->  <!-- CV 峰电流与峰位 -->
<!--BLOCK:L31B-->

<h2 id="sec-3-2">3.2　Randles–Sevcik：K 与 D_app</h2>
<!--BLOCK:P32-->
<!--TABLE:5-->  <!-- Randles-Sevcik 拟合 -->
<!--BLOCK:L32-->

<h2 id="sec-3-3">3.3　EIS：Rs / Rf / Rct</h2>
<!--BLOCK:P33-->
<!--FIGURE:2-->  <!-- 四状态 Nyquist -->
<!--BLOCK:P33B-->
<!--TABLE:6-->  <!-- EIS 拟合 -->
<!--BLOCK:L33-->

<h2 id="sec-3-4">3.4　LSV 还原：成膜区</h2>
<!--BLOCK:P34-->
<div class="figrow">
<!--FIGURE:3-->  <!-- 还原 LSV -->
<!--FIGURE:4-->  <!-- 氧化 LSV -->
</div>
<!--BLOCK:L34-->

<h2 id="sec-3-5">3.5　LSV 氧化：阳极边界</h2>
<!--BLOCK:P35-->
<!--TABLE:7-->  <!-- LSV 特征值 -->
<!--BLOCK:L35-->

<h2 id="sec-3-6">3.6　横向对比</h2>
<!--BLOCK:P36-->
<!--TABLE:8-->  <!-- 关键指标横向对比 -->
<!--BLOCK:L36-->

<h1 id="sec-4">4　结论与机制</h1>
<h2 id="sec-4-1">4.1　核心结论</h2>
<!--BLOCK:P41-->

<h2 id="sec-4-2">4.2　机制判断</h2>
<!--BLOCK:L42A-->
<!--BLOCK:L42B-->
<!--BLOCK:L42C-->
<!--BLOCK:P42D-->

<h2 id="sec-4-3">4.3　下一步</h2>
<!--BLOCK:L43A-->
<!--BLOCK:L43B-->
<!--BLOCK:L43C-->
<!--BLOCK:L43D-->

<h1 id="sec-5">5　总结</h1>
<h2 id="sec-5-1">5.1　结论与局限</h2>
<!--BLOCK:P51-->
<!--BLOCK:L51-->

<h2 id="sec-5-2">5.2　应用判断</h2>
<!--BLOCK:L52-->

<h1 id="sec-appendix">附录　数据与口径</h1>
<h2 id="app-1">A.1　数据文件</h2>
<!--BLOCK:PAPP1-->
<!--TABLE:A1-->  <!-- 原始文件 -->

<h2 id="app-2">A.2　解码与核验</h2>
<!--BLOCK:PAPP2-->

<h2 id="app-3">A.3　计算口径</h2>
<!--BLOCK:PAPP3-->
'''


def main():
    html = open(SRC, encoding="utf-8").read()
    head, rest = html.split('<main class="sheet" id="doc">', 1)
    tail = rest.split("</main>", 1)[1]
    out = head + '<main class="sheet" id="doc">\n' + BODY + '</main>\n' + tail
    open(OUT, "w", encoding="utf-8").write(out)
    blocks = re.findall(r"<!--BLOCK:([A-Z0-9]+)-->", out)
    figs = re.findall(r"<!--FIGURE:([0-9]+)-->", out)
    tabs = re.findall(r"<!--TABLE:([A-Z0-9]+)-->", out)
    print("written:", OUT)
    print("blocks:", len(blocks), "figures:", len(figs), "tables:", len(tabs))


if __name__ == "__main__":
    main()
