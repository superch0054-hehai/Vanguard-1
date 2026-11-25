#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S1-13：10 分钟（120 tick）离线回放验收。

做四件事，任何一条不满足就非零退出：

1. **88 行恒定**：每个 tick 之后 `grid_live.json` 都是 8 条老设备 + 80 条 214；
2. **老 8 行等价**：同一批行分别走"旧单设备写者"和"新聚合器"，`read_snapshots`
   投影到 v1 的 21 个字段后必须逐字段相等（v2 新增的 instrument_id/slot 不计）；
3. **只读**：回放期间发出的命令必须全部在只读白名单内（一条控制命令都不许出现）；
4. **testid 预算**：`inquiredf` 总次数不超过 `burst 冲满 80 路 + 稳态 probe × tick`。

用法（本地，不连设备、不部署）：
    python scripts/replay_214.py                 # 120 tick
    python scripts/replay_214.py --ticks 20      # 快速冒烟
    python scripts/replay_214.py --keep          # 保留临时目录便于看文件
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "app", ROOT / "tests"):
    sys.path.insert(0, str(_p))

import grid_live                                    # noqa: E402
import instruments                                  # noqa: E402
import live_aggregator                              # noqa: E402
from adapters.neware_stream import NewareStreamAdapter   # noqa: E402
from adapters.readonly import READONLY_COMMANDS, ReadOnlyClient  # noqa: E402
from channel_test_ledger import ChannelTestLedger        # noqa: E402
from neware_client import NewareClient                   # noqa: E402
from selftest_neware_stream import ReplayTransport, V1_KEYS  # noqa: E402

INSTRUMENT_ID = "neware_bts_214"


def _legacy_rows() -> list[dict]:
    """老 8 路的行：形状与 collector.live_pass 产出的完全一致（不造新字段）。"""
    now = time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    rows = []
    for i, key in enumerate(grid_live.LIVE_CHANNELS, 1):
        row = grid_live.empty_snapshot(key)
        row.update(deviceStatus="working", status="running", testId=str(280 + i),
                   volt=3.70 + i / 100, curr=0.0014, cap=0.501, eng=1.83,
                   stepType="rest", stepTimeS=120.0, cycleId="908", stepId="3",
                   updateAt=now, statusAt=now, valuesAt=now, barcode=None,
                   message="", reservepause="0", alerts=[], retention=None)
        rows.append(row)
    return rows


def _project(rows: list[dict]) -> list[dict]:
    """只留 v1 的 21 个字段 —— v2 新增的 instrument_id/slot 不参与等价比较。"""
    return [{k: row.get(k) for k in V1_KEYS} for row in rows]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", type=int, default=120, help="回放多少个 5 秒 tick（默认 120 = 10 分钟）")
    ap.add_argument("--keep", action="store_true", help="保留临时目录")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="replay214_"))
    new_dir, old_dir = tmp / "new", tmp / "old"
    new_dir.mkdir()
    old_dir.mkdir()

    fails: list[str] = []
    legacy = _legacy_rows()

    # 对照组：旧单设备写者写一份 v1 快照（等价性基准）
    grid_live.write_snapshot(old_dir, legacy)
    expected = _project(grid_live.read_snapshots(old_dir))

    # 被测：聚合器 + 214 适配器（回放夹具，不连设备）
    transport = ReplayTransport()
    spec = next(s for s in instruments.load_registry(ROOT / "config" / "devices.json")
                if s.instrument_id == INSTRUMENT_ID)
    aggregator = live_aggregator.get_aggregator(new_dir)
    ledger = ChannelTestLedger(new_dir / "channel_tests.jsonl", INSTRUMENT_ID)
    adapter = NewareStreamAdapter(
        spec, aggregator, ledger, new_dir,
        client_factory=lambda: ReadOnlyClient(NewareClient(transport, 30.0)))
    adapter.start()

    row_counts: list[int] = []
    inquiredf_total = 0
    started = time.time()
    try:
        for _ in range(args.ticks):
            live_aggregator.publish_rows(new_dir, legacy)
            stats = adapter.tick()
            inquiredf_total += int(stats.get("inquiredf") or 0)
            payload = json.loads((new_dir / "grid_live.json").read_text(encoding="utf-8"))
            rows = payload.get("channels") or []
            row_counts.append(len(rows))
    finally:
        adapter.stop()
        for key in list(live_aggregator._AGGREGATORS):   # 单例缓存按 data_dir
            try:
                live_aggregator._AGGREGATORS.pop(key, None)
            except Exception:      # noqa: BLE001
                pass

    elapsed = time.time() - started

    # 1) 行数恒定 88
    bad = [n for n in row_counts if n != 88]
    if bad:
        fails.append(f"行数不是 88 的 tick：{len(bad)} 个（首个 {bad[0]}）")

    # 2) 老 8 行与旧写者等价
    got = _project(grid_live.read_snapshots(new_dir))
    if got != expected:
        diff = [i for i, (a, b) in enumerate(zip(got, expected)) if a != b]
        fails.append(f"老 8 行与旧写者不等价：{len(diff)} 行不同（首个索引 {diff[:1]}）")

    # 3) 只读：发出的命令必须全在白名单
    illegal = sorted({c for c in transport.calls if c not in READONLY_COMMANDS})
    if illegal:
        fails.append(f"回放期间出现非只读命令：{illegal}")

    # 4) inquiredf 预算
    burst = int(spec.testid_burst_per_tick)
    probe = int(spec.testid_probe_per_tick)
    cap = -(-len(spec.channels) // burst) * burst + probe * args.ticks
    if inquiredf_total > cap:
        fails.append(f"inquiredf {inquiredf_total} 次超过上限 {cap}")

    print(f"回放 {args.ticks} tick（{elapsed:.2f}s，虚拟 5 秒/tick）")
    print(f"  行数：{'恒 88' if not bad else f'异常 {len(bad)} 个 tick'}")
    print(f"  老 8 行等价：{'是' if got == expected else '否'}")
    print(f"  命令总数：{len(transport.calls)}"
          f"（inquiredf {inquiredf_total}，上限 {cap}；getchlstatus "
          f"{transport.calls.count('getchlstatus')}，inquire {transport.calls.count('inquire')}）")
    print(f"  非只读命令：{illegal or '无'}")
    print(f"  临时目录：{tmp}{'' if args.keep else '（跑完删除）'}")

    if fails:
        for item in fails:
            print(f"❌ {item}")
        return 1
    print("✅ S1-13 回放验收通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
