"""Build synthetic shadow-training patches from passing clean paper plates.

Clean plates = staged outputs that PASSED the big-set shadow eval (no shadow
residue). Synthetic product shadows are rendered on the paper around each
product silhouette (kit/tools/shadow_model/synthetic.py) and boundary-centered
patches are stored with exact shadow labels. Images in the golden/operator/
commented holdout sets are excluded by sha1 and id so the small real test stays
held out.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from synthetic import estimate_silhouette, render_negative, render_shadow  # noqa: E402

DEFAULT_RESULTS = (
    ROOT
    / ".ai"
    / "harness"
    / "shadow-overnight-2026-12-19"
    / "outputs"
    / "bigset_default"
    / "results.jsonl"
)
DEFAULT_MANIFEST = (
    ROOT / ".ai" / "harness" / "shadow-overnight-2026-12-19" / "bigset" / "manifest.csv"
)
HOLDOUT_MANIFESTS = [
    ROOT / ".ai" / "harness" / "birthmark" / "sets" / "shadow-golden-2026-12-19" / "manifest.csv",
    ROOT / ".ai" / "harness" / "birthmark" / "sets" / "commented-2026-12-17" / "manifest.csv",
]


def load_holdout() -> tuple[set[str], set[str]]:
    sha1s: set[str] = set()
    ids: set[str] = set()
    for path in HOLDOUT_MANIFESTS:
        if not path.is_file():
            continue
        for row in csv.DictReader(path.open(encoding="utf-8")):
            sha = (row.get("sha1") or "").strip().lower()
            if sha:
                sha1s.add(sha)
            rid = (row.get("id") or "").strip()
            if rid:
                ids.add(rid)
    return sha1s, ids


def crop_patch(image: np.ndarray, cy: int, cx: int, size: int) -> np.ndarray:
    h, w = image.shape[:2]
    half = size // 2
    y0 = cy - half
    x0 = cx - half
    patch = image[y0 : y0 + size, x0 : x0 + size]
    if patch.shape[0] == size and patch.shape[1] == size:
        return patch
    top = max(0, -y0)
    left = max(0, -x0)
    bottom = max(0, (y0 + size) - h)
    right = max(0, (x0 + size) - w)
    patch = image[max(0, y0) : min(h, y0 + size), max(0, x0) : min(w, x0 + size)]
    return cv2.copyMakeBorder(
        patch, top, bottom, left, right, cv2.BORDER_REFLECT_101
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(DEFAULT_RESULTS))
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--out-dir", default=str(ROOT / ".ai" / "harness" / "shadow-matte-2026-12-20" / "dataset"))
    ap.add_argument("--max-plates", type=int, default=700)
    ap.add_argument("--variants", type=int, default=4)
    ap.add_argument("--patch", type=int, default=192)
    ap.add_argument("--seed", type=int, default=20261220)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)
    holdout_sha, holdout_ids = load_holdout()

    manifest_rows: dict[str, dict] = {}
    mpath = Path(args.manifest)
    if mpath.is_file():
        for row in csv.DictReader(mpath.open(encoding="utf-8")):
            manifest_rows[(row.get("id") or "").strip()] = row

    records = []
    with Path(args.results).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("status") == "ok" and rec.get("pass"):
                records.append(rec)
    plates = []
    seen = set()
    skipped_holdout = 0
    for rec in records:
        tag = str(rec.get("tag") or rec.get("id") or "")
        row = manifest_rows.get(tag, {})
        sha = (row.get("sha1") or "").strip().lower()
        if sha and sha in holdout_sha:
            skipped_holdout += 1
            continue
        if tag in holdout_ids:
            skipped_holdout += 1
            continue
        key = sha or tag
        if key in seen:
            continue
        seen.add(key)
        img_path = Path(str(rec.get("image_path") or ""))
        if not img_path.is_file():
            continue
        split = "val" if int(hashlib.sha1(key.encode()).hexdigest()[:8], 16) % 10 == 0 else "train"
        plates.append({"tag": tag, "sha1": sha, "path": img_path, "split": split})
    rng.shuffle(plates)
    if args.max_plates and len(plates) > args.max_plates:
        plates = plates[: args.max_plates]
    print(
        f"[dataset] passing_plates={len(records)} usable={len(plates)} "
        f"holdout_excluded={skipped_holdout} patch={args.patch} variants={args.variants}",
        flush=True,
    )

    X_list: list[np.ndarray] = []
    Y_list: list[np.ndarray] = []
    meta: list[dict] = []
    used = 0
    skipped = 0
    shape = 17
    t0 = time.time()
    for idx, plate in enumerate(plates, 1):
        image = cv2.imread(str(plate["path"]), cv2.IMREAD_COLOR)
        if image is None:
            skipped += 1
            continue
        h, w = image.shape[:2]
        if min(h, w) < args.patch + 16:
            skipped += 1
            continue
        mask = estimate_silhouette(image)
        cov = float((mask > 0).mean())
        if cov < 0.008 or cov > 0.65:
            skipped += 1
            continue
        m = (mask > 0).astype(np.uint8)
        eroded = cv2.erode(m, np.ones((9, 9), np.uint8))
        boundary = (m > 0) & (eroded == 0)
        by, bx = np.nonzero(boundary)
        if bx.size < 30:
            skipped += 1
            continue
        inner_band = (m > 0) & (cv2.dilate(boundary.astype(np.uint8), np.ones((25, 25), np.uint8)) > 0)
        iy, ix = np.nonzero(inner_band)
        used += 1
        for v in range(args.variants):
            is_negative = v == args.variants - 1
            if is_negative:
                observed, label, _info = render_negative(rng, image, mask)
                kind = "neg"
            else:
                observed, label, _info = render_shadow(rng, image, mask)
                kind = "pos"
            shadow_near = cv2.dilate((label > 0.15).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
            cand = boundary & shadow_near
            cy_arr, cx_arr = np.nonzero(cand)
            if kind == "pos" and cx_arr.size > 0:
                j = int(rng.integers(0, cx_arr.size))
                cy, cx = int(cy_arr[j]), int(cx_arr[j])
                patch_in = crop_patch(observed, cy, cx, args.patch)
                patch_lb = crop_patch(label, cy, cx, args.patch)
                X_list.append(np.ascontiguousarray(patch_in[:, :, ::-1]))
                Y_list.append(np.clip(patch_lb * 255.0, 0, 255).astype(np.uint8))
                meta.append({"plate": plate["tag"], "split": plate["split"], "kind": "pos", "variant": v, "cy": cy, "cx": cx})
            # negative patch: product edge/rim where there is no shadow
            if ix.size > 0:
                j = int(rng.integers(0, ix.size))
                cy, cx = int(iy[j]), int(ix[j])
                patch_in = crop_patch(observed, cy, cx, args.patch)
                patch_lb = crop_patch(label, cy, cx, args.patch)
                X_list.append(np.ascontiguousarray(patch_in[:, :, ::-1]))
                Y_list.append(np.clip(patch_lb * 255.0, 0, 255).astype(np.uint8))
                meta.append({"plate": plate["tag"], "split": plate["split"], "kind": "neg", "variant": v, "cy": cy, "cx": cx})
        if idx % 25 == 0 or idx == len(plates):
            print(
                f"[dataset +{int(time.time() - t0)}s] {idx}/{len(plates)} plates used={used} "
                f"skipped={skipped} patches={len(meta)}",
                flush=True,
            )

    if not meta:
        print("[dataset] no patches built", flush=True)
        return 1
    X = np.stack(X_list).astype(np.uint8)
    Y = np.stack(Y_list).astype(np.uint8)
    np.save(out_dir / "X.npy", X)
    np.save(out_dir / "Y.npy", Y)
    with (out_dir / "meta.jsonl").open("w", encoding="utf-8") as fh:
        for row in meta:
            fh.write(json.dumps(row) + "\n")
    train_n = sum(1 for r in meta if r["split"] == "train")
    val_n = sum(1 for r in meta if r["split"] == "val")
    pos_n = sum(1 for r in meta if r["kind"] == "pos")
    summary = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "plates_used": used,
        "plates_skipped": skipped,
        "plates_total": len(plates),
        "holdout_excluded": skipped_holdout,
        "patches": len(meta),
        "pos": pos_n,
        "neg": len(meta) - pos_n,
        "train": train_n,
        "val": val_n,
        "patch": args.patch,
        "variants": args.variants,
        "seed": args.seed,
        "shape": list(shape for _ in [0]),
    }
    summary["shape"] = list(X.shape)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[dataset] done patches={len(meta)} train={train_n} val={val_n} out={out_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
