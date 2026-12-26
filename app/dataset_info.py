"""数据基础件：清单/状态读取、SOH 口径、人话格式化、旧外壳 page()。

2026-12-05 从 console.py 原样抽出（字面量/逻辑未改）。供 console 与各域模块共用；
本模块不 import console（console 以 __main__ 运行会被重复导入成两份）。
"""
from __future__ import annotations
from data_paths import contained_path


import html
import json
from datetime import datetime
from pathlib import Path

import data_contract
from figures import load_analysis_steps as load_steps
from make_share import first_cycle_outlier_ratio
from probe import RETENTION_BASELINE_CYCLE, bucket_finished, soh_preview


VERSION = "1.0"

STEPS_PREVIEW_ROWS = 12

def load_manifest(root: Path) -> list[dict]:
    """读 manifest.jsonl。坏行跳过，不要让一行脏数据把整个界面搞崩。

    ★ 2026-10-09：**按 key 去重、最后一行算数**。
    水桶模型下同一轮测试会被记多次（第一次加水记一笔、结束时再记一笔更新）；
    不去重的话，数据集列表里会出现几十行重复（用户实测看到一大堆）。
    """
    p = root / "manifest.jsonl"
    if not p.exists():
        return []
    latest: dict[str, dict] = {}
    order: list[str] = []
    for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            k = rec.get("key") or f"#{len(order)}"
            if k not in latest:
                order.append(k)
            latest[k] = rec
    return [latest[k] for k in order]

def load_status(root: Path) -> dict:
    p = root / "status.json"
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except json.JSONDecodeError:
        return {}
    return d if isinstance(d, dict) else {}

def human_size(p: Path) -> str:
    if not p.exists():
        return "—"
    n = float(p.stat().st_size)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return "—"

def find_dataset_dirs(root: Path, rec: dict) -> Path | None:
    """定位某个数据集目录。

    manifest 里的 dir 可能是绝对路径、也可能带/不带数据目录前缀，
    三种都试一遍 —— 换台机器部署就不至于找不到。
    """
    raw = Path(str(rec.get("dir") or ""))
    cands = [raw] if raw.is_absolute() else [root / raw, raw]
    chan, tid = str(rec.get("channel", "")), str(rec.get("testid", ""))
    if chan and tid:
        cands.append(root / f"channel={chan}" / f"testid={tid}")
    for c in cands:
        try:
            contained_path(root, c)
        except (ValueError, OSError, RuntimeError):
            continue
        if c and c.is_dir():
            return c
    return None

# ---------------------------------------------------------------------------
# Agent 数据集筛选查询（2026-12-08 Agent v3 批 3）
# ---------------------------------------------------------------------------
QUERY_LIMIT_DEFAULT = 20
QUERY_LIMIT_MAX = 100


def _testid_int(v) -> int:
    """testid 转 int（脏数据→0；只用来排序，不许因此抛异常）。"""
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def _parse_query_time(value, end_of_day: bool) -> tuple[datetime | None, str, bool]:
    """解析 since/until。返回 (时间, 错误, 是否给了这个条件)。

    · `YYYY-MM-DD`：since = 当天 00:00:00，until = 当天 23:59:59.999999（闭区间）；
    · 也收 ISO（`2026-09-25T13:52:00` / 带时区）；坏格式返回错误字符串。
    """
    s = "" if value is None else str(value).strip()
    if not s:
        return None, "", False
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None, f"时间格式不对：{s!r}（要 YYYY-MM-DD 或 ISO 时间）", True
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        dt = dt.replace(hour=23 if end_of_day else 0,
                        minute=59 if end_of_day else 0,
                        second=59 if end_of_day else 0,
                        microsecond=999999 if end_of_day else 0)
    if dt.tzinfo is not None:                 # aware/naive 不能直接比大小
        dt = dt.astimezone().replace(tzinfo=None)
    return dt, "", True


