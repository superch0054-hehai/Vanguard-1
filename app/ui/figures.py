"""报告图清单与路径解析（从 ui_ai.py 原样抽出，逻辑未改）。"""
from __future__ import annotations

from pathlib import Path




# ---------------------------------------------------------------------------
# 报告图（出报告那一步的真产物）
#   真产物位置：<共享目录>/报告任务/图/*.svg —— 与 report_build.py 出图的位置一致。
#   ★ 真实文件名（stem）**带对次/样品后缀**，不是裸的"对比_长循环"：
#       对比_长循环_<A>_vs_<B>　对比_倍率_<A>_vs_<B>　对比_首效VQ_<A>_vs_<B>
#       对比_平均电压_<A>_vs_<B>　　dQdV_<样品名>（每样品一张）
#   ★ 页面**不生成图**，只把已经写出来的图转发给浏览器（/ai/fig）。
#   ★ 为什么是"运行时去问"而不是"加载时嵌死列表"：任务第一步就会重建任务包、
#     清空再重建 图/ 目录 —— 页面加载那一刻目录是**空的**，嵌死的列表永远是空的。
#   ⚠ 别吹"逐个出现"：report_build 是在**一个循环里一次写完**这几张图的，
#     所以 /ai/figs 通常一次就从 0 跳到 N；增量那条路径主要被测试桩走到，
#     真实情况下"落到该步时一次出齐"。前端照拉不误（不重复加、失败可重试）。
# ---------------------------------------------------------------------------
FIG_SUBDIR = ("报告任务", "图")        # 图只可能在这儿（与 report_build 的产物位置一致）

# 报告的**图题与图序** —— 必须与 `report_build.py` 的 `_FIG_ZH`（以及它出图的插入顺序）一致。
# ★ 这是第二处写法（页面要用中文图题、还要按报告里的"图 1~6"排）；两边一致由
#   selftest_ui_ai 的一条断言钉住（它直接读 report_build.py 里那张表来比）。
# ★ 为什么非得排：原来页面用 sorted(文件名)，于是 dQdV 那两张排到最前、对比图排到后面，
#   跟报告里的"图 1~6"完全对不上（用户 2026-10-15 看出六张挤在一起、顺序也是乱的）。
FIG_TITLES = (("对比_长循环", "长循环性能对比"),
              ("对比_倍率", "倍率性能对比"),
              ("对比_首效VQ", "首圈效率与比容量曲线"),
              ("对比_平均电压", "平均电压与电压滞后"))
DQDV_PREFIX = "dQdV_"


def fig_ordered(share_dir) -> list[dict]:
    """[{name, title}]：按**报告里的图序**排好，图题用中文（不是文件名）。"""
    names = figure_names(share_dir)          # 仍按文件名排序（稳定），再由下面重排
    out = [{"name": n, "title": title}
           for pre, title in FIG_TITLES for n in names if n.startswith(pre)]
    out += [{"name": n, "title": f"dQ/dV 逐圈图谱 · {n[len(DQDV_PREFIX):]}"}
            for n in names if n.startswith(DQDV_PREFIX)]
    return out


def _fig_dir(share_dir):
    """图目录（不存在 / 没共享目录 → None）。"""
    if not share_dir:
        return None
    d = Path(share_dir).joinpath(*FIG_SUBDIR)
    return d if d.is_dir() else None


def _fig_name_ok(name: str) -> bool:
    """名字本身是否合法 —— ★ figure_names() 与 figure_rel() **共用同一把尺**。

    两处若各写一套，就会出现"列表里有、点进去 404"（例如样品名里带 `A..B`、或超长名）。
    """
    return bool(name) and len(name) <= 200 and not any(
        ch in name for ch in ("/", "\\", "..", "\x00"))


def figure_names(share_dir) -> list[str]:
    """当前有哪些图（按名字排序，顺序稳定）。没有共享目录 / 没有图目录 → 空列表。

    ★ 只列**真正取得出来**的名字（同一把尺 + figure_rel 实解析）：
      · 过滤掉 `*.svg` 的**目录**（glob 会连目录一起匹配）；
      · 过滤掉指向图目录之外的符号链接（否则列表里有、点开却 404）。
    """
    d = _fig_dir(share_dir)
    if not d:
        return []
    return sorted(p.stem for p in d.glob("*.svg")
                  if _fig_name_ok(p.stem) and figure_rel(share_dir, p.stem) is not None)


def figure_rel(share_dir, name: str):
    """把 URL 里的名字解析成**图目录底下的真实 .svg 文件**；不是就返回 None。

    ★ 这是防目录穿越的唯一防线，逐条都必要：
      · 名字里不许有路径分隔符或 ..（最直接的一刀）；
      · 解析后必须**恰好落在图目录里**（parent 相等，挡住软链与 ../ —— 这是唯一
        能拦住"图目录里一个指向目录外的符号链接"的那条，别的检查都拦不住它）；
      · 必须是普通文件、后缀必须是 .svg。
    ★ 失败一律 None（路由据此回 404），**绝不**把目录之外的东西读出来。
    """
    d = _fig_dir(share_dir)
    if not d or not _fig_name_ok(name):
        return None
    try:
        base = d.resolve()
        p = (d / f"{name}.svg").resolve()
    except OSError:
        return None
    if p.parent != base or p.suffix.lower() != ".svg" or not p.is_file():
        return None
    return p

