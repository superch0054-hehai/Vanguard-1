"""问答页：保留现有 SSE、语音、报告选择逻辑，换到新外壳。"""

from __future__ import annotations

from pathlib import Path

from .. import components as c
from .. import layout

QA_CSS = """
.qa-page .aihero{padding:10px 0 2px}
.qa-page .aihero h1{font-size:28px}
.qa-page .aihero .sub{font-size:13px}
.qa-page .aigq{margin-top:16px}
.qa-page #aiquick{border-top:0}
"""


def render(root: Path, share_dir=None, initial_question: str = "") -> bytes:
    import ui_ai

    import report_datasets

    primary = next((a for a in ui_ai.ACTIONS if a.get("primary")), None)
    if primary is None:
        raise ValueError("ACTIONS 里没有任何一条标 primary=True")
    smalls = [a for a in ui_ai.ACTIONS if not a.get("primary")]
    try:
        can_report = any(x.get("selectable") for x in report_datasets.device_cards(root))
    except Exception:  # noqa: BLE001
        can_report = False
    cards = (ui_ai._card_body(primary, True, can_report)
             + "<div class='aiside3'>"
             + "".join(ui_ai._card_body(a, False) for a in smalls)
             + "</div>")

    body = f"""
<div class="qa-page new" id="qa-page" data-route-prefill="{"1" if initial_question else "0"}">
  <div class="qa-head" id="qa-head" hidden></div>
  <div class="qa-msgs" id="aimsg"></div>
  <div class="qa-new-empty" id="qa-empty">
    <div class="qa-hello">想查什么？</div>
    <div id="aiquick"><div class="aisec-t">快捷操作</div>
      <div class="aicards">{cards}</div></div>
  </div>
  <div class="qa-composer">
    <button id="aimic" type="button" title="语音输入" aria-label="语音输入">
      <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
           stroke-width="2" stroke-linecap="round">
        <path d="M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z"/>
        <path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>
    </button>
    <textarea id="aigq" rows="1" autocomplete="off"
              placeholder="输入问题，Enter 发送 · Shift+Enter 换行">{c.esc(initial_question)}</textarea>
    <span id="aictx" class="aictx" hidden></span>
    <button id="aisend" type="button" title="发送" onclick="aiAsk()">➤</button>
  </div>
  <div class="qa-hint muted" id="aimichint" hidden>语音输入需要 HTTPS 或在本机打开</div>
  <div class="aiconfirm" id="aiconfirm" hidden></div>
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
<script>try {{ localStorage.setItem("ui-nav-open", "qa"); }} catch (e) {{}}</script>
<script>{ui_ai.home_js()}</script>"""
    return layout.page(root, "AI 助手", body, "/neware/ai", qa_tasks=True,
                       extra_css=ui_ai.HOME_CSS + ui_ai.CHAT_P2_CSS + QA_CSS)
