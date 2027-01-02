"""分析进度页 /ai/run 与模块表、指标表（从 ui_ai.py 原样抽出）。"""
from __future__ import annotations

import json
from pathlib import Path

import data_contract
import dataset_info
import report_datasets
from .css import RUN_CSS
from .shell import _c, _esc


# 键 = console.REPORT_STAGES 里的**日志标记串**；值 = 界面上说给人听的名字。
# 用"标记→名字"的字典（而不是按位置 zip），是因为插/删一步时名字会静默错配。
MODULE_BY_MARK = {
    "✓ 报告工程已同步": "检查运行环境",
    "── ① 重建任务包": "读取数据 · 计算指标",
    "── ① 程序段按最新数据重填": "把最新数据填进报告",
    "── ② AI 撰写判断类章节": "大模型撰写分析结论",
    "── ③④ 校验": "自动检查 · 不合格重写",
    "── ⑤ 渲染": "生成报告",
    "── ③ 验收闸门": "最后验收",
}

# 「大模型撰写分析结论」是第几个模块（1-based）—— 进度页要在那一段里放"正在写"。
# ★ 位置与 MODULE_BY_MARK 的**顺序**绑定；有一条断言钉住"第 4 个名字里含'大模型'"，
#   顺序或名字变了会当场红（否则那块"正在写"会挂到别的段落上，而**从页面上看不出来**）。
AI_MODULE_NO = 4


# ============================================================================
# ③ 模块表：把 console.REPORT_STAGES 的日志标记翻成人话
# ============================================================================
def modules() -> list[tuple[str, str]]:
    """[(日志标记, 展示名)] —— 标记直接取自 console.REPORT_STAGES（单一出处）。

    名字按**标记**查表：多了/少了/改了标记都会当场 ValueError，不会静默配错。
    """
    real = [m for m, _ in _c().REPORT_STAGES]
    missing = [m for m in real if m not in MODULE_BY_MARK]
    extra = [m for m in MODULE_BY_MARK if m not in real]
    if missing or extra:
        raise ValueError(f"模块名与 REPORT_STAGES 对不上：缺名字 {missing}；多出来的键 {extra}")
    return [(m, MODULE_BY_MARK[m]) for m in real]
# ---------------------------------------------------------------------------
# 分析进度页 /ai/run
#   ★ 这一屏是整次改版的**核心**：上面总进度条真跑，下面按模块分段把"思考过程"
#     实时流式吐出来（用户原话：就像一个人在一直画画）。
#   ★ 状态与日志**全部**来自真实的 GET /report/status（服务端不猜、前端也不猜）。
# ---------------------------------------------------------------------------
def module_bar() -> str:
    """七个模块节点（名字与标记都来自 modules()，唯一出处）。

    ★ 名字**不许**在这里再抄一份：模块表改了（加/删/换标记）这里自动跟着变，
      而嵌进页面的 AIMODS（见 _aimods_json）也来自同一个 modules()。
    """
    out = []
    for i, (_mk, name) in enumerate(modules(), 1):
        out.append(f"<div class='aimod' id='aimod{i}'><i>{i}</i>"
                   f"<span>{_esc(name)}</span></div>")
    return "<div class='aimods'>" + "".join(out) + "</div>"


def _aimods_json() -> str:
    """模块表嵌进页面（前端要按标记把每行日志归到对应段）。

    ★ 必须 json.dumps + 把 `<` 转成 \\u003c —— 否则标记里万一出现 `</script`
      会把脚本当场截断（这是"把数据嵌进 <script>"的标准做法，别用 f-string 直接拼）。
    """
    data = [{"mark": mk, "name": nm} for mk, nm in modules()]
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


