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

try:  # keep one OpenCV thread per worker so multi-worker evaluation scales
    cv2.setNumThreads(1)
except Exception:  # noqa: BLE001
    pass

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


def _augment_title_mask(
    orig: np.ndarray, result: np.ndarray, mask: np.ndarray
) -> np.ndarray:
    """Treat a preserved dark printed title row above the product as product.

    Some products (cards, book covers) carry a dark printed title touching the
    top border, above the main product silhouette the segmenter found. If the
    staged result keeps that title text, it is product content, not leftover
    backdrop clutter or a synthetic mark. Union the title row into the analysis
    mask; if the title was erased in the result, leave the mask unchanged so
    border-erasure metrics still catch the damage.
    """
    if mask is None or not mask.any():
        return mask
    height, width = orig.shape[:2]
    frame = height * width
    gray_o = cv2.cvtColor(orig, cv2.COLOR_BGR2GRAY)
    gray_r = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY)
    hsv_o = cv2.cvtColor(orig, cv2.COLOR_BGR2HSV)
    gx = cv2.Sobel(gray_o, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray_o, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    dark = (
        (gray_o < 120)
        & (hsv_o[:, :, 1] < 45)
    ).astype(np.uint8) * 255
    dark[int(height * 0.15) :, :] = 0
    dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, _ellipse(3))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(dark, 8)
    mask_rows = np.where((mask > 0).any(axis=1))[0]
    product_top = int(mask_rows[0]) if mask_rows.size else height
    chosen: list[int] = []
    spans: list[tuple[int, int]] = []
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < max(40, int(frame * 0.0003)):
            continue
        x, y, w, h = (int(v) for v in stats[i, :4])
        if y > 1 or h > int(height * 0.12) or w > int(width * 0.6):
            continue
        if y + h > product_top + int(height * 0.06):
            continue
        comp = labels[y : y + h, x : x + w] == i
        e90 = float(np.percentile(edge[y : y + h, x : x + w][comp], 90))
        if e90 < 120.0:
            continue
        # Title must still be present (dark) in the result.
        if float(np.median(gray_r[y : y + h, x : x + w][comp])) > 140.0:
            continue
        chosen.append(i)
        spans.append((x, x + w))
    if len(spans) < 2:
        return mask
    if (max(s[1] for s in spans) - min(s[0] for s in spans)) < int(width * 0.5):
        return mask
    out = mask.copy()
    for i in chosen:
        x, y, w, h = (int(v) for v in stats[i, :4])
        comp = (labels[y : y + h, x : x + w] == i).astype(np.uint8) * 255
        comp = cv2.dilate(comp, _ellipse(2))
        sub = out[y : y + h, x : x + w]
        sub[comp > 0] = 255
    # A card/book cover with a printed title is the whole cover, not just the
    # picture the segmenter found inside it. Union the largest cover-like region
    # (deviating from the border paper) below the title into the mask as well.
    try:
        lab = cv2.cvtColor(orig, cv2.COLOR_BGR2LAB).astype(np.float32)
        border = np.concatenate(
            [
                lab[0:5].reshape(-1, 3),
                lab[-5:].reshape(-1, 3),
                lab[:, 0:5].reshape(-1, 3),
                lab[:, -5:].reshape(-1, 3),
            ]
        )
        bg = np.median(border, axis=0)
        dev = np.linalg.norm(lab - bg, axis=2)
        fg = (dev > 18.0).astype(np.uint8) * 255
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, _ellipse(7))
        title_bottom = max(int(stats[i, cv2.CC_STAT_TOP] + stats[i, cv2.CC_STAT_HEIGHT]) for i in chosen)
        fg[: min(height - 1, title_bottom + 4), :] = 0
        n2, lab2, st2, _ = cv2.connectedComponentsWithStats(fg, 8)
        if n2 > 1:
            idx = 1 + int(np.argmax(st2[1:, cv2.CC_STAT_AREA]))
            if int(st2[idx, cv2.CC_STAT_AREA]) >= int(frame * 0.10):
                cover = (lab2 == idx).astype(np.uint8) * 255
                cover = cv2.morphologyEx(cover, cv2.MORPH_CLOSE, _ellipse(11))
                cover = cv2.dilate(cover, _ellipse(5))
                out = np.maximum(out, cover)
    except Exception:  # noqa: BLE001
        pass
    return out


def _synthetic_shadow_allowance(
    height: int,
    width: int,
    mask: np.ndarray,
    depth_pct: float = 12.0,
) -> np.ndarray:
    """Region where the stage is allowed to draw an intentional synthetic shadow:
    below the product bottom contour, within a bounded depth and horizontal span."""
    short = float(min(height, width))
    allow = np.zeros((height, width), bool)
    if mask is None or not mask.any():
        return allow
    mb = mask > 0
    cols = mb.any(axis=0)
    if not cols.any():
        return allow
    xs = np.where(cols)[0].astype(np.float32)
    bottoms = (height - 1) - np.argmax(mb[::-1, :], axis=0)
    curve = np.interp(
        np.arange(width, dtype=np.float32),
        xs,
        bottoms[cols].astype(np.float32),
    ).astype(np.float32)
    yy = np.arange(height, dtype=np.float32)[:, None]
    xx = np.arange(width, dtype=np.float32)[None, :]
    depth = max(4.0, short * depth_pct / 100.0)
    return (
        (yy > (curve[None, :] - 0.004 * short))
        & (yy <= (curve[None, :] + depth))
        & (xx >= (xs.min() - short * 0.05))
        & (xx <= (xs.max() + short * 0.05))
    )


