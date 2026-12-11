"""页面样式常量（从 ui_ai.py 原样抽出，字面量一字未改）。

样式只放字符串常量；页面通过 shell(..., extra_css=...) 或 layout 使用。
"""

# ============================================================================
# ④ 外壳样式与外壳 HTML
#   SHELL_CSS 只放**外壳级**样式（页头/页脚/水印/基础排版/页底色变量）。
#   页面专属样式放 ⑥（HOME_CSS …），由 shell(..., extra_css=…) 拼在外壳之后。
# ============================================================================
SHELL_CSS = """
/* 2026-12-11 主题：晨雾蓝 60% / 亮钴蓝 30% / 湖泊黄 10%。
   旧页面不加载 assets/ui/app.css，所以外壳自己带一份完整变量与雾蓝底。
   --fg = 正文色；--ink = 标题墨色。★ 不要改名：测试与设计文档都引用 --ink。 */
:root{color-scheme:light;
      --bg:#e0ecf7;--panel:#fff;--panel-2:#f0f6fc;--fg:#17324c;--mut:#52697c;
      --line:#d6e4f0;--line-2:#c1d7e8;
      --ok:#16804b;--warn:#9a6700;--bad:#b42318;
      --ok-tint:#e8f6ee;--warn-tint:#fdf4e0;--bad-tint:#fdecea;
      --accent:#0b6fd8;--accent2:#2e8bef;--tint:#e1effd;--ink:#0c3a63;
      --brand:#0b6fd8;--brand-2:#095fc0;--brand-tint:#e1effd;
      --lake:#edc25a;--lake-2:#d9a93b;--lake-deep:#8a6210;--lake-tint:#fbf1d6;
      --on-brand:#fff;--scrim:rgba(8,32,58,.42);
      /* 间距 / 字号 / 圆角 / 动效：与新外壳同一套刻度（4pt、8 级字、5 档圆角） */
      --sp-1:4px;--sp-2:8px;--sp-3:12px;--sp-4:16px;--sp-5:20px;
      --sp-6:24px;--sp-7:32px;--sp-8:40px;--sp-9:48px;--sp-10:64px;
      --fs-micro:10px;--fs-label:11px;--fs-sm:12px;--fs-ui:13px;
      --fs-body:14px;--fs-title:16px;--fs-display:20px;--fs-h1:26px;
      --lh-tight:1.15;--lh-title:1.35;--lh-ui:1.5;--lh-body:1.65;
      --r-xs:4px;--r-sm:8px;--r:12px;--r-lg:16px;--r-pill:999px;
      --dur-1:120ms;--dur-2:180ms;--dur-3:260ms;
      --ease:cubic-bezier(.2,.8,.2,1);
      --shadow-1:0 1px 2px rgba(11,58,105,.05),0 12px 32px -26px rgba(11,58,105,.45),
        inset 0 1px 0 rgba(255,255,255,.95);
      --shadow-2:0 2px 6px rgba(11,58,105,.06),0 22px 54px -30px rgba(11,58,105,.55),
        inset 0 1px 0 rgba(255,255,255,.95);
      --shadow-3:0 4px 12px rgba(8,45,86,.08),0 36px 88px -40px rgba(8,45,86,.5),
        inset 0 1px 0 rgba(255,255,255,.95);
      --shadow:var(--shadow-2);--shadow-sm:var(--shadow-1);--shadow-lg:var(--shadow-3);
      --glow-brand:0 8px 20px -10px rgba(11,111,216,.65);
      --grain:url("data:image/svg+xml;charset=utf-8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.8' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)' opacity='0.045'/%3E%3C/svg%3E");
      --seal:url("__SEAL__");}
*{box-sizing:border-box}
body{margin:0;background-color:var(--bg);color:var(--fg);
     background-image:
       var(--grain),
       radial-gradient(1100px 620px at 12% -8%,rgba(255,255,255,.86),rgba(255,255,255,0) 62%),
       radial-gradient(900px 540px at 88% 2%,rgba(164,204,240,.62),rgba(164,204,240,0) 60%),
       radial-gradient(1200px 820px at 50% 110%,rgba(255,255,255,.58),rgba(255,255,255,0) 64%),
       linear-gradient(180deg,#eef7fd 0%,#e2eef9 46%,#d9e9f5 100%);
     background-repeat:repeat,no-repeat,no-repeat,no-repeat,no-repeat;
     background-size:160px 160px,auto,auto,auto,auto;
     font:var(--fs-body)/var(--lh-body) ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
     font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;
     -webkit-tap-highlight-color:transparent}
.wm{position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.05;
    background:var(--seal) center/620px no-repeat}
.ail{position:relative;z-index:1;max-width:1080px;margin:0 auto;padding:0 24px 40px}
.aitop{display:flex;align-items:center;justify-content:space-between;gap:var(--sp-4);
       padding:var(--sp-4) 0 var(--sp-3);border-bottom:1px solid var(--line);flex-wrap:wrap;
       box-shadow:0 1px 0 rgba(255,255,255,.7)}
.aiside{display:flex;align-items:center;gap:var(--sp-2)}
.aiside .seal{width:30px;height:30px;border-radius:var(--r-sm);display:inline-block;
              background:var(--seal) center/contain no-repeat;
              box-shadow:0 4px 10px -6px rgba(11,58,105,.5),inset 0 0 0 1px rgba(255,255,255,.6)}
.aiside b{font-size:var(--fs-title);color:var(--ink)}
/* 平台名 + 校徽可点回首页；「← 返回」只在子页出现 */
.aibrand{display:inline-flex;align-items:center;gap:var(--sp-2);text-decoration:none;
         color:inherit;border-radius:var(--r-sm);padding:var(--sp-1) var(--sp-2);
         margin:calc(var(--sp-1) * -1) calc(var(--sp-2) * -1)}
.aibrand:hover{background:rgba(255,255,255,.7);box-shadow:var(--shadow-1)}
.aiback{color:var(--accent);text-decoration:none;font-size:var(--fs-ui);margin-right:var(--sp-2)}
.aiback:hover{text-decoration:underline}
.aihint{display:flex;align-items:center;gap:var(--sp-2);font-size:var(--fs-sm);color:var(--mut)}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;background:var(--ok);
     box-shadow:0 0 0 3px rgba(22,128,75,.14)}
.dot.warn{background:var(--warn);box-shadow:0 0 0 3px rgba(154,103,0,.14)}
.dot.bad{background:var(--bad);box-shadow:0 0 0 3px rgba(180,35,24,.14)}
.aimain{padding-top:var(--sp-6)}
footer{display:flex;justify-content:space-between;gap:var(--sp-3);flex-wrap:wrap;
       margin-top:var(--sp-8);padding-top:var(--sp-4);
       border-top:1px solid color-mix(in srgb,var(--line) 70%,transparent);
       color:var(--mut);font-size:var(--fs-label)}
a{color:var(--brand-2,var(--accent))}
:focus-visible{outline:3px solid color-mix(in srgb,var(--brand) 55%,transparent);
  outline-offset:2px;border-radius:var(--r-sm)}
/* 深色：整页底色与文字（**外壳级**，与页面无关）。 */
@media (prefers-color-scheme:dark){
  :root{color-scheme:dark;
        --bg:#0a1420;--panel:#132231;--panel-2:#0e1b29;--fg:#d7e4f0;--mut:#8ba1b6;
        --line:#1b2c3f;--line-2:#263c53;
        --ok:#43c07a;--warn:#d9a52b;--bad:#f97066;
        --ok-tint:#102a1c;--warn-tint:#2b2110;--bad-tint:#2c1513;
        --accent:#5aa9ff;--accent2:#4a97ea;--tint:#142c44;--ink:#e9f2fb;
        --brand:#5aa9ff;--brand-2:#7cbcff;--brand-tint:#142c44;
        --lake:#e8c15a;--lake-2:#f0cd74;--lake-deep:#f2d487;--lake-tint:#2a2415;
        --on-brand:#061626;--scrim:rgba(0,0,0,.62);
        --shadow-1:0 1px 2px rgba(0,0,0,.35),0 16px 36px -28px rgba(0,0,0,.8),
          inset 0 1px 0 rgba(255,255,255,.05);
        --shadow-2:0 2px 8px rgba(0,0,0,.4),0 26px 60px -32px rgba(0,0,0,.85),
          inset 0 1px 0 rgba(255,255,255,.05);
        --shadow-3:0 4px 14px rgba(0,0,0,.45),0 40px 96px -42px rgba(0,0,0,.9),
          inset 0 1px 0 rgba(255,255,255,.06);
        --shadow:var(--shadow-2);--shadow-sm:var(--shadow-1);--shadow-lg:var(--shadow-3);
        --glow-brand:0 8px 22px -10px rgba(90,169,255,.45)}
  body{background-image:
          var(--grain),
          radial-gradient(1000px 600px at 12% -10%,rgba(38,70,108,.55),rgba(38,70,108,0) 62%),
          radial-gradient(900px 520px at 88% 0%,rgba(22,48,78,.5),rgba(22,48,78,0) 60%),
          linear-gradient(180deg,#0b1725 0%,#0a1420 55%,#091320 100%)}
  .wm{opacity:.10}
  .aitop{box-shadow:0 1px 0 rgba(255,255,255,.04)}
  .aibrand:hover{background:rgba(255,255,255,.06)}
}
"""



