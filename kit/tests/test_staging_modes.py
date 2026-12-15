"""Staging correctness: honest modes, fallbacks, guards, artifact contracts."""
from __future__ import annotations

import cv2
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


def test_wash_heal_success_reports_wash_heal(tmp_path, monkeypatch):
    image, mask = noise_scene(4)
    source = write_image(tmp_path / "src.png", image)
    fake_rembg(monkeypatch, mask)

    out = _render(tmp_path, source, "wash_heal")
    data, st = out["data"], out["stage"]
    assert data["mode"] == "wash_heal"
    assert st["mode"] == "wash_heal"
    assert st["requestedMode"] == "wash_heal"
    assert data["identityVerified"] is True
    assert st["fallback"] is False
    result = result_json(tmp_path / "out")
    assert result["params"]["mode"] == "wash_heal"
    assert result["params"]["heal_pass"] is True
    assert result["metrics"]["heal_clone_pixels"] >= 0
    checks = {c["name"] for c in result["rule"]["checks"]}
    assert {"paper wash", "background heal"} <= checks


def test_wash_heal_fallback_is_honest(tmp_path, monkeypatch):
    image, _ = noise_scene(5)
    source = write_image(tmp_path / "src.png", image)
    failing_rembg(monkeypatch)

    out = _render(tmp_path, source, "wash_heal")
    data, st = out["data"], out["stage"]
    assert data["mode"] == "light"
    assert data["requestedMode"] == "wash_heal"
    assert data["fallbackReason"]
    assert st["fallback"] is True


def test_default_stage_mode_is_wash_heal(tmp_path):
    assert batch.STAGE_MODE == "wash_heal"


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


def _paper_scene_with_mask():
    h, w = 240, 320
    rng = np.random.default_rng(11)
    image = np.clip(
        np.full((h, w, 3), 235, np.float32) + rng.normal(0, 3, (h, w, 3)),
        0,
        255,
    ).astype(np.uint8)
    x0, x1, y0, y1 = int(w * 0.32), int(w * 0.68), int(h * 0.30), int(h * 0.72)
    image[y0:y1, x0:x1] = (40, 70, 180)
    mask = np.zeros((h, w), np.uint8)
    mask[y0:y1, x0:x1] = 255
    return image, mask, (x0, x1, y0, y1)


def test_heal_removes_isolated_segmented_blemish(monkeypatch):
    # BiRefNet-style segmentation sometimes labels a dark blob on the paper as
    # its own object. Heal must release that island and repair it instead of
    # copying it through as product (the spot-retake e2e case).
    image, mask, (x0, x1, y0, y1) = _paper_scene_with_mask()
    cv2.circle(image, (280, 50), 9, (30, 30, 30), -1)
    cv2.circle(mask, (280, 50), 9, 255, -1)
    fake_rembg(monkeypatch, mask)

    result = stage.heal_stage(image, glass=False)
    cleaned = result["cleaned"]
    before = float(image[38:63, 268:293].mean())
    after = float(cleaned[38:63, 268:293].mean())
    assert result["metrics"]["heal_debris_pixels"] > 0
    assert after - before > 60.0, f"spot not healed: {before:.1f} -> {after:.1f}"
    product = (slice(y0 + 20, y1 - 20), slice(x0 + 20, x1 - 20))
    assert np.array_equal(cleaned[product], image[product])


def test_heal_keeps_dark_part_near_product(monkeypatch):
    # A small dark piece close to the body might be a real accessory, not debris,
    # so the isolated-debris release must leave it alone.
    image, mask, (x0, x1, y0, y1) = _paper_scene_with_mask()
    centre = (x1 + 7, y0 + 30)
    cv2.circle(image, centre, 5, (35, 35, 35), -1)
    cv2.circle(mask, centre, 5, 255, -1)
    fake_rembg(monkeypatch, mask)

    result = stage.heal_stage(image, glass=False)
    assert result["metrics"]["heal_debris_pixels"] == 0
    assert float(result["cleaned"][centre[1], centre[0]].mean()) < 60.0


def test_heal_brush_hints(monkeypatch):
    # The staging page paints normalized remove/keep strokes. Remove must be
    # repaired even on otherwise clean paper; keep must protect the product.
    image, mask, (x0, x1, y0, y1) = _paper_scene_with_mask()
    fake_rembg(monkeypatch, mask)
    hints = {
        "space": "normalized",
        "strokes": [
            {"kind": "remove", "radius": 0.02, "points": [[30 / 320, 30 / 240]]},
            {"kind": "keep", "radius": 0.02, "points": [[0.5, 0.5]]},
        ],
    }
    result = stage.heal_stage(image, hints=hints)
    metrics = result["metrics"]
    assert metrics["heal_hint_remove_pixels"] > 0
    assert metrics["heal_hint_keep_pixels"] > 0
    assert metrics["heal_inpaint_pixels"] > 0
    # The keep stroke covers the product centre, which stays byte-identical.
    assert np.array_equal(result["cleaned"][120, 160], image[120, 160])


