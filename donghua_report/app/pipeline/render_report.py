# -*- coding: utf-8 -*-
"""渲染：report_data.json + 报告渲染模板.html → report.html + report.pdf。"""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

TOC = '''<nav class="toc"><h2>目录</h2><ul>
<li class="l1"><a href="#sec-1">1　实验目的</a><ul>
<li class="l2"><a href="#sec-1-1">1.1　整体目标</a></li>
<li class="l2"><a href="#sec-1-2">1.2　验证项</a></li></ul></li>
<li class="l1"><a href="#sec-2">2　实验方法</a><ul>
<li class="l2"><a href="#sec-2-1">2.1　电池体系与样品</a></li>
<li class="l2"><a href="#sec-2-2">2.2　仪器与测试条件</a></li>
<li class="l2"><a href="#sec-2-3">2.3　工步与数据口径</a></li>
<li class="l2"><a href="#sec-2-4">2.4　样品数</a></li></ul></li>
<li class="l1"><a href="#sec-3">3　结果与讨论</a><ul>
<li class="l2"><a href="#sec-3-1">3.1　CV：峰电流与峰位</a></li>
<li class="l2"><a href="#sec-3-2">3.2　Randles–Sevcik：K 与 D<sub>app</sub></a></li>
<li class="l2"><a href="#sec-3-3">3.3　EIS：Rs / Rf / Rct</a></li>
<li class="l2"><a href="#sec-3-4">3.4　LSV 还原：成膜区</a></li>
<li class="l2"><a href="#sec-3-5">3.5　LSV 氧化：阳极边界</a></li>
<li class="l2"><a href="#sec-3-6">3.6　横向对比</a></li></ul></li>
<li class="l1"><a href="#sec-4">4　结论与机制</a><ul>
<li class="l2"><a href="#sec-4-1">4.1　核心结论</a></li>
<li class="l2"><a href="#sec-4-2">4.2　机制判断</a></li>
<li class="l2"><a href="#sec-4-3">4.3　下一步</a></li></ul></li>
<li class="l1"><a href="#sec-5">5　总结</a><ul>
<li class="l2"><a href="#sec-5-1">5.1　结论与局限</a></li>
<li class="l2"><a href="#sec-5-2">5.2　应用判断</a></li></ul></li>
<li class="l1"><a href="#sec-appendix">附录　数据与口径</a></li>
</ul></nav>'''

FIG_CAPTIONS = {
    "1": "图 1　CV 回线（a：STD；b：1% PBSF；阴极为 2→0.01 V，阳极为 0.01→2 V）与峰电流–扫描速率平方根关系（c）。直线为线性拟合。",
    "2": "图 2　四个阶段的 Nyquist 谱（曲线：n=2 实测均值；标注：三元 RQ 拟合值）；各面板坐标范围不同，不能按图形面积比较。",
    "3": "图 3　还原 LSV（n=3；粗线为中位，细线为单样品）。箭头为扫描方向。",
    "4": "图 4　氧化 LSV（n=3 中位曲线）；单样品 4.6 V 以上有尖峰，未叠加。",
}

TABLE_TITLES = {
    "1": "表 1　电池体系",
    "2": "表 2　测试项目与口径",
    "3": "表 3　样品数",
    "4": "表 4　CV 氧化峰电流与峰位（面积 1 cm²）",
    "5": "表 5　Randles–Sevcik 拟合",
    "6": "表 6　EIS 拟合结果（n=2 均值）",
    "7": "表 7　LSV 特征值（氧化电流为中位数）",
    "8": "表 8　关键指标横向对比",
    "A1": "表 A1　原始文件",
}


def img_tag(path, base):
    full = path if os.path.isabs(path) else os.path.join(base, path.replace("/", os.sep))
    with open(full, "rb") as fh:
        b64 = base64.b64encode(fh.read()).decode("ascii")
    return f'<img src="data:image/png;base64,{b64}" alt="">'


