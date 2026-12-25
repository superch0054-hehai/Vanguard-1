#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 数据契约 v1：canonical 列、语义口径与 dataset_id。

★ 本模块是契约的**唯一真相**。镜像文档
  `docs/superpowers/plans/2026-12-08-Agent数据契约-v1.md` 只做解释；
  两边不一致时以这里的常量为准。

★ 本模块**不 import console**（console 以 __main__ 运行会被重复导入成两份），
  也不改 probe/dataset_info 的现有函数与口径。
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

import paths

CONTRACT_VERSION = "1.0"

# 11 列 canonical 点表。顺序就是对外承诺的顺序，别随手调换。
CANONICAL_COLUMNS = (
    "seq", "step", "cycle", "kind",
    "t_step_ms", "t_abs",
    "voltage_v", "current_a", "capacity_ah", "energy_wh", "dcir_mohm",
)

# 厂商原始列 → canonical 列。只做重命名，值不改（单位见 SEMANTIC_RULES ①）。
VENDOR_TO_CANONICAL = {
    "seqid": "seq",
    "stepid": "step",
    "cycleid": "cycle",
    "steptype": "kind",
    "testtime": "t_step_ms",
    "atime": "t_abs",
    "volt": "voltage_v",
    "curr": "current_a",
    "cap": "capacity_ah",
    "eng": "energy_wh",
    "dcir": "dcir_mohm",
}

# 厂商列里**明确不进 canonical 点表**的字段，含义写在这里，避免以后反复猜。
IGNORED_VENDOR_COLUMNS = {
    "startseqid": "工步覆盖的明细序号起点：把明细行落回工步的定位元数据，不是测量量",
    "endseqid": "工步覆盖的明细序号终点：同上，只用于定位",
    "stepindex": "整个测试里全局累加的工步序号；canonical 的 step 用循环内 stepid",
    "startvolt": "工步开始时的电压快照（V）；逐点电压已由 volt → voltage_v 表达",
    "endvolt": "工步结束时的电压快照（V）；逐点电压已由 volt → voltage_v 表达",
    "startcurr": "工步开始时的电流快照（A）；逐点电流已由 curr → current_a 表达",
    "endcurr": "工步结束时的电流快照（A）；逐点电流已由 curr → current_a 表达",
    "dbc": "设备扩展位（嵌套结构），当前不参与指标，明细落库也不收",
}

# 三条语义口径（唯一真相在这里；镜像文档只做展开说明）。
SEMANTIC_RULES = (
    "原始单位：电流 A、容量 Ah、能量 Wh、DCIR mΩ；只有展示层才把 A/Ah/Wh ×1000 "
    "换成 mA/mAh/mWh，DCIR 保持 mΩ（不再乘 1000）。",
    "cycle 必须用 probe.group_cycles 的顺序号（1..N），不能直接用原始 cycleid"
    "（多段循环方案下会重复）；t_step_ms 每个工步归零，只能做工步内相对时间，"
    "不能当跨工步的键。",
    "逐圈指标只算放电容量 > 0 的圈；finished=False 时剔除末圈；容量保持率基准是"
    "第 4 圈，数据未到第 4 圈时保持率为 null（不许拿第 1 圈凑）。",
)

# dataset_id 的形状：<instrument_id>:<channel>:<testid>，三段都不许为空。
_INSTRUMENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_CHANNEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_TESTID_RE = re.compile(r"^\d+$")
_SOURCE_RUN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# 新威通道必须是完整四段：devtype-devid-subdevid-chlid（短名 10-1 只用于展示）。
_NEWARE_CHANNEL_RE = re.compile(r"^\d+-\d+-\d+-\d+$")


def _text(value: Any) -> str:
    """转成去掉首尾空白的字符串；None 当空串。"""
    return "" if value is None else str(value).strip()


def _as_int(value: Any) -> int | None:
    """宽松转 int（与 probe._as_int 同风格）；转不了返回 None。"""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _is_neware_instrument(instrument_id: str) -> bool:
    return instrument_id == "neware_bts" or instrument_id.startswith("neware_bts_")


def make_dataset_id(instrument_id: Any, channel: Any, testid: Any) -> str:
    """拼 `<instrument_id>:<channel>:<testid>`；任一段为空则返回空串。

    ★ 这里只负责拼装，不在拼装时偷偷放宽/收紧格式 —— 能不能用统一问
      `is_valid_dataset_id()`，免得两套规则漂移。
    """
    parts = (_text(instrument_id), _text(channel), _text(testid))
    if not all(parts):
        return ""
    return ":".join(parts)


def parse_dataset_id(value: Any) -> dict[str, str] | None:
    """解析 dataset_id；非法（缺段/多冒号/非法字符/空段）返回 None。"""
    if not isinstance(value, str):
        return None
    parts = value.split(":")
    if len(parts) != 3:
        return None
    instrument_id, channel, testid = parts
    if not _INSTRUMENT_RE.fullmatch(instrument_id):
        return None
    if not _CHANNEL_RE.fullmatch(channel):
        return None
    if not (_TESTID_RE if _is_neware_instrument(instrument_id) else _SOURCE_RUN_RE).fullmatch(testid):
        return None
    if _is_neware_instrument(instrument_id) and not _NEWARE_CHANNEL_RE.fullmatch(channel):
        return None
    return {"instrument_id": instrument_id, "channel": channel, "testid": testid}


def is_valid_dataset_id(value: Any) -> bool:
    return parse_dataset_id(value) is not None


