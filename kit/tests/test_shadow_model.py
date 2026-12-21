import sys
from pathlib import Path

import numpy as np

SERVER = Path(__file__).resolve().parents[1] / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import shadow_model  # noqa: E402


def test_features_shape_and_finite():
    img = np.full((48, 64, 3), 225, np.uint8)
    img[16:32, 24:40] = 40
    feats = shadow_model.compute_features(img)
    assert feats.shape == (48, 64, shadow_model.FEATURE_CHANNELS)
    assert np.isfinite(feats).all()


def test_refine_mask_peels_boundary_shadow_only():
    img = np.full((64, 64, 3), 230, np.uint8)
    mask = np.zeros((64, 64), np.uint8)
    mask[12:52, 12:52] = 255
    prob = np.zeros((64, 64), np.float32)
    prob[12:52, 34:52] = 0.95  # shadowed strip touching the right silhouette
    prob[28:36, 24:32] = 0.99  # dark island fully inside product (no boundary)
    out, info = shadow_model.refine_mask_with_shadow_model(
        img, mask, prob_map=prob, threshold=0.5, max_peel_frac=1.0
    )
    assert info["peeled_pixels"] > 0
    assert (out[12:52, 34:52] == 0).all()
    assert (out[28:36, 24:32] == 255).all()
    assert (out[12:52, 12:16] == 255).all()


def test_refine_mask_caps_peel_fraction():
    img = np.full((64, 64, 3), 230, np.uint8)
    mask = np.zeros((64, 64), np.uint8)
    mask[12:52, 12:52] = 255
    prob = np.zeros((64, 64), np.float32)
    prob[12:52, 30:52] = 1.0
    out, info = shadow_model.refine_mask_with_shadow_model(
        img, mask, prob_map=prob, threshold=0.5, max_peel_frac=0.05
    )
    total = int((mask > 0).sum())
    assert info["peeled_pixels"] <= int(0.05 * total)
    assert (out > 0).sum() >= total - int(0.05 * total)


def test_refine_mask_band_limits_peel_depth():
    img = np.full((128, 128, 3), 230, np.uint8)
    mask = np.zeros((128, 128), np.uint8)
    mask[16:112, 16:112] = 255
    prob = np.zeros((128, 128), np.float32)
    prob[16:112, 48:112] = 1.0
    out, info = shadow_model.refine_mask_with_shadow_model(
        img, mask, prob_map=prob, threshold=0.5, max_peel_frac=1.0, band_pct=8.0
    )
    assert info["band_px"] == 10
    assert info["peeled_pixels"] > 0
    # pixels deeper than 10px inside the silhouette are preserved
    assert (out[60, 40] == 255).all()
    assert (out[60, 105] == 0).all()


def test_estimate_paper_ignores_dark_product():
    img = np.full((80, 80, 3), 235, np.uint8)
    img[20:60, 20:60] = 30
    import cv2

    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    sat = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32)
    paper_l, _a, _b = shadow_model.estimate_paper(lab, sat)
    assert paper_l > 180
