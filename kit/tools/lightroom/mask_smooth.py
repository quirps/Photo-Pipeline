"""Object-spatial-frequency-adaptive boundary smoother for product masks.

The Lightroom-mask trials showed that a single global smoothing strength cannot
win: strong smoothing cleans low-detail outlines (a shoe top, a jacket edge) but
erodes genuine fine structure (laces, wires, mesh), while weak smoothing leaves
visible stair-steps. This module measures local object detail from the original
image and applies a spatially varying smoothing strength:

- low object detail  -> strong SDF smoothing + wider antialiased edge
- high object detail -> weak smoothing + crisp edge

Output is a soft 0..1 alpha so composited cutouts have an antialiased edge
instead of binary pixel stairs. The binary mask (alpha >= 0.5) has the same
zero crossing as the smoothed signed-distance field.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

GRID = (0.0, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0)
S_MIN = 1.0
S_MAX = 3.5
DETAIL_LO = 7.0
DETAIL_HI = 22.0
DETAIL_SIGMA = 3.0
FILL_SIGMA = 6.0
MAP_SIGMA = 3.0
FEATHER_MIN = 0.5
FEATHER_MAX = 0.9
INTERIOR_DEPTH = 3.5
THIN_THICKNESS = 4.5
THIN_WINDOW = 15


def _soft_alpha(alpha: np.ndarray) -> np.ndarray:
    a = np.asarray(alpha, dtype=np.float32)
    if a.ndim == 3:
        a = a[..., 0]
    if a.max(initial=0.0) > 1.5:
        a = a / 255.0
    return np.clip(a, 0.0, 1.0)


def sdf_from_binary(pred: np.ndarray) -> np.ndarray:
    p = np.pad(pred.astype(np.uint8), 1, mode="constant", constant_values=0)
    d_in = cv2.distanceTransform(p, cv2.DIST_L2, 5)[1:-1, 1:-1]
    d_out = cv2.distanceTransform((1 - p).astype(np.uint8), cv2.DIST_L2, 5)[1:-1, 1:-1]
    return (d_in - d_out).astype(np.float32)


def detail_energy(rgb: np.ndarray, sigma: float = DETAIL_SIGMA) -> np.ndarray:
    rgb = np.asarray(rgb)
    if rgb.ndim == 3 and rgb.shape[2] == 3:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    else:
        gray = rgb.astype(np.float32)
    lap = np.abs(cv2.Laplacian(gray, cv2.CV_32F, ksize=3))
    return cv2.GaussianBlur(lap, (0, 0), float(sigma))


def object_detail(D: np.ndarray, pred: np.ndarray, sigma: float = FILL_SIGMA,
                  depth: float = INTERIOR_DEPTH, thin_thickness: float = THIN_THICKNESS,
                  thin_window: int = THIN_WINDOW) -> np.ndarray:
    """Interior object detail filled outward from pixels deeper than ``depth``.

    Excludes the mask boundary's own edge contrast (it would otherwise make every
    boundary look detailed). Thin structures (wires, laces, strands) with no
    interior deeper than ``thin_thickness`` are marked as detailed (100.0) so the
    smoother leaves them alone.
    """
    d_in = cv2.distanceTransform(pred.astype(np.uint8), cv2.DIST_L2, 5)
    core = (d_in > float(depth)).astype(np.float32)
    num = cv2.GaussianBlur(D * core, (0, 0), float(sigma))
    den = cv2.GaussianBlur(core, (0, 0), float(sigma))
    Dcore = num / (den + 1e-3)
    # local max thickness of the object within a window
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (thin_window, thin_window))
    thick = cv2.dilate(d_in.astype(np.float32), k)
    detail = np.where(den > 0.04, Dcore, 100.0)
    detail = np.where(thick < float(thin_thickness), 100.0, detail)
    return detail.astype(np.float32)


def sigma_map_from_detail(Dobj: np.ndarray, s_min: float = S_MIN, s_max: float = S_MAX,
                          detail_lo: float = DETAIL_LO, detail_hi: float = DETAIL_HI,
                          map_sigma: float = MAP_SIGMA) -> np.ndarray:
    w = np.clip((detail_hi - Dobj) / max(1e-6, detail_hi - detail_lo), 0.0, 1.0)
    sig = s_min + w * (s_max - s_min)
    if map_sigma > 0:
        sig = cv2.GaussianBlur(sig.astype(np.float32), (0, 0), float(map_sigma))
    return np.clip(sig, 0.0, max(GRID)).astype(np.float32)


def blend_smoothed_sdf(sdf: np.ndarray, sigma_map: np.ndarray,
                       grid: tuple[float, ...] = GRID) -> np.ndarray:
    """Apply a per-pixel Gaussian sigma to an SDF by blending pre-smoothed fields."""
    fields = [cv2.GaussianBlur(sdf, (0, 0), float(s)) if s > 0 else sdf for s in grid]
    field = fields[0].copy()
    for k in range(len(grid) - 1):
        span = max(1e-6, grid[k + 1] - grid[k])
        w = np.clip((sigma_map - grid[k]) / span, 0.0, 1.0)
        field = (1.0 - w) * field + w * fields[k + 1]
    return field


def adaptive_smooth(rgb: np.ndarray, alpha: np.ndarray, *, s_min: float = S_MIN,
                    s_max: float = S_MAX, detail_lo: float = DETAIL_LO,
                    detail_hi: float = DETAIL_HI, detail_sigma: float = DETAIL_SIGMA,
                    fill_sigma: float = FILL_SIGMA, map_sigma: float = MAP_SIGMA,
                    feather_min: float = FEATHER_MIN,
                    feather_max: float = FEATHER_MAX, interior_depth: float = INTERIOR_DEPTH,
                    thin_thickness: float = THIN_THICKNESS,
                    thin_window: int = THIN_WINDOW) -> tuple[np.ndarray, dict]:
    """Return (soft 0..1 alpha, info) for one image/mask pair."""
    rgb = np.asarray(rgb)
    a = _soft_alpha(alpha)
    pred = a >= 0.5
    if pred.all() or not pred.any():
        soft = pred.astype(np.float32)
        return soft, {"sigma_mean_band": 0.0, "detail_mean_band": 0.0,
                      "low_detail_band_frac": 0.0, "changed": False}
    sdf = sdf_from_binary(pred)
    D = detail_energy(rgb, detail_sigma)
    Dobj = object_detail(D, pred, fill_sigma, interior_depth, thin_thickness, thin_window)
    w = np.clip((detail_hi - Dobj) / max(1e-6, detail_hi - detail_lo), 0.0, 1.0)
    sig = sigma_map_from_detail(Dobj, s_min, s_max, detail_lo, detail_hi, map_sigma)
    field = blend_smoothed_sdf(sdf, sig)
    feather = feather_min + w * (feather_max - feather_min)
    feather = cv2.GaussianBlur(feather.astype(np.float32), (0, 0), max(0.0, map_sigma))
    feather = np.maximum(0.4, feather)
    # stable logistic (clip exponent to avoid overflow)
    z = np.clip(field / feather, -60.0, 60.0)
    soft = (1.0 / (1.0 + np.exp(-z))).astype(np.float32)
    # keep deep interior exactly 1 and far exterior exactly 0
    soft = np.where(field > 6.0 * feather, 1.0, soft)
    soft = np.where(field < -6.0 * feather, 0.0, soft).astype(np.float32)
    # do not antialias product cut off by the frame border
    b = 2
    for ys, xs in ((slice(0, b), slice(None)), (slice(-b, None), slice(None)),
                   (slice(None), slice(0, b)), (slice(None), slice(-b, None))):
        soft[ys, xs] = pred[ys, xs].astype(np.float32)
    band = cv2.dilate(pred.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    band &= ~(cv2.erode(pred.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0)
    info = {
        "sigma_mean_band": round(float(sig[band].mean()), 3) if band.any() else 0.0,
        "detail_mean_band": round(float(Dobj[band].mean()), 2) if band.any() else 0.0,
        "low_detail_band_frac": round(float(w[band].mean()), 3) if band.any() else 0.0,
        "changed": bool(np.any((soft >= 0.5) != pred)),
    }
    return soft, info


def binary(soft: np.ndarray) -> np.ndarray:
    return np.asarray(soft) >= 0.5


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Adaptive product-mask boundary smoother")
    ap.add_argument("images", help="directory with <id>.jpg originals")
    ap.add_argument("masks", help="directory with <id>.npy or <id>.png product alpha")
    ap.add_argument("out", help="output directory for <id>.png soft alpha")
    args = ap.parse_args(argv)
    images, masks, out = Path(args.images), Path(args.masks), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for mp in sorted(masks.iterdir()):
        if mp.suffix.lower() not in (".npy", ".png"):
            continue
        iid = mp.stem
        rgb = np.asarray(Image.open(images / f"{iid}.jpg").convert("RGB"))
        alpha = np.load(str(mp)) if mp.suffix.lower() == ".npy" else np.asarray(Image.open(mp).convert("L"))
        soft, _info = adaptive_smooth(rgb, alpha)
        Image.fromarray(np.round(soft * 255.0).astype(np.uint8)).save(out / f"{iid}.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
