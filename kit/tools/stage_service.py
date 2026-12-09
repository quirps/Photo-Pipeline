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
       form mode=wash|light|glass|clean, glass=0|1, fast=0|1)
     header X-Stage-Token: <token> (required when --token is set)
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
KIT = HERE.parents[1]
SERVER = KIT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from fastapi import FastAPI, File, Form, Header, UploadFile  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

VERSION = "0.2.0"
TOKEN = ""
MODES = ("wash", "light", "glass", "clean")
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
) -> dict[str, Any]:
    from stage import clean_stage, glass_stage, lightness_stage, stage_image, wash_stage

    requested = mode if mode in MODES else "wash"
    if requested == "wash":
        return wash_stage(image, glass=glass, protect_boxes=protect_boxes)
    if requested == "glass":
        return glass_stage(image)
    if requested == "clean":
        return clean_stage(image)
    if requested == "light":
        return lightness_stage(image)
    return stage_image(image, fast=fast)


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "version": VERSION,
        "modes": list(MODES),
        "ai": {"enabled": AI_ENABLED, "profile": AI_PROFILE},
    }


@app.post("/stage")
async def stage(
    file: UploadFile = File(...),
    mode: str = Form("wash"),
    glass: int = Form(0),
    fast: int = Form(1),
    part: str = Form(""),
    title: str = Form(""),
    condition: str = Form(""),
    description: str = Form(""),
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
):
    if not _require_token(x_stage_token):
        return JSONResponse({"error": "bad stage token"}, status_code=401)
    data = await file.read()
    if not data:
        return JSONResponse({"error": "empty image"}, status_code=422)
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return JSONResponse({"error": "cannot decode image"}, status_code=422)

    limit = int(os.environ.get("PIPELINE_FAST_STAGE_DIM", "1600"))
    longest = max(image.shape[:2])
    if longest > limit:
        scale = limit / longest
        image = cv2.resize(
            image,
            (max(1, int(image.shape[1] * scale)), max(1, int(image.shape[0] * scale))),
            interpolation=cv2.INTER_AREA,
        )

    requested = mode if mode in MODES else "wash"
    ai = None
    protect_boxes = None
    if AI_ENABLED and requested in ("wash", "glass", "clean"):
        try:
            from judge import decide_stage

            ai = decide_stage(
                image,
                part=part,
                title=title,
                condition=condition,
                description=description,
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

    # The capture app may still send "wash" (keeps the paper) on older builds.
    # This deployment wants real removal, so treat wash as clean by default.
    if requested == "wash" and os.environ.get("PIPELINE_STAGE_WASH_AS_CLEAN", "1") != "0":
        requested = "clean"

    try:
        result = _run_stage(
            image, requested, bool(glass), bool(fast), protect_boxes=protect_boxes
        )
    except Exception as exc:  # noqa: BLE001 - report cause to caller
        return JSONResponse({"error": f"stage failed: {exc}"}, status_code=500)

    cleaned = result["cleaned"]
    ok, encoded = cv2.imencode(".png", cleaned)
    if not ok:
        return JSONResponse({"error": "could not encode result"}, status_code=500)
    if requested == "glass":
        mode_name = "glass"
    elif requested in ("wash", "clean"):
        mode_name = requested
    else:
        mode_name = "light"
    metrics = result.get("metrics", {})
    trace = {
        "at": datetime.now(timezone.utc).isoformat(),
        "file": file.filename,
        "part": part,
        "requested_mode": mode,
        "final_mode": mode_name,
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
    return {
        "mode": mode_name,
        "mask_source": result.get("mask_source", ""),
        "metrics": metrics,
        "params": result.get("params", {}),
        "rule": result.get("rule", {}),
        "ai": ai,
        "trace": trace,
        "image": base64.b64encode(encoded.tobytes()).decode("ascii"),
    }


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
