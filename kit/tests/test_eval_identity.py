"""Regression test for the vacuous identity pass (audit item C3)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import cv2
import numpy as np

REPO = Path(__file__).resolve().parents[2]
EVAL = REPO / "bgremover" / "tools" / "eval_batch.py"

spec = importlib.util.spec_from_file_location("pp_eval_batch", EVAL)
eval_batch = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(eval_batch)


def _scene() -> tuple[np.ndarray, np.ndarray]:
    original = np.full((80, 80, 3), 40, np.uint8)
    mask = np.zeros((80, 80), np.uint8)
    cv2.rectangle(original, (20, 20), (60, 60), (30, 90, 200), -1)
    mask[20:60, 20:60] = 255
    return original, mask


def _write_item(directory: Path, alpha_fill: int) -> None:
    original, mask = _scene()
    cv2.imwrite(str(directory / "original.bmp"), original)
    rgba = np.zeros((80, 80, 4), np.uint8)
    rgba[:, :, :3] = original
    rgba[:, :, 3] = alpha_fill
    cv2.imwrite(str(directory / "cutout.png"), rgba)
    cv2.imwrite(str(directory / "product.png"), mask)


def test_identity_fails_when_no_opaque_pixels(tmp_path):
    item = tmp_path / "item-empty"
    item.mkdir()
    _write_item(item, alpha_fill=0)
    result = eval_batch.eval_item(item)
    assert result["id_pixels"] == 0
    assert result["identity_pass"] is False


def test_identity_passes_for_faithful_cutout(tmp_path):
    item = tmp_path / "item-good"
    item.mkdir()
    _write_item(item, alpha_fill=255)
    result = eval_batch.eval_item(item)
    assert result["id_pixels"] > 0
    assert result["id_max"] == 0
    assert result["identity_pass"] is True
