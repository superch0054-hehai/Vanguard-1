#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""guard.py 的离线测试：三条提示规则 + 倍率段排除 + 进行中末圈剔除。

    python selftest_guard.py
"""
import json
import tempfile
import unittest
from pathlib import Path

from _bootstrap import TMP  # noqa: E402,F401

import guard
import probe


def make_steps(cycles=6, caps=None, last_curr=-0.1, steptime_s=3600):
    """造一份最小工步层：每圈 dc + cc 各一行。caps 可指定每圈放电容量。"""
    rows = []
    caps = caps or [1.0] * cycles
    for i in range(1, cycles + 1):
        rows.append({
            "steptype": "dc", "stepid": "1", "cycleid": str(i),
            "steptime": str(steptime_s * 1000),
            "startcurr": str(last_curr if i == cycles else -0.1),
            "cap": str(caps[i - 1]), "eng": "0.1",
        })
        rows.append({
            "steptype": "cc", "stepid": "2", "cycleid": str(i),
            "steptime": str(steptime_s * 1000),
            "startcurr": "0.1", "cap": str(caps[i - 1]), "eng": "0.1",
        })
    return rows


def make_bucket(steps, finished=True):
    d = Path(tempfile.mkdtemp())
    (d / "steps.csv").write_text(
        "steptype,stepid,cycleid,steptime,startcurr,cap,eng\n"
        + "".join(",".join([r["steptype"], r["stepid"], r["cycleid"],
                            r["steptime"], r["startcurr"], r["cap"], r["eng"]])
                  + "\n" for r in steps),
        encoding="utf-8")
    (d / "progress.json").write_text(json.dumps({"finished": finished}),
                                     encoding="utf-8")
    return d


def row(step_type="dc", step_id="1", elapsed=100, status="working"):
    return {"deviceStatus": status, "stepType": step_type, "stepId": step_id,
            "stepTimeS": elapsed}


class GuardTests(unittest.TestCase):
    def test_retention_low_alerts(self):
        d = make_bucket(make_steps(caps=[1.0, 1.0, 1.0, 1.0, 1.0, 0.4]))
        ctx = guard.build_context(d)
        self.assertTrue(ctx.available)
        self.assertEqual(ctx.retention, 40.0)
        self.assertTrue(ctx.same_rate_block)
        alerts = guard.evaluate(row(), ctx, {})
        self.assertTrue(any("保持率" in a["text"] for a in alerts))
        self.assertTrue(all(a["level"] == "critical" for a in alerts
                            if "保持率" in a["text"]))

    def test_rate_block_excludes_retention_and_drop(self):
        # 末圈放电电流是基准圈的 5 倍 → 视为倍率段，不报保持率/骤降
        d = make_bucket(make_steps(caps=[1.0, 1.0, 1.0, 1.0, 1.0, 0.4],
                                   last_curr=-0.5))
        ctx = guard.build_context(d)
        self.assertFalse(ctx.same_rate_block)
        self.assertEqual(guard.evaluate(row(), ctx, {}), [])

    def test_needs_five_cycles(self):
        d = make_bucket(make_steps(cycles=4, caps=[1.0, 1.0, 1.0, 0.4]))
        ctx = guard.build_context(d)
        self.assertLess(ctx.cycle_count, guard.RETENTION_MIN_CYCLES)
        alerts = guard.evaluate(row(), ctx, {})
        self.assertFalse(any("保持率" in a["text"] for a in alerts))

    def test_capacity_drop_warns(self):
        d = make_bucket(make_steps(cycles=6,
                                   caps=[1.0, 1.0, 1.0, 1.0, 1.0, 0.8]))
        ctx = guard.build_context(d)
        self.assertAlmostEqual(ctx.last_drop_pct, 20.0, places=1)
        alerts = guard.evaluate(row(), ctx, {})
        self.assertTrue(any("下降 20%" in a["text"] for a in alerts))
        self.assertTrue(all(a["level"] == "warn" for a in alerts))

    def test_step_overrun_needs_two_hits(self):
        d = make_bucket(make_steps(cycles=3))
        ctx = guard.build_context(d)
        self.assertEqual(ctx.step_seconds[("dc", "1")], 3600.0)
        state = {}
        slow = row(elapsed=8000)          # > 3600×2
        self.assertEqual(guard.evaluate(slow, ctx, state), [])
        alerts = guard.evaluate(slow, ctx, state)
        self.assertTrue(any("工步" in a["text"] for a in alerts))
        # 恢复正常 → 计数清零，再连续两次才报
        self.assertEqual(guard.evaluate(row(elapsed=100), ctx, state), [])
        self.assertEqual(guard.evaluate(slow, ctx, state), [])
        self.assertTrue(guard.evaluate(slow, ctx, state))

    def test_overrun_floor_30_minutes(self):
        d = make_bucket(make_steps(cycles=3, steptime_s=60))
        ctx = guard.build_context(d)
        # 历史只有 1 分钟，但 30 分钟下限先拦住
        self.assertEqual(guard.evaluate(row(elapsed=1500), ctx, {}), [])
        self.assertEqual(guard.evaluate(row(elapsed=1500), ctx, {}), [])

    def test_running_test_last_cycle_dropped(self):
        # 进行中：末圈还在写（0.4），必须剔除，不能报 40%
        d = make_bucket(make_steps(caps=[1.0, 1.0, 1.0, 1.0, 1.0, 0.4]),
                        finished=False)
        ctx = guard.build_context(d)
        self.assertTrue(ctx.available)
        self.assertIsNotNone(ctx.retention)
        self.assertGreaterEqual(ctx.retention, guard.RETENTION_LOW_PCT)
        self.assertEqual(guard.evaluate(row(), ctx, {}), [])

    def test_normal_data_no_alerts(self):
        d = make_bucket(make_steps(caps=[1.0, 1.0, 1.0, 1.0, 0.98, 0.97]))
        ctx = guard.build_context(d)
        self.assertTrue(ctx.available)
        self.assertEqual(guard.evaluate(row(), ctx, {}), [])

    def test_missing_steps_returns_empty_context(self):
        d = Path(tempfile.mkdtemp())
        ctx = guard.build_context(d)
        self.assertFalse(ctx.available)
        self.assertEqual(guard.evaluate(row(), ctx, {}), [])


class CollectorHookTests(unittest.TestCase):
    def test_attach_alerts_fills_snapshot_rows(self):
        import collector as C

        root = Path(tempfile.mkdtemp())
        bucket = root / "channel=27-188-10-1" / "testid=282"
        bucket.mkdir(parents=True)
        steps = make_steps(caps=[1.0, 1.0, 1.0, 1.0, 1.0, 0.4])
        (bucket / "steps.csv").write_text(
            "steptype,stepid,cycleid,steptime,startcurr,cap,eng\n"
            + "".join(",".join([r["steptype"], r["stepid"], r["cycleid"],
                                r["steptime"], r["startcurr"], r["cap"],
                                r["eng"]]) + "\n" for r in steps),
            encoding="utf-8")
        (bucket / "progress.json").write_text(json.dumps({"finished": False}),
                                              encoding="utf-8")

        col = C.Collector.__new__(C.Collector)
        col.root = root
        col._guard_state = {}
        col._guard_last = {}
        rows = [dict(row(elapsed=100), channel="27-188-10-1", testId="282")]
        col._attach_alerts(rows)
        self.assertEqual(rows[0]["retention"], 100.0)   # 进行中末圈被剔除
        # 换一份已经低于 50% 的数据（末圈 0.4 且已完成）
        (bucket / "progress.json").write_text(json.dumps({"finished": True}),
                                              encoding="utf-8")
        guard.clear_cache()
        rows2 = [dict(row(elapsed=100), channel="27-188-10-1", testId="282")]
        col._attach_alerts(rows2)
        self.assertEqual(rows2[0]["retention"], 40.0)
        self.assertTrue(any("保持率" in a["text"] for a in rows2[0]["alerts"]))

    def test_first_empty_evaluation_is_silent(self):
        import contextlib
        import io
        import collector as C

        col = C.Collector.__new__(C.Collector)
        col.root = Path(tempfile.mkdtemp())      # 没有任何桶 → 无告警
        col._guard_state = {}
        col._guard_last = {}
        rows = [dict(row(elapsed=100), channel="27-188-10-1", testId="282")]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            col._attach_alerts(rows)
        # 第一次评估就是"无告警" → 不该打"已解除"
        self.assertNotIn("已解除", buf.getvalue())


if __name__ == "__main__":
    probe  # 保证导入不报错（口径来源）
    unittest.main(verbosity=2)
