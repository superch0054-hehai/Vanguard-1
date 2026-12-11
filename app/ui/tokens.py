"""设计令牌：颜色、字体、圆角、阴影、深色变量。

只放变量和全局重置，组件样式在 assets/ui/app.css。
旧页面（HOME_CSS 等）仍使用 --panel/--accent/--tint 等兼容名，
这里统一映射到新令牌，迁移期间两套样式可以共存。

★ 2026-12-11 主题改版（晨雾蓝 60% / 亮钴蓝 30% / 湖泊黄 10%）：
   --bg / --surface-2 / --line 走雾蓝；--brand 走亮钴蓝（按钮/链接/选中）；
   --lake 走湖泊黄，只用于「新建/待确认/当前选中」这类小面积注意点。
   质感由三样东西组成：分层雾蓝渐变底 + 极低透明度噪点 + 蓝调阴影/顶部高光。
   旧的 --panel/--accent/--tint 兼容名保留，映射到新令牌。
"""

UI_VERSION = "2026-12-11.1"

TOKENS_CSS = r"""
:root{
  color-scheme:light;
  /* ---- 晨雾蓝（60%）：底、面、线 ---- */
  --bg:#e8f1f9; --surface:#ffffff; --surface-2:#f0f6fc; --surface-3:#e2eef8;
  --line:#d6e4f0; --line-2:#c1d7e8;
  --mist-50:#f7fbff; --mist-100:#eff6fc; --mist-200:#e3eef8; --mist-300:#d3e4f2;
  /* ---- 亮钴蓝（30%）：品牌、链接、主按钮、选中 ---- */
  --brand:#0b6fd8; --brand-2:#095fc0; --brand-3:#0a4e9e;
  --brand-soft:#2e8bef; --brand-tint:#e1effd;
  --ink:#0c3a63; --fg:#17324c; --mut:#52697c;
  /* ---- 湖泊黄（10%）：新建、待确认、当前选中这类注意点 ---- */
  --lake:#edc25a; --lake-2:#d9a93b; --lake-deep:#8a6210; --lake-tint:#fbf1d6;
  /* ---- 语义色（别拿品牌色顶替） ---- */
  --ok:#16804b; --warn:#9a6700; --bad:#b42318;
  --ok-tint:#e8f6ee; --warn-tint:#fdf4e0; --bad-tint:#fdecea;
  --s1:#0b6fd8; --s2:#4f8a75; --s3:#a7692d;
  --r:12px; --r-sm:7px; --r-lg:16px;
  --sans:ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei","PingFang SC",sans-serif;
  --mono:"Cascadia Mono","Consolas","SFMono-Regular",monospace;
  --on-brand:#ffffff; --scrim:rgba(8,32,58,.42);
  /* ---- 质感：蓝调阴影 + 顶部高光 + 品牌辉光 ---- */
  --shadow:0 18px 44px -24px rgba(11,58,105,.38),0 2px 6px rgba(11,58,105,.06);
  --shadow-sm:0 1px 2px rgba(11,58,105,.07),inset 0 1px 0 rgba(255,255,255,.95);
  --shadow-lg:0 30px 70px -34px rgba(8,45,86,.45),0 2px 8px rgba(8,45,86,.08);
  --glow-brand:0 8px 20px -10px rgba(11,111,216,.65);
  --glow-lake:0 8px 20px -12px rgba(217,169,59,.55);
  --glass:linear-gradient(180deg,rgba(255,255,255,.9),rgba(238,246,253,.82));
  --glass-line:rgba(193,215,232,.85);
  /* 极低透明度噪点：给大色块一点“纸面/雾面”的颗粒，不抢内容 */
  --grain:url("data:image/svg+xml;charset=utf-8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.8' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix type='saturate' values='0'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)' opacity='0.045'/%3E%3C/svg%3E");

  /* 旧页面兼容名 */
  --panel:var(--surface); --accent:var(--brand); --accent2:var(--brand-soft);
  --tint:var(--brand-tint);
}
@media (prefers-color-scheme:dark){
  :root{
    color-scheme:dark;
    --bg:#0b1622; --surface:#101d2b; --surface-2:#0d1a27; --surface-3:#16273a;
    --line:#1f3247; --line-2:#2b425c;
    --mist-50:#0e1b29; --mist-100:#101f2f; --mist-200:#14263a; --mist-300:#1a3048;
    --brand:#5aa9ff; --brand-2:#7cbcff; --brand-3:#9acbff;
    --brand-soft:#4a97ea; --brand-tint:#142c44;
    --ink:#e9f2fb; --fg:#d7e4f0; --mut:#8ba1b6;
    --lake:#e8c15a; --lake-2:#f0cd74; --lake-deep:#f2d487; --lake-tint:#2a2415;
    --ok:#43c07a; --warn:#d9a52b; --bad:#f97066;
    --ok-tint:#102a1c; --warn-tint:#2b2110; --bad-tint:#2c1513;
    --s1:#5aa9ff; --s2:#79b79d; --s3:#d19a58;
    --on-brand:#061626; --scrim:rgba(0,0,0,.6);
    --shadow:0 22px 50px -26px rgba(0,0,0,.75),0 2px 8px rgba(0,0,0,.35);
    --shadow-sm:0 1px 2px rgba(0,0,0,.4),inset 0 1px 0 rgba(255,255,255,.05);
    --shadow-lg:0 34px 80px -38px rgba(0,0,0,.85),0 2px 10px rgba(0,0,0,.4);
    --glow-brand:0 8px 22px -10px rgba(90,169,255,.45);
    --glow-lake:0 8px 20px -12px rgba(232,193,90,.35);
    --glass:linear-gradient(180deg,rgba(20,35,52,.92),rgba(13,26,39,.86));
    --glass-line:rgba(43,66,92,.9);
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
    radial-gradient(1100px 620px at 12% -8%,rgba(255,255,255,.95),rgba(255,255,255,0) 62%),
    radial-gradient(900px 540px at 88% 2%,rgba(176,213,244,.55),rgba(176,213,244,0) 60%),
    radial-gradient(1200px 820px at 50% 110%,rgba(255,255,255,.7),rgba(255,255,255,0) 64%),
    linear-gradient(180deg,#f4f9fe 0%,#e9f2fa 46%,#e3eef8 100%);
  background-repeat:repeat,no-repeat,no-repeat,no-repeat,no-repeat;
  background-size:160px 160px,auto,auto,auto,auto;
  font:15px/1.65 var(--sans);font-variant-numeric:tabular-nums}
@media (prefers-color-scheme:dark){
  body{background-image:
    var(--grain),
    radial-gradient(1000px 600px at 12% -10%,rgba(38,70,108,.55),rgba(38,70,108,0) 62%),
    radial-gradient(900px 520px at 88% 0%,rgba(22,48,78,.5),rgba(22,48,78,0) 60%),
    linear-gradient(180deg,#0d1a28 0%,#0b1622 55%,#0a1420 100%)}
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
[hidden]{display:none!important}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
:focus-visible{outline:2px solid color-mix(in srgb,var(--brand) 60%,transparent);
  outline-offset:2px;border-radius:var(--r-sm)}
@media (prefers-reduced-motion:reduce){
  *{animation:none!important;transition:none!important;scroll-behavior:auto!important}
}
"""
