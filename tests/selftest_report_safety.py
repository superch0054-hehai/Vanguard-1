#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告链路的"安全网"离线测试：失败时**不许**把旧 AI 段留在包里 + 停滞提示。

为什么单列一套（而不是塞进 selftest_report）：
  这两件事都属于"从结果上看不出来"的那一类 —— 报告照样生成、页面照样刷新，
  但内容是**新数据 + 旧 AI 判断**，或者"明明卡住了页面却说在写"。所以断言要盯住
  "失败路径的副作用"，而不只是成功路径的输出。

覆盖：
  ① write_ai_sections.invalidate_ai_paragraphs
     - AI 段被移出 段落/、进了 _stale_ai/<时间戳>/；程序段一根汗毛都不动；
     - _ai_failed.json 里能读到 reason / blocks / at / archived_to；
     - 重复调用不报错；传程序段名字（S01）不会删程序段；dict / list 两种入参都认。
  ② console.report_state 的停滞字段
     - running + 日志 mtime 10 分钟前 → stalled=True、stalled_for_s>=300、有提示；
     - 日志刚更新 → stalled=False；
     - state=done（或日志已写 [DONE]）时，不因旧日志误报 stalled。
  ③ 静态接线
     - 进度页 HTML 有 aistall 容器、页面脚本文案含「已等待模型」；
     - write_ai_sections 的各个失败分支都调了 invalidate_ai_paragraphs（读源码断言）。

    python selftest_report_safety.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from _bootstrap import (ROOT, TEST_DIR, TMP, APP_DIR, SCRIPTS_DIR,
                        SCAFFOLD_DIR, MODEL_OPS_DIR, ASSETS_DIR, DONGHUA_DIR)  # noqa: E402

HERE = ROOT
SCAFFOLD = SCAFFOLD_DIR
sys.path.insert(0, str(SCAFFOLD))
sys.path.insert(0, str(HERE))

import console          # noqa: E402  （import 时会把 ui_ai.bind 好）
import ui_ai            # noqa: E402
import write_ai_sections as W   # noqa: E402

BAR = "=" * 72


class Checker:
    def __init__(self) -> None:
        self.passed, self.failed = 0, []

    def ok(self, cond, label, extra=""):
        if cond:
            self.passed += 1
            print("  PASS  " + label)
        else:
            self.failed.append(label)
            print("  FAIL  " + label + (f"   <- {extra}" if extra else ""))

    def report(self) -> int:
        print(f"\n通过 {self.passed} 项，失败 {len(self.failed)} 项")
        for f in self.failed:
            print("  -", f)
        return 1 if self.failed else 0


def _ai_block() -> str:
    """AI_BLOCKS 的第一个块（不写死块号 —— 清单只有一处出处）。"""
    return str(list(W.AI_BLOCKS)[0])


