"""Measure how bright the paper is and how much contrast the product keeps.

This feeds the lightness/brightness eval: the goal is the whitest possible
background that still leaves the product clearly separated from the paper.
Whites and transparent items need a lower target because a bright background
eats their contrast.

Cheap by design: both images are downscaled to ~480px before analysis.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np


def measure(original: np.ndarray | None, cleaned: np.ndarray | None) -> dict[str, Any]:
    if original is None or cleaned is None:
        return {}
    try:
        if original.shape[:2] != cleaned.shape[:2]:
            cleaned = cv2.resize(cleaned, (original.shape[1], original.shape[0]))
        height, width = original.shape[:2]
        if height < 8 or width < 8:
            return {}
        scale = min(1.0, 480.0 / float(max(height, width)))
        if scale < 1.0:
            size = (max(8, int(width * scale)), max(8, int(height * scale)))
            orig = cv2.resize(original, size, interpolation=cv2.INTER_AREA)
            clean = cv2.resize(cleaned, size, interpolation=cv2.INTER_AREA)
        else:
            orig, clean = original, cleaned

        lab_o = cv2.cvtColor(orig, cv2.COLOR_BGR2LAB)
        lab_c = cv2.cvtColor(clean, cv2.COLOR_BGR2LAB)
        l_orig = lab_o[:, :, 0].astype(np.float32)  # OpenCV 8-bit L is 0-255
        l_clean = lab_c[:, :, 0].astype(np.float32)
        sat = cv2.cvtColor(orig, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32)

        h, w = l_orig.shape
        border = np.zeros((h, w), dtype=bool)
        band = max(2, int(round(min(h, w) * 0.06)))
        border[:band, :] = True
        border[-band:, :] = True
        border[:, :band] = True
        border[:, -band:] = True

        if border.any():
            paper_before = float(np.median(l_orig[border]))
            paper_after = float(np.median(l_clean[border]))
        else:
            paper_before = float(np.percentile(l_orig, 75.0))
            paper_after = float(np.percentile(l_clean, 75.0))

        inner = ~border
        product = inner & ((sat > 35) | (l_orig < paper_before - 15.0))
        if inner.any() and float(product.mean()) < 0.01:
            threshold = float(np.percentile(l_orig[inner], 35.0))
            product = inner & (l_orig < threshold)
        product_pixels = int(product.sum())
        if product_pixels < 16:
            return {
                "background_l": round(paper_after, 2),
                "paper_before_l": round(paper_before, 2),
                "product_l": None,
                "product_contrast": None,
                "highlight_clip_fraction": None,
                "product_pixels": product_pixels,
            }

        product_before = float(np.median(l_orig[product]))
        product_after = float(np.median(l_clean[product]))
        contrast = abs(paper_after - product_after)
        highlight_clip = float((l_clean[product] >= 252).mean())
        return {
            "background_l": round(paper_after, 2),
            "paper_before_l": round(paper_before, 2),
            "product_l": round(product_after, 2),
            "product_before_l": round(product_before, 2),
            "product_contrast": round(contrast, 2),
            "highlight_clip_fraction": round(highlight_clip, 4),
            "product_pixels": product_pixels,
        }
    except Exception:  # noqa: BLE001 - measurement must never break staging
        return {}
