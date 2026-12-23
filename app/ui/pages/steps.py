"""工步库页面：模板工步匹配、样品电流计算与候选工步导出。"""
from __future__ import annotations

from pathlib import Path

from .. import layout

CSS = r"""
.steps-page{max-width:1336px;margin:0 auto;color:var(--fg);font-variant-numeric:tabular-nums}
.steps-page [hidden]{display:none!important}
.steps-page h1,.steps-page h2,.steps-page h3,.steps-page p{margin:0}
.steps-page h1{font-size:var(--fs-h1);line-height:var(--lh-tight);letter-spacing:var(--ls-tight);color:var(--ink)}
.steps-page h2{display:flex;align-items:center;gap:8px;font-size:var(--fs-title);line-height:var(--lh-title);color:var(--ink)}
.steps-page h3{font-size:var(--fs-body);color:var(--ink)}
.steps-page a{color:var(--brand-2)}
.steps-page button{cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:6px;line-height:1.35;border:0;padding:0;background:transparent;color:inherit;font:inherit;font-size:var(--fs-ui);font-weight:550;transition:background var(--dur-1),box-shadow var(--dur-1),color var(--dur-1)}
.steps-page button:disabled{opacity:.5;cursor:default}
.steps-page button:focus-visible,.steps-page summary:focus-visible,.steps-page a:focus-visible{outline:3px solid color-mix(in srgb,var(--brand) 45%,transparent);outline-offset:2px}
.steps-page input,.steps-page textarea,.steps-page select{width:100%;border:1px solid var(--line-2);color:var(--fg);background:var(--surface);min-width:0;padding:9px 11px;border-radius:var(--r-sm);outline:none;font:inherit;font-size:var(--fs-ui)}
.steps-page select{appearance:none;padding-right:30px;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' viewBox='0 0 24 24' fill='none' stroke='%2352697c' stroke-width='2'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E");background-position:right 9px center;background-repeat:no-repeat;text-overflow:ellipsis}
.steps-page input:focus,.steps-page textarea:focus,.steps-page select:focus,.steps-page .composer:focus-within{border-color:var(--brand);box-shadow:0 0 0 3px color-mix(in srgb,var(--brand) 14%,transparent)}
.steps-page textarea{display:block;resize:vertical;min-height:84px;line-height:1.68}
.steps-page label{font-weight:600;display:block;font-size:var(--fs-ui);color:var(--ink)}
.steps-page small,.steps-page .hint,.steps-page .muted,.steps-page .bottomNote{font-size:var(--fs-sm);color:var(--mut)}
.steps-page .hint{margin:6px 0 9px}
.steps-page .tiny{font-size:var(--fs-sm)}
.steps-page .steps-top{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:18px}
.steps-page .steps-sub{color:var(--mut);font-size:var(--fs-sm);margin-top:4px}
.steps-page .steps-top-right{display:flex;align-items:center;gap:18px;flex-wrap:wrap}
.steps-page .steps-nav{display:flex;align-items:center;gap:22px}
.steps-page .steps-nav button{color:var(--mut);border-bottom:2px solid transparent;padding:4px 2px 8px;font-size:var(--fs-body)}
.steps-page .steps-nav button.on{border-color:var(--brand);color:var(--brand-2);font-weight:650}
.steps-page .steps-nav button:hover{color:var(--brand-2)}
.steps-page .steps-env{display:flex;align-items:center;gap:7px;color:var(--mut);font-size:var(--fs-sm)}
.steps-page .dot{width:7px;height:7px;border-radius:50%;background:var(--ok);flex:0 0 auto}
.steps-page .ver{color:var(--mut);font-size:var(--fs-micro);margin-right:2px}
.steps-page .icon{width:30px;height:30px;border-radius:50%;color:var(--mut)}
.steps-page .icon:hover{background:var(--surface-2)}
.steps-page i[data-i]{display:inline-flex;vertical-align:middle;flex-shrink:0}
.steps-page svg.i{width:17px;height:17px;flex-shrink:0}
.steps-page h2 svg{color:var(--brand-2)}
.steps-page .row,.steps-page .line,.steps-page .chips,.steps-page .sectionTop,.steps-page .tabs,.steps-page .actions,.steps-page .meta{display:flex;align-items:center;gap:10px}
.steps-page .line,.steps-page .sectionTop{justify-content:space-between}
.steps-page .row,.steps-page .actions,.steps-page .chips,.steps-page .meta{flex-wrap:wrap}
.steps-page .card{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow-1);min-width:0}
.steps-page .inputCard{padding:20px;min-width:0}
.steps-page .inputCard>label{margin-top:16px;margin-bottom:7px}
.steps-page #work{display:grid;grid-template-columns:minmax(320px,.79fr) minmax(0,1.45fr);gap:18px;align-items:start}
.steps-page .output{min-width:0;display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.steps-page .link{color:var(--brand-2);flex-shrink:0;font-size:var(--fs-sm)}
.steps-page .link:hover{text-decoration:underline;text-underline-offset:3px}
.steps-page .link svg.i{width:15px;height:15px}
.steps-page .composer{border:1px solid var(--line-2);border-radius:var(--r-sm);background:var(--surface);overflow:hidden;padding:0 11px}
.steps-page .composer textarea{background:transparent;border:none;box-shadow:none;padding:10px 0 5px;font-size:var(--fs-body);resize:vertical}
.steps-page .composer .line{padding:4px 0 9px}
.steps-page .composer small{font-size:var(--fs-micro)}
.steps-page .chips{gap:6px}
.steps-page .chips button,.steps-page .outline{border-radius:var(--r-sm);color:var(--brand-2);background:var(--surface);border:1px solid var(--line-2);min-height:32px;padding:6px 11px;font-size:var(--fs-sm)}
.steps-page .chips button:hover,.steps-page .outline:hover,.steps-page .chips button.on{background:var(--brand-tint);border-color:color-mix(in srgb,var(--brand) 35%,var(--line))}
.steps-page .chips button.on{color:var(--brand-2);font-weight:600}
.steps-page #examples{margin-top:10px}
.steps-page #examples button{font-size:var(--fs-sm);padding:5px 9px;color:var(--brand-2);background:var(--surface-2);border:1px solid transparent}
.steps-page #examples button:hover{border-color:var(--line-2)}
.steps-page .rule{margin:16px 0;border-top:1px solid var(--line)}
.steps-page .samples{margin:5px 0 7px;line-height:1.65;font-family:var(--mono);font-size:var(--fs-sm);min-height:96px}
.steps-page .tag{font-weight:500;display:inline-block;font-size:var(--fs-micro);color:var(--brand-2);border-radius:var(--r-xs);background:var(--brand-tint);line-height:1.6;padding:2px 7px;vertical-align:middle;white-space:nowrap}
.steps-page .tag.light{color:var(--mut);background:var(--surface-2)}
.steps-page .tag.blue{background:var(--cobalt-100);color:var(--cobalt-700)}
.steps-page .tag.gold{background:var(--warn-tint);color:var(--warn)}
.steps-page .basis{margin:14px 0;padding:10px 0;border-top:1px solid var(--line);border-bottom:1px solid var(--line);font-size:var(--fs-sm);display:flex;align-items:center;justify-content:space-between;gap:10px}
.steps-page .basis span{font-weight:600;color:var(--brand-2)}
.steps-page .primary{padding:10px 15px;border-radius:var(--r-sm);color:#fff;background:var(--cobalt-600);font-weight:600;min-height:40px}
.steps-page .primary:hover:not(:disabled){background:var(--cobalt-700)}
.steps-page .full{width:100%;font-size:var(--fs-body);min-height:44px}
.steps-page .bottomNote{display:flex;gap:6px;align-items:center;justify-content:center;margin-top:10px;font-size:var(--fs-micro)}
.steps-page #error,.steps-page .err,.steps-page .warn{font-size:var(--fs-sm);color:var(--bad);background:var(--bad-tint);border-radius:var(--r-sm);padding:10px 12px;margin:10px 0;overflow-wrap:anywhere}
.steps-page .warn{color:var(--warn);background:var(--warn-tint)}
.steps-page .hero{background:var(--cobalt-700);color:#fff;position:relative;padding:20px 22px 18px;isolation:isolate;border-radius:var(--r);overflow:hidden}
.steps-page .hero .badge{color:#e8f3ff;display:flex;align-items:center;gap:8px;font-size:var(--fs-sm)}
.steps-page .hero h1{margin-top:5px;line-height:1.5;font-size:var(--fs-display);letter-spacing:.01em;color:#fff}
.steps-page .hero .tag{background:rgba(255,255,255,.16);color:#fff;border:1px solid rgba(255,255,255,.22)}
.steps-page .cells{position:absolute;z-index:-1;right:5px;top:-16px;width:235px;opacity:.9;pointer-events:none}
.steps-page .stats{display:grid;grid-template-columns:repeat(4,1fr);margin-top:18px;gap:10px;border-top:1px solid rgba(255,255,255,.28);padding-top:14px}
.steps-page .stats div{min-width:0}
.steps-page .stats strong{font-size:var(--fs-title);letter-spacing:.005em;display:block;line-height:1.5}
.steps-page .stats small,.steps-page .badge small{font-size:var(--fs-micro);color:#d8e9fb}
.steps-page .stats em{font-size:var(--fs-micro);font-style:normal;font-weight:400;color:#e4f0fc;margin-left:3px}
.steps-page .panel{padding:18px 20px}
.steps-page .planNote{background:var(--surface-2);border-radius:var(--r-sm);padding:10px 12px;display:flex;align-items:center;gap:8px;margin:14px 0;color:var(--fg);font-size:var(--fs-sm)}
.steps-page .flow{margin:14px 0;display:flex;align-items:stretch;gap:10px}
.steps-page .stage{flex:1;min-width:0;padding:12px 14px;border:1px solid var(--line);border-radius:var(--r-sm);background:var(--surface-2)}
.steps-page .stage:nth-child(2){border-color:var(--line-2);background:var(--brand-tint)}
.steps-page .stage strong{font-size:var(--fs-body)}
.steps-page .stageTitle{color:var(--brand-2);font-weight:600;font-size:var(--fs-sm)}
.steps-page .stage:nth-child(2) .stageTitle{color:var(--brand-2)}
.steps-page .stage .big{font-size:var(--fs-title);font-weight:650;margin-top:6px}
.steps-page .stage p{color:var(--mut);margin-top:4px;font-size:var(--fs-sm)}
.steps-page .stage .line{flex-wrap:wrap;gap:4px}
.steps-page .sourceLine{display:flex;gap:8px;align-items:center;justify-content:space-between;flex-wrap:wrap;font-size:var(--fs-sm);color:var(--mut)}
.steps-page .sourceLine>span{display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap}
.steps-page .revise{display:flex;gap:8px;margin-top:12px}
.steps-page .revise input{font-size:var(--fs-sm);background:var(--surface)}
.steps-page .revise button{flex-shrink:0;min-width:60px}
.steps-page .tabs{gap:20px;border-bottom:1px solid var(--line);margin-bottom:12px}
.steps-page .tabs button{color:var(--mut);padding:0 0 11px;border-bottom:2px solid transparent;font-size:var(--fs-sm)}
.steps-page .tabs button.on{color:var(--brand-2);font-weight:650;border-color:var(--brand)}
.steps-page .tabs button:hover{color:var(--brand-2)}
.steps-page .scroller{overflow:auto;width:100%;max-height:405px;border:1px solid var(--line);border-radius:var(--r-sm);margin:10px 0 7px;overscroll-behavior:contain}
.steps-page table{width:100%;border-collapse:separate;border-spacing:0;font-size:var(--fs-sm);line-height:1.55;text-align:left}
.steps-page th,.steps-page td{padding:9px 11px;border-bottom:1px solid var(--line);vertical-align:middle;white-space:nowrap}
.steps-page th{position:sticky;top:0;background:var(--surface-2);color:var(--mut);z-index:1;font-weight:600;font-size:var(--fs-label)}
.steps-page tr:last-child td{border-bottom:0}
.steps-page td b{color:var(--brand-2)}
.steps-page td.wrap{white-space:normal;min-width:142px;overflow-wrap:anywhere}
.steps-page .scroller .link{font-weight:650}
.steps-page .controls{margin-top:16px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px}
.steps-page .controls .primary{padding:8px 14px}
.steps-page .controls .outline{min-height:38px}
.steps-page .sub{color:var(--mut);font-size:var(--fs-sm);overflow-wrap:anywhere}
.steps-page .pickSample{max-width:60%;font-size:var(--fs-sm);padding:6px 28px 6px 9px}
.steps-page .mt16{margin-top:16px}
.steps-page .details{margin:12px 0}
.steps-page summary{cursor:pointer;font-size:var(--fs-sm);font-weight:550;color:var(--brand-2)}
.steps-page pre{font:var(--fs-sm)/1.6 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;padding:9px 12px;background:var(--surface-2);border-radius:var(--r-sm);max-height:250px;overflow:auto}
.steps-page .steps-foot{margin:20px 0 0;color:var(--mut);font-size:var(--fs-micro);display:flex;gap:12px;justify-content:space-between;flex-wrap:wrap}
.steps-page .choice,.steps-page .info{display:block;padding:12px 14px;border:1px solid var(--line);width:100%;text-align:left;border-radius:var(--r-sm);margin-top:9px;background:var(--surface);line-height:1.65}
.steps-page .choice:hover{border-color:color-mix(in srgb,var(--brand) 45%,var(--line));background:var(--surface-2)}
.steps-page .choice span:not(.tag){display:block;font-weight:400}
.steps-page .choice strong{font-size:var(--fs-body)}
.steps-page .choice p,.steps-page .info p{margin:4px 0}
.steps-page .empty{padding:28px 20px;color:var(--mut)}
.steps-page .empty h2,.steps-page .empty h3{margin-bottom:7px;color:var(--ink)}
.steps-page .empty .chips{margin-top:12px}
.steps-page .empty .outline{margin-top:14px}
.steps-page .sectionTop{margin:8px 0 16px;gap:14px}
.steps-page .sectionTop p{color:var(--mut);margin-top:5px;font-size:var(--fs-sm)}
.steps-page .search{display:flex;align-items:center;width:290px;max-width:100%;position:relative}
.steps-page .search i{position:absolute;left:10px;color:var(--mut)}
.steps-page .search input{padding-left:34px}
.steps-page .libgrid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-top:14px}
.steps-page .libitem{display:flex;flex-direction:column;justify-content:space-between;align-items:stretch;text-align:left;padding:16px;gap:10px;font-weight:400;line-height:1.65}
.steps-page .libitem:hover{border-color:color-mix(in srgb,var(--brand) 40%,var(--line));box-shadow:var(--shadow-2)}
.steps-page .libitem h3{font-size:var(--fs-body);margin-bottom:4px}
.steps-page .libitem p{color:var(--mut);font-size:var(--fs-sm)}
.steps-page .groups{font-size:var(--fs-micro);color:var(--brand-2);font-weight:600}
.steps-page .libitem .sub{padding-top:9px;border-top:1px solid var(--line)}
.steps-page .sourceDesc{font-size:var(--fs-sm);margin:9px 0;color:var(--mut)}
.steps-page dialog{background:var(--surface);color:var(--fg);border:1px solid var(--line);border-radius:var(--r-lg);box-shadow:var(--shadow-3);width:min(760px,94vw);padding:0;max-height:88vh;overflow:auto}
.steps-page dialog::backdrop{background:var(--scrim);backdrop-filter:blur(2px)}
.steps-page .modalHead{background:var(--surface);padding:16px 20px;border-bottom:1px solid var(--line);position:sticky;top:0;z-index:3}
.steps-page .modalHead h2{font-size:var(--fs-title)}
.steps-page #modalBody{padding:16px 20px 20px}
.steps-page #modalBody>p{margin-bottom:10px}
.steps-page #modalBody .actions{margin-top:14px}
.steps-page #modalBody .outline{padding:8px 11px}
.steps-page #modalBody h3{margin:14px 0 6px}
.steps-page .optin{font-weight:400;font-size:var(--fs-sm);display:flex;align-items:flex-start;gap:7px;margin:12px 0}
.steps-page .optin input{width:16px;height:16px;flex-shrink:0;accent-color:var(--brand)}
.steps-page .editRow{display:grid;grid-template-columns:100px 1fr 1fr 1fr;gap:12px;align-items:center;padding:6px 0}
.steps-page .editRow input{min-width:0;padding:7px}
.steps-page .editRow.head{font-size:var(--fs-sm);color:var(--mut)}
@media(min-width:1480px){.steps-page .panel,.steps-page .inputCard{padding:22px}.steps-page .hero{padding:22px 24px}.steps-page .stage{padding:15px}}
@media(max-width:1110px){.steps-page .panel,.steps-page .inputCard{padding:16px}.steps-page .hero{padding:17px}.steps-page .cells{width:190px}.steps-page .stats{gap:8px;grid-template-columns:1.3fr repeat(3,1fr)}.steps-page .stats strong{font-size:var(--fs-body)}.steps-page .stage{padding:11px}.steps-page .stage p{font-size:var(--fs-micro)}.steps-page #work{gap:12px}.steps-page .libgrid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:860px){.steps-page #work{grid-template-columns:minmax(0,1fr)}.steps-page .sectionTop{flex-wrap:wrap}.steps-page .steps-top{align-items:flex-start}.steps-page .steps-top-right{width:100%;justify-content:space-between}.steps-page .libgrid{gap:9px}.steps-page .output{scroll-margin:15px}.steps-page .search{width:100%}.steps-page .hero h1{font-size:var(--fs-title)}.steps-page .inputCard{scroll-margin:15px}}
@media(max-width:610px){.steps-page .stats{grid-template-columns:1fr 1fr;gap:8px;margin-top:12px;padding-top:9px}.steps-page .hero .cells{width:142px;top:0;opacity:.5}.steps-page .hero h1{font-size:var(--fs-body);max-width:82%}.steps-page .flow{display:grid;gap:7px}.steps-page .stage .big{font-size:var(--fs-body);margin-top:3px}.steps-page .stage p{margin-top:3px}.steps-page .tabs{gap:14px}.steps-page .libgrid{grid-template-columns:1fr}.steps-page .controls{align-items:flex-start}.steps-page .editRow{grid-template-columns:65px 1fr 1fr 1fr;gap:5px}.steps-page .editRow>div{font-size:var(--fs-micro)}.steps-page .editRow input{padding:5px}.steps-page .modalHead,.steps-page #modalBody{padding:13px}.steps-page .line{gap:5px}.steps-page .revise input{font-size:var(--fs-sm)}.steps-page .row{gap:7px}.steps-page #examples button{padding:4px 6px}.steps-page .steps-foot{gap:5px}}
@media(max-width:390px){.steps-page .inputCard,.steps-page .panel{padding:12px}.steps-page .tabs{gap:10px}.steps-page .hero h1{font-size:var(--fs-ui)}.steps-page .hero .cells{opacity:.22}.steps-page .chips{gap:4px}}
"""

