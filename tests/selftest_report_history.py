#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""历史报告归档的自测：起任务前归档 / 报告页列出历史 / `/report/raw` 直开。

为什么单独一套（不塞进 selftest_ui_ai、selftest_console）：
  · 归档是跨三处的行为（`console.report_start` 里调用、`ui_ai._report_link` 拼链接、
    `console` 的路由），任何一处的夹具都只覆盖其中一段；
  · 这三套已经很大，而且它们各自的夹具里只有**一份** canonical —— 把归档塞进去，
    很容易写成"看页面有没有字"那种恒真断言。这里每条都直接问"文件到底在不在、
    内容一样不一样、链接指到哪"。

覆盖：
  ① `archive_existing_reports`：只复制、不改 canonical、带时间戳、同一秒追加 ~2、
     不碰别的文件、没有 canonical 时什么都不做
  ② `_report_link`：canonical 仍是 /report/file；归档走 /report/raw；坏名字不给链接
  ③ `render_reports`：当前 + 历史都列出、"共 N 份"按总数算、顺序按 mtime
  ④ `/report/raw` 真起 console 子进程：200 / 下载头 / 404 / 400（越权与坏名）
  ⑤ `report_start` 接线：起任务前真的调了归档（没有这条，"函数写好了但没人用"查不出来）

    python selftest_report_history.py

★ 不连盒子、不碰真共享目录：全部在临时目录里跑。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

# ★ 必须在 import console 之前：盒子上 ~/batterylab/.mcp_token 是真的，
#   测试进程继承它会让 /mcp 要求口令（与本地"未启用鉴权"的行为不一致）。
os.environ.setdefault("MCP_TOKEN_FILE",
                      str(TEST_DIR / "_mcp_token_disabled"))

import console
import ui_ai
from selftest_console import Checker, free_port, get, get_full

HERE = ROOT
BAR = "=" * 66
# 归档名的形状：SOH分析报告_<通道串>_<YYYYmmdd_HHMMSS>[~N][-正式数据集].html
TS_RE = re.compile(r"^SOH分析报告_10-1_vs_10-2_\d{8}_\d{6}(?:~\d+)?(?:-正式数据集)?\.html$")
TS4_RE = re.compile(r"^SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4_\d{8}_\d{6}\.html$")


def new_share(root: Path) -> tuple[Path, Path, Path]:
    """造一个只有报告目录的共享目录（两个目录都建好，与真机一致）。"""
    share = root / "share"
    live = share / ui_ai.REPORT_DIRS[0]
    formal = share / ui_ai.REPORT_DIRS[1]
    live.mkdir(parents=True)
    formal.mkdir(parents=True)
    return share, live, formal


