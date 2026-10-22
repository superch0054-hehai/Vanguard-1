# -*- coding: utf-8 -*-
"""任务状态机：一次报告 = 一个 job，事件可回放，产物落 jobs/<id>/。"""
import json
import os
import random
import string
import threading
import time
from datetime import datetime
from pathlib import Path

STAGE_RANGE = {
    "pull": (0, 10),
    "compute": (10, 45),
    "figures": (45, 55),
    "ai": (55, 88),
    "render": (88, 93),
    "pdf": (93, 100),
}
STAGE_ORDER = ["pull", "compute", "figures", "ai", "render", "pdf"]
STAGE_NAMES = {
    "pull": "拉取原始数据",
    "compute": "解析与计算",
    "figures": "图表生成",
    "ai": "正文撰写",
    "render": "报告排版",
    "pdf": "PDF 导出",
}


def _now():
    return datetime.now().isoformat(timespec="seconds")


def new_id():
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return stamp + "-" + "".join(random.choices(string.ascii_lowercase + string.digits, k=4))


class JobManager:
    def __init__(self, jobs_root, config, datasets):
        self.root = Path(jobs_root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.config = config
        self.datasets = datasets
        self.lock = threading.RLock()
        self.jobs = {}
        self._load()

    # ---------------------------------------------------------------- storage
    def _job_dir(self, jid):
        return self.root / jid

    def _job_file(self, jid):
        return self._job_dir(jid) / "job.json"

    def _events_file(self, jid):
        return self._job_dir(jid) / "events.jsonl"

    def _load(self):
        for d in sorted(self.root.iterdir(), reverse=True):
            f = d / "job.json"
            if not f.is_file():
                continue
            try:
                job = json.loads(f.read_text(encoding="utf-8"))
                job.setdefault("events", [])
                if job.get("status") in ("running", "queued"):
                    # 进程重启后没有线程在跑，不能继续显示“运行中”。
                    job["status"] = "error"
                    job["error"] = "服务重启，任务中断"
                    job["finished"] = _now()
                    self.jobs[job["id"]] = job
                    self._save(job)
                    continue
                self.jobs[job["id"]] = job
            except Exception:
                continue

    def _save(self, job):
        d = self._job_dir(job["id"])
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "job.json.tmp"
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, d / "job.json")

    # ---------------------------------------------------------------- create
    def create(self, dataset_id, mock=False):
        prof = self.datasets.get(dataset_id)
        if not prof:
            raise KeyError("数据集不存在")
        jid = new_id()
        job = {
            "id": jid,
            "dataset_id": dataset_id,
            "dataset_name": prof.get("name", dataset_id),
            "mock": bool(mock),
            "status": "queued",
            "created": _now(),
            "started": None,
            "finished": None,
            "progress": 0,
            "current_stage": None,
            "stages": {s: {"name": STAGE_NAMES[s], "status": "pending", "done": 0, "total": 0}
                       for s in STAGE_ORDER},
            "blocks": {},
            "logs": [],
            "artifacts": {},
            "error": None,
            "events": [],
        }
        with self.lock:
            self.jobs[jid] = job
            self._save(job)
        return job

    # ---------------------------------------------------------------- run
    def start(self, job):
        t = threading.Thread(target=self._run, args=(job,), daemon=True)
        t.start()
        return t

    def _run(self, job):
        jid = job["id"]
        prof = self.datasets.get(job["dataset_id"])
        cache_root = Path(self.config["cache_root"]) / job["dataset_id"]
        job_dir = self._job_dir(jid)
        job_dir.mkdir(parents=True, exist_ok=True)
        job["status"] = "running"
        job["started"] = _now()
        job["current_stage"] = "pull"
        self._emit(job, {"type": "stage", "stage": "pull", "status": "start"})
        try:
            precomputed = None
            try:
                import precompute_client as pre
                precomputed = pre.sync(prof, self.config, str(cache_root),
                                       emit=lambda e: self._emit(job, e))
            except Exception as e:
                self._emit(job, {"type": "log",
                                 "text": f"预计算不可用，回退现场计算：{e}"})

            if precomputed:
                total = len(prof.get("files") or [])
                for i, f in enumerate(prof.get("files") or [], 1):
                    self._emit(job, {"type": "pull", "done": i, "total": total,
                                     "file": f["rel"], "cached": True})
                self._emit(job, {"type": "stage", "stage": "pull", "status": "done",
                                 "meta": "预计算命中"})
                self._emit(job, {"type": "log", "text": "数据来源：盒子预计算 JSON（原始 .dat 未拉取）"})
            else:
                import pull as pull_mod
                pull_mod.pull(prof, str(cache_root), self.config,
                              emit=lambda e: self._emit(job, e))
                self._emit(job, {"type": "stage", "stage": "pull", "status": "done"})
                self._emit(job, {"type": "log", "text": "数据来源：盒子原始 .dat → 本地缓存（现场计算）"})

            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parent / "pipeline"))
            import runner
            runner.run_pipeline(prof, str(cache_root), str(job_dir),
                                emit=lambda e: self._emit(job, e),
                                mock=job["mock"],
                                model_base=self.config.get("model_base"),
                                model=self.config.get("model_name"),
                                precomputed=precomputed)
            job["status"] = "done"
            job["finished"] = _now()
            job["progress"] = 100
            self._emit(job, {"type": "done", "job": jid,
                             "report": f"/api/jobs/{jid}/report"})
        except Exception as e:
            job["status"] = "error"
            job["finished"] = _now()
            job["error"] = f"{type(e).__name__}: {e}"
            self._emit(job, {"type": "done", "job": jid, "error": job["error"]})
        finally:
            with self.lock:
                self._save(job)

    # ---------------------------------------------------------------- events
    def _emit(self, job, event):
        with self.lock:
            seq = len(job["events"])
            event = dict(event)
            event["seq"] = seq
            event["ts"] = _now()
            self._apply(job, event)
            event["progress"] = round(job["progress"], 1)
            job["events"].append(event)
            try:
                with open(self._events_file(job["id"]), "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(event, ensure_ascii=False) + "\n")
            except OSError:
                pass
            self._save(job)

    def _apply(self, job, e):
        t = e.get("type")
        if t == "stage":
            stage, status = e.get("stage"), e.get("status")
            st = job["stages"].setdefault(stage, {"name": STAGE_NAMES.get(stage, stage),
                                                  "status": "pending", "done": 0, "total": 0})
            st["status"] = status
            job["current_stage"] = stage
            lo, hi = STAGE_RANGE.get(stage, (0, 100))
            job["progress"] = max(job["progress"], lo if status == "start" else hi)
        elif t == "subprogress":
            stage = e.get("stage")
            lo, hi = STAGE_RANGE.get(stage, (0, 100))
            done, total = e.get("done", 0), max(e.get("total", 1), 1)
            st = job["stages"].setdefault(stage, {"name": STAGE_NAMES.get(stage, stage),
                                                  "status": "running", "done": 0, "total": 0})
            st["done"], st["total"] = done, total
            if "pct" in e:
                job["progress"] = max(job["progress"], e["pct"])
            else:
                job["progress"] = max(job["progress"], lo + (hi - lo) * done / total)
        elif t == "pull":
            lo, hi = STAGE_RANGE["pull"]
            done, total = e.get("done", 0), max(e.get("total", 1), 1)
            job["stages"]["pull"]["done"], job["stages"]["pull"]["total"] = done, total
            job["progress"] = max(job["progress"], lo + (hi - lo) * done / total)
        elif t == "block":
            bid = e.get("block")
            b = job["blocks"].setdefault(bid, {"status": "pending", "chars": 0})
            b["status"] = e.get("status", b["status"])
            if e.get("status") == "done":
                b["degraded"] = bool(e.get("degraded"))
        elif t == "token":
            bid = e.get("block")
            b = job["blocks"].setdefault(bid, {"status": "streaming", "chars": 0})
            b["chars"] += len(e.get("delta", ""))
        elif t == "log":
            job["logs"].append({"ts": e.get("ts"), "text": e.get("text", "")})
            job["logs"] = job["logs"][-80:]
        elif t == "artifact":
            job["artifacts"][e.get("kind")] = e.get("url")
        elif t == "error":
            job["error"] = e.get("message")
        elif t == "done":
            job["progress"] = 100

    def events_after(self, jid, seq):
        with self.lock:
            job = self.jobs.get(jid)
            if not job:
                return None
            return job["events"][seq:]

    def status(self, jid):
        with self.lock:
            job = self.jobs.get(jid)
            return job["status"] if job else None

    # ---------------------------------------------------------------- query
    def get(self, jid):
        with self.lock:
            job = self.jobs.get(jid)
            return json.loads(json.dumps(job)) if job else None

    def list(self):
        with self.lock:
            rows = []
            for job in sorted(self.jobs.values(), key=lambda j: j.get("created", ""), reverse=True):
                rows.append({
                    "id": job["id"], "dataset_id": job["dataset_id"],
                    "dataset_name": job.get("dataset_name"), "status": job["status"],
                    "created": job["created"], "started": job.get("started"),
                    "finished": job.get("finished"), "progress": job.get("progress", 0),
                    "mock": job.get("mock", False), "error": job.get("error"),
                    "blocks": len(job.get("blocks", {})),
                    "artifacts": job.get("artifacts", {}),
                })
            return rows

    def delete(self, jid):
        import shutil
        with self.lock:
            self.jobs.pop(jid, None)
            d = self._job_dir(jid)
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
