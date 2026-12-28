"""Product-mask repair rules validated on the 2026-12-25/26 Lightroom-mask labels.

Rules (all deterministic, no model training):
- whole-frame override: obvious removal of a close-up product (non-backdrop
  removal share > 0.65), or a light full-frame product filling the frame
  (base keeps a central chunk, the removed remainder is textured fabric rather
  than a smooth backdrop, and not a hole/transparent item).
- removed-blob recovery: recover large non-backdrop blobs on studio-white shots,
  but skip dark low-saturation shadows.
- birefnet-lite patch recovery on eval-flagged cases: only when the base mask is
  not a tiny thin structure (hanger wires scatter into thousands of fragments).
- rail removal: drop a dark, thin, full-width horizontal bar (rail) bridging
  opposite frame borders.
- perforation fill: when a solid dark product's mask punches >= 10 small dark
  enclosed holes (vent/grille/speaker perforations), fill them so the cutout
  keeps the product's real appearance instead of showing background dots.

Trial-2 additions (2026-12-27):
- bright consensus patch: add large bright low-sat missed components where both
  isnet and u2net agree (fixes the light plate notch on new_0094).
- paper-corner trim in the light full-frame branch: subtract a bright smooth
  corner component (old background left in a whole-frame mask).
- background remnant release: subtract a smooth neutral mid-dark region inside
  the mask that sits across a very weak boundary (shadowed gap between limbs);
  very dark product regions (black fabric) are left untouched.
- white blotch fill: add enclosed bright low-sat removed regions back into the
  mask (product white areas removed by the segmenter and Lightroom alike).

A rejected hypothesis: subtracting dark low-sat blobs that birefnet-lite
excludes removed real product on many cases (only helped 2 of 9 cases it fired on)
and was dropped.
"""
from __future__ import annotations

import cv2
import numpy as np

from deleted_product_flag import _removed_opened, product_binary

WHOLE_DEL_THRESHOLD = 0.65
FULLFRAME_BC_MIN = 0.30
FULLFRAME_BC_MAX = 0.78
FULLFRAME_RING_TEX = 12.0
FULLFRAME_REM_TEX = 9.5
FULLFRAME_REM_T4 = 0.75
HOLE_POLICY_MIN_COUNT = 20

BLOB_WHITE_MIN = 0.05
BLOB_MIN_FRAME = 0.05
BLOB_SHADOW_GRAY = 90
BLOB_SHADOW_SAT = 30

FLAG_DEL_SCORE = 0.5
FLAG_BLOB_MAX = 0.05
FLAG_FN_RATE = 0.004
FLAG_FN_LIGHT = 0.0015
FLAG_FN_LARGEST = 0.00025
BFL_PATCH_MIN_BASE_COV = 0.10
BFL_PATCH_RADIUS = 2

RAIL_TMIN = 12
RAIL_TMAX = 45
RAIL_MIN_LEN = 60
RAIL_DARK = 45

PERF_MIN_AREA_FRAC = 0.00005
PERF_MAX_AREA_FRAC = 0.001
PERF_GRAY = 110
PERF_SAT = 70
PERF_MIN_HOLES = 10
# after perforation mode triggers, also fill small non-backdrop holes/notches
# (glare triangles, border-touching notches) up to this size; the main outer
# backdrop component is never filled.
PERF_FILL_MAX_FRAC = 0.006

BRIGHT_CONSENSUS_GRAY = 180
BRIGHT_CONSENSUS_SAT = 30
BRIGHT_CONSENSUS_MIN_FRAC = 0.002
BRIGHT_CONSENSUS_MAX_FRAC = 0.010
BRIGHT_CONSENSUS_RADIUS = 2

PAPER_CORNER_GRAY = 195
PAPER_CORNER_SAT = 25
PAPER_CORNER_TEX = 8.0
PAPER_CORNER_MIN_FRAC = 0.002
PAPER_CORNER_MAX_FRAC = 0.015

REMNANT_TEX = 16.0
REMNANT_CHROMA = 24.0
REMNANT_GRAD = 10.0
REMNANT_MIN_FRAC = 0.002
REMNANT_MAX_FRAC = 0.08
REMNANT_DARK_L = 35.0
REMNANT_MIN_GRAY = 70
REMNANT_MAX_GRAY = 200

WB_GRAY = 195
WB_SAT = 25
WB_MIN_FRAC = 0.0018
WB_ENCLOSURE = 0.67


def _rgb(rgb) -> np.ndarray:
    a = np.asarray(rgb)
    if a.dtype != np.uint8:
        a = np.clip(a, 0, 255).astype(np.uint8)
    return a


