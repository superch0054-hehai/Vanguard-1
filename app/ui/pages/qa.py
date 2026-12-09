"""问答页：保留现有 SSE、语音、报告选择逻辑，换到新外壳。"""

from __future__ import annotations

from pathlib import Path

from .. import layout

QA_CSS = """
.qa-page{max-width:900px;margin:0 auto}
.qa-page .aihero{padding:10px 0 2px}
.qa-page .aihero h1{font-size:28px}
.qa-page .aihero .sub{font-size:13px}
.qa-page .aigq{margin-top:16px}
.qa-page #aiquick{border-top:0}
"""


def render(root: Path, share_dir=None) -> bytes:
    import ui_ai

    primary = next((a for a in ui_ai.ACTIONS if a.get("primary")), None)
    if primary is None:
        raise ValueError("ACTIONS 里没有任何一条标 primary=True")
    smalls = [a for a in ui_ai.ACTIONS if not a.get("primary")]
    panel = ui_ai.pick_panel(root)
    cards = (ui_ai._card_body(primary, True, bool(panel))
             + "<div class='aiside3'>"
             + "".join(ui_ai._card_body(a, False) for a in smalls)
             + "</div>")

    body = f"""
<div class="aichat">
<aside class="aisessions" id="aisessions">
  <div class="aisess-head"><b>会话</b>
    <button type="button" id="aisessnew">＋ 新建</button></div>
  <input id="aisessq" type="search" placeholder="搜索会话…">
  <div id="aisesslist"></div>
</aside>
<main class="aichat-main">
<div class="qa-page">
  <div class="aihero"><h1>智能问答</h1>
    <p class="sub">统一入口：查设备、数据和报告；只读，不会对测试机发命令。</p></div>
  <div class="aihealth" id="aihealth" role="status" aria-live="polite" hidden></div>
  <div class="aictx" id="aictx" hidden></div>
  <div class="aigq">
    <button id="aimic" type="button" title="语音输入" aria-label="语音输入" hidden>
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
           stroke-width="2" stroke-linecap="round">
        <path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z"/>
        <path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>
    </button>
    <input id="aigq" type="text" autocomplete="off" placeholder="请输入您的问题或指令…">
    <span id="aimichint" class="muted" hidden>语音输入需要 HTTPS 或在本机打开</span>
    <button id="aisend" type="button" title="发送" onclick="aiAsk()">➤</button>
  </div>
  <div class="aiqtip">提示：可以输入“生成 SOH 分析报告”、“查看电池数据”…
    <a href="#" id="ainew" onclick="aiNewChat();return false;">开始新对话</a></div>
  <div class="aimsg" id="aimsg"></div>
  <div class="aiconfirm" id="aiconfirm" hidden></div>
  <div id="aiquick"><div class="aisec-t">快捷操作</div>
    <div class="aicards">{cards}</div></div>
  {panel}
  <div id="airec" hidden role="dialog" aria-label="语音输入">
    <div class="airechead"><b>正在听…</b><span id="airectime">0.0 秒</span></div>
    <canvas id="aiwave" height="64"></canvas>
    <p id="airecmsg" class="muted" role="status" aria-live="polite"></p>
    <div class="airecbtns">
      <button id="aireccancel" type="button" class="btn ghost">取消</button>
      <button id="airecstop" type="button" class="btn">结束</button>
    </div>
  </div>
</div>
</main>
</div>
<script>{ui_ai.home_js()}</script>"""
    return layout.page(root, "智能问答", body, "/neware",
                       extra_css=ui_ai.HOME_CSS + ui_ai.CHAT_P2_CSS + QA_CSS)
