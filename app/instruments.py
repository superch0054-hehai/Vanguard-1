#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""设备注册表：从 `config/devices.json` 读出仪器清单，推导/核对通道。

设计口径见 `docs/superpowers/specs/2026-11-25-新威214接入-design.md` §8：

* 老 8 路（`neware_bts_188`）在配置里只是描述，实际仍由 service.sh 的
  `--host/--channels` 驱动；
* 214 的通道清单**声明式**推导 —— `subdevices × channels_per_subdevice`，
  连上设备后再用 `getdevinfo` 核对，不一致就拒绝启动该设备（不静默按声明猜）；
* 配置文件**缺失**时只返回老 188，行为与今天完全一致，不抛异常。

本模块不建立任何网络连接，也不读写运行数据。
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

LEGACY_INSTRUMENT_ID = "neware_bts_188"
LEGACY_HOST = "10.201.47.169"
LEGACY_CHANNELS = ("27-188-10-1", "27-188-10-2", "27-188-10-3", "27-188-10-4",
                   "27-188-10-5", "27-188-10-6", "27-188-10-7", "27-188-10-8")

# collect 的三种取值：none=只看不落桶；whitelist=只采白名单；all=全采（老设备）。
COLLECT_MODES = ("none", "whitelist", "all")


class RegistryError(ValueError):
    """注册表配置错误，或声明通道与设备实际通道不一致。"""


@dataclass(frozen=True)
class InstrumentSpec:
    """一台仪器的静态描述。字段名与 config/devices.json 一一对应。"""

    instrument_id: str
    label: str = ""
    kind: str = "neware_bts"
    host: str = ""
    port: int = 502
    legacy: bool = False
    # ★ 总开关：部署 S1 代码时 214 先写 enabled=false，采集服务起来也不会去连它；
    #   维护窗口验收（T4b）时才翻成 true。这是 spec §13 的回滚开关。
    enabled: bool = True
    collect: str = "none"
    channels: tuple[str, ...] = ()
    collect_channels: tuple[str, ...] = ()
    devid: int | None = None
    devtype: int | None = None
    subdevices: int = 0
    channels_per_subdevice: int = 0
    live_interval: float = 5.0
    control: bool = False
    testid_probe_per_tick: int = 4
    testid_burst_per_tick: int = 16
    # testid 补查每个 tick 最多花多少秒。实测 inquiredf ≈ 265 ms/路，
    # 16 路要 4.2 秒，正好卡在 5 秒 tick 边沿 —— 有预算就不会把 tick 拖爆。
    testid_budget_s: float = 3.0
    # 可选：页面按“温度分区”分组（如 45 ℃ = 单元 1–4）。空 = 按小位机分单元。
    # 这是**展示分组**，不改变采集/核对用的 channels 清单。
    zones: tuple[tuple[str, tuple[int, ...]], ...] = ()


def channel_key(devtype: int, devid: int, subdevid: int, chlid: int) -> str:
    """通道稳定标识：devtype-devid-subdevid-chlid（与 neware_client.Channel.key 同形）。"""
    return f"{int(devtype)}-{int(devid)}-{int(subdevid)}-{int(chlid)}"


def derive_channels(devtype: int, devid: int, subdevices: int,
                    channels_per_subdevice: int) -> tuple[str, ...]:
    """按 设备/小位机 × 每小位机通道数 推导通道清单，顺序为 1-1 … N-M。"""
    if subdevices <= 0 or channels_per_subdevice <= 0:
        raise RegistryError(
            f"subdevices={subdevices!r} channels_per_subdevice={channels_per_subdevice!r} "
            "必须为正整数")
    return tuple(
        channel_key(devtype, devid, subdevid, chlid)
        for subdevid in range(1, subdevices + 1)
        for chlid in range(1, channels_per_subdevice + 1)
    )


