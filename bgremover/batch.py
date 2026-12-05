"""Batch runner: discover, remove, write deliverables, report progress.

Guarantees:
* deterministic input order (natural path order by default);
* zero-padded output names that keep that order on disk;
* each deliverable keeps the source file's mtime and atime;
* one bad image never stops the batch.
"""

from __future__ import annotations

import csv
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import cv2

from . import engine
from .engine import IMAGE_EXTS

JOB_PREFIX = ".bgremover"
MANIFEST_CSV = "bgremover-manifest.csv"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def job_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"{stamp}-{os.getpid() % 1000:03d}"


def natural_key(value: str) -> list:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", value)]


@dataclass
class BatchOptions:
    input_dir: Path
    out_dir: Path
    masks_dir: Path | None = None
    backend: str = "auto"
    fmt: str = "png"
    order: str = "natural"
    layout: str = "flat"
    limit: int = 0
    dilate: int = 4
    feather: float = 1.5
    overwrite: bool = True
    job_id: str = field(default_factory=job_id)


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def collect_images(input_dir: Path, out_dir: Path, order: str = "natural") -> list[Path]:
    files = [
        path
        for path in input_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in IMAGE_EXTS
    ]
    if _inside(out_dir, input_dir):
        files = [path for path in files if not _inside(path, out_dir)]

    def rel(path: Path) -> str:
        return path.relative_to(input_dir).as_posix()

    if order == "mtime":
        files.sort(key=lambda p: (p.stat().st_mtime, natural_key(rel(p))))
    elif order == "name":
        files.sort(key=lambda p: natural_key(rel(p).lower()))
    else:
        files.sort(key=lambda p: natural_key(rel(p)))
    return files


def find_mask(masks_dir: Path | None, stem: str) -> Path | None:
    if masks_dir is None:
        return None
    for ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        candidate = masks_dir / (stem + ext)
        if candidate.is_file():
            return candidate
    return None


def _deliverable_name(index: int, stem: str, suffix: str, fmt: str) -> str:
    if fmt == "png":
        ext = ".png"
    elif fmt == "jpg":
        ext = ".jpg"
    else:
        ext = suffix.lower() or ".png"
    return f"{index:05d}__{engine.safe_stem(stem)}{ext}"