def test_invalidate(c: Checker) -> None:
    """失败路径的核心：旧 AI 段必须离开 `段落/`，程序段必须留下。"""
    print(BAR); print("① write_ai_sections.invalidate_ai_paragraphs"); print(BAR)
    tmp = Path(tempfile.mkdtemp(prefix="report_safety_"))
    try:
        pkg = tmp / "pkg"
        par = pkg / "段落"
        par.mkdir(parents=True)
        ai1, ai2 = _ai_block(), str(list(W.AI_BLOCKS)[1])
        (par / f"{ai1}.txt").write_text("上一轮 AI 写的第一段\n", encoding="utf-8")
        (par / f"{ai2}.txt").write_text("上一轮 AI 写的第二段\n", encoding="utf-8")
        # 程序段（S01 不在 AI_BLOCKS 里）—— 它必须**原样留着**
        (par / "S01.txt").write_text("程序段：由 compose_paragraphs 写\n", encoding="utf-8")

        moved = W.invalidate_ai_paragraphs(pkg, [ai1], "调模型失败：TimeoutError")
        c.ok(moved == [ai1], "AI 段被移走并返回块名", str(moved))
        c.ok(not (par / f"{ai1}.txt").exists(), "★ 该 AI 段已不在 段落/（渲染会报缺失）")
        c.ok((par / f"{ai2}.txt").exists(), "没点名的 AI 段不动")
        c.ok((par / "S01.txt").exists(), "★★ 程序段一根汗毛都没动")
        stale = list((pkg / "_stale_ai").glob(f"*/{ai1}.txt"))
        c.ok(len(stale) == 1 and stale[0].read_text(encoding="utf-8").startswith("上一轮 AI"),
             "旧 AI 段是**归档**（内容还在 _stale_ai/ 里，可回看）", str(stale))
        info_p = pkg / "_ai_failed.json"
        c.ok(info_p.exists(), "_ai_failed.json 落盘")
        info = json.loads(info_p.read_text(encoding="utf-8"))
        c.ok(info.get("reason") == "调模型失败：TimeoutError", "失败原因写清了", str(info))
        c.ok(info.get("blocks") == [ai1], "_ai_failed.json 记了被移走的块", str(info.get("blocks")))
        c.ok(bool(info.get("at")) and bool(info.get("archived_to")),
             "at / archived_to 都在（没有它们就查不到归档去了哪）", str(info))
        c.ok((pkg / info["archived_to"]).is_dir(), "archived_to 指向真实存在的目录",
             str(info.get("archived_to")))

        # 重复调用：文件已经不在 → 什么都不移，但不许抛异常
        again = W.invalidate_ai_paragraphs(pkg, [ai1], "重复调用")
        c.ok(again == [] and (par / "S01.txt").exists(), "重复调用不报错、程序段照旧",
             str(again))

        # 传程序段名字：白名单必须挡住（否则会删掉一整节程序段）
        nothing = W.invalidate_ai_paragraphs(pkg, ["S01"], "故意传错")
        c.ok(nothing == [] and (par / "S01.txt").exists(),
             "★★ 传不在 AI_BLOCKS 的名字 → 绝不删程序段", str(nothing))

        # dict 入参（_write_sections 的重写分支传的就是 dict）
        moved2 = W.invalidate_ai_paragraphs(pkg, {ai2: ["坏"]}, "最终校验未过")
        c.ok(moved2 == [ai2] and not (par / f"{ai2}.txt").exists(),
             "dict 入参取键、只移点名的块", str(moved2))
        info2 = json.loads(info_p.read_text(encoding="utf-8"))
        c.ok(info2.get("reason") == "最终校验未过", "第二次调用会更新失败原因",
             str(info2.get("reason")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _write_state(root: Path, state: dict) -> Path:
    """按 console.report_paths 的布局造一份状态+日志。data_dir = root/data（logs 在 root/logs）。"""
    data_dir = root / "data"
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / console.REPORT_STATE_NAME).write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8")
    log_p = logs / console.REPORT_LOG_NAME
    if not log_p.exists():
        log_p.write_text("── ① 重建任务包\n正在跑…\n", encoding="utf-8")
    return data_dir


def test_stall(c: Checker) -> None:
    """console.report_state：running + 日志很久没更新 → 停滞提示；别的状态不许误报。"""
    print(BAR); print("② console.report_state 停滞检测"); print(BAR)
    tmp = Path(tempfile.mkdtemp(prefix="report_stall_"))
    try:
        root = tmp / "a"
        data_dir = _write_state(root, {"state": "running", "pid": os.getpid(),
                                       "ch_a": "10-1", "ch_b": "10-2"})
        log_p = root / "logs" / console.REPORT_LOG_NAME
        old = time.time() - 10 * 60
        os.utime(log_p, (old, old))

        st = console.report_state(data_dir)
        c.ok(st.get("state") == "running", "仍是 running（停滞只是提示、不改状态）", str(st))
        c.ok(st.get("stalled") is True, "★ 10 分钟没更新 → stalled=True", str(st))
        c.ok(int(st.get("stalled_for_s") or 0) >= 300,
             "stalled_for_s 至少 300 秒（阈值 REPORT_STALL_S）", str(st.get("stalled_for_s")))
        c.ok("分钟没更新" in str(st.get("stall_hint") or "")
             and "等模型排队" in str(st.get("stall_hint") or ""),
             "stall_hint 是人话（说清「多久没动 + 可能在等模型」）",
             str(st.get("stall_hint")))

        # /report/status 的组装也要能带出这些字段（它不能因此报错）
        full = console.report_status(data_dir, None)
        c.ok(full.get("stalled") is True and "stage" in full and "lines" in full,
             "/report/status 组装后 stalled 仍在、其余字段照旧", str(full.get("stalled")))

        # 日志刚写过 → 不再停滞
        now = time.time()
        os.utime(log_p, (now, now))
        st2 = console.report_state(data_dir)
        c.ok(st2.get("stalled") is False and int(st2.get("stalled_for_s") or 0) == 0,
             "★ 日志刚更新 → stalled=False / 0 秒", str(st2))

        # state=done + 旧日志：绝不能被旧日志"吓"成停滞
        root2 = tmp / "b"
        data_dir2 = _write_state(root2, {"state": "done", "pid": os.getpid(), "rc": "0"})
        log2 = root2 / "logs" / console.REPORT_LOG_NAME
        os.utime(log2, (old, old))
        st3 = console.report_state(data_dir2)
        c.ok(st3.get("state") == "done" and st3.get("stalled") is not True,
             "★ state=done → 不因旧日志报 stalled", str(st3))

        # running + 日志里已经写了 [DONE]：状态收到 done，也不该带停滞提示
        root3 = tmp / "c"
        data_dir3 = _write_state(root3, {"state": "running", "pid": os.getpid()})
        log3 = root3 / "logs" / console.REPORT_LOG_NAME
        log3.write_text("── ⑤ 渲染\n[DONE] rc=0\n", encoding="utf-8")
        os.utime(log3, (old, old))
        st4 = console.report_state(data_dir3)
        c.ok(st4.get("state") == "done" and st4.get("stalled") is not True,
             "★ 日志已收尾（[DONE]）→ 按 done，不套旧日志的停滞提示", str(st4))

        # idle（没有状态文件）照旧
        st5 = console.report_state(tmp / "nope")
        c.ok(st5 == {"state": "idle"} and st5.get("stalled") is None,
             "没有状态文件 → idle（不新增字段、也不报错）", str(st5))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_static_wiring(c: Checker) -> None:
    """静态接线：页面有提示容器/文案；失败分支真的调了作废函数。"""
    print(BAR); print("③ 静态接线（进度页 / 失败分支）"); print(BAR)
    tmp = Path(tempfile.mkdtemp(prefix="report_static_"))
    try:
        html = ui_ai.render_ai_run(tmp, None, {"a": "10-1", "b": "10-2"}).decode("utf-8")
        c.ok("id='aistall'" in html, "★ 进度页有 aistall 提示容器")
        c.ok("已等待模型" in html, "★ 页面脚本文案含「已等待模型」")
        c.ok("function aiStall(" in html and "st.stalled" in html,
             "aiStall() 真按服务端的 stalled 判断（不是恒定显示）")
        c.ok(".aistall[hidden]" in html, "隐藏样式在（否则 hidden 会被 display 盖掉）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    src = (SCAFFOLD / "write_ai_sections.py").read_text(encoding="utf-8")
    c.ok("def invalidate_ai_paragraphs(" in src, "作废函数是模块级（便于单测）")
    # 每条失败分支**整行**钉住：只查函数名/原因串各自存在，等于没测（两处可以互不相干）。
    for call, label in (
            ('invalidate_ai_paragraphs(pkg, AI_BLOCKS, "租约等待失败")',
             "租约失败（LeaseBusy → rc=2）"),
            ('invalidate_ai_paragraphs(pkg, AI_BLOCKS, f"调模型失败：{type(e).__name__}")',
             "调模型抛异常"),
            ('invalidate_ai_paragraphs(pkg, AI_BLOCKS, "模型输出解析失败")',
             "parse_blocks 失败"),
            ('invalidate_ai_paragraphs(pkg, missing, "模型没有返回这些段落")',
             "模型漏返回段"),
            ('invalidate_ai_paragraphs(pkg, bad_bids or todo, "最终校验未过")',
             "最终校验未过"),
            ('invalidate_ai_paragraphs(pkg, repair, "重写时租约等待失败")',
             "回灌重写时租约失败"),
            ('invalidate_ai_paragraphs(pkg, repair, f"重写调用失败：{type(e).__name__}")',
             "回灌重写调用失败")):
        c.ok(call in src, f"★ {label}分支调了 invalidate_ai_paragraphs", call)
    # 失败分支的调用次数：7 处（上面每一条各一处）
    c.ok(src.count("invalidate_ai_paragraphs(pkg") >= 7,
         "★ 所有失败路径都接上了作废动作（≥7 处）",
         str(src.count("invalidate_ai_paragraphs(pkg")))


def main() -> int:
    c = Checker()
    test_invalidate(c)
    print()
    test_stall(c)
    print()
    test_static_wiring(c)
    print()
    return c.report()


if __name__ == "__main__":
    raise SystemExit(main())
