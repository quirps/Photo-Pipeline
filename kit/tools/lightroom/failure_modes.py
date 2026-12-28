"""Failure-mode eval signals for the Lightroom mask work (2026-12-25).

Three founder-agreed modes:
1. Product damage, split into:
   - non-boundary/bulk: whole product removed, a large removed non-backdrop chunk,
     an enclosed product hole, or a coherent region missed away from the mask edge.
   - boundary: a thin/coherent product band missed right along the mask boundary.
2. Leftover shadow fragments: extra included pixels (vs the Lightroom target when
   available) that are dark, low-saturation and form a blob in the original image.
3. Jagged boundary: high-frequency residual of the mask contour after smoothing,
   reported next to the object's original-image high-frequency level.

All signals are review-only and never change the mask. Target-based checks are
skipped when ``target`` is None; the original-image checks still run.
"""
from __future__ import annotations

import cv2
import numpy as np

from deleted_product_flag import (
    REMOVED_BLOB_THRESHOLD,
    REVIEW_THRESHOLD,
    _removed_opened,
    deleted_product_score,
    removed_blob_score,
)

# product damage thresholds (validated on the 2026-12-25 founder labels)
DAMAGE_FAR_RATE = 0.004
# eval v2 (2026-12-27): tuned on the 53 candidate labels with trial-2 masks
DAMAGE_BOUNDARY_RATE = 0.006
DAMAGE_BOUNDARY_LIGHT_RATE = 0.003
DAMAGE_COHERE_FRAME = 0.0005
DAMAGE_HOLE_RATE = 0.004
HOLE_POLICY_MIN_COUNT = 40

# leftover shadow fragment threshold: largest included dark/low-sat extra blob
# (eval v2: skip whole-frame masks, raise blob floor)
SHADOW_EXTRA_GRAY = 150
SHADOW_EXTRA_SAT = 40
SHADOW_BLOB_FRAME = 0.001

# jagged boundary threshold on contour residual RMS (pixels at 900px)
# eval v2: rms4 does not separate candidate from Lightroom (both ~.38); flag on
# larger-scale waviness rms8 instead (rms4 kept as information).
JAGGED_RMS = 0.30
JAGGED_RMS8 = 1.0
JAGGED_SMOOTH_SIGMA = 4.0
# larger-scale waviness (bumps a few px wide) alongside pixel stair-stepping;
# Lightroom targets have ~equal rms4 but clearly lower rms8 on wavy base masks.
WAVINESS_SIGMA = 8.0

# white-blotch product damage: bright, low-saturation background-like pixels
# removed from inside the product silhouette (surrounded/enclosed by product).
WHITE_BLOTCH_GRAY = 195
WHITE_BLOTCH_SAT = 25
WHITE_BLOTCH_MIN_FRAME = 0.0018
WHITE_BLOTCH_ENCLOSURE = 0.67
WHITE_BLOTCH_MIN_TEX = 8.0  # paper corners are smooth; product white areas are textured

# kept background on a whole-frame override: a bright smooth paper corner left
# inside a full-frame mask (e.g. the light-jacket close-up top-right corner).
KEPT_BG_COV = 0.985
KEPT_BG_MIN_FRAME = 0.003
KEPT_BG_GRAY = 200
KEPT_BG_SAT = 20
KEPT_BG_TEX = 5.0

# background remnant / swallowed shadow inside the mask: a smooth, neutral
# region darker than the backdrop, connected to the outside across a very weak
# boundary (e.g. the shadowed gap between two limbs). Product-dominant neutral
# items (white fabric, glass) are skipped because they are a mode-router class.
REMNANT_TEX = 16.0
REMNANT_CHROMA = 24.0
REMNANT_GRAD = 10.0
REMNANT_MIN_FRAME = 0.002
REMNANT_MAX_FRAME = 0.08
REMNANT_NEUT_FRAC_MAX = 0.5
REMNANT_DARK_L = 12.0


def _bool_mask(a) -> np.ndarray:
    a = np.asarray(a)
    if a.dtype == bool:
        return a
    if a.ndim == 3:
        a = a[..., 0]
    if a.dtype.kind == "f":
        if a.size and float(np.nanmax(a)) > 1.5:
            a = a / 255.0
        return a >= 0.5
    return a >= 128