def run_js() -> str:
    """进度页的前端：真实轮询 + 逐字吐 + 按标记归段 + 贴底 + 完成态。

    ⚠ 往这段 <script> 里插任何**动态值**必须走 json.dumps（见 _aimods_json），
      绝不能 f-string 直接拼 —— 那就是 XSS / 脚本截断。

    设计要点（每条都对应需求里的一句话）：
      · aiPoll：GET /report/status?since=N，1 秒一次；进页面先 since=0 把整段补回来
        （刷新 / 返回不丢进度）；失败退避 3 秒重试。
      · aiWhich：**逐行**扫模块标记决定这行进哪一段（不能把一批行全塞进"当前模块"——
        一次轮询可能同时带来好几个阶段的行，全塞当前段就会出现"数据接入那一格
        里讲重建任务包的话"）。
      · aiPush/aiTyping：行先攒进缓冲（AIRUN_Q），再按帧逐字放；尊重
        prefers-reduced-motion（那种情况一次铺满、不做动画）。
      · aiStick/aiJump：贴底像 tail -f；用户往上翻就停止贴底并浮出「↓ 回到最新」。
      · aiPaint：进度条/模块条/「正在分析：××」全按服务端状态上色；失败与取消
        **大声**显示（红色横幅），绝不静默当成成功。
      · aiCancel：首页那个「取消任务」按钮 —— POST /ai/cancel，服务端**核对过才杀**；
        只有 running 时可点，取消/跑完即 disabled。
    """
    return """
/* 分析进度页：状态一律以服务端返回为准（这里不猜、不编）。 */
var AIRUN_SINCE = 0, AIRUN_TYPING = null, AIRUN_CUR = 0,
    AIRUN_STICK = true, AIRUN_DONE = false;
/* 「大模型撰写分析结论」在模块表里的下标（0-based）—— 从 AIMODS **按名字**推出来，
   免得页面与测试桩各记一个数字（服务端那份位置常量由 Python 侧的一条断言钉住）。 */
var AIMODEL_IX = (function(){
  for (var i = 0; i < AIMODS.length; i++){
    if (String(AIMODS[i].name).indexOf('大模型') >= 0) return i;
  }
  return 3;
})();
/* AIRUN_Q = 待放的行缓冲；AIRUN_P = 正在逐字吐的那一行的 <p>。 */
var AIRUN_Q = [], AIRUN_P = null, AIRUN_IT = null, AIRUN_TX = '', AIRUN_N = 0;
/* AIRUN_AT = 我们上一次**自己**滚到的位置（用来把"自己滚的那一下"和"用户往上翻"分开）。 */
var AIRUN_AT = -1, AIRUN_IDLE = 0;
/* ★ 模块内蠕动：AIRUN_STAGE0 = 本步是什么时候开始的；AIRUN_LASTSTAGE = 上一步的编号。
   aiNow() 是**唯一的取时间口子** —— 测试用假时钟注入它，才能确定性地验证"同一步内
   随时间递增、又永远越不过下一步的边界"（换成到处 Date.now() 就没法测了）。 */
var AIRUN_STAGE0 = 0, AIRUN_LASTSTAGE = -99;
function aiNow(){ return Date.now(); }                    /* 唯一的取时间口子（测试注入假时钟） */
var AIRUN_SECS = {};                            /* 第 N 步的真实耗时（秒）；没看到的步就没有值 */
/* 每个模块那格下面跟一行真实耗时：跑完的显示"1.2 秒"，正在跑的显示"已 3 秒"。
   ★ 只在**本页亲眼看到过那一步的起止**时才显示 —— 刷新后没看到的步宁可不写，
     也不编一个数（数字错比没有更糟）。 */
function aiStepSecs(el, st, i, cur, allDone){
  var em = null;
  for (var k = 0; k < el.children.length; k++){
    if (el.children[k].tagName === 'EM') em = el.children[k];
  }
  if (!em){ em = document.createElement('em'); el.appendChild(em); }
  var v = null;
  if (i < cur || (allDone && AIRUN_SECS[i] !== undefined)) v = AIRUN_SECS[i];
  else if (i === cur && st.state === 'running') v = (aiNow() - AIRUN_STAGE0) / 1000;
  if (v === null || v === undefined || v < 0 || isNaN(v)){ em.textContent = ''; return; }
  em.textContent = (i === cur && st.state === 'running')
                 ? ('已 ' + Math.round(v) + ' 秒')
                 : (v < 10 ? v.toFixed(1) + ' 秒' : Math.round(v) + ' 秒');
}
/* ★ 只在加载时采样一次：会话中途改系统设置不生效（可接受，不值得为它挂 media 监听）。 */
var AIRUN_REDUCED = !!(window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
function aiWhich(txt){                 /* 这一行属于第几个模块（从后往前找最靠后的标记） */
  for (var i = AIMODS.length - 1; i >= 0; i--){
    if (txt.indexOf(AIMODS[i].mark) >= 0) return i;
  }
  return -1;
}
function aiLineDot(txt){               /* 时间线圆点的状态（看行首那个符号） */
  if (txt.indexOf('✓') === 0) return 'ok';
  if (txt.indexOf('↻') === 0) return 'warn';
  if (txt.indexOf('✍') === 0) return 'run';
  return '';
}
function aiAdd(it, txt){               /* 把一行落进**它该去的段**（段号随行带着走） */
  var box = document.getElementById('tl' + it.s);
  if (!box) return null;
  /* ★ 这里只有**固定模板**（it.c 出自 aiLineDot 的四个白名单值）走 insertAdjacentHTML，
       日志正文一律走下面的 textContent —— 所以天然不需要转义函数，别再加回一个没用的。 */
  box.insertAdjacentHTML('beforeend',
      "<div class='ailn " + it.c + "'><span></span><p></p></div>");
  var p = box.lastElementChild.querySelector('p');
  p.textContent = txt;
  return p;
}
function aiFlush(){                    /* 不做动画：把缓冲一次铺满（reduced-motion / 已收尾） */
  if (AIRUN_TYPING){ clearInterval(AIRUN_TYPING); AIRUN_TYPING = null; }
  AIRUN_P = null; AIRUN_TX = '';
  while (AIRUN_Q.length){ var it = AIRUN_Q.shift(); aiAdd(it, it.t); }
  aiStick(false);
}
function aiPush(lines){
  for (var k = 0; k < lines.length; k++){
    var txt = lines[k], j = aiWhich(txt);
    if (j >= 0) AIRUN_CUR = j;
    var sec = document.getElementById('sec' + (AIRUN_CUR + 1));
    if (!sec) continue;
    sec.classList.add('open');
    AIRUN_Q.push({c: aiLineDot(txt), t: txt, s: AIRUN_CUR + 1});
  }
  if (AIRUN_REDUCED || AIRUN_DONE){ aiFlush(); }
  else if (!AIRUN_TYPING && AIRUN_Q.length){ AIRUN_TYPING = setInterval(aiTyping, 33); }
  aiStick(false);
}
function aiTyping(){                   /* 按帧往外吐：一行一行吐、行内一字一字吐 */
  /* ★ 守卫必须同时看"队列空"和"手上那行吐完了"：正在吐的那一行**已经 shift 出队**，
     只看队列就会在它吐到一半时收工（实测：每批的最后一行永远只剩头两个字，
     而日志是按 since 增量发的 —— 丢掉的尾巴再也没人补，演示时就是"每秒只蹦两个字"）。 */
  if (!AIRUN_Q.length && !AIRUN_P){
    if (AIRUN_TYPING){ clearInterval(AIRUN_TYPING); AIRUN_TYPING = null; }
    AIRUN_TX = '';
    return;
  }
  if (!AIRUN_P){
    AIRUN_IT = AIRUN_Q.shift(); AIRUN_TX = AIRUN_IT.t; AIRUN_N = 0;
    AIRUN_P = aiAdd(AIRUN_IT, '');
    if (!AIRUN_P){ AIRUN_TX = ''; return; }
  }
  var pace = AIRUN_Q.length > 8 ? 6 : 14;      /* 积压越多吐得越快，最多落后一两秒 */
  var step = Math.max(2, Math.ceil(AIRUN_TX.length / pace));
  AIRUN_N = Math.min(AIRUN_TX.length, AIRUN_N + step);
  AIRUN_P.textContent = AIRUN_TX.slice(0, AIRUN_N);
  if (AIRUN_N >= AIRUN_TX.length){ AIRUN_P = null; AIRUN_TX = ''; }
  aiStick(false);
}
function aiStick(force){               /* 贴底：像 tail -f 一样咬住最新一行 */
  if (!AIRUN_STICK && !force) return;
  /* ★ 必须下一帧再滚：刚 insertAdjacentHTML/textContent 完就 scrollTo，
       浏览器还按**旧**的文档高度夹取，只能滚到半路（实测卡在 74/364），
       而那一下的 scroll 事件又会被下面误判成"用户往上翻" → 从此不再贴底。 */
  var to = function(){
    window.scrollTo(0, document.documentElement.scrollHeight);
    AIRUN_AT = window.scrollY;         /* 记下落点，供下面区分"谁滚的" */
  };
  if (window.requestAnimationFrame){ window.requestAnimationFrame(to); } else { to(); }
}
function aiJump(){
  AIRUN_STICK = true;
  /* ★ 必须在这里显式收起来：滚到底若**位置没变**就不会有 scroll 事件，
     光靠下面那段隐藏代码，点了按钮它还会一直挂在屏幕上（实测踩到过）。 */
  var b = document.getElementById('aijump');
  if (b) b.style.display = 'none';
  aiStick(true);
}
window.addEventListener('scroll', function(){
  var y = window.scrollY, b = document.getElementById('aijump');
  /* ★ 自己滚的那一下：只把按钮与"要不要跟"对齐，**不据此改判断**
     （否则页面一边长一边把自己踢出贴底状态）。也正因为这里不是 return 得太早，
     用户真的往上翻仍然会被下面这段认出来。 */
  if (Math.abs(y - AIRUN_AT) < 4){
    if (b) b.style.display = AIRUN_STICK ? 'none' : 'block';
    return;
  }
  var near = (window.innerHeight + y) > (document.documentElement.scrollHeight - 90);
  AIRUN_STICK = near;                  /* 用户往上翻 → 不再抢着滚回去 */
  if (b) b.style.display = near ? 'none' : 'block';
});
function aiPct(st){
  var n = AIMODS.length || 7;
  if (st.state === 'done') return 100;
  if (st.state !== 'running') return 0;     /* 取消 / 失败：不再往前爬 */
  var cur = (typeof st.stage === 'number') ? st.stage : -1;
  if (cur < 0) return AIRUN_SINCE ? 2 : 0;
  /* ★ 模块内渐近蠕动：base = 本步的起点，ceil = 本步的**上界**（严格小于下一步边界）。
     大模型撰写那一步要跑 30~60 秒，只按档位跳变的话进度条会一动不动（看着像卡死）。 */
  var base = (cur + 0.5) / n * 100;
  var ceil = (cur + 1) / n * 100 - 1;                 /* 永远够不到下一步的边界 */
  var ms = aiNow() - AIRUN_STAGE0;
  var k = 1 - Math.exp(-3 * Math.min(1, ms / 45000));
  return Math.min(Math.floor(ceil), Math.round(base + (ceil - base) * k));
}
function aiShowMetrics(){               /* 四颗电芯关键指标表：跑到第 2 个模块才长出来。
   ★ 数字是服务端（console.resolve_soh 现算）算好的真值，这里一个字都不许动 ——
     只负责"把藏着的表显示出来"，并给每格一个轻微错开的出现效果。 */
  var box = document.getElementById('aimet');
  if (!box || box.getAttribute('hidden') === null) return;   /* 没表 / 已显示过 → 不打扰 */
  box.removeAttribute('hidden');
  /* 逐格出现的开关交给 CSS（nth-child 决定每列错开量）。reduced-motion 时不加开关，
     直接静态显示 —— 尊重用户的"减少动效"设置。 */
  if (!AIRUN_REDUCED && box.classList) box.classList.add('on');
}
var AIRUN_FIGS = {};                     /* 已经画出来的图名（去重必须**按名字**，不是按下标） */
var AIRUN_FIGQ = [], AIRUN_FIGT = null;  /* 待放的图队列 + 放图的定时器（一张一张出来的节拍） */
function aiFigs(){        /* 拉一次图列表：新的图进**队列**，由定时器一张一张放出来 */
  fetch('/ai/figs').then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(d){
      var arr = (d && d.figs) || [];
      for (var i = 0; i < arr.length; i++){
        var n = arr[i] && arr[i].name;
        if (!n || AIRUN_FIGS[n]) continue;        /* 已在 → 跳过（按**名字**去重，不按下标） */
        AIRUN_FIGS[n] = true;
        AIRUN_FIGQ.push({ name: n, title: (arr[i] && arr[i].title) || n });
      }
      aiFigTick();
    }).catch(function(){});
}
/* ★ 一张一张出来（节奏）：内容其实早就在服务器上了，这里只是**按节拍放** ——
   跟 PPT 动画一个性质，不声称"某张正在生成"。点一下图区可立刻铺完（和日志一样的做法）。 */
function aiFigAdd(item){
  var box = document.getElementById('aifigs'); if (!box) return;
  var f = document.createElement('figure');
  var im = document.createElement('img');
  im.src = '/ai/fig?name=' + encodeURIComponent(item.name);
  im.alt = item.title;
  /* ★ 加载失败允许下次再试：图可能只是还没写完；失败时从"已画"里删掉，下轮轮询再补。 */
  im.onerror = (function(nm, node){ return function(){
    delete AIRUN_FIGS[nm];
    if (node.parentNode) node.parentNode.removeChild(node);
  }; })(item.name, f);
  var cap = document.createElement('figcaption');
  cap.textContent = item.title;                  /* ★ 用**中文图题**（不是文件名） */
  f.appendChild(im); f.appendChild(cap);
  box.appendChild(f);
}
function aiFigTick(){
  var hint = document.getElementById('aifighint');
  if (AIRUN_REDUCED){                            /* 尊重"减少动态效果"：一次铺完 */
    while (AIRUN_FIGQ.length) aiFigAdd(AIRUN_FIGQ.shift());
  } else if (!AIRUN_FIGT && AIRUN_FIGQ.length){
    aiFigAdd(AIRUN_FIGQ.shift());                /* 第一张**立刻**出来（不让人干等） */
    if (AIRUN_FIGQ.length){
      AIRUN_FIGT = setInterval(function(){
        if (!AIRUN_FIGQ.length){ clearInterval(AIRUN_FIGT); AIRUN_FIGT = null;
          if (hint) hint.hidden = true; return; }
        aiFigAdd(AIRUN_FIGQ.shift());
        if (hint) hint.hidden = !AIRUN_FIGQ.length;
      }, 520);
    }
  }
  if (hint) hint.hidden = !AIRUN_FIGQ.length;
}
function aiFigFlush(){                           /* 点一下图区：不等节拍，立刻铺完 */
  while (AIRUN_FIGQ.length) aiFigAdd(AIRUN_FIGQ.shift());
  aiFigTick();
}
function aiLinks(st){                  /* 复用既有的 /report/file?a=&b=&c=&d=（下载加 dl=1） */
  var q = new URLSearchParams(location.search);
  var seg = (st && st.selection_segments) || [];
  var vals = ['a','b','c','d'].map(function(k, i){
    return seg[i] || q.get(k) || '';
  });
  var u = '/report/file?a=' + encodeURIComponent(vals[0])
        + '&b=' + encodeURIComponent(vals[1])
        + '&c=' + encodeURIComponent(vals[2])
        + '&d=' + encodeURIComponent(vals[3]);
  var el = document.getElementById('ailink');
  if (el) el.innerHTML = "<a class='btn' href='" + u + "' target='_blank'>▶ 打开报告</a>"
                       + "<a class='btn ghost' href='" + u + "&amp;dl=1'>⬇ 下载报告</a>";
}
function aiCancel(){
  /* 取消正在跑的任务：服务端**核对过才杀**（这里只发请求，不做任何进程判断）。 */
  if (!window.confirm('确定取消这次分析吗？报告不会生成。')) return;
  var b = document.getElementById('aicancel');
  if (b) b.disabled = true;                    /* 防连点；没取消成就再放开 */
  fetch('/ai/cancel', {method:'POST'})
    .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(d){
      var n = document.getElementById('ainow');
      if (n) n.textContent = d.msg;
      if (!d.ok && b) b.disabled = false;        /* 没取消成 → 还能再试 */
    })
    .catch(function(e){
      var n = document.getElementById('ainow'); if (n) n.textContent = '取消失败：' + e;
      if (b) b.disabled = false;
    });
}
function aiPaint(st){
  var cur = st.stage, allDone = (st.state === 'done');
  /* ★ 每一步的真实耗时：换步/收尾时把上一步的用时记下来（时间只从 aiNow() 走）。
     显示它是因为"它有多快"本身就是这轮的卖点（读取数据那步实测 1~2 秒）。 */
  if (st.state === 'running'){
    if (cur !== AIRUN_LASTSTAGE){
      if (AIRUN_LASTSTAGE >= 0 && AIRUN_SECS[AIRUN_LASTSTAGE] === undefined){
        AIRUN_SECS[AIRUN_LASTSTAGE] = (aiNow() - AIRUN_STAGE0) / 1000;
      }
      AIRUN_LASTSTAGE = cur; AIRUN_STAGE0 = aiNow();
    }
  } else if (st.state !== 'idle' && AIRUN_LASTSTAGE >= 0
             && AIRUN_SECS[AIRUN_LASTSTAGE] === undefined){
    AIRUN_SECS[AIRUN_LASTSTAGE] = (aiNow() - AIRUN_STAGE0) / 1000;
  }
  for (var i = 0; i < AIMODS.length; i++){
    var el = document.getElementById('aimod' + (i + 1));
    if (!el) continue;
    /* ★ done 时七个点全部置绿：report_status 的 stage 会停在最后一格，
       不特判的话尾巴那个点永远是蓝的（"跑完了还留着一个在转"）。 */
    el.className = 'aimod' + ((allDone || i < cur) ? ' done' : (i === cur ? ' on' : ''));
    aiStepSecs(el, st, i, cur, allDone);
  }
  var el2 = document.getElementById('airunspent');
  if (el2){
    /* 总用时**由服务端算**（started_at → 跑着就"到现在"、结束就用日志最后一次写入的时刻）——
       页面自己计时的话，刷新一次就从头算、还受两边时钟差影响。 */
    var es = (typeof st.elapsed_s === 'number') ? st.elapsed_s : null;
    el2.textContent = (es === null) ? '' : ('总用时 ' + es.toFixed(1) + ' 秒');
  }
  var now = document.getElementById('ainow'), bad = false;
  if (now){
    if (st.state === 'running'){
      /* ★ 名字必须与模块条**同一份**（AIMODS 就是 modules() 的忠实映射）。
         用 st.stages[cur]（console.REPORT_STAGES 的标签）会出现同一屏两套名字 ——
         实测七个里六个不一样，观众会以为说的是两件事。 */
      now.textContent = (cur >= 0 && AIMODS[cur]) ? ('正在分析：' + AIMODS[cur].name) : '准备中';
    } else if (st.state === 'done'){ now.textContent = '已完成'; }
    else if (st.state === 'cancelled'){ now.textContent = '已取消（报告没有生成）'; bad = true; }
    else if (st.state === 'failed'){ now.textContent = '出错了 —— 请看下面的日志'; bad = true; }
    else { now.textContent = '准备中'; }
    now.className = 'airunnow' + (bad ? ' bad' : '');
  }
  var err = document.getElementById('aierr');
  if (err){
    if (st.state === 'failed'){
      err.hidden = false;
      err.textContent = '分析失败，报告没有生成。请看下面的日志，排好问题后可以重新开始。';
    } else if (st.state === 'cancelled'){
      err.hidden = false;
      err.textContent = '任务已取消，报告没有生成。';
    } else { err.hidden = true; }
  }
  /* ★ 换步了 → 本步的蠕动起点归零（与 aiPct 里的 AIRUN_STAGE0 配对）。 */
  if (st.stage !== AIRUN_LASTSTAGE){ AIRUN_LASTSTAGE = st.stage; AIRUN_STAGE0 = aiNow(); }
  var pct = aiPct(st);
  var f = document.getElementById('aibarfill'), t = document.getElementById('aipct'),
      bar = document.getElementById('aibar');
  if (f) f.style.width = pct + '%';
  if (t) t.textContent = pct + '%';
  if (bar) bar.setAttribute('aria-valuenow', pct);   /* 读屏软件要跟着动，不能恒为 0 */
  /* ★ 取消后把进度条染红（.pbar.cancel > i）。classList.add 幂等，不用管重复调用；
     只在 cancelled 那一态加，done/failed 各有自己的文案。 */
  if (bar && st.state === 'cancelled' && bar.className.indexOf('cancel') < 0
      && bar.classList && bar.classList.add){ bar.classList.add('cancel'); }
  /* ★ 取消按钮**按状态开关**：只有 running 才可点（跑完/取消/出错都不该再能按）。 */
  var cb = document.getElementById('aicancel');
  if (cb) cb.disabled = (st.state !== 'running');
  /* 指标表跑到第 2 个模块（stage>=1）才长出来。 */
  if (st.stage >= 1) aiShowMetrics();
  /* ★ 报告图也跑到这一步才拉，而且**每次轮询都拉一次**；AIRUN_FIGS 保证已画的不重复加，
     失败的下轮还能再试（明细见 aiFigs）。实际 report_build 通常一次就写齐 6 张。 */
  if (st.stage >= 1) aiFigs();
  /* ★ 先定"收尾"，再放这一批行 —— 收尾那批直接铺满，不再逐字追。 */
  if (st.state !== 'running') AIRUN_DONE = true;
  if (st.lines && st.lines.length) aiPush(st.lines);
  aiLive(st);
  aiStall(st);
  if (AIRUN_DONE && st.report) aiLinks(st);
  if (st.state !== 'running' && st.state !== 'idle') aiStick(false);
}
/* 「已等待模型」：进程还在、日志却很久没更新 —— 多半排在别人的模型请求后面。
   ★ 单独一块，**绝不写进 #ainow**：那是"当前阶段"，两块共用一句会互相覆盖，
     用户就分不清"在写"和"在等"了。只按服务端给的 stalled/ stalled_for_s 说话。 */
function aiStall(st){
  var box = document.getElementById('aistall');
  if (!box) return;
  if (st && st.stalled){
    var secs = (typeof st.stalled_for_s === 'number') ? st.stalled_for_s : 0;
    var mins = Math.max(1, Math.round(secs / 60));      /* "等了多久"：取整到分钟就够 */
    var quiet = Math.max(1, Math.floor(secs / 60));     /* "多久没更新"：只舍不入，不夸大 */
    box.hidden = false;
    box.textContent = '已等待模型 ' + mins + ' 分钟（约 ' + quiet + ' 分钟没更新）'
                    + '——它可能排在别人的请求后面；可以再等等，或者取消后重跑。';
  } else {
    box.hidden = true;
    box.textContent = '';
  }
}
/* 「正在写」：AI 那一步的正文，边收边写进任务包里的一个小文件；这里每秒取它的尾巴。
   ★ 整块**替换**（不是追加）—— 服务端给的就是"当前这一段正文"，追加会越长越乱。
   ★ 没有正文可显示、但正卡在大模型那一步 ⇒ 给一句**真实状态**（不是假装有字）。*/
function aiLive(st){
  var box = document.getElementById('ailive');
  if (!box) return;
  var running = !!(st && st.state === 'running');
  var txt = (st && st.live) || '';
  if (running && txt){ box.hidden = false; box.textContent = '正在写：' + txt; return; }
  var atAI = (running && st.stage === AIMODEL_IX);
  if (atAI){ box.hidden = false; box.textContent = '大模型正在撰写…'; return; }
  box.hidden = true; box.textContent = '';
}
function aiPoll(since){
  fetch('/report/status?since=' + since)
    .then(function(r){ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(function(st){
      AIRUN_SINCE = st.n || since;
      aiPaint(st);
      if (st.state === 'running'){
        AIRUN_IDLE = 0;
        setTimeout(function(){ aiPoll(AIRUN_SINCE); }, 1000);
      } else if (st.state === 'idle'){
        /* idle 也一并盯着：允许"先把进度页开着、再在别处点开始分析"。
           但一直没人来就别空转 —— 连续 20 次（约 20 秒）后退到 3 秒一次。 */
        AIRUN_IDLE++;
        setTimeout(function(){ aiPoll(AIRUN_SINCE); }, AIRUN_IDLE > 20 ? 3000 : 1000);
      }
    })
    .catch(function(){ setTimeout(function(){ aiPoll(AIRUN_SINCE); }, 3000); });
}
/* 点一下图区：不等节拍，立刻把待放的图铺完（和日志那个"点一下铺完"一致） */
(function(){ var el = document.getElementById('aifigs'); if (el) el.onclick = aiFigFlush; })();
aiPoll(0);
"""
# ---------------------------------------------------------------------------
# 四颗电芯关键指标表（进度页「数据解析 · 计算指标」那一段的产出）
#   ★ 诚实红线：**只放不需要「活性物质质量」的量**。比容量（mAh·g⁻¹）要质量，
#     而质量在本项目是"人给的 / 报告里暂定 2 mg" —— 页面**不擅自折算**。
# ---------------------------------------------------------------------------
# (行名, resolve_soh 的键, 小数位)；小数位 0 = 取整。
_METRIC_ROWS = (("循环数", "cycle_count", 0),
                ("首圈放电容量 / mAh", "first_discharge_cap_mah", 1),
                ("末圈放电容量 / mAh", "last_discharge_cap_mah", 1),
                ("容量保持率（基线第 4 圈）/ %", "capacity_retention_pct", 2),
                ("首次库伦效率 / %", "coulomb_efficiency_first_pct", 2))