def _parse_record_time(value) -> datetime | None:
    s = str(value or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _channel_matches(rec_channel, want: str) -> bool:
    """channel 收短名（10-1）或全名（27-188-10-1）。"""
    full = str(rec_channel or "")
    return full == want or short_channel(full) == want


def _bucket_dir(root: Path, channel: str, testid: str) -> Path | None:
    """桶目录：先 live 后正式（`channel=<全名>/testid=<编号>`）。"""
    for base in (root / "live", root):
        d = base / f"channel={channel}" / f"testid={testid}"
        if d.resolve().is_relative_to(root.resolve()) and d.is_dir():
            return d
    return None


def _read_bucket_progress(ddir: Path) -> dict:
    try:
        payload = json.loads((ddir / "progress.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def bucket_only_records(root: Path) -> list[dict]:
    """磁盘上存在、但 manifest 没登记的桶目录（含 live 区），按 manifest 同形返回。"""
    root = Path(root)
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for base in (root / "live", root):
        if not base.is_dir():
            continue
        try:
            chan_dirs = sorted(base.glob("channel=*"))
        except OSError:
            continue
        for chan_dir in chan_dirs:
            channel = chan_dir.name.split("=", 1)[1] if "=" in chan_dir.name else ""
            if not channel or not chan_dir.is_dir():
                continue
            try:
                tid_dirs = sorted(chan_dir.glob("testid=*"))
            except OSError:
                continue
            for tid_dir in tid_dirs:
                testid = tid_dir.name.split("=", 1)[1] if "=" in tid_dir.name else ""
                if not testid or not tid_dir.is_dir():
                    continue
                key = (channel, testid)
                if key in seen:
                    continue
                try:
                    if not tid_dir.resolve().is_relative_to(root.resolve()):
                        continue
                except OSError:
                    continue
                seen.add(key)
                parts = channel.split("-")
                devtype = int(parts[0]) if len(parts) == 4 and parts[0].isdigit() else None
                devid = int(parts[1]) if len(parts) == 4 and parts[1].isdigit() else None
                prog = _read_bucket_progress(tid_dir)
                finished = prog.get("finished")
                out.append({
                    "key": f"{channel}|{testid}",
                    "channel": channel,
                    "testid": testid,
                    "devtype": devtype,
                    "devid": devid,
                    "instrument_id": data_contract.instrument_for_channel(
                        channel, devtype=devtype, devid=devid),
                    "barcode": "",
                    "collected_at": str(prog.get("updated_at") or ""),
                    "upload_complete": finished if isinstance(finished, bool) else False,
                    "dir": str(tid_dir),
                    "soh": {},
                    "_bucket_only": True,
                })
    return out


def _query_filters_echo(instrument, channel, testid, since, until, limit) -> dict:
    """回显生效筛选（空命中时正文用；只放给了的条件）。"""
    out: dict = {}
    for key, value in (("instrument", instrument), ("channel", channel),
                       ("testid", testid), ("since", since), ("until", until)):
        s = "" if value is None else str(value).strip()
        if s:
            out[key] = s
    out["limit"] = limit
    return out


def _query_error(status: str, message: str, filters: dict) -> dict:
    return {"status": status, "records": [], "total": 0, "shown": 0,
            "truncated": False, "filters": filters, "dataset_ids": [],
            "error": message}


def query_datasets(root: Path, *, instrument=None, channel=None, testid=None,
                   since=None, until=None, limit=QUERY_LIMIT_DEFAULT) -> dict:
    """按 instrument / channel / testid / 时间筛数据集（只读）。

    ★ 返回 dict 而不是直接抛异常：工具层据此转成 `invalid_argument` 等
      MCP 错误码；**坏格式不让整个工具 500**。
    ★ `total` 是**过滤后**总数；`shown` 是受 limit 截断后实际返回的行数。
    ★ 214 这类「注册了但 collect=none」的设备返回 `not_collected=True` +
      `instrument_id` —— 不能当成「0 条数据」（那会让人以为平台真的没有历史数据）。
    """
    devices = data_contract.load_devices()
    raw_filters = _query_filters_echo(instrument, channel, testid, since, until,
                                      limit if isinstance(limit, int) else QUERY_LIMIT_DEFAULT)

    inst_filter = "" if instrument is None else str(instrument).strip()
    ch_filter = "" if channel is None else str(channel).strip()
    tid_filter = None
    if testid is not None and str(testid).strip():
        s = str(testid).strip()
        try:
            tid_filter = str(int(s))
        except ValueError:
            known = any(r.get("source_binding") and str(r.get("testid")) == s
                        for r in load_manifest(root))
            if not known:
                return _query_error("invalid_argument", f"testid 必须是整数或已登记来源运行号：{s!r}", raw_filters)
            tid_filter = s

    try:
        limit_n = QUERY_LIMIT_DEFAULT if limit is None else int(limit)
    except (TypeError, ValueError):
        return _query_error("invalid_argument", f"limit 必须是整数：{limit!r}", raw_filters)
    if isinstance(limit, bool) or limit_n < 1 or limit_n > QUERY_LIMIT_MAX:
        return _query_error(
            "invalid_argument",
            f"limit 要在 1~{QUERY_LIMIT_MAX} 之间（收到 {limit!r}）", raw_filters)
    raw_filters["limit"] = limit_n

    since_dt, err, has_since = _parse_query_time(since, end_of_day=False)
    if err:
        return _query_error("invalid_argument", "since " + err, raw_filters)
    until_dt, err, has_until = _parse_query_time(until, end_of_day=True)
    if err:
        return _query_error("invalid_argument", "until " + err, raw_filters)
    if has_since and has_until and since_dt > until_dt:
        return _query_error("invalid_argument", "since 不能晚于 until", raw_filters)

    # manifest 读不出来 / 有内容却一行都解析不出来 → data_corrupt（不冒充空清单）
    try:
        manifest = root / "manifest.jsonl"
        recs = load_manifest(root)
        if not recs and manifest.exists() and manifest.stat().st_size > 0:
            return _query_error("data_corrupt", "manifest.jsonl 读不出任何有效记录",
                                raw_filters)
    except OSError:
        return _query_error("data_corrupt", "manifest.jsonl 读取失败", raw_filters)

    def _instrument_of(rec: dict) -> str:
        if rec.get("source_binding"):
            parsed = data_contract.parse_dataset_id(data_contract.dataset_id_for_record(rec))
            return parsed["instrument_id"] if parsed else ""
        return data_contract.instrument_for_channel(
            rec.get("channel"), devices=devices,
            devtype=rec.get("devtype"), devid=rec.get("devid"))

    config_instruments = {
        str(d.get("instrument_id") or "").strip()
        for d in devices if str(d.get("instrument_id") or "").strip()}
    known_instruments = config_instruments | {
        inst for inst in (_instrument_of(r) for r in recs) if inst}

    if inst_filter and inst_filter not in known_instruments:
        return _query_error(
            "unknown_instrument",
            f"不认识的 instrument：{inst_filter}（已知：{'、'.join(sorted(known_instruments)) or '无'}）",
            raw_filters)

    # 注册了但 collect=none（214）：明确说「只做实时状态」，不当成 0 条历史数据。
    collect_mode = {
        str(d.get("instrument_id") or "").strip(): str(d.get("collect") or "").strip().lower()
        for d in devices}
    if inst_filter and collect_mode.get(inst_filter) == "none":
        return {
            "status": "instrument_not_collected",
            "instrument_id": inst_filter,
            "not_collected": True,
            "records": [], "total": 0, "shown": 0, "truncated": False,
            "filters": raw_filters, "dataset_ids": [],
            "message": "该设备只做实时状态，平台没有它的历史数据集。",
        }

    matched: list[tuple[dict, str]] = []
    for rec in recs:
        inst = _instrument_of(rec)
        if inst_filter and inst != inst_filter:
            continue
        if ch_filter and not _channel_matches(rec.get("channel"), ch_filter):
            continue
        if tid_filter and str(rec.get("testid") or "").strip() != tid_filter:
            continue
        if has_since or has_until:
            dt = _parse_record_time(rec.get("collected_at"))
            if dt is None:                       # 没时间的记录无法证明落在区间内
                continue
            if has_since and dt < since_dt:
                continue
            if has_until and dt > until_dt:
                continue
        matched.append((rec, inst))

    def _sort_key(item: tuple[dict, str]):
        rec = item[0]
        dt = _parse_record_time(rec.get("collected_at"))
        return (dt is None,                          # 空值排最后
                -(dt.timestamp() if dt is not None else 0.0),
                -_testid_int(rec.get("testid")))     # 同时间按 testid 降序

    matched.sort(key=_sort_key)
    total = len(matched)
    page = matched[:limit_n]

    records = []
    for rec, inst in page:
        soh = resolve_soh(root, rec)
        records.append({
            "dataset_id": data_contract.dataset_id_for_record(rec, devices=devices),
            "instrument": inst,
            "channel": str(rec.get("channel") or ""),
            "testid": str(rec.get("testid") or ""),
            "collected_at": str(rec.get("collected_at") or ""),
            "cycle_count": soh.get("cycle_count"),
            "retention_pct": soh.get("capacity_retention_pct"),
            "finished": bool(rec.get("upload_complete")),
        })

    shown = len(records)
    truncated = total > shown
    out = {
        "status": "ok",
        "records": records,
        "total": total,
        "shown": shown,
        "truncated": truncated,
        "filters": raw_filters,
        "dataset_ids": [r["dataset_id"] for r in records if r["dataset_id"]],
    }
    if truncated:
        out["hint"] = (f"共 {total} 份命中，只显示前 {shown} 份；"
                       f"请缩小筛选范围（不分页）。")
    return out


def resolve_dataset(root: Path, dataset_id) -> tuple[dict | None, Path | None]:
    """dataset_id → (manifest 记录, 数据集目录)。非法/不存在返回 (None, None)。

    ★ 先按 manifest 的 `(channel, testid)` 找同名记录，并要求**记录派生出的
      instrument 与 ID 里的一致** —— 否则 188 和 214 上同号 testid 会串号。
    ★ 目录依次走 `find_dataset_dirs(rec)`、`live/channel=…/testid=…`、
      `channel=…/testid=…`（live 里刚起的测试还没有 manifest 记录）。
    """
    parsed = data_contract.parse_dataset_id(dataset_id)
    if not parsed:
        return None, None
    channel = parsed["channel"]
    testid = parsed["testid"]
    instrument = parsed["instrument_id"]
    devices = data_contract.load_devices()
    try:
        recs = load_manifest(root)
    except OSError:
        recs = []

    rec = next((r for r in recs
                if data_contract.dataset_id_for_record(r, devices=devices) == dataset_id), None)

    if rec is not None:
        derived = data_contract.dataset_id_for_record(rec, devices=devices)
        derived_parsed = data_contract.parse_dataset_id(derived) or {}
        if derived_parsed.get("instrument_id") != instrument:
            return None, None                    # 跨设备同 testid：不许串
        ddir = find_dataset_dirs(root, rec) or _bucket_dir(root, channel, testid)
        return rec, ddir

    # manifest 里没有：只接受「通道能派生出同一个 instrument」的 live/正式目录。
    parts = str(channel or "").split("-")
    devtype = int(parts[0]) if len(parts) == 4 and parts[0].isdigit() else None
    devid = int(parts[1]) if len(parts) == 4 and parts[1].isdigit() else None
    known = data_contract.instrument_for_channel(
        channel, devices=devices, devtype=devtype, devid=devid)
    if not known or known != instrument:
        return None, None
    return None, _bucket_dir(root, channel, testid)


def steps_preview(ddir: Path, n: int = STEPS_PREVIEW_ROWS) -> list[dict]:
    """工步层前 n 条（读成 dict，好按字段取名）。"""
    p = ddir / "steps.csv"
    if not p.exists():
        return []
    import csv as _csv
    try:
        with p.open("r", encoding="utf-8-sig", newline="") as f:
            out = []
            for i, row in enumerate(_csv.DictReader(f)):
                if i >= n:
                    break
                out.append(dict(row))
            return out
    except (OSError, UnicodeDecodeError):
        return []

def human_qty(v, base: str, sign: bool = False) -> str:
    """把协议原始值换成人读得懂的单位。

    协议原始单位是 **A / Ah / Wh**（协议文档写的就是这个），
    ×1000 才是 mA/mAh/mWh。这里按量级自动挑：0.000284 A → 284 µA。
    """
    try:
        x0 = float(v)
    except (TypeError, ValueError):
        return "—"
    if x0 == 0:
        return "0"
    a = abs(x0)
    for prefix, mul in (("m", 1e3), ("µ", 1e6), ("n", 1e9)):
        x = a * mul
        if x >= 1:
            sgn = ("+" if x0 > 0 else "−") if sign else ""
            return f"{sgn}{x:.4g} {prefix}{base}"
    return f"{a * 1e12:.3g} p{base}"

def human_dur(ms) -> str:
    """毫秒 → 人读得懂的时长。"""
    try:
        sec = int(float(ms) / 1000)
    except (TypeError, ValueError):
        return "—"
    if sec >= 3600:
        return f"{sec // 3600} 时 {sec % 3600 // 60} 分"
    if sec >= 60:
        return f"{sec // 60} 分 {sec % 60} 秒"
    return f"{sec} 秒"

def resolve_soh(root: Path, rec: dict) -> dict:
    """算这个数据集的 SOH 指标 —— **优先用 steps.csv 现算**。

    为什么不信 manifest 里缓存的 `soh`：那是**采集那一刻**按当时的代码算的。
    口径改过之后（比如分圈逻辑、单位换算），缓存值就过期了 ——
    照抄会让页面显示的数字和当前代码不一致。

    （make_share.py 已经踩过这个坑并改成现算；这里必须保持一致，
      否则同一个数据集在共享目录里显示 576、在控制台显示 575。）
    """
    if rec.get("source_binding"):
        from soh_view import display_soh
        return display_soh(root, rec)
    ddir = find_dataset_dirs(root, rec)
    if ddir:
        sp = ddir / "steps.csv"
        if sp.exists():
            try:
                rows = load_steps(sp)
                if rows:
                    fresh = soh_preview(rows, finished=bucket_finished(ddir))
                    if fresh.get("available"):
                        return fresh
            except (OSError, ValueError):
                pass       # 同上：只吞坏数据，程序写错要炸出来（别悄悄用缓存值）

    return rec.get("soh") or {}

def latest_dataset(root: Path, short: str) -> Path | None:
    """该通道**当前**那个数据集目录。

    ★ 为什么不能"取 manifest 里第一条匹配该通道的"：一个通道历史上跑过很多次测试
      （盒子上 10-1 就有 testid 247 / 263 / 282 三个），第一条是**最老**的那个 ——
      拿它当现状会显示过期数字。2026-10-15 真机实测踩到：新界面上 10-1 显示
      "1 圈 / 0.0009 mAh / 首效 57%"，而当前那份是 92 圈、0.5977 mAh、首效 89.45。
    ★ 规则必须与 `report_pack.load_cell()` 一致（那边也是 live → 正式、同目录取 tids[-1]）——
      否则同一颗电芯会在页面上和报告里有两个说法，而这**从结果上看不出来**。
    """
    full = next((str(r.get("channel") or "") for r in load_manifest(root)
                 if short_channel(str(r.get("channel") or "")) == short), "")
    if not full:
        return None
    for base in (root / "live", root):
        d = base / f"channel={full}"
        if not d.is_dir():
            continue
        tids = sorted(int(x.name.split("=")[1]) for x in d.glob("testid=*")
                      if x.name.split("=")[1].isdigit())
        if tids:
            return d / f"testid={tids[-1]}"
    return None

def channel_soh(root: Path, short: str) -> dict:
    """该通道**当前**数据集的 SOH —— 用 steps.csv **现算**（`probe.soh_preview`），不读缓存值。"""
    d = latest_dataset(root, short)
    sp = (d / "steps.csv") if d else None
    if not sp or not sp.exists():
        return {}
    try:
        rows = load_steps(sp)
        # ★ 进行中的末圈必须剔除（数据还在写）—— 与报告同一口径
        fresh = soh_preview(rows, finished=bucket_finished(d)) if rows else {}
    except (OSError, ValueError):
        return {}          # 数据文件坏了 → 当"没有数据"（页面不崩）
    # ★ 只吞"数据坏了"这一类。**程序写错（NameError/TypeError…）必须炸出来** ——
    #   2026-10-16 实测：新加的 bucket_finished 忘了 import Path，就是这个 `except Exception`
    #   把它吞了、悄悄退回缓存值，页面上显示的是过期数字（"从结果上看不出来"的典型）。
    return fresh if fresh.get("available") else {}

def retention_caveat(soh: dict) -> float | None:
    """首圈是化成（预充）循环时，返回「首圈 ÷ 后续圈中位数」的倍数，否则 None。

    为什么要在网页上显式标出来：这种错**从数字上看不出来**。第 1 圈是化成
    循环时容量比后续大 3~10 倍，而「容量保持率 = 末圈 ÷ 首圈」拿第 1 圈当基准，
    于是算出 17%（实测）—— 曲线从第 2 圈起其实是平的，但读者会以为电池报废了。

    判据**直接复用 make_share 里的那一份**，不在这里重写：
    同一个数据集在共享目录里标了 ⚠️、在控制台上却没标，比不标更糟。
    （基准该用第 1 圈还是第一个正常循环 —— 这是待定问题，要问王涛老师/协会。）
    """
    return first_cycle_outlier_ratio(soh.get("retention_curve") or [])

def human_ts(ts) -> str:
    """把 ISO 时间戳（`2026-10-15T05:45:31`）写成 `2026-10-15 05:45`；认不出就原样返回。

    ★ 页面上的时间一律走这里 —— ISO 那个 `T` 是给机器看的（用户 2026-10-15 指出的"机器味"）。
    """
    s = str(ts or "").strip()
    if len(s) >= 16 and s[4] == "-" and s[10] in ("T", " "):
        return f"{s[:10]} {s[11:16]}"
    return s or "—"


def latest_status_age(status: dict) -> tuple[str, str]:
    """心跳时间距今多久，以及该用什么颜色。"""
    ts = status.get("updated_at")
    if not ts:
        return "未知", "warn"
    try:
        t = datetime.fromisoformat(str(ts))
    except ValueError:
        return str(ts), "warn"
    # 兼容带时区的 ISO（+08:00）：不能拿 aware 和 naive 直接相减。
    now = datetime.now(t.tzinfo) if t.tzinfo else datetime.now()
    secs = (now - t).total_seconds()
    if secs < 0:
        secs = 0
    if secs < 120:
        return f"{int(secs)} 秒前", "ok"
    if secs < 900:
        return f"{int(secs // 60)} 分钟前", "warn"
    return f"{secs / 3600:.1f} 小时前（服务可能已停）", "bad"

CSS = """
/* 配色取自河海大学校徽本身（#0D71AD，由 assets/生成校徽.py 取样得到）。
   纯色背景 + 固定校徽水印。 */
:root { --bg:#f7f9fc; --panel:#ffffff; --fg:#1b2430; --mut:#6b7686; --line:#e3e9f0;
        --ok:#1a7f37; --warn:#9a6700; --bad:#b42318;
        --accent:#0d71ad; --tint:#eaf3fa;
        --seal:url("__SEAL__"); }
@media (prefers-color-scheme: dark) {
  :root { --bg:#11161d; --panel:#171e27; --fg:#eef2f7; --mut:#9aa7b6; --line:#28323e;
          --ok:#3fb950; --warn:#d29922; --bad:#f85149;
          --accent:#6cb6e0; --tint:#16222e; } }
* { box-sizing:border-box; }
body { margin:0; padding:0 24px 40px; background:var(--bg); color:var(--fg);
       font:15px/1.65 ui-sans-serif,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif; }
/* 校徽水印：固定居中、纯装饰、不挡交互（pointer-events:none） */
.wm { position:fixed; inset:0; z-index:0; pointer-events:none; opacity:.055;
      background:var(--seal) center/620px no-repeat; }
@media (prefers-color-scheme: dark) {
  .wm { opacity:.10; filter:brightness(1.75) saturate(.85); } }
.wrap { position:relative; z-index:1; max-width:1080px; margin:0 auto; }
/* 页头品牌行：校徽 + 标题 */
.brand { display:flex; align-items:center; gap:15px; padding:26px 0 10px; }
.brand .seal { flex:0 0 auto; width:58px; height:58px; border-radius:10px;
               background:var(--seal) center/contain no-repeat; }
@media (prefers-color-scheme: dark) {
  .brand .seal { filter:brightness(1.6) saturate(.85); } }
.brand h1 { margin:0; }
.brand .sub { margin:2px 0 0; }
h1 { font-size:23px; margin:0 0 2px; letter-spacing:.01em; }
h2 { font-size:17px; margin:34px 0 12px; padding-left:11px;
     border-left:4px solid var(--accent); line-height:1.3; }
.sub { color:var(--mut); font-size:13px; margin:0 0 4px; }
.banner { background:var(--line); border-radius:8px; padding:10px 14px;
          font-size:13px; color:var(--mut); margin-bottom:18px; }
/* 数据口径警告 —— 要比普通 banner 显眼，因为它标的是"这个数字别直接用"。
   文字用正常前景色（黄色正文对比度不够），靠左边框和底色提示。 */
.banner.warn { background:color-mix(in srgb, var(--warn) 12%, transparent);
               border-left:4px solid var(--warn); color:var(--fg);
               line-height:1.75; }
.banner.warn b { color:var(--warn); }
.cards { display:flex; flex-wrap:wrap; gap:12px; }
.card { flex:1 1 150px; background:var(--panel); border:1px solid var(--line);
        border-radius:12px; padding:14px 16px; box-shadow:0 1px 2px rgba(16,32,56,.05); }
.card .k { font-size:12px; color:var(--mut); letter-spacing:.04em; }
.card .v { font-size:24px; font-weight:600; margin-top:4px; }
.panel { border:1px solid var(--line); border-radius:12px; padding:16px;
         background:var(--panel); box-shadow:0 1px 2px rgba(16,32,56,.05); }
.ok{color:var(--ok)} .warn{color:var(--warn)} .bad{color:var(--bad)}
table { width:100%; border-collapse:collapse; font-size:14px; }
th,td { text-align:left; padding:9px 10px; border-bottom:1px solid var(--line); }
th { font-size:12px; color:var(--mut); font-weight:600; letter-spacing:.04em;
     background:var(--tint); }
tbody tr:hover td { background:var(--tint); }
a { color:var(--accent); text-decoration:none; }
a:hover { text-decoration:underline; }
code { background:var(--line); padding:2px 6px; border-radius:5px; font-size:13px; }
pre { background:var(--line); padding:12px 14px; border-radius:8px; overflow-x:auto;
      font-size:12.5px; line-height:1.5; }
button { font:inherit; padding:9px 16px; border-radius:8px; cursor:pointer;
         border:1px solid var(--accent); background:var(--accent); color:#fff; }
button:hover:not(:disabled) { filter:brightness(1.08); }
button:disabled { opacity:.45; cursor:default; }
a.btn { display:inline-block; padding:9px 16px; margin:0 10px 8px 0; border-radius:8px;
        border:1px solid var(--accent); background:var(--accent); color:#fff;
        text-decoration:none; font-size:14px; }
a.btn:hover { text-decoration:none; filter:brightness(1.08); }
a.btn.ghost { background:transparent; color:var(--accent); }
/* 深色下 --accent 是**浅**蓝，白字压上去看不清 —— 换成深色字 */
@media (prefers-color-scheme: dark) {
  button, a.btn { color:#0b1a24; } }
footer { display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap;
         margin-top:44px; padding-top:16px; border-top:1px solid var(--line);
         color:var(--mut); font-size:12.5px; }
.muted { color:var(--mut); font-size:13px; }
"""

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>电研智枢 数据控制台</title><style>{css}</style></head>
<body>
<div class="wm" aria-hidden="true"></div>
<div class="wrap">{body}
<footer>
  <span>河海大学 · 电池实验室</span>
  <span>电研智枢 控制台 v{ver} ｜ 只读界面</span>
</footer>
</div></body></html>
"""

def esc(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)

def brand(title: str = "电研智枢 数据控制台",
          sub: str = "河海大学 · 电池实验室") -> str:
    """旧外壳的页头：校徽 + 标题。校徽走 CSS 变量 --seal（整个页面只内嵌一份），不发额外请求。

    ⚠ 2026-10-15 起**没有调用方了**：最后一个用它的页面（数据集详情）也搬到了
      ui.shell + DETAIL_CSS。留着是与 page()/CSS/PAGE 做一整套 ——
      404 与出错页还在用那套旧外壳（要清就整套一起清，别只摘一个，否则旧外壳会半残）。
    """
    return ('<div class="brand">'
            '<div class="seal" role="img" aria-label="河海大学校徽"></div>'
            f'<div><h1>{esc(title)}</h1><div class="sub">{esc(sub)}</div></div></div>')

def page(title: str, body: str) -> bytes:
    return PAGE.format(css=CSS.replace("__SEAL__", seal_uri()),
                       body=body, ver=VERSION).encode("utf-8")

def short_channel(key: str) -> str:
    """27-188-10-1 → 10-1（报告脚本与产物名都用短名）。"""
    parts = str(key).split("-")
    return "-".join(parts[2:]) if len(parts) == 4 else str(key)

def short_channels(data_dir: Path) -> list[str]:
    """当前 manifest 里真实存在的通道短名（给报告入口校验用）。"""
    return sorted({short_channel(str(r.get("channel") or ""))
                   for r in load_manifest(data_dir)})

_SEAL_PNG_B64 = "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"

def seal_uri() -> str:
    """校徽的 data URI（没生成过就返回空串 —— 页面自动退回无校徽的朴素样式）。"""
    return ("data:image/png;base64," + _SEAL_PNG_B64) if _SEAL_PNG_B64 else ""


