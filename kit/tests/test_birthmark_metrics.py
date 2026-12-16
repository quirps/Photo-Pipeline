from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "kit" / "tools" / "e2e"
SERVER = ROOT / "kit" / "server"
for p in (str(E2E), str(SERVER)):
    if p not in sys.path:
        sys.path.insert(0, p)

import birthmark_eval as be
import birthmark_loop as bl
import stage


def _paper_frame():
    height = width = 300
    paper = np.full((height, width, 3), 225, np.uint8)
    paper = cv2.GaussianBlur(paper, (0, 0), 1)
    mask = np.zeros((height, width), np.uint8)
    mask[90:220, 40:130] = 255
    orig = paper.copy()
    orig[mask > 0] = (40, 40, 40)
    return orig, mask


def test_analyze_unchanged_frame_has_no_visible_metric_noise():
    orig, mask = _paper_frame()
    rec = be._analyze(orig, orig.copy(), mask)
    assert rec["changed_pct_gt8"] == 0.0
    assert rec["birthmark_score"] == 0.0
    assert rec["mark_score"] == 0.0
    assert rec["shadow_score"] == 0.0
    assert rec["erased_attached_pct"] == 0.0


def test_analyze_separates_smooth_shadow_from_sharp_mark():
    orig, mask = _paper_frame()

    shadow_result = orig.copy()
    shadow = np.zeros(orig.shape[:2], np.uint8)
    cv2.ellipse(shadow, (220, 150), (45, 28), 0, 0, 360, 255, -1)
    shadow = cv2.GaussianBlur(shadow, (0, 0), 8).astype(np.float32) / 255.0
    shadow_result = (
        shadow_result.astype(np.float32) * (1 - shadow[..., None] * 0.25)
    ).astype(np.uint8)
    rec_shadow = be._analyze(orig, shadow_result, mask)
    assert rec_shadow["shadow_score"] > 1.0
    assert rec_shadow["mark_score"] == 0.0
    assert all(b["kind"] == "shadow" for b in rec_shadow["shadow_blobs"])

    mark_result = orig.copy()
    mark_result[140:162, 200:222] = (30, 30, 30)
    rec_mark = be._analyze(orig, mark_result, mask)
    assert rec_mark["mark_score"] > 1.0
    assert rec_mark["shadow_score"] == 0.0
    assert all(b["kind"] == "mark" for b in rec_mark["mark_blobs"])


def test_hanger_protect_mask_catches_top_hanger_and_ignores_lower_strip():
    img = np.full((300, 300, 3), 235, np.uint8)
    mask = np.zeros((300, 300), np.uint8)
    mask[120:280, 80:220] = 255
    img[25:30, 40:260] = 25          # top hanger bar
    img[220:225, 40:260] = 25        # dark garment seam lower down
    protect = stage._hanger_protect_mask(img, mask)
    assert protect[25:30, 40:260].any()
    assert not protect[220:225, 40:260].any()


def test_loop_hanger_policy_keeps_or_removes_whole_and_phantom_passes():
    base = {
        "tag": "x",
        "status": "ok",
        "category": "hanger_apparel",
        "hanger_present": True,
        "changed_pct_gt8": 10.0,
        "mark_score": 0.0,
        "shadow_score": 0.0,
        "outline_score": 0.0,
        "prop_score": 0.0,
        "product_delta_mean": 0.0,
        "product_detail_changed_pct": 0.0,
        "closeup_guard": False,
        "erased_attached_pct": 0.0,
        "erased_attached_score": 0.0,
    }
    assert bl._quality_pass(dict(base, hanger_state="kept")) is True
    assert bl._quality_pass(dict(base, hanger_state="removed")) is True
    assert bl._quality_pass(dict(base, hanger_state="partial")) is False

    phantom = dict(base, category="paper_product", changed_pct_gt8=0.0, birthmark_score=4.0)
    assert bl._quality_pass(phantom) is True
    assert "metric_noise_only" in bl._failure_modes(phantom, "")


