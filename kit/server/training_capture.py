"""Continuously snapshot every photo into one training folder.

A lightweight background watcher (started from the FastAPI startup hook) reads
the live ``data/items.json`` and keeps ``<install>/training/all-photos`` in sync
with the main server:

  * copies (or hardlinks) each frame's raw/original upload as
    ``<barcode>__<frame>__orig.<ext>``, and
  * copies each staged frame's ``cleanup/<stageId>/cleaned.png`` as
    ``<barcode>__<frame>__clean.png`` when it exists,
  * regenerates ``manifest.csv`` (barcode, frame, snap time, status/mode,
    metrics, file names).

This runs on the *main server* from its own data, so training data is captured
whether or not the phone relay staged a frame. It is pure I/O (no rembg) and
best-effort: any error is swallowed so it can never affect uploads/staging.

Env:
  PIPELINE_TRAINING_AUTO=0        disable the watcher (default on)
  PIPELINE_TRAINING_DIR=<dir>     override the output folder
  PIPELINE_TRAINING_INTERVAL=20   seconds between passes
  PIPELINE_TRAINING_LINK=0        copy bytes instead of hardlinking
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
FIELDS = [
    "barcode",
    "frameId",
    "received",
    "stageStatus",
    "mode",
    "requestedMode",
    "stageId",
    "original",
    "cleaned",
    "product_delta_max",
    "width",
    "height",
]

_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STATE: dict[str, float] = {}


def _safe(text: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(text))
    return keep or "x"


def _place(src: Path, dest: Path, link: bool) -> None:
    """Create/refresh dest from src if src is newer or dest is missing."""
    try:
        if dest.exists():
            dstat = dest.stat()
            sstat = src.stat()
            if sstat.st_size == dstat.st_size and int(sstat.st_mtime) <= int(dstat.st_mtime):
                return
            dest.unlink()
        dest.parent.mkdir(parents=True, exist_ok=True)
        if link:
            try:
                os.link(src, dest)
                return
            except OSError:
                pass
        shutil.copy2(src, dest)
    except OSError:
        pass


def capture_once(items_path: Path, training_dir: Path, link: bool = True) -> dict:
    if not items_path.is_file():
        return {"frames": 0, "orig": 0, "clean": 0, "missing_orig": 0, "missing_clean": 0}
    try:
        payload = json.loads(items_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"frames": 0, "orig": 0, "clean": 0, "missing_orig": 0, "missing_clean": 0}

    items = payload.get("items") if isinstance(payload, dict) else payload
    items_iter = items.values() if isinstance(items, dict) else (items or [])
    root = items_path.parent.parent
    storage = root / "storage"
    cleanup = root / "cleanup"

    training_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    counts = {
        "frames": 0,
        "orig": 0,
        "clean": 0,
        "missing_orig": 0,
        "missing_clean": 0,
        "orphan_orig": 0,
        "orphan_clean": 0,
    }
    referenced_orig: set[str] = set()
    referenced_stage: set[str] = set()

    for item in items_iter:
        barcode = str(item.get("barcode") or item.get("partNumber") or "")
        for frame in item.get("frames") or []:
            counts["frames"] += 1
            frame_id = str(frame.get("frameId") or "?")
            stage = frame.get("stage") or {}
            stage_id = str(stage.get("id") or "")
            if stage_id:
                referenced_stage.add(stage_id)
            status = str(stage.get("status") or "")
            metrics = stage.get("metrics") or {}
            base = f"{_safe(barcode)}__{_safe(frame_id)}"

            orig_name = ""
            orig_src = Path(str(frame.get("path") or "")) if frame.get("path") else None
            if orig_src is not None:
                try:
                    referenced_orig.add(str(orig_src.resolve()))
                except OSError:
                    pass
            if orig_src and orig_src.is_file():
                suffix = orig_src.suffix.lower() if orig_src.suffix.lower() in IMAGE_SUFFIXES else ".jpg"
                orig_name = f"{base}__orig{suffix}"
                _place(orig_src, training_dir / orig_name, link)
                counts["orig"] += 1
            else:
                counts["missing_orig"] += 1

            clean_name = ""
            if stage_id and status == "done":
                clean_src = cleanup / stage_id / "cleaned.png"
                if clean_src.is_file():
                    clean_name = f"{base}__clean.png"
                    _place(clean_src, training_dir / clean_name, link)
                    counts["clean"] += 1
                else:
                    counts["missing_clean"] += 1
            elif stage_id:
                counts["missing_clean"] += 1

            rows.append(
                {
                    "barcode": barcode,
                    "frameId": frame_id,
                    "received": frame.get("received") or "",
                    "stageStatus": status,
                    "mode": stage.get("mode") or "",
                    "requestedMode": stage.get("requestedMode") or "",
                    "stageId": stage_id,
                    "original": orig_name,
                    "cleaned": clean_name,
                    "product_delta_max": metrics.get("product_delta_max", ""),
                    "width": metrics.get("width", ""),
                    "height": metrics.get("height", ""),
                }
            )

    # Orphan raws in storage that no frame references, and cleaned images whose
    # frame is gone: include them too so the folder holds every photo the server
    # has seen, not just the ones still attached to an item.
    if storage.is_dir():
        for src in storage.iterdir():
            try:
                if not src.is_file() or src.suffix.lower() not in IMAGE_SUFFIXES:
                    continue
                if str(src.resolve()) in referenced_orig:
                    continue
            except OSError:
                continue
            dest_name = f"orphan__{_safe(src.stem)}{src.suffix.lower()}"
            _place(src, training_dir / dest_name, link)
            counts["orig"] += 1
            counts["orphan_orig"] += 1
            rows.append(
                {
                    "barcode": "ORPHAN",
                    "frameId": src.name,
                    "received": "",
                    "stageStatus": "unassigned",
                    "mode": "",
                    "requestedMode": "",
                    "stageId": "",
                    "original": dest_name,
                    "cleaned": "",
                    "product_delta_max": "",
                    "width": "",
                    "height": "",
                }
            )
    if cleanup.is_dir():
        for directory in cleanup.iterdir():
            try:
                if not directory.is_dir() or directory.name in referenced_stage:
                    continue
                clean_src = directory / "cleaned.png"
                if not clean_src.is_file():
                    continue
            except OSError:
                continue
            dest_name = f"orphan__{_safe(directory.name)}__clean.png"
            _place(clean_src, training_dir / dest_name, link)
            counts["clean"] += 1
            counts["orphan_clean"] += 1
            rows.append(
                {
                    "barcode": "ORPHAN",
                    "frameId": directory.name,
                    "received": "",
                    "stageStatus": "orphan",
                    "mode": "",
                    "requestedMode": "",
                    "stageId": directory.name,
                    "original": "",
                    "cleaned": dest_name,
                    "product_delta_max": "",
                    "width": "",
                    "height": "",
                }
            )

    manifest = training_dir / "manifest.csv"
    try:
        tmp = training_dir / "manifest.csv.tmp"
        with tmp.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp, manifest)
    except OSError:
        pass
    return counts


def start_watcher(items_path: Path) -> threading.Thread | None:
    global _THREAD
    if os.environ.get("PIPELINE_TRAINING_AUTO", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    training_dir = Path(
        os.environ.get("PIPELINE_TRAINING_DIR")
        or (items_path.parent.parent / "training" / "all-photos")
    ).resolve()
    try:
        interval = max(5.0, float(os.environ.get("PIPELINE_TRAINING_INTERVAL", "20")))
    except ValueError:
        interval = 20.0
    link = os.environ.get("PIPELINE_TRAINING_LINK", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )

    def _loop() -> None:
        while True:
            try:
                with _LOCK:
                    _STATE.update(capture_once(items_path, training_dir, link=link))
                    _STATE["at"] = datetime.now().timestamp()
            except Exception:  # noqa: BLE001 - never let the watcher die
                pass
            threading.Event().wait(interval)

    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return _THREAD
        _THREAD = threading.Thread(target=_loop, name="training-capture", daemon=True)
        _THREAD.start()
    return _THREAD