def _soh_by_channel(root: Path, chs: list[str]) -> dict:
    """{选择项: SOH}；项可以是短通道名或具体 dataset_id。"""
    c = _c()
    out = {}
    for col in chs:
        if not data_contract.parse_dataset_id(col):
            out[col] = c.channel_soh(root, col)
            continue
        try:
            _rec, ddir = dataset_info.resolve_dataset(Path(root), col)
            if ddir is None or not (Path(ddir) / "steps.csv").exists():
                out[col] = {}
                continue
            rows = dataset_info.load_steps(Path(ddir) / "steps.csv")
            out[col] = dataset_info.soh_preview(
                rows, finished=dataset_info.bucket_finished(Path(ddir))) if rows else {}
        except (OSError, ValueError, TypeError):
            out[col] = {}
    return out


def metrics_rows(root: Path, chs: list[str]) -> list[list[str]]:
    """四颗电芯的关键指标 —— **只用不需要「活性物质质量」的量**。

    ★ 比容量（mAh·g⁻¹）要质量，而质量在本项目是"人给的 / 报告里暂定 2 mg"，
      页面**不擅自折算**，口径由后端统一给出。
    ★ 数据来源 = console.channel_soh()：它取该通道**当前**那个数据集（live 优先、同目录取最大
      testid —— 取**哪一份**与 report_pack.load_cell 一致）、并用 steps.csv **现算**
      （probe.soh_preview）。★ 2026-10-16 起**计算口径也一致了**：容量保持率的基准圈统一为
      **第 4 圈**（`probe.RETENTION_BASELINE_CYCLE` == `report_pack.BASELINE_CYCLE`，用户拍板），
      所以本表与报告里的同一个指标可以直接对照；还没跑到第 4 圈的显示「—」。
      ⚠ 2026-10-15 真机踩到：原来取的是"manifest 里第一条匹配该通道的"记录，而一个通道
        历史上有很多次测试（10-1 有 247/263/282 三个）⇒ 页面显示的是**最老**那份的数字，
        与报告对不上（10-1 显示 1 圈 / 0.0009 mAh，实际 92 圈 / 0.5977 mAh）。
    ★ 缺值一律 "—"（不许拿默认值凑、不许显示 None）。
    """
    soh = _soh_by_channel(root, chs)

    def num(short: str, key: str, nd: int) -> str:
        v = soh[short].get(key)
        if v is None:
            return "—"
        return f"{float(v):.0f}" if nd == 0 else f"{float(v):.{nd}f}"

    def big(v) -> str:
        """内阻这类量可能是 1e5~1e6 —— 用千分位，别掉进科学计数法（2.40028e+06 没人看得懂）。"""
        return "—" if v is None else f"{float(v):,.0f}"

    out = [[name, *[num(s, key, nd) for s in chs]] for name, key, nd in _METRIC_ROWS]
    out.append(["内阻 DCIR 首→末 / mΩ",
                *[f"{big(soh[s].get('dcir_first_mohm'))} → {big(soh[s].get('dcir_last_mohm'))}"
                  for s in chs]])
    return out


