import csv
import hashlib
import io
import json
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import traceback
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import base64

from fastapi import Body, FastAPI, File, Form, Header, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import pipelog
import checkpoints
import batch
from batch import BatchStore, StageQueue, atomic_json, new_stage_id, normalize_barcode
from blur import assess, sharpness
from focus import assess as assess_focus
from judge import JudgeError, analyze_condition_text, config_summary, judge_item
from evals import evaluate_frame, summarise as summarise_evals
from learning import LearningStore
from curation import CurationStore
from partmeta import PartMetaQueue
from sessions import SessionStore
from iteminfo import ItemInfoStore, safe_part
from part_images import PartImageStore
from batch_stage import BatchStageStore

import daily_batch

BASE = Path(__file__).resolve().parent
STORAGE = Path(os.environ.get("PIPELINE_STORAGE", BASE / "storage")).resolve()
CLEANUP_ROOT = Path(os.environ.get("PIPELINE_CLEANUP_ROOT", BASE.parent / "cleanup")).resolve()
DATA_ROOT = Path(os.environ.get("PIPELINE_DATA_ROOT", STORAGE.parent / "data")).resolve()
DAILY_ROOT = Path(os.environ.get("PIPELINE_DAILY_ROOT", STORAGE.parent / "daily")).resolve()
checkpoints.configure(DATA_ROOT / "checkpoints.jsonl")
THRESHOLD = float(os.environ.get("PIPELINE_BLUR_THRESHOLD", "100"))
SIMILAR_DISTANCE = max(0, int(os.environ.get("PIPELINE_SIMILAR_DISTANCE", "20")))
MIN_PHOTOS = max(1, int(os.environ.get("PIPELINE_MIN_PHOTOS", "5")))
MAX_PHOTOS = max(MIN_PHOTOS, int(os.environ.get("PIPELINE_MAX_PHOTOS", "7")))
# Automatic background push/repair. Append-only: it fills missing photos and
# creates missing cards but never clears an existing card. (Destructive pushes
# only happen on ``pending``, which is reserved for parts not on the page.)
STAGE_AUTOSYNC = os.environ.get("PIPELINE_STAGE_AUTOSYNC", "0") == "1"


def _repair_only_target() -> str:
    """Optional single-barcode repair target (data/repair_only.txt).

    When set, ONLY this part is offered to the background repair; every other
    part is left completely untouched. Lets an operator repair one item without
    the auto-sync editing anything else.
    """
    try:
        path = DATA_ROOT / "repair_only.txt"
        if path.is_file():
            return path.read_text(encoding="utf-8").strip().upper()
    except OSError:
        pass
    return ""
STAGE_WORKERS = max(1, int(os.environ.get("PIPELINE_STAGE_WORKERS", "1")))
TOKEN = os.environ.get("PIPELINE_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", "8787"))
STATION_ORIGIN = os.environ.get("PIPELINE_STATION_ORIGIN", "https://np.swedemom.com").rstrip("/")
STATION_COOKIE = os.environ.get("PIPELINE_STATION_COOKIE", "").strip()
PART_META_ENABLED = os.environ.get("PIPELINE_PART_META", "1") != "0"
STATION_COOKIE_FILE = Path(
    os.environ.get("PIPELINE_STATION_COOKIE_FILE")
    or (Path(os.environ.get("CRATE_FIT_DATA_DIR") or (Path.home() / ".crate_fit")) / "headless-auth-cookies.json")
).resolve()
PART_META_ROOT = DATA_ROOT / "part_meta"
SESSIONS_ROOT = DATA_ROOT / "sessions"
CERT_DIR = Path(os.environ.get("PIPELINE_CERT_DIR", DATA_ROOT / "certs")).resolve()
MAX_SESSIONS = max(1, int(os.environ.get("PIPELINE_MAX_SESSIONS", "100")))
STORAGE.mkdir(parents=True, exist_ok=True)
CLEANUP_ROOT.mkdir(parents=True, exist_ok=True)
DATA_ROOT.mkdir(parents=True, exist_ok=True)
PART_META_ROOT.mkdir(parents=True, exist_ok=True)
SESSIONS_ROOT.mkdir(parents=True, exist_ok=True)

# Unified structured log (server + client events) and admin override gate.
LOG = pipelog.PipelineLog(Path(os.environ.get("PIPELINE_LOG", DATA_ROOT / "pipeline.log")))
ADMIN_TOKEN = os.environ.get("PIPELINE_ADMIN_TOKEN", "").strip()
UPLOAD_IDS_PATH = DATA_ROOT / "upload_ids.json"
UPLOAD_IDS_LOCK = threading.Lock()
UPLOAD_ID_TTL = float(os.environ.get("PIPELINE_UPLOAD_ID_TTL", "604800"))
UPLOAD_ID_MAX = max(50, int(os.environ.get("PIPELINE_UPLOAD_ID_MAX", "3000")))


def _load_upload_ids() -> dict[str, Any]:
    try:
        raw = json.loads(UPLOAD_IDS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(key): value for key, value in raw.items() if isinstance(value, dict)}


UPLOAD_IDS: dict[str, Any] = _load_upload_ids()


def _upload_id_get(upload_id: str) -> dict[str, Any] | None:
    if not upload_id:
        return None
    now_ts = time.time()
    with UPLOAD_IDS_LOCK:
        record = UPLOAD_IDS.get(upload_id)
        if not isinstance(record, dict):
            return None
        at = float(record.get("epoch") or 0)
        if UPLOAD_ID_TTL > 0 and now_ts - at > UPLOAD_ID_TTL:
            UPLOAD_IDS.pop(upload_id, None)
            return None
        return dict(record)


def _upload_id_put(upload_id: str, record: dict[str, Any]) -> None:
    if not upload_id:
        return
    with UPLOAD_IDS_LOCK:
        UPLOAD_IDS[upload_id] = {**record, "epoch": time.time(), "at": pipelog.now_iso()}
        if len(UPLOAD_IDS) > UPLOAD_ID_MAX:
            ordered = sorted(UPLOAD_IDS.items(), key=lambda item: float(item[1].get("epoch") or 0))
            for key, _ in ordered[: len(UPLOAD_IDS) - UPLOAD_ID_MAX]:
                UPLOAD_IDS.pop(key, None)
        snapshot = dict(UPLOAD_IDS)
    try:
        atomic_json(UPLOAD_IDS_PATH, snapshot)
    except OSError:
        pass


def _admin_ok(x_requested_with: str | None, x_admin_token: str | None) -> bool:
    if ADMIN_TOKEN:
        return (x_admin_token or "").strip() == ADMIN_TOKEN
    return (x_requested_with or "").strip() == "photopipeline"


app = FastAPI(title="Photo Pipeline", version="0.3.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request, call_next):
    """Correlate every request and never leak an unhandled exception."""
    rid = pipelog.set_req_id(request.headers.get("x-pipeline-request") or uuid.uuid4().hex[:12])
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:  # noqa: BLE001 - a crash must become a logged 500, not a hang
        LOG.log(
            "http",
            "unhandled",
            level="error",
            method=request.method,
            path=request.url.path,
            tb=traceback.format_exc(),
        )
        return JSONResponse({"error": "internal error", "reqId": rid}, status_code=500)
    path = request.url.path
    if path != "/health" and not path.startswith("/api/events"):
        level = "error" if response.status_code >= 500 else "warning" if response.status_code >= 400 else "info"
        if level == "info" and path.startswith(("/photos/", "/cleanup/", "/api/sessions/")):
            level = "debug"
        LOG.log(
            "http",
            "request",
            level=level,
            method=request.method,
            path=path,
            status=response.status_code,
            ms=round((time.perf_counter() - started) * 1000, 1),
        )
    response.headers["X-Request-ID"] = rid
    return response


STORE = BatchStore(DATA_ROOT)
LEARNING = LearningStore(DATA_ROOT / "learning")
QUEUE = StageQueue(STORE, CLEANUP_ROOT, workers=STAGE_WORKERS)
QUEUE.learning = LEARNING
META_QUEUE = PartMetaQueue(
    STORE,
    PART_META_ROOT,
    STATION_ORIGIN,
    STATION_COOKIE_FILE,
    STATION_COOKIE,
) if PART_META_ENABLED else None
SESSIONS = SessionStore(SESSIONS_ROOT, max_sessions=MAX_SESSIONS)
ITEM_INFO = ItemInfoStore(DATA_ROOT / "item_meta")
PART_IMAGES = PartImageStore(DATA_ROOT / "part_images")
QUEUE.item_info = ITEM_INFO
BATCH_STAGE = BatchStageStore(DATA_ROOT / "batch_stage.json")
BATCH_EXPORT_ROOT = DATA_ROOT / "batch_exports"
BATCH_RESULT_ROOT = DATA_ROOT / "batch-results"
CURATION = CurationStore(DATA_ROOT / "curation.json")
CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}
CACHE_PATH = DATA_ROOT / "photos_cache.json"
CACHE_VERSION = 2
CACHE_LOCK = threading.Lock()
CONDITION_CACHE: dict[str, dict[str, Any]] = {}
CONDITION_LOCK = threading.Lock()


@app.on_event("startup")
def warm_focus_model() -> None:
    try:
        import numpy as np

        from cleanup import build_object_mask

        build_object_mask(np.zeros((64, 64, 3), np.uint8), backend="none")
    except Exception:
        pass
    try:
        QUEUE.resume()
    except Exception:
        pass
    try:
        SESSIONS.start_watcher()
    except Exception:
        pass
    try:
        # Keep one training snapshot folder in sync with every upload/stage from
        # the main server (no phone/relay dependency). Pure I/O, best effort.
        import training_capture

        training_capture.start_watcher(DATA_ROOT / "items.json")
    except Exception:
        pass
    try:
        # Daily USB import: copy new camera-card images into one folder/day and
        # zip them at the end of the work day (see daily_batch.py).
        daily_batch.start_watcher(DAILY_ROOT)
    except Exception:
        pass
    try:
        # Import reverts that happened before the learning schema existed.
        LEARNING.backfill_reverts(STORE)
    except Exception:
        pass
SIM_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
SIM_ROOTS = (
    BASE.parent / "fixtures" / "simulate",
    BASE.parent / "demo" / "storage",
    BASE.parent / "fixtures" / "synthetic",
)
SIM_LABELS = {
    "plug-sharp": "Plug, in focus",
    "plug-soft": "Plug, soft (retake)",
    "scene": "Synthetic scene (check)",
}
CLEANUP_ID = re.compile(r"^[A-Za-z0-9._-]+$")
CLEANUP_ARTIFACTS = {
    "original.png",
    "cleaned.png",
    "diff.png",
    "masks.png",
    "outline.png",
    "lasso_diff.png",
    "original-preview.jpg",
    "cleaned-preview.jpg",
    "diff-preview.jpg",
    "masks-preview.jpg",
}


def local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def _load_cache() -> dict[str, tuple[int, int, dict[str, Any]]]:
    try:
        raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict) or raw.get("version") != CACHE_VERSION:
        return {}
    loaded: dict[str, tuple[int, int, dict[str, Any]]] = {}
    for name, entry in (raw.get("items") or {}).items():
        try:
            loaded[name] = (int(entry["mtime"]), int(entry["size"]), entry["record"])
        except (KeyError, TypeError, ValueError):
            continue
    return loaded


def _save_cache() -> None:
    with CACHE_LOCK:
        payload = {
            "version": CACHE_VERSION,
            "items": {
                name: {"mtime": mtime, "size": size, "record": payload}
                for name, (mtime, size, payload) in CACHE.items()
            },
        }
        temp = CACHE_PATH.with_name(
            f"{CACHE_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            temp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temp, CACHE_PATH)
        except OSError:
            temp.unlink(missing_ok=True)


CACHE.update(_load_cache())


def record(path: Path) -> dict[str, Any]:
    stat = path.stat()
    cached = CACHE.get(path.name)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    score = sharpness(path)
    focus = assess_focus(path)
    payload = {
        "name": path.name,
        "url": f"/photos/{path.name}",
        "sharpness": round(score, 2),
        "verdict": focus["verdict"],
        "focus": focus,
        "size": stat.st_size,
        "received": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
    }
    with CACHE_LOCK:
        CACHE[path.name] = (stat.st_mtime_ns, stat.st_size, payload)
    _save_cache()
    return payload


def record_or_unreadable(path: Path) -> dict[str, Any]:
    try:
        return record(path)
    except ValueError as exc:
        stat = path.stat()
        return {
            "name": path.name,
            "url": f"/photos/{path.name}",
            "sharpness": None,
            "verdict": "unreadable",
            "focus": None,
            "size": stat.st_size,
            "received": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
            "error": str(exc),
        }


def _sim_label(path: Path) -> str:
    return SIM_LABELS.get(
        path.stem.lower(),
        path.stem.replace("-", " ").replace("_", " ").strip().title() or path.name,
    )


def _ensure_synthetic_source() -> Path:
    path = DATA_ROOT / "simulate" / "scene.jpg"
    if path.is_file():
        return path
    import cv2
    import numpy as np

    height, width = 800, 1200
    rng = np.random.default_rng(7)
    x = np.linspace(0, 1, width, dtype=np.float32)[None, :]
    y = np.linspace(0, 1, height, dtype=np.float32)[:, None]
    base = np.stack([210 + 20 * x + 10 * y, 208 + 16 * y, 205 + 12 * x], axis=2)
    image = np.clip(base + rng.normal(0, 3, (height, width, 3)), 0, 255).astype(np.uint8)
    cv2.rectangle(image, (440, 240), (760, 570), (44, 72, 150), -1)
    cv2.rectangle(image, (470, 270), (730, 540), (60, 96, 190), -1)
    cv2.circle(image, (600, 400), 62, (70, 120, 230), -1)
    cv2.line(image, (490, 300), (710, 500), (24, 40, 90), 8)
    for sx, sy in ((150, 120), (1020, 160), (260, 640), (980, 660), (120, 420)):
        cv2.circle(image, (sx, sy), 3, (30, 30, 30), -1)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 92]):
        raise OSError("could not write the synthetic simulate source")
    return path


def simulate_catalog() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for root in SIM_ROOTS:
        try:
            files = [
                path
                for path in root.iterdir()
                if path.is_file()
                and path.suffix.lower() in SIM_EXTENSIONS
                and "-mask" not in path.stem.lower()
            ]
        except OSError:
            continue
        files.sort(key=lambda path: (0 if "sharp" in path.stem else 1 if "soft" in path.stem else 2, path.name))
        for path in files[:12]:
            try:
                size = path.stat().st_size
            except OSError:
                continue
            entries.append(
                {
                    "id": path.as_posix(),
                    "name": path.name,
                    "label": _sim_label(path),
                    "path": path,
                    "kb": round(size / 1024),
                }
            )
        if entries:
            break
    if not entries:
        path = _ensure_synthetic_source()
        entries.append(
            {
                "id": path.as_posix(),
                "name": path.name,
                "label": _sim_label(path),
                "path": path,
                "kb": round(path.stat().st_size / 1024),
            }
        )
    return entries


def ensure_part_meta(barcode: str, force: bool = False) -> None:
    if not PART_META_ENABLED or META_QUEUE is None:
        return
    item = STORE.get(barcode)
    if item is None:
        return
    state = str(item.get("metaState") or "")
    if state == "pending":
        return
    if not force and state in ("ok", "missing"):
        return
    if not force and state in ("auth", "error"):
        try:
            age = time.time() - datetime.fromisoformat(str(item.get("metaFetchedAt"))).timestamp()
        except (TypeError, ValueError):
            age = 10**9
        if age < 30:
            return
    STORE.set_part_meta(barcode, metaState="pending", metaError="")
    META_QUEUE.submit(barcode)


