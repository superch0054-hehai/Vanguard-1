#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据集指纹与体检落盘 —— 让"这是哪一版、可不可信"第一次能被回答。

为什么需要它（现状的三处断点）
------------------------------
1. **指纹算了但不落盘**：`mcp_actions` 每次调用都重算一次 `sha256(steps.csv)`，
   只为给当次返回带个标记；桶里没有任何持久指纹。数据被覆盖/重拉之后，
   没有任何办法判断"现在这份还是不是当初那份"。
2. **体检有刀不用**：`validate.py` 里 7 项检查写得很扎实，但它只是个 CLI，
   全仓库没有任何地方调用 —— 报告和 Agent 都拿不到"这份数据体检过没有"。
3. **版本不可用**：`data_contract.dataset_version()` 用 `collected_at`，
   而这个字段每次 manifest upsert 都会刷新，增量期间版本每 tick 都在变。

本模块把这三件事接起来：**算一次指纹 + 跑一次体检 → 各写一份自描述 JSON**，
并给出内容派生的版本号（`content_version`）。

设计约束
--------
* **只读**：只写自己产出的两个文件（`fingerprint.json` / `quality.json`），
  绝不改 `detail.csv` / `steps.csv` / `progress.json`。
* **不重写检查逻辑**：检查项全部复用 `validate.check_*`；读文件复用
  `figures.load_steps` / `load_detail`。本模块只负责"串起来 + 落盘"。
* **不拖慢采集**：调用方（collector）只在测试结束时触发；体检还有行数上限，
  超了就给 `SKIPPED` 而不是硬算。
* **坏文件不抛**：`read_quality` / `read_fingerprint` 读不到或读坏了返回 None。

用法
----
    python3 app/data_quality.py --bucket runtime/data/channel=27-188-10-1/testid=263
    python3 app/data_quality.py --all --data-dir runtime/data
    python3 app/data_quality.py --bucket <桶> --no-write --json    # 只看，不落盘
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import figures
import validate

SCHEMA_VERSION = "1.0"

#: 体检的明细行数上限。超了直接给 SKIPPED ——
#: `validate` 的检查要把明细读成 `list[dict]`，百万行会吃掉几百 MB，不值得。
QUALITY_MAX_ROWS = 200_000

#: 环境变量关掉整套行为（盒子排障用）。设为 "0" 时 collector 不再调用本模块。
ENV_DISABLE = "BATTERYLAB_QUALITY"

#: 本模块读的桶内文件
DETAIL_FILE = "detail.csv"
STEPS_FILE = "steps.csv"
PROGRESS_FILE = "progress.json"
FINGERPRINT_FILE = "fingerprint.json"
QUALITY_FILE = "quality.json"


# ---------------------------------------------------------------------------
# 指纹
# ---------------------------------------------------------------------------

def hash_file(path: Path, chunk: int = 1 << 20) -> str:
    """流式 sha256（1 MB 一块）。文件不存在或读不动 → 空串，不抛。"""
    h = hashlib.sha256()
    try:
        with Path(path).open("rb") as fh:
            while True:
                block = fh.read(chunk)
                if not block:
                    break
                h.update(block)
    except OSError:
        return ""
    return h.hexdigest()


def count_rows(path: Path) -> int:
    """流式统计 CSV 数据记录；末行无换行、带引号的跨行字段都只算一条。"""
    try:
        with Path(path).open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            rows = csv.reader(fh)
            next(rows, None)
            return sum(1 for row in rows if row)
    except OSError:
        return 0


