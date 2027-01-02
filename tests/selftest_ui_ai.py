#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ui_ai.py 的离线测试。复用 selftest_console 的 Checker 与相对路径常量。"""
import inspect
import json
from datetime import datetime, timedelta
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR, LOGS_DIR)  # noqa: E402

# 测试隔离：显式创建一份**临时 token**（不再用"文件不存在=fail-open"的旧夹具）。
# 必须在 import console 之前设置：mcp_auth 在 import 时就算好 TOKEN_FILE。
# /mcp 请求都带这个测试头；假 QwenPaw 的注册也带同一测试头，不碰生产 config/token。
_UI_AI_TEST_TOKEN = "ui-ai-test-token-0123456789abcdef"
_UI_AI_TOKEN_DIR = Path(tempfile.mkdtemp(prefix="ui_ai_mcp_token_"))
_UI_AI_TOKEN_PATH = _UI_AI_TOKEN_DIR / ".mcp_token"
_UI_AI_TOKEN_PATH.write_text(_UI_AI_TEST_TOKEN + "\n", encoding="utf-8")
os.environ["MCP_TOKEN_FILE"] = str(_UI_AI_TOKEN_PATH)
# ★ 批次 7：写认证独立临时 token（真实 config 不碰；写请求带 X-Lab-Write-Token）。
_UI_AI_WRITE_TOKEN = "ui-ai-write-token-0123456789abcdef"
_UI_AI_WRITE_TOKEN_PATH = _UI_AI_TOKEN_DIR / ".console_write_token"
_UI_AI_WRITE_TOKEN_PATH.write_text(_UI_AI_WRITE_TOKEN + "\n", encoding="utf-8")
os.environ["WRITE_TOKEN_FILE"] = str(_UI_AI_WRITE_TOKEN_PATH)

import console
import grid_live
import ui_ai
from selftest_console import (Checker, DATA, SHARE, free_port, get, get_full,
                              make_fake_data, make_fake_share)

BAR = "=" * 66


def _dark_blocks(css: str) -> str:
    """取出所有 `@media (prefers-color-scheme:dark){…}` 的**块内**内容（大括号配对）。

    ★ 必须收进块内再断言：以前是从标记之后一直扫到整段尾部（含 <body>），
      那样子样 `--bg`/`--ink` 就算被挪到 media 块外也照样绿。
    """
    marker = "@media (prefers-color-scheme:dark)"
    out, i = [], 0
    while True:
        k = css.find(marker, i)
        if k < 0:
            return "".join(out)
        j = k + len(marker)          # 指向 '{'
        depth = 0
        while j < len(css):
            if css[j] == "{":
                depth += 1
            elif css[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        out.append(css[k + len(marker) + 1:j])
        i = j + 1


def start_server(port: int, env: dict | None = None):
    # ★ 传**绝对路径**：真机上 --share-dir 就是绝对路径，而假入口脚本是被 bash 直接执行的，
    #   相对路径（且带反斜杠）在 Git-Bash 下找不到文件 —— 用绝对路径才与真机同形。
    # ★ MCP token：显式临时 token（不再用不存在文件做 fail-open）；请求要带测试头。
    _UI_AI_TOKEN_PATH.write_text(_UI_AI_TEST_TOKEN + "\n", encoding="utf-8")
    _UI_AI_WRITE_TOKEN_PATH.write_text(_UI_AI_WRITE_TOKEN + "\n", encoding="utf-8")
    _env = {"MCP_TOKEN_FILE": str(_UI_AI_TOKEN_PATH),
            "WRITE_TOKEN_FILE": str(_UI_AI_WRITE_TOKEN_PATH)}
    _env.update(env or {})
    return subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"), "--data-dir", str(DATA.resolve()),
         "--share-dir", str(SHARE.resolve()), "--port", str(port)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=dict(os.environ, **_env))


def wait_up(base: str) -> bool:
    for _ in range(50):
        try:
            if get(base + "/health")[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


# ---------------------------------------------------------------------------
# 假入口脚本：让 POST /ai/run 能**真跑完**，而完全不碰真机。
#
# report_start() 会去 share_dir 找 `换通道出报告.sh` 并执行它。我们在**测试夹具**里
# 放一个同名脚本，只 echo 出真实的阶段标记就退出 —— 于是：
#   · 起任务、状态机、阶段推进、日志轮询、取消 —— 全都能真测；
#   · 一次都不会 ssh、不会调模型、不会覆盖报告产物。
# ⚠ 标记串必须与 console.REPORT_STAGES 对得上（否则阶段推进测不出来）——
#   所以标记**直接从 console.REPORT_STAGES 生成**，不再手抄第三份副本（抄三份必漂移）。
# ---------------------------------------------------------------------------
# ★ 哨兵：假脚本**被执行过**才会 touch 出这个文件。放在夹具目录里（不放仓库根），
#   用来直接回答"这次非法请求到底有没有把进程起起来" —— 光看状态是看不出来的
#   （假脚本毫秒级跑完，真起了也会很快变成 done，那种断言等于没测）。
SENTINEL = (SHARE / "换通道出报告.sh.ran").resolve()


def add_fake_entry(delay: float = 0.0) -> None:
    """写假入口脚本。delay>0 时**分段 sleep**，让任务撑住够久（Task 9「跑到一半取消」要用）。

    ★ 分段而不是一次 sleep：这样中间会持续吐阶段标记，进度能真推进。
    """
    SHARE.mkdir(parents=True, exist_ok=True)
    SENTINEL.unlink(missing_ok=True)      # 每次都从"没跑过"干净开始
    marks = [m for m, _ in console.REPORT_STAGES]
    lines = ["#!/bin/sh", f"touch '{SENTINEL}'"]     # ★ 脚本一开头就留痕（Task 9 靠它）
    step = (delay / max(1, len(marks))) if delay else 0.0
    for mk in marks:
        lines.append(f"echo '{mk}'")
        if step:
            lines.append(f"sleep {step:.2f}")
    lines.append("exit 0")
    script = SHARE / "换通道出报告.sh"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # ★ Linux 上 report_start 是直接执行 "$1"（脚本路径）——**必须有可执行位**，
    #   否则 bash 抛 Permission denied、假脚本根本不会跑（Windows 上 chmod 只切只读位，无害）。
    try:
        os.chmod(script, 0o755)
    except OSError:
        pass


# report_paths() = data_dir.parent / "logs" —— 从 DATA 推，别再依赖"CWD 恰好在仓库根"
# （start_server 传的是绝对 --data-dir，相对路径 logs/… 只在 CWD 巧合时才指同一个文件）。
_LOGS = DATA.resolve().parent


def _clear_report_state() -> None:
    """清掉报告任务的 logs/。

    ★ 不清的话，上一次跑剩的 state（done）会让"没起进程"这类断言**先天为真**；
      而假脚本毫秒级跑完，真起了也会立刻变 done —— 一样测不出来。
    ★ 带重试：刚判完 done 时子进程可能还攥着日志（Windows 会 PermissionError）。
      重试用尽也只是留着文件继续跑 —— 让断言红，不要让整套测试崩。
    """
    for name in ("报告生成.log", "报告生成.json"):
        p = _LOGS / "logs" / name
        for _ in range(20):
            if not p.exists():
                break
            try:
                p.unlink()
                break
            except OSError:
                time.sleep(0.1)


def _write_running_state(pid: int) -> None:
    """造一个"真的有任务在跑"的状态文件 —— 让 report_state 真返回 running。

    ★ 不造的话，取消相关的断言会因为函数在第一步（"没有任务"）就 return 而**恒真**
      （那正是"从结果上看不出来"的一类假绿）。
    ★ pid 给 `os.getpid()`（本测试进程）时它确实活着 → report_state 认它 running。
    """
    log_p, state_p = console.report_paths(DATA)
    log_p.parent.mkdir(parents=True, exist_ok=True)
    state_p.write_text(json.dumps({
        "state": "running", "pid": int(pid), "ch_a": "10-1", "ch_b": "10-2",
        "started_at": "2026-01-01T00:00:00"}, ensure_ascii=False), encoding="utf-8")


def _killpg_quiet(pid: int, sig) -> None:
    """给**我们自己起的夹具任务**收尾用（只对夹具的 pid，绝不对不相干的进程）。"""
    try:
        if hasattr(os, "killpg"):
            os.killpg(pid, sig)
        else:
            os.kill(pid, sig)
    except OSError:
        pass


def post(url: str) -> tuple[int, str]:
    """POST 一个小工具（起任务用；注意本文件里**只有**它会产生副作用）。"""
    req = urllib.request.Request(
        url, method="POST", data=b"",
        headers={"X-Lab-Write-Token": _UI_AI_WRITE_TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _json_of(s: str):
    """解析失败返回 None —— 让断言红，而不是把整套测试打崩（接口退回 HTML 时）。"""
    try:
        return json.loads(s)
    except ValueError:
        return None


def no_md_asterisks(html: str) -> bool:
    """正文里不许出现裸 `**`（项目纪律 B8：Markdown 加粗没被渲染，会原样显示）。

    ★ 只看**正文**：`<style>`/`<script>` 里的 `**` 是注释与字符串，不显示。
      （2026-10-15 自己写说明行时又写了一次 `**当前**`，真机上就那样显示出来了。）
    """
    t = re.sub(r"<style[\s\S]*?</style>", "", html)
    t = re.sub(r"<script[\s\S]*?</script>", "", t)
    return "**" not in t


def test_shell() -> int:
    c = Checker()
    print(BAR); print("① 统一外壳"); print(BAR)
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    c.ok(home.startswith("<!doctype html>"), "整页 HTML（不是片段）")
    c.ok(ui_ai.BRAND in home, f"页头有平台名 {ui_ai.BRAND}")
    c.ok("class='ainav'" not in home, "★ 顶部导航取消了（用户 2026-10-15 拍板）")
    c.ok("<a class='aibrand' href='/'" in home, "★ 平台名/校徽可点回平台首页")
    _sub = ui_ai.render_reports(DATA, SHARE).decode("utf-8")
    c.ok("<a class='aiback' href='/'>← 返回</a>" in _sub, "★ 子页有「← 返回」")
    c.ok("class='aiback'" not in home, "首页自己不要「← 返回」")
    c.ok(home.count("data:image/png;base64,") == 1, "★ 校徽整页只内嵌一份")
    c.ok("个人中心" not in home, "★ 没有假「个人中心」")
    c.ok("<footer" in home and "河海大学" in home, "页脚仍在")
    c.ok("只读界面" not in home.split("<footer", 1)[-1],
         "★ 页脚不再写「只读界面」（用户 2026-10-26 要求删掉）")
    # 待确认条是 flex 容器，会把 hidden 的 display:none 盖掉 —— 空壳会显示成一条蓝框长条
    c.ok(".aiconfirm[hidden],.aiconfirm:empty{display:none}" in home,
         "★ 空的待确认条不再渲染成一条蓝框长条")
    c.ok("#aiquick{border-top:1px solid var(--line)" in home,
         "★ 对话框与「快捷操作」之间改为一根细线")
    # ★ 两个入口必须跳到同一个带参数的进度页：按钮和对话确认都走 aiRunHref()
    c.ok(home.count("aiRunHref(") >= 3,
         "★ 按钮与对话确认共用同一个进度页地址拼法（定义 + 两处调用）")
    c.ok('window.location.href = "/ai/run"' not in home,
         "★ 对话确认不再跳裸 /ai/run（那会丢掉四个通道）")
    # 没 bind() 时必须明确报错，而不是到渲染时才莫名其妙地崩
    import ui.shell as ui_shell
    saved, ui_shell._C = ui_shell._C, None
    try:
        try:
            ui_ai.render_ai_home(DATA, None); c.ok(False, "没 bind 却没报错")
        except RuntimeError:
            c.ok(True, "★ 没 bind() → 当场 RuntimeError")
    finally:
        ui_shell._C = saved
    c.ok(ui_ai._esc("<b>&'") == "&lt;b&gt;&amp;&#x27;", "★ _esc 转义 < & '")
    # ★ extra_css 真的生效：页面专属 CSS 被拼到外壳样式之后带上
    _probe = ui_ai.shell(DATA, "t", "/ai", "<p>x</p>",
                         extra_css="<style>.zz-probe{color:red}</style>").decode("utf-8")
    c.ok(".zz-probe{color:red}" in _probe and "</html>" in _probe,
         "★ shell(extra_css=…) 真的把页面专属 CSS 带上了")
    return c.report()


def test_modules() -> int:
    c = Checker()
    print(BAR); print("② 模块表与真实阶段一一对应"); print(BAR)
    mods = ui_ai.modules()
    real = [m for m, _ in console.REPORT_STAGES]
    c.ok([m for m, _ in mods] == real, "★ 标记逐个来自 REPORT_STAGES 且顺序一致", str(mods))
    # ★ 钉住具体映射：错配时这两条会当场红（旧写法是恒真的，等于没测）
    c.ok(dict(mods).get("✓ 报告工程已同步") == "检查运行环境",
         "第一条：工程同步 → 检查运行环境（说人话版）")
    c.ok(dict(mods).get("── ② AI 撰写判断类章节") == "大模型撰写分析结论",
         "大模型那一步的名字钉住了")
    c.ok(len(mods) == len(real), f"模块数一致（{len(mods)}）")
    # ★ 标记对不上时必须当场报错，不许静默
    old = console.REPORT_STAGES
    try:
        console.REPORT_STAGES = old + [("── ⑨ 新加的一步", "某步")]
        try:
            ui_ai.modules(); c.ok(False, "插了一步却没报错（应当 ValueError）")
        except ValueError:
            c.ok(True, "★ 插了一步 → 当场 ValueError（不会静默配错）")
    finally:
        console.REPORT_STAGES = old
    return c.report()


def test_family_shell() -> int:
    """㊴ 双家族外壳：切换、侧栏、8095 离线提示（门户页已下线）。"""
    c = Checker()
    print(BAR); print("㊴ 家族外壳"); print(BAR)
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    c.ok("famtab" in home and "famlink" in home, "★ 家族页有顶部切换与侧栏")
    c.ok("href='/neware/data'" in home, "★ 侧栏第一节指向数据集")
    dh = ui_ai.render_donghua(DATA, SHARE, None, None).decode("utf-8")
    links = re.findall(r"class='famlink[^']*' href='([^']+)'", home)
    c.ok(links[:4] == ["/neware", "/neware/grid", "/neware/data", "/neware/reports"],
         "★ 新威侧栏顺序：智能问答 / 运行台 / 数据集 / 报告库", str(links))
    c.ok("进行中的测试" not in home and ">运行台<" in home,
         "★ 新威侧栏把「进行中的测试」改名为「运行台」")
    dh_links = re.findall(r"class='famlink[^']*' href='([^']+)'", dh)
    c.ok(dh_links[:4] == ["/donghua/chat", "/donghua/workbench",
                          "/donghua", "/donghua/reports"],
         "★ 东华侧栏顺序与窗口一致：智能问答 / 运行台 / 数据集 / 报告库",
         str(dh_links))
    dchat = ui_ai.render_donghua_chat(DATA).decode("utf-8")
    c.ok("东华 · 智能问答" in dchat and "即将接入" not in dchat
         and "暂未接入" not in dchat and "id='dhq'" in dchat
         and "data-dhq" in dchat and "famlink on' href='/donghua/chat'" in dchat,
         "★ 东华智能问答是完整界面（无占位字样，带示例问题）")
    rj = ui_ai.render_donghua_reports(DATA, SHARE, [
        {"id": "j1", "dataset_name": "PBSF", "status": "done", "created": "10-22 20:44"}
    ]).decode("utf-8")
    c.ok("打开报告" in rj and "/api/jobs/j1/report" in rj,
         "★ 东华报告库列出已完成任务并给出打开入口")
    c.ok("PDF 本期未启用" not in rj,
         "★ 东华报告库不再挂「PDF 本期未启用」提示条（用户 2026-10-26 要求删掉）")
    ro = ui_ai.render_donghua_reports(DATA, SHARE, None).decode("utf-8")
    c.ok("表征服务未启动" in ro, "★ 8095 离线时东华报告库给人话")
    c.ok("表征服务未启动" in dh and "dh_service.sh start" in dh,
         "★ 8095 离线时给出人话与启动命令")
    cat = {"summary": {"scanned_at": "x", "files": 1, "roots": 1},
           "roots": [{"type": "CV", "root": "CV/a", "files": 1, "bytes": 10}]}
    pv = {"roles": [{"key": "cv:STD", "label": "CV STD", "rel": "CV/a/1.dat"}],
          "missing": [], "readiness": {"ready": True, "remaining_s": 0, "reasons": []}}
    dh2 = ui_ai.render_donghua(DATA, SHARE, cat, [], form={"cv": "CV/a"},
                               preview=pv).decode("utf-8")
    c.ok("action='/donghua/preview'" in dh2 and "action='/donghua/build'" in dh2,
         "★ 数据集页有「预检」与「保存」两个表单")
    c.ok("可保存数据集" in dh2, "★ 预检通过且已稳定时出现可保存提示")
    c.ok("活性物质质量 mg" in dh2 and "硬碳质量" not in dh2,
         "★ 东华表单把「硬碳质量」改成「活性物质质量」")
    c.ok("STD vs 1% PBSF" not in dh and "STD vs 1% PBSF" not in dh2,
         "★ 东华页不再写「STD vs 1% PBSF」")
    _idx = (DONGHUA_DIR / "app/static/index.html").read_text(encoding="utf-8")
    _js = (DONGHUA_DIR / "app/static/app.js").read_text(encoding="utf-8")
    c.ok("STD vs 1% PBSF" not in _idx and "PBSF 对比" not in _idx,
         "★ 8095 工作台的对比文案已撤")
    c.ok("活性物质质量 (mg)" in _idx and "样品质量 (mg)" not in _idx,
         "★ 8095 工作台也改成「活性物质质量」")
    c.ok("PBSF 对比报告" not in _js and "分析报告" in _js,
         "★ 8095 工作台报告标题不再写 PBSF 对比")
    dsw = [{"id": "pbsf_compare", "name": "PBSF 对比报告", "files": 30}]
    jobs = [{"id": "j1", "status": "running", "dataset_name": "PBSF 对比报告"}]
    wb = ui_ai.render_donghua_workbench(DATA, dsw, jobs).decode("utf-8")
    c.ok("action='/donghua/workbench/start'" in wb
         and "/donghua/workbench/frame?job=j1" in wb and "<iframe" in wb,
         "★ 运行台嵌在平台外壳里（iframe + 平台侧栏）")
    c.ok("famlink on' href='/donghua/workbench'" in wb,
         "★ 东华侧栏新增「运行台」并高亮")
    c.ok("电化学表征数据集" in wb and "PBSF 对比报告" not in wb,
         "★ 运行台显示名不再出现 PBSF 对比报告")
    c.ok("演示模式" not in wb and "value='run'" in wb,
         "★ 运行台只剩「生成报告」，演示模式按钮已去掉（用户 2026-10-26）")
    c.ok(".dhworkbar .btn{" in wb and "background:var(--accent)" in wb.split(".dhworkbar .btn{", 1)[-1].split("}", 1)[0],
         "★ 生成报告（button 提交）与页面上其他按钮同款外观")
    return c.report()


def test_routes() -> int:
    c = Checker()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    # 测试进程固定指向一个不存在的总闸，不依赖盒子当前是否为演示打开控制。
    disabled_enable = (DATA / "_control_disabled").resolve()
    if disabled_enable.exists():
        disabled_enable.unlink()
    proc = start_server(port, env={"CONTROL_ENABLE_FILE": str(disabled_enable)})
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("③ 路由：/ai 通了吗"); print(BAR)
        code, home = get(base + "/ai")
        c.ok(code == 200, "/ai 返回 200", str(code))
        c.ok(ui_ai.BRAND in home, "/ai 页头有平台名")
        c.ok("快捷操作" in home and 'data-action=' in home,
             "/ai 真的渲染了 ui_ai 的首页（不是 404 兜底页）")
        code2, home2 = get(base + "/neware/data")
        c.ok(code2 == 200 and "27-188-10-1" in home2
             and '<header class="ui-topbar">' in home2,
             "旧 /neware/data 兼容页仍列数据集（已套 v2 外壳）")
        code3, grid = get(base + "/neware/grid")
        c.ok(code3 == 200 and "新威电池测试" in grid,
             "★ 旧 /neware/grid 重定向到 v2 设备页（看板内容还在）", str(code3))
        c.ok('<header class="ui-topbar">' in grid and "<aside class=\"ui-rail\"" in grid
             and "gridpage" in grid,
             "★★ 看板在 v2 外壳内（顶栏 + 统一侧栏 + 看板片段）")
        code_s, start_page = get(base + "/neware/grid/start?channel=10-7")
        c.ok(code_s == 200 and "启动实验" in start_page
             and start_page.count('class="step-panel"') == 4
             and "工步号" in start_page,
             "★ 启动页从 ?channel= 进入，4 步框架", str(code_s))
        c.ok('<header class="ui-topbar">' in start_page
             and "<aside class=\"ui-rail\"" in start_page
             and "famwrap" not in start_page,
             "★★ 启动页套 v2 外壳（顶栏 + 统一侧栏）")
        c.ok('id="startBtn"' in start_page and "确认启动（未使能）" in start_page,
             "★ 设备命令未使能时确认启动按钮禁用")
        code_bad, bad = get(base + "/neware/grid/start?channel=10-9")
        c.ok(code_bad == 400 and "通道参数无效" in bad,
             "★★ 非法通道参数返回 400，不误开启动页", str(code_bad))
        code4, cfg = get(base + "/neware/grid/api/config")
        try:
            _cfg = json.loads(cfg)
        except Exception:
            _cfg = {}
        c.ok(code4 == 200 and _cfg.get("controlEnabled") is False
             and len(_cfg.get("channels") or []) == 8,
             "★★ 看板 API 只读（controlEnabled=false、八通道）", cfg[:120])
        c.ok(_cfg.get("refreshMs") == 1000 and _cfg.get("source") == "collector",
             "★ 看板按 1 秒读采集器快照（refreshMs=1000）", cfg[:120])
        c.ok("GridService" not in inspect.getsource(console.Handler),
             "★★ 平台进程不再实例化 GridService（502 只由采集器连接）")
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        fresh_rows = [dict(grid_live.empty_snapshot(key), status="running",
                           deviceStatus="working", testId="247", volt=3.42,
                           curr=-0.2, cap=1.5, eng=2.4, cycleId="55",
                           stepType="rest", stepTimeS=143.9, updateAt=stamp)
                      for key in grid_live.LIVE_CHANNELS]
        grid_live.write_snapshot(DATA, fresh_rows)
        code5, body5 = get(base + "/neware/grid/api/battery-list")
        try:
            live = json.loads(body5)
        except Exception:
            live = []
        c.ok(code5 == 200 and len(live) == 8
             and live[0]["channel"] == grid_live.LIVE_CHANNELS[0]
             and live[0]["status"] == "running"
             and live[0]["testId"] == "247" and live[0]["volt"] == 3.42,
             "★★ 看板接口读采集器快照（不连设备也拿到八通道实测值）", body5[:160])
        c.ok(all(row.get("stale") is False for row in live),
             "新鲜的采集器快照不算过期")
        c.ok(live and live[0].get("stepTimeS") == 143.9,
             "★ 快照带工步时间（relativetime 秒）", str(live[0].get("stepTimeS")))
        c.ok("容量保持率" in grid and "圈数" in grid and "stepTimeS" in grid
             and "电流 CURR" not in grid,
             "★ 通道卡 2×2 指标：电压/容量/保持率/圈数（工步时间在测试号行）")
        c.ok("<h2>通道实时信息</h2>" in grid and "<h2>实时格子</h2>" not in grid,
             "★ 看板区块标题叫「通道实时信息」")
        code7, frame = get(base + "/donghua/workbench/frame")
        c.ok(code7 == 200 and '<body class="embed">' in frame
             and "/donghua/workbench/static/app.css" in frame
             and 'href="/static/' not in frame and 'src="/static/' not in frame,
             "★★ 东华运行台 iframe 走平台同源静态资源（无混合内容）", str(code7))
        code8, djs = get(base + "/donghua/workbench/static/app.js")
        c.ok(code8 == 200 and 'const API_BASE = "/donghua/workbench"' in djs
             and 'API_BASE + "/api/' in djs,
             "★★ 东华 SPA 的 API 已改写到平台同源前缀", str(code8))
        code9, dchat = get(base + "/donghua/chat")
        c.ok(code9 == 200 and "东华 · 智能问答" in dchat
             and "famlink on' href='/donghua/chat'" in dchat,
             "★ /donghua/chat 返回统一的问答占位页", str(code9))
        code10, ctlcfg = get(base + "/neware/grid/api/control/config")
        try:
            _ctl = json.loads(ctlcfg)
        except Exception:
            _ctl = {}
        c.ok(code10 == 200 and _ctl.get("enabled") is False
             and _ctl.get("channels") == ["27-188-10-1", "27-188-10-2",
                                           "27-188-10-3", "27-188-10-4",
                                           "27-188-10-5", "27-188-10-6",
                                           "27-188-10-7", "27-188-10-8"]
             and _ctl.get("expires_after_s") == 60,
             "★ 控制配置接口：未使能但返回 8 路白名单与过期时间", ctlcfg[:160])
        ctl_req = urllib.request.Request(
            base + "/neware/grid/api/control",
            data=json.dumps({"channel": "27-188-10-6", "action": "light_on",
                             "confirm": True,
                             "confirmChannel": "27-188-10-6"}).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "X-Lab-Write-Token": _UI_AI_WRITE_TOKEN}, method="POST")
        try:
            rctl = urllib.request.urlopen(ctl_req, timeout=5)
            c.ok(rctl.status in (400, 403), "★ 未使能时控制提交被拒", str(rctl.status))
        except urllib.error.HTTPError as e:
            c.ok(e.code in (400, 403), "★ 未使能时控制提交被拒", str(e.code))
        code11, ctlres = get(
            base + "/neware/grid/api/control/result?id=20990101-000000-aaaaaa")
        c.ok(code11 == 404, "★ 结果不存在返回 404，不造状态", str(code11))
        code_ss, sscfg = get(base + "/neware/grid/api/startstop/config")
        try:
            _ss = json.loads(sscfg)
        except Exception:
            _ss = {}
        c.ok(code_ss == 200 and _ss.get("enabled") is False
             and _ss.get("channels") == ["27-188-10-1", "27-188-10-2",
                                          "27-188-10-3", "27-188-10-4",
                                          "27-188-10-5", "27-188-10-6",
                                          "27-188-10-7", "27-188-10-8"]
             and _ss.get("expires_after_s") == 300
             and _ss.get("actions") == ["start", "stop", "continue", "pause"]
             and "StepManager" in (_ss.get("defaultRoot") or ""),
             "★ 启动/停止配置：默认未使能、8 路、300 秒过期", sscfg[:160])
        ss_req = urllib.request.Request(
            base + "/neware/grid/api/startstop",
            data=json.dumps({
                "channel": "27-188-10-7", "action": "start", "confirm": True,
                "confirmChannel": "27-188-10-7",
                "stepFile": r"D:\Program Files\NEWARE\BTSClient80\StepManager\Template\a.xml",
                "barcode": "HH-1"}).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "X-Lab-Write-Token": _UI_AI_WRITE_TOKEN}, method="POST")
        try:
            rss = urllib.request.urlopen(ss_req, timeout=5)
            c.ok(rss.status in (400, 403), "★ 未使能时启动提交被拒", str(rss.status))
        except urllib.error.HTTPError as e:
            c.ok(e.code in (400, 403), "★ 未使能时启动提交被拒", str(e.code))
        code_ss2, ssres = get(
            base + "/neware/grid/api/startstop/result?id=20990101-000000-aaaaaa")
        c.ok(code_ss2 == 404, "★ 设备命令结果不存在返回 404", str(code_ss2))
        code_sp, sp = get(
            base + "/neware/grid/api/startparams?channel=27-188-10-8")
        c.ok(code_sp == 404 and "没有通过平台启动的记录" in sp,
             "★ 没有启动记录时返回 404，不造参数", str(code_sp))
        code_sp2, _sp2 = get(
            base + "/neware/grid/api/startparams?channel=27-188-10-9")
        c.ok(code_sp2 == 400, "★ 启动参数接口拒绝白名单外通道", str(code_sp2))
        c.ok("initControlMenu" in grid and "contextmenu" in grid
             and 'role="menuitem"' in grid and "ch-more" in grid
             and "ch-ctl" in grid and "ctlState" in grid,
             "★ 8 张通道卡共用同一右键控制菜单")
        c.ok("ctl-card" not in grid and "控制实验通道" not in grid,
             "★ 不再有独立的控制实验通道区")
        c.ok("light_on" in grid and "light_off" in grid
             and "clearflag" in grid and "resetalarm" in grid,
             "★ 菜单里的低风险动作仍是四个")
        c.ok("预约暂停" in grid and "接续" in grid
             and "/neware/grid/start?channel=" in grid
             and "ctlAsk(ch, 'start'" not in grid
             and "window.confirm(" not in grid,
             "★ 启动跳配置页；停止/接续/预约暂停走设备命令队列")
        old_stamp = (datetime.now().astimezone()
                     - timedelta(seconds=120)).isoformat(timespec="seconds")
        grid_live.write_snapshot(DATA, fresh_rows, updated_at=old_stamp)
        code6, body6 = get(base + "/neware/grid/api/battery-list")
        stale = json.loads(body6)
        c.ok(code6 == 200 and len(stale) == 8
             and all(row["stale"] and row["status"] == "offline" for row in stale),
             "★★ 采集器停写超过 30 秒 → 看板按离线显示", body6[:160])
        c.ok("过期" in (stale[0].get("message") or ""),
             "过期提示写明采集器最近一次读取时间", str(stale[0].get("message")))
        grid_live.write_snapshot(DATA, fresh_rows)
        req = urllib.request.Request(
            base + "/neware/grid/api/channels/27-188-10-1/stop",
            data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        try:
            r = urllib.request.urlopen(req, timeout=5)
            c.ok(r.status in (404, 405), "★★ 控制路由不存在（POST 控制被拒）", str(r.status))
        except urllib.error.HTTPError as e:
            c.ok(e.code in (404, 405), "★★ 控制路由不存在（POST 控制被拒）", str(e.code))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_home() -> int:
    c = Checker()
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    print(BAR); print("④ 对话式首页"); print(BAR)
    c.ok(f"<h1>{ui_ai.BRAND}</h1>" in home, "★ 大标题里就是平台名（不是别处碰巧有）")
    c.ok(ui_ai.SUB in home, "有一句平台定位")
    c.ok("id='aigq'" in home and "请输入您的问题或指令" in home, "有输入框 + 提示语")
    c.ok("id='aisend'" in home and "➤" in home and "border-radius:50%" in home,
         "发送按钮在（圆形 + ➤）")
    # ★ 任务列表改版（2/5）：左侧任务列表迁到任务页 #rail-list（旧 #aisessions 已下线）
    from ui.pages import qa as ui_qa
    qa_shell = ui_qa.render(DATA, SHARE).decode("utf-8")
    dangerous_prefill = "</textarea><script>window.pwned=1</script>&+问题"
    qa_prefilled = ui_qa.render(DATA, SHARE, initial_question=dangerous_prefill).decode("utf-8")
    c.ok('data-route-prefill="0"' in qa_shell
         and 'data-route-prefill="1"' in qa_prefilled
         and "&lt;/textarea&gt;&lt;script&gt;window.pwned=1&lt;/script&gt;&amp;+问题" in qa_prefilled
         and dangerous_prefill not in qa_prefilled,
         "★ HTML 将路由预填安全放入 textarea，且脚本中不含原始用户内容", "")
    for _eid in ("rail-list", "rail-search", "rail-new"):
        c.ok(f'id="{_eid}"' in qa_shell, f"★ 任务页左栏任务组元素 #{_eid} 在", "")
    c.ok('id="qa-page"' in qa_shell and 'class="qa-page new"' in qa_shell
         and 'id="qa-head"' in qa_shell and 'id="qa-empty"' in qa_shell,
         "★ 任务页两态骨架（new 态 + 标题/空态）在", "")
    # ★ P2 批 2：上下文环空壳 —— 在 #aihealth 之后、输入框之前（拿不到就写「未知」）
    c.ok("class='aictx' id='aictx' hidden" in home,
         "★ 上下文环空壳 #aictx 在（默认 hidden）", "")
    _ba = home[home.index("<body"):]
    c.ok(_ba.index("id='aihealth'") < _ba.index("id='aictx'") < _ba.index("id='aigq'"),
         "★ 上下文环排在助手状态之后、输入框之前", "")
    c.ok("快捷操作" in home, "有「快捷操作」区")
    # ★ 顺序（用户 2026-10-16 反馈）：回话区必须**紧挨着输入框**、在"快捷操作"**之前** ——
    #   原来它在四张卡下面，回答看着像卡片的脚注。取值一律在 <body> 之后（CSS 里有同名选择器）。
    _b = home[home.index("<body"):]
    _i_msg, _i_quick = _b.index("id='aimsg'"), _b.index("id='aiquick'")
    c.ok(_i_msg < _i_quick,
         "★ 回话区排在「快捷操作」之前（回答落在输入框正下方）",
         f"aimsg@{_i_msg} vs aiquick@{_i_quick}")
    for a in ui_ai.ACTIONS:
        c.ok(a["title"] in home, f"卡片「{a['title']}」在首页")
        c.ok(f"data-action='{a['id']}'" in home, f"卡片带 data-action='{a['id']}'")
    c.ok(home.count("data-action=") == len(ui_ai.ACTIONS),
         f"卡片数 == ACTIONS 条数（{len(ui_ai.ACTIONS)}）")
    # 计数必须带引号收口：CSS 里也有 `.aicardmain`/`.aicard` 选择器，
    # 直接数裸串会恒 >1（所以一律数 `class='…'`）。
    c.ok(home.count("class='aicardmain'") == 1, "★ 主卡只有一张（一大三小）")
    c.ok(home.count("class='aicard'") == len(ui_ai.ACTIONS) - 1, "★ 三张小卡")
    c.ok(("去生成报告" in home or "开始分析" in home), "主卡有生成报告入口")
    c.ok("#0f1720" not in home, "★ 首页没有黑底")
    c.ok("stroke='currentColor'" in home and "aiico" in home,
         "★ 线性 SVG 图标（stroke 走 currentColor）+ 圆角方形浅底 .aiico")
    c.ok("border-radius:8px" in home, "图标底是圆角方形（不是圆点）")
    # ⚠ 一定要在 <body> 之后取值：CSS 在 <head>，而选择器名里就有 .aihero/.aiqtip，
    #   在整页上 index() 会先命中 CSS，顺序断言永远不可能成立（踩过一次）。
    _body = home[home.index("<body"):]
    _idx = [_body.index(x) for x in ("aihero", "id='aigq'", "aiqtip", "快捷操作",
                                     "class='aicardmain'")]
    c.ok(_idx == sorted(_idx),
         "★ 页面顺序：大标题 → 输入框 → 提示 → 快捷操作 → 卡片", str(_idx))
    _dark = _dark_blocks(home)
    c.ok("--bg:" in _dark and "--ink:" in _dark,
         "★ 深色模式给了整页底色与标题墨色（否则标题在白底上变白、看不见）")
    # 2026-12-11 主题改版：不再钉死某个色号（那会逼着换配色时改测试），
    # 改成从 :root 里读 --ink 的实际值，再断言它只出现一次 —— 断言的仍是原来那件事。
    _ink_m = re.search(r"--ink:(#[0-9a-fA-F]{6})", home)
    _ink = _ink_m.group(1) if _ink_m else ""
    c.ok(bool(_ink) and home.count(_ink) == 1,
         "★ 标题色只在 :root 里定义一次，其余一律 var(--ink)",
         f"{_ink} × {home.count(_ink)}" if _ink else "没找到 --ink")
    # 一大三小的对齐：大卡要撑满整行、三张小卡保持内容高度。
    # ⚠ 这条只是"防手滑改回去"的警戒线 —— 真正的效果（左右齐不齐、有没有留白）只能肉眼看：
    #   2026-10-15 真机截图才发现大卡比右列矮 85px、右下空一块。
    # ⚠ 只查 `.aicards{…}` 这条规则本身 —— 别拿整页找关键字：CSS 注释里也写着 align-items:start
    #   （第一版就这么写的，于是恒红，等于把注释当证据）。
    _cards = re.search(r"\.aicards\{[^}]*\}", home)
    # 2026-12-11 舒适度改版：gap 改走 --sp-3，不再钉死 10px。
    # 断言的仍是"大卡不设 align-items:start + 小卡列按内容高度排列"这两件事。
    _aside = re.search(r"\.aiside3\{[^}]*\}", home)
    c.ok(_cards is not None and "align-items:start" not in _cards.group(0)
         and _aside is not None and "display:grid" in _aside.group(0)
         and "align-content:start" in _aside.group(0),
         "★ 一大三小：大卡撑满整行、小卡保持内容高度（改了要重新肉眼验一遍）")
    return c.report()


def test_actions_for_text() -> int:
    """`actions_for_text`：**照一句话挑动作**（agent 那条路用它给指路按钮）。

    ★ 用户 2026-10-16 反馈："下面又有四个小按钮，难道不重复？" —— 原来是无条件给全部四条，
      和页面上"快捷操作"那四张卡重复。现在的规矩：**提到才给，没提到就不给**。
    """
    c = Checker()
    print(BAR); print("⑤之二 指路按钮：按回答正文挑（不是全给）"); print(BAR)
    ids = [a["id"] for a in ui_ai.ACTIONS]
    c.ok([a["id"] for a in ui_ai.actions_for_text("10-1 这颗电芯跑了 104 圈，末圈 0.5 mAh。")] == [],
         "★ 答完就没下文的 → 一条都不给", "")
    c.ok([a["id"] for a in ui_ai.actions_for_text("……去「数据」页看逐圈曲线。")] == ["data"],
         "★ 回答里指向数据页 → 只给「电池数据总览」", "")
    c.ok([a["id"] for a in ui_ai.actions_for_text("或者在首页点「生成 SOH 分析报告」获取更多信息。")] == ["report"],
         "★ 回答里指向生成报告 → 只给那一条", "")
    _two = [a["id"] for a in ui_ai.actions_for_text("去「数据」页看逐圈曲线，或点「生成 SOH 分析报告」。")]
    c.ok(_two == ["report", "data"],
         "★ 两条都提到 → 两条都给，顺序按登记表（稳定）", str(_two))
    c.ok(all(a["id"] in ids for a in ui_ai.actions_for_text("报告 数据 测试 下载 曲线 容量")),
         "动作永远出自我们自己的登记表（agent 决定不了）", "")
    c.ok([a["id"] for a in ui_ai.actions_for_text("")] == [],
         "空回答 → 不给按钮（不抛异常）", "")
    # ★ 用户截图里的误伤：答案里的「测试编号 282」含"测试"⇒ 冒出「进行中的测试」按钮。
    #   匹配前要先把这类**数据说明**摘掉（它们是在说数据，不是在指路）。
    _real = "10-1 目前跑了 111 圈（测试编号 282）。"
    c.ok([a["id"] for a in ui_ai.actions_for_text(_real)] == [],
         "★★ 只说数据（含「测试编号 282」）→ 不给任何指路按钮（别被「测试」二字误伤）",
         str([a["id"] for a in ui_ai.actions_for_text(_real)]))
    _mix = "10-1 跑了 111 圈（测试编号 282）。想看逐圈曲线可以去「数据」页。"
    c.ok([a["id"] for a in ui_ai.actions_for_text(_mix)] == ["data"],
         "★ 但真让你去数据页时仍给（摘掉的是数据说明，不是指路的话）",
         str([a["id"] for a in ui_ai.actions_for_text(_mix)]))
    return c.report()


def test_chat_contract() -> int:
    """★ 契约组：换 agent 后**这组必须继续全绿**（它只验结构，不验今天怎么指路）。"""
    c = Checker()
    print(BAR); print("⑤ 聊天契约（结构，换 agent 也不许变）"); print(BAR)
    ids = {a["id"] for a in ui_ai.ACTIONS}
    for q in ("生成一份报告", "看看电池数据", "哪些通道在跑", "上次的报告在哪",
              "最新的数据怎么样", "报告在哪", "查看测试", "随便聊聊", "", "   ",
              "asdf123"):
        r = ui_ai.chat_reply(q)
        c.ok(isinstance(r, dict) and set(r) == {"text", "actions"},
             f"「{q}」返回结构恰好 {{text, actions}}",
             str(set(r) if isinstance(r, dict) else r))
        c.ok(isinstance(r["text"], str) and r["text"], f"「{q}」text 是非空字符串")
        c.ok(all(set(a) == {"id", "title", "desc", "href"} for a in r["actions"]),
             f"「{q}」每个动作字段恰好 {{id,title,desc,href}}")
        c.ok({a["id"] for a in r["actions"]} <= ids,
             f"「{q}」动作 id 全在 ACTIONS 登记表里")
    return c.report()


def test_chat_routing() -> int:
    """★ 当前实现组：验**这个关键词路由器**的行为。
    换 agent 后**这一组应当整组重写或删除**（那时"指路规则"不存在了）。"""
    c = Checker()
    print(BAR); print("⑥ 关键词指路（当前实现，换 agent 后重写）"); print(BAR)
    for q, want in (("生成一份报告", "report"), ("看看电池数据", "data"),
                    ("哪些通道在跑", "live"), ("上次的报告在哪", "reports"),
                    ("最新的数据怎么样", "data"),      # 歧义：不许被「报告」抢
                    ("报告在哪", "reports"),           # ★ 结构性反转：看报告 ≠ 生成报告
                    ("有哪些报告", "reports"),
                    ("查看报告", "reports"),
                    ("查看测试", "live"),              # ★ 「查看」不许抢 live
                    ("查看进行中的测试", "live"),
                    ("看看运行台", "live"),
                    ("在跑的数据", "live")):
        r = ui_ai.chat_reply(q)
        c.ok(want in [a["id"] for a in r["actions"]], f"「{q}」指向 {want}")
        c.ok(len(r["actions"]) == 1, f"「{q}」命中后只给 1 个动作（不是一堆）")
    r0 = ui_ai.chat_reply("")
    c.ok(len(r0["actions"]) == len(ui_ai.ACTIONS), "空输入 → 给出全部动作")
    for q in ("生成一份报告", "电池状态好不好", "随便聊聊", "", "   ", "asdf123"):
        t = ui_ai.chat_reply(q)["text"]
        c.ok(re.search(r"\d", t) is None,
             f"★「{q}」的回话里没有任何数字（结构上不可能编数据结论）", t)
        c.ok(t and len(t) < 120, f"「{q}」回话是一句话，不是一篇文章")
    # ★ 自洽性：防将来随手改串（少一个 id = chat_reply 当场 KeyError → 路由 500）。
    #   这两条引用了 _RULES/_CHAT_SAY，属**当前实现**的细节 —— 换 agent 后这组要重写，
    #   所以从契约组（⑤）挪到这里（契约组必须"换 agent 后继续全绿"）。
    ids = {a["id"] for a in ui_ai.ACTIONS}
    c.ok({aid for aid, _ in ui_ai._RULES} <= ids,
         "★ _RULES 里的每个 id 都在 ACTIONS 登记表里")
    c.ok(set(ui_ai._CHAT_SAY) == {aid for aid, _ in ui_ai._RULES},
         "★ _CHAT_SAY 与 _RULES 一一对应（少一个就是 KeyError/500）")
    return c.report()


def test_chat_wired() -> int:
    """首页输入框必须真的接上 /ai/chat，且 Task 3 的过渡实现已被换掉。"""
    c = Checker()
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    print(BAR); print("⑦ 首页输入框接上聊天"); print(BAR)
    c.ok("fetch('/ai/chat?q='" in home, "★ 输入框真的去调 /ai/chat")
    c.ok("（问答接口由后面的任务接上）" not in home,
         "★ Task 3 的过渡文案已经消失（不许把过渡态忘在原地）")
    c.ok("\"<a class='aibtn2' href='\" +" in home,
         "★ 动作真的被拼成 <a class='aibtn2' href=…>（不是只存在字面量）")
    c.ok("aiEsc(" in home, "回话文本插入 DOM 前过了转义（防注入）")
    c.ok("aiStopTyping(" in home, "★ 发送/回话前都清旧定时器（连点两次不叠字）")
    c.ok("encodeURIComponent" in home, "参数做了 URL 编码")
    # ★ H3：聊天里「生成报告」的动作必须先带用户**确认四个通道** —— 锚点 '#pick' 由
    #   前端拦下默认跳转、改调 aiOpen() 打开浮层；裸 GET /ai/run 是空参、永远"准备中"。
    _rep = next(a for a in ui_ai.chat_reply("生成一份报告")["actions"] if a["id"] == "report")
    c.ok(_rep["href"] == "/neware/reports/new",
         "★ 聊天里 report 动作的 href 指向顶级生成报告页",
         _rep["href"])
    c.ok("abox.querySelectorAll('a.aibtn2')" in home
         and "if (h.charAt(0) === '#'){ e.preventDefault(); aiOpen(); }" in home,
         "★ 锚点动作（href 以 # 开头）拦掉默认跳转、改调 aiOpen() 打开浮层")
    return c.report()


def test_pick_panel() -> int:
    c = Checker()
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    print(BAR); print("⑧ 顶级生成报告入口"); print(BAR)
    c.ok("/neware/reports/new" in home, "★ 首页主卡指向顶级生成报告页")
    c.ok("class='aibtn' href='/neware/reports/new'" in home,
         "★ 主卡是真实链接（不再弹旧通道浮层）")
    c.ok("id='aimask'" not in home and "id='pick_a'" not in home,
         "★ 首页不再渲染只选通道的旧浮层")
    c.ok("暂无数据，无法开始" not in home, "★ 有数据时不显示「暂无数据」")
    from ui import report_new
    pick = report_new.render_picker(DATA, SHARE).decode("utf-8")
    c.ok("id='rpConfirm'" in pick and "disabled>确定</button>" in pick,
         "★ 设备选择页底部确认按钮初始灰色禁用")
    c.ok("class='rp-device'" in pick and "data-instrument='neware_bts_188'" in pick,
         "★ 各设备卡片由注册表生成（含新威 8 通道）")
    c.ok("neware_bts_214" in pick and "donghua" in pick,
         "★ 设备卡片含新威 214 与东华")
    c.ok("classList.toggle('on'" in pick and "next.disabled = !cur" in pick,
         "★ 点选卡片切换选中效果并点亮确定按钮")
    shown = report_new.render_device(DATA, SHARE, "neware_bts_188").decode("utf-8")
    c.ok(shown.count("class='rp-role'") == 4, "★ 设备报告页四个角色都选具体数据集")
    c.ok("value='neware_bts_188:27-188-10-1:247'" in shown,
         "★ 下拉的值是 dataset_id（不是通道名）")
    c.ok("data-unfinished='1'" in shown and "未完成" in shown,
         "★ 未完成数据集带标红提示与二次确认")
    c.ok("10-1 / 247" in shown and "已结束" in shown,
         "★ 选项显示具体数据集、状态与圈数")
    return c.report()


def test_pick_panel_empty() -> int:
    """数据为空时：主卡按钮必须是 disabled 的，不出现可点的假入口。"""
    c = Checker(); print(BAR); print("⑩ 没有数据时的生成报告入口"); print(BAR)
    empty = TMP / "console_empty"
    if empty.exists():
        shutil.rmtree(empty)
    empty.mkdir(parents=True)
    try:
        home = ui_ai.render_ai_home(empty, SHARE).decode("utf-8")
        c.ok("暂无数据，无法开始" in home, "★ 主卡按钮变成 disabled 的那句实话")
        c.ok("class='aibtn' disabled" in home, "按钮真的 disabled（精确属性串）")
        c.ok("class='aibtn' href='/neware/reports/new'" not in home,
             "★ 没有任何可点的报告入口（死链接不存在）")
        from ui import report_new
        pick = report_new.render_picker(empty, SHARE).decode("utf-8")
        c.ok("disabled>确定</button>" in pick and "data-selectable='0'" in pick,
             "★ 无数据集时设备卡片不可选、确定禁用")
    finally:
        shutil.rmtree(empty, ignore_errors=True)
    return c.report()


def _diag_task(st: dict) -> None:
    """任务没在窗口内跑完时把现场打出来（这条偶发过多次，没证据就只能靠猜）。

    ★ 除了状态/日志/夹具，还要看**进程是否真的起来了**：状态文件里的 pid 活不活、
      系统里还有几个 bash —— "日志空 + 状态 running" 有两种完全不同的原因
      （bash 根本没起来 vs 起来了但没写），这两种的下一步排查方向相反。
    """
    _lp, _sp = console.report_paths(DATA)
    print("  ---- 诊断：任务没在窗口内跑完 ----")
    print("  状态:", json.dumps(st, ensure_ascii=False)[:220])
    for _p in (_sp, _lp):
        try:
            print(f"  {_p.name}: {_p.stat().st_size} 字节")
            if _p.suffix == ".log":
                print("    尾部:", repr(_p.read_text(encoding="utf-8", errors="replace")[-300:]))
        except OSError as e:
            print(f"  {_p.name}: 读不到（{e}）")
    _pid = st.get("pid")
    print("  pid 活着吗:", console._pid_alive(int(_pid or 0)) if _pid else "（状态里没 pid）")
    if _pid and os.name == "nt":
        # ★ 两种探活都打出来：`_pid_alive` 是当前生效的那条路，`_pid_alive_win` 是
        #   "真问内核"那条 —— 两者不一致时，问题在探活而不在任务。
        try:
            print("  内核口径（真探活）:", console._pid_alive_win(int(_pid)))
        except Exception as _e:                      # noqa: BLE001
            print("  内核口径: 查不了 —", _e)
        try:
            _t = subprocess.run(["tasklist", "/FI", f"PID eq {int(_pid)}"],
                                capture_output=True, text=True, timeout=20).stdout
            print("  tasklist 里有这个 pid 吗:", str(int(_pid)) in _t)
        except (OSError, subprocess.SubprocessError):
            print("  tasklist: 查不到")
    try:
        _out = subprocess.run(["tasklist"], capture_output=True, text=True, timeout=20).stdout
        print("  bash 进程数:", sum(1 for ln in _out.splitlines() if "bash" in ln.lower()))
    except (OSError, subprocess.SubprocessError):
        print("  bash 进程数: 查不到")
    print("  夹具脚本在不在:", (SHARE / "换通道出报告.sh").exists(),
          "｜哨兵:", SENTINEL.exists())


def test_run_start() -> int:
    """真起一次任务 —— 跑的是**假入口脚本**，不碰真机。"""
    c = Checker()
    add_fake_entry()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    # ---- test_run_start: concrete dataset ids (247/244/265/266) ----
    da = "neware_bts_188:27-188-10-1:247"
    db = "neware_bts_188:27-188-10-2:244"
    dc = "neware_bts_188:27-188-10-3:265"
    dd = "neware_bts_188:27-188-10-4:266"
    dsq = (f"ds_a={da}&ds_b={db}&ds_c={dc}&ds_d={dd}")
    report_name = "SOH分析报告_188-10-1t247_vs_188-10-2t244_vs_188-10-3t265_vs_188-10-4t266.html"
    report_file = SHARE / "报告任务" / report_name
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text("<html>fake report</html>", encoding="utf-8")
    def _post_run(q: str):
        return post(base + "/ai/run?" + q)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("⑨ 起任务（跑假脚本）/ 服务端校验"); print(BAR)
        code, body = get(base + "/ai/run?" + dsq)
        c.ok(code == 200 and "电芯 SOH 分析进度" in body, "/ai/run 页面 200 且有标题", str(code))
        c.ok('<header class="ui-topbar">' in body and "<aside class=\"ui-rail\"" in body,
             "★ /ai/run 也套 v2 外壳（顶栏 + 统一侧栏）")
        c.ok("10-1 / 247" in body and "10-2 / 244" in body
             and "10-3 / 265" in body and "10-4 / 266" in body,
             "本次对比的四份具体数据集都写出来了（带测试号）")
        _clear_report_state()
        _c1, js1 = _post_run("ds_a=&ds_b=&ds_c=&ds_d=")
        c.ok(_json_of(js1) is not None and _json_of(js1).get("ok") is False,
             "★ 空数据集被服务端拒绝", js1)
        _c1b, js1b = _post_run(f"ds_a={da}&ds_b={da}&ds_c={dc}&ds_d={dd}")
        c.ok(_json_of(js1b) is not None and _json_of(js1b).get("ok") is False,
             "★ 重复数据集被拒绝", js1b)
        _c1c, js1c = _post_run(f"ds_a={da}&ds_b={db}&ds_c={dc}")
        c.ok(_json_of(js1c) is not None and _json_of(js1c).get("ok") is False,
             "★ c/d 只给一个也被拒绝", js1c)
        _c1d, js1d = _post_run(f"ds_a=neware_bts_188:27-188-10-1:999&ds_b={db}&ds_c={dc}&ds_d={dd}")
        c.ok(_json_of(js1d) is not None and _json_of(js1d).get("ok") is False
             and "不存在" in _json_of(js1d).get("msg", ""),
             "★★ 按钮入口不许起不存在的数据集（与对话入口同一条校验）", js1d)
        _c1e, js1e = _post_run("a=10-1&b=10-2&c=10-3&d=10-4")
        c.ok(_json_of(js1e) is not None and _json_of(js1e).get("ok") is False,
             "★★ 只给通道名被拒绝（必须选具体数据集）", js1e)
        _c1f, js1f = _post_run(dsq)
        c.ok(_json_of(js1f) is not None and _json_of(js1f).get("ok") is False
             and "未完成" in _json_of(js1f).get("msg", ""),
             "★★ 含未完成数据集且未确认 → 拒绝", js1f)
        st0 = _json_of(get(base + "/report/status")[1])
        c.ok(st0 is not None and st0.get("state") == "idle",
             "★ 非法请求后状态仍是 idle（没有任务被起）",
             str(st0.get("state") if st0 else st0))
        for _ in range(10):
            if SENTINEL.exists():
                break
            time.sleep(0.2)
        c.ok(not SENTINEL.exists(), "★ 非法请求时假脚本一次都没被执行（哨兵不存在）")
        # ② 合法四份数据集（含未完成，已确认）→ 真起
        _clear_report_state(); add_fake_entry()
        _c3, js3 = _post_run(dsq + "&confirm_unfinished=1")
        d3 = _json_of(js3)
        c.ok(d3 is not None and d3.get("ok") is True, "★ 合法四份数据集 → 起任务成功", js3)
        c.ok(d3 and [d3.get(k) for k in ("ds_a", "ds_b", "ds_c", "ds_d")]
             == [da, db, dc, dd],
             "★ 成功响应回传真正起跑的四份 dataset_id", str(d3)[:160])
        st = {}
        for _ in range(450):
            st = _json_of(get(base + "/report/status?since=0")[1]) or {}
            if st.get("state") != "running":
                break
            time.sleep(0.2)
        if st.get("state") != "done":
            _diag_task(st)
        c.ok(st.get("state") == "done", f"★ 假任务跑完（state={st.get('state')}）", str(st.get("state")))
        c.ok(st.get("stage") == len(console.REPORT_STAGES) - 1,
             f"★ 阶段推进到最后一格（stage={st.get('stage')}）", str(st.get("stage")))
        c.ok(st.get("report") is True, "★ 产物出现（报告链接会亮）")
        c.ok(SENTINEL.exists(), "★ 合法请求真的把假脚本执行了（哨兵在）")
        # ③ 两角色调用（只给 a/b 两份具体数据集）仍合法
        _clear_report_state(); add_fake_entry()
        _c4, js4 = _post_run(f"ds_a={da}&ds_b={dc}")
        d4 = _json_of(js4)
        c.ok(d4 is not None and d4.get("ok") is True,
             "★ 只给 a/b 两份具体数据集的调用仍然合法", js4)
        st4 = {}
        for _ in range(150):
            st4 = _json_of(get(base + "/report/status?since=0")[1]) or {}
            if st4.get("state") != "running":
                break
            time.sleep(0.2)
        if st4.get("state") != "done":
            _diag_task(st4)
        c.ok(st4.get("state") == "done" and SENTINEL.exists(),
             f"★ 两角色流程真的跑起来了（state={st4.get('state')} · 哨兵在）",
             str(st4.get("state")))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_run_page() -> int:
    """★ 分析进度页：模块条 / 浅色时间线 / 真实轮询 / 逐字吐 / 贴底 / 完成态。

    只验**页面结构**（渲染出的 HTML），不跑任务 —— 那是 ⑨ 的活；JS 的**运行时**行为在 ⑬。
    ⚠ 属性串一律单引号（本文件 HTML 属性风格）；数元素/找文案只在 **<body> 之内**数
      **带引号的完整属性串**（CSS 在 <head>，裸串 .aimod/.aitl 会先命中样式块，那样等于恒真）。
    """
    c = Checker()
    html = ui_ai.render_ai_run(DATA, SHARE,
                               {"a": "10-1", "b": "10-2", "c": "10-3", "d": "10-4"}
                               ).decode("utf-8")
    print(BAR); print("⑪ 进度页：模块条 / 时间线 / 轮询 / 贴底"); print(BAR)
    _body = html[html.index("<body"):]
    mods = ui_ai.modules()
    bar = ui_ai.module_bar()
    c.ok(bar in _body, "★ 页面里那份模块条就是 module_bar() 的产物（不是另抄一份）")
    c.ok(_body.count("class='aimod'") + _body.count("class='aimod ") == len(mods),
         f"★ 模块节点恰好 {len(mods)} 个", str(_body.count("class='aimod'")))
    for _mk, name in mods:
        # ⚠ 拿 module_bar() 的产物断言形状：光 `name in html` 靠 AIMODS 那段 JSON 也能满足（等于没测）。
        c.ok(f"<span>{ui_ai._esc(name)}</span>" in bar, f"模块「{name}」在模块条里（形状精确）")
    c.ok(_body.count("id='sec") == len(mods), "★ 七个分析段都渲染了", str(_body.count("id='sec")))
    c.ok(_body.count("id='out") == len(mods), "★ 每段一个产出容器", str(_body.count("id='out")))
    c.ok(_body.count("class='aitl'") == len(mods), "★ 每段一个浅色时间线容器",
         str(_body.count("class='aitl'")))
    c.ok("#0f1720" not in html, "★ 绝不用黑底（用户明确要求）")
    c.ok("id='aibar'" in _body and "id='aibarfill'" in _body and "id='aipct'" in _body,
         "总进度条（含填充元素）+ 百分比在")
    c.ok("role='progressbar'" in _body, "进度条有无障碍语义")
    c.ok("aria-valuemin='0'" in _body and "aria-valuemax='100'" in _body
         and "aria-valuenow='0'" in _body, "aria-valuemin/max/now 都在（初始 0）")
    c.ok("id='ainow'" in _body and "正在分析：" in html, "有「正在分析：××模块」")
    # ⚠ 不能只查裸 "disabled" —— CSS 里的 `.aicancel:disabled{}` 也能满足。整串钉住。
    c.ok("<button type='button' class='aicancel' id='aicancel' "
         "onclick='aiCancel()'>取消任务</button>" in _body,
         "★ 取消按钮整串钉住（已接通：onclick='aiCancel()'，不再 disabled）")
    c.ok("function aiCancel()" in html and "fetch('/ai/cancel'" in html
         and "method:'POST'" in html,
         "★ aiCancel() 接线在（POST /ai/cancel，服务端核对过才杀）")
    c.ok("暂停" not in _body and "继续" not in _body, "★ 没有暂停/继续（用户拍板只留取消）")
    c.ok("/report/status?since=" in html, "★ 进度与日志来自真实的 /report/status")
    c.ok("function aiPush(" in html and "function aiTyping(" in html, "★ 逐字吐")
    # ⚠ 只查 "prefers-reduced-motion" 会被 CSS 的媒体查询满足；要钉的是**JS 那个分支**。
    c.ok("AIRUN_REDUCED" in html and "if (AIRUN_REDUCED || AIRUN_DONE){ aiFlush(); }" in html,
         "★ 缩减动效分支真的在（那种情况一次铺满、不做动画）")
    c.ok("function aiStick(" in html and "回到最新" in html, "★ 自动贴底 + 上翻时浮出「回到最新」")
    # ★ 回归（真机上踩到过）：页面自己在长 → 程序化滚动落在旧布局的半路上，
    #   那一下的 scroll 事件被误判成"用户往上翻" → 贴底被永久关掉（实测卡在 74/364）。
    c.ok("AIRUN_AT" in html and "Math.abs(y - AIRUN_AT) < 4" in html,
         "★ 自己滚的那一下不算「用户往上翻」（贴底不会被页面自己踢掉）")
    c.ok(".aimod.done i" in html and ".aimod.on i" in html,
         "模块条三态样式在（绿 / 蓝+光圈 / 灰）")
    c.ok("' done'" in html and "' on'" in html, "JS 真的会切 done/on 两个态")
    c.ok("var AIMODS = " in html, "模块表以 JSON 嵌进页面（供逐行归段）")
    # ★ 完成态：两个入口复用既有 /report/file（下载加 dl=1），不许另起一套 URL
    # ⚠ 不能断言 `&dl=1`：JS 里 href 属性按 HTML 规矩写成 `&amp;dl=1`（那串里没有 `&dl`）。
    c.ok("'/report/file?a='" in html and "dl=1" in html,
         "★ 完成后的「打开/下载」复用 /report/file（下载走 dl=1）")
    c.ok("打开报告" in html and "下载报告" in html, "两个按钮的字都在（完成任务后浮出）")
    c.ok("id='ailink'" in _body, "有承接报告链接的容器")
    # ★ 失败/取消必须大声说，不许静默当成功（需求第八条）
    c.ok("出错了" in html and "已取消" in html, "★ 失败/取消有明确文案")
    c.ok("id='aijump'" in _body and "function aiJump(" in html, "「回到最新」按钮接线在")
    return c.report()


def test_live_text() -> int:
    """「正在写」：写入端与读取端**路径同源**、位置常量指对、服务端只取尾部且过期当空。"""
    c = Checker()
    print(BAR); print("㉗ 正在写：路径同源 / 尾部读取 / 过期当空"); print(BAR)
    # ① 写入端（脚手架 write_ai_sections）与读取端（console）的路径必须一致 ——
    #    否则页面**永远不出字**，而从别处看不出来（这类错本项目踩过很多次）。
    sys.path.insert(0, str(SCAFFOLD_DIR))
    import write_ai_sections as W                                  # noqa: E402
    c.ok(tuple(console.AI_LIVE_REL) == (console.REPORT_TASK_DIR,) + tuple(W.LIVE_REL),
         "★ 读取端（相对共享目录）= 任务包目录名 + 写入端（相对任务包）",
         f"{tuple(W.LIVE_REL)} vs {console.AI_LIVE_REL}")
    # ② 「正在写」挂在第 AI_MODULE_NO 个模块上 —— 那一个必须真的是大模型那一步
    _name = ui_ai.modules()[ui_ai.AI_MODULE_NO - 1][1]
    c.ok("大模型" in _name, "★ AI_MODULE_NO 指的就是大模型那一步", _name)
    # ③ 服务端读法：不存在→空；只取尾部；按字节切半个汉字不冒问号；过期→空
    share = TMP / "console_live"
    shutil.rmtree(share, ignore_errors=True)
    p = share.joinpath(*console.AI_LIVE_REL)
    p.parent.mkdir(parents=True)
    c.ok(console.live_text(share) == "", "文件不存在 → 空串")
    p.write_text("乙" * 500, encoding="utf-8")           # 500 个汉字 = 1500 字节
    got = console.live_text(share)
    c.ok(len(got) == console.LIVE_MAX_CHARS, "★ 只取尾部（限长）", str(len(got)))
    c.ok("\ufffd" not in got, "★ 切在半个汉字上也不冒问号方块", repr(got[:5]))
    old = time.time() - (console.LIVE_FRESH_SECONDS + 1)
    os.utime(p, (old, old))
    c.ok(console.live_text(share) == "", "★ 超过 5 秒没更新 → 当空（不显示陈旧内容）")
    shutil.rmtree(share, ignore_errors=True)
    return c.report()


def _quote(v) -> str:
    """页面里属性用的都是单引号 —— 断言里也照这个写。"""
    return str(v).replace("'", "&#x27;")


def _visible(html: str) -> str:
    """页面正文（去掉 <style>/<script>）—— 查文案时用。"""
    t = re.sub(r"<style[\s\S]*?</style>", "", html)
    return re.sub(r"<script[\s\S]*?</script>", "", t)


def test_no_jargon() -> int:
    """★ 界面文案里不许再有"计算机味的词"（用户 2026-10-15：所有呈现的页面都不能有）。

    ★ 只查**界面自己写的字**（服务端渲染出来的正文）。"思考过程"里那些行是**程序的原话**、
      由 JS 在运行时插进来，服务端 HTML 里根本没有，也**故意不查**（用户拍板 a+c）。
    """
    c = Checker()
    print(BAR); print("㉘ 说人话：界面文案里不许有这些词"); print(BAR)
    banned = ["心跳", "监听通道", "每日增量", "渲染报告", "回灌", "成品自检",
              "共享目录", "给 AI 助手", "AI 助手", "数据集摘要", "已拉行数",
              "设备端总数", "明细行数", "数据完整", "测试号", "控制台 v",
              "工程同步", "数据解析", "段落按最新数据重填", "验收 · 成品自检"]
    # ★ 详情页也在这一关的名单上（2026-10-15 套新外壳时加入）——它此前**从没被扫过**，
    #   正文里就藏着「共享目录」「数据完整性」两个计算机味的词（现已改成人话）。
    _rec244 = next((r for r in console.load_manifest(DATA)
                    if str(r.get("testid")) == "244"), None)
    c.ok(_rec244 is not None, "夹具里 244 那条记录在（详情页要拿它一起扫文案）")
    if _rec244 is None:
        return c.report()
    pages = {
        "/ai": ui_ai.render_ai_home(DATA, SHARE),
        "/ai/run": ui_ai.render_ai_run(DATA, SHARE, {"a": "10-1", "b": "10-2"}),
        "/reports": ui_ai.render_reports(DATA, SHARE),
        "/": console.render_home(DATA, SHARE),
        "/dataset": console.render_dataset(DATA, _rec244),
    }
    for name, raw in pages.items():
        body = _visible(raw.decode("utf-8"))
        for w in banned:
            c.ok(w not in body, f"{name} 文案里没有「{w}」")
    # 页头时间不许是 ISO（机器味）
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    c.ok(re.search(r"数据截至 \d{4}-\d{2}-\d{2} \d{2}:\d{2}", home) is not None,
         "★ 页头时间是「YYYY-MM-DD HH:MM」（不是 ISO 的 T）")
    c.ok("T05:" not in home and "T0" not in home.split("数据截至")[1][:22],
         "★ 页头时间字符串里没有那个 T")
    return c.report()


def test_dataset_page() -> int:
    """★ ㉙ 数据集详情页套上新外壳：只换页头/页脚/水印，内容与图表逻辑一字未动。

    ★ 与 selftest_console ⑤ 的分工：那边走真 HTTP 验**内容还在**，这边验**外壳换了**——
      两件事会分别坏，而各自的坏法互不覆盖（外壳坏了内容照样在，反之亦然）。
    ⚠ 属性串一律照**实际渲染字节**取值：外壳（ui_ai 的 PAGE/top_bar）正文用单引号，
      而详情页那几段正文是 console.py 里原有的（`class="…"` 双引号）—— 不猜引号，
      取值也一律在 **<body> 之内**（CSS 在 <head>，裸串会先命中样式块，那样等于恒真）。
    """
    c = Checker()
    print(BAR); print("㉙ 数据集详情页套上新外壳"); print(BAR)
    recs = console.load_manifest(DATA)
    rec244 = next((r for r in recs if str(r.get("testid")) == "244"), None)
    rec247 = next((r for r in recs if str(r.get("testid")) == "247"), None)
    c.ok(rec244 is not None and rec247 is not None,
         "夹具里两条记录都在（244 = 首圈化成那位；247 = 有 steps.csv 能出图那位）")
    if rec244 is None or rec247 is None:
        return c.report()
    html = console.render_dataset(DATA, rec244).decode("utf-8")
    body = html[html.index("<body"):]
    # ---- ① v2 外壳在 ----
    c.ok("<!doctype html>" in html, "★ 整页 HTML")
    c.ok(f"<title>数据详情 · {ui_ai.BRAND}</title>" in html,
         "★ 标题走外壳那套（数据详情 · 平台名）")
    c.ok('class="ui-topbar"' in body and 'class="ui-rail"' in body,
         "★ v2 外壳：顶栏 + 统一侧栏")
    c.ok('class="ui-brand"' in body, "★ 顶栏平台名可点回平台首页")
    c.ok('<footer class="ui-foot">' in body, "★ v2 页脚在")
    c.ok('class="wm"' not in body and "data:image/png;base64," not in html,
         "★ 旧水印/校徽不再插入（v2 顶栏品牌代替）")
    # ---- ② 旧外壳的痕迹一个不留 ----
    c.ok("aibrand" not in body and "aiback" not in body,
         "★ 旧外壳页头/返回都不在了")
    c.ok("BatteryLab 数据控制台" not in html,
         "★ 旧页头那句「BatteryLab 数据控制台」不在了")
    c.ok("BatteryLab 控制台 v" not in html, "★ 旧页脚那句也随旧外壳一起走了")
    c.ok('class="wrap"' not in body and 'class="brand"' not in body,
         "★ 旧外壳的 .wrap/.brand 没被一起搬进正文")
    # ---- ③ 内容一条没少（正是老页面靠人眼看的那些）----
    c.ok("<h1>数据集详情</h1>" in body and "单颗电芯的指标、曲线与明细" in body,
         "★ 旧页头那两行搬进了正文（本页名字 + 那句说明）")
    c.ok("<a href=\"/\">← 返回列表</a>" in body, "正文里回列表的链接还在（→ /）")
    c.ok("&lt;script&gt;alert(1)&lt;/script&gt;" in body,
         "★ 条码里的 <script> 仍被转义（没当标签执行）")
    c.ok("<script>alert(1)</script>" not in body,
         "★ 正文里没有裸的 <script>alert(1)</script>（上面那条不是空转）")
    c.ok("第 1 圈是化成（预充）循环" in body and "不受影响" in body,
         "★ 详情页仍说明第 1 圈是化成，但讲清它不影响保持率（基准是第 4 圈）")
    c.ok("容量保持率" in body and "循环数范围 1 → 185" in body,
         "关键指标与圈数范围都在")
    c.ok("这个测试做了什么" in body and "数据是否传完" in body,
         "工步小节与基本信息表都在")
    # ---- ④ 图表容器与 echarts 那段脚本照旧（一个字没改）----
    html2 = console.render_dataset(DATA, rec247).decode("utf-8")
    body2 = html2[html2.index("<body"):]
    c.ok('id="ch-main"' in body2 and 'id="ch-dcir"' in body2,
         "★ 两个图表容器（ch-main / ch-dcir）都在")
    c.ok("src=\"/assets/echarts.min.js\"" in body2, "★ echarts 仍走本地那份（不依赖外网）")
    c.ok("const mainOption =" in body2 and "echarts.connect(charts)" in body2,
         "★ 图表脚本是联动版（两图 connect，不再各自 setOption）")
    c.ok("type:'inside'" in body2 and "type:'slider'" in body2,
         "★ 缩放配置在（Ctrl+滚轮 + 滑块）")
    # ---- ④b 图表交互控件（2026-10-20 合并同事交付）----
    c.ok(body2.count('data-series="') == 3,
         "★ 三条图例开关（放电比容量 / 库仑效率 / DCIR）", str(body2.count('data-series="')))
    c.ok('data-series="DCIR"' in body2 and 'aria-pressed="true"' in body2,
         "★ 图例默认全选（aria-pressed=true）")
    c.ok('id="chart-reset"' in body2 and "恢复全部循环" in body2,
         "★ 「恢复全部循环」按钮在")
    c.ok(body2.count('data-download="') == 2, "★ 两张图各有「下载 PNG」按钮")
    c.ok("保存当前显示范围与曲线" in body2,
         "★ 页脚改成新的 PNG 说明（不再让人去找右上角图标）")
    c.ok("maxCycle === minCycle ? maxCycle+1 : maxCycle" in body2,
         "★ 单圈时 x 轴上限 +1（否则只剩一个刻度点）")

    # 三种降级：无内阻 / 空工步 / 无目录 —— 都要有**看得见的文案**，不许空白
    import csv as _csv
    tmp_root = Path("_ui_ai_chart_fixture")
    shutil.rmtree(tmp_root, ignore_errors=True)
    src = DATA / f"channel={rec247['channel']}" / f"testid={rec247['testid']}"

    def _bucket(tid: int, mode: str) -> dict:
        d = tmp_root / f"channel={rec247['channel']}" / f"testid={tid}"
        d.mkdir(parents=True)
        for n in ("detail.csv", "steps.csv"):
            if (src / n).exists():
                shutil.copy2(src / n, d / n)
        sp = d / "steps.csv"
        with sp.open(encoding="utf-8-sig", newline="") as fh:
            rd = _csv.DictReader(fh)
            cols = rd.fieldnames or []
            rows = list(rd)
        if mode == "no_dcir":
            for r in rows:
                r["dcir"] = "0"          # 0 会被图表层过滤掉 ⇒ 等价于"没有有效内阻"
        elif mode == "empty":
            rows = []
        with sp.open("w", encoding="utf-8", newline="") as fh:
            wr = _csv.DictWriter(fh, fieldnames=cols)
            wr.writeheader()
            wr.writerows(rows)
        return dict(rec247, testid=str(tid), dir=str(d.resolve()))

    nod = console.render_dataset(tmp_root, _bucket(9998, "no_dcir")).decode("utf-8")
    nod = nod[nod.index("<body"):]
    c.ok('data-download="1" disabled' in nod,
         "★ 无内阻时 DCIR 的 PNG 按钮禁用（不是点了没反应）")
    c.ok("暂无有效内阻数据" in nod, "★ 无内阻时给出说明文案")
    emp = console.render_dataset(tmp_root, _bucket(9997, "empty")).decode("utf-8")
    emp = emp[emp.index("<body"):]
    c.ok("暂无有效逐圈数据" in emp, "★ 空工步 → 明确说画不了图（不是空白）")
    miss = console.render_dataset(tmp_root, dict(
        rec247, testid="9996", dir=str((tmp_root / "nope").resolve()))).decode("utf-8")
    miss = miss[miss.index("<body"):]
    c.ok("本地数据目录不存在" in miss, "★ 无目录 → 明确说没有图表")
    shutil.rmtree(tmp_root, ignore_errors=True)
    # ---- ⑤ 样式跟着 v2 外壳来：统一令牌 + 页面专属样式最后加载 ----
    c.ok("#0f1720" not in html and "#0f1720" not in html2, "★ 没有黑底（用户明确要求）")
    c.ok("--brand:" in html and "--ink:" in html,
         "★ v2 设计令牌在（品牌色/墨色只有一处出处）")
    c.ok('href="/assets/ui/app.css' in html, "★ 统一 app.css 生效")
    c.ok("h1" in body and "color:var(--ink)" not in body,
         "★ 正文 h1 不写死颜色（墨色走令牌）")
    c.ok(".banner.warn{background:color-mix" in html and "a.btn.ghost{background:transparent" in html,
         "★ 详情页真正用到的那两块样式在（警告横幅 / 次按钮）")
    c.ok("body{" not in ui_ai.DETAIL_CSS and ".wrap" not in ui_ai.DETAIL_CSS
         and ".wm" not in ui_ai.DETAIL_CSS and ".brand" not in ui_ai.DETAIL_CSS,
         "★ DETAIL_CSS 里没有整页级规则（body/.wrap/.wm/.brand）—— 不和外壳打架")
    c.ok(html.index("/assets/ui/app.css") < html.index(ui_ai.DETAIL_CSS),
         "★ 详情页样式在统一 app.css **之后**（页面专属的覆盖才赢）")
    c.ok(no_md_asterisks(html), "★ 详情页正文里没有裸 `**`（B8：会被原样显示出来）")
    return c.report()


def test_entries_and_links() -> int:
    """★ 入口/链接/锚点/时间格式/页头三态 —— 终审点名"该钉而没钉"的那几条。

    其中两条是**真的会坏**、而且坏得看不出来：① 「进行中的测试」卡指向 `/#live`，
    锚点不在就只是"停在页面顶部"；② 进度页的「正在写」容器没了，页面照样能跑、
    只是那一步一个字都不出（终审用"把容器删掉"证明过整套测试仍全绿）。
    """
    c = Checker()
    print(BAR); print("㉚ 入口/链接/锚点/时间/页头三态"); print(BAR)
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    # ① 三张小卡是**真链接**，href 与 ACTIONS 一致（不是看着像按钮的死 div）
    for a in ui_ai.ACTIONS:
        if a.get("primary"):
            continue
        c.ok(f"<a class='aicard' data-action='{a['id']}' href='{_quote(a['href'])}'>" in home,
             f"小卡「{a['title']}」是真链接（href={a['href']}）")
    # ② 进度页必须有「正在写」容器（它静默消失过一次）
    run = ui_ai.render_ai_run(DATA, SHARE, {"a": "10-1", "b": "10-2"}).decode("utf-8")
    c.ok("<div class='ailive' id='ailive' hidden></div>" in run, "★ 进度页有「正在写」容器")
    # ③ 数据页必须有 /#live 那个锚点，而且那一段**永远渲染**
    data = console.render_home(DATA, SHARE).decode("utf-8")
    c.ok("<h2 id='live'>" in data, "★ 数据页有 #live 锚点（否则卡片点了不动）")
    c.ok("正在跑的测试（每天自动补一次）" in data, "★ live 那一段永远在（没数据也写着）")
    # ④ 任务包目录名只有一处口径（console 与 ui_ai 必须同一个）
    c.ok(console.REPORT_TASK_DIR == ui_ai.REPORT_DIRS[0],
         "★ 任务包目录名口径一致", f"{console.REPORT_TASK_DIR} vs {ui_ai.REPORT_DIRS[0]}")
    # ⑤ 页面正文里不许出现 ISO 的 T 时间（详情页就漏过一次）
    rec = console.load_manifest(DATA)[0]
    pages = {
        "/ai": ui_ai.render_ai_home(DATA, SHARE),
        "/ai/run": ui_ai.render_ai_run(DATA, SHARE, {"a": "10-1", "b": "10-2"}),
        "/reports": ui_ai.render_reports(DATA, SHARE),
        "/": console.render_home(DATA, SHARE),
        "/dataset": console.render_dataset(DATA, rec),
    }
    for name, raw in pages.items():
        body = _visible(raw.decode("utf-8"))
        c.ok(re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", body) is None,
             f"{name} 正文里没有 ISO 的 T 时间", (re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", body) or ["-"])[0])
    # ⑥ 页头按新鲜度说**三样话**（原来采集程序停了 5 小时也写"服务正常"）
    bak = (DATA / "status.json").read_text(encoding="utf-8")
    try:
        for hours, want, banned in ((0, "服务正常", "可能已停"),
                                    (5, "采集程序可能已停", "服务正常")):
            st = json.loads(bak)
            st["updated_at"] = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
            (DATA / "status.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            hint = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8").split("class='aihint'", 1)[1][:240]
            c.ok(want in hint and banned not in hint,
                 f"页头（{hours} 小时没更新）说的是「{want}」", hint[:70])
    finally:
        (DATA / "status.json").write_text(bak, encoding="utf-8")
    return c.report()


def test_mcp_actions() -> int:
    """我们的 MCP 动作服务：协议四种方法 + **白名单外一律拒绝** + HTTP 路由。

    ★ 最要紧的一条是"拒绝"：`execute_shell_command` 这种不在白名单里的工具
      必须**根本调不到**（这一层是"动作必须经过"的关口，不是摆设）。
    """
    c = Checker()
    print(BAR); print("㉞ MCP 动作服务（只读工具 + 白名单）"); print(BAR)
    import data_contract as DC
    import mcp_actions as M

    def req(method, mid=1, params=None):
        msg = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            msg["params"] = params
        return M.handle(msg, DATA)

    r1 = req("initialize")
    c.ok(r1["result"]["protocolVersion"] and r1["result"]["serverInfo"]["name"],
         "★ initialize：回协议版本与服务名", str(r1["result"])[:80])
    c.ok(req("notifications/initialized", mid=None) is None,
         "通知（没有 id）不回包（协议要求）", "")
    r2 = req("tools/list")
    c.ok([t["name"] for t in r2["result"]["tools"]] == M.tool_names(),
         "★ tools/list 只列出白名单里的工具", str([t["name"] for t in r2["result"]["tools"]]))
    c.ok(all(t.get("inputSchema") and t.get("description") for t in r2["result"]["tools"]),
         "每个工具都带说明与入参 schema（agent 靠它决定怎么调）", "")
    # ★★ 批 3：新工具 schema 只收 6 个筛选参数，且 additionalProperties=false。
    _qspec = next((t for t in r2["result"]["tools"] if t["name"] == "lab_query_datasets"), {})
    _qschema = _qspec.get("inputSchema") or {}
    c.ok(set(_qschema.get("properties") or {}) ==
         {"instrument", "channel", "testid", "since", "until", "limit"}
         and _qschema.get("additionalProperties") is False,
         "★★ lab_query_datasets schema：6 个筛选参数、拒绝多余字段",
         str(_qschema)[:120])
    c.ok(_qspec.get("annotations", {}).get("readOnlyHint") is True
         and [x for x in M.policy_tool_defaults()
              if x["tool_name"] == "lab_query_datasets"]
         == [{"tool_name": "lab_query_datasets", "effect": "allow"}],
         "★ 新工具标只读 → 策略自动 allow", str(_qspec.get("annotations")))

    r3 = req("tools/call", 3, {"name": "lab_list_datasets", "arguments": {}})
    c.ok("10-1" in r3["result"]["content"][0]["text"] and r3["result"]["isError"] is False,
         "★ 调只读工具：真数据回来了", r3["result"]["content"][0]["text"][:60].replace(chr(10), " "))
    # ★★ 首圈化成的那一行必须**当场标出来**（2026-10-16 评测集抓到的真事故）：
    #    不标的话 agent 会把"17%"当事实讲、下结论"这批电池衰减快" —— 而那是分母造成的假象。
    #    夹具里 10-2 的 soh.retention_curve 就是"第 1 圈是后续 10 倍"的形状。
    t3 = r3["result"]["content"][0]["text"]
    # ★ 2026-10-16 基准圈改成第 4 圈之后，"首圈化成"不再让保持率偏低 → 那个 ⚠ 撤了。
    #   现在钉的是：**表头写明基准圈**、**没跑到的明确说「未到基准圈」**（缺数 ≠ 衰减）。
    c.ok("基准：第 4 圈" in t3, "★ 列表写明保持率的基准圈（第 4 圈）",
         t3[:90].replace(chr(10), " "))
    _short = "未到基准圈" in t3
    _why = "不是衰减" in t3 or "数据还不够" in t3
    c.ok(_short and _why,
         "★★ 没跑到第 4 圈的**不给数**、并说清「这是数据还不够」（不许拿第 1 圈凑）",
         t3[-110:].replace(chr(10), " "))
    # ★★ 批 2：正文逐字不变，机器可读信息只进 structuredContent（不塞 JSON 尾巴）。
    sc3 = r3["result"].get("structuredContent") or {}
    m3 = sc3.get("meta") or {}
    try:
        _sc3_json = json.dumps(r3["result"], ensure_ascii=False)
    except (TypeError, ValueError):
        _sc3_json = ""
    c.ok(bool(_sc3_json) and m3.get("tool") == "lab_list_datasets"
         and m3.get("contract_version") == DC.CONTRACT_VERSION,
         "★ 成功返回带 structuredContent（可 JSON 序列化；meta.tool/契约版本正确）",
         str(m3)[:110])
    _sc3 = json.dumps(sc3, ensure_ascii=False)
    c.ok("data" not in sc3 and len(_sc3.encode("utf-8")) <= 2 * 1024,
         "★★ structuredContent 只有 meta、无 data 键且 ≤2 KB（QwenPaw 会拼进模型输出）",
         f"{len(_sc3.encode('utf-8'))} B keys={list(sc3)}")
    _ids3 = m3.get("dataset_ids") or []
    c.ok(isinstance(_ids3, list) and _ids3
         and all(str(x).startswith("neware_bts_188:") for x in _ids3),
         "★ 列表的 meta.dataset_ids 覆盖全部记录（带 instrument 前缀）", str(_ids3))
    c.ok("structuredContent" not in t3 and '"meta"' not in t3 and '{"' not in t3,
         "★★ 列表正文里不许出现 JSON 键/尾巴（只留人读文本）",
         t3[-80:].replace(chr(10), " "))
    r4 = req("tools/call", 4, {"name": "lab_cell_summary", "arguments": {"channel": "10-1"}})
    t4 = r4["result"]["content"][0]["text"]
    c.ok("通道 10-1" in t4, "★ 带参数的工具也能调",
         t4[:50])
    c.ok("测试编号" in t4,
         "★ 摘要里带测试编号（数字要能对上是哪一份数据集）",
         t4[:60])
    m4 = (r4["result"].get("structuredContent") or {}).get("meta") or {}
    c.ok(m4.get("tool") == "lab_cell_summary"
         and m4.get("contract_version") == DC.CONTRACT_VERSION,
         "★ 摘要的 meta.tool/契约版本正确", str(m4)[:100])
    c.ok(bool(m4.get("dataset_version"))
         and (m4.get("dataset_ids") or []) == ["neware_bts_188:27-188-10-1:247"],
         "★ 摘要的 meta 指向**实际用的那份**数据集（id + 版本）", str(m4)[:120])
    _sc4 = r4["result"].get("structuredContent") or {}
    _sc4_json = json.dumps(_sc4, ensure_ascii=False)
    c.ok("data" not in _sc4 and len(_sc4_json.encode("utf-8")) <= 2 * 1024,
         "★★ 摘要的 structuredContent 只有 meta、无 data 键且 ≤2 KB",
         f"{len(_sc4_json.encode('utf-8'))} B keys={list(_sc4)}")
    c.ok("structuredContent" not in t4 and '"meta"' not in t4,
         "★★ 摘要正文同样没有 JSON 尾巴", t4[-70:].replace(chr(10), " "))
    # ★★ 真机踩到的那条（2026-10-16）：「该通道**最新**的那份还没采到数据」时，
    #    原来一律回"没有可用数据（检查通道名）"—— 而"列数据集"里明明列着这颗电芯的数字，
    #    agent 只好如实转述"我查不到数据"，等于答错。
    #    夹具里 10-2 就是这形状：live/testid=263（比 manifest 的 244 新）只有 detail、没有 steps。
    r7 = req("tools/call", 7, {"name": "lab_cell_summary", "arguments": {"channel": "10-2"}})
    t7 = r7["result"]["content"][0]["text"]
    c.ok("没有可用数据" not in t7 and "244" in t7,
         "★★ 最新那份没数据 → 退到该通道最近一份**有数的**（不许说「查不到」）", t7[:90])
    c.ok("上一份" in t7, "★ 退档时说明这是上一份（不许让人以为是当前那份）", t7[-60:])
    m7 = (r7["result"].get("structuredContent") or {}).get("meta") or {}
    c.ok((m7.get("dataset_ids") or []) == ["neware_bts_188:27-188-10-2:244"]
         and bool(m7.get("warnings")),
         "★ 退档摘要的 meta 指向上一份，并在 warnings 里说明", str(m7)[:120])
    r8 = req("tools/call", 8, {"name": "lab_cell_summary", "arguments": {"channel": "10-9"}})
    t8 = r8["result"]["content"][0]["text"]
    c.ok("没有通道 10-9" in t8, "★ 通道名不存在 → 说得清楚（与「有数据集但没数据」区分开）", t8[:60])

    # ------------------------------------------------------------------
    # ★★ 批 3：按条件筛数据集（lab_query_datasets）—— 筛选/时间边界/上限/错误码
    # ------------------------------------------------------------------
    import dataset_info as DI

    def q(mid, args):
        return req("tools/call", mid, {"name": "lab_query_datasets", "arguments": args})

    def q_meta(r):
        return (r["result"].get("structuredContent") or {}).get("meta") or {}

    def q_text(r):
        return r["result"]["content"][0]["text"]

    def q_sc(r):
        return r["result"].get("structuredContent") or {}

    rq0 = q(20, {})
    tq0, mq0 = q_text(rq0), q_meta(rq0)
    c.ok(mq0.get("status") == "ok" and mq0.get("total") == 4
         and mq0.get("shown") == 4 and mq0.get("truncated") is False,
         "★★ 空筛选命中夹具 4 份（total=shown=4、truncated=false）",
         f"total={mq0.get('total')} shown={mq0.get('shown')}")
    c.ok("命中 4 份（显示 4/4）" in tq0 and "dataset_id=neware_bts_188:" in tq0,
         "★ 正文有命中数且每行带 dataset_id", tq0.splitlines()[0] if tq0 else "")
    _scq0 = q_sc(rq0)
    _scq0_json = json.dumps(_scq0, ensure_ascii=False)
    c.ok("data" not in _scq0 and len(_scq0_json.encode("utf-8")) <= 2 * 1024,
         "★★ 查询的 structuredContent 只有 meta、无 data 键且 ≤2 KB"
         "（cards 不再整包塞给模型）",
         f"{len(_scq0_json.encode('utf-8'))} B keys={list(_scq0)}")

    rq_short = q(21, {"channel": "10-1"})
    rq_full = q(22, {"channel": "27-188-10-1"})
    c.ok(q_meta(rq_short).get("total") == 1 and q_meta(rq_full).get("total") == 1
         and q_meta(rq_short).get("dataset_ids") == q_meta(rq_full).get("dataset_ids")
         == ["neware_bts_188:27-188-10-1:247"],
         "★★ channel 短名（10-1）与全名（27-188-10-1）等价", str(q_meta(rq_short).get("dataset_ids")))
    rq_tid = q(23, {"testid": 247})
    c.ok(q_meta(rq_tid).get("total") == 1
         and (q_meta(rq_tid).get("dataset_ids") or [""])[0].endswith(":247"),
         "★ testid=247（数字）筛出 1 份；testid 收 str/int", str(q_meta(rq_tid).get("dataset_ids")))

    # 时间：date-only 含当日（闭区间）；since=until 当日；since>until 一律拒绝。
    rq_day = q(24, {"since": "2026-09-25", "until": "2026-09-25"})
    c.ok(q_meta(rq_day).get("total") == 4,
         "★★ date-only 的 since/until 含当日（00:00:00~23:59:59，闭区间）",
         str(q_meta(rq_day).get("total")))
    rq_since = q(25, {"since": "2026-09-25T13:53:00"})
    c.ok(q_meta(rq_since).get("total") == 3,
         "★ ISO since 按时刻过滤（13:53 之后 3 份）", str(q_meta(rq_since).get("total")))
    rq_empty_day = q(26, {"since": "2026-09-26", "until": "2026-09-26"})
    c.ok(q_meta(rq_empty_day).get("total") == 0
         and rq_empty_day["result"]["isError"] is False
         and "当前筛选" in q_text(rq_empty_day),
         "★★ 空命中 ok=true,total=0，并回显生效筛选", q_text(rq_empty_day)[:100])
    rq_bad_order = q(27, {"since": "2026-09-26", "until": "2026-09-25"})
    c.ok(rq_bad_order["result"]["isError"] is True
         and q_meta(rq_bad_order).get("status") == "invalid_argument",
         "★★ since > until → invalid_argument（isError=true）",
         str(q_meta(rq_bad_order).get("status")))
    rq_bad_fmt = q(28, {"since": "2026/09/25"})
    c.ok(rq_bad_fmt["result"]["isError"] is True
         and q_meta(rq_bad_fmt).get("status") == "invalid_argument",
         "★ 坏时间格式 → invalid_argument", q_text(rq_bad_fmt)[:80])

    rq_lim = q(29, {"limit": 1})
    c.ok(q_meta(rq_lim).get("total") == 4 and q_meta(rq_lim).get("shown") == 1
         and q_meta(rq_lim).get("truncated") is True and "data" not in q_sc(rq_lim)
         and "显示 1/4" in q_text(rq_lim),
         "★★ limit=1 → shown=1、truncated=true、total 仍是 4（不分页）",
         f"{q_meta(rq_lim).get('total')}/{q_meta(rq_lim).get('shown')}")
    c.ok(bool(q_meta(rq_lim).get("hint")),
         "★ 截断时 meta 带 hint（告诉调用方缩小筛选范围）", str(q_meta(rq_lim).get("hint")))
    for _bad_limit in (0, 101):
        _rb = q(30 + _bad_limit, {"limit": _bad_limit})
        c.ok(_rb["result"]["isError"] is True
             and q_meta(_rb).get("status") == "invalid_argument",
             f"★★ limit={_bad_limit} → invalid_argument（默认 20、最大 100）",
             str(q_meta(_rb).get("status")))

    # 正文不出现路径：不许 `.csv` / `dir=` / 盘符。
    _all_query_text = "\n".join(q_text(x) for x in
                                (rq0, rq_short, rq_full, rq_tid, rq_day, rq_lim))
    _pathish = (".csv" in _all_query_text or "dir=" in _all_query_text
                or bool(re.search(r"[A-Za-z]:[\\/]", _all_query_text)))
    c.ok(not _pathish,
         "★★ 查询正文不出现 .csv / dir= / 盘符（不泄露文件路径）",
         _all_query_text[:90].replace(chr(10), " "))

    # 214（注册了但 collect=none）→ instrument_not_collected，不是「0 条数据」。
    rq214 = q(214, {"instrument": "neware_bts_214"})
    mq214 = q_meta(rq214)
    c.ok(mq214.get("status") == "instrument_not_collected"
         and rq214["result"]["isError"] is False
         and "只做实时状态" in q_text(rq214)
         and "没有它的历史数据集" in q_text(rq214),
         "★★ 214 → instrument_not_collected（明确说只做实时状态，不置 isError）",
         q_text(rq214)[:100])
    rq_unknown = q(215, {"instrument": "neware_bts_999"})
    c.ok(q_meta(rq_unknown).get("status") == "unknown_instrument"
         and rq_unknown["result"]["isError"] is True,
         "★ 未知 instrument → unknown_instrument（isError=true）",
         q_text(rq_unknown)[:80])

    # 跨设备同 testid：两个 ID 必须不同（188 / 214 不许串号）。
    _xdev = Path(tempfile.mkdtemp(prefix="query_xdev_"))
    try:
        (_xdev / "manifest.jsonl").write_text(
            json.dumps({"key": "a", "channel": "27-188-10-1", "devtype": 27,
                        "devid": 188, "testid": "247",
                        "collected_at": "2026-09-25T13:52:55",
                        "upload_complete": True}, ensure_ascii=False) + "\n"
            + json.dumps({"key": "b", "channel": "27-214-1-1", "devtype": 27,
                          "devid": 214, "testid": "247",
                          "collected_at": "2026-09-25T13:52:55",
                          "upload_complete": True}, ensure_ascii=False) + "\n",
            encoding="utf-8")
        _rx = M.tool_query_datasets(_xdev, {"testid": "247"})
        _xids = [c.get("dataset_id") for c in ((_rx.data or {}).get("cards") or [])]
        c.ok(len(_xids) == 2 and len(set(_xids)) == 2
             and any(x.startswith("neware_bts_188:") for x in _xids)
             and any(x.startswith("neware_bts_214:") for x in _xids),
             "★★ 跨设备同 testid=247 的两个 dataset_id 不相等（不串号）", str(_xids))
    finally:
        shutil.rmtree(_xdev, ignore_errors=True)

    # lab_list_datasets：每行追加 dataset_id，旧文案（表头基准圈 / 未到基准圈）逐字保留。
    c.ok("dataset_id=neware_bts_188:" in t3,
         "★ lab_list_datasets 每行追加 dataset_id=…", t3.splitlines()[-2][:110])
    c.ok("共 4 份数据集" in t3 and "基准：第 4 圈" in t3 and "未到基准圈" in t3,
         "★★ lab_list_datasets 旧文案保留（共 N 份数据集…基准：第 4 圈 / 未到基准圈）",
         t3[:80].replace(chr(10), " "))

    # resolve_dataset：合法 id → (record, 目录)；非法/不存在 → (None, None)。
    _rec, _ddir = DI.resolve_dataset(DATA, "neware_bts_188:27-188-10-1:247")
    c.ok(_rec is not None and _ddir is not None and (_ddir / "steps.csv").exists(),
         "★★ resolve_dataset：合法 id 找到 manifest 记录与数据集目录",
         str(_ddir))
    c.ok(DI.resolve_dataset(DATA, "不是 dataset_id") == (None, None)
         and DI.resolve_dataset(DATA, "neware_bts_188:27-188-10-1:999") == (None, None)
         and DI.resolve_dataset(DATA, "neware_bts_214:27-188-10-1:247") == (None, None),
         "★★ resolve_dataset：非法 id / 不存在 / 设备对不上 → (None, None)", "")

    # ★★ 真动作（登记请求）：它**只登记**、绝不启动 —— 必须是具体 dataset_id
    import mcp_actions as M2
    M2.clear_pending(DATA)
    _dsa = "neware_bts_188:27-188-10-1:247"
    _dsb = "neware_bts_188:27-188-10-2:244"
    _dsc = "neware_bts_188:27-188-10-3:265"
    _dsd = "neware_bts_188:27-188-10-4:266"
    r9 = req("tools/call", 9, {"name": "lab_request_report",
                              "arguments": {"ds_a": _dsa, "ds_b": _dsb,
                                            "ds_c": _dsc,
                                            "ds_d": "neware_bts_188:27-188-10-4:999"}})
    t9 = r9["result"]["content"][0]["text"]
    c.ok("找不到数据集" in t9 and not M2.read_pending(DATA),
         "★★ 数据集不存在 → 当场拒绝、**不落请求**", t9[:80])
    m9 = (r9["result"].get("structuredContent") or {}).get("meta") or {}
    c.ok(m9.get("ok") is False and r9["result"].get("isError") is False,
         "★ 校验失败仍走正常文本返回（isError=false），但 meta.ok=false", str(m9)[:110])
    r9b = req("tools/call", 9, {"name": "lab_request_report",
                               "arguments": {"ds_a": "10-1", "ds_b": "10-2",
                                             "ds_c": "10-3", "ds_d": "10-4"}})
    c.ok("dataset_id" in r9b["result"]["content"][0]["text"] and not M2.read_pending(DATA),
         "★★ 只给通道名 → 拒绝并要求 dataset_id", r9b["result"]["content"][0]["text"][:80])
    r10 = req("tools/call", 10, {"name": "lab_request_report",
                                "arguments": {"ds_a": _dsa, "ds_b": _dsa,
                                              "ds_c": _dsc, "ds_d": _dsd}})
    c.ok("重复" in r10["result"]["content"][0]["text"] and not M2.read_pending(DATA),
         "★ 四份里有重复 → 拒绝（每对要不同数据集）",
         r10["result"]["content"][0]["text"][:60])
    r10b = req("tools/call", 12, {"name": "lab_request_report",
                                 "arguments": {"ds_a": _dsa, "ds_b": _dsb}})
    c.ok("倍率·实验样" in r10b["result"]["content"][0]["text"]
         and not M2.read_pending(DATA),
         "★★ 只给两份 → 拒绝并指出缺哪一份（一份报告要四份）",
         r10b["result"]["content"][0]["text"][:80])
    r11 = req("tools/call", 11, {"name": "lab_request_report",
                                "arguments": {"ds_a": _dsa, "ds_b": _dsb,
                                              "ds_c": _dsc, "ds_d": _dsd}})
    t11 = r11["result"]["content"][0]["text"]
    _pd = M2.read_pending(DATA)
    c.ok([_pd.get(k) for k in ("ds_a", "ds_b", "ds_c", "ds_d")]
         == [_dsa, _dsb, _dsc, _dsd],
         "★ 合法请求 → 落一条待确认，四份 dataset_id 都在", str(_pd)[:140])
    c.ok("还没有开始跑" in t11 and "点「开始生成」" in t11,
         "★★ 文案说清「还没开始」并指向页面上那一下", t11[:110])
    m11 = (r11["result"].get("structuredContent") or {}).get("meta") or {}
    _ids11 = m11.get("dataset_ids") or []
    c.ok(m11.get("tool") == "lab_request_report"
         and _ids11 == [_dsa, _dsb, _dsc, _dsd],
         "★ 报告请求的 meta.dataset_ids 就是选中的四份", str(_ids11))
    c.ok("structuredContent" not in t11 and '"meta"' not in t11,
         "★★ 报告请求正文同样没有 JSON 尾巴", t11[-70:].replace(chr(10), " "))
    c.ok("lab_request_report" in M.tool_names() and
         [x for x in M.policy_tool_defaults() if x["tool_name"] == "lab_request_report"]
         == [{"tool_name": "lab_request_report", "effect": "allow"}],
         "★ 它显式声明策略 allow（理由：本身没危险，闸门在那一下点击上）",
         str(M.policy_tool_defaults()))
    c.ok(not [t for t in r2["result"]["tools"] if t["name"] == "lab_request_report"
              and t["annotations"].get("readOnlyHint")],
         "★ 它**不标只读**（会写一条请求）—— 标注不许骗客户端", "")
    M2.clear_pending(DATA)
    r5 = req("tools/call", 5, {"name": "execute_shell_command", "arguments": {"command": "rm -rf /"}})
    c.ok("error" in r5 and r5["error"]["code"] == -32602
         and "没有这个工具" in r5["error"]["message"]
         and "structuredContent" not in r5 and "result" not in r5,
         "★★ 白名单外的工具（shell）**根本调不到**；工具名错误仍是 JSON-RPC error，不包信封",
         str(r5)[:110])
    # ★ 信封是**纯附加字段**：handler 只回纯文本时，不许凭空多出 structuredContent。
    _orig_handler = M.TOOLS[0]["handler"]
    try:
        M.TOOLS[0]["handler"] = lambda root, args: "纯文本（没有 meta）"
        r_plain = req("tools/call", 13, {"name": M.TOOLS[0]["name"], "arguments": {}})
    finally:
        M.TOOLS[0]["handler"] = _orig_handler
    c.ok(r_plain["result"]["content"][0]["text"] == "纯文本（没有 meta）"
         and "structuredContent" not in r_plain["result"]
         and r_plain["result"]["isError"] is False,
         "★ 没有 meta/data 时不附加 structuredContent（纯附加字段）",
         str(r_plain["result"])[:110])
    # ★ 异常路径：正文与 isError 照旧，meta 里能带就带 ok=false + INTERNAL。
    try:
        M.TOOLS[0]["handler"] = lambda root, args: 1 / 0
        r_exc = req("tools/call", 14, {"name": M.TOOLS[0]["name"], "arguments": {}})
    finally:
        M.TOOLS[0]["handler"] = _orig_handler
    m_exc = (r_exc["result"].get("structuredContent") or {}).get("meta") or {}
    c.ok(r_exc["result"]["isError"] is True
         and "工具执行失败" in r_exc["result"]["content"][0]["text"]
         and m_exc.get("ok") is False
         and (m_exc.get("error") or {}).get("code") == "INTERNAL",
         "★ 异常路径：正文/isError 照旧，meta 带 ok=false + INTERNAL", str(m_exc)[:110])
    r6 = req("nope", 6)
    c.ok("error" in r6 and r6["error"]["code"] == -32601, "不认识的方法 → 明确报错", str(r6)[:80])
    c.ok(M.handle("不是 dict", DATA)["error"]["code"] == -32600,
         "不是合法 JSON-RPC → 明确报错", "")

    # HTTP 路由（真起服务）
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "控制台起不来"); return c.report()
        body = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/list"})
        rq = urllib.request.Request(base + "/mcp", data=body.encode(),
                                    headers={"Content-Type": "application/json",
                                             "X-Lab-Token": _UI_AI_TEST_TOKEN}, method="POST")
        with urllib.request.urlopen(rq, timeout=20) as resp:
            got = json.loads(resp.read().decode("utf-8"))
            c.ok(resp.status == 200 and [t["name"] for t in got["result"]["tools"]] == M.tool_names(),
                 "★ POST /mcp 真能调到（这就是 agent 要连的地址）", str(got)[:80])
        rq2 = urllib.request.Request(base + "/mcp",
                                     data=json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode(),
                                     headers={"Content-Type": "application/json",
                                              "X-Lab-Token": _UI_AI_TEST_TOKEN}, method="POST")
        with urllib.request.urlopen(rq2, timeout=20) as resp2:
            c.ok(resp2.status == 202, "通知 → 202 且不回包", str(resp2.status))
        rq3 = urllib.request.Request(base + "/mcp", data="{ 这不是 JSON".encode("utf-8"),
                                     headers={"Content-Type": "application/json",
                                              "X-Lab-Token": _UI_AI_TEST_TOKEN}, method="POST")
        try:
            with urllib.request.urlopen(rq3, timeout=20) as resp3:
                code3 = resp3.status
        except urllib.error.HTTPError as e:
            code3 = e.code
        c.ok(code3 == 400, "请求体不是 JSON → 400（不 500）", str(code3))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    c.ok((LOGS_DIR / "mcp_actions.log").exists(), "★ 每次调用都留了审计（logs/mcp_actions.log）", "")
    return c.report()


def test_mcp_sync() -> int:
    """工具表 → QwenPaw：**唯一真相在代码里，别处只做派生**（mcp_sync 核对 + 回改）。

    ★ 为什么单独测这一条：它是防"配置漂移"的闸 —— 工具表加一个、别处忘了改，
      表现是"agent 看不到某个工具"，**从日志上看不出来**（正是本项目最怕的那类错）。
      用**假 QwenPaw**（内存里的配置 + 真 HTTP）端到端跑，不碰真容器。
    """
    c = Checker()
    print(BAR); print("㊱ 工具表同步到 QwenPaw（mcp_sync：漂移检测 + 回改）"); print(BAR)
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import mcp_actions as M
    import mcp_sync as S
    import mcp_auth as A

    state = {
        "client": {"key": S.CLIENT_KEY, "name": S.CLIENT_NAME, "description": "",
                   "enabled": True, "transport": "streamable_http", "url": S.DEFAULT_URL,
                   "tools": M.tool_names(),
                   "headers": {A.HEADER: _UI_AI_TEST_TOKEN},
                   "http_timeout": 20.0},
        "policy": {"default_effect": "deny", "client_overrides": [],
                   "tool_defaults": M.policy_tool_defaults(), "tool_overrides": []},
    }

    class FakeQwenPaw(BaseHTTPRequestHandler):
        """只实现 mcp_sync 用到的那五个配置接口（形状照真服务端）。"""
        def log_message(self, *a): pass

        def _send(self, obj, code=200):
            b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads((self.rfile.read(n) or b"{}").decode("utf-8"))

        def do_GET(self):
            if self.path == "/api/mcp":
                self._send([state["client"]] if state["client"] else [])
            elif self.path == "/api/mcp/" + S.CLIENT_KEY:
                self._send(state["client"] or {})
            elif self.path == "/api/mcp/policy/" + S.CLIENT_KEY:
                # ★ 模拟真机的"写完不能立刻读到"：PUT 之后头两次读**仍返回旧值**
                #   （真机实测：PUT 返回 200、紧接着回读还是旧的 ⇒ --apply 自己报漂移）。
                if state.get("stale_reads", 0) > 0:
                    state["stale_reads"] -= 1
                    self._send(state["prev_policy"])
                else:
                    self._send(state["policy"])
            elif self.path == "/api/mcp/tools/" + S.CLIENT_KEY:
                wl = (state["client"] or {}).get("tools")      # ★ 与真服务端一样：没列的算禁用
                self._send([{"name": t["name"], "description": "", "input_schema": {},
                             "enabled": (wl is None or t["name"] in wl)} for t in M.TOOLS])
            else:
                self._send({"detail": "not found"}, 404)

        def do_PUT(self):
            b = self._body()
            if self.path == "/api/mcp/" + S.CLIENT_KEY:
                state["client"].update(b)
                self._send(state["client"])
            elif self.path == "/api/mcp/policy/" + S.CLIENT_KEY:
                state["prev_policy"], state["policy"] = state["policy"], b
                state["stale_reads"] = 2
                self._send(b)
            else:
                self._send({"detail": "not found"}, 404)

        def do_POST(self):
            b = self._body()
            if self.path == "/api/mcp":
                state["client"] = {"key": b["client_key"], **b["client"]}
                self._send(state["client"], 201)
            else:
                self._send({"detail": "not found"}, 404)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeQwenPaw)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        c.ok(S.diff(base) == [], "★ 一致时没有漂移", str(S.diff(base)))
        # ① 白名单被砍掉一个（真机上我手工注册时就埋过这个隐患）
        state["client"]["tools"] = ["lab_cell_summary"]
        bad = S.diff(base)
        c.ok(any("tools 白名单" in b for b in bad) and any("实际加载" in b for b in bad),
             "★★ 白名单少一个 → 报两处（含「它实际加载了什么」）", str(bad)[:150])
        # ② 策略被改（默认放行 + allow 少配一个）
        state["policy"] = {"default_effect": "allow", "tool_defaults": []}
        bad2 = S.diff(base)
        c.ok(any("default_effect" in b for b in bad2) and any("tool_defaults" in b for b in bad2),
             "★ 策略被改 → 报 default_effect 与 tool_defaults", str(bad2)[:150])
        # ③ 根本没注册过
        kept = state["client"]
        state["client"] = None
        c.ok(any("没有客户端" in b for b in S.diff(base)),
             "★ 没注册过 → 说得清楚（不是抛异常）", str(S.diff(base))[:90])
        state["client"] = kept
        # ④ --apply 把两处都改回代码口径
        S.apply(base, settle_tries=8, settle_wait=0.02)
        c.ok(state["client"]["tools"] == M.tool_names(),
             "★★ --apply 把白名单改回代码里的工具表", str(state["client"]["tools"]))
        c.ok(state["policy"]["default_effect"] == "deny"
             and state["policy"]["tool_defaults"] == M.policy_tool_defaults(),
             "★★ --apply 把策略改回（默认 deny + 按工具表推 allow/ask）", str(state["policy"])[:120])
        c.ok(S.diff(base) == [], "★ 改回后再核对：又一致了", str(S.diff(base)))
        # ★★ 真机的坑：PUT 之后**不能立刻读到新值**（服务端还要落地/重载）。
        #    这里让服务端"头两次读仍返回旧值"，apply 必须**等到一致**再收工 ——
        #    否则 `--apply` 会自己报"还有漂移"，看着像没生效（真机踩过，2026-10-16）。
        state["policy"] = {"default_effect": "allow", "tool_defaults": []}
        S.apply(base, settle_tries=8, settle_wait=0.02)
        c.ok(S.diff(base) == [] and state["stale_reads"] == 0,
             "★★ 下发后要等它落地再回读（否则 --apply 假报漂移）",
             f"stale_reads={state.get('stale_reads')}｜{str(S.diff(base))[:80]}")
        # ⑤ 策略是"推"出来的，不是手写的第二份
        # ★ 2026-10-16：策略是"推"出来的 —— 只读 → allow；**非只读必须显式声明 policy_effect**
        #   才允许 allow（登记请求那个工具就是这种：它本身没危险，闸门在那一下点击上）。
        #   这条断言挡住的是"悄悄放行一个真会动手的工具"。
        _allows = [x["tool_name"] for x in M.policy_tool_defaults() if x["effect"] == "allow"]
        def _justified(n):
            t = next(x for x in M.TOOLS if x["name"] == n)
            return (bool(t["annotations"].get("readOnlyHint"))
                    or t.get("policy_effect") == "allow")
        c.ok(S.expected_policy()["tool_defaults"] == M.policy_tool_defaults()
             and all(_justified(n) for n in _allows),
             "★ allow 的工具要么只读、要么**显式声明**了 policy_effect（不许悄悄放行）",
             f"allow={_allows}｜未声明的={[n for n in _allows if not _justified(n)]}")
        # ⑥ 注解真的出在 tools/list 里（客户端靠它决定要不要弹确认）
        lst = M.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, DATA)
        c.ok(all("annotations" in t and "readOnlyHint" in t["annotations"]
                 for t in lst["result"]["tools"]),
             "★ tools/list 带官方四个注解 hints",
             str(lst["result"]["tools"][0].get("annotations")))
    finally:
        srv.shutdown()
    return c.report()


def test_agent_action_confirm() -> int:
    """★★ 真动作那条链：agent 只能**登记**，人点确认才开跑 —— 端到端验一遍。

    ★ 这是本项目红线的落地形态："动作永远由我们后端按白名单执行"。
      agent 那边没有任何能力启动它（工具只写一个小文件）；开跑只在
      `/ai/report-approve` 这一条路上，而它会**重新校验通道**再交给 report_start。
    """
    c = Checker()
    print(BAR); print("㊲ 待确认的「生成报告」请求（登记 → 人确认 → 才跑）"); print(BAR)
    import mcp_actions as M

    # 夹具里真实存在的四份具体数据集
    _SHORT_A = "neware_bts_188:27-188-10-1:247"
    _SHORT_B = "neware_bts_188:27-188-10-2:244"
    _SHORT_C = "neware_bts_188:27-188-10-3:265"
    _SHORT_D = "neware_bts_188:27-188-10-4:266"
    _clear_report_state()
    M.clear_pending(DATA)
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "控制台起不来"); return c.report()
        q0 = json.loads(get(base + "/ai/pending")[1])
        c.ok(q0 == {"pending": {}, "running": False}, "没请求时 /ai/pending 回空", str(q0))

        # ① 登记一条（模拟 agent 调的）
        M.write_pending(DATA, {"ds_a": _SHORT_A, "ds_b": _SHORT_B,
                               "ds_c": _SHORT_C, "ds_d": _SHORT_D,
                               "unfinished": ["D:测试数据黄坤1"],
                               "requested_at": "2026-01-01 00:00:00", "source": "agent"})
        q1 = json.loads(get(base + "/ai/pending")[1])
        c.ok(q1["pending"].get("ds_a") and q1["running"] is False,
             "★ 登记后 /ai/pending 能读到（首页据此弹确认条）", str(q1)[:80])

        # ② 人点「先不用」：请求清掉、**一个进程都不许起**
        r_reject = post(base + "/ai/report-reject")
        c.ok(json.loads(r_reject[1]).get("ok") is True and not M.read_pending(DATA),
             "★ 「先不用」→ 清掉请求", r_reject[1][:60])
        c.ok(console.report_state(DATA).get("state") != "running",
             "★★ 忽略之后**没有任何任务被起**（哨兵/状态都没动）", str(console.report_state(DATA)))

        # ③ 再登记 + 人点确认：含未完成数据集时必须带确认标记
        add_fake_entry()
        M.write_pending(DATA, {"ds_a": _SHORT_A, "ds_b": _SHORT_B,
                               "ds_c": _SHORT_C, "ds_d": _SHORT_D,
                               "unfinished": ["D:测试数据黄坤1"],
                               "requested_at": "2026-01-01 00:00:00", "source": "agent"})
        r_go0 = json.loads(post(base + "/ai/report-approve")[1])
        c.ok(r_go0.get("ok") is False and "未完成" in r_go0.get("msg", ""),
             "★★ 含未完成数据集未确认 → 拒绝且保留请求", str(r_go0)[:100])
        c.ok(bool(M.read_pending(DATA)), "未确认时请求仍在（可再次确认）")
        r_go = json.loads(post(base + "/ai/report-approve?confirm_unfinished=1")[1])
        st = console.report_state(DATA)
        c.ok(r_go.get("ok") is True, "★ 「开始生成」+ 确认未完成 → 起任务成功", str(r_go)[:80])
        c.ok([r_go.get(k) for k in ("ds_a", "ds_b", "ds_c", "ds_d")]
             == [_SHORT_A, _SHORT_B, _SHORT_C, _SHORT_D],
             "★ 确认成功回传四份 dataset_id", str(r_go)[:140])
        c.ok(st.get("state") == "running" and st.get("ds_a") == _SHORT_A
             and st.get("ch_a") == "10-1"
             and st.get("requested_by") == "agent" and st.get("source") in console.REPORT_SOURCES,
             "★ 状态里记四份 dataset_id、谁提的（source 只能 live/official/auto）",
             str(st)[:140])
        _ok_bad, _msg_bad = console.report_start(DATA, SHARE, _SHORT_A, _SHORT_B,
                                                 "agent-request", _SHORT_C, _SHORT_D)
        c.ok(_ok_bad is False and "来源" in _msg_bad,
             "★★ 来源传了非法值 → **当场拒绝**且说清原因",
             f"{_ok_bad}｜{_msg_bad[:60]}")
        c.ok(not M.read_pending(DATA), "★ 确认后请求清掉（不会重复弹）", "")

        # ④ 数据集现在不可用（请求是旧的/被删过）→ 确认时**重新校验**、当场作废
        _clear_report_state()
        M.write_pending(DATA, {"ds_a": _SHORT_A,
                               "ds_b": "neware_bts_188:27-188-10-2:999",
                               "ds_c": _SHORT_C, "ds_d": _SHORT_D,
                               "requested_at": "", "source": "agent"})
        r_bad = json.loads(post(base + "/ai/report-approve")[1])
        c.ok(r_bad.get("ok") is False and "不存在" in r_bad.get("msg", ""),
             "★★ 确认时**重新校验数据集**（不信任请求文件）→ 坏的当场作废",
             str(r_bad)[:90])
        c.ok(console.report_state(DATA).get("state") != "running"
             and not M.read_pending(DATA), "作废后没起任务、请求也清了", "")
        # ④b 请求只有两份（老格式/登记时漏了倍率那对）→ 确认时同样拒绝
        _clear_report_state()
        M.write_pending(DATA, {"ds_a": _SHORT_A, "ds_b": _SHORT_C,
                               "requested_at": "", "source": "agent"})
        r_two = json.loads(post(base + "/ai/report-approve")[1])
        c.ok(r_two.get("ok") is False and "四份" in r_two.get("msg", ""),
             "★★ 对话确认也必须四份（与 agent 登记规则一致）", str(r_two)[:90])
        c.ok(console.report_state(DATA).get("state") != "running"
             and not M.read_pending(DATA), "两份请求被拒后也没起任务", "")
        # ⑤ 没有请求时点确认 → 说清"已处理过"，不许起任务
        _clear_report_state()
        r_none = json.loads(post(base + "/ai/report-approve")[1])
        c.ok(r_none.get("ok") is False and console.report_state(DATA).get("state") != "running",
             "★ 没请求时点确认 → 明确拒绝（不会莫名起一份报告）", str(r_none)[:80])
    finally:
        M.clear_pending(DATA)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_agent_client() -> int:
    """与 Agent 的连接层（agent_client）：正常 / agent 报错 / 连不上 / 断在半路。

    ★ 这一层是"会不会静默坏"的重灾区：连不上时要能**降级**、agent 报错时要把原因
      原样带出来、流断在半路时别把已经拿到的正文丢掉。四条都钉住。
    """
    c = Checker()
    print(BAR); print("㉜ 与 Agent 的连接层（agent_client）"); print(BAR)
    import agent_client as A
    real = urllib.request.urlopen

    def fake(lines):
        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def __iter__(self): return iter([(x + chr(10)).encode() for x in lines])
        return lambda *a, **k: R()

    def d(o): return "data: " + json.dumps(o, ensure_ascii=False)

    try:
        urllib.request.urlopen = fake([
            d({"object": "response", "status": "created"}),
            d({"object": "content", "type": "text", "delta": True, "text": "你好"}),
            d({"object": "content", "type": "text", "delta": True, "text": "，我是助手"}),
            d({"object": "response", "status": "completed"})])
        ev = list(A.frames("问题"))
        c.ok(ev == [("delta", "你好"), ("delta", "，我是助手"), ("done", "你好，我是助手")],
             "★ 正常流：逐字片段 + 整段", str(ev))

        # ★ 它去调工具：界面要知道"它在查数据"（否则正文一个字没到，看着像卡住）。
        #   ⚠ 下面的帧是**真机抓下来的原文形状**（2026-10-16）：名字在 content[0].data.name、
        #     而且带 QwenPaw 的客户端前缀 `lab-actions__`；先来一帧没有 data 的"开始了"。
        #     我第一版按"直觉形状"（顶层 data.name、无前缀）写，真机上一路显示通用那句 ——
        #     所以这里必须照抄真机，不许再自己编。
        def _pc(name=None, out=None):
            """拼一帧工具调用/返回（与真机同形）。"""
            if out is not None:
                return d({"object": "message", "type": "plugin_call_output", "role": "tool",
                          "status": "completed",
                          "content": [{"type": "data", "data": {"name": name, "output": out}}]})
            return d({"object": "message", "type": "plugin_call", "role": "assistant",
                      "status": "completed",
                      "content": [{"type": "data",
                                   "data": {"name": name, "arguments": "{\"channel\": \"10-2\"}"}}]})

        urllib.request.urlopen = fake([
            d({"object": "message", "type": "plugin_call", "role": "assistant",
               "status": "in_progress", "content": []}),          # ← 这一帧没有 data
            _pc("lab-actions__lab_cell_summary"),                  # ← 带前缀
            _pc("lab-actions__lab_cell_summary", out="容量保持率 83.32%"),   # 返回帧不外发
            d({"object": "content", "type": "text", "delta": True, "text": "保持率 83.32%"}),
            d({"object": "response", "status": "completed"})])
        evt = list(A.frames("问题"))
        c.ok([x for x in evt if x[0] == "tool"] ==
             [("tool", A.TOOL_SAY_FALLBACK), ("tool", "正在查这颗电芯的数据…")],
             "★ 工具调用 → 只说「在做哪件事」；名字剥前缀后认得出来（不带参数/返回值）",
             str(evt))
        _evt_rest = [x for x in evt if x[0] != "tool"]
        c.ok([x[0] for x in _evt_rest] == ["tool_call", "delta", "done"]
             and _evt_rest[0][1].get("ok") is True
             and _evt_rest[0][1].get("tool") == "lab_cell_summary"
             and _evt_rest[1:] == [("delta", "保持率 83.32%"),
                                   ("done", "保持率 83.32%")],
             "★ 有返回的调用 → 一条 tool_call(ok=True)；delta/done 顺序不变（过滤 tool 后断言）",
             str(_evt_rest))
        urllib.request.urlopen = fake([
            _pc("lab-actions__lab_list_datasets"),
            _pc("lab-actions__没见过的新工具"),
            d({"object": "message", "type": "plugin_call", "status": "completed",
               "data": {"name": "lab_cell_summary"}}),             # ← 老形状也认
            d({"object": "response", "status": "completed"})])
        evu = list(A.frames("问题"))
        c.ok([x for x in evu if x[0] == "tool"] ==
             [("tool", "正在查已采集的数据集…"), ("tool", A.TOOL_SAY_FALLBACK),
              ("tool", "正在查这颗电芯的数据…")],
             "工具名没登记也照样说一句话（界面不会卡住不动）；顶层 data.name 形状也认", str(evu))
        # ★ 开场白点名的那两个工具，必须真在 mcp_actions 的工具表里（两边改名不同步 = 静默失效）
        import mcp_actions as MA
        named = [t for t in MA.tool_names() if t in A.PREAMBLE]
        c.ok(sorted(named) == sorted(MA.tool_names()),
             "★ 开场白点名的工具 == 工具表里的工具（改名必须两边一起改）",
             f"开场白提到 {named}｜工具表 {MA.tool_names()}")
        c.ok("完全一致" in A.PREAMBLE and "前缀" in A.PREAMBLE
             and "lab-actions__lab_cell_summary" in A.PREAMBLE,
             "★★ 开场白要求工具名与列表完全一致、不要去掉平台前缀",
             "")
        # ★ 开场白里那几条"硬规矩"是评测集逼出来的（它会替数据下结论、拿化成假象当衰减证据）。
        #   这几条是**文本级护栏**：删掉不会报错、但行为会退回去 —— 所以钉住它们的标题。
        _rules = ("不做价值判断", "不预测寿命", "跨样品别直接比大小", "先怀疑首圈",
                  "括号说明必须一起说", "只是「登记」")
        _miss = [r for r in _rules if r not in A.PREAMBLE]
        c.ok(not _miss, "★ 开场白里四条硬规矩都在（评测集逼出来的，别删）", str(_miss))

        urllib.request.urlopen = fake([d({"object": "response", "status": "failed",
                                          "error": {"code": "MODEL_EXECUTION_ERROR", "message": "x"}})])
        ev2 = list(A.frames("问题"))
        c.ok(ev2 and ev2[0][0] == "error" and ev2[0][1] == "MODEL_EXECUTION_ERROR",
             "★ agent 自己失败 → error 事件（原因原样带出来）", str(ev2))

        def boom(*a, **k): raise OSError("refused")
        urllib.request.urlopen = boom
        ev3 = list(A.frames("问题"))
        c.ok(ev3 and ev3[0][0] == "error" and ev3[0][1] == "AGENT_UNREACHABLE",
             "★ 连不上 → AGENT_UNREACHABLE（上层据此降级）", str(ev3))

        # ★ 409 = QwenPaw 同一会话上一轮还没收尾（真机追问时见过）。不能报成"连不上"。
        def http409(*a, **k):
            raise urllib.error.HTTPError("http://x", 409, "Conflict", {}, None)
        urllib.request.urlopen = http409
        ev409 = list(A.frames("问题"))
        c.ok(ev409 and ev409[0][0] == "error" and ev409[0][1] == "AGENT_BUSY"
             and "开始新对话" in ev409[0][2],
             "★★ 409 会话忙 → AGENT_BUSY，并告诉用户点「开始新对话」", str(ev409))

        def http500(*a, **k):
            raise urllib.error.HTTPError("http://x", 500, "Server Error", {}, None)
        urllib.request.urlopen = http500
        ev500 = list(A.frames("问题"))
        c.ok(ev500 and ev500[0][0] == "error" and ev500[0][1] == "AGENT_HTTP_500",
             "★ 其它 HTTP 错误带出真实状态码（不再笼统说连不上）", str(ev500))

        urllib.request.urlopen = fake([
            d({"object": "content", "type": "text", "delta": True, "text": "半句话"})])
        ev4 = list(A.frames("问题"))
        c.ok(ev4 == [("delta", "半句话"), ("done", "半句话")],
             "★ 流断在半路 → 已拿到的正文照常给出（不丢）", str(ev4))

        urllib.request.urlopen = fake([d({"object": "response", "status": "completed"})])
        ev5 = list(A.frames("问题"))
        c.ok(ev5 and ev5[0][0] == "error" and ev5[0][1] == "AGENT_EMPTY",
             "一个字都没有 → AGENT_EMPTY（不假装有回答）", str(ev5))

        # ★ 真机形状（2026-10-15 实测）：先逐字发片段，**最后再发一帧 delta=false 的完整值**。
        #   不加判断会把整段话拼两遍（界面看起来像它说了两遍）—— 这条专门钉住。
        urllib.request.urlopen = fake([
            d({"object": "content", "type": "text", "delta": True, "text": "我看不到"}),
            d({"object": "content", "type": "text", "delta": True, "text": "具体数据"}),
            d({"object": "content", "type": "text", "delta": False, "text": "我看不到具体数据"}),
            d({"object": "response", "status": "completed"})])
        ev6 = list(A.frames("问题"))
        c.ok(ev6 == [("delta", "我看不到"), ("delta", "具体数据"), ("done", "我看不到具体数据")],
             "★ 最后那帧 delta=false 的完整值**不加第二遍**（否则正文会重复）", str(ev6))
        # 片段一个都没收到时（异常流）→ 退回那帧完整值，而不是报"空"
        urllib.request.urlopen = fake([
            d({"object": "content", "type": "text", "delta": False, "text": "只有完整值"}),
            d({"object": "response", "status": "completed"})])
        ev7 = list(A.frames("问题"))
        c.ok(ev7 == [("done", "只有完整值")], "只有完整值时也能给出回答", str(ev7))

        # ★ 退化输出（2026-10-27 真机又出现）：模型重复感叹号到 max_tokens。
        #   上限把时长压到 ~22 秒，但那 1024 个字符不该送到页面 —— 开头护栏直接报错。
        c.ok(A._degenerate_prefix("！！！！！！！！！！！！") is True
             and A._degenerate_prefix("!!!!!!!!!!!!") is True
             and A._degenerate_prefix("好的，我来查一下 10-1 的数据。") is False
             and A._degenerate_prefix("……") is False,
             "★ 退化判定：连续标点判退化，正常中文/短省略号不误伤")
        urllib.request.urlopen = fake([
            d({"object": "content", "type": "text", "delta": True, "text": "！！！！"}),
            d({"object": "content", "type": "text", "delta": True, "text": "！！！！"}),
            d({"object": "content", "type": "text", "delta": True, "text": "！！！！"}),
            d({"object": "response", "status": "completed"})])
        evd = list(A.frames("问题"))
        c.ok([x[0] for x in evd] == ["error"] and evd[0][1] == "AGENT_DEGENERATED",
             "★★ 退化输出：一个字符都不外发，直接 AGENT_DEGENERATED（页面降级）", str(evd))
        urllib.request.urlopen = fake([
            d({"object": "content", "type": "text", "delta": False, "text": "！！！！！！！！！！！！！！！！"}),
            d({"object": "response", "status": "completed"})])
        evd2 = list(A.frames("问题"))
        c.ok(evd2 and evd2[0][0] == "error" and evd2[0][1] == "AGENT_DEGENERATED",
             "★ 只有完整值时也挡退化", str(evd2))
        urllib.request.urlopen = fake([
            d({"object": "content", "type": "text", "delta": True, "text": "……"}),
            d({"object": "content", "type": "text", "delta": True, "text": "好的"}),
            d({"object": "response", "status": "completed"})])
        evp = list(A.frames("问题"))
        c.ok(evp == [("delta", "……好的"), ("done", "……好的")],
             "★ 开头是少量标点、随后出现正文 → 合并放行（不误杀）", str(evp))
    finally:
        urllib.request.urlopen = real
    return c.report()


def test_context_budget() -> int:
    """上下文预算（`context_budget.py`）：读 /v1/models、压缩点、估算、三态、CLI。

    ★ 只测"估算/记账"这一层：它**拦不住** QwenPaw 发超长上下文（不在本仓库）。
    """
    c = Checker()
    print(BAR); print("㉞ 上下文预算：读 /v1/models、压缩点、估算、三态、CLI"); print(BAR)
    import context_budget as CB
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Resp:
        def __init__(self, raw):
            self.raw = raw if isinstance(raw, bytes) else json.dumps(raw).encode("utf-8")

        def read(self):
            return self.raw

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    real_urlopen = CB.urllib.request.urlopen
    calls: list[tuple] = []

    def fake_urlopen(url, timeout=None):
        calls.append((str(getattr(url, "full_url", url)), timeout))
        return _Resp({"object": "list", "data": [
            {"id": "big", "max_model_len": 262144},
            {"id": "small", "max_model_len": 131072},
            {"id": "zero", "max_model_len": 0},
            {"id": "negative", "max_model_len": -1},
            {"id": "missing"},
            "not-a-dict",
        ]})

    try:
        CB.urllib.request.urlopen = fake_urlopen
        got = CB.read_max_model_len()
        c.ok(got == 131072,
             "★ 取所有正 max_model_len 的最小值（多模型按最小窗口）", str(got))
        c.ok(calls and calls[0][0].endswith("/v1/models") and calls[0][1] == 2.0,
             "★ GET /v1/models，默认超时 2 秒", str(calls[:1]))

        CB.urllib.request.urlopen = lambda *a, **k: _Resp(b"{not json")
        c.ok(CB.read_max_model_len() is None, "坏 JSON → None（不猜）")

        def _boom(*args, **kwargs):
            raise urllib.error.URLError("connection refused")

        CB.urllib.request.urlopen = _boom
        c.ok(CB.read_max_model_len() is None, "连不上 → None（不猜）")
    finally:
        CB.urllib.request.urlopen = real_urlopen

    c.ok(CB.compaction_point(131072) == 104858,
         "★ 131072 → 压缩点 104858（0.8×）", str(CB.compaction_point(131072)))
    c.ok(CB.compaction_point(2048) == 1638,
         "2048 → 压缩点 1638", str(CB.compaction_point(2048)))

    c.ok(CB.estimate_tokens("") == 2000, "空文本 = 固定开销 2000", str(CB.estimate_tokens("")))
    c.ok(CB.estimate_tokens("汉" * 10) == 2010,
         "★ CJK 10 字 = 2000 + 10", str(CB.estimate_tokens("汉" * 10)))
    c.ok(CB.estimate_tokens("a" * 10) == 2003,
         "非 CJK 10 字 = 2000 + 3（0.3/字，向上取整）", str(CB.estimate_tokens("a" * 10)))
    c.ok(CB.estimate_tokens("汉a" * 5) == 2007,
         "中英混合向上取整（5 + 1.5 → 7）", str(CB.estimate_tokens("汉a" * 5)))
    c.ok(CB.estimate_tokens("汉" * 10) > CB.estimate_tokens("a" * 10),
         "★ 同样字数，中文估得比英文多")

    real_read = CB.read_max_model_len
    try:
        CB.read_max_model_len = lambda base=None, timeout=CB.HTTP_TIMEOUT: 131072
        ok = CB.check("你好")
        c.ok(set(ok) == {"max_model_len", "budget", "estimated", "level"},
             "★ check 返回四项", str(ok))
        c.ok(ok["max_model_len"] == 131072 and ok["budget"] == 104858
             and ok["level"] == "ok" and ok["estimated"] <= ok["budget"],
             "level=ok：短文本远低于压缩点", str(ok))

        warn = CB.check("汉" * 105000)
        c.ok(warn["level"] == "warn" and warn["estimated"] > warn["budget"],
             "★ level=warn：估算超过压缩点（只告警，不拦截）", str(warn))

        CB.read_max_model_len = lambda base=None, timeout=CB.HTTP_TIMEOUT: None
        unknown = CB.check("你好")
        c.ok(unknown["level"] == "unknown" and unknown["max_model_len"] is None
             and unknown["budget"] is None,
             "★ level=unknown：读不到窗口就空着，不猜 128k", str(unknown))
    finally:
        CB.read_max_model_len = real_read

    # ---- CLI：--check --json（真起一个假 /v1/models） ----
    class _FakeModels(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.split("?", 1)[0] != "/v1/models":
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps({"object": "list", "data": [
                {"id": "m", "max_model_len": 131072}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeModels)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        env = dict(os.environ,
                   CONTEXT_MODEL_BASE=f"http://127.0.0.1:{srv.server_address[1]}",
                   PYTHONIOENCODING="utf-8")
        p = subprocess.run([sys.executable, str(APP_DIR / "context_budget.py"),
                            "--check", "--json"],
                           cwd=str(ROOT), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
        c.ok(p.returncode == 0, "CLI --check --json rc=0", (p.stderr or "")[-200:])
        try:
            obj = json.loads(p.stdout)
        except json.JSONDecodeError as exc:
            obj = {}
            c.ok(False, "CLI 输出是纯 JSON", str(exc))
        c.ok(obj.get("max_model_len") == 131072 and obj.get("budget") == 104858
             and obj.get("level") == "ok",
             "★ CLI 显示 131072/104858 → ok（部署烟测口径）", str(obj))
    finally:
        srv.shutdown()
        srv.server_close()

    env = dict(os.environ,
               CONTEXT_MODEL_BASE=f"http://127.0.0.1:{free_port()}",
               PYTHONIOENCODING="utf-8")
    p2 = subprocess.run([sys.executable, str(APP_DIR / "context_budget.py"),
                         "--check", "--json"],
                        cwd=str(ROOT), env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    c.ok(p2.returncode == 0, "CLI 读不到模型端口 rc=0（unknown 不算失败）",
         (p2.stderr or "")[-200:])
    try:
        obj2 = json.loads(p2.stdout)
    except json.JSONDecodeError:
        obj2 = {}
    c.ok(obj2.get("level") == "unknown" and obj2.get("max_model_len") is None
         and obj2.get("budget") is None,
         "★ CLI 读不到 → unknown，不猜", str(obj2))
    return c.report()


def test_ai_ask_route() -> int:
    """`/ai/ask` 端到端：真 SSE（chunked）+ 工具留痕 / 零调用 / 旧号 / 错误路径。

    ★ 用**真的 HTTP**（chunked 编码、逐帧写出）而不是直接调生成器 ——
      "能不能真流式"取决于传输层，这一层出错是看不出来的。
    ★ 批 2：completed 调用 + plugin_call_output 必须被 chat_routes 的 `tool_call`
      分支接住（不能再落进 else 当 error）—— 旁路写 1 行、trace 写 tool+answer 两行；
      纯文本流则 `tools_used=0/no_tool_call=true` 且不产生旁路。
    """
    c = Checker()
    print(BAR); print("㉝ /ai/ask：真流式问答（假 agent 端到端 + 工具留痕）"); print(BAR)
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import agent_client as A

    # 假 agent 的帧表：每个请求前换一次（请求是串行的，不会打架）。
    frames: list[dict] = []
    chat_dir = DATA.resolve().parent / "chat_sessions"
    logs_dir = (TMP / "ui_ai_agent_logs").resolve()
    logs_err = (TMP / "ui_ai_agent_logs_err").resolve()
    shutil.rmtree(logs_dir, ignore_errors=True)
    shutil.rmtree(logs_err, ignore_errors=True)

    def _pc_call(name: str, out=None) -> dict:
        """真机同形的 plugin_call / plugin_call_output 帧。"""
        if out is not None:
            return {"object": "message", "type": "plugin_call_output", "role": "tool",
                    "status": "completed",
                    "content": [{"type": "data", "data": {"name": name, "output": out}}]}
        return {"object": "message", "type": "plugin_call", "role": "assistant",
                "status": "completed",
                "content": [{"type": "data",
                             "data": {"name": name,
                                      "arguments": "{\"channel\": \"10-2\"}"}}]}

    def _trace_rows(log_root: Path) -> list[dict]:
        """读该日志目录下所有 agent trace 行（目录可能还没建 → 空）。

        ★ `context.jsonl` 是批 5 的上下文告警旁路，不是 trace（没有 kind 字段）；
          断言 trace 时排除它，免得把两种记录混在一起数。
        """
        rows: list[dict] = []
        for p in sorted((Path(log_root) / "agent").glob("*.jsonl")):
            if p.name == "context.jsonl":
                continue
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        return rows

    def _make_session(base: str, question: str) -> str:
        req = urllib.request.Request(
            base + "/ai/sessions",
            data=json.dumps({"question": question}).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "X-Lab-Write-Token": _UI_AI_WRITE_TOKEN}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))["sid"]

    class FakeAgent(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for f in list(frames):
                self.wfile.write(("data: " + json.dumps(f, ensure_ascii=False) + chr(10) + chr(10)).encode())
                self.wfile.flush()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeAgent)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]

    # 假 vLLM：`/v1/models` 故意给两个模型（2048 / 4096）——预算取最小窗口 2048，
    # 压缩点 1638 < 固定开销 2000，所以第一轮一定是 warn（用来验 context.jsonl）。
    class FakeModels(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_GET(self):
            if self.path.split("?", 1)[0] != "/v1/models":
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps({"object": "list", "data": [
                {"id": "small", "max_model_len": 2048},
                {"id": "big", "max_model_len": 4096},
            ]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    model_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeModels)
    threading.Thread(target=model_srv.serve_forever, daemon=True).start()
    model_base = f"http://127.0.0.1:{model_srv.server_address[1]}"

    old_base = A.AGENT_BASE
    A.AGENT_BASE = f"http://127.0.0.1:{port}"
    cport = free_port()
    # ★ BATTERYLAB_LOGS_DIR 指到 tmp：trace/context 的断言只看这次运行写出的行。
    proc = start_server(cport, env={"AGENT_BASE": A.AGENT_BASE,
                                    "BATTERYLAB_LOGS_DIR": str(logs_dir),
                                    "CONTEXT_MODEL_BASE": model_base})
    base = f"http://127.0.0.1:{cport}"
    try:
        if not wait_up(base):
            c.ok(False, "控制台起不来"); return c.report()

        # ---- ① 平台会话 + 一次工具调用：SSE 照旧、done 带记账、旁路/trace 各就位 ----
        sid_a = _make_session(base, "你是谁")
        _answer_a = "我是电池平台的助手，本次 83.32%"
        frames[:] = [
            # 真机同形：先来一帧没有 data 的"开始了"（不产生调用），再来 completed。
            {"object": "message", "type": "plugin_call", "role": "assistant",
             "status": "in_progress", "content": []},
            _pc_call("lab-actions__lab_cell_summary"),
            _pc_call("lab-actions__lab_cell_summary", out="容量保持率 83.32%"),
            {"object": "content", "type": "text", "delta": True,
             "text": "我是电池平台的助手，"},
            {"object": "content", "type": "text", "delta": True,
             "text": "本次 83.32%"},
            {"object": "response", "status": "completed"},
        ]
        _ask_a = urllib.request.Request(
            base + "/ai/ask?q=" + urllib.parse.quote("你是谁")
            + "&sid=" + urllib.parse.quote(sid_a),
            headers={"X-Lab-Write-Token": _UI_AI_WRITE_TOKEN})
        with urllib.request.urlopen(_ask_a, timeout=30) as r:
            raw = r.read().decode("utf-8", "replace")
            c.ok(r.headers.get("Content-Type", "").startswith("text/event-stream"),
                 "★ /ai/ask 是 text/event-stream", r.headers.get("Content-Type"))
        c.ok((r.headers.get("Transfer-Encoding") or "").lower() == "chunked",
             "★ 走 chunked（HTTP/1.0 那种「读到连接关闭为止」会被缓存住、就不流式了）",
             r.headers.get("Transfer-Encoding"))
        c.ok("event: delta" in raw and '"text": "我是电池平台的助手，"' in raw,
             "★ 逐字片段原样转出来", raw[:120])
        c.ok("event: status" in raw and A.TOOL_SAY_FALLBACK in raw,
             "★ 它去查数据 → 先来一条 status（界面上说「正在查…」，不是空等）", raw[:160])
        c.ok("正在查这颗电芯的数据…" in raw,
             "★ completed 调用把 status 换成准绳话术（工具名已登记）", raw[:200])
        c.ok(raw.index("event: status") < raw.index("event: delta"),
             "★ status 在正文之前（正文一到就把这句盖掉）", "")
        _before_delta = raw.split("event: delta")[0]
        c.ok('"channel"' not in _before_delta and "10-2" not in _before_delta,
             "★ status 里不带工具参数（现场信息不外流）", _before_delta[:120])
        c.ok("event: tool_call" not in raw,
             "★ tool_call 只做内部记账，不转发给界面（界面仍只有 status/delta/done）")
        c.ok("event: done" in raw, "★ 有 done 事件")
        _done = json.loads(raw.split("event: done")[1].split("data: ", 1)[1].split(chr(10))[0])
        # 2026-12-11 数据回执（B 方案）：done.text = 模型正文 + 平台拼的回执；
        # “Guard 不改正文”仍成立 —— 正文必须以模型原文开头、一个字不改。
        c.ok(_done["text"].startswith(_answer_a)
             and "—— 数据回执 ——" in _done["text"]
             and "83.32%" in _done["text"],
             "★★ done 正文逐字不改，后附平台数据回执（字段来自工具返回）", str(_done)[:120])
        # ★ 指路按钮 = 回答里**真提到**的那几条（不是无条件全给）——
        #   用户 2026-10-16 反馈"下面又有四个小按钮，难道不重复"。
        #   这句回答里没有"数据/报告/在跑"这类词 → 一条都不给。
        _ids = [a["id"] for a in _done["actions"]]
        c.ok(_ids == [], "★ 答完就没下文的 → 不给指路按钮（不再是重复的四条）", str(_ids))
        c.ok(all(a["id"] in [x["id"] for x in ui_ai.ACTIONS] for a in _done["actions"]),
             "★ 动作永远是**我们自己的**指路动作（agent 决定不了）", str(_ids))
        c.ok(_done.get("tools_used") == 1 and _done.get("no_tool_call") is False,
             "★ done 带 tools_used=1 / no_tool_call=false（批 2 零调用标记）", str(_done)[:160])
        c.ok(_done.get("guard") == {"checked": 1, "violations": []},
             "★★ done 带 guard：83.32% 在工具输出里 → violations=[]（只观察）",
             str(_done.get("guard")))

        # ★ 上下文记账（批 5）：done 带 context；warn 落 context.jsonl（不挡回答）
        _ctx = _done.get("context") or {}
        c.ok(set(_ctx) == {"max_model_len", "budget", "estimated", "level"},
             "★ done 带 context 四项（text/actions/guard 不变）", str(_ctx))
        c.ok(_ctx.get("max_model_len") == 2048 and _ctx.get("budget") == 1638
             and _ctx.get("level") == "warn",
             "★★ context 读 /v1/models（多模型取最小 2048）→ 压缩点 1638 → warn",
             str(_ctx))
        c.ok(isinstance(_ctx.get("estimated"), int) and _ctx["estimated"] > _ctx["budget"],
             "★ estimated 确实超了压缩点（warn 不是白报）", str(_ctx))
        _ctx_rows = []
        _ctx_path = logs_dir / "agent" / "context.jsonl"
        if _ctx_path.is_file():
            _ctx_rows = [json.loads(x) for x in
                         _ctx_path.read_text(encoding="utf-8").splitlines() if x.strip()]
        c.ok(len(_ctx_rows) == 1, "★ level=warn 落一行 context.jsonl", str(len(_ctx_rows)))
        _ctx_rec = _ctx_rows[0] if _ctx_rows else {}
        c.ok(set(_ctx_rec) == {"ts", "session_id", "turn_id", "estimated",
                               "budget", "max_model_len"},
             "★ context.jsonl 字段齐全", str(sorted(_ctx_rec)))
        c.ok(_ctx_rec.get("session_id") == sid_a
             and _ctx_rec.get("estimated") == _ctx.get("estimated")
             and _ctx_rec.get("budget") == 1638
             and _ctx_rec.get("max_model_len") == 2048
             and bool(_ctx_rec.get("ts")) and bool(_ctx_rec.get("turn_id")),
             "★ context.jsonl 记的是这一轮（sid/estimated/budget/窗口）",
             str(_ctx_rec)[:200])

        # 旁路 1 行（脱敏字段齐全、参数只留白名单、返回只留摘要）
        sidecar = chat_dir / (sid_a + ".tools.jsonl")
        c.ok(sidecar.is_file(), "★ 平台会话写了工具旁路", str(sidecar))
        _tool_rows = ([json.loads(x) for x in sidecar.read_text(encoding="utf-8").splitlines()
                       if x.strip()] if sidecar.is_file() else [])
        c.ok(len(_tool_rows) == 1, "旁路恰好 1 条", str(len(_tool_rows)))
        _rec = _tool_rows[0] if _tool_rows else {}
        c.ok(set(_rec) == {"type", "ts", "session_id", "turn_id", "tool", "args",
                           "args_digest", "ok", "output_chars", "output_excerpt",
                           "dataset_ids", "dataset_version", "data_fingerprint"},
             "★ 旁路字段齐全（type/tool/args/摘要/数据集指纹）", str(sorted(_rec)))
        c.ok(_rec.get("type") == "tool" and _rec.get("tool") == "lab_cell_summary"
             and _rec.get("args") == {"channel": "10-2"} and _rec.get("ok") is True,
             "★ 旁路：类型/工具名/白名单参数/ok 都对", str(_rec)[:180])
        c.ok(_rec.get("output_chars") == len("容量保持率 83.32%")
             and _rec.get("output_excerpt") == "容量保持率 83.32%",
             "★ 旁路只留返回摘要（output_chars + ≤500 字 excerpt）", str(_rec)[:180])
        c.ok(_rec.get("dataset_ids") == [] and _rec.get("dataset_version") is None
             and _rec.get("data_fingerprint") is None,
             "★ 取不到 dataset_* 就写空/null，不编", str(_rec)[:180])
        c.ok(_rec.get("session_id") == sid_a and bool(_rec.get("turn_id")),
             "★ 旁路带会话号与 turn_id", str(_rec)[:180])
        c.ok(_ctx_rec.get("turn_id") == _rec.get("turn_id"),
             "★ context.jsonl 与旁路/ trace 是同一轮（turn_id 一致）",
             str(_ctx_rec)[:180])

        # 主会话仍只有 user/assistant（旁路不混进历史）
        _main = [json.loads(x) for x in (chat_dir / (sid_a + ".jsonl"))
                 .read_text(encoding="utf-8").splitlines() if x.strip()]
        _pairs = [(m.get("role"), m.get("text")) for m in _main if m.get("type") == "msg"]
        c.ok(len(_pairs) == 2 and _pairs[0] == ("user", "你是谁")
             and _pairs[1][0] == "assistant" and _pairs[1][1].startswith(_answer_a)
             and "—— 数据回执 ——" in _pairs[1][1],
             "★ 主 JSONL 仍只有 user/assistant 两条（assistant 带数据回执）", str(_pairs)[:160])
        c.ok(all(m.get("type") in ("meta", "msg") for m in _main),
             "★ 主 JSONL 没有混进工具记录")

        # trace：一次 tool + 一次 answer，turn_id 对得上，不存完整返回
        _rows_a = [row for row in _trace_rows(logs_dir) if row.get("session_id") == sid_a]
        c.ok([row.get("kind") for row in _rows_a] == ["tool", "answer"],
             "★ trace 有 tool + answer 两行（顺序：调用在前）", str(_rows_a)[:200])
        _trow = _rows_a[0] if _rows_a else {}
        _arow = _rows_a[1] if len(_rows_a) > 1 else {}
        c.ok(_trow.get("tool") == "lab_cell_summary"
             and _trow.get("args_digest") == _rec.get("args_digest")
             and _trow.get("turn_id") == _rec.get("turn_id"),
             "★ trace tool 行与旁路同一次调用（args_digest / turn_id 一致）", str(_trow)[:200])
        c.ok(_trow.get("ok") is True and _trow.get("dataset_ids") == []
             and _trow.get("dataset_version") is None and _trow.get("data_fingerprint") is None,
             "★ trace tool 行字段正确（取不到 dataset_* 写 null）", str(_trow)[:200])
        c.ok(_arow.get("tools_used") == 1
             and _arow.get("guard_result") == {"checked": 1, "violations": []}
             and _arow.get("turn_id") == _rec.get("turn_id"),
             "★ trace answer 行：tools_used=1、Guard 结论落盘、turn_id 一致",
             str(_arow)[:200])
        c.ok("83.32" not in json.dumps(_rows_a, ensure_ascii=False),
             "★ trace 不存完整返回（摘要只在旁路里）")

        # ★ 关掉假 vLLM：下一轮读不到窗口 → level=unknown，但回答必须照常给。
        model_srv.shutdown()
        model_srv.server_close()

        # ---- ② 零调用：普通文本流 → tools_used=0 / no_tool_call=true、旁路为空 ----
        sid_b = _make_session(base, "零调用")
        frames[:] = [
            {"object": "content", "type": "text", "delta": True, "text": "你好"},
            {"object": "response", "status": "completed"},
        ]
        _ask_b = urllib.request.Request(
            base + "/ai/ask?q=" + urllib.parse.quote("你好")
            + "&sid=" + urllib.parse.quote(sid_b),
            headers={"X-Lab-Write-Token": _UI_AI_WRITE_TOKEN})
        with urllib.request.urlopen(_ask_b, timeout=30) as rb:
            raw_b = rb.read().decode("utf-8", "replace")
        _done_b = json.loads(raw_b.split("event: done")[1].split("data: ", 1)[1].split(chr(10))[0])
        c.ok(_done_b.get("tools_used") == 0 and _done_b.get("no_tool_call") is True,
             "★ 零调用：tools_used=0 / no_tool_call=true", str(_done_b)[:160])
        c.ok(_done_b.get("guard") == {"checked": 0, "violations": []},
             "★ 零调用 + 无数字：guard 为空（不误报）", str(_done_b.get("guard")))
        _ctx_b = _done_b.get("context") or {}
        c.ok(_ctx_b.get("level") == "unknown" and _ctx_b.get("max_model_len") is None
             and _ctx_b.get("budget") is None
             and isinstance(_ctx_b.get("estimated"), int),
             "★★ 模型端口读不到 → context.level=unknown（不猜窗口、不挡回答）",
             str(_ctx_b))
        c.ok(_done_b.get("text") == "你好",
             "★ unknown 路径回答照常送达（done.text 不变）", str(_done_b)[:120])
        _ctx_rows_after = ([json.loads(x) for x in _ctx_path.read_text(encoding="utf-8")
                            .splitlines() if x.strip()] if _ctx_path.is_file() else [])
        c.ok(len(_ctx_rows_after) == 1,
             "★ 只有 warn 落 context.jsonl；unknown 不写", str(len(_ctx_rows_after)))
        c.ok(not (chat_dir / (sid_b + ".tools.jsonl")).exists(),
             "★ 零调用不产生旁路文件")
        _rows_b = [row for row in _trace_rows(logs_dir) if row.get("session_id") == sid_b]
        _kb = [(row.get("kind"), row.get("tools_used")) for row in _rows_b]
        c.ok(_kb == [("answer", 0)],
             "★ 零调用 trace 仍有一行 answer（tools_used=0）", str(_kb))

        # ---- ③ 旧 web- 号：不写旁路，但 trace 照写（含工具行） ----
        (chat_dir / "t1.tools.jsonl").unlink(missing_ok=True)
        frames[:] = [
            _pc_call("lab-actions__lab_cell_summary"),
            _pc_call("lab-actions__lab_cell_summary", out="旧页面用的返回"),
            {"object": "content", "type": "text", "delta": True, "text": "旧页面回答"},
            {"object": "response", "status": "completed"},
        ]
        _ask_l = urllib.request.Request(
            base + "/ai/ask?q=" + urllib.parse.quote("旧问题") + "&sid=t1",
            headers={"X-Lab-Write-Token": _UI_AI_WRITE_TOKEN})
        with urllib.request.urlopen(_ask_l, timeout=30) as rl:
            raw_l = rl.read().decode("utf-8", "replace")
        _done_l = json.loads(raw_l.split("event: done")[1].split("data: ", 1)[1].split(chr(10))[0])
        c.ok(_done_l.get("tools_used") == 1, "旧号这一轮也照常记账（tools_used=1）",
             str(_done_l)[:120])
        c.ok(not (chat_dir / "t1.tools.jsonl").exists(),
             "★ 旧 web- 号不写旁路（没有平台会话文件）")
        _rows_l = [row for row in _trace_rows(logs_dir) if row.get("session_id") == "t1"]
        c.ok([row.get("kind") for row in _rows_l] == ["tool", "answer"],
             "★ 旧号 trace 仍有 tool + answer 两行", str(_rows_l)[:160])

        # ---- ④ agent 挂了 → error 事件，trace 仍记 answer 行 ----
        # ★ 得**另起一个控制台**（AGENT_BASE 是它启动时从环境变量读的，本进程改没用）。
        A.AGENT_BASE = "http://127.0.0.1:9"          # 打不通
        cport2 = free_port()
        proc2 = start_server(cport2, env={"AGENT_BASE": "http://127.0.0.1:9",
                                          "BATTERYLAB_LOGS_DIR": str(logs_err)})
        try:
            if not wait_up("http://127.0.0.1:%d" % cport2):
                c.ok(False, "第二个控制台起不来")
            _ask_e = urllib.request.Request(
                "http://127.0.0.1:%d/ai/ask?q=x&sid=t2" % cport2,
                headers={"X-Lab-Write-Token": _UI_AI_WRITE_TOKEN})
            with urllib.request.urlopen(_ask_e, timeout=30) as r2:
                raw2 = r2.read().decode("utf-8", "replace")
        finally:
            proc2.terminate()
            try:
                proc2.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc2.kill()
        c.ok("event: error" in raw2 and "AGENT_UNREACHABLE" in raw2,
             "★ agent 连不上 → error 事件（前端据此退回规则后端）", raw2[:140])
        _rows_e = _trace_rows(logs_err)
        _ke = [(row.get("kind"), row.get("session_id"), row.get("tools_used"))
               for row in _rows_e]
        c.ok(_ke == [("answer", "t2", 0)],
             "★ error 路径 trace 有 answer 行、tools_used 正确", str(_ke)[:180])
        c.ok(all(row.get("guard_result") is None for row in _rows_e),
             "★ error 路径 guard_result=None（没回答就不判定）")
    finally:
        A.AGENT_BASE = old_base
        srv.shutdown()
        model_srv.shutdown()
        model_srv.server_close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_fig_titles_match_report() -> int:
    """★ 页面上的**图题与图序**必须与报告一致（report_build.py 的 _FIG_ZH）。

    两处写法是刻意的（页面要用中文图题 + 按报告图序）；一致靠这条断言钉住 ——
    改了一边没改另一边，页面就会出现"图名跟报告不一样 / 顺序对不上"，
    而且**从别处看不出来**。
    """
    c = Checker()
    print(BAR); print("㉛ 图题与图序：与 report_build 同源"); print(BAR)
    src = Path(str(APP_DIR / "report_build.py")).read_text(encoding="utf-8")
    i = src.index("_FIG_ZH = (")
    j = src.index(")", src.index("对比_平均电压", i))
    block = src[i:j + 1]
    c.ok("长循环性能对比" in block, "真的读到了 report_build 里的那张表（防读错地方）", block[:60])
    for pre, title in ui_ai.FIG_TITLES:
        c.ok(f'("{pre}", "{title}")' in block,
             f"图题一致：{pre} → {title}")
    c.ok(len(ui_ai.FIG_TITLES) == block.count('("'),
         "条目数一致（report_build 里加/减一条这里也得跟）",
         "页面 %d 条 / report_build %d 条" % (len(ui_ai.FIG_TITLES), block.count('("')))
    c.ok(ui_ai.DQDV_PREFIX == "dQdV_", "dQdV 前缀两处一致（report_build 按它命名）",
         ui_ai.DQDV_PREFIX)
    return c.report()


def test_run_page_aimods() -> int:
    """★ 嵌进页面的模块表必须与 ui_ai.modules() 逐项一致（唯一出处的回归闸）。"""
    c = Checker()
    html = ui_ai.render_ai_run(DATA, SHARE, {"a": "10-1", "b": "10-2"}).decode("utf-8")
    print(BAR); print("⑫ 模块表嵌入（唯一出处）"); print(BAR)
    m = re.search(r"var AIMODS = (\[.*?\]);", html, re.S)
    c.ok(m is not None, "★ 页面里有 AIMODS 定义")
    if m:
        got = json.loads(m.group(1))
        want = [{"mark": mk, "name": nm} for mk, nm in ui_ai.modules()]
        c.ok(got == want, "★ AIMODS 与 modules() 完全一致", json.dumps(got, ensure_ascii=False)[:200])
    return c.report()


def test_aimods_escaping() -> int:
    """★ 把数据嵌进 <script> 的唯一防线：`<` 必须转成 \\u003c。

    ⚠ 旧写法（在整页上找 `</script`）**恒真** —— 现有标记里根本没有 `<`，
      所以那条转义从来没被验过。这里直接喂一个含 `</script>` 的名字进去。
    """
    c = Checker()
    print(BAR); print("⑭ AIMODS 转义（嵌进 <script> 的唯一防线）"); print(BAR)
    import ui.run_page as run_page
    old = run_page.MODULE_BY_MARK
    danger = "危险 </script><script>alert(1)</script>"
    try:
        bad = dict(old)
        bad[next(iter(bad))] = danger
        run_page.MODULE_BY_MARK = bad
        out = ui_ai._aimods_json()
        c.ok("</script" not in out, "★ 输出里没有裸的 </script（不会把脚本截断）", out[:160])
        c.ok("<" not in out, "★ 输出里一个裸的 < 都没有", out[:160])
        c.ok("\\u003c" in out, "★ 用 \\u003c 顶替（标准做法）", out[:160])
        # 语义还得对：转义后仍是合法 JSON、取回来还是那个名字
        c.ok(json.loads(out)[0]["name"] == danger, "★ 转义后 json.loads 拿回来的名字不变")
    finally:
        run_page.MODULE_BY_MARK = old
    return c.report()


def test_metrics() -> int:
    c = Checker()
    chs = ["10-1", "10-2", "10-3", "10-4"]
    print(BAR); print("⑮ 四颗电芯关键指标（现算 · 不折算比容量）"); print(BAR)
    rows = ui_ai.metrics_rows(DATA, chs)
    names = [r[0] for r in rows]
    c.ok(rows and names[0] == "循环数", "第一行是循环数", str(names[:2]))
    c.ok("首圈放电容量 / mAh" in names and "末圈放电容量 / mAh" in names,
         "两个容量行都带 mAh（绝对量）", str(names))
    c.ok(not any("比容量" in n for n in names),
         "★ 不出现「比容量」（它要活性物质质量，页面不擅自折算）", str(names))
    c.ok(any("DCIR" in n for n in names), "有内阻 DCIR 行")
    c.ok(len(rows) == 6, f"恰好 6 行", str(len(rows)))
    c.ok(all(len(r) == 1 + len(chs) for r in rows), "每行 = 指标名 + 四颗")
    c.ok(rows[0][1] != "—", "10-1 有真实数据（夹具里有它的 steps.csv）")
    c.ok(rows[0][2] == "—" or rows[0][2].isdigit(), "缺数据的那颗不崩、给 — 或真值")
    html = ui_ai.metrics_html(DATA, chs)
    c.ok(html.count("data-cell=") == 6 * len(chs), "★ 每个单元格都带 data-cell（逐格填的定位）",
         str(html.count("data-cell=")))
    c.ok(">循环数<" in html and "mAh" in html and "mΩ" in html and "%" in html,
         "行名与三个单位都在")
    # ★ 2026-10-16：基准圈统一成第 4 圈（用户拍板）→ 行名与表注跟着改。
    #   （原来这里是"相对第 1 圈"+"两处口径不同、不可直接对比"——那两句现在都不成立了。）
    c.ok("容量保持率（基线第 4 圈）/ %" in names,
         "★ 保持率行名写明基准（基线第 4 圈）", str(names))
    c.ok("第 4 圈</b>为基准" in html and "与报告同一口径" in html and "不可直接对比" not in html,
         "★ 表注写明与报告同口径（不再说「不可直接对比」）")
    c.ok("第 1 圈为基准" not in html, "★ 表里不再出现「以第 1 圈为基准」的旧说法")
    # ★ H4：表题跟**真实列数**走；没有通道就整表不渲染。
    html2 = ui_ai.metrics_html(DATA, ["10-1", "10-2"])
    c.ok(">2 颗电芯关键指标</h5>" in html2,
         "★ 两通道 → 表题是「2 颗电芯关键指标」（不许写死四颗）")
    c.ok("<th></th>" not in html2 and html2.count("data-cell=") == 6 * 2,
         "★ 只有 2 个真列、没有空列", str(html2.count("data-cell=")))
    c.ok(ui_ai.metrics_html(DATA, []) == "" and ui_ai.metrics_html(DATA, ["", "", "", ""]) == "",
         "★ 一个通道都没有 → 整表不渲染（返回空串）")
    return c.report()


def test_metrics_newest_dataset() -> int:
    """★ 一个通道有多份数据集时，指标表必须用**当前**那份 —— 不是 manifest 里的第一条。

    2026-10-15 真机踩到：盒子上 10-1 有 247/263/282 三份，"第一条"是最老那份
    ⇒ 页面显示「1 圈 / 0.0009 mAh」，而当前那份是 92 圈 / 0.5977 mAh（跟报告打架，
    而且**从页面上看不出来是哪份**）。这条测试把"取当前那份"钉死。
    """
    c = Checker()
    print(BAR); print("㉓ 指标表取「当前那份」数据集（不是最老的）"); print(BAR)
    root = TMP / "console_pick"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)

    def mk(tid: int, cap: float, cyc: int) -> dict:
        d = root / "channel=27-188-10-9" / f"testid={tid}"
        d.mkdir(parents=True)
        lines = ["startseqid,endseqid,stepid,cycleid,steptype,cap,eng,dcir"]
        for i in range(1, cyc + 1):
            lines.append(f"{i*2},{i*2},1,{i},dc,{cap},0.001,1000")
            lines.append(f"{i*2+1},{i*2+1},2,{i},cc,{cap},0.001,1000")
        (d / "steps.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"key": f"27-188-10-9|{tid}", "channel": "27-188-10-9",
                "testid": str(tid), "dir": f"channel=27-188-10-9/testid={tid}",
                "collected_at": "2026-01-01T00:00:00", "barcode": ""}

    old = mk(247, 0.000947, 1)      # 老那份：1 圈 + 容量极小（真机上"最老数据"的样子）
    new = mk(282, 0.597, 5)         # 当前那份：5 圈 + 正常容量
    (root / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in (old, new)) + "\n",
        encoding="utf-8")

    rows = ui_ai.metrics_rows(root, ["10-9"])
    c.ok(rows[0][1] == "5", "★ 循环数取当前那份（5），不是最老那份（1）", rows[0][1])
    c.ok(rows[1][1] == "597.0", "★ 首圈容量也是当前那份的（0.597 Ah → 597.0 mAh）", rows[1][1])
    c.ok(ui_ai.dataset_labels(root, ["10-9"]) == "10-9/282",
         "★ 表头写清用的是哪一份（一个通道好几份时，页面上必须说得出）",
         ui_ai.dataset_labels(root, ["10-9"]))
    c.ok("10-9/282" in ui_ai.metrics_html(root, ["10-9"]),
         "那句说明真的渲染进了 HTML")
    c.ok(no_md_asterisks(ui_ai.metrics_html(root, ["10-9"])),
         "★ 指标表正文里没有裸 `**`（B8：会被原样显示出来）")
    shutil.rmtree(root, ignore_errors=True)
    return c.report()


def test_metrics_in_page() -> int:
    c = Checker()
    print(BAR); print("⑯ 指标表接进进度页（跑到那步才出现）"); print(BAR)
    page = ui_ai.render_ai_run(DATA, SHARE, {"a": "10-1", "b": "10-2", "c": "10-3", "d": "10-4"}
                               ).decode("utf-8")
    out2 = page.split("id='out2'")[-1].split("</section>")[0]
    c.ok("data-cell=" in out2, "★ 指标表装在「数据解析 · 计算指标」那一段（out2）里")
    c.ok("hidden" in out2, "★ 一开始是藏着的（跑到那一步才显示）")
    c.ok("<div class='aifigs' id='aifigs'></div>" in out2,
         "★ 图区容器也在 out2 里（一开始是空的，图由 JS 逐个补）")
    c.ok("class='aifigs'" not in page.split("id='out2'")[0].split("<body")[-1],
         "★ 图区只在第 2 段，别的段里没有")
    c.ok("id='aimet'" in page, "表有自己的 id 便于 JS 显示")
    c.ok("aimet" in page.split("<script>")[-1], "★ JS 里真的会显示它（不是死代码）")
    c.ok("st.stage >= 1" in page or "stage >= 1" in page,
         "★ 显示条件是「跑到第 2 个模块之后」")
    return c.report()


# ---------------------------------------------------------------------------
# ⑰ 报告图：白名单 / 防穿越 / 逐个出现（★ 本任务的验收重点在"防穿越"）
# ---------------------------------------------------------------------------
def add_figures() -> None:
    """造 6 张假图（真产物的名字与位置：<共享目录>/报告任务/图/*.svg）。"""
    fig = SHARE / "报告任务" / "图"
    fig.mkdir(parents=True, exist_ok=True)
    # ★ 2026-10-23：真实产物现在用规范名（页面角色名只用于配色），夹具照真机写。
    for n in ("对比_长循环", "对比_倍率", "对比_首效VQ", "对比_平均电压",
              "dQdV_1% PBSF", "dQdV_STD"):
        (fig / f"{n}.svg").write_text(
            "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'/>", encoding="utf-8")


def add_leak_fixture() -> bool:
    """造一个**本该被拦住**的泄露场景，返回"符号链接建出来了吗"。

    图目录里放一个符号链接 leak.svg → 图目录外的真 svg。
    它的名字既没有分隔符也没有 ..、后缀也是 .svg、resolve() 后也确实是个真文件 ——
    唯一能拦住它的就是"解析后必须仍在图目录里（parent == base）"那条。

    ⚠ 没有这个夹具时，穿越断言会"因为别的原因"（is_file() 扑空）通过 —— 实测如此，
      那样那 12 条断言根本没钉住真正要验的防线。
    """
    fig = SHARE / "报告任务" / "图"
    fig.mkdir(parents=True, exist_ok=True)
    (SHARE / "报告任务" / "secret.svg").write_text(
        "<svg>TOP-SECRET-OUTSIDE-FIGDIR</svg>", encoding="utf-8")
    link = fig / "leak.svg"
    try:
        if link.exists() or link.is_symlink():
            link.unlink()
        os.symlink("../secret.svg", link)     # Windows 上需要权限/开发者模式；不行就跳过这条
    except (OSError, NotImplementedError):
        return False
    return True


def test_figures() -> int:
    """★ 报告图：/ai/figs 列名、/ai/fig 转发、**目录穿越一律 404**、加固响应头。

    ⚠ get_full() 的签名是 (status, headers, body) —— 不是 (status, body, headers)，
      取值时别把两个接反（接反了 hdrs.get 会当场 AttributeError）。
    """
    c = Checker(); add_figures()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("⑰ 报告图：白名单 / 防穿越 / 逐个出现"); print(BAR)
        names = ui_ai.figure_names(SHARE)
        c.ok(len(names) == 6, f"认得出 6 张图（实际 {len(names)}）", str(names))
        c.ok(sorted(names) == names, "名字排过序（出现顺序稳定）")
        # ① 合法名字能取到
        code, hdrs, body = get_full(base + "/ai/fig?name=" + urllib.parse.quote(names[0]))
        c.ok(code == 200 and "svg" in body, "★ 合法图名 → 200 + svg", str(code))
        c.ok("svg" in (hdrs.get("Content-Type") or ""), "★ 响应的 Content-Type 是 svg",
             str(hdrs.get("Content-Type")))
        # ①b 加固头（防"直接导航到 /ai/fig"时的存储型 XSS）
        c.ok((hdrs.get("X-Content-Type-Options") or "").lower() == "nosniff",
             "★ 带 X-Content-Type-Options: nosniff", str(hdrs.get("X-Content-Type-Options")))
        csp = hdrs.get("Content-Security-Policy") or ""
        c.ok("default-src 'none'" in csp and "style-src 'unsafe-inline'" in csp,
             "★ 带收紧的 CSP（default-src 'none'）", csp)
        # ② 列表接口：要带**中文图题**，而且按报告里的图序排
        code2, js2 = get(base + "/ai/figs")
        got2 = (json.loads(js2) or {}).get("figs") or []
        c.ok(code2 == 200 and sorted(x.get("name") for x in got2) == sorted(names),
             "★ /ai/figs 返回当前的图", js2[:140])
        c.ok([x.get("name") for x in got2] == [x["name"] for x in ui_ai.fig_ordered(SHARE)],
             "★ 顺序与 fig_ordered() 一致（按报告里的图序，不是文件名排序）",
             str([x.get("name") for x in got2]))
        c.ok(all(x.get("title") and not x["title"].startswith("对比_")
                 and not x["title"].startswith("dQdV_") for x in got2),
             "★ 每张都有中文图题（不是文件名）", str([x.get("title") for x in got2]))
        # ③ 目录穿越：一律拒绝（★ 这是本任务的验收重点，逐条真跑）
        bad = ["../../console.py", "../console.py", "..%2F..%2Fconsole.py", "/etc/passwd",
               "x.svg/../y", "..", ".", "", "  ", "对比_长循环/../../console.py",
               "C:/Windows/win.ini", "对比_长循环.svg"]
        for b in bad:
            code3, _h3, _b3 = get_full(base + "/ai/fig?name=" + urllib.parse.quote(b, safe=""))
            c.ok(code3 == 404, f"★ 拒绝非法名字 {b!r} → {code3}", str(code3))
        # ④ 白名单函数本身也要挡（不只靠路由）
        for b in bad:
            c.ok(ui_ai.figure_rel(SHARE, b) is None, f"★ figure_rel 直接拒绝 {b!r}")
        c.ok(ui_ai.figure_rel(SHARE, names[0]) is not None, "合法名字 figure_rel 能解析到文件")
        # ⑤ ★ 真正承重的那条防线：图目录里指向**图目录外**的符号链接必须被拒。
        #    ⚠ 去掉 parent != base 这条断言就会读到 TOP-SECRET（这是本测试的核心证据）。
        if add_leak_fixture():
            c.ok(ui_ai.figure_rel(SHARE, "leak") is None,
                 "★ 指向图目录外的符号链接必须被拒（唯一拦住它的是 parent==base）")
            code4, body4 = get(base + "/ai/fig?name=leak")
            c.ok(code4 == 404 and "TOP-SECRET" not in body4,
                 "★ 走 HTTP 也读不到图目录外的内容", f"{code4} / {body4[:60]}")
            # ⑥ 列表与白名单同一把尺：取不出来的名字不许列出来（否则点了静默 404）
            c.ok("leak" not in ui_ai.figure_names(SHARE),
                 "★ /ai/figs 不列出取不出来的名字（图目录外的软链）",
                 str(ui_ai.figure_names(SHARE)))
        else:
            print("  SKIP  符号链接夹具在本机建不出来（Windows 需要权限），已跳过")
        # ⑦ 名为 *.svg 的**目录**不许被列出来（glob 会连目录一起匹配）
        (SHARE / "报告任务" / "图" / "dir.svg").mkdir(exist_ok=True)
        c.ok("dir" not in ui_ai.figure_names(SHARE) and ui_ai.figure_rel(SHARE, "dir") is None,
             "★ 名为 *.svg 的目录既不列出、也取不到", str(ui_ai.figure_names(SHARE)))
        # ⑧ （可选）FIFO：is_file() 是 S_ISREG，应能挡住"阻塞读"的 DoS。建不出来就跳过。
        if hasattr(os, "mkfifo"):
            try:
                os.mkfifo(SHARE / "报告任务" / "图" / "pipe.svg")
                c.ok(ui_ai.figure_rel(SHARE, "pipe") is None, "★ FIFO 不是普通文件 → 拒")
            except OSError:
                print("  SKIP  本机建不出 FIFO，已跳过")
        else:
            print("  SKIP  本机没有 os.mkfifo（Windows），已跳过 FIFO 项")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


# ---------------------------------------------------------------------------
# ⑬ 进度页 JS 的**运行时**行为：Node + 桩 DOM 真跑 run_js()。
#
# 为什么非做不可：这一轮抓到的三个 bug（最后一行被截断 / 点「回到最新」按钮不消失 /
# 「正在分析」写着 REPORT_STAGES 的标签）**静态断言结构上看不见** ——
# 它们只在"定时器推一格、DOM 真的长出来"之后才现形。
#
# ★ 没有 node（盒子 Debian 上很可能没有）就打印一行跳过，**不算失败**。
# ★ 定时器是**可控**的：setInterval 只登记回调，由测试一格格推 → 逐字吐变成确定性测试。
# ---------------------------------------------------------------------------
_JS_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const [jsPath, aimodsPath, mode] = process.argv.slice(2);
const SRC = fs.readFileSync(jsPath, 'utf8');
const AIMODS = JSON.parse(fs.readFileSync(aimodsPath, 'utf8'));
/* ★ 故意用与模块名**完全不同**的阶段标签：这样"正在分析"用了哪一份名字一看便知。 */
const STAGES = ['标签0', '标签1', '标签2', '标签3', '标签4', '标签5', '标签6'];

/* ★ 同步的 thenable：fetch 的返回值要能在**同一次 paint 里立刻结算**，
   否则图列表只能等微任务 —— 而本 harness 是同步的，拿不到结算后的 DOM。
   形状与 Promise 一致（then 可链式、catch 吞错），足够覆盖 run_js 那几行用法。 */
function thenable(value) {
  const t = {
    then: (f) => {
      let v;
      try { v = f ? f(value) : value; } catch (e) { return t; }
      return (v && typeof v.then === 'function') ? v : thenable(v);
    },
    catch: () => t,
  };
  return t;
}

function makeEl(id, tag) {
  const el = {
    id: id, tagName: (tag || 'div').toUpperCase(), children: [],
    className: '', textContent: '', innerHTML: '', style: {}, _attrs: {},
    classList: { add: (c) => { el.className = (el.className + ' ' + c).trim(); } },
    setAttribute: (k, v) => { el._attrs[k] = String(v); },
    getAttribute: (k) => (k in el._attrs ? el._attrs[k] : null),
    removeAttribute: (k) => { delete el._attrs[k]; },
    appendChild: (c) => { el.children.push(c); return c; },
    removeChild: (c) => {
      const i = el.children.indexOf(c);
      if (i >= 0) el.children.splice(i, 1);
      return c;
    },
    insertAdjacentHTML: (pos, html) => {
      const m = /<div class='([^']*)'>/.exec(html);
      const div = makeEl('line', 'div');
      div.className = m ? m[1] : '';
      div.appendChild(makeEl('span', 'span'));
      div.appendChild(makeEl('p', 'p'));
      el.appendChild(div);
    },
    querySelector: (sel) => {
      for (const c of el.children) if (c.tagName === sel.toUpperCase()) return c;
      return null;
    },
  };
  Object.defineProperty(el, 'lastElementChild', {
    get: () => (el.children.length ? el.children[el.children.length - 1] : null),
  });
  el._lines = () => el.children.filter((c) => c.tagName === 'DIV')
      .map((d) => ({ cls: d.className, text: (d.querySelector('p') || { textContent: '' }).textContent }));
  el._text = () => el._lines().map((l) => l.text).join('\n');
  return el;
}

function boot(opts) {
  opts = opts || {};
  const els = {};
  for (let i = 1; i <= 7; i++) {
    ['sec', 'tl', 'out', 'aimod'].forEach((p) => { els[p + i] = makeEl(p + i); });
  }
  ['ainow', 'aibar', 'aibarfill', 'aipct', 'aicancel', 'aijump', 'ailink', 'aierr', 'aifigs',
   'ailive', 'aifighint', 'airunspent']
    .forEach((id) => { els[id] = makeEl(id); });
  els.aibar.setAttribute('aria-valuenow', '0');
  /* 指标表：初始带 hidden（服务端渲染时就藏着），里面塞一个带 data-cell 的格子，
     用来验证"显示它"时**不会把格子清掉**。 */
  els.aimet = makeEl('aimet');
  els.aimet.setAttribute('hidden', 'hidden');
  const mcell = makeEl('cell', 'td');
  mcell.setAttribute('data-cell', '循环数|10-1');
  els.aimet.appendChild(mcell);
  const intervals = new Map(); let seq = 1, scrollListener = null, pendingScroll = false;
  const rafQ = [];
  /* ★ 假时钟：run_js 只从 aiNow()（= Date.now()）取时间。桩里把 Date 换掉，
     就能**确定性地**把"同一步内的蠕动"从 0 秒推到 60 秒再观察（真时钟做不到）。 */
  let fakeNow = 0;
  /* 图列表：每次 /ai/figs 取一项（模拟"图一张张写出来"）。 */
  const figQueue = (opts.figs || []).slice();
  const doc = { getElementById: (id) => els[id] || null, body: { scrollHeight: 600 },
                documentElement: { scrollHeight: 600 },
                createElement: (tag) => makeEl('', tag) };
  const win = {
    innerHeight: 720, scrollY: 0,
    requestAnimationFrame: (fn) => { rafQ.push(fn); return rafQ.length; },
    /* 与真浏览器同形：按**当前**布局夹取（这正是那个 bug 的现场 —— 布局还没重排）。 */
    scrollTo: (x, y) => {
      const max = Math.max(0, doc.documentElement.scrollHeight - win.innerHeight);
      win.scrollY = Math.min(y, max); pendingScroll = true;
    },
    addEventListener: (t, fn) => { if (t === 'scroll') scrollListener = fn; },
    matchMedia: () => ({ matches: mode === 'reduced' }),
    location: { search: '?a=10-1&b=10-2&c=10-3&d=10-4' },
  };
  const sandbox = {
    window: win, document: doc, console: console, AIMODS: AIMODS, STAGES: STAGES,
    /* ★ 浏览器里 window.location 本身就是全局 location，桩必须跟真的一样 ——
       否则会造出"真机没问题、桩里炸"的假红。 */
    location: win.location,
    URLSearchParams: URLSearchParams,
    /* ★ 假时钟：run_js 的时间只从 Date.now() 走（aiNow），这里换掉它。 */
    Date: { now: () => fakeNow },
    setInterval: (fn, ms) => { const id = seq++; intervals.set(id, fn); return id; },
    clearInterval: (id) => { intervals.delete(id); },
    setTimeout: () => 0, clearTimeout: () => {},
    fetch: (url) => {
      /* /ai/figs 立刻结算（同步 thenable）：这样"逐个出现"能在同一次 paint 里观测到。
         其它 URL（/report/status 等）保持"永不结算"，与旧桩一致（那些由 aiPaint 直接喂）。 */
      if (String(url).indexOf('/ai/figs') === 0) {
        const figs = figQueue.length ? figQueue.shift() : [];
        return thenable({ ok: true, status: 200, json: () => thenable({ figs: figs }) });
      }
      const p = { then: () => p, catch: () => p };
      return p;
    },
  };
  sandbox.globalThis = sandbox;
  const ctx = vm.createContext(sandbox);
  vm.runInContext(SRC, ctx, { filename: 'run_js_under_test.js' });
  const h = {
    els: els, ctx: ctx, doc: doc, win: win,
    intervalCount: () => intervals.size,
    setHeight: (v) => { doc.body.scrollHeight = v; doc.documentElement.scrollHeight = v; },
    tick: () => { for (const [id, fn] of Array.from(intervals.entries())) if (intervals.has(id)) fn(); },
    flushRAF: () => { while (rafQ.length) rafQ.shift()(); },
    tickAll: () => { for (let n = 0; n < 400 && (intervals.size || rafQ.length); n++) { h.tick(); h.flushRAF(); } },
    flushScroll: () => { if (pendingScroll) { pendingScroll = false; if (scrollListener) scrollListener(); } },
    userScroll: (y) => { win.scrollY = y; if (scrollListener) scrollListener(); },
    setNow: (v) => { fakeNow = v; },     /* 假时钟：把时间推到某个毫秒 */
  };
  return h;
}
const paint = (h, st) => h.ctx.aiPaint(st);
const out = {};

{ /* ① 一批 1 行：吐完必须**完整** */
  const h = boot();
  paint(h, { state: 'running', stage: 0, stages: STAGES, lines: ['✓ 报告工程已同步'], n: 1 });
  out.started_typing = h.intervalCount();
  h.tickAll(); h.flushRAF(); h.flushScroll();
  out.one_line = { tl1: h.els.tl1._lines(), tl2: h.els.tl2._lines() };
}
{ /* ② 一批跨两阶段：各回各段，且都完整 */
  const h = boot();
  paint(h, { state: 'running', stage: 1, stages: STAGES,
             lines: ['✓ 报告工程已同步', '── ① 重建任务包'], n: 2 });
  h.tickAll(); h.flushRAF(); h.flushScroll();
  out.two_stage = { tl1: h.els.tl1._text(), tl2: h.els.tl2._text(), tl3: h.els.tl3._text(),
                    l1: h.els.tl1._lines().length, l2: h.els.tl2._lines().length };
}
{ /* ③ 两次轮询各 1 行：每次的**最新一行**都要吐完（旧代码每秒只蹦两个字） */
  const h = boot();
  paint(h, { state: 'running', stage: 0, stages: STAGES, lines: ['✓ 报告工程已同步'], n: 1 });
  h.tickAll(); h.flushRAF(); h.flushScroll();
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: ['── ① 重建任务包'], n: 2 });
  h.tickAll(); h.flushRAF(); h.flushScroll();
  out.two_polls = { tl1: h.els.tl1._text(), tl2: h.els.tl2._text() };
}
{ /* ④ 用户上翻 → 浮出；点「回到最新」→ 立刻消失；自己滚回底部 → 又恢复贴底 */
  const h = boot(); h.setHeight(2000);
  h.userScroll(100);
  out.scroll_up = { display: h.els.aijump.style.display, stick: h.ctx.AIRUN_STICK };
  h.ctx.aiJump();
  out.jump_click = { display: h.els.aijump.style.display, stick: h.ctx.AIRUN_STICK };
  h.flushRAF(); h.flushScroll();
  out.jump_after_flush = { display: h.els.aijump.style.display, scrollY: h.win.scrollY };
  h.userScroll(2000 - 720 - 5);
  out.scroll_back = { display: h.els.aijump.style.display, stick: h.ctx.AIRUN_STICK };
}
{ /* ⑤ 页面自己在长：程序化滚动的**那一下**不许把"贴底"踢掉 */
  const h = boot(); h.setHeight(900);
  paint(h, { state: 'running', stage: 0, stages: STAGES, lines: ['✓ 报告工程已同步'], n: 1 });
  h.tickAll();
  const landed = h.win.scrollY;
  h.setHeight(2000);
  h.flushScroll();
  out.self_scroll = { landed: landed, stick: h.ctx.AIRUN_STICK, display: h.els.aijump.style.display };
}
{ /* ⑥ 「正在分析：××」必须与模块条同源 */
  const h = boot();
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0 });
  out.now_stage1 = h.els.ainow.textContent;
  out.now_expect = '正在分析：' + AIMODS[1].name;
  out.stage_label = STAGES[1];
  out.bar_aria = h.els.aibar.getAttribute('aria-valuenow');
  out.bar_pct = h.els.aipct.textContent;
}
{ /* ⑦ done：七个点全绿 + 100% + aria 跟着动 + 收尾那批铺满 */
  const h = boot();
  paint(h, { state: 'done', stage: 6, stages: STAGES, lines: ['── ③ 验收闸门'], n: 1 });
  h.tickAll(); h.flushRAF(); h.flushScroll();
  out.done = { mods: [1, 2, 3, 4, 5, 6, 7].map((i) => h.els['aimod' + i].className),
               width: h.els.aibarfill.style.width, pct: h.els.aipct.textContent,
               aria: h.els.aibar.getAttribute('aria-valuenow'),
               now: h.els.ainow.textContent, tl7: h.els.tl7._text() };
}
{ /* ⑧ failed / cancelled 要大声 */
  const h = boot();
  paint(h, { state: 'failed', stage: -1, stages: STAGES, lines: ['开始了'], n: 1 });
  out.failed = { now: h.els.ainow.textContent, cls: h.els.ainow.className,
                 err: h.els.aierr.hidden, errText: h.els.aierr.textContent };
  const h2 = boot();
  paint(h2, { state: 'cancelled', stage: 3, stages: STAGES, lines: [], n: 0 });
  out.cancelled = { now: h2.els.ainow.textContent, err: h2.els.aierr.hidden };
}
{ /* ⑨ 完成态：报告链接浮出（打开 / 下载 dl=1） */
  const h = boot();
  paint(h, { state: 'done', stage: 6, stages: STAGES, lines: [], n: 0, report: true });
  out.links = h.els.ailink.innerHTML;
}
{ /* ⑩ 缩减动效：不起定时器、一次铺满，但照样各回各段、内容完整 */
  const h = boot();
  paint(h, { state: 'running', stage: 0, stages: STAGES,
             lines: ['✓ 报告工程已同步', '── ① 重建任务包'], n: 2 });
  out.reduced = { tl1: h.els.tl1._text(), tl2: h.els.tl2._text(), intervals: h.intervalCount() };
}
{ /* ⑪ 指标表：跑到第 2 个模块（stage>=1）才去掉 hidden；格子不许被清掉 */
  const h = boot();
  paint(h, { state: 'running', stage: 0, stages: STAGES, lines: [], n: 0 });
  out.metrics_stage0_hidden = (h.els.aimet.getAttribute('hidden') !== null);
  out.metrics_stage0_cells = h.els.aimet.children.length;
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0 });
  out.metrics_stage1_hidden = (h.els.aimet.getAttribute('hidden') !== null);
  out.metrics_stage1_cells = h.els.aimet.children.length;
  out.metrics_stage1_on = h.els.aimet.className.indexOf('on') >= 0;
}
{ /* ⑫ 报告图：stage=0 不拉；拉到是**一张一张**出来（第一张立刻）；名字插在中间不许漏不许重复 */
  const F = (n, t) => ({ name: n, title: t });
  const h = boot({ figs: [[F('figA', '图甲'), F('figB', '图乙'), F('figC', '图丙')],
                          [F('figA', '图甲'), F('figB', '图乙'), F('figC', '图丙'), F('figD', '图丁')]] });
  paint(h, { state: 'running', stage: 0, stages: STAGES, lines: [], n: 0 });
  out.figs_stage0 = { n: h.els.aifigs.children.length };
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0 });
  out.figs_first = {
    n: h.els.aifigs.children.length,
    tags: h.els.aifigs.children.map((f) => f.tagName),
    srcs: h.els.aifigs.children.map((f) => (f.children[0] ? f.children[0].src : '')),
    caps: h.els.aifigs.children.map((f) => (f.children[1] ? f.children[1].textContent : '')),
    hint: h.els.aifighint.hidden,
  };
  h.tick();                                  /* 按一次节拍 → 再多一张（不是一次全来） */
  out.figs_one_tick = { n: h.els.aifigs.children.length,
                        caps: h.els.aifigs.children.map((f) => (f.children[1] ? f.children[1].textContent : '')) };
  h.tickAll();                               /* 把剩下的放完 */
  out.figs_all = { n: h.els.aifigs.children.length,
                   caps: h.els.aifigs.children.map((f) => (f.children[1] ? f.children[1].textContent : '')),
                   hint: h.els.aifighint.hidden };
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0 });
  out.figs_second = { n: h.els.aifigs.children.length,
                      srcs: h.els.aifigs.children.map((f) => (f.children[0] ? f.children[0].src : '')) };
}
{ /* ⑬ 取消按钮：按状态开关；取消态进度条染红（Task 9） */
  const h = boot();
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0 });
  out.cancel_running = h.els.aicancel.disabled;
  paint(h, { state: 'done', stage: 6, stages: STAGES, lines: [], n: 0 });
  out.cancel_done = h.els.aicancel.disabled;
  const hc = boot();
  paint(hc, { state: 'cancelled', stage: 3, stages: STAGES, lines: [], n: 0 });
  out.cancel_state = { disabled: hc.els.aicancel.disabled,
                       bar: hc.els.aibar.className, now: hc.els.ainow.textContent };
}
{ /* ⑭ 进度条模块内蠕动：同一步内随时间递增、且永远越不过下一步的边界 */
  const h = boot();
  paint(h, { state: 'running', stage: 2, stages: STAGES, lines: [], n: 0 });
  const p0 = h.ctx.aiPct({ state: 'running', stage: 2 });
  h.setNow(60000);                       /* 同一步里过了 60 秒（大模型撰写那一步的时长） */
  const p1 = h.ctx.aiPct({ state: 'running', stage: 2 });
  const n = AIMODS.length || 7;
  out.creep = { p0: p0, p1: p1, bound: (2 + 1) / n * 100 - 1,
                done: h.ctx.aiPct({ state: 'done', stage: 2 }),
                cancelled: h.ctx.aiPct({ state: 'cancelled', stage: 2 }) };
}
{ /* ㉖ 「正在写」：整块替换（不是追加）、跑完就收、卡在大模型那步给一句真实状态 */
  const h = boot();
  paint(h, { state: 'running', stage: 3, stages: STAGES, lines: [], n: 0, live: '第一句判断正文' });
  out.live_1 = { hidden: h.els.ailive.hidden, text: h.els.ailive.textContent };
  paint(h, { state: 'running', stage: 3, stages: STAGES, lines: [], n: 0, live: '第二句' });
  out.live_2 = { hidden: h.els.ailive.hidden, text: h.els.ailive.textContent };
  paint(h, { state: 'running', stage: 3, stages: STAGES, lines: [], n: 0, live: '' });
  out.live_ai_waiting = { hidden: h.els.ailive.hidden, text: h.els.ailive.textContent };
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0, live: '' });
  out.live_other_step = { hidden: h.els.ailive.hidden, text: h.els.ailive.textContent };
  paint(h, { state: 'done', stage: 6, stages: STAGES, lines: [], n: 0, live: '收尾残留' });
  out.live_done = { hidden: h.els.ailive.hidden, text: h.els.ailive.textContent };
}
{ /* ㉗ 每步真实耗时 / 总用时（总用时用服务端给的 elapsed_s） */
  const h = boot();
  const em = (id) => { const el = h.els[id];
    for (let k = 0; k < el.children.length; k++) if (el.children[k].tagName === 'EM') return el.children[k].textContent;
    return null; };
  paint(h, { state: 'running', stage: 0, stages: STAGES, lines: [], n: 0, elapsed_s: 1.0 });
  h.setNow(2000);                                   /* 第 1 步跑了 2.0 秒 */
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0, elapsed_s: 2.0 });
  out.secs_done_step = em('aimod1');
  h.setNow(5000);                                   /* 第 2 步到此刻跑了 3 秒 */
  paint(h, { state: 'running', stage: 1, stages: STAGES, lines: [], n: 0, elapsed_s: 5.0 });
  out.secs_running_step = em('aimod2');
  out.spent_running = h.els.airunspent.textContent;
  paint(h, { state: 'done', stage: 6, stages: STAGES, lines: [], n: 0, elapsed_s: 33.2 });
  out.spent_done = h.els.airunspent.textContent;
}
console.log('RESULT ' + JSON.stringify(out));
"""

def _run_js_scenarios(mode: str) -> dict:
    """在 node 的桩 DOM 里真跑 ui_ai.run_js()，返回观测值。

    node 不在 / 桩跑挂 → 抛 RuntimeError（让断言红，不许静默当成通过）。
    """
    node = shutil.which("node")
    if not node:
        raise RuntimeError("本机没有 node")
    tmp = Path(tempfile.mkdtemp(prefix="ui_ai_js_"))
    try:
        (tmp / "run_js.js").write_text(ui_ai.run_js(), encoding="utf-8")
        (tmp / "aimods.json").write_text(ui_ai._aimods_json(), encoding="utf-8")
        (tmp / "harness.js").write_text(_JS_HARNESS, encoding="utf-8")
        r = subprocess.run([node, str(tmp / "harness.js"), str(tmp / "run_js.js"),
                            str(tmp / "aimods.json"), mode],
                           capture_output=True, text=True, timeout=180)
        if r.returncode != 0 or "RESULT " not in r.stdout:
            raise RuntimeError(f"桩跑挂：rc={r.returncode}｜out={r.stdout[-400:]}｜err={r.stderr[-400:]}")
        return json.loads(r.stdout.split("RESULT ", 1)[1])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 首页对话框的桩：喂**真的 SSE 字节流**给 aiAsk()，看框里每一步长什么样
#   ★ 与进度页那套桩分开写 —— 这里要的元素、网络形状完全不同（那套要可控定时器与滚动）。
#   ★ thenable 是**同步**的：整条 pump 链在一次调用里跑完，"每喂一块之前框里是什么"
#     就能被确定性地记下来（真 Promise 得等微任务，桩里拿不到中间态）。
# ---------------------------------------------------------------------------
_HOME_JS_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const SRC = fs.readFileSync(process.argv[2], 'utf8');
const ACTIONS = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));

function thenable(value) {
  const t = {
    then: (f) => {
      let v;
      try { v = f ? f(value) : value; } catch (e) { return t; }
      return (v && typeof v.then === 'function') ? v : thenable(v);
    },
    catch: () => t,
  };
  return t;
}

/* ---- P2 批 2：按真 DOM 口径从「最后一个 .aiturn」里取本轮元素 ----
   ★ 断言一律从 turn 里取（不再有全局 #aians/#aido），两轮同时存在时取的是**本轮**。 */
function clsList(x){ return String((x && x.className) || '').split(/\s+/); }
function turnsOf(els){
  return (els.aimsg.children || []).filter((x) => clsList(x).indexOf('aiturn') >= 0);
}
function lastTurn(els){ const t = turnsOf(els); return t.length ? t[t.length - 1] : null; }
function partOf(turn, cls){
  if (!turn) return null;
  return (turn.children || []).find((x) => clsList(x).indexOf(cls) >= 0) || null;
}
function ansOfTurn(turn){
  if (!turn) return null;
  return (turn.children || []).find((x) => clsList(x).indexOf('aians') >= 0
        && clsList(x).indexOf('aiuser') < 0) || null;
}
function ansTextOfTurn(turn){ const a = ansOfTurn(turn); return a ? a.textContent : null; }
function ansText(els){ return ansTextOfTurn(lastTurn(els)); }
function actsHtml(els){ const a = partOf(lastTurn(els), 'aido'); return a ? a.innerHTML : ''; }

function boot(frames, opts) {
  opts = opts || {};
  const bootOpts = opts;      /* fetch 的第二个参数也叫 opts，这里先把 boot 的参数留住 */
  const els = {};
  const marks = [];          /* 每喂一块之前，先记下框里当时的样子 */
  const qmarks = [];         /* 同上，记的是**输入框**里的值 */
  const smarks = [];         /* 同上，记的是发送按钮是否禁用（流中应当为 true） */
  /* 极简选择器：只认 .class / #id（aiSessMark 用 #rail-list .rail-task 与 .rail-task-main） */
  function selMatches(node, sel) {
    sel = String(sel || '');
    if (sel.charAt(0) === '.') return clsList(node).indexOf(sel.slice(1)) >= 0;
    if (sel.charAt(0) === '#') return node.id === sel.slice(1);
    return false;
  }
  function makeEl(id) {
    const el = {
      id: id || '', tagName: 'DIV', children: [], className: '', style: {},
      scrollHeight: 0, scrollTop: 0,       /* 输入框自适应高度 / 会话区滚动用 */
      scrollIntoView: (options) => { scrolls.push({ id: id || '', options: options || {},
        visible: !el.hidden, html: el.innerHTML || '' }); },
      appendChild: (c) => { try { c.parentNode = el; } catch (e) {}
                            el.children.push(c); return c; },
      _attrs: {},
      setAttribute: (k, v) => { el._attrs[String(k)] = String(v); },
      getAttribute: (k) => (String(k) in el._attrs ? el._attrs[String(k)] : null),
      querySelector: (sel) => {
        const out = el.querySelectorAll(sel);
        return out.length ? out[0] : null;
      },
      querySelectorAll: (sel) => {
        const out = [];
        (function walk(node){
          (node.children || []).forEach((c) => { if (selMatches(c, sel)) out.push(c); walk(c); });
        })(el);
        return out;
      },
      focus: () => {},                    /* aiNewChat 会把焦点还给输入框 */
      _handlers: {},
      addEventListener: (t, fn) => { (el._handlers[t] = el._handlers[t] || []).push(fn); },
    };
    let html = '', text = ''; el._writes = 0;
    /* ★ textContent 按真 DOM 口径：读 = 自己的文字 + 所有子节点文字；写 = 清空子节点。
       批 2 的 #aictx 是先 appendChild(<span>2%</span>) 再读 textContent 的，
       桩若只存自己的字符串就会永远读到空 —— 那样断言就成了摆设。 */
    Object.defineProperty(el, 'textContent', {
      get: () => text + el.children.map((c) => String(c.textContent || '')).join(''),
      set: (v) => { text = String(v == null ? '' : v); el.children.length = 0; },
    });
    Object.defineProperty(el, 'innerHTML', {
      get: () => html,
      /* ★ 桩不解析 HTML，只认「新出现了一个 id」—— aiAsk 会立刻 getElementById 取它们，
         不登记就是 null（真浏览器里当然有）。 */
      set: (v) => {
        html = String(v); el._writes += 1;
        text = '';
        el.children.length = 0;          /* 真 DOM 里重设 innerHTML 会清掉子节点，桩照做 */
        const re = /id='([^']+)'/g; let m;
        while ((m = re.exec(html))) { if (!els[m[1]]) els[m[1]] = makeEl(m[1]); }
      },
    });
    return el;
  }
  const box0 = makeEl('aimsg'); els.aimsg = box0;
  els.aimsg.scrollHeight = 900;
  els.aigq = makeEl('aigq'); els.aigq.value = Object.prototype.hasOwnProperty.call(bootOpts, 'prefill')
    ? bootOpts.prefill : '10-2 的容量保持率是多少';
  els.aiquick = makeEl('aiquick');
  els.aiconfirm = makeEl('aiconfirm');   /* 待确认条（服务端渲染的空壳） */      /* 服务端渲染的"快捷操作"整块（聊天时收起） */
  els.aisend = makeEl('aisend');
  els.aihealth = makeEl('aihealth'); els.aihealth.hidden = true;
  els.aictx = makeEl('aictx'); els.aictx.hidden = true;   /* P2 批 2：上下文环空壳 */
  /* ---- 任务列表改版 2/5：两态容器 + 左栏任务列表（与 qa.py 的 body 同形） ---- */
  els['qa-page'] = makeEl('qa-page'); els['qa-page'].className = 'qa-page new';
  els['qa-page'].setAttribute('data-route-prefill',
    Object.prototype.hasOwnProperty.call(bootOpts, 'prefill') ? '1' : '0');
  els['qa-head'] = makeEl('qa-head'); els['qa-head'].hidden = true;
  els['qa-empty'] = makeEl('qa-empty');
  els['rail-list'] = makeEl('rail-list');
  els['rail-new'] = makeEl('rail-new');
  els['rail-search'] = makeEl('rail-search'); els['rail-search'].value = '';
  /* ---- 语音输入那一组元素（与 render_ai_home 的 body 同形；hidden 是服务端渲染的初值） ---- */
  els.aimic = makeEl('aimic'); els.aimic.hidden = true;
  els.aimichint = makeEl('aimichint'); els.aimichint.hidden = true;
  els.aimichint.textContent = '语音输入需要 HTTPS 或在本机打开';
  els.airec = makeEl('airec'); els.airec.hidden = true;
  els.airectime = makeEl('airectime'); els.airectime.textContent = '0.0 秒';
  els.aiwave = makeEl('aiwave');
  els.airecmsg = makeEl('airecmsg');
  els.airecstop = makeEl('airecstop');
  els.aireccancel = makeEl('aireccancel');
  const store = {};
  const win = {
    location: { search: bootOpts.search || '' },
    localStorage: {
      getItem: (k) => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); },
      removeItem: (k) => { delete store[k]; },
    },
    matchMedia: (q) => ({ matches: !!(opts.reduceMotion && String(q).indexOf('reduced-motion') >= 0) }),
    isSecureContext: !!opts.secure,
    AudioContext: function () {},
    devicePixelRatio: 1,
    /* P2：改名/删除的交互桩（默认值 = 原标题 / 确认删除） */
    prompt: (msg, def) => (opts.promptValue !== undefined ? opts.promptValue : def),
    confirm: () => (opts.confirmValue !== false),
  };
  const nav = { mediaDevices: { getUserMedia: () => thenable({}) } };
  const doc = { getElementById: (id) => els[id] || null, body: {},
                createElement: (t) => makeEl('', t),
                _handlers: {},
                addEventListener: (t, fn) => { (doc._handlers[t] = doc._handlers[t] || []).push(fn); },
                querySelectorAll: (sel) => {
                  const m = String(sel || '').match(/^#([^\s]+)\s+(.+)$/);
                  const root = m ? els[m[1]] : null;
                  return root ? root.querySelectorAll(m[2]) : [];
                } };
  const asks = [], posts = [], timers = [], session_urls = [], message_urls = [], fallbacks = [], scrolls = [];
  /* ★ P2 批 2：两轮提问要能喂**不同的** SSE 帧；不传 secondFrames 时每问都用同一组。 */
  const askFrames = [frames];
  if (opts.secondFrames) askFrames.push(opts.secondFrames);
  let askN = 0;
  const fetch = (url, opts) => {
    const u = String(url);
    opts = opts || {};
    if (u.indexOf('/ai/ask') === 0) {
      asks.push(u);
      if (bootOpts.askStatus && bootOpts.askStatus !== 200) {
        return thenable({ ok: false, status: bootOpts.askStatus, body: null });
      }
      const q = (askFrames[Math.min(askN, askFrames.length - 1)] || []).slice();
      askN += 1;
      return thenable({ ok: true, status: 200, body: { getReader: () => ({ read: () => {
        marks.push(ansText(els));
        qmarks.push(els.aigq ? els.aigq.value : null);   /* 输入框在每一块之前长什么样 */
        smarks.push(!!(els.aisend && els.aisend.disabled));  /* 流中发送按钮应当禁用 */
        if (!q.length) return thenable({ done: true });
        return thenable({ done: false, value: Buffer.from(q.shift(), 'utf8') });
      } }) } });
    }
    /* P2 / 任务列表改版：会话列表 —— 默认 2 条（最近/更早各一条），可由 opts.sessions 覆盖 */
    if (u.indexOf('/ai/sessions/messages?') === 0) {
      message_urls.push(u);
      return thenable({ ok: true, status: 200, json: () => ({ ok: true,
        messages: bootOpts.messages || [
          { type: 'msg', role: 'user', text: '旧问题', ts: '2026-12-09T10:00:00.000001' },
          { type: 'msg', role: 'assistant', text: '旧回答', ts: '2026-12-09T10:00:01.000002' },
        ] }) });
    }
    if (u.indexOf('/ai/sessions?') === 0) {
      session_urls.push(u);
      return thenable({ ok: true, status: 200, json: () => ({ ok: true,
        sessions: bootOpts.sessions || [
          { type: 'meta', sid: 'chat-a', title: '旧问题', device: 'neware_bts_214',
            created_at: '2999-01-01T00:00:00', updated_at: '2999-01-01T00:00:00' },
          { type: 'meta', sid: 'chat-b', title: '更早', device: 'neware_bts_214',
            created_at: '2000-01-01T00:00:00', updated_at: '2000-01-01T00:00:00' },
        ] }) });
    }
    if (u.indexOf('/ai/sessions/rename') === 0 || u.indexOf('/ai/sessions/delete') === 0
        || u.indexOf('/ai/report-approve') === 0 || u.indexOf('/ai/report-reject') === 0) {
      posts.push({ url: u, body: opts.body ? String(opts.body) : '' });
      return thenable({ ok: true, status: 200, json: () => ({ ok: true }) });
    }
    if (u.indexOf('/ai/pending') === 0) {
      return thenable({ ok: true, status: 200, json: () => ({
        pending: bootOpts.pending || {}, running: !!bootOpts.pendingRunning }) });
    }
    /* 退回规则后端那条路（本组用例不该走到它；走到了这里返回一句话，别让桩炸） */
    if (u.indexOf('/ai/chat?') === 0) fallbacks.push(u);
    return thenable({ ok: true, status: 200, json: () => ({ text: '简版回答', actions: [] }) });
  };
  const sandbox = {
    window: win, document: doc, console: console, navigator: nav,
    TextDecoder: TextDecoder, JSON: JSON, Date: Date, Math: Math, encodeURIComponent: encodeURIComponent,
    setInterval: () => 0, clearInterval: () => {},
    setTimeout: (fn, ms) => { timers.push({ fn: fn, ms: ms }); return timers.length; },
    clearTimeout: () => {},
    fetch: fetch,
  };
  sandbox.globalThis = sandbox;
  const ctx = vm.createContext(sandbox);
  vm.runInContext(SRC, ctx, { filename: 'home_js_under_test.js' });
  /* ctx 也交出去：桩里要能直接调页面上的函数（如 aiNewChat） */
  return { els: els, marks: marks, qmarks: qmarks, smarks: smarks, ctx: ctx, asks: asks,
           posts: posts, timers: timers, session_urls: session_urls, message_urls: message_urls,
           scrolls: scrolls, fallbacks: fallbacks, doc: doc, ask: () => ctx.aiAsk() };
}

const ev = (name, obj) => 'event: ' + name + '\ndata: ' + JSON.stringify(obj) + '\n\n';
const out = {};

{ /* ① status → 逐字正文 → done：那句"正在查…"要被正文替换掉，最后是完整回答 */
  const h = boot([
    ev('status', { text: '正在查这颗电芯的数据…' }),
    ev('delta', { text: '保持率' }),
    ev('delta', { text: '是 17.32%' }),
    ev('done', { text: '保持率是 17.32%', actions: ACTIONS }),
  ]);
  h.ask();
  out.tool_then_text = { at_status: h.marks[1], at_first_delta: h.marks[2],
                         final: ansText(h.els), actions: actsHtml(h.els),
                         q_at_start: h.qmarks[0], q_mid: h.qmarks[2], q_after: h.els.aigq.value };
  /* 任务列表改版 3/5：流式期间发送按钮禁用，done/流结束恢复 */
  out.send_disabled = { during: h.smarks[0], after: !!h.els.aisend.disabled };
}
{ /* ② 半句话吐到一半又来一条 status：**不许盖掉**（这一组就是钉这个 bug 的）
     ⚠ 末尾必须补一个 done：没有 done 就会走"退回规则后端"那条路，而它会把 got **重写回框里** ——
       那样观测到的永远是半句话，这条断言就变成了永远通过的摆设（反证时实测发现的）。 */
  const h = boot([
    ev('delta', { text: '保持率是 17.' }),
    ev('status', { text: '正在查已采集的数据集…' }),
    ev('done', { text: '保持率是 17.32%', actions: ACTIONS }),
  ]);
  h.ask();
  /* marks[2] = 处理完那条 status 之后、还没喂 done 时框里的样子 */
  out.late_status = { kept: h.marks[2], final: ansText(h.els) };
}
{ /* ③ 只有 done（没有逐字片段）：整段照常显示，动作按钮照常画 */
  const h = boot([ev('done', { text: '只发了完整值', actions: ACTIONS })]);
  h.ask();
  out.plain = { final: ansText(h.els), actions: actsHtml(h.els) };
}
{ /* ④ 快捷操作卡：聊起来就收起（不与回答下的指路按钮重复），开新对话后回来 */
  const h = boot([ev('delta', { text: '保持率是 17.32%' }),
                  ev('done', { text: '保持率是 17.32%', actions: [] })]);
  /* ★ 一律转成字符串：桩里"从没设过"时 style.display 是 undefined，
     JSON.stringify 会把整个键**丢掉**（于是断言读到 KeyError，而不是看到"空"）。 */
  out.quick_before = String(h.els.aiquick.style.display || '');
  h.ask();
  out.quick_asking = String(h.els.aiquick.style.display || '');
  h.ctx.aiNewChat();
  out.quick_after_new = String(h.els.aiquick.style.display || '');
  out.msg_after_new = h.els.aimsg.innerHTML;
}
{ /* ④' 回车=发送：绑上了没？调它会不会真发出去？Shift/输入法不发送 */
  const h = boot([ev('delta', { text: '好' }), ev('done', { text: '好', actions: [] })]);
  const kd = (h.els.aigq._handlers || {}).keydown || [];
  out.enter_bound = !!kd.length;
  h.els.aigq.value = '回车发一句';
  /* 真键盘事件送不进自动化，但桩里可以直接叫那个回调 —— 等价于按了回车 */
  const e = { key: 'Enter', shiftKey: false, preventDefault: () => { out.enter_prevented = true; } };
  const n0 = h.asks.length;
  kd.forEach((fn) => fn(e));
  out.enter_calls = h.asks.length - n0;
  out.enter_url = h.asks[h.asks.length - 1] || '';
  out.enter_q_after = h.els.aigq.value;      /* 发出即清空 */
  /* Shift+Enter：默认换行 —— 不发送、也不拦默认行为 */
  h.els.aigq.value = '换行第一行';
  const es = { key: 'Enter', shiftKey: true, preventDefault: () => { out.shift_prevented = true; } };
  const n1 = h.asks.length;
  kd.forEach((fn) => fn(es));
  out.shift_calls = h.asks.length - n1;
  out.shift_q = h.els.aigq.value;
  /* 中文输入法候选确认（isComposing / keyCode 229）：不发送 */
  const ei = { key: 'Enter', shiftKey: false, isComposing: true,
               preventDefault: () => { out.ime_prevented = true; } };
  const n2 = h.asks.length;
  kd.forEach((fn) => fn(ei));
  const ej = { key: 'Enter', shiftKey: false, keyCode: 229,
               preventDefault: () => { out.ime229_prevented = true; } };
  kd.forEach((fn) => fn(ej));
  out.ime = { calls: h.asks.length - n2, prevented: !!out.ime_prevented,
              prevented229: !!out.ime229_prevented, q: h.els.aigq.value };
}
{ /* ④'' 流里报错：发送按钮恢复可点（不能一直灰着） */
  const h = boot([ev('error', { message: '分析助手这一轮没成功' })]);
  h.els.aigq.value = '会出错的问题';
  h.ask();
  out.send_after_error = { disabled: !!h.els.aisend.disabled, asked: h.asks.length };
}
{ /* ④''' 输入框自适应高度 / Ctrl+N 新建 / 清空后高度复位 */
  const h = boot([], {});
  const ins = ((h.els.aigq._handlers || {}).input || [])[0];
  h.els.aigq.scrollHeight = 96;
  if (ins) ins();
  const h1 = h.els.aigq.style.height;
  h.els.aigq.scrollHeight = 300;      /* 超过 160 → 封顶 160px */
  if (ins) ins();
  const h2 = h.els.aigq.style.height;
  /* document 上的 Ctrl+N → 新建任务 */
  const before = h.els['qa-page'].className;
  ((h.doc._handlers || {}).keydown || []).forEach((fn) =>
    fn({ ctrlKey: true, metaKey: false, key: 'n',
         preventDefault: () => { out.ctrl_n_prevented = true; } }));
  out.autosize = { bound: typeof ins === 'function', height: h1, cap: h2 };
  out.ctrl_n = { before: before, after: h.els['qa-page'].className,
                 prevented: !!out.ctrl_n_prevented };
  /* 高度复位：aiClearQ / aiNewChat 都不许把多行高度留在框上 */
  h.els.aigq.style.height = '77px';
  h.ctx.aiClearQ();
  const hc = h.els.aigq.style.height;
  h.els.aigq.style.height = '77px';
  h.ctx.aiNewChat();
  out.height_reset = { clear: hc, new: h.els.aigq.style.height };
}
{ /* ⑨ 任务列表改版 2/5：启动自动打开最近会话 → 两态 / 标题 / 回放 / 列表 / 高亮 */
  const h = boot([], {});
  const rows = h.els['rail-list'].querySelectorAll('.rail-task');
  out.boot_recent = {
    cls: h.els['qa-page'].className,
    title: h.els['qa-head'].textContent,
    scroll_top: h.els.aimsg.scrollTop,
    scroll_height: h.els.aimsg.scrollHeight,
    head_hidden: !!h.els['qa-head'].hidden,
    empty_hidden: !!h.els['qa-empty'].hidden,
    msgs: (h.els.aimsg.children || []).map((x) => ({ cls: String(x.className || ''),
                                                      text: x.textContent })),
    rows: rows.length,
    labels: h.els['rail-list'].querySelectorAll('.rail-group-label').map((x) => x.textContent),
    row_titles: rows.map((r) => { const b = r.querySelector('.rail-task-main'); return b ? b.textContent : null; }),
    row_sids: rows.map((r) => { const b = r.querySelector('.rail-task-main'); return b ? b.getAttribute('data-sid') : null; }),
    row_cur: rows.map((r) => { const b = r.querySelector('.rail-task-main'); return b ? b.getAttribute('aria-current') : null; }),
    on: rows.map((r) => String(r.className || '').indexOf('on') >= 0),
  };
}
{ /* ⑧' 路由预填：有/无历史都留在新会话草稿，不自动发送、不回放错会话 */
  const danger = '</textarea><script>window.pwned=1</script>&+问题';
  const empty = boot([], { sessions: [], prefill: danger });
  out.prefill_empty = { cls: empty.els['qa-page'].className, boot: empty.ctx.AI_BOOT, sid: empty.ctx.aiSid(),
    value: empty.els.aigq.value, asks: empty.asks.slice(), messages: empty.message_urls.slice() };
  empty.ask();
  out.prefill_empty_sent = { url: empty.asks[0] || '', sid: empty.ctx.aiSid() };
  const history = boot([], { prefill: '带历史时也开新会话', search: '?pending=1',
    pending: { ds_a: 'neware_bts_188:27-188-10-1:247',
      ds_b: 'neware_bts_188:27-188-10-2:244',
      ds_c: 'neware_bts_188:27-188-10-3:265',
      ds_d: 'neware_bts_188:27-188-10-4:266' } });
  out.prefill_history = { cls: history.els['qa-page'].className, boot: history.ctx.AI_BOOT, sid: history.ctx.aiSid(),
    value: history.els.aigq.value, asks: history.asks.slice(), messages: history.message_urls.slice(),
    pending_visible: !history.els.aiconfirm.hidden, scrolls: history.scrolls.slice() };
  const go = history.els.aicgo;
  if (go && go.onclick) go.onclick();
  out.prefill_history_confirm = history.posts.map((x) => x.url);
}
{ /* ⑨' 四组日期标签：今天/昨天/近 7 天/更早（按本地日界造 4 条，避开午夜边界） */
  const d0 = new Date(); d0.setHours(0, 0, 0, 0);
  const fmt = (d) => {
    const p = (n) => (n < 10 ? '0' : '') + n;
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
         + 'T' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  };
  const at = (ms) => fmt(new Date(d0.getTime() + ms));
  const h = boot([], { sessions: [
    { sid: 's-today', title: '今天的事', updated_at: at(3600000) },
    { sid: 's-yday',  title: '昨天的事', updated_at: at(-23 * 3600000) },
    { sid: 's-week',  title: '近七天',   updated_at: at(-71 * 3600000) },
    { sid: 's-old',   title: '更早的',   updated_at: at(-239 * 3600000) },
  ] });
  out.sess_groups = {
    labels: h.els['rail-list'].querySelectorAll('.rail-group-label').map((x) => x.textContent),
    rows: h.els['rail-list'].querySelectorAll('.rail-task').length,
    open_title: h.els['qa-head'].textContent,
  };
}
{ /* ⑨'' 删除当前会话 → 回 new 态；删除 POST 的 sid 正确 */
  const h = boot([], {});
  h.ctx.aiSessDelete('chat-a');       /* boot 自动打开了 chat-a */
  out.sess_delete_current = {
    cls: h.els['qa-page'].className,
    sid: h.ctx.aiSid(),
    empty_hidden: !!h.els['qa-empty'].hidden,
    posts: h.posts.map((p) => p.url + ' ' + p.body),
  };
}
{ /* ⑨''' 改名：按钮 stopPropagation（不打开会话）+ POST sid/标题正确 */
  const h = boot([], { promptValue: '新标题' });
  const row = h.els['rail-list'].querySelectorAll('.rail-task')[0];
  const ren = row.querySelectorAll('.rail-act')[0];
  ren.onclick({ stopPropagation: () => { out.sess_rename_stopped = true; } });
  out.sess_rename = h.posts.map((p) => p.url + ' ' + p.body);
}
{ /* ⑨'''' 首问不带 sid；session 事件后带 sid；没有历史会话 → 启动 new 态 */
  const h = boot([
    ev('session', { sid: 'chat-test', title: '测试会话' }),
    ev('delta', { text: '第一答' }),
    ev('done', { text: '第一答', actions: [] }),
  ], { sessions: [] });
  out.sess_empty_boot = { cls: h.els['qa-page'].className, sid: h.ctx.aiSid(),
                          empty_hidden: !!h.els['qa-empty'].hidden };
  h.els.aigq.value = '第一问';
  h.ask();
  out.sess_first = { url: h.asks[0] || '', cls: h.els['qa-page'].className };
  h.els.aigq.value = '第二问';
  h.ask();
  out.sess_second = { url: h.asks[1] || '', sid: h.ctx.aiSid() };
  h.ctx.aiNewChat();
  out.sess_after_new = { sid: h.ctx.aiSid(), cls: h.els['qa-page'].className,
                         msg: h.els.aimsg.innerHTML, q: h.els.aigq.value };
  h.els.aigq.value = '第三问';
  h.ask();
  out.sess_third = { url: h.asks[2] || '' };
}
{ /* ⑨''''' 搜索防抖 250ms / 新建按钮接线 / 新建清屏回 new */
  const h = boot([], {});
  const input = ((h.els['rail-search']._handlers || {}).input || [])[0];
  out.sess_bind = {
    input_bound: typeof input === 'function',
    new_bound: typeof h.els['rail-new'].onclick === 'function',
  };
  h.els['rail-search'].value = '旧';
  if (input) input();
  out.sess_search = {
    timer_ms: h.timers.length ? h.timers[h.timers.length - 1].ms : null,
    urls_after: null,
  };
  if (h.timers.length) h.timers[h.timers.length - 1].fn();
  out.sess_search.urls_after = h.session_urls.slice();
  h.ctx.aiNewChat();
  out.sess_new_cleared = { msg: h.els.aimsg.innerHTML, q: h.els.aigq.value,
                           cls: h.els['qa-page'].className,
                           empty_hidden: !!h.els['qa-empty'].hidden };
}
{ /* ⑩ P2 批 2：两轮追问 = 两个 .aiturn 追加（旧回答仍在，不再重置 #aimsg） */
  const h = boot([
    ev('session', { sid: 'chat-two' }),
    ev('delta', { text: '第一答' }),
    ev('done', { text: '第一答', actions: [] }),
  ], { secondFrames: [
    ev('delta', { text: '第二答' }),
    ev('done', { text: '第二答', actions: [] }),
  ]});
  h.els.aigq.value = '第一问';
  h.ask();
  const firstTurn = turnsOf(h.els)[0] || null;
  h.els.aigq.value = '第二问';
  h.ask();
  const turns2 = turnsOf(h.els);
  out.two_turn = {
    turns: turns2.length,
    users: turns2.map((t) => { const u = partOf(t, 'aians'); return u ? u.textContent : null; }),
    answers: turns2.map((t) => ansTextOfTurn(t)),
    first_kept: firstTurn ? ansTextOfTurn(firstTurn) : null,
  };
}
{ /* ⑪ 打开历史（回放旧消息）后再提问：旧消息不被清掉，只多出一个 .aiturn */
  const h = boot([ev('delta', { text: '新回答' }),
                  ev('done', { text: '新回答', actions: [] })]);
  h.ctx.aiSessOpen('chat-a');
  const before = (h.els.aimsg.children || []).length;
  h.els.aigq.value = '历史后再问';
  h.ask();
  const kids = (h.els.aimsg.children || []);
  out.hist_ask = {
    before: before,
    after: kids.length,
    legacy_texts: kids.slice(0, 2).map((x) => x.textContent),
    turns: turnsOf(h.els).length,
    last_user: partOf(lastTurn(h.els), 'aians')
      ? partOf(lastTurn(h.els), 'aians').textContent : null,
    last_ans: ansText(h.els),
  };
}
{ /* ⑫ Guard 提示：有违规 → 本轮 .aiguard 露出（N + 最多 5 个 raw）；无违规/缺失 → hidden */
  const h = boot([ev('done', { text: '答', actions: [],
    guard: { checked: 2, violations: [
      { value: 1, raw: '1%', reason: 'x' },
      { value: 2, raw: '2%', reason: 'x' }] } })]);
  h.els.aigq.value = '问';
  h.ask();
  const g = partOf(lastTurn(h.els), 'aiguard');
  out.guard_hit = { hidden: !!(g && g.hidden), text: g ? g.textContent : null };
}
{ /* ⑫' 无违规 */
  const h = boot([ev('done', { text: '答', actions: [],
    guard: { checked: 2, violations: [] } })]);
  h.els.aigq.value = '问';
  h.ask();
  const g = partOf(lastTurn(h.els), 'aiguard');
  out.guard_clean = { hidden: !!(g && g.hidden), text: g ? g.textContent : null };
}
{ /* ⑫'' 没有 guard 字段（老服务端）→ hidden */
  const h = boot([ev('done', { text: '答', actions: [] })]);
  h.els.aigq.value = '问';
  h.ask();
  const g = partOf(lastTurn(h.els), 'aiguard');
  out.guard_missing = { hidden: !!(g && g.hidden), text: g ? g.textContent : null };
}
{ /* ⑫''' 6 个违规：N 仍是 6，但只列前 5 个 raw */
  const vs = [1, 2, 3, 4, 5, 6].map((i) => ({ value: i, raw: i + '%', reason: 'x' }));
  const h = boot([ev('done', { text: '答', actions: [], guard: { checked: 6, violations: vs } })]);
  h.els.aigq.value = '问';
  h.ask();
  const g = partOf(lastTurn(h.els), 'aiguard');
  out.guard_many = { hidden: !!(g && g.hidden), text: g ? g.textContent : null };
}
{ /* ⑬ 上下文环：ok → 四舍五入百分比 + title；unknown / 缺失 → 明确写「未知」 */
  const h = boot([ev('done', { text: '答', actions: [],
    context: { max_model_len: 131072, budget: 104858, estimated: 2194, level: 'ok' } })]);
  h.els.aigq.value = '问';
  h.ask();
  out.ctx_ok = { hidden: !!h.els.aictx.hidden, text: h.els.aictx.textContent,
                 title: h.els.aictx.title || '' };
}
{ /* ⑬' level=unknown（读不到模型端口）→ 不猜百分比 */
  const h = boot([ev('done', { text: '答', actions: [],
    context: { max_model_len: null, budget: null, estimated: 2194, level: 'unknown' } })]);
  h.els.aigq.value = '问';
  h.ask();
  out.ctx_unknown = { hidden: !!h.els.aictx.hidden, text: h.els.aictx.textContent };
}
{ /* ⑬'' 没有 context 字段 → 也显示「未知」（不隐藏，让用户知道拿不到） */
  const h = boot([ev('done', { text: '答', actions: [] })]);
  h.els.aigq.value = '问';
  h.ask();
  out.ctx_missing = { hidden: !!h.els.aictx.hidden, text: h.els.aictx.textContent };
}
{ /* ⑬''' level=warn → 正常算百分比（颜色区分留给视觉） */
  const h = boot([ev('done', { text: '答', actions: [],
    context: { max_model_len: 131072, budget: 104858, estimated: 95000, level: 'warn' } })]);
  h.els.aigq.value = '问';
  h.ask();
  out.ctx_warn = { hidden: !!h.els.aictx.hidden, text: h.els.aictx.textContent,
                   title: h.els.aictx.title || '' };
}
{ /* ⑤ 待确认条：有请求就显示（说人话 + 两个按钮），没请求就藏起来 */
  const h = boot([ev('done', { text: '好', actions: [] })]);
  const pend = { ds_a: 'neware_bts_188:27-188-10-1:247',
                 ds_b: 'neware_bts_188:27-188-10-2:244',
                 ds_c: 'neware_bts_188:27-188-10-3:265',
                 ds_d: 'neware_bts_188:27-188-10-4:266',
                 names_a: '10-1 / 247', names_b: '10-2 / 244',
                 names_c: '10-3 / 265', names_d: '10-4 / 266' };
  h.ctx.aiConfirmRender(pend, false);
  out.confirm_shown = { hidden: !!(h.els.aiconfirm.hidden), html: h.els.aiconfirm.innerHTML };
  h.ctx.aiConfirmRender(null, false);
  out.confirm_hidden = { hidden: !!(h.els.aiconfirm.hidden), html: h.els.aiconfirm.innerHTML };
  h.ctx.aiConfirmRender(pend, true);
  out.confirm_running = h.els.aiconfirm.innerHTML;
  /* ★★ 同样内容再画一次**不许动 DOM**：每 3 秒重建会把用户正要点的按钮换掉
     （实测：自动化点击卡在"等待按钮"；真人手快也会点空）。数 innerHTML 被写了几次。 */
  var _w0 = h.els.aiconfirm._writes;
  h.ctx.aiConfirmRender(pend, true);
  out.confirm_same_again = { before: _w0, after: h.els.aiconfirm._writes };
}
{ /* ⑤' /ai/ask 401：提示去 /write 解锁，不走规则版简版回答 */
  const h = boot([], {askStatus: 401});
  h.els.aigq.value = '现在一共有多少通道在跑实验';
  h.ask();
  const note = partOf(lastTurn(h.els), 'aiwhy');
  out.ask_401 = { ans: ansText(h.els), note_html: note ? note.innerHTML : '',
                  fallbacks: h.fallbacks.length, send_disabled: !!h.els.aisend.disabled };
}
{ /* ⑥ 语音输入：非安全上下文（HTTP 且不是本机）→ 话筒仍在但置灰，提示露出 */
  const h = boot([], {secure: false});
  out.rec_nonsecure = {
    supported: h.ctx.aiRecSupported(),
    mic_hidden: !!h.els.aimic.hidden,
    mic_off: h.els.aimic.getAttribute('data-off'),
    hint_hidden: !!h.els.aimichint.hidden,
  };
}
{ /* ⑦ 安全上下文 → 话筒可点、提示藏起来，三个按钮都绑好了 */
  const h = boot([], {secure: true});
  out.rec_secure = {
    supported: h.ctx.aiRecSupported(),
    mic_hidden: !!h.els.aimic.hidden,
    mic_off: h.els.aimic.getAttribute('data-off'),
    hint_hidden: !!h.els.aimichint.hidden,
    mic_bound: typeof h.els.aimic.onclick === 'function',
    stop_bound: typeof h.els.airecstop.onclick === 'function',
    cancel_bound: typeof h.els.aireccancel.onclick === 'function',
  };
}
{ /* ⑧ ★★ 铁律：aiRecApply 只填输入框、绝不触发 aiAsk；结果替换输入框（不叠加） */
  const h = boot([], {secure: true});
  let asked = 0;
  h.ctx.aiAsk = function(){ asked += 1; };     /* 只要它被调，计数就会涨 */
  h.els.aigq.value = '';
  h.ctx.aiRecApply('你好');
  out.rec_apply_empty = { value: h.els.aigq.value, asked: asked };
  h.els.aigq.value = '前面已经打的字';
  h.ctx.aiRecApply('你好');
  out.rec_apply_append = { value: h.els.aigq.value, asked: asked };
  /* 只有空白：不写（别把用户的框变成一串空格） */
  h.els.aigq.value = '保持原样';
  h.ctx.aiRecApply('   ');
  out.rec_apply_blank = { value: h.els.aigq.value, asked: asked };
  /* 取消：收起录音条、恢复发送按钮，且**不改**输入框 */
  h.els.airec.hidden = false;
  h.els.airecmsg.textContent = '正在识别…';
  h.els.aisend.disabled = true;
  h.ctx.aiRecCancel();
  out.rec_cancel = { sheet_hidden: !!h.els.airec.hidden, send_disabled: !!h.els.aisend.disabled,
                     msg: h.els.airecmsg.textContent, value: h.els.aigq.value };
  /* ★ 自证：计数器真的记得到（否则上面那三条"没调用 aiAsk"就是摆设，永远绿） */
  h.ctx.aiAsk();
  out.rec_ask_probe = asked;
}
console.log('RESULT ' + JSON.stringify(out));
"""


def _run_home_js_scenarios() -> dict:
    """在 node 的桩 DOM 里真跑 ui_ai.home_js()（首页对话框），返回观测值。

    ★ 为什么单独一套桩：首页 JS 与进度页 JS 碰的元素、网络用法完全不同
      （这里要一个能喂 SSE 字节流的 fetch，那里要可控定时器与滚动）。
      ""正在查…"" 这一条最怕的 bug 是**把已经吐出的半句盖掉** —— 静态看代码看不出来，
      只有真跑一遍才能钉住。node 不在 / 桩跑挂 → 抛 RuntimeError（让断言红）。
    """
    node = shutil.which("node")
    if not node:
        raise RuntimeError("本机没有 node")
    tmp = Path(tempfile.mkdtemp(prefix="ui_ai_home_js_"))
    try:
        (tmp / "home_js.js").write_text(ui_ai.home_js(), encoding="utf-8")
        # ★ 动作表用**真登记表**（不是桩里现编的）—— 否则断言只在验证我写的假数据
        (tmp / "actions.json").write_text(json.dumps(ui_ai.chat_actions(), ensure_ascii=False),
                                          encoding="utf-8")
        (tmp / "harness.js").write_text(_HOME_JS_HARNESS, encoding="utf-8")
        r = subprocess.run([node, str(tmp / "harness.js"), str(tmp / "home_js.js"),
                            str(tmp / "actions.json")],
                           capture_output=True, text=True, timeout=180)
        if r.returncode != 0 or "RESULT " not in r.stdout:
            raise RuntimeError(f"首页桩跑挂：rc={r.returncode}｜out={r.stdout[-400:]}｜err={r.stderr[-400:]}")
        return json.loads(r.stdout.split("RESULT ", 1)[1])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_home_js_ask_behaviour() -> int:
    """首页对话框真跑一遍：status 不许盖掉已吐出的正文、done 之后的动作按钮照旧。

    ⚠ 没有 node 就跳过（不算失败）—— 盒子上没有 node，这一组在盒子上是 SKIP。
    """
    c = Checker()
    print(BAR); print("㉟ 首页对话框 JS 运行时行为（Node + 桩 DOM，真跑 home_js）"); print(BAR)
    # ★ P2 批 2 的结构断言（不依赖 node）：每轮追加 + 不再生成全局 id + 内联 SVG 圆环
    _js = ui_ai.home_js()
    c.ok("function aiTurnNew(" in _js and "id='aians'" not in _js
         and "id='aido'" not in _js and "id='aiwhy'" not in _js,
         "★ aiAsk 每轮追加 .aiturn，不再生成全局 #aians/#aido/#aiwhy",
         "aiTurnNew=%r" % ("function aiTurnNew(" in _js))
    c.ok("stroke-dasharray" in _js and "aiCtxSvg('circle')" in _js,
         "★ 上下文环用内联 SVG circle + stroke-dasharray 画", "")
    if not shutil.which("node"):
        print("  SKIP  本机没有 node —— 跳过首页对话框 JS 行为测试")
        return c.report()
    try:
        o = _run_home_js_scenarios()
    except RuntimeError as exc:
        c.ok(False, "★ 桩 DOM 里跑 home_js() 的 aiAsk() 不崩", str(exc))
        return c.report()

    c.ok(o["tool_then_text"]["at_status"] == "正在查这颗电芯的数据…",
         "★ 先来 status → 框里显示「正在查…」（不是空等）", json.dumps(o["tool_then_text"], ensure_ascii=False))
    c.ok(o["tool_then_text"]["at_first_delta"] == "保持率",
         "★ 正文一到，那句就被替换掉（不另开元素、不用手动清理）",
         json.dumps(o["tool_then_text"], ensure_ascii=False))
    c.ok(o["tool_then_text"]["final"] == "保持率是 17.32%",
         "★ 全部吐完后是完整回答", json.dumps(o["tool_then_text"], ensure_ascii=False))
    # ★ 用户 2026-10-16 要求：**答完**把输入框清空（不是发出就清 —— 等的时候还看得见自己问的是什么）
    _q = o["tool_then_text"]
    c.ok(_q["q_at_start"] == "" and _q["q_mid"] == "" and _q["q_after"] == "",
         "★★ **点发送就把输入框清空**（和其他聊天应用一致；用户 2026-10-16 定的）",
         f"发出后={_q['q_at_start']!r} 中途={_q['q_mid']!r} 答完={_q['q_after']!r}")
    c.ok(o["late_status"]["kept"] == "保持率是 17.",
         "★ 半句话吐到一半又来一条 status —— **不许把半句盖掉**（这条就是那个 bug）",
         json.dumps(o["late_status"], ensure_ascii=False))
    c.ok(o["plain"]["final"] == "只发了完整值",
         "★ 只发 done（没有逐字片段）时也能显示整段", json.dumps(o["plain"], ensure_ascii=False))
    c.ok(o["plain"]["actions"] and "生成 SOH 分析报告" in o["plain"]["actions"],
         "★ done 里的动作按钮照样画出来（status 那条路不影响动作）", str(o["plain"]["actions"])[:120])
    # ★★ 用户在真机上反馈的第二条："下面又有四个小按钮，难道不重复？"
    #    规矩：聊起来就把「快捷操作」那四张卡收起来（空状态才显示），开新对话再放回来。
    c.ok(o["quick_before"] == "" and o["quick_asking"] == "none",
         "★★ 一提问就把「快捷操作」卡收起来（不与指路按钮重复）",
         "before=%r asking=%r" % (o["quick_before"], o["quick_asking"]))
    # ★ 回车=发送（用户 2026-10-16 按回车没反应；自动化送不进真键盘事件，所以用桩直接叫回调）
    c.ok(o["enter_bound"] and o["enter_q_after"] == "" and o.get("enter_prevented") is True,
         "★★ 回车能发送（绑在输入框上，且发出即清空）",
         f"bound={o['enter_bound']} 回车后输入框={o['enter_q_after']!r}")

    # ---- 任务列表改版 3/5：composer 键盘与发送状态 ----
    c.ok(o.get("enter_calls") == 1 and o.get("enter_url", "").startswith("/ai/ask?q="),
         "★★ Enter（无 Shift）→ 真调 /ai/ask 发送",
         json.dumps({"calls": o.get("enter_calls"), "url": o.get("enter_url", "")[:160]},
                    ensure_ascii=False))
    c.ok(o.get("shift_calls") == 0 and o.get("shift_prevented") is not True
         and o.get("shift_q") == "换行第一行",
         "★★ Shift+Enter → 不发送、不拦默认换行（输入框内容保留）",
         json.dumps({"calls": o.get("shift_calls"), "prevented": o.get("shift_prevented"),
                     "q": o.get("shift_q")}, ensure_ascii=False))
    _ime = o.get("ime", {})
    c.ok(_ime.get("calls") == 0 and _ime.get("prevented") is False
         and _ime.get("prevented229") is False,
         "★★ 输入法候选确认（isComposing / keyCode 229）→ 不发送、不拦",
         json.dumps(_ime, ensure_ascii=False))
    _sd = o.get("send_disabled", {})
    c.ok(_sd.get("during") is True and _sd.get("after") is False,
         "★★ 流式请求期间发送按钮禁用，done 后恢复可点",
         json.dumps(_sd, ensure_ascii=False))
    c.ok(o.get("send_after_error", {}).get("disabled") is False,
         "★ 流里报错（走 aiFallback）后发送按钮也恢复",
         json.dumps(o.get("send_after_error"), ensure_ascii=False))
    _o401 = o.get("ask_401", {})
    c.ok("写操作未解锁" in _o401.get("ans", "")
         and "href='/write'" in _o401.get("note_html", "")
         and _o401.get("fallbacks") == 0
         and _o401.get("send_disabled") is False,
         "★★ /ai/ask 401 → 明确提示去 /write 解锁，不走简版回答",
         json.dumps(_o401, ensure_ascii=False))
    _cn = o.get("ctrl_n", {})
    c.ok(_cn.get("before") == "qa-page chat" and _cn.get("after") == "qa-page new"
         and _cn.get("prevented") is True,
         "★★ Ctrl+N → 新建任务（回 new 态、拦掉浏览器默认）",
         json.dumps(_cn, ensure_ascii=False))
    _as = o.get("autosize", {})
    c.ok(_as.get("bound") is True and _as.get("height") == "96px"
         and _as.get("cap") == "160px",
         "★ textarea input → 按 scrollHeight 自适应，最高 160px",
         json.dumps(_as, ensure_ascii=False))
    _hr = o.get("height_reset", {})
    c.ok(_hr.get("clear") == "" and _hr.get("new") == "",
         "★ aiClearQ / aiNewChat 后输入框高度复位",
         json.dumps(_hr, ensure_ascii=False))
    # ★★ 待确认条（助手"想请你出报告" → 人点头才跑）。文案说人话、两个按钮都在。
    c.ok(o["confirm_shown"]["hidden"] is False and "10-1 / 247 vs 10-2 / 244" in o["confirm_shown"]["html"]
         and "10-3 / 265 vs 10-4 / 266" in o["confirm_shown"]["html"] and "长循环" in o["confirm_shown"]["html"]
         and "倍率" in o["confirm_shown"]["html"] and "四份数据集" in o["confirm_shown"]["html"]
         and "id='aicgo'" in o["confirm_shown"]["html"]
         and "id='aicno'" in o["confirm_shown"]["html"]
         and "开始生成" in o["confirm_shown"]["html"],
         "★★ 有待确认请求 → 弹出确认条（具体数据集 + 「开始生成」/「先不用」）",
         o["confirm_shown"]["html"][:120])
    c.ok(o["confirm_hidden"]["hidden"] is True and o["confirm_hidden"]["html"] == "",
         "★ 没请求 → 确认条收起来（不留空壳）", o["confirm_hidden"]["html"][:60])
    _sq = o["confirm_same_again"]
    c.ok(_sq["before"] >= 1 and _sq["after"] == _sq["before"],
         "★★ 同样的内容重复轮询**不许重建 DOM**（否则用户正要点的按钮会被换掉）",
         "再画一次前后 innerHTML 写入次数：%s → %s（应相等）" % (_sq["before"], _sq["after"]))
    c.ok("现在正有一份在跑" in o["confirm_running"] and "disabled" in o["confirm_running"],
         "★ 已有任务在跑时：说清原因且按钮不可点（别让人点下去没反应）",
         o["confirm_running"][:110])
    c.ok(o["quick_after_new"] == "" and o["msg_after_new"] == "",
         "★ 「开始新对话」把卡片放回来、清掉上一轮回答（回到空状态）",
         "quick=%r msg=%r" % (o["quick_after_new"], o["msg_after_new"]))

    _pe = o.get("prefill_empty", {})
    c.ok(_pe.get("cls") == "qa-page new" and _pe.get("boot") is False and _pe.get("sid") is None
         and _pe.get("value") == "</textarea><script>window.pwned=1</script>&+问题"
         and _pe.get("asks") == [] and _pe.get("messages") == [],
         "★★ 无历史会话初始化保留原样预填草稿，未自动发送或回放",
         json.dumps(_pe, ensure_ascii=False))
    _pes = o.get("prefill_empty_sent", {})
    c.ok("q=" + __import__("urllib.parse").parse.quote("</textarea><script>window.pwned=1</script>&+问题", safe="")
         in _pes.get("url", "") and "&sid=" not in _pes.get("url", ""),
         "★ 用户手动发送预填问题时走新会话且编码安全", json.dumps(_pes, ensure_ascii=False))
    _ph = o.get("prefill_history", {})
    c.ok(_ph.get("cls") == "qa-page new" and _ph.get("boot") is False and _ph.get("sid") is None
         and _ph.get("value") == "带历史时也开新会话" and _ph.get("messages") == []
         and _ph.get("asks") == [],
         "★★ 有历史会话时不自动打开/回放旧会话，草稿不串入历史 sid",
         json.dumps(_ph, ensure_ascii=False))
    c.ok(_ph.get("pending_visible") is True and len(_ph.get("scrolls") or []) == 1
         and _ph["scrolls"][0].get("visible") is True
         and "开始生成" in _ph["scrolls"][0].get("html", "")
         and o.get("prefill_history_confirm") == ["/ai/report-approve"],
         "★ pending=1 初始化立即定位待确认报告；确认动作仍需用户点击",
         json.dumps({"pending": _ph.get("pending_visible"), "scrolls": _ph.get("scrolls"),
                     "posts": o.get("prefill_history_confirm")}, ensure_ascii=False))

    # ---- 任务列表改版 2/5：自动最近会话 / 两态 / 四组 / 回放 / 改名删除 ----
    _br = o["boot_recent"]
    c.ok(_br["cls"] == "qa-page chat",
         "★★ 进入平台默认打开最近会话（chat 态）", _br["cls"])
    c.ok(_br["title"] == "旧问题" and _br["head_hidden"] is False,
         "★ 自动打开的会话标题取会话 title", repr(_br["title"]))
    c.ok(_br["scroll_top"] == _br["scroll_height"] and _br["scroll_top"] > 0,
         "★★ 打开历史会话自动滚到最新消息（按到底部）",
         f"scrollTop={_br['scroll_top']} / scrollHeight={_br['scroll_height']}")
    from ui.qa_css import CHAT_P2_CSS
    c.ok(".qa-page{" in CHAT_P2_CSS and "100dvh" in CHAT_P2_CSS
         and ".qa-msgs{flex:1 1 auto;min-height:0;overflow:auto" in CHAT_P2_CSS,
         "★ 任务页高度约束在视口内、消息区内部滚动、输入框常驻可见", "")
    c.ok([m["text"] for m in _br["msgs"]] == ["旧问题", "旧回答"]
         and any("aiuser" in m["cls"] for m in _br["msgs"])
         and any("aiassistant" in m["cls"] for m in _br["msgs"]),
         "★★ 回放 1 问 1 答（user/assistant 两种 class 进 #aimsg）",
         json.dumps(_br["msgs"], ensure_ascii=False))
    c.ok(_br["rows"] == 2 and _br["row_titles"] == ["旧问题", "更早"],
         "★ 任务列表 2 条（标题按 updated_at 顺序）",
         json.dumps(_br["row_titles"], ensure_ascii=False))
    c.ok(_br["row_sids"] == ["chat-a", "chat-b"],
         "★ 行按钮带 data-sid", str(_br["row_sids"]))
    c.ok(_br["on"] == [True, False] and _br["row_cur"] == ["true", "false"],
         "★★ 当前会话高亮 .on + aria-current=true（其余不高亮）",
         json.dumps({"on": _br["on"], "cur": _br["row_cur"]}, ensure_ascii=False))
    _gr = o["sess_groups"]
    c.ok(_gr["labels"] == ["今天", "昨天", "近 7 天", "更早"] and _gr["rows"] == 4
         and _gr["open_title"] == "今天的事",
         "★★ 四组日期标签：今天/昨天/近 7 天/更早",
         json.dumps(_gr, ensure_ascii=False))

    _dc = o["sess_delete_current"]
    c.ok(_dc["cls"] == "qa-page new" and _dc["sid"] is None
         and _dc["empty_hidden"] is False,
         "★★ 删除当前会话 → 回 new 态（AI_SID 清空、空态露出）",
         json.dumps(_dc, ensure_ascii=False))
    c.ok(any("/ai/sessions/delete" in x and '"sid":"chat-a"' in x for x in _dc["posts"]),
         "★ 删除 POST 收到正确的 sid", str(_dc["posts"]))
    c.ok(any("/ai/sessions/rename" in x and '"sid":"chat-a"' in x and "新标题" in x
             for x in o["sess_rename"]),
         "★ 改名 POST 收到正确的 sid 与新标题", str(o["sess_rename"]))
    c.ok(o.get("sess_rename_stopped") is True,
         "★ 改名按钮 stopPropagation（不会顺带打开会话）",
         str(o.get("sess_rename_stopped")))

    _eb = o["sess_empty_boot"]
    c.ok(_eb["cls"] == "qa-page new" and _eb["sid"] is None
         and _eb["empty_hidden"] is False,
         "★ 没有历史会话 → 启动就是 new 空态", json.dumps(_eb, ensure_ascii=False))
    _sf = o["sess_first"]
    c.ok(_sf["url"].startswith("/ai/ask?q=") and "sid=" not in _sf["url"],
         "★★ 首问的 URL **不带 sid**（服务端新建平台会话）", _sf["url"][:180])
    c.ok(_sf["cls"] == "qa-page chat", "★ 发送即切 chat 态", _sf["cls"])
    _ss = o["sess_second"]
    c.ok("sid=chat-test" in _ss["url"] and _ss["sid"] == "chat-test",
         "★ 收到 session 事件后再问：URL 带上同一个 sid", _ss["url"][:180])
    _sn = o["sess_after_new"]
    c.ok(_sn["sid"] is None and _sn["cls"] == "qa-page new"
         and _sn["msg"] == "" and _sn["q"] == "",
         "★★ aiNewChat()：清空 AI_SID/消息/输入框并回 new 态",
         json.dumps(_sn, ensure_ascii=False))
    c.ok(o["sess_third"]["url"].startswith("/ai/ask?q=")
         and "sid=" not in o["sess_third"]["url"],
         "★ aiNewChat() 后再问：URL 又不带 sid", o["sess_third"]["url"][:180])

    _bd = o["sess_bind"]
    c.ok(_bd["input_bound"] and _bd["new_bound"],
         "★ 搜索框 input 与「＋ 新建任务」都已接线", json.dumps(_bd))
    _se = o["sess_search"]
    c.ok(_se["timer_ms"] == 250,
         "★ 搜索防抖 250ms（input 只挂一个定时器）", str(_se["timer_ms"]))
    c.ok(any("q=%E6%97%A7" in u for u in _se["urls_after"]),
         "★ 防抖结束后按关键词重新拉列表", str(_se["urls_after"]))
    _nc = o["sess_new_cleared"]
    c.ok(_nc["cls"] == "qa-page new" and _nc["msg"] == "" and _nc["q"] == ""
         and _nc["empty_hidden"] is False,
         "★ 新建按钮清屏、清输入框、回 new 态",
         json.dumps(_nc, ensure_ascii=False))

    # ---- P2 批 2：每轮追加 / 打开历史后追问 / Guard 提示 / 上下文环 --------------
    _tt = o["two_turn"]
    c.ok(_tt["turns"] == 2 and _tt["users"] == ["第一问", "第二问"]
         and _tt["answers"] == ["第一答", "第二答"] and _tt["first_kept"] == "第一答",
         "★★ 两轮追问：两个 .aiturn 追加，旧回答仍在（不再重置 #aimsg）",
         json.dumps(_tt, ensure_ascii=False))
    _ha = o["hist_ask"]
    c.ok(_ha["before"] == 2 and _ha["after"] == 3
         and _ha["legacy_texts"] == ["旧问题", "旧回答"]
         and _ha["turns"] == 1 and _ha["last_user"] == "历史后再问"
         and _ha["last_ans"] == "新回答",
         "★★ 打开历史会话后再提问：旧消息不被清掉（只追加本轮 .aiturn）",
         json.dumps(_ha, ensure_ascii=False))
    _gh = o["guard_hit"]
    c.ok(_gh["hidden"] is False and _gh["text"] is not None
         and "2 个数字未核到来源" in _gh["text"]
         and "1%" in _gh["text"] and "2%" in _gh["text"],
         "★★ done.guard 有违规 → 本轮 .aiguard 露出（N + raw 列表）",
         json.dumps(_gh, ensure_ascii=False))
    _gc, _gm = o["guard_clean"], o["guard_missing"]
    c.ok(_gc["hidden"] is True and _gm["hidden"] is True,
         "★ violations=[] 或没有 guard 字段 → .aiguard 保持 hidden",
         json.dumps({"clean": _gc, "missing": _gm}, ensure_ascii=False))
    _gy = o["guard_many"]
    c.ok(_gy["hidden"] is False and "6 个数字未核到来源" in _gy["text"]
         and "5%" in _gy["text"] and "6%" not in _gy["text"],
         "★ 违规超过 5 个：N 照实写 6，但只列前 5 个 raw",
         json.dumps(_gy, ensure_ascii=False))
    _co = o["ctx_ok"]
    c.ok(_co["hidden"] is False and "2%" in _co["text"]
         and _co["title"] == "已估算 2194 / 104858",
         "★★ done.context=ok → #aictx 显示四舍五入的「上下文 2%」+ title",
         json.dumps(_co, ensure_ascii=False))
    _cu, _cm = o["ctx_unknown"], o["ctx_missing"]
    c.ok(_cu["hidden"] is False and "未知" in _cu["text"]
         and _cm["hidden"] is False and "未知" in _cm["text"],
         "★★ level=unknown 或没有 context → 统一显示「上下文：未知」（不猜百分比）",
         json.dumps({"unknown": _cu, "missing": _cm}, ensure_ascii=False))
    _cw = o["ctx_warn"]
    c.ok(_cw["hidden"] is False and "91%" in _cw["text"],
         "★ level=warn 也照常算百分比（只在颜色上区分）",
         json.dumps(_cw, ensure_ascii=False))
    return c.report()


def test_home_voice_input() -> int:
    """㊳ 首页语音输入：话筒 / 提示 / 录音条 + 「只填输入框、绝不自动发送」这条铁律。

    ★ 结构断言一律在 `<body>` 内取（CSS 里有同名选择器，整页 index 会先命中 <head>）。
    ★ 运行时断言走 Node 桩（盒子上没 node → 只跳过运行时那几条，结构断言照样跑）。
      `aiRecApply()` 会不会偷偷发送，静态看代码看不出来 —— 只有把 `aiAsk` 换成计数器
      真调一遍才钉得住。
    """
    c = Checker()
    print(BAR); print("㊳ 首页语音输入（话筒 / 提示 / 录音条 / 只填不外发）"); print(BAR)
    home = ui_ai.render_ai_home(DATA, SHARE).decode("utf-8")
    body = home[home.index("<body"):]
    js = ui_ai.home_js()
    css = ui_ai.HOME_CSS

    # ① 话筒在、默认 hidden、排在输入框之前
    _m = re.search(r"<button id='aimic'[^>]*>", body)
    c.ok(_m is not None and " hidden" in _m.group(0) and "aria-label='语音输入'" in _m.group(0),
         "★ 话筒按钮 #aimic 在，且默认 hidden（带 aria-label）",
         _m.group(0) if _m else "缺 #aimic")
    c.ok(_m is not None and body.index("<button id='aimic'") < body.index("id='aigq'"),
         "★ 话筒排在输入框之前（与计划里的位置一致）", "")
    # ② 非安全上下文那句话（服务端渲染时就带着，默认 hidden；由 aiRecHint() 决定露不露）
    _h = re.search(r"<span id='aimichint'[^>]*>[^<]*</span>", body)
    c.ok(_h is not None and "hidden" in _h.group(0) and "HTTPS" in _h.group(0),
         "★ 录不了音时的提示在（默认 hidden，说人话）", _h.group(0) if _h else "缺 #aimichint")
    # ③ 录音条结构
    for _eid in ("airec", "aiwave", "airectime", "airecstop", "aireccancel", "airecmsg"):
        c.ok(f"id='{_eid}'" in body, f"录音条元素 #{_eid} 在", "")
    c.ok(("id='aimask'" not in body) or body.index("id='airec'") > body.index("id='aimask'"),
         "★ 录音条排在选通道浮层之后（首页片段末尾）", "")
    # 样式只写在 HOME_CSS（页面里不许再有内联 <style>）
    c.ok("#airec{position:fixed" in css and "bottom:0" in css,
         "★ 录音条固定在页面底部（样式在 HOME_CSS）", "")
    c.ok("#aiwave{width:100%;height:64px;display:block" in css,
         "★ 波纹画布占满宽度、高 64px（样式在 HOME_CSS）", "")
    c.ok("prefers-reduced-motion:reduce" in css and "#aiwave" in css.split("prefers-reduced-motion:reduce", 1)[1][:120],
         "★ 减少动态效果时波纹不做过渡/动画（CSS 分支在）", "")
    # ④ JS 函数齐全 + 三条硬要求
    for _fn in ("aiRecSupported", "aiRecHint", "aiRecApply", "aiRecWav", "aiRecResample",
                "aiRecClose", "aiRecStart", "aiRecDraw", "aiRecStop", "aiRecCancel"):
        c.ok(f"function {_fn}(" in js, f"home_js 里有 {_fn}()", "")
    c.ok("prefers-reduced-motion: reduce" in js and "reduce ? 0 : requestAnimationFrame" in js,
         "★ 减少动态效果时不逐帧（JS 分支在）", "")
    c.ok("}, 60000)" in js and "clearTimeout(r.timer)" in js,
         "★ 最多录 60 秒自动停（且停止时清掉定时器）", "")
    c.ok("secs < 0.3" in js and "太短了" in js,
         "★ 不到 0.3 秒提示「太短了」（不把噪声送去识别）", "")
    _apply = re.search(r"function aiRecApply\(text\)\{.*?\n\}", js, re.S)
    c.ok(_apply is not None and "aiAsk" not in _apply.group(0),
         "★★ aiRecApply 里**没有** aiAsk —— 只填输入框、绝不自动发送",
         _apply.group(0)[:200] if _apply else "缺 aiRecApply")
    c.ok(js.count("aiRecApply(x.j.text)") == 1,
         "★★ aiRecApply 只在识别**成功**那一条路上调用（失败不动输入框）", "")
    c.ok("if (!aiREC){ aiRecClose(); return; }" in js,
         "★ 没在录音时点「结束」= 关闭录音条（授权失败后不会点了没反应）", "")

    # 运行时：Node + 桩 DOM 真跑
    if not shutil.which("node"):
        print("  SKIP  本机没有 node —— 跳过语音输入 JS 运行时（上面这些结构断言已跑）")
        return c.report()
    try:
        o = _run_home_js_scenarios()
    except RuntimeError as exc:
        c.ok(False, "★ 桩 DOM 里跑 home_js() 的语音输入不崩", str(exc))
        return c.report()
    _ns = o["rec_nonsecure"]
    c.ok(_ns["supported"] is False and _ns["mic_hidden"] is False
         and _ns["mic_off"] == "1" and _ns["hint_hidden"] is False,
         "★★ 非安全上下文：aiRecSupported() 为假，话筒仍在但置灰，提示露出来",
         json.dumps(_ns, ensure_ascii=False))
    _sec = o["rec_secure"]
    c.ok(_sec["supported"] is True and _sec["mic_hidden"] is False
         and _sec["mic_off"] != "1" and _sec["hint_hidden"] is True
         and _sec["mic_bound"] and _sec["stop_bound"] and _sec["cancel_bound"],
         "★ 安全上下文：话筒可点、提示藏起来、三个按钮都绑好",
         json.dumps(_sec, ensure_ascii=False))
    _a1, _a2, _a3 = o["rec_apply_empty"], o["rec_apply_append"], o["rec_apply_blank"]
    c.ok(_a1["value"] == "你好" and _a1["asked"] == 0,
         "★★ aiRecApply(\"你好\") 写进输入框，且**没有调用 aiAsk**（不自动发送）",
         json.dumps(_a1, ensure_ascii=False))
    c.ok(_a2["value"] == "你好" and _a2["asked"] == 0,
         "★★ 识别结果**替换**输入框（连说多次不会叠成一串）",
         json.dumps(_a2, ensure_ascii=False))
    c.ok(_a3["value"] == "保持原样" and _a3["asked"] == 0,
         "★ 空白识别结果不写进输入框（框里原来的字不动）",
         json.dumps(_a3, ensure_ascii=False))
    _cn = o["rec_cancel"]
    c.ok(_cn["sheet_hidden"] is True and _cn["send_disabled"] is False
         and _cn["msg"] == "" and _cn["value"] == "保持原样",
         "★ 取消：收起录音条、恢复发送按钮，且**不动输入框**",
         json.dumps(_cn, ensure_ascii=False))
    c.ok(o.get("rec_ask_probe") == 1,
         "★ 自证：桩里的 aiAsk 计数器真能记到（否则「没调用」那三条是永远绿的摆设）",
         json.dumps(o.get("rec_ask_probe")))
    return c.report()


def test_run_js_behaviour() -> int:
    """★ 真跑 JS（Node + 桩 DOM + 可控定时器）—— 静态断言看不见的运行时 bug 靠这一组钉住。

    ⚠ 没有 node 就打印一行跳过（盒子 Debian 上很可能没有），**不算失败**。
    """
    c = Checker()
    print(BAR); print("⑬ 进度页 JS 运行时行为（Node + 桩 DOM，真跑 run_js）"); print(BAR)
    if not shutil.which("node"):
        print("  SKIP  本机没有 node —— 跳过 JS 运行时行为测试"
              "（静态断言结构上覆盖不到这一类 bug）")
        return c.report()
    try:
        o = _run_js_scenarios("normal")
        ro = _run_js_scenarios("reduced")
    except RuntimeError as exc:
        c.ok(False, "★ 桩 DOM 里跑 run_js() 不崩", str(exc))
        return c.report()

    # ① 一批 1 行：必须**完整**吐完（旧守卫在 shift 之后只看队列 → 只剩头两个字）
    c.ok(o["one_line"]["tl1"] == [{"cls": "ailn ok", "text": "✓ 报告工程已同步"}]
         and o["one_line"]["tl2"] == [],
         "★ 一批 1 行：这一行完整落进 tl1（圆点也绿），没有半截",
         json.dumps(o["one_line"], ensure_ascii=False))
    c.ok(o["started_typing"] == 1, "逐字吐真的靠一个定时器驱动（不是一次铺满）")
    # ② 一批跨两阶段：各回各段，且都完整
    c.ok(o["two_stage"]["tl1"] == "✓ 报告工程已同步" and o["two_stage"]["l1"] == 1,
         "★ 一批里的第一条完整落在 sec1", repr(o["two_stage"]["tl1"]))
    c.ok(o["two_stage"]["tl2"] == "── ① 重建任务包" and o["two_stage"]["l2"] == 1,
         "★ 第二条落进 sec2（不是一股脑塞进当前模块）", repr(o["two_stage"]["tl2"]))
    c.ok(o["two_stage"]["tl3"] == "", "第三条那个段还是空的", repr(o["two_stage"]["tl3"]))
    # ③ 两次轮询各 1 行：每次的最新一行都得吐完整
    c.ok(o["two_polls"] == {"tl1": "✓ 报告工程已同步", "tl2": "── ① 重建任务包"},
         "★ 每次轮询的最新一行都吐完整（不会每秒只蹦两个字）",
         json.dumps(o["two_polls"], ensure_ascii=False))
    # ④ 贴底 / 回到最新
    c.ok(o["scroll_up"] == {"display": "block", "stick": False},
         "★ 用户上翻 → 「回到最新」浮出、停止贴底", str(o["scroll_up"]))
    c.ok(o["jump_click"]["display"] == "none" and o["jump_click"]["stick"] is True,
         "★ 点「回到最新」→ 按钮**立刻**消失（旧代码它一直挂着）", str(o["jump_click"]))
    c.ok(o["jump_after_flush"]["display"] == "none" and o["jump_after_flush"]["scrollY"] == 1280,
         "★ 点完真的滚到底，且那一下自己滚的事件不会把按钮又弹出来",
         str(o["jump_after_flush"]))
    c.ok(o["scroll_back"] == {"display": "none", "stick": True},
         "★ 用户自己滚回底部 → 恢复贴底（那道保护没把「用户上翻」也吞掉）", str(o["scroll_back"]))
    # ⑤ 页面自己在长
    c.ok(o["self_scroll"]["landed"] == 180 and o["self_scroll"]["stick"] is True
         and o["self_scroll"]["display"] == "none",
         "★ 程序化那一下不许把贴底踢掉（真机上实测卡在 74/364）", str(o["self_scroll"]))
    # ⑥ 名字同源
    c.ok(o["now_stage1"] == o["now_expect"] and o["now_expect"] != "正在分析：" + o["stage_label"],
         "★ 「正在分析：××」用的是模块条那份名字（不是 REPORT_STAGES 的标签）",
         f"{o['now_stage1']!r} vs 标签 {o['stage_label']!r}")
    c.ok(o["bar_aria"] == o["bar_pct"].split("%")[0],
         "★ aria-valuenow 跟着进度动（不是恒为 0）",
         f"{o['bar_aria']} vs {o['bar_pct']}")
    # ⑦ done
    c.ok(o["done"]["mods"] == ["aimod done"] * 7, "★ done 时七个点全绿（尾巴那个不许还是蓝的）",
         str(o["done"]["mods"]))
    c.ok(o["done"]["width"] == "100%" and o["done"]["pct"] == "100%" and o["done"]["aria"] == "100",
         "★ done 时进度条 100%（含 aria-valuenow）", json.dumps(o["done"], ensure_ascii=False))
    c.ok(o["done"]["now"] == "已完成" and o["done"]["tl7"] == "── ③ 验收闸门",
         "★ 收尾那批行也完整铺满（不再逐字追）", str(o["done"]["tl7"]))
    # ⑧ failed / cancelled
    c.ok(o["failed"]["now"] == "出错了 —— 请看下面的日志" and o["failed"]["cls"].endswith("bad")
         and o["failed"]["err"] is False and "报告没有生成" in o["failed"]["errText"],
         "★ failed 大声显示（红字 + 红横幅）", json.dumps(o["failed"], ensure_ascii=False))
    c.ok(o["cancelled"] == {"now": "已取消（报告没有生成）", "err": False},
         "★ cancelled 也大声显示", str(o["cancelled"]))
    # ⑨ 完成后两个入口
    # ⚠ 这里是 JS 拼出来的**字符串**（还没经过浏览器解析），所以连接符是裸 `&`，
    #   `&amp;` 只出现在 `dl=1` 那处（源码里就那么写的）。别把两个层次混着比。
    c.ok(o["links"].count("/report/file?a=10-1&b=10-2&c=10-3&d=10-4") == 2
         and o["links"].count("<a class='btn") == 2 and "dl=1" in o["links"]
         and "打开报告" in o["links"] and "下载报告" in o["links"],
         "★ 完成态浮出「打开 / 下载」两个入口（下载走 dl=1，四个通道都带上）", o["links"])
    # ⑩ 缩减动效
    c.ok(ro["started_typing"] == 0 and ro["reduced"]["intervals"] == 0,
         "★ reduced-motion：不起定时器（不做动画）", str(ro["reduced"]))
    c.ok(ro["reduced"]["tl1"] == "✓ 报告工程已同步" and ro["reduced"]["tl2"] == "── ① 重建任务包",
         "★ reduced-motion：一次铺满，照样各回各段、内容完整", json.dumps(ro["reduced"], ensure_ascii=False))
    # ⑪ 四颗电芯关键指标表：跑到第 2 个模块（stage>=1）才显示；数字是服务端算好的，JS 一个字不动
    c.ok(o["metrics_stage0_hidden"] is True and o["metrics_stage0_cells"] == 1,
         "★ 还没跑到那一步（stage=0）→ 指标表仍然藏着",
         str((o["metrics_stage0_hidden"], o["metrics_stage0_cells"])))
    c.ok(o["metrics_stage1_hidden"] is False and o["metrics_stage1_cells"] == 1,
         "★ 跑到第 2 个模块（stage=1）→ 去掉 hidden，且格子还在（没被清掉）",
         str((o["metrics_stage1_hidden"], o["metrics_stage1_cells"])))
    c.ok(o["metrics_stage1_on"] is True, "★ 非 reduced：加「逐格出现」的开关（.on）")
    c.ok(ro["metrics_stage1_hidden"] is False and ro["metrics_stage1_on"] is False,
         "★ reduced-motion：直接显示、不做逐格错开",
         str((ro["metrics_stage1_hidden"], ro["metrics_stage1_on"])))
    # ⑫ 报告图：跑到第 2 个模块才拉、按名字去重、新名字插在中间也不许漏/重复
    c.ok(o["figs_stage0"]["n"] == 0,
         "★ stage=0（还没跑到那一步）→ 不去拉图（#aifigs 空）", str(o["figs_stage0"]))
    # ★ 逐张出现（2026-10-15 用户："六张堆在一起拥挤"）：
    #   第一张**立刻**出来，剩下的按节拍；点一下可立刻铺完。
    c.ok(o["figs_first"]["n"] == 1 and o["figs_first"]["tags"] == ["FIGURE"],
         "★ 第一张立刻出来（不让人干等）", json.dumps(o["figs_first"], ensure_ascii=False))
    c.ok(o["figs_first"]["caps"] == ["图甲"], "★ 图注用服务端给的中文图题（不是文件名）",
         str(o["figs_first"]["caps"]))
    c.ok(o["figs_first"]["srcs"] == ["/ai/fig?name=figA"],
         "★ img.src 走 /ai/fig?name=（名字已编码）", str(o["figs_first"]["srcs"]))
    c.ok(o["figs_first"]["hint"] is False, "★ 还有图待放时露出提示（点一下可立刻铺完）",
         str(o["figs_first"]["hint"]))
    c.ok(o["figs_one_tick"]["n"] == 2,
         "★ 走一个节拍只多一张（不是一次全塞进来）", json.dumps(o["figs_one_tick"], ensure_ascii=False))
    c.ok(o["figs_all"]["n"] == 3 and o["figs_all"]["caps"] == ["图甲", "图乙", "图丙"],
         "★ 放完是 3 张、顺序就是服务端给的顺序", json.dumps(o["figs_all"], ensure_ascii=False))
    c.ok(o["figs_all"]["hint"] is True, "★ 放完就把提示收起来", str(o["figs_all"]["hint"]))
    # ★ 按**名字**去重：第二轮 figB 插在中间，下标去重会漏 figB、还把最后一张重复画一遍。
    c.ok(o["figs_second"]["n"] == 4 and len(set(o["figs_second"]["srcs"])) == 4,
         "★ 第二轮新名字插在中间 → 只补缺的那张、不重复",
         json.dumps(o["figs_second"], ensure_ascii=False))
    c.ok(o["figs_second"]["srcs"] == ["/ai/fig?name=figA", "/ai/fig?name=figB",
                                      "/ai/fig?name=figC", "/ai/fig?name=figD"],
         "★ 已在的图原样不动，新补的按服务器顺序追加在尾部", str(o["figs_second"]["srcs"]))
    c.ok(o["secs_done_step"] == "2.0 秒", "★ 跑完那一步显示真实耗时", str(o["secs_done_step"]))
    c.ok(o["secs_running_step"] == "已 3 秒", "★ 正在跑那一步显示已等多久", str(o["secs_running_step"]))
    c.ok(o["spent_running"] == "总用时 5.0 秒", "★ 总用时跟着服务端的 elapsed_s 走",
         str(o["spent_running"]))
    c.ok(o["spent_done"] == "总用时 33.2 秒", "★ 跑完后停住不再涨（数字来自服务端）",
         str(o["spent_done"]))
    # ⑬ 取消按钮：按状态开关 + 取消态进度条染红（Task 9）
    c.ok(o["cancel_running"] is False, "★ running 时取消按钮可点（disabled=false）",
         str(o["cancel_running"]))
    c.ok(o["cancel_done"] is True, "★ 跑完（done）时取消按钮不可点（disabled=true）",
         str(o["cancel_done"]))
    c.ok(o["cancel_state"]["disabled"] is True and "cancel" in o["cancel_state"]["bar"],
         "★ cancelled：按钮不可点 + 进度条带上取消态类名（.pbar.cancel）",
         str(o["cancel_state"]))
    c.ok(o["cancel_state"]["now"].startswith("已取消"),
         "★ cancelled：ainow 文案是「已取消…」", o["cancel_state"]["now"])
    # ⑭ 进度条模块内蠕动（假时钟）：同一步内随时间递增、永不越过下一步边界
    cr = o["creep"]
    c.ok(cr["p1"] > cr["p0"] and cr["p1"] <= cr["bound"],
         "★ 同一步内进度条随时间蠕动、又永不越过下一步边界"
         "（大模型撰写那 30~60 秒不再一动不动）", str(cr))
    c.ok(cr["done"] == 100 and cr["cancelled"] == 0,
         "★ done 恰好 100%；取消态不再往前爬", str(cr))
    # ㉖「正在写」：整块替换 / 空则给真实状态 / 别的步与收尾都收起来
    c.ok(o["live_1"]["text"].endswith("第一句判断正文") and not o["live_1"]["hidden"],
         "★ 有正文 → 显示出来", str(o["live_1"]))
    c.ok(o["live_2"]["text"].endswith("第二句")
         and "第一句判断正文" not in o["live_2"]["text"],
         "★ 第二次的正文是**替换**（不留上一段的尾巴）", str(o["live_2"]))
    c.ok(o["live_ai_waiting"]["text"] == "大模型正在撰写…" and not o["live_ai_waiting"]["hidden"],
         "★ 没正文可显示、但正卡在大模型那一步 → 给一句**真实状态**", str(o["live_ai_waiting"]))
    c.ok(o["live_other_step"]["hidden"] is True and o["live_other_step"]["text"] == "",
         "★ 不在大模型那一步且没正文 → 收起", str(o["live_other_step"]))
    c.ok(o["live_done"]["hidden"] is True,
         "★ 跑完就收起来（哪怕服务端还残留着最后一小段正文）", str(o["live_done"]))
    return c.report()


def test_cancel_logic() -> int:
    """取消的**逻辑**（不真杀进程）：用注入的 _pid/_verify/_kill 测。

    ★ 关键是先把"真的有任务在跑"造出来（状态文件写 running + pid=本进程，确实存活）——
      否则下面几条会因为函数在第一步（"没有任务"）就 return 而**恒真**，等于没测。
    """
    c = Checker()
    print(BAR); print("⑱ 取消：核对后才杀 / 拒杀 pid<=1 / 没任务就拒"); print(BAR)
    c.ok(hasattr(console, "report_cancel"), "console 有 report_cancel()")
    if not hasattr(console, "report_cancel"):
        return c.report()
    _clear_report_state()
    ok, msg = console.report_cancel(DATA, SHARE)
    c.ok(not ok and "没有" in msg, "没有任务在跑时明确拒绝", msg)
    calls = []
    _write_running_state(os.getpid())     # 造 running；pid 是本进程 → 确实活着
    try:
        # ① 核对不过 → 不杀
        ok2, _m2 = console.report_cancel(DATA, SHARE, _pid=999999,
                                         _verify=lambda p: False,
                                         _kill=lambda p: calls.append(p))
        c.ok(not ok2 and calls == [], "★ 核对不过就不杀（calls 为空）", str(calls))
        # ② pid 0/1/负 → 一律拒
        for bad in (0, 1, -5):
            calls.clear()
            # ★ 每轮把状态重置干净：否则某一轮（坏版本里）泄漏出的 CANCEL_MARK 会把状态
            #   变成 cancelled，后续几轮就"因为别的理由"返回 —— 侥幸保持绿色、没真被评估。
            _clear_report_state()
            _write_running_state(os.getpid())
            okx, _mx = console.report_cancel(DATA, SHARE, _pid=bad,
                                             _verify=lambda p: True,
                                             _kill=lambda p: calls.append(p))
            c.ok(not okx and calls == [], f"★ pid={bad} 拒绝（不误杀 init/进程组）")
        # ③ 核对通过 → 杀的**正是**状态里那个 pid
        calls.clear()
        _write_running_state(os.getpid())     # 前两次没真杀；状态还在 running
        ok3, _m3 = console.report_cancel(DATA, SHARE, _verify=lambda p: True,
                                         _kill=lambda p: calls.append(p))
        c.ok(ok3 and calls == [os.getpid()],
             "★ 核对通过 → 杀的正是状态文件里那个 pid", str(calls))
        # ④ 取消后状态必须是 cancelled（不是 failed、更不是卡在 running）。
        #    report_cancel 自己写了 [DONE] rc=143 —— 若 CANCEL_MARK 判定晚于它就会变 failed。
        st = console.report_state(DATA)
        c.ok(st.get("state") == "cancelled",
             "★ 取消后状态 = cancelled（不是 failed / running）", str(st.get("state")))
        log = console.report_paths(DATA)[0].read_text(encoding="utf-8")
        c.ok(console.CANCEL_MARK in log and "[DONE] rc=143" in log,
             "★ 收尾标记与 [DONE] rc=143 都写进了日志", log[-60:])
        # ⑤ CANCEL_MARK 必须**先于** [DONE] rc= 判定：两者同时在一份日志里也要判 cancelled
        #    （这正是"进程被杀瞬间又写了 DONE"的现场）。
        console.report_paths(DATA)[0].write_text(
            "起来了\n[CANCELLED] 已取消\n[DONE] rc=143\n", encoding="utf-8")
        _write_running_state(os.getpid())
        c.ok(console.report_state(DATA).get("state") == "cancelled",
             "★ 同一份日志里 CANCEL_MARK 优先于 [DONE] rc=143（判 cancelled 不判 failed）")
        # ⑥ pid 脏值：不许打崩接口（HTTP 500）、更不许误杀 —— 一律明确拒绝
        calls.clear()
        _clear_report_state(); _write_running_state(os.getpid())
        okd, md = console.report_cancel(DATA, SHARE, _pid="abc",
                                        _verify=lambda p: True,
                                        _kill=lambda p: calls.append(p))
        c.ok(not okd and calls == [], "★ 注入 pid='abc' → 明确拒绝、不杀", md)
        for _dirty in ("abc", 10 ** 30):        # 状态文件里 pid 本身是脏值
            calls.clear()
            _lp2, _sp2 = console.report_paths(DATA)
            _lp2.parent.mkdir(parents=True, exist_ok=True)
            _lp2.write_text("起来了\n", encoding="utf-8")     # 无收尾标记
            _sp2.write_text(json.dumps({"state": "running", "pid": _dirty}),
                            encoding="utf-8")
            try:
                okd2, md2 = console.report_cancel(DATA, SHARE,
                                                  _kill=lambda p: calls.append(p))
            except Exception as exc:            # HTTP 500 会在这里以异常露出来
                okd2, md2 = True, f"RAISED {type(exc).__name__}: {exc}"
            c.ok(not okd2 and calls == [],
                 f"★ 状态文件 pid={_dirty!r} → 不杀、不打崩（不是 500）", md2)
    finally:
        _clear_report_state()
    return c.report()


def test_pid_is_report_task() -> int:
    """⑳ 身份核对：只认「有一个参数**恰好**指向本次入口脚本」+「它是自己的进程组组长」。

    ⚠ 本机没有 /proc（Windows）→ 真实的 _pid_is_report_task 永远返回 False，本地就只会
      测到"核对不过"那一支。所以这里**注入一个假的 /proc**（_proc=）与"是不是组组长"
      （_pgid=），把这条真正承重的身份核对逻辑在本机也**真跑起来**。
    """
    c = Checker()
    print(BAR); print("⑳ 身份核对：只认「恰好指向入口脚本」的那一个 pid"); print(BAR)
    fake = TMP / "console_proc"
    shutil.rmtree(fake, ignore_errors=True)
    share = SHARE.resolve()
    script = str(share / "换通道出报告.sh")     # 与实现同一种拼法，保证逐字符相等
    d = fake / "424242"
    IsLeader = lambda p: p                       # 模拟"该 pid 是自己的进程组组长"

    def _write(argv):
        d.mkdir(parents=True, exist_ok=True)
        (d / "cmdline").write_bytes(b"\x00".join(a.encode() for a in argv) + b"\x00")

    try:
        _write(["bash", "-c", "…", "run", script, "10-1"])       # 真任务的样子
        c.ok(console._pid_is_report_task(424242, share, _proc=str(fake), _pgid=IsLeader),
             "★ 参数里恰好是本次入口脚本 + 是自己进程组组长 → 认")
        # ① 参数里没有"恰好等于入口脚本"的那一项 → 拒（哪怕整条命令行提到了这个文件名）
        for argv, why in ((["grep", "换通道出报告.sh"], "只提到文件名（grep）"),
                          (["cat", "换通道出报告.sh"], "只提到文件名（cat）"),
                          (["bash", "-c", script + ".bak"], "指向的是别的文件（.bak）")):
            _write(argv)
            c.ok(not console._pid_is_report_task(424242, share, _proc=str(fake), _pgid=IsLeader),
                 f"★ 拒绝：{why}")
        # ② 参数恰好命中，但**不是自己的进程组组长**（如 vim 打开这个脚本）→ 拒
        #    （否则 killpg 会打到别人的进程组）
        _write(["vim", script])
        c.ok(not console._pid_is_report_task(424242, share, _proc=str(fake),
                                             _pgid=lambda p: p + 1),
             "★ argv 恰好命中但不是自己进程组组长 → 拒")
        c.ok(not console._pid_is_report_task(424242, share, _proc="_no_such_proc",
                                             _pgid=IsLeader), "读不到 /proc → 否")
        c.ok(not console._pid_is_report_task(1, share, _proc=str(fake), _pgid=IsLeader),
             "pid<=1 → 否")
        c.ok(not console._pid_is_report_task(424242, share, _proc=str(fake)),
             "默认走真实 getpgid；假 pid 没有进程组 → 否（真实 pgid 不可伪造）")
    finally:
        shutil.rmtree(fake, ignore_errors=True)
    return c.report()


def test_cancel_e2e() -> int:
    """端到端：起一个**撑得住**的假任务，取消它。真杀信号只在 Linux 上发。

    ★ 真实取消走 /proc 核对 + killpg：没有 /proc 的平台（Windows/开发机）会**安全地
      拒绝**取消 —— 那正是设计（宁可拒绝也不误杀），不是 bug，所以本组优雅跳过。
    ★ 本组里跑的**全是夹具的假入口脚本**：一次不 ssh、不调模型、不碰真机。
    """
    c = Checker()
    print(BAR); print("⑲ 取消：端到端（跑假脚本，中途取消）"); print(BAR)
    if not hasattr(os, "killpg") or not Path("/proc").exists():
        # ★ 没有 /proc（Windows/开发机）→ 真实取消会被**安全地拒绝**（设计要求）。
        #   跳过"真杀"这条；但**路由接线**（POST /ai/cancel 在不在、没任务时是否明确拒绝）
        #   仍可跨平台验一次 —— 那是可以在本机证明的一部分。
        _clear_report_state()
        port = free_port(); base = f"http://127.0.0.1:{port}"
        proc = start_server(port)
        try:
            if not wait_up(base):
                c.ok(False, "服务起不来"); return c.report()
            code, js = post(base + "/ai/cancel")
            d = _json_of(js) or {}
            c.ok(code == 200 and d.get("ok") is False and "没有" in (d.get("msg") or ""),
                 "★ 没任务时走 HTTP /ai/cancel 明确拒绝（路由接线在）", js)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        print("  SKIP  本机没有 /proc 或不支持 killpg（真实取消需要 Linux）—— "
              "取消逻辑已由 ⑱ 的注入钩子覆盖；真实链路由盒子上的 Task 12 跑。")
        return c.report()
    add_fake_entry(delay=20)                     # 20 秒分段 sleep，够我们中途取消
    _clear_report_state()
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    pid1 = 0
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        # ---- ① 注入钩子观察"到底杀了谁"（在**真有任务在跑**的状态下）----
        _c, js = post(base + "/ai/run?ds_a=neware_bts_188:27-188-10-1:247&ds_b=neware_bts_188:27-188-10-2:244&ds_c=neware_bts_188:27-188-10-3:265&ds_d=neware_bts_188:27-188-10-4:266&confirm_unfinished=1")
        c.ok(_json_of(js) is not None and _json_of(js).get("ok") is True, "假任务起来了", js)
        for _ in range(80):                      # 等它真的开始（哨兵出现 = 脚本已执行）
            if SENTINEL.exists():
                break
            time.sleep(0.25)
        c.ok(SENTINEL.exists(), "★ 假脚本确实开始执行了（否则取消无从谈起）")
        st = _json_of(get(base + "/report/status")[1]) or {}
        pid1 = int(st.get("pid") or 0)
        c.ok(st.get("state") == "running", "★ 此刻状态是 running", str(st.get("state")))
        c.ok(pid1 > 1, "★ 状态里有真实 pid（取消要核对它）", str(pid1))
        rec = []
        ok1, _m1 = console.report_cancel(DATA, SHARE, _verify=lambda p: True,
                                         _kill=lambda p: rec.append(p))
        c.ok(ok1 and rec == [pid1],
             "★ 核对通过 → 杀的正是那个真实 pid（注入 _kill 只记录、不发信号）", str(rec))
        c.ok(console.report_state(DATA).get("state") == "cancelled",
             "★ 收尾标记写好 → 真任务的状态立刻是 cancelled（不卡 running）")
        # 注入那一路没真发信号，任务还在跑 —— 按它的 pid 收掉，别留孤儿
        _killpg_quiet(pid1, signal.SIGKILL)
        for _ in range(30):
            try:
                os.killpg(pid1, 0)
            except OSError:
                break
            time.sleep(0.1)
        # ---- ② 真走 HTTP /ai/cancel：真实 _verify（读 /proc）+ 真实 _kill（killpg）----
        add_fake_entry(delay=20)
        _c2, js2 = post(base + "/ai/run?ds_a=neware_bts_188:27-188-10-1:247&ds_b=neware_bts_188:27-188-10-2:244&ds_c=neware_bts_188:27-188-10-3:265&ds_d=neware_bts_188:27-188-10-4:266&confirm_unfinished=1")
        c.ok(_json_of(js2) is not None and _json_of(js2).get("ok") is True,
             "第二个假任务起来了（前一个已被收掉）", js2)
        for _ in range(80):
            if SENTINEL.exists():
                break
            time.sleep(0.25)
        st2 = _json_of(get(base + "/report/status")[1]) or {}
        c.ok(st2.get("state") == "running", "★ 第二个任务此刻 running", str(st2.get("state")))
        code, js3 = post(base + "/ai/cancel")
        d3 = _json_of(js3) or {}
        c.ok(d3.get("ok") is True, "★ 取消成功（HTTP 真链路）", js3)
        st3 = _json_of(get(base + "/report/status")[1]) or {}
        c.ok(st3.get("state") == "cancelled",
             "★ 状态变成 cancelled（不是 failed、更不是卡在 running）", str(st3.get("state")))
    finally:
        # 兜底：把**夹具起的任务**按 pid 收干净（只对夹具的 pid，绝不对不相干进程）
        if pid1 > 1:
            _killpg_quiet(pid1, signal.SIGKILL)
        try:
            _st = _json_of(get(base + "/report/status")[1]) or {}
        except Exception:
            _st = {}
        _p2 = int(_st.get("pid") or 0)
        if _p2 > 1 and _p2 != int(os.getpid()):
            _killpg_quiet(_p2, signal.SIGKILL)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_data_and_reports() -> int:
    """数据页套新外壳（旧的「生成报告」卡片已移除）+ 新增报告页 /reports。

    ★ 只读：本组只 GET 页面，不 POST、不起任务。
    ★ 数据页的内容（只读声明、状态卡、数据集、live、刷新）**原样保留**；
      被拿掉的只有那张四下拉 + 黑底日志面板的报告卡片。
    """
    c = Checker()
    # 本组跑在最后；先重造一次夹具，保证"已有一份报告产物"这条前提一定成立
    # （前面的取消用例会往共享目录里写假入口脚本，别让顺序把这条测成偶发）。
    make_fake_share()
    # ★ 再造一份**正式数据集**产物（两通道 + 后缀）—— 这正是 _report_link 要支持的两段情形，
    #   也是旧版会 404 的那条（只在 4 段时才拼参数）。
    #   ★ 并故意把**进行中那份**（四通道）改得比正式数据集那份**更新**：这样"只按 mtime
    #     退最新一份"的实现会打开错的那份 —— 必须靠精确名匹配才拿得到正式数据集那份。
    formal_dir = SHARE / "报告任务-正式数据集"
    formal_dir.mkdir(parents=True, exist_ok=True)
    formal = formal_dir / "SOH分析报告_10-1_vs_10-2-正式数据集.html"
    formal.write_text("<!doctype html><html><body><h1>正式数据集报告标记</h1></body></html>",
                      encoding="utf-8")
    _newer = time.time() + 20
    os.utime(SHARE / "报告任务" / "SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html",
             (_newer, _newer))
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        print(BAR); print("㉑ 数据页套壳 / 报告页"); print(BAR)
        code, home = get(base + "/neware/data")
        c.ok(code == 200, "数据页 200", str(code))
        c.ok(ui_ai.BRAND in home, "★ 数据页用了新外壳（新品牌名）")
        c.ok("只读界面" in home and "不会对测试机发任何命令" in home,
             "★ 数据页仍明确写着「只读、不操作测试机」")
        c.ok("同步最新数据" in home, "数据页仍能同步最新数据（原「刷新共享数据」）")
        c.ok("27-188-10-1" in home and "D:测试数据黄坤1" in home, "数据集仍然列出来")
        body = home.split("<body", 1)[-1]
        c.ok("#0f1720" not in body, "★ 数据页不再有黑底日志面板")
        c.ok("id='rlog'" not in body and "开始分析" not in body,
             "旧卡片元素与按钮已不存在（职责交给顶级生成报告入口）")
        # ★ v2 外壳：统一令牌 + app.css；不再有旧 shell 的 #0b2d45 深色块。
        c.ok("--brand:" in home and "--ink:" in home,
             "★ 数据页用 v2 设计令牌（品牌色/墨色只有一处出处）")
        c.ok('href="/assets/ui/app.css' in home, "★ 数据页加载统一 app.css")
        c.ok('class="ui-topbar"' in body and 'class="ui-rail"' in body,
             "★ 数据页套 v2 外壳（顶栏 + 统一侧栏）")
        code2, rep = get(base + "/reports")
        c.ok(code2 == 200, "报告页 200", str(code2))
        c.ok("SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html" in rep, "★ 报告页列出了已有产物")
        c.ok("SOH分析报告_10-1_vs_10-2-正式数据集.html" in rep,
             "★ 报告页也列出了正式数据集那份（两个目录都列）")
        c.ok("/report/file?" in rep, "报告页给「打开 / 下载」入口")
        # ★ 报告页自己的标题（精确串，不用 "报告页 or 历史报告" 那种弱断言）。
        c.ok("<h1>报告</h1>" in rep.split("<body", 1)[-1],
             "报告页有自己的标题（<h1>报告</h1>，v2 报告库）")
        # ★ 正式数据集那份的「打开」链接必须是**两参数**（a/b）—— 旧版只在 4 段时拼参数，
        #   这条会退回裸链 /report/file（无 a/b → 404）。
        #   这里**取页面真正渲染出来的那个 href**（而不是自己拼一个），再按它去取 ——
        #   只有这样"链接错了"才会真的红（自己拼 URL 会把错误掩过去）。
        _frow = next((r for r in rep.split("<tr>") if "正式数据集.html" in r), "")
        _fm = re.search(
            r"<a\b[^>]*href=['\"](/report/file[^'\"]*)['\"][^>]*>\s*(?:▶\s*)?打开\s*</a>",
            _frow)
        _flink = (_fm.group(1).replace("&amp;", "&")) if _fm else ""
        c.ok(_flink == "/report/file?a=10-1&b=10-2",
             "★ 正式数据集那份的链接是两参数（a/b），且 & 已转义成 &amp;", repr(_flink))
        codeF, _hF, bodyF = get_full(base + _flink) if _flink else (0, {}, "")
        c.ok(codeF == 200 and "正式数据集报告标记" in bodyF,
             "★ 按页面给的链接去取 → 200 且是那份内容", str(codeF))
        # get_full 返回 (状态码, 响应头, 正文) —— 第二个是 headers，别按正文解包。
        code3, _h, body3 = get_full(base + "/report/file?a=10-1&b=10-2&c=10-3&d=10-4")
        c.ok(code3 == 200 and "报告内容标记" in body3, "★ 打开报告的链路仍然通")
        # ★ 口径一致：report_status 认"有报告" ⟺ _serve_report 发得出来（同一个 find_report）。
        state_p = console.report_paths(DATA.resolve())[1]
        state_p.parent.mkdir(parents=True, exist_ok=True)
        state_p.write_text(json.dumps(
            {"state": "done", "pid": 0, "ch_a": "10-1", "ch_b": "10-2",
             "started_at": "2026-01-01T00:00:00"}, ensure_ascii=False), encoding="utf-8")
        st = _json_of(get(base + "/report/status")[1]) or {}
        c.ok(st.get("report") is True,
             "★ report_status 认『有报告』（与 _serve_report 同一套 find_report）",
             str(st.get("report")))
        state_p.unlink(missing_ok=True)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return c.report()


def test_report_link() -> int:
    """_report_link 的单元测试（纯函数，不起服务）。

    ★ 核心：**两通道**的产物也要拼参数 —— 正式数据集那份就是两通道的
      （旧版只在 4 段时才拼，于是那一行的"打开"是死链）。
    """
    c = Checker()
    print(BAR); print("㉒ 报告链接还原（_report_link）"); print(BAR)
    L = ui_ai._report_link
    c.ok(L("SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html")
         == "/report/file?a=10-1&amp;b=10-2&amp;c=10-3&amp;d=10-4",
         "四通道 → 四个参数（&amp; 分隔）",
         L("SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html"))
    c.ok(L("SOH分析报告_10-1_vs_10-2.html") == "/report/file?a=10-1&amp;b=10-2",
         "★ 两通道 → 两个参数（正式数据集那份通常是两通道的）",
         L("SOH分析报告_10-1_vs_10-2.html"))
    c.ok(L("SOH分析报告_10-1_vs_10-2-正式数据集.html") == "/report/file?a=10-1&amp;b=10-2",
         "★ 两通道 + -正式数据集 后缀 → 后缀被剥掉、仍是两个参数",
         L("SOH分析报告_10-1_vs_10-2-正式数据集.html"))
    c.ok(L("SOH分析报告_10-1.html") == "/report/file",
         "解析不出（只有 1 段）→ 退回裸链（服务端兜底）", L("SOH分析报告_10-1.html"))
    c.ok(L("乱七八糟.html") == "/report/file", "完全不是报告名 → 裸链", L("乱七八糟.html"))
    return c.report()


def test_report_status_failed() -> int:
    """★ H1：任务失败（rc≠0）时 report 必须是假 —— 不许把共享目录里**同名旧报告**
    当成这次的产物、亮出"打开报告"（点开是上一轮那份，演示时会被当成刚生成的）。

    ★ 真起服务：造"失败 + 共享目录里已有一份同名旧报告"这个组合。
    """
    c = Checker()
    print(BAR); print("㉔ 失败任务不许亮「打开报告」"); print(BAR)
    make_fake_share()                         # 保证共享目录里有一份同名旧报告
    _clear_report_state()
    log_p, state_p = console.report_paths(DATA.resolve())
    log_p.parent.mkdir(parents=True, exist_ok=True)
    # state=running + 日志尾 [DONE] rc=1 → report_state 判 failed（不看 pid；
    # 这里给一个**活着**且与本任务无关的 pid，模拟真实"进程还在但已报错收尾"）。
    state_p.write_text(json.dumps(
        {"state": "running", "pid": os.getpid(), "ch_a": "10-1", "ch_b": "10-2",
         "ch_c": "10-3", "ch_d": "10-4", "started_at": "2026-01-01T00:00:00"},
        ensure_ascii=False), encoding="utf-8")
    log_p.write_text("[DONE] rc=1\n", encoding="utf-8")
    port = free_port(); base = f"http://127.0.0.1:{port}"
    proc = start_server(port)
    try:
        if not wait_up(base):
            c.ok(False, "服务起不来"); return c.report()
        st = _json_of(get(base + "/report/status")[1]) or {}
        c.ok(st.get("state") == "failed", "★ rc=1 → state=failed", str(st.get("state")))
        c.ok(not st.get("report"),
             "★ failed 时 report 为假（不拿共享目录里的同名旧报告冒充这次的产物）",
             str(st.get("report")))
        # 反证：同一份共享目录里**确有**同名旧报告 —— 上一条才不是"目录本来就空"的假绿。
        c.ok(console.find_report(SHARE.resolve(), "10-1", "10-2", "10-3", "10-4") is not None,
             "★ 反证：共享目录里确有同名旧报告（上一条才不是空目录的假绿）")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    _clear_report_state()
    return c.report()


def test_reports_count() -> int:
    """★ H5：「共 N 份」的 N 必须是**总数** —— 先切片再计数会把 12 份说成"共 10 份"。"""
    c = Checker()
    print(BAR); print("㉕ 报告页「共 N 份」报真数"); print(BAR)
    tmp = TMP / "console_reports"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "报告任务").mkdir(parents=True)
    for i in range(12):
        (tmp / "报告任务" / f"SOH分析报告_10-1_vs_10-{i + 1}.html").write_text(
            "<html><body>x</body></html>", encoding="utf-8")
    html = ui_ai.render_reports(tmp, tmp).decode("utf-8")
    c.ok("共 12 份" in html, "★ 12 份就写「共 12 份」（不是列表条数 10）")
    c.ok("只列出最近 10 份" in html, "★ 文案说清只列出最近 10 份")
    c.ok(html.count("<tr><td>SOH分析报告") == 10, "★ 列表真的只有 10 条",
         str(html.count("<tr><td>SOH分析报告")))
    for p in list((tmp / "报告任务").glob("*.html"))[3:]:     # 只留 3 份 → 总数 ≤ 10
        p.unlink()
    html3 = ui_ai.render_reports(tmp, tmp).decode("utf-8")
    c.ok("共 3 份（最近的排在前面）" in html3,
         "★ ≤10 份时只说「共 N 份（最近的排在前面）」")
    c.ok("只列出最近" not in html3, "★ ≤10 份时不出现「只列出最近 10 份」")
    shutil.rmtree(tmp, ignore_errors=True)
    return c.report()


def test_data_contract() -> int:
    """㊵ canonical 列 / dataset_id / 版本：契约唯一真相在 data_contract。

    ★ 这条测试是**契约钉子**：以后改列名、改 ID 格式、改版本口径，先在这里红。
    """
    c = Checker()
    print(BAR); print("㊵ 数据契约与 dataset_id 规则"); print(BAR)
    import data_contract as DC

    expected_columns = (
        "seq", "step", "cycle", "kind", "t_step_ms", "t_abs",
        "voltage_v", "current_a", "capacity_ah", "energy_wh", "dcir_mohm",
    )
    c.ok(tuple(DC.CANONICAL_COLUMNS) == expected_columns,
         "★ canonical 11 列齐全且顺序固定", str(DC.CANONICAL_COLUMNS))

    expected_map = {
        "seqid": "seq", "stepid": "step", "cycleid": "cycle",
        "steptype": "kind", "testtime": "t_step_ms", "atime": "t_abs",
        "volt": "voltage_v", "curr": "current_a", "cap": "capacity_ah",
        "eng": "energy_wh", "dcir": "dcir_mohm",
    }
    c.ok(DC.VENDOR_TO_CANONICAL == expected_map,
         "★ 厂商列 → canonical 映射逐项正确", str(DC.VENDOR_TO_CANONICAL))
    c.ok(set(DC.VENDOR_TO_CANONICAL.values()) == set(expected_columns),
         "★ 映射值恰好覆盖 11 个 canonical 列（没有漏/多）")

    ignored = {"startseqid", "endseqid", "stepindex", "startvolt",
               "endvolt", "startcurr", "endcurr", "dbc"}
    c.ok(set(DC.IGNORED_VENDOR_COLUMNS) == ignored,
         "★ 忽略列集合完整（含 dbc）", str(sorted(DC.IGNORED_VENDOR_COLUMNS)))
    c.ok(all(str(v).strip() for v in DC.IGNORED_VENDOR_COLUMNS.values()),
         "★ 每个忽略列都写明了用途（不留空说明）")

    # 静态扫描 probe.py：它读进去的厂商列必须都被契约覆盖。
    probe_src = (APP_DIR / "probe.py").read_text(encoding="utf-8")
    used = set(re.findall(r'''row\.get\(\s*["']([A-Za-z0-9_]+)["']''', probe_src))
    covered = set(DC.VENDOR_TO_CANONICAL) | set(DC.IGNORED_VENDOR_COLUMNS)
    c.ok(bool(used) and used <= covered,
         "★ probe.py 里 row.get 的字面量都被映射表 ∪ 忽略集覆盖",
         f"未覆盖={sorted(used - covered)}")

    # ID：round-trip + 跨设备同 testid 不撞号。
    for instrument, channel, testid in (
            ("neware_bts_188", "27-188-10-1", "247"),
            ("neware_bts_214", "27-214-1-1", "247")):
        did = DC.make_dataset_id(instrument, channel, testid)
        c.ok(did == f"{instrument}:{channel}:{testid}",
             f"★ make_dataset_id 拼出 {instrument} 的 ID", did)
        c.ok(DC.is_valid_dataset_id(did),
             f"★ {instrument} 的 ID 通过校验", did)
        c.ok(DC.parse_dataset_id(did) == {"instrument_id": instrument,
                                          "channel": channel, "testid": testid},
             f"★ {instrument} 的 ID round-trip", str(DC.parse_dataset_id(did)))
    c.ok(DC.make_dataset_id("neware_bts_188", "27-188-10-1", 247)
         == "neware_bts_188:27-188-10-1:247",
         "★ testid 传数字也会变成字符串（不出现 247.0）")

    rec_188 = {"channel": "27-188-10-1", "testid": "247",
               "devtype": 27, "devid": 188}
    rec_214 = {"channel": "27-214-1-1", "testid": "247",
               "devtype": 27, "devid": 214}
    id_188 = DC.dataset_id_for_record(rec_188)
    id_214 = DC.dataset_id_for_record(rec_214)
    c.ok(id_188 == "neware_bts_188:27-188-10-1:247",
         "★ manifest 记录 → 188 的 dataset_id", id_188)
    c.ok(id_214 == "neware_bts_214:27-214-1-1:247",
         "★ manifest 记录 → 214 的 dataset_id", id_214)
    c.ok(id_188 != id_214,
         "★★ 跨设备同 testid=247 的两个 ID 不相等（不许撞号）", f"{id_188} / {id_214}")

    # 缺 instrument / 多冒号 / 非法字符 / 空段：全部拒绝。
    bad_ids = [
        "", ":27-188-10-1:247", "neware_bts_188::247",
        "neware_bts_188:27-188-10-1:",
        "neware_bts_188:27-188-10-1:247:extra",
        "neware_bts_188:27-188-10-1:24a",
        "neware bts:27-188-10-1:247",
        "neware_bts_188:27/188/10/1:247",
        "neware_bts_188:10-1:247",       # 新威必须是完整四段通道
    ]
    for bad in bad_ids:
        c.ok(DC.parse_dataset_id(bad) is None and not DC.is_valid_dataset_id(bad),
             f"★ 非法 ID 一律拒绝：{bad!r}", repr(DC.parse_dataset_id(bad)))
    c.ok(DC.parse_dataset_id(None) is None and not DC.is_valid_dataset_id(None),
         "★ 非字符串 ID 一律拒绝")
    c.ok(DC.is_valid_dataset_id("donghua_dcq:10-1:247"),
         "★ 非新威通道允许短名（四段校验只对新威加严）")

    # instrument 归属：188 按 channels → 214 按 (devtype,devid) → 回退 devid。
    c.ok(DC.instrument_for_channel("27-188-10-1") == "neware_bts_188",
         "★ 188 的通道按 devices[].channels 精确匹配",
         DC.instrument_for_channel("27-188-10-1"))
    c.ok(DC.instrument_for_channel("27-214-1-1", devtype=27, devid=214)
         == "neware_bts_214",
         "★ 214 按 (devtype, devid) 匹配",
         DC.instrument_for_channel("27-214-1-1", devtype=27, devid=214))
    c.ok(DC.instrument_for_channel("27-188-99-9", devid=188) == "neware_bts_188",
         "★ 未知通道按 devid 回退 neware_bts_<devid>")
    c.ok(DC.instrument_for_channel("27-188-99-9") == "",
         "★ 没有 devid 时不瞎猜（返回空串）")
    c.ok(DC.instrument_for_channel(
        "c-1", devices=[{"instrument_id": "fake_1", "channels": ["c-1"]}])
        == "fake_1",
        "★ devices 可注入（测试不依赖真实配置文件）")

    # 版本：collected_at 优先，没有就 step_count。
    c.ok(DC.dataset_version({"collected_at": "2026-09-25T13:52:55",
                             "step_count": 99}) == "2026-09-25T13:52:55",
         "★ 有 collected_at 时版本用它")
    c.ok(DC.dataset_version({"step_count": 99}) == "99",
         "★ 没有 collected_at 时版本用 step_count")
    c.ok(DC.dataset_version({"collected_at": "", "step_count": 0}) == "0",
         "★ step_count=0 也是有效版本（不被当成空）")
    c.ok(DC.dataset_version({}) == "", "★ 两个都没有时返回空串")

    # 镜像文档：列名与三条语义都要在（代码常量仍是唯一真相）。
    # ★ 盒子部署不传 docs/ —— 文档不在就 SKIP（本地开发仍严格断言）。
    doc_path = (ROOT / "docs" / "superpowers" / "plans"
                / "2026-12-08-Agent数据契约-v1.md")
    if doc_path.exists():
        doc = doc_path.read_text(encoding="utf-8")
        c.ok(True, "★ 契约镜像文档存在", str(doc_path))
        c.ok(all(col in doc for col in DC.CANONICAL_COLUMNS),
             "★ 文档包含 11 个 canonical 列名")
        c.ok("A / Ah / Wh" in doc and "×1000" in doc and "mΩ" in doc,
             "★ 文档写明原始单位与展示层 ×1000")
        c.ok("group_cycles" in doc and "cycleid" in doc and "t_step_ms" in doc,
             "★ 文档写明圈号与工步时间口径")
        c.ok("放电容量" in doc and "finished=False" in doc
             and "第 4 圈" in doc and "null" in doc,
             "★ 文档写明可用圈 / 剔除末圈 / 基准第 4 圈")
        c.ok("唯一真相" in doc and "data_contract.py" in doc,
             "★ 文档声明代码常量是唯一真相")
    else:
        print("  SKIP  契约镜像文档不在（部署环境不传 docs/）—— 本地开发需保留它")
    return c.report()


def _cycle_steps(cycles: int, *, start: float = 0.0010,
                 step: float = 0.00002) -> str:
    """造一份先放后充的工步层（与 Na‖HC 半电池同向）—— 测试逐圈工具用。"""
    lines = ["startseqid,endseqid,stepindex,stepid,cycleid,steptype,steptime,"
             "endatime,startvolt,endvolt,startcurr,endcurr,cap,eng,dcir,dbc"]
    for i in range(1, cycles + 1):
        dis = start - step * (i - 1)
        chg = dis * 1.01
        n = i * 2
        lines.append(f"{n},{n},{n},1,{i},dc,1000,2026-01-01 00:00:00,"
                     f"1,0,0,0,{dis!r},{dis * 2!r},{1000 + i},[]")
        lines.append(f"{n + 1},{n + 1},{n + 1},2,{i},cc,1000,2026-01-01 00:01:00,"
                     f"0,1,0,0,{chg!r},{chg * 2!r},0,[]")
    return "\n".join(lines) + "\n"


def _write_cycle_root(root: Path, *, cycles: int = 8, step: float = 0.00002,
                      finished: bool = True, steps_text: str | None = None,
                      steps_bytes: bytes | None = None,
                      no_steps: bool = False,
                      testid: str = "900") -> Path:
    """临时桶：channel=27-188-10-1/testid=900（manifest + progress + steps）。"""
    channel = "27-188-10-1"
    d = root / f"channel={channel}" / f"testid={testid}"
    d.mkdir(parents=True, exist_ok=True)
    if not no_steps:
        if steps_bytes is not None:
            (d / "steps.csv").write_bytes(steps_bytes)
        else:
            (d / "steps.csv").write_text(
                steps_text if steps_text is not None else _cycle_steps(cycles, step=step),
                encoding="utf-8")
    (d / "progress.json").write_text(json.dumps({"finished": finished}),
                                     encoding="utf-8")
    rec = {"key": f"{channel}|{testid}", "channel": channel, "testid": testid,
           "devtype": 27, "devid": 188, "subdevid": 10, "chlid": 1,
           "collected_at": "2026-01-01T00:00:00", "upload_complete": finished,
           "step_count": cycles * 2, "dir": f"channel={channel}/testid={testid}"}
    (root / "manifest.jsonl").write_text(json.dumps(rec, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
    return root


def test_cycle_metrics() -> int:
    """㊲ 批 4：soh_preview golden + probe.cycle_series + lab_cycle_metrics。

    ★ golden 的数值在 **2026-12-08** 用当时 HEAD 的 `probe.soh_preview` 跑出来，
      固化成常量：抽 `_usable_cycles` 之后只要输出有**一个字段**变化，这里当场红。
    ★ 266 是仓库里的真夹具；244 另有一份 2026-12-09 从盒子取回的**真实桶**
      （`fixtures/real_244_steps.csv`，576 圈），golden 见下方 real-244 段。
      3 行合成样例仍保留：它走的是「还没到基准第 4 圈」这条分支。
    """
    c = Checker()
    print(BAR); print("㊲ 逐圈指标工具（lab_cycle_metrics / probe.cycle_series）"); print(BAR)
    import figures
    import probe
    import mcp_actions as M
    import agent_prompt as AP

    # ---- golden 2026-12-08：soh_preview 的输出字段与值都不许变 -----------------
    GOLDEN_KEYS = {
        "available", "cycle_count", "cycle_range", "dropped_last_cycle",
        "first_discharge_cap_mah", "last_discharge_cap_mah",
        "retention_baseline_cycle", "retention_note", "capacity_retention_pct",
        "coulomb_efficiency_first_pct", "coulomb_efficiency_last_pct",
        "energy_efficiency_first_pct", "energy_efficiency_last_pct",
        "dcir_first_mohm", "dcir_last_mohm", "dcir_growth_pct", "retention_curve",
    }
    GOLDEN_266 = {
        "available": True, "cycle_count": 78, "cycle_range": [1, 78],
        "dropped_last_cycle": None,
        "first_discharge_cap_mah": 0.610812, "last_discharge_cap_mah": 0.554683,
        "retention_baseline_cycle": 4, "retention_note": None,
        "capacity_retention_pct": 99.53,
        "coulomb_efficiency_first_pct": 88.47,
        "coulomb_efficiency_last_pct": 99.68,
        "energy_efficiency_first_pct": 89.54, "energy_efficiency_last_pct": 79.8,
        "dcir_first_mohm": 816914.414534507,
        "dcir_last_mohm": 44203.3421925785, "dcir_growth_pct": 5.41,
    }
    GOLDEN_266_CURVE3 = [
        {"cycle": 1, "dis_cap": 0.610812, "retention_pct": 109.6},
        {"cycle": 2, "dis_cap": 0.555803, "retention_pct": 99.729},
        {"cycle": 3, "dis_cap": 0.556897, "retention_pct": 99.926},
    ]
    # 244：与 selftest_make_share 里那份 3 行工步样例同一组数（cc / rest / dc）。
    ROWS_244 = [
        {"cycleid": "1", "stepid": "2", "steptype": "cc",
         "cap": "0.0000211", "eng": "0.0000405", "dcir": "1208500"},
        {"cycleid": "1", "stepid": "3", "steptype": "rest",
         "cap": "0", "eng": "0", "dcir": "4374836"},
        {"cycleid": "1", "stepid": "4", "steptype": "dc",
         "cap": "0.0000029", "eng": "0.0000026", "dcir": "2400277"},
    ]
    GOLDEN_244 = {
        "available": True, "cycle_count": 1, "cycle_range": [1, 1],
        "dropped_last_cycle": None,
        "first_discharge_cap_mah": 0.0029, "last_discharge_cap_mah": 0.0029,
        "retention_baseline_cycle": 4,
        "retention_note": "还没跑到第 4 圈（基准圈），暂不计算容量保持率",
        "capacity_retention_pct": None,
        "coulomb_efficiency_first_pct": 727.59,
        "coulomb_efficiency_last_pct": 727.59,
        "energy_efficiency_first_pct": 6.42, "energy_efficiency_last_pct": 6.42,
        "dcir_first_mohm": 2400277.0, "dcir_last_mohm": 2400277.0,
        "dcir_growth_pct": 100.0,
    }

    fixture266 = (TEST_DIR / "fixtures" / "dev_data"
                  / "channel=27-188-10-4" / "testid=266" / "steps.csv")
    rows266 = None
    if fixture266.exists():
        rows266 = figures.load_steps(fixture266)
        soh266 = probe.soh_preview(rows266, finished=True)
        c.ok(set(soh266) == GOLDEN_KEYS,
             "★★ golden 266：soh_preview 的字段集合一个不多一个不少",
             str(sorted(set(soh266) ^ GOLDEN_KEYS)))
        bad = [(k, soh266.get(k), v) for k, v in GOLDEN_266.items()
               if soh266.get(k) != v]
        c.ok(not bad, "★★ golden 266：关键字段逐位不变（golden 2026-12-08）", str(bad))
        c.ok(soh266["retention_curve"][:3] == GOLDEN_266_CURVE3,
             "★★ golden 266：retention_curve 前 3 圈逐位不变",
             str(soh266["retention_curve"][:3]))
        c.ok(len(soh266["retention_curve"]) == 78
             and soh266["retention_curve"][-1]
             == {"cycle": 78, "dis_cap": 0.554683, "retention_pct": 99.528},
             "★ golden 266：曲线长度 78、末点不变", str(soh266["retention_curve"][-1:]))
    else:
        print(f"  SKIP  golden 266：真夹具不在（{fixture266}）")

    soh244 = probe.soh_preview(ROWS_244, finished=True)
    c.ok(set(soh244) == GOLDEN_KEYS,
         "★★ golden 244：soh_preview 的字段集合不变",
         str(sorted(set(soh244) ^ GOLDEN_KEYS)))
    bad = [(k, soh244.get(k), v) for k, v in GOLDEN_244.items()
           if soh244.get(k) != v]
    c.ok(not bad, "★★ golden 244：关键字段逐位不变（golden 2026-12-08）", str(bad))
    c.ok(soh244["retention_curve"] == [{"cycle": 1, "dis_cap": 0.0029,
                                       "retention_pct": None}],
         "★ golden 244：retention_curve 只有 1 圈且保持率为 None",
         str(soh244["retention_curve"]))

    # ---- golden real-244 2026-12-09：盒子真实桶（576 圈） ---------------------
    # 来源：ty1200:~/batterylab/runtime/data/channel=27-188-10-2/testid=244/steps.csv
    # 源文件（CRLF）sha256 前 12 位：071ec567238c；仓库按 .gitattributes 统一为 LF，
    # 提交后的 sha256 前 12 位锚点：b73521cb64c4（重算不一致说明夹具被改过）
    fixture_244_real = TEST_DIR / "fixtures" / "real_244_steps.csv"
    if fixture_244_real.exists():
        raw244 = fixture_244_real.read_bytes()
        fp244 = hashlib.sha256(raw244).hexdigest()
        c.ok(fp244.startswith("b73521cb64c4"),
             "★ real-244 夹具 sha256 指纹锚点（b73521cb64c4…）", fp244)
        rows_244_real = figures.load_steps(fixture_244_real)
        soh_244_real = probe.soh_preview(rows_244_real, finished=True)
        # golden real-244 2026-12-09：当前 HEAD 代码跑出来的实际值，逐位固化。
        GOLDEN_244_REAL = {
            "cycle_count": 576,
            "capacity_retention_pct": 77.5,
            "first_discharge_cap_mah": 0.00287777,
            "last_discharge_cap_mah": 0.000489437,
            "coulomb_efficiency_first_pct": 734.92,
            "coulomb_efficiency_last_pct": 96.77,
            "dcir_first_mohm": 2400277.43569898,
            "dcir_last_mohm": 1874963.69639467,
        }
        bad = [(k, soh_244_real.get(k), v) for k, v in GOLDEN_244_REAL.items()
               if soh_244_real.get(k) != v]
        c.ok(not bad,
             "★★ golden real-244 2026-12-09：576 圈 / 保持率 77.5 / "
             "首末容量·CE·DCIR 逐位不变", str(bad))
        c.ok(soh_244_real["cycle_range"] == [1, 576]
             and soh_244_real["dropped_last_cycle"] is None
             and soh_244_real["retention_baseline_cycle"] == 4,
             "★ real-244：1~576 圈、基准第 4 圈、没剔末圈",
             str({k: soh_244_real[k] for k in
                  ("cycle_range", "dropped_last_cycle", "retention_baseline_cycle")}))
        ser_244_real = probe.cycle_series(rows_244_real, finished=True)
        c.ok(ser_244_real["available"] and ser_244_real["total"] == 576
             and ser_244_real["baseline_cycle"] == 4,
             "★ real-244 cycle_series：576 圈、基准第 4 圈",
             str({k: ser_244_real.get(k)
                  for k in ("available", "total", "baseline_cycle")}))
        c.ok([(p["cycle"], p["dis_cap"], p["retention_pct"])
              for p in soh_244_real["retention_curve"][:3]]
             == [(c_["cycle"], c_["dis_cap_mah"], c_["retention_pct"])
                 for c_ in ser_244_real["cycles"][:3]],
             "★★ real-244：cycle_series 前 3 项（cycle/dis_cap/retention）"
             "与 retention_curve 一致",
             str(ser_244_real["cycles"][:3]))
    else:
        print(f"  SKIP  golden real-244：夹具不在（{fixture_244_real}）")

    # ---- cycle_series 与 retention_curve 同一套口径 ---------------------------
    if rows266 is not None:
        ser = probe.cycle_series(rows266, finished=True)
        curve = soh266["retention_curve"]
        c.ok(ser["available"] and ser["total"] == 78 and ser["baseline_cycle"] == 4
             and ser["dropped_last_cycle"] is None,
             "★ cycle_series：266 共 78 圈、基准第 4 圈、没剔末圈", str(ser)[:100])
        c.ok(len(ser["cycles"]) == len(curve)
             and all(a["cycle"] == b["cycle"]
                     and a["dis_cap_mah"] == b["dis_cap"]
                     and a["retention_pct"] == b["retention_pct"]
                     for a, b in zip(ser["cycles"], curve)),
             "★★ cycle_series 与 retention_curve 的 cycle/dis_cap/retention 逐项一致",
             "")
        c.ok(ser["cycles"][0]["ce_pct"] == soh266["coulomb_efficiency_first_pct"]
             and ser["cycles"][-1]["ce_pct"] == soh266["coulomb_efficiency_last_pct"]
             and ser["cycles"][0]["dcir_mohm"] == soh266["dcir_first_mohm"]
             and ser["cycles"][-1]["dcir_mohm"] == soh266["dcir_last_mohm"],
             "★ cycle_series 的首末 CE/DCIR 与 soh_preview 同源",
             f"{ser['cycles'][0]} / {ser['cycles'][-1]}")
        c.ok(all(set(p) == {"cycle", "dis_cap", "retention_pct"} for p in curve),
             "★★ retention_curve 没有被塞进新字段（仍然只有 cycle/dis_cap/retention_pct）",
             str([set(p) for p in curve[:2]]))
        ser_live = probe.cycle_series(rows266, finished=False)
        c.ok(ser_live["total"] == 77 and ser_live["dropped_last_cycle"] == 78
             and ser_live["cycles"][-1]["cycle"] == 77,
             "★★ finished=False：末圈（第 78 圈）被剔除，dropped_last_cycle=78",
             str({k: ser_live.get(k) for k in ("total", "dropped_last_cycle")}))

    # 244 的 1 圈也走一遍（盒子/干净检出都能跑）
    ser244 = probe.cycle_series(ROWS_244, finished=True)
    c.ok(ser244["available"] and ser244["total"] == 1
         and ser244["cycles"][0]["ce_pct"] == 727.59
         and ser244["cycles"][0]["dcir_mohm"] == 2400277.0
         and ser244["cycles"][0]["retention_pct"] is None,
         "★ cycle_series：244 样例 1 圈，CE/DCIR 有值、保持率 None（未到基准圈）",
         str(ser244["cycles"]))

    # 合成 8 圈：保持率基准前后的方向（>100 / =100 / <100）也要钉住
    syn_rows = []
    for i in range(1, 9):
        dis_cap = 0.0010 - 0.00002 * (i - 1)
        chg_cap = dis_cap * 1.01
        syn_rows += [
            {"cycleid": str(i), "stepid": "1", "steptype": "dc",
             "cap": repr(dis_cap), "eng": repr(dis_cap * 2), "dcir": str(1000 + i)},
            {"cycleid": str(i), "stepid": "2", "steptype": "cc",
             "cap": repr(chg_cap), "eng": repr(chg_cap * 2), "dcir": "0"}]
    syn_soh = probe.soh_preview(syn_rows)
    syn_ser = probe.cycle_series(syn_rows)
    c.ok(all(a["cycle"] == b["cycle"] and a["dis_cap_mah"] == b["dis_cap"]
             and a["retention_pct"] == b["retention_pct"]
             for a, b in zip(syn_ser["cycles"], syn_soh["retention_curve"])),
         "★ 合成 8 圈：cycle_series 与 retention_curve 逐项一致", "")
    c.ok(syn_ser["cycles"][0]["retention_pct"] > 100
         and syn_ser["cycles"][3]["retention_pct"] == 100.0
         and syn_ser["cycles"][-1]["retention_pct"] < 100,
         "★ 基准前 >100、基准圈 =100、基准后 <100（第 4 圈为基准）",
         str([x["retention_pct"] for x in syn_ser["cycles"]]))

    # ---- 工具：350 圈 → 精确 300 行、sampled、强制保留首/4/末 ----------------
    root350 = TMP / "cycle_metrics_350"
    shutil.rmtree(root350, ignore_errors=True)
    _write_cycle_root(root350, cycles=350, step=0.0)
    res350 = M.tool_cycle_metrics(root350, {"dataset_id": "neware_bts_188:27-188-10-1:900"})
    rows350 = (res350.data or {}).get("cycles") or []
    cyc350 = [r["cycle"] for r in rows350]
    c.ok(not res350.is_error and (res350.meta or {}).get("total_cycles") == 350,
         "★ 350 圈：工具正常返回、total_cycles=350", str(res350.meta)[:150])
    c.ok(len(rows350) == 300 and (res350.meta or {}).get("sampled") is True,
         "★★ 350 圈：精确显示 300 行（不再按 stride 跳成 177）且 meta.sampled=true",
         f"shown={len(rows350)} sampled={(res350.meta or {}).get('sampled')}")
    c.ok(1 in cyc350 and 4 in cyc350 and 350 in cyc350,
         "★★ 抽样强制保留首圈、基准第 4 圈、末圈", str((cyc350[:6], cyc350[-4:])))
    c.ok((res350.meta or {}).get("stride") == 1
         and "按上限等距抽样显示 300/350 圈" in res350.text
         and "已保留首圈、基准第4圈、末圈" in res350.text,
         "★ 抽样提示：按上限等距抽样显示 shown/N、保留三圈；步长只作展示（约）",
         res350.text.splitlines()[1])

    # ---- 301 / 300 圈：边界精确取满 ------------------------------------------
    root301 = TMP / "cycle_metrics_301"
    shutil.rmtree(root301, ignore_errors=True)
    _write_cycle_root(root301, cycles=301, step=0.0)
    res301 = M.tool_cycle_metrics(root301, {"dataset_id": "neware_bts_188:27-188-10-1:900"})
    rows301 = (res301.data or {}).get("cycles") or []
    cyc301 = [r["cycle"] for r in rows301]
    c.ok(len(rows301) == 300 and (res301.meta or {}).get("sampled") is True
         and 1 in cyc301 and 4 in cyc301 and 301 in cyc301,
         "★★ 301 圈：精确 300 行、sampled=true、保留首/4/末",
         f"shown={len(rows301)} sampled={(res301.meta or {}).get('sampled')}")

    root300 = TMP / "cycle_metrics_300"
    shutil.rmtree(root300, ignore_errors=True)
    _write_cycle_root(root300, cycles=300, step=0.0)
    res300 = M.tool_cycle_metrics(root300, {"dataset_id": "neware_bts_188:27-188-10-1:900"})
    rows300 = (res300.data or {}).get("cycles") or []
    c.ok(len(rows300) == 300 and (res300.meta or {}).get("sampled") is False,
         "★★ 300 圈：不抽样、全给 300 行（sampled=false）",
         f"shown={len(rows300)} sampled={(res300.meta or {}).get('sampled')}")

    # limit=3：恰好 3 个锚点；不足 4 圈（基准未知）不硬凑第 4 圈 ----------------
    r3 = M.tool_cycle_metrics(root350, {"dataset_id": "neware_bts_188:27-188-10-1:900",
                                        "limit": 3})
    cyc3 = [r["cycle"] for r in ((r3.data or {}).get("cycles") or [])]
    c.ok(not r3.is_error and (r3.meta or {}).get("shown") == 3
         and cyc3 == [1, 4, 350],
         "★★ limit=3：恰好 3 个锚点（首圈/基准第4圈/末圈）",
         f"shown={(r3.meta or {}).get('shown')} cycles={cyc3}")
    root_short = TMP / "cycle_metrics_short"
    shutil.rmtree(root_short, ignore_errors=True)
    _write_cycle_root(root_short, cycles=3)
    r_short = M.tool_cycle_metrics(root_short,
                                   {"dataset_id": "neware_bts_188:27-188-10-1:900"})
    cyc_short = [r["cycle"] for r in ((r_short.data or {}).get("cycles") or [])]
    c.ok(not r_short.is_error and (r_short.meta or {}).get("shown") == 3
         and (r_short.meta or {}).get("sampled") is False
         and cyc_short == [1, 2, 3],
         "★ 不足 4 圈（基准未知）：全部显示，不硬凑第 4 圈", str(cyc_short))
    _rpc350 = M.handle({"jsonrpc": "2.0", "id": 350, "method": "tools/call",
                        "params": {"name": "lab_cycle_metrics",
                                   "arguments": {"dataset_id":
                                                 "neware_bts_188:27-188-10-1:900"}}},
                       root350)["result"]
    _sc350 = _rpc350.get("structuredContent") or {}
    _sc350_json = json.dumps(_sc350, ensure_ascii=False)
    c.ok(len(res350.text.encode("utf-8")) <= 24 * 1024
         and "data" not in _sc350 and len(_sc350_json.encode("utf-8")) <= 2 * 1024,
         "★ 正文 ≤24 KB、structuredContent 只有 meta（≤2 KB，不再带 data.cycles）",
         f"text={len(res350.text.encode('utf-8'))} / "
         f"sc={len(_sc350_json.encode('utf-8'))} keys={list(_sc350)}")

    # ---- 正文：格式 / 无路径 / 版本 / 空值写法 --------------------------------
    root8 = TMP / "cycle_metrics_8"
    shutil.rmtree(root8, ignore_errors=True)
    _write_cycle_root(root8, cycles=8)
    r8 = M.tool_cycle_metrics(root8, {"dataset_id": "neware_bts_188:27-188-10-1:900"})
    c.ok(r8.text.splitlines()[0] ==
         "dataset_id=neware_bts_188:27-188-10-1:900 ｜ "
         "数据集版本（临时：采集时间）=2026-01-01T00:00:00 ｜ 共 8 圈（基准第4圈）",
         "★ 正文首行：dataset_id + 临时版本 + 共 N 圈（基准第4圈）",
         r8.text.splitlines()[0])
    _line1 = r8.text.splitlines()[1]
    c.ok(re.fullmatch(r"第1圈：放电 .+ mAh，保持率 .+%，CE .+%，DCIR .+ mΩ", _line1) is not None,
         "★ 每圈格式：第N圈：放电 x mAh，保持率 y%，CE z%，DCIR w mΩ", _line1)
    c.ok(".csv" not in r8.text and "dir=" not in r8.text
         and str(root8).lower() not in r8.text.lower()
         and re.search(r"[A-Za-z]:[\\/]", r8.text) is None,
         "★★ 正文不出现路径 / .csv / dir= / 盘符", r8.text[-80:])
    c.ok((r8.meta or {}).get("dataset_version") == "2026-01-01T00:00:00"
         and (r8.meta or {}).get("dataset_ids") == ["neware_bts_188:27-188-10-1:900"],
         "★ meta：dataset_ids / dataset_version 指实际用的那份",
         str({k: (r8.meta or {}).get(k) for k in ("dataset_ids", "dataset_version")}))

    # 未到基准圈 + 空 CE/DCIR：正文必须写「保持率—（未到基准圈）」与 —，并给 warning
    root_dash = TMP / "cycle_metrics_dash"
    shutil.rmtree(root_dash, ignore_errors=True)
    _write_cycle_root(
        root_dash, no_steps=False,
        steps_text=("startseqid,endseqid,stepindex,stepid,cycleid,steptype,steptime,"
                    "endatime,startvolt,endvolt,startcurr,endcurr,cap,eng,dcir,dbc\n"
                    "1,1,1,1,1,dc,1000,2026-01-01 00:00:00,1,0,0,0,0.0003,0.0006,,[]\n"))
    r_dash = M.tool_cycle_metrics(root_dash, {"channel": "10-1", "testid": "900"})
    c.ok(not r_dash.is_error and "保持率—（未到基准圈）" in r_dash.text
         and "CE —" in r_dash.text and "DCIR — mΩ" in r_dash.text,
         "★★ 未到基准圈 / 空 CE / 空 DCIR：正文写「保持率—（未到基准圈）」与 —",
         r_dash.text.splitlines()[-1])
    c.ok(any("below_baseline_cycle" in w
             for w in ((r_dash.meta or {}).get("warnings") or [])),
         "★ 未到基准圈 → warnings 里有 below_baseline_cycle",
         str((r_dash.meta or {}).get("warnings")))

    # finished=False：末圈剔除 + warning
    root_live = TMP / "cycle_metrics_live"
    shutil.rmtree(root_live, ignore_errors=True)
    _write_cycle_root(root_live, cycles=8, finished=False)
    r_live = M.tool_cycle_metrics(root_live, {"dataset_id": "neware_bts_188:27-188-10-1:900"})
    c.ok(not r_live.is_error and (r_live.meta or {}).get("total_cycles") == 7
         and (r_live.meta or {}).get("shown") == 7
         and (r_live.data or {}).get("summary", {}).get("dropped_last_cycle") == 8
         and (r_live.data or {}).get("cycles", [])[-1]["cycle"] == 7,
         "★★ finished=False：末圈（第 8 圈）剔除，dropped_last_cycle=8",
         str({k: (r_live.meta or {}).get(k) for k in ("total_cycles", "shown")}))
    c.ok(any("in_progress_last_cycle_dropped" in w
             for w in ((r_live.meta or {}).get("warnings") or [])),
         "★ finished=False → warnings 里有 in_progress_last_cycle_dropped",
         str((r_live.meta or {}).get("warnings")))

    # ---- 指纹：同文件两次相同；改一个字节后不同 -------------------------------
    fp = (r8.meta or {}).get("data_fingerprint") or ""
    fp2 = (M.tool_cycle_metrics(root8, {"channel": "10-1", "testid": "900"}).meta or {}).get(
        "data_fingerprint")
    c.ok(len(fp) == 64 and fp == fp2,
         "★★ 同一文件两次调用的 data_fingerprint 相同（sha256，64 位 hex）",
         f"{fp[:12]} / {str(fp2)[:12]}")
    root_copy = TMP / "cycle_metrics_8_copy"
    shutil.rmtree(root_copy, ignore_errors=True)
    shutil.copytree(root8, root_copy)
    sp_copy = root_copy / "channel=27-188-10-1" / "testid=900" / "steps.csv"
    raw = sp_copy.read_bytes()
    sp_copy.write_bytes(raw.replace(b"0.001", b"0.002", 1))
    fp3 = (M.tool_cycle_metrics(
        root_copy, {"dataset_id": "neware_bts_188:27-188-10-1:900"}).meta or {}).get(
            "data_fingerprint")
    c.ok(fp3 and fp3 != fp,
         "★★ 复制一份、改一个字节后 data_fingerprint 变化（数字能钉到字节）",
         f"{fp[:12]} -> {str(fp3)[:12]}")

    # ---- dataset_id 与 channel+testid 两条路径结果一致 ------------------------
    r_by_id = M.tool_cycle_metrics(root8, {"dataset_id": "neware_bts_188:27-188-10-1:900"})
    r_by_ch = M.tool_cycle_metrics(root8, {"channel": "10-1", "testid": 900})
    c.ok(not r_by_id.is_error and not r_by_ch.is_error
         and r_by_id.text == r_by_ch.text
         and (r_by_id.data or {}).get("cycles") == (r_by_ch.data or {}).get("cycles")
         and (r_by_id.meta or {}).get("data_fingerprint")
         == (r_by_ch.meta or {}).get("data_fingerprint"),
         "★★ dataset_id 与 channel+testid 两条路径结果一致（正文/逐圈/指纹）",
         f"{len(r_by_ch.text)} bytes")

    # ---- 非法参数 / 错误码 ----------------------------------------------------
    did = "neware_bts_188:27-188-10-1:900"
    bad_args = [
        {},
        {"channel": "10-1"},
        {"testid": "900"},
        {"dataset_id": did, "channel": "10-1", "testid": "900"},
        {"dataset_id": did, "from_cycle": 5, "to_cycle": 2},
        {"dataset_id": did, "limit": 0},
        {"dataset_id": did, "limit": 301},
        {"dataset_id": did, "foo": 1},
        {"dataset_id": "不是 dataset_id"},
    ]
    for args in bad_args:
        res = M.tool_cycle_metrics(root8, args)
        c.ok(res.is_error and (res.meta or {}).get("status") == "invalid_argument",
             f"★★ 非法参数 → invalid_argument（isError=true）：{args}",
             str(res.meta)[:120])

    r_nf = M.tool_cycle_metrics(root8, {"dataset_id": "neware_bts_188:27-188-10-1:999"})
    c.ok(r_nf.is_error and (r_nf.meta or {}).get("status") == "dataset_not_found",
         "★ 找不到的 dataset_id → dataset_not_found", str(r_nf.meta)[:120])

    root_nosteps = TMP / "cycle_metrics_nosteps"
    shutil.rmtree(root_nosteps, ignore_errors=True)
    _write_cycle_root(root_nosteps, no_steps=True)
    r_ns = M.tool_cycle_metrics(root_nosteps, {"dataset_id": did})
    c.ok(r_ns.is_error and (r_ns.meta or {}).get("status") == "no_steps",
         "★ 没有 steps.csv → no_steps", str(r_ns.meta)[:120])

    root_bad = TMP / "cycle_metrics_bad"
    shutil.rmtree(root_bad, ignore_errors=True)
    _write_cycle_root(root_bad, steps_bytes=b"\xff\xfe\x00\x01")
    r_bad = M.tool_cycle_metrics(root_bad, {"dataset_id": did})
    c.ok(r_bad.is_error and (r_bad.meta or {}).get("status") == "data_corrupt",
         "★ steps.csv 解不开 → data_corrupt", str(r_bad.meta)[:120])

    root_nodis = TMP / "cycle_metrics_nodis"
    shutil.rmtree(root_nodis, ignore_errors=True)
    _write_cycle_root(
        root_nodis,
        steps_text=("startseqid,endseqid,stepindex,stepid,cycleid,steptype,steptime,"
                    "endatime,startvolt,endvolt,startcurr,endcurr,cap,eng,dcir,dbc\n"
                    "1,1,1,1,1,cc,1000,2026-01-01 00:00:00,0,1,0,0,0.0003,0.0006,0,[]\n"))
    r_nd = M.tool_cycle_metrics(root_nodis, {"dataset_id": did})
    c.ok(r_nd.is_error and (r_nd.meta or {}).get("status") == "no_usable_cycles",
         "★ 没有放电圈 → no_usable_cycles", str(r_nd.meta)[:120])

    # 214：只做实时状态 → 正常文本说明，**不置 isError**
    r214 = M.tool_cycle_metrics(root8, {"dataset_id": "neware_bts_214:27-214-1-1:123"})
    c.ok(not r214.is_error and (r214.meta or {}).get("status") == "instrument_not_collected"
         and (r214.meta or {}).get("not_collected") is True
         and "只做实时状态" in r214.text,
         "★★ 214 → instrument_not_collected（正文说明，不置 isError）",
         f"isError={r214.is_error} {r214.text[:70]}")

    # ---- schema / 策略 / 话术 -------------------------------------------------
    spec = next(t for t in M.TOOLS if t["name"] == "lab_cycle_metrics")
    props = (spec.get("inputSchema") or {}).get("properties") or {}
    c.ok(set(props) == {"dataset_id", "channel", "testid", "from_cycle",
                        "to_cycle", "limit"}
         and spec["inputSchema"].get("additionalProperties") is False,
         "★★ lab_cycle_metrics schema：6 个参数、拒绝多余字段", str(set(props)))
    c.ok(spec.get("annotations", {}).get("readOnlyHint") is True
         and [x for x in M.policy_tool_defaults()
              if x["tool_name"] == "lab_cycle_metrics"]
         == [{"tool_name": "lab_cycle_metrics", "effect": "allow"}],
         "★ 新工具标只读 → 策略自动 allow", str(spec.get("annotations")))
    c.ok("lab_cycle_metrics" in AP.PREAMBLE
         and AP.TOOL_SAY.get("lab_cycle_metrics") == "正在查逐圈数据…",
         "★ 开场白点名第 5 个工具、界面话术已登记", AP.TOOL_SAY.get("lab_cycle_metrics"))

    # ---- MCP 信封：structuredContent 可序列化、meta.tool 正确 -----------------
    rpc = M.handle({"jsonrpc": "2.0", "id": 4,
                    "method": "tools/call",
                    "params": {"name": "lab_cycle_metrics",
                               "arguments": {"dataset_id": did}}}, root8)
    _res = rpc["result"]
    _sc = _res.get("structuredContent") or {}
    _meta = _sc.get("meta") or {}
    _sc_json = json.dumps(_sc, ensure_ascii=False)
    try:
        _json = json.dumps(_res, ensure_ascii=False)
    except (TypeError, ValueError):
        _json = ""
    c.ok(_res["isError"] is False and _meta.get("tool") == "lab_cycle_metrics"
         and _meta.get("data_fingerprint") == fp and bool(_json)
         and "data" not in _sc and len(_sc_json.encode("utf-8")) <= 2 * 1024,
         "★ tools/call：structuredContent 可序列化、只有 meta（≤2 KB）且指纹正确",
         f"{len(_sc_json.encode('utf-8'))} B keys={list(_sc)}")

    return c.report()


def test_agent_facts() -> int:
    """人工事实库（agent_facts + lab_facts_lookup）：四 kind / scope / limit / retire / 只读。

    ★ 用**临时目录**（monkeypatch `agent_facts.paths.LOGS_DIR`），不碰 runtime 真文件；
      CLI 用例用子进程 + `BATTERYLAB_LOGS_DIR` 指向同一个 tmp，验证真能落盘/退役。
    """
    c = Checker()
    print(BAR); print("㊳ 人工事实库（agent_facts / lab_facts_lookup）"); print(BAR)
    import agent_facts as F
    import agent_prompt as AP
    import mcp_actions as M

    tmp = Path(tempfile.mkdtemp(prefix="facts_selftest_"))
    logs = tmp / "logs"
    orig_logs = F.paths.LOGS_DIR
    F.paths.LOGS_DIR = logs
    try:
        # ---- 空库：list / check / 工具空结果 --------------------------------
        facts, total = F.list()
        c.ok(facts == [] and total == 0,
             "★ 空库 list → ([], 0)", f"{facts}/{total}")
        c.ok(F.facts_dir() == tmp / "facts"
             and F.facts_path() == tmp / "facts" / "facts.jsonl",
             "★ facts 落点 = LOGS_DIR.parent/facts/facts.jsonl", str(F.facts_path()))
        rpc_empty = M.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": "lab_facts_lookup",
                                         "arguments": {}}}, tmp / "data")
        res_empty = rpc_empty["result"]
        t_empty = res_empty["content"][0]["text"]
        _sc_empty = res_empty.get("structuredContent") or {}
        m_empty = _sc_empty.get("meta") or {}
        _sc_empty_json = json.dumps(_sc_empty, ensure_ascii=False)
        c.ok(res_empty["isError"] is False and "没有匹配的事实" in t_empty,
             "★ 空库工具：正文说「没有匹配的事实」（不是报错）", t_empty)
        c.ok(m_empty.get("total") == 0 and m_empty.get("shown") == 0
             and m_empty.get("truncated") is False and m_empty.get("fact_ids") == []
             and "data" not in _sc_empty
             and len(_sc_empty_json.encode("utf-8")) <= 2 * 1024,
             "★ 空库工具 meta.fact_ids/total/shown/truncated；structuredContent 只有 meta",
             f"{len(_sc_empty_json.encode('utf-8'))} B keys={list(_sc_empty)}")
        c.ok(str(tmp) not in t_empty and "facts.jsonl" not in t_empty,
             "★ 空库工具正文不出现路径", t_empty)

        # ---- 四种 kind 各 add 一条 -----------------------------------------
        samples = {
            "annotation": ("dataset:neware_bts_188:27-188-10-1:247",
                           "10-1 通道第 247 号测试是人工标注的重点样"),
            "convention": ("global", "容量保持率的基准圈统一按第 4 圈"),
            "preference": ("channel:10-1", "回答 10-1 的问题优先给出 DCIR 趋势"),
            "conclusion": ("instrument:neware_bts_188",
                           "188 设备本轮测试的结论：化成段正常"),
        }
        ids = {}
        for kind, (scope, text) in samples.items():
            ids[kind] = F.add(kind, scope, text, confirmed_by="灭建国")
        c.ok(all(re.fullmatch(r"f_\d{14}_[0-9a-f]{6}", fid) for fid in ids.values()),
             "★ add 返回的 fact_id 形如 f_<yyyymmddHHMMSS>_<hex6>", str(ids))
        facts, total = F.list(limit=50)
        c.ok(total == 4 and {x.get("kind") for x in facts} == set(F.KINDS),
             "★★ 四种 kind 各 add 一条 → list 全命中", f"{total}/{len(facts)}")
        for kind in F.KINDS:
            one, n = F.list(kind=kind)
            c.ok(n == 1 and one[0].get("kind") == kind,
                 f"★ list(kind={kind}) 精确命中 1 条", f"{n}")
        _rec = (facts or [{}])[0]
        c.ok(_rec.get("source") == "human" and _rec.get("confirmed_by") == "灭建国"
             and bool(_rec.get("created_at")),
             "★ 记录带 source=human / confirmed_by / created_at", str(_rec)[:140])

        # ---- 非法参数一律拒绝 ----------------------------------------------
        bad_cases = [
            ("kind", lambda: F.add("sample", "global", "x")),
            ("scope", lambda: F.add("annotation", "planet", "x")),
            ("空 text", lambda: F.add("annotation", "global", "   ")),
            ("超长 text", lambda: F.add("annotation", "global", "字" * 2001)),
        ]
        for name, fn in bad_cases:
            try:
                fn()
                rejected = False
            except ValueError:
                rejected = True
            c.ok(rejected, f"★★ 非法 {name} → ValueError（拒绝写入）", "")
        c.ok(len(F.load_active()) == 4,
             "★ 非法 add 一条都没落盘", str(len(F.load_active())))

        # ---- query / scope / global / limit --------------------------------
        q_facts, q_total = F.list(query="基准圈")
        c.ok(q_total == 1 and q_facts[0]["kind"] == "convention",
             "★ query 是文本子串（「基准圈」命中 convention）", str(q_total))
        q_case, q_case_total = F.list(query="dcir")
        c.ok(q_case_total == 1 and q_case[0]["kind"] == "preference",
             "★ query 大小写不敏感（dcir 命中 DCIR）", str(q_case_total))
        s_chan, s_chan_total = F.list(scope="channel:10-1")
        c.ok(s_chan_total == 2
             and {x["kind"] for x in s_chan} == {"preference", "convention"},
             "★★ scope 精确匹配 + global 恒命中", str([x["kind"] for x in s_chan]))
        s_ds, s_ds_total = F.list(scope="dataset:neware_bts_188:27-188-10-1:247")
        c.ok(s_ds_total == 2
             and {x["kind"] for x in s_ds} == {"annotation", "convention"},
             "★ dataset scope 命中自己 + global", str([x["kind"] for x in s_ds]))
        lim_facts, lim_total = F.list(limit=2)
        c.ok(len(lim_facts) == 2 and lim_total == 4,
             "★★ limit=2 → 只回 2 条、total 仍是 4（截断前计数）",
             f"{len(lim_facts)}/{lim_total}")
        for bad_limit in (0, 51, True):
            try:
                F.list(limit=bad_limit)
                rejected = False
            except ValueError:
                rejected = True
            c.ok(rejected, f"★ list(limit={bad_limit!r}) → ValueError（1~50）", "")

        # ---- 工具命中：正文自足、无路径、meta 字段 -------------------------
        rpc = M.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "lab_facts_lookup",
                                   "arguments": {"kind": "convention",
                                                 "query": "基准"}}}, tmp / "data")
        res = rpc["result"]
        text = res["content"][0]["text"]
        _sc_facts = res.get("structuredContent") or {}
        meta = _sc_facts.get("meta") or {}
        _sc_facts_json = json.dumps(_sc_facts, ensure_ascii=False)
        c.ok(res["isError"] is False and "[convention] global：" in text
             and "容量保持率" in text and "（确认：灭建国）" in text,
             "★★ 工具正文一行一条：[kind] scope：text（确认：xxx）", text)
        c.ok(meta.get("fact_ids") == [ids["convention"]]
             and meta.get("total") == 1 and meta.get("shown") == 1
             and meta.get("truncated") is False,
             "★★ 工具 meta.fact_ids/total/shown/truncated 正确", str(meta)[:140])
        c.ok("data" not in _sc_facts and len(_sc_facts_json.encode("utf-8")) <= 2 * 1024,
             "★★ 事实查询的 structuredContent 只有 meta、无 data 键且 ≤2 KB",
             f"{len(_sc_facts_json.encode('utf-8'))} B keys={list(_sc_facts)}")
        c.ok(str(tmp) not in text and "facts.jsonl" not in text
             and not re.search(r"[A-Za-z]:[\\/]", text),
             "★★ 工具正文不出现路径/盘符", text[:80])

        rpc_lim = M.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "lab_facts_lookup",
                                       "arguments": {"query": "测试",
                                                     "limit": 1}}}, tmp / "data")
        lim_meta = (rpc_lim["result"].get("structuredContent") or {}).get("meta") or {}
        c.ok(lim_meta.get("total") == 2 and lim_meta.get("shown") == 1
             and lim_meta.get("truncated") is True and bool(lim_meta.get("hint")),
             "★ 工具 limit=1 → shown=1/truncated=true/hint", str(lim_meta)[:130])
        c.ok("显示 1/2" in rpc_lim["result"]["content"][0]["text"],
             "★ 截断正文写明显示条数",
             rpc_lim["result"]["content"][0]["text"][:60])

        # ---- 工具非法参数 → isError ---------------------------------------
        bad_args = [
            ({"kind": "sample"}, "非法 kind"),
            ({"scope": "planet"}, "非法 scope"),
            ({"limit": 0}, "limit=0"),
            ({"limit": 51}, "limit=51"),
            ({"foo": 1}, "多余字段"),
        ]
        for bad, name in bad_args:
            rbad = M.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                             "params": {"name": "lab_facts_lookup",
                                        "arguments": bad}}, tmp / "data")["result"]
            mb = (rbad.get("structuredContent") or {}).get("meta") or {}
            c.ok(rbad["isError"] is True and mb.get("status") == "invalid_argument",
                 f"★★ 工具非法参数（{name}）→ isError/invalid_argument",
                 str(mb.get("status")))

        # ---- retire ---------------------------------------------------------
        c.ok(F.retire(ids["annotation"]) is True,
             "★ retire 存在的事实 → True", ids["annotation"])
        c.ok(F.retire(ids["annotation"]) is False,
             "★ 重复 retire → False（已不在 active）", "")
        c.ok(F.retire("f_20000101000000_abcdef") is False,
             "★ retire 不存在的 id → False", "")
        active_ids = {x.get("fact_id") for x in F.load_active()}
        c.ok(ids["annotation"] not in active_ids and len(active_ids) == 3,
             "★★ retire 后 load_active 不再返回（原行仍保留在文件里）",
             str(sorted(active_ids)))
        gone, gone_total = F.list(scope=samples["annotation"][0])
        c.ok(gone_total == 1 and gone[0]["kind"] == "convention",
             "★ retire 后查询只剩 global（退役的不再出现）", str(gone_total))
        rpc_gone = M.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                             "params": {"name": "lab_facts_lookup",
                                        "arguments": {"kind": "annotation"}}},
                            tmp / "data")["result"]
        c.ok(rpc_gone["isError"] is False
             and "没有匹配的事实" in rpc_gone["content"][0]["text"],
             "★ 退役后工具查 kind=annotation → 没有匹配的事实", "")

        # ---- 坏行跳过（坏 JSON / 不认识的 type / retire 不存在） ------------
        with F.facts_path().open("a", encoding="utf-8") as fh:
            fh.write("{这不是 JSON\n")
            fh.write(json.dumps({"type": "mystery", "fact_id": "f_x"},
                                ensure_ascii=False) + "\n")
            fh.write(json.dumps({"type": "retire", "fact_id": "f_nope"},
                                ensure_ascii=False) + "\n")
        c.ok(len(F.load_active()) == 3,
             "★★ 坏行/未知记录/空 retire 都跳过（不影响 active）",
             str(len(F.load_active())))

        # ---- 工具登记 / 策略 / 话术 / PREAMBLE ------------------------------
        c.ok(M.tool_names()[-1] == "lab_facts_lookup" and len(M.tool_names()) == 6,
             "★ TOOLS 登记第 6 个工具 lab_facts_lookup", str(M.tool_names()))
        spec = next(t for t in M.TOOLS if t["name"] == "lab_facts_lookup")
        props = (spec.get("inputSchema") or {}).get("properties") or {}
        c.ok(set(props) == {"kind", "scope", "query", "limit"}
             and spec["inputSchema"].get("additionalProperties") is False,
             "★★ lab_facts_lookup schema：4 个参数、拒绝多余字段", str(set(props)))
        c.ok(spec.get("annotations", {}).get("readOnlyHint") is True
             and [x for x in M.policy_tool_defaults()
                  if x["tool_name"] == "lab_facts_lookup"]
             == [{"tool_name": "lab_facts_lookup", "effect": "allow"}],
             "★ 只读标注 → 策略自动 allow（无写工具）",
             str(spec.get("annotations")))
        c.ok("lab_facts_lookup" in AP.PREAMBLE
             and AP.TOOL_SAY.get("lab_facts_lookup") == "正在查平台上的事实记录…",
             "★ 开场白点名 + 界面话术已登记", AP.TOOL_SAY.get("lab_facts_lookup"))
        named = [t for t in M.tool_names() if t in AP.PREAMBLE]
        c.ok(len(M.tool_names()) == 6 and sorted(named) == sorted(M.tool_names()),
             "★★ PREAMBLE 点名全部 6 个工具、与 tool_names() 一致", str(named))

        # ---- CLI（子进程；BATTERYLAB_LOGS_DIR 指向同一个 tmp 目录） ---------
        env = dict(os.environ, BATTERYLAB_LOGS_DIR=str(logs),
                   PYTHONIOENCODING="utf-8")

        def cli(*argv):
            return subprocess.run(
                [sys.executable, str(APP_DIR / "agent_facts.py"), *argv],
                cwd=str(ROOT), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=60)

        p_check0 = cli("check")
        c.ok(p_check0.returncode == 0 and str(F.facts_path()) in p_check0.stdout
             and "active：3" in p_check0.stdout,
             "★ CLI check：打印文件路径与 active 数",
             p_check0.stdout.strip().replace("\n", " | "))
        p_list = cli("list", "--kind", "convention", "--query", "基准")
        c.ok(p_list.returncode == 0 and "共 1 条" in p_list.stdout
             and ids["convention"] in p_list.stdout,
             "★ CLI list --kind/--query 命中", p_list.stdout.strip()[:100])
        p_add = cli("add", "--kind", "preference", "--scope", "global",
                    "--text", "CLI 追加的一条偏好", "--confirmed-by", "测试")
        new_id = p_add.stdout.strip().splitlines()[-1] if p_add.stdout.strip() else ""
        c.ok(p_add.returncode == 0
             and bool(re.fullmatch(r"f_\d{14}_[0-9a-f]{6}", new_id))
             and F.active_count() == 4,
             "★ CLI add → 返回 fact_id 且 active +1", p_add.stdout.strip()[:80])
        p_ret = cli("retire", new_id)
        c.ok(p_ret.returncode == 0 and "已退役" in p_ret.stdout
             and F.active_count() == 3,
             "★ CLI retire → 成功且 active 回到 3", p_ret.stdout.strip()[:80])
        p_miss = cli("retire", "f_20000101000000_abcdef")
        c.ok(p_miss.returncode == 1 and "没有这条" in p_miss.stderr,
             "★ CLI retire 不存在 → 非 0 退出并说明", p_miss.stderr.strip()[:80])
        p_bad = cli("add", "--kind", "sample", "--scope", "global", "--text", "x")
        c.ok(p_bad.returncode != 0, "★ CLI 非法 kind → 非 0 退出", str(p_bad.returncode))
    finally:
        F.paths.LOGS_DIR = orig_logs
        shutil.rmtree(tmp, ignore_errors=True)
    return c.report()


if __name__ == "__main__":
    # ★ 夹具由本文件自己造：selftest_console.py 的 make_fake_data / make_fake_share 会写
    #   _console_test_data 与 _console_test_share。不自己造的话，在干净检出上单独跑本文件
    #   会因为"一个数据集都没有"而假红（盒子上的 glob 顺序恰好排在 selftest_console 后面才没露馅）。
    make_fake_data()
    make_fake_share()
    for _ch, _tid in (("27-188-10-2", "244"), ("27-188-10-3", "265"),
                      ("27-188-10-4", "266")):
        (DATA / f"channel={_ch}" / f"testid={_tid}").mkdir(parents=True, exist_ok=True)
    rc = (test_data_contract() | test_cycle_metrics() | test_agent_facts() | test_shell() | test_family_shell() | test_modules() | test_routes() | test_home()
          | test_chat_contract() | test_actions_for_text() | test_chat_routing() | test_chat_wired()
          | test_pick_panel() | test_pick_panel_empty() | test_run_start()
          | test_run_page() | test_live_text() | test_no_jargon() | test_entries_and_links() | test_fig_titles_match_report() | test_mcp_actions() | test_mcp_sync() | test_agent_action_confirm() | test_agent_client() | test_context_budget() | test_ai_ask_route() | test_dataset_page()
          | test_run_page_aimods()
          | test_run_js_behaviour() | test_home_js_ask_behaviour() | test_home_voice_input()
          | test_aimods_escaping()
          | test_metrics() | test_metrics_newest_dataset() | test_metrics_in_page()
          | test_figures()
          | test_cancel_logic() | test_pid_is_report_task() | test_cancel_e2e()
          | test_data_and_reports() | test_report_link()
          | test_report_status_failed() | test_reports_count())
    raise SystemExit(rc)
