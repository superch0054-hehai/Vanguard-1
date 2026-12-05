"""东华（8095）代理：健康/目录/数据集 API、静态资源、运行台与表单。

2026-12-05 从 console.py 原样抽出（逻辑未改）。函数第一个参数为 HTTP handler。
"""
from __future__ import annotations

import json
import mimetypes
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote

import paths
from ui.donghua_pages import render_donghua, render_donghua_workbench


DH_STATIC_DIR = paths.DONGHUA_DIR / "app" / "static"

DH_WORK_PREFIX = "/donghua/workbench"

DH_API_PREFIX = DH_WORK_PREFIX + "/api/"

DH_STATIC_PREFIX = DH_WORK_PREFIX + "/static/"

def _donghua_json(path: str):
    """读本地东华服务（8095）的 JSON；连不上返回 None（页面显示"服务未启动"）。"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8095" + path, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None

def _donghua_post(path: str, payload: dict):
    """POST 到本地东华服务；返回 (json, 错误人话)。HTTPError 的 detail 原样带出。"""
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request("http://127.0.0.1:8095" + path, data=data,
                                     headers={"Content-Type": "application/json"},
                                     method="POST")
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode("utf-8")), ""
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("detail") or ""
        except Exception:
            pass
        return None, str(detail or f"东华服务返回 HTTP {e.code}")
    except Exception as e:
        return None, f"东华表征服务未启动（{type(e).__name__}）"


def serve_donghua_frame(h):
    """给 iframe 的 SPA HTML：资源/API 都改走平台同源前缀，并隐藏自带侧栏。"""
    p = DH_STATIC_DIR / "index.html"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        h._send(f"东华工作台页面缺失：{exc}".encode("utf-8"), 500,
                   "text/plain; charset=utf-8")
        return
    text = text.replace('"/static/', '"' + DH_STATIC_PREFIX)
    text = text.replace("<body>", '<body class="embed">', 1)
    h._send(text.encode("utf-8"), 200, "text/html; charset=utf-8")

def serve_donghua_static(h, rest: str):
    rel = unquote(rest).lstrip("/")
    target = (DH_STATIC_DIR / rel).resolve()
    try:
        target.relative_to(DH_STATIC_DIR.resolve())
    except ValueError:
        h._json({"error": "not found"}, 404)
        return
    if not target.is_file():
        h._json({"error": "not found"}, 404)
        return
    data = target.read_bytes()
    ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
    if rel.endswith("app.js"):
        text = data.decode("utf-8")
        # SPA 原来把 /api/... 当同源根路径；挂到平台前缀后统一改写。
        text = ('const API_BASE = "' + DH_WORK_PREFIX + '";\n'
                + text.replace('"/api/', 'API_BASE + "/api/'))
        data = text.encode("utf-8")
        ctype = "application/javascript; charset=utf-8"
    h._send(data, 200, ctype)

def proxy_donghua_api(h, u, method: str):
    """把 /donghua/workbench/api/... 原样转给 127.0.0.1:8095/api/...；SSE 流式转发。"""
    sub = u.path[len(DH_API_PREFIX):]
    target = "http://127.0.0.1:8095/api/" + sub
    if u.query:
        target += "?" + u.query
    n = 0
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        pass
    body = h.rfile.read(n) if n > 0 else None
    headers = {"Accept": h.headers.get("Accept") or "*/*"}
    if h.headers.get("Content-Type"):
        headers["Content-Type"] = h.headers["Content-Type"]
    req = urllib.request.Request(target, data=body, method=method, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=300)
    except urllib.error.HTTPError as exc:
        data = exc.read()
        ctype = exc.headers.get("Content-Type") or "text/plain; charset=utf-8"
        h._send(data, exc.code, ctype)
        return
    except Exception as exc:      # noqa: BLE001
        h._json({"error": f"东华服务不可用：{type(exc).__name__}"}, 502)
        return
    ctype = resp.headers.get("Content-Type") or "application/octet-stream"
    if "text/event-stream" in ctype:
        h.send_response(resp.status)
        h.send_header("Content-Type", ctype)
        h.send_header("Cache-Control", "no-cache")
        h.send_header("Connection", "keep-alive")
        h.end_headers()
        try:
            while True:
                chunk = resp.read(1024)
                if not chunk:
                    break
                h.wfile.write(chunk)
                h.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            resp.close()
        return
    data = resp.read()
    if "text/html" in ctype:
        text = data.decode("utf-8", "replace")
        text = text.replace('"/api/', '"' + DH_WORK_PREFIX + "/api/")
        text = text.replace('"/static/', '"' + DH_STATIC_PREFIX)
        data = text.encode("utf-8")
    extra = {}
    if resp.headers.get("Content-Disposition"):
        extra["Content-Disposition"] = resp.headers["Content-Disposition"]
    h._send(data, resp.status, ctype, extra)

def serve_donghua_workbench(h, job_id: str):
    ds = _donghua_json("/api/datasets")
    jobs = _donghua_json("/api/jobs")
    h._send(render_donghua_workbench(
        h.data_dir, ds, jobs, job_id=job_id))

def serve_donghua_start(h):
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = 0
    raw = h.rfile.read(max(0, n)).decode("utf-8", "replace")
    f = {k: v[-1] for k, v in parse_qs(raw).items()}
    dataset_id = (f.get("dataset_id") or "").strip()
    mock = (f.get("action") or "run") == "mock"
    if not dataset_id:
        serve_donghua_workbench_error(h, "请先选择数据集。")
        return
    res, err = _donghua_post("/api/jobs", {"dataset_id": dataset_id, "mock": mock})
    jid = str((res or {}).get("id") or "")
    if err or not jid:
        serve_donghua_workbench_error(h, err or "东华服务没有返回任务号。")
        return
    h._redirect(DH_WORK_PREFIX + "?job=" + quote(jid))

def serve_donghua_workbench_error(h, message: str):
    ds = _donghua_json("/api/datasets")
    jobs = _donghua_json("/api/jobs")
    h._send(render_donghua_workbench(
        h.data_dir, ds, jobs, error=message))

def serve_donghua_form(h, build: bool):
    """东华数据集页的表单：预检（preview）或保存（build），都代理到 8095。"""
    try:
        n = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        n = 0
    raw = h.rfile.read(max(0, n)).decode("utf-8", "replace")
    f = {k: v[-1] for k, v in parse_qs(raw).items()}
    payload = {"name": f.get("name") or None,
               "cv_root": f.get("cv") or "",
               "eis_root": f.get("eis") or "",
               "lsv_root": f.get("lsv") or ""}
    for k in ("hc_mg", "area_cm2"):
        if f.get(k):
            try:
                payload[k] = float(f[k])
            except ValueError:
                pass
    if build:
        _res, err = _donghua_post("/api/datasets/build", payload)
        if not err:
            h._redirect("/donghua")
            return
        preview = None
    else:
        preview, err = _donghua_post("/api/datasets/preview", payload)
    cat = _donghua_json("/api/catalog")
    ds = _donghua_json("/api/datasets")
    h._send(render_donghua(h.data_dir, h.share_dir, cat, ds,
                                    form=f, preview=preview, error=err or ""))