# ============================================================================
# ⑥ 各页样式（每页一段；后面进度页 / 报告页各自往这里加自己的）
# ============================================================================
HOME_CSS = """
/* ---- 首页 /ai ---- */
.aihero{text-align:center;padding:20px 0 4px}
.aihero h1{margin:0 0 6px;font-size:26px;letter-spacing:.4px;color:var(--ink)}
.aihero .sub{color:var(--mut);margin:0}
/* 助手健康：标题与输入框之间一小行（只查一次、不轮询）。
   ★ 默认 hidden —— 服务端不猜状态，等页面 fetch /ai/agent/health 回来再填。 */
.aihealth{text-align:center;font-size:12px;color:var(--mut);margin:7px auto 0;
          min-height:1.1em;letter-spacing:.2px}
.aihealth[hidden]{display:none}
.aihealth.ok{color:var(--ok)}
.aihealth.warn{color:var(--warn)}
.aihealth.bad{color:var(--bad)}
.aigq{display:flex;gap:8px;max-width:760px;margin:18px auto 0}
.aigq input{flex:1;border:1px solid var(--line-2);border-radius:999px;
            background:linear-gradient(180deg,#fff,#f7fbff);padding:11px 18px;
            font:inherit;font-size:14px;color:var(--fg);
            box-shadow:0 1px 2px rgba(11,58,105,.05),inset 0 1px 0 #fff}
.aigq input:focus{outline:none;border-color:color-mix(in srgb,var(--accent) 60%,var(--line));
            box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 16%,transparent),inset 0 1px 0 #fff}
.aigq button{width:42px;height:42px;border-radius:50%;border:1px solid #0a62c7;color:#fff;
             background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
             font-size:16px;cursor:pointer;flex:0 0 auto;
             box-shadow:0 8px 18px -8px rgba(11,111,216,.65),inset 0 1px 0 rgba(255,255,255,.35)}
.aigq button:hover{filter:brightness(1.06);
             box-shadow:0 10px 22px -8px rgba(11,111,216,.7),inset 0 1px 0 rgba(255,255,255,.4)}
.aiqtip{text-align:center;color:var(--mut);font-size:12px;margin:9px 0 0}
.aisec-t{text-align:center;font-size:var(--fs-ui);font-weight:650;color:var(--ink);
         margin:var(--sp-6) 0 var(--sp-3)}
/* 一大三小：大卡**撑满整行**（按钮因此落到底部）、三张小卡保持内容高度。
   ⚠ 2026-10-15 真机截图才发现：原来写了 align-items:start，大卡只有 155px 而右列 240px
     → 大卡下方空着一块、左右不齐。这条只能靠肉眼看，静态断言看不出来。 */
.aicards{display:grid;grid-template-columns:1.15fr 1fr;gap:var(--sp-3)}
.aiside3{display:grid;gap:var(--sp-3);align-content:start}
.aicardmain{background:
              radial-gradient(420px 200px at 0% 0%,rgba(255,255,255,.9),rgba(255,255,255,0) 70%),
              linear-gradient(150deg,#e7f2fe 0%,#f7fbff 72%);
            border:1px solid color-mix(in srgb,var(--accent) 18%,var(--line));
            border-radius:var(--r-lg);padding:var(--sp-5);
            display:flex;flex-direction:column;
            justify-content:space-between;
            box-shadow:0 1px 2px rgba(11,58,105,.05),0 22px 48px -34px rgba(11,111,216,.55),
              inset 0 1px 0 rgba(255,255,255,.95)}
/* 三张小卡是 <a>（真入口）：去掉下划线、继承文字色，悬停给一点反馈 */
.aicard{display:block;padding:var(--sp-3);border-radius:var(--r);
        text-decoration:none;color:inherit;
        background:linear-gradient(180deg,rgba(255,255,255,.92),rgba(238,246,253,.88));
        border:1px solid color-mix(in srgb,var(--line) 75%,transparent);
        box-shadow:0 1px 2px rgba(11,58,105,.05),inset 0 1px 0 #fff;
        transition:background .15s ease,border-color .15s,box-shadow .15s,transform .15s}
a.aicard:hover{background:linear-gradient(180deg,#fff,#eaf5ff);
        border-color:color-mix(in srgb,var(--accent) 35%,var(--line));
        transform:translateY(-1px);
        box-shadow:0 10px 24px -18px rgba(11,111,216,.5),inset 0 1px 0 #fff}
@media (prefers-color-scheme:dark){
  .aicard{background:linear-gradient(180deg,#14263a,#101f2f);
          border-color:var(--line);box-shadow:inset 0 1px 0 rgba(255,255,255,.05)}
  a.aicard:hover{background:linear-gradient(180deg,#172c42,#122334);
          box-shadow:inset 0 1px 0 rgba(255,255,255,.06)}
}
.aicardh{display:flex;align-items:center;gap:var(--sp-2)}
.aicardh b{font-size:var(--fs-ui);color:var(--ink)}
.aicardmain .aicardh b{font-size:var(--fs-title)}
.aiico{width:26px;height:26px;border-radius:8px;display:inline-flex;align-items:center;
       justify-content:center;flex:0 0 auto;color:var(--accent);
       background:linear-gradient(180deg,#eef7ff,#dcecfd);
       box-shadow:0 3px 8px -6px rgba(11,111,216,.55),inset 0 1px 0 #fff}
.aicardd{font-size:var(--fs-sm);color:var(--mut);margin-top:var(--sp-2);
         line-height:1.6}
.aicardmain .aicardd{font-size:12px;color:var(--mut)}
.aibtn{margin-top:12px;border:1px solid #0a62c7;border-radius:10px;padding:8px;
       background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
       color:#fff;font:inherit;font-size:13px;font-weight:600;cursor:pointer;
       text-shadow:0 1px 1px rgba(3,44,88,.28);
       box-shadow:0 8px 18px -8px rgba(11,111,216,.6),inset 0 1px 0 rgba(255,255,255,.35)}
.aibtn:not(:disabled):hover{filter:brightness(1.05)}
/* 没有数据时主卡按钮是 disabled：必须看起来“按不动”，不能还是亮钴蓝 */
.aibtn:disabled{opacity:.45;cursor:not-allowed;filter:saturate(.35);
                box-shadow:none;text-shadow:none}
.aimsg{text-align:center;color:var(--mut);font-size:13px;margin-top:10px;min-height:1.2em}
/* ---- 输入框聊天的回话（.aido 动作按钮 / .aians 回话文字）---- */
.aians{font-size:14px;color:var(--fg);min-height:1.4em;margin-top:8px;
        text-align:left;max-width:44em;margin-left:auto;margin-right:auto;line-height:1.75;
        white-space:pre-wrap}
.aido{display:flex;gap:8px;flex-wrap:wrap;justify-content:center;margin-top:10px}
/* agent 不可用时那句如实说明（降级原因）—— 小字、居中，别抢正文的注意力 */
.aiwhy{font-size:12px;color:var(--warn);margin-top:6px;text-align:center;min-height:0}
.aiwhy:empty{display:none}
.aibtn2{border:1px solid var(--accent);border-radius:8px;padding:6px 12px;
        font-size:13px;text-decoration:none}
.aibtn2:hover{background:var(--tint)}
/* ---- 选通道浮层（点主卡「开始分析」弹出）：先确认四个通道，再开跑 ---- */
.aimask{position:fixed;inset:0;z-index:40;background:rgba(8,32,58,.42);
        backdrop-filter:blur(3px);
        display:none;align-items:center;justify-content:center;padding:20px}
.aidlg{background:linear-gradient(180deg,#fff,#f8fcff);border:1px solid var(--line);
       border-radius:16px;padding:18px 20px;width:min(440px,100%);
       box-shadow:0 34px 80px -38px rgba(8,45,86,.65),0 2px 10px rgba(8,45,86,.1),
         inset 0 1px 0 #fff}
.aidlg h3{margin:0 0 12px;font-size:16px;color:var(--ink)}
.airows{display:grid;gap:9px}
.aipk{display:flex;align-items:center;justify-content:space-between;gap:10px;
      font-size:13px;color:var(--fg)}
.aipk select{font:inherit;font-size:13px;padding:5px 8px;border-radius:8px;
             border:1px solid var(--line-2);background:#fff;
             color:var(--fg);min-width:108px;
             box-shadow:inset 0 1px 0 #fff,0 1px 2px rgba(11,58,105,.05)}
.aifoot{display:flex;justify-content:flex-end;gap:8px;margin-top:14px}
.aifoot button{border:0;border-radius:9px;padding:8px 15px;font:inherit;
               font-size:13px;font-weight:600;cursor:pointer}
.aifoot .ghost{background:transparent;color:var(--mut);border:1px solid var(--line)}
.aifoot button:not(.ghost){border:1px solid #0a62c7;color:#fff;
               background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
               box-shadow:0 8px 18px -8px rgba(11,111,216,.6),inset 0 1px 0 rgba(255,255,255,.35)}
.aifoot button:disabled{opacity:.45;cursor:not-allowed;filter:saturate(.35);
               box-shadow:none;text-shadow:none}
.aimsg2{color:var(--bad);font-size:12px;margin-top:8px;min-height:1.1em}
/* 待确认条（助手请求生成报告 → 等人点头）。不用"确认/取消"这种系统词，说人话。
   ★ 湖泊黄只在这里和“新建任务”出现：它表示“需要你看一眼、点一下”。 */
.aiconfirm{max-width:44em;margin:12px auto 0;padding:12px 16px;
           border:1px solid color-mix(in srgb,var(--lake-2) 50%,var(--line));
           border-left:4px solid var(--lake-2);
           border-radius:12px;
           background:linear-gradient(180deg,#fffdf7 0%,#fbf2da 100%);
           color:var(--fg);font-size:14px;
           box-shadow:0 10px 24px -18px rgba(217,169,59,.6),inset 0 1px 0 #fff;
           display:flex;gap:12px;align-items:center;flex-wrap:wrap;justify-content:space-between}
.aiconfirm b{color:var(--ink)}
.aiconfirm .btns{display:flex;gap:8px}
.aiconfirm button{font:inherit;padding:7px 16px;border-radius:8px;cursor:pointer;
                  border:1px solid #0a62c7;color:#fff;
                  background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
                  box-shadow:0 6px 14px -8px rgba(11,111,216,.55),inset 0 1px 0 rgba(255,255,255,.3)}
.aiconfirm button.ghost{background:transparent;border-color:transparent;color:var(--lake-deep);
                  box-shadow:none}
.aiconfirm button:disabled{opacity:.45;cursor:not-allowed;filter:saturate(.35);
                  box-shadow:none;text-shadow:none}
/* ★ 待确认条只在助手的请求到达时才显示。它是 flex 容器，会盖掉 hidden 属性带来的
   display:none —— 空壳会渲染成对话框下面一条蓝框长条（2026-10-26 截图发现）。 */
.aiconfirm[hidden],.aiconfirm:empty{display:none}
/* 对话框与「快捷操作」之间只用一根细线分隔（原来那里是一条空蓝框长条） */
#aiquick{border-top:1px solid var(--line);margin-top:18px}
@media (max-width:640px){.aicards{grid-template-columns:1fr}}
/* 深色下首页专属覆盖（整页底色在外壳 ④，这里只改卡片/输入框/按钮/浮层） */
@media (prefers-color-scheme:dark){
  .aicardmain{background:
      radial-gradient(420px 200px at 0% 0%,rgba(90,169,255,.08),rgba(90,169,255,0) 70%),
      linear-gradient(150deg,#12253a,#0f1d2c);
    border-color:#24405c}
  .aicardmain .aicardd{color:var(--mut)}
  .aiico{background:linear-gradient(180deg,#18314b,#12263a);
         box-shadow:inset 0 1px 0 rgba(255,255,255,.06)}
  .aigq input{background:linear-gradient(180deg,#132235,#0f1c2b);
         border-color:var(--line-2);color:var(--fg)}
  .aigq button,.aibtn{background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
         border-color:#5aa9ff;color:var(--on-brand);text-shadow:none;
         box-shadow:0 8px 18px -8px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
  .aidlg{background:linear-gradient(180deg,#122235,#0f1c2b);border-color:var(--line);
         box-shadow:0 34px 80px -38px rgba(0,0,0,.85),inset 0 1px 0 rgba(255,255,255,.05)}
  .aifoot button:not(.ghost){background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
         border-color:#5aa9ff;color:var(--on-brand);text-shadow:none}
  .aiconfirm{background:linear-gradient(180deg,#2a2415,#221d11);
         border-color:rgba(232,193,90,.4);border-left-color:var(--lake);
         box-shadow:0 10px 24px -18px rgba(0,0,0,.8),inset 0 1px 0 rgba(255,255,255,.05)}
  .aiconfirm button{background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
         border-color:#5aa9ff;color:var(--on-brand)}
  .aiconfirm button.ghost{color:var(--lake-2);background:transparent;border-color:transparent}
  .aipk select{background:#14263a;border-color:var(--line-2)}
  .airecbtns .btn{color:var(--on-brand)}
}
/* ---- 语音输入（话筒 + 底部录音条；2026-10-20）----
   ★ 话筒只在**安全上下文**（HTTPS / 本机）才显示：不满足时 JS 保持 hidden，
     并露出 #aimichint 那句提示（不假装能录）。
   ★ #aimic / #airec **都不写 display** —— 写了会盖掉浏览器对 hidden 属性的
     display:none（录音条就会一直挂在页面底部）。 */
.aigq #aimic{background:transparent;color:var(--mut);padding:0}
.aigq #aimic:hover{color:var(--accent);filter:none}
#aimichint{font-size:12px;color:var(--mut);align-self:center;max-width:14em;line-height:1.4}
#airec{position:fixed;left:0;right:0;bottom:0;z-index:60;background:var(--panel);
       border-top:1px solid var(--line);
       padding:14px 18px calc(14px + env(safe-area-inset-bottom));
       box-shadow:0 -10px 30px rgba(11,45,69,.12)}
.airechead{display:flex;align-items:baseline;justify-content:space-between;gap:12px;
           max-width:760px;margin:0 auto 8px}
.airechead b{font-size:14px;color:var(--ink)}
#airectime{font-size:12px;color:var(--mut)}
#aiwave{width:100%;height:64px;display:block;max-width:760px;margin:0 auto;
        border-radius:8px;background:var(--tint)}
#airecmsg{max-width:760px;margin:8px auto 0;font-size:12px;text-align:center;
          min-height:1.2em}
.airecbtns{display:flex;justify-content:flex-end;gap:8px;max-width:760px;margin:8px auto 0}
.airecbtns .btn{border:0;border-radius:9px;padding:8px 18px;font:inherit;font-size:13px;
                font-weight:600;cursor:pointer;background:var(--accent);color:#fff}
.airecbtns .btn.ghost{background:transparent;color:var(--mut);border:1px solid var(--line)}
/* 减少动态效果：波纹不再逐帧刷新（JS 里同样降到每 120ms 画一次） */
@media (prefers-reduced-motion:reduce){ #aiwave{transition:none;animation:none} }
"""

