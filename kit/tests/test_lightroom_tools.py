import csv
import json
import sys
from pathlib import Path

import pytest
from PIL import Image


def _load_build_export():
    tools = Path(__file__).resolve().parents[1] / "tools" / "lightroom"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import build_export  # type: ignore

    return build_export


def test_build_export_packages_ok_and_skipped_rows(tmp_path):
    import argparse

    be = _load_build_export()
    work = tmp_path / "work"
    golden = work / "incoming" / "extracted" / "shadow-golden-2026-12-19"
    images = golden / "images"
    images.mkdir(parents=True)
    out = work / "out"
    for sub in ("orig", "mask", "cutout", "white", "logs", "telemetry"):
        (out / sub).mkdir(parents=True)

    stem_ok = "2026-12-17_0001_TEST1"
    stem_skip = "2026-12-17_0002_TEST2"
    Image.new("RGB", (32, 32), (220, 220, 210)).save(images / f"{stem_ok}.jpg")
    Image.new("RGB", (32, 32), (200, 200, 200)).save(images / f"{stem_skip}.jpg")
    Image.new("RGB", (32, 32), (220, 220, 210)).save(out / "orig" / f"{stem_ok}.png")
    Image.new("RGB", (32, 32), (200, 200, 200)).save(out / "orig" / f"{stem_skip}.png")
    mask = Image.new("L", (32, 32), 255)
    for x in range(8, 24):
        for y in range(8, 24):
            mask.putpixel((x, y), 0)
    mask.save(out / "mask" / f"{stem_ok}.png")
    Image.new("RGB", (32, 32), (255, 255, 255)).save(out / "white" / f"{stem_ok}_white.jpg")

    (work / "paths.txt").write_text(
        f"C:\\x\\{stem_ok}.jpg\nC:\\x\\{stem_skip}.jpg\n", encoding="utf-8")
    (out / "state.tsv").write_text(
        f"{stem_ok}\tok\tok\n{stem_skip}\tskipped\tno_mask\n", encoding="utf-8")
    (out / "telemetry.jsonl").write_text(
        json.dumps({"stem": stem_ok, "status": "ok", "detail": "ok",
                    "timings_ms": {"total": 25000}}) + "\n",
        encoding="utf-8")
    with (golden / "manifest.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "bucket", "category", "operator_label", "operator_note"])
        w.writerow([stem_ok, "batch_test", "paper_product", "", ""])
        w.writerow([stem_skip, "batch_test", "paper_product", "", ""])

    args = argparse.Namespace(
        workdir=work,
        name="test-pkg",
        exports=work / "exports",
        source_dir=None,
        modelzoo=tmp_path / "no-modelzoo",
        fallback_model_manifests=None,
        include_orig_render=False,
        include_cutouts=False,
    )
    summary = be.build(args)
    assert summary["counts"]["ok"] == 1
    assert summary["counts"]["skipped"] == 1
    assert summary["masks"] == 1
    pkg = work / "exports" / "test-pkg"
    rows = list(csv.DictReader((pkg / "manifest_joined.csv").open(encoding="utf-8")))
    by_id = {r["id"]: r for r in rows}
    assert by_id[stem_ok]["status"] == "ok"
    assert float(by_id[stem_ok]["subject_fraction"]) > 0.2
    assert by_id[stem_skip]["status"] == "skipped"
    assert by_id[stem_skip]["detail"] == "no_mask"
    assert (pkg / "images" / f"{stem_ok}.jpg").is_file()
    assert (pkg / "masks" / f"{stem_ok}.png").is_file()
    assert (work / "exports" / "test-pkg.zip").is_file()
    assert (pkg / "HANDOFF.md").is_file()


def _load_flag():
    tools = Path(__file__).resolve().parents[1] / "tools" / "lightroom"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import deleted_product_flag  # type: ignore

    return deleted_product_flag


def _rgb_array(color, size=(96, 96)):
    import numpy as np

    arr = np.empty((size[1], size[0], 3), dtype=np.uint8)
    arr[:] = color
    return arr


def test_deleted_product_flag_scores_removed_nonbackdrop():
    import numpy as np

    dpf = _load_flag()
    rgb = _rgb_array((235, 235, 235))
    rgb[24:72, 24:72] = (200, 30, 30)
    alpha = np.zeros((96, 96), dtype=np.uint8)
    alpha[24:72, 24:72] = 255
    assert dpf.deleted_product_score(rgb, alpha) == 0.0
    assert not dpf.is_flagged(dpf.deleted_product_score(rgb, alpha))

    # Whole red product removed: almost the whole frame is lost product.
    red = _rgb_array((190, 40, 40))
    removed = dpf.deleted_product_score(red, np.zeros((96, 96), dtype=np.uint8))
    assert removed > dpf.REVIEW_THRESHOLD
    assert dpf.is_flagged(removed)

    # Float alpha (0..1) matches uint8 alpha (0..255).
    soft = alpha.astype(np.float32) / 255.0
    assert dpf.deleted_product_score(rgb, alpha) == pytest.approx(
        dpf.deleted_product_score(rgb, soft)
    )


def test_deleted_product_flag_blind_spot_light_grey():
    import numpy as np

    dpf = _load_flag()
    light_grey = _rgb_array((185, 185, 182))
    alpha = np.zeros((96, 96), dtype=np.uint8)
    assert dpf.deleted_product_score(light_grey, alpha) < 0.05
    with pytest.raises(ValueError):
        dpf.deleted_product_score(light_grey, np.zeros((64, 64), dtype=np.uint8))


def test_removed_blob_flags_one_deleted_object_but_not_spread_holes():
    import numpy as np

    dpf = _load_flag()
    # Light backdrop ring with a dark product field; mask keeps only a small
    # centre patch, so one large removed dark blob surrounds it.
    frame = _rgb_array((235, 235, 235), size=(120, 120))
    frame[20:100, 20:100] = (40, 42, 46)
    alpha = np.zeros((120, 120), dtype=np.uint8)
    alpha[50:70, 50:70] = 255
    blob = dpf.removed_blob_score(frame, alpha)
    assert blob > dpf.REMOVED_BLOB_THRESHOLD
    assert dpf.is_blob_flagged(blob)

    # Same dark field with many separate removed holes: total removed is high
    # but no single hole is large, so the blob warning stays quiet.
    holed = _rgb_array((90, 40, 40), size=(120, 120))
    alpha2 = np.full((120, 120), 255, dtype=np.uint8)
    for y in (8, 40, 72, 100):
        for x in (8, 40, 72, 100):
            alpha2[y:y + 12, x:x + 12] = 0
    assert dpf.deleted_product_score(holed, alpha2) > 0.05
    assert dpf.removed_blob_score(holed, alpha2) < dpf.REMOVED_BLOB_THRESHOLD


def _load_failure_modes():
    tools = Path(__file__).resolve().parents[1] / "tools" / "lightroom"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import failure_modes  # type: ignore

    return failure_modes


def test_failure_modes_product_damage_boundary_and_whole():
    import numpy as np

    fm = _load_failure_modes()
    rgb = _rgb_array((235, 235, 235), size=(100, 100))
    rgb[30:70, 30:70] = (190, 40, 40)
    target = np.zeros((100, 100), dtype=bool)
    target[30:70, 30:70] = True

    full = np.zeros((100, 100), dtype=np.uint8)
    full[30:70, 30:70] = 255
    clean = fm.evaluate(rgb, full, target)
    assert clean["flags"]["product_damage_boundary"] is False
    assert clean["flags"]["product_damage_nonboundary"] is False
    assert clean["flags"]["leftover_shadow_fragment"] is False

    eroded = np.zeros((100, 100), dtype=np.uint8)
    eroded[32:68, 32:68] = 255
    edge = fm.evaluate(rgb, eroded, target)
    assert edge["flags"]["product_damage_boundary"] is True
    assert edge["flags"]["product_damage_nonboundary"] is False

    whole = fm.evaluate(rgb, np.zeros((100, 100), dtype=np.uint8), target)
    assert whole["flags"]["product_damage_nonboundary"] is True


def test_failure_modes_shadow_fragment_extra_dark_blob():
    import numpy as np

    fm = _load_failure_modes()
    rgb = _rgb_array((235, 235, 235), size=(120, 120))
    rgb[30:90, 30:90] = (190, 40, 40)
    target = np.zeros((120, 120), dtype=bool)
    target[30:90, 30:90] = True
    rgb[85:95, 30:50] = (90, 90, 90)  # dark low-sat shadow blob under product
    mask = target.copy()
    mask[85:95, 30:50] = True
    res = fm.evaluate(rgb, mask.astype(np.uint8) * 255, target)
    assert res["flags"]["leftover_shadow_fragment"] is True

    clean = fm.evaluate(rgb, target.astype(np.uint8) * 255, target)
    assert clean["flags"]["leftover_shadow_fragment"] is False


def test_mask_bench_small_miss_flag_needs_coherent_component():
    import numpy as np

    tools = Path(__file__).resolve().parents[1] / "tools" / "lightroom"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import mask_bench  # type: ignore

    target = np.zeros((100, 100), dtype=np.float32)
    target[5:95, 5:95] = 1.0
    clean = mask_bench.score_masks(target, target)
    assert clean["missed_product_light"] is False
    assert clean["fn_largest_px"] == 0

    # 30 px coherent miss: 0.37% of product (< 0.4%) but one 0.03% frame blob.
    pred = target.copy()
    pred[40:45, 40:46] = 0.0
    sc = mask_bench.score_masks(pred, target)
    assert sc["fn_largest_px"] == 30
    assert sc["fn_largest_frame"] > mask_bench.MISSED_COHERE_FRAME
    assert sc["missed_product_light"] is True


def test_deleted_product_flag_cli_writes_sorted_csv(tmp_path):
    import numpy as np

    dpf = _load_flag()
    images = tmp_path / "images"
    masks = tmp_path / "masks"
    images.mkdir()
    masks.mkdir()
    Image.fromarray(_rgb_array((220, 220, 220), size=(64, 64))).save(images / "clean.jpg")
    Image.fromarray(_rgb_array((190, 40, 40), size=(64, 64))).save(images / "lost.jpg")
    clean = np.zeros((64, 64), dtype=np.uint8)
    clean[16:48, 16:48] = 255
    Image.fromarray(clean).save(masks / "clean.png")
    Image.fromarray(np.zeros((64, 64), dtype=np.uint8)).save(masks / "lost.png")
    out = tmp_path / "flags.csv"
    assert dpf.main([str(images), str(masks), str(out)]) == 0
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert [r["id"] for r in rows] == ["lost", "clean"]
    assert float(rows[0]["score"]) > dpf.REVIEW_THRESHOLD
    assert float(rows[1]["score"]) == 0.0


def _load_mask_tool(name):
    tools = Path(__file__).resolve().parents[1] / "tools" / "lightroom"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    return __import__(name)


def test_mask_smooth_adaptive_edge_and_protection():
    import numpy as np

    ms = _load_mask_tool("mask_smooth")
    # Smooth object on white paper: strong smoothing + soft edge.
    import cv2
    rgb = np.full((160, 160, 3), 235, dtype=np.uint8)
    rgb[40:120, 40:120] = 120
    rgb = cv2.GaussianBlur(rgb, (0, 0), 4)
    mask = np.zeros((160, 160), dtype=bool)
    mask[40:120, 40:120] = True
    soft, info = ms.adaptive_smooth(rgb, mask)
    assert soft.shape == mask.shape
    assert 0.0 <= float(soft.min()) and float(soft.max()) <= 1.0
    assert info["low_detail_band_frac"] > 0.8
    mid = soft[36:44, 40:120]
    assert float(((mid > 0.05) & (mid < 0.95)).mean()) > 0.0
    # whole-frame mask stays opaque (no NaN from an empty background)
    full, _ = ms.adaptive_smooth(rgb, np.ones((40, 40), dtype=bool))
    assert np.isfinite(full).all() and float(full.min()) == 1.0
    # thin high-contrast wire is protected (weak smoothing)
    thin = np.zeros((160, 160), dtype=bool)
    thin[78:81, 20:140] = True
    line_rgb = np.full((160, 160, 3), 235, dtype=np.uint8)
    line_rgb[78:81, 20:140] = 20
    _, thin_info = ms.adaptive_smooth(line_rgb, thin)
    assert thin_info["sigma_mean_band"] <= ms.S_MIN + 0.05


def test_mask_rules_full_frame_light_and_whole_frame():
    import numpy as np

    mr = _load_mask_tool("mask_rules")
    rng = np.random.default_rng(3)
    textured = rng.integers(110, 190, size=(200, 200, 3), dtype=np.uint8)
    base = np.zeros((200, 200), dtype=bool)
    base[30:170, 30:170] = True
    assert mr.is_full_frame_light(textured, base) is True
    flat = np.full((200, 200, 3), 240, dtype=np.uint8)
    flat_base = np.zeros((200, 200), dtype=bool)
    flat_base[50:150, 50:150] = True
    assert mr.is_full_frame_light(flat, flat_base) is False
    red = np.full((80, 80, 3), (190, 40, 40), dtype=np.uint8)
    whole, info = mr.should_whole_frame(red, np.zeros((80, 80), dtype=np.uint8))
    assert whole is True and info["del_score"] > mr.WHOLE_DEL_THRESHOLD


def test_mask_rules_blob_recovery_skips_dark_shadow():
    import cv2
    import numpy as np

    mr = _load_mask_tool("mask_rules")
    rgb = np.full((120, 120, 3), 235, dtype=np.uint8)
    rgb[20:50, 20:50] = (170, 30, 30)      # colored product blob
    rgb[60:90, 60:90] = (40, 40, 42)       # dark low-sat shadow blob
    alpha = np.zeros((120, 120), dtype=np.uint8)
    base = np.zeros((120, 120), dtype=bool)
    base[100:110, 100:110] = True
    out, added = mr.recover_removed_blobs(rgb, alpha, base)
    assert added == 1
    assert out[30, 30] and not out[70, 70]


def test_mask_rules_remove_rail_keeps_product():
    import numpy as np

    mr = _load_mask_tool("mask_rules")
    rgb = np.full((300, 300, 3), 240, dtype=np.uint8)
    rgb[100:124, :] = (10, 10, 10)
    rgb[60:260, 130:170] = (120, 140, 160)
    mask = np.zeros((300, 300), dtype=bool)
    mask[100:124, :] = True
    mask[60:260, 130:170] = True
    out, removed = mr.remove_rail(rgb, mask)
    assert removed == 1
    assert not out[110, 10]
    assert not out[110, 290]
    assert out[110, 150] and out[200, 150]


def test_failure_modes_waviness_metric_and_small_contour():
    import cv2
    import numpy as np

    fm = _load_mask_tool("failure_modes")
    rgb = _rgb_array((235, 235, 235), size=(120, 120))
    rgb[30:90, 30:90] = (190, 40, 40)
    mask = np.zeros((120, 120), dtype=np.uint8)
    mask[30:90, 30:90] = 255
    clean = fm.evaluate(rgb, mask, mask >= 128)
    assert clean["jagged_rms8"] >= 0
    # a bumpy edge has higher sigma-8 residual than sigma-4 stair residual
    wavy = mask.copy()
    for x in range(30, 90):
        w = int(round(6 * np.sin((x - 30) / 60 * 2 * np.pi)))
        if w > 0:
            wavy[30:30 + w, x] = 0
    wavy_res = fm.contour_residual_rms(wavy >= 128, fm.WAVINESS_SIGMA)
    stair_res = fm.contour_residual_rms(wavy >= 128, fm.JAGGED_SMOOTH_SIGMA)
    assert wavy_res > stair_res > 0
    # tiny contour does not raise when sigma exceeds contour length
    tiny = np.zeros((20, 20), dtype=np.uint8)
    tiny[8:12, 8:12] = 1
    assert fm.contour_residual_rms(tiny >= 1, 8.0) >= 0.0


def test_failure_modes_white_blotch_and_kept_background():
    import numpy as np

    fm = _load_mask_tool("failure_modes")
    # Dark product with a white notch cut in at the top frame border, bounded by product.
    rgb = _rgb_array((235, 235, 235), size=(200, 200))
    rgb[0:190, 20:180] = (40, 40, 45)
    rgb[0:25, 80:120] = (235, 235, 235)  # white blotch touching the top edge, bounded by product
    mask = np.zeros((200, 200), dtype=bool)
    mask[0:190, 20:180] = True
    mask[0:25, 80:120] = False
    res = fm.evaluate(rgb, mask.astype(np.uint8) * 255, mask)
    assert res["flags"]["white_product_removed"] is True
    assert res["white_blotch_area"] > 0
    clean = np.zeros((200, 200), dtype=bool)
    clean[0:190, 20:180] = True
    assert fm.evaluate(rgb, clean.astype(np.uint8) * 255, clean)["flags"]["white_product_removed"] is False

    # Whole-frame mask over a bright smooth corner keeps old background.
    frame = _rgb_array((150, 150, 150), size=(120, 120))
    frame[0:28, 88:120] = (232, 232, 230)
    full = np.ones((120, 120), dtype=bool)
    assert fm.evaluate(frame, full.astype(np.uint8) * 255, full)["flags"]["kept_background"] is True
    solid = _rgb_array((120, 60, 50), size=(120, 120))
    assert fm.evaluate(solid, full.astype(np.uint8) * 255, full)["flags"]["kept_background"] is False


def test_mode_router_routes_transparent_white_gaps_and_cutout():
    import numpy as np

    mr = _load_mask_tool("mode_router")
    # Dark product on white paper -> cutout
    rgb = _rgb_array((235, 235, 235), size=(120, 120))
    rgb[30:90, 30:90] = (40, 60, 110)
    mask = np.zeros((120, 120), dtype=bool)
    mask[30:90, 30:90] = True
    assert mr.assess(rgb, mask)["recommended"] == "cutout"

    # Clear/white product on white paper -> bg_match
    pale = _rgb_array((235, 235, 235), size=(120, 120))
    pale[30:90, 30:90] = (226, 226, 224)
    assert mr.assess(pale, mask)["recommended"] == "bg_match"

    # White doily with many holes -> bg_match
    lace = _rgb_array((236, 236, 236), size=(140, 140))
    lm = np.zeros((140, 140), dtype=bool)
    lm[20:120, 20:120] = True
    for y in range(26, 116, 10):
        for x in range(26, 116, 10):
            lm[y:y + 4, x:x + 4] = False
    lace[lm] = (214, 210, 198)
    rec = mr.assess(lace, lm)
    assert rec["recommended"] == "bg_match"
    assert "many_holes" in rec["reasons"] or "white_product" in rec["reasons"]

    # Whole-frame close-up -> whole_frame
    full = np.ones((120, 120), dtype=bool)
    assert mr.assess(rgb, full)["recommended"] == "whole_frame"


def test_failure_modes_background_remnant_shadow_gap():
    import numpy as np

    fm = _load_mask_tool("failure_modes")
    H = W = 240
    rgb = np.full((H, W, 3), 235, dtype=np.uint8)
    rgb[30:170, 20:100] = (60, 90, 140)
    rgb[30:170, 124:220] = (60, 90, 140)
    # shadowed gap between limbs; the shadow continues just outside the mask and fades
    for y in range(30, 180):
        rgb[y, 100:124] = (200, 196, 194)
    for y in range(180, 220):
        t = (y - 180) / 39.0
        col = np.array([200, 196, 194], dtype=np.float32) * (1 - t) + np.array([235, 235, 235], dtype=np.float32) * t
        rgb[y, 100:124] = col.astype(np.uint8)
    mask = np.zeros((H, W), dtype=bool)
    mask[30:170, 20:220] = True
    res = fm.evaluate(rgb, mask.astype(np.uint8) * 255, mask)
    assert res["flags"]["background_remnant"] is True
    assert res["background_remnant_area"] > 0
    solid = np.full((H, W, 3), 235, dtype=np.uint8)
    solid[30:170, 20:220] = (60, 90, 140)
    assert fm.evaluate(solid, mask.astype(np.uint8) * 255, mask)["flags"]["background_remnant"] is False


def test_mode_router_guards_mask_trust():
    import numpy as np

    mr = _load_mask_tool("mode_router")
    # dark perforated product (vents) -> holes are a mask issue, not bg_match
    rgb = _rgb_array((236, 236, 236), size=(160, 160))
    rgb[30:130, 30:130] = (35, 35, 38)
    mask = np.zeros((160, 160), dtype=bool)
    mask[30:130, 30:130] = True
    for y in range(36, 124, 8):
        for x in range(36, 124, 8):
            mask[y:y + 4, x:x + 4] = False
            rgb[y:y + 4, x:x + 4] = (200, 200, 200)
    rec = mr.assess(rgb, mask)
    assert rec["recommended"] == "cutout"
    assert rec["bg_match_score"] < mr.BG_MATCH_THRESHOLD

    # mask misses product: dark product spills outside the mask -> guard
    rgb2 = _rgb_array((236, 236, 236), size=(200, 200))
    rng = np.random.default_rng(5)
    rgb2[40:180, 40:180] = rng.integers(20, 75, size=(140, 140, 3), dtype=np.uint8)
    mask2 = np.zeros((200, 200), dtype=bool)
    mask2[80:120, 80:120] = True
    rec2 = mr.assess(rgb2, mask2)
    assert rec2["recommended"] == "cutout"
    assert "mask_misses_product" in rec2["guards"]

    # fragmented white product -> guard
    rgb3 = _rgb_array((243, 243, 243), size=(200, 200))
    rgb3[40:160, 40:160] = (225, 222, 215)
    mask3 = np.zeros((200, 200), dtype=bool)
    mask3[60:100, 60:100] = True
    for y in range(64, 100, 10):
        for x in range(64, 100, 10):
            mask3[y:y + 4, x:x + 4] = False
    rec3 = mr.assess(rgb3, mask3)
    assert rec3["recommended"] == "cutout"
    assert "fragmented_white_product" in rec3["guards"]


def test_mask_rules_fill_dark_perforations():
    import numpy as np

    mr = _load_mask_tool("mask_rules")
    rgb = _rgb_array((236, 236, 236), size=(160, 160))
    rgb[30:130, 30:130] = (35, 35, 38)
    base = np.zeros((160, 160), dtype=bool)
    base[30:130, 30:130] = True
    coords = [(y, x) for y in range(38, 90, 8) for x in range(38, 90, 8)]
    mask = base.copy()
    for y, x in coords:
        rgb[y:y + 4, x:x + 4] = (25, 25, 28)
        mask[y:y + 4, x:x + 4] = False
    out, n = mr.fill_dark_perforations(rgb, mask)
    assert n == len(coords)
    assert int(out.sum()) == int(mask.sum()) + 16 * len(coords)
    # a few dark gaps (below PERF_MIN_HOLES) are left untouched
    mask2 = base.copy()
    rgb2 = rgb.copy()
    for y, x in coords[:5]:
        mask2[y:y + 4, x:x + 4] = False
    out2, n2 = mr.fill_dark_perforations(rgb2, mask2)
    assert n2 == 0 and np.array_equal(out2, mask2)


def test_mask_rules_round2_bright_consensus_and_white_blotch():
    import numpy as np

    mr = _load_mask_tool("mask_rules")
    # bright missed region agreed by isnet and u2net adjacent to the mask
    rgb = _rgb_array((235, 235, 235), size=(200, 200))
    rgb[60:140, 60:140] = (60, 70, 90)
    rgb[60:72, 140:160] = (205, 202, 198)  # bright plate area missed by base
    mask = np.zeros((200, 200), dtype=bool)
    mask[60:140, 60:140] = True
    isnet = mask.copy()
    isnet[60:72, 140:160] = True
    u2net = isnet.copy()
    out, n, px = mr.patch_bright_consensus(rgb, mask, isnet, u2net)
    assert n == 1 and int(out[66, 150]) == 1
    # one model alone is not enough
    out2, n2, _ = mr.patch_bright_consensus(rgb, mask, isnet, mask)
    assert n2 == 0 and int(out2.sum()) == int(mask.sum())

    # white blotch bounded by dark product and the top frame border -> filled
    rgb2 = _rgb_array((235, 235, 235), size=(200, 200))
    rgb2[0:190, 20:180] = (40, 40, 45)
    rng = np.random.default_rng(9)
    noise = rng.integers(-10, 11, size=(25, 40, 1))
    rgb2[0:25, 80:120] = np.clip(225 + noise, 0, 255).astype(np.uint8)  # textured white area
    mask2 = np.zeros((200, 200), dtype=bool)
    mask2[0:190, 20:180] = True
    mask2[0:25, 80:120] = False
    out3, n3, px3 = mr.fill_white_blotches(rgb2, mask2)
    assert n3 == 1 and int(out3[10, 100]) == 1


def test_mask_rules_round2_paper_corner_and_remnant():
    import numpy as np

    mr = _load_mask_tool("mask_rules")
    # bright smooth corner trimmed in a whole-frame light mask
    rgb = _rgb_array((150, 150, 150), size=(240, 240))
    rgb[0:28, 212:240] = (232, 232, 230)
    full = np.ones((240, 240), dtype=bool)
    out, n, removed = mr.trim_paper_corners(rgb, full)
    assert n == 1 and int(out[10, 225]) == 0 and removed > 0
    assert int(out.sum()) == int(full.sum()) - removed
    # bright interior patch (not a corner) is not trimmed
    rgb2 = _rgb_array((150, 150, 150), size=(240, 240))
    rgb2[100:128, 100:128] = (232, 232, 230)
    out2, n2, _ = mr.trim_paper_corners(rgb2, full)
    assert n2 == 0

    # mid-dark smooth shadow gap inside mask released; very dark product kept
    H = W = 240
    rgb3 = np.full((H, W, 3), 235, dtype=np.uint8)
    rgb3[30:170, 20:100] = (60, 90, 140)
    rgb3[30:170, 124:220] = (60, 90, 140)
    for y in range(30, 180):
        rgb3[y, 100:124] = (150, 140, 138)
    for y in range(180, 220):
        t = (y - 180) / 39.0
        rgb3[y, 100:124] = (np.array([150, 140, 138]) * (1 - t) + np.array([235, 235, 235]) * t).astype(np.uint8)
    mask3 = np.zeros((H, W), dtype=bool)
    mask3[30:170, 20:220] = True
    out3, n3, _ = mr.release_background_remnants(rgb3, mask3)
    assert n3 == 1 and int(out3[100, 112]) == 0
    rgb4 = rgb3.copy()
    rgb4[30:170, 100:124] = (25, 25, 28)  # very dark product-like region
    out4, n4, _ = mr.release_background_remnants(rgb4, mask3)
    assert n4 == 0 and int(out4.sum()) == int(mask3.sum())
