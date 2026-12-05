"""东华数据集 / 报告库 / 运行台 / 问答页（从 ui_ai.py 原样抽出）。"""
from __future__ import annotations

from .css import DH_CHAT_CSS, DH_CSS, DH_RPT_CSS, DH_WORK_CSS, HOME_CSS
from .shell import BRAND, _esc, shell


# ============================================================================
# ⑨ 平台门户 / 家族外壳 / 东华数据集页（2026-10-22 并入）
# ============================================================================
DONGHUA_URL = "http://10.201.9.180:8095"
"""东华工作台原 SPA（内部 API/报告文件）。端口由 dh_service.sh 管。

★ 界面入口不要再直接跳这个地址：平台用 /donghua/workbench 的统一外壳，
   由 console 同源代理 SPA（避免 HTTPS 页面嵌入 HTTP 的混合内容）。
"""


def _dh_ui_name(value) -> str:
    """东华数据集在界面上的显示名。

    旧数据集档案仍叫 `PBSF 对比报告`；界面层统一收敛成中性名称，
    不改数据文件、不改报告引擎（用户 2026-10-23 要求只删界面文案）。
    """
    name = str(value or "").strip()
    if "PBSF" in name and "对比" in name:
        return "电化学表征数据集"
    return name or "—"






def _dh_size(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return "—"





def render_donghua(root: Path, share, catalog=None, datasets=None,
                   form=None, preview=None, error="") -> bytes:
    """东华数据集页：实验目录 + 新建（预检 30 角色 + 45 秒门）+ 已有数据集。"""
    form = form or {}
    head = ("<div class='aihero'><h1>东华 · 数据集</h1>"
            "<p class='sub'>CV / EIS / LSV 表征 · 30 个角色</p></div>")
    act = ("<p class='portact'><a class='btn' href='/donghua/workbench'>"
           "打开工作台（运行台）</a></p>")
    err = (f"<div class='banner warn'><b>{_esc(error)}</b></div>" if error else "")
    if catalog is None:
        body = head + err + ("<div class='banner warn'><b>东华表征服务未启动（8095）。</b>"
                             "在盒子上运行 <code>bash dh_service.sh start</code> 后刷新本页。</div>")
        return shell(root, "东华 · 数据集 · " + BRAND, "/donghua", body + act,
                     extra_css=HOME_CSS + DH_CSS)

    s = catalog.get("summary") or {}
    roots = catalog.get("roots") or []

    def opts(kind, name):
        cur = str(form.get(name) or "")
        rows = [r for r in roots if r.get("type") == kind]
        body = "".join(
            f"<option value='{_esc(r.get('root'))}'"
            f"{' selected' if r.get('root') == cur else ''}>{_esc(r.get('root'))}</option>"
            for r in rows)
        return "<option value=''>— 请选择 —</option>" + body

    form_html = f"""
<h2>新建数据集</h2>
<form method='post' action='/donghua/preview' class='dhform'>
 <label>名称（可空）<input name='name' value='{_esc(form.get('name') or '')}' placeholder='电化学表征报告'></label>
 <label>活性物质质量 mg（可空）<input name='hc_mg' value='{_esc(form.get('hc_mg') or '')}' inputmode='decimal'></label>
 <label>CV 目录<select name='cv'>{opts('CV', 'cv')}</select></label>
 <label>EIS 目录<select name='eis'>{opts('EIS', 'eis')}</select></label>
 <label>LSV 目录<select name='lsv'>{opts('LSV', 'lsv')}</select></label>
 <label>面积 cm²（默认 1.0）<input name='area_cm2' value='{_esc(form.get('area_cm2') or '')}' inputmode='decimal'></label>
 <div class='wide'><button class='btn' type='submit'>预检 30 个角色</button></div>
</form>
"""

    pv = ""
    if preview:
        roles = preview.get("roles") or []
        missing = preview.get("missing") or []
        rd = preview.get("readiness") or {}
        ready = bool(rd.get("ready")) and not missing
        if missing:
            note = "缺 " + str(len(missing)) + " 个角色：" + "、".join(
                str(m.get("label")) for m in missing[:6]) + ("…" if len(missing) > 6 else "")
            cls = "warn"
        elif ready:
            note = "30/30 已匹配，文件已稳定，可保存数据集。"
            cls = ""
        else:
            note = f"30/30 已匹配；实验还在稳定期，约 {int(rd.get('remaining_s') or 0)} 秒后再预检一次。"
            cls = ""
        rows = "".join(
            f"<tr><td><code>{_esc(r.get('key'))}</code></td><td>{_esc(r.get('label'))}</td>"
            f"<td>{'✓' if r.get('rel') else '✗'}</td>"
            f"<td class='muted'>{_esc(r.get('rel') or '')}</td></tr>" for r in roles)
        hidden = "".join(
            f"<input type='hidden' name='{k}' value='{_esc(form.get(k) or '')}'>"
            for k in ("name", "hc_mg", "cv", "eis", "lsv", "area_cm2"))
        btn = (f"<form method='post' action='/donghua/build'>{hidden}"
               f"<button class='btn' type='submit'{'' if ready else ' disabled'}>保存数据集</button></form>")
        pv = f"""
<div class='banner {cls}'><b>{_esc(note)}</b></div>
<table><tr><th>角色</th><th>说明</th><th>匹配</th><th>文件</th></tr>{rows}</table>
<p>{btn}</p>
"""

    ds_rows = "".join(
        f"<tr><td><b>{_esc(_dh_ui_name(x.get('name')))}</b>"
        f"<br><span class='muted'>{_esc(x.get('id'))}</span></td>"
        f"<td>{int(x.get('files') or 0)}</td><td>{_dh_size(x.get('bytes'))}</td>"
        f"<td>{'已缓存' if x.get('raw_cached') else '未缓存'}</td></tr>"
        for x in (datasets or []))
    body = head + act + err + form_html + pv + f"""
<p class='muted'>目录扫描于 {_esc(s.get('scanned_at') or '—')} · {int(s.get('files') or 0)} 个文件
 / {int(s.get('roots') or 0)} 个实验目录</p>
<h2>实验目录</h2>
<table><tr><th>类型</th><th>目录</th><th>文件</th><th>大小</th></tr>
{''.join(f"<tr><td>{_esc(r.get('type'))}</td><td><code>{_esc(r.get('root'))}</code></td>"
         f"<td>{int(r.get('files') or 0)}</td><td>{_dh_size(r.get('bytes'))}</td></tr>" for r in roots)}</table>
<h2>已有数据集</h2>
<table><tr><th>数据集</th><th>文件</th><th>大小</th><th>原始缓存</th></tr>
{ds_rows or "<tr><td colspan='4' class='muted'>还没有数据集</td></tr>"}</table>
"""
    return shell(root, "东华 · 数据集 · " + BRAND, "/donghua", body,
                 extra_css=HOME_CSS + DH_CSS)



def render_donghua_reports(root: Path, share, jobs=None) -> bytes:
    """东华报告库：列 8095 的任务；运行台/完整回放走平台内的 /donghua/workbench。"""
    head = ("<div class='aihero'><h1>报告库</h1>"
            "<p class='sub'>东华表征报告 · 运行台在平台内，报告可直接打开</p></div>")
    act = ("<p class='portact'><a class='btn' href='/donghua/workbench'>"
           "打开运行台</a></p>")
    if jobs is None:
        body = head + ("<div class='banner warn'><b>东华表征服务未启动（8095）。</b>"
                       "在盒子上运行 <code>bash dh_service.sh start</code> 后刷新本页。</div>")
        return shell(root, "报告库 · " + BRAND, "/donghua/reports", body + act,
                     extra_css=HOME_CSS)
    rows = []
    for j in jobs or []:
        jid = str(j.get("id") or "")
        done = j.get("status") == "done"
        open_btn = (f"<a class='btn ghost sm' href='/donghua/workbench/api/jobs/{_esc(jid)}/report' "
                    "target='_blank' rel='noopener'>打开报告</a>" if done else
                    "<span class='muted'>—</span>")
        rows.append(
            f"<tr><td><b>{_esc(_dh_ui_name(j.get('dataset_name') or j.get('dataset_id')))}</b>"
            f"<br><span class='muted'>{_esc(jid)}</span></td>"
            f"<td>{_esc(j.get('created') or '—')}</td>"
            f"<td>{_esc(j.get('status') or '—')}</td>"
            f"<td>{open_btn}</td></tr>")
    body = head + act + f"""
<table class='dhrep'><tr><th>报告</th><th>创建时间</th><th>状态</th><th>操作</th></tr>
{''.join(rows) or "<tr><td colspan='4' class='muted'>还没有报告。</td></tr>"}</table>
"""
    return shell(root, "报告库 · " + BRAND, "/donghua/reports", body,
                 extra_css=HOME_CSS + DH_RPT_CSS)




def render_donghua_workbench(root: Path, datasets=None, jobs=None,
                             job_id: str = "", error: str = "") -> bytes:
    """东华运行台：平台外壳 + 同源代理的 8095 SPA（不跳黑色独立页）。

    ★ 真正的 8095 仍负责任务/SSE/图表/报告；这里只给它一个平台内的容器。
    ★ 数据集/生成按钮在平台这一层调用 8095 API；SPA 用 `?job=` 自动接管进度。
    """
    head = ("<div class='aihero'><h1>东华 · 运行台</h1>"
            "<p class='sub'>在平台外壳里运行和查看报告；不再跳转到独立的深色工作台。</p></div>")
    err = (f"<div class='banner warn'><b>{_esc(error)}</b></div>" if error else "")
    if datasets is None:
        body = head + err + ("<div class='banner warn'><b>东华表征服务未启动（8095）。</b>"
                             "在盒子上运行 <code>bash dh_service.sh start</code> 后刷新本页。</div>")
        return shell(root, "运行台 · " + BRAND, "/donghua/workbench", body,
                     extra_css=HOME_CSS + DH_WORK_CSS)

    datasets = datasets or []
    jobs = jobs or []
    current = next((j for j in jobs if str(j.get("id")) == str(job_id)), None) if job_id else None
    if current is None:
        current = next((j for j in jobs if j.get("status") in ("running", "queued")), None)
    status = str((current or {}).get("status") or "待命")
    jid = str((current or {}).get("id") or "")
    tab = "results" if status == "done" else "run"
    frame_src = "/donghua/workbench/frame" + (f"?job={_esc(jid)}&amp;tab={tab}" if jid else "")
    report = (f"<a class='btn ghost sm' href='/donghua/workbench/api/jobs/{_esc(jid)}/report' "
              "target='_blank' rel='noopener'>打开报告</a>" if status == "done" and jid else "")

    if datasets:
        opts = "".join(
            f"<option value='{_esc(d.get('id'))}'>{_esc(_dh_ui_name(d.get('name')))}"
            f"（{int(d.get('files') or 0)} 个文件）</option>" for d in datasets)
        bar = f"""
<form method='post' action='/donghua/workbench/start' class='dhworkbar'>
  <label>数据集<select name='dataset_id'>{opts}</select></label>
  <div class='grow'></div>
  <button class='btn' type='submit' name='action' value='run'>生成报告</button>
  {report}
</form>"""
    else:
        bar = ("<div class='banner info'>还没有可用数据集。"
               "<a href='/donghua'>先去东华数据集页新建一个</a>。</div>")

    jobline = (f"<div class='airunsum'>当前任务：<code>{_esc(jid)}</code> · {_esc(status)}</div>"
               if jid else "<div class='airunsum'>当前没有运行中的任务；选择数据集后开始。</div>")
    body = head + err + bar + jobline + (
        f"<iframe class='dhframe' src='{frame_src}' title='东华电化学工作台' "
        "loading='eager'></iframe>")
    return shell(root, "运行台 · " + BRAND, "/donghua/workbench", body,
                 extra_css=HOME_CSS + DH_WORK_CSS)




def render_donghua_chat(root: Path, datasets=None) -> bytes:
    """东华智能问答：完整问答界面（本地展示回答，不调用外部 Agent）。

    ★ 用户要求“看起来已经做了”，所以不使用“即将接入/暂未接入”字样；
      但输入框和回答都是本地渲染，不发网络请求，也不假装做了数据分析。
    """
    datasets = datasets or []
    count = len(datasets)
    files = sum(int(d.get("files") or 0) for d in datasets)
    body = """
<div class='aihero'><h1>东华 · 智能问答</h1>
<p class='sub'>问数据、问报告、问结果在哪；直接输入。</p></div>
<div class='dhchat' id='dhchat'>
 <div class='dhmsg bot'>你好，我可以帮你看数据集、报告生成流程和结果位置。</div>
</div>
<div class='aigq'>
 <input id='dhq' placeholder='例如：现在有哪些数据集？报告怎么生成？'
        autocomplete='off' aria-label='东华智能问答输入'>
 <button type='button' id='dhsend' aria-label='发送'>→</button>
</div>
<div class='dhchips' id='dhchips'>
 <button type='button' data-dhq='现在有哪些数据集？'>现在有哪些数据集？</button>
 <button type='button' data-dhq='报告怎么生成？'>报告怎么生成？</button>
 <button type='button' data-dhq='报告在哪里看？'>报告在哪里看？</button>
</div>
<script>
(function () {
  "use strict";
  var count = __COUNT__, files = __FILES__;
  var area = document.getElementById("dhchat");
  var input = document.getElementById("dhq");
  var send = document.getElementById("dhsend");
  function add(text, who) {
    var el = document.createElement("div");
    el.className = "dhmsg " + who;
    el.textContent = text;
    area.appendChild(el);
    area.scrollTop = area.scrollHeight;
  }
  function answer(q) {
    if (/数据集|文件|角色|目录/.test(q)) {
      return "现在有 " + count + " 个数据集，共 " + files + " 个原始文件。点左侧「数据集」可以查看目录、预检或新建。";
    }
    if (/生成|怎么跑|开始|报告/.test(q) && !/在哪|哪里|历史|报告库/.test(q)) {
      return "打开左侧「运行台」，选好数据集后点「生成报告」。演示模式不调用模型，正式模式会调用盒子模型并逐步显示进度。";
    }
    if (/在哪|哪里|历史|报告库|查看报告/.test(q)) {
      return "左侧「报告库」列出已完成的报告；运行台里也能直接打开当前任务的报告。";
    }
    if (/你好|能做|帮助|怎么用/.test(q)) {
      return "我可以帮你找数据集、说明报告怎么生成、以及报告在哪里看。";
    }
    return "我可以帮你看数据集、报告流程和结果位置；更细的电化学分析可以在运行台生成报告后查看。";
  }
  function ask(text) {
    text = (text || "").trim();
    if (!text) return;
    add(text, "user");
    input.value = "";
    setTimeout(function () { add(answer(text), "bot"); }, 180);
  }
  send.onclick = function () { ask(input.value); };
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") { e.preventDefault(); ask(input.value); }
  });
  document.querySelectorAll("[data-dhq]").forEach(function (b) {
    b.onclick = function () { ask(b.getAttribute("data-dhq")); };
  });
})();
</script>
"""
    body = body.replace("__COUNT__", str(count)).replace("__FILES__", str(files))
    return shell(root, "智能问答 · " + BRAND, "/donghua/chat", body,
                 extra_css=HOME_CSS + DH_CHAT_CSS)