def _gray_sat(rgb) -> tuple[np.ndarray, np.ndarray]:
    rgb = _rgb(rgb)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1]


def white_fraction(rgb) -> float:
    gray, sat = _gray_sat(rgb)
    return float(((gray > 160) & (sat < 45)).mean())


def _texture(gray: np.ndarray) -> np.ndarray:
    g = gray.astype(np.float32)
    lap = np.abs(cv2.Laplacian(g, cv2.CV_32F, ksize=3))
    return cv2.GaussianBlur(lap, (0, 0), 2.0)


def hole_count(mask: np.ndarray) -> int:
    pred = np.asarray(mask, dtype=bool)
    H, W = pred.shape
    frame = H * W
    inv = (~pred).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(inv, 4)
    count = 0
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if x == 0 or y == 0 or x + w >= W or y + h >= H:
            continue
        if a < max(16, int(0.00005 * frame)):
            continue
        count += 1
    return count


def full_frame_details(rgb, base: np.ndarray) -> dict:
    rgb = _rgb(rgb)
    gray, sat = _gray_sat(rgb)
    tex = _texture(gray)
    H, W = gray.shape
    b = max(1, int(0.04 * min(H, W)))
    ring = np.zeros_like(base, dtype=bool)
    ring[:b, :] = True
    ring[-b:, :] = True
    ring[:, :b] = True
    ring[:, -b:] = True
    rem = ~base
    ring_tex = float(tex[ring].mean())
    if rem.any():
        rem_tex = float(tex[rem].mean())
        rem_t4 = float((tex[rem] > 4).mean())
    else:
        rem_tex = rem_t4 = 0.0
    return {
        "base_cov": float(base.mean()),
        "ring_tex": round(ring_tex, 2),
        "rem_tex": round(rem_tex, 2),
        "rem_t4": round(rem_t4, 3),
        "holes": hole_count(base),
    }


def is_full_frame_light(rgb, base: np.ndarray) -> bool:
    d = full_frame_details(rgb, base)
    if d["holes"] >= HOLE_POLICY_MIN_COUNT:
        return False
    return bool(
        FULLFRAME_BC_MIN <= d["base_cov"] <= FULLFRAME_BC_MAX
        and d["ring_tex"] > FULLFRAME_RING_TEX
        and d["rem_tex"] > FULLFRAME_REM_TEX
        and d["rem_t4"] > FULLFRAME_REM_T4
    )


def should_whole_frame(rgb, alpha, base: np.ndarray | None = None) -> tuple[bool, dict]:
    if base is None:
        base = product_binary(alpha)
    removed = _removed_opened(rgb, alpha)
    del_score = float(removed.mean())
    info = {"del_score": round(del_score, 4), "light_fullframe": False}
    if del_score > WHOLE_DEL_THRESHOLD:
        return True, info
    if is_full_frame_light(rgb, base):
        info["light_fullframe"] = True
        info.update(full_frame_details(rgb, base))
        return True, info
    return False, info


def recover_removed_blobs(rgb, alpha, base: np.ndarray) -> tuple[np.ndarray, int]:
    rgb = _rgb(rgb)
    gray, sat = _gray_sat(rgb)
    if white_fraction(rgb) <= BLOB_WHITE_MIN:
        return base, 0
    removed = _removed_opened(rgb, alpha)
    if not removed.any():
        return base, 0
    n, lab, st, _ = cv2.connectedComponentsWithStats(removed, 8)
    out = base.copy()
    added = 0
    for i in range(1, n):
        if st[i, cv2.CC_STAT_AREA] / removed.size < BLOB_MIN_FRAME:
            continue
        comp = lab == i
        g = float(np.median(gray[comp]))
        s = float(np.median(sat[comp]))
        if g < BLOB_SHADOW_GRAY and s < BLOB_SHADOW_SAT:
            continue  # dark low-sat shadow/background blob, not product
        out |= comp
        added += 1
    return out, added


def _near(mask: np.ndarray, r: int) -> np.ndarray:
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    return cv2.dilate(mask.astype(np.uint8), k) > 0


def patch_from_bfl(pred: np.ndarray, bfl: np.ndarray | None, r: int = BFL_PATCH_RADIUS) -> tuple[np.ndarray, int]:
    if bfl is None:
        return pred, 0
    diff = bfl & ~pred
    if not diff.any():
        return pred, 0
    near = _near(pred, r)
    n, lab, st, _ = cv2.connectedComponentsWithStats(diff.astype(np.uint8), 8)
    out = pred.copy()
    added = 0
    for i in range(1, n):
        comp = lab == i
        if (comp & near).any():
            out |= comp
            added += 1
    return out, added


