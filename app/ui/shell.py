"""平台旧外壳：依赖注入、页头/页脚/水印、侧栏（从 ui_ai.py 原样抽出）。

★ bind() 仍是模块级全局：console.py 直接调用 bind()（ui_ai.bind 是同一函数）；
  测试要临时解绑，直接改 ui.shell._C。
"""
from __future__ import annotations

import html
from pathlib import Path

from .css import FAMILY_CSS, SHELL_CSS



# ============================================================================
# ① 依赖注入：console 模块由 console.py 调 bind() 递进来（本模块绝不 import console）
# ============================================================================
_C = None            # console 模块对象，由 bind() 注入


def bind(mod) -> None:
    """由 console.py（或测试）调用，注入 console 模块。"""
    global _C
    _C = mod


def _c():
    if _C is None:
        raise RuntimeError("外壳未 bind()：应由 console.py 或测试先调用 ui.shell.bind(console)")
    return _C

BRAND = "河海电池智能分析平台"
SUB = "从测试数据到分析报告，一次点完"

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{css}</style></head>
<body><div class="wm" aria-hidden="true"></div>
<div class="ail">
{top}
<div class="aimain">{body}</div>
<footer><span>河海大学 · 电池实验室</span>
<span>{BRAND}</span></footer>
</div></body></html>
"""

# ============================================================================
# ⑤ 通用 helper
# ============================================================================
def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def top_bar(root: Path, active: str) -> str:
    """页头：`[← 返回] 校徽 平台名` …… 右侧两项**真信息**：服务是否正常 + 数据到什么时候。

    ★ 平台名与校徽**可点**，回首页（`/ai`）——顶部那条导航取消了，页面之间的走动靠
      "首页那三张卡进、子页「← 返回」出"（用户 2026-10-15 拍板）。
    ★ `active` 现在只用来决定**要不要显示「← 返回」**（首页不显示）。
    ★ 时间一律 `YYYY-MM-DD HH:MM`（原来是 ISO 的 `2026-10-15T05:45:31`，机器味太重）。
    """
    c = _c()
    st = c.load_status(root)
    age_txt, age_cls = c.latest_status_age(st)
    cls = {"ok": "", "warn": " warn", "bad": " bad"}.get(age_cls, "")
    # ★ **三态说三样话**：原来不管多久都写"服务正常"，采集程序停了 5 小时就会显示
    #   "服务正常（5.2 小时前（服务可能已停）更新）"—— 红点配假话，终审抓到的。
    _age = age_txt.split("（")[0]                 # 去掉可能带的括注，这里自己说完整句
    if not st.get("updated_at"):
        _svc = "服务状态未知"
    else:
        _svc = {"ok": f"服务正常（{_age}更新）",
                "warn": f"服务更新有点慢（{_age}）",
                "bad": f"采集程序可能已停（{_age}）"}.get(age_cls, "服务状态未知")
    back = "" if active in ("/portal", "/neware", "/donghua") else "<a class='aiback' href='/'>← 返回</a>"
    _nw = active in ("/neware", "/ai", "/reports", "/dataset") or active.startswith("/neware/")
    _dh = active.startswith("/donghua")
    famtabs = (f"<span class='famtabs'>"
               f"<a class='famtab{' on' if _dh else ''}' href='/donghua'>东华</a>"
               f"<a class='famtab{' on' if _nw else ''}' href='/neware'>新威</a></span>")
    return (f"<div class='aitop'><div class='aiside'>{back}"
            f"<a class='aibrand' href='/' title='回到平台首页'>"
            f"<span class='seal' role='img' aria-label='河海大学校徽'></span>"
            f"<b>{_esc(BRAND)}</b></a>{famtabs}</div>"
            f"<div class='aihint'><span class='dot{cls}'></span>"
            f"<span>{_esc(_svc)}</span>"
            f"<span>数据截至 {_esc(human_ts(st.get('updated_at')))}</span></div></div>")


def human_ts(ts) -> str:
    """把 ISO 时间戳（`2026-10-15T05:45:31`）写成 `2026-10-15 05:45`；认不出就原样返回。

    ★ 页面上的时间一律走这里 —— ISO 那个 `T` 是给机器看的（用户 2026-10-15 指出的"机器味"）。
    """
    s = str(ts or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[10] in ("T", " "):
        return f"{s[:10]} {s[11:16]}"
    return s or "—"


def shell(root: Path, title: str, active: str, body: str, extra_css: str = "",
          with_sidebar: bool = True) -> bytes:
    """所有页面统一入口：外壳 + 页头（页头由这里拼，避免两处传 active 写岔）。

    extra_css：该页专属样式（见 ⑥），拼在外壳样式**之后**再整体渲染；
    首页传 HOME_CSS。默认空串 = 只要外壳样式。
    with_sidebar=False：任务页（如启动实验）不套 208px 家族侧栏。
    """
    fam = ""
    if with_sidebar and (active == "/neware" or active == "/ai" or active in ("/reports", "/dataset") or active.startswith("/neware/")):
        fam = "neware"
    elif with_sidebar and (active == "/donghua" or active.startswith("/donghua/")):
        fam = "donghua"
    css = (SHELL_CSS + FAMILY_CSS + extra_css).replace("__SEAL__", _c().seal_uri())
    if fam:
        body = (f"<div class='famwrap'><aside class='famside'>"
                f"<div class='famname'>{'新威' if fam == 'neware' else '东华'}</div>"
                f"{_family_links(fam, active)}</aside>"
                f"<main class='fammain'>{body}</main></div>")
    return PAGE.format(title=_esc(title), css=css, top=top_bar(root, active),
                       body=body, BRAND=_esc(BRAND)).encode("utf-8")

# 图标查表：action id → 线性 SVG 的**内层**（stroke 走 currentColor）。
# 与 ACTIONS 一一对应；未知 id 当场 ValueError，绝不静默出一张空图标。
_ICON_SVG = {
    "report": "<path d='M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z'/>"
              "<path d='M14 3v5h5'/><path d='M9 13h6M9 17h4'/>",
    "data": "<path d='M4 19V5'/><path d='M4 19h16'/><path d='M7 15l4-4 3 3 5-6'/>",
    "live": "<path d='M3 12h4l2-5 3 10 2.5-5H21'/>",
    "reports": "<circle cx='12' cy='12' r='8'/><path d='M12 8v4l3 2'/>",
}


def _icon(action_id: str) -> str:
    """线性 SVG 图标（stroke 走 currentColor）。未知 action id → ValueError（不静默降级）。"""
    try:
        p = _ICON_SVG[action_id]
    except KeyError:
        raise ValueError(f"没有为 action id={action_id!r} 定义图标；"
                         f"可选 {sorted(_ICON_SVG)}") from None
    return ("<svg viewBox='0 0 24 24' width='16' height='16' fill='none' "
            "stroke='currentColor' stroke-width='1.8' stroke-linecap='round' "
            f"stroke-linejoin='round' aria-hidden='true'>{p}</svg>")

def _family_links(fam: str, active: str) -> str:
    # ★ 两个家族的侧栏顺序保持一致：智能问答 → 运行台 → 数据集 → 报告库。
    if fam == "neware":
        items = [("智能问答", "/neware"), ("运行台", "/neware/grid"),
                 ("数据集", "/neware/data"), ("报告库", "/neware/reports")]
    else:
        items = [("智能问答", "/donghua/chat"), ("运行台", "/donghua/workbench"),
                 ("数据集", "/donghua"), ("报告库", "/donghua/reports")]
    return "".join(
        f"<a class='famlink{' on' if active == href else ''}' href='{href}'>{label}</a>"
        for label, href in items)

