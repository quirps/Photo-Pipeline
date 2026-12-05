"""Engine checks. Run: python bgremover/tests/test_engine.py"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bgremover import engine  # noqa: E402
from make_fixture import make_scene, MTIME_BASE  # noqa: E402


def test_stage_with_supplied_mask() -> None:
    image, mask = make_scene(seed=7)
    with tempfile.TemporaryDirectory() as tmp:
        mask_path = Path(tmp) / "mask.png"
        cv2.imwrite(str(mask_path), mask)
        result = engine.stage_image(image, mask_path=str(mask_path), backend="grabcut", dilate=4)
    metrics = result["metrics"]
    assert result["cleaned"].shape == image.shape, "output size must match"
    assert result["mask_source"] == "mask", result["mask_source"]
    assert metrics["product_delta_max"] <= 3, metrics["product_delta_max"]
    assert metrics["lasso_diff_level"] in ("none", "low"), metrics["lasso_diff_level"]
    assert metrics["product_coverage"] > 0.05, metrics["product_coverage"]
    assert result["hard_gate"]["fail"] is False, result["hard_gate"]


def test_apply_strokes() -> None:
    _, mask = make_scene()
    height, width = mask.shape
    removed = engine.apply_strokes(
        mask, [{"mode": "remove", "radius": 0.06, "points": [[0.5, 0.5]]}], width, height
    )
    assert removed[height // 2, width // 2] == 0, "remove should clear the center"
    protected = engine.apply_strokes(
        removed, [{"mode": "protect", "radius": 0.06, "points": [[0.5, 0.5]]}], width, height
    )
    assert protected[height // 2, width // 2] == 255, "protect should restore the center"


def test_render_with_edits_removes_leftover() -> None:
    image, mask = make_scene(seed=3)
    # Pretend the automatic mask wrongly kept the tape; the user scrubs it away.
    auto = mask.copy()
    cv2.rectangle(auto, (90, 88), (270, 112), 255, -1)
    tape_region = (slice(88, 112), slice(90, 270))
    before, _, _ = engine.render_with_edits(image, auto, {}, dilate=4)
    kept = np.abs(
        before["cleaned"][tape_region].astype(int) - image[tape_region].astype(int)
    ).mean()
    assert kept < 1.0, f"leftover was not kept by the automatic mask: {kept}"

    edits = {
        "strokes": [
            {"mode": "remove", "radius": 0.05, "points": [[0.16, 0.21], [0.28, 0.19]]}
        ],
        "regions": [],
    }
    after, product, _ = engine.render_with_edits(image, auto, edits, dilate=4)
    changed = np.abs(
        after["cleaned"][tape_region].astype(int) - image[tape_region].astype(int)
    ).mean()
    assert changed > 20, f"scrub did not remove the leftover: {changed}"
    assert after["edits"]["strokes"], "edits should be recorded"
    assert product.shape == mask.shape


def test_assess_flags_errors() -> None:
    good = {
        "metrics": {
            "product_delta_max": 0,
            "lasso_diff_level": "none",
            "lasso_diff_pixels": 0,
            "lasso_diff_score": 0,
            "background_dark_fraction": 0.0,
            "background_local_std": 1.0,
            "background_range": 10,
            "seam_delta": 1.0,
            "product_coverage": 0.2,
        },
        "mask_source": "rembg",
        "lasso_info": {},
    }
    assert engine.assess(good)["level"] == "ok"

    bad = {
        "metrics": {
            "product_delta_max": 9,
            "lasso_diff_level": "high",
            "lasso_diff_pixels": 9000,
            "lasso_diff_score": 44,
            "background_dark_fraction": 0.05,
            "background_local_std": 12,
            "background_range": 90,
            "seam_delta": 20,
            "product_coverage": 0.001,
            "lasso_diff_spots": [{"pixels": 40}],
        },
        "mask_source": "grabcut",
        "lasso_info": {"mode": "full-frame"},
    }
    verdict = engine.assess(bad)
    assert verdict["level"] == "error"
    codes = {alert["code"] for alert in verdict["alerts"]}
    assert {"product_changed", "object_edits", "background_leftover", "product_missing"} <= codes


def test_copy_stat_preserves_mtime() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "src.png"
        dst = Path(tmp) / "dst.png"
        cv2.imwrite(str(src), np.zeros((8, 8, 3), np.uint8))
        os.utime(src, (MTIME_BASE, MTIME_BASE))
        cv2.imwrite(str(dst), np.zeros((8, 8, 3), np.uint8))
        engine.copy_stat(src, dst)
        assert abs(os.stat(src).st_mtime - os.stat(dst).st_mtime) < 1e-6


def test_safe_stem() -> None:
    assert engine.safe_stem("  my photo (1)!! ") == "my_photo_1"
    assert engine.safe_stem("") == "item"
    assert len(engine.safe_stem("x" * 200)) == 60


if __name__ == "__main__":
    test_stage_with_supplied_mask()
    test_apply_strokes()
    test_render_with_edits_removes_leftover()
    test_assess_flags_errors()
    test_copy_stat_preserves_mtime()
    test_safe_stem()
    print("ENGINE_OK")
