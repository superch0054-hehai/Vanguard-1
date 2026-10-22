# -*- coding: utf-8 -*-
"""一次报告任务的完整引擎链：计算 → 契约 → 出图 → 撰写 → 渲染。

数据拉取由 app/pull.py 在调用本模块之前完成；本模块只读缓存目录。
"""
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
APP = HERE.parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

import analyze as A
import dh_extract as X
import make_figures as F
import metrics_contract as MC
import metrics_data as MD
import orchestrate as O
import render_report as R
import precompute_client as PC

TEMPLATE = HERE.parent / "templates" / "report_template.html"

STAGE_NAMES = {
    "pull": "拉取原始数据",
    "compute": "解析与计算",
    "figures": "生成图表",
    "ai": "AI 撰写正文",
    "render": "渲染报告",
}


def _noop(_event):
    pass


def run_pipeline(profile, cache_root, job_dir, emit=None, mock=False,
                 model_base=None, model=None, precomputed=None):
    emit = emit or _noop
    cfg = profile["config"]
    job_dir = Path(job_dir)
    data_dir = job_dir / "data"
    fig_dir = job_dir / "assets"
    data_dir.mkdir(parents=True, exist_ok=True)
    fig_dir.mkdir(parents=True, exist_ok=True)

    A.configure(
        root=str(cache_root),
        cv_files=cfg["cv_files"],
        eis_dir=cfg["eis_dir"],
        lsv_dir=cfg["lsv_dir"],
        area=cfg.get("area_cm2", 1.0),
        data_dir=str(data_dir),
    )

    try:
        if precomputed:
            data, metrics = precomputed
            emit({"type": "stage", "stage": "compute", "status": "start",
                  "meta": "读取预计算 30/30",
                  "message": "读取预计算 30/30"})
            PC.write_metrics(metrics, data_dir / "metrics.json")
            PC.emit_work(profile, data, emit)
        else:
            emit({"type": "stage", "stage": "compute", "status": "start",
                  "meta": "解析与计算"})

            # 把 CV / EIS / LSV 三个子阶段映射到 compute 的 10–45% 区间，
            # 否则每个子阶段各自 0→100 会让总进度条跳变。
            sub_range = {"cv": (10, 13), "eis": (13, 39), "lsv": (39, 45)}

            def compute_emit(e):
                if e.get("type") == "subprogress" and e.get("stage") == "compute":
                    lo, hi = sub_range.get(e.get("sub"), (10, 45))
                    e = dict(e)
                    e["pct"] = lo + (hi - lo) * e.get("done", 0) / max(e.get("total", 1), 1)
                emit(e)

            A.run(data_dir=str(data_dir), emit=compute_emit)
        emit({"type": "stage", "stage": "compute", "status": "done"})
        contract = MC.build(str(cache_root), str(data_dir / "metrics.json"),
                            str(job_dir / "metrics_v2.json"), emit=emit,
                            report=profile.get("report"),
                            source_map=profile.get("source_map"),
                            source_files=profile.get("files"))
        k = contract["cv_fit"]["anodic"]
        red = contract["lsv"]["red"]
        ox = contract["lsv"]["ox"]
        emit({"type": "metrics", "values": {
            "K_std": k["K_std"], "K_pbsf": k["K_pbsf"],
            "D_std": k["D_std"], "D_pbsf": k["D_pbsf"],
            "dEh": red["dEh_mV"], "dIpl": red["dIpl_pct"],
            "ratio45": ox["ratio45"], "spike": ox["spike_max"],
            "max_rmse": contract["flags"]["max_rmse"],
            "fit_ok": contract["flags"]["fit_ok"],
            "n": contract["n"], "files": len(contract["files"]),
        }})
        emit({"type": "stage", "stage": "figures", "status": "start"})
        MD.set_path(str(data_dir / "metrics.json"))
        F.configure(str(fig_dir))
        if precomputed:
            F.set_precomputed(precomputed[0], {v: k for k, v in PC._roles_by_rel(profile).items()})
        else:
            F.set_precomputed(None, {})
        F.generate_all(emit)
        emit({"type": "stage", "stage": "figures", "status": "done"})

        emit({"type": "stage", "stage": "ai", "status": "start"})
        O.run(str(job_dir / "metrics_v2.json"), str(job_dir / "report_data.json"),
              mock=mock, emit=emit, model_base=model_base, model=model)
        emit({"type": "stage", "stage": "ai", "status": "done"})

        emit({"type": "stage", "stage": "render", "status": "start"})
        out = R.render(str(job_dir / "report_data.json"), str(TEMPLATE),
                       str(job_dir), figures_root=str(job_dir))
        emit({"type": "stage", "stage": "render", "status": "done"})
        emit({"type": "artifact", "kind": "report", "url": "report.html",
              "bytes": out["size"]})

        emit({"type": "stage", "stage": "pdf", "status": "start"})
        emit({"type": "log", "text": "生成 PDF：调用 Chromium 排版…"})
        pdf, pdf_error = R.print_pdf(str(job_dir / "report.html"), str(job_dir))
        if pdf:
            out["pdf"] = pdf
            out["pdf_error"] = None
            pages = R.pdf_pages(pdf)
            emit({"type": "artifact", "kind": "pdf", "url": "report.pdf",
                  "bytes": os.path.getsize(pdf), "pages": pages})
            preview = R.make_preview(pdf, str(job_dir))
            if preview:
                out["preview"] = preview
                emit({"type": "artifact", "kind": "preview", "url": "report_preview.png",
                      "bytes": os.path.getsize(preview)})
            emit({"type": "log", "text": "PDF 已生成"})
        else:
            out["pdf"] = None
            out["pdf_error"] = pdf_error
            emit({"type": "log", "text": f"PDF 生成失败，HTML 报告仍可用：{pdf_error}"})
        emit({"type": "stage", "stage": "pdf", "status": "done"})
        return out
    except Exception as e:
        emit({"type": "error", "message": f"{type(e).__name__}: {e}",
              "trace": traceback.format_exc(limit=6)})
        raise
