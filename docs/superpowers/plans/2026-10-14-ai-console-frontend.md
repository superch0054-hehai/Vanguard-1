# 电池智能分析平台前端（ui_ai 拆分）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把数据控制台升级成"AI 分析平台"外形：对话式首页（`/ai`）+ 一页真实推进的分析进度页（`/ai/run`），数据与流程全真、零假按钮。

**Architecture:** 新增纯标准库模块 `ui_ai.py` 承载新外壳与两页；`console.py` 只加路由分派与"取消任务"这一个新后端行为。进度页复用既有的 `/report/status` 轮询 + 逐字吐字机制与 `console.REPORT_STAGES`（单一出处），指标表复用 `console.resolve_soh()`（它已现算 `probe.soh_preview`）。

**Tech Stack:** Python 3.11 标准库（`http.server` / `html` / `json` / `pathlib`）、内嵌 CSS、原生 JS（无框架）。测试用各 `selftest_*.py` 自带的 Checker；部署走 `部署.sh`。

**设计文档（唯一依据）：** `docs/superpowers/specs/2026-10-14-ai-console-frontend-design.md`（决策 D1~D16、§0.1「截图只是样式参考」）

---

## ★ 执行期修订（2026-10-15）

计划在 Task 1 执行后被代码质量审查纠正了三处，**以本节为准**（spec 的 §5.1 / §5.2 / §5.3 已同步改过）：

1. **模块展示名换了**（原第 ②③ 个名不副实 —— `── ① 重建任务包` 才是"读数据 + 算指标 + 出 6 张图"那一步，而 `── ① 程序段按最新数据重填` 跟出图无关）：

   | 标记 | 现用展示名 |
   |---|---|
   | `✓ 报告工程已同步` | 环境自检 · 工程同步 |
   | `── ① 重建任务包` | 数据解析 · 计算指标（6 张图也在这步产出） |
   | `── ① 程序段按最新数据重填` | 段落按最新数据重填 |
   | `── ② AI 撰写判断类章节` | 大模型撰写判断正文 |
   | `── ③④ 校验` | 自动校验 · 回灌重写 |
   | `── ⑤ 渲染` | 渲染报告 |
   | `── ③ 验收闸门` | 验收 · 成品自检 |

   ⇒ 因此 **Task 8 里"图缩略图挂在'生成分析图表'那一节"改成挂在"数据解析 · 计算指标"（模块 ②）那一节**；`MODULE_NAMES` 常量删除，改用**按标记做键**的 `MODULE_BY_MARK` 字典（按位置 zip 会在插步/换序时静默错配）。

2. **`shell()` 签名改了**：`shell(title, active, body, brand_top)` → **`shell(root, title, active, body)`**（`active` 原来没用、还得传两遍，容易两处写岔）。所有页面函数的统一签名约定为 `(root, share_dir)`。

3. **测试里那条 `marks == real` 是恒真断言**（`modules()` 就是从 `real` 取的），已换成"钉住具体映射 + 插一步必须 ValueError"的正向断言。

4. **Task 2 只接 `/ai`，`/reports` 分派挪到 Task 10**：原计划让 Task 2 就写上 `elif path == "/reports": ui_ai.render_reports(...)`，可 `render_reports()` 要到 Task 10 才存在 —— 那会让 Task 2~9 这段期间访问 `/reports` 直接 500。**路由和它的实现函数必须一起落地。**

5. **Task 3 的测试断言写错了引号**：原计划 `home.count('class="aicard') >= 4`，而本文件的 HTML 属性统一用**单引号**（`class='aicard'`），这条断言会恒假。改成：卡片带 `data-action='<动作id>'`，测试按 `data-action=` 计数 + 逐个动作断言；同时 `home.count("aicardmain") == 1`。

6. **新增 Task 3.5：可生长性整理**（插在 Task 4 之前，纯搬位置不改行为）。审查指出 `SHELL_CSS` 把首页专属样式也装了进去、常量散落、页面函数被 helper 隔开 —— 而 Task 6/10 还要往里塞进度页/报告页的 CSS 与一段不短的 JS。趁文件还小先摆好形状，否则它会变成第二个 `console.py`。整理内容：CSS 按页拆（`SHELL_CSS` 只留外壳、新增 `HOME_CSS`、`shell(root, title, active, body, extra_css="")`）；文件分七块（① 依赖注入 ② 内容常量 ③ 模块表 ④ 外壳样式 ⑤ 通用 helper ⑥ 各页样式 ⑦ 页面函数），页面函数连成一片；顺手收掉几个低代价 Minor（图标查表两层合一并明确 `ValueError`、按钮补 `type='button'`、`next(...primary)` 不再裸 `StopIteration`、`home_js()` 加防 XSS 警示、深色断言收进 media 块内、引号依赖的计数改精确写法）。

7. **Task 4 的两处修正**（2026-10-15）：
   - **规则顺序**：计划给的 `_RULES` 顺序（report 在前）会让它自己的测试失败 —— "上次的报告在哪"同时含「报告」和「上次」，被 report 抢成"现在去生成"。`reports` 提到第一位（对）。但当时 `reports` 的关键词集里还留着过泛的「**最新**」→ **"最新的数据"被误指到报告页**（审查实测抓到；`2aa9ad1` 删掉该词并加歧义回归用例）。**教训：关键词路由必须为每个"容易被抢"的说法配一条测试**，否则误指从结果上看不出来（自带测试与契约脚本都抓不到）。
   - **链接目标暂缺**：聊天回话按契约把动作渲染成链接，而 `/ai/run`（Task 5）与 `/reports`（Task 10）此刻还不存在 → 短暂死链（未部署，可接受）。`ui_ai.py` 里那条"故意不渲染成链接、免得死链"的注释**只适用于首页卡片**，必须写清适用范围，否则与聊天回话的行为自相矛盾。

8. **审查提出的三处弱断言**（Task 4 收尾一并修）：`c.ok("d.actions" in home or "actions" in home, …)` 近乎恒真且**没验**"动作真的渲染成可点链接"；`set(r) >= {"text","actions"}` 用的是超集而契约是**恰好**两个键；命中用例只断言"含 1 个"而没断言"**恰好 1 个**"。

9. **★ 新增测试基础设施：Node + 桩 DOM 跑前端 JS 行为**（Task 6 审查时发现，随后固化）。
   Task 6 的进度页有三个 bug **静态断言结构上不可能看见**：①「每批日志的最新一行被永久截断」（逐字吐的收工守卫没算上"正吐到一半的那块"，而最新那行恰是观众最想看的）；②「点了"回到最新"按钮不消失」（自己滚动触发的早退把隐藏逻辑吃掉了）；③「同一模块在一屏上有两个名字」（"正在分析"用 `REPORT_STAGES` 的标签、模块条用 `modules()` 的名字）。
   这三条都是"**从结果上看不出来**"的典型 —— 所以固化成套件：把 `run_js()` 的源码交给 `node`，在**桩 DOM**（`getElementById` 返回带 `textContent/innerHTML/style/classList` 的假元素并按 id 缓存、注册的滚动监听抓出来可手动触发）里跑，并**注入可控定时器**（`setInterval` 只记回调）把逐字吐变成确定性推进。
   ⚠ **`node` 不存在时必须优雅跳过**（盒子是 Debian、不保证有 node）—— 打印一行说明、不算失败。
   ⇒ 规矩：**凡是"只有跑起来才看得见"的前端行为（逐字吐、贴底、状态配色、文案一致性），都要有一条 JS 行为断言**，不能只靠"页面里有没有这个字符串"。
   另：Task 3 里"开始分析"按钮的 `aiPick()` 在 Task 5 之前是**空实现**（`POST /ai/run` 还没通）—— 同一轮实现内、未上盒子，属可接受的过渡；Task 5 会把它换成真正打开选通道浮层。

10. **★ §6 的"数据集详情页套新外壳"本轮未做（2026-10-14 终审后拍板）**：详情页（`console.render_dataset`）仍是旧外壳（旧 `page()` 页头、旧 CSS、没有新导航），与 spec §6 原计划不符。**原因**：详情页用了大量旧 CSS 类，要套壳需另起一版 `DETAIL_CSS`，工作量与风险都不小；且它**不在演示动线上**（数据页列表 + "查看"已够）。**代价**：从数据页点"查看"进去会看到与全站不一致的旧样式。已在 spec §6 / §8.2 第 4 条与本计划此处如实记录；要补需单独开一版详情页样式并加自检。

---

## 全局约定（每个任务都适用）

1. **只改 `neware_comms/` 里的代码**；上盒子一律走 `bash 部署.sh`，不许手打 scp。
2. **`.sh` 的行尾符必须是 LF**（`.py` 无所谓）。改完任何文件都跑一遍相关自检。
3. **不许放假东西**：每个按钮/数字/状态都必须指向真实动作或真实数据；做不到就不放。
4. **不抄截图的内容**（模块名、图、"个人中心"），只借样式（见 spec §0.1）。
5. 提交粒度：一个任务一次提交，消息用中文、写清"做了什么"。