def test_heal_background_gap_stays_paper_not_garment(monkeypatch):
    # u2net can bridge the space between two legs into one blob (fill_holes).
    # A remove stroke over that gap is background showing through the mask, so
    # it must conform to the paper backdrop instead of cloning garment colour
    # into the gap (the brown-fill retake bug).
    h, w = 240, 320
    rng = np.random.default_rng(7)
    image = np.clip(
        np.full((h, w, 3), 235, np.float32) + rng.normal(0, 3, (h, w, 3)), 0, 255
    ).astype(np.uint8)
    image[90:180, 110:145] = (40, 70, 180)
    image[90:180, 175:210] = (40, 70, 180)
    mask = np.zeros((h, w), np.uint8)
    mask[90:180, 110:210] = 255  # holes filled across the gap, like u2net
    fake_rembg(monkeypatch, mask)
    hints = {
        "space": "normalized",
        "objectAware": True,
        "overProduct": True,
        "strokes": [
            {
                "kind": "remove",
                "radius": 0.06,
                "points": [[160 / w, 95 / h], [160 / w, 175 / h]],
            }
        ],
    }
    result = stage.heal_stage(image, hints=hints)
    cleaned = result["cleaned"]
    gap = (slice(105, 170), slice(155, 165))
    assert float(cleaned[gap].mean()) > 180.0, cleaned[gap].mean()
    left_leg = (slice(110, 160), slice(115, 140))
    right_leg = (slice(110, 160), slice(180, 205))
    assert np.array_equal(cleaned[left_leg], image[left_leg])
    assert np.array_equal(cleaned[right_leg], image[right_leg])


def test_wash_keeps_low_contrast_central_subject(monkeypatch):
    # A white product on pale paper is often under-segmented (mask catches only
    # a small patch); the wash must not paint the body away. The edge/shadow
    # ring should let the subject guard recover the whole body.
    h, w = 240, 320
    rng = np.random.default_rng(9)
    image = np.clip(
        np.full((h, w, 3), 225, np.float32) + rng.normal(0, 3, (h, w, 3)), 0, 255
    ).astype(np.uint8)
    y0, y1, x0, x1 = 60, 180, 110, 210
    image[y0:y1, x0:x1] = (252, 252, 252)
    cv2.rectangle(image, (x0, y0), (x1 - 1, y1 - 1), (205, 205, 205), 2)
    mask = np.zeros((h, w), np.uint8)
    mask[130:144, 155:169] = 255  # only a small patch, coverage still plausible
    fake_rembg(monkeypatch, mask)

    result = stage.wash_stage(image, glass=False)
    cleaned = result["cleaned"]
    centre = cleaned[y0 + 25 : y1 - 25, x0 + 20 : x1 - 20]
    assert float(centre.mean()) > 245.0, float(centre.mean())
    assert result["metrics"]["wash_mask_coverage"] > 0.1


def test_clean_keeps_majority_inside_border_subject_drops_sliver(monkeypatch):
    # An object that runs off the frame edge but is mostly inside must be kept;
    # a thin sliver at the edge must be dropped as background.
    h, w = 240, 320
    image = np.full((h, w, 3), 230, np.uint8)
    image[60:180, 0:90] = (60, 90, 160)
    image[100:108, 312:320] = (60, 90, 160)
    mask = np.zeros((h, w), np.uint8)
    mask[100:140, 140:180] = 255  # unrelated plausible mask so clean does not fall back
    fake_rembg(monkeypatch, mask)

    result = stage.clean_stage(image)
    cleaned = result["cleaned"]
    big = cleaned[80:160, 20:70]
    sliver = cleaned[100:108, 312:320]
    assert float(big.mean()) < 160.0, float(big.mean())
    assert float(sliver.mean()) > 225.0, float(sliver.mean())