# 分析进度页 /ai/run 专属样式。
# ★ 全页**浅色**：用户明确要求"下面每个过程中的模块正在实时流式产出"，
#   而"思考过程"那块**绝不能用黑底**（终端那种黑框）。整页不许出现 #0f1720。
# ★ 进度条沿用 console.py 既有 .pwrap/.pbar/.ppct 的风格（外壳 ④ 里没有这三个类，
#   所以这里自带一份；类名与首页不冲突）。
RUN_CSS = """
/* ---- 分析进度页 /ai/run ---- */
.airunh{display:flex;align-items:baseline;justify-content:space-between;
        gap:14px;flex-wrap:wrap}
.airunh h1{margin:0;font-size:26px;color:var(--ink)}
.airunnow{font-size:13px;font-weight:600;color:var(--accent)}
.airunnow.bad{color:var(--bad)}
.airunsum{margin:6px 0 0;color:var(--mut);font-size:13px}
/* 总进度条：底槽 + 填充 + 百分比 + 取消按钮 */
.pwrap{display:flex;align-items:center;gap:10px;margin-top:14px}
.pbar{flex:1;height:10px;background:var(--line);border-radius:999px;overflow:hidden}
.pbar > i{display:block;height:100%;width:0;background:var(--accent);
          border-radius:999px;transition:width .35s ease}
/* 取消后进度条染红（JS 给 .pbar 加 .cancel）—— 与"失败/取消要大声"一致 */
.pbar.cancel > i{background:var(--bad)}
.ppct{flex:0 0 auto;min-width:48px;text-align:right;font-size:12px;color:var(--mut)}
.aicancel{flex:0 0 auto;border:1px solid var(--line);background:transparent;
          color:var(--mut);border-radius:9px;padding:6px 12px;font:inherit;font-size:12px}
.aicancel:disabled{opacity:.55;cursor:not-allowed}
/* 模块条：七个圆点横排，一条细线从后面穿过去 */
.aimods{position:relative;display:flex;justify-content:space-between;gap:6px;
        margin:24px 0 4px;padding:0 2px}
.aimods::before{content:'';position:absolute;left:6%;right:6%;top:11px;height:1px;
                background:var(--line)}
.aimod{position:relative;z-index:1;flex:1;display:flex;flex-direction:column;
       align-items:center;gap:5px;text-align:center}
.aimod i{width:22px;height:22px;border-radius:50%;background:var(--line-2);color:#fff;
         font-style:normal;font-size:11px;line-height:1;display:flex;
         align-items:center;justify-content:center;border:2px solid var(--bg);
         box-shadow:inset 0 1px 0 rgba(255,255,255,.35)}
.aimod span{font-size:10px;line-height:1.35;color:var(--mut);max-width:6.8em}
.aimod.done i{background:var(--ok)}
.aimod.done span{color:var(--fg)}
.aimod.on i{background:linear-gradient(180deg,#2f8bef,#0b6fd8);
         box-shadow:0 0 0 5px color-mix(in srgb,var(--accent) 18%,transparent),
                   0 4px 10px -4px rgba(11,111,216,.6)}
.aimod.on span{color:var(--accent);font-weight:600}
/* 分模块的分析流：一段 = 这一模块的思考过程（时间线）+ 它真正的产出 */
.aisec{border:1px solid transparent;border-radius:12px;padding:0 10px 4px;margin-top:6px}
.aisec.open{border-color:var(--line);background:var(--panel)}
.aisec h4{margin:11px 0 5px;font-size:13px;color:var(--ink)}
/* 浅色时间线：白底 + 左侧一条细线，每行一个状态圆点 */
.aitl{position:relative;background:var(--panel);border-radius:10px;
      padding:5px 10px 5px 6px}
.aitl::before{content:'';position:absolute;left:12px;top:12px;bottom:12px;width:1px;
              background:var(--line)}
.ailn{position:relative;padding:3px 0 3px 20px}
.ailn + .ailn{border-top:1px solid color-mix(in srgb,var(--line) 65%,transparent)}
.ailn > span{position:absolute;left:6px;top:8px;width:12px;height:12px;border-radius:50%;
             background:var(--line-2);
             box-shadow:inset 0 1px 0 rgba(255,255,255,.35)}
.ailn.ok > span{background:var(--ok)}
.ailn.warn > span{background:var(--warn)}
.ailn.run > span{background:var(--accent)}
.ailn p{margin:0;font-size:12px;line-height:1.6;color:var(--fg);
        white-space:pre-wrap;word-break:break-word}
/* 产出容器：这一模块真正产出的东西（报告链接等留给后续任务往里放） */
.aiout:not(:empty){margin:6px 0 4px}
/* 四颗电芯关键指标表（进度页「数据解析 · 计算指标」那一段里长出来）。
   ★ 全浅色卡片：与整页一样白底 + 淡线，**绝不是黑底**（用户明确要求）。
   ★ 数字是服务端算好的真值，这里只管显示；逐格出现的错开量由 nth-child 决定。 */
.aimet{margin:8px 0 2px;background:var(--panel);border:1px solid var(--line);
       border-radius:12px;padding:10px 12px}
.aimet h5{margin:2px 0 8px;font-size:12px;font-weight:600;color:var(--ink)}
.aimett{width:100%;border-collapse:collapse;font-size:12px;
        border:1px solid var(--line);border-radius:9px;overflow:hidden}
.aimett th,.aimett td{padding:6px 9px;text-align:left;white-space:nowrap;
                      border-bottom:1px solid var(--line)}
.aimett tr:last-child th,.aimett tr:last-child td{border-bottom:0}
.aimett th{background:var(--tint);color:var(--mut);font-weight:600}
.aimett td{color:var(--fg);font-variant-numeric:tabular-nums}
.aimetnote{margin:8px 0 2px;font-size:11px;line-height:1.6;color:var(--mut)}
/* 逐格出现：JS 给 #aimet 加 .on，每列按序号轻微错开；数字本身一个字不动。 */
.aimet.on .aimett td{animation:aimetIn .26s ease both}
.aimet.on .aimett td:nth-child(2){animation-delay:.05s}
.aimet.on .aimett td:nth-child(3){animation-delay:.10s}
.aimet.on .aimett td:nth-child(4){animation-delay:.15s}
.aimet.on .aimett td:nth-child(5){animation-delay:.20s}
@keyframes aimetIn{from{opacity:0;transform:translateY(3px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){.aimet.on .aimett td{animation:none}}
/* 报告图缩略图：跑到「数据解析 · 计算指标」那一步才**逐个**出现。
   ★ 页面只转发已经写出来的图（/ai/fig），不在这儿重画。
   ★ 图区一开始是空的（:empty 直接不占位），图是一张张长出来的。 */
.aifigs{display:flex;flex-wrap:wrap;gap:10px;margin:10px 0 2px}
/* 「正在写」：AI 那一步的正文尾巴。 ★ 不用等宽字体 —— 它是一段文章，不是代码。 */
.ailive{margin:10px 0 2px;background:var(--tint);border-left:3px solid var(--accent);
        border-radius:8px;padding:10px 13px;font-size:13px;line-height:1.75;color:var(--fg);
        white-space:pre-wrap;word-break:break-word}
.ailive[hidden]{display:none}
.aifigs:empty{display:none}
.aifigs figure{margin:0;background:var(--panel);border:1px solid var(--line);
               border-radius:10px;padding:8px;width:calc(50% - 5px);min-width:220px}
.aifigs img{display:block;width:100%;height:auto;border-radius:6px}
.aifigs figcaption{margin-top:5px;font-size:12px;color:var(--ink);text-align:center;
                   white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
/* 图区提示：还在按节拍往外放时露一行字（点一下可立刻铺完） */
.aifighint{font-size:11px;color:var(--mut);margin:4px 0 0}
.aifighint[hidden]{display:none}
/* 每步真实耗时 —— "0.2 秒"这种小数字本身就是"它有多快"的证据 */
.aimod em{font-style:normal;font-size:10px;color:var(--mut);margin-top:1px}
.airunspent{font-size:12px;color:var(--mut);margin-left:10px;font-variant-numeric:tabular-nums}
.aimod.done em{color:var(--ok)}
/* 完成时短促确认一下；当前那一步缓慢呼吸（reduced-motion 下都不做） */
@keyframes aipop{0%{transform:scale(.72)}60%{transform:scale(1.12)}100%{transform:scale(1)}}
@keyframes aibreathe{0%,100%{box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 18%,transparent)}50%{box-shadow:0 0 0 8px color-mix(in srgb,var(--accent) 10%,transparent)}}
.aimod.done i{animation:aipop .45s ease-out}
.aimod.on i{animation:aibreathe 1.8s ease-in-out infinite}
@media (prefers-reduced-motion:reduce){.aimod.done i,.aimod.on i{animation:none}}
/* 只在用户**没有**勾"减少动态效果"时做淡入（勾了就直接摆上，不做动画）。 */
@media (prefers-reduced-motion:no-preference){
  .aifigs figure{animation:aifigIn .3s ease both}
}
@keyframes aifigIn{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
/* 完成后浮出的两个入口 */
.ailink{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.ailink:empty{display:none}
.ailink .btn{border:1px solid #0a62c7;border-radius:9px;padding:8px 15px;font-size:13px;
             font-weight:600;text-decoration:none;color:#fff;
             background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
             box-shadow:var(--glow-brand),inset 0 1px 0 rgba(255,255,255,.35)}
.ailink .btn.ghost{background:transparent;color:var(--accent);border:1px solid var(--accent)}
/* ★ 失败/取消要"大声"：一条红边横幅，不静默当成功 */
.aierr{margin-top:12px;padding:9px 12px;border-radius:10px;font-size:13px;
       color:var(--bad);background:rgba(180,35,24,.07);border:1px solid var(--bad)}
/* 「已等待模型」停滞提示：进程还在、日志却很久没更新（多半排在别人的模型请求后面）。
   ★ 单独一块，**不写进 #ainow** —— 那句是"当前阶段"，两者共用一个位置会互相盖掉。 */
.aistall{margin-top:12px;padding:9px 12px;border-radius:10px;font-size:13px;
         line-height:1.7;color:var(--warn);
         background:rgba(154,103,0,.08);border:1px solid var(--warn)}
.aistall[hidden]{display:none}
/* 「回到最新」浮标：默认不显示，用户往上翻时才浮出来 */
.aijump{position:fixed;right:24px;bottom:24px;z-index:30;display:none;
        border:1px solid var(--line);background:var(--panel);color:var(--accent);
        border-radius:999px;padding:8px 14px;font:inherit;font-size:12px;
        box-shadow:0 6px 18px rgba(11,45,69,.18);cursor:pointer}
.aijump:hover{filter:brightness(1.06)}
@media (prefers-reduced-motion:reduce){.pbar > i{transition:none}}
/* 深色下本页专属覆盖（整页底色在外壳 ④） */
@media (prefers-color-scheme:dark){
  .aimod i{color:var(--on-brand);border-color:var(--bg)}
  .aimod.on i{box-shadow:0 0 0 5px color-mix(in srgb,var(--accent) 16%,transparent),0 4px 10px -4px rgba(0,0,0,.6)}
  .ailn + .ailn{border-top-color:var(--line)}
  .ailink .btn{color:var(--on-brand);border-color:#5aa9ff;
    background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
    box-shadow:0 8px 18px -10px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
  .ailink .btn.ghost{color:var(--accent);background:transparent;border-color:var(--accent)}
  .aijump{box-shadow:0 6px 18px rgba(0,0,0,.55)}
  .aierr{background:rgba(248,81,73,.10)}
  .aistall{background:rgba(210,153,34,.12)}
  .aimet{box-shadow:0 1px 2px rgba(0,0,0,.4)}
  .aimett th{color:#9aa7b6}
  .aifigs img{background:var(--bg)}
}
"""

