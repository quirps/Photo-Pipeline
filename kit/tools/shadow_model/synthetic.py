"""Synthetic product-shadow rendering for training the shadow matte CNN.

Labels are exact: shadow pixels are produced by a known neutral multiplicative
darkening of a clean paper plate (observed = plate * (1 - alpha)), restricted to
pixels outside the product silhouette. This matches the physical model in the
research report (I = F*alpha_product + (1-alpha_product)*B*k).
"""
from __future__ import annotations

import cv2
import numpy as np


def _ellipse(size: int) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def estimate_silhouette(plate_bgr: np.ndarray) -> np.ndarray:
    """Product silhouette from a clean staged plate (non-paper pixels)."""
    h, w = plate_bgr.shape[:2]
    lab = cv2.cvtColor(plate_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    hsv = cv2.cvtColor(plate_bgr, cv2.COLOR_BGR2HSV)
    S = hsv[:, :, 1].astype(np.float32)
    L = lab[:, :, 0]
    a = lab[:, :, 1] - 128.0
    b = lab[:, :, 2] - 128.0
    bw = max(8, int(min(h, w) * 0.04))
    border = np.zeros((h, w), bool)
    border[:bw, :] = True
    border[-bw:, :] = True
    border[:, :bw] = True
    border[:, -bw:] = True
    bl = L[border]
    bs = S[border]
    sel = bs < 50
    if float(sel.mean()) < 0.5:
        sel = np.ones_like(bl, bool)
    paper_l = float(np.percentile(bl[sel], 85)) if sel.any() else float(np.median(L))
    base_sel = sel & (bl >= float(np.percentile(bl[sel], 50))) if sel.any() else np.ones_like(bl, bool)
    if base_sel.any():
        paper_a = float(np.median(a[border][base_sel]))
        paper_b = float(np.median(b[border][base_sel]))
    else:
        paper_a = float(np.median(a[border]))
        paper_b = float(np.median(b[border]))
    dev_l = np.abs(L - paper_l)
    dev_c = np.maximum(np.abs(a - paper_a), np.abs(b - paper_b))
    nonpaper = (dev_l > 16.0) | (dev_c > 10.0) | (S > 42.0)
    nonpaper = cv2.morphologyEx(
        nonpaper.astype(np.uint8) * 255, cv2.MORPH_CLOSE, _ellipse(9)
    )
    nonpaper = cv2.morphologyEx(nonpaper, cv2.MORPH_OPEN, _ellipse(3))
    # fill enclosed holes
    inv = cv2.bitwise_not(nonpaper)
    num, labels, _stats, _cent = cv2.connectedComponentsWithStats(inv, connectivity=4)
    border_labels = set(
        np.unique(np.concatenate([labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]))
    )
    for c in range(1, num):
        if c not in border_labels:
            nonpaper[labels == c] = 255
    # keep substantial components
    num, labels, stats, _cent = cv2.connectedComponentsWithStats(
        (nonpaper > 0).astype(np.uint8), connectivity=8
    )
    out = np.zeros((h, w), np.uint8)
    min_area = 0.003 * h * w
    for c in range(1, num):
        if stats[c, cv2.CC_STAT_AREA] >= min_area:
            out[labels == c] = 255
    return out


def render_shadow(
    rng: np.random.Generator,
    plate_bgr: np.ndarray,
    product_mask: np.ndarray,
    strength: float | None = None,
) -> tuple[np.ndarray, np.ndarray, dict]:
    """Render a plausible contact+cast shadow on the paper around the product.

    Returns (observed_bgr, shadow_label[float32 0..1], info).
    """
    h, w = plate_bgr.shape[:2]
    short = float(min(h, w))
    m = (product_mask > 0).astype(np.uint8)
    dist_out = cv2.distanceTransform(1 - m, cv2.DIST_L2, 3)
    outside = dist_out > 0
    # contact shadow hugging the silhouette
    contact_w = float(rng.uniform(0.004, 0.032)) * short
    contact = (outside & (dist_out <= contact_w)).astype(np.float32)
    sigma_c = max(1.0, float(rng.uniform(0.003, 0.018)) * short)
    contact_f = cv2.GaussianBlur(contact, (0, 0), sigma_c)
    # cast shadow: shift the silhouette along a mostly-downward light direction
    ang = float(rng.normal(np.pi / 2.0, 0.85))
    dist = float(rng.uniform(0.005, 0.075)) * short
    dx = int(round(np.cos(ang) * dist))
    dy = int(round(np.sin(ang) * dist))
    shift = np.float32([[1, 0, dx], [0, 1, dy]])
    shifted = cv2.warpAffine(
        m * 255, shift, (w, h), flags=cv2.INTER_NEAREST, borderValue=0
    )
    cast = ((shifted > 0) & (m == 0)).astype(np.float32)
    sigma_s = max(1.0, float(rng.uniform(0.004, 0.028)) * short)
    cast_f = cv2.GaussianBlur(cast, (0, 0), sigma_s)
    # soft ambient-occlusion ring
    tau = max(2.0, float(rng.uniform(0.004, 0.018)) * short)
    ao = (np.exp(-dist_out / tau) * outside).astype(np.float32)
    k_min = float(rng.uniform(0.22, 0.72)) if strength is None else float(strength)
    dark = 1.0 - k_min
    a_contact = contact_f * float(rng.uniform(0.65, 1.0))
    a_cast = cast_f * float(rng.uniform(0.35, 0.85))
    a_ao = ao * float(rng.uniform(0.10, 0.35))
    alpha = np.clip(np.maximum.reduce([a_contact, a_cast, a_ao]), 0.0, 1.0)
    if float(rng.random()) < 0.5:
        noise = cv2.GaussianBlur(
            rng.random((h, w)).astype(np.float32), (0, 0), short * 0.04
        )
        lo, hi = float(noise.min()), float(noise.max())
        noise = (noise - lo) / max(1e-6, hi - lo)
        alpha = alpha * (0.75 + 0.5 * noise)
    alpha = np.clip(alpha, 0.0, 1.0) * dark
    alpha[m > 0] = 0.0
    alpha = np.clip(alpha, 0.0, 0.8)
    k_field = 1.0 - alpha
    observed = np.clip(
        plate_bgr.astype(np.float32) * k_field[:, :, None], 0, 255
    ).astype(np.uint8)
    label = np.clip(alpha / 0.10, 0.0, 1.0).astype(np.float32)
    info = {
        "k_min": round(k_min, 3),
        "contact_w": round(contact_w, 1),
        "dx": dx,
        "dy": dy,
        "shadow_pct": round(float((label > 0.5).mean()) * 100.0, 2),
    }
    return observed, label, info


def render_negative(
    rng: np.random.Generator,
    plate_bgr: np.ndarray,
    product_mask: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, dict]:
    """No-shadow hard negative (slight global exposure jitter, label all zero)."""
    gain = float(rng.uniform(0.92, 1.06))
    observed = np.clip(plate_bgr.astype(np.float32) * gain, 0, 255).astype(np.uint8)
    label = np.zeros(product_mask.shape, np.float32)
    return observed, label, {"gain": round(gain, 3), "shadow_pct": 0.0}
