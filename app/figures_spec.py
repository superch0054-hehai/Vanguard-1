from __future__ import annotations

import math
from xml.sax.saxutils import escape as _xml_esc

VERSION = "1.0"

# 样式常量（和参考图/之前的 matplotlib 版保持一致）
C_LEFT = "#1f7fd4"      # 左轴系列颜色（与东华报告蓝一致）
C_RIGHT = "#d64545"     # 右轴系列颜色（与东华报告红一致）
C_AXIS = "#222222"
C_GRID = "#e8e8e8"
C_NOTE_BG = "#f5f5f5"
C_NOTE_ED = "#cccccc"
# 以 ⚠ 开头的说明行用这个颜色画（见 set_notes）。黑白色打印时它仍是深灰，
# 但至少和普通说明区分得开 —— 图会脱离网页被贴进报告，警告必须跟着图走。
C_WARN = "#b42318"

MASS_G = 1.184e-3
"""算「比容量 (mAh/g)」时用的活性物质质量，单位 g。

⚠️ **这是某一个样品的值，不是所有数据集都一样。**
它来自测试方案的反推：120 mAh/g × 1.184 mg = 0.142 mAh，而测试方案里
「老化段 1C」声明的是 0.1421 mA —— 两头对得上，所以对这个样品它是可信的。

问题在于**采集到的数据里没有质量字段**（连 meta.json 都没有），所以代码只能
用这个常数去算所有通道。实测 27-188-10-1 的电流是 0.284 mA（是这个样品的 2 倍），
算出来的比容量达到 799 mAh/g —— 超过任何常见锂电正极的量级，说明质量假设不适用。

**质量属于「每个测试一份」的信息，必须从测试记录里取**，不能靠常数。
这里保留常数只是为了让没有质量信息时也能出一个"看得见假设"的数，
同时用 `SP_IMPLAUSIBLE_MAH_G` 把明显不对的情况标出来。
"""

SP_IMPLAUSIBLE_MAH_G = 500.0
"""比容量超过这个值就认为「质量假设用错了」。

为什么取 500：常见锂电正极的实测比容量都在 300 mAh/g 以内
（LFP ~160、NCM ~180、富锂锰基 ~280），500 已经远超它们。
这是个**警告阈值，不是材料学结论** —— 它只用来抓"数量级明显不对"的情况。"""


def sp_implausible(cs: list[dict]) -> float | None:
    """返回最大的那个超出合理量级的比容量；没有就返回 None。

    有这个提示，总比把 799 mAh/g 当成实验结果写进报告强 ——
    这种错从数字上完全看不出来（799 看着像个正常读数）。
    """
    vals = [c[k] for c in cs for k in ("dis_sp", "chg_sp")
            if isinstance(c.get(k), (int, float)) and c[k] > SP_IMPLAUSIBLE_MAH_G]
    return max(vals) if vals else None


CE_FLOOR_PCT = 50.0
"""整段测试的最大库仑效率低于这个值，就认为**这颗电芯没有在放电**。

为什么需要单独一条：实测 27-188-10-3 的放电容量 602 圈全是 0（红线贴着 0），
库仑效率从 2% 爬到 25%。它同时也会被「首圈是化成循环」那条命中 ——
但两条说的**不是一回事**：那条只说"基准选错了"，读者可能反过来理解成
"那用第 2 圈当基准就有 100%，电池是好的"。实际情况是**这颗电芯没在工作**。

正常的锂电充放电，库仑效率应很快接近 100%（通常 >99%）。整段测试连一半都
上不去，说明放电相对于充电一直少得离谱 —— 电芯失效、接线/夹具有问题、
或者测试条件不对。这是**要让实验室确认**的，不是我们能在数据端解决的。
"""


# 效率口径（充电 ÷ 放电，负极半电池）—— 定义在 probe.py，**只那一个开关**
def ce_never_healthy(cs: list[dict]) -> float | None:
    """整段测试的**放电/充电容量比**最大值（低于 CE_FLOOR_PCT 才返回，否则 None）。

    ★ 为什么这里用"放电 ÷ 充电"而不是 `ce` 字段：本项目的库仑效率口径是
    **充电 ÷ 放电**（负极半电池，见 `ce_pct`），电芯"根本没在放电"时该值会趋于
    无穷大或直接是 None（放电为 0），用它**判不出来**。判"有没有在放电"这件事，
    放电/充电比是更直接的量 —— 口径相反不影响这条启发式的含义。
    """
    vals = []
    for c in cs:
        chg, dis = c.get("chg"), c.get("dis")
        if not isinstance(chg, (int, float)) or not isinstance(dis, (int, float)):
            continue
        if chg > 0:
            vals.append(dis / chg * 100.0)
    if not vals:
        return None
    m = max(vals)
    return m if m < CE_FLOOR_PCT else None