# 数据页 / 专属样式。
# ★ 这是"老页面套新外壳"：console.CSS 整份是**整页**样式（含 body / 页头 / 页脚 / 水印），
#   套进 ui_ai.shell 后不能整份搬 —— 整页底色/页头/页脚/水印都由外壳 ④ 管。
#   这里只补数据页正文真正用到的那几类（横幅 / 状态卡 / 表格 / 按钮 / 小字），
#   类名与老页面保持一致，于是正文可以**逐字保留**。
# ★ 不含 .log / .pbar 等旧报告卡片的东西 —— 那卡片已移除，全站不许再出现黑底。
DATA_CSS = """
/* ---- 数据页 / ---- */
.sub{color:var(--mut);font-size:13px;margin:0 0 4px}
h2{font-size:16px;margin:34px 0 12px;padding-left:11px;color:var(--ink);
   border-left:4px solid var(--accent);line-height:1.3}
.banner{background:linear-gradient(180deg,rgba(255,255,255,.8),rgba(238,246,253,.85));
        border:1px solid color-mix(in srgb,var(--line) 75%,transparent);
        border-radius:10px;padding:10px 14px;font-size:13px;color:var(--mut);
        margin-bottom:18px;box-shadow:inset 0 1px 0 #fff}
.cards{display:flex;flex-wrap:wrap;gap:12px}
.card{flex:1 1 150px;background:linear-gradient(180deg,#fff,#fbfdff);border:1px solid var(--line);
      border-radius:12px;padding:14px 16px;
      box-shadow:0 1px 2px rgba(11,58,105,.05),0 18px 40px -34px rgba(11,58,105,.5),
        inset 0 1px 0 #fff}
.card .k{font-size:12px;color:var(--mut);letter-spacing:.04em}
.card .v{font-size:26px;font-weight:600;margin-top:4px}
.ok{color:var(--ok)} .warn{color:var(--warn)} .bad{color:var(--bad)}
/* ★ 表格样式与 REPORTS_CSS 里那份**故意重复**：每页样式自足、互不依赖，
   别抽公共常量（抽了就又变成"改一处漏一处"）。 */
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line)}
th{font-size:12px;color:var(--mut);font-weight:600;letter-spacing:.04em;
   background:linear-gradient(180deg,#f4f9fe,#eaf3fb)}
tbody tr:hover td{background:var(--tint)}
code{background:var(--surface-3);padding:2px 6px;border-radius:5px;font-size:13px}
button{font:inherit;padding:9px 16px;border-radius:8px;cursor:pointer;
       border:1px solid #0a62c7;color:#fff;
       background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
       box-shadow:var(--glow-brand),inset 0 1px 0 rgba(255,255,255,.35)}
button:hover:not(:disabled){filter:brightness(1.08)}
button:disabled{opacity:.45;cursor:default}
.muted{color:var(--mut);font-size:13px}
/* 深色下 --accent 是**浅**蓝，白字压上去看不清 —— 换成深色字 */
@media (prefers-color-scheme:dark){
  button{color:var(--on-brand);border-color:#5aa9ff;
    background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
    box-shadow:0 8px 18px -10px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
}
"""

