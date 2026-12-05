"""Wash backdrop/product guard checks. Run: python bgremover/tests/test_wash_guard.py

The guard exists because the wash replaces everything outside the u2net mask
with paper. When the model misses part of the product (a tag resting on a
garment, a low-contrast pale object), that product used to be erased. These
tests simulate the miss by overriding the mask and assert:

* a textured garment region outside the mask is kept with the guard on;
* a thin dark blemish line is still washed away (cleaning is preserved);
* the guard is model-independent (no rembg call is made here).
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


def _scene() -> tuple[np.ndarray, np.ndarray, tuple[slice, slice]]:
    height = width = 600
    rng = np.random.default_rng(3)
    yy, xx = np.mgrid[0:height, 0:width]
    paper = 232.0 - 6.0 * (xx / width) + 3.0 * (yy / height)
    image = np.dstack([paper, paper, paper]).astype(np.float32)
    image += rng.normal(0, 1.5, image.shape).astype(np.float32)

    # Textured, light-blue garment that the segmenter will "miss".
    garment = np.zeros((height, width), bool)
    garment[150:520, 150:450] = True
    fabric = (
        12.0 * np.sin(xx / 4.0)
        + 10.0 * np.cos(yy / 5.0)
        + 6.0 * np.sin((xx + yy) / 3.0)
    )
    target = (196.0, 214.0, 238.0)
    for channel in range(3):
        image[garment, channel] += (target[channel] - 232.0) + fabric[garment]

    # A tag is the only part the model finds.
    tag = np.zeros((height, width), np.uint8)
    tag[260:310, 270:330] = 255
    image[260:310, 270:330] = (60, 62, 65)

    # Thin dark blemish (a hair/crease) on the paper, away from the garment.
    image[80:83, 60:420] = (150, 150, 150)
    image = np.clip(image, 0, 255).astype(np.uint8)

    region = (slice(400, 500), slice(180, 420))
    return image, tag, region


def main() -> int:
    image, mask, region = _scene()
    original_mask = stage._rembg_mask
    stage._rembg_mask = lambda img, threshold=127: mask.copy()  # type: ignore[assignment]

    blemish = (slice(80, 83), slice(60, 420))
    try:
        stage.WASH_GUARD = False
        off = stage.wash_stage(image.copy(), glass=False)
        stage.WASH_GUARD = True
        on = stage.wash_stage(image.copy(), glass=False)
    finally:
        stage._rembg_mask = original_mask  # type: ignore[assignment]
        stage.WASH_GUARD = True

    region_delta_off = float(
        np.abs(off["cleaned"][region].astype(np.int16) - image[region].astype(np.int16)).mean()
    )
    region_delta_on = float(
        np.abs(on["cleaned"][region].astype(np.int16) - image[region].astype(np.int16)).mean()
    )
    rescued = int(on["metrics"]["wash_guard_rescued_pixels"])

    assert rescued > 10_000, f"garment should be rescued, got {rescued} px"
    assert off["metrics"]["wash_guard_rescued_pixels"] == 0
    assert region_delta_on < region_delta_off * 0.4, (
        f"guard should preserve the garment: on={region_delta_on:.1f} "
        f"off={region_delta_off:.1f}"
    )

    blemish_delta = float(
        np.abs(
            on["cleaned"][blemish].astype(np.int16) - image[blemish].astype(np.int16)
        ).mean()
    )
    assert blemish_delta > 20.0, (
        f"thin blemish should still be washed, delta={blemish_delta:.1f}"
    )

    print(
        "WASH_GUARD_OK "
        f"rescued={rescued} garment_delta off={region_delta_off:.1f} "
        f"on={region_delta_on:.1f} blemish_delta={blemish_delta:.1f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
