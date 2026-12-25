"""Review-only warning for masks that delete product outside the studio backdrop.

Heuristic evaluated by the iteration-3 advisor (2026-12-24): score is the share
of the frame that the product mask removes AND that does not look like the
grey/white studio backdrop (gray <= 100 or HSV saturation >= 50), after a 9x9
morphological opening. Above ``REVIEW_THRESHOLD`` (0.5) almost every non-backdrop
pixel is gone, so a reviewer should look at the case. It never changes a mask.

A second review warning, ``removed_blob_score``, is the largest connected
removed non-backdrop component (share of frame). Flagging a single blob above
0.05 catches obvious product deletion that keeps some product (e.g.
corpus_IMG_0104, which scores 0.21 total but one 21% blob), while spread-out
lace holes stay small. It can fire on a dark/coloured non-studio backdrop
(e.g. a hanger on a wall), so it is a prompt to review, not a gate.

The cutoffs were chosen after looking at all 123 Lightroom pairs, so treat them
as review flags, not gates. Known blind spot: light-grey product that reads as
backdrop (e.g. corpus_NRC25198__0003, which scores 0.04 while losing 43% FN;
that case is already flagged by missed-product FN > 5%).
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

REVIEW_THRESHOLD = 0.5
REMOVED_BLOB_THRESHOLD = 0.05
BACKDROP_MAX_GRAY = 100
BACKDROP_MAX_SAT = 50
OPEN_KERNEL = (9, 9)

Usage = "python deleted_product_flag.py IMAGES_DIR MASKS_DIR OUT.csv"


def product_binary(alpha: np.ndarray) -> np.ndarray:
    """Product mask as bool. Accepts uint8 (>=128) or float alpha (0..1 or 0..255)."""
    a = np.asarray(alpha)
    if a.ndim != 2:
        raise ValueError(f"alpha must be 2-D, got shape {a.shape}")
    if a.dtype.kind == "f":
        if a.size and float(np.nanmax(a)) > 1.5:
            a = a / 255.0
        return a >= 0.5
    return a >= 128


def _removed_opened(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    """Binary (uint8 0/1) map of removed non-backdrop pixels after the 9x9 opening."""
    rgb = np.asarray(rgb)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"rgb must be HxWx3, got shape {rgb.shape}")
    if rgb.dtype != np.uint8:
        rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    product = product_binary(alpha)
    if product.shape != rgb.shape[:2]:
        raise ValueError(
            f"alpha shape {product.shape} does not match image {rgb.shape[:2]}"
        )
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    sat = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)[..., 1]
    backdrop = (gray > BACKDROP_MAX_GRAY) & (sat < BACKDROP_MAX_SAT)
    bad = ((~product) & ~backdrop).astype(np.uint8)
    return cv2.morphologyEx(bad, cv2.MORPH_OPEN, np.ones(OPEN_KERNEL, np.uint8))


def deleted_product_score(rgb: np.ndarray, alpha: np.ndarray) -> float:
    """Share of the frame removed by ``alpha`` that is not backdrop-like.

    ``rgb`` is HxWx3 RGB (PIL order, not OpenCV BGR); ``alpha`` is the product
    alpha map (255 = product). Same shape; returns a value in 0..1.
    """
    return float(_removed_opened(rgb, alpha).mean())


def removed_blob_score(rgb: np.ndarray, alpha: np.ndarray) -> float:
    """Largest connected removed non-backdrop component, as a share of the frame."""
    opened = _removed_opened(rgb, alpha)
    if not opened.any():
        return 0.0
    count, _labels, stats, _ = cv2.connectedComponentsWithStats(opened, 8)
    if count <= 1:
        return 0.0
    largest = int(stats[1:, cv2.CC_STAT_AREA].max())
    return float(largest) / float(opened.size)


def is_flagged(score: float, threshold: float = REVIEW_THRESHOLD) -> bool:
    return bool(float(score) > float(threshold))


def is_blob_flagged(score: float, threshold: float = REMOVED_BLOB_THRESHOLD) -> bool:
    return bool(float(score) > float(threshold))


def score_dir(images_dir: Path, masks_dir: Path) -> list[tuple[str, float]]:
    """Score every .png/.npy mask in ``masks_dir`` against ``images_dir/<stem>.jpg``."""
    images_dir = Path(images_dir)
    masks_dir = Path(masks_dir)
    rows: list[tuple[str, float]] = []
    for mask_path in sorted(masks_dir.iterdir()):
        if mask_path.suffix.lower() not in (".png", ".npy"):
            continue
        if mask_path.suffix.lower() == ".npy":
            alpha = np.load(str(mask_path))
        else:
            alpha = np.array(Image.open(mask_path).convert("L"))
        rgb = np.array(
            Image.open(images_dir / f"{mask_path.stem}.jpg").convert("RGB")
        )
        rows.append((mask_path.stem, deleted_product_score(rgb, alpha)))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("images", help="directory with <id>.jpg originals")
    ap.add_argument("masks", help="directory with <id>.png or <id>.npy product alpha")
    ap.add_argument("out", help="output CSV path (id,score sorted high to low)")
    args = ap.parse_args(argv)
    rows = score_dir(Path(args.images), Path(args.masks))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "score"])
        for iid, score in sorted(rows, key=lambda r: (-r[1], r[0])):
            writer.writerow([iid, round(score, 4)])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
