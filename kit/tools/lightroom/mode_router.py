"""Background-matcher vs cutout routing eval (2026-12-27).

The pipeline can output a transparent-style product mask (cutout) or let the
background remover rebuild a clean paper field matched to the shot (background
matcher). For transparent/glass items, white or low-contrast fabrics, and items
with many little gaps/holes to the background, a cutout is fragile: any mask
error leaves old-background artifacts or white blotches, while a matched paper
field looks natural. This module scores each image + product mask and recommends
one of:

- ``whole_frame``: the product fills the frame (coverage >= 0.85); there is no
  backdrop to match or remove, keep the frame.
- ``bg_match``: route to the background matcher (opaque, clean matched paper).
- ``cutout``: normal product mask / transparent cutout.

Signals (all image + mask, no metadata):
- contrast between the product core and the backdrop (CIELAB distance, share of
  product pixels that look like the backdrop, edge gradient along the contour),
- white/light product share (bright low-saturation core pixels),
- enclosed hole count/area and narrow-gap area from a morphological closing,
- coverage and boundary weakness.

Calibrated against the 123 Lightroom pairs + founder labels (2026-12-26) and the
18 Lightroom ``no_mask`` items (where the AI mask could not be produced).
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

# score thresholds (0..100 composite)
BG_MATCH_THRESHOLD = 45.0
WHOLE_FRAME_COVERAGE = 0.85

# feature thresholds used for evidence reasons
LOW_CONTRAST_LAB = 25.0
SHOWTHROUGH_FRAC = 0.55
NEUTRAL_TRANSLUCENT_SAT = 15.0
NEUTRAL_TRANSLUCENT_LUM = 130.0
NEUTRAL_TRANSLUCENT_EDGE = 60.0
WHITE_PRODUCT_FRAC = 0.40
WHITE_PRODUCT_LUM = 195.0
LIGHT_NEUTRAL_LUM = 160.0
LIGHT_NEUTRAL_SAT = 35.0
LIGHT_NEUTRAL_LAB = 35.0
MANY_GAPS_RATIO = 0.09
MANY_HOLES_COUNT = 40
# Mask-trust guards (from the founder's 2026-12-27 bg-match review):
# - holes/gaps only justify bg_match on a light/transparent product; on a dark
#   high-contrast product they are perforations (grille/vents), a mask issue.
LACE_MIN_P_LUM = 130.0
# - if the region outside the mask still holds product-like dark/chromatic
#   textured content, the mask misses product: bg_match would paint paper over it.
BG_LEAK_MAX = 0.45
# - a light product whose mask covers < 20% with > 10% gap area is fragmented.
FRAG_COV_MAX = 0.20
FRAG_GAP_MIN = 0.10
FRAG_BRIGHT_MIN = 0.30


def _disk(r: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def _as_mask(mask) -> np.ndarray:
    a = np.asarray(mask)
    if a.dtype == bool:
        return a
    if a.ndim == 3:
        a = a[..., 0]
    if a.dtype.kind == "f":
        if a.size and float(np.nanmax(a)) > 1.5:
            a = a / 255.0
        return a >= 0.5
    return a >= 128


def router_features(rgb: np.ndarray, mask) -> dict:
    """Compute the routing features for one RGB image and product mask."""
    rgb = np.asarray(rgb)
    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    mask = _as_mask(mask)
    H, W = mask.shape
    frame = H * W
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    sat = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1].astype(np.float32)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    m8 = mask.astype(np.uint8)
    cov = float(mask.mean())

    # enclosed holes (background islands inside the mask)
    inv = (1 - m8).astype(np.uint8)
    n, _lab, st, _ = cv2.connectedComponentsWithStats(inv, 4)
    hole_area = 0
    hole_cnt = 0
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if x == 0 or y == 0 or x + w >= W or y + h >= H:
            continue
        if a < 16:
            continue
        hole_area += int(a)
        hole_cnt += 1

    # narrow gaps / concavities: background inside a morphological closing
    close = cv2.morphologyEx(m8, cv2.MORPH_CLOSE, _disk(8))
    gap_area = int(((close > 0) & ~mask).sum())

    # product core vs backdrop
    core = cv2.erode(m8, _disk(5)) > 0
    bg = cv2.erode((1 - m8).astype(np.uint8), _disk(5)) > 0
    if core.sum() < 50:
        core = mask.copy()
    if bg.sum() < 50:
        bg = ~mask
    no_backdrop = bool(cov >= WHOLE_FRAME_COVERAGE or bg.sum() < 50)
    if core.sum() < 20:
        core = mask
    if bg.sum() < 10:
        bg = ~mask
    if core.any() and bg.any() and not no_backdrop:
        b_mean = lab[bg].mean(axis=0)
        p_mean = lab[core].mean(axis=0)
        lab_delta = float(np.linalg.norm(p_mean - b_mean))
        lum_delta = float(abs(float(gray[core].mean()) - float(gray[bg].mean())))
        diff = np.abs(lab[core] - b_mean[None, :]).sum(axis=1)
        bg_similar = float((diff < 30).mean())
        p_lum = float(gray[core].mean())
        p_sat = float(sat[core].mean())
        b_lum = float(gray[bg].mean())
        b_sat = float(sat[bg].mean())
        bright_low_sat = float(((gray[core] > 195) & (sat[core] < 30)).mean())
    else:
        lab_delta = None
        lum_delta = None
        bg_similar = 0.0
        core = mask if mask.any() else core
        p_lum = float(gray[core].mean()) if core.any() else 0.0
        p_sat = float(sat[core].mean()) if core.any() else 0.0
        b_lum = float(gray[bg].mean()) if bg.any() else 0.0
        b_sat = float(sat[bg].mean()) if bg.any() else 0.0
        bright_low_sat = float(((gray[core] > 195) & (sat[core] < 30)).mean()) if core.any() else 0.0

    # backdrop leakage: product-like content left outside the mask
    bg_leak = 0.0
    if not no_backdrop and int(bg.sum()) >= 200:
        sat_u8 = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1]
        tex = cv2.GaussianBlur(np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3)), (0, 0), 2.0)
        paper = bg & (gray > 200) & (sat_u8 < 45)
        if int(paper.sum()) < 50:
            paper = bg & (gray > 170) & (sat_u8 < 60)
        pl = float(np.median(gray[paper])) if paper.any() else float(np.median(gray[bg]))
        leak = bg & ((gray < pl - 70) | (sat_u8 > 60)) & (tex > 6)
        bg_leak = float(leak.sum() / max(1, int(bg.sum())))

    # contour edge strength
    er = cv2.erode(m8, np.ones((3, 3), np.uint8)) > 0
    boundary = mask & ~er
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    gmag = np.sqrt(gx * gx + gy * gy)
    bsample = cv2.dilate(boundary.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    edge_g = gmag[bsample] if bsample.any() else np.zeros(1, dtype=np.float32)
    edge_med = float(np.median(edge_g))
    weak_edge = float((edge_g < 18).mean())

    # border ring backdrop fraction (close-up cue)
    b = max(1, int(0.04 * min(H, W)))
    ring = np.zeros_like(mask, dtype=bool)
    ring[:b, :] = True
    ring[-b:, :] = True
    ring[:, :b] = True
    ring[:, -b:] = True
    border_paper = float(((gray[ring] > 180) & (sat[ring] < 45)).mean())

    return {
        "coverage": round(cov, 4),
        "no_backdrop": no_backdrop,
        "n_holes": hole_cnt,
        "hole_area_frac": round(hole_area / frame, 5),
        "hole_ratio": round((hole_area / frame) / max(1e-6, cov), 4),
        "gap_ratio": round((gap_area / frame) / max(1e-6, cov), 4),
        "lab_delta": round(lab_delta, 1) if lab_delta is not None else None,
        "lum_delta": round(lum_delta, 1) if lum_delta is not None else None,
        "p_lum": round(p_lum, 1),
        "p_sat": round(p_sat, 1),
        "b_lum": round(b_lum, 1),
        "b_sat": round(b_sat, 1),
        "bg_similar": round(bg_similar, 3),
        "bright_low_sat": round(bright_low_sat, 3),
        "bg_leak": round(bg_leak, 3),
        "edge_med": round(edge_med, 1),
        "weak_edge": round(weak_edge, 3),
        "border_paper": round(border_paper, 3),
    }


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def route_from_features(f: dict) -> dict:
    """Turn features into a routing recommendation and reasons."""
    if f.get("no_backdrop") or f["coverage"] >= WHOLE_FRAME_COVERAGE:
        return {
            "recommended": "whole_frame",
            "bg_match_score": 0.0,
            "reasons": ["whole_frame"],
            "guards": [],
            "component_scores": {"transparency": 0.0, "light_product": 0.0, "gaps_holes": 0.0},
        }
    lab = f.get("lab_delta")
    low_contrast = _clip01((LOW_CONTRAST_LAB - lab) / 18.0) if lab is not None else 0.0
    showthrough = _clip01((f["bg_similar"] - SHOWTHROUGH_FRAC) / 0.25)
    neutral_translucent = bool(
        f["p_sat"] < NEUTRAL_TRANSLUCENT_SAT
        and f["p_lum"] > NEUTRAL_TRANSLUCENT_LUM
        and f["edge_med"] < NEUTRAL_TRANSLUCENT_EDGE
    )
    transparency = max(low_contrast, showthrough, 1.0 if neutral_translucent else 0.0)
    light_product = _clip01((f["bright_low_sat"] - WHITE_PRODUCT_FRAC) / 0.30)
    white_neutral = bool(
        f["p_lum"] > WHITE_PRODUCT_LUM and f["p_sat"] < LIGHT_NEUTRAL_SAT
        and (lab is None or lab < 60)
    )
    light_neutral = bool(
        f["p_lum"] > LIGHT_NEUTRAL_LUM and f["p_sat"] < LIGHT_NEUTRAL_SAT
        and (lab is None or lab < LIGHT_NEUTRAL_LAB)
        and f["edge_med"] < NEUTRAL_TRANSLUCENT_EDGE
    )
    if white_neutral or light_neutral:
        light_product = max(light_product, 0.9 if light_neutral else 1.0)
    gaps_raw = max(
        _clip01((f["gap_ratio"] - MANY_GAPS_RATIO) / 0.08),
        _clip01((f["n_holes"] - MANY_HOLES_COUNT) / 80.0),
    )
    # holes/gaps only justify the paper matcher on a light/transparent product;
    # on a dark high-contrast product they are perforations, a mask issue.
    light_or_clear = f["p_lum"] > LACE_MIN_P_LUM or light_product >= 0.5 or transparency >= 0.5
    gaps = gaps_raw if light_or_clear else gaps_raw * 0.3
    score = 100.0 * _clip01(max(transparency * 0.9, light_product * 0.85, gaps * 0.9))
    reasons = []
    if lab is not None and lab < LOW_CONTRAST_LAB:
        reasons.append("low_contrast")
    if f["bg_similar"] > SHOWTHROUGH_FRAC:
        reasons.append("showthrough")
    if neutral_translucent:
        reasons.append("neutral_translucent")
    if white_neutral or light_neutral or f["bright_low_sat"] > WHITE_PRODUCT_FRAC:
        reasons.append("white_product")
    if f["gap_ratio"] > MANY_GAPS_RATIO:
        reasons.append("many_gaps")
    if f["n_holes"] >= MANY_HOLES_COUNT:
        reasons.append("many_holes")
    recommended = "bg_match" if score >= BG_MATCH_THRESHOLD else "cutout"
    guards = []
    if f.get("bg_leak", 0.0) > BG_LEAK_MAX:
        guards.append("mask_misses_product")
    if (f["coverage"] < FRAG_COV_MAX and f["gap_ratio"] > FRAG_GAP_MIN
            and f["bright_low_sat"] > FRAG_BRIGHT_MIN):
        guards.append("fragmented_white_product")
    if guards:
        recommended = "cutout"
        reasons = guards + reasons
    if recommended == "bg_match" and not reasons:
        reasons.append("combined_evidence")
    return {
        "recommended": recommended,
        "bg_match_score": round(score, 1),
        "reasons": reasons,
        "guards": guards,
        "component_scores": {
            "transparency": round(transparency, 3),
            "light_product": round(light_product, 3),
            "gaps_holes": round(gaps, 3),
        },
    }


def assess(rgb: np.ndarray, mask) -> dict:
    """Features + routing recommendation for one image and product mask."""
    f = router_features(rgb, mask)
    r = route_from_features(f)
    out = dict(f)
    out.update(r)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Background-matcher vs cutout routing eval")
    ap.add_argument("images", help="directory with <id>.jpg originals")
    ap.add_argument("masks", help="directory with <id>.npy or <id>.png product mask")
    ap.add_argument("out", help="output CSV path")
    args = ap.parse_args(argv)
    images, masks, out = Path(args.images), Path(args.masks), Path(args.out)
    rows = []
    for mp in sorted(masks.iterdir()):
        if mp.suffix.lower() not in (".npy", ".png"):
            continue
        iid = mp.stem
        rgb = np.asarray(Image.open(images / f"{iid}.jpg").convert("RGB"))
        mask = np.load(str(mp)) if mp.suffix.lower() == ".npy" else np.asarray(Image.open(mp).convert("L"))
        rec = assess(rgb, mask)
        rec["id"] = iid
        rows.append(rec)
    fields = ["id", "recommended", "bg_match_score", "reasons", "guards", "coverage", "no_backdrop",
              "n_holes", "hole_area_frac", "hole_ratio", "gap_ratio", "lab_delta", "lum_delta",
              "p_lum", "p_sat", "bg_similar", "bright_low_sat", "bg_leak", "edge_med", "weak_edge", "border_paper"]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for r in rows:
            row = {k: r.get(k) for k in fields}
            row["reasons"] = ";".join(r.get("reasons", []))
            row["guards"] = ";".join(r.get("guards", []))
            w.writerow(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
