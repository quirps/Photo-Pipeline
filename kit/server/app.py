import hashlib
import json
import os
import re
import shutil
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import base64

from fastapi import Body, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from batch import BatchStore, StageQueue, new_stage_id, normalize_barcode
from blur import sharpness
from focus import assess as assess_focus
from judge import JudgeError, analyze_condition_text, config_summary, judge_item
from partmeta import PartMetaQueue

BASE = Path(__file__).resolve().parent
STORAGE = Path(os.environ.get("PIPELINE_STORAGE", BASE / "storage")).resolve()
CLEANUP_ROOT = Path(os.environ.get("PIPELINE_CLEANUP_ROOT", BASE.parent / "cleanup")).resolve()
DATA_ROOT = Path(os.environ.get("PIPELINE_DATA_ROOT", STORAGE.parent / "data")).resolve()
THRESHOLD = float(os.environ.get("PIPELINE_BLUR_THRESHOLD", "100"))
STAGE_WORKERS = max(1, int(os.environ.get("PIPELINE_STAGE_WORKERS", "2")))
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
STORAGE.mkdir(parents=True, exist_ok=True)
CLEANUP_ROOT.mkdir(parents=True, exist_ok=True)
DATA_ROOT.mkdir(parents=True, exist_ok=True)
PART_META_ROOT.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Photo Pipeline", version="0.3.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
STORE = BatchStore(DATA_ROOT)
QUEUE = StageQueue(STORE, CLEANUP_ROOT, workers=STAGE_WORKERS)
META_QUEUE = PartMetaQueue(
    STORE,
    PART_META_ROOT,
    STATION_ORIGIN,
    STATION_COOKIE_FILE,
    STATION_COOKIE,
) if PART_META_ENABLED else None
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


def ingest_frame(path: Path, barcode: str | None, fast: bool = False) -> dict[str, Any]:
    started = time.perf_counter()
    item_key = normalize_barcode(barcode or STORE.active())
    received = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    if not item_key:
        result = dict(record(path))
        result["timings"] = {"ingestMs": round((time.perf_counter() - started) * 1000, 1)}
        return result

    stat = path.stat()
    stamp_iso = datetime.now(timezone.utc).isoformat()
    STORE.activate(item_key)
    ensure_part_meta(item_key)
    frame = STORE.add_frame(
        item_key,
        {
            "name": path.name,
            "path": str(path),
            "url": f"/photos/{path.name}",
            "focus": None,
            "verdict": "pending",
            "size": stat.st_size,
            "received": received,
        },
    )
    stage_id = new_stage_id(item_key, frame["frameId"])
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
    if fast:
        def quick_focus() -> None:
            try:
                score = sharpness(path)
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
            "name": path.name,
            "url": f"/photos/{path.name}",
            "sharpness": None,
            "verdict": "pending",
            "focus": None,
            "size": stat.st_size,
            "received": received,
        }
    else:
        try:
            result = record(path)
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
        "stageStatus": "queued",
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


@app.get("/api/info")
def info() -> dict[str, Any]:
    ip = local_ip()
    return {
        "lan_ip": ip,
        "port": PORT,
        "threshold": THRESHOLD,
        "upload": f"http://{ip}:{PORT}/upload",
        "auth_required": bool(TOKEN),
        "active_barcode": STORE.active(),
        "active_at": STORE.active_at(),
    }


