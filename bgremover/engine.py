"""Image operations for the standalone background remover.

The heavy lifting lives in ``kit/server/stage.py``. This module adds:

* explicit product-mask rendering, so a manual scrubber can re-render;
* brush strokes (remove / protect) and smart-lasso regions;
* an alert model for likely removal mistakes;
* artifact and timestamp helpers shared by the batch runner and the server.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Iterable

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "kit" / "server"
if not SERVER_DIR.is_dir():
    SERVER_DIR = ROOT / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from stage import (  # noqa: E402 - after sys.path setup
    PRODUCT_DELTA_MAX,
    StageCancelled,
    hard_gate,
    lasso_from_mask,
    refine_region,
    render_stage,
    stage_image,
)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

PRODUCT_AUTO = "product-auto.png"
PRODUCT = "product.png"
LASSO = "lasso.png"
STAGE = "stage.png"
CUTOUT = "cutout.png"
DIFF = "diff.png"
MASKS = "masks.png"
OUTLINE = "outline.png"
LASSO_DIFF = "lasso-diff.png"
RESULT = "result.json"

ARTIFACT_NAMES = [
    PRODUCT_AUTO,
    PRODUCT,
    LASSO,
    STAGE,
    CUTOUT,
    DIFF,
    MASKS,
    OUTLINE,
    LASSO_DIFF,
    "stage-preview.jpg",
    "original-preview.jpg",
    "diff-preview.jpg",
    "masks-preview.jpg",
]

PREVIEW_DIM = 1600
PREVIEW_QUALITY = 88


class EngineError(ValueError):
    """Bad input from a caller; safe to surface to the browser."""


def read_image(path: str | Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise EngineError(f"cannot decode image: {path}")
    return image


def write_png(path: str | Path, image: np.ndarray) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(path), image):
        raise OSError(f"could not write {path}")


def write_rgba_png(path: str | Path, bgra: np.ndarray) -> None:
    """Write a BGRA array to a PNG.

    cv2.imwrite already treats a 4-channel array as BGRA and encodes the PNG
    with the correct RGBA order. Converting with BGRA2RGBA first double-swaps
    red and blue, which silently recolours every cutout.
    """
    write_png(path, bgra)


def write_preview(path: str | Path, image: np.ndarray, max_dim: int = PREVIEW_DIM) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if image.ndim == 3 and image.shape[2] == 4:
        image = image[:, :, :3]
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest > max_dim:
        scale = max_dim / longest
        image = cv2.resize(
            image,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    if not cv2.imwrite(str(path), image, [cv2.IMWRITE_JPEG_QUALITY, PREVIEW_QUALITY]):
        raise OSError(f"could not write {path}")


# --------------------------------------------------------------------------- #
# Brush + lasso edits
# --------------------------------------------------------------------------- #


def _as_points(points: Iterable, width: int, height: int, normalized: bool) -> np.ndarray:
    array = np.asarray(list(points), dtype=np.float64)
    if array.ndim == 1:
        array = array.reshape(-1, 2)
    if array.ndim != 2 or array.shape[1] < 2:
        raise EngineError("points must be a list of [x, y] pairs")
    array = array[:, :2].astype(np.float64)
    if normalized:
        array[:, 0] *= max(1, width - 1)
        array[:, 1] *= max(1, height - 1)
    return array


def apply_strokes(
    product: np.ndarray,
    strokes: list[dict[str, Any]],
    width: int,
    height: int,
) -> np.ndarray:
    """Paint remove (0) or protect (255) strokes onto a product mask.

    Points and radius are normalized by the caller, so the browser can draw at
    display size and the server still lands the stroke on full-resolution
    pixels.
    """
    out = product.copy()
    for stroke in strokes or []:
        mode = stroke.get("mode")
        if mode not in ("remove", "protect"):
            raise EngineError("stroke mode must be 'remove' or 'protect'")
        points = _as_points(stroke.get("points", []), width, height, True)
        if not points.size:
            continue
        radius = float(stroke.get("radius", 0.02) or 0.02)
        radius_px = max(1, int(round(max(0.001, min(0.5, radius)) * min(width, height))))
        value = 0 if mode == "remove" else 255
        if points.shape[0] == 1:
            cv2.circle(out, (int(points[0, 0]), int(points[0, 1])), radius_px, value, -1)
            continue
        poly = points.astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(out, [poly], False, value, thickness=radius_px * 2, lineType=cv2.LINE_AA)
        for x, y in points.astype(np.int32):
            cv2.circle(out, (int(x), int(y)), radius_px, value, -1)
    return out


def apply_regions(
    image: np.ndarray,
    product: np.ndarray,
    regions: list[dict[str, Any]],
    backend: str,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    out = product.copy()
    infos: list[dict[str, Any]] = []
    height, width = product.shape[:2]
    for region in regions or []:
        polygon = region.get("points", []) if isinstance(region, dict) else region
        points = _as_points(polygon, width, height, True)
        refined, info = refine_region(image, out, points, backend=backend)
        if info.get("refined"):
            out = refined
        infos.append(info)
    return out, infos


def render_with_edits(
    original: np.ndarray,
    auto_product: np.ndarray,
    edits: dict[str, Any] | None = None,
    backend: str = "auto",
    dilate: int = 2,
    feather: float = 1.5,
) -> tuple[dict[str, Any], np.ndarray, list[dict[str, Any]]]:
    """Rebuild the frame from the automatic mask plus all manual edits.

    The caller resends the complete edit list on every change, so undo and
    reset are just different lists. Regions are re-segmented first, then the
    explicit brush strokes win.
    """
    edits = edits or {}
    height, width = auto_product.shape[:2]
    # The automatic mask is produced at the staged/capped resolution while the
    # saved original is the full upload. Match them before rendering, otherwise
    # a capped batch cannot be re-edited.
    if original.shape[:2] != (height, width):
        original = cv2.resize(original, (width, height), interpolation=cv2.INTER_AREA)
    product = auto_product.copy()
    product, region_infos = apply_regions(
        original, product, edits.get("regions", []), backend
    )
    product = apply_strokes(product, edits.get("strokes", []), width, height)
    if not product.any():
        raise EngineError("the product mask is empty; protect the object or reset")

    margin = max(3, int(min(height, width) * 0.02))
    lasso = lasso_from_mask(product, margin)
    result = render_stage(original, product, lasso, dilate=dilate, feather=feather)
    result["auto_product"] = auto_product
    result["edits"] = edits
    result["region_info"] = region_infos
    result["hard_gate"] = hard_gate(result["metrics"])
    return result, product, region_infos


# --------------------------------------------------------------------------- #
# Alerts
# --------------------------------------------------------------------------- #

_SEVERITY_RANK = {"ok": 0, "warn": 1, "error": 2}


def assess(result: dict[str, Any]) -> dict[str, Any]:
    """Turn metrics into human alerts about likely removal mistakes."""
    metrics = result.get("metrics", {})
    info = result.get("lasso_info", {}) or {}
    alerts: list[dict[str, str]] = []
    level = "ok"

    def add(severity: str, code: str, message: str) -> None:
        nonlocal level
        alerts.append({"severity": severity, "code": code, "message": message})
        if _SEVERITY_RANK[severity] > _SEVERITY_RANK[level]:
            level = severity

    product_max = metrics.get("product_delta_max", 0)
    if product_max is not None and product_max > PRODUCT_DELTA_MAX:
        add(
            "error",
            "product_changed",
            f"Product pixels changed (max delta {product_max}). "
            "The object was edited, not just the background.",
        )

    lasso_level = metrics.get("lasso_diff_level", "none")
    lasso_pixels = int(metrics.get("lasso_diff_pixels", 0) or 0)
    lasso_score = metrics.get("lasso_diff_score", 0)
    if lasso_level in ("medium", "high"):
        add(
            "error",
            "object_edits",
            f"Diff lasso {lasso_level}: {lasso_pixels} px changed inside the "
            f"product outline (score {lasso_score}). Check for edits inside the object.",
        )
    elif lasso_level == "low":
        add(
            "warn",
            "object_edits_low",
            f"Diff lasso low: {lasso_pixels} px changed inside the outline "
            f"(score {lasso_score}). Zoom in before accepting.",
        )

    lasso_fill = info.get("lasso_fill")
    if lasso_fill is not None and lasso_fill < 0.75:
        severity = "error" if lasso_fill < 0.6 else "warn"
        add(
            severity,
            "lasso_loose",
            f"Lasso confidence is low: the object fills only {lasso_fill * 100:.0f}% "
            "of the lasso. The outline may wrap background or miss part of the "
            "object. Tighten it or use a better mask backend.",
        )

    boundary_contact = info.get("boundary_contact")
    if boundary_contact is not None and boundary_contact > 0.25:
        add(
            "warn",
            "boundary_structure",
            f"{boundary_contact * 100:.0f}% of the object boundary borders a "
            "non-natural structure (shadow band, crease, shelf). That contact "
            "zone was trimmed and backfilled. Verify the object edge.",
        )

    dark = metrics.get("background_dark_fraction", 0.0)
    if dark is not None and dark > 0.002:
        add(
            "error",
            "background_leftover",
            f"Background leftover: {dark * 100:.2f}% of outside pixels are much "
            "darker than the paper. A prop or shadow may remain.",
        )

    bg = result.get("background") or {}
    if bg.get("available") and bg.get("uniform") is False:
        add(
            "warn",
            "background_not_uniform",
            "Background is not one uniform paper field "
            f"(std {bg.get('luminance_std')}, range {bg.get('range')}). "
            "This looks like a room/scene, not a staged backdrop; the backfill "
            "will be unreliable. Retake on paper, or scrub manually.",
        )

    local_std = metrics.get("background_local_std", 0.0)
    if local_std is not None and local_std > 6.0:
        add(
            "warn",
            "background_uneven",
            f"Background is uneven (local variation {local_std}). Check for tape, "
            "creases, or a gradient.",
        )

    span = metrics.get("background_range", 0.0)
    if span is not None and span > 60.0:
        add(
            "warn",
            "background_range",
            f"Background tone range is {span}. The paper may not be uniform.",
        )

    seam = metrics.get("seam_delta", 0.0)
    if seam is not None and seam > 5.0:
        add(
            "warn",
            "seam",
            f"Visible edge near the product boundary (gradient delta {seam}).",
        )

    spots = metrics.get("lasso_diff_spots") or []
    if spots:
        add(
            "warn",
            "outline_spots",
            f"{len(spots)} hot spot(s) in the product outline. Zoom in to confirm.",
        )

    coverage = metrics.get("product_coverage", 0.0)
    if coverage is not None and coverage < 0.005:
        add(
            "error",
            "product_missing",
            f"Almost no product detected ({coverage * 100:.2f}% of frame). "
            "The mask may have failed.",
        )
    elif coverage is not None and coverage > 0.995:
        add(
            "warn",
            "product_fills_frame",
            f"Product covers {coverage * 100:.2f}% of the frame. Background may "
            "not have been removed.",
        )

    if result.get("mask_source") == "grabcut":
        add(
            "warn",
            "mask_fallback",
            "The mask used the GrabCut fallback because rembg is unavailable. "
            "Accuracy is lower; use the scrubber.",
        )
    if info.get("mode") == "full-frame":
        add(
            "warn",
            "mask_full_frame",
            "The product was treated as full-frame. Confirm the object fills the shot.",
        )

    return {
        "level": level,
        "ok": level == "ok",
        "alerts": alerts,
        "needs_review": level != "ok",
    }


# --------------------------------------------------------------------------- #
# Artifacts
# --------------------------------------------------------------------------- #


def save_artifacts(
    state_dir: str | Path,
    result: dict[str, Any],
    original_bytes: bytes,
    original_suffix: str,
) -> None:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    suffix = original_suffix if original_suffix.startswith(".") else "." + original_suffix
    (state_dir / f"original{suffix}").write_bytes(original_bytes)

    write_png(state_dir / PRODUCT_AUTO, result["auto_product"])
    write_png(state_dir / PRODUCT, result["product"])
    write_png(state_dir / LASSO, result["lasso"])
    write_png(state_dir / STAGE, result["cleaned"])
    border = result.get("cutout")
    if border is not None:
        write_rgba_png(state_dir / CUTOUT, border)
    write_png(state_dir / DIFF, result["diff"])
    write_png(state_dir / MASKS, result["masks"])
    write_rgba_png(state_dir / OUTLINE, result["outline"])
    write_rgba_png(state_dir / LASSO_DIFF, result["lasso_diff"])

    write_preview(state_dir / "stage-preview.jpg", result["cleaned"])
    write_preview(state_dir / "original-preview.jpg", result["original"])
    write_preview(state_dir / "diff-preview.jpg", result["diff"])
    write_preview(state_dir / "masks-preview.jpg", result["masks"])


def write_result(state_dir: str | Path, data: dict[str, Any]) -> None:
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / RESULT
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(temp, path)


def load_result(state_dir: str | Path) -> dict[str, Any]:
    return json.loads((Path(state_dir) / RESULT).read_text(encoding="utf-8"))


def find_original(state_dir: str | Path) -> Path:
    state_dir = Path(state_dir)
    for path in state_dir.iterdir():
        if path.stem == "original" and path.suffix.lower() in IMAGE_EXTS:
            return path
    raise EngineError("original image is missing from the item folder")


def copy_stat(source: str | Path, target: str | Path) -> None:
    """Copy atime and mtime so the cleaned file keeps the original date."""
    stat = os.stat(source)
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def safe_stem(stem: str, limit: int = 60) -> str:
    import re

    base = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-") or "item"
    return base[:limit]


def remove_tree(path: str | Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