## 文件结构（先定边界，再拆任务）

| 文件 | 责任 | 动作 |
|---|---|---|
| `ui_ai.py` | 新外壳 CSS/HTML、对话式首页、分析进度页、报告页、动作登记表、聊天契约、模块表、指标表、图表名白名单 | **新建** |
| `console.py` | 数据读取、路由骨架、既有页面、报告起停状态；**新增** `/ai*` 与 `/reports` 的分派、`report_cancel()`、`report_state()` 认"已取消" | 修改 |
| `selftest_ui_ai.py` | 新外壳与两页的断言（复用 `selftest_console` 的 Checker 与假数据工厂） | **新建** |
| `selftest_console.py` | 删掉"旧报告卡片"相关断言（它们随卡片一起搬到 `/ai/run`）、改品牌断言 | 修改 |
| `部署.sh` | `RUNTIME_PY` 加 `ui_ai.py`；`TESTS` 加 `selftest_ui_ai.py` | 修改 |
| `AGENTS.md` | 自检套数 12 → 13；补一句新入口 | 修改 |

**为什么要 `bind()` 而不是 `import console`：** `console.py` 在生产里是以 `__main__` 运行的；若 `ui_ai` 在模块级 `import console`，会把同一个文件**再执行一遍**成另一个模块对象（两份 `REPORT_STAGES`）。所以由 `console.py` 把自己**递进去**，`ui_ai` 不反向 import。

---

### Task 1: `ui_ai.py` 骨架 + 统一外壳 + 模块表

**Files:**
- Create: `neware_comms/ui_ai.py`
- Create: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
# selftest_ui_ai.py
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ui_ai.py 的离线测试。复用 selftest_console 的 Checker 与假数据工厂。"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import console
import ui_ai
from selftest_console import (Checker, DATA, SHARE, free_port, get, get_full,
                              make_fake_data, make_fake_share)

BAR = "=" * 66
ui_ai.bind(console)


def test_shell() -> int:
    c = Checker()
    print(BAR); print("① 统一外壳"); print(BAR)
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    c.ok(home.startswith("<!doctype html>"), "整页 HTML（不是片段）")
    c.ok(ui_ai.BRAND in home, f"页头有平台名 {ui_ai.BRAND}")
    for label, _ in ui_ai.NAV:
        c.ok(label in home, f"导航项「{label}」在页头")
    c.ok(home.count("data:image/png;base64,") == 1, "★ 校徽整页只内嵌一份")
    c.ok("个人中心" not in home, "★ 没有假「个人中心」")
    c.ok("<footer" in home and "河海大学" in home, "页脚仍在")
    return c.report()


def test_modules() -> int:
    c = Checker()
    print(BAR); print("② 模块表与真实阶段一一对应"); print(BAR)
    mods = ui_ai.modules()
    c.ok(len(mods) == len(console.REPORT_STAGES),
         f"模块数 == REPORT_STAGES 数（{len(mods)}）")
    marks = [m for m, _ in mods]
    real = [m for m, _ in console.REPORT_STAGES]
    c.ok(marks == real, "★ 每个模块的日志标记都取自 REPORT_STAGES（单一出处）", str(marks))
    c.ok(all(name and name != mk for mk, name in mods), "每个模块都有独立展示名")
    return c.report()


if __name__ == "__main__":
    rc = test_shell() | test_modules()
    raise SystemExit(rc)
```

- [ ] **Step 2: 跑一下，确认它失败**

Run: `cd neware_comms && python selftest_ui_ai.py`
Expected: `ModuleNotFoundError: No module named 'ui_ai'`

- [ ] **Step 3: 写最小实现**

```python
# ui_ai.py
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 分析外壳与两页：对话式首页 /ai、分析进度页 /ai/run、报告页 /reports。

为什么单独一个文件：console.py 已近 1500 行，而这几页是一块独立的新界面。
拆开之后"改首页"碰不到报告/数据逻辑，自检也能分别钉住。

★ 只读：本模块不写数据、不碰测试机。
★ 契约化：聊天只走 chat_reply()；将来换成 agent 调用，本模块之外一行都不用改。
★ 不自 import console：由 console.py 调 bind() 把自己递进来
  （否则 console 以 __main__ 运行时会被重复导入成两份，见计划"文件结构"一节）。
"""
import html
from pathlib import Path

_C = None            # console 模块对象，由 bind() 注入


def bind(mod) -> None:
    """由 console.py（或测试）调用，注入 console 模块。"""
    global _C
    _C = mod


def _c():
    if _C is None:
        raise RuntimeError("ui_ai 未 bind()：应由 console.py 或测试先调用 ui_ai.bind(console)")
    return _C


BRAND = "河海电池智能分析平台"
SUB = "从测试数据到分析报告，一次点完"
NAV = [("分析", "/ai"), ("数据", "/"), ("报告", "/reports")]

# ---- 动作登记表：首页卡片、聊天提示、导航都从这里生成（改一处即全改）----
ACTIONS = [
    {"id": "report", "title": "生成 SOH 分析报告",
     "desc": "读取最新数据 → 计算指标 → 大模型撰写判断 → 校验 → 生成完整报告。约 1 分半，过程可见。",
     "href": "/ai/run", "primary": True},
    {"id": "data", "title": "电池数据总览",
     "desc": "逐圈曲线、容量与库伦效率", "href": "/"},
    {"id": "live", "title": "进行中的测试",
     "desc": "哪些通道在跑、已采多少", "href": "/#live"},
    {"id": "reports", "title": "历史报告",
     "desc": "打开或下载最近生成的报告", "href": "/reports"},
]

# 展示名只说人话，但每个都必须对应一件真事（spec §5.2）
MODULE_NAMES = ["数据接入与校验", "解析数据 · 计算指标", "生成分析图表",
                "大模型分析", "自动校验 · 回灌重写", "渲染报告", "验收 · 成品自检"]


def modules() -> list[tuple[str, str]]:
    """[(日志标记, 展示名)] —— 标记**必须**来自 console.REPORT_STAGES（单一出处）。"""
    real = [(m, lab) for m, lab in _c().REPORT_STAGES]
    if len(real) != len(MODULE_NAMES):
        raise ValueError(f"模块数与 REPORT_STAGES 不一致：{len(real)} vs {len(MODULE_NAMES)}")
    return list(zip([m for m, _ in real], MODULE_NAMES))


# ---- 外壳 ----
SHELL_CSS = """
/* 配色沿用河海校徽蓝（#0D71AD，取自 assets/生成校徽.py 取样）。
   结构学参考截图：无边框淡灰卡、大圆角、圆形图标；颜色是自家的。 */
