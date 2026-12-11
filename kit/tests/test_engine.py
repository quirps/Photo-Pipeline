"""Image engine: masking, defect inpainting, metrics, sharpness, focus."""
from __future__ import annotations

import cv2
import numpy as np

import blur
import cleanup
import focus
from helpers import write_image


def _defect_scene():
    h, w = 320, 400
    rng = np.random.default_rng(5)
    base = np.stack(
        [
            np.linspace(90, 150, w, dtype=np.float32)[None, :].repeat(h, 0),
            np.linspace(100, 140, h, dtype=np.float32)[:, None].repeat(w, 1),
            np.full((h, w), 120, np.float32),
        ],
        axis=2,
    )
    image = np.clip(base + rng.normal(0, 3, (h, w, 3)), 0, 255).astype(np.uint8)
    mask = np.zeros((h, w), np.uint8)
    cv2.rectangle(mask, (120, 90), (280, 230), 255, -1)
    image[90:230, 120:280] = (50, 90, 190)
    # Specks outside the product.
    for (x, y) in ((40, 40), (60, 260), (350, 60), (330, 280), (200, 300)):
        cv2.circle(image, (x, y), 3, (20, 20, 20), -1)
    return image, mask


def test_build_object_mask_from_file(tmp_path):
    image, mask = _defect_scene()
    mask_path = write_image(tmp_path / "mask.png", mask)
    object_mask, source = cleanup.build_object_mask(image, mask_path=mask_path)
    assert source == "mask"
    assert object_mask.shape == mask.shape
    assert 0.1 < float((object_mask > 0).mean()) < 0.5


def test_cleanup_image_with_explicit_mask(tmp_path):
    image, mask = _defect_scene()
    mask_path = write_image(tmp_path / "mask.png", mask)
    result = cleanup.cleanup_image(
        image, mask_path=mask_path, backend="auto", object_dilate=4, feather=2.0
    )
    assert result["mask_source"] == "mask"
    for key in ("original", "cleaned", "diff", "masks", "metrics", "rule"):
        assert key in result
    assert result["cleaned"].shape == image.shape
    metrics = result["metrics"]
    assert metrics["dimensions_match"] is True
    assert metrics["defect_pixels"] > 0
    assert metrics["defect_delta_mean"] >= 0.0
    assert result["rule"]["verdict"] in ("pass", "no_defects", "fail")
    # Product interior must be preserved.
    assert metrics["object_delta_mean"] <= 1.0


def test_fill_holes_and_keep_components():
    mask = np.zeros((60, 60), np.uint8)
    cv2.rectangle(mask, (10, 10), (50, 50), 255, 2)  # hollow outline
    filled = cleanup.fill_holes(mask)
    assert filled[30, 30] == 255  # hole filled

    noisy = np.zeros((60, 60), np.uint8)
    noisy[5:30, 5:30] = 255
    noisy[50, 50] = 255  # tiny speck
    kept = cleanup.keep_components(noisy, min_area_fraction=0.01)
    assert kept[10, 10] == 255
    assert kept[50, 50] == 0


def test_compute_metrics_and_rule_judge():
    original = np.full((100, 100, 3), 120, np.uint8)
    final = original.copy()
    final[40:60, 40:60] = 200
    object_mask = np.zeros((100, 100), np.uint8)
    object_mask[20:80, 20:80] = 255
    defect_mask = np.zeros((100, 100), np.uint8)
    defect_mask[45:55, 45:55] = 255
    diff_gray = cv2.cvtColor(cv2.absdiff(original, final), cv2.COLOR_BGR2GRAY)
    metrics = cleanup.compute_metrics(original, final, object_mask, defect_mask, diff_gray)
    assert metrics["defect_pixels"] == 100
    assert metrics["dimensions_match"] is True
    rule = cleanup.rule_judge(metrics)
    assert isinstance(rule["checks"], list) and rule["checks"]
    assert rule["verdict"] in ("pass", "no_defects", "fail")


def test_sharpness_orders_blurred_below_sharp(tmp_path):
    rng = np.random.default_rng(9)
    board = (rng.integers(0, 2, (128, 128)) * 255).astype(np.uint8)
    board = cv2.cvtColor(board, cv2.COLOR_GRAY2BGR)
    sharp = write_image(tmp_path / "sharp.png", board)
    blurred = write_image(tmp_path / "blur.png", cv2.GaussianBlur(board, (0, 0), 6))
    assert blur.sharpness(sharp) > blur.sharpness(blurred)


def test_sharpness_rejects_raw(tmp_path):
    bad = tmp_path / "x.raw"
    bad.write_bytes(b"not an image")
    try:
        blur.sharpness(bad)
    except ValueError as exc:
        assert "JPEG" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_focus_assess_returns_contract(tmp_path):
    image, _ = _defect_scene()
    path = write_image(tmp_path / "scene.png", image)
    verdict = focus.assess(path)
    assert verdict["verdict"] in ("keep", "check", "retake")
    assert isinstance(verdict["acutance"], float)
    assert 0.0 <= verdict["subject_coverage"] <= 1.0
    assert isinstance(verdict["reasons"], list)