FONT = ("-apple-system, 'Segoe UI', 'Microsoft YaHei', SimHei, "
        "'Noto Sans CJK SC', sans-serif")

# 尺寸（集中放这里）。第一次画出来字太小 —— 因为画布是 1200px 宽、
# 而之前 matplotlib 版是 1900px 宽，同样 13px 的字相对就小了一圈。
# 这里按"相对画布的比例"定，和 matplotlib 版视觉一致。
FS_TITLE, FS_LABEL, FS_TICK = 24, 18, 16
FS_NOTE, FS_LEGEND, FS_ANNO = 16, 17, 16
LW_MAIN, LW_THIN = 2.6, 2.0
R_MARK, SQ = 5.6, 10


def esc(v) -> str:
    return _xml_esc(str(v), {'"': "&quot;", "'": "&apos;"})


def nice_ticks(lo: float, hi: float, count: int = 6) -> list[float]:
    """给 [lo, hi] 挑一组"好看"的刻度值（1/2/5 × 10^n 的整数倍）。"""
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        return [lo, hi]
    raw = (hi - lo) / max(count - 1, 1)
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        step = m * mag
        if step >= raw:
            break
    start = math.floor(lo / step) * step
    out: list[float] = []
    v = start
    while v <= hi + step * 1e-9 and len(out) < 40:
        if v >= lo - step * 1e-9:
            out.append(round(v, 12))
        v += step
    return out or [lo, hi]


def nice_ceil(v: float, lo: float, count: int = 6) -> float:
    """把坐标轴上界抬到「刚好落在刻度上」的位置。

    为什么需要：刻度只落在 1/2/5×10ⁿ 这种整齐的值上，于是**轴顶会留白**。
    实测 nice_ticks(0, 59.9) 只给出 0/20/40 —— 数据到 59.9，标签却停在 40，
    轴的上三分之一一个数都没有，报告里的图会像没画完。

    做法是让轴**顶到**最上面那条刻度，而不是让刻度去够轴顶。
    """
    if not math.isfinite(v) or not math.isfinite(lo):
        return v
    t = nice_ticks(lo, v, count)
    if len(t) < 2:
        return v
    step = t[1] - t[0]
    if step <= 0:
        return v
    if t[-1] >= v - step * 1e-9:
        return t[-1]
    return t[-1] + step


def padded_limits(values: list[float], pad_ratio: float = 0.08) -> tuple[float, float]:
    """按有效数据定纵轴范围，上下各留 ``pad_ratio`` 的空白。

    为什么不从 0 起：长循环的容量/效率曲线常在很窄的带内（例如 249~313
    mAh/g），从 0 起会把曲线压成贴着底部的一条线。用户 2026-10-24 明确要求
    所有报告图的曲线落在绘图区中间，所以这里按数据本身定轴。
    """
    vals = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if not vals:
        return 0.0, 1.0
    lo, hi = min(vals), max(vals)
    if hi <= lo:
        # 单点/常量序列：按数值量级留白，而不是一律 ±0.5。
        # 否则 0.5 这种小量会被撑成 0~1，曲线又回到“贴底”的老问题。
        pad = abs(lo) * pad_ratio if lo else 0.5
        if pad == 0:
            pad = 0.5
        return lo - pad, hi + pad
    pad = (hi - lo) * pad_ratio
    return lo - pad, hi + pad


def fmt_num(v: float) -> str:
    """刻度数字：不用科学计数法看着舒服；**只有极小值**才用科学计数法。

    为什么大数也要展开：DCIR 那根轴的量级是 10⁶（mΩ），轴上一排 "2e+06"
    在实验报告里没人愿意读。注意 `%g` 自己一过 1e6 就转成科学计数法了，
    所以这里必须显式格式化 —— 光靠 `%g` 实现不了这个承诺。
    """
    if v == 0 or not math.isfinite(v):
        return "0" if v == 0 else str(v)
    a = abs(v)
    if a < 1e-6:
        return f"{v:.0e}"
    if a >= 100000:
        # 到 1e5 以上就按整数印。刻度值来自 nice_ticks（1/2/2.5/5 × 10ⁿ），
        # 这个量级上一定是整数，所以不会丢小数。
        return f"{v:.0f}"
    # %g 自己会取舍 —— 0.0004 就印成 0.0004，不会变成 4e-04
    return f"{v:g}"