def _periodic_gaussian(v: np.ndarray, sigma: float) -> np.ndarray:
    r = max(1, min(int(round(3 * sigma)), max(1, len(v) - 1)))
    x = np.arange(-r, r + 1, dtype=np.float32)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    k = k / k.sum()
    padded = np.concatenate([v[-r:], v, v[:r]])
    return np.convolve(padded, k, mode="valid")


def contour_residual_rms(pred: np.ndarray, sigma: float) -> float:
    """RMS distance (px) from the largest external contour to its periodic smoother."""
    counts, _ = cv2.findContours(pred.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not counts:
        return 0.0
    c = max(counts, key=cv2.contourArea)
    pts = c[:, 0, :].astype(np.float32)
    if len(pts) < 40:
        return 0.0
    xs = _periodic_gaussian(pts[:, 0], sigma)
    ys = _periodic_gaussian(pts[:, 1], sigma)
    res = np.sqrt((pts[:, 0] - xs) ** 2 + (pts[:, 1] - ys) ** 2)
    return float(np.sqrt(np.mean(res ** 2)))


def jaggedness(rgb: np.ndarray, pred: np.ndarray) -> tuple[float, float]:
    """Return (contour residual RMS px, object high-frequency level)."""
    pred_b = _bool_mask(pred)
    rms = contour_residual_rms(pred_b, JAGGED_SMOOTH_SIGMA)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F))
    inner = cv2.erode(pred_b.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    hf = float(lap[inner].mean()) if inner.any() else 0.0
    return rms, hf


def white_blotch_area(rgb: np.ndarray, pred: np.ndarray) -> float:
    """Largest removed bright low-sat region enclosed by the product (frame share).

    Catches white product areas the mask (and sometimes Lightroom too) removes:
    they show as white blotches in the cutout, so Lightroom-target comparison
    alone cannot see them.
    """
    pred = _bool_mask(pred)
    H, W = pred.shape
    frame = H * W
    gray = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2GRAY)
    sat = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2HSV)[..., 1]
    rem = (~pred) & (gray > WHITE_BLOTCH_GRAY) & (sat < WHITE_BLOTCH_SAT)
    if not rem.any():
        return 0.0
    tex = cv2.GaussianBlur(np.abs(cv2.Laplacian(gray.astype(np.float32), cv2.CV_32F, ksize=3)), (0, 0), 2.0)
    pp = np.pad(pred.astype(np.uint8), 3, mode="constant", constant_values=1)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    n, lab, st, _ = cv2.connectedComponentsWithStats(rem.astype(np.uint8), 8)
    best = 0.0
    for i in range(1, n):
        a = int(st[i, cv2.CC_STAT_AREA])
        if a < max(60, WHITE_BLOTCH_MIN_FRAME * frame) or a > 0.05 * frame:
            continue
        comp = (lab == i).astype(np.uint8)
        cp = np.pad(comp, 3, mode="constant", constant_values=0)
        ring = (cv2.dilate(cp, k) > 0) & (cp == 0)
        enc = float(pp[ring].mean()) if ring.any() else 0.0
        if enc >= WHITE_BLOTCH_ENCLOSURE and float(tex[lab == i].mean()) >= WHITE_BLOTCH_MIN_TEX:
            best = max(best, a / frame)
    return float(best)


def has_kept_background(rgb: np.ndarray, pred: np.ndarray) -> bool:
    """Whole-frame override that still keeps a bright smooth paper corner."""
    pred = _bool_mask(pred)
    if float(pred.mean()) < KEPT_BG_COV:
        return False
    H, W = pred.shape
    frame = H * W
    rgb = np.asarray(rgb)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    sat = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1].astype(np.float32)
    tex = cv2.GaussianBlur(np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3)), (0, 0), 2.0)
    paper = ((gray > KEPT_BG_GRAY) & (sat < KEPT_BG_SAT) & (tex < KEPT_BG_TEX)).astype(np.uint8)
    n, _lab, st, _ = cv2.connectedComponentsWithStats(paper, 8)
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < KEPT_BG_MIN_FRAME * frame:
            continue
        touches_x = x <= 1 or x + w >= W - 1
        touches_y = y <= 1 or y + h >= H - 1
        if not (touches_x and touches_y):
            continue
        comp = _lab == i
        if float(pred[comp].mean()) >= 0.5:   # only background left INSIDE the mask
            return True
    return False


