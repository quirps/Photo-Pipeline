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
import os
import sys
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

VERSION = "0.1.0"
TOKEN = ""
MODES = ("wash", "light", "glass", "clean")

app = FastAPI(title="Photo Pipeline Stage Service", version=VERSION)


def _require_token(header_token: str | None) -> bool:
    if not TOKEN:
        return True
    return (header_token or "").strip() == TOKEN


def _run_stage(image: np.ndarray, mode: str, glass: bool, fast: bool) -> dict[str, Any]:
    from stage import clean_stage, glass_stage, lightness_stage, stage_image, wash_stage

    requested = mode if mode in MODES else "wash"
    if requested == "wash":
        return wash_stage(image, glass=glass)
    if requested == "glass":
        return glass_stage(image)
    if requested == "clean":
        return clean_stage(image)
    if requested == "light":
        return lightness_stage(image)
    return stage_image(image, fast=fast)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "version": VERSION, "modes": list(MODES)}


@app.post("/stage")
async def stage(
    file: UploadFile = File(...),
    mode: str = Form("wash"),
    glass: int = Form(0),
    fast: int = Form(1),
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

    try:
        result = _run_stage(image, mode, bool(glass), bool(fast))
    except Exception as exc:  # noqa: BLE001 - report cause to caller
        return JSONResponse({"error": f"stage failed: {exc}"}, status_code=500)

    cleaned = result["cleaned"]
    ok, encoded = cv2.imencode(".png", cleaned)
    if not ok:
        return JSONResponse({"error": "could not encode result"}, status_code=500)
    mode_name = "glass" if glass else (mode if mode in ("wash", "clean") else "light")
    return {
        "mode": mode_name,
        "mask_source": result.get("mask_source", ""),
        "metrics": result.get("metrics", {}),
        "rule": result.get("rule", {}),
        "image": base64.b64encode(encoded.tobytes()).decode("ascii"),
    }


def main(argv: list[str] | None = None) -> int:
    global TOKEN
    ap = argparse.ArgumentParser(description="HTTP background-removal stage service")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8789)
    ap.add_argument("--token", default=os.environ.get("STAGE_TOKEN", ""))
    args = ap.parse_args(argv)
    TOKEN = args.token.strip()
    import uvicorn

    print(f"[stage-service] http://{args.host}:{args.port}/  token={'set' if TOKEN else 'NONE'}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
