from __future__ import annotations

import json
import time
from pathlib import Path

import paths
from mcp_core import ToolResult
from mcp_datasets import _dataset_meta_for_path

# ---------------------------------------------------------------------------
# 「待确认」的生成报告请求 —— ★ 这个工具**自己什么都不做**，只登记
#
#   ★ 边界（本项目的红线）：agent 永远启动不了任何东西。
#     它只能说"我想请你出这份报告"，把**通道与请求时间**写进一个小文件；
#     真正开跑只有一条路：人在页面上点「开始生成」→ 走 `console.report_start`
#     （与首页浮层、POST /ai/run 完全同一条校验过的路）。
#   ★ 为什么不用 QwenPaw 的 ask 闸门：实测它会**阻塞等 300 秒**然后拒绝，
#     而我们的问答只等 180 秒 —— 演示时会先卡住再报"连不上"（见 docs §14.6）。
PENDING_NAME = "待确认报告.json"          # 与 报告生成.json 同目录（<data_dir>.parent/logs/）


def pending_path(root: Path) -> Path:
    return paths.LOGS_DIR / PENDING_NAME


def read_pending(root: Path) -> dict:
    """当前有没有待确认的请求？坏文件当没有（页面上宁可少一条提示，也不能崩）。"""
    try:
        d = json.loads(pending_path(root).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) and d.get("ch_a") and d.get("ch_b") else {}


def write_pending(root: Path, rec: dict) -> None:
    p = pending_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")


def clear_pending(root: Path) -> None:
    try:
        pending_path(root).unlink()
    except OSError:
        pass


def tool_request_report(root: Path, ch_a: str, ch_b: str,
                        ch_c: str = "", ch_d: str = "") -> ToolResult:
    """登记一条"请平台生成报告"的请求（**不启动任何东西**），等人在页面上确认。

    ★ **一份报告要四颗通道**（两条对）——与首页那个"确认这次对比的四个通道"浮层一致：
        · a/b = 长循环那对（实验样 / 对比样）
        · c/d = 倍率那对（实验样 / 对比样）
      ⚠ 少给 c/d 会出一份**没有倍率那对**的报告（"倍率"那节全是"数据未到"），
        而**验收闸门抓不到**（它不是占位符）—— 2026-10-16 我用两通道试过，
        真机上就出了这么一份，用户一眼看出来的。所以这里**必须四颗**。

    通道必须真存在（拿 manifest 校验）——不能让 agent 编一个通道名，
    让人在一个不存在的对比上点确认；四颗还不能重复。

    ★ 校验失败**仍是正常文本返回**（`isError=false`），只是 meta 里 `ok=false` +
      短 error；正文与改造前逐字一致。
    """
    import dataset_info as console
    vals = {"长循环·实验样": ch_a, "长循环·对比样": ch_b,
            "倍率·实验样": ch_c, "倍率·对比样": ch_d}
    vals = {k: str(v or "").strip() for k, v in vals.items()}
    miss = [k for k, v in vals.items() if not v]
    if miss:
        text = (f"报告要**四颗**通道（两条对）：{'、'.join(miss)} 还没给。"
                f"长循环那对是 a/b、倍率那对是 c/d，比如 10-1 / 10-2 / 10-3 / 10-4。")
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "INVALID_ARGUMENT",
                                                "message": "缺少通道：" + "、".join(miss)}})
    given = list(vals.values())
    dup = sorted({x for x in given if given.count(x) > 1})
    if dup:
        text = f"四颗通道里 {'、'.join(dup)} 重复了 —— 每条对的实验样与对比样要是**不同的**电芯。"
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "INVALID_ARGUMENT",
                                                "message": "通道重复：" + "、".join(dup)}})
    recs = console.load_manifest(root)
    known = sorted({console.short_channel(str(r.get("channel") or "")) for r in recs})
    bad = [x for x in given if x not in known]
    if bad:
        text = (f"没有通道 {'、'.join(bad)}。本实验室目前在用的通道是："
                f"{'、'.join(known) if known else '（一份数据都还没有）'}。")
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "UNKNOWN_CHANNEL",
                                                "message": "没有通道：" + "、".join(bad)}})
    # 四颗通道各自**当前最新**数据集的 id（找不到就跳过 —— 按计划不因此让请求失败）。
    dataset_ids = []
    for short in given:
        ids = _dataset_meta_for_path(recs, short, console.latest_dataset(root, short)).get(
            "dataset_ids") or []
        if ids:
            dataset_ids.append(ids[0])
    write_pending(root, {"ch_a": vals["长循环·实验样"], "ch_b": vals["长循环·对比样"],
                         "ch_c": vals["倍率·实验样"], "ch_d": vals["倍率·对比样"],
                         "requested_at": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "agent"})
    text = (f"已把请求交给平台：{vals['长循环·实验样']} vs {vals['长循环·对比样']}（长循环）"
            f"＋ {vals['倍率·实验样']} vs {vals['倍率·对比样']}（倍率），共四颗。"
            f"**这还没有开始跑** —— 请让使用者在页面上点「开始生成」来确认；"
            f"在确认之前不要说报告已经开始或已经生成。")
    return ToolResult(text, meta={"dataset_ids": dataset_ids})
