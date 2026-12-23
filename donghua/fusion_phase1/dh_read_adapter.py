#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 1b 平台只读适配器原型（标准库 HTTP，read-only，直接消费 outbox/fusion）。

不修改平台生产代码、不写 outbox、不解析东华二进制；只读取 current 指针、revision、
points、datasets 与 state/paths 等已生成契约文件。

用法：
  python dh_read_adapter.py serve --out outputs/outbox_fusion --port 18095
  python dh_read_adapter.py selftest --out outputs/outbox_fusion
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dh_phase1_local as core  # noqa: E402

SCHEMA_VERSION = "donghua-fusion/1.0"


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class Store:
    def __init__(self, out: Path):
        self.out = out

    def current_experiments(self):
        rows = []
        cur = self.out / "current"
        if not cur.is_dir():
            return rows
        for ptr in sorted(cur.glob("*.json")):
            try:
                p = _read_json(ptr)
                eid = core.validate_id("experiment", p.get("experiment_id"))
                rid = core.validate_id("revision", p.get("revision_id"))
                if p.get("revision_dir") != f"revisions/{eid}/{rid}/":
                    continue
                rev_dir = core._safe_child(self.out, "revisions", eid, rid)
                e = _read_json(rev_dir / "experiment.json")
                if e.get("experiment_id") != eid or e.get("revision_id") != rid:
                    continue
                rows.append((p, e))
            except Exception:
                continue
        return rows

    def summary(self, e: dict) -> dict:
        return {
            "schema_version": e["schema_version"],
            "instrument_id": e["instrument_id"],
            "experiment_id": e["experiment_id"],
            "revision_id": e["revision_id"],
            "label": e["label"],
            "group": e.get("group"),
            "source_path": e["source_path"],
            "status": e["status"],
            "completion_status": e["completion"]["status"],
            "quality_status": e["quality"]["status"],
            "channel": e["channel"],
            "types": e["types"],
            "points_total": sum(s["points"] for s in e["data_streams"]),
            "streams": [{"index": s["index"], "kind": s["kind"], "points": s["points"]}
                        for s in e["data_streams"]],
            "conflict_count": len(e["quality"]["conflicts"]),
        }

    def list_experiments(self, status=None, limit=50, offset=0):
        rows = self.current_experiments()
        items = [self.summary(e) for _, e in rows]
        if status:
            items = [x for x in items if x["status"] == status]
        total = len(items)
        return {"schema_version": SCHEMA_VERSION, "total": total, "offset": offset,
                "limit": limit, "items": items[offset:offset + limit]}

    def get_experiment(self, eid):
        eid = core.validate_id("experiment", eid)
        for p, e in self.current_experiments():
            if e["experiment_id"] == eid:
                rev_dir = core._safe_child(self.out, "revisions", eid, e["revision_id"])
                return rev_dir, e
        return None, None

    def get_points(self, eid, stream=0, offset=0, limit=100):
        rev_dir, e = self.get_experiment(eid)
        if e is None:
            raise KeyError("unknown_experiment")
        st = next((s for s in e["data_streams"] if s["index"] == stream), None)
        if st is None:
            raise KeyError("unknown_stream")
        pts_path = core._safe_child(rev_dir, st["points_ref"])
        pts = _read_json(pts_path)
        rows = pts.get("rows", [])
        total = len(rows)
        if offset < 0 or offset > total:
            raise ValueError("page_out_of_range")
        limit = max(1, min(int(limit), 500))
        return {"schema_version": SCHEMA_VERSION, "experiment_id": eid,
                "revision_id": e["revision_id"], "stream_index": stream,
                "kind": st["kind"], "columns": st["columns"], "units": st["units"],
                "total": total, "offset": offset, "limit": limit,
                "rows": rows[offset:offset + limit]}

    def get_dataset(self, ds_id, revision=None):
        return core.get_dataset_obj(self.out, ds_id, revision)

    def compare(self, ds_id, revision=None):
        return core.compare_dataset(self.out, ds_id, revision)