class ChartSpec:
    """图表的数据/标注指令（**不含渲染**）。

    六张图把"画什么、标什么、图注写什么"记在这里；真正的绘制由
    `figures_mpl.MplCycleChart` 完成。数据语义与渲染引擎解耦后，换绘图库
    不需要重写取数、异常点过滤、峰位标注这些已经验证过的逻辑。
    """

    W, H = 1200, 560
    ML, MR, MT, MB = 142, 112, 58, 90

    def __init__(self, title: str, left_label: str, right_label: str,
                 x_label: str = "循环号"):
        self.title, self.left_label, self.right_label, self.x_label = \
            title, left_label, right_label, x_label
        self.left_series: list[dict] = []
        self.right_series: list[dict] = []
        self.notes: list[str] = []
        self.caption: list[str] = []
        self.texts: list[dict] = []      # 图内任意位置的文字（数据坐标，y 用左轴）
        self.anno: dict | None = None
        self.xlim: tuple[float, float] | None = None
        self.left_ylim: tuple[float, float] | None = None
        self.right_ylim: tuple[float, float] | None = None
        # 指定刻度（X 轴本来就是圈号的图用，比如"只标 1/10/50/100/200/300"）。
        # None = 按数据自动挑刻度。
        self.xticks_fixed: list[float] | None = None
        self.xticks_span = False
        # 画图时剔除的异常点说明（报告图注会追加；原始数据不受影响）
        self.plot_notes: list[str] = []

    def set_xticks(self, ticks, span: bool = False):
        """固定 X 轴刻度。span=True 时把坐标范围也撑到 [最小刻度, 最大刻度]。

        默认 span=False：只画"落在数据范围内"的刻度 —— 数据只有 5 圈、
        刻度却要标到 300 的话，轴一撑开，曲线就缩成左下角一小团。
        """
        self.xticks_fixed = [float(t) for t in ticks]
        self.xticks_span = span

    # ---------------- 数据 ----------------
    def add_left(self, xs, ys, label, color=C_LEFT, marker="circle"):
        self.left_series.append(dict(xs=list(xs), ys=list(ys), label=label,
                                     color=color, marker=marker))

    def add_right(self, xs, ys, label=None, color=C_RIGHT, marker="square"):
        self.right_series.append(dict(xs=list(xs), ys=list(ys), label=label,
                                      color=color, marker=marker))

    def set_notes(self, lines: list[str]):
        """图内的说明框（压在图上方）。**能不用就不用** —— 见 set_caption。"""
        self.notes = list(lines)

    def set_caption(self, lines: list[str]):
        """图**下方**的图注（报告里的实验条件就写这儿）。

        为什么要有这个：说明框画在图里，一旦行数多了就会**盖住曲线**。
        实测 7 行说明把前几十圈的红线全挡了 —— 而那正是「首圈是化成循环」
        这件事最该被看见的地方。放到图外就没有遮挡，还能用满整幅宽度。
        （图内说明框仍保留：短标注压在图里更紧凑。）
        """
        self.caption = list(lines)

    def set_annotation(self, text_lines: list[str], from_xy: tuple[float, float],
                       to_xy: tuple[float, float]):
        """from_xy/to_xy 都是数据坐标 (x, 左轴 y) —— 箭头从文字指向数据点。"""
        self.anno = dict(text=text_lines, src=from_xy, dst=to_xy)

    def add_text(self, x: float, y: float, text: str, color: str | None = None,
                 size: int = 16, anchor: str = "middle") -> None:
        """图内任意位置放一段文字（数据坐标，y 用**左轴**）。

        倍率图的段标签（0.2 / 0.5 / 1 / 2 …）用它标在每段数据上方。
        """
        self.texts.append(dict(x=x, y=y, text=text, color=color,
                               size=size, anchor=anchor))

    # ---------------- 坐标范围 ----------------
    def _ranges(self):
        xs = [x for s in self.left_series + self.right_series for x in s["xs"]]
        ly = [y for s in self.left_series for y in s["ys"] if y is not None]
        ry = [y for s in self.right_series for y in s["ys"] if y is not None]
        # 没有任何数据也要能渲染（空架子总比当机好）—— 回退到 0~1 的空坐标架
        x0, x1 = self.xlim or ((min(xs), max(xs)) if xs else (0.0, 1.0))
        # 固定刻度 + span：坐标范围撑到刻度两端（"圈号 1→300"这种轴要它）
        if self.xticks_fixed and self.xticks_span:
            x0 = min(x0, min(self.xticks_fixed))
            x1 = max(x1, max(self.xticks_fixed))
        # ★ 2026-10-24 用户要求：曲线落在绘图区中间，不再一律从 0 起。
        #   按有效数据上下留 8% 的空白；上界仍顶到刻度上，避免顶部网格线没标签。
        if self.left_ylim:
            ly0, ly1 = self.left_ylim
        elif ly:
            ly0, ly1 = padded_limits(ly)
            ly1 = nice_ceil(ly1, ly0)
        else:
            ly0, ly1 = 0.0, 1.0
        if self.right_ylim:
            ry0, ry1 = self.right_ylim
        elif ry:
            ry0, ry1 = padded_limits(ry)
            ry1 = nice_ceil(ry1, ry0)
        else:
            ry0, ry1 = 0.0, 1.0

        # 退化区间必须撑开，否则 sx()/sly() 会除零。
        # 最典型的就是「只有 1 圈」的数据集（min == max）—— 实测真的崩过。
        if x1 <= x0:
            x0, x1 = x0 - 0.5, x0 + 0.5
        if ly1 <= ly0:
            ly1 = ly0 + 1.0
        if ry1 <= ry0:
            ry1 = ry0 + 1.0
        return (x0, x1), (ly0, ly1), (ry0, ry1)

