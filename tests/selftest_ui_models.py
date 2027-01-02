#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视图模型测试：实验派生、今天聚合、报告列表、坏数据容错。"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

from _bootstrap import TMP  # noqa: E402

from ui import view_models as vm  # noqa: E402
from ui.pages import today as today_page  # noqa: E402

FAILS: list[str] = []
COUNT = 0


def check(cond, label: str, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if cond:
        print("  PASS", label)
    else:
        print("  FAIL", label, detail)
        FAILS.append(label)


def _write(root: Path, share: Path) -> None:
    if root.exists():
        shutil.rmtree(root)
    if share.exists():
        shutil.rmtree(share)
    root.mkdir(parents=True)
    share.mkdir(parents=True)
    recs = [
        {"key": "27-188-10-1|1", "channel": "27-188-10-1", "devtype": 27, "devid": 188,
         "subdevid": 10, "chlid": 1, "testid": "1", "barcode": "B1-a",
         "collected_at": "2026-11-19T10:00:00", "upload_complete": True,
         "soh": {"available": True, "cycle_count": 38, "capacity_retention_pct": 95.8}},
        {"key": "27-188-10-2|2", "channel": "27-188-10-2", "devtype": 27, "devid": 188,
         "subdevid": 10, "chlid": 2, "testid": "2", "barcode": "B1-b",
         "collected_at": "2026-11-19T10:05:00", "upload_complete": True,
         "soh": {"available": True, "cycle_count": 38, "capacity_retention_pct": 95.1}},
        {"key": "27-188-10-3|3", "channel": "27-188-10-3", "devtype": 27, "devid": 188,
         "subdevid": 10, "chlid": 3, "testid": "3", "barcode": "solo",
         "collected_at": "2026-11-19T09:00:00", "upload_complete": False},
    ]
    lines = [json.dumps(r, ensure_ascii=False) for r in recs]
    lines.insert(1, "{ 坏行，应该跳过")
    (root / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / "start_params.json").write_text(json.dumps({
        "27-188-10-1": {"batch": "B1"},
        "27-188-10-2": {"batch": "B1"},
    }), encoding="utf-8")
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    (root / "grid_live.json").write_text(json.dumps({
        "updated_at": now,
        "channels": [
            {"channel": "27-188-10-1", "status": "running", "deviceStatus": "working", "testId": "1"},
            {"channel": "27-188-10-2", "status": "running", "deviceStatus": "working", "testId": "2"},
            {"channel": "27-188-10-3", "status": "offline", "deviceStatus": "stop", "testId": "3"},
        ],
    }), encoding="utf-8")
    report_dir = share / "报告任务"
    report_dir.mkdir()
    (report_dir / "SOH分析报告_10-1_vs_10-2.html").write_text("<html>x</html>", encoding="utf-8")


def main() -> int:
    root = TMP / "ui_models_data"
    share = TMP / "ui_models_share"
    _write(root, share)

    exps = vm.derive_experiments(root)
    by_name = {e["name"]: e for e in exps}
    check("B1" in by_name, "同批次聚合成一个实验")
    if "B1" in by_name:
        e = by_name["B1"]
        check(e["sample_count"] == 2, "批次实验有两个样本")
        check(e["state"] == "运行中", "批次实验状态来自快照")
        check(e["channels"] == ["10-1", "10-2"], "批次实验通道正确")
        check(e["cycles"] == 38, "批次实验圈数取最大值")
    check("solo" in by_name and by_name["solo"]["sample_count"] == 1,
          "无批次退化为单样本")
    check(by_name.get("solo", {}).get("state") == "采集中",
          "未采完的单样本标采集中")

    today = vm.today(root, share)
    check(today["datasets"] == 3, "数据集数量")
    check(today["running"] == 2, "运行通道数量")
    check(today["offline"] >= 1, "离线通道计入")
    check(today["channels"] == 88, "总览通道总数覆盖已注册的 188 与 214")
    titles = [i["title"] for i in today["items"]]
    check(any("离线" in item["title"] for item in today["alerts"]),
          "设备快照异常单独进入异常区")
    check(any("正在采集" in t for t in titles), "今天队列有正在采集项")
    check(today["recent"][0]["testid"] == "2", "最近样品按真实采集时间倒序")
    check(today["latest_report"] and "正式" not in today["latest_report"]["name"],
          "报告列表可读")
    check(len(today["devices"]) == 3
          and all(device.get("shortcuts") for device in today["devices"]),
          "已登记设备卡均提供实际页面与档案/报告快捷入口")
    check({device.get("state") for device in today["devices"]}
          <= {"运行", "完成", "告警", "正常", "暂无快照"},
          "设备卡提供基于实际状态的分类")
    import grid_live
    production = {raw: grid_live.status_view(raw) for raw in
                  ("working", "finish", "stop", "pause", "protect", "waittimeout", "unknown")}
    check(production == {"working": "running", "finish": "warn", "stop": "warn",
                         "pause": "warn", "protect": "error", "waittimeout": "error",
                         "unknown": "offline"},
          "设备模型测试使用 status_view 真实生产输出")
    states = {
        "running": vm._device_snapshot_state([{"status": production["working"],
                                                "deviceStatus": "working"}])[0],
        "completed_finish": vm._device_snapshot_state([{"status": production["finish"],
                                                         "deviceStatus": "finish"}])[0],
        "completed_stop": vm._device_snapshot_state([{"status": production["stop"],
                                                       "deviceStatus": "stop"}])[0],
        "alert_pause": vm._device_snapshot_state([{"status": production["pause"],
                                                    "deviceStatus": "pause"}])[0],
        "alert_protect": vm._device_snapshot_state([{"status": production["protect"],
                                                      "deviceStatus": "protect"}])[0],
        "alert_offline": vm._device_snapshot_state([{"status": production["unknown"],
                                                      "deviceStatus": "unknown"}])[0],
    }
    check(states == {"running": "运行", "completed_finish": "完成",
                     "completed_stop": "完成", "alert_pause": "告警",
                     "alert_protect": "告警", "alert_offline": "告警"},
          "实际 working/finish/pause/protect/unknown 值映射为运行/完成/告警")
    states = {device["name"]: device["state"]
              for device in vm.device_cards(root, {"online": True, "roots": 1})}
    check(states.get("东华 DH7006B") == "正常",
          "东华 online 显示正常，不冒充测试完成")
    page = today_page.render(root, share, {"online": True, "roots": 2}).decode("utf-8")
    check(page.count('class="device-card') == 3
          and "最近样品" in page and "待处理异常" in page and "快捷操作" in page,
          "总览渲染真实快照、最近样品、异常区、已登记设备与快捷操作")
    check("电芯循环" in page and "东华 EIS / CV" in page
          and "未关联（缺少共同样品/批次键）" in page
          and "打开档案 →" in page,
          "最近样品显示循环、真实未关联状态及可用档案入口")
    check('href="/neware/datasets/neware214"' in page
          and 'href="/neware/reports/donghua"' in page,
          "设备卡快捷入口指向设备实际档案/报告页面")
    check('href="/neware/ai"' in page and 'href="/neware/steps"' in page
          and 'href="/neware/reports/new"' in page,
          "工作台快捷入口直达独立问答/工步/报告页")
    check('href="/neware/datasets/donghua"' in page,
          "东华设备卡直接进入现存数据页（避免旧设备地址重定向）")
    check('<b class="metric-v">88<span class="unit">路</span></b>' in page and 'href="/neware/datasets/neware214"' in page
          and 'href="/neware/datasets/neware">188 数据集</a>' in page,
          "总览显示完整通道数并提供 188/214 独立数据入口")
    import grid_live
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    rows_214 = []
    for unit in range(1, 11):
        for channel in range(1, 9):
            key = f"27-214-{unit}-{channel}"
            row = grid_live.empty_snapshot(key)
            row.update(instrument_id="neware_bts_214", status="offline",
                       deviceStatus="unknown", snapshotAt=stamp,
                       message="设备未连接；最后快照在刚刚")
            rows_214.append(row)
    (root / "grid_live.json").write_text(json.dumps({
        "schema_version": 2, "updated_at": stamp, "stale_after_s": 30,
        "instruments": [{"instrument_id": "neware_bts_214", "connected": False,
                         "rows": 80}], "channels": rows_214,
    }), encoding="utf-8")
    overview_214 = vm.today(root, share, {"online": True, "roots": 2})
    alert_214 = next((item for item in overview_214["alerts"]
                      if "高低温测试柜" in item["title"]), {})
    check(overview_214["offline"] >= 80 and alert_214.get("href") == "/neware/devices/bts214"
          and "没有实时快照" in alert_214.get("title", ""),
          "总览按 registry 汇总 214 的 80 个真实快照并显示整机异常", str(alert_214))
    (root / "grid_live.json").write_text(json.dumps({
        "schema_version": 2, "updated_at": stamp, "stale_after_s": 30,
        "instruments": [{"instrument_id": "neware_bts_214", "connected": False,
                         "rows": 0}], "channels": [],
    }), encoding="utf-8")
    missing_rows = vm.today(root, share)
    missing_alert = next((item for item in missing_rows["alerts"]
                          if item["href"] == "/neware/devices/bts214"), {})
    check("暂无实时快照" in missing_alert.get("title", "")
          and missing_alert.get("tone") == "warn",
          "214 注册但没有任何快照时明确告警，避免显示无异常")
    rows_188_offline = []
    for channel in range(1, 9):
        row = grid_live.empty_snapshot(f"27-188-10-{channel}")
        row.update(status="offline", deviceStatus="unknown", snapshotAt=stamp,
                   message="188 通道离线")
        rows_188_offline.append(row)
    (root / "grid_live.json").write_text(json.dumps({
        "schema_version": 2, "updated_at": stamp, "stale_after_s": 30,
        "instruments": [{"instrument_id": "neware_bts_188", "connected": False,
                         "rows": 8}], "channels": rows_188_offline,
    }), encoding="utf-8")
    mixed_missing = vm.today(root, share)
    check(any("高低温测试柜暂无实时快照" in item["title"]
              for item in mixed_missing["alerts"]),
          "188 通道异常较多时仍优先显示 214 缺失快照告警")
    row_214_running = grid_live.empty_snapshot("27-214-1-1")
    row_214_running.update(instrument_id="neware_bts_214", status="running",
                           deviceStatus="working", snapshotAt=stamp)
    (root / "grid_live.json").write_text(json.dumps({
        "schema_version": 2, "updated_at": stamp, "stale_after_s": 30,
        "instruments": [{"instrument_id": "neware_bts_214", "connected": True,
                         "rows": 1}], "channels": [row_214_running],
    }), encoding="utf-8")
    sparse_running_214 = vm.today(root, share)
    sparse_running_alert = next((item for item in sparse_running_214["alerts"]
                                 if item["href"] == "/neware/devices/bts214"), {})
    check("快照不完整" in sparse_running_alert.get("title", "")
          and "1/80" in sparse_running_alert.get("meta", ""),
          "214 只有一条运行快照时仍提示其余已注册通道缺失",
          str(sparse_running_alert))
    rows_188_paused = []
    for channel in range(1, 9):
        row = grid_live.empty_snapshot(f"27-188-10-{channel}")
        row.update(status="warn", deviceStatus="pause", snapshotAt=stamp,
                   testId=f"188-{channel}")
        rows_188_paused.append(row)
    row_214_offline = grid_live.empty_snapshot("27-214-1-1")
    row_214_offline.update(instrument_id="neware_bts_214", status="offline",
                           deviceStatus="unknown", snapshotAt=stamp,
                           message="214 通道离线")
    row_214_paused = grid_live.empty_snapshot("27-214-1-2")
    row_214_paused.update(instrument_id="neware_bts_214", status="warn",
                          deviceStatus="pause", snapshotAt=stamp, testId="214-2")
    (root / "grid_live.json").write_text(json.dumps({
        "schema_version": 2, "updated_at": stamp, "stale_after_s": 30,
        "instruments": [{"instrument_id": "neware_bts_188", "connected": True,
                         "rows": 8},
                        {"instrument_id": "neware_bts_214", "connected": True,
                         "rows": 2}],
        "channels": rows_188_paused + [row_214_offline, row_214_paused],
    }), encoding="utf-8")
    noisy_188 = vm.today(root, share)
    noisy_214_alerts = [item for item in noisy_188["alerts"]
                        if item["href"] == "/neware/devices/bts214"]
    check(any("离线" in item["title"] for item in noisy_214_alerts)
          and any("暂停" in item["title"] for item in noisy_214_alerts),
          "六条以上 188 暂停告警不遮住 214 的缺失快照和离线告警",
          str(noisy_188["alerts"]))
    rows_214[0].update(status="offline", deviceStatus="unknown")
    rows_214[1].update(status="warn", deviceStatus="pause", testId="214-2")
    for row in rows_214[2:]:
        row.update(status="running", deviceStatus="working")
    (root / "grid_live.json").write_text(json.dumps({
        "schema_version": 2, "updated_at": stamp, "stale_after_s": 30,
        "instruments": [{"instrument_id": "neware_bts_214", "connected": True,
                         "rows": 80}], "channels": rows_214,
    }), encoding="utf-8")
    partial_214 = vm.today(root, share)
    alerts_214 = [item for item in partial_214["alerts"]
                  if item["href"] == "/neware/devices/bts214"]
    check(any("离线" in item["title"] for item in alerts_214)
          and any("暂停" in item["title"] for item in alerts_214),
          "214 的逐通道离线和暂停异常均进入待处理区", str(alerts_214))
    partial_rows_214 = rows_214[:1]
    (root / "grid_live.json").write_text(json.dumps({
        "schema_version": 2, "updated_at": stamp, "stale_after_s": 30,
        "instruments": [{"instrument_id": "neware_bts_214", "connected": True,
                         "rows": 1}], "channels": partial_rows_214,
    }), encoding="utf-8")
    partial_only_214 = vm.today(root, share)
    partial_only_alerts = [item for item in partial_only_214["alerts"]
                           if item["href"] == "/neware/devices/bts214"]
    check(any("离线" in item["title"] for item in partial_only_alerts)
          and not any("没有实时快照" in item["title"] for item in partial_only_alerts),
          "214 只有部分通道快照时按实际行告警，不误报整机无快照",
          str(partial_only_alerts))
    import mcp_actions
    original_pending = mcp_actions.read_pending
    try:
        mcp_actions.read_pending = lambda _root: {"ds_a": "a", "ds_b": "b"}
        pending_today = vm.today(root, share)
    finally:
        mcp_actions.read_pending = original_pending
    pending_item = next((x for x in pending_today["items"] if "待确认" in x["title"]), {})
    check(pending_item.get("href") == "/neware/ai?pending=1",
          "待确认报告入口携带 pending 定位上下文", str(pending_item))

    reps = vm.reports(root, share)
    check(len(reps) == 1 and reps[0]["link"] == "/report/file?a=10-1&b=10-2",
          "两通道报告链接正确")
    check(vm.dataset_href({"channel": "27-188-10-1", "testid": "1&2"}).endswith("1%262"),
          "数据集链接会编码 &")
    check(vm.analysis_href({"channel": "27-188-10-1", "testid": "2"})
          == "/neware/analysis?ds=27-188-10-1%7C2",
          "分析链接是 ds=channel|testid（| 编码成 %7C）")

    empty = TMP / "ui_models_empty"
    if empty.exists():
        shutil.rmtree(empty)
    empty.mkdir(parents=True)
    check(vm.derive_experiments(empty) == [], "空目录不抛异常")
    import donghua_parse
    original_manifest = vm.manifest
    linked_rec = {"channel": "27-188-10-1", "testid": "x", "sample_id": "S-1",
                  "collected_at": "2027-01-01T10:00:00", "upload_complete": True}
    dh_root = empty / "donghua"
    for exp_id, rev_id, extra in (
        ("DH-47a99787", "r-123456789abc", {"sample_id": "S-1", "barcode": "BC-1", "batch_id": "LOT-1"}),
        ("DH-deadbeef", "r-abcdef123456", {}),
    ):
        revision = dh_root / "parsed" / exp_id / rev_id
        revision.mkdir(parents=True)
        exp = {"experiment_id": exp_id, "revision_id": rev_id, "label": "EIS exp",
               "types": ["EIS"], "status": "ready", "data_streams": [], **extra}
        (revision / "experiment.json").write_text(json.dumps(exp), encoding="utf-8")
        pointer = dh_root / "current" / (exp_id + ".json")
        pointer.parent.mkdir(parents=True, exist_ok=True)
        pointer.write_text(json.dumps({"revision_id": rev_id}), encoding="utf-8")
    rebuilt = donghua_parse.rebuild_manifest(empty)
    rows_by_id = {row["experiment_id"]: row for row in rebuilt}
    check(rows_by_id["DH-47a99787"].get("sample_id") == "S-1"
          and rows_by_id["DH-47a99787"].get("barcode") == "BC-1"
          and rows_by_id["DH-47a99787"].get("batch_id") == "LOT-1",
          "生产 _manifest_row/rebuild_manifest 透传明确样品及批次键")
    check(not any(rows_by_id["DH-deadbeef"].get(key)
                  for key in ("sample_id", "barcode", "batch_id")),
          "生产重建对缺键实验保留空关联状态")
    vm.manifest = lambda _root: [linked_rec]
    try:
        linked = vm.today(empty, None)
        peer = linked["recent"][0]["donghua_peers"]
        check(len(peer) == 1 and peer[0]["types"] == ["EIS"]
              and peer[0]["href"] == "/neware/analysis/donghua?exp=DH-47a99787",
              "parse→rebuild→view_models 通过共同显式键关联到有效实验路由")
        linked_html = today_page._row(linked["recent"][0])
        check('href="/neware/analysis/donghua?exp=DH-47a99787"' in linked_html,
              "已关联东华实验可点击打开对应分析页")
        check(vm._donghua_peers(empty, {"barcode": "NO-MATCH"}) == [],
              "显式键不匹配时不按名称猜配")
        check(vm._donghua_peers(empty, {"label": "EIS exp"}) == [],
              "Neware 记录缺少显式键时不按名称猜配")
    finally:
        vm.manifest = original_manifest
    check(vm.today(empty, None)["datasets"] == 0, "空目录今天页可读")

    # ---- 数据集按设备分板块（2026-11-26）-------------------------------
    split = TMP / "ui_models_split"
    if split.exists():
        shutil.rmtree(split)
    split.mkdir(parents=True)
    recs = [
        {"channel": "27-188-10-1", "devid": 188, "testid": "1"},
        {"channel": "27-214-1-1", "devid": 214, "testid": "332"},
        # 老记录没有 devid：按老规矩算 8 通道，不能算丢
        {"channel": "27-188-10-2", "testid": "2"},
    ]
    (split / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n",
        encoding="utf-8")
    legacy = vm.manifest_for(split, "neware_bts_188")
    modern = vm.manifest_for(split, "neware_bts_214")
    check([r["channel"] for r in legacy] == ["27-188-10-1", "27-188-10-2"],
          "8 通道板块只含 188（含没有 devid 的老记录）",
          str([r["channel"] for r in legacy]))
    check([r["channel"] for r in modern] == ["27-214-1-1"],
          "214 板块只含 214，不混入老设备数据",
          str([r["channel"] for r in modern]))
    check(vm.instrument_id_of({"channel": "27-214-2-3", "devid": 214})
          == "neware_bts_214", "devid=214 归 214")
    check(vm.instrument_id_of({"channel": "x", "instrument_id": "neware_bts_999"})
          == "neware_bts_999", "显式 instrument_id 优先于 devid")
    check(vm.instrument_id_of({"channel": "27-1-1-1", "devid": 999})
          == "neware_bts_999",
          "不认识的 devid 不硬塞进 8 通道（按 neware_bts_<devid> 归）")

    print("-" * 50)
    print(f"通过 {COUNT - len(FAILS)} 项，失败 {len(FAILS)} 项")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
