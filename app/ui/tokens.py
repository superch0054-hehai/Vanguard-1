"""设计令牌：颜色、字体、圆角、阴影、深色变量。

只放变量和全局重置，组件样式在 assets/ui/app.css。
旧页面（HOME_CSS 等）仍使用 --panel/--accent/--tint 等兼容名，
这里统一映射到新令牌，迁移期间两套样式可以共存。
"""

UI_VERSION = "2026-11-19.1"

TOKENS_CSS = r"""
:root{
  --brand:#0d71ad; --brand-2:#0a5c8c; --brand-tint:#eaf5fb;
  --bg:#f5f8fa; --surface:#ffffff; --surface-2:#eef3f7;
  --line:#dce6ee; --line-2:#c6d4df;
  --ink:#0b2434; --fg:#1b2b37; --mut:#5d6f7d;
  --ok:#1a7f37; --warn:#8a5a00; --bad:#b42318;
  --ok-tint:#eaf6ed; --warn-tint:#fdf4e0; --bad-tint:#fdecea;
  --s1:#0d71ad; --s2:#4f8a75; --s3:#a7692d;
  --r:10px; --r-sm:6px; --r-lg:14px;
  --sans:ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei","PingFang SC",sans-serif;
  --mono:"Cascadia Mono","Consolas","SFMono-Regular",monospace;
  --on-brand:#ffffff; --scrim:rgba(11,36,52,.38);
  --shadow:0 10px 30px rgba(11,36,52,.12);

  /* 旧页面兼容名 */
  --panel:var(--surface); --accent:var(--brand); --accent2:#3aa8dd;
  --tint:var(--brand-tint);
}
@media (prefers-color-scheme:dark){
  :root{
    --bg:#0f151b; --surface:#151d25; --surface-2:#1b252f;
    --line:#26323d; --line-2:#334252;
    --ink:#eef4f8; --fg:#e6eef4; --mut:#9aa9b6;
    --brand:#6cb6e0; --brand-2:#8ccdf0; --brand-tint:#16242e;
    --ok:#3fb950; --warn:#d29922; --bad:#f85149;
    --ok-tint:#12281a; --warn-tint:#2b2110; --bad-tint:#2c1513;
    --s1:#6cb6e0; --s2:#79b79d; --s3:#d19a58;
    --on-brand:#0b1a24; --scrim:rgba(0,0,0,.55);
    --shadow:0 10px 30px rgba(0,0,0,.45);
  }
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--fg);
  font:15px/1.65 var(--sans);font-variant-numeric:tabular-nums}
button{font:inherit;color:inherit;background:none;border:0;padding:0;cursor:pointer}
a{color:var(--brand);text-decoration:none}
svg{display:block}
h1,h2,h3,p{margin-top:0}
[hidden]{display:none!important}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
:focus-visible{outline:2px solid color-mix(in srgb,var(--brand) 55%,transparent);
  outline-offset:2px;border-radius:var(--r-sm)}
@media (prefers-reduced-motion:reduce){
  *{animation:none!important;transition:none!important;scroll-behavior:auto!important}
}
"""
