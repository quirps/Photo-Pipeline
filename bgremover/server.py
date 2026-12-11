"""FastAPI surface for the standalone batch background remover."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, engine
from .batch import BatchOptions, job_id as new_job_id
from .jobs import JobError, JobManager, NotFound

WEB_DIR = Path(os.environ.get("BGREMOVER_WEB_DIR", Path(__file__).parent / "web"))
MANAGER = JobManager()
PICK_LOCK = threading.Lock()

BACKENDS = ("auto", "rembg", "grabcut")
FORMATS = ("png", "jpg", "same")
ORDERS = ("natural", "name", "mtime")
LAYOUTS = ("flat", "mirror")


class JobRequest(BaseModel):
    input: str
    out: str | None = None
    masks: str | None = None
    backend: str = "auto"
    format: str = "png"
    order: str = "natural"
    layout: str = "flat"
    limit: int = 0
    dilate: int = 4
    feather: float = 1.5
    overwrite: bool = True


class EditRequest(BaseModel):
    strokes: list[dict[str, Any]] = Field(default_factory=list)
    regions: list[dict[str, Any]] = Field(default_factory=list)


class AcceptRequest(BaseModel):
    accepted: bool = True


class PickRequest(BaseModel):
    initial: str | None = None
    title: str | None = None


def _resolve(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _validate(request: JobRequest) -> BatchOptions:
    if request.backend not in BACKENDS:
        raise JobError(f"unknown backend: {request.backend}")
    if request.format not in FORMATS:
        raise JobError(f"unknown format: {request.format}")
    if request.order not in ORDERS:
        raise JobError(f"unknown order: {request.order}")
    if request.layout not in LAYOUTS:
        raise JobError(f"unknown layout: {request.layout}")

    input_dir = _resolve(request.input)
    if not input_dir.is_dir():
        raise JobError(f"input folder not found: {input_dir}")
    out_dir = _resolve(request.out) if request.out else input_dir.parent / f"{input_dir.name}-removed"
    if out_dir == input_dir:
        raise JobError("output folder must differ from the input folder")
    masks_dir = _resolve(request.masks) if request.masks else None
    if masks_dir is not None and not masks_dir.is_dir():
        raise JobError(f"mask folder not found: {masks_dir}")

    return BatchOptions(
        input_dir=input_dir,
        out_dir=out_dir,
        masks_dir=masks_dir,
        backend=request.backend,
        fmt=request.format,
        order=request.order,
        layout=request.layout,
        limit=max(0, request.limit),
        dilate=request.dilate,
        feather=request.feather,
        overwrite=request.overwrite,
        job_id=new_job_id(),
    )


def create_app() -> FastAPI:
    app = FastAPI(title="Batch Background Remover", version=__version__)

    @app.exception_handler(engine.EngineError)
    @app.exception_handler(JobError)
    async def value_error_handler(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(NotFound)
    async def not_found_handler(_request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "not found"}, status_code=404)

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": __version__}

    @app.get("/api/info")
    def info() -> dict[str, Any]:
        try:
            from cleanup import REMBG_MODEL as rembg_model
        except Exception:  # noqa: BLE001 - info must never fail
            rembg_model = ""
        return {
            "version": __version__,
            "backends": list(BACKENDS),
            "formats": list(FORMATS),
            "orders": list(ORDERS),
            "layouts": list(LAYOUTS),
            "image_exts": sorted(engine.IMAGE_EXTS),
            "rembg": bool(importlib.util.find_spec("rembg")),
            "model": rembg_model,
            "cwd": os.getcwd(),
            "defaults": {
                "backend": "auto" if importlib.util.find_spec("rembg") else "grabcut",
                "format": "png",
                "order": "natural",
                "layout": "flat",
            },
        }

    @app.get("/api/jobs")
    def list_jobs() -> dict[str, Any]:
        return {"jobs": MANAGER.list()}

    @app.post("/api/jobs", status_code=201)
    def create_job(request: JobRequest) -> dict[str, Any]:
        options = _validate(request)
        job = MANAGER.create(options)
        return job.snapshot()

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        return MANAGER.get(job_id).snapshot()

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        return MANAGER.cancel(job_id)

    @app.get("/api/jobs/{job_id}/items")
    def list_items(job_id: str) -> dict[str, Any]:
        return {"items": MANAGER.items(job_id)}

    @app.get("/api/jobs/{job_id}/items/{item_id}")
    def get_item(job_id: str, item_id: str) -> dict[str, Any]:
        return MANAGER.item(job_id, item_id)

    @app.post("/api/jobs/{job_id}/items/{item_id}/edit")
    def edit_item(job_id: str, item_id: str, request: EditRequest) -> dict[str, Any]:
        edits = {"strokes": request.strokes, "regions": request.regions}
        return MANAGER.edit(job_id, item_id, edits)

    @app.post("/api/jobs/{job_id}/items/{item_id}/reset")
    def reset_item(job_id: str, item_id: str) -> dict[str, Any]:
        return MANAGER.reset(job_id, item_id)

    @app.post("/api/jobs/{job_id}/items/{item_id}/accept")
    def accept_item(job_id: str, item_id: str, request: AcceptRequest) -> dict[str, Any]:
        return MANAGER.accept(job_id, item_id, request.accepted)

    @app.post("/api/pick-folder")
    def pick_folder(request: PickRequest) -> dict[str, Any]:
        script = Path(__file__).parent / "pick_folder.py"
        if not script.is_file():
            raise JobError("the folder picker is unavailable")
        if not PICK_LOCK.acquire(blocking=False):
            raise JobError("a folder dialog is already open")
        try:
            args = [sys.executable, str(script)]
            if request.initial:
                args += ["--initial", request.initial]
            if request.title:
                args += ["--title", request.title]
            try:
                done = subprocess.run(args, capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired as exc:
                raise JobError("the folder dialog timed out") from exc
            lines = (done.stdout or "").strip().splitlines()
            payload: dict[str, Any] = {}
            if lines:
                try:
                    payload = json.loads(lines[-1])
                except json.JSONDecodeError:
                    payload = {}
            if not payload:
                detail = (done.stderr or done.stdout or "folder picker failed").strip()
                raise JobError(detail.splitlines()[-1] if detail else "folder picker failed")
            if not payload.get("ok"):
                raise JobError(payload.get("error") or "folder picker failed")
            return {"ok": True, "path": payload.get("path") or ""}
        finally:
            PICK_LOCK.release()

    @app.get("/api/jobs/{job_id}/items/{item_id}/artifact/{name}")
    def get_artifact(job_id: str, item_id: str, name: str) -> Response:
        path = MANAGER.artifact(job_id, item_id, name)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/jobs/{job_id}/manifest")
    def get_manifest(job_id: str, format: str = "csv") -> Response:
        job = MANAGER.get(job_id)
        state_root = Path(job.state_root)
        if format == "json":
            path = state_root / "manifest.json"
            if not path.is_file():
                raise NotFound("manifest")
            return FileResponse(path, media_type="application/json", filename=f"{job_id}-manifest.json")
        csv_path = Path(job.out) / "bgremover-manifest.csv"
        if csv_path.is_file():
            return FileResponse(csv_path, media_type="text/csv", filename="bgremover-manifest.csv")
        path = state_root / "manifest.json"
        if not path.is_file():
            raise NotFound("manifest")
        return PlainTextResponse(path.read_text(encoding="utf-8"))

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request, since: int = 0) -> StreamingResponse:
        MANAGER.get(job_id)

        async def stream():
            index = max(0, since)
            while True:
                events, count, state = MANAGER.events_since(job_id, index)
                index = count
                for event in events:
                    yield f"data: {json.dumps(event, default=str)}\n\n"
                if state in ("done", "error", "cancelled"):
                    final = MANAGER.get(job_id).snapshot()
                    yield f"event: final\ndata: {json.dumps(final, default=str)}\n\n"
                    break
                if await request.is_disconnected():
                    break
                await asyncio.sleep(0.5)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    if WEB_DIR.is_dir():
        # Never let a browser hold a stale app.js / app.css: a cached script is
        # the usual reason the Wipe slider "does nothing". Always revalidate.
        @app.middleware("http")
        async def _no_cache_web(request: Request, call_next):
            response = await call_next(request)
            path = request.url.path
            if path == "/" or path.startswith("/assets/"):
                response.headers["Cache-Control"] = "no-store"
            return response

        app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

        @app.get("/favicon.ico")
        def favicon() -> Response:
            icon = WEB_DIR / "favicon.svg"
            if icon.is_file():
                return FileResponse(icon)
            return Response(status_code=204)

    return app


app = create_app()