def remove_rail(rgb, mask: np.ndarray, tmin: int = RAIL_TMIN, tmax: int = RAIL_TMAX,
                min_len: int = RAIL_MIN_LEN, dark: int = RAIL_DARK) -> tuple[np.ndarray, int]:
    rgb = _rgb(rgb)
    gray, _sat = _gray_sat(rgb)
    m = mask.astype(np.uint8)
    H, W = mask.shape
    keep = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((tmin, 1), np.uint8))
    vlong = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((tmax + 1, 1), np.uint8))
    band = keep & (1 - vlong)
    hopen = cv2.morphologyEx(band, cv2.MORPH_OPEN, np.ones((1, min_len), np.uint8))
    rail = hopen > 0
    n, lab, st, _ = cv2.connectedComponentsWithStats(rail.astype(np.uint8), 8)
    left = right = None
    border_comps = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < 300:
            continue
        if x <= 1:
            border_comps.append(i)
            if left is None or a > left[1]:
                left = (i, a, y)
        if x + w >= W - 1:
            border_comps.append(i)
            if right is None or a > right[1]:
                right = (i, a, y)
    if left is None or right is None:
        return mask, 0
    if abs(left[2] - right[2]) > 30:
        return mask, 0
    sel = np.zeros_like(mask, dtype=bool)
    for i in border_comps:
        sel |= lab == i
    if float(np.median(gray[sel])) > dark:
        return mask, 0
    y0 = int(min(left[2], right[2]) - 15)
    y1 = int(max(left[2], right[2]) + 60)
    vlong2 = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((90, 1), np.uint8))
    band2 = keep & (1 - vlong2)
    h2 = cv2.morphologyEx(band2, cv2.MORPH_OPEN, np.ones((1, 40), np.uint8))
    n2, lab2, st2, _ = cv2.connectedComponentsWithStats(h2, 8)
    for i in range(1, n2):
        x, y, w, h, a = st2[i]
        if a < 150:
            continue
        cy = y + h / 2.0
        if y0 <= cy <= y1:
            comp = lab2 == i
            if float(np.median(gray[comp])) < dark:
                sel |= comp
    if not sel.any():
        return mask, 0
    return mask & ~sel, 1


def fill_dark_perforations(rgb, mask: np.ndarray) -> tuple[np.ndarray, int]:
    """Fill many small dark enclosed holes (vents/grille) in a dark product.

    Only fires when at least PERF_MIN_HOLES qualifying holes exist, so lace,
    cable bundles and mesh with a few dark gaps are untouched.
    """
    pred = np.asarray(mask, dtype=bool)
    H, W = pred.shape
    frame = H * W
    gray, sat = _gray_sat(rgb)
    inv = (~pred).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(inv, 4)
    min_a = max(16, int(PERF_MIN_AREA_FRAC * frame))
    max_a = int(PERF_MAX_AREA_FRAC * frame)
    cands = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if x == 0 or y == 0 or x + w >= W or y + h >= H:
            continue
        if a < min_a or a > max_a:
            continue
        comp = lab == i
        if float(np.median(gray[comp])) < PERF_GRAY and float(np.median(sat[comp])) < PERF_SAT:
            cands.append(i)
    if len(cands) < PERF_MIN_HOLES:
        return pred, 0
    # perforation mode: also fill every other small background component
    # (glare vents, border-touching notches) except the main outer backdrop.
    n2, lab2, st2, _ = cv2.connectedComponentsWithStats(inv, 8)
    big = 0
    if n2 > 1:
        areas = [(int(st2[i, cv2.CC_STAT_AREA]), i) for i in range(1, n2)]
        big = max(areas)[1]
    max_fill = int(PERF_FILL_MAX_FRAC * frame)
    out = pred.copy()
    filled = 0
    for i in range(1, n2):
        if i == big:
            continue
        a = int(st2[i, cv2.CC_STAT_AREA])
        if a > max_fill:
            continue
        out |= lab2 == i
        filled += 1
    return out, filled


def _hist_tex(gray: np.ndarray) -> np.ndarray:
    return cv2.GaussianBlur(np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3)), (0, 0), 2.0)


