#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T4a：214 真机只读验证（**用真正要上线的适配器跑**，不另写一套探测）。

和 S1-13 的回放脚本的区别：这里连的是真设备。除此之外完全相同——
`NewareStreamAdapter` + `ReadOnlyClient` 就是生产代码，所以这一步验的就是要上线的东西。

安全边界（写进代码，不靠自觉）：
* 只允许 `--i-understand-readonly` 才跑，避免误触；
* 快照**不写** `runtime/data/`（用一个只打印的 sink），不产生桶、不碰生产快照；
* 台账不写文件（空实现）；
* 命令全部经过 `ReadOnlyClient`，start/stop/pause/light 等一条都发不出去。

用法（在盒子上，用户在场时）：
    cd ~/batterylab
    python3 scripts/probe_214_live.py --i-understand-readonly --ticks 5
    python3 scripts/probe_214_live.py --i-understand-readonly --ticks 5 --out /tmp/probe214.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path


def _app_dir() -> Path:
    """定位 app/：这个脚本会被 scp 到 /tmp 跑（T4a 不部署），所以不能只靠相对路径。"""
    candidates = []
    if os.environ.get("BATTERYLAB_APP_DIR"):
        candidates.append(Path(os.environ["BATTERYLAB_APP_DIR"]))
    if os.environ.get("BATTERYLAB_ROOT"):
        candidates.append(Path(os.environ["BATTERYLAB_ROOT"]) / "app")
    candidates.append(Path(__file__).resolve().parents[1] / "app")
    for cand in candidates:
        if (cand / "neware_client.py").exists():
            return cand
    raise SystemExit(
        "找不到 app/ 目录：请设 BATTERYLAB_APP_DIR（如 ~/batterylab/app）"
        "或 BATTERYLAB_ROOT，或把脚本放回仓库 scripts/ 下运行")


APP_DIR = _app_dir()
ROOT = APP_DIR.parent
# ★ sandbox 校验（盒子还没部署新模块时用）：把仓库里的新模块放进一个目录，
#   用 BATTERYLAB_SHADOW_DIR 指过去，它排在已部署 app/ **前面**生效。
#   只读地覆盖，不写 ~/batterylab，不算部署。
_SHADOW = os.environ.get("BATTERYLAB_SHADOW_DIR")
if _SHADOW:
    sys.path.insert(0, str(APP_DIR))
    sys.path.insert(0, str(Path(_SHADOW)))
else:
    sys.path.insert(0, str(APP_DIR))

import instruments                                   # noqa: E402
from adapters.neware_stream import NewareStreamAdapter    # noqa: E402
from adapters.readonly import ReadOnlyClient              # noqa: E402
from neware_client import NewareClient, TcpTransport      # noqa: E402

INSTRUMENT_ID = "neware_bts_214"


class _PrintSink:
    """只收行、只计数，不写任何文件。"""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.activated: dict[str, list[str]] = {}

    def activate(self, instrument_id: str, channels) -> None:
        self.activated[instrument_id] = list(channels)

    def publish(self, instrument_id: str, rows) -> None:
        self.rows = list(rows)

    def health(self) -> dict:
        return {}


class _NullLedger:
    def note(self, *a, **kw) -> bool:
        return False

    def load(self) -> list[dict]:
        return []

    def get(self, channel: str):
        return None


def _print_table(rows: list[dict], limit: int = 12) -> None:
    head = f"{'通道':<14}{'状态':<10}{'测试号':>7}{'电压':>10}{'电流':>12}{'容量':>10}"
    print(head)
    print("-" * len(head))
    shown = rows[:limit]
    for row in shown:
        print(f"{str(row.get('channel')):<14}{str(row.get('deviceStatus')):<10}"
              f"{str(row.get('testId') or '-'):>7}"
              f"{_num(row.get('volt'), 4):>10}{_num(row.get('curr'), 8):>12}"
              f"{_num(row.get('cap'), 6):>10}")
    if len(rows) > limit:
        print(f"… 其余 {len(rows) - limit} 路略（完整数据用 --out 落到文件）")


