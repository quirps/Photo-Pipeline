"""Weak background heal checks. Run: python bgremover/tests/test_heal.py

The heal stage keeps the captured paper and repairs only anomalies, unlike the
wash which rebuilds the whole backdrop. These tests supply a fixed product mask
(no rembg call) and assert:

* dust specks and a thin scratch on the paper are cloned away;
* a large soft cast shadow is filled with paper;
* the product and clean paper away from defects are left unchanged;
* a non-paper backdrop is returned untouched (fail safe).
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "kit" / "server"
if not SERVER.is_dir():
    SERVER = ROOT / "server"
sys.path.insert(0, str(SERVER))

import stage  # noqa: E402


def _paper_scene() -> tuple[np.ndarray, np.ndarray]:
    height = width = 600
    rng = np.random.default_rng(7)
    yy, xx = np.mgrid[0:height, 0:width]
    paper = 230.0 - 5.0 * (xx / width) + 3.0 * (yy / height)
    image = np.dstack([paper, paper, paper]).astype(np.float32)
    image += rng.normal(0, 1.2, image.shape).astype(np.float32)

    # Product: a coloured block the model finds cleanly.
    product = np.zeros((height, width), np.uint8)
    product[200:400, 250:350] = 255
    image[200:400, 250:350] = (60, 120, 200)

    # Dust specks on the paper.
    for cx, cy in ((90, 90), (150, 70), (500, 110), (80, 420)):
        image[cy : cy + 6, cx : cx + 6] = (120, 120, 120)

    # A thin faint scratch.
    image[120:122, 60:240] = (150, 150, 150)

    # A soft cast shadow below the product.
    sh = np.zeros((height, width), np.float32)
    cv2.ellipse(sh, (300, 460), (90, 42), 0, 0, 360, 1.0, -1)
    sh = cv2.GaussianBlur(sh, (0, 0), 12.0)
    image -= (sh[:, :, None] * 34.0)

    image = np.clip(image, 0, 255).astype(np.uint8)
    return image, product


def _flat_scene() -> tuple[np.ndarray, np.ndarray]:
    height = width = 400
    rng = np.random.default_rng(11)
    base = np.full((height, width, 3), (110, 120, 125), np.float32)
    image = np.clip(base + rng.normal(0, 2.0, base.shape), 0, 255).astype(np.uint8)
    product = np.zeros((height, width), np.uint8)
    product[150:260, 150:250] = 255
    image[150:260, 150:250] = (30, 90, 180)
    return image, product


def _mean_l(image: np.ndarray, ys: slice, xs: slice) -> float:
    patch = image[ys, xs]
    return float(cv2.cvtColor(patch, cv2.COLOR_BGR2LAB)[:, :, 0].mean())


def main() -> int:
    original_mask = stage._rembg_mask
    try:
        # --- Paper scene: blemishes healed, paper and product kept. ---
        image, product = _paper_scene()
        stage._rembg_mask = lambda img, threshold=127: product.copy()  # type: ignore[assignment]
        result = stage.heal_stage(image.copy(), glass=False)
        healed = result["cleaned"]
        assert result["metrics"]["paper_like"] is True, "paper scene should be healable"

        speck_before = _mean_l(image, slice(88, 98), slice(88, 98))
        speck_after = _mean_l(healed, slice(88, 98), slice(88, 98))
        assert speck_after > 200, f"dust speck not healed: {speck_after:.0f}"

        scratch_before = _mean_l(image, slice(120, 123), slice(60, 240))
        scratch_after = _mean_l(healed, slice(120, 123), slice(60, 240))
        assert scratch_after > 200, f"scratch not healed: {scratch_after:.0f}"

        shadow_before = _mean_l(image, slice(440, 480), slice(220, 380))
        shadow_after = _mean_l(healed, slice(440, 480), slice(220, 380))
        assert shadow_after > shadow_before + 12, (
            f"cast shadow not removed: {shadow_before:.0f} -> {shadow_after:.0f}"
        )

        interior = cv2.erode(product, stage._ellipse(4))
        product_delta = int(
            np.abs(
                healed[interior > 0].astype(np.int16)
                - image[interior > 0].astype(np.int16)
            ).max()
        )
        assert product_delta == 0, f"product changed by {product_delta}"

        clean_before = _mean_l(image, slice(40, 80), slice(400, 560))
        clean_after = _mean_l(healed, slice(40, 80), slice(400, 560))
        assert abs(clean_after - clean_before) <= 2.0, (
            f"clean paper should be preserved: {clean_before:.0f} -> {clean_after:.0f}"
        )

        # --- Non-paper scene: fail safe, no change. ---
        flat, flat_mask = _flat_scene()
        stage._rembg_mask = lambda img, threshold=127: flat_mask.copy()  # type: ignore[assignment]
        flat_result = stage.heal_stage(flat.copy(), glass=False)
        assert flat_result["metrics"]["paper_like"] is False, "flat scene is not paper"
        assert np.array_equal(flat_result["cleaned"], flat), (
            "non-paper backdrop must be returned unchanged"
        )
    finally:
        stage._rembg_mask = original_mask  # type: ignore[assignment]

    print(
        "HEAL_OK "
        f"speck {speck_before:.0f}->{speck_after:.0f} "
        f"scratch {scratch_before:.0f}->{scratch_after:.0f} "
        f"shadow {shadow_before:.0f}->{shadow_after:.0f} "
        f"product_delta={product_delta} "
        f"clean {clean_before:.0f}->{clean_after:.0f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
