"""顶级「生成报告」入口：先选设备卡片，再进入该设备的具体数据集选择页。"""
from __future__ import annotations

from pathlib import Path

import report_datasets
from . import components as c
from . import layout
from .icons import icon

PICK_CSS = """
.rp-head{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin:6px 0 18px}
.rp-head h1{margin:0 0 6px;font-size:24px}
.rp-head p{margin:0;color:var(--mut);font-size:13px}
.rp-devices{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}
.rp-device{position:relative;display:flex;flex-direction:column;align-items:flex-start;gap:8px;
  min-height:168px;padding:18px;border:1.5px solid var(--line);border-radius:12px;background:var(--panel);
  color:var(--fg);text-align:left;cursor:pointer;transition:border-color .15s,box-shadow .15s,transform .15s}
.rp-device:hover:not(:disabled){border-color:var(--accent);transform:translateY(-2px)}
.rp-device:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.rp-device.on{border-color:var(--accent);box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 18%,transparent);transform:translateY(-2px)}
.rp-device:disabled{opacity:.58;cursor:not-allowed}
.rp-device .rp-ico{display:grid;place-items:center;width:38px;height:38px;border-radius:9px;
  background:var(--tint);color:var(--accent)}
.rp-device b{font-size:16px}
.rp-device small{color:var(--mut);line-height:1.55;font-size:12.5px}
.rp-device .rp-count{margin-top:auto;font-size:12px;color:var(--mut)}
.rp-device .rp-badge{position:absolute;top:14px;right:14px;font-size:11px;padding:2px 8px;
  border-radius:999px;background:var(--tint);color:var(--mut)}
.rp-device.on .rp-badge{background:var(--accent);color:#fff}
.rp-bar{position:sticky;bottom:12px;display:flex;align-items:center;justify-content:space-between;
  gap:14px;margin-top:20px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;
  background:var(--panel);box-shadow:0 6px 20px rgba(11,45,69,.08)}
.rp-bar .rp-pick{font-size:13px;color:var(--mut)}
.rp-btn{border:0;border-radius:8px;padding:10px 20px;font:inherit;font-size:14px;font-weight:600;
  background:var(--accent);color:#fff;cursor:pointer}
.rp-btn:disabled{background:var(--tint);color:var(--mut);cursor:not-allowed;font-weight:500}
"""

PICK_JS = """
(function(){
  var cards = Array.prototype.slice.call(document.querySelectorAll('.rp-device[data-selectable="1"]'));
  var next = document.getElementById('rpConfirm');
  var tip = document.getElementById('rpPicked');
  var picked = '';
  function refresh(){
    cards.forEach(function(card){
      var on = card.getAttribute('data-instrument') === picked;
      card.classList.toggle('on', on);
      card.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    var cur = cards.filter(function(x){ return x.getAttribute('data-instrument') === picked; })[0];
    next.disabled = !cur;
    if (tip) tip.textContent = cur ? ('已选择：' + cur.getAttribute('data-label')) : '请先选择一台设备';
  }
  cards.forEach(function(card){
    card.addEventListener('click', function(){
      picked = card.getAttribute('data-instrument') || '';
      refresh();
    });
  });
  next.addEventListener('click', function(){
    var cur = cards.filter(function(x){ return x.getAttribute('data-instrument') === picked; })[0];
    if (cur) window.location.href = cur.getAttribute('data-href');
  });
  refresh();
})();
"""

DEVICE_CSS = """
.rp-head{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin:6px 0 18px}
.rp-head h1{margin:0 0 6px;font-size:24px}
.rp-head p{margin:0;color:var(--mut);font-size:13px}
.rp-roles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.rp-role{border:1.5px solid var(--line);border-radius:12px;background:var(--panel);padding:14px 16px}
.rp-role h3{margin:0 0 9px;font-size:14px}
.rp-role select{width:100%;border:1px solid var(--line);border-radius:8px;padding:9px 10px;
  font:inherit;font-size:13px;background:var(--panel);color:var(--fg)}
.rp-role .rp-meta{margin-top:8px;font-size:12px;color:var(--mut);min-height:18px}
.rp-role.is-unfinished{border-color:var(--bad);background:color-mix(in srgb,var(--bad) 6%,var(--panel))}
.rp-role .rp-warn{margin-top:8px;padding:8px 10px;border-radius:8px;font-size:12.5px;line-height:1.55;
  color:var(--bad);background:color-mix(in srgb,var(--bad) 10%,transparent)}
.rp-bar{position:sticky;bottom:12px;display:flex;align-items:center;justify-content:space-between;
  gap:14px;margin-top:18px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;
  background:var(--panel);box-shadow:0 6px 20px rgba(11,45,69,.08)}
.rp-btn{border:0;border-radius:8px;padding:10px 20px;font:inherit;font-size:14px;font-weight:600;
  background:var(--accent);color:#fff;cursor:pointer}
.rp-btn:disabled{background:var(--tint);color:var(--mut);cursor:not-allowed;font-weight:500}
.rp-msg{font-size:12.5px;color:var(--mut)}
.rp-msg.bad{color:var(--bad)}
.rp-modal{position:fixed;inset:0;z-index:140;display:grid;place-items:center;padding:16px;
  background:rgba(11,45,69,.42)}
.rp-modal[hidden]{display:none}
.rp-modal-card{width:min(460px,100%);background:var(--panel);border:1px solid var(--bad);
  border-radius:14px;padding:20px 22px;box-shadow:0 12px 32px rgba(11,45,69,.24)}
.rp-modal-card h2{margin:0 0 8px;font-size:17px;color:var(--bad)}
.rp-modal-card p{margin:0 0 10px;font-size:13px;line-height:1.65;color:var(--fg)}
.rp-modal-list{margin:0 0 12px;padding-left:18px;font-size:12.5px;color:var(--bad);line-height:1.7}
.rp-modal-acts{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
.rp-modal-acts button{border-radius:8px;padding:8px 16px;font:inherit;font-size:13px;cursor:pointer}
.rp-modal-acts .ghost{border:1px solid var(--line);background:var(--panel);color:var(--fg)}
.rp-modal-acts .danger{border:1px solid var(--bad);background:var(--bad);color:#fff}
@media(max-width:760px){.rp-roles{grid-template-columns:1fr}}
"""

