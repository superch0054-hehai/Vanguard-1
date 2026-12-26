from __future__ import annotations

CHAT_P2_CSS = """
/* 任务列表：占满 rail 宽度（不吃 .ui-sub 的缩进），长列表内部滚动 */
#nav-qa{margin-left:0;padding-left:0;border-left:0}
.rail-tasks{padding:0 2px var(--sp-2)}
/* 新建任务：整页唯一一块湖泊黄 —— 它是“要你动手”的入口，10% 的注意力花在这里 */
.rail-new{display:flex;align-items:center;justify-content:space-between;gap:var(--sp-2);
  width:100%;white-space:nowrap;color:var(--ink);font-weight:600;font-size:var(--fs-sm);
  padding:var(--sp-2) var(--sp-3);cursor:pointer;
  border:1px solid color-mix(in srgb,var(--lake-2) 45%,var(--line));border-radius:var(--r-sm);
  background:#fffdf6;
  box-shadow:0 1px 2px rgba(169,121,28,.10),inset 3px 0 0 var(--lake),
    inset 0 1px 0 rgba(255,255,255,.95);
  transition:background var(--dur-1),border-color var(--dur-1),box-shadow var(--dur-1)}
.rail-new:hover{background:#fffef9;
  border-color:var(--lake-2);
  box-shadow:0 4px 12px -8px rgba(217,169,59,.65),inset 3px 0 0 var(--lake-2),
    inset 0 1px 0 rgba(255,255,255,.9)}
.rail-new:active{transform:translateY(1px)}
.rail-new kbd{font-size:var(--fs-micro);color:var(--mut);
  border:1px solid color-mix(in srgb,var(--lake-2) 35%,var(--line));
  border-radius:var(--r-xs);padding:0 4px;background:rgba(255,255,255,.55)}
#rail-search{width:100%;box-sizing:border-box;height:32px;border:1px solid var(--line-2);
  border-radius:var(--r-sm);padding:0 var(--sp-2);margin:var(--sp-1) 0 var(--sp-2);
  background:#ffffff;color:var(--fg);
  font-size:var(--fs-sm);box-shadow:inset 0 1px 2px rgba(11,58,105,.07)}
#rail-search:focus{outline:none;border-color:var(--brand);
  box-shadow:0 0 0 3px color-mix(in srgb,var(--brand) 14%,transparent),
    inset 0 1px 2px rgba(11,58,105,.05)}
.rail-list{display:flex;flex-direction:column;gap:2px;max-height:30vh;overflow:auto}
.rail-group-label{font-size:var(--fs-micro);color:var(--mut);
  margin:var(--sp-2) 0 2px;padding-left:2px}
.rail-task{display:flex;align-items:center;gap:var(--sp-1);border-radius:var(--r-sm);
  padding:var(--sp-1) 6px;transition:background var(--dur-1),box-shadow var(--dur-1)}
.rail-task:hover{background:rgba(255,255,255,.85);box-shadow:0 1px 2px rgba(11,58,105,.07)}
.rail-task.on{background:var(--brand-tint);
  box-shadow:inset 2px 0 0 var(--brand),0 1px 2px rgba(11,111,216,.12)}
.rail-task-main{flex:1;min-width:0;border:0;background:transparent;text-align:left;
  font-size:var(--fs-sm);color:var(--fg);overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap;cursor:pointer}
.rail-act{display:none;font-size:var(--fs-micro);border:1px solid var(--line);
  background:transparent;border-radius:var(--r-xs);padding:0 4px;cursor:pointer}
.rail-task:hover .rail-act{display:inline-block}
/* rail 自身可滚：任务组变长时不把设备/数据集/报告顶出视口 */
.ui-rail{overflow-y:auto}
/* 聊天列收窄居中：输入条不再横跨整个主区，消息阅读宽度也更舒服 */
.qa-page{display:flex;flex-direction:column;
  height:calc(100vh - 56px - var(--sp-7) - var(--sp-3));
  height:calc(100dvh - 56px - var(--sp-7) - var(--sp-3));
  min-height:360px;width:100%;max-width:880px;margin:0 auto}
.qa-page.new{justify-content:center}
.qa-page.chat{justify-content:flex-start}
.qa-head,.qa-composer{flex:0 0 auto}
@media(max-width:900px){
  .qa-page{height:calc(100dvh - 56px - 48px - var(--sp-6) - var(--sp-3));min-height:320px}
}
.qa-new-empty{text-align:center}
.qa-hello{font-size:var(--fs-display);font-weight:650;color:var(--ink);
  line-height:var(--lh-title);margin-bottom:var(--sp-4)}
/* 首页那句“想查什么？”下面一小段钴蓝→湖泊黄的短线：整页唯一的装饰性黄 */
.qa-hello::after{content:"";display:block;width:48px;height:3px;
  margin:var(--sp-3) auto 0;border-radius:2px;
  background:var(--brand)}
.qa-msgs{flex:1 1 auto;min-height:0;overflow:auto;text-align:left;padding:var(--sp-2) 0}
.qa-head{font-size:var(--fs-sm);color:var(--mut);margin:var(--sp-1) 0 var(--sp-2)}
.qa-composer{display:flex;align-items:center;gap:var(--sp-2);
  border:1px solid var(--glass-line);border-radius:22px;padding:6px 8px 6px 10px;
  background:#fdfeff;
  backdrop-filter:blur(10px);margin-top:var(--sp-3);
  box-shadow:0 12px 32px -22px rgba(11,58,105,.45),inset 0 1px 0 #fff;
  transition:border-color var(--dur-1),box-shadow var(--dur-1)}
.qa-composer:focus-within{border-color:color-mix(in srgb,var(--brand) 60%,var(--line));
  box-shadow:0 0 0 3px color-mix(in srgb,var(--brand) 13%,transparent),
    0 12px 32px -22px rgba(11,58,105,.45),inset 0 1px 0 #fff}
#aimic{width:34px;height:34px;border-radius:50%;display:grid;place-items:center;
  color:var(--brand-2);flex:0 0 auto;padding:0;
  background:color-mix(in srgb,var(--brand) 7%,transparent);
  transition:background var(--dur-1),color var(--dur-1),opacity var(--dur-1)}
#aimic:hover{background:color-mix(in srgb,var(--brand) 13%,transparent)}
#aimic[data-off="1"]{opacity:.5;cursor:not-allowed;color:var(--mut);
  background:color-mix(in srgb,var(--mut) 8%,transparent)}
#aimic[data-off="1"]:hover{background:color-mix(in srgb,var(--mut) 8%,transparent)}
#aisend{border:1px solid #0a62c7;border-radius:50%;color:#fff;
  width:36px;height:36px;min-width:36px;padding:0;display:grid;place-items:center;
  cursor:pointer;font-size:14px;line-height:1;
  background:#0b6fd8;
  box-shadow:0 6px 14px -8px rgba(11,111,216,.65),inset 0 1px 0 rgba(255,255,255,.35);
  transition:filter var(--dur-1),box-shadow var(--dur-1),transform 80ms}
#aisend:not(:disabled):hover{filter:brightness(1.06);
  box-shadow:0 8px 18px -8px rgba(11,111,216,.7),inset 0 1px 0 rgba(255,255,255,.4)}
#aisend:active{transform:translateY(1px)}
#aisend:disabled{opacity:.45;cursor:not-allowed;filter:saturate(.35);
  box-shadow:none}
.qa-hint{font-size:var(--fs-label);color:var(--mut);text-align:right;
  margin:var(--sp-1) var(--sp-1) 0;white-space:nowrap}
#aigq{flex:1;resize:none;border:0;outline:0;font:inherit;
  line-height:var(--lh-ui);max-height:160px;background:transparent;
  padding:var(--sp-2) var(--sp-1);min-height:24px}
/* 对话：用户是“按文本收缩”的气泡（靠右，最多半屏）；平台回复铺满宽度、不加气泡底 */
.qa-msgs .aians{margin:var(--sp-2) 0;max-width:100%;padding:0;border-radius:0;
  background:transparent;font-size:var(--fs-body);line-height:1.7;white-space:pre-wrap}
/* 用户气泡：亮钴蓝实心 + 顶部高光。平台回复仍是全宽无底，保持“读文章”的节奏 */
.qa-msgs .aians.aiuser{width:fit-content;max-width:52%;margin-left:auto;
  padding:var(--sp-2) var(--sp-3);border-radius:var(--r-lg) var(--r-lg) 4px var(--r-lg);
  color:#fff;
  background:#0b6fd8;
  box-shadow:0 8px 18px -12px rgba(11,111,216,.7),inset 0 1px 0 rgba(255,255,255,.28)}
.qa-msgs .aians.aiassistant,.qa-msgs .aiturn .aians:not(.aiuser){margin-right:auto}
@media (max-width:900px){.qa-msgs .aians.aiuser{max-width:85%}}
.qa-msgs .aido{justify-content:flex-start;margin-top:var(--sp-2)}
.qa-msgs .aiwhy{text-align:left}
.aiturn{display:flex;flex-direction:column;gap:var(--sp-2);margin:0 0 var(--sp-4)}
.aiguard{font-size:var(--fs-sm);color:var(--warn);margin-top:2px}
.aictx{display:flex;align-items:center;gap:var(--sp-2);font-size:var(--fs-sm);
  color:var(--mut);margin:0 var(--sp-1)}
.aictx[hidden]{display:none}
.aictxring{flex:none}
/* 深色：奶油黄换成深琥珀，钴蓝按钮换成浅钴蓝（深色下才压得住） */
@media (prefers-color-scheme:dark){
  .rail-new{color:var(--fg);border-color:rgba(232,193,90,.35);
    background:#2a2415;
    box-shadow:0 1px 2px rgba(0,0,0,.35),inset 3px 0 0 var(--lake),
      inset 0 1px 0 rgba(255,255,255,.05)}
  .rail-new:hover{background:#332c1a;
    border-color:var(--lake-2)}
  .rail-new kbd{background:rgba(255,255,255,.06)}
  #rail-search{background:#14263a;border-color:var(--line-2)}
  .rail-task:hover{background:rgba(255,255,255,.06)}
  .qa-composer{background:#152434;
    border-color:var(--line-2);box-shadow:var(--shadow-2)}
  #aisend{background:#5aa9ff;
    border-color:#5aa9ff;color:var(--on-brand);
    box-shadow:0 6px 14px -8px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
  .qa-msgs .aians.aiuser{background:#5aa9ff;
    color:var(--on-brand);
    box-shadow:0 8px 18px -12px rgba(90,169,255,.55),inset 0 1px 0 rgba(255,255,255,.4)}
  .aiguard{color:var(--lake-2)}
}
"""
