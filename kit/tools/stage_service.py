#!/usr/bin/env python3
"""HTTP background-removal (stage) service.

Runs the CPU-heavy rembg wash on a fast machine and hands the cleaned image back
over HTTP, so the phone (or another PC) can offload staging.

Run on the fast/home PC:

    venv\\Scripts\\python kit\\tools\\stage_service.py --host 0.0.0.0 --port 8789 --token SECRET

Expose it to the devices that need it, e.g. over Tailscale Funnel:

    tailscale funnel 8789

Then the phone's capture app is pointed at the funnel URL as its "stage server"
with the same token, and this PC can use PIPELINE_STAGE_URL the same way.

API
---
GET  /health                      -> {"ok": true, "version": ...}
POST /stage  (multipart:          -> {"mode", "mask_source", "metrics", "rule",
       file=<image>,                 "image": "<base64 png>"}
       form mode=wash|heal|light|glass|clean, glass=0|1, fast=0|1,
            transparent=0|1, message=<operator note>, hints=<json>)
     header X-Stage-Token: <token> (required when --token is set)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
KIT = HERE.parents[1]
REPO = KIT.parent
INCOMING_DIR = Path(
    os.environ.get("PIPELINE_DAILY_INCOMING", str(REPO / "daily-incoming"))
).resolve()
SERVER = KIT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pipelog  # noqa: E402
from fastapi import FastAPI, File, Form, Header, Request, Response, UploadFile  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402

VERSION = "0.2.3"
TOKEN = ""
MODES = ("wash_heal", "wash", "heal", "light", "glass", "clean")
# Vision check: decide whether the background should be replaced at all, and
# which regions are product that must be kept. Runs on this (home) PC where the
# OpenRouter/Gemini (or other vision) key lives. Best-effort: if the model isn't
# reachable the deterministic paper gate in stage.py still protects product.
AI_ENABLED = os.environ.get("PIPELINE_STAGE_AI", "1") != "0"
AI_PROFILE = os.environ.get("PIPELINE_STAGE_AI_PROFILE", "openrouter")
# The vision model may VETO the wash (remove_background=false) only when this is
# on. Off by default: Gemini-Lite is too eager to say "no removal needed" on
# legitimate paper shots, which leaves blemishes. The deterministic paper gate
# in stage.py already refuses to rebuild non-paper backdrops, so the AI's safe
# default use is adding keep_regions, not cancelling the clean.
AI_VETO = os.environ.get("PIPELINE_STAGE_AI_VETO", "0") != "0"
TRACE_PATH = Path(
    os.environ.get("PIPELINE_STAGE_TRACE", str(KIT / "tools" / "stage_service.trace.jsonl"))
)
LOG_PATH = Path(
    os.environ.get("PIPELINE_STAGE_LOG", str(TRACE_PATH.parent / "stage_service.log"))
)
LOG = pipelog.PipelineLog(LOG_PATH)

app = FastAPI(title="Photo Pipeline Stage Service", version=VERSION)


def _require_token(header_token: str | None) -> bool:
    if not TOKEN:
        return True
    return (header_token or "").strip() == TOKEN


def _run_stage(
    image: np.ndarray,
    mode: str,
    glass: bool,
    fast: bool,
    protect_boxes: list[list[float]] | None = None,
    transparent: bool = False,
    hints: dict[str, Any] | None = None,
    item_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from stage import (
        clean_stage,
        glass_stage,
        heal_stage,
        lightness_stage,
        stage_image,
        wash_heal_stage,
        wash_stage,
    )

    requested = mode if mode in MODES else "wash_heal"
    # A transparent item must never be cut out; heal keeps the real paper and
    # only repairs anomalies, and the wide glass band protects thin edges.
    if requested == "heal":
        return heal_stage(image, glass=glass or transparent, hints=hints)
    if requested == "wash_heal":
        return wash_heal_stage(
            image,
            glass=glass,
            protect_boxes=protect_boxes,
            hints=hints,
            item_meta=item_meta,
        )
    if requested == "wash":
        return wash_stage(
            image,
            glass=glass,
            protect_boxes=protect_boxes,
            item_meta=item_meta,
        )
    if requested == "glass":
        return glass_stage(image)
    if requested == "clean":
        return clean_stage(image, protect_boxes=protect_boxes)
    if requested == "light":
        return lightness_stage(image)
    return stage_image(image, fast=fast)


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "version": VERSION,
        "defaultMode": "wash_heal",
        "modes": list(MODES),
        "ai": {"enabled": AI_ENABLED, "profile": AI_PROFILE},
        "logPath": str(LOG_PATH),
        "dailyIncoming": str(INCOMING_DIR),
    }


# Serve the capture APK from this always-on Tailscale service so the phone can
# self-update from http://<home-tailscale>:8789/capture-app.apk without depending
# on the main server being reachable or on a separate static server.
APP_APK = SERVER / "static" / "capture-app.apk"


@app.api_route("/capture-app.apk", methods=["GET", "HEAD"])
def capture_app(request: Request) -> Any:
    if not APP_APK.is_file():
        return JSONResponse({"error": "apk not found", "path": str(APP_APK)}, status_code=404)
    headers = {
        "Content-Type": "application/vnd.android.package-archive",
        "Content-Disposition": 'attachment; filename="capture-app.apk"',
        "Cache-Control": "no-store",
    }
    if request.method == "HEAD":
        headers["Content-Length"] = str(APP_APK.stat().st_size)
        return Response(status_code=200, headers=headers)
    return FileResponse(APP_APK, media_type="application/vnd.android.package-archive",
                        filename="capture-app.apk", headers=headers)


def _safe_batch_name(name: str, upload_name: str) -> str:
    candidate = (name or upload_name or "").strip().replace("\\", "/")
    candidate = os.path.basename(candidate)
    candidate = re.sub(r"[^A-Za-z0-9._-]+", "_", candidate).strip("._")
    if not candidate:
        candidate = f"daily-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.zip"
    if not candidate.lower().endswith(".zip"):
        candidate += ".zip"
    return candidate


@app.post("/daily-batch")
async def daily_batch(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(""),
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
) -> Any:
    started = time.perf_counter()
    client = request.client.host if request.client else ""
    if not _require_token(x_stage_token):
        LOG.log("daily", "denied", level="warning", reason="bad token", client=client)
        return JSONResponse({"error": "bad stage token"}, status_code=401)
    target_name = _safe_batch_name(name, file.filename or "")
    INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    target = INCOMING_DIR / target_name
    tmp = INCOMING_DIR / f".{target_name}.{os.getpid()}.part"
    size = 0
    try:
        with tmp.open("wb") as out:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        LOG.log(
            "daily",
            "failed",
            level="error",
            name=target_name,
            bytes=size,
            client=client,
            error=str(exc)[:200],
        )
        return JSONResponse({"ok": False, "error": f"save failed: {exc}"}, status_code=500)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    LOG.log(
        "daily",
        "saved",
        name=target_name,
        bytes=size,
        ms=elapsed_ms,
        client=client,
        path=str(target),
    )
    return {"ok": True, "name": target_name, "bytes": size, "path": str(target)}


@app.post("/daily-batch/raw")
async def daily_batch_raw(
    request: Request,
    name: str = "",
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
    x_batch_name: str | None = Header(default=None, alias="X-Batch-Name"),
) -> Any:
    """Stream a raw zip body straight to disk (no multipart temp-file copy).

    The capture app uses this for multi-GB day zips so the home service does not
    need ~2x the zip size in temporary storage (Starlette spools a multipart
    UploadFile, then the handler copies it again). The legacy multipart
    /daily-batch route stays for older clients.
    """
    started = time.perf_counter()
    client = request.client.host if request.client else ""
    if not _require_token(x_stage_token):
        LOG.log("daily", "denied", level="warning", reason="bad token", client=client)
        return JSONResponse({"error": "bad stage token"}, status_code=401)
    target_name = _safe_batch_name(name or (x_batch_name or ""), "")
    INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    target = INCOMING_DIR / target_name
    tmp = INCOMING_DIR / f".{target_name}.{os.getpid()}.part"
    size = 0
    try:
        with tmp.open("wb") as out:
            async for chunk in request.stream():
                if not chunk:
                    continue
                out.write(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        LOG.log(
            "daily",
            "raw-failed",
            level="error",
            name=target_name,
            bytes=size,
            client=client,
            error=str(exc)[:200],
        )
        return JSONResponse({"ok": False, "error": f"save failed: {exc}"}, status_code=500)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    LOG.log(
        "daily",
        "raw-saved",
        name=target_name,
        bytes=size,
        ms=elapsed_ms,
        client=client,
        path=str(target),
    )
    return {"ok": True, "name": target_name, "bytes": size, "path": str(target)}


@app.get("/daily-batches")
def daily_batches() -> dict[str, Any]:
    INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for path in sorted(INCOMING_DIR.glob("*.zip")):
        stat = path.stat()
        items.append({
            "name": path.name,
            "bytes": stat.st_size,
            "mtime": stat.st_mtime,
        })
    return {"ok": True, "folder": str(INCOMING_DIR), "items": items}


@app.get("/api/logs")
def logs(limit: int = 200, level: str = "") -> dict[str, Any]:
    events = LOG.tail(limit=limit, min_level=level)
    return {"events": events, "count": len(events), "path": str(LOG_PATH)}


@app.post("/stage")
async def stage(
    file: UploadFile = File(...),
    mode: str = Form("wash_heal"),
    glass: int = Form(0),
    fast: int = Form(1),
    transparent: int = Form(0),
    include_mask: int = Form(0),
    part: str = Form(""),
    title: str = Form(""),
    condition: str = Form(""),
    description: str = Form(""),
    message: str = Form(""),
    hints: str = Form(""),
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
    x_pipeline_request: str | None = Header(default=None, alias="X-Pipeline-Request"),
):
    pipelog.set_req_id(x_pipeline_request)
    started = time.perf_counter()
    if not _require_token(x_stage_token):
        LOG.log("stage", "denied", level="warning", part=part or None, reason="bad token")
        return JSONResponse({"error": "bad stage token", "reqId": pipelog.get_req_id()}, status_code=401)
    hint_data: dict[str, Any] = {}
    if hints:
        try:
            parsed_hints = json.loads(hints)
            if isinstance(parsed_hints, dict):
                hint_data = parsed_hints
        except ValueError:
            hint_data = {}
    data = await file.read()
    if not data:
        LOG.log("stage", "empty", level="warning", part=part or None)
        return JSONResponse({"error": "empty image", "reqId": pipelog.get_req_id()}, status_code=422)
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        LOG.log("stage", "undecodable", level="warning", part=part or None, bytes=len(data))
        return JSONResponse({"error": "cannot decode image", "reqId": pipelog.get_req_id()}, status_code=422)
    LOG.log(
        "stage",
        "request",
        part=part or None,
        mode=mode,
        glass=bool(glass),
        transparent=bool(transparent),
        fast=bool(fast),
        message=(message or None),
        hints=len(hint_data) or None,
        file=file.filename,
        bytes=len(data),
        width=image.shape[1],
        height=image.shape[0],
    )

    limit = int(os.environ.get("PIPELINE_FAST_STAGE_DIM", "1600"))
    longest = max(image.shape[:2])
    if longest > limit:
        scale = limit / longest
        image = cv2.resize(
            image,
            (max(1, int(image.shape[1] * scale)), max(1, int(image.shape[0] * scale))),
            interpolation=cv2.INTER_AREA,
        )

    requested = mode if mode in MODES else "wash_heal"
    transparent_mode = bool(transparent) or bool(hint_data.get("transparent"))
    # Default for now: blended paper background + healing/cloning.
    # Legacy phone builds still send "wash" or "clean" as their stored default;
    # route those to the combined action unless PIPELINE_STAGE_LEGACY_MODES=1.
    if (
        not transparent_mode
        and requested in ("wash", "clean")
        and os.environ.get("PIPELINE_STAGE_LEGACY_MODES", "0") != "1"
    ):
        requested = "wash_heal"
    # A transparent item must never be cut out. Route any cut-out mode to heal
    # before the wash-as-clean default treats it as a removal request.
    if transparent_mode and requested in ("wash_heal", "wash", "clean"):
        requested = "heal"
    ai = None
    protect_boxes = None
    if AI_ENABLED and requested in ("wash_heal", "wash", "glass", "clean"):
        try:
            from judge import decide_stage

            # The operator's retake instruction ("remove the wire top-left") is
            # context for the vision check, not just a log note.
            ai = decide_stage(
                image,
                part=part,
                title=title,
                condition=condition,
                description=" ".join(part for part in (description, message) if part).strip(),
                profile=AI_PROFILE,
            )
        except Exception as exc:  # noqa: BLE001 - never block staging on the LLM
            ai = {"status": "error", "remove": True, "keep_regions": [], "reason": str(exc)[:200]}
        if ai.get("status") == "ok":
            protect_boxes = ai.get("keep_regions") or None
            # Vetoing the wash is opt-in; by default only keep_regions applies.
            if not ai.get("remove", True) and AI_VETO:
                requested = "light"
        print(
            f"[stage-service] ai={ai.get('status')} remove={ai.get('remove')} "
            f"regions={len(ai.get('keep_regions') or [])} reason={str(ai.get('reason') or '')[:60]}",
            flush=True,
        )
        LOG.log(
            "stage",
            "ai",
            level="warning" if ai.get("status") != "ok" else "info",
            part=part or None,
            status=ai.get("status"),
            remove=ai.get("remove"),
            keep_regions=len(ai.get("keep_regions") or []),
            reason=str(ai.get("reason") or "")[:200],
        )
    # Explicit keep boxes in brush hints are protected just like AI regions.
    keep_hints = hint_data.get("keepRegions") or hint_data.get("keep")
    if isinstance(keep_hints, list):
        boxes = [box for box in keep_hints if isinstance(box, list) and len(box) == 4]
        if boxes:
            protect_boxes = (protect_boxes or []) + boxes

    # Optional rollback: treat wash as flat-white clean. Off by default now that
    # the default is the combined blended-background + heal/clone mode.
    # A transparent item rerouted to heal must never be cut out.
    if (
        requested == "wash"
        and not transparent_mode
        and os.environ.get("PIPELINE_STAGE_WASH_AS_CLEAN", "0") == "1"
    ):
        requested = "clean"

    item_meta = {
        "part": part or "",
        "title": title or "",
        "condition": condition or "",
        "description": description or "",
        "message": message or "",
    }
    try:
        import cleanup as _cleanup

        _cleanup.SOFT_ALPHA = None
    except Exception:  # noqa: BLE001 - optional diagnostic state
        pass
    try:
        result = _run_stage(
            image,
            requested,
            bool(glass),
            bool(fast),
            protect_boxes=protect_boxes,
            transparent=transparent_mode,
            hints=hint_data or None,
            item_meta=item_meta,
        )
    except Exception as exc:  # noqa: BLE001 - report cause to caller
        LOG.log(
            "stage",
            "failed",
            level="error",
            part=part or None,
            mode=requested,
            error=str(exc)[:300],
            tb=traceback.format_exc(),
            ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return JSONResponse({"error": f"stage failed: {exc}", "reqId": pipelog.get_req_id()}, status_code=500)

    cleaned = result["cleaned"]
    ok, encoded = cv2.imencode(".png", cleaned)
    if not ok:
        return JSONResponse({"error": "could not encode result"}, status_code=500)
    if requested == "glass":
        mode_name = "glass"
    elif requested in ("wash_heal", "wash", "clean", "heal"):
        mode_name = requested
    else:
        mode_name = "light"
    # Report the mode that actually ran (clean/wash/heal can fall back to the
    # lightness pass); keep the requested mode separately for traceability.
    _actual = str((result.get("lasso_info") or {}).get("mode") or "").strip()
    actual_mode = {
        "lightness": "light",
        "wash": "wash",
        "wash_heal": "wash_heal",
        "clean": "clean",
        "heal": "heal",
        "glass": "glass",
        "stage": "stage",
    }.get(_actual, mode_name)
    mode_name = actual_mode
    metrics = result.get("metrics", {})
    trace = {
        "at": datetime.now(timezone.utc).isoformat(),
        "file": file.filename,
        "part": part,
        "requested_mode": mode,
        "final_mode": mode_name,
        "transparent": transparent_mode,
        "message": message,
        "hints": hint_data,
        "ai": ai,
        "params": result.get("params", {}),
        "metrics": {
            key: metrics.get(key)
            for key in (
                "changed_fraction",
                "object_mask_coverage",
                "wash_guard_rescued_fraction",
                "wash_protected_regions",
                "wash_protected_pixels",
                "lightness_before_mean",
                "lightness_after_mean",
            )
        },
    }
    try:
        TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with TRACE_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(trace) + "\n")
    except Exception:  # noqa: BLE001 - tracing must never break staging
        pass
    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    fallback = str((result.get("params") or {}).get("wash_skip_reason") or (result.get("params") or {}).get("wash_error") or "")
    LOG.log(
        "stage",
        "done",
        part=part or None,
        requested=mode,
        mode=mode_name,
        fallback=fallback or None,
        ms=elapsed_ms,
        bytes=len(encoded.tobytes()),
    )
    payload = {
        "mode": mode_name,
        "mask_source": result.get("mask_source", ""),
        "metrics": metrics,
        "params": result.get("params", {}),
        "rule": result.get("rule", {}),
        "ai": ai,
        "transparent": transparent_mode,
        "message": message,
        "hints": hint_data,
        "trace": trace,
        "ms": elapsed_ms,
        "reqId": pipelog.get_req_id(),
        "image": base64.b64encode(encoded.tobytes()).decode("ascii"),
    }
    if include_mask:
        try:
            import cleanup

            soft = getattr(cleanup, "SOFT_ALPHA", None)
            if soft is not None:
                ok_mask, enc_mask = cv2.imencode(".png", soft)
                if ok_mask:
                    payload["mask"] = base64.b64encode(enc_mask.tobytes()).decode("ascii")
        except Exception:  # noqa: BLE001 - optional diagnostic field
            pass
    return payload


def main(argv: list[str] | None = None) -> int:
    global TOKEN, AI_ENABLED
    ap = argparse.ArgumentParser(description="HTTP background-removal stage service")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8789)
    ap.add_argument("--token", default=os.environ.get("STAGE_TOKEN", ""))
    ap.add_argument("--no-ai", action="store_true", help="disable the vision keep/wash check")
    args = ap.parse_args(argv)
    TOKEN = args.token.strip()
    if args.no_ai:
        AI_ENABLED = False
    import uvicorn

    print(
        f"[stage-service] http://{args.host}:{args.port}/  token={'set' if TOKEN else 'NONE'} "
        f"ai={'on (' + AI_PROFILE + ')' if AI_ENABLED else 'off'}"
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