def _absolute_shadow_residual(
    result: np.ndarray,
    mask: np.ndarray,
    shadow_mode: str = "",
    shadow_allowance: np.ndarray | None = None,
) -> dict:
    """P3 metric: absolute shadow left on the output paper, independent of original.

    Fits a clean paper field to the result background while down-weighting dark
    outliers (retained/synthetic shadows). Detects smooth neutral dark residual
    blobs. Synthetic mode gets an allowance for the expected shadow band below
    the product bottom contour; all other shadow on paper counts.
    """
    height, width = result.shape[:2]
    short = float(min(height, width))
    frame = float(height * width)
    out = {
        "abs_shadow_score": 0.0,
        "abs_shadow_area_pct": 0.0,
        "abs_shadow_count": 0,
        "abs_shadow_blobs": [],
        "abs_shadow_threshold": 0.0,
    }
    if mask is None:
        return out
    margin = max(3, int(round(short * 0.008)))
    dilated = cv2.dilate(mask, _ellipse(margin)) if mask.any() else np.zeros_like(mask)
    bg = dilated == 0
    border = max(2, int(short * 0.01))
    bg[:border, :] = False
    bg[-border:, :] = False
    bg[:, :border] = False
    bg[:, -border:] = False
    if int(bg.sum()) < int(frame * 0.02):
        return out
    hsv = cv2.cvtColor(result, cv2.COLOR_BGR2HSV)
    sat = hsv[..., 1]
    gray = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)
    lab = cv2.cvtColor(result, cv2.COLOR_BGR2LAB).astype(np.float32)
    L = lab[..., 0]
    fit = bg & (sat < 55) & (grad < 35)
    if int(fit.sum()) < int(frame * 0.03):
        fit = bg
    field = _quadratic_field(L, fit, (height, width))
    for _ in range(4):
        resid = L - field
        vals = resid[fit]
        if not vals.size:
            break
        mad = 1.4826 * float(np.median(np.abs(vals - np.median(vals)))) + 1e-3
        cut = max(2.5, 2.0 * mad)
        newfit = fit & (resid > -cut) & (resid < max(10.0, 4.0 * mad + 6.0))
        if int(newfit.sum()) < max(100, int(frame * 0.02)):
            break
        fit = newfit
        field = _quadratic_field(L, fit, (height, width))
    resid = L - field
    vals = resid[fit] if fit.any() else resid[bg]
    mad = (
        1.4826 * float(np.median(np.abs(vals - np.median(vals)))) + 1e-3
        if vals.size
        else 1.0
    )
    thr = max(3.5, 2.5 * mad + 1.0)
    out["abs_shadow_threshold"] = round(float(thr), 2)
    dark = bg & (resid < -thr) & (sat < 60) & (grad < 28)
    if shadow_mode == "synthetic" and mask.any():
        allowed = (
            shadow_allowance
            if shadow_allowance is not None
            else _synthetic_shadow_allowance(height, width, mask)
        )
        dark = dark & ~allowed
    cand = cv2.morphologyEx(
        dark.astype(np.uint8) * 255, cv2.MORPH_OPEN, _ellipse(3)
    )
    cand = cv2.morphologyEx(cand, cv2.MORPH_CLOSE, _ellipse(5))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(cand, 8)
    blobs: list[dict] = []
    score = 0.0
    area_total = 0.0
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        area_pct = area / frame * 100.0
        if area_pct < 0.08 or area_pct > 45.0:
            continue
        component = labels == index
        contrast = float(np.median((field - L)[component]))
        # Very high contrast is usually a dark product piece, not a soft shadow.
        if contrast <= 0.0 or contrast > 45.0:
            continue
        x = int(stats[index, cv2.CC_STAT_LEFT])
        y = int(stats[index, cv2.CC_STAT_TOP])
        w = int(stats[index, cv2.CC_STAT_WIDTH])
        h = int(stats[index, cv2.CC_STAT_HEIGHT])
        blobs.append(
            {
                "area_pct": round(area_pct, 3),
                "contrast_L": round(contrast, 2),
                "box": [
                    round(x / width, 3),
                    round(y / height, 3),
                    round(w / width, 3),
                    round(h / height, 3),
                ],
            }
        )
        area_total += area_pct
        score += area_pct * contrast / 5.0
    blobs.sort(key=lambda b: -(b["area_pct"] * b["contrast_L"]))
    out["abs_shadow_score"] = round(score, 2)
    out["abs_shadow_area_pct"] = round(area_total, 3)
    out["abs_shadow_count"] = len(blobs)
    out["abs_shadow_blobs"] = blobs[:5]
    return out


