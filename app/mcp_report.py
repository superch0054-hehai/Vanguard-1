from __future__ import annotations

import json
import time
from pathlib import Path

import data_contract
import paths
import report_datasets
from mcp_core import ToolResult

PENDING_NAME = "待确认报告.json"


def pending_path(root: Path) -> Path:
    return paths.LOGS_DIR / PENDING_NAME


def read_pending(root: Path) -> dict:
    try:
        d = json.loads(pending_path(root).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) and d.get("ds_a") and d.get("ds_b") else {}


def write_pending(root: Path, rec: dict) -> None:
    p = pending_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")


def clear_pending(root: Path) -> None:
    try:
        pending_path(root).unlink()
    except OSError:
        pass


def tool_request_report(root: Path, ds_a: str, ds_b: str,
                        ds_c: str = "", ds_d: str = "") -> ToolResult:
    """登记一条按具体数据集生成报告的请求（不启动任何东西），等人在页面上确认。"""
    vals = {"长循环·实验样": ds_a, "长循环·对比样": ds_b,
            "倍率·实验样": ds_c, "倍率·对比样": ds_d}
    vals = {k: str(v or "").strip() for k, v in vals.items()}
    miss = [k for k, v in vals.items() if not v]
    if miss:
        text = (f"报告要**四份**具体数据集（两条对）：{'、'.join(miss)} 还没给。"
                "请先用 lab_query_datasets / lab_list_datasets 查到 dataset_id，"
                "再按长循环 a/b、倍率 c/d 传入。")
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "INVALID_ARGUMENT",
                                                "message": "缺少数据集：" + "、".join(miss)}})
    given = list(vals.values())
    bad_fmt = [x for x in given if not data_contract.is_valid_dataset_id(x)]
    if bad_fmt:
        text = (f"必须传具体数据集的 dataset_id（如 neware_bts_188:27-188-10-1:247），"
                f"不能只传通道名：{'、'.join(bad_fmt)}。")
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "INVALID_ARGUMENT",
                                                "message": "不是合法 dataset_id：" + "、".join(bad_fmt)}})
    dup = sorted({x for x in given if given.count(x) > 1})
    if dup:
        text = f"四份数据集里 {'、'.join(dup)} 重复了 —— 每条对的实验样与对比样要是不同的数据集。"
        return ToolResult(text, meta={"ok": False,
                                      "error": {"code": "INVALID_ARGUMENT",
                                                "message": "数据集重复：" + "、".join(dup)}})
    found = {}
    for did in given:
        item = report_datasets.find(Path(root), did)
        if item is None or not item.get("dir_exists"):
            return ToolResult(
                f"找不到数据集 {did}。请先用 lab_query_datasets 查可用的 dataset_id。",
                meta={"ok": False, "error": {"code": "UNKNOWN_DATASET",
                                             "message": "没有数据集：" + did}})
        if isinstance(item.get("cycles"), int) and item["cycles"] == 0:
            return ToolResult(
                f"数据集 {did} 还没有跑出任何一圈，不能出报告。",
                meta={"ok": False, "error": {"code": "INVALID_ARGUMENT",
                                             "message": "0 圈数据集：" + did}})
        found[did] = item
    unfinished = [found[x]["name"] for x in given if found[x].get("unfinished")]
    names = {role: found[did]["name"] for role, did in zip(vals, given)}
    write_pending(root, {
        "ds_a": vals["长循环·实验样"], "ds_b": vals["长循环·对比样"],
        "ds_c": vals["倍率·实验样"], "ds_d": vals["倍率·对比样"],
        "names_a": names["长循环·实验样"], "names_b": names["长循环·对比样"],
        "names_c": names["倍率·实验样"], "names_d": names["倍率·对比样"],
        "unfinished": unfinished,
        "requested_at": time.strftime("%Y-%m-%d %H:%M:%S"), "source": "agent",
    })
    text = (f"已把请求交给平台：{names['长循环·实验样']} vs {names['长循环·对比样']}（长循环）"
            f"＋ {names['倍率·实验样']} vs {names['倍率·对比样']}（倍率），共四份数据集。"
            f"**这还没有开始跑** —— 请让使用者在页面上点「开始生成」来确认；"
            f"在确认之前不要说报告已经开始或已经生成。")
    return ToolResult(text, meta={"dataset_ids": given})