BODY = r"""
<div class="steps-page" id="steps-page">
  <div class="steps-top">
    <div>
      <h1>工步库</h1>
      <p class="steps-sub">模板工步匹配、样品电流计算与候选工步导出</p>
    </div>
    <div class="steps-top-right">
      <nav id="nav" class="steps-nav" aria-label="页面">
        <button class="on" data-page="work">工步设计</button>
        <button data-page="library">工步库</button>
        <button data-page="recent">最近预览</button>
      </nav>
      <div class="steps-env"><span class="dot"></span>离线模拟<span class="ver">v0.2</span><button class="icon" data-a="help" title="使用说明" aria-label="使用说明" data-i="help"></button></div>
    </div>
  </div>

  <div id="work" class="view">
    <aside class="card inputCard">
      <div class="line"><h2><i data-i="tune"></i>测试需求</h2><button class="link" data-a="reset">重置示例</button></div>
      <label for="query">测试指令</label>
      <div class="composer">
        <textarea id="query" rows="3" maxlength="700" spellcheck="false" placeholder="输入材料、电压范围、倍率和圈数"></textarea>
        <div class="line"><button class="link tiny" data-a="goLibrary"><i data-i="book"></i>从工步库选取</button><small>Ctrl + Enter</small></div>
      </div>
      <div class="chips" id="examples" aria-label="示例指令"></div>
      <div class="rule"></div>
      <div class="line"><label for="samples">样品清单 <span id="demo" class="tag light">示例</span></label><div class="row"><button id="import" class="link" data-a="import"><i data-i="upload"></i>导入</button><button class="link" data-a="clear">清空</button></div></div>
      <input type="file" id="file" accept=".csv,.tsv,.txt" hidden>
      <p class="muted hint">每行填写样品编号、活性质量（mg），通道可留空。</p>
      <textarea id="samples" class="samples" rows="4" placeholder="例如 LCO-01,3.069,柜1-01" maxlength="18000" spellcheck="false"></textarea>
      <div class="line"><small id="sampleTip"></small><button class="link tiny" data-a="csvExample">下载样品表</button></div>
      <div class="basis"><strong>1C 比容量基准</strong><span id="basis">按工步匹配</span></div>
      <div id="error" role="alert" hidden></div>
      <button class="primary full" id="analyze" data-a="analyze"><i data-i="pulse"></i>生成工步预览</button>
      <p class="bottomNote"><i data-i="shield"></i>本地计算，不连接或启动测试柜</p>
    </aside>
    <div id="preview" class="output" aria-live="polite"></div>
  </div>

  <section id="library" class="view" hidden>
    <div class="sectionTop">
      <div><h1>模板工步</h1><p>17 类测试流程和 5 项文献方法。选择一项查看测试目的和具体步骤。</p></div>
      <div class="search"><i data-i="search"></i><input id="search" aria-label="搜索工步" placeholder="名称、材料或来源编号"></div>
    </div>
    <div id="filters" class="chips"></div>
    <div id="libraryRows"></div>
  </section>

  <section id="recent" class="view" hidden>
    <div class="sectionTop">
      <div><h1>最近预览</h1><p>最多保留本页最近 12 个批次。刷新或关闭网页后，记录会清空。</p></div>
      <button class="outline" data-a="clearHistory">清空记录</button>
    </div>
    <div id="recentRows"></div>
  </section>

  <p class="steps-foot">电研智枢 · 工步库 v2.0 <span>81 份原始文件，去重后 74 份配置。所有示例参数均需按实际电池与设备复核。</span></p>
  <dialog id="modal" aria-labelledby="modalTitle">
    <div class="modalHead line"><h2 id="modalTitle"></h2><button class="icon" aria-label="关闭" data-a="close" data-i="x"></button></div>
    <div id="modalBody"></div>
  </dialog>
</div>
"""


