"""Benchmark product masks against Lightroom background mattes.

The Lightroom package stores a white-on-black background matte (white = selected
background, black = product). ``postprocess.make_alpha`` converts that matte to
product alpha; this evaluator uses the same normalization as the target.

Scores are computed at the benchmark resolution (longest side <= 900 by default)
so cached BiRefNet masks can be compared directly.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from deleted_product_flag import (
    REMOVED_BLOB_THRESHOLD,
    REVIEW_THRESHOLD,
    deleted_product_score,
    removed_blob_score,
)

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_PACKAGE = Path(r"C:\PhotoPipeline\lightroom-work\lightroom-ai-masks-2026-12-22")
DEFAULT_CACHE = ROOT / ".ai" / "harness" / "birthmark" / "maskcache"
DEFAULT_OUT = ROOT / ".ai" / "harness" / "lightroom-mask-recreation-2026-12-23"

WHITE_PCT = 99.0
BLACK_PCT = 2.0
ALPHA_FLOOR = 0.35

OUTLIER_HIGH_SUBJECT = 0.8
OUTLIER_HIGH_SOFT = 0.2

# Product-damage warning: a coherent missed-product region is enough to flag a
# case even when total missed area is below the 5% tail threshold. Validated on
# the founder labels (2026-12-25): 11/11 known product-damage fails flagged,
# 0/15 labeled passes flagged.
MISSED_LIGHT_RATE = 0.004
MISSED_COHERE_RATE = 0.0015
MISSED_COHERE_FRAME = 0.00025


def load_items(package: Path) -> list[dict]:
    rows = list(csv.DictReader((package / "manifest_joined.csv").open(encoding="utf-8-sig")))
    return [r for r in rows if r.get("status") == "ok"]


def load_orig(path: Path, max_dim: int) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"cannot read {path}")
    h, w = image.shape[:2]
    longest = max(h, w)
    if longest > max_dim:
        scale = max_dim / float(longest)
        image = cv2.resize(
            image,
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return image


def load_target_alpha(mask_path: Path, size: tuple[int, int]) -> np.ndarray:
    """Lightroom background matte -> product alpha (same mapping as postprocess)."""
    mask = Image.open(mask_path).convert("L")
    if mask.size != size:
        mask = mask.resize(size, Image.Resampling.LANCZOS)
    g = np.asarray(mask, dtype=np.float32) / 255.0
    wht = float(np.percentile(g, WHITE_PCT))
    blk = float(np.percentile(g, BLACK_PCT))
    if wht - blk < 0.2:
        wht, blk = 0.85, 0.15
    subject = 1.0 - g
    alpha = np.clip((subject - (1.0 - wht)) / (wht - blk), 0.0, 1.0)
    alpha = np.clip((alpha - ALPHA_FLOOR) / (1.0 - ALPHA_FLOOR), 0.0, 1.0)
    return alpha.astype(np.float32)


def load_raw_matte(mask_path: Path, size: tuple[int, int]) -> np.ndarray:
    """Normalized background probability (1 = background), no alpha floor."""
    mask = Image.open(mask_path).convert("L")
    if mask.size != size:
        mask = mask.resize(size, Image.Resampling.LANCZOS)
    g = np.asarray(mask, dtype=np.float32) / 255.0
    wht = float(np.percentile(g, WHITE_PCT))
    blk = float(np.percentile(g, BLACK_PCT))
    if wht - blk < 0.2:
        wht, blk = 0.85, 0.15
    return np.clip((g - blk) / (wht - blk), 0.0, 1.0).astype(np.float32)


def _mask_cache_path(
    cache_dir: Path,
    image: np.ndarray,
    threshold: int = 96,
    model: str = "birefnet-general-lite",
    max_dim: int = 1600,
) -> Path:
    h = hashlib.sha1()
    h.update(f"{model}|{max_dim}".encode())
    h.update(str(threshold).encode())
    h.update(str(image.shape).encode())
    h.update(image.tobytes())
    return cache_dir / f"{h.hexdigest()}.npy"


def _binary_boundary(mask: np.ndarray) -> np.ndarray:
    m = mask.astype(np.uint8)
    eroded = cv2.erode(m, np.ones((3, 3), np.uint8))
    return (m > 0) & (eroded == 0)


def _boundary_f1(pred: np.ndarray, target: np.ndarray, tolerance: int = 2) -> float:
    pb = _binary_boundary(pred)
    tb = _binary_boundary(target)
    if not pb.any() and not tb.any():
        return 1.0
    if not pb.any() or not tb.any():
        return 0.0
    k = max(1, tolerance * 2 + 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    pd = cv2.dilate(pb.astype(np.uint8), kernel) > 0
    td = cv2.dilate(tb.astype(np.uint8), kernel) > 0
    precision = float((pb & td).sum()) / max(1, int(pb.sum()))
    recall = float((tb & pd).sum()) / max(1, int(tb.sum()))
    if precision + recall <= 0:
        return 0.0
    return 2.0 * precision * recall / (precision + recall)


def score_masks(pred: np.ndarray, target: np.ndarray) -> dict:
    pred = np.clip(pred.astype(np.float32), 0.0, 1.0)
    target = np.clip(target.astype(np.float32), 0.0, 1.0)
    if pred.shape[:2] != target.shape[:2]:
        pred = cv2.resize(pred, (target.shape[1], target.shape[0]), interpolation=cv2.INTER_LINEAR)
    pb = pred >= 0.5
    tb = target >= 0.5
    inter = int((pb & tb).sum())
    union = int((pb | tb).sum())
    psum = int(pb.sum())
    tsum = int(tb.sum())
    frame = int(tb.size)
    iou = inter / union if union else 1.0
    dice = 2.0 * inter / (psum + tsum) if (psum + tsum) else 1.0
    fn = int((~pb & tb).sum())
    fp = int((pb & ~tb).sum())
    fn_rate = fn / max(1, tsum)
    fp_rate = fp / max(1, int((~tb).sum()))
    mae = float(np.abs(pred - target).mean())
    soft = (target > 0.05) & (target < 0.95)
    soft_mae = float(np.abs(pred - target)[soft].mean()) if soft.any() else 0.0
    bf1 = _boundary_f1(pb, tb, tolerance=2)
    fn_mask = ((~pb) & tb).astype(np.uint8)
    n_fn, _, fn_stats, _ = cv2.connectedComponentsWithStats(fn_mask, 8)
    fn_largest_px = int(fn_stats[1:, cv2.CC_STAT_AREA].max()) if n_fn > 1 else 0
    fn_largest_frame = float(fn_largest_px) / float(max(1, frame))
    missed_light = bool(
        fn_rate > MISSED_LIGHT_RATE
        or (fn_rate > MISSED_COHERE_RATE and fn_largest_frame > MISSED_COHERE_FRAME)
    )
    return {
        "iou": round(iou, 5),
        "dice": round(dice, 5),
        "alpha_mae": round(mae, 5),
        "soft_mae": round(soft_mae, 5),
        "boundary_f1": round(bf1, 5),
        "fn_rate": round(fn_rate, 5),
        "fp_rate": round(fp_rate, 5),
        "missed_px": fn,
        "extra_px": fp,
        "missed_frame_pct": round(100.0 * fn / frame, 4),
        "extra_frame_pct": round(100.0 * fp / frame, 4),
        "fn_largest_px": fn_largest_px,
        "fn_largest_frame": round(fn_largest_frame, 6),
        "missed_product_light": missed_light,
        "pred_cov": round(float(pb.mean()), 5),
        "target_cov": round(float(tb.mean()), 5),
        "cov_delta": round(float(pb.mean() - tb.mean()), 5),
    }


def _mean(rows: list[dict], key: str) -> float:
    vals = [float(r[key]) for r in rows if key in r and r[key] == r[key]]
    return round(statistics.fmean(vals), 5) if vals else 0.0


def _median(rows: list[dict], key: str) -> float:
    vals = [float(r[key]) for r in rows if key in r and r[key] == r[key]]
    return round(statistics.median(vals), 5) if vals else 0.0


def summarize(rows: list[dict]) -> dict:
    keys = [
        "iou", "dice", "alpha_mae", "soft_mae", "boundary_f1",
        "fn_rate", "fp_rate", "missed_frame_pct", "extra_frame_pct",
        "fn_largest_frame",
        "pred_cov", "target_cov", "cov_delta",
    ]
    agg = {k: {"mean": _mean(rows, k), "median": _median(rows, k)} for k in keys}
    agg["n"] = len(rows)
    agg["bad_iou_lt_0.9"] = sum(1 for r in rows if r["iou"] < 0.9)
    agg["bad_fn_gt_0.05"] = sum(1 for r in rows if r["fn_rate"] > 0.05)
    agg["bad_fp_gt_0.05"] = sum(1 for r in rows if r["fp_rate"] > 0.05)
    agg["perfect_iou_ge_0.98"] = sum(1 for r in rows if r["iou"] >= 0.98)
    # Review-only warning (never changes the mask; see deleted_product_flag.py).
    agg["deleted_product_flagged"] = sum(
        1 for r in rows if r.get("deleted_product_flag")
    )
    agg["removed_blob_flagged"] = sum(
        1 for r in rows if r.get("removed_blob_flag")
    )
    agg["missed_product_light_flagged"] = sum(
        1 for r in rows if r.get("missed_product_light")
    )
    return agg


def _group_key(item_id: str) -> str:
    import re
    m = re.search(r"_([A-Z]{2,4}\d{3,}[A-Z0-9]*)$", item_id)
    if m:
        return m.group(1)
    m = re.search(r"^corpus_([A-Z0-9]+?)__", item_id)
    if m:
        return m.group(1)
    return item_id


def make_splits(items: list[dict], seed: str = "lightroom-mask-v1") -> dict:
    """Group-aware folds: content-derived so reruns are stable and SKUs do not leak."""
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(_group_key(it["id"]), []).append(it)
    names = sorted(groups)
    ordered = sorted(
        names,
        key=lambda g: hashlib.sha1(f"{seed}|{g}".encode()).hexdigest(),
    )
    operator_ids = {
        it["id"] for it in items
        if it.get("auto_rank_role") == "operator_commented" or it.get("operator_verified")
    }
    val: list[str] = []
    train: list[str] = []
    for g in ordered:
        has_op = any(it["id"] in operator_ids for it in groups[g])
        if has_op:
            val.append(g)
        elif len(val) < max(1, len(groups) // 4):
            val.append(g)
        else:
            train.append(g)
    return {"seed": seed, "train_groups": train, "val_groups": val}


def prediction_dir_for(source: str, harness: Path) -> Path | None:
    if source.startswith("npy:"):
        return Path(source.split(":", 1)[1])
    return None


def get_prediction(
    item: dict,
    package: Path,
    image: np.ndarray,
    cache_dir: Path,
    source: str,
    harness: Path,
    allow_compute: bool = False,
) -> np.ndarray:
    item_id = item["id"]
    if source == "pipeline_cache":
        p = _mask_cache_path(cache_dir, image, 96, "birefnet-general-lite", 1600)
        if p.is_file():
            cached = np.load(str(p))
            return (cached.astype(np.float32) / 255.0)
        if not allow_compute:
            raise FileNotFoundError(f"pipeline cache miss for {item_id}: {p}")
        sys.path.insert(0, str(ROOT / "kit" / "server"))
        import cleanup
        return cleanup._rembg_mask(image, threshold=96).astype(np.float32) / 255.0

    if source.startswith("rembg:"):
        model = source.split(":", 1)[1]
        pred_cache = harness / "cache" / f"rembg-{model}"
        pred_cache.mkdir(parents=True, exist_ok=True)
        cp = pred_cache / f"{item_id}.npy"
        if cp.is_file():
            arr = np.load(str(cp))
            if arr.shape[:2] == image.shape[:2]:
                return arr.astype(np.float32) / 255.0
        if not allow_compute:
            raise FileNotFoundError(f"rembg cache miss for {item_id}: {cp}")
        from PIL import Image as PILImage
        from rembg import new_session, remove
        session = _REMBG_SESSIONS.get(model)
        if session is None:
            session = new_session(model)
            _REMBG_SESSIONS[model] = session
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        out = remove(PILImage.fromarray(rgb), session=session, only_mask=True)
        arr = np.array(out)
        if arr.ndim == 3:
            arr = arr[:, :, 0]
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)
        if arr.shape[:2] != image.shape[:2]:
            arr = cv2.resize(arr, (image.shape[1], image.shape[0]), interpolation=cv2.INTER_LINEAR)
        np.save(str(cp), arr)
        return arr.astype(np.float32) / 255.0

    if source.startswith("npy:"):
        d = Path(source.split(":", 1)[1])
        cp = d / f"{item_id}.npy"
        if not cp.is_file():
            cp = d / f"{item_id}.png"
        if not cp.is_file():
            raise FileNotFoundError(f"prediction missing for {item_id}: {cp}")
        if cp.suffix.lower() == ".npy":
            arr = np.load(str(cp))
            if arr.dtype == np.uint8:
                arr = arr.astype(np.float32) / 255.0
            if arr.max() > 1.5:
                arr = arr / 255.0
        else:
            arr = cv2.imread(str(cp), cv2.IMREAD_GRAYSCALE).astype(np.float32) / 255.0
        if arr.shape[:2] != image.shape[:2]:
            arr = cv2.resize(arr, (image.shape[1], image.shape[0]), interpolation=cv2.INTER_LINEAR)
        return arr.astype(np.float32)

    raise ValueError(f"unknown source: {source}")


_REMBG_SESSIONS: dict[str, object] = {}


def run_eval(args: argparse.Namespace) -> dict:
    package = Path(args.package)
    harness = Path(args.out)
    harness.mkdir(parents=True, exist_ok=True)
    items = load_items(package)
    if args.ids:
        wanted = [x.strip() for x in args.ids.split(",") if x.strip()]
        by_id = {it["id"]: it for it in items}
        items = [by_id[x] for x in wanted if x in by_id]
    if args.limit:
        items = items[: args.limit]
    out_dir = harness
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    errors = []
    t0 = time.time()
    history = []
    for i, item in enumerate(items, 1):
        item_id = item["id"]
        try:
            image = load_orig(package / "images" / f"{item_id}.jpg", args.eval_dim)
            target = load_target_alpha(package / "masks" / f"{item_id}.png", (image.shape[1], image.shape[0]))
            pred = get_prediction(
                item, package, image, Path(args.cache), args.source, harness,
                allow_compute=args.allow_compute,
            )
            if pred.shape[:2] != image.shape[:2]:
                pred = cv2.resize(pred, (image.shape[1], image.shape[0]), interpolation=cv2.INTER_LINEAR)
            sc = score_masks(pred, target)
            rgb = image[:, :, ::-1]
            dp_score = deleted_product_score(rgb, pred)
            blob_score = removed_blob_score(rgb, pred)
            row = {
                "id": item_id,
                "source": args.source,
                "bucket": item.get("bucket", ""),
                "category": item.get("category", ""),
                "auto_rank_role": item.get("auto_rank_role", ""),
                "operator_label": item.get("operator_label", ""),
                "operator_note": item.get("operator_note", ""),
                "operator_verified": item.get("operator_verified", ""),
                "glass": item.get("glass", ""),
                "hanger_present": item.get("hanger_present", ""),
                "auto_shadow_label": item.get("auto_shadow_label", ""),
                "auto_rim_score": item.get("auto_rim_score", ""),
                "status": item.get("status", ""),
                **sc,
                "deleted_product_score": round(dp_score, 4),
                "deleted_product_flag": bool(dp_score > REVIEW_THRESHOLD),
                "removed_blob_score": round(blob_score, 4),
                "removed_blob_flag": bool(blob_score > REMOVED_BLOB_THRESHOLD),
            }
            rows.append(row)
        except Exception as exc:  # noqa: BLE001
            errors.append({"id": item_id, "error": str(exc)})
        if i % 5 == 0 or i == len(items):
            el = time.time() - t0
            msg = f"[+{el:.0f}s] {args.source} {i}/{len(items)} ok={len(rows)} err={len(errors)}"
            print(msg, flush=True)
            history.append(msg)

    agg = summarize(rows)
    slices = {}
    for key in ("auto_rank_role", "category", "operator_label", "hanger_present", "glass", "bucket"):
        vals = sorted({r.get(key, "") for r in rows})
        slices[key] = {
            v: summarize([r for r in rows if r.get(key, "") == v])
            for v in vals if v != ""
        }
    # exclude known label outliers from a secondary aggregate
    outlier_ids = set()
    for r in items:
        try:
            sf = float(r.get("subject_fraction") or 0)
            sf_soft = float(r.get("alpha_soft_fraction") or 0)
        except ValueError:
            continue
        if sf > OUTLIER_HIGH_SUBJECT or sf_soft > OUTLIER_HIGH_SOFT:
            outlier_ids.add(r["id"])
    clean_rows = [r for r in rows if r["id"] not in outlier_ids]
    worst = sorted(rows, key=lambda r: (r["iou"], -r["fn_rate"]))[:20]
    result = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "source": args.source,
        "eval_dim": args.eval_dim,
        "package": str(package),
        "n": len(rows),
        "errors": errors,
        "aggregate": agg,
        "aggregate_excluding_label_outliers": summarize(clean_rows),
        "slices": slices,
        "worst": worst,
        "outlier_ids": sorted(outlier_ids),
        "elapsed_s": round(time.time() - t0, 1),
        "log": history[-5:],
    }
    tag = args.tag or args.source.replace(":", "-").replace("\\", "_").replace("/", "_")
    out_path = out_dir / f"results-{tag}.json"
    out_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    csv_path = out_dir / f"per_item-{tag}.csv"
    if rows:
        fields = list(rows[0].keys())
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
    split_path = out_dir / "split.json"
    if not split_path.exists():
        split_path.write_text(json.dumps(make_splits(items), indent=2), encoding="utf-8")
    print(json.dumps({
        "out": str(out_path),
        "n": len(rows),
        "errors": len(errors),
        "aggregate": agg,
        "elapsed_s": result["elapsed_s"],
    }, indent=2), flush=True)
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", default=str(DEFAULT_PACKAGE))
    ap.add_argument("--cache", default=str(DEFAULT_CACHE))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--source", default="pipeline_cache",
                    help="pipeline_cache | rembg:<model> | npy:<dir>")
    ap.add_argument("--eval-dim", type=int, default=900)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--ids", default="", help="comma-separated item ids to evaluate")
    ap.add_argument("--allow-compute", action="store_true")
    ap.add_argument("--tag", default="")
    ap.add_argument("--threads", type=int, default=8)
    args = ap.parse_args()
    os.environ.setdefault("OMP_NUM_THREADS", str(args.threads))
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    run_eval(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