def test_loop_shadow_edge_is_not_a_halo_and_shadow_residue_is_separate():
    base = {
        "tag": "x",
        "status": "ok",
        "category": "paper_product",
        "hanger_present": False,
        "hanger_state": "none",
        "changed_pct_gt8": 10.0,
        "mark_score": 0.0,
        "shadow_score": 0.0,
        "outline_score": 0.0,
        "outline_kind": "none",
        "prop_score": 0.0,
        "product_delta_mean": 0.0,
        "product_detail_changed_pct": 0.0,
        "closeup_guard": False,
        "erased_attached_pct": 0.0,
        "erased_attached_score": 0.0,
    }
    soft_edge = dict(base, outline_score=16.0, outline_kind="shadow_edge")
    assert bl._quality_pass(soft_edge) is True
    assert "outline_halo" not in bl._failure_modes(soft_edge, "")

    low_halo = dict(base, outline_score=8.0, outline_kind="halo")
    assert bl._quality_pass(low_halo) is True
    assert "outline_halo" not in bl._failure_modes(low_halo, "")

    halo = dict(base, outline_score=12.0, outline_kind="halo")
    assert bl._quality_pass(halo) is False
    assert "outline_halo" in bl._failure_modes(halo, "")

    shadow = dict(base, shadow_score=9.0)
    assert bl._quality_pass(shadow) is False
    assert "shadow_residue" in bl._failure_modes(shadow, "")

    low_shadow = dict(base, shadow_score=6.8)
    assert bl._quality_pass(low_shadow) is True


def test_loop_closeup_and_prop_change_gates_and_new_failure_modes():
    base = {
        "tag": "x",
        "status": "ok",
        "category": "paper_product",
        "hanger_present": False,
        "hanger_state": "none",
        "changed_pct_gt8": 10.0,
        "mark_score": 0.0,
        "shadow_score": 0.0,
        "outline_score": 0.0,
        "outline_kind": "none",
        "prop_score": 0.0,
        "prop_count": 0,
        "product_delta_mean": 0.0,
        "product_detail_changed_pct": 0.0,
        "closeup_guard": False,
        "erased_attached_pct": 0.0,
        "erased_attached_score": 0.0,
        "erased_border_pct": 0.0,
        "edge_shadow_delta": 0.0,
    }
    closeup = dict(base, closeup_guard=True, erased_attached_pct=1.5, erased_attached_score=20.0)
    assert bl._quality_pass(closeup) is True
    assert "product_damage" not in bl._failure_modes(closeup, "")

    low_change_prop = dict(base, prop_score=30.0, prop_count=1, prop_area_pct=1.2, changed_pct_gt8=1.4)
    assert bl._quality_pass(low_change_prop) is True
    assert "background_objects_remaining" not in bl._failure_modes(low_change_prop, "")

    prop = dict(base, prop_score=30.0, prop_count=1, prop_area_pct=1.2, changed_pct_gt8=10.0)
    assert bl._quality_pass(prop) is False
    assert "background_objects_remaining" in bl._failure_modes(prop, "")

    jagged = dict(base, edge_shadow_delta=2.0)
    assert bl._quality_pass(jagged) is False
    assert "edge_shadow_artifact" in bl._failure_modes(jagged, "")

    erased_strong = dict(
        base,
        erased_attached_pct=0.1,
        erased_attached_score=1.0,
        erased_attached=[{"area_pct": 0.1, "edge90": 200.0, "chroma": 6.0}],
    )
    assert bl._quality_pass(erased_strong) is False
    assert "product_damage" in bl._failure_modes(erased_strong, "")

    border_erased = dict(base, erased_border_pct=0.5)
    assert bl._quality_pass(border_erased) is False
    assert "product_damage" in bl._failure_modes(border_erased, "")