def dataset_labels(root: Path, chs: list[str]) -> str:
    """表头那句"数据取自哪一份" —— 必须说清用的是哪一个数据集。"""
    c = _c()
    parts = []
    for s in chs:
        if data_contract.parse_dataset_id(s):
            item = report_datasets.find(root, s)
            parts.append((f"{item['short_channel']}/{item['testid']}"
                          if item else s))
            continue
        d = c.latest_dataset(root, s)
        parts.append(f"{s}/{d.name.split('=')[-1]}" if d else f"{s}/—")
    return "、".join(parts)


def _col_title(root: Path, col: str) -> str:
    if data_contract.parse_dataset_id(col):
        item = report_datasets.find(Path(root), col)
        if item:
            return f"{item['short_channel']} / {item['testid']}"
        parsed = data_contract.parse_dataset_id(col)
        parts = str(parsed["channel"]).split("-")
        short = "-".join(parts[-2:]) if len(parts) >= 2 else parsed["channel"]
        return f"{short} / {parsed['testid']}"
    return col


def metrics_html(root: Path, chs: list[str]) -> str:
    """指标表 HTML。★ 每个单元格带 data-cell='<行名>|<短通道名>'，供"逐格填"定位。

    ★ 表题按**真实列数**写（"N 颗电芯关键指标"），列只取**非空**通道 —— 否则两通道调用会
      显示 2 个真列 + 2 个空列、表题却写死"四颗"。一个通道都没有时**整表不渲染**（返回 ""）。
    """
    cols = [x for x in chs if x]
    if not cols:
        return ""
    rows = metrics_rows(root, cols)
    head = "".join(f"<th>{_esc(_col_title(root, s))}</th>" for s in cols)
    body = "".join(
        "<tr><th>" + _esc(r[0]) + "</th>"
        + "".join(f"<td data-cell='{_esc(r[0])}|{_esc(cols[i])}'>{_esc(v)}</td>"
                  for i, v in enumerate(r[1:])) + "</tr>"
        for r in rows)
    return (f"<div class='aimet' id='aimet' hidden><h5>{len(cols)} 颗电芯关键指标</h5>"
            f"<table class='aimett'><tr><th>指标</th>{head}</tr>{body}</table>"
            f"<div class='aimetnote'>数据取自各通道最新一次测试："
            f"{_esc(dataset_labels(root, cols))}。"
            f"容量保持率以<b>第 4 圈</b>为基准（化成后首个 1C 循环）—— 与报告同一口径；"
            f"还没跑到第 4 圈的显示「—」。比容量（mAh·g⁻¹）需要活性物质质量，本页不折算。</div></div>")