DEVICE_JS = """
(function(){
  var roles = ['a','b','c','d'];
  var btn = document.getElementById('rpSubmit');
  var msg = document.getElementById('rpMsg');
  var modal = document.getElementById('rpConfirmModal');
  var modalList = document.getElementById('rpConfirmList');
  var submitUnfinished = false;
  function sel(role){ return document.getElementById('ds_' + role); }
  function chosen(){
    var out = [];
    roles.forEach(function(role){
      var el = sel(role);
      if (!el) return;
      var opt = el.options[el.selectedIndex];
      var val = el.value || '';
      out.push({role: role, value: val, opt: opt, unfinished: !!(opt && opt.getAttribute('data-unfinished') === '1'),
                label: opt ? String(opt.getAttribute('data-label') || opt.textContent || '') : ''});
    });
    return out;
  }
  function refresh(){
    var all = chosen();
    var vals = all.filter(function(x){ return x.value; }).map(function(x){ return x.value; });
    all.forEach(function(x){
      var box = document.getElementById('role_' + x.role);
      var warn = document.getElementById('warn_' + x.role);
      if (box) box.classList.toggle('is-unfinished', x.unfinished);
      if (warn) warn.hidden = !x.unfinished;
    });
    var complete = all.every(function(x){ return !!x.value; });
    var unique = new Set(vals).size === vals.length;
    btn.disabled = !(complete && unique);
    if (!complete) msg.textContent = '请为四个角色分别选择具体数据集';
    else if (!unique) msg.textContent = '四个角色不能选择同一份数据集';
    else if (all.some(function(x){ return x.unfinished; })) {
      msg.textContent = '包含未完成数据集，点击开始后会要求再次确认';
      msg.className = 'rp-msg bad';
    } else {
      msg.textContent = '四份数据集已就绪';
      msg.className = 'rp-msg';
    }
  }
  function postStart(confirmUnfinished){
    var all = chosen();
    var q = roles.map(function(role){
      var el = sel(role);
      return 'ds_' + role + '=' + encodeURIComponent(el ? el.value : '');
    }).join('&') + '&confirm_unfinished=' + (confirmUnfinished ? '1' : '0');
    msg.className = 'rp-msg';
    msg.textContent = '正在开始…';
    fetch('/report/start?' + q, {method: 'POST'})
      .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function(d){
        if (!d || !d.ok) {
          msg.className = 'rp-msg bad';
          msg.textContent = (d && d.msg) || '没能开始';
          return;
        }
        msg.textContent = d.msg || '已开始';
        var run = roles.map(function(role){
          var el = sel(role);
          return 'ds_' + role + '=' + encodeURIComponent(el ? el.value : '');
        }).join('&');
        window.location.href = '/ai/run?' + run;
      })
      .catch(function(e){
        msg.className = 'rp-msg bad';
        msg.textContent = '起不来：' + e;
      });
  }
  roles.forEach(function(role){
    var el = sel(role);
    if (el) el.addEventListener('change', refresh);
  });
  btn.addEventListener('click', function(){
    var all = chosen();
    var un = all.filter(function(x){ return x.unfinished; });
    if (un.length) {
      modalList.innerHTML = un.map(function(x){
        var d = document.createElement('div');
        d.textContent = x.label || x.value;
        return '<li>' + d.innerHTML + '</li>';
      }).join('');
      modal.hidden = false;
      return;
    }
    postStart(false);
  });
  document.getElementById('rpCancel').addEventListener('click', function(){ modal.hidden = true; });
  document.getElementById('rpGo').addEventListener('click', function(){
    modal.hidden = true;
    submitUnfinished = true;
    postStart(true);
  });
  refresh();
})();
"""