def _num(value, digits: int) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.{digits}g}"
    except (TypeError, ValueError):
        return str(value)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--i-understand-readonly", action="store_true",
                    help="确认只读、无人操作设备时使用")
    ap.add_argument("--ticks", type=int, default=5, help="跑几个 5 秒 tick（默认 5）")
    ap.add_argument("--interval", type=float, default=5.0, help="tick 间隔秒")
    ap.add_argument("--out", help="把结果写成 JSON（默认只打印）")
    ap.add_argument("--config", default=str(ROOT / "config" / "devices.json"))
    args = ap.parse_args()

    if not args.i_understand_readonly:
        print("拒绝执行：这个脚本会连接真设备。请加 --i-understand-readonly "
              "并在设备空闲/维护窗口运行。", file=sys.stderr)
        return 2

    specs = instruments.load_registry(Path(args.config))
    spec = next((s for s in specs if s.instrument_id == INSTRUMENT_ID), None)
    if spec is None:
        print(f"注册表里没有 {INSTRUMENT_ID}（{args.config}）", file=sys.stderr)
        return 2

    tmp = Path(tempfile.mkdtemp(prefix="probe214_"))
    sink = _PrintSink()
    transport = TcpTransport(spec.host, spec.port, 30.0)
    client = ReadOnlyClient(NewareClient(transport, 30.0),
                            audit_path=tmp / "readonly_audit.log")

    def factory():
        return client          # 一次运行只用这一条连接

    adapter = NewareStreamAdapter(spec, sink, _NullLedger(), tmp,
                                  client_factory=factory)
    result: dict = {"target": f"{spec.host}:{spec.port}",
                    "instrument_id": spec.instrument_id,
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "ticks": [], "rows": [], "errors": []}
    try:
        print(f"连接 {spec.host}:{spec.port}（{len(spec.channels)} 路），只读……")
        if not spec.enabled:
            print("  注：注册表里这台设备是 enabled=false（采集服务不会连它）；"
                  "本次是手动只读验证，所以照常连。")
        adapter.start()        # 同步核对通道，然后自己起后台线程
        print(f"通道核对通过，线程已启动（每 {spec.live_interval:g} 秒一个 tick）\n")
        # ★ 不要手动调 adapter.tick()：后台线程已经在 tick，两个线程共用一个 socket
        #   会让请求/回包交叉（2026-11-25 T4a 第一次就是这么把自己的数据弄脏的）。
        for index in range(max(1, args.ticks)):
            time.sleep(args.interval)
            health = adapter.health()
            rows = adapter.rows()
            result["ticks"].append(health)
            print(f"[观察 {index + 1}/{args.ticks}] tick {health.get('ticks')} · "
                  f"行 {len(rows)} · 已缓存测试号 {health.get('cached_testids')} · "
                  f"connected {health.get('connected')} · errors {health.get('errors')}")
        rows = adapter.rows()
        result["rows"] = rows
        result["health"] = adapter.health()
        print()
        _print_table(rows)
        connected = (result["health"] or {}).get("connected")
        print(f"\n连接状态：{connected}；行数 {len(rows)}；"
              f"有测试号 {sum(1 for r in rows if r.get('testId'))}/{len(rows)}")
        if len(rows) != len(spec.channels):
            result["errors"].append(f"行数 {len(rows)} != 声明 {len(spec.channels)}")
    except Exception as exc:      # noqa: BLE001
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        print(f"\n❌ 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
    finally:
        try:
            adapter.stop()
        finally:
            transport.close()
        result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        if args.out:
            Path(args.out).write_text(
                json.dumps(result, ensure_ascii=False, indent=1, default=str),
                encoding="utf-8")
            print(f"结果已写入 {args.out}")
        print(f"审计日志：{tmp / 'readonly_audit.log'}"
              f"（应为空或不存在 = 没有任何非只读命令尝试）")

    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
