from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "kit" / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "kit" / "server"))

import stage


def test_compose_synthetic_shadow_two_layer(monkeypatch):
    monkeypatch.setattr(stage, "SYNTH_SHADOW", True)
    monkeypatch.setattr(stage, "SYNTH_CONTACT_STRENGTH", 0.42)
    monkeypatch.setattr(stage, "SYNTH_CAST_STRENGTH", 0.28)
    h = w = 300
    field = np.full((h, w, 3), 240.0, np.float32)
    mask = np.zeros((h, w), np.uint8)
    mask[80:190, 90:210] = 255
    out, info = stage._compose_synthetic_shadow(field, mask)
    assert info["contact_max"] > 0.05
    assert info["cast_max"] > 0.05
    assert info["max_drop"] > 0.1
    assert np.array_equal(out[90:180, 100:200], field[90:180, 100:200])
    assert np.array_equal(out[:60, :], field[:60, :])
    assert float(out[195:230, 100:200].mean()) < float(field[195:230, 100:200].mean()) - 1.0
    last = stage.last_synthetic_shadow()
    assert last is not None and last.shape == (h, w)


def test_extend_guard_blocks_textured_shadow_below_product(monkeypatch):
    monkeypatch.setattr(stage, "WASH_MASK_EXTEND", True)
    monkeypatch.setattr(stage, "WASH_EXTEND_SHADOW_GUARD", True)
    h = w = 200
    rng = np.random.default_rng(7)
    field = np.full((h, w, 3), 235.0, np.float32)
    img = np.full((h, w, 3), 240, np.uint8)
    img[40:100, 70:130] = (40, 80, 200)
    mask = np.zeros((h, w), np.uint8)
    mask[40:100, 70:130] = 255
    shadow_val = 170 + rng.integers(-8, 9, size=(30, 50))
    img[100:130, 75:125] = np.repeat(shadow_val[:, :, None], 3, axis=2).astype(np.uint8)

    out_guard, info = stage._extend_product_mask_lowcontrast(img, mask, field, None)
    assert info["shadow_guard_blocked_pixels"] > 0
    assert not (out_guard[104:128, 78:122] > 0).any()

    monkeypatch.setattr(stage, "WASH_EXTEND_SHADOW_GUARD", False)
    out_free, _ = stage._extend_product_mask_lowcontrast(img, mask, field, None)
    assert int((out_guard > 0).sum()) < int((out_free > 0).sum())


def test_margin_trim_prunes_shadow_keeps_colour_and_bright(monkeypatch):
    monkeypatch.setattr(stage, "SHADOW_MARGIN_TRIM", True)
    h = w = 200
    field = np.full((h, w, 3), 235.0, np.float32)
    img = np.full((h, w, 3), 235, np.uint8)
    mask = np.zeros((h, w), np.uint8)
    mask[60:140, 60:140] = 255
    keep = cv2.dilate(mask, stage._ellipse(6))
    # neutral dark contact shadow in the bottom margin band
    img[140:146, 70:130] = 165
    # coloured product fringe on the left margin band
    img[90:110, 54:60] = (30, 80, 190)
    # bright neutral product fringe on the top margin band
    img[54:60, 80:120] = 232
    out, info = stage._prune_shadow_margin(img, keep, mask, field, None)
    assert info["pruned_pixels"] > 0
    assert not (out[140:146, 70:130] > 0).any()
    assert (out[90:110, 54:60] > 0).all()
    assert (out[54:60, 80:120] > 0).all()
    assert (out[mask > 0] > 0).all()


def test_shadow_matte_peels_shadow_extension(monkeypatch):
    monkeypatch.setattr(stage, "SHADOW_MATTE", True)
    h = w = 240
    field = np.full((h, w, 3), 235.0, np.float32)
    img = np.full((h, w, 3), 235, np.uint8)
    base = np.zeros((h, w), np.uint8)
    base[70:140, 50:190] = 255
    img[70:140, 50:190] = (40, 90, 200)
    mask = base.copy()
    # neutral smooth shadow added by low-contrast extension, touching backdrop
    mask[140:158, 90:150] = 255
    img[140:158, 90:150] = 168
    # coloured fringe added by extension must survive
    mask[70:140, 190:196] = 255
    img[70:140, 190:196] = (40, 90, 200)
    editable = ((mask > 0) & (base == 0)).astype(np.uint8) * 255
    out, info = stage._shadow_invariant_matte(img, mask, field, None, editable=editable)
    assert info["peeled_pixels"] > 0
    assert not (out[145:153, 100:140] > 0).any()
    assert (out[70:140, 190:196] > 0).all()
    assert (out[base > 0] > 0).all()
