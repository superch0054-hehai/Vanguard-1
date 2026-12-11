"""设计令牌：颜色、间距、字号、圆角、阴影、动效、深色变量。

只放变量和全局重置，组件样式在 assets/ui/app.css。
旧页面（HOME_CSS 等）仍使用 --panel/--accent/--tint 等兼容名，
这里统一映射到新令牌，迁移期间两套样式可以共存。

★ 2026-12-11 主题改版（晨雾蓝 60% / 亮钴蓝 30% / 湖泊黄 10%）。
★ 2026-12-11 舒适度收敛：
   - 间距只走 4pt 网格（4/8/12/16/20/24/32/40/48/64），页面里不再随手写 9/10/14/18；
   - 字号收敛为 8 级（10/11/12/13/14/16/20/26），单页只用其中 4–6 级；
   - 圆角收敛为 4/8/12/16/999 五档；
   - 阴影分 3 层（静止卡片 / 悬停与弹层 / 对话框），由弱到强；
   - 动效统一 120/180/260ms 与同一条缓动曲线，减少“每处各弹各的”。
   旧令牌名（--shadow / --shadow-sm / --shadow-lg / --r / --r-sm / --r-lg）保留为别名。
"""

UI_VERSION = "2026-12-11.2"

TOKENS_CSS = r"""
:root{
  color-scheme:light;

  /* ================= 颜色 ================= */
  /* 晨雾蓝（60%）：底、面、线 */
  --mist-50:#f7fbff; --mist-100:#eff6fc; --mist-200:#e3eef8; --mist-300:#d3e4f2;
  --mist-400:#bdd6ea; --mist-500:#a8c6de;
  --bg:#e0ecf7; --surface:#ffffff; --surface-2:#f0f6fc; --surface-3:#e2eef8;
  --line:#d6e4f0; --line-2:#c1d7e8;
  /* 亮钴蓝（30%）：品牌、链接、主按钮、选中 */
  --cobalt-50:#f0f7ff; --cobalt-100:#e1effd; --cobalt-200:#c6dffb; --cobalt-300:#9cc9f8;
  --cobalt-400:#5aa9ff; --cobalt-500:#0b6fd8; --cobalt-600:#095fc0; --cobalt-700:#0a4e9e;
  --cobalt-800:#0b3c6e; --cobalt-900:#0c2f55;
  --brand:var(--cobalt-500); --brand-2:var(--cobalt-600); --brand-3:var(--cobalt-700);
  --brand-soft:#2e8bef; --brand-tint:var(--cobalt-100);
  --ink:#0c3a63; --fg:#17324c; --mut:#52697c;
  /* 湖泊黄（10%）：新建、待确认、当前选中这类注意点 */
  --lake-50:#fffcf2; --lake-100:#fbf1d6; --lake-200:#f5e0a8; --lake-300:#edc25a;
  --lake-400:#d9a93b; --lake-500:#b8862a; --lake-600:#8a6210;
  --lake:var(--lake-300); --lake-2:var(--lake-400); --lake-deep:var(--lake-600);
  --lake-tint:var(--lake-100);
  /* 语义色（别拿品牌色顶替） */
  --ok:#16804b; --warn:#9a6700; --bad:#b42318;
  --ok-tint:#e8f6ee; --warn-tint:#fdf4e0; --bad-tint:#fdecea;
  --s1:var(--brand); --s2:#4f8a75; --s3:#a7692d;
  --on-brand:#ffffff; --scrim:rgba(8,32,58,.42);

  /* ================= 间距（4pt 网格） ================= */
  --sp-1:4px; --sp-2:8px; --sp-3:12px; --sp-4:16px; --sp-5:20px;
  --sp-6:24px; --sp-7:32px; --sp-8:40px; --sp-9:48px; --sp-10:64px;

  /* ================= 字号（8 级） ================= */
  --fs-micro:10px;   /* 计数、kbd、角标 */
  --fs-label:11px;   /* 字段名、表头、辅助说明 */
  --fs-sm:12px;      /* 表格、次要 UI、紧凑按钮 */
  --fs-ui:13px;      /* 按钮、导航、输入框 */
  --fs-body:14px;    /* 正文、对话 */
  --fs-title:16px;   /* 卡片标题、区块标题 */
  --fs-display:20px; /* KPI 数值、首页大标题 */
  --fs-h1:26px;      /* 页面主标题 */

  /* ================= 行高与字距 ================= */
  --lh-tight:1.15; --lh-title:1.35; --lh-ui:1.5; --lh-body:1.65;
  --ls-tight:-.02em;

  /* ================= 圆角（5 档） ================= */
  --r-xs:4px; --r-sm:8px; --r:12px; --r-lg:16px; --r-pill:999px;

  /* ================= 阴影（弱 → 强） ================= */
  --shadow-1:0 1px 2px rgba(11,58,105,.05),0 12px 32px -26px rgba(11,58,105,.45),
    inset 0 1px 0 rgba(255,255,255,.95);
  --shadow-2:0 2px 6px rgba(11,58,105,.06),0 22px 54px -30px rgba(11,58,105,.55),
    inset 0 1px 0 rgba(255,255,255,.95);
  --shadow-3:0 4px 12px rgba(8,45,86,.08),0 36px 88px -40px rgba(8,45,86,.5),
    inset 0 1px 0 rgba(255,255,255,.95);
  --glow-brand:0 8px 20px -10px rgba(11,111,216,.65);
  --glow-lake:0 8px 20px -12px rgba(217,169,59,.55);
  --glass:linear-gradient(180deg,rgba(255,255,255,.9),rgba(238,246,253,.82));
  --glass-line:rgba(193,215,232,.85);

  /* ================= 动效 ================= */
  --dur-1:120ms; --dur-2:180ms; --dur-3:260ms;
  --ease:cubic-bezier(.2,.8,.2,1);

  /* 极低透明度噪点：给大色块一点“纸面/雾面”的颗粒，不抢内容 */
  --grain:url("data:image/svg+xml;charset=utf-8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.8' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)' opacity='0.045'/%3E%3C/svg%3E");

  /* 旧令牌名兼容 */
  --shadow:var(--shadow-2); --shadow-sm:var(--shadow-1); --shadow-lg:var(--shadow-3);
  --panel:var(--surface); --accent:var(--brand); --accent2:var(--brand-soft);
  --tint:var(--brand-tint);
  --sans:ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei","PingFang SC",sans-serif;
  --mono:"Cascadia Mono","Consolas","SFMono-Regular",monospace;
}
@media (prefers-color-scheme:dark){
  :root{
    color-scheme:dark;
    /* 深色：底更暗、卡片更亮（靠明度差分层），边框压到低对比 */
    --bg:#0a1420; --surface:#132231; --surface-2:#0e1b29; --surface-3:#182a3d;
    --line:#1b2c3f; --line-2:#263c53;
    --mist-50:#0e1b29; --mist-100:#101f2f; --mist-200:#14263a; --mist-300:#1a3048;
    --mist-400:#213a55; --mist-500:#2a4665;
    --brand:var(--cobalt-400); --brand-2:#7cbcff; --brand-3:#9acbff;
    --brand-soft:#4a97ea; --brand-tint:#142c44;
    --ink:#e9f2fb; --fg:#d7e4f0; --mut:#8ba1b6;
    --lake:#e8c15a; --lake-2:#f0cd74; --lake-deep:#f2d487; --lake-tint:#2a2415;
    --ok:#43c07a; --warn:#d9a52b; --bad:#f97066;
    --ok-tint:#102a1c; --warn-tint:#2b2110; --bad-tint:#2c1513;
    --s1:var(--brand); --s2:#79b79d; --s3:#d19a58;
    --on-brand:#061626; --scrim:rgba(0,0,0,.62);
    --shadow-1:0 1px 2px rgba(0,0,0,.35),0 16px 36px -28px rgba(0,0,0,.8),
      inset 0 1px 0 rgba(255,255,255,.05);
    --shadow-2:0 2px 8px rgba(0,0,0,.4),0 26px 60px -32px rgba(0,0,0,.85),
      inset 0 1px 0 rgba(255,255,255,.05);
    --shadow-3:0 4px 14px rgba(0,0,0,.45),0 40px 96px -42px rgba(0,0,0,.9),
      inset 0 1px 0 rgba(255,255,255,.06);
    --glow-brand:0 8px 22px -10px rgba(90,169,255,.45);
    --glow-lake:0 8px 20px -12px rgba(232,193,90,.35);
    --glass:linear-gradient(180deg,rgba(20,35,52,.92),rgba(13,26,39,.86));
    --glass-line:rgba(43,66,92,.9);
    --shadow:var(--shadow-2); --shadow-sm:var(--shadow-1); --shadow-lg:var(--shadow-3);
    --panel:var(--surface); --accent:var(--brand); --accent2:var(--brand-soft);
    --tint:var(--brand-tint);
  }
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
/* 分层雾蓝底：左上高光 → 右上淡蓝 → 底部回光；最上面铺一层 4.5% 噪点。 */
body{margin:0;background-color:var(--bg);color:var(--fg);
  background-image:
    var(--grain),
    radial-gradient(1100px 620px at 12% -8%,rgba(255,255,255,.86),rgba(255,255,255,0) 62%),
    radial-gradient(900px 540px at 88% 2%,rgba(164,204,240,.62),rgba(164,204,240,0) 60%),
    radial-gradient(1200px 820px at 50% 110%,rgba(255,255,255,.58),rgba(255,255,255,0) 64%),
    linear-gradient(180deg,#eef7fd 0%,#e2eef9 46%,#d9e9f5 100%);
  background-repeat:repeat,no-repeat,no-repeat,no-repeat,no-repeat;
  background-size:160px 160px,auto,auto,auto,auto;
  font:var(--fs-body)/var(--lh-body) var(--sans);
  font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased;
  -webkit-tap-highlight-color:transparent}
@media (prefers-color-scheme:dark){
  body{background-image:
    var(--grain),
    radial-gradient(1000px 600px at 12% -10%,rgba(38,70,108,.55),rgba(38,70,108,0) 62%),
    radial-gradient(900px 520px at 88% 0%,rgba(22,48,78,.5),rgba(22,48,78,0) 60%),
    linear-gradient(180deg,#0b1725 0%,#0a1420 55%,#091320 100%)}
}
::selection{background:color-mix(in srgb,var(--brand) 20%,transparent);color:var(--ink)}
*{scrollbar-width:thin;scrollbar-color:var(--line-2) transparent}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-thumb{background:var(--line-2);border-radius:999px;
  border:3px solid transparent;background-clip:content-box}
::-webkit-scrollbar-thumb:hover{background:var(--mut);background-clip:content-box}
button{font:inherit;color:inherit;background:none;border:0;padding:0;cursor:pointer}
a{color:var(--brand-2);text-decoration:none}
svg{display:block}
h1,h2,h3,p{margin-top:0}
h1,h2,h3{text-wrap:balance}
p{text-wrap:pretty}
h1{line-height:var(--lh-tight);letter-spacing:var(--ls-tight)}
h2,h3{line-height:var(--lh-title)}
[hidden]{display:none!important}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
:focus-visible{outline:3px solid color-mix(in srgb,var(--brand) 55%,transparent);
  outline-offset:2px;border-radius:var(--r-sm)}
@media (prefers-reduced-motion:reduce){
  *{animation:none!important;transition:none!important;scroll-behavior:auto!important}
}
"""