def write_deliverable(path: Path, image, fmt: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() in (".jpg", ".jpeg"):
        ok = cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    else:
        ok = cv2.imwrite(str(path), image)
    if not ok:
        raise OSError(f"could not write {path}")


def _emit(callback: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
    if callback is None:
        return
    try:
        callback(event)
    except Exception:  # noqa: BLE001 - progress must never kill the batch
        pass


def run_batch(
    options: BatchOptions,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    input_dir = options.input_dir.expanduser().resolve()
    out_dir = options.out_dir.expanduser().resolve()
    if not input_dir.is_dir():
        raise engine.EngineError(f"input folder not found: {input_dir}")
    if out_dir == input_dir:
        raise engine.EngineError("output folder must differ from the input folder")
    masks_dir = options.masks_dir.expanduser().resolve() if options.masks_dir else None
    if masks_dir is not None and not masks_dir.is_dir():
        raise engine.EngineError(f"mask folder not found: {masks_dir}")

    out_dir.mkdir(parents=True, exist_ok=True)
    state_root = out_dir / JOB_PREFIX / options.job_id
    state_root.mkdir(parents=True, exist_ok=True)

    paths = collect_images(input_dir, out_dir, options.order)
    if options.limit > 0:
        paths = paths[: options.limit]

    started = time.time()
    summary: dict[str, Any] = {
        "job_id": options.job_id,
        "created": now_iso(),
        "input": str(input_dir),
        "out": str(out_dir),
        "state": str(state_root),
        "backend": options.backend,
        "format": options.fmt,
        "order": options.order,
        "layout": options.layout,
        "total": len(paths),
        "ok": 0,
        "warn": 0,
        "error": 0,
        "items": [],
    }
    _emit(
        on_event,
        {
            "type": "start",
            "job_id": options.job_id,
            "total": len(paths),
            "input": str(input_dir),
            "out": str(out_dir),
            "state": str(state_root),
            "backend": options.backend,
            "order": options.order,
        },
    )
    if not paths:
        _emit(on_event, {"type": "done", "summary": summary})
        _write_manifest(out_dir, state_root, summary)
        return summary

    used: set[str] = set()
    cancelled = False
    for index, path in enumerate(paths, 1):
        if should_cancel is not None and should_cancel():
            cancelled = True
            break
        item_started = time.time()
        base_id = f"{index:05d}-{engine.safe_stem(path.stem)}"
        item_id = base_id
        suffix = 2
        while item_id in used:
            item_id = f"{base_id}-{suffix}"
            suffix += 1
        used.add(item_id)
        item_state = state_root / item_id
        item_state.mkdir(parents=True, exist_ok=True)

        rel = path.relative_to(input_dir)
        if options.layout == "mirror":
            out_name = _deliverable_name(index, path.stem, path.suffix, options.fmt)
            out_path = out_dir / rel.parent / out_name
        else:
            out_path = out_dir / _deliverable_name(index, path.stem, path.suffix, options.fmt)

        meta: dict[str, Any] = {
            "id": item_id,
            "order": index,
            "source": str(path),
            "source_rel": rel.as_posix(),
            "source_mtime": None,
            "output": str(out_path),
            "output_mtime": None,
            "status": "running",
            "error": None,
            "edits": {"strokes": [], "regions": []},
        }
        _emit(
            on_event,
            {
                "type": "item_start",
                "index": index,
                "total": len(paths),
                "item": {"id": item_id, "name": path.name, "order": index},
            },
        )
        try:
            stat = path.stat()
            meta["source_mtime"] = stat.st_mtime
            meta["source_mtime_iso"] = datetime.fromtimestamp(
                stat.st_mtime, timezone.utc
            ).isoformat()
            meta["source_size"] = stat.st_size
            original_bytes = path.read_bytes()
            image = engine.read_image(path)

            mask_path = find_mask(masks_dir, path.stem)
            result = engine.stage_image(
                image,
                mask_path=str(mask_path) if mask_path else None,
                backend=options.backend,
                dilate=options.dilate,
                feather=options.feather,
                should_cancel=should_cancel,
            )
            result["auto_product"] = result["product"].copy()
            assessment = engine.assess(result)

            if options.fmt == "png" and result.get("cutout") is not None:
                engine.write_rgba_png(out_path, result["cutout"])
            else:
                write_deliverable(out_path, result["cleaned"], options.fmt)
            engine.copy_stat(path, out_path)
            if out_path.exists():
                meta["output_mtime"] = out_path.stat().st_mtime

            engine.save_artifacts(item_state, result, original_bytes, path.suffix)
            meta.update(
                {
                    "status": "ok" if assessment["level"] == "ok" else assessment["level"],
                    "mask_source": result.get("mask_source"),
                    "lasso_info": result.get("lasso_info"),
                    "background": result.get("background"),
                    "params": result.get("params"),
                    "metrics": result.get("metrics"),
                    "rule": result.get("rule"),
                    "hard_gate": result.get("hard_gate"),
                    "assessment": assessment,
                }
            )
            engine.write_result(item_state, _with_artifacts(meta))

            if assessment["level"] == "error":
                summary["error"] += 1
            elif assessment["level"] == "warn":
                summary["warn"] += 1
            else:
                summary["ok"] += 1
        except engine.StageCancelled:
            cancelled = True
            meta["status"] = "cancelled"
            meta["error"] = "cancelled"
            engine.write_result(item_state, _with_artifacts(meta))
            summary["items"].append(_summary_item(meta))
            break
        except Exception as exc:  # noqa: BLE001 - keep the batch alive
            meta["status"] = "error"
            meta["error"] = str(exc)
            summary["error"] += 1
            engine.write_result(item_state, _with_artifacts(meta))

        elapsed = time.time() - started
        average = elapsed / index
        meta["elapsed_seconds"] = round(elapsed, 2)
        summary["items"].append(_summary_item(meta))
        _emit(
            on_event,
            {
                "type": "item_done",
                "index": index,
                "total": len(paths),
                "elapsed": round(elapsed, 2),
                "eta": round(average * (len(paths) - index), 1),
                "item": _public_item(meta, options.job_id),
                "counts": {
                    "ok": summary["ok"],
                    "warn": summary["warn"],
                    "error": summary["error"],
                },
            },
        )

    summary["elapsed_seconds"] = round(time.time() - started, 1)
    summary["created_finished"] = now_iso()
    summary["cancelled"] = cancelled
    _write_manifest(out_dir, state_root, summary)
    _emit(on_event, {"type": "done", "summary": summary})
    return summary


def _with_artifacts(meta: dict[str, Any]) -> dict[str, Any]:
    meta["artifacts"] = list(engine.ARTIFACT_NAMES)
    return meta


def _summary_item(meta: dict[str, Any]) -> dict[str, Any]:
    metrics = meta.get("metrics") or {}
    return {
        "id": meta["id"],
        "order": meta["order"],
        "name": Path(meta["source"]).name,
        "source": meta.get("source"),
        "source_rel": meta.get("source_rel"),
        "output": meta.get("output"),
        "status": meta["status"],
        "error": meta.get("error"),
        "lasso_diff_score": metrics.get("lasso_diff_score"),
        "lasso_diff_level": metrics.get("lasso_diff_level"),
        "level": (meta.get("assessment") or {}).get("level", "error" if meta.get("error") else "ok"),
    }


def _public_item(meta: dict[str, Any], job_id_value: str) -> dict[str, Any]:
    updated = str(int(time.time() * 1000))
    output_name = Path(meta["output"]).name if meta.get("output") else None
    base = f"/api/jobs/{job_id_value}/items/{meta['id']}"
    artifacts = {
        name: f"{base}/artifact/{name}"
        for name in (meta.get("artifacts") or [])
    }
    return {
        "id": meta["id"],
        "order": meta["order"],
        "name": Path(meta["source"]).name if meta.get("source") else meta["id"],
        "source": meta.get("source"),
        "source_rel": meta.get("source_rel"),
        "source_mtime": meta.get("source_mtime"),
        "source_mtime_iso": meta.get("source_mtime_iso"),
        "output": meta.get("output"),
        "output_name": output_name,
        "output_mtime": meta.get("output_mtime"),
        "status": meta.get("status"),
        "error": meta.get("error"),
        "mask_source": meta.get("mask_source"),
        "lasso_info": meta.get("lasso_info"),
        "background": meta.get("background"),
        "params": meta.get("params"),
        "metrics": meta.get("metrics"),
        "rule": meta.get("rule"),
        "hard_gate": meta.get("hard_gate"),
        "assessment": meta.get("assessment"),
        "edits": meta.get("edits", {"strokes": [], "regions": []}),
        "accepted": bool(meta.get("accepted", False)),
        "artifacts": artifacts,
        "rev": updated,
        "updated": updated,
    }


def public_item(meta: dict[str, Any], job_id_value: str) -> dict[str, Any]:
    return _public_item(meta, job_id_value)


def _write_manifest(out_dir: Path, state_root: Path, summary: dict[str, Any]) -> None:
    (state_root / "manifest.json").write_text(
        json.dumps(summary, indent=2, default=str), encoding="utf-8"
    )
    rows = summary.get("items", [])
    with (out_dir / MANIFEST_CSV).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["order", "source", "output", "status", "lasso_score", "lasso_level", "error"]
        )
        for item in rows:
            writer.writerow(
                [
                    item.get("order"),
                    item.get("source_rel"),
                    Path(item["output"]).name if item.get("output") else "",
                    item.get("status"),
                    item.get("lasso_diff_score"),
                    item.get("lasso_diff_level"),
                    item.get("error") or "",
                ]
            )
