#!/usr/bin/env python
"""Pick a real test batch out of the training corpus (all-photos.zip).

The corpus is a flat set of ``<BARCODE>__<NNNN>__orig.jpg`` originals and the
matching ``<BARCODE>__<NNNN>__clean.png`` produced by the pipeline, plus a
``manifest.csv``.  We want images that *actually needed editing*: strong
background work, dirty original backdrop, and (ideally) an untouched product.

This decodes a spread of candidate pairs, scores them, keeps a mode/barcode
diverse top set, extracts those pairs into a batch dir, and writes a JSON
manifest that the E2E driver consumes.

Usage:
    <venv>\\Scripts\\python.exe kit\\tools\\e2e\\select_batch.py \
        --zip all-photos.zip --out reports/e2e-batch --count 30 --candidates 90
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np


def load_color(zf: zipfile.ZipFile, name: str):
    data = zf.read(name)
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return img


def shrink(img, max_dim=960):
    h, w = img.shape[:2]
    scale = max_dim / float(max(h, w))
    if scale < 1.0:
        img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    return img


def score_pair(orig, clean):
    """Return metrics describing how much real background editing happened."""
    if orig is None or clean is None:
        return None
    orig = shrink(orig)
    clean = shrink(clean)
    if orig.shape[:2] != clean.shape[:2]:
        clean = cv2.resize(clean, (orig.shape[1], orig.shape[0]), interpolation=cv2.INTER_AREA)

    of = orig.astype(np.float32)
    cf = clean.astype(np.float32)
    diff = np.abs(of - cf).mean(axis=2)

    hsv_c = cv2.cvtColor(clean, cv2.COLOR_BGR2HSV)
    # Paper/background = bright + low saturation in the cleaned result.
    bg = (hsv_c[..., 2] > 225) & (hsv_c[..., 1] < 30)
    prod = ~bg
    bg_frac = float(bg.mean())
    if bg_frac < 0.08:
        return None

    changed = diff > 22.0
    bg_changed = float((changed & bg).sum() / max(1, bg.sum()))
    prod_changed = float((changed & prod).sum() / max(1, prod.sum()))
    overall_changed = float(changed.mean())

    hsv_o = cv2.cvtColor(orig, cv2.COLOR_BGR2HSV)
    if bg.any():
        sat_o = hsv_o[..., 1][bg].astype(np.float32)
        val_o = hsv_o[..., 2][bg].astype(np.float32)
        # Fraction of the original backdrop that was not clean paper: saturated
        # or dark pixels, i.e. props / stains / cast shadow / off-white backdrop.
        dirty = float(((sat_o > 40) | (val_o < 195)).mean())
        bg_mean = float(val_o.mean())
        bg_std = float(val_o.std())
    else:
        dirty = bg_mean = bg_std = 0.0

    # Reward real background cleanup, penalise product damage.
    needs = 0.55 * bg_changed + 0.35 * dirty + 0.10 * overall_changed - 0.60 * prod_changed
    return {
        "needs_score": round(float(needs), 4),
        "bg_changed": round(bg_changed, 4),
        "orig_bg_dirty": round(dirty, 4),
        "prod_changed": round(prod_changed, 4),
        "overall_changed": round(overall_changed, 4),
        "bg_frac": round(bg_frac, 4),
        "orig_bg_mean": round(bg_mean, 1),
        "orig_bg_std": round(bg_std, 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", default="all-photos.zip")
    ap.add_argument("--out", default="reports/e2e-batch")
    ap.add_argument("--count", type=int, default=30)
    ap.add_argument("--candidates", type=int, default=90)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    repo = Path(__file__).resolve().parents[3]
    zpath = Path(args.zip)
    if not zpath.is_absolute():
        zpath = repo / zpath
    out = Path(args.out)
    if not out.is_absolute():
        out = repo / out
    img_dir = out / "images"
    img_dir.mkdir(parents=True, exist_ok=True)

    rng = np.random.default_rng(args.seed)
    with zipfile.ZipFile(zpath) as zf:
        names = set(zf.namelist())
        manifest_name = next(n for n in names if n.lower().endswith(".csv"))
        rows = list(csv.DictReader(io.StringIO(zf.read(manifest_name).decode("utf-8"))))
        # Keep pairs where both files exist and the pipeline reported a stage.
        pairs = []
        for row in rows:
            o, c = row.get("original"), row.get("cleaned")
            if o and c and o in names and c in names:
                pairs.append(row)
        print(f"corpus: {len(names)} entries, {len(rows)} manifest rows, {len(pairs)} usable pairs")

        # Spread candidates across modes and barcodes before decoding.
        by_mode = defaultdict(list)
        for row in pairs:
            by_mode[(row.get("mode") or "unknown").strip() or "unknown"].append(row)
        spread = []
        modes = list(by_mode)
        i = 0
        while len(spread) < min(args.candidates, len(pairs)) and modes:
            mode = modes[i % len(modes)]
            bucket = by_mode[mode]
            if bucket:
                spread.append(bucket.pop(rng.integers(0, len(bucket))))
            i += 1
        rng.shuffle(spread)

        scored = []
        for idx, row in enumerate(spread):
            try:
                orig = load_color(zf, row["original"])
                clean = load_color(zf, row["cleaned"])
            except Exception as exc:  # noqa: BLE001
                print(f"  skip {row.get('original')}: {exc}")
                continue
            metrics = score_pair(orig, clean)
            if metrics is None:
                continue
            item = {
                "barcode": row.get("barcode"),
                "frame": row.get("frameId"),
                "mode": (row.get("mode") or "").strip() or "wash",
                "requested_mode": (row.get("requestedMode") or "").strip(),
                "stage_id": row.get("stageId"),
                "original": row["original"],
                "cleaned": row["cleaned"],
                "width": int(row["width"]) if row.get("width") else None,
                "height": int(row["height"]) if row.get("height") else None,
                "product_delta_max": int(row["product_delta_max"]) if row.get("product_delta_max") else None,
                **metrics,
            }
            scored.append(item)
            if (idx + 1) % 15 == 0:
                print(f"  scored {idx + 1}/{len(spread)}")

        # Diversity: round-robin keep best per mode, unique barcode, low product delta.
        scored.sort(key=lambda r: r["needs_score"], reverse=True)
        selected, seen_parts = [], set()
        modes_left = sorted({r["mode"] for r in scored})
        while len(selected) < args.count and modes_left:
            progressed = False
            for mode in list(modes_left):
                pool = [r for r in scored if r["mode"] == mode and r["barcode"] not in seen_parts]
                if not pool:
                    modes_left.remove(mode)
                    continue
                pick = pool[0]
                selected.append(pick)
                seen_parts.add(pick["barcode"])
                progressed = True
                if len(selected) >= args.count:
                    break
            if not progressed:
                break
        # Fill any remaining slots from the rest.
        if len(selected) < args.count:
            for r in scored:
                if r["barcode"] in seen_parts:
                    continue
                selected.append(r)
                seen_parts.add(r["barcode"])
                if len(selected) >= args.count:
                    break

        # Extract selected pairs.
        batch = []
        for n, item in enumerate(selected, 1):
            dst_o = img_dir / Path(item["original"]).name
            dst_c = img_dir / Path(item["cleaned"]).name
            dst_o.write_bytes(zf.read(item["original"]))
            dst_c.write_bytes(zf.read(item["cleaned"]))
            batch.append({
                **item,
                "orig_path": str(dst_o.relative_to(out)),
                "clean_path": str(dst_c.relative_to(out)),
                "bytes": dst_o.stat().st_size,
            })
            if n % 10 == 0:
                print(f"  extracted {n}/{len(selected)}")

    batch.sort(key=lambda r: r["needs_score"], reverse=True)
    payload = {
        "source_zip": str(zpath),
        "count": len(batch),
        "mode_counts": dict(Counter(b["mode"] for b in batch)),
        "images": batch,
    }
    (out / "manifest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print(f"\nselected {len(batch)} images -> {out}")
    for b in batch:
        print(
            f"  {b['barcode']:>10} {b['frame']} {b['mode']:<6} "
            f"needs={b['needs_score']:.3f} bg_changed={b['bg_changed']:.3f} "
            f"dirty={b['orig_bg_dirty']:.3f} prod_delta={b['prod_changed']:.3f} "
            f"{b['width']}x{b['height']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