def listing(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


# ---------------------------------------------------------------------------
# ① 归档纯函数
# ---------------------------------------------------------------------------
def test_archive(c: Checker) -> None:
    print(BAR)
    print("① archive_existing_reports：只复制 · 带时间戳 · 同秒不覆盖")
    print(BAR)
    root = Path(tempfile.mkdtemp(prefix="rep_hist_arch_"))
    try:
        share, live, formal = new_share(root)
        live_html = "<!doctype html><html><body><h1>进行中报告 v1</h1></body></html>"
        formal_html = "<!doctype html><html><body><h1>正式数据集报告 v1</h1></body></html>"
        canon_live = live / "SOH分析报告_10-1_vs_10-2.html"
        canon_formal = formal / "SOH分析报告_10-1_vs_10-2-正式数据集.html"
        canon_live.write_text(live_html, encoding="utf-8")
        canon_formal.write_text(formal_html, encoding="utf-8")
        # 不该被动的东西：模板、**别的通道**的报告、非 html
        others = {
            live / "报告渲染模板.html": "<html>模板</html>",
            live / "SOH分析报告_10-3_vs_10-4.html": "<html>别的通道</html>",
            formal / "notes.txt": "txt",
        }
        for p, txt in others.items():
            p.write_text(txt, encoding="utf-8")
        before = listing(share)

        made = console.archive_existing_reports(share, "10-1", "10-2")
        c.ok(len(made) == 2, "两份 canonical（进行中 / 正式数据集）各产出一份归档",
             str([p.name for p in made]))
        c.ok(all(p.is_file() for p in made), "返回的路径都真的写出来了",
             str([str(p) for p in made]))
        c.ok(all(TS_RE.match(p.name) for p in made),
             "归档名 = SOH分析报告_<通道串>_<时间戳>[-正式数据集].html",
             str([p.name for p in made]))
        c.ok(len([p for p in made if "-正式数据集" in p.name]) == 1,
             "正式数据集那份的归档保留 -正式数据集 后缀（两套不混）")
        c.ok(all(p.parent.parent == share for p in made),
             "★ 归档落在报告目录**顶层**（报告库的 SOH分析报告*.html glob 扫得到）")
        c.ok(all(p.parent.name in ui_ai.REPORT_DIRS for p in made),
             "★ 归档落在 ui_ai.REPORT_DIRS 里（不是新目录）")
        c.ok(all(p.parent.name != console.REPORT_TASK_DIR for p in made),
             "★★ 不落在会被生成器 rmtree 重建的 报告任务/（否则下次生成就被删了）")
        live_arc = next(p for p in made if "-正式数据集" not in p.name)
        formal_arc = next(p for p in made if "-正式数据集" in p.name)
        c.ok(live_arc.read_bytes() == live_html.encode("utf-8"),
             "归档内容与原报告逐字节相同（进行中那份）")
        c.ok(formal_arc.read_bytes() == formal_html.encode("utf-8"),
             "归档内容与原报告逐字节相同（正式数据集那份）")
        c.ok(canon_live.read_text(encoding="utf-8") == live_html
             and canon_formal.read_text(encoding="utf-8") == formal_html,
             "★ canonical 仍在、内容没动（只复制，不删不改）")
        c.ok(listing(share) - before == {str(p.relative_to(share)) for p in made},
             "★ 除归档外没有新增/改动任何文件（模板、别的通道、txt 都还在）",
             str(sorted(listing(share) - before)))
        c.ok(all(p.read_text(encoding="utf-8") == txt for p, txt in others.items()),
             "非报告文件一个字节都没变")

        # 同一秒再来一次 → ~2（时间戳只到秒，同一秒内重复必须不覆盖）
        again = console.archive_existing_reports(share, "10-1", "10-2")
        c.ok(len(again) == 2, "同一秒再调一次仍产出 2 份", str([p.name for p in again]))
        c.ok(all("~2" in p.name and TS_RE.match(p.name) for p in again),
             "★ 同名已存在 → 追加 ~2 后缀，绝不覆盖已有归档",
             str([p.name for p in again]))
        c.ok(not ({p.name for p in again} & {p.name for p in made}),
             "新旧归档文件名不冲突")
        c.ok(all(p.read_bytes() == (live_html if "-正式数据集" not in p.name
                                    else formal_html).encode("utf-8") for p in again),
             "~2 那两份的内容也是对的")
        c.ok(all(p.read_bytes() == (live_html if "-正式数据集" not in p.name
                                    else formal_html).encode("utf-8") for p in made),
             "★ 第二次调用没有改写第一次的归档（不可变）")
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # 没有 canonical → 什么都不做
    root = Path(tempfile.mkdtemp(prefix="rep_hist_none_"))
    try:
        share, live, formal = new_share(root)
        c.ok(console.archive_existing_reports(share, "10-1", "10-2") == [],
             "没有 canonical → 返回空列表")
        c.ok(not any(formal.iterdir()), "…归档目录里也没留下东西")
        c.ok(console.archive_existing_reports(None, "10-1", "10-2") == [],
             "share_dir 为空 → 空列表（不起任务时也不炸）")
        c.ok(console.archive_existing_reports(share, "", "10-2") == [],
             "通道不齐 → 空列表")
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # 四通道 + 归档目录不存在（自动创建）
    root = Path(tempfile.mkdtemp(prefix="rep_hist_4ch_"))
    try:
        share = root / "share"
        live = share / ui_ai.REPORT_DIRS[0]
        live.mkdir(parents=True)
        canon = live / "SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html"
        canon.write_text("<html>四通道</html>", encoding="utf-8")
        made = console.archive_existing_reports(share, "10-1", "10-2", "10-3", "10-4")
        c.ok(len(made) == 1 and TS4_RE.match(made[0].name),
             "★ 四通道报告也归档（名字带四段通道）", str([p.name for p in made]))
        c.ok(len(made) == 1 and made[0].read_bytes() == canon.read_bytes(),
             "四通道归档内容一致")
        c.ok(len(made) == 1 and made[0].parent.is_dir(),
             "归档目录不存在时自动建出来（不用人工准备）")
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# ② 链接规则
# ---------------------------------------------------------------------------
def test_link(c: Checker) -> None:
    print(BAR)
    print("② _report_link：当前那份走 /report/file，历史归档走 /report/raw")
    print(BAR)
    L = ui_ai._report_link
    c.ok(L("SOH分析报告_10-1_vs_10-2.html") == "/report/file?a=10-1&amp;b=10-2",
         "★ canonical 两通道仍走 /report/file（旧行为一字未改）",
         L("SOH分析报告_10-1_vs_10-2.html"))
    c.ok(L("SOH分析报告_10-1_vs_10-2-正式数据集.html")
         == "/report/file?a=10-1&amp;b=10-2",
         "canonical 正式数据集仍走 /report/file（后缀被剥掉）",
         L("SOH分析报告_10-1_vs_10-2-正式数据集.html"))
    c.ok(L("SOH分析报告_10-1_vs_10-2_vs_10-3_vs_10-4.html")
         == "/report/file?a=10-1&amp;b=10-2&amp;c=10-3&amp;d=10-4",
         "canonical 四通道仍是四个参数")

    arc = "SOH分析报告_10-1_vs_10-2_20261029_143000.html"
    link = L(arc)
    c.ok(link.startswith("/report/raw?name="), "★ 归档 → /report/raw 直开", link)
    c.ok(urllib.parse.unquote(link[len("/report/raw?name="):]) == arc,
         "…链接里就是那个文件名（percent 编码可还原）", link)
    arc_f = "SOH分析报告_10-1_vs_10-2_20261029_143000-正式数据集.html"
    link_f = L(arc_f)
    c.ok(link_f.startswith("/report/raw?name="), "★ -正式数据集 归档也识别", link_f)
    c.ok(urllib.parse.unquote(link_f[len("/report/raw?name="):]) == arc_f,
         "…还原出来还是带后缀的那个名字", link_f)
    arc2 = "SOH分析报告_10-1_vs_10-2_20261029_143000~2.html"
    c.ok(L(arc2).startswith("/report/raw?name="), "~2 归档也识别", L(arc2))

    c.ok(L("../x.html") == "/report/file", "★ 坏名字 ../x.html 不给 raw 链接",
         L("../x.html"))
    c.ok(L("a/b.html") == "/report/file", "★ 坏名字 a/b.html 不给 raw 链接",
         L("a/b.html"))
    c.ok(L("SOH分析报告_a/b_20261029_143000.html") == "/report/file",
         "★★ 带路径分隔符的「伪归档」也不给 raw 链接",
         L("SOH分析报告_a/b_20261029_143000.html"))
    c.ok(L("报告渲染模板.html") == "/report/file",
         "不是报告名 → 不给 raw 链接（只认 SOH分析报告*.html）")


# ---------------------------------------------------------------------------
# ③ 报告页列出当前 + 历史
# ---------------------------------------------------------------------------
def test_render(c: Checker) -> None:
    print(BAR)
    print("③ render_reports：当前 + 历史都列出、按 mtime 排")
    print(BAR)
    root = Path(tempfile.mkdtemp(prefix="rep_hist_page_"))
    try:
        data = root / "data"
        data.mkdir()
        share, live, formal = new_share(root)
        canon = live / "SOH分析报告_10-1_vs_10-2.html"
        arc_new = formal / "SOH分析报告_10-1_vs_10-2_20261028_100000.html"
        arc_old = formal / "SOH分析报告_10-1_vs_10-2_20261027_090000.html"
        for p, txt in ((canon, "<html>当前</html>"),
                       (arc_new, "<html>历史 1</html>"),
                       (arc_old, "<html>历史 2</html>")):
            p.write_text(txt, encoding="utf-8")
        now = time.time()
        os.utime(canon, (now, now))
        os.utime(arc_new, (now - 60, now - 60))
        os.utime(arc_old, (now - 120, now - 120))

        page = ui_ai.render_reports(data, share).decode("utf-8")
        body = page.split("<body", 1)[-1]
        c.ok("共 3 份" in body, "★ 报告页把当前 + 两份历史都算进总数（共 3 份）")
        c.ok(all(n in body for n in (canon.name, arc_new.name, arc_old.name)),
             "三份文件名都列出来了")
        c.ok(body.index(canon.name) < body.index(arc_new.name)
             < body.index(arc_old.name),
             "★ 顺序按 mtime：当前 → 较新的历史 → 较旧的历史")
        c.ok(f"<a href='{ui_ai._report_link(canon.name)}' target='_blank'>▶ 打开</a>"
             in body,
             "当前那份的「打开」仍是 /report/file（服务端按通道找）")
        c.ok("/report/raw?name=" in body, "★ 历史那份的「打开」是 /report/raw 直开")
        c.ok(body.count("/report/raw?name=") == 4,
             "两份历史各有「打开 / 下载」两个 raw 链接（4 个）",
             str(body.count("/report/raw?name=")))
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# ④ 路由：真起 console 子进程
# ---------------------------------------------------------------------------
def start_server(port: int, data: Path, share: Path) -> subprocess.Popen:
    """起一个真 console；MCP token 指向**不存在**的临时文件（隔离盒子上的真 token）。"""
    token = (data / "_mcp_token_never_created").resolve()
    try:
        token.unlink()
    except FileNotFoundError:
        pass
    env = dict(os.environ, MCP_TOKEN_FILE=str(token), PYTHONIOENCODING="utf-8")
    return subprocess.Popen(
        [sys.executable, str(APP_DIR / "console.py"), "--data-dir", str(data.resolve()),
         "--share-dir", str(share.resolve()), "--port", str(port)],
        cwd=str(HERE), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=env)


def wait_up(base: str, proc: subprocess.Popen) -> bool:
    for _ in range(60):
        if proc.poll() is not None:
            return False
        try:
            if get(base + "/health")[0] == 200:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def raw_url(name: str, dl: bool = False) -> str:
    u = "/report/raw?name=" + urllib.parse.quote(name, safe="")
    return u + ("&dl=1" if dl else "")


def test_route(c: Checker) -> None:
    print(BAR)
    print("④ GET /report/raw：直开历史 / 下载 / 坏名字与越权一律拒绝")
    print(BAR)
    root = Path(tempfile.mkdtemp(prefix="rep_hist_route_"))
    proc = None
    try:
        data = root / "data"
        data.mkdir()
        share, live, formal = new_share(root)
        arc_html = "<!doctype html><html><body><h1>历史报告标记</h1></body></html>"
        canon_html = "<!doctype html><html><body><h1>当前报告标记</h1></body></html>"
        arc = formal / "SOH分析报告_10-1_vs_10-2_20261028_100000.html"
        arc.write_text(arc_html, encoding="utf-8")
        canon = live / "SOH分析报告_10-1_vs_10-2.html"
        canon.write_text(canon_html, encoding="utf-8")
        # 两种"名字对但位置不对"：共享目录根 / 报告目录的子目录
        (share / "SOH分析报告_10-9_20261029_143000.html").write_text(
            "<html>根目录</html>", encoding="utf-8")
        (live / "子目录").mkdir()
        (live / "子目录" / "SOH分析报告_10-8_20261029_143000.html").write_text(
            "<html>子目录</html>", encoding="utf-8")
        (live / "报告渲染模板.html").write_text("<html>模板</html>", encoding="utf-8")

        port = free_port()
        base = f"http://127.0.0.1:{port}"
        proc = start_server(port, data, share)
        if not wait_up(base, proc):
            c.ok(False, "console 子进程起不来（后面的用例没法跑）", "")
            return

        code, hdrs, body = get_full(base + raw_url(arc.name))
        c.ok(code == 200, "历史归档 → 200", str(code))
        c.ok("历史报告标记" in body, "发出来的是**历史那份**的内容（不是最新的）",
             body[:120])
        c.ok((hdrs.get("Content-Type") or "").startswith("text/html"),
             "Content-Type 是 text/html", str(hdrs.get("Content-Type")))
        c.ok("attachment" not in (hdrs.get("Content-Disposition") or ""),
             "直开不带 attachment 头")

        code, hdrs, body = get_full(base + raw_url(arc.name, dl=True))
        cd = urllib.parse.unquote(hdrs.get("Content-Disposition") or "")
        c.ok(code == 200 and "attachment" in cd,
             "★ dl=1 → 下载头", str(code) + " " + cd)
        c.ok(arc.name in cd, "下载文件名就是那个归档名", cd)
        c.ok("历史报告标记" in body, "下载与直开是同一份内容")

        code, _, body = get_full(base + raw_url(canon.name))
        c.ok(code == 200 and "当前报告标记" in body,
             "canonical 名字也能直开（同一份内容的另一个入口）", str(code))

        code, _, _ = get_full(base + raw_url("SOH分析报告_10-1_vs_10-2_20200101_000000.html"))
        c.ok(code == 404, "不存在的归档 → 404", str(code))

        code, _, _ = get_full(base + "/report/raw")
        c.ok(code == 400, "★ name 为空 → 400", str(code))
        for badname in ("../x.html", "a/b.html", "a\\b.html",
                        "SOH分析报告_10-1_vs_10-2_20261028_100000.html/../../x",
                        "报告渲染模板.html", "notes.txt"):
            code, _, _ = get_full(base + raw_url(badname))
            c.ok(code == 400, f"★ 坏名字被拒（400）：{badname}", str(code))

        code, _, _ = get_full(base + raw_url("SOH分析报告_10-9_20261029_143000.html"))
        c.ok(code == 404, "★★ 名字对但不在报告目录 → 404（不能拿 name 读共享目录里任意文件）",
             str(code))
        code, _, _ = get_full(base + raw_url("SOH分析报告_10-8_20261029_143000.html"))
        c.ok(code == 404, "★ 报告目录**子目录**里的同名文件也不发（只认顶层）", str(code))
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=6)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# ⑤ 接线：report_start 起任务前真的调了归档
# ---------------------------------------------------------------------------
def test_start_wiring(c: Checker) -> None:
    print(BAR)
    print("⑤ report_start：起任务前真的留了一份历史（函数写了没人用会在这里红）")
    print(BAR)
    if not shutil.which("bash"):
        print("  SKIP  本机没有 bash（盒子上才有），跳过接线用例")
        return
    root = Path(tempfile.mkdtemp(prefix="rep_hist_start_"))
    try:
        data = root / "data"
        data.mkdir()
        lines = []
        for ch, tid in (("27-188-10-1", "447"), ("27-188-10-2", "448")):
            d = data / f"channel={ch}" / f"testid={tid}"
            d.mkdir(parents=True)
            lines.append(json.dumps({
                "key": f"{ch}|{tid}", "channel": ch, "devtype": 27, "devid": 188,
                "testid": tid, "barcode": "", "upload_complete": True,
                "collected_at": "2026-12-16T00:00:00", "dir": str(d),
                "soh": {"available": True, "cycle_count": 10},
            }, ensure_ascii=False))
        (data / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        ds_a = "neware_bts_188:27-188-10-1:447"
        ds_b = "neware_bts_188:27-188-10-2:448"
        share, live, formal = new_share(root)
        sentinel = share / "sentinel.txt"
        script = share / "换通道出报告.sh"
        # 假入口脚本：只留一个"我跑过了"的痕迹就退出（绝不碰真数据/模型）
        script.write_bytes(b"#!/bin/sh\ntouch sentinel.txt\nexit 0\n")
        try:
            os.chmod(script, 0o755)
        except OSError:
            pass
        html = "<!doctype html><html><body><h1>起任务前那份</h1></body></html>"
        canon = live / "SOH分析报告_188-10-1t447_vs_188-10-2t448.html"
        canon.write_text(html, encoding="utf-8")

        ok, msg = console.report_start(data, share, ds_a, ds_b)
        c.ok(ok is True, "起任务成功（假入口脚本）", msg)
        c.ok(canon.is_file() and canon.read_text(encoding="utf-8") == html,
             "canonical 没被删、没被改写")
        arcs = [p for p in formal.glob("SOH分析报告_188-10-1t447_vs_188-10-2t448_*.html")
                if re.search(r"_\d{8}_\d{6}(?:~\d+)?\.html$", p.name)]
        c.ok(len(arcs) == 1, "★ report_start 真的在起任务前归档了（1 份）",
             str([p.name for p in arcs]))
        if arcs:
            c.ok(arcs[0].read_text(encoding="utf-8") == html,
                 "归档内容 = 起任务前那份 canonical")
            c.ok(arcs[0].parent.name != console.REPORT_TASK_DIR,
                 "归档没有落在会被新任务重建的目录里")
        for _ in range(50):
            if sentinel.exists():
                break
            time.sleep(0.1)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main() -> int:
    c = Checker()
    test_archive(c)
    test_link(c)
    test_render(c)
    test_route(c)
    test_start_wiring(c)
    return c.report()


if __name__ == "__main__":
    sys.exit(main())
