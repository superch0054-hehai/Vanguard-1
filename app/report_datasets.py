"""报告用数据集目录：UI 选择、校验与产物命名共用这一份。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import data_contract

ROLE_KEYS = ("a", "b", "c", "d")
ROLE_LABELS = {
    "a": "长循环 · 实验样",
    "b": "长循环 · 对比样",
    "c": "倍率 · 实验样",
    "d": "倍率 · 对比样",
}
_SAFE_TAG = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_.-]*$")


def _short_channel(channel: str) -> str:
    parts = str(channel or "").split("-")
    return "-".join(parts[-2:]) if len(parts) >= 2 else str(channel or "")


def _progress(ddir: Path | None) -> dict[str, Any]:
    if ddir is None:
        return {}
    try:
        payload = json.loads((Path(ddir) / "progress.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _dir_for(root: Path, rec: dict[str, Any]) -> Path | None:
    import dataset_info

    try:
        found = dataset_info.find_dataset_dirs(Path(root), rec)
    except (OSError, TypeError, ValueError):
        found = None
    if found is not None and found.is_dir():
        return found
    channel = str(rec.get("channel") or "")
    testid = str(rec.get("testid") or "")
    if not channel or not testid:
        return None
    for base in (Path(root) / "live", Path(root)):
        cand = base / f"channel={channel}" / f"testid={testid}"
        try:
            if cand.resolve().is_relative_to(Path(root).resolve()) and cand.is_dir():
                return cand
        except OSError:
            continue
    return None


def _cycles_of(rec: dict[str, Any]) -> int | None:
    soh = rec.get("soh")
    if not isinstance(soh, dict):
        return None
    value = soh.get("cycle_count")
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _item_from_record(root: Path, rec: dict[str, Any]) -> dict[str, Any] | None:
    did = data_contract.dataset_id_for_record(rec)
    parsed = data_contract.parse_dataset_id(did)
    if not parsed:
        return None
    ddir = _dir_for(root, rec)
    progress = _progress(ddir)
    if isinstance(progress.get("finished"), bool):
        finished = bool(progress["finished"])
    elif "upload_complete" in rec:
        finished = bool(rec.get("upload_complete"))
    else:
        finished = True
    channel = parsed["channel"]
    testid = parsed["testid"]
    short = _short_channel(channel)
    barcode = str(rec.get("barcode") or "").strip()
    name = barcode or f"{short} / {testid}"
    cycles = _cycles_of(rec)
    collected_at = str(rec.get("collected_at") or "")
    return {
        "dataset_id": did,
        "instrument_id": parsed["instrument_id"],
        "channel": channel,
        "short_channel": short,
        "testid": testid,
        "barcode": barcode,
        "name": name,
        "finished": finished,
        "unfinished": not finished,
        "status": "已结束" if finished else "进行中",
        "cycles": cycles,
        "collected_at": collected_at,
        "version": data_contract.content_version(rec),
        "dir_exists": ddir is not None,
    }


def _bucket_only_items(root: Path) -> list[dict[str, Any]]:
    root = Path(root)
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, Any]] = []
    for base in (root / "live", root):
        if not base.is_dir():
            continue
        for chan_dir in sorted(base.glob("channel=*")):
            channel = chan_dir.name.split("=", 1)[1]
            for tid_dir in sorted(chan_dir.glob("testid=*")):
                testid = tid_dir.name.split("=", 1)[1]
                if not tid_dir.is_dir() or (channel, testid) in seen:
                    continue
                seen.add((channel, testid))
                parts = channel.split("-")
                devtype = int(parts[0]) if len(parts) == 4 and parts[0].isdigit() else None
                devid = int(parts[1]) if len(parts) == 4 and parts[1].isdigit() else None
                instrument = data_contract.instrument_for_channel(
                    channel, devtype=devtype, devid=devid)
                did = data_contract.make_dataset_id(instrument, channel, testid)
                if not data_contract.is_valid_dataset_id(did):
                    continue
                progress = _progress(tid_dir)
                finished = (bool(progress["finished"])
                            if isinstance(progress.get("finished"), bool) else False)
                short = _short_channel(channel)
                out.append({
                    "dataset_id": did,
                    "instrument_id": instrument,
                    "channel": channel,
                    "short_channel": short,
                    "testid": testid,
                    "barcode": "",
                    "name": f"{short} / {testid}",
                    "finished": finished,
                    "unfinished": not finished,
                    "status": "已结束" if finished else "进行中",
                    "cycles": None,
                    "collected_at": str(progress.get("updated_at") or ""),
                    "version": str(progress.get("updated_at") or ""),
                    "dir_exists": True,
                })
    return out


def catalog(root: Path, instrument_id: str | None = None) -> list[dict[str, Any]]:
    """列出可选数据集；manifest 记录优先，再补只有桶目录的新测试。"""
    import dataset_info

    try:
        recs = dataset_info.load_manifest(Path(root))
    except (OSError, ValueError, TypeError):
        recs = []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rec in recs:
        try:
            item = _item_from_record(Path(root), rec)
        except (OSError, TypeError, ValueError):
            item = None
        if not item or item["dataset_id"] in seen:
            continue
        seen.add(item["dataset_id"])
        items.append(item)
    try:
        extra = _bucket_only_items(Path(root))
    except OSError:
        extra = []
    for item in extra:
        if item["dataset_id"] not in seen:
            seen.add(item["dataset_id"])
            items.append(item)
    if instrument_id:
        items = [x for x in items if x["instrument_id"] == instrument_id]
    items.sort(key=lambda x: (str(x.get("collected_at") or ""),
                              int(x["testid"]) if str(x["testid"]).isdigit() else 0),
               reverse=True)
    return items


def find(root: Path, dataset_id: str) -> dict[str, Any] | None:
    if not data_contract.is_valid_dataset_id(dataset_id):
        return None
    return _resolve_uncatalogued(Path(root), dataset_id)


def _resolve_uncatalogued(root: Path, dataset_id: str) -> dict[str, Any] | None:
    parsed = data_contract.parse_dataset_id(dataset_id)
    if not parsed:
        return None
    import dataset_info

    try:
        rec, ddir = dataset_info.resolve_dataset(root, dataset_id)
    except OSError:
        return None
    if ddir is None or not Path(ddir).is_dir():
        return None
    if isinstance(rec, dict):
        return _item_from_record(root, rec)
    progress = _progress(Path(ddir))
    finished = (bool(progress["finished"])
                if isinstance(progress.get("finished"), bool) else False)
    short = _short_channel(parsed["channel"])
    return {
        "dataset_id": dataset_id,
        "instrument_id": parsed["instrument_id"],
        "channel": parsed["channel"],
        "short_channel": short,
        "testid": parsed["testid"],
        "barcode": "",
        "name": f"{short} / {parsed['testid']}",
        "finished": finished,
        "unfinished": not finished,
        "status": "已结束" if finished else "进行中",
        "cycles": None,
        "collected_at": str(progress.get("updated_at") or ""),
        "version": str(progress.get("updated_at") or ""),
        "dir_exists": True,
    }


def option_label(item: dict[str, Any]) -> str:
    cycles = item.get("cycles")
    cyc = f"{cycles} 圈" if isinstance(cycles, int) else "圈数未知"
    barcode = str(item.get("barcode") or "").strip()
    name = barcode or item.get("name") or item.get("dataset_id")
    stamp = str(item.get("collected_at") or "").replace("T", " ")[:16]
    base = f"{item.get('short_channel')} / {item.get('testid')}"
    parts = [str(name)] if str(name) != base else []
    parts += [base, str(item.get("status") or ""), cyc]
    if stamp:
        parts.append(stamp)
    return " · ".join(x for x in parts if x)


def dataset_tag(value: str) -> str:
    """文件名/链接里的短标识：dataset_id → 188-10-1t263；旧通道名原样返回。"""
    parsed = data_contract.parse_dataset_id(value)
    if not parsed:
        token = str(value or "").strip()
        return token if _SAFE_TAG.fullmatch(token) else ""
    inst = parsed["instrument_id"]
    suffix = inst.rsplit("_", 1)[-1] if "_" in inst else inst
    short = _short_channel(parsed["channel"])
    tag = f"{suffix}-{short}t{parsed['testid']}"
    return tag if _SAFE_TAG.fullmatch(tag) else ""


def is_safe_segment(value: str) -> bool:
    return bool(_SAFE_TAG.fullmatch(str(value or "")))


def device_cards(root: Path) -> list[dict[str, Any]]:
    """报告入口的设备卡片：来自设备注册表 + 报告能力，不写死前端。"""
    import instruments
    import paths

    try:
        specs = instruments.load_registry(Path(paths.CONFIG_DIR) / "devices.json")
    except Exception:  # noqa: BLE001 - 注册表坏了也让页面能开，只是不列设备
        specs = []
    cards: list[dict[str, Any]] = []
    for spec in specs:
        items = catalog(root, instrument_id=spec.instrument_id)
        supported = spec.kind == "neware_bts"
        if not supported:
            reason = "暂不支持统一报告生成"
        elif not items:
            reason = "还没有可用数据集"
        else:
            reason = ""
        cards.append({
            "instrument_id": spec.instrument_id,
            "label": spec.label or spec.instrument_id,
            "description": {
                "neware_bts": "选择该设备下的具体数据集生成 SOH 对比报告",
            }.get(spec.kind, ""),
            "dataset_count": len(items),
            "supported": supported,
            "selectable": supported and bool(items),
            "reason": reason,
            "href": f"/neware/reports/new?instrument={spec.instrument_id}",
        })
    cards.append({
        "instrument_id": "donghua",
        "label": "东华 DH7006B",
        "description": "电化学表征数据（CV / EIS / LSV）",
        "dataset_count": 0,
        "supported": False,
        "selectable": False,
        "reason": "暂未接入统一报告生成",
        "href": "",
    })
    return cards
