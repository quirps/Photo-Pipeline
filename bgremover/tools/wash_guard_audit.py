"""Audit the wash backdrop/product guard against real photos.

Runs ``wash_stage`` twice per image (guard off, then guard on) and reports how
much of the frame the guard kept from being replaced with paper. The guard-on
minus guard-off difference is the product the wash would otherwise have erased.

Outputs, per image, into ``--out`` (default ``.ai/harness/wash-guard/<stamp>``):

* ``NN_<stem>__off.png``  - old unconditional wash
* ``NN_<stem>__on.png``   - wash with the product guard
* ``NN_<stem>__guard.png``- original with guarded pixels tinted red
* ``audit.csv``           - per-image metrics

Usage (repo venv with rembg + the u2net model):

    .venv-bgremover\\Scripts\\python.exe bgremover\\tools\\wash_guard_audit.py

Force a model with ``--model`` or ``BGR_MODEL``. The kit ships u2net; the guard
is model-agnostic.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("BGR_MODEL", "u2net")

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "kit" / "server"
if not SERVER.is_dir():
    SERVER = ROOT / "server"
sys.path.insert(0, str(SERVER))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import stage  # noqa: E402

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
LARGE_BATCH = ROOT / "photos" / "12-1-Test" / "larger-batxh"


def _cap(image: np.ndarray) -> np.ndarray:
    return stage._cap_image(image, stage.STAGE_MAX_DIM)


def _safe_stem(stem: str, limit: int = 60) -> str:
    import re

    base = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "item"
    return base[:limit]


def _run(image: np.ndarray, guard: bool) -> dict:
    stage.WASH_GUARD = guard
    return stage.wash_stage(image.copy(), glass=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        action="append",
        default=None,
        help="file or directory (repeatable); defaults to the 10-image batch",
    )
    parser.add_argument("--out", default=None, help="output directory")
    parser.add_argument("--limit", type=int, default=0, help="only the first N")
    parser.add_argument(
        "--model", default=os.environ.get("BGR_MODEL", "u2net"), help="rembg model"
    )
    args = parser.parse_args()

    os.environ["BGR_MODEL"] = args.model
    import cleanup  # noqa: E402 - after BGR_MODEL is set

    cleanup.REMBG_MODEL = args.model

    inputs = args.input or [str(LARGE_BATCH)]
    files: list[Path] = []
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            files.extend(
                sorted(
                    p
                    for p in path.rglob("*")
                    if p.suffix.lower() in IMAGE_EXTS and p.is_file()
                )
            )
        elif path.is_file():
            files.append(path)
        else:
            print(f"[warn] missing input: {path}", file=sys.stderr)
    if args.limit:
        files = files[: args.limit]
    if not files:
        print("no images found", file=sys.stderr)
        return 1

    stamp = time.strftime("%Y%m%dT%H%M%S")
    out = Path(args.out) if args.out else ROOT / ".ai" / "harness" / "wash-guard" / stamp
    out.mkdir(parents=True, exist_ok=True)
    print(f"[wash-guard] model={args.model} images={len(files)} out={out}", flush=True)

    rows: list[dict] = []
    started = time.time()
    for index, path in enumerate(files, 1):
        t0 = time.time()
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            print(f"[{index}/{len(files)}] {path.name} SKIP (decode failed)", flush=True)
            continue
        image = _cap(image)
        frame = image.shape[0] * image.shape[1]

        try:
            off = _run(image, guard=False)
            on = _run(image, guard=True)
        except Exception as exc:  # noqa: BLE001 - keep the batch going
            print(f"[{index}/{len(files)}] {path.name} ERROR {exc}", flush=True)
            stage.WASH_GUARD = True
            continue
        finally:
            stage.WASH_GUARD = True

        guard = (on.get("params") or {}).get("guard") or {}
        diff_gray = cv2.cvtColor(
            cv2.absdiff(on["cleaned"], off["cleaned"]), cv2.COLOR_BGR2GRAY
        )
        preserved = diff_gray > 10
        erased = (
            cv2.cvtColor(cv2.absdiff(off["cleaned"], image), cv2.COLOR_BGR2GRAY) > 24
        )
        guarded_erased = preserved & erased

        overlay = image.copy()
        overlay[preserved] = (0, 0, 220)
        stem = f"{index:02d}_{_safe_stem(path.stem)}"
        cv2.imwrite(str(out / f"{stem}__off.png"), off["cleaned"])
        cv2.imwrite(str(out / f"{stem}__on.png"), on["cleaned"])
        cv2.imwrite(str(out / f"{stem}__guard.png"), overlay)

        metrics = on.get("metrics", {})
        row = {
            "index": index,
            "file": str(path),
            "elapsed_s": round(time.time() - t0, 1),
            "mask_coverage": metrics.get("object_mask_coverage"),
            "mask_source": on.get("mask_source"),
            "paper_level": (on.get("params") or {}).get("paper_level"),
            "guard_enabled": guard.get("enabled"),
            "background_uniform": guard.get("background_uniform"),
            "guard_rescued_px": guard.get("rescued_pixels", 0),
            "guard_rescued_frac": guard.get("rescued_fraction", 0.0),
            "guard_components": guard.get("components", 0),
            "preserved_px": int(preserved.sum()),
            "preserved_frac": round(float(preserved.sum()) / frame, 6),
            "off_erased_px": int(erased.sum()),
            "off_erased_frac": round(float(erased.sum()) / frame, 6),
            "guarded_erased_frac": round(float(guarded_erased.sum()) / frame, 6),
        }
        rows.append(row)
        print(
            f"[{index}/{len(files)}] {path.name} "
            f"mask={row['mask_coverage']} src={row['mask_source']} "
            f"rescued={row['guard_rescued_px']}px "
            f"preserved={row['preserved_px']}px ({row['preserved_frac']:.4f}) "
            f"{row['elapsed_s']}s",
            flush=True,
        )

    if rows:
        with (out / "audit.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    elapsed = time.time() - started
    total_preserved = sum(r["preserved_px"] for r in rows)
    print(
        f"[wash-guard] done images={len(rows)} elapsed={elapsed:.0f}s "
        f"preserved_px={total_preserved} out={out}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