def _write_prestaged(
    cleaned_path: Path,
    original_path: Path,
    item_key: str,
    frame: dict[str, Any],
    stage_id: str,
    stage_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record an image cleaned on another machine.

    The cleaned upload becomes the staged artifact; the raw original is kept as
    the frame photo so the extension can fall back to it ("no background
    removal"). Running rembg here is skipped entirely. ``stage_info`` (from the
    home stage service) records what it actually did: mode, AI decision, params.
    """
    import cv2

    from batch import atomic_json, now, write_stage_artifacts

    cleaned = cv2.imread(str(cleaned_path), cv2.IMREAD_COLOR)
    if cleaned is None:
        raise ValueError("cannot decode cleaned image")
    original = cv2.imread(str(original_path), cv2.IMREAD_COLOR)
    if original is None:
        original = cleaned
    item_dir = CLEANUP_ROOT / stage_id
    item_dir.mkdir(parents=True, exist_ok=True)
    write_stage_artifacts(item_dir, {"original": original, "cleaned": cleaned}, fast=True)
    height, width = cleaned.shape[:2]
    metrics = {
        "width": width,
        "height": height,
        "dimensions_match": True,
        "object_mask_coverage": 1.0,
        "defect_mask_coverage": 0.0,
        "object_delta_mean": 0.0,
        "object_delta_max": 0,
        "defect_pixels": 0,
        "defect_delta_mean": 0.0,
        "changed_fraction": 0.0,
        "seam_delta": 0.0,
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "none",
    }
    info = stage_info or {}
    mode = str(info.get("mode") or "relay")
    mask_source = str(info.get("mask_source") or "relay")
    params = info.get("params") or {}
    ai = info.get("ai")
    home_metrics = info.get("metrics") or {}
    for key, value in home_metrics.items():
        if value is not None:
            metrics[key] = value
    metrics["width"] = width
    metrics["height"] = height
    default_rule = {
        "ok": True,
        "verdict": "pass",
        "checks": [
            {"name": "relay", "ok": True, "detail": "Staged on the home PC and relayed."}
        ],
    }
    rule = info.get("rule")
    if not isinstance(rule, dict) or not rule.get("verdict"):
        rule = default_rule
    hard = {"fail": False, "violations": []}
    data = {
        "id": stage_id,
        "stem": original_path.stem,
        "input": str(original_path),
        "created": now(),
        "mask_source": mask_source,
        "mode": mode,
        "barcode": item_key,
        "part_number": item_key,
        "frame_id": frame.get("frameId"),
        "stage_info": info,
        "params": params,
        "ai": ai,
        "metrics": metrics,
        "rule": rule,
        "hard_gate": hard,
        "artifacts": ["cleaned.png", "original-preview.jpg", "cleaned-preview.jpg"],
        "fast": True,
        "timings": {},
    }
    atomic_json(item_dir / "result.json", data)
    atomic_json(
        item_dir / "trace.json",
        {
            "stageId": stage_id,
            "barcode": item_key,
            "frameId": frame.get("frameId"),
            "mode": mode,
            "mask_source": mask_source,
            "params": params,
            "ai": ai,
            "home": info or None,
        },
    )
    return {
        "status": "done",
        "id": stage_id,
        "mode": mode,
        "rule": rule,
        "metrics": metrics,
        "hardGate": hard,
        "hard_gate": hard,
        "fast": True,
        "updated": now(),
    }


def ingest_frame(
    path: Path,
    barcode: str | None,
    fast: bool = False,
    prestaged: bool = False,
    original_path: Path | None = None,
    stage_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    frame_source = original_path or path
    explicit_key = normalize_barcode(barcode)
    # A prestaged (relayed) upload must carry an explicit barcode. Falling back
    # to the active item here can attach the shot to the wrong part (I5).
    if prestaged:
        item_key = explicit_key
    else:
        item_key = explicit_key or STORE.active()
    received = datetime.fromtimestamp(frame_source.stat().st_mtime, timezone.utc).isoformat()
    if not item_key:
        if prestaged:
            raise ValueError("prestaged upload requires a barcode")
        result = dict(record(frame_source))
        result["timings"] = {"ingestMs": round((time.perf_counter() - started) * 1000, 1)}
        return result

    stat = frame_source.stat()
    stamp_iso = datetime.now(timezone.utc).isoformat()
    # Only a fallback upload (no explicit barcode) may (re)assert the active
    # item. An explicit barcode is a delayed retry or a relayed frame; letting
    # it call activate() would steal the operator's current scan selection and
    # mis-tag every following shot (I5).
    if not explicit_key:
        STORE.activate(item_key)
    frame = STORE.add_frame(
        item_key,
        {
            "name": frame_source.name,
            "path": str(frame_source),
            "url": f"/photos/{frame_source.name}",
            "focus": None,
            "verdict": "pending",
            "size": stat.st_size,
            "received": received,
        },
    )
    ensure_part_meta(item_key)
    stage_id = new_stage_id(item_key, frame["frameId"])
    if prestaged:
        try:
            stage = _write_prestaged(
                path, frame_source, item_key, frame, stage_id, stage_info=stage_info
            )
        except Exception:
            # A bad cleaned image must not leave a frame with no stage and a
            # now-deleted raw (dangling frame, I3). Remove it and its partial
            # artifacts, then let the caller report 422.
            STORE.remove_frame(item_key, frame["frameId"])
            shutil.rmtree(CLEANUP_ROOT / stage_id, ignore_errors=True)
            raise
        STORE.update_frame(item_key, frame["frameId"], stage=stage, decision=None)
    else:
        stage = {"status": "queued", "id": stage_id, "queuedAt": stamp_iso}
        STORE.update_frame(item_key, frame["frameId"], stage=stage)
        QUEUE.submit(
            {
                "barcode": item_key,
                "frameId": frame["frameId"],
                "path": str(path),
                "stageId": stage_id,
                "fast": bool(fast),
            }
        )
    threading.Thread(
        target=_similarity_worker,
        args=(item_key, frame["frameId"], frame_source),
        name="similarity-worker",
        daemon=True,
    ).start()
    if fast:
        def quick_focus() -> None:
            try:
                score = sharpness(frame_source)
                verdict = "retake" if score < THRESHOLD else "keep"
                STORE.update_frame(
                    item_key,
                    frame["frameId"],
                    sharpness=round(score, 2),
                    verdict=verdict,
                    focus=None,
                    size=stat.st_size,
                    received=received,
                )
            except Exception:
                pass

        threading.Thread(target=quick_focus, daemon=True).start()
        result = {
            "name": frame_source.name,
            "url": f"/photos/{frame_source.name}",
            "sharpness": None,
            "verdict": "pending",
            "focus": None,
            "size": stat.st_size,
            "received": received,
        }
    else:
        try:
            result = record(frame_source)
        except ValueError:
            STORE.remove_frame(item_key, frame["frameId"])
            raise
        STORE.update_frame(
            item_key,
            frame["frameId"],
            focus=result.get("focus"),
            verdict=result.get("verdict"),
            size=result.get("size"),
            received=result.get("received"),
        )
    return {
        **result,
        "barcode": item_key,
        "frameId": frame["frameId"],
        "stageId": stage_id,
        "stageStatus": "done" if prestaged else "queued",
        "fast": bool(fast),
        "timings": {"ingestMs": round((time.perf_counter() - started) * 1000, 1)},
    }


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "threshold": THRESHOLD,
        "count": len([item for item in STORAGE.iterdir() if item.is_file()]),
        "version": app.version,
    }


@app.get("/api/daily/status")
def daily_status(date: str = ""):
    key = date.strip()
    if key and not re.match(r"^\d{4}-\d{2}-\d{2}$", key):
        return JSONResponse({"ok": False, "error": "invalid date"}, status_code=400)
    return daily_batch.status(DAILY_ROOT, key or None)


@app.post("/api/daily/import")
async def daily_import():
    result = await run_in_threadpool(daily_batch.import_sources, DAILY_ROOT)
    return result


@app.post("/api/daily/finalize")
async def daily_finalize(body: dict[str, Any] = Body(default={})):
    date_key = str((body or {}).get("date") or "").strip()
    if not date_key:
        date_key = daily_batch.find_latest(DAILY_ROOT)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_key):
        return JSONResponse({"ok": False, "error": "invalid date"}, status_code=400)
    try:
        result = await run_in_threadpool(daily_batch.ensure_zip, DAILY_ROOT, date_key)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    if not result.get("ok"):
        return JSONResponse(result, status_code=404)
    return result


def _daily_zip_path(date: str = "") -> Path | None:
    key = date.strip()
    if key and not re.match(r"^\d{4}-\d{2}-\d{2}$", key):
        return None
    if not key:
        key = daily_batch.find_latest(DAILY_ROOT)
    info = daily_batch.ensure_zip(DAILY_ROOT, key)
    if not info.get("ok"):
        return None
    return Path(info["zip"])


@app.get("/api/daily/latest.zip")
async def daily_latest_zip(date: str = ""):
    path = await run_in_threadpool(_daily_zip_path, date)
    if path is None or not path.is_file():
        return JSONResponse({"ok": False, "error": "no daily batch"}, status_code=404)
    return FileResponse(
        path, media_type="application/zip", filename=f"daily-{path.stem}.zip",
        headers={"Cache-Control": "no-store"},
    )


def _trace(event: dict[str, Any]) -> None:
    """Append one JSON line describing a step in a photo's flow (best effort)."""
    try:
        record = {"at": datetime.now(timezone.utc).isoformat(), **event}
        with (DATA_ROOT / "trace.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
    except Exception:  # noqa: BLE001 - tracing must never break the request
        pass
    try:
        level = str(event.get("level") or "info")
        fields = {key: value for key, value in event.items() if key not in ("event", "level")}
        LOG.log("trace", str(event.get("event") or "event"), level=level, **fields)
    except Exception:  # noqa: BLE001 - logging must never break the request
        pass


@app.get("/api/trace")
def trace_events(limit: int = 200, part: str = ""):
    path = DATA_ROOT / "trace.jsonl"
    if not path.is_file():
        return {"events": []}
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return {"events": []}
    want = (part or "").strip()
    events: list[dict[str, Any]] = []
    for line in lines[-max(1, min(limit, 2000)):]:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if want and str(event.get("barcode") or event.get("part") or "") != want:
            continue
        events.append(event)
    return {"events": events}


@app.get("/api/info")
def info() -> dict[str, Any]:
    ip = local_ip()
    try:
        from cleanup import REMBG_MODEL as rembg_model
    except Exception:  # noqa: BLE001 - info must never fail
        rembg_model = ""
    return {
        "lan_ip": ip,
        "port": PORT,
        "threshold": THRESHOLD,
        "upload": f"http://{ip}:{PORT}/upload",
        "auth_required": bool(TOKEN),
        "active_barcode": STORE.active(),
        "active_at": STORE.active_at(),
        "rembg_model": rembg_model,
        "stage_external": bool(batch.STAGE_EXTERNAL),
        "daily": daily_batch.status(DAILY_ROOT),
    }


def _normalize_stage_mode(value: str | None) -> str:
    """Map operator-facing intents to concrete stage modes.

    ``contrast`` keeps the real backdrop so whites/transparents keep their edge;
    ``drop`` flattens the background for fast shooting where it does not matter.
    """
    mode = str(value or "").strip().lower()
    return {
        "contrast": "wash",
        "keep": "wash",
        "drop": "clean",
        "white": "clean",
    }.get(mode, mode)


def _apply_upload_stage_meta(
    barcode: str | None, stage_mode: str | None, transparent: str | None
) -> None:
    """Persist relay/capture stage intent sent with an upload (best effort).

    The phone may stage on the home service, but the main server still needs the
    mode and transparent flag so a later restage or publish uses the same route.
    """
    key = normalize_barcode(barcode)
    if not key:
        return
    mode_value = _normalize_stage_mode(stage_mode)
    if mode_value in ("wash_heal", "wash", "heal", "clean", "light", "legacy"):
        STORE.set_part_meta(key, stage_mode=mode_value)
    if transparent is not None:
        value = str(transparent).strip().lower() in ("1", "true", "yes", "on")
        try:
            STORE.set_transparent(key, value)
        except KeyError:
            pass


@app.post("/upload")
async def upload(
    file: UploadFile = File(...),
    original: UploadFile | None = File(default=None),
    barcode: str | None = Form(default=None),
    fast: bool = Form(default=False),
    prestaged: bool = Form(default=False),
    stageinfo: str | None = Form(default=None),
    stage_mode: str | None = Form(default=None),
    transparent: str | None = Form(default=None),
    context: str | None = Form(default=None),
    upload_id: str | None = Form(default=None),
    x_pipeline_token: str | None = Header(default=None),
    x_pipeline_barcode: str | None = Header(default=None),
    x_pipeline_fast: str | None = Header(default=None),
    x_pipeline_upload_id: str | None = Header(default=None),
):
    started = time.perf_counter()
    if TOKEN and x_pipeline_token != TOKEN:
        _trace({"event": "upload-denied", "level": "warning", "reason": "bad token"})
        return JSONResponse(
            {"error": "missing or invalid X-Pipeline-Token", "reqId": pipelog.get_req_id()},
            status_code=401,
        )
    upload_key = str(upload_id or x_pipeline_upload_id or "").strip()[:120]
    requested_barcode = normalize_barcode(barcode or x_pipeline_barcode)
    # Idempotency: a retry after an ambiguous success must not create a second
    # frame. Return the already-ingested frame instead.
    if upload_key:
        known = _upload_id_get(upload_key)
        if known and known.get("frameId"):
            known_barcode = normalize_barcode(known.get("barcode"))
            if not requested_barcode or requested_barcode == known_barcode:
                existing = STORE.get(known_barcode) if known_barcode else None
                frames = (existing or {}).get("frames", []) if existing else []
                if any(frame.get("frameId") == known.get("frameId") for frame in frames):
                    LOG.log(
                        "upload",
                        "duplicate",
                        upload_id=upload_key,
                        barcode=known_barcode,
                        frameId=known.get("frameId"),
                        stageId=known.get("stageId"),
                    )
                    return JSONResponse(
                        {
                            **known,
                            "duplicate": True,
                            "reqId": pipelog.get_req_id(),
                            "timings": {"duplicateMs": round((time.perf_counter() - started) * 1000, 1)},
                        }
                    )
    fast = bool(fast) or (x_pipeline_fast or "").strip() in ("1", "true", "yes")
    stage_info: dict[str, Any] | None = None
    if stageinfo:
        try:
            parsed_info = json.loads(stageinfo)
            if isinstance(parsed_info, dict):
                stage_info = parsed_info
        except ValueError:
            stage_info = None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    raw_suffix = Path(file.filename or "").suffix
    suffix = "".join(ch for ch in raw_suffix if ch.isalnum() or ch == ".")[:10] or ".jpg"
    path = STORAGE / f"{stamp}{suffix}"
    with path.open("wb") as handle:
        while chunk := await file.read(1 << 20):
            handle.write(chunk)
    # When relaying, the caller sends both the raw original and the cleaned
    # result. Keep the raw original as the frame photo; the cleaned upload is
    # only used to build the staged artifacts.
    original_path: Path | None = None
    if prestaged and original is not None:
        osuffix = "".join(ch for ch in Path(original.filename or "").suffix if ch.isalnum() or ch == ".")[:10] or ".jpg"
        original_path = STORAGE / f"{stamp}-orig{osuffix}"
        with original_path.open("wb") as handle:
            while chunk := await original.read(1 << 20):
                handle.write(chunk)
    media_path = original_path or path
    save_ms = round((time.perf_counter() - started) * 1000, 1)
    # Record where the attribution came from (sweep runbook #6): an explicit
    # form/header barcode, the operator's active scan, or none at all.
    if normalize_barcode(barcode):
        barcode_source = "form"
    elif normalize_barcode(x_pipeline_barcode):
        barcode_source = "header"
    elif not prestaged and STORE.active():
        barcode_source = "active"
    else:
        barcode_source = "none"
    LOG.log(
        "upload",
        "saved",
        prestaged=bool(prestaged),
        upload_id=upload_key or None,
        barcode=requested_barcode or None,
        barcodeSource=barcode_source,
        size=media_path.stat().st_size if media_path.exists() else None,
    )
    # Validate the photo decodes BEFORE creating any frame. On the fast path a
    # corrupt/RAW upload used to be accepted, leaving a stuck "pending" frame
    # (and the swallowed sharpness error hid it). Reject it cleanly instead.
    try:
        quality_score, blank_info = await run_in_threadpool(assess, media_path)
    except Exception as exc:  # noqa: BLE001 - any decode failure means reject
        path.unlink(missing_ok=True)
        if original_path is not None:
            original_path.unlink(missing_ok=True)
        _trace({"event": "upload-error", "level": "error", "barcode": barcode or x_pipeline_barcode, "upload_id": upload_key or None, "error": f"cannot decode image: {exc}"})
        return JSONResponse({"error": "cannot decode image", "reqId": pipelog.get_req_id()}, status_code=422)
    quality_verdict = "retake" if quality_score < THRESHOLD else "keep"
    if blank_info.get("blank"):
        # A lens-cap/dead-flash frame decodes and can even look "sharp"; it is
        # useless and used to become a stuck frame. Reject it at the door.
        path.unlink(missing_ok=True)
        if original_path is not None:
            original_path.unlink(missing_ok=True)
        _trace(
            {
                "event": "upload-blank",
                "level": "warning",
                "barcode": barcode or x_pipeline_barcode,
                "upload_id": upload_key or None,
                **blank_info,
            }
        )
        return JSONResponse(
            {
                "error": (
                    "blank or near-black capture (check the lens, flash and "
                    "lighting), not ingested"
                ),
                "blank": blank_info,
                "reqId": pipelog.get_req_id(),
            },
            status_code=422,
        )
    _apply_upload_stage_meta(requested_barcode, stage_mode, transparent)
    try:
        result = await run_in_threadpool(
            ingest_frame,
            path,
            barcode or x_pipeline_barcode,
            fast=fast,
            prestaged=prestaged,
            original_path=original_path,
            stage_info=stage_info,
        )
    except ValueError as exc:
        path.unlink(missing_ok=True)
        if original_path is not None:
            original_path.unlink(missing_ok=True)
        _trace({"event": "upload-error", "level": "error", "barcode": barcode or x_pipeline_barcode, "upload_id": upload_key or None, "error": str(exc)})
        return JSONResponse({"error": str(exc), "reqId": pipelog.get_req_id()}, status_code=422)
    _apply_upload_stage_meta(str(result.get("barcode") or ""), stage_mode, transparent)
    if original_path is not None:
        path.unlink(missing_ok=True)
    if upload_key and result.get("frameId"):
        _upload_id_put(
            upload_key,
            {
                "barcode": result.get("barcode"),
                "frameId": result.get("frameId"),
                "stageId": result.get("stageId"),
                "stageStatus": result.get("stageStatus"),
                "name": result.get("name"),
            },
        )
    _trace(
        {
            "event": "upload",
            "barcode": result.get("barcode"),
            "frameId": result.get("frameId"),
            "stageId": result.get("stageId"),
            "prestaged": bool(prestaged),
            "stageStatus": result.get("stageStatus"),
            "upload_id": upload_key or None,
            "barcodeSource": barcode_source,
            "home": stage_info,
        }
    )
    checkpoints.record(
        "upload.received",
        part=str(result.get("barcode") or ""),
        frame_id=str(result.get("frameId") or ""),
        stage_id=str(result.get("stageId") or ""),
        level="ok" if quality_verdict == "keep" else "warn",
        message=f"Uploaded · sharpness {quality_score:.1f} ({quality_verdict})" + (" · prestaged" if prestaged else ""),
        data={
            "sharpness": round(quality_score, 2),
            "verdict": quality_verdict,
            "prestaged": bool(prestaged),
            "stageStatus": result.get("stageStatus"),
            "home": stage_info,
        },
    )
    if context:
        try:
            LEARNING.record_capture_context(
                str(result.get("barcode") or ""),
                str(result.get("frameId") or ""),
                context,
                STORE,
            )
        except Exception as exc:
            print(f"[learning] capture context failed {result.get('frameId')}: {exc}", flush=True)
    result["quality"] = {
        "sharpness": round(quality_score, 2),
        "verdict": quality_verdict,
        "threshold": THRESHOLD,
    }
    item_key = str(result.get("barcode") or "")
    frame_id = str(result.get("frameId") or "")
    if item_key and frame_id:
        STORE.update_frame(item_key, frame_id, sharpness=round(quality_score, 2), verdict=quality_verdict)
    timings = result.get("timings") or {}
    timings["saveMs"] = save_ms
    timings["totalMs"] = round((time.perf_counter() - started) * 1000, 1)
    result["timings"] = timings
    result["reqId"] = pipelog.get_req_id()
    result["duplicate"] = False
    result["barcodeSource"] = barcode_source
    return JSONResponse(result)


@app.post("/api/feedback")
def record_feedback(payload: dict[str, Any] | None = Body(default=None)):
    body = dict(payload or {})
    part = normalize_barcode(body.get("part") or body.get("barcode")) or str(body.get("part") or "")
    if part:
        body["part"] = part
    try:
        result = LEARNING.record_feedback(body, STORE)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    kind = str(body.get("kind") or "").strip()
    if kind:
        checkpoints.record(
            "revert" if kind == "revert-original" else "feedback",
            part=part,
            frame_id=str(body.get("frameId") or ""),
            level="decision",
            message=kind + ((" - " + str(body.get("text"))) if body.get("text") else ""),
            data={"kind": kind, "kinds": body.get("kinds"), "autoFix": body.get("autoFix")},
        )
    return result


@app.get("/api/feedback")
def list_feedback(part: str = "", limit: int = 200):
    normalized = normalize_barcode(part) or part
    return {"events": LEARNING.feedback_events(part=normalized, limit=max(1, min(limit, 2000)))}


@app.post("/api/items/{barcode}/slots")
def set_slots(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    normalized = normalize_barcode(barcode) or barcode
    return LEARNING.set_slot_order(normalized, payload or {})


@app.get("/api/items/{barcode}/slots")
def get_slots(barcode: str):
    normalized = normalize_barcode(barcode) or barcode
    return LEARNING.get_slot_order(normalized)


@app.get("/api/learning/summary")
def learning_summary():
    return LEARNING.summary()


@app.get("/api/learning/reverts")
def learning_reverts():
    return LEARNING.reverts_summary()


@app.post("/api/learning/reverts/backfill")
def learning_reverts_backfill():
    added = LEARNING.backfill_reverts(STORE)
    summary = LEARNING.reverts_summary()
    return {"ok": True, "added": added, **summary}


@app.get("/api/learning/samples")
def learning_samples(limit: int = 200):
    return {"samples": LEARNING.samples(limit=max(1, min(limit, 2000)))}


@app.get("/api/learning/export")
def learning_export(kind: str = "samples"):
    path = LEARNING.feedback_path if kind == "feedback" else LEARNING.samples_path
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    return FileResponse(
        path,
        media_type="application/x-ndjson",
        filename=path.name,
    )


@app.get("/api/simulate")
def simulate_options() -> dict[str, Any]:
    catalog = simulate_catalog()
    return {
        "sources": [
            {"id": entry["id"], "name": entry["name"], "label": entry["label"], "kb": entry["kb"]}
            for entry in catalog
        ],
        "default_barcode": STORE.active() or "DEMO-SNAP",
        "auth_required": bool(TOKEN),
    }


@app.post("/api/simulate")
def simulate(
    payload: dict[str, Any] | None = Body(default=None),
    x_pipeline_token: str | None = Header(default=None),
):
    if TOKEN and x_pipeline_token != TOKEN:
        return JSONResponse({"error": "missing or invalid X-Pipeline-Token"}, status_code=401)
    body = payload or {}
    catalog = simulate_catalog()
    if not catalog:
        return JSONResponse({"error": "no simulate source available"}, status_code=400)
    wanted = str(body.get("source") or "").strip()
    entry = next(
        (item for item in catalog if item["id"] == wanted or item["name"] == wanted),
        None,
    )
    if entry is None:
        if wanted:
            return JSONResponse({"error": f"unknown simulate source: {wanted}"}, status_code=400)
        entry = catalog[0]

    barcode = normalize_barcode(body.get("barcode") or STORE.active()) or "DEMO-SNAP"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    suffix = entry["path"].suffix.lower() or ".jpg"
    target = STORAGE / f"{stamp}{suffix}"
    target.write_bytes(entry["path"].read_bytes())
    try:
        result = ingest_frame(target, barcode)
    except ValueError as exc:
        target.unlink(missing_ok=True)
        return JSONResponse({"error": str(exc)}, status_code=422)
    # /api/simulate is a deliberate "take a shot for this part" action (tests,
    # demo), so make that part the active one.  A real /upload with an explicit
    # barcode must NOT do this (it would hijack the operator's scan).
    STORE.activate(barcode)
    return JSONResponse(
        {
            **result,
            "simulated": {"source": entry["id"], "label": entry["label"]},
        }
    )


def event_items(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in snapshot.get("items", []):
        frames: list[dict[str, Any]] = []
        for frame in item.get("frames", []):
            stage = frame.get("stage") or {}
            rule = stage.get("rule") or {}
            gate = stage.get("hardGate") or stage.get("hard_gate") or {}
            frames.append(
                {
                    "name": frame.get("name"),
                    "url": frame.get("url"),
                    "verdict": frame.get("verdict"),
                    "focus": frame.get("focus"),
                    "size": frame.get("size"),
                    "received": frame.get("received"),
                    "frameId": frame.get("frameId"),
                    "order": frame.get("order"),
                    "decision": frame.get("decision"),
                    "decidedAt": frame.get("decidedAt"),
                    "note": frame.get("note"),
                    "stage": {
                        "status": stage.get("status"),
                        "id": stage.get("id"),
                        "rule": {"verdict": rule.get("verdict")},
                        "hardGate": {"fail": gate.get("fail", False)},
                    },
                }
            )
        items.append(
            {
                "barcode": item.get("barcode"),
                "partNumber": item.get("partNumber"),
                "created": item.get("created"),
                "updated": item.get("updated"),
                "completed": bool(item.get("completed")),
                "completedAt": item.get("completedAt"),
                "title": item.get("title") or "",
                "referenceUrl": item.get("referenceUrl") or "",
                "metaState": item.get("metaState") or "",
                "metaError": item.get("metaError") or "",
                "metaFetchedAt": item.get("metaFetchedAt"),
                "frames": frames,
            }
        )
    return items


@app.get("/api/events")
def events() -> StreamingResponse:
    def stream():
        last = -1
        yield "retry: 2000\n\n"
        while True:
            current = STORE.wait_version(last, timeout=15.0)
            if current == last:
                yield ": keepalive\n\n"
                continue
            last = current
            snapshot = STORE.list_items()
            payload = {
                "version": current,
                "active": snapshot["active"],
                "items": event_items(snapshot),
            }
            yield "data: " + json.dumps(payload) + "\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.post("/diag")
async def diag(request: Request, x_diag_name: str | None = Header(default=None)):
    data = await request.body()
    name = x_diag_name or "usb-diagnostics.txt"
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "._-")[:80] or "usb-diagnostics.txt"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    diag_dir = BASE / "diag"
    diag_dir.mkdir(exist_ok=True)
    path = diag_dir / f"{stamp}_{safe}"
    path.write_bytes(data)
    return JSONResponse({"ok": True, "path": str(path), "bytes": len(data)})


@app.get("/api/photos")
def photos() -> dict[str, Any]:
    files: list[tuple[Path, int]] = []
    for path in STORAGE.iterdir():
        try:
            if path.is_file():
                files.append((path, path.stat().st_mtime_ns))
        except OSError:
            continue
    files.sort(key=lambda item: item[1], reverse=True)
    items: list[dict[str, Any]] = []
    for path, _ in files:
        try:
            items.append(record_or_unreadable(path))
        except OSError:
            continue
    return {"threshold": THRESHOLD, "items": items}


@app.get("/api/items")
def items() -> dict[str, Any]:
    data = STORE.list_items()
    for entry in data.get("items", []):
        entry["photoTarget"] = _photo_target(entry)
    return data


@app.get("/api/items/{barcode}")
def item(barcode: str):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    data["photoTarget"] = _photo_target(data)
    return data


@app.post("/api/items/active")
def activate_item(payload: dict[str, Any] | None = Body(default=None)):
    try:
        data = STORE.activate(str((payload or {}).get("barcode") or ""))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    ensure_part_meta(data["barcode"])
    data = STORE.get(data["barcode"]) or data
    data["photoTarget"] = _photo_target(data)
    return {"active": data["barcode"], "item": data}


@app.post("/api/items/active/clear")
def clear_active_item():
    STORE.clear_active()
    return {"active": ""}


@app.get("/api/selection")
def get_selection() -> dict[str, Any]:
    return {
        "active": STORE.active(),
        "activeAt": STORE.active_at(),
        "version": STORE.version,
    }


@app.post("/api/selection")
def set_selection(payload: dict[str, Any] | None = Body(default=None)):
    try:
        data = STORE.activate(str((payload or {}).get("barcode") or ""))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {
        "active": data["barcode"],
        "activeAt": STORE.active_at(),
        "version": STORE.version,
    }


@app.post("/api/items/{barcode}/frames/{frame_id}/decision")
def decide_frame(
    barcode: str,
    frame_id: str,
    payload: dict[str, Any] | None = Body(default=None),
):
    body = payload or {}
    try:
        frame = STORE.set_decision(
            barcode,
            frame_id,
            str(body.get("decision") or "").strip().lower(),
            str(body.get("note") or ""),
        )
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    try:
        LEARNING.on_decision(barcode, frame_id, str(frame.get("decision") or ""), STORE)
    except Exception as exc:
        print(f"[learning] decision sample failed {barcode} {frame_id}: {exc}", flush=True)
    _trace(
        {
            "event": "decision",
            "barcode": barcode,
            "frameId": frame_id,
            "decision": frame.get("decision"),
            "stageId": (frame.get("stage") or {}).get("id"),
        }
    )
    checkpoints.record(
        "decision",
        part=barcode,
        frame_id=frame_id,
        stage_id=(frame.get("stage") or {}).get("id") or "",
        level="decision",
        message=str(frame.get("decision") or "decision") + ((" - " + str(body.get("note"))) if body.get("note") else ""),
        data={"decision": frame.get("decision"), "note": body.get("note") or ""},
    )
    return {"frame": frame}


def _queue_restage(
    barcode: str, frame_id: str, *, from_original: bool = False
) -> dict[str, Any] | None:
    data = STORE.get(barcode)
    if data is None:
        return None
    frame = next((entry for entry in data["frames"] if entry.get("frameId") == frame_id), None)
    if frame is None:
        return None
    current = frame.get("stage") or {}
    if str(current.get("status") or "") in ("queued", "running"):
        # Never stack two stages that write the same cleanup directory.
        return {
            "frameId": frame_id,
            "stageId": current.get("id"),
            "already": True,
            "input": frame.get("stageInput") or "current",
            "editCount": int(frame.get("editCount") or (1 if frame.get("stageInput") == "current" else 0)),
        }
    raw = Path(str(frame.get("path") or ""))
    if not raw.is_file():
        return None
    current_id = str(current.get("id") or "")
    cleaned = CLEANUP_ROOT / current_id / "cleaned.png" if current_id else None
    use_original = (
        bool(from_original)
        or cleaned is None
        or not cleaned.is_file()
    )
    source = raw
    source_kind = "original"
    if not use_original:
        # Edits build on the current effective image, not the raw capture: the
        # operator painted on the last clean result, so the next retake must
        # start from it. "Use original" is an output choice; only the explicit
        # fromOriginal flag resets the edit chain. Copy it out of the cleanup
        # dir first because the stage writes back to that same directory.
        work_dir = STORAGE / "work"
        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            work = work_dir / f"{raw.stem}-{frame_id}-work{cleaned.suffix or '.png'}"
            shutil.copyfile(cleaned, work)
            source = work
            source_kind = "current"
        except OSError:
            source = raw
            source_kind = "original"
    stage_id = new_stage_id(barcode, frame_id)
    prior_edits = int(frame.get("editCount") or (1 if frame.get("stageInput") == "current" else 0))
    edit_count = 0 if source_kind == "original" else prior_edits + 1
    STORE.update_frame(
        barcode,
        frame_id,
        stage={
            "status": "queued",
            "id": stage_id,
            "queuedAt": datetime.now(timezone.utc).isoformat(),
            "input": source_kind,
        },
        decision=None,
        useOriginal=False,
        stageInput=source_kind,
        stageInputPath=str(source),
        editCount=edit_count,
    )
    operator_message = str(frame.get("retakeMessage") or "")
    retake_hints = frame.get("retakeHints") or {}
    QUEUE.submit(
        {
            "barcode": barcode,
            "frameId": frame_id,
            "path": str(source),
            "originalPath": str(raw),
            "stageId": stage_id,
            "operatorMessage": operator_message,
            "retakeHints": retake_hints,
            "input": source_kind,
            "editCount": edit_count,
        }
    )
    _trace(
        {
            "event": "restage",
            "barcode": barcode,
            "frameId": frame_id,
            "stageId": stage_id,
            "input": source_kind,
            "editCount": edit_count,
        }
    )
    checkpoints.record(
        "stage.queued",
        part=barcode,
        frame_id=frame_id,
        stage_id=stage_id,
        level="info",
        message="Queued for staging"
        + (" - " + operator_message if operator_message else ""),
        data={
            "operatorMessage": operator_message,
            "retakeHints": retake_hints,
            "input": source_kind,
            "editCount": edit_count,
        },
    )
    return {
        "frameId": frame_id,
        "stageId": stage_id,
        "input": source_kind,
        "editCount": edit_count,
    }


@app.post("/api/items/{barcode}/reset-edits")
def reset_edits(barcode: str):
    """Discard the edit chain for every frame and re-stage from the raw capture."""
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "item not found"}, status_code=404)
    queued = 0
    frames = 0
    for frame in list(data.get("frames", [])):
        frame_id = frame.get("frameId")
        if not frame_id:
            continue
        frames += 1
        STORE.update_frame(
            barcode,
            str(frame_id),
            retakeMessage="",
            retakeHints={},
            useOriginal=False,
            editCount=0,
            stageInput="original",
            decision=None,
        )
        result = _queue_restage(barcode, str(frame_id), from_original=True)
        if result and not result.get("already"):
            queued += 1
    CURATION.clear_relayed(barcode)
    CURATION.clear_published(barcode)
    checkpoints.record(
        "reset.edits",
        part=barcode,
        level="decision",
        message=f"Reset {frames} frame(s) to the original capture",
        data={"queued": queued},
    )
    return {"ok": True, "frames": frames, "queued": queued}


@app.post("/api/items/{barcode}/frames/{frame_id}/restage")
def restage_frame(barcode: str, frame_id: str):
    result = _queue_restage(barcode, frame_id)
    if result is None:
        return JSONResponse(
            {"error": "frame not found or source frame missing"}, status_code=404
        )
    # The cleaned image will change but the frame ids will not, so clear the
    # relayed marker or staging would keep showing the old "Updated" state.
    CURATION.clear_relayed(barcode)
    CURATION.clear_published(barcode)
    return {**result, "status": "queued"}


@app.post("/api/items/{barcode}/frames/{frame_id}/use-original")
def set_use_original(
    barcode: str, frame_id: str, payload: dict[str, Any] | None = Body(default=None)
):
    """Choose the untouched upload for a slot (the editor's per-photo revert)."""
    value = bool((payload or {}).get("value", True))
    frame = STORE.update_frame(barcode, frame_id, useOriginal=value)
    if frame is None:
        return JSONResponse({"error": "frame not found"}, status_code=404)
    # The bytes on the page no longer match the previous relay/publish markers.
    CURATION.clear_relayed(barcode)
    CURATION.clear_published(barcode)
    checkpoints.record(
        "use-original",
        part=barcode,
        frame_id=frame_id,
        stage_id=(frame.get("stage") or {}).get("id") or "",
        level="decision",
        message="Use the untouched original" if value else "Use the cleaned result",
        data={"useOriginal": value},
    )
    return {"ok": True, "frameId": frame.get("frameId"), "useOriginal": value}


@app.post("/api/items/{barcode}/frames/{frame_id}/retake")
def retake_frame(
    barcode: str, frame_id: str, payload: dict[str, Any] | None = Body(default=None)
):
    """Retake/re-stage a frame with an operator message and brush hints.

    ``message`` travels with the job to the staging worker so an AI can act on it
    (e.g. "remove the wire top-left"). ``hints`` carries touched points/areas
    (x/y/r with keep|remove) plus the displayed image size for coordinate space.
    """
    body = payload or {}
    message = str(body.get("message") or "").strip()[:2000]
    mode = _normalize_stage_mode(body.get("mode") or "")
    hints = body.get("hints") if isinstance(body.get("hints"), dict) else {}
    from_original = bool(body.get("fromOriginal"))
    if mode and mode not in (
        "auto", "wash_heal", "wash", "heal", "clean", "light", "legacy"
    ):
        return JSONResponse({"error": "invalid mode"}, status_code=400)
    frame = STORE.update_frame(
        barcode,
        frame_id,
        retakeMessage=message,
        retakeHints=hints,
        retakeAt=datetime.now(timezone.utc).isoformat(),
    )
    if frame is None:
        return JSONResponse({"error": "frame not found"}, status_code=404)
    if mode:
        try:
            STORE.set_part_meta(barcode, stage_mode="" if mode == "auto" else mode)
        except Exception:
            pass
    queued = _queue_restage(barcode, frame_id, from_original=from_original)
    if queued is None:
        return JSONResponse({"error": "source frame missing"}, status_code=404)
    CURATION.clear_relayed(barcode)
    CURATION.clear_published(barcode)
    checkpoints.record(
        "retake.requested",
        part=barcode,
        frame_id=frame_id,
        stage_id=queued.get("stageId") or "",
        level="decision",
        message="Retake" + ((" - " + message) if message else "") + (f" (mode={mode})" if mode else ""),
        data={
            "message": message,
            "mode": mode,
            "hints": hints,
            "fromOriginal": from_original,
            "input": queued.get("input"),
        },
    )
    return {
        "ok": True,
        "queued": True,
        "already": bool(queued.get("already")),
        "input": queued.get("input"),
        "message": message,
        "hints": hints,
        **queued,
    }


@app.post("/api/items/{barcode}/frames/{frame_id}/stage-done")
def import_stage_done(
    barcode: str, frame_id: str, payload: dict[str, Any] | None = Body(default=None)
):
    """Record a stage result produced off-machine.

    The git-relayed worker (kit/tools/stage_bus.py) copies artifacts into
    ``cleanup/<stageId>/`` and then calls this endpoint with the finished stage
    dict so the frame flips to ``done`` without this server running rembg.
    """
    body = payload or {}
    stage = body.get("stage")
    if not isinstance(stage, dict) or not stage.get("id"):
        return JSONResponse({"error": "stage payload with id required"}, status_code=422)
    stage = dict(stage)
    stage.setdefault("status", "done")
    if stage.get("status") == "done":
        directory = (CLEANUP_ROOT / str(stage["id"])).resolve()
        if directory.parent != CLEANUP_ROOT or not directory.is_dir():
            return JSONResponse(
                {"error": "staged artifacts missing; copy them into cleanup/<id>/ first"},
                status_code=409,
            )
        # done => artifacts (I2): require the real deliverables, not just a dir.
        for artifact in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
            if not (directory / artifact).is_file():
                return JSONResponse(
                    {"error": f"staged artifact missing: {artifact}"}, status_code=409
                )
        # Unique stage dir (I1): a stage id may not be shared by another frame,
        # or the cleaned image would show the wrong photo.
        target_key = normalize_barcode(barcode)
        for other_bc, other in (STORE.snapshot().get("items") or {}).items():
            for other_frame in other.get("frames", []):
                other_id = str((other_frame.get("stage") or {}).get("id") or "")
                if other_id != str(stage["id"]):
                    continue
                if (
                    normalize_barcode(other_bc) == target_key
                    and other_frame.get("frameId") == frame_id
                ):
                    continue
                return JSONResponse(
                    {"error": f"stage id already used by {other_bc}/{other_frame.get('frameId')}"},
                    status_code=409,
                )
    frame = STORE.update_frame(barcode, frame_id, stage=stage)
    if frame is None:
        return JSONResponse({"error": "unknown frame"}, status_code=404)
    _trace(
        {
            "event": "stage-done",
            "barcode": barcode,
            "frameId": frame_id,
            "stageId": stage.get("id"),
            "mode": stage.get("mode"),
        }
    )
    metrics = stage.get("metrics") or {}
    rule = stage.get("rule") or {}
    hard = stage.get("hard_gate") or stage.get("hardGate") or {}
    level = "error" if hard.get("fail") or str(rule.get("verdict") or "pass") != "pass" else ("warn" if stage.get("fallback") else "ok")
    try:
        coverage = float(metrics.get("object_mask_coverage") or 0.0) * 100.0
    except (TypeError, ValueError):
        coverage = 0.0
    checkpoints.record(
        "stage.done",
        part=barcode,
        frame_id=frame_id,
        stage_id=str(stage.get("id") or ""),
        level=level,
        message=(
            f"{stage.get('requestedMode') or stage.get('mode')} -> {stage.get('mode')}"
            + (f" (fallback: {stage.get('fallbackReason')})" if stage.get("fallbackReason") else "")
            + f" - mask {coverage:.0f}%"
        ),
        data={
            "mode": stage.get("mode"),
            "requestedMode": stage.get("requestedMode"),
            "fallbackReason": stage.get("fallbackReason"),
            "rule": rule.get("verdict"),
            "checks": rule.get("checks"),
            "hardGate": hard,
            "objectMaskCoverage": metrics.get("object_mask_coverage"),
            "changedFraction": metrics.get("changed_fraction"),
            "backgroundL": metrics.get("background_l"),
            "productL": metrics.get("product_l"),
            "productContrast": metrics.get("product_contrast"),
            "highlightClip": metrics.get("highlight_clip_fraction"),
            "stageMs": stage.get("stageMs"),
        },
    )
    return {"barcode": barcode, "frameId": frame_id, "stage": frame.get("stage")}


@app.post("/api/items/{barcode}/glass")
def set_item_glass(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    body = payload or {}
    try:
        item = STORE.set_glass(barcode, bool(body.get("glass", True)))
    except KeyError:
        return JSONResponse({"error": "not found"}, status_code=404)
    queued: list[str] = []
    if bool(body.get("restage", True)):
        for frame in item.get("frames", []):
            frame_id = frame.get("frameId")
            if frame_id and _queue_restage(barcode, str(frame_id)):
                queued.append(str(frame_id))
        if queued:
            CURATION.clear_relayed(barcode)
            CURATION.clear_published(barcode)
    checkpoints.record(
        "flag.glass",
        part=barcode,
        level="decision",
        message=("Marked as glass" if item.get("glass") else "Unmarked glass"),
        data={"glass": bool(item.get("glass")), "queued": queued},
    )
    return {"glass": bool(item.get("glass")), "queued": queued}


@app.post("/api/items/{barcode}/transparent")
def set_item_transparent(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    """Mark a transparent item: stage it with heal/clone, never a cut-out."""
    body = payload or {}
    try:
        item = STORE.set_transparent(barcode, bool(body.get("transparent", True)))
    except KeyError:
        return JSONResponse({"error": "not found"}, status_code=404)
    queued: list[str] = []
    if bool(body.get("restage", True)):
        for frame in item.get("frames", []):
            frame_id = frame.get("frameId")
            if frame_id and _queue_restage(barcode, str(frame_id)):
                queued.append(str(frame_id))
        if queued:
            CURATION.clear_relayed(barcode)
            CURATION.clear_published(barcode)
    checkpoints.record(
        "flag.transparent",
        part=barcode,
        level="decision",
        message=("Marked transparent - routing to heal" if item.get("transparent") else "Unmarked transparent"),
        data={"transparent": bool(item.get("transparent")), "queued": queued},
    )
    return {"transparent": bool(item.get("transparent")), "queued": queued}


@app.post("/api/items/{barcode}/stage-mode")
def set_item_stage_mode(
    barcode: str, payload: dict[str, Any] | None = Body(default=None)
):
    body = payload or {}
    mode = _normalize_stage_mode(body.get("mode") or "auto")
    if mode not in (
        "auto", "wash_heal", "wash", "heal", "clean", "light", "legacy"
    ):
        return JSONResponse(
            {"error": "mode must be auto, contrast, drop, wash_heal, wash, heal, clean, light or legacy"},
            status_code=400,
        )
    try:
        item = STORE.set_part_meta(barcode, stage_mode="" if mode == "auto" else mode)
    except KeyError:
        return JSONResponse({"error": "not found"}, status_code=404)
    if item is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    queued: list[str] = []
    if bool(body.get("restage", True)):
        from_original = bool(body.get("fromOriginal", False))
        for frame in item.get("frames", []):
            frame_id = frame.get("frameId")
            if frame_id and _queue_restage(barcode, str(frame_id), from_original=from_original):
                queued.append(str(frame_id))
        if queued:
            CURATION.clear_relayed(barcode)
            CURATION.clear_published(barcode)
    return {"stage_mode": item.get("stage_mode") or "auto", "queued": queued}


@app.post("/api/items/{barcode}/completed")
def complete_item(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    completed = bool((payload or {}).get("completed", True))
    try:
        item = STORE.set_completed(barcode, completed)
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    return {"item": item, "active": STORE.active()}


@app.post("/api/items/{barcode}/frames")
def attach_frame(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    body = payload or {}
    name = str(body.get("name") or "").strip()
    path = (STORAGE / name).resolve()
    if STORAGE not in path.parents or not path.is_file():
        return JSONResponse({"error": "photo not found"}, status_code=404)
    snapshot = STORE.list_items()
    for item in snapshot["items"]:
        for frame in item.get("frames", []):
            if frame.get("name") == path.name:
                return JSONResponse(
                    {"error": f"photo is already in {item.get('barcode')}"},
                    status_code=400,
                )
    try:
        result = ingest_frame(path, barcode)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return result


@app.post("/api/items/{barcode}/frames/{frame_id}/move")
def move_frame(
    barcode: str,
    frame_id: str,
    payload: dict[str, Any] | None = Body(default=None),
):
    to = normalize_barcode((payload or {}).get("to"))
    if not to:
        return JSONResponse({"error": "target part number is required"}, status_code=400)
    current = STORE.get(barcode)
    frame = None
    if current is not None:
        frame = next((entry for entry in current["frames"] if entry.get("frameId") == frame_id), None)
    if frame is None:
        return JSONResponse({"error": "photo not found"}, status_code=404)
    source = Path(str(frame.get("path") or ""))
    if not source.is_file():
        return JSONResponse({"error": "photo file is missing"}, status_code=404)
    try:
        moved = STORE.move_frame(barcode, frame_id, to)
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    new_frame = moved["frame"]
    old_stage = frame.get("stage") or {}
    old_id = old_stage.get("id")
    keep_done = bool(
        old_stage.get("status") == "done"
        and old_id
        and (CLEANUP_ROOT / str(old_id)).is_dir()
    )
    if keep_done:
        # Keep the already-staged (cleaned) result instead of re-queuing. This
        # app stages externally, so a requeued frame would never finish and the
        # moved photo would lose its cleaned image. Give the moved frame its OWN
        # fresh stage dir (copy the artifacts) so two photos can never end up
        # sharing one cleaned image.
        from batch import atomic_json, now

        src_dir = CLEANUP_ROOT / str(old_id)
        stage_key = new_stage_id(moved["to"], new_frame["frameId"])
        dst_dir = CLEANUP_ROOT / stage_key
        try:
            if dst_dir.exists():
                shutil.rmtree(dst_dir, ignore_errors=True)
            shutil.copytree(src_dir, dst_dir)
            data = json.loads((dst_dir / "result.json").read_text(encoding="utf-8"))
            data["id"] = stage_key
            data["barcode"] = moved["to"]
            data["part_number"] = moved["to"]
            data["frame_id"] = new_frame["frameId"]
            atomic_json(dst_dir / "result.json", data)
        except (OSError, ValueError):
            # Copy failed. Do NOT reuse the source stage id (that can share a
            # cleanup dir with the original frame). Requeue a fresh stage under
            # the new unique id instead.
            shutil.rmtree(dst_dir, ignore_errors=True)
            STORE.update_frame(
                moved["to"],
                new_frame["frameId"],
                stage={
                    "status": "queued",
                    "id": stage_key,
                    "queuedAt": datetime.now(timezone.utc).isoformat(),
                },
                decision=None,
            )
            QUEUE.submit(
                {
                    "barcode": moved["to"],
                    "frameId": new_frame["frameId"],
                    "path": str(source),
                    "stageId": stage_key,
                }
            )
            _trace(
                {
                    "event": "move",
                    "from": moved["from"],
                    "to": moved["to"],
                    "frameId": new_frame["frameId"],
                    "stageId": stage_key,
                    "keptStaged": False,
                    "copyFailed": True,
                }
            )
            return {
                "from": moved["from"],
                "to": moved["to"],
                "frameId": new_frame["frameId"],
                "stageId": stage_key,
                "status": "queued",
            }
        STORE.update_frame(
            moved["to"],
            new_frame["frameId"],
            stage={**old_stage, "id": stage_key, "updated": now()},
            decision=None,
        )
        # Drop the old dir only if nothing else still points at it.
        still_used = any(
            str((frame2.get("stage") or {}).get("id") or "") == str(old_id)
            for item2 in STORE.snapshot()["items"].values()
            for frame2 in item2.get("frames", [])
        )
        if not still_used and str(old_id) != str(stage_key):
            shutil.rmtree(src_dir, ignore_errors=True)
        _trace(
            {
                "event": "move",
                "from": moved["from"],
                "to": moved["to"],
                "frameId": new_frame["frameId"],
                "stageId": stage_key,
                "keptStaged": True,
            }
        )
        return {
            "from": moved["from"],
            "to": moved["to"],
            "frameId": new_frame["frameId"],
            "stageId": stage_key,
            "status": "done",
        }
    stage_key = new_stage_id(moved["to"], new_frame["frameId"])
    STORE.update_frame(
        moved["to"],
        new_frame["frameId"],
        stage={
            "status": "queued",
            "id": stage_key,
            "queuedAt": datetime.now(timezone.utc).isoformat(),
        },
        decision=None,
    )
    QUEUE.submit(
        {
            "barcode": moved["to"],
            "frameId": new_frame["frameId"],
            "path": str(source),
            "stageId": stage_key,
        }
    )
    if old_stage.get("status") in ("done", "error") and old_id:
        directory = cleanup_dir(str(old_id))
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
    _trace(
        {
            "event": "move",
            "from": moved["from"],
            "to": moved["to"],
            "frameId": new_frame["frameId"],
            "stageId": stage_key,
            "keptStaged": False,
        }
    )
    return {
        "from": moved["from"],
        "to": moved["to"],
        "frameId": new_frame["frameId"],
        "stageId": stage_key,
        "status": "queued",
    }


def part_meta_fields(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "barcode": item.get("barcode"),
        "title": item.get("title") or "",
        "referenceUrl": item.get("referenceUrl") or "",
        "referenceFile": item.get("referenceFile") or "",
        "referenceType": item.get("referenceType") or "",
        "stationItemId": item.get("stationItemId") or "",
        "metaState": item.get("metaState") or "",
        "metaError": item.get("metaError") or "",
        "metaFetchedAt": item.get("metaFetchedAt"),
    }


@app.get("/api/parts/{barcode}")
def part_meta(barcode: str):
    item = STORE.get(barcode)
    if item is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return part_meta_fields(item)


@app.post("/api/parts/{barcode}/fetch")
def fetch_part_meta(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    item = STORE.get(barcode)
    if item is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    force = bool((payload or {}).get("force"))
    ensure_part_meta(barcode, force=force)
    item = STORE.get(barcode) or item
    return part_meta_fields(item)


@app.get("/api/parts/{barcode}/reference")
def part_reference(barcode: str):
    item = STORE.get(barcode)
    if item is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    file_name = str(item.get("referenceFile") or "")
    if not file_name:
        return JSONResponse({"error": "no reference"}, status_code=404)
    path = (PART_META_ROOT / file_name).resolve()
    if PART_META_ROOT not in path.parents or not path.is_file():
        return JSONResponse({"error": "reference missing"}, status_code=404)
    return FileResponse(
        path,
        media_type=str(item.get("referenceType") or "image/jpeg"),
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/items/{barcode}/manifest")
def item_manifest(barcode: str, request: Request):
    data = STORE.manifest(barcode, str(request.base_url))
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return data


@app.post("/api/analyze-condition")
def analyze_condition(payload: dict[str, Any] | None = Body(default=None)):
    body = payload or {}
    part = str(body.get("partNumber") or "")
    title = str(body.get("title") or "")
    condition = str(body.get("conditionDescription") or "")
    description = str(body.get("description") or "")
    key = hashlib.sha1(
        "|".join([part, title, condition, description]).encode("utf-8")
    ).hexdigest()
    with CONDITION_LOCK:
        cached = CONDITION_CACHE.get(key)
    if cached is not None:
        return cached
    result = analyze_condition_text(part, title, condition, description)
    with CONDITION_LOCK:
        CONDITION_CACHE[key] = result
    return result


@app.get("/api/items/{barcode}/staged")
def item_staged(barcode: str, request: Request):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    base = str(request.base_url).rstrip("/")
    images: list[dict[str, Any]] = []
    for frame in data.get("frames", []):
        stage = frame.get("stage") or {}
        if stage.get("status") != "done":
            continue
        if frame.get("supersededBy"):
            continue
        stage_id = stage.get("id")
        if not stage_id:
            continue
        url = f"/cleanup/{stage_id}/cleaned.png"
        preview = f"/cleanup/{stage_id}/cleaned-preview.jpg"
        raw = frame.get("url") or (
            f"/photos/{frame.get('name')}" if frame.get("name") else ""
        )
        metrics = stage.get("metrics") or {}
        received = frame.get("received")
        received_ms = None
        if received:
            try:
                received_ms = int(datetime.fromisoformat(str(received)).timestamp() * 1000)
            except (TypeError, ValueError):
                received_ms = None
        images.append(
            {
                "frameId": frame.get("frameId"),
                "order": frame.get("order"),
                "id": stage_id,
                "url": url,
                "absoluteUrl": base + url,
                "preview": preview,
                "previewAbsoluteUrl": base + preview,
                "originalUrl": raw,
                "originalAbsoluteUrl": (base + raw) if raw else "",
                "useOriginal": bool(frame.get("useOriginal")),
                "width": metrics.get("width"),
                "height": metrics.get("height"),
                "received": received,
                "receivedMs": received_ms,
                "dhash": frame.get("dhash"),
                "similarTo": frame.get("similarTo"),
                "rule": (stage.get("rule") or {}).get("verdict"),
                "stageMs": stage.get("stageMs"),
                "writeMs": stage.get("writeMs"),
                "stageStartedAt": stage.get("startedAt"),
                "stageUpdatedAt": stage.get("updated"),
                "fast": stage.get("fast", False),
            }
        )
    # Prefer the newest of near-identical shots.  Keep the newest of each
    # perceptual-hash cluster and report how many older twins were folded in.
    images.sort(key=lambda entry: entry.get("order") or 0, reverse=True)
    kept: list[dict[str, Any]] = []
    for entry in images:
        digest = entry.get("dhash")
        keeper = None
        if digest:
            for candidate in kept:
                other = candidate.get("dhash")
                if other and _hamming_hex(digest, other) <= SIMILAR_DISTANCE:
                    keeper = candidate
                    break
        if keeper is not None:
            keeper["similarCount"] = int(keeper.get("similarCount") or 1) + 1
            continue
        entry["similarCount"] = 1
        kept.append(entry)
    kept.sort(key=lambda entry: entry.get("order") or 0)
    return {
        "barcode": data.get("barcode"),
        "partNumber": data.get("partNumber") or data.get("barcode"),
        "count": len(kept),
        "images": kept,
        "photoTarget": _photo_target(data),
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/items/{barcode}/frames")
def item_frames(barcode: str):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    frames: list[dict[str, Any]] = []
    for frame in data.get("frames", []):
        stage = frame.get("stage") or {}
        frames.append(
            {
                "frameId": frame.get("frameId"),
                "order": frame.get("order"),
                "received": frame.get("received"),
                "decision": frame.get("decision"),
                "similarTo": frame.get("similarTo"),
                "similarDistance": frame.get("similarDistance"),
                "supersededBy": frame.get("supersededBy"),
                "stage": {"id": stage.get("id"), "status": stage.get("status")},
            }
        )
    frames.sort(key=lambda entry: entry.get("order") or 0)
    return {
        "photoTarget": _photo_target(data),
        "barcode": data.get("barcode"),
        "partNumber": data.get("partNumber") or data.get("barcode"),
        "frames": frames,
    }


@app.get("/api/items/{barcode}/audit")
def item_audit(barcode: str):
    """Per-frame invariant audit (I1-I4) in one call (sweep runbook task 5)."""
    import cv2

    from stage import PRODUCT_DELTA_MAX

    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)

    # I1: stage ids must be unique across the whole store.
    shared: dict[str, list[str]] = {}
    for other_bc, other in (STORE.snapshot().get("items") or {}).items():
        for other_frame in other.get("frames", []):
            sid = str((other_frame.get("stage") or {}).get("id") or "")
            if sid:
                shared.setdefault(sid, []).append(f"{other_bc}/{other_frame.get('frameId')}")

    problems: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    for frame in data.get("frames", []):
        stage = frame.get("stage") or {}
        sid = str(stage.get("id") or "")
        status = str(stage.get("status") or "")
        issues: list[str] = []

        # I2: done => the three deliverables exist.
        artifacts: dict[str, bool] = {}
        product_delta = None
        if status == "done":
            directory = (CLEANUP_ROOT / sid).resolve()
            if directory.parent != CLEANUP_ROOT or not directory.is_dir():
                issues.append("stage dir missing")
            else:
                for artifact in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
                    present = (directory / artifact).is_file()
                    artifacts[artifact] = present
                    if not present:
                        issues.append(f"missing {artifact}")
                result_path = directory / "result.json"
                if result_path.is_file():
                    try:
                        result = json.loads(result_path.read_text(encoding="utf-8"))
                        product_delta = (result.get("metrics") or {}).get("product_delta_max")
                    except (OSError, ValueError):
                        issues.append("result.json unreadable")

        # I1: no two frames share a stage dir.
        if sid and len(shared.get(sid, [])) > 1:
            issues.append("shared stage id")

        # I3: the raw original still exists.
        raw = STORAGE / str(frame.get("name") or "")
        raw_ok = bool(frame.get("name")) and raw.is_file()
        if not raw_ok:
            issues.append("raw missing")

        # I4: the cleaned product matches this raw (use product_delta, not a
        # whole-frame dHash which false-positives when only the background is
        # washed; see audit item F1).
        if product_delta is not None and int(product_delta) > PRODUCT_DELTA_MAX:
            issues.append(f"product changed (delta_max={product_delta})")

        frames.append(
            {
                "frameId": frame.get("frameId"),
                "stageId": sid,
                "status": status,
                "decision": frame.get("decision"),
                "artifacts": artifacts,
                "rawExists": raw_ok,
                "productDeltaMax": product_delta,
                "ok": not issues,
            }
        )
        problems.extend(
            {"frameId": frame.get("frameId"), "problem": issue} for issue in issues
        )

    return {
        "barcode": data.get("barcode"),
        "ok": not problems,
        "frameCount": len(frames),
        "frames": frames,
        "problems": problems,
        "sharedStageIds": {sid: refs for sid, refs in shared.items() if len(refs) > 1},
    }


@app.post("/api/items/{barcode}/match-photo")
def match_photo(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    import cv2

    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    image = _decode_image_data(str((payload or {}).get("image") or ""))
    if image is None:
        return JSONResponse({"error": "image is required"}, status_code=400)
    target = _dhash_image(image)
    best: dict[str, Any] | None = None
    for frame in data.get("frames", []):
        stage = frame.get("stage") or {}
        if stage.get("status") != "done":
            continue
        stage_id = stage.get("id")
        if not stage_id:
            continue
        candidate = None
        for name in ("cleaned-preview.jpg", "cleaned.png", "original-preview.jpg", "original.png"):
            path = CLEANUP_ROOT / str(stage_id) / name
            if path.is_file():
                candidate = cv2.imread(str(path), cv2.IMREAD_COLOR)
                break
        if candidate is None:
            continue
        distance = int((target != _dhash_image(candidate)).sum())
        if best is None or distance < best["distance"]:
            best = {
                "frameId": frame.get("frameId"),
                "stageId": stage_id,
                "distance": distance,
            }
    if best is None:
        return JSONResponse({"error": "no staged frame to match"}, status_code=404)
    best["matched"] = best["distance"] <= 40
    return best


@app.post("/api/items/{barcode}/frames/{frame_id}/brighten")
def brighten_frame(
    barcode: str,
    frame_id: str,
    payload: dict[str, Any] | None = Body(default=None),
):
    import cv2

    from stage import brighten_image

    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    frame = next(
        (entry for entry in data.get("frames", []) if entry.get("frameId") == frame_id),
        None,
    )
    if frame is None:
        return JSONResponse({"error": "frame not found"}, status_code=404)
    stage = frame.get("stage") or {}
    stage_id = stage.get("id")
    source = None
    if stage_id:
        for name in ("cleaned.png", "cleaned-preview.jpg", "original.png", "original-preview.jpg"):
            path = CLEANUP_ROOT / str(stage_id) / name
            if path.is_file():
                source = path
                break
    if source is None:
        source = Path(str(frame.get("path") or ""))
    if not source.is_file():
        return JSONResponse({"error": "source frame missing"}, status_code=404)
    image = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if image is None:
        return JSONResponse({"error": "cannot decode source frame"}, status_code=422)
    body = payload or {}
    strength = float(body.get("strength", 1.0))
    target_white = float(body.get("target_white", 245.0))
    edited = brighten_image(image, strength=strength, target_white=target_white)
    ok, buffer = cv2.imencode(".jpg", edited, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        return JSONResponse({"error": "could not encode image"}, status_code=500)
    return Response(
        content=buffer.tobytes(),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-PP-Frame": frame_id,
            "X-PP-Strength": str(strength),
        },
    )


@app.post("/api/items/{barcode}/frames/{frame_id}/adjust")
def adjust_frame(
    barcode: str,
    frame_id: str,
    payload: dict[str, Any] | None = Body(default=None),
):
    import cv2

    from stage import brighten_image, darken_image

    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    frame = next(
        (entry for entry in data.get("frames", []) if entry.get("frameId") == frame_id),
        None,
    )
    if frame is None:
        return JSONResponse({"error": "frame not found"}, status_code=404)
    stage = frame.get("stage") or {}
    stage_id = stage.get("id")
    source = None
    if stage_id:
        for name in ("cleaned.png", "cleaned-preview.jpg", "original.png", "original-preview.jpg"):
            path = CLEANUP_ROOT / str(stage_id) / name
            if path.is_file():
                source = path
                break
    if source is None:
        source = Path(str(frame.get("path") or ""))
    if not source.is_file():
        return JSONResponse({"error": "source frame missing"}, status_code=404)
    image = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if image is None:
        return JSONResponse({"error": "cannot decode source frame"}, status_code=422)
    body = payload or {}
    direction = str(body.get("direction") or "brighten").strip().lower()
    strength = float(body.get("strength", 1.0))
    if direction == "darken":
        edited = darken_image(image, strength=strength)
    else:
        direction = "brighten"
        edited = brighten_image(
            image,
            strength=strength,
            target_white=float(body.get("target_white", 245.0)),
        )
    ok, buffer = cv2.imencode(".jpg", edited, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        return JSONResponse({"error": "could not encode image"}, status_code=500)
    return Response(
        content=buffer.tobytes(),
        media_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-PP-Frame": frame_id,
            "X-PP-Direction": direction,
            "X-PP-Strength": str(strength),
        },
    )


@app.get("/photos/{name}")
def photo(name: str):
    path = (STORAGE / name).resolve()
    if STORAGE not in path.parents or not path.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(path)


def cleanup_dir(item_id: str) -> Path | None:
    if not CLEANUP_ID.fullmatch(item_id):
        return None
    path = (CLEANUP_ROOT / item_id).resolve()
    if path.parent != CLEANUP_ROOT or not path.is_dir():
        return None
    return path


def read_result(directory: Path) -> dict[str, Any] | None:
    try:
        return json.loads((directory / "result.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def write_result(directory: Path, data: dict[str, Any]) -> None:
    temp = directory / f"result.json.{os.getpid()}.tmp"
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for _ in range(8):
        try:
            os.replace(temp, directory / "result.json")
            return
        except OSError:
            time.sleep(0.1)
    temp.unlink(missing_ok=True)
    raise OSError(f"could not replace result.json in {directory}")


@app.get("/api/cleanup/config")
def cleanup_config() -> dict[str, Any]:
    return config_summary()


def judge_summaries(data: dict[str, Any]) -> dict[str, Any]:
    judges = data.get("llm_judges") or {}
    if not judges and data.get("llm_judge"):
        legacy = data["llm_judge"]
        judges = {legacy.get("profile") or "default": legacy}
    return {
        name: result.get("verdict") if result.get("status") == "ok" else result.get("status")
        for name, result in judges.items()
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dhash_image(image: Any) -> Any:
    import cv2

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    small = cv2.resize(gray, (17, 16), interpolation=cv2.INTER_AREA)
    return (small[:, 1:] > small[:, :-1]).flatten()


def _dhash_hex(image: Any) -> str:
    bits = _dhash_image(image)
    value = 0
    for bit in bits:
        value = (value << 1) | (1 if bool(bit) else 0)
    return f"{value:064x}"


def _hamming_hex(first: str, second: str) -> int:
    try:
        return bin(int(first, 16) ^ int(second, 16)).count("1")
    except (TypeError, ValueError):
        return 10**6


def _photo_target(item: dict[str, Any]) -> dict[str, Any]:
    frames = item.get("frames") or []
    distinct = 0
    superseded = 0
    for frame in frames:
        if frame.get("supersededBy"):
            superseded += 1
            continue
        if (frame.get("stage") or {}).get("status") == "done":
            distinct += 1
    return {
        "min": MIN_PHOTOS,
        "max": MAX_PHOTOS,
        "distinct": distinct,
        "superseded": superseded,
        "ready": MIN_PHOTOS <= distinct <= MAX_PHOTOS,
        "full": distinct >= MAX_PHOTOS,
        "need": max(0, MIN_PHOTOS - distinct),
        "extra": max(0, distinct - MAX_PHOTOS),
    }


def _stage_frames(
    item: dict[str, Any], *, include_pending: bool = False
) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for frame in item.get("frames", []):
        stage = frame.get("stage") or {}
        status = str(stage.get("status") or "")
        if status != "done" and not include_pending:
            continue
        stage_id = stage.get("id")
        if status == "done" and not stage_id:
            continue
        received = frame.get("received")
        received_ms = None
        if received:
            try:
                received_ms = int(datetime.fromisoformat(str(received)).timestamp() * 1000)
            except (TypeError, ValueError):
                received_ms = None
        metrics = stage.get("metrics") or {}
        original = frame.get("url") or (
            f"/photos/{frame.get('name')}" if frame.get("name") else ""
        )
        # A restage reuses the deterministic stage id, so the preview URL is
        # otherwise identical and the browser keeps showing the old image. A
        # per-stage version forces the <img> to reload after each retake.
        version = (
            stage.get("updated")
            or stage.get("startedAt")
            or stage.get("queuedAt")
            or received
            or ""
        )
        suffix = f"?v={quote(str(version), safe='')}" if version else ""
        has_preview = bool(stage_id) and (
            CLEANUP_ROOT / str(stage_id) / "cleaned-preview.jpg"
        ).is_file()
        preview_url = (
            f"/cleanup/{stage_id}/cleaned-preview.jpg{suffix}"
            if has_preview
            else original
        )
        cleaned_url = (
            f"/cleanup/{stage_id}/cleaned.png{suffix}" if has_preview else original
        )
        eval_result = None
        rule_verdict = None
        if status == "done":
            rule_verdict = (stage.get("rule") or {}).get("verdict")
            eval_result = evaluate_frame(
                stage,
                glass=bool(item.get("glass")),
                transparent=bool(item.get("transparent")),
                requested_mode=str(item.get("stage_mode") or ""),
                use_original=bool(frame.get("useOriginal")),
                superseded=bool(frame.get("supersededBy")),
            )
        frames.append(
            {
                "frameId": frame.get("frameId"),
                "order": frame.get("order"),
                "received": received,
                "receivedMs": received_ms,
                "previewUrl": preview_url,
                "url": cleaned_url,
                # Learned per-frame preference: the operator reverted this photo,
                # so pushes should send the raw original instead of the wash.
                "useOriginal": bool(frame.get("useOriginal")),
                "originalUrl": original,
                "supersededBy": frame.get("supersededBy"),
                "similarTo": frame.get("similarTo"),
                "rule": rule_verdict,
                "eval": eval_result,
                "width": metrics.get("width"),
                "height": metrics.get("height"),
                "stageStatus": status or "done",
                "stageVersion": str(version),
                "stageStartedAt": stage.get("startedAt"),
                "stageQueuedAt": stage.get("queuedAt"),
                "stageMs": stage.get("stageMs"),
                "mode": stage.get("mode") or "",
                "requestedMode": stage.get("requestedMode") or "",
                "fallback": bool(stage.get("fallback")),
                "fallbackReason": str(stage.get("fallbackReason") or ""),
                "hintOnly": bool(stage.get("hintOnly")),
                "hintRemovePixels": int(stage.get("hintRemovePixels") or 0),
                "stageInput": frame.get("stageInput") or "original",
                "editCount": int(frame.get("editCount") or (1 if frame.get("stageInput") == "current" else 0)),
                "retakeMessage": str(frame.get("retakeMessage") or ""),
            }
        )
    frames.sort(key=lambda entry: entry.get("order") or 0)
    return frames


def _similarity_worker(item_key: str, frame_id: str, path: Path) -> None:
    """Store a perceptual hash and flag a very similar older shot.

    The older shot is marked ``supersededBy`` so the newest of a near-identical
    pair is the one the pipeline pushes.  It is never deleted, so nothing is lost.
    """
    try:
        import cv2

        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            return
        digest = _dhash_hex(image)
        STORE.update_frame(item_key, frame_id, dhash=digest)
        data = STORE.get(item_key)
        if not data:
            return
        current = next((f for f in data.get("frames", []) if f.get("frameId") == frame_id), None)
        current_order = int((current or {}).get("order") or 0)
        best_distance = None
        best_id = None
        for frame in data.get("frames", []):
            other_id = frame.get("frameId")
            if not other_id or other_id == frame_id or frame.get("supersededBy"):
                continue
            if int(frame.get("order") or 0) >= current_order:
                continue
            other = frame.get("dhash")
            if not other:
                other_path = Path(str(frame.get("path") or ""))
                if not other_path.is_file():
                    continue
                other_image = cv2.imread(str(other_path), cv2.IMREAD_COLOR)
                if other_image is None:
                    continue
                other = _dhash_hex(other_image)
                STORE.update_frame(item_key, other_id, dhash=other)
            distance = _hamming_hex(digest, other)
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best_id = other_id
        if best_id is not None and best_distance is not None and best_distance <= SIMILAR_DISTANCE:
            STORE.update_frame(
                item_key, best_id, supersededBy=frame_id, similarDistance=best_distance
            )
            STORE.update_frame(
                item_key, frame_id, similarTo=best_id, similarDistance=best_distance
            )
    except Exception:  # noqa: BLE001 - similarity is best-effort, never block ingest
        pass


def _decode_image_data(value: str) -> Any:
    import cv2
    import numpy as np

    text = str(value or "").strip()
    if not text:
        return None
    if "," in text:
        text = text.split(",", 1)[1]
    try:
        raw = base64.b64decode(text)
    except (ValueError, TypeError):
        return None
    return cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)


@app.get("/api/cleanup/summary")
def cleanup_summary() -> dict[str, Any]:
    path = CLEANUP_ROOT / "summary.json"
    if not path.is_file():
        return {"items": [], "total": 0}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"items": [], "total": 0}


@app.get("/api/cleanup/results")
def cleanup_results() -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for entry in CLEANUP_ROOT.iterdir():
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        data = read_result(entry)
        if data is None:
            continue
        metrics = data.get("metrics", {})
        rule = data.get("rule", {})
        llm = data.get("llm_judge") or {}
        summaries = judge_summaries(data)
        items.append(
            {
                "id": entry.name,
                "stem": data.get("stem", entry.name),
                "input": data.get("input", ""),
                "created": data.get("created", ""),
                "error": data.get("error"),
                "mode": data.get("mode"),
                "rule": rule.get("verdict"),
                "llm": llm.get("verdict") if llm.get("status") == "ok" else llm.get("status"),
                "llm_judges": summaries,
                "changed_fraction": metrics.get("changed_fraction"),
                "defect_pixels": metrics.get("defect_pixels"),
                "product_coverage": metrics.get("product_coverage"),
                "product_delta_mean": metrics.get("product_delta_mean"),
                "product_delta_max": metrics.get("product_delta_max"),
                "removed_fraction": metrics.get("removed_fraction"),
                "background_local_std": metrics.get("background_local_std"),
                "background_dark_fraction": metrics.get("background_dark_fraction"),
                "seam_delta": metrics.get("seam_delta"),
                "alteration_pixels": metrics.get("alteration_pixels"),
                "alteration_score": metrics.get("alteration_score"),
                "alteration_level": metrics.get("alteration_level"),
                "alteration_fraction": metrics.get("alteration_fraction"),
                "alteration_threshold": metrics.get("alteration_threshold"),
                "lasso_diff_pixels": metrics.get("lasso_diff_pixels", metrics.get("alteration_pixels")),
                "lasso_diff_fraction": metrics.get("lasso_diff_fraction", metrics.get("alteration_fraction")),
                "lasso_diff_score": metrics.get("lasso_diff_score", metrics.get("alteration_score")),
                "lasso_diff_level": metrics.get("lasso_diff_level", metrics.get("alteration_level")),
                "lasso_diff_threshold": metrics.get("lasso_diff_threshold", metrics.get("alteration_threshold")),
                "lasso_diff_spots": metrics.get("lasso_diff_spots") or [],
                "mask_source": data.get("mask_source"),
            }
        )
    items.sort(key=lambda item: item.get("created") or "", reverse=True)
    return {"items": items}


@app.get("/api/cleanup/{item_id}")
def cleanup_item(item_id: str):
    directory = cleanup_dir(item_id)
    if directory is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    data = read_result(directory)
    if data is None:
        return JSONResponse({"error": "result.json missing or unreadable"}, status_code=404)
    return data


@app.get("/api/cleanup/{item_id}/manifest")
def cleanup_manifest(item_id: str):
    directory = cleanup_dir(item_id)
    if directory is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    data = read_result(directory)
    if data is None:
        return JSONResponse({"error": "result.json missing or unreadable"}, status_code=404)
    hashes: dict[str, str] = {}
    sizes: dict[str, int] = {}
    for name in ("original.png", "cleaned.png", "diff.png", "masks.png"):
        path = directory / name
        if path.is_file():
            hashes[name] = _sha256(path)
            sizes[name] = path.stat().st_size
    source = Path(str(data.get("input") or ""))
    if source.is_file():
        hashes["source"] = _sha256(source)
        sizes["source"] = source.stat().st_size
    metrics = data.get("metrics", {})
    return {
        "id": item_id,
        "created": data.get("created"),
        "mode": data.get("mode"),
        "mask_source": data.get("mask_source"),
        "params": data.get("params", {}),
        "dimensions": {
            "width": metrics.get("width"),
            "height": metrics.get("height"),
            "match": metrics.get("dimensions_match"),
        },
        "hashes": hashes,
        "sizes": sizes,
        "source_name": source.name if source.name else None,
        "hashed_at": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/cleanup/{item_id}/judge")
def cleanup_judge(
    item_id: str,
    payload: dict[str, Any] | None = Body(default=None),
    x_requested_with: str | None = Header(default=None),
):
    if x_requested_with != "photopipeline":
        return JSONResponse({"error": "missing X-Requested-With header"}, status_code=403)
    directory = cleanup_dir(item_id)
    if directory is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    data = read_result(directory)
    if data is None:
        return JSONResponse({"error": "result.json missing or unreadable"}, status_code=404)

    requested = str((payload or {}).get("profile", "default")).strip().lower() or "default"

    if requested == "all":
        names = [profile["name"] for profile in config_summary()["profiles"] if profile["ready"]]
        if not names:
            return {
                "status": "not_configured",
                "reason": "No judge profile is configured.",
                "results": [],
            }
        results = []
        for name in names:
            try:
                results.append(judge_item(directory, profile=name))
            except JudgeError as exc:
                results.append(
                    {
                        "status": "error",
                        "profile": name,
                        "error": str(exc),
                    }
                )
        data.setdefault("llm_judges", {})
        for result in results:
            data["llm_judges"][result.get("profile", "unknown")] = result
        default_name = config_summary()["default"]
        data["llm_judge"] = next(
            (result for result in results if result.get("profile") == default_name),
            results[-1] if results else None,
        )
        try:
            write_result(directory, data)
        except OSError as exc:
            return JSONResponse({"error": f"cannot save judge results: {exc}"}, status_code=500)
        return {"status": "ok", "results": results, "judged_at": data["llm_judge"].get("judged_at") if data.get("llm_judge") else None}

    try:
        result = judge_item(directory) if requested == "default" else judge_item(directory, profile=requested)
    except JudgeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    name = result.get("profile") or requested
    data.setdefault("llm_judges", {})[name] = result
    data["llm_judge"] = result
    try:
        write_result(directory, data)
    except OSError as exc:
        return JSONResponse({"error": f"cannot save judge result: {exc}"}, status_code=500)
    return result


@app.get("/cleanup/{item_id}/{artifact}")
def cleanup_artifact(item_id: str, artifact: str):
    directory = cleanup_dir(item_id)
    if directory is None or artifact not in CLEANUP_ARTIFACTS:
        return JSONResponse({"error": "not found"}, status_code=404)
    path = directory / artifact
    if not path.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(path, headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------- #
# Batch staging console (work PC): main-page session cards + local item frames
# + GetItem metadata -> review/remove items -> package a batch zip.
# --------------------------------------------------------------------------- #
_BATCH_HASH_CACHE: dict[str, tuple[int, int, str, str]] = {}
_BATCH_HASH_LOCK = threading.Lock()


def _batch_file_hashes(path: Path) -> tuple[str, str]:
    try:
        stat = path.stat()
    except OSError:
        return "", ""
    key = str(path)
    with _BATCH_HASH_LOCK:
        cached = _BATCH_HASH_CACHE.get(key)
        if cached and cached[0] == stat.st_size and cached[1] == stat.st_mtime_ns:
            return cached[2], cached[3]
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                sha1.update(chunk)
                sha256.update(chunk)
    except OSError:
        return "", ""
    out = (sha1.hexdigest(), sha256.hexdigest())
    with _BATCH_HASH_LOCK:
        _BATCH_HASH_CACHE[key] = (stat.st_size, stat.st_mtime_ns, out[0], out[1])
    return out


def _batch_choose_session(session: str = "") -> dict[str, Any] | None:
    today = datetime.now().astimezone().date().isoformat()
    if session:
        candidate = SESSIONS.get(session)
        if candidate and str(candidate.get("day") or "") == today and candidate.get("cards"):
            return candidate
    listing = SESSIONS.list()
    candidates: list[dict[str, Any]] = []
    for summary in listing.get("sessions") or []:
        if str(summary.get("day") or "") != today:
            continue
        if int(summary.get("cardCount") or 0) <= 0:
            continue
        detail = SESSIONS.get(str(summary.get("id") or ""))
        if detail and detail.get("cards"):
            candidates.append(detail)
    if not candidates:
        return None
    candidates.sort(
        key=lambda c: (len(c.get("cards") or []), str(c.get("updatedAt") or "")),
        reverse=True,
    )
    return candidates[0]


def _batch_frame_entry(frame: dict[str, Any]) -> dict[str, Any]:
    stage = frame.get("stage") or {}
    name = str(frame.get("name") or "")
    raw_path = STORAGE / name if name else None
    raw_exists = bool(raw_path and raw_path.is_file())
    stage_id = str(stage.get("id") or "")
    status = str(stage.get("status") or "")
    cleaned_path = CLEANUP_ROOT / stage_id / "cleaned.png" if stage_id else None
    cleaned_exists = bool(status == "done" and cleaned_path and cleaned_path.is_file())
    preview_path = CLEANUP_ROOT / stage_id / "cleaned-preview.jpg" if stage_id else None
    preview_exists = bool(status == "done" and preview_path and preview_path.is_file())
    return {
        "frameId": str(frame.get("frameId") or ""),
        "order": frame.get("order"),
        "name": name,
        "stageId": stage_id,
        "stageStatus": status,
        "mode": str(stage.get("mode") or ""),
        "error": str(stage.get("error") or ""),
        "rawUrl": f"/photos/{quote(name)}" if raw_exists else "",
        "cleanedUrl": f"/cleanup/{quote(stage_id)}/cleaned-preview.jpg" if preview_exists else "",
        "rawExists": raw_exists,
        "cleanedExists": cleaned_exists,
    }


def _batch_overview(session: str = "") -> dict[str, Any]:
    today = datetime.now().astimezone().date().isoformat()
    combined = (not session) or session.strip().lower() in ("all", "*")
    session_id = "all" if combined else ""
    cards: list[tuple[dict[str, Any], str, int]] = []
    if combined:
        # Default/batch-relay view covers every card set captured today, one
        # entry per part (preferring the copy whose card has images), plus any
        # GetItem metadata captured today that has no card set. Several Bulk
        # Imaging pages run through 15-card sets during a day; a single-session
        # package used to drop all but one set.
        best_by_part: dict[str, int] = {}
        for summary in SESSIONS.list().get("sessions") or []:
            if str(summary.get("day") or "") != today:
                continue
            detail = SESSIONS.get(str(summary.get("id") or ""))
            if not detail or not detail.get("cards"):
                continue
            sid = str(detail.get("id") or "")
            for slot, card in enumerate(detail.get("cards") or [], 1):
                part = str(card.get("partNumber") or "").strip()
                if not part:
                    continue
                key = part.lower()
                image_count = len(card.get("images") or [])
                existing = best_by_part.get(key)
                if existing is None:
                    best_by_part[key] = len(cards)
                    cards.append((card, sid, slot))
                elif image_count and not len(cards[existing][0].get("images") or []):
                    cards[existing] = (card, sid, slot)
    else:
        chosen = _batch_choose_session(session)
        session_id = str(chosen.get("id") or "") if chosen else ""
        for slot, card in enumerate((chosen or {}).get("cards") or [], 1):
            cards.append((card, session_id, slot))
    store_data = STORE.list_items()
    items_by_key: dict[str, dict[str, Any]] = {}
    for item in store_data.get("items") or []:
        for value in (item.get("barcode"), item.get("partNumber")):
            key = str(value or "").strip().lower()
            if key:
                items_by_key.setdefault(key, item)
    excluded_set = BATCH_STAGE.excluded()
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _entry(
        part: str,
        card: dict[str, Any] | None,
        slot: int | None,
        item: dict[str, Any] | None,
        card_session_id: str = "",
    ) -> dict[str, Any]:
        info_rec = ITEM_INFO.get(part)
        item_info = (info_rec or {}).get("item") or {}
        images: list[dict[str, Any]] = []
        seen_image_hashes: set[str] = set()

        def _add_image(entry: dict[str, Any]) -> None:
            digest = str(entry.get("sha256") or "")
            if digest and digest in seen_image_hashes:
                return
            if digest:
                seen_image_hashes.add(digest)
            images.append(entry)

        if card:
            image_session_id = card_session_id or session_id
            for idx, image in enumerate(card.get("images") or [], 1):
                hash_value = str(image.get("hash") or "")
                path = SESSIONS.image_path(image_session_id, hash_value) if image_session_id and hash_value else None
                sha1 = sha256 = ""
                size = None
                if path and path.is_file():
                    sha1, sha256 = _batch_file_hashes(path)
                    size = path.stat().st_size
                if not sha256:
                    sha256 = hash_value
                _add_image(
                    {
                        "id": f"card:{idx}:{hash_value[:12]}",
                        "source": "card",
                        "kind": "card",
                        "slot": idx,
                        "hash": hash_value,
                        "sha1": sha1,
                        "sha256": sha256,
                        "bytes": size,
                        "width": image.get("width"),
                        "height": image.get("height"),
                        "sessionId": image_session_id,
                        "url": f"/api/sessions/{quote(image_session_id)}/image/{quote(hash_value)}",
                        "status": "captured",
                    }
                )
        for stored in PART_IMAGES.images(today, part):
            image_hash = str(stored.get("hash") or "")
            path = PART_IMAGES.file_path(str(stored.get("file") or ""))
            if path is None:
                continue
            sha1, sha256 = _batch_file_hashes(path)
            if not sha256:
                continue
            _add_image(
                {
                    "id": f"tracked:{image_hash[:12]}",
                    "source": "tracked",
                    "kind": "tracked",
                    "slot": len(images) + 1,
                    "hash": image_hash or sha256,
                    "sha1": sha1,
                    "sha256": sha256,
                    "bytes": path.stat().st_size,
                    "width": stored.get("width"),
                    "height": stored.get("height"),
                    "file": str(stored.get("file") or ""),
                    "origin": str(stored.get("source") or "session"),
                    "url": "",
                    "status": "captured",
                }
            )
        frames: list[dict[str, Any]] = []
        if item:
            for frame in item.get("frames") or []:
                fentry = _batch_frame_entry(frame)
                frames.append(fentry)
                raw_path = STORAGE / fentry["name"] if fentry["name"] else None
                if raw_path and raw_path.is_file():
                    path = raw_path
                    kind = "frame_raw"
                    url = fentry["rawUrl"]
                elif fentry["cleanedExists"] and fentry["stageId"]:
                    path = CLEANUP_ROOT / fentry["stageId"] / "cleaned.png"
                    kind = "frame_cleaned"
                    url = fentry["cleanedUrl"]
                else:
                    continue
                sha1, sha256 = _batch_file_hashes(path)
                if not sha256:
                    continue
                _add_image(
                    {
                        "id": f"frame:{fentry['frameId']}:{sha256[:12]}",
                        "source": "frame",
                        "kind": kind,
                        "frameId": fentry["frameId"],
                        "stageId": fentry["stageId"],
                        "stageStatus": fentry["stageStatus"],
                        "name": fentry["name"] if kind == "frame_raw" else "",
                        "hash": "",
                        "sha1": sha1,
                        "sha256": sha256,
                        "bytes": path.stat().st_size,
                        "url": url,
                        "cleanedUrl": fentry["cleanedUrl"],
                        "status": fentry["stageStatus"] or "received",
                    }
                )
        info_summary: dict[str, Any] = {}
        if info_rec:
            specs = item_info.get("specifications") or {}
            info_summary = {
                "available": True,
                "fetchedAt": info_rec.get("fetchedAt") or "",
                "source": info_rec.get("source") or "",
                "itemId": item_info.get("itemId") or "",
                "title": item_info.get("title") or "",
                "shortDescription": item_info.get("shortDescription") or "",
                "description": item_info.get("description") or "",
                "conditionId": item_info.get("conditionId") or "",
                "condition": item_info.get("condition") or "",
                "conditionDescription": item_info.get("conditionDescription") or "",
                "brand": item_info.get("brand") or "",
                "mpn": item_info.get("mpn") or "",
                "upc": item_info.get("upc") or "",
                "isbn": item_info.get("isbn") or "",
                "qtyAvailable": item_info.get("qtyAvailable"),
                "startPrice": item_info.get("startPrice"),
                "dimensions": item_info.get("dimensions") or {},
                "package": item_info.get("package") or {},
                "category": item_info.get("category") or {},
                "ebayCategory": item_info.get("ebayCategory") or {},
                "storeCategory": item_info.get("storeCategory") or {},
                "specifications": specs,
                "specCount": len(specs),
                "pictures": item_info.get("pictures") or [],
                "extra": item_info.get("extra") or {},
            }
        status_counts: dict[str, int] = {}
        for frame in frames:
            key = frame.get("stageStatus") or "received"
            status_counts[key] = status_counts.get(key, 0) + 1
        key_upper = part.upper()
        excluded = key_upper in excluded_set
        title = (
            (card.get("title") if card else "")
            or (item.get("title") if item else "")
            or item_info.get("title")
            or ""
        )
        return {
            "partNumber": part,
            "barcode": (item.get("barcode") if item else "") or part,
            "title": title,
            "slot": slot,
            "excluded": excluded,
            "included": not excluded,
            "itemInfoAvailable": bool(info_rec),
            "item": info_summary,
            "images": images,
            "imageCount": len(images),
            "frames": frames,
            "frameCount": len(frames),
            "frameStatus": status_counts,
            "updatedAt": (item.get("updated") if item else None) or (info_rec or {}).get("fetchedAt") or "",
        }

    for card, card_session_id, slot in cards:
        part = str(card.get("partNumber") or "").strip()
        if not part:
            continue
        key = part.lower()
        if key in seen:
            continue
        seen.add(key)
        item = items_by_key.get(key)
        entries.append(_entry(part, card, slot, item, card_session_id))
    for item in store_data.get("items") or []:
        part = str(item.get("partNumber") or item.get("barcode") or "").strip()
        if not part or part.lower() in seen:
            continue
        if not item.get("frames"):
            continue
        if not _item_snapped_today(item, today):
            continue
        seen.add(part.lower())
        entries.append(_entry(part, None, None, item))
    if combined:
        for rec in ITEM_INFO.list():
            if not isinstance(rec, dict):
                continue
            part = str(rec.get("partNumber") or (rec.get("item") or {}).get("partNumber") or "").strip()
            if not part or part.lower() in seen:
                continue
            if _local_date(rec.get("fetchedAt")) != today:
                continue
            seen.add(part.lower())
            entries.append(_entry(part, None, None, items_by_key.get(part.lower())))
        for part in PART_IMAGES.parts(today):
            if part.lower() in seen:
                continue
            seen.add(part.lower())
            entries.append(_entry(part, None, None, items_by_key.get(part.lower())))
    active = str(store_data.get("active") or "")
    included_entries = [entry for entry in entries if not entry["excluded"]]
    summary = {
        "itemCount": len(entries),
        "includedCount": len(included_entries),
        "excludedCount": len(entries) - len(included_entries),
        "imageCount": sum(entry["imageCount"] for entry in included_entries),
        "allImageCount": sum(entry["imageCount"] for entry in entries),
        "missingItemInfo": sum(1 for entry in entries if not entry["itemInfoAvailable"]),
        "frameCount": sum(entry["frameCount"] for entry in entries),
        "framesStaged": sum(entry["frameStatus"].get("done", 0) for entry in entries),
        "framesQueued": sum(
            entry["frameStatus"].get("queued", 0) + entry["frameStatus"].get("running", 0)
            for entry in entries
        ),
        "framesError": sum(entry["frameStatus"].get("error", 0) for entry in entries),
    }
    state = BATCH_STAGE.state()
    return {
        "ok": True,
        "day": today,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "sessionId": session_id,
        "sessionsAvailable": [
            str(entry.get("id") or "")
            for entry in (SESSIONS.list().get("sessions") or [])
            if str(entry.get("day") or "") == today and int(entry.get("cardCount") or 0) > 0
        ],
        "activeBarcode": active,
        "items": entries,
        "summary": summary,
        "excludedUpdatedAt": state.get("updatedAt"),
    }


def _batch_resolve_image_file(session_id: str, image: dict[str, Any]) -> Path | None:
    kind = str(image.get("kind") or "")
    if kind == "card":
        hash_value = str(image.get("hash") or "")
        if not hash_value:
            return None
        return SESSIONS.image_path(str(image.get("sessionId") or session_id), hash_value)
    if kind == "frame_raw":
        name = str(image.get("name") or "")
        return (STORAGE / name) if name else None
    if kind == "frame_cleaned":
        stage_id = str(image.get("stageId") or "")
        return (CLEANUP_ROOT / stage_id / "cleaned.png") if stage_id else None
    if kind == "tracked":
        return PART_IMAGES.file_path(str(image.get("file") or ""))
    return None


def _batch_returned_state(day: str, part: str, image: dict[str, Any]) -> tuple[bool, str]:
    """Whether this batch image's staged result has landed on this server."""
    kind = str(image.get("kind") or "")
    if kind == "frame_raw":
        fid = str(image.get("frameId") or image.get("slot") or "")
        item = STORE.get(part) if part else None
        if not isinstance(item, dict):
            return False, "item_missing"
        frame = None
        for candidate in item.get("frames") or []:
            if str(candidate.get("frameId")) == fid:
                frame = candidate
                break
        if frame is None:
            return False, "frame_missing"
        stage = frame.get("stage") or {}
        status = str(stage.get("status") or "")
        if status != "done":
            return False, f"stage_{status or 'missing'}"
        sid = str(stage.get("id") or "")
        if sid and not (CLEANUP_ROOT / sid / "cleaned.png").is_file():
            return False, "staged_artifacts_missing"
        return True, ""
    if kind == "frame_cleaned":
        return True, ""
    if kind in ("card", "tracked"):
        image_hash = str(image.get("hash") or "")
        if not image_hash:
            return False, "image_hash_missing"
        return (True, "") if PART_IMAGES.staged_file(day, part, image_hash) else (False, "not_staged")
    return False, f"unsupported_source_{kind or 'unknown'}"


def _batch_failed_report() -> dict[str, Any]:
    """List today's batch images whose staged results never made it here."""
    overview = _batch_overview("")
    day = str(overview.get("day") or datetime.now().astimezone().date().isoformat())
    session_id = str(overview.get("sessionId") or "")
    included = [entry for entry in overview["items"] if not entry.get("excluded")]
    failed: list[dict[str, Any]] = []
    total = 0
    returned = 0
    seen: set[tuple[str, str]] = set()
    for entry in included:
        part = str(entry.get("partNumber") or "").strip()
        if not part:
            continue
        for image in entry.get("images") or []:
            path = _batch_resolve_image_file(session_id, image)
            if path is None or not path.is_file():
                continue
            sha1, sha256 = _batch_file_hashes(path)
            if not sha256 or (part, sha256) in seen:
                continue
            seen.add((part, sha256))
            total += 1
            ok, reason = _batch_returned_state(day, part, image)
            if ok:
                returned += 1
                continue
            kind = str(image.get("kind") or "")
            failed.append(
                {
                    "name": f"{day}_{total:04d}_{safe_part(part)}{path.suffix.lower()}",
                    "partNumber": part,
                    "slot": image.get("slot") if image.get("slot") is not None else image.get("frameId"),
                    "frameId": image.get("frameId"),
                    "source": kind,
                    "origin": image.get("origin") or kind,
                    "originalName": path.name,
                    "hash": image.get("hash") or "",
                    "sha1": sha1,
                    "sha256": sha256,
                    "bytes": path.stat().st_size,
                    "reason": reason,
                }
            )
    recent: list[dict[str, Any]] = []
    if BATCH_RESULT_ROOT.is_dir():
        for entry_dir in sorted(BATCH_RESULT_ROOT.iterdir(), key=lambda p: p.name):
            sp = entry_dir / "summary.json"
            if not sp.is_file():
                continue
            try:
                summary = json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(summary, dict):
                continue
            for key in ("skippedDetail", "errorDetail"):
                for item in summary.get(key) or []:
                    if isinstance(item, dict):
                        recent.append({**item, "batch": summary.get("name") or entry_dir.name})
    return {
        "day": day,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "counts": {"total": total, "returned": returned, "failed": len(failed)},
        "failed": failed,
        "recentIngestFailures": recent[-100:],
    }


def _batch_package_zip(session: str = "", failed_only: bool = False) -> tuple[Path, dict[str, Any]]:
    overview = _batch_overview(session)
    included = [entry for entry in overview["items"] if not entry.get("excluded")]
    if not included:
        raise ValueError("no included items to package")
    day = str(overview.get("day") or datetime.now().astimezone().date().isoformat())
    session_id = str(overview.get("sessionId") or "")
    created = datetime.now(timezone.utc).isoformat()
    BATCH_EXPORT_ROOT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    prefix = "batch-retry" if failed_only else "batch"
    zip_path = BATCH_EXPORT_ROOT / f"{prefix}-{day}-{stamp}.zip"
    tmp = zip_path.with_name(zip_path.name + ".part")
    manifest_images: list[dict[str, Any]] = []
    manifest_items: list[dict[str, Any]] = []
    csv_rows: list[dict[str, str]] = []
    files_to_write: list[tuple[str, Path]] = []
    meta_to_write: list[tuple[str, dict[str, Any]]] = []
    seq = 0
    for entry in included:
        part = str(entry.get("partNumber") or "").strip()
        if not part:
            continue
        info_rec = ITEM_INFO.get(part)
        item_norm = (info_rec or {}).get("item") or {}
        raw_item_path = ""
        if info_rec is not None:
            raw_item_path = f"{day}/item_meta/{safe_part(part)}.json"
            meta_to_write.append((raw_item_path, info_rec))
        entry_image_names: list[str] = []
        for image in entry.get("images") or []:
            path = _batch_resolve_image_file(session_id, image)
            if path is None or not path.is_file():
                continue
            sha1, sha256 = _batch_file_hashes(path)
            if not sha256:
                continue
            if any(existing.get("sha256") == sha256 for existing in manifest_images if existing.get("partNumber") == part):
                continue
            if failed_only:
                returned, _reason = _batch_returned_state(day, part, image)
                if returned:
                    continue
            seq += 1
            suffix = path.suffix.lower()
            if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
                suffix = ".jpg"
            base_name = f"{day}_{seq:04d}_{safe_part(part)}{suffix}"
            zip_entry = f"{day}/images/{safe_part(part)}/{base_name}"
            original_name = path.name
            kind = str(image.get("kind") or "")
            image_row = {
                "name": base_name,
                "zipEntry": zip_entry,
                "originalName": original_name,
                "sha1": sha1,
                "sha256": sha256,
                "bytes": path.stat().st_size,
                "source": kind,
                "origin": str(image.get("origin") or kind),
                "partNumber": part,
                "slot": image.get("slot") if image.get("slot") is not None else image.get("frameId"),
                "item": item_norm,
                "itemMetaPath": raw_item_path,
            }
            manifest_images.append(image_row)
            entry_image_names.append(base_name)
            files_to_write.append((zip_entry, path))
            csv_rows.append(
                {
                    "name": base_name,
                    "originalName": original_name,
                    "source": f"batch:{session_id}" if kind == "card" else "frame",
                    "sourceKey": str(
                        image.get("hash") or image.get("frameId") or image.get("name") or ""
                    ),
                    "size": str(image_row["bytes"]),
                    "mtime": created,
                    "importedAt": created,
                    "sha256": sha256,
                    "sha1": sha1,
                    "partNumber": part,
                }
            )
        manifest_items.append(
            {
                "partNumber": part,
                "title": entry.get("title") or item_norm.get("title") or "",
                "item": item_norm,
                "rawItemPath": raw_item_path,
                "images": entry_image_names,
                "imageCount": len(entry_image_names),
                "sourceImages": entry.get("imageCount", 0),
                "frameCount": entry.get("frameCount", 0),
            }
        )
    if failed_only and not manifest_images:
        raise ValueError("no failed images to retry")
    if failed_only:
        manifest_items = [item for item in manifest_items if item.get("imageCount")]
    manifest = {
        "schemaVersion": 1,
        "kind": "photo-pipeline-batch",
        "createdAt": created,
        "batchDate": day,
        "sessionId": session_id,
        "itemCount": len(manifest_items),
        "imageCount": len(manifest_images),
        "images": manifest_images,
        "items": manifest_items,
    }
    csv_buffer = io.StringIO()
    csv_fields = [
        "name",
        "originalName",
        "source",
        "sourceKey",
        "size",
        "mtime",
        "importedAt",
        "sha256",
        "sha1",
        "partNumber",
    ]
    writer = csv.DictWriter(csv_buffer, fieldnames=csv_fields, lineterminator="\n")
    writer.writeheader()
    for row in csv_rows:
        writer.writerow(row)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr(f"{day}/manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
            zf.writestr(f"{day}/manifest.csv", csv_buffer.getvalue())
            for meta_path, record in meta_to_write:
                zf.writestr(meta_path, json.dumps(record, ensure_ascii=False))
            for zip_entry, path in files_to_write:
                zf.write(path, arcname=zip_entry)
        os.replace(tmp, zip_path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        zip_path.with_suffix(".manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass
    return zip_path, manifest


@app.post("/api/items/{barcode}/item-info")
def save_item_info(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    body = payload or {}
    raw = body.get("raw")
    if raw is None:
        raw = body.get("payload")
    if raw is None:
        raw = body
    part = normalize_barcode(barcode) or str(barcode or "").strip()
    if not part:
        return JSONResponse({"ok": False, "error": "part number required"}, status_code=400)
    try:
        record = ITEM_INFO.save(part, raw, str(body.get("source") or "extension"))
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"could not save item info: {exc}"}, status_code=500)
    item = record.get("item") or {}
    try:
        STORE.set_part_meta(
            part,
            title=item.get("title") or "",
            stationItemId=item.get("itemId") or "",
            metaState="ok",
            metaError="",
            metaFetchedAt=record.get("fetchedAt"),
        )
    except Exception:  # noqa: BLE001 - item may not exist in local store yet
        pass
    _trace(
        {
            "event": "item-info",
            "barcode": part,
            "title": item.get("title") or "",
            "specCount": len(item.get("specifications") or {}),
        }
    )
    return {"ok": True, "partNumber": part, "fetchedAt": record.get("fetchedAt"), "item": item}


@app.get("/api/items/{barcode}/item-info")
def get_item_info(barcode: str):
    part = normalize_barcode(barcode) or str(barcode or "").strip()
    record = ITEM_INFO.get(part)
    if record is None:
        return JSONResponse({"ok": False, "error": "no item info"}, status_code=404)
    return {"ok": True, **record}


@app.get("/api/batch/overview")
def batch_overview(session: str = ""):
    return _batch_overview(session)


@app.post("/api/batch/exclude")
def batch_exclude(payload: dict[str, Any] | None = Body(default=None)):
    body = payload or {}
    part = str(body.get("partNumber") or body.get("barcode") or "").strip()
    if not part:
        return JSONResponse({"ok": False, "error": "partNumber required"}, status_code=400)
    excluded = bool(body.get("excluded", True))
    state = BATCH_STAGE.set_excluded(part, excluded)
    _trace({"event": "batch-exclude", "barcode": part, "excluded": excluded})
    return {"ok": True, "partNumber": part.upper(), "excluded": excluded, "state": state}


@app.get("/api/batch/package.zip")
def batch_package_zip(session: str = ""):
    try:
        path, manifest = _batch_package_zip(session)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": f"package failed: {exc}"}, status_code=500)
    _trace(
        {
            "event": "batch-package",
            "file": path.name,
            "bytes": path.stat().st_size,
            "items": manifest.get("itemCount"),
            "images": manifest.get("imageCount"),
        }
    )
    return FileResponse(
        path,
        media_type="application/zip",
        filename=path.name,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/batch/latest.zip")
def batch_latest_zip():
    if not BATCH_EXPORT_ROOT.is_dir():
        return JSONResponse({"ok": False, "error": "no batch package yet"}, status_code=404)
    zips = sorted(BATCH_EXPORT_ROOT.glob("batch-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not zips:
        return JSONResponse({"ok": False, "error": "no batch package yet"}, status_code=404)
    return FileResponse(
        zips[0],
        media_type="application/zip",
        filename=zips[0].name,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/batch/results")
async def batch_results_ingest(
    request: Request,
    name: str = "",
    x_pipeline_token: str | None = Header(default=None),
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
    x_batch_name: str | None = Header(default=None, alias="X-Batch-Name"),
):
    """Accept staged batch results back from the home/GCP stage service.

    The capture app posts the results.zip produced by the home service
    (``GET /daily-batches/{name}/results.zip``) here. Every staged image is
    attached to its item frame (partNumber + slot/frameId, or originalName):
    artifacts are written under ``cleanup/<stageId>/`` the same way a relayed
    single-photo upload is, and the frame flips to ``done``.
    """
    token = (x_pipeline_token or x_stage_token or "").strip()
    if TOKEN and token != TOKEN:
        return JSONResponse({"error": "missing or invalid X-Pipeline-Token"}, status_code=401)
    body = await request.body()
    if not body or not body.startswith(b"PK"):
        return JSONResponse({"error": "results zip body required"}, status_code=422)
    raw_name = (name or x_batch_name or "").strip() or (
        f"batch-results-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    )
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(raw_name).stem).strip("._") or "batch-results"
    try:
        zf = zipfile.ZipFile(io.BytesIO(body))
    except zipfile.BadZipFile:
        return JSONResponse({"error": "not a zip"}, status_code=422)
    applied: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    with zf:
        names = set(zf.namelist())
        manifest: dict[str, Any] = {}
        if "manifest.json" in names:
            try:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                manifest = {}
        records: dict[str, dict[str, Any]] = {}
        if "results.jsonl" in names:
            for line in zf.read("results.jsonl").decode("utf-8", "replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("name"):
                    records[str(rec["name"])] = rec
        images = manifest.get("images") if isinstance(manifest.get("images"), list) else []
        tmpdir = Path(tempfile.mkdtemp(prefix="pp-batch-results-"))
        try:
            for row in images:
                if not isinstance(row, dict):
                    continue
                img_name = str(row.get("name") or "")
                part = normalize_barcode(str(row.get("partNumber") or ""))
                frame_id = str(
                    row.get("slot") if row.get("slot") is not None else (row.get("frameId") or "")
                )
                original_name = str(row.get("originalName") or "")
                rec = records.get(img_name)
                ref = {"name": img_name, "part": part, "frameId": frame_id}
                if not rec or not rec.get("ok"):
                    skipped.append({**ref, "reason": "not staged ok"})
                    continue
                member = f"staged/{Path(img_name).stem}.png"
                if member not in names:
                    errors.append({**ref, "error": "staged png missing from results zip"})
                    continue
                source_kind = str(row.get("source") or row.get("origin") or "")
                if source_kind in ("card", "tracked"):
                    image_hash = str(row.get("hash") or Path(original_name).stem)
                    batch_day = str(
                        manifest.get("batchDate")
                        or datetime.now().astimezone().date().isoformat()
                    )
                    try:
                        PART_IMAGES.mark_staged(
                            batch_day,
                            part,
                            image_hash,
                            zf.read(member),
                            meta={
                                "name": img_name,
                                "mode": rec.get("mode"),
                                "batch": stem,
                                "verdict": str(rec.get("rule_verdict") or "pass"),
                            },
                        )
                        applied.append({**ref, "source": source_kind, "hash": image_hash})
                    except Exception as exc:  # noqa: BLE001
                        errors.append({**ref, "error": f"{type(exc).__name__}: {exc}"[:200]})
                    continue
                item = STORE.get(part) if part else None
                frame = None
                if isinstance(item, dict):
                    for candidate in item.get("frames") or []:
                        if not isinstance(candidate, dict):
                            continue
                        if frame_id and str(candidate.get("frameId")) == frame_id:
                            frame = candidate
                            break
                    if frame is None and original_name:
                        for candidate in item.get("frames") or []:
                            if (
                                isinstance(candidate, dict)
                                and str(candidate.get("name") or "") == original_name
                            ):
                                frame = candidate
                                break
                if item is None or frame is None:
                    skipped.append({**ref, "reason": "frame not found"})
                    continue
                original: Path | None = None
                for cand in (
                    frame.get("path"),
                    str(STORAGE / str(frame.get("name") or "")),
                    str(STORAGE / original_name),
                ):
                    if cand and Path(str(cand)).is_file():
                        original = Path(str(cand))
                        break
                if original is None:
                    errors.append({**ref, "error": "raw frame file missing"})
                    continue
                cleaned_path = tmpdir / f"{part}_{frame.get('frameId')}_{Path(img_name).stem}.png"
                cleaned_path.write_bytes(zf.read(member))
                actual_frame_id = str(frame.get("frameId") or frame_id)
                stage_id = str((frame.get("stage") or {}).get("id") or "") or new_stage_id(
                    part, actual_frame_id
                )
                verdict = str(rec.get("rule_verdict") or "pass")
                stage_info = {
                    "mode": rec.get("mode"),
                    "source": "batch",
                    "metrics": rec.get("metrics") or {},
                    "rule": {
                        "ok": verdict == "pass",
                        "verdict": verdict,
                        "checks": [
                            {
                                "name": "batch",
                                "ok": verdict == "pass",
                                "detail": f"Staged in batch {stem}.",
                            }
                        ],
                    },
                    "hard_gate": {"fail": bool(rec.get("hard_gate_fail")), "violations": []},
                    "batch": {
                        "stem": stem,
                        "name": img_name,
                        "ms": rec.get("ms"),
                        "meta": bool(rec.get("meta")),
                    },
                }
                try:
                    stage = _write_prestaged(
                        cleaned_path, original, part, frame, stage_id, stage_info=stage_info
                    )
                    STORE.update_frame(part, actual_frame_id, stage=stage, decision=None)
                    applied.append({**ref, "frameId": actual_frame_id, "stageId": stage_id})
                except Exception as exc:  # noqa: BLE001
                    errors.append({**ref, "error": f"{type(exc).__name__}: {exc}"[:200]})
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
    ingested_at = datetime.now(timezone.utc).isoformat()
    summary = {
        "name": f"{stem}.zip",
        "stem": stem,
        "ingestedAt": ingested_at,
        "images": len(images),
        "applied": len(applied),
        "skipped": len(skipped),
        "errors": len(errors),
        "items": applied,
        "skippedDetail": skipped[:200],
        "errorDetail": errors[:200],
    }
    out_dir = BATCH_RESULT_ROOT / stem
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        (out_dir / "results.zip").write_bytes(body)
        tmp = out_dir / "summary.json.tmp"
        tmp.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, out_dir / "summary.json")
    except OSError as exc:
        summary["saveError"] = str(exc)
    _trace(
        {
            "event": "batch-results",
            "name": summary["name"],
            "applied": len(applied),
            "skipped": len(skipped),
            "errors": len(errors),
        }
    )
    return {
        "ok": True,
        **summary,
        "skippedDetail": skipped[:50],
        "errorDetail": errors[:50],
    }


@app.get("/api/batch/results")
def batch_results_list():
    items: list[dict[str, Any]] = []
    if BATCH_RESULT_ROOT.is_dir():
        for entry in sorted(BATCH_RESULT_ROOT.iterdir(), key=lambda p: p.name):
            summary_path = entry / "summary.json"
            if not entry.is_dir() or not summary_path.is_file():
                continue
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(summary, dict):
                items.append({**summary, "resultsUrl": f"/api/batch/results/{entry.name}"})
    return {"ok": True, "items": items}


@app.get("/api/batch/results/{name}")
def batch_results_get(name: str):
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem).strip("._")
    path = BATCH_RESULT_ROOT / stem / "results.zip"
    if not path.is_file():
        return JSONResponse({"ok": False, "error": "batch results not found"}, status_code=404)
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"{stem}-results.zip",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/batch/returns/failed")
def batch_returns_failed():
    """Extract failed/unreturned batch images so the other machine can process them.

    Lists every included image of the current batch whose staged result has not
    landed on this server (frame not done, card not staged, frame missing), plus
    recent ingest rejections. ``failed.zip`` repackages just those images.
    """
    return {"ok": True, **_batch_failed_report()}


@app.get("/api/batch/returns/failed.zip")
def batch_returns_failed_zip():
    try:
        path, manifest = _batch_package_zip("", failed_only=True)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            {"ok": False, "error": f"retry package failed: {exc}"}, status_code=500
        )
    _trace(
        {
            "event": "batch-retry-package",
            "file": path.name,
            "images": manifest.get("imageCount"),
        }
    )
    return FileResponse(
        path,
        media_type="application/zip",
        filename=path.name,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/batch")
def batch_page():
    return FileResponse(
        BASE / "static" / "batch.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/status")
def status_page():
    return FileResponse(BASE / "static" / "status.html")


@app.get("/review")
def review_page():
    return FileResponse(BASE / "static" / "review-cockpit.html")


@app.get("/review-classic")
def review_classic_page():
    return FileResponse(BASE / "static" / "review.html")


@app.get("/verify")
def verify_page():
    return FileResponse(BASE / "static" / "verify.html")


@app.get("/mobile")
def mobile_page(request: Request):
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http")
    proto = proto.split(",")[0].strip().lower()
    if proto != "https":
        host = request.url.hostname or "127.0.0.1"
        https_port = os.environ.get("PIPELINE_HTTPS_PORT", "8788")
        return RedirectResponse(url=f"https://{host}:{https_port}/capture", status_code=307)
    return FileResponse(BASE / "static" / "capture.html")


@app.get("/mobile-classic")
def mobile_classic_page():
    return FileResponse(BASE / "static" / "mobile.html")


@app.get("/capture")
def capture_page():
    return FileResponse(BASE / "static" / "capture.html")


@app.get("/sw.js")
def service_worker():
    return FileResponse(
        BASE / "static" / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-store", "Service-Worker-Allowed": "/"},
    )


@app.get("/mobile.webmanifest")
def mobile_manifest():
    return FileResponse(
        BASE / "static" / "mobile.webmanifest",
        media_type="application/manifest+json",
    )


@app.get("/app")
def android_app():
    return FileResponse(
        BASE / "static" / "pipeline-relay.apk",
        media_type="application/vnd.android.package-archive",
        filename="pipeline-relay.apk",
    )


@app.api_route("/capture-app.apk", methods=["GET", "HEAD"])
def capture_app(request: Request):
    """Serve the built capture app so the phone's in-app updater can fetch it.

    The updater requests ``/capture-app.apk`` on the server base; copy the
    Gradle-built ``capture-app-debug.apk`` here as ``capture-app.apk`` (kit and
    installed ``server/static``) after a build.
    """
    path = BASE / "static" / "capture-app.apk"
    if not path.is_file():
        return JSONResponse(
            {
                "error": "capture-app.apk is not deployed",
                "hint": "build it (gradlew assembleDebug) and copy it to server/static/capture-app.apk",
            },
            status_code=404,
        )
    headers = {"Cache-Control": "no-store"}
    if request.method == "HEAD":
        headers["Content-Length"] = str(path.stat().st_size)
        headers["Content-Type"] = "application/vnd.android.package-archive"
        return Response(status_code=200, headers=headers)
    return FileResponse(
        path,
        media_type="application/vnd.android.package-archive",
        filename="capture-app.apk",
        headers=headers,
    )


@app.get("/ca.crt")
def ca_certificate():
    path = CERT_DIR / "capture-ca-cert.pem"
    if not path.is_file():
        return JSONResponse(
            {"error": "CA certificate not generated yet. Restart the capture HTTPS proxy."},
            status_code=404,
        )
    return FileResponse(
        path,
        media_type="application/x-x509-ca-cert",
        filename="photopipeline-ca.crt",
    )


@app.get("/api/sessions/status")
def sessions_status() -> dict[str, Any]:
    listing = SESSIONS.list()
    return {"guard": listing.get("guard", {}), "count": len(listing.get("sessions", []))}


@app.get("/api/sessions")
def sessions_list() -> dict[str, Any]:
    return SESSIONS.list()


@app.post("/api/sessions")
def sessions_create(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    try:
        session = SESSIONS.create(str((payload or {}).get("label") or ""))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "session": session, "guard": SESSIONS.guard}


@app.get("/api/sessions/{session_id}")
def sessions_get(session_id: str):
    session = SESSIONS.get(session_id)
    if session is None:
        return JSONResponse({"error": "session not found"}, status_code=404)
    return session


@app.put("/api/sessions/{session_id}")
def sessions_snapshot(session_id: str, payload: dict[str, Any] | None = Body(default=None)):
    body = payload or {}
    detail = SESSIONS.get(session_id)
    day = str((detail or {}).get("day") or "")
    try:
        result = SESSIONS.snapshot(
            session_id,
            body.get("cards") or [],
            allow_empty=bool(body.get("allowEmpty")),
        )
    except KeyError:
        return JSONResponse({"error": "session not found"}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    try:
        saved = SESSIONS.get(session_id) or {}
        for card in saved.get("cards") or []:
            part = str(card.get("partNumber") or "").strip()
            for image in card.get("images") or []:
                image_hash = str(image.get("hash") or "")
                path = SESSIONS.image_path(session_id, image_hash)
                if path is not None and path.is_file():
                    PART_IMAGES.record(
                        day,
                        part,
                        image_hash,
                        path,
                        width=image.get("width"),
                        height=image.get("height"),
                        session_id=session_id,
                    )
    except Exception:  # noqa: BLE001 - tracking must never break snapshots
        pass
    return result


@app.delete("/api/sessions/{session_id}")
def sessions_delete(session_id: str):
    if not SESSIONS.delete(session_id):
        return JSONResponse({"error": "session not found"}, status_code=404)
    return {"ok": True}


@app.put("/api/sessions/{session_id}/image/{image_hash}")
def sessions_put_image(session_id: str, image_hash: str, payload: dict[str, Any] | None = Body(default=None)):
    try:
        result = SESSIONS.put_image(session_id, image_hash, (payload or {}).get("dataUrl"))
    except KeyError:
        return JSONResponse({"error": "session not found"}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return result


@app.get("/api/sessions/{session_id}/image/{image_hash}")
def sessions_image(session_id: str, image_hash: str):
    path = SESSIONS.image_path(session_id, image_hash)
    if path is None or not path.is_file():
        return JSONResponse({"error": "image not found"}, status_code=404)
    media_type = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})


@app.get("/stage")
def stage_page():
    # Always serve fresh staging HTML: a cached copy (with an older script) was
    # a source of "staging/sessions not loading" confusion after updates.
    return FileResponse(
        BASE / "static" / "stage.html",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


def _local_date(value: Any) -> str:
    if not value:
        return ""
    try:
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text).astimezone().date().isoformat()
    except (TypeError, ValueError):
        return ""


def _iso_ts(value: Any) -> float | None:
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


def _item_staged_today(item: dict[str, Any], today: str) -> bool:
    """True for items from the current working window.

    A strict local-calendar check made the board go blank at local midnight
    while an evening batch was still live. Use a rolling window (default 36h)
    so a shift that crosses midnight keeps its parts, while genuinely old parts
    still stay off the board.
    """
    created = item.get("created")
    when = _iso_ts(created)
    if when is not None:
        age = datetime.now(timezone.utc).timestamp() - when
        try:
            window = float(os.environ.get("PIPELINE_STAGE_BOARD_HOURS", "36"))
        except ValueError:
            window = 36.0
        return -3600 <= age <= window * 3600
    return _local_date(created) == today


def _item_snapped_today(item: dict[str, Any], today: str) -> bool:
    """True when the part was snapped today (local date).

    The board shows live work: a part created today, or one with a frame
    received today even if the item is older (a re-snap on an existing barcode).
    Anything last snapped on a previous day is sanitized off the board, so an
    extremely old part can never sit on top of the list.
    """
    if _local_date(item.get("created")) == today:
        return True
    return any(
        _local_date(frame.get("received")) == today
        for frame in item.get("frames", [])
    )


@app.get("/api/stage/parts")
def stage_parts(session: str | None = None) -> dict[str, Any]:
    data = STORE.list_items()

    # Staging is the source of truth: every item with staged photos from today
    # belongs on this board, whether or not the main page currently shows it.
    # A session only supplies card order and zero-photo placeholder cards; it
    # must never hide a staged part (that is what broke "every item in staging
    # should be put in the main page").
    session_meta: dict[str, Any] | None = None
    session_cards: list[dict[str, str]] = []
    session_data: dict[str, Any] | None = None
    resolved_id = ""

    def _session_cards(candidate: dict[str, Any] | None) -> list[dict[str, str]]:
        cards: list[dict[str, str]] = []
        for card in (candidate or {}).get("cards") or []:
            part = str(card.get("partNumber") or "").strip()
            if part:
                cards.append({"partNumber": part, "title": card.get("title") or ""})
        return cards

    today = datetime.now().astimezone().date().isoformat()

    # Resolve the main-page session. The session card order IS the main page
    # order. If the staging page told us which session its company tab is bound
    # to, that session is authoritative (operators can have several Bulk pages
    # open). Otherwise use the newest substantial session, skipping 1-card strays.
    #
    # Strict session scoping: the board only ever shows the current (today's)
    # session. We never fall back to a previous day's session and never leak
    # staged parts from the rolling time window that are not part of it, so a
    # new session starts blank until its cards are scanned onto the page.
    try:
        listing = SESSIONS.list()
    except Exception:
        listing = {}
    summaries = [
        s
        for s in (listing.get("sessions") or [])
        if (s.get("cardCount") or 0) > 0 and str(s.get("day") or "") == today
    ]

    chosen: tuple[dict[str, Any], list[dict[str, str]], str] | None = None
    if session:
        candidate = SESSIONS.get(session)
        cards = _session_cards(candidate)
        if (
            candidate is not None
            and cards
            and str(candidate.get("day") or "") == today
        ):
            chosen = (candidate, cards, str(candidate.get("id") or session))
    if chosen is None and summaries:
        ranked = sorted(
            summaries,
            key=lambda s: (int(s.get("cardCount") or 0) >= 2, str(s.get("updatedAt") or "")),
            reverse=True,
        )
        for summary in ranked:
            sid = str(summary.get("id") or "")
            candidate = SESSIONS.get(sid)
            cards = _session_cards(candidate)
            if candidate is not None and cards:
                chosen = (candidate, cards, sid)
                break
    bound_counts: dict[str, int] = {}
    if chosen is not None:
        session_data, session_cards, resolved_id = chosen
        for card in session_data.get("cards") or []:
            part = str(card.get("partNumber") or "").strip().lower()
            if part:
                bound_counts[part] = len(card.get("images") or [])
        session_meta = {
            "id": resolved_id,
            "cardCount": len(session_cards),
            "cards": session_cards,
            "updatedAt": session_data.get("updatedAt"),
        }

    session_keys = {str(card["partNumber"]).lower() for card in session_cards}
    repair_target = _repair_only_target()

    # Keep the same order the operator sees everywhere else: scan order on the
    # main page (item ``created``), never an arbitrary/rebuild-changing order.
    items_in_order = sorted(
        data.get("items", []),
        key=lambda item: (str(item.get("created") or ""), str(item.get("barcode") or "")),
    )
    parts: list[dict[str, Any]] = []
    matched: set[str] = set()
    item_by_key: dict[str, dict[str, Any]] = {}
    for item in items_in_order:
        barcode = item.get("barcode") or ""
        part_number = item.get("partNumber") or barcode
        keys = {str(value).lower() for value in (barcode, part_number) if str(value)}
        for key in keys:
            item_by_key.setdefault(key, item)
        frames = _stage_frames(item, include_pending=True)
        in_session = bool(keys & session_keys)
        # Show today's work even before it lands on a session (a fresh upload or
        # a phone-relay stage is visible immediately), plus anything in today's
        # session. Parts last snapped on a previous day are sanitized off the
        # board so a stale part can never sit at the top.
        snapped_today = _item_snapped_today(item, today)
        if frames and (in_session or snapped_today):
            matched |= keys
            done_frames = [frame for frame in frames if frame.get("stageStatus") == "done"]
            available = [frame["frameId"] for frame in done_frames]
            available_set = set(available)
            default_selected = [
                frame["frameId"]
                for frame in done_frames
                if not frame.get("supersededBy")
            ]
            curation = CURATION.get(barcode)
            # The staging UI can only DELETE a photo (which removes the frame),
            # never "deselect" one. So every remaining non-superseded frame is
            # part of the export. A stored subset is stale (a racy save before
            # later frames arrived) and caused cards to be short of photos.
            selected = default_selected
            signature = CURATION.signature(selected)
            published_signature = (curation or {}).get("publishedSignature")
            dirty = published_signature != signature
            relayed_signature = (curation or {}).get("relayedSignature")
            bound_count = next((bound_counts[k] for k in keys if k in bound_counts), None)
            signature_stale = relayed_signature is None or relayed_signature != signature
            count_mismatch = bool(selected) and (bound_count or 0) != len(selected)
            # ``pending`` is ONLY for parts that are not on this page yet, because
            # the running extension may still do a destructive clear+re-add on any
            # pending part. On-page drift is ``repair``: the append-only sync fills
            # missing photos without ever deleting existing ones.
            pending = not in_session
            repair = in_session and (signature_stale or count_mismatch)
            if repair_target:
                is_target = (
                    str(part_number).upper() == repair_target
                    or str(barcode).upper() == repair_target
                )
                if is_target:
                    # Repair just this item (append missing photos only).
                    if in_session:
                        pending = False
                        repair = True
                    else:
                        pending = True
                        repair = False
                else:
                    pending = False
                    repair = False
            elif not STAGE_AUTOSYNC:
                # Brake: never hand the background sync anything to re-push.
                pending = False
                repair = False
            frame_evals = [frame["eval"] for frame in frames if frame.get("eval")]
            eval_summary = summarise_evals(frame_evals)
            # Failed frames never reach ``available`` (done only), so surface
            # them explicitly or the operator just sees a lower count (D4).
            errors = [
                {
                    "frameId": frame.get("frameId"),
                    "stageId": (frame.get("stage") or {}).get("id"),
                    "error": str((frame.get("stage") or {}).get("error") or ""),
                }
                for frame in item.get("frames", [])
                if (frame.get("stage") or {}).get("status") == "error"
            ]
            parts.append(
                {
                    "barcode": barcode,
                    "partNumber": part_number,
                    "title": item.get("title") or "",
                    "frames": frames,
                    "available": available,
                    "selected": selected,
                    "updatedAt": (curation or {}).get("updatedAt"),
                    "relayedAt": (curation or {}).get("relayedAt"),
                    "relayedFrameIds": (curation or {}).get("relayedFrameIds") or [],
                    "pending": pending,
                    "repair": repair,
                    "glass": bool(item.get("glass")),
                    "transparent": bool(item.get("transparent")),
                    "errors": errors,
                    "errorCount": len(errors),
                    "signature": signature,
                    "ready": eval_summary["ready"],
                    "evalSummary": eval_summary,
                    "publishedFrameIds": (curation or {}).get("publishedFrameIds") or [],
                    "publishedSignature": published_signature,
                    "publishedAt": (curation or {}).get("publishedAt"),
                    "publishRev": (curation or {}).get("publishRev") or 0,
                    "dirty": dirty,
                    "needsPublish": bool(pending or repair or dirty),
                }
            )
        elif in_session:
            # On the current session's page but no staged photos yet.
            matched |= keys
            curation = CURATION.get(barcode)
            errors = [
                {
                    "frameId": frame.get("frameId"),
                    "stageId": (frame.get("stage") or {}).get("id"),
                    "error": str((frame.get("stage") or {}).get("error") or ""),
                }
                for frame in item.get("frames", [])
                if (frame.get("stage") or {}).get("status") == "error"
            ]
            parts.append(
                {
                    "barcode": barcode,
                    "partNumber": part_number,
                    "title": item.get("title") or "",
                    "frames": [],
                    "available": [],
                    "selected": [],
                    "updatedAt": (curation or {}).get("updatedAt"),
                    "relayedAt": (curation or {}).get("relayedAt"),
                    "relayedFrameIds": (curation or {}).get("relayedFrameIds") or [],
                    "pending": False,
                    "missing": True,
                    "noItem": False,
                    "glass": bool(item.get("glass")),
                    "errors": errors,
                    "errorCount": len(errors),
                }
            )
    # Session cards whose part has no local item at all (e.g. scanned only on the
    # company site) still belong on the board, appended after the real parts.
    for card in session_cards:
        part = str(card.get("partNumber") or "").strip()
        key = part.lower()
        if not part or key in matched:
            continue
        # Never resurrect a card whose item was taken on a previous day.
        existing_item = item_by_key.get(key)
        if existing_item is not None and not _item_staged_today(existing_item, today):
            continue
        curation = CURATION.get(part)
        errors = [
            {
                "frameId": frame.get("frameId"),
                "stageId": (frame.get("stage") or {}).get("id"),
                "error": str((frame.get("stage") or {}).get("error") or ""),
            }
            for frame in (existing_item.get("frames", []) if existing_item else [])
            if (frame.get("stage") or {}).get("status") == "error"
        ]
        parts.append(
            {
                "barcode": part,
                "partNumber": part,
                "title": card.get("title") or "",
                "frames": [],
                "available": [],
                "selected": [],
                "updatedAt": (curation or {}).get("updatedAt"),
                "relayedAt": (curation or {}).get("relayedAt"),
                "relayedFrameIds": (curation or {}).get("relayedFrameIds") or [],
                "pending": False,
                "missing": True,
                "noItem": True,
                "glass": False,
                "errors": errors,
                "errorCount": len(errors),
            }
        )
        matched.add(key)

    # Mirror the main page's card order exactly (the session is the DOM snapshot
    # of that page). Parts not on the main page are appended after it.
    if session_cards:
        card_rank: dict[str, int] = {}
        for index, card in enumerate(session_cards):
            part = str(card.get("partNumber") or "").strip().lower()
            if part and part not in card_rank:
                card_rank[part] = index
        parts.sort(
            key=lambda entry: (
                card_rank.get(
                    str(entry.get("partNumber") or entry.get("barcode") or "").lower(),
                    len(card_rank),
                ),
                str(entry.get("barcode") or ""),
            )
        )

    # Operators read the board newest-first: the part snapped most recently is on
    # top, regardless of the main page's DOM order. Tie-break on barcode so the
    # order is stable across refreshes.
    def _latest_ms(entry: dict[str, Any]) -> float:
        stamps = [
            frame.get("receivedMs")
            for frame in entry.get("frames") or []
            if frame.get("receivedMs")
        ]
        return float(max(stamps)) if stamps else 0.0

    parts.sort(
        key=lambda entry: (
            _latest_ms(entry),
            str(entry.get("partNumber") or entry.get("barcode") or ""),
        ),
        reverse=True,
    )

    missing: list[dict[str, Any]] = []
    return {
        "parts": parts,
        "min": MIN_PHOTOS,
        "max": MAX_PHOTOS,
        "session": session_meta,
        "missing": missing,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/checkpoints")
def api_checkpoints(
    since: int = 0,
    part: str | None = None,
    frame: str | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    return checkpoints.query(since=since, part=part, frame=frame, limit=limit)


@app.get("/api/checkpoints/summary")
def api_checkpoints_summary() -> dict[str, Any]:
    return checkpoints.summary()


@app.get("/api/publish/plan")
def publish_plan(session: str | None = None) -> dict[str, Any]:
    """Single, explicit publish plan for the current work session.

    The extension pushes exactly these parts once, then records each one with
    ``/api/stage/{barcode}/published``. There is no background reconcile.
    """
    board = stage_parts(session)
    parts: list[dict[str, Any]] = []
    needs = 0
    blocked = 0
    for part in board.get("parts") or []:
        selected = part.get("selected") or []
        if not selected or part.get("noItem"):
            continue
        needs_publish = bool(part.get("needsPublish"))
        if needs_publish:
            needs += 1
        frame_evals = [
            frame["eval"] for frame in part.get("frames") or [] if frame.get("eval")
        ]
        summary = summarise_evals(frame_evals)
        if not summary["ready"]:
            blocked += 1
        parts.append(
            {
                "barcode": part.get("barcode"),
                "partNumber": part.get("partNumber"),
                "title": part.get("title"),
                "glass": bool(part.get("glass")),
                "transparent": bool(part.get("transparent")),
                "selected": selected,
                "frameIds": [frame.get("frameId") for frame in part.get("frames") or []],
                "signature": part.get("signature"),
                "publishedFrameIds": part.get("publishedFrameIds") or [],
                "publishedSignature": part.get("publishedSignature"),
                "publishedAt": part.get("publishedAt"),
                "publishRev": part.get("publishRev") or 0,
                "dirty": bool(part.get("dirty")),
                "needsPublish": needs_publish,
                "eval": summary,
                "evals": frame_evals,
                "ready": summary["ready"],
            }
        )
    session_meta = board.get("session") or {}
    return {
        "ok": True,
        "session": session_meta.get("id") if isinstance(session_meta, dict) else None,
        "parts": parts,
        "needsPublish": needs,
        "blocked": blocked,
        "max": board.get("max"),
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }


@app.put("/api/stage/{barcode}")
def stage_set(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    available = {frame["frameId"] for frame in _stage_frames(data)}
    ids = [str(value) for value in (payload or {}).get("frameIds") or []]
    ids = [value for value in ids if value in available]
    entry = CURATION.set_selection(data["barcode"], ids)
    _trace({"event": "selection", "barcode": data["barcode"], "frameIds": ids})
    return {"ok": True, "selected": entry.get("frameIds") or [], "updatedAt": entry.get("updatedAt")}


@app.post("/api/stage/{barcode}/relayed")
def stage_relayed(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    # Only record ids that are actually staged (done) for this item, and never
    # more than the page can hold. This stops a partial/failed relay from being
    # marked complete (I8).
    available = {frame["frameId"] for frame in _stage_frames(data)}
    ids = [str(value) for value in (payload or {}).get("frameIds") or []]
    ids = [value for value in ids if value in available]
    if len(ids) > MAX_PHOTOS:
        return JSONResponse(
            {"error": f"too many frames relayed ({len(ids)} > {MAX_PHOTOS})"},
            status_code=422,
        )
    if not ids:
        # A failed/partial attach must not clear/overwrite relay state by
        # relaying nothing: leave it untouched so the operator still sees work
        # to do (I8). Callers that only inspect the response still get [].
        entry = CURATION.get(data["barcode"]) or {}
        return {
            "ok": True,
            "relayed": False,
            "relayedAt": entry.get("relayedAt"),
            "relayedFrameIds": entry.get("relayedFrameIds") or [],
            "note": "no staged frames matched; relay state unchanged",
        }
    previous = CURATION.get(data["barcode"]) or {}
    before = list(previous.get("relayedFrameIds") or [])
    entry = CURATION.mark_relayed(data["barcode"], ids)
    if list(entry.get("relayedFrameIds") or []) != before or not previous.get("relayedAt"):
        _trace({"event": "relay", "barcode": data["barcode"], "frameIds": ids})
        checkpoints.record(
            "relay",
            part=data["barcode"],
            level="ok",
            message=f"Relayed {len(ids)} frame(s) to the company page",
            data={"frameIds": ids},
        )
    return {"ok": True, "relayed": True, "relayedAt": entry.get("relayedAt"), "relayedFrameIds": entry.get("relayedFrameIds")}


@app.post("/api/stage/{barcode}/published")
def stage_published(barcode: str, payload: dict[str, Any] | None = Body(default=None)):
    """Record that the given staged frames were written to the company page.

    Idempotent: re-publishing the same set is a no-op. ``dirty`` on the staging
    board is derived from ``publishedSignature`` vs the current selection, so
    later edits show up as needing another publish without a background sync.
    """
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    available = {frame["frameId"] for frame in _stage_frames(data)}
    ids = [str(value) for value in (payload or {}).get("frameIds") or []]
    ids = [value for value in ids if value in available]
    if not ids:
        return JSONResponse({"error": "no staged frames to record"}, status_code=422)
    previous = CURATION.get(data["barcode"]) or {}
    entry = CURATION.mark_published(data["barcode"], ids)
    if entry.get("publishedSignature") != previous.get("publishedSignature"):
        _trace(
            {
                "event": "publish",
                "barcode": data["barcode"],
                "frameIds": ids,
                "rev": entry.get("publishRev"),
            }
        )
        checkpoints.record(
            "publish",
            part=data["barcode"],
            level="ok",
            message=f"Published {len(ids)} frame(s) (rev {entry.get('publishRev')})",
            data={"frameIds": ids, "rev": entry.get("publishRev")},
        )
    return {
        "ok": True,
        "publishedRev": entry.get("publishRev"),
        "publishedAt": entry.get("publishedAt"),
        "publishedFrameIds": entry.get("publishedFrameIds"),
        "publishedSignature": entry.get("publishedSignature"),
    }


@app.delete("/api/stage/{barcode}/frames/{frame_id}")
def stage_remove_frame(barcode: str, frame_id: str):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    frame = next(
        (entry for entry in data.get("frames", []) if entry.get("frameId") == frame_id),
        None,
    )
    if frame is None:
        return JSONResponse({"error": "frame not found"}, status_code=404)
    stage_id = (frame.get("stage") or {}).get("id")
    source = Path(str(frame.get("path") or "")) if frame.get("path") else None
    STORE.remove_frame(data["barcode"], frame_id)
    if source is not None:
        try:
            resolved = source.resolve()
            if STORAGE in resolved.parents and resolved.is_file():
                resolved.unlink()
        except OSError:
            pass
    if stage_id:
        try:
            directory = (CLEANUP_ROOT / str(stage_id)).resolve()
            if directory.parent == CLEANUP_ROOT and directory.is_dir():
                shutil.rmtree(directory, ignore_errors=True)
        except OSError:
            pass
    entry = CURATION.get(data["barcode"])
    if entry and isinstance(entry.get("frameIds"), list):
        remaining = [str(value) for value in entry["frameIds"] if str(value) != str(frame_id)]
        CURATION.set_selection(data["barcode"], remaining)
    remaining_count = len((STORE.get(data["barcode"]) or {}).get("frames", []))
    _trace(
        {
            "event": "delete-frame",
            "barcode": data["barcode"],
            "frameId": frame_id,
            "stageId": stage_id,
            "remaining": remaining_count,
        }
    )
    return {"ok": True, "deleted": frame_id, "remaining": remaining_count}


@app.delete("/api/stage/{barcode}")
def stage_reset(barcode: str):
    CURATION.reset(barcode)
    return {"ok": True}


@app.post("/api/cleanup/prune")
def cleanup_prune(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    """Delete ``cleanup/<stageId>`` dirs that no frame references (disk hygiene).

    Read-only by default with ``dryRun``; pass ``{"dryRun": false}`` to delete.
    """
    dry = bool((payload or {}).get("dryRun", True))
    referenced: set[str] = set()
    for item in (STORE.snapshot().get("items") or {}).values():
        for frame in item.get("frames", []):
            stage_id = (frame.get("stage") or {}).get("id")
            if stage_id:
                referenced.add(str(stage_id))
    removed: list[str] = []
    kept = 0
    if CLEANUP_ROOT.is_dir():
        for entry in CLEANUP_ROOT.iterdir():
            if not entry.is_dir():
                continue
            if entry.name in referenced:
                kept += 1
                continue
            removed.append(entry.name)
            if not dry:
                shutil.rmtree(entry, ignore_errors=True)
    if not dry and removed:
        _trace({"event": "cleanup-prune", "removed": len(removed)})
    return {
        "ok": True,
        "dryRun": dry,
        "referenced": len(referenced),
        "kept": kept,
        "removed": len(removed),
        "sample": sorted(removed)[:20],
    }


@app.post("/api/sessions/prune")
def sessions_prune(payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
    """Remove duplicate/empty same-day sessions, keeping the newest one (I7)."""
    dry = bool((payload or {}).get("dryRun", True))
    sessions = (SESSIONS.list() or {}).get("sessions", [])
    if not sessions:
        return {"ok": True, "dryRun": dry, "removed": 0, "kept": 0}
    ordered = sorted(
        sessions, key=lambda entry: (str(entry.get("day") or ""), int(entry.get("seq") or 0))
    )
    newest_id = str(ordered[-1].get("id") or "")
    removed: list[str] = []
    for summary in ordered:
        session_id = str(summary.get("id") or "")
        if not session_id or session_id == newest_id:
            continue
        detail = SESSIONS.get(session_id) or {}
        if detail.get("cards") or detail.get("imageCount"):
            continue  # keep sessions that actually hold cards
        removed.append(session_id)
        if not dry:
            try:
                SESSIONS.delete(session_id)
            except Exception:  # noqa: BLE001 - prune is best-effort
                removed.pop()
    if not dry and removed:
        _trace({"event": "sessions-prune", "removed": len(removed)})
    return {
        "ok": True,
        "dryRun": dry,
        "removed": len(removed),
        "kept": len(ordered) - len(removed),
        "sample": removed[:20],
    }


def _capture_state() -> dict[str, Any]:
    active = STORE.active()
    active_at = STORE.active_at() or ""
    # The Java relay parses `token` as a long and triggers a capture when it
    # changes. Emit epoch-milliseconds (monotonic per scan) plus the raw ISO in
    # `tokenIso`; a string token was always -1 in the app, so scan-to-capture
    # never fired.
    token = 0
    if active_at:
        try:
            token = int(datetime.fromisoformat(active_at).timestamp() * 1000)
        except (TypeError, ValueError):
            token = 0
    return {
        "token": token,
        "tokenIso": active_at,
        "barcode": active,
        "item_id": active,
        "active": bool(active),
    }


@app.get("/api/capture")
def capture_state() -> dict[str, Any]:
    """The Android relay polls this; ``token`` changes when a new part is scanned."""
    return _capture_state()


@app.post("/api/capture")
def capture_force(payload: dict[str, Any] | None = Body(default=None)) -> Any:
    active = normalize_barcode((payload or {}).get("barcode")) or STORE.active()
    if not active:
        return JSONResponse({"error": "no active barcode"}, status_code=409)
    # Force a fresh token even when re-triggering the same part.
    STORE.clear_active()
    STORE.activate(active)
    return _capture_state()


# --------------------------------------------------------------------------- #
# Logging + diagnostics + manual rescue (admin)
# --------------------------------------------------------------------------- #
def _age_seconds(value: Any) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, time.time() - datetime.fromisoformat(str(value)).timestamp())
    except (TypeError, ValueError):
        return None


def _diag_summary() -> dict[str, Any]:
    stale_after = float(os.environ.get("PIPELINE_STUCK_SECONDS", "180"))
    snapshot = STORE.snapshot()
    items = snapshot.get("items") or {}
    frame_total = done = queued = running = errored = 0
    stuck: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    stage_errors: list[dict[str, Any]] = []
    shared: dict[str, list[str]] = {}
    over_capacity: list[dict[str, Any]] = []
    for barcode, item in items.items():
        distinct = 0
        for frame in item.get("frames", []):
            frame_total += 1
            stage = frame.get("stage") or {}
            status = str(stage.get("status") or "")
            sid = str(stage.get("id") or "")
            if status == "done":
                done += 1
                if not frame.get("supersededBy"):
                    distinct += 1
                if sid:
                    directory = CLEANUP_ROOT / sid
                    for art in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
                        if not (directory / art).is_file():
                            missing.append({"barcode": barcode, "frameId": frame.get("frameId"), "stageId": sid, "missing": art})
                            break
            elif status == "queued":
                queued += 1
            elif status == "running":
                running += 1
            elif status == "error":
                errored += 1
                stage_errors.append(
                    {
                        "barcode": barcode,
                        "frameId": frame.get("frameId"),
                        "stageId": sid,
                        "error": str(stage.get("error") or "")[:300],
                    }
                )
            if status in ("queued", "running"):
                age = _age_seconds(stage.get("startedAt") or stage.get("queuedAt") or frame.get("created"))
                if age is not None and age > stale_after:
                    stuck.append(
                        {
                            "barcode": barcode,
                            "frameId": frame.get("frameId"),
                            "stageId": sid,
                            "status": status,
                            "ageSeconds": round(age),
                        }
                    )
            if sid:
                shared.setdefault(sid, []).append(f"{barcode}/{frame.get('frameId')}")
        if distinct > MAX_PHOTOS:
            over_capacity.append({"barcode": barcode, "distinct": distinct, "max": MAX_PHOTOS})
    shared_conflicts = [{"stageId": sid, "frames": refs} for sid, refs in shared.items() if len(refs) > 1]
    problems = (
        [{"type": "stuck", **entry} for entry in stuck]
        + [{"type": "missing-artifact", **entry} for entry in missing]
        + [{"type": "stage-error", **entry} for entry in stage_errors]
        + [{"type": "shared-stage", **entry} for entry in shared_conflicts]
        + [{"type": "over-capacity", **entry} for entry in over_capacity]
    )
    return {
        "ok": True,
        "generatedAt": pipelog.now_iso(),
        "active": STORE.active(),
        "activeAt": STORE.active_at(),
        "counts": {
            "items": len(items),
            "frames": frame_total,
            "done": done,
            "queued": queued,
            "running": running,
            "error": errored,
            "queueDepth": QUEUE.jobs.qsize(),
        },
        "problems": problems,
        "problemCount": len(problems),
        "sessions": SESSIONS.guard,
        "logPath": str(LOG.path),
        "recent": LOG.recent_errors(20),
    }


@app.get("/api/logs")
def api_logs(
    limit: int = 200,
    level: str = "",
    stage: str = "",
    barcode: str = "",
    since: str = "",
):
    events = LOG.tail(limit=limit, min_level=level, stage=stage, barcode=barcode, since=since)
    return {"events": events, "count": len(events), "path": str(LOG.path), "reqId": pipelog.get_req_id()}


@app.post("/api/log")
def api_log(payload: dict[str, Any] | None = Body(default=None)):
    body = payload or {}
    stage = str(body.get("stage") or "client")
    event = str(body.get("event") or "event")
    level = str(body.get("level") or "info")
    fields = {key: value for key, value in body.items() if key not in ("stage", "event", "level")}
    LOG.log(stage, event, level=level, **fields)
    return {"ok": True, "reqId": pipelog.get_req_id()}


@app.get("/api/diag/summary")
def diag_summary():
    return _diag_summary()


@app.get("/api/admin/status")
def admin_status(
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    return _diag_summary()


@app.post("/api/admin/decision")
def admin_decision(
    payload: dict[str, Any] | None = Body(default=None),
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    body = payload or {}
    barcode = str(body.get("barcode") or "")
    frame_id = str(body.get("frameId") or "")
    decision = str(body.get("decision") or "").strip().lower()
    if decision not in ("approved", "rejected", "held", ""):
        return JSONResponse({"error": "decision must be approved/rejected/held"}, status_code=400)
    frame = STORE.update_frame(
        barcode,
        frame_id,
        decision=decision,
        decidedAt=datetime.now(timezone.utc).isoformat() if decision else None,
        note=str(body.get("note") or "manual override"),
    )
    if frame is None:
        return JSONResponse({"error": "unknown frame"}, status_code=404)
    LOG.log("admin", "force-decision", level="warning", barcode=barcode, frameId=frame_id, decision=decision)
    _trace({"event": "override-decision", "level": "warning", "barcode": barcode, "frameId": frame_id, "decision": decision})
    return {"frame": frame}


@app.post("/api/admin/stage-done")
def admin_stage_done(
    payload: dict[str, Any] | None = Body(default=None),
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    body = payload or {}
    barcode = str(body.get("barcode") or "")
    frame_id = str(body.get("frameId") or "")
    stage = body.get("stage")
    if not isinstance(stage, dict) or not stage.get("id"):
        return JSONResponse({"error": "stage payload with id required"}, status_code=422)
    stage = {**stage, "status": str(stage.get("status") or "done")}
    frame = STORE.update_frame(barcode, frame_id, stage=stage)
    if frame is None:
        return JSONResponse({"error": "unknown frame"}, status_code=404)
    LOG.log("admin", "force-stage-done", level="warning", barcode=barcode, frameId=frame_id, stageId=stage.get("id"))
    return {"frame": frame}


@app.post("/api/admin/requeue")
def admin_requeue(
    payload: dict[str, Any] | None = Body(default=None),
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    body = payload or {}
    barcode = normalize_barcode(body.get("barcode"))
    frame_id = str(body.get("frameId") or "").strip()
    include_all = bool(body.get("all"))
    targets: list[tuple[str, str]] = []
    for key, item in (STORE.snapshot().get("items") or {}).items():
        if barcode and normalize_barcode(key) != barcode:
            continue
        for frame in item.get("frames", []):
            fid = str(frame.get("frameId") or "")
            if frame_id and fid != frame_id:
                continue
            status = str((frame.get("stage") or {}).get("status") or "")
            if include_all or status in ("queued", "running", "error"):
                targets.append((key, fid))
    queued: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    for key, fid in targets:
        result = _queue_restage(key, fid)
        if result is None:
            failed.append({"barcode": key, "frameId": fid, "reason": "source frame missing"})
        else:
            queued.append({"barcode": key, "frameId": fid, "stageId": result["stageId"]})
    LOG.log("admin", "requeue", level="warning", barcode=barcode or None, queued=len(queued), failed=len(failed))
    return {"ok": True, "queued": queued, "failed": failed}


@app.post("/api/admin/relay")
def admin_relay(
    payload: dict[str, Any] | None = Body(default=None),
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    body = payload or {}
    barcode = str(body.get("barcode") or "")
    ids = [str(value) for value in (body.get("frameIds") or [])]
    entry = CURATION.mark_relayed(barcode, ids)
    LOG.log("admin", "force-relay", level="warning", barcode=barcode, frameIds=ids)
    return {"ok": True, "relayedFrameIds": entry.get("relayedFrameIds"), "relayedAt": entry.get("relayedAt")}


@app.post("/api/admin/adopt")
def admin_adopt(
    payload: dict[str, Any] | None = Body(default=None),
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    body = payload or {}
    barcode = normalize_barcode(body.get("barcode")) or STORE.active()
    if not barcode:
        return JSONResponse({"error": "barcode required"}, status_code=400)
    STORE.clear_active()
    STORE.activate(barcode)
    LOG.log("admin", "adopt", level="warning", barcode=barcode)
    return _capture_state()


@app.post("/api/admin/clear-session")
def admin_clear_session(
    payload: dict[str, Any] | None = Body(default=None),
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    session_id = str((payload or {}).get("sessionId") or "")
    if not session_id:
        return JSONResponse({"error": "sessionId required"}, status_code=400)
    ok = SESSIONS.delete(session_id)
    LOG.log("admin", "clear-session", level="warning", sessionId=session_id, deleted=bool(ok))
    return {"ok": bool(ok), "sessionId": session_id}


@app.post("/api/admin/recover/{barcode}")
def admin_recover(
    barcode: str,
    x_requested_with: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    if not _admin_ok(x_requested_with, x_admin_token):
        return JSONResponse({"error": "override requires X-Requested-With: photopipeline"}, status_code=403)
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    requeued: list[str] = []
    for frame in data.get("frames", []):
        status = str((frame.get("stage") or {}).get("status") or "")
        fid = str(frame.get("frameId") or "")
        if status in ("queued", "running", "error") and fid:
            if _queue_restage(barcode, fid):
                requeued.append(fid)
    CURATION.clear_relayed(barcode)
    LOG.log("admin", "recover", level="warning", barcode=barcode, requeued=len(requeued))
    return {"ok": True, "barcode": barcode, "requeued": requeued, "active": STORE.active()}


def _latest_birthmark_report() -> Path:
    reports_dir = BASE.parent / "reports"
    candidates = [p for p in reports_dir.glob("birthmark-*") if p.is_dir()]
    if not candidates:
        return reports_dir / "birthmark-2026-12-14"
    return max(candidates, key=lambda p: (p.name, p.stat().st_mtime))


BIRTHMARK_REPORT = Path(
    os.environ.get(
        "PIPELINE_BIRTHMARK_REPORT",
        str(_latest_birthmark_report()),
    )
).resolve()
GOLD_FEEDBACK = Path(
    os.environ.get(
        "PIPELINE_GOLD_FEEDBACK",
        BASE.parent / "gold-set" / "feedback.json",
    )
).resolve()
GOLD_FEEDBACK_LOCK = threading.Lock()


def _read_gold_feedback() -> dict[str, Any]:
    if not GOLD_FEEDBACK.is_file():
        return {"updated_at": None, "items": {}}
    try:
        data = json.loads(GOLD_FEEDBACK.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"updated_at": None, "items": {}}
    if isinstance(data, dict) and isinstance(data.get("items"), dict):
        return data
    if isinstance(data, dict):
        return {"updated_at": None, "items": data}
    return {"updated_at": None, "items": {}}


@app.get("/api/birthmark/feedback")
def get_birthmark_feedback():
    return _read_gold_feedback()


@app.post("/api/birthmark/feedback")
def save_birthmark_feedback(payload: dict[str, Any] | None = Body(default=None)):
    body = dict(payload or {})
    tag = str(body.get("tag") or "").strip()
    if not tag:
        return JSONResponse({"error": "tag is required"}, status_code=400)
    allowed = (
        "marked",
        "comment",
        "bucket",
        "category",
        "expected_mode",
        "actual_mode",
        "state",
        "score",
        "area_pct",
        "product_delta_mean",
        "model",
        "closeup_guard",
        "fallback",
    )
    with GOLD_FEEDBACK_LOCK:
        data = _read_gold_feedback()
        items = dict(data.get("items") or {})
        existing = dict(items.get(tag) or {})
        for key in allowed:
            if key in body:
                existing[key] = body[key]
        existing["tag"] = tag
        existing["updated_at"] = datetime.now(timezone.utc).isoformat()
        items[tag] = existing
        now = datetime.now(timezone.utc).isoformat()
        GOLD_FEEDBACK.parent.mkdir(parents=True, exist_ok=True)
        tmp = GOLD_FEEDBACK.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"updated_at": now, "items": items}, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, GOLD_FEEDBACK)
    return {"ok": True, "item": existing}


if BIRTHMARK_REPORT.is_dir():

    @app.get("/birthmark")
    def birthmark_redirect():
        return RedirectResponse("/birthmark/")

    app.mount(
        "/birthmark",
        StaticFiles(directory=str(BIRTHMARK_REPORT), html=True),
        name="birthmark-report",
    )

app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT)