def background_remnant_area(rgb: np.ndarray, pred: np.ndarray) -> float:
    """Largest smooth neutral shadow/background region inside the mask that is
    connected to the backdrop across a weak edge (frame share, 0 if none)."""
    pred = _bool_mask(pred)
    H, W = pred.shape
    frame = H * W
    m8 = pred.astype(np.uint8)
    bg = cv2.erode((1 - m8).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    if int(bg.sum()) < 200 or float(pred.mean()) > KEPT_BG_COV:
        return 0.0
    rgb = np.asarray(rgb)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    tex = cv2.GaussianBlur(np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3)), (0, 0), 3.0)
    bglab = np.median(lab[bg], axis=0)
    cdist = np.sqrt((lab[..., 1] - bglab[1]) ** 2 + (lab[..., 2] - bglab[2]) ** 2)
    L = lab[..., 0]
    bgL = float(bglab[0])
    smooth = tex < REMNANT_TEX
    neut = smooth & (cdist < REMNANT_CHROMA) & (L > 35)
    if float(neut[pred].mean()) > REMNANT_NEUT_FRAC_MAX:
        return 0.0
    cand = pred & neut & (L < bgL - REMNANT_DARK_L)
    if not cand.any():
        return 0.0
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    gm = np.sqrt(gx * gx + gy * gy)
    near_bg = cv2.dilate((~pred).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    n, lc, st, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8), 8)
    best = 0.0
    for i in range(1, n):
        a = int(st[i, cv2.CC_STAT_AREA])
        if a < REMNANT_MIN_FRAME * frame or a > REMNANT_MAX_FRAME * frame:
            continue
        comp = lc == i
        adj = comp & near_bg
        if not adj.any():
            continue
        if float(np.median(gm[adj])) > REMNANT_GRAD:
            continue
        best = max(best, a / frame)
    return float(best)