# 数据集详情页 /dataset 专属样式。
# ★ 同样是"老页面套新外壳"（见上面 DATA_CSS 那段说明）：console.CSS 整份是**整页**样式，
#   不能整份搬（整页底色/页头/页脚/水印都由外壳 ④ 管）。
#   这里补的是 render_dataset() 正文**实际用到**的那几类 —— 逐条对着正文里的 class 清单
#   点过一遍：.sub / .muted / .banner（含 .warn）/ table(th,td) / code / h1 / h2 /
#   a.btn（含 .ghost）。正文**没用到**的一律不搬（.cards/.card/.k/.v/.panel/pre/button…）：
#   搬过来就是死代码，下次改样式还得先猜它是给谁用的。类名与老页面保持一致，
#   于是正文可以逐字保留（只改了页头那两行，见 console.render_dataset 的注释）。
DETAIL_CSS = """
/* ---- 数据集详情页 /dataset ---- */
h1{font-size:26px;margin:0 0 2px;color:var(--ink)}
h2{font-size:16px;margin:34px 0 12px;padding-left:11px;color:var(--ink);
   border-left:4px solid var(--accent);line-height:1.3}
.sub{color:var(--mut);font-size:13px;margin:0 0 4px}
.muted{color:var(--mut);font-size:13px}
.banner{background:linear-gradient(180deg,rgba(255,255,255,.8),rgba(238,246,253,.85));
        border:1px solid color-mix(in srgb,var(--line) 75%,transparent);
        border-radius:10px;padding:10px 14px;font-size:13px;color:var(--mut);
        margin-bottom:18px;box-shadow:inset 0 1px 0 #fff}
/* 数据口径警告 —— 要比普通 banner 显眼，因为它标的是"这个数字别直接用"。
   文字用正常前景色（黄色正文对比度不够），靠左边框和底色提示。 */
.banner.warn{background:color-mix(in srgb, var(--warn) 12%, transparent);
             border-left:4px solid var(--warn);color:var(--fg);line-height:1.75}
.banner.warn b{color:var(--warn)}
/* ★ 表格/按钮样式与 DATA_CSS / REPORTS_CSS 里那份**故意重复**：每页样式自足、互不依赖，
   别抽公共常量（抽了就又变成"改一处漏一处"）。 */
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line)}
th{font-size:12px;color:var(--mut);font-weight:600;letter-spacing:.04em;
   background:linear-gradient(180deg,#f4f9fe,#eaf3fb)}
tbody tr:hover td{background:var(--tint)}
code{background:var(--surface-3);padding:2px 6px;border-radius:5px;font-size:13px}
a.btn{display:inline-block;padding:9px 16px;margin:0 10px 8px 0;border-radius:8px;
      border:1px solid #0a62c7;color:#fff;text-decoration:none;font-size:14px;
      background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
      box-shadow:var(--glow-brand),inset 0 1px 0 rgba(255,255,255,.35)}
a.btn:hover{text-decoration:none;filter:brightness(1.08)}
a.btn.ghost{background:transparent;color:var(--accent)}
/* 深色下 --accent 是**浅**蓝，白字压上去看不清 —— 换成深色字 */
@media (prefers-color-scheme:dark){
  a.btn{color:var(--on-brand);border-color:#5aa9ff;
    background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
    box-shadow:0 8px 18px -10px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
  a.btn.ghost{color:var(--accent);background:transparent;border-color:var(--accent)}
}

/* ---- 数据集详情页 · 图表交互（2026-10-20 从 console 内联搬入） ---- */
.chart-panel {background:linear-gradient(180deg,#fff,#fbfdff);border:1px solid var(--line);
  border-radius:12px;padding:18px;margin-top:12px;min-width:0;
  box-shadow:0 1px 2px rgba(11,58,105,.05),0 18px 40px -34px rgba(11,58,105,.45),
    inset 0 1px 0 #fff}
.chart-toolbar {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:6px 0 14px}
.chart-toolbar button {font-size:13px;padding:7px 12px;background:var(--panel);color:var(--fg);border-color:var(--line)}
.chart-toolbar button:focus-visible {outline:3px solid var(--accent);outline-offset:3px}
.chart-toolbar button[aria-pressed="true"] {border-color:var(--accent);background:var(--tint)}
.chart-toolbar button[data-series][aria-pressed="false"] {opacity:.55;text-decoration:line-through}
.chart-dot {display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
.chart-title {display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.chart-title strong {font-size:14px}
.chart-canvas {height:390px;width:100%;min-width:0;overflow:hidden}
#ch-dcir {height:280px}
.chart-empty {padding:32px;text-align:center;border:1px dashed var(--line);border-radius:8px;color:var(--mut)}
@media(max-width:600px) {.chart-panel {padding:10px 4px} .chart-canvas {height:350px} .chart-title,.chart-toolbar {padding-left:8px;padding-right:8px}}
.dataset-table-scroll {overflow-x:auto;max-width:100%} .dataset-table-scroll table {min-width:680px}
"""