def render_ai_run(root: Path, share_dir, query: dict) -> bytes:
    """分析进度页：上边进度条真跑，下边按模块分段往外长。

    ★ 七个模块的名字/标记来自 modules()（唯一出处），前端按同一份表把每行日志归段。
    ★ 取消按钮**按状态开关**：只有 running 时可点（POST /ai/cancel）—— 不渲染"暂停/继续"
      （用户拍板只留取消）。
    ★ 第 2 段（「数据解析 · 计算指标」）里放**四颗电芯关键指标表**，跑到那一步才显示。
    """
    ds_vals = [query.get("ds_" + k, "") for k in ("a", "b", "c", "d")]
    if any(ds_vals):
        labels = []
        chs = []
        for did in ds_vals:
            if not did:
                continue
            item = report_datasets.find(root, did)
            if item:
                labels.append(report_datasets.option_label(item))
                chs.append(did)
            else:
                labels.append(did)
                chs.append(did)
        shown = " vs ".join(_esc(x) for x in labels if x)
    else:
        chs = [query.get(k, "") for k in ("a", "b", "c", "d")]
        shown = " vs ".join(_esc(x) for x in chs if x)

    def _out(i: int) -> str:
        """第 i 个模块的**产出区**（1-based）。别的模块暂时没有静态产出。"""
        if i == 2:      # 「读取数据 · 计算指标」：指标表 + 报告图区（跑到那步才长出来）
            hint = "<div class='aifighint' id='aifighint' hidden>图会一张一张出来（点一下可立刻铺完）</div>"
            return metrics_html(root, chs) + "<div class='aifigs' id='aifigs'></div>" + hint
        if i == AI_MODULE_NO:   # 「大模型撰写分析结论」：一块"正在写"（由 JS 填）
            return "<div class='ailive' id='ailive' hidden></div>"
        return ""

    secs = "".join(
        f"<section class='aisec' id='sec{i}'><h4>{_esc(name)}</h4>"
        f"<div class='aitl' id='tl{i}'></div>"
        f"<div class='aiout' id='out{i}'>{_out(i)}</div>"
        f"</section>"
        for i, (_mk, name) in enumerate(modules(), 1))
    body = (
        f"<div class='airunh'><h1>电芯 SOH 分析进度</h1>"
        f"<span class='airunnow' id='ainow'>准备中</span>"
        f"<span class='airunspent' id='airunspent'></span></div>"
        f"<div class='airunsum'>本次对比：{shown}</div>"
        f"<div class='pwrap'>"
        f"<div class='pbar' id='aibar' role='progressbar' aria-valuemin='0' "
        f"aria-valuemax='100' aria-valuenow='0' aria-label='分析进度'>"
        f"<i id='aibarfill'></i></div>"
        f"<span class='ppct' id='aipct'>0%</span>"
        f"<button type='button' class='aicancel' id='aicancel' onclick='aiCancel()'>取消任务</button></div>"
        f"{module_bar()}{secs}"
        f"<div id='aierr' class='aierr' hidden></div>"
        f"<div class='aistall' id='aistall' hidden></div>"
        f"<div id='ailink' class='ailink'></div>"
        f"<button type='button' class='aijump' id='aijump' onclick='aiJump()'>↓ 回到最新</button>"
        f"<script>var AIMODS = {_aimods_json()};{run_js()}</script>")
    from ui import layout as ui_layout
    return ui_layout.page(root, "电芯 SOH 分析进度", body, "/neware/ai",
                          extra_css=RUN_CSS)

