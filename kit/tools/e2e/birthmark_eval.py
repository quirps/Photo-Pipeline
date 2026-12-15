#!/usr/bin/env python
"""Birth-mark evaluator for staged photo outputs.

"Birth-mark" effects are smooth, localized blotches/ovals left on the backdrop
(dimples in the paper field, missed cast shadows, normalized-blur halos, or
synthetic patches from healing).  On a clean paper shot the backdrop should be
well described by a smooth low-order paper field plus light grain, so any
large, smooth, localized deviation from that field is a birth mark.

For every dataset image it runs the chosen stage mode on the original, fits a
robust quadratic paper field to the non-product backdrop of the RESULT, and
measures:

* ``blob_count`` / ``blob_area_pct`` / ``blob_score`` - smooth low-frequency
  patches (tone and chroma) that stand out from the fitted field and their
  local ring.  Birth marks are compact patches, not global gradient.
* ``speck_count`` / ``speck_score`` - small high-frequency leftovers.
* ``product_delta_mean`` / ``product_changed_pct`` - product damage check.
* ``fallback`` - whether a destructive mode silently fell back to light.

It caches rembg masks (keyed by image hash) so algorithm iterations are fast:
the first run pays the segmentation cost, later runs reuse the cached masks.
Results go to ``--out`` as ``summary.json`` + one JSON line per case, plus a
JPG of each cleaned result for visual review.

Usage:
  python kit\\tools\\e2e\\birthmark_eval.py --dataset wider-guard \
      --out .ai\\harness\\birthmark\\baseline --mode wash_heal
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "kit" / "server"))

DEFAULT_CACHE = ROOT / ".ai" / "harness" / "birthmark" / "maskcache"


def _ellipse(size: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def _load_orig(path: Path, max_dim: int) -> np.ndarray:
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


def _mask_path(cache_dir: Path, image: np.ndarray, threshold: int) -> Path:
    h = hashlib.sha1()
    try:
        import cleanup

        model = getattr(cleanup, "REMBG_MODEL", "")
        max_dim = getattr(cleanup, "REMBG_MAX_DIM", "")
    except Exception:  # noqa: BLE001
        model = os.environ.get("BGR_MODEL", "")
        max_dim = os.environ.get("BGR_MAX_DIM", "")
    h.update(f"{model}|{max_dim}".encode())
    h.update(str(threshold).encode())
    h.update(str(image.shape).encode())
    h.update(image.tobytes())
    return cache_dir / f"{h.hexdigest()}.npy"


def _quadratic_field(
    values: np.ndarray, sample: np.ndarray, shape: tuple[int, int]
) -> np.ndarray:
    """Robust IRLS quadratic surface fit on ``sample`` pixels."""
    height, width = shape
    ys, xs = np.nonzero(sample)
    if xs.size < 100:
        return np.full(shape, float(np.median(values[sample])) if sample.any() else 255.0)
    step = max(1, xs.size // 80000)
    xs = xs[::step].astype(np.float32)
    ys = ys[::step].astype(np.float32)
    xn = xs / max(1, width - 1) * 2.0 - 1.0
    yn = ys / max(1, height - 1) * 2.0 - 1.0
    design = np.stack(
        [np.ones_like(xn), xn, yn, xn * xn, xn * yn, yn * yn], axis=1
    )
    vals = values[ys.astype(np.int32), xs.astype(np.int32)].astype(np.float32)
    weights = np.ones(vals.size, np.float32)
    beta = np.zeros(6, np.float32)
    for _ in range(4):
        wd = design * weights[:, None]
        beta, *_ = np.linalg.lstsq(wd, vals * weights, rcond=None)
        residual = vals - design @ beta
        centre = float(np.median(residual))
        scale = 1.4826 * float(np.median(np.abs(residual - centre))) + 1e-3
        weights = 1.0 / (1.0 + (residual / (2.5 * scale)) ** 2)
        weights = np.clip(weights, 0.0, 1.0).astype(np.float32)

    gx = np.linspace(-1.0, 1.0, width, dtype=np.float32)
    gy = np.linspace(-1.0, 1.0, height, dtype=np.float32)
    mx, my = np.meshgrid(gx, gy)
    gd = np.stack(
        [np.ones_like(mx), mx, my, mx * mx, mx * my, my * my], axis=-1
    )
    return (gd @ beta).astype(np.float32)


def _analyze(orig: np.ndarray, result: np.ndarray, mask: np.ndarray) -> dict:
    """Measure birth marks, specks and product damage on a staged result."""
    height, width = result.shape[:2]
    short = min(height, width)
    frame = float(height * width)

    keep = cv2.dilate(mask, _ellipse(max(5, int(short * 0.025))))
    bg = keep == 0
    border = max(2, int(short * 0.01))
    bg[:border, :] = False
    bg[-border:, :] = False
    bg[:, :border] = False
    bg[:, -border:] = False
    # Only judge neutral, smooth paper-like areas; saturated product, glass
    # reflections and textured scene structure are not the backdrop.
    hsv_o = cv2.cvtColor(orig, cv2.COLOR_BGR2HSV)
    gray_o = cv2.cvtColor(orig, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(gray_o, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray_o, cv2.CV_32F, 0, 1, ksize=3)
    grad_o = cv2.magnitude(gx, gy)
    eval_bg = bg & (hsv_o[..., 1] < 60) & (grad_o < 28)
    if int(eval_bg.sum()) < int(frame * 0.05):
        eval_bg = bg

    lab = cv2.cvtColor(result, cv2.COLOR_BGR2LAB).astype(np.float32)
    L, A, B = lab[..., 0], lab[..., 1], lab[..., 2]
    field_L = _quadratic_field(L, eval_bg, (height, width))
    field_A = _quadratic_field(A, eval_bg, (height, width))
    field_B = _quadratic_field(B, eval_bg, (height, width))
    resid_L = L - field_L
    resid_ab = np.sqrt((A - field_A) ** 2 + (B - field_B) ** 2)

    values = resid_L[eval_bg]
    if values.size:
        centre = float(np.median(values))
        mad_sigma = 1.4826 * float(np.median(np.abs(values - centre))) + 1e-3
    else:
        centre, mad_sigma = 0.0, 1.0
    noise = float(np.percentile(np.abs(values - centre), 75)) if values.size else 1.0
    tone_thr = max(2.8, min(6.0, 2.0 * mad_sigma + 1.5))
    chroma_thr = max(3.5, min(7.0, 2.2 * mad_sigma + 2.0))

    candidate = (
        eval_bg
        & ((np.abs(resid_L) >= tone_thr) | (resid_ab >= chroma_thr))
    ).astype(np.uint8) * 255
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_OPEN, _ellipse(3))
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_CLOSE, _ellipse(5))

    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate, 8)
    # Change map relative to the ORIGINAL, with its own quadratic field removed.
    # A "birth mark" is a localized blob that the stage INTRODUCED: it deviates
    # from the output paper field and is not just the original's own soft shadow
    # left in place. Natural show-through/shadows present in the original get
    # introduced_L near zero and are not counted as synthetic birth marks.
    orig_L = cv2.cvtColor(orig, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.float32)
    delta_L = L - orig_L
    field_dL = _quadratic_field(delta_L, eval_bg, (height, width))
    delta_res = delta_L - field_dL

    blobs = []
    new_blobs = []
    ring_kernel = _ellipse(max(9, int(short * 0.035)) | 1)
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        area_pct = area / frame * 100.0
        if area_pct < 0.12 or area_pct > 25.0:
            continue
        component = labels == index
        ring = (cv2.dilate((component * 255).astype(np.uint8), ring_kernel) > 0) & (~component) & eval_bg
        if int(ring.sum()) < 30:
            ring = bg & (~component)
        if not ring.any():
            continue
        inside_l = float(np.median(resid_L[component]))
        ring_l = float(np.median(resid_L[ring]))
        contrast_l = abs(inside_l - ring_l)
        inside_c = float(np.median(resid_ab[component]))
        ring_c = float(np.median(resid_ab[ring]))
        contrast_c = abs(inside_c - ring_c)
        if contrast_l < max(2.0, tone_thr - 1.0) and contrast_c < max(2.5, chroma_thr - 1.5):
            continue
        inside_d = float(np.median(delta_res[component]))
        ring_d = float(np.median(delta_res[ring]))
        introduced_l = abs(inside_d - ring_d)
        x, y, w, h = (
            int(stats[index, cv2.CC_STAT_LEFT]),
            int(stats[index, cv2.CC_STAT_TOP]),
            int(stats[index, cv2.CC_STAT_WIDTH]),
            int(stats[index, cv2.CC_STAT_HEIGHT]),
        )
        weight = (area / frame) * (contrast_l / 5.0 + contrast_c / 5.0)
        introduced = bool(introduced_l >= 1.2)
        blob = {
            "area_pct": round(area_pct, 3),
            "contrast_L": round(contrast_l, 2),
            "contrast_chroma": round(contrast_c, 2),
            "introduced_L": round(introduced_l, 2),
            "synthetic": introduced,
            "weight": round(float(weight), 4),
            "box": [round(x / width, 3), round(y / height, 3),
                    round(w / width, 3), round(h / height, 3)],
        }
        blobs.append(blob)
        if introduced:
            new_blobs.append(blob)
    blobs.sort(key=lambda b: b["weight"], reverse=True)
    new_blobs.sort(key=lambda b: b["weight"], reverse=True)
    blob_score = float(sum(b["weight"] for b in blobs)) * 100.0
    birthmark_score = float(sum(b["weight"] for b in new_blobs)) * 100.0

    # Small high-frequency leftovers (dust, lint, specks) on the open paper.
    gray = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY)
    comb = np.zeros((height, width), np.uint8)
    for k in (9, 17):
        ker = _ellipse(k)
        comb = np.maximum(
            comb,
            np.maximum(
                cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, ker),
                cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, ker),
            ),
        )
    speck_mask = ((comb > 9) & bg).astype(np.uint8) * 255
    n_s, _, stats_s, _ = cv2.connectedComponentsWithStats(speck_mask, 8)
    speck_count = 0
    speck_area = 0
    for i in range(1, n_s):
        a = int(stats_s[i, cv2.CC_STAT_AREA])
        if 2 <= a <= 220:
            speck_count += 1
            speck_area += a
    speck_score = speck_area / frame * 10000.0

    # Product damage: interior of the rembg mask must match the original.
    eroded = cv2.erode(mask, _ellipse(max(3, int(short * 0.006))))
    if not eroded.any():
        eroded = mask
    diff = cv2.cvtColor(cv2.absdiff(orig, result), cv2.COLOR_BGR2GRAY)
    inside = diff[eroded > 0]
    product_delta_mean = float(inside.mean()) if inside.size else 0.0
    product_changed_pct = float((inside > 10).mean() * 100.0) if inside.size else 0.0

    residual_p90 = (
        float(np.percentile(np.abs(resid_L[eval_bg] - centre), 90))
        if eval_bg.any()
        else 0.0
    )
    return {
        "birthmark_count": len(new_blobs),
        "birthmark_area_pct": round(sum(b["area_pct"] for b in new_blobs), 3),
        "birthmark_score": round(birthmark_score, 2),
        "birthmarks": new_blobs[:5],
        "blob_count": len(blobs),
        "blob_area_pct": round(sum(b["area_pct"] for b in blobs), 3),
        "blob_score": round(blob_score, 2),
        "blobs": blobs[:5],
        "speck_count": speck_count,
        "speck_score": round(speck_score, 2),
        "product_delta_mean": round(product_delta_mean, 3),
        "product_changed_pct": round(product_changed_pct, 4),
        "bg_noise_sigma": round(mad_sigma, 2),
        "bg_residual_p90": round(residual_p90, 2),
        "bg_eval_fraction": round(float(eval_bg.mean()), 4),
    }


def _stage_mode(stage_mod, image: np.ndarray, mode: str, glass: bool = False) -> dict:
    if mode == "wash_heal":
        return stage_mod.wash_heal_stage(image, glass=glass)
    if mode == "heal":
        return stage_mod.heal_stage(image, glass=glass)
    if mode == "wash":
        return stage_mod.wash_stage(image, glass=glass)
    if mode == "clean":
        return stage_mod.clean_stage(image)
    raise ValueError(f"unsupported mode {mode}")


def _eval_case(job: dict) -> dict:
    tag = job["tag"]
    orig_path = Path(job["orig"])
    out_dir = Path(job["out_dir"])
    cache_dir = Path(job["cache_dir"])
    cache_dir.mkdir(parents=True, exist_ok=True)
    mode = job["mode"]
    force_closeup = bool(job.get("force_closeup"))
    glass = bool(job.get("glass"))
    max_dim = int(job["max_dim"])

    import stage

    image = _load_orig(orig_path, max_dim)
    stage_state = {"calls": 0, "cache_hits": 0}

    def cached_rembg(img: np.ndarray, threshold: int = 127) -> np.ndarray:
        stage_state["calls"] += 1
        path = _mask_path(cache_dir, img, threshold)
        if path.is_file():
            stage_state["cache_hits"] += 1
            return np.load(str(path))
        mask = _raw_rembg(img, threshold)
        np.save(str(path), mask)
        return mask

    original_rembg = stage._rembg_mask
    stage._rembg_mask = cached_rembg
    started = time.time()
    if force_closeup:
        closeup_info = {"closeup": True, "reason": "gold expected closeup_guard"}
    else:
        closeup_info = stage.classify_closeup(image) if mode in ("wash_heal", "wash", "heal") else {"closeup": False}
    closeup_guard = force_closeup or bool(closeup_info.get("closeup"))
    try:
        if closeup_guard:
            result = stage.closeup_guard_stage(
                image, reason=closeup_info.get("reason") or "close-up"
            )
        else:
            result = _stage_mode(stage, image, mode, glass=glass)
    finally:
        stage._rembg_mask = original_rembg
    elapsed = time.time() - started
    cleaned = result["cleaned"]
    mask_path = _mask_path(cache_dir, image, 96)
    if mask_path.is_file():
        mask = np.load(str(mask_path))
    else:
        # rebuild the original rembg mask once if the mode did not need it
        try:
            mask = _raw_rembg(image, 96)
            np.save(str(mask_path), mask)
        except Exception:  # noqa: BLE001
            mask = np.zeros(image.shape[:2], np.uint8)
    metrics = _analyze(image, cleaned, mask)
    params = result.get("params") or {}
    info = result.get("lasso_info") or {}
    requested = mode
    actual = str(info.get("mode") or params.get("mode") or "")
    fallback = (
        mode in ("wash_heal", "wash", "heal")
        and not closeup_guard
        and (
            actual in ("lightness", "light")
            or "fallback" in str(params.get("mode") or "")
            or "skipped" in str(params.get("mode") or "")
        )
    )
    out_img = out_dir / "images" / f"{tag}__{mode}.jpg"
    out_img.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_img), cleaned, [cv2.IMWRITE_JPEG_QUALITY, 88])
    record = {
        "tag": tag,
        "mode": mode,
        "bucket": job.get("bucket", ""),
        "category": job.get("category", ""),
        "expected_mode": job.get("expected_mode", ""),
        "glass": glass,
        "closeup_guard": closeup_guard,
        "requested_mode": requested,
        "actual_mode": actual,
        "fallback": bool(fallback),
        "heal_pass": params.get("heal_pass"),
        "params_mode": params.get("mode"),
        "elapsed_s": round(elapsed, 2),
        **metrics,
    }
    return record


def _raw_rembg(image: np.ndarray, threshold: int) -> np.ndarray:
    from cleanup import _rembg_mask

    return _rembg_mask(image, threshold=threshold)


def _discover_dataset(
    name: str,
    limit: int,
    bucket: str = "",
    category: str = "",
    include_keep: bool = False,
) -> list[tuple[str, Path, bool, dict]]:
    if name == "wider-guard":
        img_dir = ROOT / "reports" / "wider-guard" / "img"
        kinds: dict[str, str] = {}
        results = ROOT / "reports" / "wider-guard" / "results.json"
        if results.is_file():
            for row in json.loads(results.read_text(encoding="utf-8")):
                kinds[str(row.get("tag") or "")] = str(row.get("kind") or "")
        pairs = sorted(img_dir.glob("*__orig.jpg"))
        return [
            (
                p.name[: -len("__orig.jpg")],
                p,
                kinds.get(p.name[: -len("__orig.jpg")], "") == "glass",
                {"bucket": "wider-guard", "expected_mode": "wash_heal"},
            )
            for p in pairs
        ]
    if name == "hard-50":
        base = ROOT / "reports" / "hard-50"
        data = json.loads((base / "hard50.json").read_text(encoding="utf-8"))
        out = []
        for c in data.get("chosen") or []:
            tag = f"{c['barcode']}__{c['frame']}"
            p = base / tag / "orig.jpg"
            if p.is_file():
                is_glass = str(c.get("pick") or "") == "glass"
                out.append(
                    (
                        tag,
                        p,
                        is_glass,
                        {
                            "bucket": "hard_50",
                            "category": "glassware" if is_glass else "paper_product",
                            "expected_mode": "heal" if is_glass else "wash_heal",
                        },
                    )
                )
        return out
    if name == "e2e-removers":
        base = ROOT / "reports" / "e2e-removers"
        out = []
        for d in sorted(base.iterdir()):
            if d.is_dir():
                for cand in ("orig.jpg", "orig.png"):
                    p = d / cand
                    if p.is_file():
                        out.append((d.name, p, False, {}))
                        break
        return out
    path = Path(name)
    if path.is_dir():
        manifest = path / "manifest.csv"
        if manifest.is_file():
            out: list[tuple[str, Path, bool, dict]] = []
            with manifest.open(encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if bucket and row.get("bucket") != bucket:
                        continue
                    if category and row.get("category") != category:
                        continue
                    if not include_keep and row.get("expected_mode") == "keep":
                        continue
                    image_path = path / (row.get("gold_path") or "")
                    if image_path.is_file():
                        glass = (row.get("glass") or "").strip().lower() in ("yes", "true", "1")
                        meta = {
                            "bucket": row.get("bucket") or "",
                            "category": row.get("category") or "",
                            "expected_mode": row.get("expected_mode") or "",
                            "review_state": row.get("review_state") or "",
                        }
                        out.append((row.get("id") or image_path.stem, image_path, glass, meta))
            return out
        pairs = sorted(path.glob("*__orig.jpg"))
        if pairs:
            return [(p.name[: -len("__orig.jpg")], p, False, {}) for p in pairs]
        return [(p.stem, p, False, {}) for p in sorted(path.glob("*.jpg"))]
    raise SystemExit(f"unknown dataset {name}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="wider-guard")
    ap.add_argument("--mode", default="wash_heal")
    ap.add_argument("--out", default=str(ROOT / ".ai" / "harness" / "birthmark" / "run"))
    ap.add_argument("--cache", default=str(DEFAULT_CACHE))
    ap.add_argument("--max-dim", type=int, default=900)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", default="", help="comma-separated tags to include")
    ap.add_argument("--bucket", default="", help="filter manifest datasets by bucket")
    ap.add_argument("--category", default="", help="filter manifest datasets by category")
    ap.add_argument("--include-keep", action="store_true", help="include negative keep controls from a manifest")
    ap.add_argument(
        "--expected-modes",
        action="store_true",
        help="use each manifest row's expected_mode (heal / wash_heal / closeup_guard) instead of one --mode",
    )
    ap.add_argument("--workers", type=int, default=1)
    args = ap.parse_args()

    cases = _discover_dataset(
        args.dataset,
        args.limit,
        bucket=args.bucket,
        category=args.category,
        include_keep=args.include_keep,
    )
    if args.limit:
        cases = cases[: args.limit]
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        cases = [c for c in cases if c[0] in wanted]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    for tag, path, glass, meta in cases:
        mode = args.mode
        force_closeup = False
        if args.expected_modes:
            expected = meta.get("expected_mode") or ""
            if expected == "closeup_guard":
                force_closeup = True
                mode = "closeup_guard"
            elif expected in ("wash_heal", "heal", "wash"):
                mode = expected
        jobs.append(
            {
                "tag": tag,
                "orig": str(path),
                "out_dir": str(out_dir),
                "cache_dir": args.cache,
                "mode": mode,
                "max_dim": args.max_dim,
                "glass": bool(glass),
                "force_closeup": force_closeup,
                "bucket": meta.get("bucket", ""),
                "category": meta.get("category", ""),
                "expected_mode": meta.get("expected_mode", ""),
            }
        )
    try:
        import cleanup

        model_name = getattr(cleanup, "REMBG_MODEL", "")
    except Exception:  # noqa: BLE001
        model_name = os.environ.get("BGR_MODEL", "")
    print(
        f"evaluating {len(jobs)} images mode={'expected' if args.expected_modes else args.mode} "
        f"model={model_name} dim={args.max_dim} workers={args.workers}"
    )
    records = []
    started = time.time()
    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(_eval_case, job) for job in jobs]
            for n, fut in enumerate(as_completed(futures), 1):
                rec = fut.result()
                records.append(rec)
                print(
                    f"[{n}/{len(jobs)}] {rec['tag']} birthmark={rec['birthmark_score']} "
                    f"({rec['birthmark_count']}) rawblob={rec['blob_score']} "
                    f"specks={rec['speck_count']} prod_delta={rec['product_delta_mean']} "
                    f"fallback={rec['fallback']}",
                    flush=True,
                )
    else:
        for n, job in enumerate(jobs, 1):
            rec = _eval_case(job)
            records.append(rec)
            print(
                f"[{n}/{len(jobs)}] {rec['tag']} birthmark={rec['birthmark_score']} "
                f"({rec['birthmark_count']}) rawblob={rec['blob_score']} "
                f"specks={rec['speck_count']} prod_delta={rec['product_delta_mean']} "
                f"fallback={rec['fallback']} ({rec['elapsed_s']}s)",
                flush=True,
            )
    records.sort(key=lambda r: r["birthmark_score"], reverse=True)
    n = max(1, len(records))
    paper_records = [r for r in records if not r.get("closeup_guard")]
    pn = max(1, len(paper_records))
    def _group_stats(rows: list[dict], key: str) -> dict:
        grouped: dict[str, list[dict]] = {}
        for rec in rows:
            name = str(rec.get(key) or "")
            if name:
                grouped.setdefault(name, []).append(rec)
        out: dict[str, dict] = {}
        for name, recs in sorted(grouped.items()):
            papers = [r for r in recs if not r.get("closeup_guard")]
            n = max(1, len(papers))
            out[name] = {
                "count": len(recs),
                "closeup_cases": sum(1 for r in recs if r.get("closeup_guard")),
                "paper_cases": len(papers),
                "paper_birthmark_cases": sum(1 for r in papers if r["birthmark_count"] > 0),
                "paper_birthmark_score_total": round(sum(r["birthmark_score"] for r in papers), 2),
                "paper_birthmark_score_mean": round(sum(r["birthmark_score"] for r in papers) / n, 2),
                "paper_product_delta_mean": round(sum(r["product_delta_mean"] for r in papers) / n, 3),
                "fallback_cases": sum(1 for r in recs if r.get("fallback")),
                "elapsed_s": round(sum(float(r.get("elapsed_s") or 0.0) for r in recs), 1),
            }
        return out

    summary = {
        "dataset": args.dataset,
        "mode": "expected" if args.expected_modes else args.mode,
        "model": model_name,
        "max_dim": args.max_dim,
        "count": len(records),
        "elapsed_s": round(time.time() - started, 1),
        "closeup_cases": sum(1 for r in records if r.get("closeup_guard")),
        "paper_cases": len(paper_records),
        "paper_birthmark_cases": sum(1 for r in paper_records if r["birthmark_count"] > 0),
        "paper_birthmark_score_total": round(sum(r["birthmark_score"] for r in paper_records), 2),
        "paper_birthmark_score_mean": round(sum(r["birthmark_score"] for r in paper_records) / pn, 2),
        "paper_blob_score_total": round(sum(r["blob_score"] for r in paper_records), 2),
        "paper_speck_score_total": round(sum(r["speck_score"] for r in paper_records), 2),
        "paper_product_delta_mean": round(sum(r["product_delta_mean"] for r in paper_records) / pn, 3),
        "birthmark_cases": sum(1 for r in records if r["birthmark_count"] > 0),
        "birthmark_count_mean": round(sum(r["birthmark_count"] for r in records) / n, 2),
        "birthmark_area_pct_mean": round(sum(r["birthmark_area_pct"] for r in records) / n, 3),
        "birthmark_score_mean": round(sum(r["birthmark_score"] for r in records) / n, 2),
        "birthmark_score_total": round(sum(r["birthmark_score"] for r in records), 2),
        "blob_cases": sum(1 for r in records if r["blob_count"] > 0),
        "blob_count_mean": round(sum(r["blob_count"] for r in records) / n, 2),
        "blob_area_pct_mean": round(sum(r["blob_area_pct"] for r in records) / n, 3),
        "blob_score_mean": round(sum(r["blob_score"] for r in records) / n, 2),
        "blob_score_total": round(sum(r["blob_score"] for r in records), 2),
        "speck_count_mean": round(sum(r["speck_count"] for r in records) / n, 2),
        "speck_score_total": round(sum(r["speck_score"] for r in records), 2),
        "product_delta_mean": round(sum(r["product_delta_mean"] for r in records) / n, 3),
        "fallback_cases": sum(1 for r in records if r["fallback"]),
        "by_bucket": _group_stats(records, "bucket"),
        "by_category": _group_stats(records, "category"),
        "by_expected_mode": _group_stats(records, "expected_mode"),
        "cases": records,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    with (out_dir / "results.jsonl").open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")
    print(
        f"SUMMARY count={summary['count']} paper_cases={summary['paper_cases']} "
        f"closeup={summary['closeup_cases']} "
        f"paper_birthmark_cases={summary['paper_birthmark_cases']} "
        f"paper_birthmark_score_total={summary['paper_birthmark_score_total']} "
        f"paper_rawblob_score_total={summary['paper_blob_score_total']} "
        f"paper_speck_score_total={summary['paper_speck_score_total']} "
        f"paper_prod_delta={summary['paper_product_delta_mean']} "
        f"fallbacks={summary['fallback_cases']} elapsed={summary['elapsed_s']}s"
    )
    print("top paper offenders:")
    for rec in paper_records[:10]:
        print(
            f"  {rec['tag']:16s} birthmark={rec['birthmark_score']:7.2f} "
            f"n={rec['birthmark_count']} area%={rec['birthmark_area_pct']:6.2f} "
            f"rawblob={rec['blob_score']:7.2f} mode={rec['actual_mode']} "
            f"fallback={rec['fallback']}"
        )
    print(f"saved {out_dir / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