def patch_bright_consensus(rgb, pred: np.ndarray, isnet: np.ndarray | None,
                           u2net: np.ndarray | None) -> tuple[np.ndarray, int, int]:
    """Add large bright low-sat components where isnet and u2net agree."""
    if isnet is None or u2net is None:
        return pred, 0, 0
    pred = np.asarray(pred, dtype=bool)
    inter = np.asarray(isnet, dtype=bool) & np.asarray(u2net, dtype=bool) & ~pred
    if not inter.any():
        return pred, 0, 0
    frame = pred.size
    near = _near(pred, BRIGHT_CONSENSUS_RADIUS)
    gray, sat = _gray_sat(rgb)
    n, lab, st, _ = cv2.connectedComponentsWithStats(inter.astype(np.uint8), 8)
    out = pred.copy()
    comps = 0
    added = 0
    for i in range(1, n):
        a = int(st[i, cv2.CC_STAT_AREA])
        if a < BRIGHT_CONSENSUS_MIN_FRAC * frame or a > BRIGHT_CONSENSUS_MAX_FRAC * frame:
            continue
        comp = lab == i
        if not (comp & near).any():
            continue
        if float(np.median(gray[comp])) >= BRIGHT_CONSENSUS_GRAY and float(np.median(sat[comp])) <= BRIGHT_CONSENSUS_SAT:
            out |= comp
            comps += 1
            added += a
    return out, comps, added


def trim_paper_corners(rgb, mask: np.ndarray) -> tuple[np.ndarray, int, int]:
    """Subtract a bright smooth paper corner from a whole-frame light mask."""
    mask = np.asarray(mask, dtype=bool)
    H, W = mask.shape
    frame = H * W
    gray, sat = _gray_sat(rgb)
    gray = gray.astype(np.float32)
    sat = sat.astype(np.float32)
    tex = _hist_tex(gray)
    paper = ((gray > PAPER_CORNER_GRAY) & (sat < PAPER_CORNER_SAT) & (tex < PAPER_CORNER_TEX)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(paper, 8)
    out = mask.copy()
    comps = 0
    removed = 0
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if a < PAPER_CORNER_MIN_FRAC * frame or a > PAPER_CORNER_MAX_FRAC * frame:
            continue
        tx = x <= 1 or x + w >= W - 1
        ty = y <= 1 or y + h >= H - 1
        if not (tx and ty):
            continue
        out &= ~(lab == i)
        comps += 1
        removed += int(a)
    return out, comps, removed


def release_background_remnants(rgb, mask: np.ndarray) -> tuple[np.ndarray, int, int]:
    """Subtract smooth mid-dark neutral shadow regions inside the mask that sit
    across a very weak boundary to the backdrop (e.g. shadowed gap between limbs)."""
    mask = np.asarray(mask, dtype=bool)
    H, W = mask.shape
    frame = H * W
    m8 = mask.astype(np.uint8)
    bg = cv2.erode((1 - m8).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    if int(bg.sum()) < 200 or float(mask.mean()) > 0.985:
        return mask, 0, 0
    rgb = _rgb(rgb)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    tex = cv2.GaussianBlur(np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3)), (0, 0), 3.0)
    bglab = np.median(lab[bg], axis=0)
    cdist = np.sqrt((lab[..., 1] - bglab[1]) ** 2 + (lab[..., 2] - bglab[2]) ** 2)
    L = lab[..., 0]
    bgL = float(bglab[0])
    smooth = tex < REMNANT_TEX
    neut = smooth & (cdist < REMNANT_CHROMA) & (L > 35)
    if float(neut[mask].mean()) > 0.5:
        return mask, 0, 0
    cand = mask & neut & (L < bgL - REMNANT_DARK_L)
    if not cand.any():
        return mask, 0, 0
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    gm = np.sqrt(gx * gx + gy * gy)
    near_bg = cv2.dilate((~mask).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    n, lc, st, _ = cv2.connectedComponentsWithStats(cand.astype(np.uint8), 8)
    drop = np.zeros_like(mask, dtype=bool)
    comps = 0
    removed = 0
    for i in range(1, n):
        a = int(st[i, cv2.CC_STAT_AREA])
        if a < REMNANT_MIN_FRAC * frame or a > REMNANT_MAX_FRAC * frame:
            continue
        comp = lc == i
        adj = comp & near_bg
        if not adj.any() or float(np.median(gm[adj])) > REMNANT_GRAD:
            continue
        g = float(np.median(gray[comp]))
        if g < REMNANT_MIN_GRAY or g > REMNANT_MAX_GRAY:
            continue
        drop |= comp
        comps += 1
        removed += a
    if not drop.any():
        return mask, 0, 0
    return mask & ~drop, comps, removed


def fill_white_blotches(rgb, mask: np.ndarray) -> tuple[np.ndarray, int, int]:
    """Add enclosed bright low-sat removed components back into the mask."""
    mask = np.asarray(mask, dtype=bool)
    H, W = mask.shape
    frame = H * W
    rgb = _rgb(rgb)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sat = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1]
    rem = (~mask) & (gray > WB_GRAY) & (sat < WB_SAT)
    if not rem.any():
        return mask, 0, 0
    pp = np.pad(mask.astype(np.uint8), 3, mode="constant", constant_values=1)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    n, lab, st, _ = cv2.connectedComponentsWithStats(rem.astype(np.uint8), 8)
    out = mask.copy()
    comps = 0
    added = 0
    for i in range(1, n):
        a = int(st[i, cv2.CC_STAT_AREA])
        if a < max(60, WB_MIN_FRAC * frame) or a > 0.05 * frame:
            continue
        comp = (lab == i).astype(np.uint8)
        cp = np.pad(comp, 3, mode="constant", constant_values=0)
        ring = (cv2.dilate(cp, k) > 0) & (cp == 0)
        enc = float(pp[ring].mean()) if ring.any() else 0.0
        if enc >= WB_ENCLOSURE:
            out |= lab == i
            comps += 1
            added += a
    return out, comps, added


