"""Export every pipeline photo into one folder for training.

Reads the live store (``data/items.json``) and copies, into a single output
folder:

  * every frame's original/raw upload (role ``orig``), and
  * every staged frame's cleaned result (role ``clean``) when it exists.

A ``manifest.csv`` in the same folder pairs the files with their barcode,
frame, snap time, stage status/mode and metrics, so the data is usable for
before/after (background-removal) training. Everything the main server knows
about is included, including frames still ``queued`` (original only) - this
does not depend on the phone/relay having staged them.

Usage (from the install root):
  venv\\Scripts\\python.exe kit\\tools\\export_dataset.py
  venv\\Scripts\\python.exe kit\\tools\\export_dataset.py --out training\\my-set

Defaults derive roots from PIPELINE_* env vars or the repo layout, and write a
timestamped folder under ``<install>\\training\\dataset-<stamp>``.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def _repo_root() -> Path:
    # kit/tools/export_dataset.py -> repo root
    return Path(__file__).resolve().parents[2]


def _resolve(arg: str | None, env: str, default: Path) -> Path:
    if arg:
        return Path(arg).resolve()
    value = os.environ.get(env)
    if value:
        return Path(value).resolve()
    return default.resolve()


def _safe(text: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(text))
    return keep or "x"


def _link_or_copy(src: Path, dest: Path) -> None:
    if dest.exists():
        dest.unlink()
    try:
        os.link(src, dest)  # cheap same-volume snapshot
    except OSError:
        shutil.copy2(src, dest)


def export(data: Path, storage: Path, cleanup: Path, out: Path, hardlink: bool) -> dict:
    items_path = data / "items.json"
    payload = json.loads(items_path.read_text(encoding="utf-8"))
    items = payload.get("items") if isinstance(payload, dict) else payload
    if isinstance(items, dict):
        items_iter = items.values()
    else:
        items_iter = items or []

    out.mkdir(parents=True, exist_ok=True)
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

            orig_src = Path(str(frame.get("path") or "")) if frame.get("path") else None
            if orig_src is not None:
                try:
                    referenced_orig.add(str(orig_src.resolve()))
                except OSError:
                    pass
            orig_name = ""
            if orig_src and orig_src.is_file():
                suffix = orig_src.suffix.lower() if orig_src.suffix.lower() in IMAGE_SUFFIXES else ".jpg"
                orig_name = f"{base}__orig{suffix}"
                dest = out / orig_name
                _link_or_copy(orig_src, dest) if hardlink else shutil.copy2(orig_src, dest)
                counts["orig"] += 1
            else:
                counts["missing_orig"] += 1

            clean_name = ""
            if stage_id and status == "done":
                clean_src = cleanup / stage_id / "cleaned.png"
                if clean_src.is_file():
                    clean_name = f"{base}__clean.png"
                    dest = out / clean_name
                    _link_or_copy(clean_src, dest) if hardlink else shutil.copy2(clean_src, dest)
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

    # Orphan raws in storage and cleaned images whose frame is gone: include the
    # photos the server has seen but no longer references.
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
            dest = out / dest_name
            _link_or_copy(src, dest) if hardlink else shutil.copy2(src, dest)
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
            dest = out / dest_name
            _link_or_copy(clean_src, dest) if hardlink else shutil.copy2(clean_src, dest)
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

    manifest = out / "manifest.csv"
    with manifest.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) if rows else [
            "barcode", "frameId", "received", "stageStatus", "mode", "requestedMode",
            "stageId", "original", "cleaned", "product_delta_max", "width", "height",
        ])
        writer.writeheader()
        writer.writerows(rows)

    return {"out": str(out), "manifest": str(manifest), **counts}


def main() -> int:
    root = _repo_root()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    parser = argparse.ArgumentParser(description="Export all pipeline photos into one training folder.")
    parser.add_argument("--data", default=None, help="dir containing items.json")
    parser.add_argument("--storage", default=None, help="raw uploads dir")
    parser.add_argument("--cleanup", default=None, help="staged artifacts dir")
    parser.add_argument("--out", default=None, help="output folder (default training/dataset-<stamp>)")
    parser.add_argument("--copy", action="store_true", help="copy bytes instead of hardlinking")
    args = parser.parse_args()

    data = _resolve(args.data, "PIPELINE_DATA_ROOT", root / "data")
    storage = _resolve(args.storage, "PIPELINE_STORAGE", root / "storage")
    cleanup = _resolve(args.cleanup, "PIPELINE_CLEANUP_ROOT", root / "cleanup")
    out = Path(args.out).resolve() if args.out else root / "training" / f"dataset-{stamp}"

    if not (data / "items.json").is_file():
        print(f"ERROR: no items.json in {data}", file=sys.stderr)
        return 2
    summary = export(data, storage, cleanup, out, hardlink=not args.copy)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