def render_picker(root: Path, share_dir=None) -> bytes:
    cards = report_datasets.device_cards(root)
    html_cards = []
    for card in cards:
        can = bool(card.get("selectable"))
        cls = "rp-device"
        disabled = "" if can else " disabled"
        badge = "点击选择" if can else (card.get("reason") or "不可用")
        attrs = (f"data-instrument='{c.esc(card['instrument_id'])}' "
                 f"data-label='{c.esc(card['label'])}' "
                 f"data-href='{c.esc(card['href'])}' "
                 f"data-selectable='{'1' if can else '0'}'")
        html_cards.append(
            f"<button type='button' class='{cls}' {attrs} aria-pressed='false'{disabled}>"
            f"<span class='rp-badge'>{c.esc(badge)}</span>"
            f"<span class='rp-ico'>{icon('report', 18)}</span>"
            f"<b>{c.esc(card['label'])}</b>"
            f"<small>{c.esc(card.get('description') or '')}</small>"
            f"<span class='rp-count'>{card.get('dataset_count', 0)} 份数据集</span>"
            f"</button>")
    head = c.page_head(
        "生成报告", "先选择设备，再进入该设备的报告生成页选择具体数据集",
        c.btn("历史报告", "/neware/reports", "ghost"))
    body = (
        f"{head}"
        f"<div class='rp-devices' role='list'>{''.join(html_cards)}</div>"
        f"<div class='rp-bar'><span class='rp-pick' id='rpPicked'>请先选择一台设备</span>"
        f"<button type='button' class='rp-btn' id='rpConfirm' disabled>确定</button></div>"
        f"<script>{PICK_JS}</script>")
    return layout.page(root, "生成报告", body, "/neware/reports/new",
                       extra_css=PICK_CSS)


def render_device(root: Path, share_dir, instrument_id: str) -> bytes:
    cards = report_datasets.device_cards(root)
    card = next((x for x in cards if x["instrument_id"] == instrument_id), None)
    if card is None or not card.get("selectable"):
        why = (card or {}).get("reason") or "找不到这台设备"
        body = (c.page_head("生成报告 · 不可用", why,
                            c.btn("返回选择设备", "/neware/reports/new", "primary"))
                + c.empty("这台设备暂时不能生成报告", why,
                          c.btn("返回", "/neware/reports/new"), "report"))
        return layout.page(root, "生成报告", body, "/neware/reports/new",
                           extra_css=PICK_CSS)

    items = report_datasets.catalog(root, instrument_id=instrument_id)
    blocks = []
    for role in report_datasets.ROLE_KEYS:
        opts = ["<option value=''>请选择数据集…</option>"]
        for item in items:
            cycles = item.get("cycles")
            label = report_datasets.option_label(item)
            disabled = isinstance(cycles, int) and cycles == 0
            if disabled:
                label += "（0 圈，不可选）"
            opts.append(
                f"<option value='{c.esc(item['dataset_id'])}' "
                f"data-unfinished='{'1' if item.get('unfinished') else '0'}' "
                f"data-label='{c.esc(label)}'"
                f"{' disabled' if disabled else ''}>{c.esc(label)}</option>")
        blocks.append(
            f"<div class='rp-role' id='role_{role}'>"
            f"<h3>{c.esc(report_datasets.ROLE_LABELS[role])}</h3>"
            f"<select id='ds_{role}' aria-label='{c.esc(report_datasets.ROLE_LABELS[role])}'>"
            f"{''.join(opts)}</select>"
            f"<div class='rp-meta'>选择一份具体数据集（通道 / 测试号唯一确定）</div>"
            f"<div class='rp-warn' id='warn_{role}' hidden>"
            f"该数据集还在测试中（未完成），数据仍会增长；报告将反映生成时的数据，不一定是最终结果。</div>"
            f"</div>")
    head = c.page_head(
        "生成报告 · " + card["label"],
        "为四个角色选择具体数据集，报告只读取你选中的那一份",
        c.btn("返回选择设备", "/neware/reports/new", "ghost"))
    body = (
        f"{head}"
        f"<div class='rp-roles'>{''.join(blocks)}</div>"
        f"<div class='rp-bar'><span class='rp-msg' id='rpMsg'>请为四个角色分别选择具体数据集</span>"
        f"<button type='button' class='rp-btn' id='rpSubmit' disabled>开始生成报告</button></div>"
        f"<div class='rp-modal' id='rpConfirmModal' hidden role='dialog' aria-modal='true' "
        f"aria-labelledby='rpConfirmTitle'>"
        f"<div class='rp-modal-card'><h2 id='rpConfirmTitle'>所选数据集中有未完成的</h2>"
        f"<p>以下数据集还在测试中，数据会继续增长。报告将按生成时的数据截止，"
        f"不一定是最终结果。确定仍然生成吗？</p>"
        f"<ul class='rp-modal-list' id='rpConfirmList'></ul>"
        f"<div class='rp-modal-acts'>"
        f"<button type='button' class='ghost' id='rpCancel'>我再想想</button>"
        f"<button type='button' class='danger' id='rpGo'>确定生成</button></div></div></div>"
        f"<script>{DEVICE_JS}</script>")
    return layout.page(root, f"生成报告 · {card['label']}", body,
                       "/neware/reports/new", extra_css=DEVICE_CSS)