JS = r"""
'use strict';
const $=id=>document.getElementById(id);
const svgPath={
 help:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 4.5 2.6C12 12.5 12 13 12 14M12 17h.01',
 tune:'M3 6h7m4 0h7M3 12h1m4 0h13M3 18h11m4 0h3M14 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0M8 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
 pulse:'M2 12h5l3-9 4 18 3-9h5',book:'M12 5Q8 2 2 4v15q6-2 10 1 4-3 10-1V4q-6-2-10 1v15',
 upload:'M4 15v5h16v-5M12 16V4M7 9l5-5 5 5',download:'M4 15v5h16v-5M12 3v12M7 10l5 5 5-5',
 shield:'M12 2l8 3v7q0 6-8 10-8-4-8-10V5zM8 12l3 3 5-6',x:'M5 5l14 14M5 19 19 5',
 search:'M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0M16 16l6 6',layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
 edit:'M16 3l5 5L8 21H3v-5zM13 6l5 5',clock:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 6v6l4 2'
};
const ico=name=>'<svg class="i" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"><path d="'+svgPath[name]+'"/></svg>';
document.querySelectorAll('[data-i]').forEach(x=>x.innerHTML=ico(x.dataset.i));
const art='<svg class="cells" viewBox="0 0 245 130" aria-hidden="true" fill="none"><defs><linearGradient id="foil" x2="1" y2="0"><stop stop-color="#b1ead4" stop-opacity=".16"/><stop offset=".48" stop-color="#d6fff5" stop-opacity=".46"/><stop offset="1" stop-color="#55bfa9" stop-opacity=".2"/></linearGradient><pattern id="grid" width="13" height="13" patternUnits="userSpaceOnUse"><circle cx="4" cy="4" r=".75" fill="#d0fff2" opacity=".3"/></pattern></defs><rect width="245" height="130" fill="url(#grid)"/><g transform="translate(144 58) rotate(-13)" stroke="#baf2dc" stroke-opacity=".62">'+[23,6,-11].map((y,i)=>'<g transform="translate(0 '+y+')"><path d="M-58 0V10a58 18 0 0 0 116 0V0" fill="url(#foil)"/><ellipse rx="58" ry="18" fill="'+['#418475','#30786b','#419485'][i]+'"/><ellipse rx="51" ry="14"/><ellipse rx="47" ry="11" stroke-opacity=".36"/></g>').join('')+'<path d="M-11-11h22M0-15v8" stroke="#e0fff3" stroke-width="2.4" stroke-linecap="round"/></g></svg>';
const esc=s=>String(s??'').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[x]));
const btn=(a,t,cl='link',v='')=>'<button class="'+cl+'" data-a="'+a+'" data-v="'+esc(v)+'">'+t+'</button>';
const tag=(s,cl='')=>'<span class="tag '+cl+'">'+esc(s)+'</span>';
const table=(heads,rows,wrap=[])=>'<div class="scroller"><table><thead><tr>'+heads.map(h=>'<th scope="col">'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map((v,k)=>'<td'+(wrap.includes(k)?' class="wrap"':'')+'>'+esc(v??'—')+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
const pre=v=>'<pre>'+esc(typeof v==='string'?v:JSON.stringify(v,null,2))+'</pre>';
const presets=[['LCO 循环','P042'],['NCM811','P009'],['LCO 倍率','P008'],['恒流恒压','P029'],['先放后充','P025'],['LFP–PEO','P067']];
const names={1:'恒流充电',2:'恒流放电',3:'恒压充电',4:'搁置',5:'循环',6:'结束',7:'恒流恒压充电',13:'暂停（待核）',19:'恒压放电',20:'恒流恒压放电'};
const examples={'LCO':'LCO-001,3.069\nLCO-002,3.150','NCM811':'NCM-001,2.979','HC':'HC-001,4.365','LFP-PEO':'LFP-001,3.360','LNMO-Gr':'LNMO-001,6.800','SIC':'SIC-001,1.200','HAP':'HAP-001,5.800'};
const state={db:null,byID:{},types:{},open:[],plan:null,batch:null,active:0,tab:'samples',pending:null,demo:true,recents:[],filter:'全部',pin:'',useText:''};
const clean=s=>String(s||'').normalize('NFKC').trim().toUpperCase().replace(/[\u200B-\u200D\uFEFF]/g,'');
const vText=p=>p.lower!=null&&p.upper!=null?p.lower+'–'+p.upper+' V':'';
const rateText=b=>b.charge===b.discharge?b.charge+'C':b.charge+'C充'+b.discharge+'C放';
function label(p,i){
 if(p.role==='rate')return '第 '+(i+1)+' 档';
 if(p.role==='act'||(i===0&&p.role==='cycle'))return '活化';
 return i===p.legs.length-1?'正式循环':'过渡循环';
}
function describe(p,legs){
 if(legs===undefined)legs=p.legs;
 let a=p.material+' '+vText(p)+'，';
 if(p.firstDis)a+='先放后充，';
 if(p.role==='rate')return a+'倍率测试'+(legs===p.legs?'':'，'+legs.map(b=>rateText(b)+'×'+b.count+'圈').join('、'));
 if(p.cccv)a+='恒流恒压，';
 return a+legs.map((l,i)=>((p.cccv&&label(p,i)!=='活化')?(l.charge+'C充'+l.discharge+'C放'):rateText(l))+({'正式循环':'循环','活化':'活化','过渡循环':'过渡'}[label(p,i)])+l.count+'圈').join('，');
}
const more=[['L01',/ICI|间歇断流|短时断流/],['L02',/分段快充|多段快充/],['L03',/开路电压|OCV/],['L04',/日历老化/],['L05',/储锂法|AURBACH/],['T06',/中途恒压|预恒压|活化中.*恒压|3\.85V.*(?:24H|小时)/],['T05',/浮充|漏电流|阶梯恒压充电/],['T07',/自放电/],['T08',/EIS|阻抗/],['T09',/GITT|间歇恒流/],['T10',/PITT|阶梯恒压测试/],['T11',/CITT|分段恒流恒压/],['T12',/容量标定|定容|测容量/],['T13',/DCIR|内阻/],['T14',/HPPC|双向脉冲/],['T15',/SOC|回充/],['T16',/锂铜|LI[-|/]*CU/],['T17',/锂锂|LI[-|/]*LI|CCD|对称电池/]];
function lookup(s){
 const q=clean(s).replace(/\s/g,'');
 return more.find(([id,regex])=>regex.test(q)||q.includes(state.types[id].name.toUpperCase()))?.[0];
}
const fmtTime=sec=>{
 if(sec==null)return '未设';if(!sec)return '0 秒';
 const parts=[];if(sec>=3600)parts.push(Math.floor(sec/3600)+' 小时');sec%=3600;
 if(sec>=60)parts.push(Math.floor(sec/60)+' 分钟');if(sec%60)parts.push(+((sec%60).toFixed(3))+' 秒');
 return parts.join(' ');
};
const tint=p=>p.editable?tag('可调整'):tag('只读','light');
function prot(x){
 const v=x?.Volt;
 if(v?.Upper!=null&&v.Lower!=null)return v.Lower/1e4+' 至 '+v.Upper/1e4+' V';
 if(v?.Upper!=null)return '上限 '+v.Upper/1e4+' V';
 if(v?.Lower!=null)return '下限 '+v.Lower/1e4+' V';
 return '未单列';
}
const guard=p=>{const whole=prot(p.global_settings.Protect?.Main);const local=[...new Set(p.steps.map(x=>prot(x.protect)).filter(x=>x!=='未单列'))];return [whole!=='未单列'?'全局 '+whole:'',local.length?'逐步 '+local.join('、'):''].filter(Boolean).join(' · ')||'未见电压保护'};
const conditions=s=>{
 const l=s.limit;let a=[];
 if(l.Stop_Volt!=null)a.push('至 '+l.Stop_Volt/10000+' V');
 if(l.Volt!=null)a.push('保持 '+l.Volt/10000+' V');
 if(l.Time!=null)a.push(fmtTime(l.Time/1000));
 if(l.Stop_Rate!=null)a.push('截止 '+Number(l.Stop_Rate)+'C');
 if(l.Stop_Curr!=null)a.push('截止 '+l.Stop_Curr+' mA');
 if(l.Cap!=null)a.push('容量原值 '+l.Cap);
 if(s.type===5)a.push('回到第 '+l.Start_Step+' 步，共设 '+l.Cycle_Count+' 次');
 if(s.conditions)a.push('含条件跳转');
 if(s.expressions)a.push('含表达式');
 return a.join('，')||'—';
};
const stepsTable=steps=>table(['步序','动作','倍率','电流 mA','条件 / 跳转','逐步电压保护'],steps.map(s=>[s.id,names[s.type]||s.type,s.limit.Rate!=null?Number(s.limit.Rate)+'C':null,s.limit.Curr,conditions(s),prot(s.protect)]),[4]);
function footSource(p){
 const extras=p.steps.filter(s=>s.expressions||s.conditions);
 return '<p class="sourceDesc">来源 '+p.id+' · '+esc(p.name)+' · 工步文件 v'+p.version+'</p><p class="sub">电压保护　'+esc(guard(p))+'</p>'+(p.warning?'<p class="warn">'+esc(p.warning)+'</p>':'')+(extras.length?'<details class="details"><summary>查看条件与表达式原文</summary>'+pre(extras.map(s=>({step:s.id,conditions:s.conditions,expressions:s.expressions})))+'</details>':'')+'<details class="details"><summary>记录和保护参数原文</summary>'+pre({global:p.global_settings,steps:p.steps.filter(x=>x.protect||x.record).map(a=>({step:a.id,protect:a.protect,record:a.record}))})+'</details>';
}
function toast(msg){if(window.UI&&UI.toast)UI.toast(msg);}
function pop(title,s){$('modalTitle').textContent=title;$('modalBody').innerHTML=s+'<div role="alert" id="modalError" class="err" hidden></div>';if(!$('modal').open)$('modal').showModal();$('modal').scrollTop=0;}
function closePop(){if($('modal').open)$('modal').close()}
function note(s){$('error').hidden=!s;$('error').textContent=s||''}
function download(name,data,type){
 const u=URL.createObjectURL(new Blob([data],{type})),a=document.createElement('a');a.href=u;a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),15000);
}
function downloadBlob(blob,name){
 const u=URL.createObjectURL(blob),a=document.createElement('a');a.href=u;a.download=name;document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),15000);
}
async function api(path,body){
 const opt=body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
 const r=await fetch(path,opt);
 let data=null;try{data=await r.json()}catch(e){}
 if(!r.ok||!data||data.ok===false)throw new Error((data&&(data.error||data.msg))||('请求失败（HTTP '+r.status+'）'));
 return data;
}
function refreshCount(){
 const lines=$('samples').value.trim().split(/\n/).filter(s=>s.trim()).length;
 $('sampleTip').textContent=lines?'已填 '+lines+' 行 · 支持粘贴表格':'支持粘贴 Excel 两列或三列';
 $('demo').hidden=!state.demo;
}
function page(id){
 closePop();document.querySelectorAll('.view').forEach(el=>el.hidden=el.id!==id);
 document.querySelectorAll('#nav button').forEach(el=>{el.classList.toggle('on',el.dataset.page===id);el.setAttribute('aria-pressed',el.dataset.page===id)});
 if(id==='library')library();if(id==='recent')historyList();
 window.scrollTo({top:0});
}
function focusResult(){if(window.innerWidth<=860)$('preview').scrollIntoView({block:'start'});}
function clearOutput(msg){
 state.plan=state.batch=state.pending=null;state.active=0;state.tab='samples';note('');$('basis').textContent='按工步匹配';
 $('preview').innerHTML='<div class="card empty"><h2>'+ico('pulse')+'工步预览</h2><p>'+esc(msg)+'</p></div>';
}
function remember(){
 const h={query:$('query').value,samples:$('samples').value,demo:state.demo,src:state.plan.source.id,time:new Date().toLocaleTimeString('zh-CN',{hour12:false}),n:state.batch.samples.length};
 const prev=state.recents[0];if(prev&&prev.query===h.query&&h.src===prev.src&&prev.samples===h.samples&&prev.demo===h.demo)return;
 state.recents.unshift(h);state.recents=state.recents.slice(0,12);
}
function applyResult(plan,batch,canonical=false,save=true){
 const p=plan.source;
 if(state.demo)setDemo(p);
 if(canonical)$('query').value=describe(p,plan.legs);
 state.useText=$('query').value;state.plan=plan;state.batch=batch;state.pin=p.id;state.pending=null;
 state.active=0;state.tab='samples';note('');$('basis').textContent=p.basis+' mAh/g';refreshCount();draw();
 if(save)remember();
}
async function analyze(pin=state.pin,save=true,scroll=true){
 const q=$('query').value;
 clearOutput('请在左侧填写完整指令与样品质量。');
 try{
  const sent=$('samples').value;
  const res=await api('/neware/steps/api/analyze',{query:q,pin:pin||'',samples:sent});
  if(res.kind==='ready'){
   let plan=res.plan,batch=res.batch;
   if(state.demo){
    setDemo(plan.source);
    if($('samples').value!==sent){
     const c=await api('/neware/steps/api/compute',{source_id:plan.source.id,legs:plan.legs,samples:$('samples').value});
     batch=c.batch;
    }
   }
   applyResult(plan,batch,false,save);
  }else if(res.kind==='read'){
   const f=res.family_info||state.types[res.family];
   $('preview').innerHTML='<section class="card panel"><div class="line"><h2>'+esc(f.name)+'</h2>'+tag(f.id[0]==='L'?'文献参考':'原始流程','light')+'</div><p class="planNote">'+esc(f.purpose)+'</p><p>'+esc(f.flow)+'</p><p class="warn">已识别测试主题。这里只展示参考内容，未采用指令中的新参数，也没有生成样品工步。</p>'+btn('detail','查看'+(f.id[0]==='L'?'文献方法':'原始工步'),'primary',f.id)+'</section>';
  }else if(res.kind==='ask'){
   state.pending=res;
   $('preview').innerHTML='<div class="card empty"><h2>还需确认</h2><p>'+esc(res.message)+'</p><div class="chips">'+res.choices.map((v,j)=>btn('fill',esc(v.label),'outline',j)).join('')+'</div></div>';
  }else{
   state.pending=res;
   const distinct=new Map();
   for(const p of res.options){
    const key=p.signature+(p.role==='rate'?JSON.stringify(p.legs):'');
    if(!distinct.has(key))distinct.set(key,p);
   }
   $('preview').innerHTML='<div class="card panel"><h2>选择原始工步</h2><p class="hint">'+esc(res.message)+'</p>'+[...distinct.values()].map(p=>sourceButton(p,'pin')).join('')+(distinct.size<res.options.length?'<p class="sub">仅倍率和圈数不同的来源已合并，选择后按你的指令重新计算。</p>':'')+'</div>';
  }
  if(scroll)focusResult();
 }catch(e){note(e.message);$('preview').innerHTML='<div class="card empty"><h2>需要补充信息</h2><p>'+esc(e.message)+'</p>'+btn('goLibrary','查看工步库','outline')+'</div>'}
}
function setDemo(p){
 if(state.demo||!$('samples').value.trim()){
  $('samples').value=examples[p.material]||'样品01,3.000';state.demo=true;
 }
}
async function useSource(id,save=true,scroll=true){
 const p=state.byID[id];if(!p||!p.editable){note('此工步仅供查阅。');return}
 state.pin=id;setDemo(p);$('query').value=describe(p);
 refreshCount();if($('work').hidden)page('work');else closePop();await analyze(id,save,scroll);
}
function stageDetail(p,b){
 const s=p.steps.slice(b.start-1,b.loop-1);
 return s.map(a=>a.type===4?'搁置 '+fmtTime(+a.limit.Time/1000):a.type===7?'恒流恒压充':a.type===1?'充电':'放电').join(' · ');
}
function draw(){
 const {plan,batch}=state,p=plan.source,legs=plan.legs;
 const total=legs.reduce((s,b)=>s+b.count,0);
 let stageHTML=legs.length<=2?'<div class="flow">'+legs.map((l,i)=>'<div class="stage"><div class="line"><span class="stageTitle">'+esc(label(p,i))+'</span><strong>'+l.count+' 圈</strong></div><div class="big">'+(l.charge===l.discharge?l.charge+'C':l.charge+'C 充 / '+l.discharge+'C 放')+'</div><p>'+esc(stageDetail(p,p.legs[i]))+'</p></div>').join('')+'</div>':
 table(['阶段','充电倍率','放电倍率','圈数','对应工步'],legs.map((l,i)=>[label(p,i),l.charge+'C',l.discharge+'C',l.count,p.legs[i].start+'–'+p.legs[i].loop]));
 let closing=p.steps.slice(p.legs.at(-1).loop).filter(s=>s.type!==6);
 const cv=p.steps.find(s=>s.type===7);
 const special=[p.firstDis?'先放电后充电':'',cv?'恒压截止 '+cv.limit.Stop_Rate+'C':'',...closing.map(s=>s.type===19?'收尾沿用 '+s.limit.Rate+'C 恒压放电，保持 '+s.limit.Volt/10000+' V，截止 '+s.limit.Stop_Rate+'C':'循环结束后'+names[s.type]+' '+conditions(s))].filter(Boolean).join(' · ');
 const badge=state.demo?'示例预览':'批次预览';
 const unit=(a,k,t)=>'<div><small>'+a+'</small><strong>'+k+(t?'<em>'+t+'</em>':'')+'</strong></div>';
 $('preview').innerHTML='<section class="hero">'+art+'<div class="badge">'+tag(badge)+'<small>'+batch.samples.length+' 个样品</small></div><h1>'+esc(p.material)+' · '+esc(state.types[p.family].name)+'</h1><div class="stats">'+unit('电压范围',p.lower+'–'+p.upper,'V')+unit('总圈数',total,'圈')+unit('起始搁置',p.initial%3600===0?p.initial/3600:fmtTime(p.initial),p.initial%3600===0?'小时':'')+unit('工步数',p.steps.length,'步')+'</div></section>'+
 '<section class="card panel"><div class="line"><h2>'+ico('layers')+'循环安排</h2>'+btn('edit',ico('edit')+'调整倍率与圈数')+'</div>'+stageHTML+
 (special?'<div class="planNote">'+esc(special)+'</div>':'')+
 '<div class="sourceLine"><span>来源 '+p.id+' · '+(batch.changes.length?'已调整 '+batch.changes.length+' 个参数':'沿用原参数')+'</span>'+btn('sources','查看或更换来源')+'</div>'+
 (p.role!=='rate'?'<div class="revise"><input id="revision" aria-label="继续修改" placeholder="例如，循环改成 200 圈" maxlength="160">'+btn('revise','应用','outline')+'</div>':'')+'</section>'+
 '<section class="card panel"><div class="tabs">'+[['samples','样品电流'],['steps','完整工步'],['source','来源与保护']].map(([v,n])=>btn('tab',n,state.tab===v?'on':'',v)).join('')+'</div><div id="tabBody"></div><div class="controls"><div class="actions">'+btn('csv','电流表 CSV','outline')+btn('json','批次 JSON','outline')+'</div>'+(p.has_xml?btn('xml',ico('download')+'导出候选 XML','primary'):'<span class="sub">此版本仅导出预览数据</span>')+'</div></section>';
 drawTab();
}
function drawTab(){
 const {plan,batch}=state,p=plan.source,list=batch.samples,r=list[state.active],out=$('tabBody');
 document.querySelectorAll('.tabs button').forEach(b=>b.classList.toggle('on',state.tab===b.dataset.v));
 const chooser='<div class="line"><label for="active">查看样品</label><select class="pickSample" id="active">'+list.map((s,i)=>'<option value="'+i+'" '+(state.active===i?'selected':'')+'>'+esc(s.id)+' · '+s.mass_mg+' mg</option>').join('')+'</select></div>';
 if(state.tab==='samples'){
  const multi=plan.legs.length>2,chs=list.some(s=>s.channel_note);
  const split=plan.legs.some(l=>l.charge!==l.discharge);
  const cell=b=>b.charge_mA===b.discharge_mA&&!split?b.charge_mA:b.charge_mA+' / '+b.discharge_mA;
  out.innerHTML='<div class="line"><span class="sub">电流计算值（mA）'+(split?' · 充电 / 放电':'')+'</span>'+tag(list.length+' 个样品','light')+'</div>'+
  table(['样品编号','质量 mg',...(chs?['通道备注']:[]),'1C',...(!multi?r.stages.map(b=>b.name):['最大工作电流'])],list.map(s=>[s.id,s.mass_mg,...(chs?[s.channel_note]:[]),s.one_C_mA,...(!multi?s.stages.map(cell):[Math.max(...s.stages.flatMap(b=>[b.charge_mA,b.discharge_mA]))])]))+
  ((multi||p.cccv)?'<div class="mt16">'+chooser+table(['阶段','充电 mA','放电 mA',...(p.cccv?['恒压截止 mA']:[])],r.stages.map(s=>[s.name,s.charge_mA,s.discharge_mA,...(p.cccv?[s.cutoff_mA]:[])]))+'</div>':'')+
  '<p class="sub">按活性质量 × '+p.basis+' × 倍率 ÷ 1000 计算。完整工步按来源推定精度显示 '+p.precision+' 位小数内的值。</p>';
 }else if(state.tab==='steps'){
  out.innerHTML=chooser+stepsTable(r.steps)+'<p class="sub">循环次数按当前设置显示，计数方式仍需在新威客户端核对。完整工步保留原来的搁置、截止和收尾设置。</p>';
 }else{
  out.innerHTML=footSource(p)+(batch.changes.length?table(['阶段','修改项','原值','当前'],batch.changes.map(z=>[label(p,z.stage-1),{charge:'充电倍率',discharge:'放电倍率',count:'圈数'}[z.key],z.from,z.to])):'')+'<p class="warn">保护范围来自原配置，未核实电池适用性。样品通道仅作备注。</p>';
 }
 const sel=$('active');if(sel)sel.onchange=()=>{state.active=+sel.value;drawTab()};
}
function sourceButton(p,op){
 const name=[p.material||'通用示例',vText(p),p.basis?p.basis+' mAh/g':'',p.id].filter(Boolean).join(' · ');
 const ds=p.legs.map(l=>rateText(l)+' × '+l.count+'圈').join('，'),tail=p.steps.find(s=>s.type===19);
 return btn(op,'<strong>'+esc(name)+'</strong> '+tint(p)+'<span class="sub">'+esc(p.editable?('版本 '+p.version+' · 起始搁置 '+fmtTime(p.initial)+' · '+ds+(tail?' · 收尾 '+tail.limit.Rate+'C 恒压放电':'')):p.name+' · '+p.steps.length+' 步')+'</span><span class="sub">'+esc(guard(p))+'</span>'+(p.warning?'<span class="sub">'+esc(p.warning)+'</span>':''),'choice',p.id);
}
function pickSource(){
 const {plan}=state;
 pop('选择工步来源','<p class="muted">同一材料和电压范围可能对应不同的搁置时长、保护或收尾。选择后保留明确填写的倍率和圈数。</p>'+plan.options.map(p=>sourceButton(p,'swap')).join('')+'<div class="actions">'+btn('sourceDetail','查看当前原始工步','outline',plan.source.id)+'</div>');
}
function edit(){
 const {source:p,legs}=state.plan;
 pop('调整倍率与圈数','<p class="hint">充电和放电倍率分开填写。若要同步改变，请两栏一起修改。</p><div class="editRow head"><div>阶段</div><div>充电 C</div><div>放电 C</div><div>圈数</div></div>'+
 legs.map((b,i)=>'<div class="editRow values"><div>'+esc(label(p,i))+'</div>'+['charge','discharge','count'].map((key,j)=>'<input aria-label="'+esc(label(p,i)+['充电倍率','放电倍率','圈数'][j])+'" inputmode="decimal" value="'+b[key]+'" maxlength="10">').join('')+'</div>').join('')+
 '<div class="actions">'+btn('applyLegs','应用并重算','primary')+btn('close','取消','outline')+'</div>');
}
async function changeLegs(){
 const {source:p,options}=state.plan;
 const ls=[...document.querySelectorAll('.editRow.values')].map(r=>{
  const [charge,discharge,count]=[...r.querySelectorAll('input')].map((e,j)=>{
   const val=clean(e.value);if(!(j===2?/^\d+$/:/^(?:\d+|\d*\.\d{1,4})$/).test(val))throw new Error('请填写有效倍率和整数圈数。');return +val;
  });return {charge,discharge,count};
 });
 if(state.demo)setDemo(p);
 const res=await api('/neware/steps/api/compute',{source_id:p.id,legs:ls,samples:$('samples').value});
 const plan={...state.plan,legs:ls,options};
 applyResult(plan,res.batch,true,true);closePop();toast('已重新计算本批样品');
}
function library(){
 if(!state.db)return;
 const groups=['全部','可调整',...new Set(state.db.families.map(a=>a.group))];
 $('filters').innerHTML=groups.map(s=>btn('filter',esc(s),state.filter===s?'on':'',s)).join('');
 const q=clean($('search').value),special=lookup(q);
 const candidates=state.db.families.filter(f=>state.filter==='计算规则'||q||f.id[0]!=='R').map(f=>{
  const src=state.db.profiles.filter(p=>p.family===f.id),can=src.filter(p=>p.editable);
  const hits=!q||special===f.id||clean([f.group,f.name,f.purpose,f.flow,f.source.aliases?.join(' '),f.source.scope,f.source.name,...src.map(a=>[a.id,a.name,a.material,vText(a)].join(' '))].join(' ')).includes(q);
  const ok=state.filter==='全部'||state.filter==='可调整'&&can.length||f.group===state.filter;
  return {f,src,can,hits:hits&&ok};
 }).filter(x=>x.hits);
 $('libraryRows').innerHTML=candidates.length?'<div class="libgrid">'+candidates.map(({f,src,can})=>{
  const tips=can.length?tag('可调整'):f.id[0]==='L'?tag('文献参考','blue'):tag('只读','light');
  return btn('detail','<div class="line"><span class="groups">'+esc(f.group)+'</span>'+tips+'</div><div><h3>'+esc(f.name)+'</h3><p>'+esc(f.purpose)+'</p></div><div class="sub">'+esc(f.id[0]==='L'?f.source.scope:src.length+' 份配置 · '+([...new Set(src.map(p=>p.material).filter(Boolean))].join('、')||'通用示例'))+'</div>','card libitem',f.id);
 }).join('')+'</div>':'<div class="card empty">没找到相符的工步。试试输入 LCO、浮充或 GITT。</div>';
}
function detail(id){
 const f=state.types[id],lit=id[0]==='L',rule=id[0]==='R';
 let h='<p>'+esc(f.purpose)+'</p><div class="info"><strong>'+(rule?'原始表达式':'主要工步')+'</strong><p>'+esc(f.flow)+'</p><strong>'+(rule?'核对要点':'重点看什么')+'</strong><p>'+esc(f.metric)+'</p></div>';
 if(lit){
  const a=f.source.article;
  h+='<p class="warn">文献参考，未转换为设备工步。</p><p>'+esc(f.source.example)+'</p><p class="sub">'+esc(a.first_author+' · '+a.journal+' · '+a.year)+'</p><a href="'+esc(a.url)+'" target="_blank" rel="noopener noreferrer">查看论文（'+esc(a.doi)+'）</a>';
 }else{
  const arr=state.db.profiles.filter(p=>p.family===id),q=clean($('search').value);
  if(q)arr.sort((a,b)=>+clean(b.id+b.name).includes(q)-+clean(a.id+a.name).includes(q));
  h+='<h3>原始工步</h3><p class="muted">点选配置查看完整步骤。'+(arr.some(p=>p.editable)?'可调整的工步能带入工作区。':'当前仅供查阅。')+'</p>'+arr.map(p=>sourceButton(p,'sourceDetail')).join('');
 }
 pop(f.name,h);
}
function sourceDetail(id){
 const p=state.byID[id];
 pop(state.types[p.family].name+' · '+p.id,'<div class="line">'+tint(p)+btn('detail','本类全部来源','link',p.family)+'</div>'+footSource(p)+
  (p.editable?'<div class="actions">'+btn('useSource','用这份工步设计测试','primary',p.id)+'</div>':'<p class="warn">此配置保留原始数值，无法改写或下发。</p>')+
  stepsTable(p.steps)+'<p class="sub">原文件中的电流对应原始参数。请勿直接用于其他样品。</p>');
}
function historyList(){
 $('recentRows').innerHTML=state.recents.length?state.recents.map((r,i)=>btn('restore','<span class="sub">'+esc(r.time+' · '+r.n+' 个样品 · '+r.src+(r.demo?' · 演示数据':''))+'</span><strong>'+esc(r.query)+'</strong>','choice',i)).join(''):'<div class="card empty">生成预览后，可在这里重新打开这次会话中的测试。</div>';
}
async function recall(i){
 const h=state.recents[i];
 $('query').value=h.query;$('samples').value=h.samples;state.demo=h.demo;state.pin=h.src;refreshCount();page('work');await analyze(h.src,false,true);
}
async function exportFile(format,extra={}){
 const p=state.plan.source;
 const body={source_id:p.id,legs:state.plan.legs,samples:$('samples').value,format,query:state.useText,example_samples:state.demo,...extra};
 const r=await fetch('/neware/steps/api/export',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(!r.ok){let d=null;try{d=await r.json()}catch(e){};throw new Error((d&&(d.error||d.msg))||('导出失败（HTTP '+r.status+'）'));}
 const blob=await r.blob();
 let name='download';const cd=r.headers.get('Content-Disposition')||'';const m=cd.match(/filename\*=UTF-8''([^;]+)/i);if(m){try{name=decodeURIComponent(m[1])}catch(e){}}
 downloadBlob(blob,name);
}
async function refreshXmlPreview(){
 const el=$('xmlPreview');if(!el)return;
 try{
  const res=await api('/neware/steps/api/xml',{source_id:state.plan.source.id,legs:state.plan.legs,samples:$('samples').value,sample_index:state.active});
  if($('xmlPreview'))$('xmlPreview').innerHTML='<details class="details"><summary>查看候选 XML</summary>'+pre(res.xml)+'</details>';
 }catch(e){if($('xmlPreview'))$('xmlPreview').innerHTML='<p class="err">'+esc(e.message)+'</p>';}
}
async function offerXML(){
 const b=state.batch,s=b.samples[state.active],p=state.plan.source;
 if(!p.has_xml)return;
 pop('核对候选 XML','<p><strong>'+esc(b.material+' · '+vText(p)+' · '+b.samples.length+' 个样品')+'</strong></p><p class="warn">仅用于离线核对。单位、计数、保护和实际量程尚未通过测试柜验证，请勿直接导入执行。</p>'+
 (state.demo?'<p>当前使用示例质量，请勿当作实测值。</p>':'')+
 '<label for="xmlPick">当前样品</label><select id="xmlPick">'+b.samples.map((a,i)=>'<option value="'+i+'"'+(i===state.active?' selected':'')+'>'+esc(a.id)+' · '+a.mass_mg+' mg</option>').join('')+'</select><div id="xmlPreview" class="details"><p class="sub">正在生成候选 XML…</p></div><label class="optin"><input type="checkbox" id="agree">已核对样品和工步，仅用于离线检查。</label><div class="actions">'+btn('saveXML','下载当前 XML','outline')+(b.samples.length>1?btn('zip','下载整批 ZIP','primary'):'')+'</div>');
 const sync=()=>document.querySelectorAll('#modalBody .actions button').forEach(el=>el.disabled=!$('agree').checked);
 $('agree').onchange=sync;sync();
 $('xmlPick').onchange=async()=>{state.active=+$('xmlPick').value;drawTab();await refreshXmlPreview()};
 await refreshXmlPreview();
}
async function saveXML(all){
 const p=state.plan.source;
 if(!$('agree')?.checked||!p.has_xml)return;
 try{
  if(!all){await exportFile('xml',{sample_index:state.active});return;}
  await exportFile('zip');
 }catch(e){const el=$('modalError');if(el){el.hidden=false;el.textContent=e.message}else note(e.message)}
}
function help(){
 pop('使用说明','<h3>输入测试需求</h3><p>先选一个示例，或填写材料、电压上下限、倍率和圈数。常规循环可用“钴酸锂 3–4.7V，0.2C活化两圈，1C循环2000圈”。</p><h3>批量计算</h3><p>每行填样品编号和活性物质净质量（mg），支持逗号或 Excel 制表符。第三列可记柜号与通道，如 1-03。样品编号和通道备注不得重复。</p><p>1C 电流（mA）= 活性质量（mg）× 工步比容量基准（mAh/g）÷ 1000。电流计算值与工步取整值分别显示。</p><h3>继续调整</h3><p>点击“调整倍率与圈数”，或在当前方案下输入“活化改成0.5C，循环改成200圈”。更改材料、电压时，请重新匹配原工步。多份配置有差异时先选择来源。</p><h3>支持范围</h3><p>通过本地规则匹配，无需联网或密钥。40 份工步支持离线计算，其中 38 份版本 18 工步支持候选 XML。其余工步、计算规则及文献仅供查阅。论文链接需联网。</p><p>本页可处理每批最多 128 个样品，质量不超过 100 mg，最多三位小数。可输入 0 至 10C（不含 0）、1 至 9999 圈。以上是输入范围，不代表设备安全限值。</p><p class="warn">未连接设备。样品、通道和记录只保留在本页内存中，刷新前请导出需要的结果。</p>');
}
async function dispatch(a,v){
 switch(a){
  case 'help':return help();
  case 'goLibrary':state.filter='全部';$('search').value='';return page('library');
  case 'reset':state.demo=true;return useSource('P042',false,false);
  case 'clear':$('samples').value='';state.demo=false;refreshCount();clearOutput('填写样品后生成预览。');return $('samples').focus();
  case 'import':return $('file').click();
  case 'csvExample':return download('样品清单.csv','\uFEFF样品编号,活性质量(mg),通道备注\r\n样品01,3.069,1-01\r\n样品02,3.150,1-02\r\n','text/csv;charset=utf-8');
  case 'analyze':return analyze();
  case 'fill':$('query').value=state.pending.choices[+v].query;state.pin='';return analyze('',true,true);
  case 'pin':return analyze(v,true,true);
  case 'tab':state.tab=v;return drawTab();
  case 'edit':return edit();
  case 'applyLegs':return changeLegs();
  case 'revise':{
   const {source:p,legs,options}=state.plan;
   if(state.demo)setDemo(p);
   const res=await api('/neware/steps/api/revise',{source_id:p.id,legs,text:$('revision').value,samples:$('samples').value});
   const update=res.plan;update.options=options;
   applyResult(update,res.batch,true,true);toast('倍率和圈数已核对，样品电流已重算');break;
  }
  case 'sources':return pickSource();
  case 'swap':closePop();return analyze(v,true,true);
  case 'filter':state.filter=v;return library();
  case 'detail':return detail(v);
  case 'sourceDetail':return sourceDetail(v);
  case 'useSource':return useSource(v);
  case 'preset':return useSource(v,true,false);
  case 'close':return closePop();
  case 'restore':return recall(+v);
  case 'clearHistory':state.recents=[];historyList();return;
  case 'csv':return exportFile('csv');
  case 'json':return exportFile('json');
  case 'xml':return offerXML();
  case 'saveXML':return saveXML(false);
  case 'zip':return saveXML(true);
 }
}
document.addEventListener('click',async e=>{
 const b=e.target.closest('button');
 if(!b||b.disabled)return;
 try{
  if(b.dataset.page)return page(b.dataset.page);
  if(b.dataset.a)await dispatch(b.dataset.a,b.dataset.v);
 }catch(err){
  if($('modal').open&&$('modalError')){$('modalError').hidden=false;$('modalError').textContent=err.message;$('modalError').scrollIntoView({block:'nearest'})}
  else if(b.dataset.a==='revise'){toast(err.message);$('revision')?.focus()}
  else note(err.message);
 }
});
document.addEventListener('keydown',e=>{
 if(e.key==='Enter'&&!e.isComposing&&!$('modal').open){
  if(e.target.id==='revision'){e.preventDefault();document.querySelector('[data-a="revise"]').click()}
  else if((e.ctrlKey||e.metaKey)&&!$('work').hidden){e.preventDefault();analyze()}
 }
});
$('file').onchange=async e=>{
 const f=e.target.files[0];e.target.value='';if(!f)return;
 try{
  if(f.size>120000)throw new Error('文件过大，请只导入样品编号、质量和可选通道。');
  $('samples').value=(await f.text()).trim();
  $('samples').dispatchEvent(new Event('input'));toast('已读入样品清单，点击生成预览。');
 }catch(err){note('未替换原清单。'+err.message);}
};
$('search').oninput=library;
$('query').oninput=()=>{state.pin='';clearOutput('需求已修改，点击“生成工步预览”重新计算。')};
$('samples').oninput=()=>{state.demo=false;refreshCount();clearOutput('样品已修改，点击“生成工步预览”重新计算。')};
$('examples').innerHTML=presets.map(([n,s])=>btn('preset',n,'',s)).join('');
async function init(){
 try{
  const data=await api('/neware/steps/api/catalog');
  state.db=data;state.byID=Object.fromEntries(data.profiles.map(p=>[p.id,p]));state.types=Object.fromEntries(data.families.map(f=>[f.id,f]));state.open=data.profiles.filter(p=>p.editable);
  await useSource('P042',false,false);
 }catch(e){note('工步库加载失败：'+e.message);$('preview').innerHTML='<div class="card empty"><h2>工步库暂不可用</h2><p>'+esc(e.message)+'</p></div>';}
}
init();
"""


def render(root: Path) -> bytes:
    body = BODY + "<script>" + JS + "</script>"
    return layout.page(root, "工步库", body, "/neware/steps", extra_css=CSS)