# 多系列调色板（参考图里 Baseline/PBSF 那种双样品对比，以及 dQ/dV 的圈数渐变）
PALETTE = ["#d62728", "#1f77b4", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b"]
# dQ/dV 参考图是"橙黄由浅到深 = 圈数增加"，照抄这个视觉语言
PALETTE_DQDV = ["#1f4e9c", "#12a08a", "#b8860b", "#d35400", "#c0392b", "#6c3483"]
# 逐圈 dQ/dV 图按圈号配色。**必须是互相分得开的颜色** —— 第一版用了
# 一片橙黄渐变（#ffd54f/#ffc107/#ffb300…），出图后三条曲线肉眼分不出谁是谁，
# 图例也成了三条一模一样的色块，"按圈号区分"这件事等于没做。
# 现在改成色相递进、明度都够深（白底上也看得清），相邻圈的 RGB 距离足够大。
# 对比图配色 —— ★ 2026-10-10 修改清单 B5：**全局固定**，实验样=红、对比样=蓝。
# 以前按传入顺序取色（第一蓝、第二红），结果图 1 恰好画反。
# 现在按**角色名**判（本批样品名就是角色名：长循环实验样/长循环对比样/…），
# 判不出角色（以后换了命名）再退回索引配色，不至于开天窗。
CMP_COLORS = ["#1f7fd4", "#d64545", "#2ca02c", "#ff7f0e"]
EXP_COLOR = "#d64545"   # 实验样 = 红（东华报告同款）
CTL_COLOR = "#1f7fd4"   # 对比样 = 蓝（东华报告同款）


def cmp_color(label: str, idx: int = 0, role: str | None = None) -> str:
    """对比图里某样品该用什么颜色：按角色名判，判不出再按座位次序。

    ★ 2026-10-23：`label` 现在可能是规范样品名（1% Q④/STD），它本身不表达
      “实验/对比”；出报告时由 `report_build` 另传 `role`（原始角色名）来保色。
      独立调用（figures.py CLI / 旧测试）不传 role 时，仍按 label 判 —— 兼容。
    """
    s = str(role or label or "")
    if "实验" in s:
        return EXP_COLOR
    if "对比" in s:
        return CTL_COLOR
    return CMP_COLORS[idx % len(CMP_COLORS)]


# 逐圈 dQ/dV 图（图 5/6）的**渐变色阶** —— ★ 2026-10-12 用户指定：
#   实验样=红系渐变、对比样=蓝系渐变，圈号越大越深（一眼看出"第几圈"）。
#   两条色阶的**明度跨度拉满**（浅到深约 3 倍差距），这样 5 条同族曲线仍分得开
#   —— 早先用过"一片橙黄"，三条就分不清了（见下面 PALETTE_DQDV 的注释）。
EXP_RAMP = ["#f2b8b8", "#e07a7a", "#d64545", "#a82f2f", "#701d1d"]
CTL_RAMP = ["#b9d6f2", "#6fa8dc", "#1f7fd4", "#155a99", "#0d3860"]


def cycle_color(label: str, i: int, n: int = 5, idx: int = 0,
                role: str | None = None) -> str:
    """第 i 条曲线（按圈号升序）该用哪一档颜色。

    按角色名选色阶；判不出角色（样品名不是"实验样/对比样"）时按**座次**兜底 ——
    否则两颗样品会都拿到红阶，两张图分不出来。
    ★ `role` 的理由同 `cmp_color`：label 是规范名时，角色名单独传。
    """
    s0 = str(role or label or "")
    if "对比" in s0:
        ramp = CTL_RAMP
    elif "实验" in s0:
        ramp = EXP_RAMP
    else:
        ramp = [EXP_RAMP, CTL_RAMP][idx % 2]
    if n <= 1:
        return ramp[-1]
    j = round(i * (len(ramp) - 1) / (n - 1))
    return ramp[max(0, min(len(ramp) - 1, j))]