def content_digest(detail_sha256: str | None, steps_sha256: str | None) -> str:
    """新版本同时覆盖两个原始输入，缺失文件也有明确位置。"""
    text = json.dumps({"detail.csv": detail_sha256, "steps.csv": steps_sha256},
                      sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_size(path: Path) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def fingerprint_bucket(ddir: Path) -> dict[str, Any]:
    """算一个桶的内容指纹。**纯读**，不写任何文件。

    两个文件分开记：`detail.csv` 是逐点明细（数据主体），`steps.csv` 是工步层
    （由设备侧生成，明细不变时它也可能因重新下载而变），分开记才能分辨
    "是数据变了"还是"只是重下了工步层"。
    """
    ddir = Path(ddir)
    detail, steps = ddir / DETAIL_FILE, ddir / STEPS_FILE
    dh = hash_file(detail) if detail.exists() else None
    sh = hash_file(steps) if steps.exists() else None
    return {
        "schema": 1,
        "contract_version": _contract_version(),
        "detail_sha256": dh,
        "steps_sha256": sh,
        "content_sha256": content_digest(dh, sh),
        "detail_bytes": file_size(detail),
        "steps_bytes": file_size(steps),
        "detail_rows": count_rows(detail) if detail.exists() else 0,
        "computed_at": _now(),
    }


def _contract_version() -> str:
    """契约版本从 `data_contract` 取；导入失败也不影响指纹本身。"""
    try:
        import data_contract
        return str(getattr(data_contract, "CONTRACT_VERSION", "?"))
    except Exception:                       # noqa: BLE001 - 只是标注，不阻断
        return "?"


# ---------------------------------------------------------------------------
# 体检
# ---------------------------------------------------------------------------

class _QuietChecker(validate.Checker):
    """`Checker.add` 会 print —— 这里只收集，不往 stdout 写。"""

    def add(self, verdict: str, name: str, detail: str) -> None:
        self.results.append((verdict, name, detail))


#: 检查项清单 —— **这就是体检口径**。加了一项，`checks_version` 会自动变，
#: 于是"同一个桶两次体检结论不同"能被归因为"口径变了"而不是"数据变了"。
def _check_plan() -> list[tuple[str, str]]:
    return [
        ("completeness", "数据上传完整性"),
        ("seqid", "数据序号连续"),
        ("cycle_structure", "循环/工步结构"),
        ("time_monotonic", "绝对时间单调"),
        ("capacity_monotonic", "工步内容量累计单调"),
        ("current_sign", "电流符号与工步方向一致"),
        ("energy_consistency", "单位自洽（能量÷容量÷电压）"),
        ("value_ranges", "数值范围合理"),
    ]


def checks_version() -> str:
    """清单与 validate 实现共同参与版本；阈值/算法变化同样可追踪。"""
    implementation = hash_file(Path(validate.__file__))
    text = f"{SCHEMA_VERSION}|{implementation}|" + ",".join(f"{k}:{v}" for k, v in _check_plan())
    return "dq-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _read_progress(ddir: Path) -> dict[str, Any]:
    try:
        d = json.loads((ddir / PROGRESS_FILE).read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def check_bucket(ddir: Path, max_rows: int = QUALITY_MAX_ROWS) -> dict[str, Any]:
    """对一个**已落盘**的桶做体检。纯读，不写文件。

    与 `validate.py` 的 CLI 区别：那个是连着设备、边拉边查；这个是查磁盘上的
    既有数据，所以"上传完整性"从 `progress.json` 取（`finished` 与
    `total_on_device`），取不到就传 None —— 那会记为 WARN 而不是假装通过。
    """
    ddir = Path(ddir)
    prog = _read_progress(ddir)
    rows = count_rows(ddir / DETAIL_FILE) if (ddir / DETAIL_FILE).exists() else 0

    if rows > max_rows:
        return {
            "schema": 1, "verdict": "SKIPPED",
            "reason": "too_large",
            "detail": f"明细 {rows} 行 > 上限 {max_rows}；请用 --max-rows 调大后单独跑",
            "summary": {"total": 0, "passed": 0, "warned": 0, "failed": 0},
            "items": [], "checks_version": checks_version(),
            "max_rows": max_rows, "computed_at": _now(),
        }

    steps: list[dict] = []
    detail: list[dict] = []
    try:
        if (ddir / STEPS_FILE).exists():
            steps = figures.load_steps(ddir / STEPS_FILE)
        if (ddir / DETAIL_FILE).exists():
            detail = figures.load_detail(ddir / DETAIL_FILE)
    except Exception as exc:            # noqa: BLE001 - 坏文件（编码/格式/IO）也要给结论
        return {
            "schema": 1, "verdict": "FAIL", "reason": "unreadable",
            "detail": f"读桶失败：{type(exc).__name__}: {exc}",
            "summary": {"total": 0, "passed": 0, "warned": 0, "failed": 1},
            "items": [{"verdict": "FAIL", "name": "读取桶文件", "detail": str(exc)}],
            "checks_version": checks_version(),
            "max_rows": max_rows, "computed_at": _now(),
        }

    c = _QuietChecker()
    uploaded = prog.get("total_on_device")
    finished = prog.get("finished")
    validate.check_completeness(c, uploaded if isinstance(uploaded, int) else None,
                                finished if isinstance(finished, bool) else None, detail)
    validate.check_seqid(c, detail)
    validate.check_cycle_structure(c, detail)
    validate.check_time_monotonic(c, detail)
    validate.check_capacity_monotonic(c, detail)
    validate.check_current_sign(c, steps, detail)
    validate.check_energy_consistency(c, steps)
    validate.check_value_ranges(c, steps, detail)

    items = [{"verdict": v, "name": n, "detail": d} for v, n, d in c.results]
    failed = sum(1 for i in items if i["verdict"] == validate.FAIL)
    warned = sum(1 for i in items if i["verdict"] == validate.WARN)
    verdict = "FAIL" if failed else ("WARN" if warned else "PASS")
    return {
        "schema": 1, "verdict": verdict,
        "summary": {"total": len(items), "passed": len(items) - failed - warned,
                    "warned": warned, "failed": failed},
        "items": items,
        "checks_version": checks_version(),
        "max_rows": max_rows, "computed_at": _now(),
    }


# ---------------------------------------------------------------------------
# 落盘
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """原子写：先写 `<名>.<pid>.tmp` 再 `os.replace`。

    与采集器同一套路数：读者要么看到旧文件、要么看到完整的新文件，
    不会读到半个 JSON。
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def analyze_for_record(ddir: Path, max_rows: int = QUALITY_MAX_ROWS,
                       write: bool = True) -> dict[str, Any]:
    """给 manifest 用的**短摘要**：只保留 12 位哈希与体检计数，不含 items。

    与 `analyze_bucket` 的分工：
    * `analyze_bucket` = 完整的、要落盘的两份 JSON（给人/给 CLI 看）；
    * `analyze_for_record` = 塞进索引一条记录的两小段（给下游机器读）。

    ★ 只返回摘要；但 `write=True`（默认）时会把**完整结果**顺手写进桶的
      `fingerprint.json` / `quality.json` —— 这样桶是自描述的：
      被整桶复制到共享目录时，体检结论跟着一起走，不用再跑一遍 CLI。
    ★ 计算只做一次（复用同一份 fp/q），不会为了落盘重算。
    ★ 目录不存在就直接返回 `{}` —— 对着空气算出一堆 WARN 只会误导下游。
    """
    ddir = Path(ddir)
    if not ddir.is_dir():
        return {}
    result = analyze_bucket(ddir, write=False, max_rows=max_rows)
    if write:
        try:
            write_json_atomic(ddir / FINGERPRINT_FILE, result["fingerprint"])
            write_json_atomic(ddir / QUALITY_FILE, result["quality"])
        except OSError:
            pass  # 保持采集端原有行为：旁文件写入失败仍把已算出的摘要交给 manifest。
    return record_annotation(result)


def record_annotation(result: dict[str, Any]) -> dict[str, Any]:
    """完整结论 → manifest 摘要；CLI 与采集端共用，保留完整组合哈希。"""
    fp, q = result["fingerprint"], result["quality"]
    return {
        "fingerprint": {
            "detail_sha256": str(fp.get("detail_sha256") or "")[:12],
            "steps_sha256": str(fp.get("steps_sha256") or "")[:12],
            "content_sha256": fp["content_sha256"],
            "detail_rows": fp.get("detail_rows", 0),
        },
        "quality": {"verdict": q.get("verdict"), "summary": q.get("summary") or {},
                    "checks_version": q["checks_version"], "source": q["source"]},
    }


def analyze_bucket(ddir: Path, write: bool = True,
                   max_rows: int = QUALITY_MAX_ROWS) -> dict[str, Any]:
    """算指纹 + 体检并绑定输入。写入者须持桶锁；CLI 与 collector 已持锁。"""
    ddir = Path(ddir)
    fp = fingerprint_bucket(ddir)
    progress_hash = hash_file(ddir / PROGRESS_FILE) or None
    q = check_bucket(ddir, max_rows=max_rows)
    q["source"] = {"content_sha256": fp["content_sha256"],
                   "detail_sha256": fp["detail_sha256"],
                   "steps_sha256": fp["steps_sha256"],
                   "progress_sha256": progress_hash}
    if write:
        write_json_atomic(ddir / FINGERPRINT_FILE, fp)
        write_json_atomic(ddir / QUALITY_FILE, q)
    return {"fingerprint": fp, "quality": q}


def analyze_indexed_bucket(ddir: Path, *, write: bool = True,
                           max_rows: int = QUALITY_MAX_ROWS) -> dict[str, Any]:
    """CLI 历史补算：持采集器同一把锁，保留索引业务字段，只追加元信息更新。

    没有现有索引记录就不编造；no-write 不创建锁、文件或目录。
    """
    ddir = Path(ddir)
    if not write:
        return analyze_bucket(ddir, write=False, max_rows=max_rows)
    # 延迟导入，collector 已 import 本模块；此处不连接任何设备。
    from collector import Collector, Config
    col = Collector(Config(data_dir=ddir.parent.parent))
    with col._bucket_lock(ddir):
        result = analyze_bucket(ddir, write=True, max_rows=max_rows)
        if ddir.name.startswith("testid=") and ddir.parent.name.startswith("channel="):
            channel = ddir.parent.name.removeprefix("channel=")
            tid = ddir.name.removeprefix("testid=")
            key = f"{channel}|{tid}"
            rec = next((r for r in col.manifest.load_all() if r.get("key") == key), None)
            if rec is not None:
                annotation = record_annotation(result)
                if any(rec.get(k) != v for k, v in annotation.items()):
                    col.manifest.append({**rec, **annotation})
        return result


def read_fingerprint(ddir: Path) -> dict[str, Any] | None:
    """读桶里的指纹文件；不存在/坏文件 → None（调用方按"没有指纹"处理）。"""
    return _read_json(Path(ddir) / FINGERPRINT_FILE)


def read_quality(ddir: Path) -> dict[str, Any] | None:
    return _read_json(Path(ddir) / QUALITY_FILE)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def disabled() -> bool:
    """采集侧是否被环境变量关掉（`BATTERYLAB_QUALITY=0`）。"""
    return os.environ.get(ENV_DISABLE, "").strip() in {"0", "false", "off", "no"}


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------

def _summarize(ddir: Path, result: dict[str, Any]) -> str:
    fp, q = result["fingerprint"], result["quality"]
    detail = (fp.get("detail_sha256") or "")[:12] or "—"
    steps = (fp.get("steps_sha256") or "")[:12] or "—"
    return (f"{ddir}  明细 {fp.get('detail_rows', 0)} 行 "
            f"指纹 {detail}/{steps}  体检 {q.get('verdict')} "
            f"(失败 {q.get('summary', {}).get('failed', 0)} "
            f"警告 {q.get('summary', {}).get('warned', 0)})")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="数据集指纹与体检：算 sha256、跑 validate 的检查项、结果落盘")
    p.add_argument("--bucket", help="单个数据桶目录（含 detail.csv / steps.csv / progress.json）")
    p.add_argument("--all", action="store_true", help="批量：扫 --data-dir 下所有桶")
    p.add_argument("--data-dir", default=None,
                   help="数据根目录（默认 paths.DATA_DIR）")
    p.add_argument("--max-rows", type=int, default=QUALITY_MAX_ROWS,
                   help=f"体检行数上限，超过记 SKIPPED（默认 {QUALITY_MAX_ROWS}）")
    p.add_argument("--no-write", action="store_true", help="只算不写（试跑用）")
    p.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = p.parse_args(argv)

    if not args.bucket and not args.all:
        p.error("要么给 --bucket，要么给 --all")

    targets: list[Path] = []
    if args.bucket:
        b = Path(args.bucket).expanduser()
        if not b.is_dir():
            print(f"❌ 不是目录：{b}", file=sys.stderr)
            return 2
        targets = [b]
    else:
        data_dir = Path(args.data_dir).expanduser() if args.data_dir else _default_data_dir()
        if not data_dir.is_dir():
            print(f"❌ 数据目录不存在：{data_dir}", file=sys.stderr)
            return 2
        targets = sorted(d for d in data_dir.glob("channel=*/testid=*") if d.is_dir())

    if not targets:
        print("没有找到任何数据桶", file=sys.stderr)
        return 1

    rc = 0
    for d in targets:
        try:
            result = analyze_indexed_bucket(d, write=not args.no_write, max_rows=args.max_rows)
        except Exception as exc:                     # noqa: BLE001 - 单个桶失败不影响其他
            print(f"❌ {d}：{type(exc).__name__}: {exc}", file=sys.stderr)
            rc = 1
            continue
        if args.json:
            print(json.dumps({"bucket": str(d), **result}, ensure_ascii=False, indent=1))
        else:
            print(_summarize(d, result))
        if result["quality"].get("verdict") == "FAIL":
            rc = 1
    return rc


def _default_data_dir() -> Path:
    try:
        import paths
        return paths.DATA_DIR
    except Exception:                                # noqa: BLE001
        return Path("runtime/data")


if __name__ == "__main__":
    raise SystemExit(main())