def test_original_preview_stays_raw_when_compounding(tmp_path, monkeypatch):
    # A compounded stage writes its input as original.png, but the displayed
    # original preview must remain the true raw capture.
    h, w = 240, 320
    raw = np.full((h, w, 3), 200, np.uint8)
    work = np.full((h, w, 3), 120, np.uint8)
    raw_path = write_image(tmp_path / "raw.png", raw)
    work_path = write_image(tmp_path / "work.png", work)
    mask = np.zeros((h, w), np.uint8)
    mask[60:180, 90:230] = 255
    fake_rembg(monkeypatch, mask)
    out = batch.render_to_dir(
        work_path,
        tmp_path / "out",
        mode="heal",
        glass=False,
        fast=True,
        barcode="ORIG",
        frame_id="0001",
        stage_id="ORIG-1",
        original_source=raw_path,
    )
    preview = cv2.imread(str(tmp_path / "out" / "original-preview.jpg"))
    assert abs(float(preview.mean()) - 200.0) < 6.0
    assert abs(float(preview.mean()) - 120.0) > 40.0
    assert out["data"]["mode"] in ("heal", "light")


def test_object_aware_remove_grows_to_full_bar(monkeypatch):
    # A tiny mark on a long bar must remove the whole visible bar outside the
    # product, not just fade the marked patch.
    h, w = 240, 320
    rng = np.random.default_rng(31)
    image = np.clip(
        np.full((h, w, 3), 220, np.float32) + rng.normal(0, 3, (h, w, 3)), 0, 255
    ).astype(np.uint8)
    cv2.rectangle(image, (0, 108), (w - 1, 122), (25, 25, 25), -1)
    cv2.rectangle(image, (120, 80), (200, 160), (180, 90, 60), -1)
    mask = np.zeros((h, w), np.uint8)
    mask[80:160, 120:200] = 255
    fake_rembg(monkeypatch, mask)
    stroke = {
        "space": "normalized",
        "strokes": [
            {"kind": "remove", "radius": 0.02, "points": [[30 / w, 115 / h]]}
        ],
    }
    seed_only = stage.heal_stage(image, hints={**stroke, "objectAware": False})
    obj = stage.heal_stage(image, hints={**stroke, "objectAware": True})
    seed_px = seed_only["metrics"]["heal_hint_remove_pixels"]
    obj_px = obj["metrics"]["heal_hint_remove_pixels"]
    assert obj_px > seed_px * 3, (seed_px, obj_px)
    assert obj["metrics"]["heal_hint_seed_pixels"] == seed_px
    left = (slice(108, 123), slice(0, 110))
    right = (slice(108, 123), slice(210, 320))
    assert float(obj["cleaned"][left].mean()) > 150.0
    assert float(obj["cleaned"][right].mean()) > 150.0
    product = (slice(90, 150), slice(130, 190))
    assert np.array_equal(obj["cleaned"][product], image[product])


def test_brush_remove_bypasses_closeup_guard(tmp_path, monkeypatch):
    # A painted remove stroke is an operator instruction: it must work even when
    # the frame is a close-up and the segmenter mask is implausible. The rest of
    # the close-up stays exactly as captured (no global lightening).
    h = w = 256
    rng = np.random.default_rng(21)
    image = np.clip(
        np.full((h, w, 3), 220, np.float32) + rng.normal(0, 4, (h, w, 3)), 0, 255
    ).astype(np.uint8)
    cv2.rectangle(image, (40, 100), (212, 112), (20, 20, 20), -1)
    bar = (slice(100, 112), slice(40, 212))
    source = write_image(tmp_path / "closeup.png", image)
    fake_rembg(monkeypatch, np.full((h, w), 255, np.uint8))
    monkeypatch.setattr(
        stage, "classify_closeup", lambda _image: {"closeup": True, "reason": "test"}
    )
    hints = {
        "space": "normalized",
        "strokes": [
            {
                "kind": "remove",
                "radius": 0.03,
                "points": [[x / w, 106 / h] for x in range(44, 210, 12)],
            }
        ],
    }
    out = batch.render_to_dir(
        source,
        tmp_path / "out",
        mode="heal",
        glass=False,
        fast=True,
        barcode="BRUSH",
        frame_id="0001",
        stage_id="BRUSH-1",
        hints=hints,
    )
    data = out["data"]
    cleaned = cv2.imread(str(tmp_path / "out" / "cleaned.png"))
    assert data["mode"] == "heal"
    assert not data["fallbackReason"]
    assert data["metrics"]["heal_hint_remove_pixels"] > 0
    assert float(cleaned[bar].mean()) > float(image[bar].mean()) + 30
    from evals import evaluate_frame

    ev = evaluate_frame(out["stage"])
    codes = {check["code"] for check in ev["checks"]}
    assert "brush-remove" in codes
    assert not any(code.startswith("mask-") for code in codes)

    plain = batch.render_to_dir(
        source,
        tmp_path / "plain",
        mode="heal",
        glass=False,
        fast=True,
        barcode="BRUSH",
        frame_id="0001",
        stage_id="BRUSH-2",
    )
    assert plain["data"]["mode"] == "light"