# 数据分析工作台 /neware/analysis 专属样式（2026-10-29 从预览页正式化）。
# ★ 这一页**套平台外壳**（208px 侧栏），所以控制面板只有 280px —— 不搬预览版那条
#   306px 独立 rail，否则页面里会有两条侧栏（正式化待办里明确否掉的做法）。
# ★ 所有选择器都挂在 `.analysis-page` 下：本段拼在外壳样式**之后**，写 body/全局规则
#   会连带改掉侧栏、页头和其它页（项目红线：样式只进 *_CSS，不写全局、不写内联 <style>）。
# ★ 颜色一律走外壳变量（--panel/--line/--fg/--mut/--accent/--tint），深色模式自动跟随；
#   半透明底色用 color-mix，避免写死一个浅色值在深色下变成一块白斑。
ANALYSIS_CSS = """
/* ---- 数据分析工作台 /neware/analysis ---- */
/* ★ 2026-10-29：平台已有 208px 导航侧栏，这里不再做第二条 280px 左栏；
   控制项收进页内顶部 .an-toolbar，整页单列、图表占满宽度。
   ★ 2026-12-11：字号/间距/圆角按平台 8 级字、4pt、5 档圆角收敛。 */
.analysis-page{display:block}
/* 控制条用两列网格：左边「数据集」在上、「曲线」在下；右边「显示范围」跨两行。
   这样不会在选择框下方留一大块空白（2026-12-11 截图发现）。 */
.analysis-page .an-toolbar{background:linear-gradient(180deg,#fff,#fafdff);
  border:1px solid var(--line);border-radius:var(--r);padding:var(--sp-4);
  margin:0 0 var(--sp-4);display:grid;
  grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);
  gap:var(--sp-3) var(--sp-6);align-items:start;box-shadow:var(--shadow-1)}
.analysis-page .an-tool{display:flex;flex-direction:column;gap:var(--sp-2);min-width:0}
.analysis-page .an-tool-select{grid-column:1;grid-row:1}
.analysis-page .an-tool-range{grid-column:2;grid-row:1 / span 2}
.analysis-page .an-tool-curves{grid-column:1;grid-row:2}
.analysis-page .an-tool-meta{grid-column:1 / -1;grid-row:3;display:flex;flex-wrap:wrap;
  align-items:baseline;gap:var(--sp-2) var(--sp-4);border-top:1px solid var(--line);
  padding-top:var(--sp-3);margin-top:var(--sp-1)}
.analysis-page .an-form{display:flex;flex-wrap:wrap;gap:var(--sp-3);align-items:flex-end}
.analysis-page .an-field{flex:1 1 150px;display:flex;flex-direction:column;gap:var(--sp-1)}
.analysis-page .an-field label{display:flex;justify-content:space-between;align-items:center;
  color:var(--mut);font-size:var(--fs-label)}
.analysis-page .an-field label span{color:var(--mut);font-weight:400;opacity:.8}
.analysis-page .an-field select{width:100%;height:36px;padding:0 var(--sp-3);
  border:1px solid var(--line-2);border-radius:var(--r-sm);background:var(--panel);
  color:var(--fg);font:var(--fs-ui)/var(--lh-ui) var(--sans);outline:none;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.9);
  transition:border-color var(--dur-1),box-shadow var(--dur-1)}
.analysis-page .an-field select:focus{border-color:var(--accent);
  box-shadow:0 0 0 3px color-mix(in srgb, var(--accent) 14%, transparent),
    inset 0 1px 0 rgba(255,255,255,.9)}
.analysis-page .an-field select:disabled{opacity:.55;cursor:not-allowed}
.analysis-page .an-ghost{border:1px solid var(--line-2);background:var(--panel);
  color:var(--mut);border-radius:var(--r-sm);padding:8px var(--sp-3);
  font:var(--fs-sm)/var(--lh-ui) var(--sans);cursor:pointer;align-self:flex-end;
  transition:border-color var(--dur-1),color var(--dur-1),background var(--dur-1)}
.analysis-page .an-ghost:hover{border-color:var(--accent);color:var(--accent);
  background:var(--tint)}
.analysis-page .an-curve-grid{display:flex;flex-wrap:wrap;gap:var(--sp-2) var(--sp-5);
  align-items:center}
.analysis-page .an-group{display:flex;flex-direction:column;gap:var(--sp-2)}
.analysis-page .an-group-title{font-size:var(--fs-micro);letter-spacing:.12em;
  text-transform:uppercase;color:var(--mut);font-weight:650}
.analysis-page .an-seg{display:grid;grid-template-columns:1fr 1fr;gap:var(--sp-2)}
.analysis-page .an-seg button{border:1px solid var(--line-2);background:var(--panel);
  color:var(--mut);border-radius:var(--r-sm);padding:8px 6px;
  font:var(--fs-sm)/var(--lh-ui) var(--sans);cursor:pointer;
  transition:border-color var(--dur-1),color var(--dur-1),background var(--dur-1)}
.analysis-page .an-seg button:hover{border-color:var(--accent);color:var(--fg)}
.analysis-page .an-seg button.on{background:var(--tint);border-color:var(--accent);
  color:var(--accent);font-weight:600;
  box-shadow:inset 2px 0 0 var(--lake),0 2px 6px -4px rgba(11,111,216,.4)}
.analysis-page .an-custom{display:flex;align-items:center;gap:var(--sp-2)}
.analysis-page .an-custom[hidden]{display:none}
.analysis-page .an-custom input{width:0;flex:1;min-width:0;height:32px;
  border:1px solid var(--line-2);border-radius:var(--r-sm);padding:0 var(--sp-2);
  font:var(--fs-sm)/var(--lh-ui) var(--sans);background:var(--panel);color:var(--fg)}
.analysis-page .an-custom input:focus{outline:none;border-color:var(--accent);
  box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 14%,transparent)}
.analysis-page .an-custom button{border:0;border-radius:var(--r-sm);background:var(--tint);
  color:var(--accent);padding:8px var(--sp-3);
  font:var(--fs-sm)/var(--lh-ui) var(--sans);font-weight:600;cursor:pointer}
.analysis-page .an-range-note{color:var(--mut);font-size:var(--fs-label);min-height:1.2em}
.analysis-page .an-check{display:flex;align-items:center;gap:var(--sp-2);color:var(--fg);
  font-size:var(--fs-ui);cursor:pointer}
.analysis-page .an-check input{width:16px;height:16px;accent-color:var(--accent)}
.analysis-page .an-check-off{opacity:.55;cursor:default}
.analysis-page .an-note-muted{color:var(--mut);font-size:var(--fs-label);
  padding-left:var(--sp-6)}
.analysis-page .an-tool-meta .an-meta-title{font-size:var(--fs-label);font-weight:650;
  color:var(--mut)}
.analysis-page .an-tool-meta dl{display:flex;flex-wrap:wrap;align-items:baseline;
  gap:var(--sp-1) var(--sp-4);margin:0}
.analysis-page .an-tool-meta dt{color:var(--mut);font-size:var(--fs-label)}
.analysis-page .an-tool-meta dd{margin:0;color:var(--fg);font-size:var(--fs-sm);
  overflow-wrap:anywhere}
.analysis-page .an-main{min-width:0}
/* 定调：分析页页头也加同一条细线（与 .page-head 一致） */
.analysis-page .an-head{padding:2px 2px var(--sp-4);margin-bottom:var(--sp-4);
  border-bottom:1px solid color-mix(in srgb,var(--line) 70%,transparent)}
.analysis-page .an-head-row{display:flex;justify-content:space-between;align-items:flex-end;
  gap:var(--sp-4);flex-wrap:wrap}
.analysis-page .an-head h1{margin:0;font-size:var(--fs-h1);line-height:var(--lh-tight);
  color:var(--ink);letter-spacing:var(--ls-tight);font-weight:650}
.analysis-page .an-sub{margin:var(--sp-2) 0 0;color:var(--mut);font-size:var(--fs-sm)}
.analysis-page .an-head-side{display:flex;align-items:center;gap:var(--sp-3);flex-wrap:wrap}
.analysis-page .an-link{font-size:var(--fs-sm);text-decoration:none}
.analysis-page .an-link:hover{text-decoration:underline}
.analysis-page .an-chip{display:inline-flex;align-items:center;border-radius:var(--r-pill);
  font-size:var(--fs-label);line-height:1;padding:6px var(--sp-2);
  border:1px solid var(--line);color:var(--mut);background:var(--panel);
  white-space:nowrap}
.analysis-page .an-chip.running{background:color-mix(in srgb, var(--ok) 14%, transparent);
  color:var(--ok);border-color:color-mix(in srgb, var(--ok) 35%, transparent)}
.analysis-page .an-chip.ended{background:var(--tint);color:var(--fg);
  border-color:var(--line)}
.analysis-page .an-chip.unknown{background:color-mix(in srgb, var(--warn) 14%, transparent);
  color:var(--warn);border-color:color-mix(in srgb, var(--warn) 35%, transparent)}
.analysis-page .an-notice{display:flex;flex-wrap:wrap;gap:var(--sp-2) var(--sp-4);
  border-left:3px solid var(--accent);background:var(--tint);color:var(--fg);
  border-radius:0 var(--r-sm) var(--r-sm) 0;padding:var(--sp-3);
  font-size:var(--fs-sm);margin:0 0 var(--sp-4)}
.analysis-page .an-notice span::before{content:"·";margin-right:var(--sp-2);
  color:var(--accent)}
.analysis-page .an-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));
  gap:var(--sp-3);margin-bottom:var(--sp-5)}
.analysis-page .an-kpi{background:linear-gradient(180deg,#fff,#fbfdff);
  border:1px solid var(--line);border-radius:var(--r);padding:var(--sp-3) var(--sp-4);
  min-width:0;box-shadow:var(--shadow-1)}
.analysis-page .an-kpi-k{font-size:var(--fs-label);color:var(--mut)}
.analysis-page .an-kpi-v{font-size:var(--fs-display);font-weight:700;
  letter-spacing:var(--ls-tight);margin-top:var(--sp-1);color:var(--ink);
  line-height:var(--lh-title)}
.analysis-page .an-kpi-v span{font-size:var(--fs-sm);font-weight:600;color:var(--mut);
  margin-left:var(--sp-1)}
.analysis-page .an-kpi-s{font-size:var(--fs-label);color:var(--mut);
  margin-top:var(--sp-1);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.analysis-page .an-kpi-ret .an-kpi-v{color:var(--accent)}
.analysis-page .an-kpi-ce .an-kpi-v{color:var(--ok)}
.analysis-page .an-kpi-dcir .an-kpi-v{color:var(--warn)}
.analysis-page .an-card{background:linear-gradient(180deg,#fff,#fbfdff);
  border:1px solid var(--line);border-radius:var(--r);
  padding:var(--sp-4) var(--sp-5) var(--sp-4);margin-bottom:var(--sp-4);
  box-shadow:var(--shadow-1)}
.analysis-page .an-card-head{display:flex;justify-content:space-between;
  align-items:flex-start;gap:var(--sp-3);flex-wrap:wrap}
.analysis-page .an-card-head h2{margin:0;padding:0;border:0;font-size:var(--fs-title);
  line-height:var(--lh-title);color:var(--ink);letter-spacing:var(--ls-tight)}
.analysis-page .an-card-head p{margin:var(--sp-1) 0 0;color:var(--mut);
  font-size:var(--fs-sm)}
.analysis-page .an-tools{display:flex;align-items:center;gap:var(--sp-2);flex-wrap:wrap;
  justify-content:flex-end}
.analysis-page .an-badge{display:inline-flex;align-items:center;border-radius:var(--r-pill);
  background:var(--tint);color:var(--mut);border:1px solid var(--line);
  font-size:var(--fs-label);line-height:1;padding:6px var(--sp-2);white-space:nowrap}
.analysis-page .an-badge-alt{color:var(--brand-2,var(--accent))}
.analysis-page .an-mini{border:1px solid var(--line-2);background:var(--panel);
  color:var(--mut);border-radius:var(--r-sm);
  font:var(--fs-label)/var(--lh-ui) var(--sans);padding:6px var(--sp-2);cursor:pointer;
  transition:border-color var(--dur-1),color var(--dur-1)}
.analysis-page .an-mini:hover{border-color:var(--accent);color:var(--accent)}
.analysis-page .an-card-note{margin:var(--sp-3) 0 0;color:var(--warn);
  font-size:var(--fs-sm)}
.analysis-page .an-canvas{height:300px;width:100%;min-width:0}
.analysis-page .an-empty{height:200px;display:grid;place-items:center;color:var(--mut);
  border:1px dashed var(--line);border-radius:var(--r-sm);background:var(--tint);
  font-size:var(--fs-sm);margin-top:var(--sp-3);text-align:center;padding:var(--sp-3)}
.analysis-page .an-empty[hidden]{display:none}
.analysis-page .an-foot{color:var(--mut);font-size:var(--fs-label);
  padding:var(--sp-2) 2px 0}
.analysis-page .an-empty-box{grid-column:1 / -1;background:linear-gradient(180deg,#fff,#fbfdff);
  border:1px solid var(--line);border-radius:var(--r-lg);padding:var(--sp-7) var(--sp-7);
  max-width:520px;margin:var(--sp-6) auto;text-align:center;box-shadow:var(--shadow-2)}
.analysis-page .an-empty-box h1{font-size:var(--fs-display);margin:0 0 var(--sp-2);
  color:var(--ink);line-height:var(--lh-title)}
.analysis-page .an-empty-box p{color:var(--mut);font-size:var(--fs-ui);
  margin:var(--sp-2) 0}
.analysis-page .an-btn{display:inline-block;padding:10px var(--sp-4);
  border-radius:var(--r-sm);border:1px solid #0a62c7;color:#fff;text-decoration:none;
  font-size:var(--fs-ui);font-weight:600;
  background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
  box-shadow:var(--glow-brand),inset 0 1px 0 rgba(255,255,255,.35)}
.analysis-page .an-btn:hover{text-decoration:none;filter:brightness(1.06)}
@media (prefers-color-scheme:dark){
  .analysis-page .an-btn{color:var(--on-brand);border-color:#5aa9ff;
    background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
    box-shadow:0 8px 18px -10px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
}
@media(max-width:1000px){
  /* 控制条自然换行：选择/范围/曲线/来源各占一整行 */
  .analysis-page .an-toolbar{grid-template-columns:1fr}
  .analysis-page .an-tool-select,.analysis-page .an-tool-range,
  .analysis-page .an-tool-curves,.analysis-page .an-tool-meta{
    grid-column:1;grid-row:auto}
  .analysis-page .an-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media(max-width:620px){
  .analysis-page .an-kpis{grid-template-columns:1fr}
  .analysis-page .an-card{padding:var(--sp-4) var(--sp-3)}
  .analysis-page .an-canvas{height:260px}
  .analysis-page .an-head-row{align-items:flex-start;flex-direction:column}
}
"""