def _boundary_shadow_residual(
    result: np.ndarray,
    mask: np.ndarray,
    shadow_mode: str = "",
    shadow_allowance: np.ndarray | None = None,
) -> dict:
    """Shadow residue bordering the product silhouette, independent of original.

    Retained shadow often hugs the product edge (under soles, between close
    parts) and is swallowed by the segmenter mask, so the mask is only a weak
    prior here: the clean paper field is fitted from far background and shadow
    evidence is judged by paper-relative illumination (neutral, smooth, darker
    than paper). Two tiers:
      strong: l_ratio <= 0.86 anywhere in the mask rim band (up to 6% short side
              inside) or 4% outside — catches swallowed contact/cast shadow;
      soft:   0.86 < l_ratio < 0.95, only in a thin band around the contour —
              catches the grey contact halo under white soles.
    The original is not consulted, so retained and introduced shadow both count.
    """
    height, width = result.shape[:2]
    short = float(min(height, width))
    frame = float(height * width)
    out = {
        "rim_shadow_score": 0.0,
        "rim_shadow_area_pct": 0.0,
        "rim_shadow_count": 0,
        "rim_shadow_blobs": [],
        "rim_shadow_strong_area_pct": 0.0,
        "rim_shadow_soft_area_pct": 0.0,
        "rim_shadow_band_px": 0,
        "rim_shadow_threshold": 0.0,
    }
    if mask is None or not (mask > 0).any():
        return out
    if shadow_mode == "synthetic" and shadow_allowance is None:
        shadow_allowance = _synthetic_shadow_allowance(height, width, mask)
    border = max(2, int(short * 0.01))
    far = cv2.dilate(mask, _ellipse(max(5, int(short * 0.03)))) == 0
    far[:border, :] = False
    far[-border:, :] = False
    far[:, :border] = False
    far[:, -border:] = False
    if int(far.sum()) < int(frame * 0.02):
        return out
    lab = cv2.cvtColor(result, cv2.COLOR_BGR2LAB).astype(np.float32)
    L, A, B = lab[..., 0], lab[..., 1], lab[..., 2]
    sat = cv2.cvtColor(result, cv2.COLOR_BGR2HSV)[..., 1].astype(np.float32)
    gray = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)
    fit = far & (sat < 55.0) & (grad < 35.0)
    if int(fit.sum()) < int(frame * 0.03):
        fit = far
    fL = _quadratic_field(L, fit, (height, width))
    fA = _quadratic_field(A, fit, (height, width))
    fB = _quadratic_field(B, fit, (height, width))
    for _ in range(4):
        resid = L - fL
        vals = resid[fit]
        if not vals.size:
            break
        mad = 1.4826 * float(np.median(np.abs(vals - np.median(vals)))) + 1e-3
        cut = max(2.5, 2.0 * mad)
        newfit = fit & (resid > -cut) & (resid < max(10.0, 4.0 * mad + 6.0))
        if int(newfit.sum()) < max(100, int(frame * 0.02)):
            break
        fit = newfit
        fL = _quadratic_field(L, fit, (height, width))
        fA = _quadratic_field(A, fit, (height, width))
        fB = _quadratic_field(B, fit, (height, width))

    l_ratio = L / np.maximum(fL, 8.0)
    drop_L = fL - L
    chroma_dev = np.sqrt((A - fA) ** 2 + (B - fB) ** 2)
    smooth_gray = cv2.GaussianBlur(gray, (0, 0), 1.2)
    k = max(7, (min(height, width) // 120) | 1)
    mean = cv2.blur(smooth_gray, (k, k))
    square = cv2.blur(smooth_gray * smooth_gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))
    sgx = cv2.Sobel(smooth_gray, cv2.CV_32F, 1, 0, ksize=3)
    sgy = cv2.Sobel(smooth_gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(sgx, sgy)
    mb = (mask > 0).astype(np.uint8)

    def _rim_zone(inner_pct: float, outer_pct: float) -> np.ndarray:
        ip = max(3, int(round(short * inner_pct)))
        op = max(5, int(round(short * outer_pct)))
        inner_ring = (mask > 0) & (cv2.erode(mb, _ellipse(ip * 2 + 1)) == 0)
        outer_ring = (cv2.dilate(mb, _ellipse(op * 2 + 1)) > 0) & (mask == 0)
        zone = inner_ring | outer_ring
        zone[:border, :] = False
        zone[-border:, :] = False
        zone[:, :border] = False
        zone[:, -border:] = False
        return zone

    strong_zone = _rim_zone(0.06, 0.04)
    soft_zone = _rim_zone(0.018, 0.030)
    if shadow_allowance is not None:
        strong_zone = strong_zone & ~shadow_allowance
        soft_zone = soft_zone & ~shadow_allowance
    base = (
        (drop_L > 5.0)
        & (chroma_dev < 12.0)
        & (sat < 60.0)
        & (texture < 4.0)
        & (edge < 25.0)
        & (l_ratio > 0.35)
    )
    strong = base & (l_ratio <= 0.86) & strong_zone
    soft = (
        base
        & (chroma_dev < 10.0)
        & (sat < 55.0)
        & (texture < 3.6)
        & (edge < 22.0)
        & (l_ratio > 0.86)
        & (l_ratio < 0.95)
        & soft_zone
    )
    out["rim_shadow_band_px"] = max(3, int(round(short * 0.06)))
    blobs: list[dict] = []
    score = 0.0
    area_total = 0.0
    for tier_name, tier_mask, weight, min_area, lr_lo, lr_hi in (
        ("strong", strong, 1.0, 0.08, 0.38, 0.88),
        ("soft", soft, 0.45, 0.10, 0.85, 0.94),
    ):
        cand = cv2.morphologyEx(
            tier_mask.astype(np.uint8) * 255, cv2.MORPH_OPEN, _ellipse(3)
        )
        cand = cv2.morphologyEx(cand, cv2.MORPH_CLOSE, _ellipse(5))
        count, labels, stats, _ = cv2.connectedComponentsWithStats(cand, 8)
        tier_area = 0.0
        for index in range(1, count):
            area = int(stats[index, cv2.CC_STAT_AREA])
            area_pct = area / frame * 100.0
            if area_pct < min_area:
                continue
            comp = labels == index
            med_lr = float(np.median(l_ratio[comp]))
            if med_lr < lr_lo or med_lr > lr_hi:
                continue
            tier_area += area_pct
            area_total += area_pct
            score += weight * area_pct * min(max(0.0, 0.95 - med_lr), 0.55) * 20.0
            x = int(stats[index, cv2.CC_STAT_LEFT])
            y = int(stats[index, cv2.CC_STAT_TOP])
            w = int(stats[index, cv2.CC_STAT_WIDTH])
            h = int(stats[index, cv2.CC_STAT_HEIGHT])
            blobs.append(
                {
                    "tier": tier_name,
                    "area_pct": round(area_pct, 3),
                    "l_ratio": round(med_lr, 3),
                    "contrast_L": round(float(np.median(drop_L[comp])), 2),
                    "box": [
                        round(x / width, 3),
                        round(y / height, 3),
                        round(w / width, 3),
                        round(h / height, 3),
                    ],
                }
            )
        if tier_name == "strong":
            out["rim_shadow_strong_area_pct"] = round(tier_area, 3)
        else:
            out["rim_shadow_soft_area_pct"] = round(tier_area, 3)
    blobs.sort(key=lambda b: -b["area_pct"])
    out["rim_shadow_score"] = round(score, 2)
    out["rim_shadow_area_pct"] = round(area_total, 3)
    out["rim_shadow_count"] = len(blobs)
    out["rim_shadow_blobs"] = blobs[:5]
    return out


def _analyze(
    orig: np.ndarray,
    result: np.ndarray,
    mask: np.ndarray,
    shadow_mode: str = "",
    synthetic_shadow_map: np.ndarray | None = None,
) -> dict:
    """Measure birth marks, specks and product damage on a staged result."""
    mask = _augment_title_mask(orig, result, mask)
    height, width = result.shape[:2]
    short = min(height, width)
    frame = float(height * width)
    shadow_allowance = None
    if shadow_mode == "synthetic":
        if (
            synthetic_shadow_map is not None
            and getattr(synthetic_shadow_map, "shape", None) is not None
            and synthetic_shadow_map.shape[:2] == (height, width)
        ):
            shadow_allowance = cv2.dilate(
                (synthetic_shadow_map > 0.002).astype(np.uint8), _ellipse(7)
            ) > 0
        else:
            shadow_allowance = _synthetic_shadow_allowance(height, width, mask)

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
    if shadow_allowance is not None:
        candidate[shadow_allowance] = 0
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_OPEN, _ellipse(3))
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_CLOSE, _ellipse(5))

    # Visible edit support: how much of the frame actually changed. Used to
    # suppress metric-only failures on frames that are effectively unchanged.
    diff_gray_all = cv2.cvtColor(cv2.absdiff(orig, result), cv2.COLOR_BGR2GRAY)
    changed_pct_gt8 = float((diff_gray_all > 8).mean() * 100.0)
    changed_pct_gt30 = float((diff_gray_all > 30).mean() * 100.0)
    changed_pct_gt60 = float((diff_gray_all > 60).mean() * 100.0)

    hsv_r_early = cv2.cvtColor(result, cv2.COLOR_BGR2HSV)
    gray_r_u8 = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY)
    gx_early = cv2.Sobel(gray_r_u8, cv2.CV_32F, 1, 0, ksize=3)
    gy_early = cv2.Sobel(gray_r_u8, cv2.CV_32F, 0, 1, ksize=3)
    grad_r_early = cv2.magnitude(gx_early, gy_early)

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
    mark_blobs: list[dict] = []
    shadow_blobs: list[dict] = []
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
        comp_delta_mean = float(np.mean(np.abs(delta_L[component])))
        x, y, w, h = (
            int(stats[index, cv2.CC_STAT_LEFT]),
            int(stats[index, cv2.CC_STAT_TOP]),
            int(stats[index, cv2.CC_STAT_WIDTH]),
            int(stats[index, cv2.CC_STAT_HEIGHT]),
        )
        if x <= border or y <= border or x + w >= width - border or y + h >= height - border:
            continue
        weight = (area / frame) * (contrast_l / 5.0 + contrast_c / 5.0)
        introduced = bool(introduced_l >= 1.2 and comp_delta_mean >= 2.0)
        comp_grad = float(np.median(grad_r_early[component]))
        comp_sat = float(np.median(hsv_r_early[..., 1][component]))
        comp_chroma = float(np.median(resid_ab[component]))
        # Smooth neutral darker-than-ring patch = cast-shadow / shadow-peel
        # remnant; compact, textured, coloured, or very high contrast = mark.
        shadow_like = bool(
            contrast_c < 14.0
            and comp_chroma < 14.0
            and comp_sat < 60.0
            and comp_grad < 28.0
            and contrast_l <= 40.0
        )
        blob = {
            "area_pct": round(area_pct, 3),
            "contrast_L": round(contrast_l, 2),
            "contrast_chroma": round(contrast_c, 2),
            "introduced_L": round(introduced_l, 2),
            "component_delta_L": round(comp_delta_mean, 2),
            "texture": round(comp_grad, 2),
            "sat": round(comp_sat, 1),
            "shadow_like": shadow_like,
            "kind": "shadow" if shadow_like else "mark",
            "synthetic": introduced,
            "weight": round(float(weight), 4),
            "box": [round(x / width, 3), round(y / height, 3),
                    round(w / width, 3), round(h / height, 3)],
        }
        blobs.append(blob)
        if introduced:
            new_blobs.append(blob)
            if shadow_like:
                shadow_blobs.append(blob)
            else:
                mark_blobs.append(blob)
    blobs.sort(key=lambda b: b["weight"], reverse=True)
    new_blobs.sort(key=lambda b: b["weight"], reverse=True)
    mark_blobs.sort(key=lambda b: b["weight"], reverse=True)
    shadow_blobs.sort(key=lambda b: b["weight"], reverse=True)
    blob_score = float(sum(b["weight"] for b in blobs)) * 100.0
    birthmark_score = float(sum(b["weight"] for b in new_blobs)) * 100.0
    mark_score = float(sum(b["weight"] for b in mark_blobs)) * 100.0
    shadow_score = float(sum(b["weight"] for b in shadow_blobs)) * 100.0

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
    diff = diff_gray_all
    inside = diff[eroded > 0]
    product_delta_mean = float(inside.mean()) if inside.size else 0.0
    product_changed_pct = float((inside > 10).mean() * 100.0) if inside.size else 0.0

    # Feature/detail loss inside the product: original detail (strong edges or
    # dark product tones) that got lightened/changed substantially. Catches
    # localized "removed features" that a low mean product_delta can miss.
    gray_r = gray.astype(np.float32)
    gray_of = gray_o.astype(np.float32)
    product_lift_mean = 0.0
    product_detail_loss_pct = 0.0
    product_detail_changed_pct = 0.0
    if eroded.any() and inside.size:
        prod_vals = gray_of[eroded > 0]
        dark_cut = float(np.percentile(prod_vals, 25))
        detail_mask = (eroded > 0) & ((grad_o > 20.0) | (gray_of <= dark_cut))
        if detail_mask.any():
            delta_g = gray_r - gray_of
            product_detail_loss_pct = float(
                ((delta_g[detail_mask] > 18.0)).mean() * 100.0
            )
            product_detail_changed_pct = float(
                (np.abs(delta_g[detail_mask]) > 18.0).mean() * 100.0
            )
        product_lift_mean = float((gray_r[eroded > 0] - gray_of[eroded > 0]).mean())

    # High-frequency grey/bright spots INTRODUCED inside the product (close-up
    # fabric spotting that the backdrop speck metric cannot see).
    comb_o = np.zeros((height, width), np.uint8)
    gray_b = gray_o.astype(np.uint8)
    for k in (9, 17):
        ker = _ellipse(k)
        comb_o = np.maximum(
            comb_o,
            np.maximum(
                cv2.morphologyEx(gray_b, cv2.MORPH_BLACKHAT, ker),
                cv2.morphologyEx(gray_b, cv2.MORPH_TOPHAT, ker),
            ),
        )
    orig_spot = cv2.dilate(((comb_o > 9) & (eroded > 0)).astype(np.uint8) * 255, _ellipse(3))
    prod_spot_mask = ((comb > 9) & (eroded > 0) & (orig_spot == 0)).astype(np.uint8) * 255
    n_ps, _, stats_ps, _ = cv2.connectedComponentsWithStats(prod_spot_mask, 8)
    product_spot_count = 0
    product_spot_area = 0
    for i in range(1, n_ps):
        a = int(stats_ps[i, cv2.CC_STAT_AREA])
        if 3 <= a <= 400:
            product_spot_count += 1
            product_spot_area += a
    product_spot_score = product_spot_area / frame * 10000.0

    # Grey outline/halo around the product: an INTRODUCED dark neutral ring
    # just outside the mask (band darker than the outer paper ring in the
    # result, but not already dark the same way in the original).
    hsv_r = hsv_r_early
    sat_r = hsv_r[..., 1]
    sat_o = hsv_o[..., 1]
    outline_score = 0.0
    outline_pct = 0.0
    outline_pixels = 0
    outline_dark_pixels = 0
    outline_area_pct = 0.0
    outline_strength = 0.0
    outline_band_width_px = 0
    outline_introduced_pct = 0.0
    outline_band_grad = 0.0
    outline_band_sat = 0.0
    outline_quadrants = 0
    outline_kind = "none"
    paper_like_bg = float(eval_bg.mean()) >= 0.05
    if mask.any() and paper_like_bg:
        r_inner = max(2, int(short * 0.003))
        r_outer = max(5, int(short * 0.015))
        r_ref = max(9, int(short * 0.04))
        mb = (mask > 0).astype(np.uint8) * 255
        inner = cv2.dilate(mb, _ellipse(max(3, r_inner * 2 + 1)))
        outer = cv2.dilate(mb, _ellipse(max(5, r_outer * 2 + 1)))
        outer2 = cv2.dilate(mb, _ellipse(max(7, r_ref * 2 + 1)))
        band = (outer > 0) & (inner == 0)
        ref_ring = (outer2 > 0) & (outer == 0) & bg
        for arr in (band, ref_ring):
            arr[:border, :] = False
            arr[-border:, :] = False
            arr[:, :border] = False
            arr[:, -border:] = False
        if band.any() and ref_ring.any():
            outline_pixels = int(band.sum())
            outline_band_width_px = int(max(r_outer - r_inner, 0))
            ref_r = float(np.median(resid_L[ref_ring]))
            ref_o = float(np.median(gray_o[ref_ring]))
            band_r = resid_L[band]
            dark_r = (band_r < ref_r - 5.0) & (sat_r[band] < 75)
            dark_o = (gray_o[band] < ref_o - 5.0) & (sat_o[band] < 75)
            introduced = dark_r & (~dark_o)
            if shadow_allowance is not None:
                introduced = introduced & (~shadow_allowance[band])
            outline_pct = float(introduced.mean() * 100.0)
            outline_introduced_pct = outline_pct
            outline_dark_pixels = int(introduced.sum())
            outline_area_pct = round(outline_dark_pixels / frame * 100.0, 3)
            if introduced.any():
                strength = float(np.median(np.clip(ref_r - band_r[introduced], 0.0, 30.0)))
                orig_strength = float(np.median(np.clip(ref_o - gray_of[band][introduced], 0.0, 30.0)))
                gain = max(0.0, strength - max(0.0, orig_strength))
                outline_strength = round(gain, 2)
                outline_score = outline_pct * min(1.0, gain / 10.0)
                outline_band_grad = float(np.median(grad_r_early[band][introduced]))
                outline_band_sat = float(np.median(sat_r[band][introduced]))
                ys_b, xs_b = np.nonzero(band)
                ys_i = ys_b[introduced]
                xs_i = xs_b[introduced]
                ys_m, xs_m = np.nonzero(mask)
                if xs_i.size and xs_m.size:
                    midx = 0.5 * (float(xs_m.min()) + float(xs_m.max()))
                    midy = 0.5 * (float(ys_m.min()) + float(ys_m.max()))
                    left = xs_i < midx
                    top = ys_i < midy
                    total_i = max(1, int(xs_i.size))
                    quads = [
                        int(np.sum((~left) & (~top))),
                        int(np.sum((~left) & top)),
                        int(np.sum(left & (~top))),
                        int(np.sum(left & top)),
                    ]
                    outline_quadrants = sum(1 for q in quads if q / total_i >= 0.10)

    # Foreign objects / props still visible on the backdrop: distinct
    # high-contrast or textured components (unlike smooth birth-mark blobs).
    prop_count = 0
    prop_area_pct = 0.0
    prop_score = 0.0
    props = []
    attached_prop_count = 0
    attached_prop_area_pct = 0.0
    attached_props: list[dict] = []
    near_mask = (
        cv2.dilate(mask, _ellipse(max(5, int(short * 0.12) | 1))) > 0
        if mask.any()
        else np.zeros((height, width), bool)
    )
    if paper_like_bg:
        grad_r = cv2.Sobel(gray_r, cv2.CV_32F, 1, 0, ksize=3)
        gy_r = cv2.Sobel(gray_r, cv2.CV_32F, 0, 1, ksize=3)
        grad_rm = cv2.magnitude(grad_r, gy_r)
        strong = (
            bg
            & (
                (resid_L <= -10.0)
                | (resid_L >= 12.0)
                | (resid_ab >= 12.0)
                | (sat_r >= 75)
            )
        ).astype(np.uint8) * 255
        strong = cv2.morphologyEx(strong, cv2.MORPH_OPEN, _ellipse(3))
        strong = cv2.morphologyEx(strong, cv2.MORPH_CLOSE, _ellipse(5))
        n_p, labels_p, stats_p, _ = cv2.connectedComponentsWithStats(strong, 8)
        for index in range(1, n_p):
            area_p = int(stats_p[index, cv2.CC_STAT_AREA])
            area_pct = area_p / frame * 100.0
            if area_pct < 0.08 or area_pct > 15.0:
                continue
            comp = labels_p == index
            g90 = float(np.percentile(grad_rm[comp], 90))
            c_med = float(np.median(resid_ab[comp]))
            s_med = float(np.median(sat_r[comp]))
            l_med = float(np.median(resid_L[comp]))
            # Object-like: sharp/textured or clearly coloured, not a soft shadow.
            if g90 < 22.0 and c_med < 12.0 and s_med < 75:
                continue
            x, y, w, h = (
                int(stats_p[index, cv2.CC_STAT_LEFT]),
                int(stats_p[index, cv2.CC_STAT_TOP]),
                int(stats_p[index, cv2.CC_STAT_WIDTH]),
                int(stats_p[index, cv2.CC_STAT_HEIGHT]),
            )
            item = {
                "area_pct": round(area_pct, 3),
                "resid_L": round(l_med, 2),
                "chroma": round(c_med, 2),
                "sat": round(s_med, 1),
                "edge90": round(g90, 1),
                "box": [round(x / width, 3), round(y / height, 3),
                        round(w / width, 3), round(h / height, 3)],
            }
            if (comp & near_mask).any():
                # Region hugs or overlaps the product silhouette: usually a
                # product part the mask missed (or an attached shadow), not an
                # isolated foreign object left on the backdrop.
                attached_prop_count += 1
                attached_prop_area_pct += area_pct
                attached_props.append(item)
                continue
            contrast = abs(l_med) / 5.0 + c_med / 5.0
            weight = (area_pct / 100.0) * (contrast + g90 / 60.0)
            prop_count += 1
            prop_area_pct += area_pct
            prop_score += weight
            props.append(item)
        props.sort(key=lambda p: p["area_pct"] * (abs(p["resid_L"]) + p["chroma"]), reverse=True)
        attached_props.sort(key=lambda p: p["area_pct"] * (abs(p["resid_L"]) + p["chroma"]), reverse=True)
        prop_score = prop_score * 100.0

    # Hangers: detect thin elongated structures in the top zone (plastic/wood
    # bar, metal clips, hook) OUTSIDE the product mask so garment shadows do not
    # count. Policy accepts whole hanger kept OR fully removed; partial fails.
    hanger_pixels = 0
    hanger_loss_pct = 0.0
    hanger_retained_pct = 100.0
    hanger_state = "none"
    hanger_band_pct = 0.0
    k_h = max(9, int(short * 0.03)) | 1
    blackhat_o = cv2.morphologyEx(gray_o, cv2.MORPH_BLACKHAT, _ellipse(k_h))
    thin_raw = (
        (blackhat_o > 14)
        & (gray_o < 140)
        & (hsv_o[..., 1] < 60)
    ).astype(np.uint8) * 255
    thin_raw = cv2.morphologyEx(thin_raw, cv2.MORPH_OPEN, _ellipse(3))
    thin_raw[int(height * 0.28):, :] = 0
    n_h, lab_h, st_h, _ = cv2.connectedComponentsWithStats(thin_raw, 8)
    thin_keep = np.zeros_like(thin_raw)
    for i in range(1, n_h):
        area_h = int(st_h[i, cv2.CC_STAT_AREA])
        if area_h < max(40, int(frame * 0.0004)):
            continue
        w_h = int(st_h[i, cv2.CC_STAT_WIDTH])
        h_h = int(st_h[i, cv2.CC_STAT_HEIGHT])
        span = max(w_h, h_h)
        fill = area_h / max(1, w_h * h_h)
        if span < short * 0.10 or fill > 1.01:
            continue
        if w_h < h_h * 2.8:
            continue
        thin_keep[lab_h == i] = 255
    if thin_keep.any() and mask.any():
        # Only hanger parts visible outside the garment/product mask.
        outside_mask = cv2.dilate(mask, _ellipse(max(3, int(short * 0.003) | 1))) == 0
        thin_keep = (thin_keep > 0) & outside_mask
        thin_keep = thin_keep.astype(np.uint8) * 255
    if thin_keep.any():
        hanger_pixels = int((thin_keep > 0).sum())
        lifted = (gray_r - gray_of) > 18.0
        hanger_loss_pct = float((lifted & (thin_keep > 0)).sum() / hanger_pixels * 100.0)
        hanger_retained_pct = 100.0 - hanger_loss_pct
        if hanger_loss_pct <= 15.0:
            hanger_state = "kept"
        elif hanger_loss_pct >= 90.0:
            hanger_state = "removed"
        else:
            hanger_state = "partial"
        ys_h, xs_h = np.nonzero(thin_keep > 0)
        if xs_h.size:
            hanger_band_pct = round(
                float((ys_h.max() - ys_h.min() + 1) / height * 100.0), 1
            )
        # A real hanger sits in a compact band near the top; thin horizontal
        # cable runs or plug bands spread over the top zone are not hangers.
        if hanger_pixels < int(frame * 0.001) or hanger_band_pct > 12.0:
            hanger_pixels = 0
            hanger_loss_pct = 0.0
            hanger_retained_pct = 100.0
            hanger_state = "none"

    # Attached-object erasure: product parts the mask missed (cords, tags,
    # hanger pieces) that got washed to paper. Only coherent original
    # object-like components outside the mask but adjacent to it count; smooth
    # neutral cast shadows and isolated background props are excluded.
    erased_attached_count = 0
    erased_attached_pct = 0.0
    erased_attached_score = 0.0
    erased_attached: list[dict] = []
    if mask.any():
        lab_o = cv2.cvtColor(orig, cv2.COLOR_BGR2LAB).astype(np.float32)
        Lo, Ao, Bo = lab_o[..., 0], lab_o[..., 1], lab_o[..., 2]
        fo_L = _quadratic_field(Lo, eval_bg, (height, width))
        fo_A = _quadratic_field(Ao, eval_bg, (height, width))
        fo_B = _quadratic_field(Bo, eval_bg, (height, width))
        ro_L = Lo - fo_L
        ro_ab = np.sqrt((Ao - fo_A) ** 2 + (Bo - fo_B) ** 2)
        attach_band = (
            cv2.dilate(mask, _ellipse(max(5, int(short * 0.055) | 1))) > 0
        ) & (cv2.dilate(mask, _ellipse(max(3, int(short * 0.006) | 1))) == 0)
        object_like = (
            outside_mask if "outside_mask" in locals() else mask == 0
        ) & (
            (hsv_o[..., 1] > 35)
            | (ro_ab > 10.0)
            | (grad_o > 18.0)
            | (gray_o < 100)
        )
        erased_candidate = (
            attach_band
            & object_like
            & (diff_gray_all > 12)
            & (
                (np.abs(resid_L) < 4.0)
                | (np.abs(resid_L) < 0.35 * np.abs(ro_L))
            )
        ).astype(np.uint8) * 255
        erased_candidate = cv2.morphologyEx(
            erased_candidate, cv2.MORPH_OPEN, _ellipse(3)
        )
        erased_candidate = cv2.morphologyEx(
            erased_candidate, cv2.MORPH_CLOSE, _ellipse(5)
        )
        n_e, lab_e, st_e, _ = cv2.connectedComponentsWithStats(erased_candidate, 8)
        for index in range(1, n_e):
            area_e = int(st_e[index, cv2.CC_STAT_AREA])
            area_pct_e = area_e / frame * 100.0
            if area_pct_e < 0.04 or area_pct_e > 25.0:
                continue
            comp_e = lab_e == index
            l_med_e = float(np.median(ro_L[comp_e]))
            c_med_e = float(np.median(ro_ab[comp_e]))
            g90_e = float(np.percentile(grad_o[comp_e], 90)) if comp_e.any() else 0.0
            # Exclude soft/neutral shadow folds even if they touched the band.
            sat_max_e = float(hsv_o[..., 1][comp_e].max())
            sat90_e = float(np.percentile(hsv_o[..., 1][comp_e], 90))
            if g90_e < 30.0 and c_med_e < 12.0 and sat_max_e < 45.0:
                continue
            # Soft dark neutral shadow removed from between/under the product is
            # not an erased product part (e.g. the gap shadow between two shoes).
            if (
                g90_e < 30.0
                and c_med_e < 8.0
                and sat90_e < 38.0
                and l_med_e < -25.0
            ):
                continue
            x, y, w, h = (
                int(st_e[index, cv2.CC_STAT_LEFT]),
                int(st_e[index, cv2.CC_STAT_TOP]),
                int(st_e[index, cv2.CC_STAT_WIDTH]),
                int(st_e[index, cv2.CC_STAT_HEIGHT]),
            )
            aspect_e = w / max(1, h)
            # A wide, neutral strip along the bottom is a peeled cast shadow,
            # not an attached product part that got erased.
            if aspect_e >= 4.5 and (y / height) >= 0.60 and sat90_e <= 55.0 and c_med_e < 9.0:
                continue
            contrast_e = abs(l_med_e) / 6.0 + c_med_e / 6.0 + g90_e / 60.0
            weight_e = (area_pct_e / 100.0) * contrast_e
            erased_attached_count += 1
            erased_attached_pct += area_pct_e
            erased_attached_score += weight_e
            erased_attached.append(
                {
                    "area_pct": round(area_pct_e, 3),
                    "orig_resid_L": round(l_med_e, 2),
                    "chroma": round(c_med_e, 2),
                    "edge90": round(g90_e, 1),
                    "box": [round(x / width, 3), round(y / height, 3),
                            round(w / width, 3), round(h / height, 3)],
                }
            )
        erased_attached.sort(key=lambda e: e["area_pct"], reverse=True)
        erased_attached_score = erased_attached_score * 100.0

    edge_shadow_delta = 0.0
    edge_shadow_band_px = 0
    inner_rim_roughness = 0.0
    if mask.any() and paper_like_bg:
        hp_r_edge = np.abs(
            gray_r - cv2.GaussianBlur(gray_r, (0, 0), 1.2)
        )
        hp_o_edge = np.abs(
            gray_of - cv2.GaussianBlur(gray_of, (0, 0), 1.2)
        )
        mb = mask > 0
        cols = mb.any(axis=0)
        bottom_idx = np.where(
            cols, height - 1 - np.argmax(mb[::-1, :], axis=0), -1
        )
        k_edge = max(4, int(short * 0.006))
        yy = np.arange(height)[:, None]
        tight = (
            (yy > bottom_idx[None, :])
            & (yy <= bottom_idx[None, :] + k_edge)
            & (bottom_idx[None, :] >= 0)
            & (bottom_idx[None, :] < height - 6)
        )
        edge_shadow_band_px = int(tight.sum())
        if edge_shadow_band_px:
            edge_shadow_delta = round(
                float(hp_r_edge[tight].mean() - hp_o_edge[tight].mean()), 3
            )
        # S18 inner-rim contour roughness: per-column high-pass change in the
        # tight rim band around the product mask's bottom edge. A subtle jagged
        # shadow fringe hugging the rim shows up in the upper tail even when
        # the whole-band mean is tiny.
        col_delta: list[float] = []
        for x in np.where((bottom_idx >= 0) & (bottom_idx < height - k_edge - 2))[0]:
            b = int(bottom_idx[x])
            col_delta.append(
                float(
                    hp_r_edge[b + 1 : b + k_edge + 1, x].mean()
                    - hp_o_edge[b + 1 : b + k_edge + 1, x].mean()
                )
            )
        if col_delta:
            inner_rim_roughness = round(
                float(np.percentile(np.array(col_delta), 95)), 2
            )

    erased_border_pct = 0.0
    erased_border_count = 0
    erased_border: list[dict] = []
    if mask.any():
        paper_result = (
            (np.abs(resid_L) < 9.0)
            & (hsv_r_early[..., 1] < 45)
            & (resid_ab < 12.0)
        )
        orig_content = (
            (hsv_o[..., 1] > 45)
            | (ro_ab > 12.0)
            | (gray_of < 115)
            | (grad_o > 22.0)
        )
        border_cand = (
            (diff_gray_all > 18.0) & paper_result & orig_content
        ).astype(np.uint8) * 255
        border_cand = cv2.morphologyEx(
            border_cand, cv2.MORPH_OPEN, _ellipse(3)
        )
        border_cand = cv2.morphologyEx(
            border_cand, cv2.MORPH_CLOSE, _ellipse(7)
        )
        n_b, lab_b, st_b, _ = cv2.connectedComponentsWithStats(border_cand, 8)
        margin_x = max(2, int(width * 0.015))
        margin_y = max(2, int(height * 0.015))
        for index in range(1, n_b):
            area_b = int(st_b[index, cv2.CC_STAT_AREA])
            area_pct_b = area_b / frame * 100.0
            if area_pct_b < 0.05 or area_pct_b > 30.0:
                continue
            x, y, w, h = (
                int(st_b[index, cv2.CC_STAT_LEFT]),
                int(st_b[index, cv2.CC_STAT_TOP]),
                int(st_b[index, cv2.CC_STAT_WIDTH]),
                int(st_b[index, cv2.CC_STAT_HEIGHT]),
            )
            touches = (
                x <= margin_x
                or y <= margin_y
                or x + w >= width - margin_x
                or y + h >= height - margin_y
            )
            if not touches:
                continue
            comp_b = lab_b == index
            g50_b = float(np.median(grad_o[comp_b]))
            g90_b = float(np.percentile(grad_o[comp_b], 90))
            sat90_b = float(np.percentile(hsv_o[..., 1][comp_b], 90))
            chr90_b = float(np.percentile(ro_ab[comp_b], 90))
            # Smooth colour fields (a printed zip edge etc.) are not erased
            # text/foreground content; require sharp edges or strong high-end
            # chroma plus some edge structure.
            if g90_b < 120.0 or chr90_b > 12.0:
                continue
            aspect_b = w / max(1, h)
            if (
                aspect_b >= 4.5
                and (y / height) >= 0.60
                and sat90_b <= 55.0
                and chr90_b < 9.0
            ):
                continue
            erased_border_count += 1
            erased_border_pct += area_pct_b
            erased_border.append(
                {
                    "area_pct": round(area_pct_b, 3),
                    "edge90": round(g90_b, 1),
                    "sat90": round(sat90_b, 1),
                    "chroma90": round(chr90_b, 1),
                    "box": [round(x / width, 3), round(y / height, 3),
                            round(w / width, 3), round(h / height, 3)],
                }
            )
        erased_border.sort(key=lambda e: e["area_pct"], reverse=True)

    residual_p90 = (
        float(np.percentile(np.abs(resid_L[eval_bg] - centre), 90))
        if eval_bg.any()
        else 0.0
    )
    abs_shadow = _absolute_shadow_residual(
        result, mask, shadow_mode=shadow_mode, shadow_allowance=shadow_allowance
    )
    rim_shadow = _boundary_shadow_residual(
        result, mask, shadow_mode=shadow_mode, shadow_allowance=shadow_allowance
    )
    return {
        **abs_shadow,
        **rim_shadow,
        "shadow_mode": shadow_mode or "natural",
        "birthmark_count": len(new_blobs),
        "birthmark_area_pct": round(sum(b["area_pct"] for b in new_blobs), 3),
        "birthmark_score": round(birthmark_score, 2),
        "birthmarks": new_blobs[:5],
        "mark_count": len(mark_blobs),
        "mark_area_pct": round(sum(b["area_pct"] for b in mark_blobs), 3),
        "mark_score": round(mark_score, 2),
        "mark_blobs": mark_blobs[:5],
        "shadow_count": len(shadow_blobs),
        "shadow_area_pct": round(sum(b["area_pct"] for b in shadow_blobs), 3),
        "shadow_score": round(shadow_score, 2),
        "shadow_blobs": shadow_blobs[:5],
        "changed_pct_gt8": round(changed_pct_gt8, 3),
        "changed_pct_gt30": round(changed_pct_gt30, 3),
        "changed_pct_gt60": round(changed_pct_gt60, 3),
        "blob_count": len(blobs),
        "blob_area_pct": round(sum(b["area_pct"] for b in blobs), 3),
        "blob_score": round(blob_score, 2),
        "blobs": blobs[:5],
        "speck_count": speck_count,
        "speck_score": round(speck_score, 2),
        "product_delta_mean": round(product_delta_mean, 3),
        "product_changed_pct": round(product_changed_pct, 4),
        "product_lift_mean": round(product_lift_mean, 3),
        "product_detail_loss_pct": round(product_detail_loss_pct, 2),
        "product_detail_changed_pct": round(product_detail_changed_pct, 2),
        "product_spot_count": product_spot_count,
        "product_spot_score": round(product_spot_score, 2),
        "outline_score": round(outline_score, 2),
        "outline_pct": round(outline_pct, 2),
        "outline_pixels": outline_pixels,
        "outline_dark_pixels": outline_dark_pixels,
        "outline_area_pct": outline_area_pct,
        "outline_strength": outline_strength,
        "outline_band_width_px": outline_band_width_px,
        "outline_band_grad": round(outline_band_grad, 2),
        "outline_band_sat": round(outline_band_sat, 1),
        "outline_quadrants": int(outline_quadrants),
        "outline_kind": (
            "none"
            if outline_score <= 0.0
            else (
                "halo"
                if outline_quadrants >= 3
                and (outline_band_grad >= 12.0 or outline_band_sat >= 45.0)
                else "shadow_edge"
            )
        ),
        "prop_count": prop_count,
        "prop_area_pct": round(prop_area_pct, 3),
        "prop_score": round(prop_score, 2),
        "props": props[:5],
        "attached_prop_count": attached_prop_count,
        "attached_prop_area_pct": round(attached_prop_area_pct, 3),
        "attached_props": attached_props[:5],
        "hanger_pixels": hanger_pixels,
        "hanger_loss_pct": round(hanger_loss_pct, 2),
        "hanger_retained_pct": round(hanger_retained_pct, 2),
        "hanger_state": hanger_state,
        "hanger_band_pct": hanger_band_pct,
        "erased_attached_count": erased_attached_count,
        "erased_attached_pct": round(erased_attached_pct, 3),
        "erased_attached_score": round(erased_attached_score, 2),
        "erased_attached": erased_attached[:5],
        "erased_border_count": erased_border_count,
        "erased_border_pct": round(erased_border_pct, 3),
        "erased_border": erased_border[:5],
        "edge_shadow_delta": edge_shadow_delta,
        "edge_shadow_band_px": edge_shadow_band_px,
        "inner_rim_roughness": inner_rim_roughness,
        "bg_noise_sigma": round(mad_sigma, 2),
        "bg_residual_p90": round(residual_p90, 2),
        "bg_eval_fraction": round(float(eval_bg.mean()), 4),
    }


