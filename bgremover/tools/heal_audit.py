"""Audit the weak-background ``heal`` stage against real photos.

Runs ``heal_stage`` and ``wash_stage`` per image so the two can be compared:

* heal keeps the captured paper and repairs only anomalies;
* wash rebuilds the whole backdrop from a fitted paper field.

Outputs, per image, into ``--out`` (default ``.ai/harness/heal/<stamp>``):

* ``NN_<stem>__orig.png``    - capped original
* ``NN_<stem>__heal.png``    - healed frame
* ``NN_<stem>__wash.png``    - full-field wash, for side-by-side
* ``NN_<stem>__changed.png`` - original with changed pixels tinted red
* ``NN_<stem>__diff.png``    - amplified absolute difference
* ``audit.csv``              - per-image metrics (heal row)

Usage (repo venv with rembg + the u2net model):

    .venv-bgremover\\Scripts\\python.exe bgremover\\tools\\heal_audit.py

Force a model with ``--model`` or ``BGR_MODEL``. Use ``--no-wash`` to skip the
slower wash comparison.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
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
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "item"
    return base[:limit]


def _changed_overlay(image: np.ndarray, healed: np.ndarray) -> np.ndarray:
    diff = cv2.cvtColor(cv2.absdiff(image, healed), cv2.COLOR_BGR2GRAY)
    overlay = image.copy()
    overlay[diff > 8] = (0, 0, 220)
    return overlay


def _diff_vis(image: np.ndarray, healed: np.ndarray) -> np.ndarray:
    diff = cv2.absdiff(image, healed)
    return np.clip(diff.astype(np.int16) * 5, 0, 255).astype(np.uint8)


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
    parser.add_argument("--glass", action="store_true", help="run in glass mode")
    parser.add_argument("--no-wash", action="store_true", help="skip wash comparison")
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
    out = Path(args.out) if args.out else ROOT / ".ai" / "harness" / "heal" / stamp
    out.mkdir(parents=True, exist_ok=True)
    print(
        f"[heal] model={args.model} glass={args.glass} images={len(files)} out={out}",
        flush=True,
    )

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
            result = stage.heal_stage(image.copy(), glass=args.glass)
        except Exception as exc:  # noqa: BLE001 - keep the batch going
            print(f"[{index}/{len(files)}] {path.name} ERROR {exc}", flush=True)
            continue

        healed = result["cleaned"]
        stem = f"{index:02d}_{_safe_stem(path.stem)}"
        cv2.imwrite(str(out / f"{stem}__orig.png"), image)
        cv2.imwrite(str(out / f"{stem}__heal.png"), healed)
        cv2.imwrite(str(out / f"{stem}__changed.png"), _changed_overlay(image, healed))
        cv2.imwrite(str(out / f"{stem}__diff.png"), _diff_vis(image, healed))
        if not args.no_wash:
            try:
                wash = stage.wash_stage(image.copy(), glass=args.glass)
                cv2.imwrite(str(out / f"{stem}__wash.png"), wash["cleaned"])
            except Exception as exc:  # noqa: BLE001 - optional comparison
                print(f"    wash failed: {exc}", file=sys.stderr)

        metrics = result.get("metrics", {})
        params = result.get("params", {})
        diff = cv2.cvtColor(cv2.absdiff(image, healed), cv2.COLOR_BGR2GRAY)
        changed = int((diff > 5).sum())
        row = {
            "index": index,
            "file": str(path),
            "elapsed_s": round(time.time() - t0, 1),
            "mode": params.get("mode"),
            "mask_coverage": metrics.get("object_mask_coverage"),
            "mask_source": result.get("mask_source"),
            "paper_like": metrics.get("paper_like"),
            "paper_resid": metrics.get("paper_residual_p90"),
            "transparent": metrics.get("transparent_mode"),
            "background_uniform": metrics.get("background_uniform"),
            "paper_level": metrics.get("paper_level"),
            "defect_px": metrics.get("defect_pixels", 0),
            "defect_frac": metrics.get("defect_mask_coverage", 0.0),
            "inpaint_px": metrics.get("heal_inpaint_pixels", 0),
            "field_px": metrics.get("heal_field_pixels", 0),
            "band_px": metrics.get("heal_band_pixels", 0),
            "changed_px": changed,
            "changed_frac": round(changed / frame, 6),
        }
        rows.append(row)
        print(
            f"[{index}/{len(files)}] {path.name} "
            f"mask={row['mask_coverage']} paper_like={row['paper_like']} "
            f"defect={row['defect_px']}px inpaint={row['inpaint_px']} "
            f"field={row['field_px']} changed={row['changed_px']}px "
            f"{row['elapsed_s']}s",
            flush=True,
        )

    if rows:
        with (out / "audit.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    elapsed = time.time() - started
    total_changed = sum(r["changed_px"] for r in rows)
    print(
        f"[heal] done images={len(rows)} elapsed={elapsed:.0f}s "
        f"changed_px={total_changed} out={out}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
