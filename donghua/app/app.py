# -*- coding: utf-8 -*-
"""河海大学 · 电池报告工作台 —— Web 入口。

试运行：  python app.py
容器：    uvicorn app:app --host 0.0.0.0 --port 8095
"""
import asyncio
import json
import os
import re
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import paths

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

APP_DIR = Path(__file__).resolve().parent
BASE = APP_DIR.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import datasets as datasets_mod
import intent as intent_mod
import jobs as jobs_mod
import pull as pull_mod
import catalog as catalog_mod
import builder as builder_mod
import precompute_client as precompute_mod
import readiness

VERSION = "0.1"


def load_config():
    cfg = {
        "port": 8095,
        "host": "0.0.0.0",
        "box_ssh": "ty1200",
        "ssh_key": "",
        "box_inbox": "/home/admin/dh-lab/inbox",
        "box_precompute": "",
        "model_base": "http://10.201.9.180:12345/v1",
        "model_name": "Qwen3.6-35B-A3B-W4A8",
        "cache_root": str(BASE / "cache"),
        "jobs_root": str(BASE / "jobs"),
        "dataset_dir": str(BASE / "datasets"),
        "state_dir": str(paths.STATE_DIR / "dh_state"),
        "stable_s": 45,
        "site_title": "河海大学 · 电池报告工作台",
    }
    p = BASE / "config.json"
    if p.is_file():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    for d in ("cache_root", "jobs_root", "dataset_dir"):
        os.makedirs(cfg[d], exist_ok=True)
    return cfg


CONFIG = load_config()
DATASETS = datasets_mod.Datasets(CONFIG["dataset_dir"], CONFIG["cache_root"])
MANAGER = jobs_mod.JobManager(CONFIG["jobs_root"], CONFIG, DATASETS)
CATALOG = catalog_mod.Catalog(BASE / "cache" / "catalog.json", CONFIG)

app = FastAPI(title="河海大学电池报告工作台", version=VERSION)
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")


class JobIn(BaseModel):
    dataset_id: str
    mock: bool = False


class IntentIn(BaseModel):
    text: str


class BuildIn(BaseModel):
    name: str | None = None
    cv_root: str
    eis_root: str
    lsv_root: str
    overrides: dict[str, str] = {}
    date: str | None = None
    hc_mg: float | None = None
    area_cm2: float | None = None
    id: str | None = None


def _dump(model):
    return model.model_dump() if hasattr(model, "model_dump") else model.dict()


def _roles_files(prof):
    """dry_run 的返回值有 roles/candidates、没有 files —— 取匹配到的 30 个文件。"""
    cand = {c["rel"]: c["size"] for c in (prof.get("candidates") or [])}
    return [{"rel": r["rel"], "size": cand.get(r["rel"], 0)}
            for r in (prof.get("roles") or []) if r.get("rel")]


def _readiness_for(files):
    """刷新目录 → 用 catalog 的 mtime 补全 → 过就绪门（45 秒 + 临时文件 + .ready）。"""
    CATALOG.refresh()
    by = {f["rel"]: f for f in CATALOG.data.get("files", [])}
    enriched = [dict(f, mtime=by.get(f["rel"], {}).get("mtime", 0.0)) for f in files]
    return readiness.check(CONFIG, enriched)


def public_job(job):
    j = dict(job)
    j.pop("events", None)
    j["logs"] = j.get("logs", [])[-50:]
    return j


@app.get("/")
def index():
    return FileResponse(str(APP_DIR / "static" / "index.html"),
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "version": VERSION,
        "site_title": CONFIG["site_title"],
        "model_name": CONFIG["model_name"],
        "box_ssh": CONFIG["box_ssh"],
        "datasets": len(DATASETS.items),
        "jobs": len(MANAGER.jobs),
    }


@app.get("/api/health/box")
def health_box():
    """快速探测盒子的模型服务（3 秒超时），供首页状态灯使用。"""
    base = CONFIG["model_base"].rstrip("/")
    url = base + "/models"
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            d = json.loads(r.read().decode("utf-8"))
        ids = [m.get("id") for m in d.get("data", [])]
        return {"ok": True, "models": ids}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@app.get("/api/datasets")
def datasets():
    return DATASETS.list()


@app.get("/api/datasets/{dataset_id}")
def dataset_detail(dataset_id: str):
    prof = DATASETS.get(dataset_id)
    if not prof:
        raise HTTPException(404, "数据集不存在")
    out = {k: v for k, v in prof.items() if k != "_path"}
    out.update(DATASETS.status(prof))
    return out