def is_flagged(rgb, alpha, base: np.ndarray, target_fn=None) -> bool:
    """Same eval-flag gate as the trial candidate: when is the base mask suspicious?"""
    rgb = _rgb(rgb)
    removed = _removed_opened(rgb, alpha)
    del_score = float(removed.mean())
    n, lab, st, _ = cv2.connectedComponentsWithStats(removed, 8)
    blob_max = max([st[i, cv2.CC_STAT_AREA] / removed.size for i in range(1, n)]) if n > 1 else 0.0
    if del_score > FLAG_DEL_SCORE or blob_max > FLAG_BLOB_MAX:
        return True
    if target_fn is None:
        return False
    sc = target_fn(base)
    return bool(sc["fn_rate"] > 0.05 or sc["fp_rate"] > 0.05 or sc["iou"] < 0.9)


def repair_mask(rgb, alpha, bfl: np.ndarray | None = None, *, base: np.ndarray | None = None,
                score_fn=None, labeler=None, flags: dict | None = None,
                isnet: np.ndarray | None = None,
                u2net: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """Apply the full repair pipeline; returns (binary mask, info)."""
    rgb = _rgb(rgb)
    if base is None:
        base = product_binary(alpha)
    info = {"rules": []}
    whole, winfo = should_whole_frame(rgb, alpha, base)
    info.update(winfo)
    if whole:
        light = bool(winfo.get("light_fullframe"))
        info["rules"].append("whole_frame_light" if light else "whole_frame_del")
        full = np.ones_like(base, dtype=bool)
        if light:
            full, n_trim, removed = trim_paper_corners(rgb, full)
            if n_trim:
                info["paper_corner_trimmed"] = removed
                info["rules"].append("paper_corner_trim")
        return full, info
    pred = base.copy()
    pred, n_blob = recover_removed_blobs(rgb, alpha, pred)
    if n_blob:
        info["blob_recovered"] = n_blob
        info["rules"].append("removed_blob")
    if flags is None:
        flags = {"flagged": is_flagged(rgb, alpha, base, score_fn)}
    info["flagged"] = bool(flags.get("flagged"))
    if flags.get("flagged") and bfl is not None and float(base.mean()) >= BFL_PATCH_MIN_BASE_COV:
        pred, n_patch = patch_from_bfl(pred, bfl)
        if n_patch:
            info["bfl_patch_comps"] = n_patch
            info["rules"].append("bfl_patch")
    if float(base.mean()) >= BFL_PATCH_MIN_BASE_COV:
        pred, n_bc, px_bc = patch_bright_consensus(rgb, pred, isnet, u2net)
        if n_bc:
            info["bright_consensus_added"] = px_bc
            info["rules"].append("bright_consensus_patch")
    if flags.get("flagged"):
        pred, n_rem, px_rem = release_background_remnants(rgb, pred)
        if n_rem:
            info["remnant_released"] = px_rem
            info["rules"].append("remnant_released")
    pred, n_rail = remove_rail(rgb, pred)
    if n_rail:
        info["rail_removed"] = 1
        info["rules"].append("rail_removed")
    pred, n_perf = fill_dark_perforations(rgb, pred)
    if n_perf:
        info["perforations_filled"] = n_perf
        info["rules"].append("perforations_filled")
    if flags.get("flagged"):
        pred, n_wb, px_wb = fill_white_blotches(rgb, pred)
        if n_wb:
            info["white_blotches_filled"] = px_wb
            info["rules"].append("white_blotches_filled")
    return pred, info