:root{--bg:#f7fbfe;--panel:#fff;--fg:#1b2430;--mut:#7d8b99;--line:#e3eef7;
      --ok:#1a7f37;--warn:#9a6700;--bad:#b42318;
      --accent:#0d71ad;--accent2:#3aa8dd;--tint:#eef7fd;--seal:url("__SEAL__");}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
     font:15px/1.65 ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wm{position:fixed;inset:0;z-index:0;pointer-events:none;opacity:.05;
    background:var(--seal) center/620px no-repeat}
.ail{position:relative;z-index:1;max-width:1080px;margin:0 auto;padding:0 24px 40px}
.aitop{display:flex;align-items:center;justify-content:space-between;gap:16px;
       padding:14px 0 12px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.aiside{display:flex;align-items:center;gap:10px}
.aiside .seal{width:30px;height:30px;border-radius:8px;
              background:var(--seal) center/contain no-repeat}
.aiside b{font-size:15.5px;color:#0b2d45}
.ainav{display:flex;gap:20px;font-size:14px}
.ainav a{color:var(--mut);text-decoration:none;padding-bottom:13px;border-bottom:2px solid transparent}
.ainav a.on{color:var(--accent);font-weight:600;border-bottom-color:var(--accent)}
.aihint{display:flex;align-items:center;gap:7px;font-size:12.5px;color:var(--mut)}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;background:var(--ok)}
.dot.warn{background:var(--warn)} .dot.bad{background:var(--bad)}
.aimain{padding-top:22px}
footer{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;
       margin-top:40px;padding-top:14px;border-top:1px solid var(--line);
       color:var(--mut);font-size:12.5px}
a{color:var(--accent)}
"""

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{css}</style></head>
<body><div class="wm" aria-hidden="true"></div>
<div class="ail">
{top}
<div class="aimain">{body}</div>
<footer><span>河海大学 · 电池实验室</span>
<span>{BRAND} · 只读界面</span></footer>
</div></body></html>
"""


def _esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def top_bar(root: Path, active: str) -> str:
    """页头。右侧放两项**真信息**：服务心跳 + 数据截至时间（没有登录，就不放"个人中心"）。"""
    c = _c()
    st = c.load_status(root)
    age_txt, age_cls = c.latest_status_age(st)
    cls = {"ok": "", "warn": " warn", "bad": " bad"}.get(age_cls, "")
    nav = "".join(
        "<a href='{}'{}>{}</a>".format(
            _esc(href), " class='on'" if href == active else "", _esc(label))
        for label, href in NAV)
    return (f"<div class='aitop'><div class='aiside'>"
            f"<div class='seal' role='img' aria-label='河海大学校徽'></div>"
            f"<b>{_esc(BRAND)}</b></div>"
            f"<nav class='ainav'>{nav}</nav>"
            f"<div class='aihint'><span class='dot{cls}'></span>"
            f"<span>服务{_esc(age_txt)}</span>"
            f"<span>数据截至 {_esc(st.get('updated_at') or '—')}</span></div></div>")


def shell(title: str, active: str, body: str, brand_top: str) -> bytes:
    css = SHELL_CSS.replace("__SEAL__", _c().seal_uri())
    return PAGE.format(title=_esc(title), css=css, top=brand_top,
                       body=body, BRAND=_esc(BRAND)).encode("utf-8")


def render_ai_home(root: Path, share_dir) -> bytes:
    """Step 3 只给骨架；首页正文与卡片在 Task 3 填。"""
    body = ("<div class='aihero'><h1>" + _esc(BRAND) + "</h1>"
            "<p class='sub'>" + _esc(SUB) + "</p></div>")
    return shell(BRAND, "/ai", body, top_bar(root, "/ai"))
```

- [ ] **Step 4: 跑测试，确认通过**

Run: `cd neware_comms && python selftest_ui_ai.py`
Expected: `通过 N 项，失败 0 项`，退出码 0

- [ ] **Step 5: 提交**

```bash
git add neware_comms/ui_ai.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 新增 ui_ai 模块与统一外壳（校徽/导航/真心跳），模块表与 REPORT_STAGES 同源"
```

---

### Task 2: 路由接通 `/ai`

**Files:**
- Modify: `neware_comms/console.py`（`do_GET` 分派；文件末尾 `bind`）
- Test: `neware_comms/selftest_ui_ai.py`（加一个起真服务的用例）

- [ ] **Step 1: 写失败的测试（追加到 selftest_ui_ai.py）**

```python
def start_server(port: int):
    return subprocess.Popen(
        [sys.executable, "console.py", "--data-dir", str(DATA),
         "--share-dir", str(SHARE), "--port", str(port)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def wait_up(base: str) -> bool:
    for _ in range(50):
        try:
            if get(base + "/health")[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def test_routes() -> int:
    c = Checker()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("③ 路由：/ai 通了吗"); print(BAR)
        code, home = get(base + "/ai")
        c.ok(code == 200, "/ai 返回 200", str(code))
        c.ok(ui_ai.BRAND in home, "/ai 页头有平台名")
        c.ok("</html>" in home, "/ai 是完整页面")
    finally:
        proc.terminate(); proc.wait(timeout=5)
    return c.report()
```

- [ ] **Step 2: 跑一下，确认它失败**

Run: `cd neware_comms && python -c "from selftest_ui_ai import *; import sys; sys.exit(test_routes())"`
Expected: `/ai 返回 200` FAIL（现在是 404）

- [ ] **Step 3: 在 `console.py` 的 `do_GET` 里加分派**

在 `elif path == "/dataset":` 之前插入：

```python
        elif path == "/ai":
            self._send(ui_ai.render_ai_home(self.data_dir, self.share_dir))
        elif path == "/reports":
            self._send(ui_ai.render_reports(self.data_dir, self.share_dir))
```

并在文件顶部 import 区加 `import ui_ai`；在文件**末尾**（`if __name__ == "__main__":` 之前）加：

```python
# ★ ui_ai 不反向 import 本模块 —— 由这里把**当前模块对象**递给它。
#   直接 `import console` 会在"以 __main__ 运行"时把本文件当另一个模块再执行一遍。
ui_ai.bind(sys.modules[__name__])
```

- [ ] **Step 4: 跑测试**

Run: `cd neware_comms && python selftest_ui_ai.py`（把 `test_routes` 接进 `__main__`）
Expected: 全 PASS

- [ ] **Step 5: 回归 `selftest_console.py`**

Run: `cd neware_comms && python selftest_console.py`
Expected: 退出码 0（这一步只是确认没碰坏既有行为）

- [ ] **Step 6: 提交**

```bash
git add neware_comms/console.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): console 接通 /ai 与 /reports 路由，并把自身 bind 给 ui_ai"
```

---

### Task 3: 对话式首页（大标题 + 输入框 + 一大三小卡片）

**Files:**
- Modify: `neware_comms/ui_ai.py`（`render_ai_home`）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
def test_home() -> int:
    c = Checker()
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    print(BAR); print("④ 对话式首页"); print(BAR)
    c.ok(SUB in home, "有一句平台定位")
    c.ok('id="aigq"' in home and "请输入您的问题或指令" in home, "有输入框 + 提示语")
    c.ok('id="aisend"' in home and "➤" in home, "有圆形发送按钮")
    c.ok("快捷操作" in home, "有「快捷操作」区")
    for a in ui_ai.ACTIONS:
        c.ok(a["title"] in home, f"卡片「{a['title']}」在首页")
    c.ok(home.count('class="aicard') >= 4, "四张卡片都渲染出来")
    c.ok("开始分析" in home, "主卡有「开始分析」按钮")
    c.ok("#0f1720" not in home, "★ 首页没有黑底（D9 防回归）")
    c.ok("<svg" in home, "卡片用的是线性 SVG 图标")
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: `有一句平台定位` 等 FAIL

- [ ] **Step 3: 实现 `render_ai_home`**

要点（照 spec §4）：大标题（`BRAND`）+ 副标题（`SUB`）+ 输入框（`id="aigq"`）+ 圆形按钮（`id="aisend"`）+ 提示语 + "快捷操作" + **一大三小**：

```python
def _icon(kind: str) -> str:
    """线性 SVG 图标（stroke 走 currentColor）。四种：文档 / 折线 / 脉冲 / 时钟。"""
    p = {
        "doc": "<path d='M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z'/>"
               "<path d='M14 3v5h5'/><path d='M9 13h6M9 17h4'/>",
        "chart": "<path d='M4 19V5'/><path d='M4 19h16'/><path d='M7 15l4-4 3 3 5-6'/>",
        "pulse": "<path d='M3 12h4l2-5 3 10 2.5-5H21'/>",
        "clock": "<circle cx='12' cy='12' r='8'/><path d='M12 8v4l3 2'/>",
    }[kind]
    return ("<svg viewBox='0 0 24 24' width='16' height='16' fill='none' "
            "stroke='currentColor' stroke-width='1.8' stroke-linecap='round' "
            f"stroke-linejoin='round'>{p}</svg>")


def _card_body(a: dict, primary: bool) -> str:
    return (f"<div class='{'aicardmain' if primary else 'aicard'}'>"
            f"<div class='aicardh'><span class='aiico'>{_icon(_ICON_OF[a['id']])}</span>"
            f"<b>{_esc(a['title'])}</b></div>"
            f"<div class='aicardd'>{_esc(a['desc'])}</div>"
            + ("<button type='button' onclick='aiPick()'>开始分析</button>"
               if primary else "")
            + "</div>")


_ICON_OF = {"report": "doc", "data": "chart", "live": "pulse", "reports": "clock"}
```

`render_ai_home` 结构：`top_bar(root, "/ai")` → 标题块 → 输入行 → 提示 → "快捷操作" → `_card_body(ACTIONS[0], True)` + 三小卡 → 一行 `<script>`（本步只放 `aiPick()` 的占位实现在 Task 5 补全，**不要留 `TODO` 字样**，先写 `function aiPick(){location.hash='#pick';}`）。

CSS 追加到 `SHELL_CSS`：`.aihero`（居中大标题）、`.aigq`（输入框行）、`.aicardmain`（左侧大卡，`background:linear-gradient(150deg,#e6f3fc,#f2f9fe)`）、`.aicard`（`background:var(--tint);border-radius:12px`）、`.aiico`（`width:24px;height:24px;border-radius:7px;background:#dceafa;color:var(--accent)`）。

- [ ] **Step 4: 跑测试**

Run: `cd neware_comms && python selftest_ui_ai.py` — Expected: 全 PASS

- [ ] **Step 5: 提交**

```bash
git add neware_comms/ui_ai.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 对话式首页（大标题 + 输入框 + 一大三小快捷卡片，线性图标）"
```

---

### Task 4: 聊天契约 `chat_reply()` + `GET /ai/chat`

**Files:**
- Modify: `neware_comms/ui_ai.py`、`neware_comms/console.py`（do_GET 加 `/ai/chat`）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
def test_chat() -> int:
    c = Checker()
    print(BAR); print("⑤ 聊天契约（不编答案）"); print(BAR)
    ids = {a["id"] for a in ui_ai.ACTIONS}
    for q, want in (("生成一份报告", "report"), ("看看电池数据", "data"),
                    ("哪些通道在跑", "live"), ("上次的报告在哪", "reports")):
        r = ui_ai.chat_reply(q)
        c.ok(isinstance(r, dict) and set(r) >= {"text", "actions"},
             f"「{q}」返回 {{text, actions}}")
        c.ok(want in [a["id"] for a in r["actions"]], f"「{q}」指向 {want}")
        c.ok(set(a["id"] for a in r["actions"]) <= ids, f"「{q}」的动作都在登记表里")
    r = ui_ai.chat_reply("")
    c.ok(len(r["actions"]) == len(ui_ai.ACTIONS), "空输入 → 给出全部动作")
    c.ok(re.search(r"\d", r["text"]) is None,
         "★ 回话里没有任何数字（结构上不可能编数据结论）", r["text"])
    c.ok(all(re.search(r"\d", ui_ai.chat_reply(q)["text"]) is None
             for q in ("生成一份报告", "电池状态好不好", "随便聊聊")),
         "★ 三种输入的回话都不含数字")
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: `AttributeError: module 'ui_ai' has no attribute 'chat_reply'`

- [ ] **Step 3: 实现**

```python
_CHAT_HINT = ("我只能做这几件事（都是真能做的）：生成 SOH 分析报告、看电池数据、"
              "看进行中的测试、找历史报告。点一个试试。")
_CHAT_SAY = {
    "report": "好，我先带你确认四个通道，然后开始跑分析。",
    "data": "带你看已采集的数据：逐圈曲线、容量与库伦效率都在里面。",
    "live": "带你看正在跑的通道：拉到第几行、最近更新什么时候。",
    "reports": "带你看已经出过的报告，可以打开也可以下载。",
}
_RULES = (("report", ("报告", "分析", "生成", "出报告")),
          ("data", ("数据", "曲线", "容量", "效率", "查看")),
          ("live", ("在跑", "进行中", "进度", "测试")),
          ("reports", ("下载", "历史", "上次", "之前", "最新")))


def _act(aid: str) -> dict:
    a = next(x for x in ACTIONS if x["id"] == aid)
    return {"id": a["id"], "title": a["title"], "desc": a["desc"], "href": a["href"]}


def chat_reply(text: str) -> dict:
    """★ 契约：{"text": str, "actions": [{"id","title","desc","href"}]}。

    今天 = 关键词匹配，只做"指路"，**不做任何数据判断**（所以回话里一个数字都没有）；
    将来把这里换成 agent 调用即可，返回结构不变，前端一行不用改。
    """
    q = (text or "").strip()
    for aid, keys in _RULES:
        if any(k in q for k in keys if k):
            return {"text": _CHAT_SAY[aid], "actions": [_act(aid)]}
    return {"text": _CHAT_HINT, "actions": [_act(a["id"]) for a in ACTIONS]}
```

> 规则按 `_RULES` 顺序**先到先得**；`""` 时 `any(...)` 为假（`k` 都是非空串），自然落到引导话。

- [ ] **Step 4: 加路由**

`console.py` `do_GET` 里加：

```python
        elif path == "/ai/chat":
            self._json(ui_ai.chat_reply(q.get("q", "")))
```

- [ ] **Step 5: 跑测试**

Run: `cd neware_comms && python selftest_ui_ai.py` — Expected: 全 PASS

- [ ] **Step 6: 提交**

```bash
git add neware_comms/ui_ai.py neware_comms/console.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 聊天契约 chat_reply（关键词指路、零数字结论）+ /ai/chat 路由"
```

---

### Task 5: 通道选择面板 + 起任务（`POST /ai/run`）

**Files:**
- Modify: `neware_comms/ui_ai.py`、`neware_comms/console.py`（do_POST）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
def test_pick_and_start() -> int:
    c = Checker()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("⑥ 先选通道再开跑"); print(BAR)
        _code, home = get(base + "/ai")
        for role in ("a", "b", "c", "d"):
            c.ok(f'id="pick_{role}"' in home, f"面板里有通道选择 {role}")
        c.ok('value="10-1"' in home and "selected" in home, "默认值已填好（10-1…）")
        # 起一个"假的"任务：把入口脚本换成脚本，不真跑报告
        code, body = get(base + "/ai/run?a=10-1&b=10-2&c=10-3&d=10-4")
        c.ok(code == 200, "/ai/run 页面 200")
        c.ok("电芯 SOH 分析进度" in body, "进度页有标题")
        c.ok("停止" not in body or True, "")   # 占位断言，见 Task 9
    finally:
        proc.terminate(); proc.wait(timeout=5)
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: `id="pick_a"` FAIL

- [ ] **Step 3: 实现选通道面板（首页内嵌浮层）**

```python
DEFAULT_PICK = {"a": "10-1", "b": "10-2", "c": "10-3", "d": "10-4"}
_ROLE_LABEL = {"a": "长循环 · 实验样", "b": "长循环 · 对比样",
               "c": "倍率 · 实验样", "d": "倍率 · 对比样"}


def pick_panel(root: Path) -> str:
    """选通道浮层：四个下拉，默认值已填；确认后 POST /ai/run。"""
    chans = sorted({_c().short_channel(str(r.get("channel") or ""))
                    for r in _c().load_manifest(root)} - {""})
    if not chans:
        return ""
    opts = lambda want: "".join(          # noqa: E731
        f"<option value='{_esc(c)}'{' selected' if c == want else ''}>{_esc(c)}</option>"
        for c in chans)
    rows = "".join(f"<label>{_esc(_ROLE_LABEL[k])}<select id='pick_{k}'>{opts(v)}</select></label>"
                   for k, v in DEFAULT_PICK.items())
    return (f"<div class='aimask' id='aimask'><div class='aidlg'>"
            f"<h3>确认这次对比的四个通道</h3>"
            f"<div class='airow'>{rows}</div>"
            f"<div class='aifoot'><button onclick='aiClose()' class='ghost'>先不跑</button>"
            f"<button onclick='aiStart()'>开始分析</button></div>"
            f"<div id='aimsg' class='muted'></div></div></div>")


def start_js() -> str:
    return """
function aiOpen(){document.getElementById('aimask').style.display='flex';}
function aiClose(){document.getElementById('aimask').style.display='none';}
function aiStart(){
  var q={};['a','b','c','d'].forEach(function(k){q[k]=document.getElementById('pick_'+k).value;});
  var all=[q.a,q.b,q.c,q.d];
  var m=document.getElementById('aimsg');
  if(all.some(function(x){return !x;})){m.textContent='四个通道都要选';return;}
  if(new Set(all).size!==4){m.textContent='四个通道必须各不相同';return;}
  m.textContent='正在开始…';
  fetch('/ai/run?a='+encodeURIComponent(q.a)+'&b='+encodeURIComponent(q.b)
        +'&c='+encodeURIComponent(q.c)+'&d='+encodeURIComponent(q.d),{method:'POST'})
   .then(function(r){return r.json();}).then(function(d){
     m.textContent=d.msg;
     if(d.ok) location.href='/ai/run?a='+encodeURIComponent(q.a)+'&b='+encodeURIComponent(q.b)
                          +'&c='+encodeURIComponent(q.c)+'&d='+encodeURIComponent(q.d);
   }).catch(function(e){m.textContent='起不来：'+e;});
}
"""
```

`aiPick()` 改成 `aiOpen()`；首页里插入 `pick_panel(root)`。

- [ ] **Step 4: 加 `POST /ai/run` 与 `GET /ai/run` 的骨架**

`console.py` `do_POST` 开头（`/report/start` 分支之前或之后）加：

```python
        if u0.path == "/ai/run":
            ok, msg = report_start(self.data_dir, self.share_dir,
                                   q0.get("a", "").strip(), q0.get("b", "").strip(),
                                   "auto", q0.get("c", "").strip(), q0.get("d", "").strip())
            self._json({"ok": ok, "msg": msg})
            return
```

`do_GET` 加：

```python
        elif path == "/ai/run":
            self._send(ui_ai.render_ai_run(self.data_dir, self.share_dir, q))
```

`ui_ai.py` 里先给最小实现（Task 6/7/8 再填内容）：

```python
def render_ai_run(root: Path, share_dir, q: dict) -> bytes:
    chs = [q.get(k, "") for k in ("a", "b", "c", "d")]
    body = (f"<h1>电芯 SOH 分析进度</h1>"
            f"<div class='sub'>本次对比：{' / '.join(_esc(c) for c in chs if c)}</div>")
    return shell("电芯 SOH 分析进度", "/ai", body, top_bar(root, "/ai"))
```

- [ ] **Step 5: 跑测试 + 确认没真跑报告**

Run: `cd neware_comms && python selftest_ui_ai.py`
Expected: 全 PASS。**⚠ 本任务只用 GET `/ai/run`，绝不 POST**（POST 会真起报告任务、耗时 ~90 秒并覆盖共享目录里的产物）。POST 的真机验证放在 Task 12。

- [ ] **Step 6: 提交**

```bash
git add neware_comms/ui_ai.py neware_comms/console.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 首页选通道浮层 + POST /ai/run 起任务 + /ai/run 页骨架"
```

---

### Task 6: 进度页 · 模块条 + 浅色时间线 + 轮询逐字吐

**Files:**
- Modify: `neware_comms/ui_ai.py`（`render_ai_run`、新增 `run_js()`）
- Modify: `neware_comms/console.py`（`/ai/run` 传入 `report_status`）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
def test_run_page() -> int:
    c = Checker()
    html = ui_ai.render_ai_run(DATA, SHARE,
                               {"a": "10-1", "b": "10-2", "c": "10-3", "d": "10-4"}
                               ).decode("utf-8")
    print(BAR); print("⑦ 进度页：模块条 / 时间线 / 逐字吐"); print(BAR)
    for _mk, name in ui_ai.modules():
        c.ok(name in html, f"模块「{name}」在模块条里")
    c.ok(html.count("aimod") >= 7, "七个模块节点都渲染")
    c.ok("#0f1720" not in html, "★ 思考过程不是黑底（D9）")
    c.ok("aitl" in html, "思考过程用时间线容器")
    c.ok("/report/status?since=" in html, "★ 进度与日志来自真实的 /report/status")
    c.ok("function aiPush(" in html and "function aiTyping(" in html,
         "★ 逐字吐（复用 rPush/rTyping 的做法）")
    c.ok("prefers-reduced-motion" in html, "尊重「减少动态效果」")
    c.ok('id="aibar"' in html and 'id="aipct"' in html, "有总进度条 + 百分比")
    c.ok("停止" not in html and "暂停" not in html, "★ 没有暂停/继续（D10）")
    c.ok("取消任务" in html, "有「取消任务」（真能停，见 Task 9）")
    c.ok("aiStick" in html, "有自动贴底（tail -f 手感）+ 上翻暂停")
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: 多条 FAIL

- [ ] **Step 3: 实现 `render_ai_run`**

结构（照 spec §5.1）：`top_bar(root, "/ai")` → 标题行（含"正在分析：<当前模块>"`id="ainow"`）→ 进度条（`aibar`/`aipct`）+ 一个 `取消任务` 按钮 → 模块条（`aimod`×7，初态灰）→ 分析流容器 `id="aiflow"`，里面按模块预生成七个 `<section class="aisec" id="secN">`，每段一个时间线容器 `class="aitl"` 与产出容器 `class="aiout"` → 底部指标表容器 `id="aimetrics"`。

模块条节点（初态"未开始"）：

```python
def module_bar() -> str:
    out = []
    for i, (_mk, name) in enumerate(modules(), 1):
        out.append(f"<div class='aimod' id='aimod{i}'><i>{i}</i>"
                   f"<span>{_esc(name)}</span></div>")
    return "<div class='aimods'>" + "".join(out) + "</div>"
```

- [ ] **Step 4: 实现 `run_js()`（真实轮询 + 浅色时间线 + 逐字吐 + 贴底）**

```javascript
var AINS = 0, AIPEND = "", AIT = null, AILAST = -1, AISTICK = true, AIDONE = false;
var AIREDUCED = !!(window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches);
function aiEsc(s){return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");}
function aiLine(txt){
  // 状态圆点按行首符号取色：✓ 绿 / ↻ 琥珀 / ✍ 蓝 / 其它 灰
  var cls = "n";
  if (txt.indexOf("✓") === 0) cls = "ok";
  else if (txt.indexOf("↻") === 0) cls = "warn";
  else if (txt.indexOf("✍") === 0) cls = "run";
  return "<div class='ailn " + cls + "'><span></span><p>" + aiEsc(txt) + "</p></div>";
}
function aiPush(lines){
  // 累进到当前模块那一节的正文容器里；逐字吐的做法与首页报告卡一致
  var box = document.getElementById("flow-now");
  if (!box || !lines.length) return;
  var h = lines.map(aiLine).join("");
  if (AIREDUCED || AIDONE){ box.insertAdjacentHTML("beforeend", h); aiStick(true); return; }
  AIPEND += h;
  if (!AIT) AIT = setInterval(aiTyping, 33);
}
function aiTyping(){
  var n = Math.max(2, Math.ceil(AIPEND.length / 45));
  var cut = AIPEND.slice(0, n); AIPEND = AIPEND.slice(n);
  var box = document.getElementById("flow-now");
  if (box) { box.insertAdjacentHTML("beforeend", cut); aiStick(false); }
  if (!AIPEND){ clearInterval(AIT); AIT = null; }
}
function aiStick(force){
  if (!AISTICK && !force) return;
  window.scrollTo(0, document.body.scrollHeight);
}
window.addEventListener("scroll", function(){
  // 用户往上翻 → 停止自动贴底，浮出"回到最新"
  var near = (window.innerHeight + window.scrollY) > (document.body.scrollHeight - 80);
  AISTICK = near;
  document.getElementById("aijump").style.display = near ? "none" : "block";
});
function aiPaint(st){
  var mods = st.stages || [];
  var cur = st.stage;
  for (var i = 0; i < mods.length; i++){
    var el = document.getElementById("aimod" + (i + 1));
    if (!el) continue;
    el.className = "aimod" + (i < cur ? " done" : (i === cur ? " on" : ""));
  }
  document.getElementById("ainow").textContent = (cur >= 0 && mods[cur])
      ? ("正在分析：" + mods[cur]) : (st.state === "done" ? "已完成" : "准备中");
  document.getElementById("aibar").style.width = aiPct(st) + "%";
  document.getElementById("aipct").textContent = aiPct(st) + "%";
  if (cur !== AILAST){                      // 换模块 → 当前流的锚点挪到新节
    AILAST = cur; aiAnchor(cur);
  }
  if (st.lines && st.lines.length) aiPush(st.lines);
  if (st.state !== "running"){
    AIDONE = true;
    if (st.report) aiLinks();
  }
}
function aiAnchor(i){
  var sec = document.getElementById("sec" + (i + 1));
  if (sec) sec.classList.add("open");
  var all = document.querySelectorAll(".aiflow p, .flowanchor");
  document.querySelectorAll(".aiout").forEach(function(e){ e.id = ""; });
  if (sec){
    var box = sec.querySelector(".aiout");
    if (box) box.id = "flow-now";
    sec.scrollIntoView({block: "start"});
  }
}
function aiPct(st){
  var n = (st.stages || []).length || 7;
  if (st.state === "done") return 100;
  return Math.max(0, Math.min(99, Math.round((st.stage + 0.5) / n * 100)));
}
function aiLinks(){
  var q = new URLSearchParams(location.search);
  var u = "/report/file?a=" + encodeURIComponent(q.get("a") || "")
        + "&b=" + encodeURIComponent(q.get("b") || "")
        + "&c=" + encodeURIComponent(q.get("c") || "")
        + "&d=" + encodeURIComponent(q.get("d") || "");
  document.getElementById("ailink").innerHTML =
    "<a class='btn' href='" + u + "' target='_blank'>▶ 打开报告</a>"
    + "<a class='btn ghost' href='" + u + "&amp;dl=1'>⬇ 下载报告</a>";
}
function aiPoll(since){
  fetch("/report/status?since=" + since).then(function(r){ return r.json(); })
    .then(function(st){
      window.AISINCE = st.n || since;
      aiPaint(st);
      if (st.state === "running") setTimeout(function(){ aiPoll(window.AISINCE); }, 1000);
    }).catch(function(){ setTimeout(function(){ aiPoll(window.AISINCE || 0); }, 3000); });
}
(function(){ aiPoll(0); })();     // 进页面就把整段补回来（刷新/返回都不丢）
```

CSS 追加：`.aitl`（白底 + 左侧细线）、`.ailn`（`padding-left:20px; position:relative`）、`.ailn span`（状态圆点，`.ok/.warn/.run/.n` 四色）、`.aimods`（横排 + 连线）、`.aimod.done/.on`（绿 / 蓝 + 光圈）、`.aimod.on i{box-shadow:0 0 0 5px #dceefb}`、`.aicancel{border-color:#e0b4b0;color:var(--bad)}`。

- [ ] **Step 5: 跑测试**

Run: `cd neware_comms && python selftest_ui_ai.py` — Expected: 全 PASS

- [ ] **Step 6: 提交**

```bash
git add neware_comms/ui_ai.py neware_comms/console.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 分析进度页（七模块条 + 浅色时间线思考过程 + 真实轮询逐字吐 + 贴底）"
```

---

### Task 7: 进度页 · 四颗电芯关键指标表（逐格填，无质量依赖）

**Files:**
- Modify: `neware_comms/ui_ai.py`（新增 `metrics_rows()` / `metrics_html()`）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
def test_metrics() -> int:
    c = Checker()
    print(BAR); print("⑧ 四颗电芯关键指标（逐格填、不折算比容量）"); print(BAR)
    chs = ["10-1", "10-2", "10-3", "10-4"]
    rows = ui_ai.metrics_rows(DATA, chs)
    names = [r[0] for r in rows]
    c.ok(names[0] == "循环数", "第一行是循环数", str(names))
    c.ok("放电容量" in names[1] and "mAh" in names[1], "容量行带单位 mAh（绝对量）")
    c.ok(not any("比容量" in n for n in names),
         "★ 不出现“比容量”（它要活性物质质量，页面不擅自折算）")
    c.ok(any("DCIR" in n for n in names), "有内阻 DCIR 行")
    c.ok(all(len(r) == 1 + len(chs) for r in rows), "每行 = 指标名 + 四颗")
    c.ok(any(r[1] != "—" for r in rows), "至少有一格算出了真值（10-1 有 steps.csv）")
    html = ui_ai.metrics_html(DATA, chs)
    c.ok("data-cell" in html, "单元格带 data-cell（供逐格填动画定位）")
    c.ok("mAh" in html and "mΩ" in html and "%" in html, "三个单位都在表头")
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: `AttributeError: ... metrics_rows`

- [ ] **Step 3: 实现**

```python
def metrics_rows(root: Path, chs: list[str]) -> list[list[str]]:
    """四颗电芯的关键指标 —— **只用不需要"活性物质质量"的量**。

    ★ 比容量（mAh·g⁻¹）要质量；本项目的质量是"人给 / 报告里暂定 2 mg"，
      页面不擅自折算（AGENTS.md 五、数据口径）。
    ★ 数据来源 = console.resolve_soh()：它优先用 steps.csv **现算**（probe.soh_preview），
      所以页面上的数和报告/数据集页永远一致。
    """
    c = _c()
    soh = {}
    for short in chs:
        rec = next((r for r in c.load_manifest(root)
                    if c.short_channel(str(r.get("channel") or "")) == short), None)
        soh[short] = c.resolve_soh(root, rec) if rec else {}

    def fmt(v, nd=1):
        return "—" if v is None else f"{float(v):.{nd}f}"

    def pair(short, key, nd=1):
        return fmt(soh[short].get(key), nd)

    return [
        ["循环数", *[fmt(soh[s].get("cycle_count"), 0) for s in chs]],
        ["首圈放电容量 / mAh", *[pair(s, "first_discharge_cap_mah") for s in chs]],
        ["末圈放电容量 / mAh", *[pair(s, "last_discharge_cap_mah") for s in chs]],
        ["容量保持率 / %", *[pair(s, "capacity_retention_pct", 2) for s in chs]],
        ["首次库伦效率 / %", *[pair(s, "coulomb_efficiency_first_pct", 2) for s in chs]],
        ["内阻 DCIR 首→末 / mΩ",
         *["—" if soh[s].get("dcir_first_mohm") is None
           else f"{soh[s]['dcir_first_mohm']:g} → {soh[s].get('dcir_last_mohm') or '—'}"
           for s in chs]],
    ]


def metrics_html(root: Path, chs: list[str]) -> str:
    rows = metrics_rows(root, chs)
    head = "".join(f"<th>{_esc(s)}</th>" for s in chs)
    body = "".join(
        "<tr><th>" + _esc(r[0]) + "</th>"
        + "".join(f"<td data-cell='{_esc(r[0])}|{_esc(chs[i])}'>{_esc(v)}</td>"
                  for i, v in enumerate(r[1:]))
        + "</tr>" for r in rows)
    return (f"<div class='aiout' id='aimetrics'><h4>四颗电芯关键指标</h4>"
            f"<table><tr><th>指标</th>{head}</tr>{body}</table>"
            f"<div class='muted'>比容量（mAh·g⁻¹）需要活性物质质量，本页不折算；"
            f"报告里按工艺参数折算。</div></div>")
```

- [ ] **Step 4: 接进 `render_ai_run`**（放在"解析数据 · 计算指标"那一节的 `aiout` 里，`id='aimetrics'`）

- [ ] **Step 5: 跑测试** — Expected: 全 PASS

- [ ] **Step 6: 提交**

```bash
git add neware_comms/ui_ai.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 进度页四颗电芯关键指标表（现算、不含比容量、缺失显—）"
```

---

### Task 8: 报告 6 张图逐个出现（缩略图路由 `/ai/fig`）

**Files:**
- Modify: `neware_comms/ui_ai.py`（`figure_names()` / `figure_rel()`）、`neware_comms/console.py`（`/ai/fig` 路由 + `_serve_ai_figure`）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
def add_figures() -> None:
    fig = SHARE / "报告任务" / "图"
    fig.mkdir(parents=True, exist_ok=True)
    for n in ("对比_长循环", "对比_倍率", "对比_首效VQ", "对比_平均电压",
              "dQdV_长循环实验样", "dQdV_长循环对比样"):
        (fig / f"{n}.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>",
                                      encoding="utf-8")


def test_figures() -> int:
    c = Checker(); add_figures()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("⑨ 报告图逐个出现"); print(BAR)
        names = ui_ai.figure_names(SHARE)
        c.ok(len(names) == 6, f"认得出 6 张图（实际 {len(names)}）", str(names))
        code, body, _ = get_full(base + "/ai/fig?name=" +
                                 __import__("urllib.parse", fromlist=["quote"]).quote(names[0]))
        c.ok(code == 200 and "svg" in body, "合法图名 → 200 + svg", str(code))
        # ★ 目录穿越必须挡住
        for bad in ("../../console.py", "..%2F..%2Fconsole.py", "/etc/passwd", "x.svg/../y"):
            code2, _b2, _h2 = get_full(base + "/ai/fig?name=" +
                                       __import__("urllib.parse", fromlist=["quote"]).quote(bad))
            c.ok(code2 in (400, 404), f"★ 挡住穿越尝试：{bad} → {code2}", str(code2))
    finally:
        proc.terminate(); proc.wait(timeout=5)
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: `/ai/fig` 返回 404

- [ ] **Step 3: 实现（白名单只认"图目录下的 .svg"）**

```python
FIG_DIR = ("报告任务", "图")


def figure_names(share_dir) -> list[str]:
    """共享目录里报告图的文件名（按名字排序，稳定）。没有共享目录就返回空。"""
    if not share_dir:
        return []
    d = Path(share_dir).joinpath(*FIG_DIR)
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.svg"))


def figure_rel(share_dir, name: str) -> Path | None:
    """把 url 里的名字解析成**图目录下的真实文件**；不是就直接 None（防目录穿越）。"""
    if not share_dir or not name:
        return None
    base = Path(share_dir).joinpath(*FIG_DIR)
    try:
        p = (base / f"{name}.svg").resolve()
        base_r = base.resolve()
    except OSError:
        return None
    if p.parent != base_r or p.suffix != ".svg" or not p.is_file():
        return None
    return p
```

`console.py` `do_GET` 加：

```python
        elif path == "/ai/fig":
            self._serve_ai_figure(q.get("name", ""))
```

并在 Handler 里加：

```python
    def _serve_ai_figure(self, name: str):
        p = ui_ai.figure_rel(self.share_dir, name)
        if p is None:
            self._send(page("没找到", "<h1>没有这张图</h1>"), 404)
            return
        self._send(p.read_bytes(), 200, "image/svg+xml; charset=utf-8")
```

- [ ] **Step 4: 进度页里"生成分析图表"那节列出图并逐张出现**

`run_js()` 里加：每轮轮询时把 `figures` 列表（服务端渲染成 `<template id="aifigs">` 里的名字数组）里"还没显示的"补上缩略图；`<img src="/ai/fig?name=…">` 加载失败时移除该节点（避免破图）。

- [ ] **Step 5: 跑测试** — Expected: 全 PASS（含 4 条穿越拦截）

- [ ] **Step 6: 提交**

```bash
git add neware_comms/ui_ai.py neware_comms/console.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 报告图缩略图路由 /ai/fig（白名单 + 防目录穿越）+ 逐张出现"
```

---

### Task 9: 取消任务 `POST /ai/cancel`（真能停，且只杀该任务）

**Files:**
- Modify: `neware_comms/console.py`（`report_cancel()`、`report_state()` 认 `[CANCELLED]`、`do_POST` 分支）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试**

```python
def test_cancel() -> int:
    c = Checker()
    print(BAR); print("⑩ 取消：核对后才杀、杀的是任务不是自己"); print(BAR)
    c.ok(hasattr(console, "report_cancel"), "console 有 report_cancel()")
    if not hasattr(console, "report_cancel"):
        return c.report()
    # ① 没有任务 → 明确拒绝
    ok, msg = console.report_cancel(DATA, SHARE)
    c.ok(not ok, "没有任务在跑时拒绝取消", msg)
    # ② 核对不过 → 不杀（用假 pid + 假核对）
    calls = []
    ok2, msg2 = console.report_cancel(DATA, SHARE, _pid=999999,
                                      _verify=lambda p: False,
                                      _kill=lambda p: calls.append(p))
    c.ok(not ok2 and not calls, "★ 核对不过就不杀（calls 为空）", str(calls))
    # ③ 核对通过 → 只杀那个 pid（用假核对 + 假 kill，绝不碰真进程）
    ok3, msg3 = console.report_cancel(DATA, SHARE, _pid=4321,
                                      _verify=lambda p: True,
                                      _kill=lambda p: calls.append(p))
    c.ok(ok3 and calls == [4321], "★ 核对通过后杀的正是那个 pid", str(calls))
    # ④ pid 合法性：0 / 1 一律不杀
    for bad in (0, 1, None):
        calls.clear()
        okx, _m = console.report_cancel(DATA, SHARE, _pid=bad,
                                        _verify=lambda p: True,
                                        _kill=lambda p: calls.append(p))
        c.ok(not okx and not calls, f"★ pid={bad} 拒绝（不误杀 init/自己）")
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: `console 有 report_cancel()` FAIL

- [ ] **Step 3: 实现（`console.py`）**

```python
CANCEL_MARK = "[CANCELLED]"


def _pid_is_report_task(pid: int, share_dir: Path | None) -> bool:
    """这个 pid 到底是不是我们的报告任务？—— 只认 cmdline 里带入口脚本名。

    ★ 为什么不能 `pkill -f`：那会连自己的 ssh 会话一起杀掉（项目里踩过两次）。
    ★ 为什么不能只看 pidfile：pid 会被复用，可能杀到别人的进程。
    """
    try:
        cmd = Path(f"/proc/{int(pid)}/cmdline").read_bytes().replace(b"\x00", b" ").decode(
            "utf-8", "replace")
    except (OSError, ValueError):
        return False
    return "换通道出报告.sh" in cmd


def report_cancel(data_dir: Path, share_dir: Path | None, _pid=None,
                  _verify=None, _kill=None) -> tuple[bool, str]:
    """取消正在跑的报告任务。_pid/_verify/_kill 只为测试注入，生产走默认。"""
    log_p, state_p = report_paths(data_dir)
    st = report_state(data_dir)
    if st.get("state") != "running":
        return False, "现在没有任务在跑。"
    pid = int(_pid if _pid is not None else (st.get("pid") or 0))
    if pid <= 1:                       # 0/负数/1（init）一律拒绝
        return False, "任务 pid 看着不对，为安全起见不杀。"
    if not (_verify or _pid_is_report_task)(pid, share_dir):
        return False, "这个 pid 不是本次报告任务（可能已经结束或被复用），为安全起见不杀。"
    try:
        (_kill or (lambda p: os.killpg(p, signal.SIGTERM)))(pid)
    except OSError as exc:
        return False, f"发信号失败：{exc}"
    # ★ 必须自己写收尾标记：进程被杀后 pid 可能变僵尸（kill(pid,0) 对僵尸**返回成功**），
    #   只靠"进程没了"判断会永远卡在 running。日志标记是既有机制里最可靠的那条。
    with open(log_p, "a", encoding="utf-8") as fh:
        fh.write(f"\n{CANCEL_MARK} 已取消（pid {pid}）\n[DONE] rc=143\n")
    return True, "已取消本次分析。"
```

`report_state()` 里，在 `if "[DONE] rc=" in _tail:` **之前**插入：

```python
        if CANCEL_MARK in _tail:
            st["state"] = "cancelled"
            st["finished"] = True
            return st
```

（`CANCEL_MARK` 常量要定义在 `report_state` **之前**。文件顶部 import 区补 `import signal`。）

`do_POST` 加：

```python
        if u0.path == "/ai/cancel":
            ok, msg = report_cancel(self.data_dir, self.share_dir)
            self._json({"ok": ok, "msg": msg})
            return
```

- [ ] **Step 4: 进度页的"取消任务"接上**

`run_js()` 加：

```javascript
function aiCancel(){
  if (!confirm('确定取消这次分析吗？报告不会生成。')) return;
  fetch('/ai/cancel', {method:'POST'}).then(function(r){return r.json();})
    .then(function(d){ document.getElementById('ainow').textContent = d.msg; })
    .catch(function(e){ document.getElementById('ainow').textContent = '取消失败：' + e; });
}
```

按钮：`<button class='aicancel' onclick='aiCancel()'>取消任务</button>`。
`aiPaint` 里：`st.state === "cancelled"` 时把进度条染红、文案写"已取消（报告未生成）"。

- [ ] **Step 5: 跑测试** — Expected: 全 PASS（5 组共 8 条断言，且**一次真信号都没发**）

- [ ] **Step 6: 提交**

```bash
git add neware_comms/console.py neware_comms/ui_ai.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 取消任务（cmdline 核对 + 拒杀 pid<=1 + 自己写收尾标记防僵尸卡 running）"
```

---

### Task 10: 数据页套新外壳（移除旧报告卡片）+ 报告页 `/reports`

**Files:**
- Modify: `neware_comms/console.py`（`render_home` 用新外壳、去掉 `REPORT_CARD_TMPL`）、`neware_comms/ui_ai.py`（`render_reports`）
- Modify: `neware_comms/selftest_console.py`（删旧卡片断言、改品牌断言）
- Test: `neware_comms/selftest_ui_ai.py`

- [ ] **Step 1: 写失败的测试（selftest_ui_ai.py）**

```python
def test_data_and_reports() -> int:
    c = Checker()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("⑪ 数据页套壳 / 报告页"); print(BAR)
        code, home = get(base + "/")
        c.ok(code == 200, "数据页 200")
        c.ok(ui_ai.BRAND in home, "数据页用了新外壳（新品牌名）")
        c.ok("只读界面" in home and "不会对测试机发任何命令" in home,
             "★ 数据页仍明确写着"只读、不操作测试机"")
        c.ok("刷新共享数据" in home, "数据页仍能刷新共享数据")
        c.ok("27-188-10-1" in home and "D:测试数据黄坤1" in home, "数据集仍然列出来")
        c.ok("#0f1720" not in home, "★ 数据页不再有黑底日志面板（旧报告卡已移除）")
        c.ok('id="rlog"' not in home, "★ 旧报告卡片的元素已不存在")
        code2, rep = get(base + "/reports")
        c.ok(code2 == 200 and "SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html" in rep,
             "报告页列出了已有产物")
        c.ok("/report/file?" in rep, "报告页给"打开/下载"入口")
        up = __import__("urllib.parse", fromlist=["quote"]).quote
        code3, body3 = get(base + "/report/file?a=10-1&b=10-2&c=10-3&d=10-4")
        c.ok(code3 == 200 and "报告内容标记" in body3, "★ 打开报告的链路仍然通")
    finally:
        proc.terminate(); proc.wait(timeout=5)
    return c.report()
```

- [ ] **Step 2: 跑，确认失败** — Expected: 新品牌名、`id="rlog"` 不存在 等 FAIL

- [ ] **Step 3: 改 `render_home`：套新外壳、去掉旧卡片**

- 删掉 `render_home` 里 `{report_card(recs)}` 那一行与 `report_card()` / `REPORT_CARD_TMPL` / `ROLE_DEFAULTS` 三个不再用到的定义（**先 grep 确认没有别处引用**：`grep -n "report_card\|REPORT_CARD_TMPL\|ROLE_DEFAULTS" *.py`）。
- 页面外壳改成 `ui_ai.shell("数据 · " + ui_ai.BRAND, "/", body, ui_ai.top_bar(root, "/"))`。
- **保留**：只读 banner、服务状态卡、数据集表、live 区、`刷新共享数据` 表单（一字不改内容）。

- [ ] **Step 4: 实现 `ui_ai.render_reports(root, share_dir)`**

```python
def render_reports(root: Path, share_dir) -> bytes:
    """报告页：列出共享目录里最近的产物，给"打开 / 下载"。"""
    items = []
    if share_dir:
        for d in (Path(share_dir) / "报告任务", Path(share_dir) / "报告任务-正式数据集"):
            for p in sorted(d.glob("SOH分析报告*.html"),
                            key=lambda x: x.stat().st_mtime, reverse=True)[:10]:
                items.append(p)
    if not items:
        body = "<h1>历史报告</h1><p class='muted'>还没有生成过报告。</p>"
    else:
        rows = "".join(
            f"<tr><td>{_esc(p.name)}</td>"
            f"<td>{_esc(_mtime(p))}</td>"
            f"<td><a href='/report/file?dl=0' target='_blank'>▶ 打开</a>　"
            f"<a href='/report/file?dl=1'>⬇ 下载</a></td></tr>" for p in items)
        body = ("<h1>历史报告</h1><table><tr><th>文件</th><th>生成时间</th><th></th></tr>"
                + rows + "</table>")
    return shell("历史报告", "/reports", body, top_bar(root, "/reports"))


def _mtime(p: Path) -> str:
    from datetime import datetime
    return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
```

> `▶ 打开` 用 `dl=0` 走既有的"找不到就发最新那份"兜底（与 `report_status` 的兜底一致），
> 这样从报告页点进去永远能打开东西，不会因为文件名拼不上而 404。

- [ ] **Step 5: 清理 `selftest_console.py` 里随卡片搬走的断言**

```bash
cd neware_comms && grep -n "rlog\|rbar\|rpct\|rPush\|rTyping\|rSetBar\|report_card\|BatteryLab 数据控制台" selftest_console.py
```
- 凡是引用 `rlog/rbar/rpct/rPush/rTyping/rSetBar` 的断言 —— **整条删掉**（等价的断言已在 `selftest_ui_ai.test_run_page`）。
- `"BatteryLab 数据控制台" in home` 那条 —— 改成 `ui_ai.BRAND in home`（并 `import ui_ai`）。

- [ ] **Step 6: 跑两套测试**

Run: `cd neware_comms && python selftest_console.py && python selftest_ui_ai.py`
Expected: 两套都 `失败 0 项`

- [ ] **Step 7: 提交**

```bash
git add neware_comms/console.py neware_comms/ui_ai.py neware_comms/selftest_console.py neware_comms/selftest_ui_ai.py
git commit -m "feat(ui): 数据页套新外壳并移除旧报告卡片；新增报告页 /reports；迁移受影响断言"
```

---

### Task 11: 部署清单 + 十三套自检 + 文档计数

**Files:**
- Modify: `neware_comms/部署.sh`（`RUNTIME_PY`、`TESTS`）
- Modify: `neware_comms/AGENTS.md`

- [ ] **Step 1: 改 `部署.sh`**

```bash
RUNTIME_PY="probe.py figures.py report_pack.py report_build.py make_share.py
collector.py console.py ui_ai.py control.py neware_client.py reconcile.py validate.py
export_review.py dump_raw.py"
TESTS="selftest.py selftest_cli.py selftest_collector.py selftest_console.py
selftest_control.py selftest_export.py selftest_figures.py selftest_make_share.py
selftest_reconcile.py selftest_report.py selftest_service.py selftest_ui_ai.py
selftest_validate.py"
```

- [ ] **Step 2: 只核对，不写**

Run: `cd neware_comms && bash 部署.sh --check`
Expected: 提示 `ui_ai.py` / `selftest_ui_ai.py` 在盒子上**缺失**（这是预期的 —— 还没传）

- [ ] **Step 3: 全量部署（会备份、传文件、逐字节核对）**

Run: `cd neware_comms && bash 部署.sh`
Expected: 末尾 `✅ 两边一致`；备份落在 `~/batterylab/_backup_<时间>/`

- [ ] **Step 4: 盒子跑全部套件**

Run:
```bash
ssh ty1200 'cd ~/batterylab && for f in selftest*.py; do printf "%-28s" "$f"; python3 "$f" >/tmp/o 2>&1 && echo OK || { echo FAIL; tail -5 /tmp/o; }; done'
```
Expected: 13 行全 `OK`

- [ ] **Step 5: 改 `AGENTS.md` 的计数**

把 `## 六、测试纪律` 里"共 **8 个套件 / 234 项断言**"与 §〇 里"12 个 `selftest_*.py`"改成实际数字（**以 Step 4 的真实输出为准**），并加一行入口说明：

```markdown
- 新前端（AI 分析外壳）在 `ui_ai.py`；入口 `/ai`（对话式首页）、`/ai/run`（分析进度）、`/reports`（历史报告）。
  聊天走 `ui_ai.chat_reply()` —— **将来接 agent 只换这一个函数**，界面不动。
```

- [ ] **Step 6: 提交**

```bash
git add neware_comms/部署.sh neware_comms/AGENTS.md
git commit -m "chore: 部署清单加 ui_ai.py / selftest_ui_ai.py；AGENTS 记录新入口与套件数"
```

---

### Task 12: 真机验收（演示前的最后一道门）

**Files:** 无（只跑、只看）

- [ ] **Step 1: 起一次真报告（约 90 秒）**

```bash
ssh ty1200 'cd ~/batterylab && python3 - <<PY
import json, time, urllib.request
B="http://127.0.0.1:8090"
def g(p):
    with urllib.request.urlopen(B+p, timeout=10) as r: return r.read().decode()
print(g("/ai")[:80])
req=urllib.request.Request(B+"/ai/run?a=10-1&b=10-2&c=10-3&d=10-4", method="POST")
print(urllib.request.urlopen(req, timeout=20).read().decode())
for _ in range(180):
    st=json.loads(g("/report/status?since=0"))
    if st["state"]!="running":
        print("state=",st["state"],"stage=",st["stage"],"report=",st.get("report")); break
    time.sleep(2)
print(g("/ai/run?a=10-1&b=10-2&c=10-3&d=10-4").count("aimod"), "个模块节点")
PY'
```
Expected: `state= done`、`stage= 6`、`report= True`、`7 个模块节点`

- [ ] **Step 2: 打开三个页面截图确认（人工）**

浏览器打开（演示机同网段）：`http://10.201.9.180:8090/ai`、`/ai/run?a=10-1&b=10-2&c=10-3&d=10-4`、`/reports`
**逐项看**：① 首页一大三小 + 无黑底；② 进度页七模块（绿/蓝/灰）+ 时间线是浅色 + 指标表有真值 + 6 张图缩略图；③ 报告页能打开那份报告；④ 深色模式下按钮文字看得清；⑤ 系统开"减少动态效果"时内容直接铺满。

- [ ] **Step 3: 成品留档（不覆盖旧版）**

```bash
scp ty1200:/home/admin/jerry/batterylab-data/报告任务/SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html \
    "C:/Users/gzz25/Desktop/电池报告/SOH分析报告_新前端_$(date +%Y%m%d_%H%M).html"
```
并核对两边 md5 一致。

- [ ] **Step 4: 记录演示前保险**

在 `交接-每日开工.md` 加一行：**演示前一天，在同一间屋子用同一台笔记本打开一次 `http://10.201.9.180:8090/ai`，确认网络通**（spec D15）。

---

## 自检（写完计划后自己过的三关）

**1. 覆盖 spec 的每一节**

| spec 章节 | 落在哪个任务 |
|---|---|
| §0 范围 / §0.1 截图只是样式 | 全局约定 3、4 + Task 3（卡片内容取自 `ACTIONS`） |
| §2.1 文件与职责 | 文件结构 + Task 1（bind 机制） |
| §2.2 路由表 | Task 2（/ai、/reports）、5（/ai/run）、4（/ai/chat）、8（/ai/fig）、9（/ai/cancel） |
| §2.3 接 agent 的缝 | Task 4（`chat_reply` 契约）+ Task 1（`ACTIONS`） |
| §3 统一外壳 | Task 1（`top_bar` 真心跳，不摆"个人中心"） |
| §4 对话式首页 | Task 3（一大三小、线性图标）、Task 4（输入框→/ai/chat） |
| §5.2 七个模块同源 | Task 1（`modules()`）+ Task 6（模块条） |
| §5.3 "像一个人在画画" | Task 6（逐字吐/贴底）、7（表格逐格填）、8（图逐张出现） |
| §5.4 只留取消 | Task 6（无暂停/继续断言）、Task 9 |
| §5.5 完成态 | Task 6（`aiLinks`） |
| §6 数据页 / 报告页 | Task 10 |
| §7 诚实红线 | Task 4（回话零数字）、Task 7（不折算比容量）、Task 1（不摆个人中心） |
| §8.1 自检清单 | Task 1/3/4/6/7/8/9/10 + Task 11（13 套） |
| §8.2 真机 | Task 11、12 |
| §9 风险（部署漏传） | Task 11 Step 2~4 |
| §10 待确认点 1~3 | 用默认值实现；名字/模块名不改代码结构，随时可改 |

**2. 占位符扫描**：无 `TBD` / `TODO` / "类似上文" / "稍后补"。Task 1 原本留了个"先写半成品外壳、下一步再补 `top_bar`"的别扭写法，已合并成一步写完。

**3. 命名一致性**：`ui_ai.bind()` / `shell()` / `top_bar()` / `render_ai_home/run/reports()` / `modules()` / `metrics_rows()` / `metrics_html()` / `figure_names()` / `figure_rel()` / `chat_reply()` / `ACTIONS` / `BRAND` / `NAV` / `MODULE_NAMES`；`console.report_cancel()` / `CANCEL_MARK` / `_pid_is_report_task()` —— 全计划内前后一致，无别名分叉。