@app.get("/api/catalog")
def get_catalog():
    d = CATALOG.ensure()
    return {"summary": CATALOG.summary(), "roots": d.get("roots", [])}


@app.post("/api/catalog/refresh")
def refresh_catalog():
    d = CATALOG.refresh()
    return {"summary": CATALOG.summary(), "roots": d.get("roots", [])}


@app.post("/api/datasets/preview")
def preview_dataset(body: BuildIn):
    try:
        prof = builder_mod.build(_dump(body), CATALOG, CONFIG,
                                 CONFIG["dataset_dir"], dry_run=True)
        prof["readiness"] = _readiness_for(_roles_files(prof))
        return prof
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/datasets/build")
def build_dataset(body: BuildIn):
    try:
        dry = builder_mod.build(_dump(body), CATALOG, CONFIG,
                                CONFIG["dataset_dir"], dry_run=True)
        rd = _readiness_for(_roles_files(dry))
        if not rd["ready"]:
            detail = "；".join(rd["reasons"]) or "实验还没稳定"
            raise HTTPException(400, f"实验未就绪（约 {rd['remaining_s']} 秒后再试）：{detail}")
        prof = builder_mod.build(_dump(body), CATALOG, CONFIG,
                                 CONFIG["dataset_dir"], dry_run=False)
        DATASETS.reload()
        try:
            threading.Thread(target=precompute_mod.push_manifest,
                             args=(prof, CONFIG), daemon=True).start()
        except Exception:
            pass
        return {"ok": True,
                "dataset": {k: v for k, v in prof.items()
                            if k not in ("files", "source_map")}}
    except Exception as e:
        raise HTTPException(400, str(e))


@app.delete("/api/datasets/{dataset_id}")
def delete_dataset(dataset_id: str):
    if dataset_id == "pbsf_compare":
        raise HTTPException(400, "默认数据集不能删除")
    prof = DATASETS.get(dataset_id)
    if not prof:
        raise HTTPException(404, "数据集不存在")
    p = Path(prof["_path"])
    p.unlink(missing_ok=True)
    DATASETS.reload()
    return {"ok": True}


@app.get("/api/preflight/{dataset_id}")
def preflight(dataset_id: str):
    prof = DATASETS.get(dataset_id)
    if not prof:
        raise HTTPException(404, "数据集不存在")
    root = Path(CONFIG["cache_root"]) / dataset_id
    states = pull_mod.preflight(prof, str(root))
    st = DATASETS.status(prof)
    return {
        "dataset_id": dataset_id,
        "total": len(states),
        "ok": sum(1 for s in states if s["state"] == "ok"),
        "stale": sum(1 for s in states if s["state"] == "stale"),
        "missing": sum(1 for s in states if s["state"] == "missing"),
        "source_total": st["source_total"],
        "raw_cached": st["raw_cached"],
        "precomputed_ok": st["precomputed_cached"],
        "precomputed_total": st["precomputed_total"],
        "files": states,
    }


@app.post("/api/intent")
def parse_intent(body: IntentIn):
    return intent_mod.parse(body.text, DATASETS.list())


@app.post("/api/jobs")
def create_job(body: JobIn):
    prof = DATASETS.get(body.dataset_id)
    if not prof:
        raise HTTPException(404, "数据集不存在")
    if not body.mock:
        rd = _readiness_for(prof.get("files") or [])
        if not rd["ready"]:
            detail = "；".join(rd["reasons"]) or "实验还没稳定"
            raise HTTPException(400, f"实验未就绪（约 {rd['remaining_s']} 秒后再试）：{detail}")
    job = MANAGER.create(body.dataset_id, body.mock)
    MANAGER.start(job)
    return public_job(MANAGER.get(job["id"]))


@app.get("/api/jobs")
def list_jobs():
    return MANAGER.list()


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    job = MANAGER.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    return public_job(job)


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str):
    if not MANAGER.get(jid):
        raise HTTPException(404, "任务不存在")
    MANAGER.delete(jid)
    return {"ok": True}


@app.get("/api/jobs/{jid}/report")
def get_report(jid: str):
    job = MANAGER.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    p = Path(CONFIG["jobs_root"]) / jid / "report.html"
    if not p.is_file():
        raise HTTPException(404, "报告还没生成")
    return FileResponse(str(p), headers={"Cache-Control": "no-cache"})