# 报告页 /reports 专属样式：一张产物表 + 两个文字入口。
REPORTS_CSS = """
/* ---- 报告页 /reports ---- */
.airunsum{margin:6px 0 0;color:var(--mut);font-size:13px}
/* ★ 表格样式与 DATA_CSS 里那份**故意重复**：每页样式自足（见 DATA_CSS 的说明）。 */
table{width:100%;border-collapse:collapse;font-size:14px;margin-top:12px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line)}
th{font-size:12px;color:var(--mut);font-weight:600;letter-spacing:.04em;
   background:linear-gradient(180deg,#f4f9fe,#eaf3fb)}
tbody tr:hover td{background:var(--tint)}
td:last-child{white-space:nowrap}
.muted{color:var(--mut);font-size:13px}
h1{font-size:26px;margin:0 0 2px;color:var(--ink)}
"""

GRID_EMBED_CSS = """
/* 看板放进平台外壳后：去掉它自己的 max-width/padding，宽度由 .fammain 决定 */
.gridpage .shell{max-width:none;margin:0;padding:0 0 8px}
.gridpage header{padding-bottom:18px}
.gridpage h1{font-size:26px}
/* 与 mock-02 的 appbody 同宽（1200）：平台默认外层 .ail 1080 → 内容 1032，
   4 列只剩 177px，「容量保持率」会被挤成两行。8 卡列数仍交给页面自己的断点。 */
.ail{max-width:1248px}
.famwrap{max-width:1200px}

/* ---- 看板配色桥接（2026-12-11）：看板自己有套 slate 色，这里统一到平台令牌 ----
   ★ 只写在 .gridpage / .gridmenu / .gridmodal 下；选择器与看板原样式同级、拼在后面，
     不靠 !important。看板仍可独立打开，独立页没有这些变量时退回原色。 */
.gridpage{color:var(--fg)}
.gridpage header,.gridpage .group-head,.gridpage .ch-foot{border-color:var(--line)}
.gridpage .eyebrow{color:var(--brand)}
.gridpage h1,.gridpage h2,.gridpage .ch-name,.gridpage .stat strong,
.gridpage .metric b,.gridpage .group-title,.gridpage .group-sum b{color:var(--ink)}
.gridpage .sub,.gridpage .hint,.gridpage .stat span,.gridpage .ch-test,
.gridpage .metric > span,.gridpage .foot,.gridpage .ch-foot .muted,
.gridpage .group-sum,.gridpage .grid-mobile-note{color:var(--mut)}
.gridpage .refresh{border:1px solid #0a62c7;color:#fff;
  background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
  box-shadow:var(--glow-brand),inset 0 1px 0 rgba(255,255,255,.35)}
.gridpage .stat,.gridpage .channel{background:linear-gradient(180deg,#fff,#fbfdff);
  border-color:var(--line);
  box-shadow:0 1px 2px rgba(11,58,105,.05),0 18px 40px -34px rgba(11,58,105,.5),
    inset 0 1px 0 #fff}
.gridpage .stat:nth-child(2) strong{color:var(--ok)}
.gridpage .stat:nth-child(3) strong{color:var(--warn)}
.gridpage .stat:nth-child(4) strong{color:var(--bad)}
.gridpage .channel:focus-visible{outline:2px solid color-mix(in srgb,var(--brand) 55%,transparent);
  outline-offset:2px}
.gridpage .channel::before{background:var(--line-2)}
.gridpage .channel.sev-ok::before{background:var(--ok)}
.gridpage .channel.sev-warn::before{background:var(--warn)}
.gridpage .channel.sev-bad::before{background:var(--bad)}
.gridpage .channel.sev-off::before{background:var(--line-2)}
.gridpage .channel.off{background:var(--surface-2)}
.gridpage .ch-more{border-color:var(--line-2);background:var(--surface);color:var(--mut)}
.gridpage .ch-more:hover{border-color:var(--brand);color:var(--brand)}
.gridpage .metric{background:linear-gradient(180deg,var(--surface-2),var(--mist-100));
  border:1px solid color-mix(in srgb,var(--line) 60%,transparent)}
.gridpage .ch-ctl{color:var(--warn)}
.gridpage .ch-note{color:var(--bad)}
.gridpage .ch-alert.is-critical{background:var(--bad-tint);color:var(--bad);
  border:1px solid color-mix(in srgb,var(--bad) 30%,transparent)}
.gridpage .ch-alert.is-warn{background:var(--warn-tint);color:var(--warn);
  border:1px solid color-mix(in srgb,var(--warn) 30%,transparent)}
.gridpage .ch-foot a{color:var(--brand)}
.gridpage .group-toggle{border-color:var(--line-2);background:var(--surface);color:var(--mut)}
.gridpage .group-toggle:hover{border-color:var(--brand);color:var(--brand)}
.gridpage .grid-mobile-note{border-color:var(--line-2)}
.gridpage .banner-bad{background:var(--bad-tint);color:var(--bad);
  border:1px solid color-mix(in srgb,var(--bad) 30%,transparent)}
.gridpage .pill{border-color:var(--line);background:var(--surface-2);color:var(--mut)}
.gridpage .pill.run{background:var(--ok-tint);color:var(--ok);
  border-color:color-mix(in srgb,var(--ok) 30%,transparent)}
.gridpage .pill.warn{background:var(--warn-tint);color:var(--warn);
  border-color:color-mix(in srgb,var(--warn) 30%,transparent)}
.gridpage .pill.bad{background:var(--bad-tint);color:var(--bad);
  border-color:color-mix(in srgb,var(--bad) 30%,transparent)}
.gridpage .pill.mute{background:var(--surface-2);color:var(--mut);border-color:var(--line)}
/* 右键菜单 / 页内确认框：挂在 body 上，颜色在这里按平台的令牌改 */
.gridmenu{background:var(--surface);border-color:var(--glass-line);color:var(--fg);
  box-shadow:var(--shadow-lg)}
.gridmenu-head{border-color:var(--line)}
.gridmenu-head b{color:var(--ink)}
.gridmenu-meta,.gridmenu-label,.gridmenu-badge,.gridmenu-item svg,.gridmenu-arrow{color:var(--mut)}
.gridmenu-item{color:var(--fg)}
.gridmenu-item:hover,.gridmenu-item:focus-visible{background:var(--brand-tint)}
.gridmenu-item.is-danger,.gridmenu-item.is-danger svg{color:var(--bad)}
.gridmenu-badge{border-color:var(--line)}
.gridmenu-sep{background:var(--line)}
.gridmodal{color:var(--fg)}
.gridmodal-back{background:var(--scrim)}
.gridmodal-card{background:var(--surface);border-color:var(--glass-line);
  box-shadow:var(--shadow-lg)}
.gridmodal-card h2{color:var(--ink)}
.gridmodal-card p,.gridmodal-note{color:var(--mut)}
.gridmodal-risk{color:var(--bad);background:var(--bad-tint);
  border-color:color-mix(in srgb,var(--bad) 30%,transparent)}
.gridmodal-note{border-color:var(--line)}
.gridmodal-actions .btn-secondary{border-color:var(--line-2);background:var(--surface);color:var(--fg)}
.gridmodal-actions .btn-primary{border:1px solid #0a62c7;color:#fff;
  background:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
  box-shadow:var(--glow-brand),inset 0 1px 0 rgba(255,255,255,.35)}
.gridmodal-actions button:focus-visible{outline:2px solid var(--brand);outline-offset:1px}
/* 深色下少数白面换成深面（其余走变量自动跟随） */
@media (prefers-color-scheme:dark){
  .gridpage .stat,.gridpage .channel{background:linear-gradient(180deg,#132235,#0f1c2b);
    box-shadow:0 1px 2px rgba(0,0,0,.35),0 18px 40px -34px rgba(0,0,0,.9),
      inset 0 1px 0 rgba(255,255,255,.05)}
  .gridpage .ch-more{background:#152538;border-color:var(--line-2)}
  .gridpage .group-toggle{background:#152538;border-color:var(--line-2)}
  .gridpage .refresh,.gridmodal-actions .btn-primary{color:var(--on-brand);border-color:#5aa9ff;
    background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
    box-shadow:0 8px 18px -10px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.45)}
}
/* 舒适度：看板的卡片圆角/间距/字号对齐平台刻度（4pt、8 级字、5 档圆角） */
.gridpage .stats{gap:var(--sp-4);margin:var(--sp-6) 0}
.gridpage .stat{border-radius:var(--r);padding:var(--sp-4)}
.gridpage .stat strong{font-size:var(--fs-h1)}
.gridpage .stat span{font-size:var(--fs-sm)}
.gridpage .channel{border-radius:var(--r);padding:var(--sp-4) var(--sp-4) var(--sp-3)}
.gridpage .ch-name{font-size:var(--fs-title);line-height:var(--lh-title)}
.gridpage .ch-test{font-size:var(--fs-label)}
.gridpage .ch-metrics{gap:var(--sp-2);margin:var(--sp-3) 0}
.gridpage .metric{border-radius:var(--r-sm);padding:var(--sp-2)}
.gridpage .metric > span{font-size:var(--fs-label)}
.gridpage .metric b{font-size:var(--fs-body)}
.gridpage .ch-more{border-radius:var(--r-sm)}
.gridpage .ch-ctl,.gridpage .ch-note,.gridpage .ch-alert{font-size:var(--fs-label)}
.gridpage .ch-foot{padding-top:var(--sp-2);font-size:var(--fs-micro)}
.gridpage .group-head{gap:var(--sp-3);padding:var(--sp-3) 2px;
  margin-bottom:var(--sp-4)}
.gridpage .group-title{font-size:var(--fs-title)}
.gridpage .group-sum{font-size:var(--fs-sm)}
.gridpage .refresh{border-radius:var(--r-sm);padding:10px var(--sp-4);
  font-size:var(--fs-ui);font-weight:600}
.gridpage h2{font-size:var(--fs-title)}
.gridpage .pill{height:24px;padding:0 var(--sp-2);font-size:var(--fs-label)}
.gridpage .grid-mobile-note{font-size:var(--fs-sm)}
.gridpage .foot{font-size:var(--fs-sm)}
"""