def evaluate(rgb: np.ndarray, alpha, target=None) -> dict:
    """Evaluate the failure modes for one image/mask pair."""
    rgb = np.asarray(rgb)
    pred = _bool_mask(alpha)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"rgb must be HxWx3, got {rgb.shape}")
    if pred.shape != rgb.shape[:2]:
        raise ValueError(f"mask shape {pred.shape} does not match image {rgb.shape[:2]}")
    H, W = pred.shape
    frame = H * W
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sat = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1]

    # ---- original-only product damage signals ----
    # pass the normalized bool mask (soft/bool/uint8 inputs all work)
    pred_u8 = (pred.astype(np.uint8) * 255)
    removed = _removed_opened(rgb, pred_u8)
    whole_score = float(removed.mean())
    blob_score = removed_blob_score(rgb, pred_u8)
    whole_flag = whole_score > REVIEW_THRESHOLD
    blob_flag = blob_score > REMOVED_BLOB_THRESHOLD

    # ---- enclosed mask holes (possible interior damage or hole policy) ----
    inv = (~pred).astype(np.uint8)
    n_h, lab_h, st_h, _ = cv2.connectedComponentsWithStats(inv, 4)
    holes = np.zeros_like(pred, dtype=bool)
    hole_areas = []
    for i in range(1, n_h):
        x, y, w, h, a = st_h[i]
        if x == 0 or y == 0 or x + w >= W or y + h >= H:
            continue
        if a < max(16, int(0.00005 * frame)):
            continue
        holes |= lab_h == i
        hole_areas.append(int(a))
    hole_count = len(hole_areas)
    hole_policy = bool(hole_count >= HOLE_POLICY_MIN_COUNT)

    out = {
        "whole_removed_score": round(whole_score, 4),
        "removed_blob_score": round(blob_score, 4),
        "hole_count": hole_count,
        "hole_policy": hole_policy,
        "missed_far_rate": None,
        "missed_boundary_rate": None,
        "missed_hole_rate": None,
        "leftover_shadow_score": None,
        "white_blotch_area": 0.0,
        "kept_background": False,
        "background_remnant_area": 0.0,
        "jagged_rms": None,
        "jagged_rms8": None,
        "object_hf": None,
        "flags": {},
    }
    nonboundary = bool(whole_flag or blob_flag)
    reasons = []
    if whole_flag:
        reasons.append("whole_product_removed")
    if blob_flag:
        reasons.append("large_removed_blob")

    if target is not None:
        target_b = _bool_mask(target)
        if target_b.shape != pred.shape:
            raise ValueError(f"target shape {target_b.shape} does not match mask {pred.shape}")
        tsum = max(1, int(target_b.sum()))
        fn = (~pred) & target_b
        # boundary band outside the mask (8px)
        k17 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (17, 17))
        band = (cv2.dilate(pred.astype(np.uint8), k17) > 0) & ~pred
        fn_hole = fn & holes
        fn_ext = fn & ~holes
        fn_band = fn_ext & band
        fn_far = fn_ext & ~band
        hole_rate = float(fn_hole.sum()) / tsum
        band_rate = float(fn_band.sum()) / tsum
        far_rate = float(fn_far.sum()) / tsum
        # largest coherent boundary miss component (frame share)
        n_b, _, st_b, _ = cv2.connectedComponentsWithStats(fn_band.astype(np.uint8), 8)
        band_largest = float(st_b[1:, cv2.CC_STAT_AREA].max()) / frame if n_b > 1 else 0.0
        n_f, _, st_f, _ = cv2.connectedComponentsWithStats(fn_far.astype(np.uint8), 8)
        far_largest = float(st_f[1:, cv2.CC_STAT_AREA].max()) / frame if n_f > 1 else 0.0
        out.update({
            "missed_far_rate": round(far_rate, 4),
            "missed_boundary_rate": round(band_rate, 4),
            "missed_hole_rate": round(hole_rate, 4),
        })
        boundary = bool(
            not hole_policy
            and (
                band_rate > DAMAGE_BOUNDARY_RATE
                or (band_rate > DAMAGE_BOUNDARY_LIGHT_RATE and band_largest > DAMAGE_COHERE_FRAME)
            )
        )
        if boundary:
            reasons.append("boundary_product_missed")
        if not hole_policy and (
            hole_rate > DAMAGE_HOLE_RATE
            or far_rate > DAMAGE_FAR_RATE
            or (far_rate > DAMAGE_BOUNDARY_LIGHT_RATE and far_largest > DAMAGE_COHERE_FRAME)
        ):
            nonboundary = True
            reasons.append("nonboundary_product_missed")
        # leftover shadow fragments: extra dark/low-sat blobs vs target, in original
        extra = pred & ~target_b
        shadowish = extra & (gray < SHADOW_EXTRA_GRAY) & (sat < SHADOW_EXTRA_SAT)
        n_s, _, st_s, _ = cv2.connectedComponentsWithStats(shadowish.astype(np.uint8), 8)
        shadow_largest = float(st_s[1:, cv2.CC_STAT_AREA].max()) / frame if n_s > 1 else 0.0
        shadow_flag = bool(shadow_largest > SHADOW_BLOB_FRAME and float(pred.mean()) < KEPT_BG_COV)
        out["leftover_shadow_score"] = round(shadow_largest, 5)
        if shadow_flag:
            reasons.append("leftover_shadow_fragment")
    else:
        boundary = False
        shadow_flag = False

    wb_area = white_blotch_area(rgb, pred) if not pred.all() else 0.0
    white_blotch = bool(wb_area > 0.0)
    out["white_blotch_area"] = round(wb_area, 5)
    if white_blotch:
        reasons.append("white_product_removed")
    kept_bg = has_kept_background(rgb, pred)
    out["kept_background"] = bool(kept_bg)
    if kept_bg:
        reasons.append("kept_background")
    rem_area = background_remnant_area(rgb, pred)
    remnant = bool(rem_area > 0.0)
    out["background_remnant_area"] = round(rem_area, 5)
    if remnant:
        reasons.append("background_remnant")

    rms, hf = jaggedness(rgb, pred)
    rms8 = contour_residual_rms(pred, WAVINESS_SIGMA)
    jagged_flag = bool(rms8 > JAGGED_RMS8)
    out["jagged_rms"] = round(rms, 3)
    out["jagged_rms8"] = round(rms8, 3)
    out["object_hf"] = round(hf, 2)
    if jagged_flag:
        reasons.append("jagged_boundary")

    out["flags"] = {
        "product_damage_nonboundary": bool(nonboundary),
        "product_damage_boundary": bool(boundary),
        "leftover_shadow_fragment": bool(shadow_flag),
        "white_product_removed": bool(white_blotch),
        "kept_background": bool(kept_bg),
        "background_remnant": bool(remnant),
        "jagged_boundary": bool(jagged_flag),
        "hole_policy": bool(hole_policy),
        "reasons": reasons,
    }
    return out
