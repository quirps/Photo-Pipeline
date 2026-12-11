"""Staging correctness: honest modes, fallbacks, guards, artifact contracts."""
from __future__ import annotations

import numpy as np

import batch
import stage
from helpers import (
    encode_png,
    failing_rembg,
    fake_rembg,
    noise_scene,
    result_json,
    write_image,
)


def _render(tmp_path, source, mode, glass=False, fast=True):
    return batch.render_to_dir(
        source,
        tmp_path / "out",
        mode=mode,
        glass=glass,
        fast=fast,
        barcode="BAR",
        frame_id="0001",
        stage_id="BAR-abc-0001",
    )


def test_wash_success_reports_wash(tmp_path, monkeypatch):
    image, mask = noise_scene(0)
    source = write_image(tmp_path / "src.png", image)
    fake_rembg(monkeypatch, mask)

    out = _render(tmp_path, source, "wash")
    data, st = out["data"], out["stage"]
    assert data["mode"] == "wash"
    assert st["mode"] == "wash"
    assert st["requestedMode"] == "wash"
    assert data["identityVerified"] is True
    assert st["fallback"] is False
    assert (tmp_path / "out" / "cleaned.png").is_file()
    assert (tmp_path / "out" / "cleaned-preview.jpg").is_file()
    assert st["rule"]["verdict"] == "pass"


def test_wash_fallback_is_honest(tmp_path, monkeypatch):
    image, _ = noise_scene(1)
    source = write_image(tmp_path / "src.png", image)
    failing_rembg(monkeypatch)

    out = _render(tmp_path, source, "wash")
    data, st = out["data"], out["stage"]
    # The requested wash silently fell back to the light pass: report it (I11).
    assert data["mode"] == "light"
    assert data["requestedMode"] == "wash"
    assert data["fallbackReason"]
    assert data["identityVerified"] is False
    assert st["fallback"] is True
    assert st["mode"] == "light"
    result = result_json(tmp_path / "out")
    assert result["params"]["mode"] == "wash-fallback"
    # B4: the light fallback now reports a measured subject-delta estimate even
    # though it has no verified product mask.
    metrics = result["metrics"]
    assert metrics["subject_mask_source"] == "lightness-weight"
    assert isinstance(metrics["subject_delta_max"], int)


def test_wash_paper_gate_fails_closed(tmp_path, monkeypatch):
    # A saturated two-tone backdrop is not paper, so the destructive wash must
    # be skipped and the real background kept (B3).
    h, w = 240, 320
    image = np.zeros((h, w, 3), np.uint8)
    image[:, : w // 2] = (0, 200, 0)
    image[:, w // 2 :] = (200, 0, 0)
    x0, x1, y0, y1 = int(w * 0.38), int(w * 0.62), int(h * 0.35), int(h * 0.65)
    image[y0:y1, x0:x1] = (120, 120, 120)
    mask = np.zeros((h, w), np.uint8)
    mask[y0:y1, x0:x1] = 255
    source = write_image(tmp_path / "src.png", image)
    fake_rembg(monkeypatch, mask)

    result = stage.wash_stage(image)
    assert result["params"]["mode"] == "wash-skipped-nonpaper"
    assert result["mask_source"] == "lightness-nonpaper"
    assert "wash_skip_reason" in result["params"]

    out = _render(tmp_path, source, "wash")
    assert out["data"]["mode"] == "light"
    assert out["data"]["fallbackReason"]


def test_clean_protect_boxes_preserves_missed_product(tmp_path, monkeypatch):
    h, w = 240, 320
    image = np.full((h, w, 3), 235, np.uint8)
    # Product the mask catches (left) and product the mask misses (right).
    image[40:200, 20:90] = (40, 70, 180)
    image[40:200, 180:280] = (0, 0, 255)
    mask = np.zeros((h, w), np.uint8)
    mask[40:200, 20:90] = 255
    source = write_image(tmp_path / "src.png", image)
    fake_rembg(monkeypatch, mask)

    protected = [[180 / w, 40 / h, 280 / w, 200 / h]]
    result = stage.clean_stage(image, protect_boxes=protected)
    final = result["cleaned"]
    # Right-side product survives (protect_boxes are forced into the keep mask).
    right = final[60:180, 200:260].astype(int)
    original_right = image[60:180, 200:260].astype(int)
    assert np.abs(right - original_right).mean() < 2.0
    # A background spot away from the product is flattened toward white.
    assert final[10, 150].mean() > 240


def test_clean_fallback_reports_reason(tmp_path, monkeypatch):
    image, _ = noise_scene(2)
    source = write_image(tmp_path / "src.png", image)
    failing_rembg(monkeypatch)

    out = _render(tmp_path, source, "clean")
    assert out["data"]["mode"] == "light"
    assert out["data"]["requestedMode"] == "clean"
    assert "clean_error" in result_json(tmp_path / "out")["params"]


def test_light_mode_caps_long_edge(tmp_path):
    image, _ = noise_scene(3, w=2200, h=1200)
    source = write_image(tmp_path / "big.png", image)
    out = _render(tmp_path, source, "light")
    metrics = out["data"]["metrics"]
    assert max(metrics["width"], metrics["height"]) == batch.FAST_STAGE_DIM
    assert metrics["dimensions_match"] is True


def test_hard_gate_flags_product_change():
    clean = stage.hard_gate(
        {"product_delta_max": 0, "lasso_diff_level": "none", "lasso_diff_pixels": 0}
    )
    assert clean["fail"] is False
    dirty = stage.hard_gate(
        {"product_delta_max": 42, "lasso_diff_level": "none", "lasso_diff_pixels": 0}
    )
    assert dirty["fail"] is True
    outline = stage.hard_gate(
        {"product_delta_max": 0, "lasso_diff_level": "high", "lasso_diff_pixels": 500}
    )
    assert outline["fail"] is True


def test_artifact_contract_fast_set(tmp_path, monkeypatch):
    image, mask = noise_scene(4)
    source = write_image(tmp_path / "src.png", image)
    fake_rembg(monkeypatch, mask)
    out = _render(tmp_path, source, "wash")
    assert set(out["data"]["artifacts"]) == {
        "cleaned.png",
        "original-preview.jpg",
        "cleaned-preview.jpg",
    }