def _stage_mode(
    stage_mod,
    image: np.ndarray,
    mode: str,
    glass: bool = False,
    item_meta: dict | None = None,
) -> dict:
    if mode == "wash_heal":
        return stage_mod.wash_heal_stage(image, glass=glass, item_meta=item_meta)
    if mode == "heal":
        return stage_mod.heal_stage(image, glass=glass)
    if mode == "wash":
        return stage_mod.wash_stage(image, glass=glass, item_meta=item_meta)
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
            result = _stage_mode(
                stage, image, mode, glass=glass, item_meta=job.get("item_meta")
            )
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
    params = result.get("params") or {}
    result_metrics = result.get("metrics") or {}
    shadow_mode = str(
        result_metrics.get("wash_shadow_mode") or params.get("wash_shadow_mode") or ""
    )
    synth_map = None
    if shadow_mode == "synthetic":
        getter = getattr(stage, "last_synthetic_shadow", None)
        if callable(getter):
            synth_map = getter()
    metrics = _analyze(
        image,
        cleaned,
        mask,
        shadow_mode=shadow_mode,
        synthetic_shadow_map=synth_map,
    )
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
        "operator_label": job.get("operator_label", ""),
        "operator_note": job.get("operator_note", ""),
        "glass": glass,
        "closeup_guard": closeup_guard,
        "hanger_present": bool(job.get("hanger_present")),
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
                            "operator_label": row.get("operator_label") or "",
                            "operator_note": row.get("operator_note") or "",
                            "hanger_present": (row.get("hanger_present") or "").strip().lower() in ("yes", "true", "1"),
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
                "operator_label": meta.get("operator_label", ""),
                "operator_note": meta.get("operator_note", ""),
                "hanger_present": bool(meta.get("hanger_present")),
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
    closeup_records = [r for r in records if r.get("closeup_guard")]
    pn = max(1, len(paper_records))

    def _percentile(values: list[float], q: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
        return ordered[idx]

    timings = [float(r.get("elapsed_s") or 0.0) for r in records]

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
                "paper_mark_score_total": round(sum(float(r.get("mark_score") or 0.0) for r in papers), 2),
                "paper_shadow_score_total": round(sum(float(r.get("shadow_score") or 0.0) for r in papers), 2),
                "erased_attached_cases": sum(1 for r in recs if float(r.get("erased_attached_pct") or 0.0) > 0.04),
                "paper_outline_score_total": round(sum(float(r.get("outline_score") or 0.0) for r in papers), 2),
                "paper_prop_score_total": round(sum(float(r.get("prop_score") or 0.0) for r in papers), 2),
                "paper_prop_cases": sum(1 for r in papers if int(r.get("prop_count") or 0) > 0),
                "paper_product_delta_mean": round(sum(r["product_delta_mean"] for r in papers) / n, 3),
                "paper_product_detail_loss_mean": round(sum(float(r.get("product_detail_loss_pct") or 0.0) for r in papers) / n, 2),
                "hanger_loss_max": round(max((float(r.get("hanger_loss_pct") or 0.0) for r in recs), default=0.0), 2),
                "fallback_cases": sum(1 for r in recs if r.get("fallback")),
                "elapsed_s": round(sum(float(r.get("elapsed_s") or 0.0) for r in recs), 1),
            }
        return out

    def _phantom(rec: dict) -> bool:
        changed = float(rec.get("changed_pct_gt8") or 0.0)
        if changed >= 0.15:
            return False
        return bool(
            float(rec.get("birthmark_score") or 0.0) > 0.5
            or float(rec.get("outline_score") or 0.0) >= 5.0
            or float(rec.get("prop_score") or 0.0) >= 10.0
        )

    summary = {
        "dataset": args.dataset,
        "mode": "expected" if args.expected_modes else args.mode,
        "model": model_name,
        "max_dim": args.max_dim,
        "count": len(records),
        "elapsed_s": round(time.time() - started, 1),
        "timing_p50_s": round(_percentile(timings, 0.50), 2),
        "timing_p95_s": round(_percentile(timings, 0.95), 2),
        "timing_mean_s": round(sum(timings) / n, 2),
        "closeup_cases": sum(1 for r in records if r.get("closeup_guard")),
        "paper_cases": len(paper_records),
        "paper_birthmark_cases": sum(1 for r in paper_records if r["birthmark_count"] > 0),
        "paper_birthmark_score_total": round(sum(r["birthmark_score"] for r in paper_records), 2),
        "paper_birthmark_score_mean": round(sum(r["birthmark_score"] for r in paper_records) / pn, 2),
        "paper_blob_score_total": round(sum(r["blob_score"] for r in paper_records), 2),
        "paper_speck_score_total": round(sum(r["speck_score"] for r in paper_records), 2),
        "paper_outline_score_total": round(sum(float(r.get("outline_score") or 0.0) for r in paper_records), 2),
        "paper_outline_score_mean": round(sum(float(r.get("outline_score") or 0.0) for r in paper_records) / pn, 2),
        "paper_prop_cases": sum(1 for r in paper_records if int(r.get("prop_count") or 0) > 0),
        "paper_prop_score_total": round(sum(float(r.get("prop_score") or 0.0) for r in paper_records), 2),
        "paper_product_delta_mean": round(sum(r["product_delta_mean"] for r in paper_records) / pn, 3),
        "paper_product_detail_loss_mean": round(sum(float(r.get("product_detail_loss_pct") or 0.0) for r in paper_records) / pn, 2),
        "closeup_product_delta_mean": round(sum(r["product_delta_mean"] for r in closeup_records) / max(1, len(closeup_records)), 3),
        "closeup_product_lift_mean": round(sum(float(r.get("product_lift_mean") or 0.0) for r in closeup_records) / max(1, len(closeup_records)), 3),
        "closeup_product_spot_score_total": round(sum(float(r.get("product_spot_score") or 0.0) for r in closeup_records), 2),
        "hanger_loss_cases": sum(1 for r in records if float(r.get("hanger_loss_pct") or 0.0) >= 5.0),
        "hanger_partial_cases": sum(1 for r in records if r.get("hanger_state") == "partial"),
        "hanger_kept_cases": sum(1 for r in records if r.get("hanger_state") == "kept"),
        "hanger_removed_cases": sum(1 for r in records if r.get("hanger_state") == "removed"),
        "paper_mark_score_total": round(sum(float(r.get("mark_score") or 0.0) for r in paper_records), 2),
        "paper_mark_cases": sum(1 for r in paper_records if int(r.get("mark_count") or 0) > 0),
        "paper_shadow_score_total": round(sum(float(r.get("shadow_score") or 0.0) for r in paper_records), 2),
        "paper_shadow_cases": sum(1 for r in paper_records if int(r.get("shadow_count") or 0) > 0),
        "erased_attached_cases": sum(1 for r in records if float(r.get("erased_attached_pct") or 0.0) > 0.04),
        "erased_attached_pct_mean": round(sum(float(r.get("erased_attached_pct") or 0.0) for r in records) / n, 3),
        "erased_attached_score_total": round(sum(float(r.get("erased_attached_score") or 0.0) for r in records), 2),
        "phantom_metric_cases": sum(1 for r in records if _phantom(r)),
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
        "product_detail_loss_mean": round(sum(float(r.get("product_detail_loss_pct") or 0.0) for r in records) / n, 2),
        "product_spot_score_total": round(sum(float(r.get("product_spot_score") or 0.0) for r in records), 2),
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