def legacy_spec(channels: Iterable[str]) -> InstrumentSpec:
    """老 8 路的描述。通道由调用方给（service.sh 的 --channels 才是实际驱动）。"""
    chs = tuple(str(ch) for ch in channels)
    return InstrumentSpec(
        instrument_id=LEGACY_INSTRUMENT_ID,
        label="新威 BTS 8 通道",
        kind="neware_bts",
        host=LEGACY_HOST,
        port=502,
        legacy=True,
        collect="all",
        channels=chs,
        collect_channels=chs,
        devid=188,
        devtype=27,
        subdevices=1,
        channels_per_subdevice=len(chs),
        live_interval=10.0,
        control=True,
        testid_probe_per_tick=4,
        testid_burst_per_tick=16,
    )


def _as_int(value: Any, field: str, default: int | None = None) -> int | None:
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise RegistryError(f"{field} 必须是整数，收到 {value!r}") from exc


def _as_float(value: Any, field: str, default: float) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise RegistryError(f"{field} 必须是数字，收到 {value!r}") from exc


def _as_str_tuple(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise RegistryError(f"{field} 必须是字符串数组，收到 {value!r}")
    return tuple(str(item) for item in value)


def _infer_layout(channels: tuple[str, ...]) -> tuple[int, int]:
    """从显式通道清单反推 (subdevices, channels_per_subdevice)。

    只用于老 8 路这种在配置里直接列通道的设备；推导不出来就返回 (0, 0)。
    """
    subdevids: list[int] = []
    chlids: list[int] = []
    for ch in channels:
        parts = ch.split("-")
        if len(parts) != 4:
            return (0, 0)
        try:
            sub, chl = int(parts[2]), int(parts[3])
        except ValueError:
            return (0, 0)
        subdevids.append(sub)
        chlids.append(chl)
    unique_subs = sorted(set(subdevids))
    if not unique_subs:
        return (0, 0)
    per_sub = {sub: sum(1 for s in subdevids if s == sub) for sub in unique_subs}
    if len(set(per_sub.values())) != 1:
        return (0, 0)
    return (len(unique_subs), next(iter(per_sub.values())))


def _as_zones(value: Any, field: str) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """`zones: [{"label": "45 ℃", "units": [1,2,3,4]}, ...]` → 元组形式。"""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise RegistryError(f"{field} 必须是数组，收到 {value!r}")
    out: list[tuple[str, tuple[int, ...]]] = []
    for index, zone in enumerate(value):
        if not isinstance(zone, dict):
            raise RegistryError(f"{field}[{index}] 必须是对象，收到 {zone!r}")
        label = str(zone.get("label") or "").strip()
        if not label:
            raise RegistryError(f"{field}[{index}] 缺少 label")
        units = zone.get("units")
        if not isinstance(units, (list, tuple)) or not units:
            raise RegistryError(f"{field}[{index}].units 必须是非空整数数组")
        parsed = tuple(_as_int(item, f"{field}[{index}].units") for item in units)
        out.append((label, parsed))
    return tuple(out)


def _spec_from_dict(device: dict[str, Any], index: int) -> InstrumentSpec:
    instrument_id = device.get("instrument_id")
    if not isinstance(instrument_id, str) or not instrument_id.strip():
        raise RegistryError(f"devices[{index}] 缺少 instrument_id")
    instrument_id = instrument_id.strip()

    legacy = bool(device.get("legacy", False))
    collect = str(device.get("collect", "all" if legacy else "none")).strip().lower()
    if collect not in COLLECT_MODES:
        raise RegistryError(
            f"{instrument_id} 的 collect={collect!r} 不在 {COLLECT_MODES}")

    devid = _as_int(device.get("devid"), f"{instrument_id}.devid")
    devtype = _as_int(device.get("devtype"), f"{instrument_id}.devtype")
    subdevices = _as_int(device.get("subdevices"), f"{instrument_id}.subdevices", 0) or 0
    per_sub = _as_int(device.get("channels_per_subdevice"),
                      f"{instrument_id}.channels_per_subdevice", 0) or 0

    channels = _as_str_tuple(device.get("channels"), f"{instrument_id}.channels")
    if not channels and devtype is not None and devid is not None:
        channels = derive_channels(devtype, devid, subdevices, per_sub)
    if not subdevices or not per_sub:
        inferred_subs, inferred_per_sub = _infer_layout(channels)
        subdevices = subdevices or inferred_subs
        per_sub = per_sub or inferred_per_sub

    return InstrumentSpec(
        instrument_id=instrument_id,
        label=str(device.get("label") or instrument_id),
        kind=str(device.get("kind") or "neware_bts"),
        host=str(device.get("host") or ""),
        port=_as_int(device.get("port"), f"{instrument_id}.port", 502) or 502,
        legacy=legacy,
        enabled=bool(device.get("enabled", True)),
        collect=collect,
        channels=channels,
        collect_channels=_as_str_tuple(device.get("collect_channels"),
                                       f"{instrument_id}.collect_channels"),
        devid=devid,
        devtype=devtype,
        subdevices=subdevices,
        channels_per_subdevice=per_sub,
        live_interval=_as_float(device.get("live_interval"),
                                f"{instrument_id}.live_interval", 5.0),
        control=bool(device.get("control", False)),
        testid_probe_per_tick=_as_int(
            device.get("testid_probe_per_tick"),
            f"{instrument_id}.testid_probe_per_tick", 4) or 4,
        testid_burst_per_tick=_as_int(
            device.get("testid_burst_per_tick"),
            f"{instrument_id}.testid_burst_per_tick", 16) or 16,
        testid_budget_s=_as_float(device.get("testid_budget_s"),
                                  f"{instrument_id}.testid_budget_s", 3.0),
        zones=_as_zones(device.get("zones"), f"{instrument_id}.zones"),
    )


def load_registry(path: Path) -> list[InstrumentSpec]:
    """读取注册表。

    **缺文件不是错误** —— 返回只含老 188（legacy=True）的列表，行为与今天一致。
    文件存在但内容非法时才抛 RegistryError（配置写坏了不能静默按猜测跑）。
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [legacy_spec(LEGACY_CHANNELS)]

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RegistryError(f"{path} 不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise RegistryError(f"{path} 顶层必须是对象")

    schema_version = payload.get("schema_version", 1)
    if schema_version != 1:
        raise RegistryError(f"{path} 的 schema_version={schema_version!r}，本程序只认 1")

    devices = payload.get("devices")
    if not isinstance(devices, list):
        raise RegistryError(f"{path} 缺少 devices 数组")

    specs: list[InstrumentSpec] = []
    seen: set[str] = set()
    for index, device in enumerate(devices):
        if not isinstance(device, dict):
            raise RegistryError(f"devices[{index}] 必须是对象")
        # ★ enabled=false **不删条目**，只表示“不要连它”。删掉的话页面/回放/配置
        #   都看不见这台设备，回滚开关就成了“设备凭空消失”。
        spec = _spec_from_dict(device, index)
        if spec.instrument_id in seen:
            raise RegistryError(f"instrument_id 重复：{spec.instrument_id}")
        seen.add(spec.instrument_id)
        specs.append(spec)

    _reject_duplicate_endpoints(specs)
    return specs


def _reject_duplicate_endpoints(specs: list[InstrumentSpec]) -> None:
    """两台设备配同一个 host:port → 直接拒绝启动。

    ★ 这是「同一 host 只许一条 502 连接」的唯一代码级闸门。没有它的时候，
      把 214 的 host 抄成老设备的 `10.201.47.169`、devid 顺手也写成 188，
      通道核对会**通过**（那就是老设备的配置），平台于是对同一台 BTS 开第二条
      连接 —— 红线被踩，而从日志上看不出是配错了。

    legacy 条目也参与比对：老设备的 host 由 service.sh 驱动，但它确实占着这条连接。
    host 为空的条目不参与（还没配端点，谈不上冲突）。
    """
    seen: dict[tuple[str, int], str] = {}
    for spec in specs:
        host = (spec.host or "").strip()
        if not host:
            continue
        key = (host, int(spec.port or 502))
        other = seen.get(key)
        if other is not None:
            raise RegistryError(
                f"端点重复：{other} 与 {spec.instrument_id} 都配成 {host}:{key[1]}。"
                f"同一台 BTS Client 只允许一条 502 连接 —— 两台设备请用不同 host，"
                f"同一台设备上的多个 devid 请用同一条连接。")
        seen[key] = spec.instrument_id


def verify_channels(spec: InstrumentSpec, devinfo: dict[str, Any]) -> None:
    """核对声明通道与 `getdevinfo` 实际返回。

    少一路就抛 RegistryError，消息里列缺失通道名 —— 拒绝启动该设备，
    不允许“按声明猜”。多出来的通道不报错：同一个 BTS Client 可能还带别的设备。

    ★ 先单独核对 devid：地址是端点、devid 才是设备身份。连上了但 devid 不对，
      说明**走错门了**（host 配错、或者配到了另一台 BTS），这种错必须说清楚，
      不能混在“通道不一致”里让人以为只是少配了几路。
    """
    actual: set[str] = set()
    actual_devids: set[int] = set()
    for row in devinfo.get("channels") or []:
        if not isinstance(row, dict):
            continue
        try:
            actual.add(channel_key(row["devtype"], row["devid"],
                                   row["subdevid"], row["chlid"]))
            actual_devids.add(int(row["devid"]))
        except (KeyError, TypeError, ValueError):
            continue

    if spec.devid is not None and actual_devids and spec.devid not in actual_devids:
        where = f"{spec.host}:{spec.port}" if spec.host else "该地址"
        raise RegistryError(
            f"{spec.instrument_id} 走错门：{where} 返回的 devid 是 "
            f"{sorted(actual_devids)}，与声明的 devid={spec.devid} 不符。"
            f"检查 config/devices.json 里的 host 是不是配成了另一台 BTS。")

    missing = [ch for ch in spec.channels if ch not in actual]
    if missing:
        preview = "、".join(missing[:8])
        if len(missing) > 8:
            preview += f" …（共 {len(missing)} 路）"
        devids = f"（devid={sorted(actual_devids)}）" if actual_devids else ""
        raise RegistryError(
            f"{spec.instrument_id} 通道不一致：声明 {len(spec.channels)} 路，"
            f"设备返回 {len(actual)} 路{devids}；缺失：{preview}")


def groups(spec: InstrumentSpec) -> list[tuple[str, list[str]]]:
    """按小位机分组，组名 `单元 <subdevid>`（214 即 单元 1 … 单元 10）。"""
    by_sub: dict[int, list[str]] = {}
    for ch in spec.channels:
        parts = ch.split("-")
        if len(parts) != 4:
            raise RegistryError(f"{spec.instrument_id} 通道格式异常：{ch!r}")
        try:
            subdevid = int(parts[2])
            chlid = int(parts[3])
        except ValueError as exc:
            raise RegistryError(f"{spec.instrument_id} 通道格式异常：{ch!r}") from exc
        by_sub.setdefault(subdevid, []).append((chlid, ch))

    out: list[tuple[str, list[str]]] = []
    for subdevid in sorted(by_sub):
        ordered = [ch for _, ch in sorted(by_sub[subdevid], key=lambda item: item[0])]
        out.append((f"单元 {subdevid}", ordered))
    return out


def _unit_span(units: Iterable[int]) -> str:
    """`[1,2,3,4]` → 「单元 1–4」；不连续就逐个列。"""
    ordered = list(units)
    if ordered == list(range(ordered[0], ordered[-1] + 1)) and len(ordered) > 1:
        return f"单元 {ordered[0]}–{ordered[-1]}"
    return "单元 " + "、".join(str(u) for u in ordered)


def display_groups(spec: InstrumentSpec) -> list[tuple[str, list[str]]]:
    """**页面**分组：配置了 `zones` 就按温度分区，否则按小位机（单元）。

    214 现场是三个温区（45 ℃ / 60 ℃ / 低温），按单元平铺会让同温区被拆成
    好几段；这里只改展示，采集/核对仍以 `spec.channels` 为准。

    配置写错要**当场报错**，不能静默少画通道：
    单元重号、单元不存在都抛 `RegistryError`；没被任何分区覆盖的单元
    单独成组排在最后（不丢通道）。
    """
    if not spec.zones:
        return groups(spec)
    by_sub: dict[int, list[str]] = {}
    for name, channels in groups(spec):
        by_sub[int(name.split()[1])] = channels

    seen: set[int] = set()
    out: list[tuple[str, list[str]]] = []
    for label, units in spec.zones:
        rows: list[str] = []
        for unit in units:
            if unit in seen:
                raise RegistryError(
                    f"{spec.instrument_id} 的单元 {unit} 同时出现在多个温度分区")
            if unit not in by_sub:
                raise RegistryError(
                    f"{spec.instrument_id} 的温度分区「{label}」引用了不存在的"
                    f"单元 {unit}（通道清单只有单元 {sorted(by_sub)}）")
            seen.add(unit)
            rows.extend(by_sub[unit])
        out.append((f"{label}（{_unit_span(units)}）", rows))

    for unit in sorted(set(by_sub) - seen):
        out.append((f"单元 {unit}", by_sub[unit]))
    return out


def collect_channels_for(spec: InstrumentSpec) -> list[str]:
    """本次要落桶的通道；S1 的 214 是 collect=none → 空列表。"""
    mode = (spec.collect or "none").strip().lower()
    if mode == "none":
        return []
    if mode == "all":
        return list(spec.channels)
    if mode == "whitelist":
        declared = set(spec.channels)
        return [ch for ch in spec.collect_channels if not declared or ch in declared]
    raise RegistryError(f"{spec.instrument_id} 的 collect={spec.collect!r} 未知")


# ---------------------------------------------------------------------------
# 运行时：注册表里每台"非 legacy"设备 → 一个适配器 + 一条连接 + 一个线程
# ---------------------------------------------------------------------------

def _log(msg: str, level: str = "INFO") -> None:
    """日志格式与 collector.log 保持一致；延迟导入避免循环依赖。"""
    try:
        from collector import log as _collector_log
    except Exception:                      # pragma: no cover - 运行环境不完整时
        from datetime import datetime
        print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {level:<5} {msg}", flush=True)
        return
    _collector_log(msg, level)


def _default_client_factory(spec: "InstrumentSpec", audit_log: Path | None):
    """生产用：新建一条 TCP 连接并套上只读闸。

    ★ 每条连接只给一台设备、只给它的适配器线程用 —— 「同一 host 一条 502 连接」
      这条红线是靠“谁建连接谁独占”保证的，不靠调用方自觉。
    """
    from adapters.readonly import ReadOnlyClient
    from neware_client import NewareClient, TcpTransport

    def make() -> Any:
        transport = TcpTransport(spec.host, spec.port, 30.0)
        return ReadOnlyClient(NewareClient(transport, 30.0), audit_path=audit_log)

    return make


@dataclass
class Runtime:
    """设备运行时。S1 只有 214 一台，且 `collect=none`（只看不落桶）。"""

    data_dir: Path
    specs: list[InstrumentSpec] = field(default_factory=list)
    logs_dir: Path | None = None
    # 测试注入点：给 None 就走生产实现（真 TCP + 只读闸 + 真适配器）
    client_factory: Any = None
    adapter_factory: Any = None
    adapters: dict[str, Any] = field(default_factory=dict)
    # ★ 启动失败不再“永久跳过”：后台每隔 retry_interval 秒重试一次。
    #   214 那台 BTS 断电/软件没开时，旧行为要等人重启采集器才会再连；
    #   现在 BTS 恢复后最多等一个重试周期就自己接上（2026-12-14 现场问题）。
    retry_interval: float = 60.0
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False)
    _retry_stop: Any = field(default_factory=threading.Event, init=False, repr=False)
    _retry_thread: Any = field(default=None, init=False, repr=False)
    _retry_failed: list = field(default_factory=list, init=False, repr=False)
    _retry_logged: dict = field(default_factory=dict, init=False, repr=False)

    # -- 生命周期 ---------------------------------------------------------

    def start(self) -> None:
        """起每台设备的适配器。失败的设备进入后台重试，不影响采集主循环。"""
        import live_aggregator

        root = Path(self.data_dir)
        sink = live_aggregator.get_aggregator(root)
        logs = Path(self.logs_dir) if self.logs_dir else root.parent / "logs"
        failed: list[InstrumentSpec] = []
        for spec in self.specs:
            if spec.legacy:
                continue
            if not spec.enabled:
                _log(f"设备 {spec.instrument_id} 未启用（enabled=false），跳过")
                continue
            with self._lock:
                if spec.instrument_id in self.adapters:
                    continue
            try:
                self._start_spec(spec, sink, logs, root)
            except Exception as exc:      # noqa: BLE001
                _log(f"设备 {spec.instrument_id} 启动失败，"
                     f"每 {self.retry_interval:g}s 重试："
                     f"{type(exc).__name__}: {exc}", "ERROR")
                self._mark_disconnected(sink, spec.instrument_id, exc)
                failed.append(spec)
        if failed and not (self._retry_thread and self._retry_thread.is_alive()):
            self._retry_failed = failed
            self._retry_thread = threading.Thread(
                target=self._retry_loop, args=(sink, logs, root),
                name="device-retry", daemon=True)
            self._retry_thread.start()

    def _start_spec(self, spec: InstrumentSpec, sink: Any,
                    logs: Path, root: Path) -> None:
        """真正建连接并起适配器；失败直接抛，由 start()/重试线程接住。"""
        sink.activate(spec.instrument_id, list(spec.channels))
        factory = (self.adapter_factory
                   or self._real_adapter(spec, sink, logs, root))
        adapter = factory()
        adapter.start()
        with self._lock:
            if spec.instrument_id in self.adapters:
                try:
                    adapter.stop()
                except Exception:         # noqa: BLE001
                    pass
                return
            self.adapters[spec.instrument_id] = adapter
        _log(f"设备 {spec.instrument_id} 已启动"
             f"（{spec.host}:{spec.port}，{len(spec.channels)} 路，"
             f"collect={spec.collect}）")

    def _mark_disconnected(self, sink: Any, instrument_id: str,
                           exc: BaseException) -> None:
        """把失败写进快照：页面应显示“设备未连接”，不是“采集器忙”。"""
        try:
            sink.mark_disconnected(
                instrument_id, f"{type(exc).__name__}: {exc}")
        except Exception as exc2:         # noqa: BLE001
            _log(f"设备 {instrument_id} 未连接状态写入失败："
                 f"{type(exc2).__name__}: {exc2}", "WARN")

    def _retry_loop(self, sink: Any, logs: Path, root: Path) -> None:
        """失败设备的重试线程。成功即移出列表；全部成功后线程自己退出。"""
        while not self._retry_stop.wait(max(0.05, float(self.retry_interval))):
            for spec in list(self._retry_failed):
                if self._retry_stop.is_set():
                    return
                with self._lock:
                    if spec.instrument_id in self.adapters:
                        self._drop_failed(spec)
                        continue
                try:
                    self._start_spec(spec, sink, logs, root)
                except Exception as exc:  # noqa: BLE001
                    self._mark_disconnected(sink, spec.instrument_id, exc)
                    now = time.monotonic()
                    last = self._retry_logged.get(spec.instrument_id, 0.0)
                    if now - last >= 600:     # 每 10 分钟最多一条，别刷爆日志
                        self._retry_logged[spec.instrument_id] = now
                        _log(f"设备 {spec.instrument_id} 重试仍失败："
                             f"{type(exc).__name__}: {exc}", "WARN")
                else:
                    self._retry_logged.pop(spec.instrument_id, None)
                    self._drop_failed(spec)
                    _log(f"设备 {spec.instrument_id} 重试成功"
                         f"（{spec.host}:{spec.port}）")
            if not self._retry_failed:
                return

    def _drop_failed(self, spec: InstrumentSpec) -> None:
        try:
            self._retry_failed.remove(spec)
        except ValueError:
            pass

    def _real_adapter(self, spec: InstrumentSpec, sink: Any,
                      logs: Path, root: Path):
        from adapters.neware_stream import NewareStreamAdapter
        from channel_test_ledger import ChannelTestLedger

        def make() -> Any:
            audit = Path(logs) / f"readonly_{spec.instrument_id}.log"
            factory = self.client_factory or _default_client_factory(spec, audit)
            ledger = ChannelTestLedger(root / "channel_tests.jsonl",
                                       spec.instrument_id)
            return NewareStreamAdapter(spec, sink, ledger, root,
                                       client_factory=factory)

        return make

    def stop(self, timeout: float = 10.0) -> None:
        # 先停重试线程，免得它在我们拆适配器时又起一个新的
        self._retry_stop.set()
        thread = self._retry_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=min(timeout, 2.0))
        self._retry_thread = None
        with self._lock:
            items = list(self.adapters.items())
        for instrument_id, adapter in items:
            try:
                adapter.stop(timeout)
            except Exception as exc:      # noqa: BLE001
                _log(f"设备 {instrument_id} 停止异常：{type(exc).__name__}: {exc}",
                     "WARN")
        with self._lock:
            self.adapters.clear()
        self._retry_failed.clear()

    # -- 观测 -------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        with self._lock:
            items = list(self.adapters.items())
        for instrument_id, adapter in items:
            try:
                out[instrument_id] = dict(adapter.health())
            except Exception as exc:      # noqa: BLE001
                out[instrument_id] = {"error": f"{type(exc).__name__}: {exc}"}
        return out

    def bucket_channels(self) -> list[str]:
        """S1 恒为空：`collect=none`。S2 打开白名单后这里才会有内容。"""
        return [ch for spec in self.specs for ch in collect_channels_for(spec)]


def start_runtime(cfg: Any) -> Runtime:
    """按 collector 的 Config 起运行时。

    `--dry-run` 与 `--no-instruments` 都**不起任何适配器**：
    前者本来就不该碰设备，后者是排障开关（回到 v1.8 的“只有老 8 路”）。
    """
    import paths

    data_dir = Path(getattr(cfg, "data_dir", None) or paths.DATA_DIR)
    logs_dir = Path(getattr(cfg, "logs_dir", None) or paths.LOGS_DIR)
    if getattr(cfg, "dry_run", False) or not getattr(cfg, "instruments_enabled", True):
        _log("设备运行时未启用（--dry-run 或 --no-instruments）")
        return Runtime(data_dir=data_dir, specs=[], logs_dir=logs_dir)

    config_path = Path(getattr(cfg, "devices_config", None)
                       or paths.CONFIG_DIR / "devices.json")
    specs = load_registry(config_path)          # 缺文件 → 只有老 188，不抛异常
    runtime = Runtime(data_dir=data_dir, specs=specs, logs_dir=logs_dir)
    runtime.start()
    return runtime