def render(data_path, template_path, out_dir, figures_root=None,
           out_name="report.html", make_pdf=False):
    data = json.load(open(data_path, encoding="utf-8"))
    html = open(template_path, encoding="utf-8").read()
    meta = data["meta"]
    base = figures_root or out_dir

    html = html.replace("{{DOC_TITLE}}", meta["title"])
    html = html.replace("{{DOC_SUBTITLE}}", meta["subtitle"])
    html = html.replace("{{DOC_META_SPANS}}", meta["meta_spans"])
    html = html.replace("{{DOC_NOTE}}", meta["note"])
    html = html.replace("{{TOC_TREE}}", TOC)

    for bid, content in data["blocks"].items():
        html = html.replace(f"<!--BLOCK:{bid}-->", content)
    for num, path in data["figures"].items():
        fig = f'<figure>{img_tag(path, base)}<figcaption>{FIG_CAPTIONS[num]}</figcaption></figure>'
        html = html.replace(f"<!--FIGURE:{num}-->", fig)
    for num, table in data["tables"].items():
        block = f'<div class="tw"><p class="tcap">{TABLE_TITLES[num]}</p>{table}</div>'
        html = html.replace(f"<!--TABLE:{num}-->", block)

    left_b = re.findall(r"<!--BLOCK:([A-Z0-9]+)-->", html)
    left_f = re.findall(r"<!--FIGURE:([0-9]+)-->", html)
    left_t = re.findall(r"<!--TABLE:([A-Z0-9]+)-->", html)
    left_v = re.findall(r"\{\{[A-Z_]+\}\}", html)
    if left_b or left_f or left_t or left_v:
        raise RuntimeError(f"模板块未填完：{left_b} {left_f} {left_t} {left_v}")

    os.makedirs(out_dir, exist_ok=True)
    out_html = os.path.join(out_dir, out_name)
    open(out_html, "w", encoding="utf-8").write(html)

    pdf = None
    pdf_error = None
    if make_pdf:
        pdf, pdf_error = print_pdf(out_html, out_dir)
    return {"html": out_html, "pdf": pdf, "pdf_error": pdf_error,
            "size": os.path.getsize(out_html)}


def find_chrome():
    """Windows 的 Chrome/Edge 或 Linux 容器的 Chromium。"""
    cands = []
    env = os.environ.get("CHROME_BIN")
    if env:
        cands.append(env)
    for name in ("chromium", "chromium-browser", "google-chrome",
                 "google-chrome-stable", "chrome"):
        p = shutil.which(name)
        if p:
            cands.append(p)
    cands += [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    return None


def print_pdf(out_html, out_dir):
    """HTML → PDF。返回 (pdf_path, error)。找不到浏览器时明确返回原因。"""
    chrome = find_chrome()
    if not chrome:
        return None, "未找到 Chromium/Chrome（容器内请设置 CHROME_BIN）"
    out_pdf = os.path.abspath(os.path.join(out_dir, "report.pdf"))
    profile = tempfile.mkdtemp(prefix="dh-pdf-")
    try:
        cmd = [chrome, "--headless=new", "--no-sandbox", "--disable-gpu",
               "--disable-dev-shm-usage",
               "--user-data-dir=" + profile,
               "--no-first-run", "--no-default-browser-check",
               "--no-pdf-header-footer",
               "--print-to-pdf=" + out_pdf,
               "file:///" + os.path.abspath(out_html).replace("\\", "/")]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if os.path.isfile(out_pdf) and os.path.getsize(out_pdf) > 1000:
            return out_pdf, None
        msg = (r.stderr or r.stdout or "Chrome 未产出 PDF").strip()
        return None, msg[-800:]
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def make_preview(pdf_path, out_dir):
    """把 PDF 第一页渲染成 PNG，供结果区直接展示。失败时返回 None。"""
    if not pdf_path or not os.path.isfile(pdf_path):
        return None
    try:
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(pdf_path)
        img = doc[0].render(scale=2).to_pil()
        out = os.path.join(out_dir, "report_preview.png")
        img.save(out)
        return out
    except Exception:
        return None


def pdf_pages(pdf_path):
    if not pdf_path or not os.path.isfile(pdf_path):
        return None
    try:
        import pypdfium2 as pdfium
        return len(pdfium.PdfDocument(pdf_path))
    except Exception:
        try:
            import fitz
            return fitz.open(pdf_path).page_count
        except Exception:
            return None


def _print_pdf(out_html, out_dir):
    """兼容旧调用。"""
    p, _err = print_pdf(out_html, out_dir)
    return p
