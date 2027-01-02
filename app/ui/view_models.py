"""前端视图模型：只读聚合，不写数据、不连设备。

页面只消费这里的结果；坏文件/缺文件一律降级，不抛异常。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

LIVE_CHANNELS = ("27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4",
                 "27-188-10-5", "27-188-10-6", "27-188-10-7", "27-188-10-8")


def _console():
    import dataset_info
    return dataset_info


def _reports():
    import reports_service
    return reports_service


def _ui_ai():
    import ui_ai
    return ui_ai


def short_channel(key: str) -> str:
    try:
        return _console().short_channel(key)
    except Exception:
        return str(key or "").split("-")[-1] or "—"


def snapshots(root: Path, instrument_id: str | None = None) -> list[dict]:
    try:
        import grid_live
        rows = grid_live.read_snapshots(Path(root), instrument_id=instrument_id)
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def manifest(root: Path) -> list[dict]:
    try:
        rows = _console().load_manifest(Path(root))
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


LEGACY_INSTRUMENT_ID = "neware_bts_188"


def instrument_id_of(rec: dict) -> str:
    """这条 manifest 记录属于哪台设备。

    优先 `rec["instrument_id"]`（S2 建桶时会写进来）；没有就按 `devid` 查注册表；
    注册表也读不到时按约定 `neware_bts_<devid>` 兜底 —— **不许**把不认识的设备
    一律算成老 8 路，那样 214 的数据会出现在 8 通道的列表里。
    """
    explicit = str(rec.get("instrument_id") or "").strip()
    if explicit:
        return explicit
    try:
        devid = int(rec.get("devid"))
    except (TypeError, ValueError):
        return LEGACY_INSTRUMENT_ID
    try:
        import instruments
        import paths
        registry = Path(paths.CONFIG_DIR) / "devices.json"
        for spec in instruments.load_registry(registry):
            if spec.devid == devid:
                return spec.instrument_id
    except Exception:      # noqa: BLE001 —— 注册表坏了也不能把数据归错设备
        pass
    return f"neware_bts_{devid}"


def manifest_for(root: Path, instrument_id: str) -> list[dict]:
    """只取某台设备的数据集。两台设备的列表页各看各的，不混在一起。"""
    return [rec for rec in manifest(root)
            if instrument_id_of(rec) == instrument_id]


def all_records(root: Path, instrument_id: str | None = None) -> list[dict]:
    """manifest 记录 + 仅磁盘存在桶目录的补录记录；按设备/view 去重。"""
    out: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    def take(rec: dict) -> None:
        if not isinstance(rec, dict):
            return
        inst = str(rec.get("instrument_id") or "").strip() or instrument_id_of(rec)
        if instrument_id and inst != instrument_id:
            return
        key = (inst, str(rec.get("channel") or ""), str(rec.get("testid") or ""))
        if key in seen:
            return
        seen.add(key)
        out.append(rec)

    for rec in manifest(root):
        take(rec)
    try:
        extra = _console().bucket_only_records(Path(root))
    except Exception:  # noqa: BLE001 —— 补录失败不能让已有清单消失
        extra = []
    for rec in extra:
        take(rec)
    return out


def soh_for(root: Path, rec: dict) -> dict:
    """展示层 SOH：有桶按只读快照现算，无桶/失败回退 manifest 缓存。"""
    try:
        import soh_view
        return soh_view.display_soh(Path(root), rec)
    except Exception:  # noqa: BLE001 —— 缺失/异常时退回缓存，页面不崩
        soh = rec.get("soh") if isinstance(rec, dict) else None
        return soh if isinstance(soh, dict) else {}


def _with_soh(root: Path, rec: dict) -> dict:
    if not isinstance(rec, dict):
        return rec
    return {**rec, "soh": soh_for(root, rec)}


def status(root: Path) -> dict:
    try:
        return _console().load_status(Path(root))
    except Exception:
        return {}


def start_params(root: Path) -> dict:
    path = Path(root) / "start_params.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def human_ts(value) -> str:
    s = str(value or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[10] in ("T", " "):
        return f"{s[:10]} {s[11:16]}"
    return s or "—"


def dataset_href(rec: dict) -> str:
    return ("/neware/dataset?channel=" + quote(str(rec.get("channel") or ""), safe="")
            + "&testid=" + quote(str(rec.get("testid") or ""), safe=""))


def analysis_href(rec: dict) -> str:
    """分析页入口：ds=channel|testid（与旧看板/详情页同格式，| 编码成 %7C）。"""
    ds = f"{rec.get('channel') or ''}|{rec.get('testid') or ''}"
    return "/neware/analysis?ds=" + quote(ds, safe="")


def dataset_name(rec: dict) -> str:
    barcode = str(rec.get("barcode") or "").strip()
    if barcode:
        return barcode
    return f"{short_channel(str(rec.get('channel') or ''))} / {rec.get('testid') or '—'}"


def _sort_time(rec: dict) -> str:
    return str(rec.get("collected_at") or "")


def _retention(rec: dict):
    soh = rec.get("soh")
    if not isinstance(soh, dict) or not soh.get("available"):
        return None
    value = soh.get("capacity_retention_pct")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cycle_count(rec: dict) -> int:
    soh = rec.get("soh")
    if not isinstance(soh, dict):
        return 0
    try:
        return int(soh.get("cycle_count") or 0)
    except (TypeError, ValueError):
        return 0


def retention_note(soh) -> str:
    """保持率的界面提示：历史缓存 / 首圈差异 / 大于 100%。"""
    if isinstance(soh, dict) and soh.get("data_status") == "cached":
        return str(soh.get("data_status_note") or "历史缓存，非本次计算")
    if not isinstance(soh, dict) or not soh.get("available"):
        return ""
    try:
        if _console().retention_caveat(soh):
            return "首圈差异"
    except Exception:
        pass
    try:
        value = float(soh.get("capacity_retention_pct"))
    except (TypeError, ValueError):
        return ""
    if value > 110 or value <= 0:
        return "先看曲线"
    return ""


def reports(root: Path, share_dir) -> list[dict]:
    if not share_dir:
        return []
    try:
        ui = _ui_ai()
        dirs = ui.REPORT_DIRS
    except Exception:
        dirs = ("报告任务", "报告任务-正式数据集")
    items = []
    for name in dirs:
        folder = Path(share_dir) / name
        try:
            files = list(folder.glob("SOH分析报告*.html"))
        except OSError:
            files = []
        for path in files:
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            except OSError:
                mtime = "—"
            try:
                link = _ui_ai()._report_link(path.name)
            except Exception:
                link = "/neware/reports"
            link = str(link).replace("&amp;", "&")
            items.append({"name": path.name, "mtime": mtime, "link": link})
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


def derive_experiments(root: Path) -> list[dict]:
    """从 manifest + start_params 派生实验。

    有批次就按批次聚合；没有批次就单样本。配方不猜，未知显示“未登记”。
    """
    rows = manifest(root)
    params = start_params(root)
    snaps = {s.get("channel"): s for s in snapshots(root)}
    groups: dict[str, dict] = {}
    for raw in rows:
        rec = _with_soh(root, raw)
        channel = str(rec.get("channel") or "")
        p = params.get(channel) if isinstance(params.get(channel), dict) else {}
        batch = str((p or {}).get("batch") or "").strip()
        key = "batch:" + batch if batch else "rec:" + str(rec.get("key") or channel + "|" + str(rec.get("testid")))
        group = groups.setdefault(key, {
            "key": key, "batch": batch or "", "samples": [],
            "channels": set(), "latest": "", "retention": None, "cycles": 0,
        })
        group["samples"].append(rec)
        if channel:
            group["channels"].add(channel)
        group["latest"] = max(group["latest"], _sort_time(rec))
        ret = _retention(rec)
        if ret is not None:
            group["retention"] = ret
        group["cycles"] = max(group["cycles"], _cycle_count(rec))

    result = []
    for group in groups.values():
        samples = sorted(group["samples"], key=_sort_time, reverse=True)
        first = samples[0] if samples else {}
        channels = sorted(group["channels"])
        states = [snaps.get(ch, {}).get("status") for ch in channels]
        if "running" in states:
            state, tone = "运行中", "run"
        elif "warn" in states:
            state, tone = "暂停", "warn"
        elif any(not s.get("upload_complete") for s in samples):
            state, tone = "采集中", "warn"
        else:
            state, tone = "已结束", ""
        result.append({
            "key": group["key"],
            "name": group["batch"] or dataset_name(first),
            "batch": group["batch"],
            "samples": samples,
            "sample_count": len(samples),
            "channels": [short_channel(ch) for ch in channels],
            "state": state,
            "tone": tone,
            "latest": group["latest"],
            "retention": group["retention"],
            "retention_note": retention_note(first.get("soh")) if first else "",
            "cycles": group["cycles"],
            "href": dataset_href(first) if first else "/neware/datasets/neware",
        })
    result.sort(key=lambda x: x["latest"], reverse=True)
    return result



def _explicit_sample_keys(record: dict) -> set[tuple[str, str]]:
    """只抽取跨设备契约里明确的样品/批次标识，不从 label 推测。"""
    keys = set()
    for field in ("sample_id", "barcode", "batch_id"):
        value = str(record.get(field) or "").strip()
        if value:
            keys.add((field, value))
    return keys


def _donghua_peers(root: Path, neware: dict) -> list[dict]:
    """通过完全相同的显式样品/批次键关联东华实验；没有键则保持未关联。"""
    try:
        import donghua_store
        experiments = donghua_store.list_experiments(Path(root))
    except Exception:
        experiments = []
    keys = _explicit_sample_keys(neware)
    if not keys:
        return []
    peers = []
    for exp in experiments:
        if not isinstance(exp, dict) or not (keys & _explicit_sample_keys(exp)):
            continue
        kinds = [kind for kind in ("EIS", "CV")
                 if kind in (exp.get("types") if isinstance(exp.get("types"), list) else [])]
        if kinds:
            peers.append({"label": str(exp.get("label") or exp.get("experiment_id") or "东华实验"),
                          "types": kinds,
                          "href": "/neware/analysis/donghua?exp=" +
                                  quote(str(exp.get("experiment_id") or ""), safe="")})
    return peers


def _device_snapshot_state(rows: list[dict]) -> tuple[str, str, int, int, int]:
    """Map grid_live's real status_view outputs plus deviceStatus to overview states.

    `finish` and `stop` arrive as status=warn from status_view, so retain the raw
    deviceStatus distinction: terminal channels count as completed, other warn/error/
    offline rows remain alerts.
    """
    running = sum(row.get("status") == "running" for row in rows)
    completed = sum(row.get("status") == "warn" and
                    str(row.get("deviceStatus") or "").lower() in ("finish", "stop")
                    for row in rows)
    alert = sum(row.get("status") in ("offline", "error") or
                (row.get("status") == "warn" and
                 str(row.get("deviceStatus") or "").lower() not in ("finish", "stop"))
                for row in rows)
    if alert:
        state, tone = "告警", "bad"
    elif running:
        state, tone = "运行", "run"
    elif completed:
        state, tone = "完成", "ok"
    else:
        state, tone = "暂无快照", "muted"
    return state, tone, running, completed, alert


def device_cards(root: Path, donghua=None) -> list[dict]:
    """主页设备卡从注册表和已存在的东华入口生成，链接沿用页面权限边界。"""
    cards = []
    hrefs = {
        "neware_bts_188": ("/neware/devices/bts", "/neware/datasets/neware"),
        "neware_bts_214": ("/neware/devices/bts214", "/neware/datasets/neware214"),
    }
    try:
        import instruments
        import paths
        specs = instruments.load_registry(Path(paths.CONFIG_DIR) / "devices.json")
    except Exception:
        specs = []
    for spec in specs:
        if spec.instrument_id not in hrefs:
            continue
        page_href, archive_href = hrefs[spec.instrument_id]
        rows = snapshots(root, spec.instrument_id)
        state, tone, running, completed, alert = _device_snapshot_state(rows)
        stat = (f"{running} 运行 · {completed} 完成 · {alert} 告警"
                if rows else "暂无实时快照")
        cards.append({"name": spec.label, "kind": "新威", "href": page_href,
                      "stat": stat, "state": state, "tone": tone, "enabled": True,
                      "shortcuts": [{"label": "设备页", "href": page_href},
                                    {"label": "数据档案", "href": archive_href}]})
    dh = donghua if isinstance(donghua, dict) else {}
    online = bool(dh.get("online"))
    dh_stat = (f"{int(dh.get('roots') or 0)} 个实验目录" if online else "服务未启动")
    cards.append({"name": "东华 DH7006B", "kind": "电化学表征",
                  "href": "/neware/datasets/donghua", "stat": dh_stat,
                  "state": "正常" if online else "告警", "tone": "ok" if online else "bad",
                  "enabled": True, "shortcuts": [
                      {"label": "数据档案", "href": "/neware/datasets/donghua"},
                      {"label": "报告", "href": "/neware/reports/donghua"}]})
    return cards

def today(root: Path, share_dir=None, donghua=None) -> dict:
    """今天页需要的全部真实数据。"""
    try:
        import instruments
        import paths
        registry = instruments.load_registry(Path(paths.CONFIG_DIR) / "devices.json")
    except Exception:
        registry = []
    if registry:
        snaps = [snap for spec in registry for snap in snapshots(root, spec.instrument_id)]
        expected_channels = {spec.instrument_id: len(spec.channels) for spec in registry}
    else:
        snaps = snapshots(root)
        expected_channels = {"neware_bts_188": len(LIVE_CHANNELS)}
    rows = manifest(root)
    st = status(root)
    items: list[dict] = []

    offline = [s for s in snaps if s.get("status") == "offline"]
    running = [s for s in snaps if s.get("status") == "running"]
    alerts: list[dict] = []
    # 214 通道告警优先展示，避免 188 的逐通道异常占满总览前六项。
    for instrument_id, label, href in (
            ("neware_bts_214", "高低温测试柜", "/neware/devices/bts214"),
            ("neware_bts_188", "常温测试柜", "/neware/devices/bts")):
        device_rows = [s for s in snaps
                       if instrument_id_of({"channel": s.get("channel"),
                                            "instrument_id": s.get("instrument_id"),
                                            "devid": s.get("devid")}) == instrument_id]
        down = [s for s in device_rows if s.get("status") == "offline"]
        expected = expected_channels.get(instrument_id, 0)
        if expected and len(device_rows) < expected:
            if device_rows:
                title = label + "快照不完整"
                meta = f"收到 {len(device_rows)}/{expected} 个通道快照"
            else:
                title = label + "暂无实时快照"
                meta = "尚未收到该设备的通道快照"
            alerts.insert(0, {"tone": "warn", "title": title, "meta": meta,
                             "href": href, "action": "查看设备"})
        if expected and len(down) >= expected:
            msg = (down[0].get("message") or "快照不可用") if down else "快照不可用"
            alert = {"tone": "bad", "title": label + ("快照已过期" if "过期" in msg
                     else "没有实时快照"), "meta": msg, "href": href,
                     "action": "查看设备"}
            alerts.insert(0, alert)
            continue
        for snap in down[:3]:
            alert = {"tone": "bad",
                     "title": short_channel(str(snap.get("channel") or "")) + " 离线",
                     "meta": snap.get("message") or "快照已过期", "href": href,
                     "action": "查看设备"}
            alerts.append(alert)
        for snap in device_rows:
            if snap.get("status") == "warn" and str(snap.get("deviceStatus") or "").lower() in (
                    "pause", "waitstart", "synctrl", "ligth"):
                alert = {"tone": "warn",
                         "title": short_channel(str(snap.get("channel") or "")) + " 暂停",
                         "meta": "测试号 " + str(snap.get("testId") or "—"),
                         "href": href, "action": "查看设备"}
                alerts.append(alert)

    try:
        report_state = _reports().report_state(Path(root))
    except Exception:
        report_state = {}
    if report_state.get("state") == "running":
        items.append({
            "tone": "info",
            "title": "报告任务正在跑",
            "meta": "已开始 " + str(report_state.get("elapsed_s") or "—") + " 秒",
            "href": "/ai/run",
            "action": "看进度",
        })

    try:
        import mcp_actions
        pending = mcp_actions.read_pending(Path(root))
    except Exception:
        pending = {}
    if pending:
        items.append({
            "tone": "info",
            "title": "有报告请求待确认",
            "meta": "确认后才开始生成",
            "href": "/neware/ai?pending=1",
            "action": "去问答",
        })

    incomplete = [r for r in rows if not r.get("upload_complete")]
    for rec in incomplete[:2]:
        items.append({
            "tone": "info",
            "title": dataset_name(rec) + " 正在采集",
            "meta": short_channel(str(rec.get("channel") or "")) + " / " + str(rec.get("testid") or "—"),
            "href": dataset_href(rec),
            "action": "看数据集",
        })

    seen = set()
    unique = []
    for item in items:
        if item["title"] in seen:
            continue
        seen.add(item["title"])
        unique.append(item)

    recent = []
    for rec in sorted(rows, key=_sort_time, reverse=True)[:7]:
        item = _with_soh(root, rec)
        item["donghua_peers"] = _donghua_peers(root, rec)
        recent.append(item)
    alerts.sort(key=lambda item: item["href"] != "/neware/devices/bts214")
    report_items = reports(root, share_dir)
    return {
        "snapshots": snaps,
        "running": len(running),
        "offline": len(offline),
        "channels": sum(expected_channels.values()),
        "datasets": len(rows),
        "reports": len(report_items),
        "latest_report": report_items[0] if report_items else None,
        "items": unique[:6],
        "alerts": alerts[:6],
        "devices": device_cards(root, donghua),
        "recent": recent,
        "status": st,
        "donghua": donghua or {},
    }