class Handler(BaseHTTPRequestHandler):
    server_version = "DonghuaReadAdapter/1.0"

    @property
    def store(self) -> Store:
        return self.server.store  # type: ignore

    def _send(self, code: int, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _err(self, code: int, err: str, message: str = ""):
        self._send(code, {"error": err, "message": message})

    def do_GET(self):
        try:
            u = urllib.parse.urlparse(self.path)
            path = u.path.rstrip("/") or "/"
            q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
            if path == "/health":
                rows = self.store.current_experiments()
                return self._send(200, {"ok": True, "schema_version": SCHEMA_VERSION,
                                        "experiments": len(rows), "read_only": True})
            if path == "/devices":
                return self._send(200, {"schema_version": SCHEMA_VERSION, "devices": [{
                    "instrument_id": "donghua_dh7006b", "kind": "donghua_dh7006b",
                    "source": "outbox_fusion", "capabilities": ["experiments", "points", "datasets", "compare"]}]})
            if path == "/experiments":
                status = q.get("status")
                try:
                    limit = int(q.get("limit", 50))
                    offset = int(q.get("offset", 0))
                except (TypeError, ValueError):
                    return self._err(400, "invalid_query", "limit/offset must be integers")
                if limit < 1 or limit > 500 or offset < 0:
                    return self._err(400, "invalid_query", "limit must be 1..500 and offset >= 0")
                return self._send(200, self.store.list_experiments(status, limit, offset))
            if path.startswith("/experiments/"):
                rest = path[len("/experiments/"):].split("/")
                eid = rest[0]
                if len(rest) == 1:
                    try:
                        _, e = self.store.get_experiment(eid)
                    except ValueError:
                        return self._err(400, "invalid_experiment_id", "")
                    if e is None:
                        return self._err(404, "unknown_experiment", eid)
                    return self._send(200, {"schema_version": SCHEMA_VERSION, "experiment": e})
                if len(rest) == 2 and rest[1] == "points":
                    try:
                        stream = int(q.get("stream", 0))
                        offset = int(q.get("offset", 0))
                        limit = int(q.get("limit", 100))
                    except (TypeError, ValueError):
                        return self._err(400, "invalid_query", "stream/offset/limit must be integers")
                    try:
                        return self._send(200, self.store.get_points(eid, stream, offset, limit))
                    except KeyError as exc:
                        code = str(exc).strip("'")
                        if code == "unknown_experiment":
                            return self._err(404, "unknown_experiment", eid)
                        return self._err(404, "unknown_stream", str(stream))
                    except ValueError as exc:
                        code = str(exc)
                        if code == "page_out_of_range":
                            return self._err(400, code, "offset/limit")
                        if code.startswith("invalid_"):
                            return self._err(400, "invalid_experiment_id", "")
                        return self._err(400, "invalid_query", "offset/limit")
                return self._err(404, "unknown_route", path)
            if path.startswith("/datasets/"):
                ds_id = path[len("/datasets/"):]
                revision = q.get("revision")
                try:
                    ds = self.store.get_dataset(ds_id, revision)
                    return self._send(200, {"schema_version": SCHEMA_VERSION, "dataset": ds})
                except FileNotFoundError:
                    return self._err(404, "unknown_dataset", ds_id)
                except ValueError:
                    return self._err(400, "invalid_dataset_id", "")
            if path == "/compare":
                ds_id = q.get("dataset")
                if not ds_id:
                    return self._err(400, "missing_dataset", "dataset query required")
                try:
                    return self._send(200, self.store.compare(ds_id, q.get("revision")))
                except FileNotFoundError:
                    return self._err(404, "unknown_dataset", ds_id)
                except ValueError:
                    return self._err(400, "invalid_dataset_id", "")
            if path == "/status":
                return self._send(200, {"schema_version": SCHEMA_VERSION, "status": "unavailable",
                                        "reason": "no_status_source", "channels": []})
            return self._err(404, "unknown_route", path)
        except Exception:  # 不把内部异常文本/栈返回调用方
            return self._err(500, "internal_error", "internal server error")

    def log_message(self, fmt, *args):
        pass


def make_server(out: Path, host="127.0.0.1", port=0):
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.store = Store(out)  # type: ignore
    return srv


def selftest(out: Path) -> dict:
    store = Store(out)
    rows = store.current_experiments()
    ready_items = [e for _, e in rows if e.get("status") == "ready"]
    sample = (ready_items or [e for _, e in rows])[0] if rows else None
    ds_dir = out / "datasets" / "current"
    ds_sample = None
    if ds_dir.is_dir():
        for p in sorted(ds_dir.glob("*.json")):
            try:
                ds_sample = core.validate_id("dataset", _read_json(p).get("dataset_id"))
                break
            except Exception:
                continue
    srv = make_server(out, "127.0.0.1", 0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    results = {}
    problems = []

    def get(path):
        try:
            with urllib.request.urlopen(base + path, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    try:
        st, h = get("/health")
        results["health"] = {"status": st, "experiments": h.get("experiments")}
        if st != 200 or h.get("experiments") != len(rows):
            problems.append("health check failed")
        st, lst = get("/experiments?status=ready&limit=100")
        results["ready_list"] = {"status": st, "total": lst.get("total")}
        if st != 200 or lst.get("total") != len(ready_items):
            problems.append("ready list failed")
        if sample is None:
            results["sample_detail"] = {"skipped": True, "reason": "no_experiments"}
        else:
            eid = sample["experiment_id"]
            st, det = get(f"/experiments/{eid}")
            results["sample_detail"] = {"status": st, "experiment_id": eid,
                                        "status_field": det.get("experiment", {}).get("status")}
            if st != 200 or det.get("experiment", {}).get("status") != sample["status"]:
                problems.append("experiment detail failed")
            streams = sample.get("data_streams", [])
            if streams:
                total = int(streams[0]["points"])
                st, pts = get(f"/experiments/{eid}/points?stream=0&offset=0&limit=5")
                results["points_pagination"] = {"status": st, "rows": len(pts.get("rows", [])),
                                                "total": pts.get("total")}
                if st != 200 or len(pts.get("rows", [])) != min(5, total) or pts.get("total") != total:
                    problems.append("points pagination failed")
                st, bad = get(f"/experiments/{eid}/points?stream=0&offset={total + 9999}&limit=5")
                results["page_out_of_range"] = {"status": st, "error": bad.get("error")}
                if st != 400 or bad.get("error") != "page_out_of_range":
                    problems.append("page_out_of_range failed")
        st, miss = get("/experiments/DH-00000000")
        results["unknown_experiment"] = {"status": st, "error": miss.get("error")}
        if st != 404 or miss.get("error") != "unknown_experiment":
            problems.append("unknown_experiment failed")
        st, badid = get("/experiments/..%2F..%2Fetc")
        results["invalid_experiment_id"] = {"status": st, "error": badid.get("error")}
        if st != 400 or badid.get("error") != "invalid_experiment_id":
            problems.append("invalid_experiment_id failed")
        st, badq = get("/experiments?limit=abc")
        results["invalid_query"] = {"status": st, "error": badq.get("error")}
        if st != 400 or badq.get("error") != "invalid_query":
            problems.append("invalid_query failed")
        if ds_sample is None:
            results["dataset"] = {"skipped": True, "reason": "no_datasets"}
        else:
            st, ds = get(f"/datasets/{ds_sample}")
            results["dataset"] = {"status": st, "dataset_id": ds.get("dataset", {}).get("dataset_id")}
            if st != 200 or ds.get("dataset", {}).get("dataset_id") != ds_sample:
                problems.append("dataset endpoint failed")
            st, cmp = get(f"/compare?dataset={ds_sample}")
            members = ds.get("dataset", {}).get("members", [])
            results["compare"] = {"status": st, "members": len(cmp.get("members", [])),
                                  "rule": cmp.get("comparison_rule_version")}
            if st != 200 or len(cmp.get("members", [])) != len(members):
                problems.append("compare endpoint failed")
        st, stat = get("/status")
        results["status"] = {"status": st, "reason": stat.get("reason")}
        if st != 200 or stat.get("reason") != "no_status_source":
            problems.append("status endpoint failed")
    finally:
        srv.shutdown()
        srv.server_close()
    return {"ok": not problems, "problems": problems, "results": results}


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("--out", required=True)
    s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=18095)
    t = sub.add_parser("selftest"); t.add_argument("--out", required=True)
    args = ap.parse_args()
    out = Path(args.out).resolve()
    if args.cmd == "serve":
        srv = make_server(out, args.host, args.port)
        print(f"serving {out} on http://{args.host}:{srv.server_address[1]} (read-only)")
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
    else:
        rep = selftest(out)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        sys.exit(0 if rep["ok"] else 1)


if __name__ == "__main__":
    main()
