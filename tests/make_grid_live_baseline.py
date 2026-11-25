#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S1-6 前置：冻结 `grid_live.read_snapshots()` **改动前**的输出。

四组固定输入（固定 now，不依赖 time.time()），把结果存成字面量。
改完 grid_live.py 后逐字段比对；任一字段、文案、顺序变化立刻红。

注意：这个脚本必须在 grid_live.py 被修改**之前**跑，跑一次就够。
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "app"))

import grid_live  # noqa: E402

NOW = 1764014400.0  # 2026-11-25 12:00:00 +08:00，固定在字面量里


def _iso(offset_s: float) -> str:
    return datetime.fromtimestamp(NOW - offset_s).astimezone().isoformat(timespec="seconds")


def _row(key: str, **kw):
    row = grid_live.empty_snapshot(key)
    row.update(deviceStatus="working", status="running", statusAt=_iso(3),
               valuesAt=_iso(3), testId="282", volt=3.72, curr=0.0014,
               cap=0.501, eng=1.83, stepType="rest", stepTimeS=120.0,
               cycleId="908", stepId="3", updateAt=_iso(3), barcode=None,
               message="", stale=False, reservepause="0", alerts=[], retention=None)
    row.update(kw)
    return row


CASES = {
    # 1) 新鲜：顶层 updated_at 3 秒前，7 行有数据 + 1 行缺 → read 会补空行
    "fresh": {
        "schema_version": 1, "source": "collector", "updated_at": _iso(3),
        "stale_after_s": 30,
        "channels": [
            _row("27-188-10-1"),
            _row("27-188-10-2", volt=3.68, testId="176"),
            _row("27-188-10-3", deviceStatus="stop", status="warn", volt=None,
                 valuesAt=None, testId=None, message="实时数据暂不可读"),
            _row("27-188-10-4", deviceStatus="finish", status="warn", testId="345"),
            _row("27-188-10-5", deviceStatus="protect", status="error", testId="282",
                 alerts=[{"text": "保持率 <50%", "level": "warn"}]),
            _row("27-188-10-6"),
            _row("27-188-10-7"),
            # 27-188-10-8 故意缺席：验证补空行
        ],
    },
    # 2) 过期 120 秒
    "stale": {
        "schema_version": 1, "source": "collector", "updated_at": _iso(120),
        "stale_after_s": 30,
        "channels": [_row("27-188-10-1")],
    },
    # 3) 老式单行、无 schema_version
    "single_no_version": {
        "updated_at": _iso(1),
        "channels": [{"channel": "27-188-10-1", "volt": 3.7}],
    },
    # 4) 无文件 → 由脚本单独处理
}


def build() -> dict:
    out: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        for name, payload in CASES.items():
            d = Path(tmp) / name
            d.mkdir()
            (d / "grid_live.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            rows = grid_live.read_snapshots(d, now=NOW)
            out[name] = {"input": payload, "output": rows}
        missing = Path(tmp) / "missing"
        missing.mkdir()
        out["missing_file"] = {"input": None,
                               "output": grid_live.read_snapshots(missing, now=NOW)}
    return out


def main() -> int:
    data = {"frozen_at_now": NOW,
            "signature": list(__import__("inspect").signature(
                grid_live.read_snapshots).parameters),
            "live_channels": list(grid_live.LIVE_CHANNELS),
            "schema_version": grid_live.SCHEMA_VERSION,
            "cases": build()}
    dest = HERE / "fixtures" / "grid_live_v1_baseline.json"
    dest.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True),
                    encoding="utf-8")
    print(f"wrote {dest} ({dest.stat().st_size} bytes)")
    for name in data["cases"]:
        print(f"  {name}: {len(data['cases'][name]['output'])} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