@app.post("/upload")
async def upload(
    file: UploadFile = File(...),
    barcode: str | None = Form(default=None),
    fast: bool = Form(default=False),
    x_pipeline_token: str | None = Header(default=None),
    x_pipeline_barcode: str | None = Header(default=None),
    x_pipeline_fast: str | None = Header(default=None),
):
    started = time.perf_counter()
    if TOKEN and x_pipeline_token != TOKEN:
        return JSONResponse(
            {"error": "missing or invalid X-Pipeline-Token"}, status_code=401
        )
    fast = bool(fast) or (x_pipeline_fast or "").strip() in ("1", "true", "yes")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    raw_suffix = Path(file.filename or "").suffix
    suffix = "".join(ch for ch in raw_suffix if ch.isalnum() or ch == ".")[:10] or ".jpg"
    path = STORAGE / f"{stamp}{suffix}"
    with path.open("wb") as handle:
        while chunk := await file.read(1 << 20):
            handle.write(chunk)
    save_ms = round((time.perf_counter() - started) * 1000, 1)
    try:
        result = ingest_frame(path, barcode or x_pipeline_barcode, fast=fast)
    except ValueError as exc:
        path.unlink(missing_ok=True)
        return JSONResponse({"error": str(exc)}, status_code=422)
    timings = result.get("timings") or {}
    timings["saveMs"] = save_ms
    timings["totalMs"] = round((time.perf_counter() - started) * 1000, 1)
    result["timings"] = timings
    return JSONResponse(result)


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
    return STORE.list_items()


@app.get("/api/items/{barcode}")
def item(barcode: str):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return data


@app.post("/api/items/active")
def activate_item(payload: dict[str, Any] | None = Body(default=None)):
    try:
        data = STORE.activate(str((payload or {}).get("barcode") or ""))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    ensure_part_meta(data["barcode"])
    data = STORE.get(data["barcode"]) or data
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
    return {"frame": frame}


@app.post("/api/items/{barcode}/frames/{frame_id}/restage")
def restage_frame(barcode: str, frame_id: str):
    data = STORE.get(barcode)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    frame = next((entry for entry in data["frames"] if entry.get("frameId") == frame_id), None)
    if frame is None:
        return JSONResponse({"error": "frame not found"}, status_code=404)
    source = Path(str(frame.get("path") or ""))
    if not source.is_file():
        return JSONResponse({"error": "source frame missing"}, status_code=404)
    stage_id = new_stage_id(barcode, frame_id)
    STORE.update_frame(
        barcode,
        frame_id,
        stage={"status": "queued", "id": stage_id, "queuedAt": datetime.now(timezone.utc).isoformat()},
        decision=None,
    )
    QUEUE.submit(
        {"barcode": barcode, "frameId": frame_id, "path": str(source), "stageId": stage_id}
    )
    return {"frameId": frame_id, "stageId": stage_id, "status": "queued"}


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
    if old_stage.get("status") in ("done", "error") and old_stage.get("id"):
        directory = cleanup_dir(str(old_stage["id"]))
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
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
        stage_id = stage.get("id")
        if not stage_id:
            continue
        url = f"/cleanup/{stage_id}/cleaned.png"
        preview = f"/cleanup/{stage_id}/cleaned-preview.jpg"
        metrics = stage.get("metrics") or {}
        images.append(
            {
                "frameId": frame.get("frameId"),
                "order": frame.get("order"),
                "id": stage_id,
                "url": url,
                "absoluteUrl": base + url,
                "preview": preview,
                "previewAbsoluteUrl": base + preview,
                "width": metrics.get("width"),
                "height": metrics.get("height"),
                "received": frame.get("received"),
                "rule": (stage.get("rule") or {}).get("verdict"),
                "stageMs": stage.get("stageMs"),
                "writeMs": stage.get("writeMs"),
                "stageStartedAt": stage.get("startedAt"),
                "stageUpdatedAt": stage.get("updated"),
                "fast": stage.get("fast", False),
            }
        )
    images.sort(key=lambda entry: entry.get("order") or 0)
    return {
        "barcode": data.get("barcode"),
        "partNumber": data.get("partNumber") or data.get("barcode"),
        "count": len(images),
        "images": images,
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
                "stage": {"id": stage.get("id"), "status": stage.get("status")},
            }
        )
    frames.sort(key=lambda entry: entry.get("order") or 0)
    return {
        "barcode": data.get("barcode"),
        "partNumber": data.get("partNumber") or data.get("barcode"),
        "frames": frames,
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


app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=PORT)


