#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""八通道实时快照的读写（**采集器写、页面读**）。

为什么要这一层：现场只有一个进程可以连 BTS 502。`collector.py` 是它 ——
每 10 秒把八个通道的实时状态写成一份快照，页面只读文件。
这样网页刷新、多人同时打开、Agent 查询都不会再和采集器抢同一条设备连接。

★ 这个模块**不建立任何网络连接**：`build_snapshot()` 只使用调用方给的 client，
   `read_snapshots()` 只读磁盘。谁拿它都不能“顺手”去连设备。

口径：
* 快照里的电压/电流/容量/能量是**协议原值**（与 `battery_grid_web` 一致）；
* `soh` 来自同通道、同测试号的 `manifest.jsonl` 摘要，不是设备实时测量值；
* `updated_at` 是采集器**真正读到设备**的时刻；页面按它判断过期，不用页面自己的时间。
"""
from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from soh_view import display_soh

# 看板固定八通道（2026-11-11：10-1..10-8 全部为实验室专属通道）。
LIVE_CHANNELS = ("27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4",
                 "27-188-10-5", "27-188-10-6", "27-188-10-7", "27-188-10-8")
LIVE_REL = "grid_live.json"
SCHEMA_VERSION = 1
# v2：一份文件容纳多台设备（每行带 instrument_id / slot / snapshotAt，spec §5.1）。
# 老文件（schema_version 缺失或 ==1）永远按 v1 语义读，行为与今天一字不变。
LEGACY_INSTRUMENT_ID = "neware_bts_188"
SCHEMA_VERSION_V2 = 2
# 采集器每 10 秒写一次；连续丢 3 次就明确标过期（免得页面拿旧值当实时值）。
STALE_AFTER_S = 30


def channel_key(row: dict[str, Any]) -> str:
    return "-".join(str(row.get(k, 0)) for k in ("devtype", "devid", "subdevid", "chlid"))


def numeric(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def status_view(raw: str | None) -> str:
    raw = (raw or "").lower()
    if raw == "working":
        return "running"
    if raw in ("pause", "waitstart", "synctrl", "ligth", "finish", "stop"):
        return "warn"
    return "error" if raw in ("protect", "waittimeout") else "offline"


def empty_snapshot(key: str, message: str = "", stale: bool = False) -> dict[str, Any]:
    return dict(channel=key, testId=None, status="offline", deviceStatus="unknown",
                volt=None, curr=None, cap=None, eng=None, soh=None, stepType=None,
                stepTimeS=None, cycleId=None, updateAt=None, barcode=None,
                message=message, stale=stale, statusAt=None, valuesAt=None,
                snapshotAt=None, reservepause=None, alerts=[], retention=None,
                stepId=None)


# manifest 解析缓存：按 manifest 的 (mtime, size) 失效。一次快照要查 8 个通道，
# 以前每路都全量扫一遍 manifest；解析结果缓存后一次快照只读一次（manifest 变了才重读）。
# ★ SOH 不在这里整体缓存 —— 每次由 `display_soh` 按桶指纹取现算值/回退缓存，
#   这样桶的 steps/progress 变化（manifest 不变）也能立即刷新。
_MANIFEST_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


def _load_manifest_records(path: Path) -> dict[str, Any]:
    """解析 manifest.jsonl → `{"records": {key: rec}, "keys": set(key)}`（坏行跳过）。"""
    try:
        stat = path.stat()
    except OSError:
        return {"records": {}, "keys": set()}
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _MANIFEST_CACHE.get(str(path))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    records: dict[tuple[str, str], dict] = {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(record, dict):
                    continue
                channel = record.get("channel")
                testid = record.get("testid")
                if channel is None or testid is None:
                    continue
                records[(str(channel), str(testid))] = record
    except OSError:
        return {"records": {}, "keys": set()}
    result: dict[str, Any] = {"records": records, "keys": set(records)}
    _MANIFEST_CACHE[str(path)] = (stamp, result)
    return result


def _soh_from_record(data_dir: Path, record: dict) -> float | None:
    """单条 manifest 记录的展示 SOH 保持率（float|None）。"""
    soh = display_soh(Path(data_dir), record)
    return (numeric(soh.get("capacity_retention_pct"))
            if isinstance(soh, dict) and soh.get("available") else None)


class _LazyManifestIndex(dict):
    """`_manifest_index` 的兼容返回形状：构造只解析 manifest，`soh` 首次访问才算。

    热路径（214 `neware_stream` 的 `["keys"]`）只需要 keys，不应为全部记录
    逐条调用 `display_soh`；测试/兼容调用访问 `["soh"]` 时仍得到普通 dict。
    """

    def __init__(self, data_dir: Path, records: dict[tuple[str, str], dict]):
        super().__init__()
        self._data_dir = Path(data_dir)
        self._records = records
        self._soh_ready = False
        super().__setitem__("keys", set(records))

    def _ensure_soh(self) -> None:
        if self._soh_ready:
            return
        soh_map: dict[tuple[str, str], float | None] = {}
        for key, record in self._records.items():
            soh_map[key] = _soh_from_record(self._data_dir, record)
        super().__setitem__("soh", soh_map)
        self._soh_ready = True

    def __getitem__(self, key):
        if key == "soh":
            self._ensure_soh()
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key == "soh":
            self._ensure_soh()
        return super().get(key, default)

    def __contains__(self, key):
        if key == "soh":
            return True
        return super().__contains__(key)

    def __iter__(self):
        self._ensure_soh()
        return super().__iter__()

    def __len__(self):
        self._ensure_soh()
        return super().__len__()

    def keys(self):
        self._ensure_soh()
        return super().keys()

    def items(self):
        self._ensure_soh()
        return super().items()

    def values(self):
        self._ensure_soh()
        return super().values()

    def __eq__(self, other):
        self._ensure_soh()
        return super().__eq__(other)

    def __ne__(self, other):
        self._ensure_soh()
        return super().__ne__(other)

    def __repr__(self):
        self._ensure_soh()
        return super().__repr__()

    def copy(self):
        self._ensure_soh()
        return super().copy()


def _manifest_index(data_dir: Path) -> dict[str, Any]:
    """`manifest.jsonl` → `{"soh": {(channel, testid): pct|None}, "keys": {(channel, testid)}}`。

    * `soh` 每个 key 取本记录经 `display_soh(Path(data_dir), record)` 得到的
      保持率：有桶按只读快照现算，无桶/失败回退 manifest 缓存（同 key 取最后一行）；
    * `keys` 是**真的建过桶**的 `(channel, testid)` 集合：页面据此决定卡片上
      给不给“分析 →”入口（`collect=none` 的设备一个桶都没有，不能把人带进
      别人的数据）。坏行跳过不抛（manifest 是采集器追加写的，半行不罕见）。
    * 仅测试/兼容路径使用；`build_snapshot` / `current_soh` 不调用全量映射。
    """
    path = Path(data_dir) / "manifest.jsonl"
    empty: dict[str, Any] = {"soh": {}, "keys": set()}
    try:
        loaded = _load_manifest_records(path)
    except OSError:
        return empty
    records = loaded.get("records") or {}
    if not records:
        return empty
    return _LazyManifestIndex(Path(data_dir), records)


def _manifest_soh_map(data_dir: Path) -> dict[tuple[str, str], float | None]:
    """兼容入口：只取 SOH 映射（返回普通 dict）。"""
    index = _manifest_index(Path(data_dir))
    return index["soh"]


def current_soh(data_dir: Path, channel: str, test_id: Any) -> float | None:
    """只认同通道、同测试号的摘要；同 key 取最后一行（与 manifest 约定一致）。

    热路径只取目标 key 的记录并调用一次 `display_soh`，不构建全量 SOH map。
    """
    if not test_id:
        return None
    loaded = _load_manifest_records(Path(data_dir) / "manifest.jsonl")
    record = (loaded.get("records") or {}).get((str(channel), str(test_id)))
    if not isinstance(record, dict):
        return None
    return _soh_from_record(Path(data_dir), record)


def build_snapshot(client: Any, data_dir: Path,
                   on_status: Any = None) -> list[dict[str, Any]]:
    """用**调用方已有的** client 读一次八通道；失败也返回八行（不抛异常）。

    这是采集器主循环里的一个步骤：任何一项读不到都不该把采集服务带崩，
    所以错误被收成每一行的 `message`，让页面如实显示“离线/实时值缺失”。

    `on_status(partial_rows)`：状态一读回来就回调一次（不等实时数值/测试号）。
    采集器用它先写一份“只有状态”的快照 —— 数值查询慢或超时（最长 30s）时，
    暂停/停止这类状态变化不必陪着等。回调异常不影响后续读取。
    """
    from neware_client import NewareError, parse_channel, parse_dev_field

    channels = [parse_channel(key) for key in LIVE_CHANNELS]
    now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        statuses = {channel_key(row): row for row in client.parse_status(
            client.getchlstatus(channels)) if channel_key(row) in LIVE_CHANNELS}
    except (NewareError, ValueError, OSError) as exc:
        message = f"设备状态读取失败：{type(exc).__name__}"
        return [empty_snapshot(key, message) for key in LIVE_CHANNELS]

    # ---- 状态段：先给出去（页面最关心“有没有在跑/暂停”）----
    result: dict[str, dict[str, Any]] = {}
    for key in LIVE_CHANNELS:
        row = empty_snapshot(key)
        state = statuses.get(key)
        if state is None:
            row["message"] = "设备未返回此通道状态"
        else:
            raw = state.get("status") or ""
            row.update(deviceStatus=raw, status=status_view(raw), statusAt=now_iso,
                       reservepause=state.get("reservepause"))
        result[key] = row
    if on_status is not None:
        # 至少一路真的读到了状态才先写；全空说明连接半死，保留上一份好快照。
        known = any(str(row.get("deviceStatus") or "unknown") != "unknown"
                    for row in result.values())
        if known:
            try:
                on_status([dict(row) for row in result.values()])
            except Exception:      # noqa: BLE001 —— 回调失败不能影响采集
                pass

    live: dict[str, dict[str, Any]] = {}
    realtime_failed = False
    try:
        for row in client.parse_inquire(client.inquire(channels)):
            try:
                channel, aux = parse_dev_field(str(row.get("dev", "")))
                if channel.key in result and aux == 0:
                    live[channel.key] = row
            except ValueError:
                continue
    except (NewareError, ValueError, OSError):
        realtime_failed = True

    try:
        tests = {channel_key(row): row for row in client.parse_inquiredf(
            client.inquiredf(channels, 0))}
    except (NewareError, ValueError, OSError):
        tests = {}

    records_by_key: dict[tuple[str, str], dict] = {}
    if any(tests.values()):
        loaded = _load_manifest_records(Path(data_dir) / "manifest.jsonl")
        records_by_key = loaded.get("records") or {}
    for key in LIVE_CHANNELS:
        item = result[key]
        # `hasDataset` 每行都有（bool）：页面据此决定卡片上给不给分析入口。
        # `empty_snapshot` 不动 —— v1 冻结基线依赖它的字段集。
        item["hasDataset"] = False
        if item["deviceStatus"] == "unknown":
            continue
        row = live.get(key)
        test_id = tests.get(key, {}).get("testid")
        item["testId"] = test_id
        dataset_key = (str(key), str(test_id)) if test_id is not None else None
        has_dataset = bool(
            test_id is not None and str(test_id) != ""
            and dataset_key in records_by_key)
        item["hasDataset"] = has_dataset
        record = records_by_key.get(dataset_key) if has_dataset else None
        item["soh"] = (_soh_from_record(Path(data_dir), record)
                       if isinstance(record, dict) else None)
        if row is None:
            item["message"] = ("实时查询失败；通道状态仍来自设备"
                               if realtime_failed else "实时数据暂不可读")
            if item["status"] == "running":
                item["status"] = "warn"
            continue
        item.update(volt=numeric(row.get("voltage")), curr=numeric(row.get("current")),
                    cap=numeric(row.get("capacity")), eng=numeric(row.get("energy")),
                    stepType=row.get("step_type"),
                    # inquire.relativetime = 当前工步已进行秒数（totaltime 是整场测试）
                    stepTimeS=numeric(row.get("relativetime")),
                    cycleId=row.get("cycle_id"), stepId=row.get("step_id"),
                    barcode=row.get("barcode") or None, updateAt=now_iso,
                    valuesAt=now_iso)
        if item["status"] == "running" and item["volt"] is None:
            item["status"] = "warn"
            item["message"] = "电压数据不可读"
    return [result[key] for key in LIVE_CHANNELS]


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_time(value: Any) -> float | None:
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.timestamp()


def write_snapshot(data_dir: Path, rows: list[dict[str, Any]],
                   updated_at: str | None = None,
                   stale_after_s: int = STALE_AFTER_S) -> Path:
    """原子写快照；缺的通道补空行，保证页面永远拿到八条。"""
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    by_key = {row.get("channel"): row for row in rows}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "source": "collector",
        "updated_at": updated_at or _iso_now(),
        "stale_after_s": int(stale_after_s),
        "channels": [by_key.get(key) or empty_snapshot(key) for key in LIVE_CHANNELS],
    }
    path = root / LIVE_REL
    tmp = root / f"{LIVE_REL}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return path


def _unavailable(instrument_id: str | None) -> list[dict[str, Any]]:
    """没有这份快照时的返回：老页面八条过期行；查别的设备则是空列表。"""
    if instrument_id is not None and instrument_id != LEGACY_INSTRUMENT_ID:
        return []
    return [empty_snapshot(key, "采集器还没有发布实时快照", stale=True)
            for key in LIVE_CHANNELS]


def _is_v2(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    version = payload.get("schema_version")
    return isinstance(version, int) and version >= SCHEMA_VERSION_V2


def instrument_rows(payload: dict, instrument_id: str) -> list[dict[str, Any]]:
    """从 v2 快照里取出某设备的行（按文件顺序，不补空行）。

    行里缺 `instrument_id` 时按老设备算（`LEGACY_INSTRUMENT_ID`），
    与 spec §5.2 的兼容规则 2 一致。
    """
    wanted = instrument_id or LEGACY_INSTRUMENT_ID
    rows = payload.get("channels") or []
    return [row for row in rows
            if isinstance(row, dict)
            and (row.get("instrument_id") or LEGACY_INSTRUMENT_ID) == wanted]


def _human_age(age: float | None) -> str:
    """把秒数说成人话：8.8 天不要写成“763756 秒前”。"""
    if age is None:
        return "未知"
    if age >= 86400:
        return f"{int(age // 86400)} 天前"
    if age >= 3600:
        return f"{int(age // 3600)} 小时前"
    if age >= 60:
        return f"{int(age // 60)} 分钟前"
    return f"{int(age)} 秒前"


def _short_error(error: Any, limit: int = 78) -> str:
    """错误原文可能多行、带排查步骤；通道卡里只放一句。

    整段错误留在 `instruments[].error`（排查用），行上只给用户看得懂的一行。
    """
    text = " ".join(str(error or "").split())
    if text.startswith("NewareError:"):
        text = text[len("NewareError:"):].strip()
    cut = text.find("。")
    if 0 < cut < limit:
        text = text[:cut + 1]
    if len(text) > limit:
        text = text[:limit - 1].rstrip("，、；,;:：(（ ") + "…"
    return text


def _row_staleness(row: dict[str, Any], current: float, limit: float,
                   updated_at: Any, connected: bool = True,
                   error: str = "") -> dict[str, Any]:
    """按行判过期：用行自己的 `snapshotAt`，缺了才回落顶层 `updated_at`。

    `connected=False` 是“设备没连上”（214 BTS 关机/软件没开），不是“采集器忙”
    —— 这两种状态给用户的下一步完全不同，不能都写成“搬运大测试数据”。
    """
    stamp_text = row.get("snapshotAt") or updated_at
    stamp = _parse_time(stamp_text)
    age = None if stamp is None else max(0.0, current - stamp)
    stale = age is None or age > limit
    row["snapshotAt"] = stamp_text
    row["stale"] = bool(stale)
    if stale:
        row["status"] = "offline"
        when = _human_age(age)
        if connected is False:
            brief = _short_error(error)
            reason = f"（{brief}）" if brief else ""
            row["message"] = f"设备未连接{reason}；最后快照在 {when}"
        else:
            row["message"] = (f"采集器忙（可能正在搬运大测试数据）："
                              f"快照已过期，最后快照在 {when}")
    return row


def _read_v2(payload: dict, now: float | None,
             instrument_id: str | None) -> list[dict[str, Any]]:
    """schema_version>=2：按设备取行；老设备仍补足八行且顺序不变。"""
    wanted = instrument_id or LEGACY_INSTRUMENT_ID
    current = time.time() if now is None else now
    limit = float(payload.get("stale_after_s") or STALE_AFTER_S)
    updated_at = payload.get("updated_at")
    selected = instrument_rows(payload, wanted)
    blocks = payload.get("instruments")
    block = next((b for b in (blocks or []) if isinstance(b, dict)
                  and (b.get("instrument_id") or LEGACY_INSTRUMENT_ID) == wanted), {})
    connected = bool(block.get("connected", True))
    error = str(block.get("error") or "")

    if wanted == LEGACY_INSTRUMENT_ID:
        by_key = {row.get("channel"): row for row in selected}
        result = []
        for key in LIVE_CHANNELS:
            base = empty_snapshot(key)
            base.update(by_key.get(key) or {})
            base["channel"] = key
            base["instrument_id"] = LEGACY_INSTRUMENT_ID
            result.append(_row_staleness(base, current, limit, updated_at,
                                         connected, error))
        return result

    return [_row_staleness(dict(row), current, limit, updated_at, connected, error)
            for row in selected]


def read_snapshots(data_dir: Path, now: float | None = None,
                   instrument_id: str | None = None) -> list[dict[str, Any]]:
    """读快照并判过期。**任何异常都收成八条离线行**，页面不许因此 500。

    `instrument_id` 是第三参（`None` = 老页面，行为与 v1 完全一致）：

    * v1 文件（`schema_version` 缺失或 `<2`）→ 老逻辑原样执行；
    * v2 文件 → 按每行自己的 `snapshotAt` 判过期，一台设备卡住不影响另一台。

    过期时保留最后一次读数（`stale=true` + 每行 message），但状态一律 `offline`
    —— 页面不能把几分钟前的值画成“现在”。
    """
    path = Path(data_dir) / LIVE_REL
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        # 没有快照 = 不是“新鲜但离线”，而是根本没有采集器数据；页面要按过期显示。
        return _unavailable(instrument_id)

    if _is_v2(payload):
        try:
            return _read_v2(payload, now, instrument_id)
        except (OSError, ValueError, TypeError):
            return _unavailable(instrument_id)

    if instrument_id is not None and instrument_id != LEGACY_INSTRUMENT_ID:
        return []

    # ★ v1 路径：与加 v2 之前一字不差（老文件永远读得出来）。
    try:
        rows = payload.get("channels") or []
        by_key = {row.get("channel"): row for row in rows if isinstance(row, dict)}
        stamp = _parse_time(payload.get("updated_at"))
        age = None if stamp is None else max(0.0, (time.time() if now is None else now) - stamp)
        limit = float(payload.get("stale_after_s") or STALE_AFTER_S)
        stale = age is None or age > limit
        result = []
        for key in LIVE_CHANNELS:
            base = empty_snapshot(key)
            base.update(by_key.get(key) or {})
            base["channel"] = key
            base["stale"] = bool(stale)
            base["snapshotAt"] = payload.get("updated_at")
            if stale:
                base["status"] = "offline"
                when = "未知" if age is None else f"{int(age)} 秒前"
                base["message"] = (f"采集器忙（可能正在搬运大测试数据）："
                                   f"快照已过期，最近一次读取在 {when}")
            result.append(base)
        return result
    except (OSError, ValueError, TypeError):
        return _unavailable(None)