def _load_devices() -> list[dict[str, Any]]:
    """只读 config/devices.json；读不到/读坏了都当没有设备（不抛异常）。"""
    try:
        payload = json.loads(
            (paths.CONFIG_DIR / "devices.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return []
    devices = payload.get("devices") if isinstance(payload, dict) else payload
    if not isinstance(devices, list):
        return []
    return [d for d in devices if isinstance(d, dict)]


def load_devices() -> list[dict[str, Any]]:
    """公开的只读设备清单（解析逻辑仍只有 `_load_devices` 一份）。

    查询工具要区分「注册了但 collect=none」的设备（214）与「根本不认识」的设备，
    所以需要读 devices.json；这里只做包装，**不复制第二份解析逻辑**。
    """
    return _load_devices()


def instrument_for_channel(channel: Any, devices: Iterable[dict[str, Any]] | None = None,
                           devtype: Any = None, devid: Any = None) -> str:
    """由通道/设备号找 instrument_id。

    顺序（2026-12-08 计划 §0 的校正）：
      1. `devices[].channels` 精确匹配 —— 188 只有 channels，没有 devid/devtype；
      2. `(devtype, devid)` 匹配 —— 214 的配置形态；
      3. 回退 `neware_bts_<devid>`；devid 为空则不回退，返回 ""。

    `devices=None` 时读 `config/devices.json`（只读；异常返回 []）。
    """
    ch = _text(channel)
    pool: Any = _load_devices() if devices is None else devices
    if isinstance(pool, dict):
        pool = pool.get("devices")
    pool = list(pool) if isinstance(pool, (list, tuple)) else []

    if ch:
        for dev in pool:
            if not isinstance(dev, dict):
                continue
            channels = dev.get("channels")
            if isinstance(channels, (list, tuple)) and ch in {_text(x) for x in channels}:
                instrument_id = _text(dev.get("instrument_id"))
                if instrument_id:
                    return instrument_id

    if devtype is not None and devid is not None:
        want_type, want_id = _as_int(devtype), _as_int(devid)
        if want_type is not None and want_id is not None:
            for dev in pool:
                if not isinstance(dev, dict):
                    continue
                if (_as_int(dev.get("devtype")) == want_type
                        and _as_int(dev.get("devid")) == want_id):
                    instrument_id = _text(dev.get("instrument_id"))
                    if instrument_id:
                        return instrument_id

    if devid is not None:
        want_id = _as_int(devid)
        if want_id is not None:
            return f"neware_bts_{want_id}"
    return ""


def dataset_id_for_record(rec: dict[str, Any],
                          devices: Iterable[dict[str, Any]] | None = None) -> str:
    """从 manifest 记录（channel/testid/devtype/devid）生成 dataset_id。

    记录不完整、找不到 instrument、或拼出来不符合契约时返回 ""。
    """
    if not isinstance(rec, dict):
        return ""
    if rec.get("source_binding"):
        parsed = parse_dataset_id(rec.get("dataset_id"))
        if (parsed and parsed["instrument_id"] == rec.get("instrument_id")
                and parsed["channel"] == str(rec.get("channel"))
                and parsed["testid"] == str(rec.get("testid"))):
            return rec["dataset_id"]
        return ""
    channel, testid = rec.get("channel"), rec.get("testid")
    if not _text(channel) or not _text(testid):
        return ""
    instrument_id = instrument_for_channel(
        channel, devices=devices,
        devtype=rec.get("devtype"), devid=rec.get("devid"))
    if not instrument_id:
        return ""
    dataset_id = make_dataset_id(instrument_id, channel, testid)
    return dataset_id if is_valid_dataset_id(dataset_id) else ""


def content_version(rec: dict[str, Any]) -> str:
    """内容版本：新记录优先明细+工步的组合指纹；旧记录保持原有回退。

    ★ 为什么指纹优先：`collected_at` 每次 manifest upsert 都会刷新，
      增量期间版本每 tick 都在变 —— 它不是"哪一版数据"，只是"最后一次记录时间"。
      新指纹覆盖 detail 与 steps；仅工步改变也会变，避免 SOH 结果变而版本没变。

    ★ 兼容：老记录没有 `fingerprint` 字段，此时退回 `dataset_version()`，
      与加这个函数之前的行为一致（不改变既有调用方的结果）。
    """
    if not isinstance(rec, dict):
        return ""
    fp = rec.get("fingerprint")
    if isinstance(fp, dict):
        for key in ("content_sha256", "detail_sha256", "steps_sha256"):
            value = _text(fp.get(key))
            if value:
                return value[:12]
    return dataset_version(rec)


def dataset_version(rec: dict[str, Any]) -> str:
    """数据集版本：优先 `collected_at`，没有就用 `step_count`，都没有返回空串。"""
    if not isinstance(rec, dict):
        return ""
    collected_at = _text(rec.get("collected_at"))
    if collected_at:
        return collected_at
    step_count = _text(rec.get("step_count"))
    return step_count


__all__ = [
    "CONTRACT_VERSION",
    "CANONICAL_COLUMNS",
    "VENDOR_TO_CANONICAL",
    "IGNORED_VENDOR_COLUMNS",
    "SEMANTIC_RULES",
    "make_dataset_id",
    "parse_dataset_id",
    "is_valid_dataset_id",
    "load_devices",
    "instrument_for_channel",
    "dataset_id_for_record",
    "dataset_version",
    "content_version",
]