@app.get("/api/jobs/{jid}/preview")
def get_preview(jid: str):
    job = MANAGER.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    p = Path(CONFIG["jobs_root"]) / jid / "report_preview.png"
    if not p.is_file():
        raise HTTPException(404, "预览图还没生成")
    return FileResponse(str(p), media_type="image/png",
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/jobs/{jid}/pdf")
def get_pdf(jid: str, download: int = 0):
    job = MANAGER.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    p = Path(CONFIG["jobs_root"]) / jid / "report.pdf"
    if not p.is_file():
        raise HTTPException(404, "PDF 还没生成")
    disp = "attachment" if download else "inline"
    return FileResponse(str(p), media_type="application/pdf",
                        headers={"Cache-Control": "no-cache",
                                 "Content-Disposition": f'{disp}; filename="report.pdf"'})


@app.get("/api/jobs/{jid}/metrics")
def get_metrics(jid: str):
    job = MANAGER.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    p = Path(CONFIG["jobs_root"]) / jid / "metrics_v2.json"
    if not p.is_file():
        raise HTTPException(404, "指标还没生成")
    return JSONResponse(json.loads(p.read_text(encoding="utf-8")))


@app.get("/api/jobs/{jid}/assets/{name}")
def get_asset(jid: str, name: str):
    if name not in ("fig_cv.png", "fig_eis.png", "fig_lsv_red.png", "fig_lsv_ox.png"):
        raise HTTPException(404, "资源不存在")
    p = Path(CONFIG["jobs_root"]) / jid / "assets" / name
    if not p.is_file():
        raise HTTPException(404, "资源不存在")
    return FileResponse(str(p), headers={"Cache-Control": "no-cache"})


@app.get("/api/jobs/{jid}/frame/{name}")
def get_frame(jid: str, name: str):
    if not MANAGER.get(jid):
        raise HTTPException(404, "任务不存在")
    if not re.fullmatch(r"(cv|eis|lsv_red|lsv_ox)_\d+\.png", name):
        raise HTTPException(404, "资源不存在")
    p = Path(CONFIG["jobs_root"]) / jid / "assets" / "frames" / name
    if not p.is_file():
        raise HTTPException(404, "资源不存在")
    return FileResponse(str(p), media_type="image/png",
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/jobs/{jid}/package")
def get_package(jid: str):
    job = MANAGER.get(jid)
    if not job:
        raise HTTPException(404, "任务不存在")
    job_dir = Path(CONFIG["jobs_root"]) / jid
    if not job_dir.is_dir():
        raise HTTPException(404, "任务目录不存在")
    out = job_dir / "package.zip"
    tmp = job_dir / "package.zip.tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for name in ("report.pdf", "report.html", "report_preview.png",
                     "metrics_v2.json", "report_data.json"):
            p = job_dir / name
            if p.is_file():
                z.write(p, name)
        assets = job_dir / "assets"
        if assets.is_dir():
            for p in sorted(assets.glob("fig_*.png")):
                z.write(p, f"assets/{p.name}")
        prof = Path(CONFIG["dataset_dir"]) / f"{job.get('dataset_id')}.json"
        if prof.is_file():
            z.write(prof, f"dataset/{prof.name}")
        summary = {k: job.get(k) for k in
                   ("id", "dataset_id", "dataset_name", "status", "created",
                    "started", "finished", "mock", "progress", "error", "artifacts")}
        z.writestr("job_summary.json",
                   json.dumps(summary, ensure_ascii=False, indent=1))
        z.writestr("manifest.json", json.dumps({
            "job_id": jid,
            "contents": ["report.pdf", "report.html", "report_preview.png",
                         "metrics_v2.json", "report_data.json",
                         "assets/fig_*.png", "dataset/<id>.json",
                         "job_summary.json"],
            "note": "原始 .dat 未打包；可用数据集档案重新拉取。",
        }, ensure_ascii=False, indent=1))
    os.replace(tmp, out)
    return FileResponse(str(out), media_type="application/zip",
                        filename=f"{jid}.zip")


@app.get("/api/jobs/{jid}/events")
async def job_events(jid: str, request: Request, after: int = 0):
    if not MANAGER.get(jid):
        raise HTTPException(404, "任务不存在")
    last = request.headers.get("last-event-id")
    if last and after == 0:
        try:
            after = int(last) + 1
        except ValueError:
            pass

    async def gen():
        seq = max(0, after)
        last_ping = time.time()
        while True:
            if await request.is_disconnected():
                break
            batch = MANAGER.events_after(jid, seq)
            if batch:
                for e in batch:
                    seq = e["seq"] + 1
                    yield f"id: {e['seq']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
            if MANAGER.status(jid) in ("done", "error") and not MANAGER.events_after(jid, seq):
                break
            if time.time() - last_ping > 15:
                yield ": ping\n\n"
                last_ping = time.time()
            await asyncio.sleep(0.25)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive",
                 "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=CONFIG["host"], port=int(CONFIG["port"]), log_level="info")