FAMILY_CSS = """
/* ---- 家族外壳：顶部切换 + 左侧栏 ---- */
.famtabs{display:inline-flex;gap:4px;
         background:linear-gradient(180deg,rgba(255,255,255,.85),rgba(233,243,251,.85));
         border:1px solid var(--line);border-radius:999px;padding:3px;margin-left:8px;
         vertical-align:middle;box-shadow:inset 0 1px 0 #fff,0 1px 2px rgba(11,58,105,.05)}
.famtab{display:inline-block;padding:5px 16px;border-radius:999px;font-size:12px;
        color:var(--mut);text-decoration:none;border:1px solid transparent;line-height:1.6}
.famtab:hover{color:var(--accent);background:var(--tint)}
.famtab.on{background:linear-gradient(180deg,#2f8bef,#0b6fd8);color:#fff;
        border-color:#0a62c7;font-weight:600;
        box-shadow:0 4px 10px -6px rgba(11,111,216,.55),inset 0 1px 0 rgba(255,255,255,.3)}
@media (prefers-color-scheme:dark){
  .famtab.on{color:var(--on-brand);border-color:#5aa9ff;
    background:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%);
    box-shadow:0 4px 10px -6px rgba(90,169,255,.5),inset 0 1px 0 rgba(255,255,255,.4)}
}
.famwrap{display:grid;grid-template-columns:208px minmax(0,1fr);gap:20px;
         max-width:1100px;margin:10px auto 0;padding:0 24px 40px}
.famside{position:sticky;top:78px;align-self:start;
         background:linear-gradient(180deg,#fff,#fafdff);
         border:1px solid var(--line);border-radius:14px;padding:14px;
         box-shadow:0 1px 2px rgba(11,58,105,.05),0 20px 44px -38px rgba(11,58,105,.5),
           inset 0 1px 0 #fff}
.famname{font-size:13px;font-weight:700;color:var(--ink);letter-spacing:.06em;
         padding:2px 8px 10px;border-bottom:1px solid var(--line);margin-bottom:8px}
.famlink{display:block;padding:9px 10px;border-radius:9px;color:var(--fg);
         text-decoration:none;font-size:14px;margin-top:2px}
.famlink:hover{background:var(--tint);color:var(--brand-2,var(--accent))}
.famlink.on{background:var(--tint);color:var(--brand-2,var(--accent));font-weight:600;
         box-shadow:inset 2px 0 0 var(--lake)}
.fammain{min-width:0}
@media(max-width:720px){
  .famwrap{grid-template-columns:1fr;gap:10px;padding:0 12px 30px}
  .famside{position:static;display:flex;flex-wrap:wrap;gap:6px;padding:8px}
  .famname{display:none}
  .famlink{padding:7px 11px;margin:0}
  .famtabs{margin-left:2px} .famtab{padding:4px 10px}
}
"""

DH_CSS = """
/* ---- 东华数据集页表单/预检 ---- */
.dhform{display:grid;grid-template-columns:1fr 1fr;gap:10px 16px;max-width:860px;margin:8px 0 18px}
.dhform label{display:flex;flex-direction:column;gap:4px;font-size:12px;color:var(--mut)}
.dhform input,.dhform select{padding:8px 10px;border:1px solid var(--line);border-radius:8px;
                             background:var(--panel);color:var(--fg);font:inherit;font-size:13px}
.dhform .wide{grid-column:1 / -1}
@media(max-width:720px){.dhform{grid-template-columns:1fr}}
"""

DH_RPT_CSS = """
/* ---- 东华报告库 ---- */
.dhrep .btn.sm{padding:6px 10px;font-size:12px;margin:0 6px 0 0}
.dhrep .muted{font-size:11px}
"""

DH_WORK_CSS = """
/* ---- 东华运行台：嵌在平台外壳里的工作台 ---- */
.dhworkbar{display:flex;align-items:flex-end;gap:12px;flex-wrap:wrap;margin:6px 0 14px;
           padding:14px 16px;background:linear-gradient(180deg,#fff,#fafdff);
           border:1px solid var(--line);border-radius:14px;
           box-shadow:0 1px 2px rgba(11,58,105,.05),0 20px 44px -38px rgba(11,58,105,.5),
             inset 0 1px 0 #fff}
.dhworkbar label{display:flex;flex-direction:column;gap:5px;font-size:12px;color:var(--mut);
                 min-width:260px;flex:1}
.dhworkbar select{padding:9px 11px;border:1px solid var(--line);border-radius:9px;
                  background:var(--panel);color:var(--fg);font:inherit;font-size:13px}
.dhworkbar .grow{flex:1}
/* 这里是 <button>（表单提交），不是 <a>：a.btn 那套选择器套不到它，
   得单独给一份，外观与页面上其他 a.btn 一致（2026-10-26 用户要求） */
.dhworkbar .btn{margin:0;padding:9px 16px;border-radius:8px;border:1px solid #0a62c7;
                background:var(--accent);
                background-image:linear-gradient(180deg,#2f8bef 0%,#0b6fd8 52%,#0a60c2 100%);
                color:#fff;font:inherit;font-size:14px;font-weight:600;cursor:pointer;
                box-shadow:var(--glow-brand),inset 0 1px 0 rgba(255,255,255,.35)}
.dhworkbar .btn:hover{filter:brightness(1.08)}
@media (prefers-color-scheme:dark){
  .dhworkbar .btn{color:var(--on-brand);border-color:#5aa9ff;
    background-image:linear-gradient(180deg,#8cc8ff 0%,#5aa9ff 52%,#4a97ea 100%)}
}
.dhframe{display:block;width:100%;height:calc(100vh - 285px);min-height:620px;
         border:1px solid var(--line);border-radius:14px;background:#fff;
         box-shadow:0 18px 44px -34px rgba(11,58,105,.5),inset 0 1px 0 #fff}
@media(max-width:720px){.dhframe{height:74vh;min-height:520px}}
"""

DH_CHAT_CSS = """
/* ---- 东华智能问答（外观与平台首页一致；当前为本地展示回答） ---- */
.dhchat{max-width:760px;margin:18px auto 0;display:flex;flex-direction:column;gap:10px}
.dhmsg{max-width:86%;padding:10px 14px;border-radius:13px;font-size:13px;line-height:1.7;
       white-space:pre-wrap;word-break:break-word}
.dhmsg.bot{align-self:flex-start;background:var(--tint);color:var(--fg);
           border:1px solid var(--line);border-bottom-left-radius:4px}
.dhmsg.user{align-self:flex-end;color:#fff;border-bottom-right-radius:4px;
           background:linear-gradient(160deg,#2f8bef 0%,#0b6fd8 62%,#0a60c2 100%);
           box-shadow:0 8px 18px -12px rgba(11,111,216,.7),inset 0 1px 0 rgba(255,255,255,.28)}
@media (prefers-color-scheme:dark){
  .dhmsg.user{color:var(--on-brand);
    background:linear-gradient(160deg,#8cc8ff 0%,#5aa9ff 62%,#4a97ea 100%);
    box-shadow:0 8px 18px -12px rgba(90,169,255,.55),inset 0 1px 0 rgba(255,255,255,.4)}
}
.dhchips{display:flex;flex-wrap:wrap;gap:7px;justify-content:center;margin-top:12px}
.dhchips button{font:inherit;font-size:12px;color:var(--accent);background:var(--panel);
                border:1px solid var(--line);border-radius:999px;padding:6px 11px;cursor:pointer}
.dhchips button:hover{background:var(--tint);border-color:var(--accent)}
"""

