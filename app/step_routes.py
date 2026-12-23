"""模板工步库的只读 HTTP 接口。"""
from __future__ import annotations

import io
import json
import zipfile

import step_library

MAX_BODY = 128 * 1024


def _read_json(h) -> dict:
    try:
        length = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        length = 0
    if length <= 0:
        raise step_library.StepLibraryError("请求内容为空。")
    if length > MAX_BODY:
        raise ValueError("请求内容过大。")
    raw = h.rfile.read(length)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("请求不是合法 JSON。") from None
    if not isinstance(body, dict):
        raise ValueError("请求必须是 JSON 对象。")
    return body


def _legs(body: dict) -> list[dict]:
    legs = body.get("legs")
    if not isinstance(legs, list):
        raise ValueError("缺少循环阶段。")
    out = []
    for item in legs:
        if not isinstance(item, dict):
            raise ValueError("循环阶段格式不正确。")
        out.append({
            "charge": item.get("charge"),
            "discharge": item.get("discharge"),
            "count": item.get("count"),
        })
    return out


def _profile(body: dict) -> dict:
    source_id = str(body.get("source_id") or "").strip()
    profile = step_library.load_catalog()["by_id"].get(source_id)
    if profile is None:
        raise step_library.StepLibraryError("没有这个工步来源。")
    return profile


def _samples(body: dict) -> str:
    return str(body.get("samples") or "")


def _fail(h, exc: Exception) -> None:
    if isinstance(exc, step_library.StepLibraryError):
        h._json({"ok": False, "error": str(exc)}, 400)
    elif isinstance(exc, (ValueError, KeyError, TypeError)):
        h._json({"ok": False, "error": str(exc) or "请求参数不正确。"}, 400)
    else:
        raise exc


def serve_catalog(h) -> None:
    h._json(step_library.catalog_payload())


def serve_analyze(h) -> None:
    try:
        body = _read_json(h)
        query = str(body.get("query") or "")
        pin = str(body.get("pin") or "").strip() or None
        result = step_library.solve(query, pin)
        kind = result["kind"]
        if kind == "ready":
            batch = step_library.compute(result, _samples(body))
            payload = {"ok": True, "kind": "ready", "plan": step_library.plan_payload(result), "batch": batch}
        elif kind == "read":
            family = result["family"]
            payload = {
                "ok": True,
                "kind": "read",
                "family": family,
                "family_info": step_library.load_catalog()["families"][family],
            }
        elif kind == "ask":
            payload = {"ok": True, "kind": "ask", "message": result["message"], "choices": result["choices"]}
        else:
            payload = {
                "ok": True,
                "kind": "choose",
                "message": result["message"],
                "options": [step_library.public_profile(p) for p in result["options"]],
            }
        h._json(payload)
    except Exception as exc:
        _fail(h, exc)


def serve_compute(h) -> None:
    try:
        body = _read_json(h)
        profile = _profile(body)
        batch = step_library.compute({"source": profile, "legs": _legs(body)}, _samples(body))
        h._json({"ok": True, "batch": batch})
    except Exception as exc:
        _fail(h, exc)


def serve_revise(h) -> None:
    try:
        body = _read_json(h)
        profile = _profile(body)
        result = step_library.revise(profile, _legs(body), str(body.get("text") or ""))
        batch = step_library.compute(result, _samples(body))
        h._json({"ok": True, "plan": step_library.plan_payload(result), "batch": batch})
    except Exception as exc:
        _fail(h, exc)


def serve_xml(h) -> None:
    try:
        body = _read_json(h)
        profile = _profile(body)
        batch = step_library.compute({"source": profile, "legs": _legs(body)}, _samples(body))
        try:
            index = int(body.get("sample_index") or 0)
        except (TypeError, ValueError):
            raise ValueError("样品序号不正确。") from None
        if not 0 <= index < len(batch["samples"]):
            raise ValueError("样品序号不正确。")
        h._json({"ok": True, "xml": step_library.xml_for(profile, batch["samples"][index])})
    except Exception as exc:
        _fail(h, exc)


def _zip_bytes(profile: dict, batch: dict, query: str, example: bool) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, sample in enumerate(batch["samples"], 1):
            name = f"{i:03d}-{sample['id']}-DRY-RUN.xml"
            zf.writestr(name, step_library.xml_for(profile, sample).encode("utf-8"))
        zf.writestr("currents.csv", step_library.csv_for(batch).encode("utf-8"))
        review = {**batch, "query": query, "example_samples": example}
        zf.writestr("review.json", json.dumps(review, ensure_ascii=False, indent=2).encode("utf-8"))
        zf.writestr("README.txt", "仅供离线审核。请勿将候选 XML 未经核对直接导入测试柜。通道信息为备注。".encode("utf-8"))
    return buf.getvalue()


def serve_export(h) -> None:
    try:
        body = _read_json(h)
        profile = _profile(body)
        batch = step_library.compute({"source": profile, "legs": _legs(body)}, _samples(body))
        fmt = str(body.get("format") or "").strip().lower()
        if fmt == "csv":
            h._download(step_library.csv_for(batch).encode("utf-8"), "电池测试-电流计算.csv", "text/csv; charset=utf-8")
            return
        if fmt == "json":
            review = {**batch, "query": str(body.get("query") or ""), "example_samples": bool(body.get("example_samples"))}
            h._download(json.dumps(review, ensure_ascii=False, indent=2).encode("utf-8"),
                        f"Battery-{profile['id']}-preview.json", "application/json; charset=utf-8")
            return
        if fmt == "xml":
            try:
                index = int(body.get("sample_index") or 0)
            except (TypeError, ValueError):
                raise ValueError("样品序号不正确。") from None
            if not 0 <= index < len(batch["samples"]):
                raise ValueError("样品序号不正确。")
            sample = batch["samples"][index]
            h._download(step_library.xml_for(profile, sample).encode("utf-8"),
                        f"{sample['id']}-DRY-RUN.xml", "application/xml; charset=utf-8")
            return
        if fmt == "zip":
            data = _zip_bytes(profile, batch, str(body.get("query") or ""), bool(body.get("example_samples")))
            h._download(data, f"Battery-{profile['id']}-DRY-RUN.zip", "application/zip")
            return
        raise ValueError("导出格式不正确。")
    except Exception as exc:
        _fail(h, exc)
