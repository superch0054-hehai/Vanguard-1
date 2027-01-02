from __future__ import annotations


def home_js() -> str:
    """首页的一点点交互。

    ★ aiAsk() 真的去调 GET /ai/chat（Task 4 接上）—— 契约只在 ui_ai.chat_reply()，
      前端只认 {"text", "actions"} 这个结构：回话按帧逐字吐、动作渲染成可点链接。
      界面**不猜也不编**（本地不做任何判断），答什么全由服务端给。
    ★ aiPick() 打开**选通道浮层**（Task 5 接上）：点主卡「开始分析」→ 确认四个通道
      → aiStart() 才 POST /ai/run 真起任务。前端这两条校验（都要选、不许重复）只是
      "早说一句"；**真正的把关在服务端**（report_start 同样拒绝空/重复通道）。

    ⚠ 将来要往这段 <script> 里插任何**动态值**（通道名、用户输入等）**必须走
      json.dumps(...) 再嵌入，绝不能 f-string 直接拼** —— 否则就是 XSS。
    """
    return """
function aiPick(){ aiOpen(); }
function aiOpen(){
  var m = document.getElementById('aimask');
  if (!m){ var t = document.getElementById('aimsg');
           if (t) t.textContent = '还没有采集到任何数据，无法开始分析。'; return; }
  var msg = document.getElementById('aimsg2');
  if (msg) msg.textContent = '';   /* ★ 清掉上一次启动留下的红字，不能当本次状态 */
  m.style.display = 'flex';
}
function aiClose(){
  var m = document.getElementById('aimask');
  if (m) m.style.display = 'none';
  var msg = document.getElementById('aimsg2'); if (msg) msg.textContent = '';
}
/* 进度页地址：两个入口（首页浮层 / 对话确认）**只在这里拼一次**。
   之前对话确认成功只跳 /ai/run（不带通道），进度页拿不到"本次对比"的四个通道。 */
function aiRunHref(v){
  var q = [];
  ['ds_a','ds_b','ds_c','ds_d'].forEach(function(k){
    if (v && v[k]) q.push(k + '=' + encodeURIComponent(v[k]));
  });
  ['a','b','c','d'].forEach(function(k){
    if (v && v[k]) q.push(k + '=' + encodeURIComponent(v[k]));
  });
  return q.length ? ('/ai/run?' + q.join('&')) : '/ai/run';
}
function aiStart(){
  var q = {}, roles = ['a','b','c','d'];
  roles.forEach(function(k){ var s = document.getElementById('pick_' + k);
                             q[k] = s ? s.value : ''; });
  var m = document.getElementById('aimsg2'), all = roles.map(function(k){ return q[k]; });
  if (!m) return;                       /* 浮层不在（没有数据）就不该走到这 */
  if (all.some(function(x){ return !x; })){ m.textContent = '四个通道都要选'; return; }
  if (new Set(all).size !== 4){ m.textContent = '四个通道必须各不相同'; return; }
  m.textContent = '正在开始…';
  fetch('/ai/run?a=' + encodeURIComponent(q.a) + '&b=' + encodeURIComponent(q.b)
        + '&c=' + encodeURIComponent(q.c) + '&d=' + encodeURIComponent(q.d), {method:'POST'})
    .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(d){
      if (d.ok){
        /* 成功就直接进进度页；不要把“已开始”写进红色错误行（那是上一轮残留的来源） */
        m.textContent = '';
        /* 服务端把真正起跑的通道回给我们；老服务端没有就从 q 兜底 */
        location.href = aiRunHref(d.a ? d : q);
        return;
      }
      m.textContent = d.msg || '起不来';
    })
    .catch(function(e){ m.textContent = '起不来：' + e; });
}
function aiEsc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
                  .replace(/>/g,'&gt;').replace(/"/g,'&quot;')
                  .replace(/'/g,'&#39;');
}
/* ── 助手状态（只读、只查一次；**不轮询**）────────────────────────────────
   后端只查 QwenPaw 的配置（版本 / 生效模型 / 模型参数 / MCP 工具），
   不会让模型生成任何东西，连不上也只是 ok=false（页面照常能用）。
   ★ 工具调用探针只给运维命令行用 —— 它会真占一次模型执行槽，首页永不带。
   ★ 失败文案用人话：不把 HTTP 状态码之类的程序词摆到用户面前。 */
function aiHealthSet(cls, text){
  var el = document.getElementById('aihealth');
  if (!el) return;
  el.className = 'aihealth' + (cls ? ' ' + cls : '');
  el.textContent = text || '';
  el.hidden = !text;
}
function aiHealthCheck(){
  fetch('/ai/agent/health').then(function(r){
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }).then(function(d){
    if (d && d.ok){ aiHealthSet('ok', '助手正常'); return; }
    var bad = (d && d.failed) || [];
    if (d && d.unreachable){ aiHealthSet('bad', '助手不可达'); return; }
    if (!bad.length){ aiHealthSet('', '助手状态未知'); return; }
    /* MCP 工具没同步是运维/注册问题，与模型配置坏掉分开说 */
    if (bad.length === 1 && bad[0] === 'MCP 工具'){
      aiHealthSet('warn', 'MCP 未同步'); return;
    }
    /* 「体检」不是配置层（例如上一次体检还没结束）—— 说"状态未知"比误报配置异常诚实 */
    if (bad.length === 1 && bad[0] === '体检'){
      aiHealthSet('', '助手状态未知'); return;
    }
    aiHealthSet('bad', '助手配置异常：' + bad.join('、'));
  }).catch(function(){ aiHealthSet('', '助手状态未知'); });
}
var AIA_T = null, AIA_PEND = '';
/* 首页一打开就盯着"有没有助手交过来的请求"、并绑好回车发送 */
try { aiBindEnter(); } catch (e) {}
try { aiHealthCheck(); } catch (e) {}
/* ★ 只在加载时采样一次：会话中途改系统设置不生效 —— 可接受，不值得为它挂 media 监听。 */
var AIA_REDUCED = !!(window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
function aiStopTyping(){ if (AIA_T){ clearInterval(AIA_T); AIA_T = null; } AIA_PEND = ''; }
/* ── 首页对话框：**真流式**问答 ─────────────────────────────────────────────
   后端 /ai/ask 把 agent 的回答逐字转回来，这里只认四种事件：
     event: status data: {"text":"正在查这颗电芯的数据…"}  ← 它去查数据了（正文还没开始）
     event: delta  data: {"text":"片段"}                ← 逐字
     event: done   data: {"text":"整段","actions":[…]}   ← 动作永远是我们自己的指路动作
     event: error  data: {"code":"…","message":"原因"}   ← 连不上 / agent 自己失败
   ★ agent 不可用 → **退回规则后端** /ai/chat（关键词指路），并把原因**如实写出来**，
     不假装"它答了"。
   ★ 会话：session_id 存在浏览器里，多轮上下文由 agent 侧按它维护（我们不用回传历史）；
     「开始新对话」= 丢掉这个 id。
   ───────────────────────────────────────────────────────────────────────── */
/* ── 待确认条：助手说"我想请你出这份报告"，这里给一个真正会动手的按钮 ─────────
   ★ 分工：agent 那边**只会登记请求**（它自己启动不了任何东西）；开跑只在这条路上 ——
     人点「开始生成」→ POST /ai/report-approve → 后端重新校验通道 → 起任务（与首页浮层同一条）。
   ★ 每 3 秒问一次 /ai/pending：用户可能先跟助手说话、再回头看页面。 */
var AIC_T = null, AIC_SIG = null;
var AIC_FOCUS = /(?:^|[?&])pending=1(?:&|$)/.test(((window.location || {}).search) || '');
try { aiConfirmPoll(); } catch (e) {}
function aiConfirmRender(p, running){
  var el = document.getElementById('aiconfirm');
  if (!el) return;
  /* ★ 只在**内容变了**才重建 DOM：每 3 秒重建一次会把用户正要点的那个按钮换掉
     （实测：自动化点击卡在"等待按钮"，真人手快也会点空）。 */
  var sig = (p && p.ds_a && p.ds_b)
          ? [p.ds_a, p.ds_b, p.ds_c || "", p.ds_d || "", running ? "r" : "-"].join("|") : "";
  if (sig === AIC_SIG) return;
  AIC_SIG = sig;
  if (!sig){ el.hidden = true; el.innerHTML = ""; return; }
  el.hidden = false;
  var na = aiEsc(p.names_a || p.ds_a), nb = aiEsc(p.names_b || p.ds_b);
  var nc = aiEsc(p.names_c || p.ds_c || ""), nd = aiEsc(p.names_d || p.ds_d || "");
  var pairs = "长循环 <b>" + na + " vs " + nb + "</b>";
  if (p.ds_c && p.ds_d) pairs += "　倍率 <b>" + nc + " vs " + nd + "</b>";
  var un = (p.unfinished && p.unfinished.length)
         ? "<div class='aiunfin'>包含未完成数据集：" + aiEsc(p.unfinished.join("、"))
           + "。数据仍会增长，需要再次确认。</div>" : "";
  el.innerHTML = "<div>分析助手想生成一份报告：" + pairs
               + "（共四份数据集，约 1 分钟，过程可见）" + un
               + (running ? "<br><span class='muted'>不过现在正有一份在跑，先等它跑完。</span>" : "")
               + "</div><div class='btns'>"
               + "<button type='button' id='aicgo'" + (running ? " disabled" : "") + ">开始生成</button>"
               + "<button type='button' class='ghost' id='aicno'>先不用</button></div>";
  if (AIC_FOCUS && el.scrollIntoView){
    el.scrollIntoView({block: 'center'}); /* 在内容展开后定位，避免只滚到旧的空壳高度。 */
    AIC_FOCUS = false;
  }
  var go = document.getElementById('aicgo'), no = document.getElementById('aicno');
  var needConfirm = !!(p.unfinished && p.unfinished.length);
  var confirmed = false;
  if (go) go.onclick = function(){
    if (needConfirm && !confirmed){
      confirmed = true;
      go.disabled = false;
      go.textContent = "再次点击确认使用未完成数据集";
      return;
    }
    go.disabled = true; go.textContent = "正在开始…";
    var url = '/ai/report-approve' + (needConfirm ? '?confirm_unfinished=1' : '');
    fetch(url, {method: 'POST'}).then(function(r){ return r.json(); })
      .then(function(d){
        if (d && d.ok){
          window.location.href = aiRunHref(d.ds_a ? d
              : {ds_a: p.ds_a, ds_b: p.ds_b, ds_c: p.ds_c, ds_d: p.ds_d});
          return;
        }
        go.disabled = false; go.textContent = "开始生成";
        AIC_SIG = null; aiConfirmRender(null, false);
        var m = document.getElementById('aimsg');
        if (m) m.innerHTML = "<div class='aians muted'>没能开始：" + aiEsc((d && d.msg) || "未知原因") + "</div>";
      })
      .catch(function(){ go.disabled = false; go.textContent = "开始生成"; });
  };
  if (no) no.onclick = function(){
    fetch('/ai/report-reject', {method: 'POST'}).then(function(){
      AIC_SIG = null; aiConfirmRender(null, false);
    });
  };
}
function aiConfirmRead(){
  fetch('/ai/pending').then(function(r){ return r.json(); })
    .then(function(d){ aiConfirmRender(d && d.pending, !!(d && d.running)); })
    .catch(function(){});
}
function aiConfirmPoll(){
  if (AIC_T) return;
  aiConfirmRead();                 /* 新入口立即显示待确认请求，后续继续轮询。 */
  AIC_T = setInterval(aiConfirmRead, 3000);
}
/* ★ P2：sid 一律由服务端在首个 session 事件里给；这里只保存本轮当前会话号。
   不生成 web- 号、也不写 localStorage（旧键只清理、不续写）。 */
var AI_SID = null;
try { window.localStorage.removeItem('ailab_sid'); } catch (e) {}
function aiSid(){ return AI_SID; }
function aiQuick(show){
  /* ★ 一开始聊就把"快捷操作"那四张卡收起来（用户反馈：回答下边又出现同样四个按钮 = 重复）。
     空状态才显示它们 —— 它本来就是"不知道问什么时"的入口。 */
  var q = document.getElementById('aiquick');
  if (q) q.style.display = show ? '' : 'none';
}
function aiNewChat(keepDraft){
  AI_SID = null; AI_TITLE = '';        /* 下一条问题交给服务端新建平台会话 */
  try { window.localStorage.removeItem('ailab_sid'); } catch (e) {}
  aiStopTyping();
  var m = document.getElementById('aimsg');
  if (m) m.innerHTML = "";
  aiQuick(true);                       /* 回到空状态：卡片回来 */
  var el = document.getElementById('aigq');
  if (el){ if (!keepDraft) el.value = ''; el.style.height = ''; try { el.focus(); } catch (e) {} }
  aiStateSet('new');
  aiSessMark();                        /* 列表高亮清掉（不发任何请求） */
}
/* ── 任务列表改版（2/5）：两态状态机 + 左栏任务列表 ─────────────────────────
   ★ 会话列表、回放、改名/删除、搜索全在这里；服务端仍只给 /ai/sessions* 数据。
   ★ 所有函数对元素做空值保护：元素不在时整块是空操作，不影响其它页面。
   ★ 回放文本一律 textContent，不拿 innerHTML 拼历史原文。 */
var AI_STATE = 'new', AI_TITLE = '', AI_SESSIONS = [], AI_BOOT = true;
/* 路由传入的草稿只作为 DOM value 使用，绝不拼进脚本或任何会话记录。 */
var AI_ROUTE_PREFILL = ((document.getElementById('qa-page') || {}).getAttribute('data-route-prefill') === '1')
  ? ((document.getElementById('aigq') || {}).value || '') : '';
var AI_SESS_T = null;
if (AI_ROUTE_PREFILL){
  /* 先锁定新会话状态，再异步加载历史列表，避免快速发送后被列表回调重置。 */
  AI_BOOT = false;
  AI_ROUTE_PREFILL = '';
  aiNewChat(true);
}
function aiStateSet(st){
  AI_STATE = st;
  var page = document.getElementById('qa-page');
  if (page) page.className = 'qa-page ' + st;
  var head = document.getElementById('qa-head');
  if (head){ head.hidden = (st !== 'chat'); head.textContent = AI_TITLE || '任务'; }
  var empty = document.getElementById('qa-empty');
  if (empty) empty.hidden = (st !== 'new');
  var mic = document.getElementById('aimic'), ctx = document.getElementById('aictx');
  /* 话筒两态都显示：空状态也能用语音提问；能不能录由 aiRecHint() 置灰说明。
     （旧逻辑在这里把空状态的话筒藏了 —— 用户 2026-12-11 问“语音输入按钮呢”。） */
  if (mic) mic.hidden = false;
  if (ctx) ctx.hidden = (st !== 'chat');
}
function aiSessWhen(ts){
  var t = new Date(String(ts || '').replace(' ', 'T'));
  if (isNaN(t.getTime())) return '更早';
  var now = new Date();
  var d0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  var d = t.getTime();
  if (d >= d0) return '今天';
  if (d >= d0 - 86400000) return '昨天';
  if (d >= d0 - 7 * 86400000) return '近 7 天';
  return '更早';
}
function aiSessRender(list){
  var box = document.getElementById('rail-list'); if (!box) return;
  box.innerHTML = '';
  var groups = {'今天': [], '昨天': [], '近 7 天': [], '更早': []};
  (list || []).forEach(function(s){ groups[aiSessWhen(s.updated_at)].push(s); });
  Object.keys(groups).forEach(function(g){
    if (!groups[g].length) return;
    var lab = document.createElement('div'); lab.className = 'rail-group-label';
    lab.textContent = g; box.appendChild(lab);
    groups[g].forEach(function(s){
      var row = document.createElement('div');
      row.className = 'rail-task' + (s.sid === AI_SID ? ' on' : '');
      var b = document.createElement('button'); b.type = 'button'; b.className = 'rail-task-main';
      b.textContent = s.title || '未命名任务';
      b.setAttribute('data-sid', s.sid || '');
      b.setAttribute('aria-current', s.sid === AI_SID ? 'true' : 'false');
      b.onclick = function(){ aiSessOpen(s.sid, s.title); };
      var ren = document.createElement('button'); ren.type = 'button'; ren.className = 'rail-act';
      ren.textContent = '改名'; ren.setAttribute('aria-label', '改名');
      ren.onclick = function(ev){ if (ev && ev.stopPropagation) ev.stopPropagation();
                                  aiSessRename(s.sid, s.title); };
      var del = document.createElement('button'); del.type = 'button'; del.className = 'rail-act';
      del.textContent = '删'; del.setAttribute('aria-label', '删除');
      del.onclick = function(ev){ if (ev && ev.stopPropagation) ev.stopPropagation();
                                  aiSessDelete(s.sid); };
      row.appendChild(b); row.appendChild(ren); row.appendChild(del);
      box.appendChild(row);
    });
  });
}
function aiSessLoad(q){
  var url = '/ai/sessions?limit=100' + (q ? '&q=' + encodeURIComponent(q) : '');
  return fetch(url).then(function(r){ return r.json(); }).then(function(d){
    if (!d || !d.ok) return;
    AI_SESSIONS = d.sessions || [];
    aiSessRender(AI_SESSIONS);
    if (AI_BOOT){
      AI_BOOT = false;
      if (AI_SESSIONS.length) aiSessOpen(AI_SESSIONS[0].sid, AI_SESSIONS[0].title);
      else aiNewChat();
    }
  }).catch(function(){});
}
function aiSessOpen(sid, title){
  if (!sid) return;
  fetch('/ai/sessions/messages?sid=' + encodeURIComponent(sid))
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (!d || !d.ok) return;
      AI_SID = sid; AI_TITLE = title || '';
      var m = document.getElementById('aimsg'); if (m) m.innerHTML = '';
      (d.messages || []).forEach(function(msg){
        var el = document.createElement('div');
        el.className = 'aians ' + (msg.role === 'user' ? 'aiuser' : 'aiassistant');
        el.textContent = String(msg.text || '');
        m.appendChild(el);
      });
      aiStateSet('chat'); aiSessMark();
      aiScrollBottom();
    }).catch(function(){});
}
function aiScrollBottom(){
  var m = document.getElementById('aimsg');
  if (m) m.scrollTop = m.scrollHeight || 0;
}
function aiSessMark(){
  var rows = document.querySelectorAll('#rail-list .rail-task');
  for (var i=0;i<rows.length;i++){
    var b = rows[i].querySelector('.rail-task-main');
    var on = b && b.getAttribute('data-sid') === AI_SID;
    rows[i].className = 'rail-task' + (on ? ' on' : '');
    if (b) b.setAttribute('aria-current', on ? 'true' : 'false');
  }
}
function aiSessRename(sid, title){
  var t = window.prompt('新标题', title || '');
  if (t === null || t === undefined) return;
  t = String(t).trim(); if (!t) return;
  fetch('/ai/sessions/rename', {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sid: sid, title: t})})
    .then(function(r){ return r.json(); })
    .then(function(d){ if (d && d.ok) aiSessLoad(aiSessQ()); })
    .catch(function(){});
}
function aiSessDelete(sid){
  if (!window.confirm('删除这个会话？')) return;
  fetch('/ai/sessions/delete', {method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({sid: sid})})
    .then(function(){
      if (sid === AI_SID) aiNewChat();
      aiSessLoad(aiSessQ());
    }).catch(function(){});
}
function aiSessQ(){ var el = document.getElementById('rail-search'); return el ? String(el.value || '') : ''; }
function aiSessBind(){
  var q = document.getElementById('rail-search');
  if (q && q.addEventListener){
    q.addEventListener('input', function(){
      if (AI_SESS_T) clearTimeout(AI_SESS_T);
      AI_SESS_T = setTimeout(function(){ AI_SESS_T = null; aiSessLoad(aiSessQ()); }, 250);
    });
  }
  var n = document.getElementById('rail-new');
  if (n) n.onclick = function(){ aiNewChat(); };
}
/* ★ **点发送就清空输入框、焦点还回去** —— 用户 2026-10-16 定的（与其他聊天应用一致）。
   （我先做成了"答完才清"，用户当场纠正：应该是发出去就空。） */
function aiClearQ(){
  var el = document.getElementById('aigq');
  if (!el) return;
  el.value = "";
  el.style.height = "";                /* 发出后高度复位（多行草稿不把输入框撑住） */
  try { el.focus(); } catch (e) {}
}
/* 回车=发送（Shift+回车不拦）—— ★ 放在这里而不是内联 script：
   一是前端行为都收在一处，二是 Node 桩能直接跑它（内联那段桩里跑不到）。
   ⚠ 自动化点击/按键**送不进真键盘事件**（2026-10-16 实测 press("Enter") 页面收不到 keydown），
     所以这条只能靠桩里的"注册了没、调了会不会发"来钉。 */
function aiBindEnter(){
  var el = document.getElementById('aigq');
  if (!el || !el.addEventListener) return;
  el.addEventListener('keydown', function(e){
    if (e && e.key === 'Enter' && !e.shiftKey){
      /* ★ 中文输入法正在组词/候选确认（isComposing 或 keyCode 229）→ 这次回车只选词，不发送 */
      if (e.isComposing || e.keyCode === 229) return;
      e.preventDefault(); aiAsk();
    }
  });
  el.addEventListener('input', function(){
    /* 三行以内不滚：先归零再按内容长，最高 160px（再高就滚动） */
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight || 0, 160) + 'px';
  });
  if (document.addEventListener){
    document.addEventListener('keydown', function(e){
      if ((e.ctrlKey || e.metaKey) && String(e.key || '').toLowerCase() === 'n'){
        e.preventDefault(); aiNewChat();
      }
    });
  }
}
/* ── P2 批 2：每轮一个 .aiturn ─────────────────────────────────────────────
   ★ 追问**追加**到 #aimsg 末尾，不重置已有内容（打开历史会话后再提问，旧消息不再被冲掉）；
     只有 aiNewChat() 清空整块。
   ★ 每轮的问题/回答/动作/Guard/兜底说明都取**本轮局部引用**，两轮同时存在也互不覆盖。
   ★ 顺序仍是**回答在前、动作按钮在后** —— 反过来读起来像"先让你点、才回答"。 */
function aiTurnNew(q){
  var m = document.getElementById('aimsg');
  if (!m) return null;
  var turn = document.createElement('div'); turn.className = 'aiturn';
  var ask = document.createElement('div'); ask.className = 'aians aiuser';
  ask.textContent = q;                 /* ★ 问题只走 textContent，不拼 HTML */
  var ans = document.createElement('div'); ans.className = 'aians'; ans.textContent = '…';
  var acts = document.createElement('div'); acts.className = 'aido';
  var guard = document.createElement('div'); guard.className = 'aiguard'; guard.hidden = true;
  var why = document.createElement('div'); why.className = 'aiwhy';
  turn.appendChild(ask); turn.appendChild(ans); turn.appendChild(acts);
  turn.appendChild(guard); turn.appendChild(why);
  m.appendChild(turn);
  aiScrollEnd(turn);
  return {turn: turn, ans: ans, acts: acts, guard: guard, why: why};
}
/* 滚到最新一轮：会话区本身是滚动容器，优先直接滚到底；桩里没有 scrollHeight 时退回 scrollIntoView */
function aiScrollEnd(el){
  try {
    var m = document.getElementById('aimsg');
    if (m && typeof m.scrollHeight === 'number'){ m.scrollTop = m.scrollHeight; return; }
    if (el && el.scrollIntoView){ el.scrollIntoView({block: 'end'}); return; }
    if (window.scrollTo && document.body){
      window.scrollTo(0, document.body.scrollHeight || 0);
    }
  } catch (e) {}
}
/* 从本轮元素回溯到 .aiturn，再取同类兄弟（给 aiFallback 找本轮的动作格） */
function aiTurnPart(el, cls){
  var t = el;
  while (t && !(t.className && String(t.className).split(/\\s+/).indexOf('aiturn') >= 0)){
    t = t.parentNode;
  }
  if (!t || !t.children) return null;
  for (var i = 0; i < t.children.length; i++){
    var c = t.children[i];
    if (c && String(c.className || '').split(/\\s+/).indexOf(cls) >= 0) return c;
  }
  return null;
}
/* ── Guard 提示：只在 done.guard.violations 非空时露出；最多列 5 个 raw ─────── */
function aiGuardSet(el, g){
  if (!el) return;
  var vs = (g && g.violations) || [];
  if (!vs.length){ el.hidden = true; el.textContent = ''; return; }
  var raws = vs.slice(0, 5).map(function(v){
    var raw = v && v.raw;
    if (raw === undefined || raw === null || raw === '') raw = v ? v.value : '';
    return String(raw === undefined || raw === null ? '' : raw);
  });
  el.textContent = '⚠ ' + vs.length + ' 个数字未核到来源：' + raws.join('、');
  el.hidden = false;
}
/* ── 上下文环：done.context = {max_model_len,budget,estimated,level} ─────────
   ★ 没有 context / level==='unknown' → 明确写「上下文：未知」，不猜百分比；
     每一次 done 都刷新（拿不到也显示未知，让用户知道这个信息目前拿不到）。
   ★ 圆环用内联 SVG（circle + stroke-dasharray）；颜色只做 ok/warn 功能区分。 */
function aiCtxSvg(tag){
  if (document.createElementNS){
    try { return document.createElementNS('http://www.w3.org/2000/svg', tag); }
    catch (e) {}
  }
  return document.createElement(tag);
}
function aiCtxSet(ctx){
  var el = document.getElementById('aictx');
  if (!el) return;
  el.hidden = false;
  el.innerHTML = '';
  el.title = '';
  var txt = document.createElement('span'); txt.className = 'aictxt';
  var budget = ctx ? Number(ctx.budget) : 0;
  var estimated = ctx ? Number(ctx.estimated) : NaN;
  if (!ctx || ctx.level === 'unknown' || !(budget > 0) || !isFinite(estimated)){
    txt.textContent = '上下文：未知';
    el.appendChild(txt);
    return;
  }
  var pct = Math.max(0, Math.min(1, estimated / budget));
  var shown = Math.round(pct * 100);
  var R = 8, C = 2 * Math.PI * R, dash = C * pct;
  var svg = aiCtxSvg('svg');
  svg.setAttribute('class', 'aictxring');
  svg.setAttribute('width', '20'); svg.setAttribute('height', '20');
  svg.setAttribute('viewBox', '0 0 20 20');
  var bg = aiCtxSvg('circle');
  bg.setAttribute('cx', '10'); bg.setAttribute('cy', '10'); bg.setAttribute('r', String(R));
  bg.setAttribute('fill', 'none');
  bg.setAttribute('stroke', 'rgba(100,116,139,.25)'); bg.setAttribute('stroke-width', '3');
  var fg = aiCtxSvg('circle');
  fg.setAttribute('cx', '10'); fg.setAttribute('cy', '10'); fg.setAttribute('r', String(R));
  fg.setAttribute('fill', 'none'); fg.setAttribute('stroke-width', '3');
  fg.setAttribute('stroke', ctx.level === 'warn' ? 'var(--warn,#9a6700)' : 'var(--accent,#0b6fd8)');
  fg.setAttribute('stroke-dasharray', dash.toFixed(2) + ' ' + (C - dash).toFixed(2));
  fg.setAttribute('transform', 'rotate(-90 10 10)');
  svg.appendChild(bg); svg.appendChild(fg);
  el.appendChild(svg);
  txt.textContent = '上下文 ' + shown + '%';
  el.appendChild(txt);
  el.title = '已估算 ' + estimated + ' / ' + budget;
}
function aiAsk(){
  var el = document.getElementById('aigq'), m = document.getElementById('aimsg');
  var q = (el.value || '').trim();
  if (!q) return;
  if (AI_STATE !== 'chat') aiStateSet('chat');   /* 首问/新建后发问 → 从 new 切到 chat */
  aiStopTyping();
  aiClearQ();                          /* ★ 点发送就把框清空（问题已经送出去了） */
  aiQuick(false);                      /* 开始对话 → 收起快捷卡（回答就落在输入框正下方） */
  var t = aiTurnNew(q);                /* ★ 追加一轮，不重置 #aimsg */
  if (!t) return;
  var send = document.getElementById('aisend');
  if (send) send.disabled = true;      /* 流式期间不许重复发送 */
  var box = t.ans, got = "", fin = false;
  var url = '/ai/ask?q=' + encodeURIComponent(q)
          + (AI_SID ? ('&sid=' + encodeURIComponent(AI_SID)) : '');
  fetch(url)
    .then(function(r){
      if (r.status === 401){
        aiNeedUnlock(box, t.why);
        aiScrollEnd(t.turn);
        if (send) send.disabled = false;
        return;
      }
      if (!r.ok || !r.body) throw new Error('HTTP ' + r.status);
      var rd = r.body.getReader(), dec = new TextDecoder(), buf = "";
      function pump(){
        return rd.read().then(function(res){
          if (res.done){
            if (!fin) aiFallback(q, got, "", box, t.why);
            aiScrollEnd(t.turn);
            if (send) send.disabled = false;   /* 流结束（含 done/断流）恢复发送 */
            return;
          }
          buf += dec.decode(res.value, {stream: true});
          var parts = buf.split(String.fromCharCode(10, 10));   /* SSE：一帧以空行结束 */
          buf = parts.pop();
          for (var i = 0; i < parts.length; i++){
            var ev = "delta", data = "";
            parts[i].split(String.fromCharCode(10)).forEach(function(ln){
              if (ln.indexOf('event: ') === 0) ev = ln.slice(7).trim();
              else if (ln.indexOf('data: ') === 0) data += ln.slice(6);
            });
            if (!data) continue;
            var d = null;
            try { d = JSON.parse(data); } catch (e) { continue; }
            if (ev === 'delta'){ got += (d.text || ""); box.textContent = got; }
            else if (ev === 'status'){
              /* 它去查数据了：正文一个字还没到，先在同一个框里说一句"正在查…"。
                 ★ 不另开元素、也不用手动清理 —— 正文一到 box 就被整段覆盖，
                   所以这里只在"还没吐字"时才写（否则会把已经吐出的半句盖掉）。 */
              if (!got) box.textContent = d.text || "";
            }
            else if (ev === 'session'){
              /* 服务端新建平台会话时给 sid/标题：只留在内存里给下一问带上，不展示、不写 localStorage。 */
              AI_SID = d.sid || AI_SID;
              AI_TITLE = d.title || AI_TITLE || '';
              aiStateSet('chat');
              aiSessLoad(aiSessQ());
            }
            else if (ev === 'done'){
              fin = true;
              if (!got && d.text){ got = d.text; box.textContent = got; }
              aiActions(d.actions, t.acts);
              aiGuardSet(t.guard, d.guard);
              aiCtxSet(d.context);
              aiScrollEnd(t.turn);
            } else if (ev === 'error'){
              fin = true;
              aiFallback(q, got, d.message || d.code || "分析助手这一轮没成功", box, t.why);
              aiScrollEnd(t.turn);
              if (send) send.disabled = false;
            }
          }
          return pump();
        });
      }
      return pump();
    })
    .catch(function(e){
      aiFallback(q, got, "连不上分析助手（" + e + "）", box, t.why);
      aiScrollEnd(t.turn);
      if (send) send.disabled = false;
    });
}
/* 401：写操作认证未解锁（不是模型/网络故障）。给出明确提示与 /write 入口，不走规则版简版回答。 */
function aiNeedUnlock(box, note){
  box = box || document.getElementById('aians');
  note = note || document.getElementById('aiwhy');
  if (box) box.textContent = '写操作未解锁，暂时不能使用 AI 助手。';
  if (note) note.innerHTML = "写操作未解锁：请先 <a class='aibtn2' href='/write'>写操作解锁</a>，输入口令后再提问。";
}
/* target 缺省时回退到旧的全局 #aido（向后兼容；新代码一律传本轮的动作格） */
function aiActions(list, target){
  var abox = target || document.getElementById('aido');
  if (!abox) return;
  abox.innerHTML = (list || []).map(function(a){
    return "<a class='aibtn2' href='" + aiEsc(a.href) + "'>" + aiEsc(a.title) + "</a>";
  }).join('');
  /* ★ 锚点动作（'#pick' 这种）拦掉默认跳转、改打开选通道浮层 —— 否则点进去是空参页 */
  abox.querySelectorAll('a.aibtn2').forEach(function(a){
    a.addEventListener('click', function(e){
      var h = a.getAttribute('href') || "";
      if (h.charAt(0) === '#'){ e.preventDefault(); aiOpen(); }
    });
  });
}
/* agent 不可用（连不上 / 它自己失败 / 流断在半路）：拿到半段就先留住半段，
   然后**退回规则后端**并如实说明；一个字都没拿到才整段退回。
   box/note 缺省时回退到旧的全局 id（向后兼容）；新代码传本轮元素。 */
function aiFallback(q, got, why, box, note){
  box = box || document.getElementById('aians');
  note = note || document.getElementById('aiwhy');
  function say(t){ if (note) note.textContent = t || ""; }
  if (got){
    if (box) box.textContent = got;
    say(why ? (why + "（上面这段是已经拿到的部分）") : "回答可能不完整。");
    return;
  }
  fetch('/ai/chat?q=' + encodeURIComponent(q))
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (box) box.textContent = d.text || "";
      aiActions(d.actions, aiTurnPart(box, 'aido'));
      say(why ? (why + " —— 这条是平台的简版回答") : "这条是平台的简版回答");
    })
    .catch(function(){ if (box) box.textContent = "问不了，稍后再试"; say(why || ""); });
}
/* ── 语音输入（2026-10-20）─────────────────────────────────────────────────
   浏览器采 16k 单声道 PCM → 就地编码 WAV → POST /ai/asr → 盒子本地识别 → 填进输入框。
   ★★ 铁律：**只填输入框，绝不自动发送** —— aiRecApply() 不许调用 aiAsk()。
      说一句话就替用户按回车，等于替人做决定；发不发由人自己点。
   ★ 非安全上下文（HTTP 且不是本机）拿不到麦克风：话筒保持 hidden，露出那句提示。
   ★ 识别失败只写提示，**不动输入框里原有的字**。
   ───────────────────────────────────────────────────────────────────────── */
var aiREC = null;
function aiRecSupported(){
  return !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia
            && (window.AudioContext || window.webkitAudioContext));
}
function aiRecHint(){
  var b = document.getElementById('aimic'), h = document.getElementById('aimichint');
  var s = document.getElementById('airecstop'), c = document.getElementById('aireccancel');
  /* 绑一次就够（onclick 在，就不再换 —— 免得把正在用的处理器换掉） */
  if (b && !b.onclick) b.onclick = function(){ aiRecStart(); };
  if (s && !s.onclick) s.onclick = function(){ aiRecStop(); };
  if (c && !c.onclick) c.onclick = function(){ aiRecCancel(); };
  if (!b || !h) return;
  /* ★ 话筒**始终可见**（它是入口，不能凭空消失）；录不了音时置灰 + 那句如实提示。
     2026-12-11 用户反馈“语音输入按钮呢” —— 旧逻辑在不支持时把它整个藏掉，
     入口没了，用户只能猜。 */
  var ok = aiRecSupported();
  b.hidden = false;
  b.setAttribute('data-off', ok ? '' : '1');
  b.setAttribute('aria-disabled', ok ? 'false' : 'true');
  b.title = ok ? '语音输入' : '语音输入需要 HTTPS 或在本机打开';
  h.hidden = ok;
}
/* ★ 只填，不发送；识别结果**替换**输入框 —— 连说几次不会叠成一串乱句。 */
function aiRecApply(text){
  var el = document.getElementById('aigq'), t = String(text || '').trim();
  if (!el || !t) return;
  var old = String(el.value || '').replace(/\\s+$/, '');
  el.value = t;
  try { el.focus(); } catch (e) {}
}
/* 16 位 PCM 单声道 WAV（44 字节头 + 采样数据） */
function aiRecWav(samples, rate){
  var n = samples.length, buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  function w(o, s){ for (var i=0;i<s.length;i++) v.setUint8(o+i, s.charCodeAt(i)); }
  w(0,'RIFF'); v.setUint32(4, 36+n*2, true); w(8,'WAVE'); w(12,'fmt ');
  v.setUint32(16,16,true); v.setUint16(20,1,true); v.setUint16(22,1,true);
  v.setUint32(24,rate,true); v.setUint32(28,rate*2,true);
  v.setUint16(32,2,true); v.setUint16(34,16,true); w(36,'data'); v.setUint32(40,n*2,true);
  for (var i=0;i<n;i++){ var s=Math.max(-1,Math.min(1,samples[i]));
    v.setInt16(44+i*2, s<0 ? s*0x8000 : s*0x7fff, true); }
  return new Blob([buf], {type:'audio/wav'});
}
/* 重采样到 16k（按块取平均；盒子上的识别模型只吃 16k） */
function aiRecResample(buf, from, to){
  if (from === to) return buf;
  var ratio = from / to, out = new Float32Array(Math.floor(buf.length/ratio));
  for (var i=0;i<out.length;i++){
    var a = Math.floor(i*ratio), b = Math.min(buf.length, Math.floor((i+1)*ratio)), sum = 0, n = 0;
    for (var j=a;j<b;j++){ sum += buf[j]; n++; }
    out[i] = n ? sum / n : 0;
  }
  return out;
}
function aiRecClose(){
  var s = document.getElementById('airec'); if (s) s.hidden = true;
  var b = document.getElementById('aisend'); if (b) b.disabled = false;
  var m = document.getElementById('airecmsg'); if (m) m.textContent = '';
}
function aiRecStart(){
  if (!aiRecSupported()){
    /* 点了不可用：把“为什么”露出来，别让按钮像坏了 */
    var h = document.getElementById('aimichint');
    if (h) h.hidden = false;
    return;
  }
  var sheet = document.getElementById('airec'), msg = document.getElementById('airecmsg');
  if (sheet){ sheet.hidden = false; }
  if (msg){ msg.textContent = '正在申请麦克风…'; }
  navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:false}})
  .then(function(stream){
    var Ctx = window.AudioContext || window.webkitAudioContext, ctx = new Ctx();
    var src = ctx.createMediaStreamSource(stream);
    var an = ctx.createAnalyser(); an.fftSize = 256;
    var proc = ctx.createScriptProcessor(4096, 1, 1);
    var buf = [], total = 0, rate = ctx.sampleRate;
    proc.onaudioprocess = function(e){
      if (!aiREC) return;
      var d = e.inputBuffer.getChannelData(0), copy = new Float32Array(d.length);
      copy.set(d); buf.push(copy); total += d.length;
    };
    src.connect(an); src.connect(proc); proc.connect(ctx.destination);
    aiREC = {stream:stream, ctx:ctx, src:src, an:an, proc:proc, buf:buf, rate:rate,
             total:function(){return total;}, t0:performance.now(), raf:0,
             /* ★ 60 秒自动停：录太久既没意义，也让识别超时 */
             timer:setTimeout(function(){ aiRecStop(); }, 60000)};
    if (msg) msg.textContent = '说完点「结束」；最多 60 秒。';
    aiRecDraw();
    /* 录音期间不让“发送”误触（还在说话，发出去的是半小时前打的字） */
    var send = document.getElementById('aisend'); if (send) send.disabled = true;
  }).catch(function(err){
    if (msg) msg.textContent = (err && err.name === 'NotAllowedError')
      ? '没有拿到麦克风权限：请在地址栏允许后重试' : '打不开麦克风，请检查设备';
  });
}
function aiRecDraw(){
  if (!aiREC) return;
  var c = document.getElementById('aiwave');
  if (!c){ aiREC.raf = requestAnimationFrame(aiRecDraw); return; }
  var dpr = window.devicePixelRatio || 1;
  if (c.width !== c.clientWidth * dpr){ c.width = c.clientWidth * dpr; c.height = 64 * dpr; }
  var g = c.getContext('2d'), W = c.width, H = c.height;
  g.clearRect(0,0,W,H);
  var data = new Uint8Array(aiREC.an.frequencyBinCount); aiREC.an.getByteFrequencyData(data);
  var bars = 48, bw = W / bars;
  g.fillStyle = getComputedStyle(document.documentElement).getPropertyValue('--accent') || '#0b6fd8';
  for (var i=0;i<bars;i++){
    var v = data[Math.floor(i * data.length / bars)] / 255;
    var h = Math.max(2, v * H * 0.9);
    g.fillRect(i*bw + bw*0.25, (H-h)/2, bw*0.5, h);
  }
  /* ★ 减少动态效果：不逐帧（降到每 120ms 画一次） */
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  aiREC.raf = reduce ? 0 : requestAnimationFrame(aiRecDraw);
  if (reduce) setTimeout(aiRecDraw, 120);
}
function aiRecStop(){
  /* 没在录音（例如授权失败后）→「结束」等价于关闭录音条，不能点了没反应 */
  if (!aiREC){ aiRecClose(); return; }
  var r = aiREC; aiREC = null;
  clearTimeout(r.timer); cancelAnimationFrame(r.raf);
  try { r.proc.disconnect(); r.src.disconnect(); } catch (e) {}
  try { r.stream.getTracks().forEach(function(t){ t.stop(); }); } catch (e) {}
  try { r.ctx.close(); } catch (e) {}
  var secs = (performance.now() - r.t0) / 1000;
  var msg = document.getElementById('airecmsg');
  if (secs < 0.3){ if (msg) msg.textContent = '太短了，请说完再点结束。';
    var sb = document.getElementById('aisend'); if (sb) sb.disabled = false; return; }
  var all = new Float32Array(r.total()), off = 0;
  r.buf.forEach(function(chunk){ all.set(chunk, off); off += chunk.length; });
  var wav = aiRecWav(aiRecResample(all, r.rate, 16000), 16000);
  if (msg) msg.textContent = '正在识别…';
  fetch('/ai/asr', {method:'POST', headers:{'Content-Type':'audio/wav'}, body:wav})
  .then(function(res){ return res.json().then(function(j){ return {ok:res.ok, j:j}; }); })
  .then(function(x){
    if (!x.ok) throw new Error((x.j && x.j.error) || '识别失败');
    aiRecApply(x.j.text); aiRecClose();          /* ★ 只填输入框，不发送 */
  }).catch(function(err){
    /* ★ 失败时**不动输入框里原有的字**，只把原因写在这条提示上 */
    if (msg) msg.textContent = (err && err.message) || '没听清，请再说一遍';
    var sb = document.getElementById('aisend'); if (sb) sb.disabled = false;
  });
}
function aiRecCancel(){
  if (aiREC){
    var r = aiREC; aiREC = null;
    clearTimeout(r.timer); cancelAnimationFrame(r.raf);
    try { r.proc.disconnect(); r.src.disconnect(); } catch (e) {}
    try { r.stream.getTracks().forEach(function(t){ t.stop(); }); } catch (e) {}
    try { r.ctx.close(); } catch (e) {}
  }
  aiRecClose();
}
try { aiRecHint(); } catch (e) {}
try { aiSessBind(); aiSessLoad(''); } catch (e) {}
"""
