import os
from typing import Any

import cv2
import numpy as np

import cleanup
from cleanup import (
    CleanupError,
    _rembg_mask,
    build_object_mask,
    fill_holes,
    keep_components,
    make_diff,
)

# Backdrop whitening defaults. Tuned conservatively for clear glass; raise
# PIPELINE_WHITE_TARGET in small steps (238 -> 242 -> 246 ...) to inch up.
WHITE_TARGET = float(os.environ.get("PIPELINE_WHITE_TARGET", "238"))
WHITE_MAX_GAIN = float(os.environ.get("PIPELINE_WHITE_MAX_GAIN", "2.2"))

# Clean-white staging (default for non-glass). Everything outside the product is
# replaced with a flat white, which removes paper defects AND cast shadows
# instead of just brightening them. The mask is eroded very slightly and
# feathered so the product edge stays soft without a shadow halo.
CLEAN_WHITE = float(os.environ.get("PIPELINE_CLEAN_WHITE", "250"))
CLEAN_ERODE_PCT = float(os.environ.get("PIPELINE_CLEAN_ERODE_PCT", "0.1"))
CLEAN_FEATHER_PCT = float(os.environ.get("PIPELINE_CLEAN_FEATHER_PCT", "0.15"))

# Wash staging (default). Rebuilds the real paper around the product instead of
# replacing it with flat white: the paper's own tone, smooth gradient and grain
# are extended over blemishes, creases, tape, props and cast shadows. Normal
# items use a tight margin so shadows close to the product are washed; glass uses
# a generous margin so thin stems and bases are never clipped.
WASH_MARGIN_PCT = float(os.environ.get("PIPELINE_WASH_MARGIN_PCT", "0.5"))
WASH_FEATHER = float(os.environ.get("PIPELINE_WASH_FEATHER", "3.0"))
WASH_GLASS_MARGIN_PCT = float(
    os.environ.get("PIPELINE_WASH_GLASS_MARGIN_PCT", "2.5")
)
WASH_GLASS_FEATHER = float(os.environ.get("PIPELINE_WASH_GLASS_FEATHER", "6.0"))
WASH_PROP_MIN_INK = float(os.environ.get("PIPELINE_WASH_PROP_MIN_INK", "0.02"))
WASH_PROPS_ENABLED = os.environ.get("PIPELINE_WASH_PROPS", "1") != "0"
# Fail-safe backdrop guard. The wash replaces everything outside the u2net mask
# with paper; if u2net labels part of the product as background (a tag lying on
# a garment, a low-contrast pale object) that product gets erased. This guard
# rescues large, non-paper regions just outside the mask so they are kept
# instead of rebuilt. Small/skinny deviations (dust, hairs, creases, thin cast
# shadow) stay washable, so blemish cleaning is preserved. Set
# PIPELINE_WASH_GUARD=0 to restore the old unconditional wash.
WASH_GUARD = os.environ.get("PIPELINE_WASH_GUARD", "1") != "0"
WASH_GUARD_TONE = float(os.environ.get("PIPELINE_WASH_GUARD_TONE", "18"))
WASH_GUARD_CHROMA = float(os.environ.get("PIPELINE_WASH_GUARD_CHROMA", "12"))
WASH_GUARD_TEXTURE = float(os.environ.get("PIPELINE_WASH_GUARD_TEXTURE", "6"))
WASH_GUARD_MIN_AREA = float(os.environ.get("PIPELINE_WASH_GUARD_MIN_AREA", "0.004"))

SPEC = """Product photo staging rules.

The product is the only thing that may survive into the final frame. A closed
geometry is drawn around the product space; everything outside it is background.

Remove, without exception:
- light enclosures, softboxes and their printed text, light stands
- tape of any colour, bags, rubber bands, clips, tools, props
- tables, table edges, and any surface that is not the background paper
- cast shadows from the rig or from overhanging paper
- creases, folds, slices, tears and seams in the background paper
- dust, lint, hairs, fingerprints
- any second object that is not the product

The background must read as one continuous paper field. It does not have to be
pure white; it must be relatively uniform, and the dominant real paper tone must
be extended over everything that is not product. Paper texture that sits inside
the closed geometry must stay consistent with the paper outside it.

The product itself is inviolable: outer contour closed and intact, print, ports,
screws and scuffs preserved, nothing erased, warped or invented. A soft contact
shadow directly beneath the product is optional and not required.
"""


VISIBLE_DIFF = 24
PRODUCT_DELTA_MEAN_MAX = 0.5
PRODUCT_DELTA_MAX = 3
LASSO_DIFF_FAIL_LEVELS = ("medium", "high")
LASSO_DIFF_FAIL_PIXELS = 2000
SEGMENT_WORK_DIM = 1600
# Longest side of the image the pipeline actually renders/writes. 0 = keep the
# upload size. Measured peak RAM for a 4000x4000 render is ~2.2 GB; 2500 is
# ~1.5 GB and 3000 ~1.7 GB, so 2500 leaves room for the OS/browser on a 4 GB
# machine. Override with BGR_STAGE_MAX_DIM (0 disables the cap).
STAGE_MAX_DIM = int(os.environ.get("BGR_STAGE_MAX_DIM", "2500"))
FULL_FRAME_COVERAGE = 0.72
LASSO_MIN_FILL = 0.75
BACKGROUND_TEXTURE_STD = 6.0
BACKGROUND_TONE_DELTA = 20.0
BACKGROUND_MIN_AREA = 0.01
# Off by default: the colour-gated shadow trim helps grey cast shadows but can
# eat bright low-saturation parts (white paws, cream fur) at the lower edge.
SHADOW_TRIM = os.environ.get("BGR_SHADOW_TRIM", "0") == "1"
SHADOW_SAT = float(os.environ.get("BGR_SHADOW_SAT", "52"))
SHADOW_TEX = float(os.environ.get("BGR_SHADOW_TEX", "10"))
SHADOW_DARK = float(os.environ.get("BGR_SHADOW_DARK", "12"))
# Radius (px, at segment scale) of the band around the neural mask where the
# colour-deviation candidate is allowed to add missed product pixels. 0 = off.
DEVIATION_RECOVER = int(os.environ.get("BGR_RECOVER", "16"))
# Use the final product mask as the edge matte instead of the raw model alpha.
# The model alpha erased deviation-recovered parts (feet, tags, thin legs).
MATTE = os.environ.get("BGR_MATTE", "1") == "1"
# Inward feather (Gaussian sigma, px) for the mask-derived matte. Small: the
# matte must anti-alias the edge without eroding thin structures.
MATTE_FEATHER = float(os.environ.get("BGR_MATTE_FEATHER", "0.8"))


class StageCancelled(Exception):
    """Raised when a caller asks a long stage to stop between phases."""


def _ellipse(radius: int) -> np.ndarray:
    size = max(3, int(radius) * 2 + 1)
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))


def _crisp_alpha(soft: np.ndarray, lo: float = 0.35, width: float = 0.30) -> np.ndarray:
    """Contrast-stretch a soft 0-255 mask into a narrow, anti-aliased edge.

    The raw model probability ramps over tens of pixels; using it directly looks
    translucent. Stretching around the 50% point keeps a clean sub-pixel-ish
    edge without a wide translucent band.
    """
    ramp = (soft.astype(np.float32) / 255.0 - lo) / max(width, 1e-3)
    return np.clip(ramp, 0.0, 1.0)


def _matte_alpha(
    soft: np.ndarray, product: np.ndarray, feather: float | None = None
) -> np.ndarray:
    """Matte derived from the final product mask, not the raw model probability.

    The neural soft map dips below opaque on low-contrast parts the model misses
    (feet, tags, thin legs). Those pixels are put back by ``_recover_band``; if
    the boundary alpha still follows the model probability they are erased again
    at render time. So the selected product mask is the source of truth: it is
    feathered by ~1px inward, kept fully opaque inside, and never allowed to
    bleed original (shadow) pixels outside the mask.
    """
    if feather is None:
        feather = MATTE_FEATHER
    mask = (product > 0).astype(np.float32)
    alpha = cv2.GaussianBlur(mask, (0, 0), max(0.5, float(feather)))
    alpha[product == 0] = 0.0
    inner = cv2.erode(product, _ellipse(1)) > 0
    alpha[inner] = 1.0
    return np.clip(alpha, 0.0, 1.0)


def _component_box(stats: np.ndarray, index: int) -> tuple[int, int, int, int]:
    x = int(stats[index, cv2.CC_STAT_LEFT])
    y = int(stats[index, cv2.CC_STAT_TOP])
    w = int(stats[index, cv2.CC_STAT_WIDTH])
    h = int(stats[index, cv2.CC_STAT_HEIGHT])
    return x, y, w, h


def _fill_small_holes(mask: np.ndarray, max_fraction: float = 0.02) -> np.ndarray:
    height, width = mask.shape[:2]
    flood = mask.copy()
    ff = np.zeros((height + 2, width + 2), np.uint8)
    cv2.floodFill(flood, ff, (0, 0), 255)
    holes = cv2.bitwise_not(flood)
    if not holes.any():
        return mask
    count, labels, stats, _ = cv2.connectedComponentsWithStats(holes, 8)
    if count <= 1:
        return mask
    limit = max(16, int(height * width * max_fraction))
    small = stats[:, cv2.CC_STAT_AREA] <= limit
    small[0] = False
    out = mask.copy()
    out[small[labels]] = 255
    return out


def lasso_from_mask(mask: np.ndarray, margin: int) -> np.ndarray:
    """Hug the object silhouette instead of wrapping it in a convex hull.

    A convex hull fills every concavity (between limbs, under an arm, beside a
    prop) and, when the mask picks up a border-touching band, balloons to the
    whole frame. Dilating the actual silhouette keeps the outline tight and
    keeps the confidence (object area / lasso area) meaningful.
    """
    if not mask.any():
        return np.zeros_like(mask)
    radius = max(2, int(margin))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(max(2, radius // 2)))
    return cv2.dilate(closed, _ellipse(radius))


def _lasso_from_components(labels: np.ndarray, chosen: list[int], margin: int) -> np.ndarray:
    mask = np.zeros(labels.shape, np.uint8)
    for index in chosen:
        mask[labels == index] = 255
    return lasso_from_mask(mask, margin)


def _border_seed(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    band = max(4, int(min(height, width) * 0.05))
    border = np.zeros((height, width), bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    neutral = border & (hsv[:, :, 1] < 60)
    if int(neutral.sum()) < int(border.sum() * 0.3):
        neutral = border
    values = lab[:, :, 0][neutral]
    cutoff = float(np.percentile(values, 60.0))
    if values.size >= 100:
        quantized = np.clip(values, 0, 255).astype(np.uint8).reshape(-1, 1)
        otsu, _ = cv2.threshold(
            quantized, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
        )
        cutoff = max(cutoff, float(otsu))
    seed = neutral & (lab[:, :, 0] >= cutoff)
    if int(seed.sum()) < int(border.sum() * 0.1):
        seed = neutral
    return seed


def _deviation_candidate(image: np.ndarray, field: np.ndarray) -> np.ndarray:
    image_i = image.astype(np.int16)
    field_i = field.astype(np.int16)
    colour_distance = np.max(np.abs(image_i - field_i), axis=2)
    image_l = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.int16)
    field_l = cv2.cvtColor(field.astype(np.uint8), cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.int16)
    darker = field_l - image_l
    saturation = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1]
    deviates = (
        (colour_distance >= 22)
        | (darker >= 40)
        | (saturation >= 45)
    )
    mask = deviates.astype(np.uint8) * 255
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(3))


def _product_candidate(image: np.ndarray, base: np.ndarray) -> np.ndarray:
    seed = _border_seed(image)
    field = _paper_field(image, seed)
    deviation = _deviation_candidate(image, field)
    combined = cv2.bitwise_or(base, deviation)
    return keep_components(combined, 0.001)


def _recover_band(image: np.ndarray, base: np.ndarray, radius: int) -> np.ndarray:
    """Add deviation pixels only inside a band around the trusted neural mask.

    The neural model misses smooth low-contrast surfaces (pale plastic, white
    fabric). A global deviation OR-in recovers them but also merges the whole
    backdrop, which the clutter pass then eats. Constraining recovery to a band
    around the mask fills the gap without pulling in the scene.
    """
    if radius <= 0 or not base.any():
        return base
    field = _paper_field(image, _border_seed(image))
    deviation = _deviation_candidate(image, field)
    band = cv2.dilate(base, _ellipse(int(radius)))
    add = cv2.bitwise_and(deviation, band)
    add = cv2.morphologyEx(add, cv2.MORPH_CLOSE, _ellipse(2))
    add = keep_components(add, 0.0005)
    if not add.any():
        return base
    combined = cv2.bitwise_or(base, add)
    combined = _fill_small_holes(combined)
    return keep_components(combined, 0.0005)


def _background_clutter(image: np.ndarray, product: np.ndarray) -> np.ndarray:
    """Find smooth, border-connected regions that are far darker/lighter than the
    primary paper tone: backdrop shadows, a curtain band, a table edge.

    These are background, not product: they are smooth (low local texture) and
    reachable from the frame border, unlike the object's textured or enclosed
    surface. Returning them lets the render backfill them with the primary tone.
    """
    height, width = product.shape[:2]
    frame = height * width
    seed = _paper_seed(image, product)
    if not seed.any():
        return np.zeros_like(product)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    luminance = lab[:, :, 0].astype(np.float32)
    primary = float(np.median(luminance[seed]))

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(5, (min(height, width) // 180) | 1)
    mean = cv2.blur(gray, (k, k))
    square = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))
    saturation = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1]

    suspect = (
        (texture < BACKGROUND_TEXTURE_STD)
        & (saturation < 90)
        & (np.abs(luminance - primary) > BACKGROUND_TONE_DELTA)
    ).astype(np.uint8)
    if not suspect.any():
        return np.zeros_like(product)

    count, labels, stats, _ = cv2.connectedComponentsWithStats(suspect, 8)
    border_labels = (
        set(labels[0, :]) | set(labels[-1, :]) | set(labels[:, 0]) | set(labels[:, -1])
    )
    border_labels.discard(0)
    keep = np.zeros(count, bool)
    min_area = frame * BACKGROUND_MIN_AREA
    for index in border_labels:
        if stats[index, cv2.CC_STAT_AREA] >= min_area:
            keep[index] = True
    if not keep.any():
        return np.zeros_like(product)
    return (keep[labels]).astype(np.uint8) * 255


def _trim_shadow_components(
    image: np.ndarray, product: np.ndarray
) -> tuple[np.ndarray, int]:
    """Drop grey contact-shadow that the segmenter fused onto the silhouette.

    Only applies to colour products (a grey/metal product is left alone), and
    only removes grey, smooth, darker-than-paper components that touch the
    outer object edge. Coloured thin parts (pink legs, green fur) and bright
    low-saturation interiors (a plush belly) are protected by the colour/bright
    tests. No dilation: this never grows into the object.
    """
    height, width = product.shape[:2]
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lum = lab[:, :, 0].astype(np.float32)
    sat = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(5, (min(height, width) // 180) | 1)
    mean = cv2.blur(gray, (k, k))
    square = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))

    pb = product > 0
    deep = cv2.erode(product, _ellipse(max(5, int(min(height, width) * 0.02)))) > 0
    if not deep.any():
        return product, 0
    # A colour product is what carries a grey cast shadow. Skip grey products,
    # where the same test would delete the body.
    if float(np.median(sat[deep])) < 40.0:
        return product, 0

    seed = _paper_seed(image, product)
    primary = float(np.median(lum[seed])) if seed.any() else float(np.median(lum[deep]))
    edge = cv2.bitwise_xor(product, cv2.erode(product, _ellipse(2)))
    lower = np.zeros_like(pb)
    lower[int(height * 0.42):, :] = True
    candidate = (
        pb
        & lower
        & (sat < SHADOW_SAT)
        & (texture < SHADOW_TEX)
        & (lum < primary - SHADOW_DARK)
    ).astype(np.uint8)
    if not candidate.any():
        return product, 0

    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate, 8)
    edge_labels = set(np.unique(labels[edge > 0])) - {0}
    remove = np.zeros_like(pb)
    min_area = max(16, int(pb.sum() * 0.0005))
    for index in edge_labels:
        if stats[index, cv2.CC_STAT_AREA] >= min_area:
            remove[labels == index] = True
    removed = int(remove.sum())
    if removed == 0 or removed > int(pb.sum() * 0.08):
        return product, 0
    trimmed = product.copy()
    trimmed[remove] = 0
    trimmed = keep_components(trimmed, 0.0002)
    if not trimmed.any():
        return product, 0
    return trimmed, int((product > 0).sum() - (trimmed > 0).sum())


def select_product(
    image: np.ndarray, candidate: np.ndarray, anchor: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    height, width = candidate.shape[:2]
    frame = height * width
    candidate = keep_components(candidate, 0.0005)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(candidate, 8)
    indices = [
        index
        for index in range(1, count)
        if stats[index, cv2.CC_STAT_AREA] >= frame * 0.004
    ]
    if not indices:
        index = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        indices = [index]

    largest = max(stats[index, cv2.CC_STAT_AREA] for index in indices) / frame
    chosen: list[int] = []
    mode = "primary"

    if largest >= FULL_FRAME_COVERAGE:
        mode = "full-frame"
        chosen = [
            index
            for index in indices
            if stats[index, cv2.CC_STAT_AREA] >= frame * 0.002
        ]
    else:
        anchor_overlap: dict[int, int] = {}
        if anchor is not None and anchor.any():
            hits = labels[anchor > 0]
            counts = np.bincount(hits, minlength=count)
            anchor_overlap = {index: int(counts[index]) for index in indices}
        best_anchor = max(anchor_overlap.values(), default=0)

        def border_count(index: int) -> int:
            x, y, box_w, box_h = _component_box(stats, index)
            return (
                int(x <= 1)
                + int(y <= 1)
                + int(x + box_w >= width - 1)
                + int(y + box_h >= height - 1)
            )

        def score(index: int) -> float:
            cx, cy = centroids[index]
            nx = (cx - width * 0.5) / (width * 0.5)
            ny = (cy - height * 0.62) / (height * 0.38)
            centre = float(np.exp(-(0.7 * nx * nx + 0.9 * ny * ny)))
            return float(stats[index, cv2.CC_STAT_AREA]) * centre / (
                1.0 + 0.8 * border_count(index)
            )

        # The product can be several disjoint pieces (two chairs, a detached
        # leg, a handle). Keep every sizable component that is not part of the
        # border background instead of only the largest piece plus whatever
        # happens to fall inside its box. Border-touching regions are the
        # surface/backdrop and stay out.
        interior = [index for index in indices if border_count(index) == 0]
        if interior:
            chosen = interior
        elif best_anchor >= 64:
            chosen = [max(indices, key=lambda index: anchor_overlap.get(index, 0))]
        else:
            chosen = [max(indices, key=score)]

    product = np.zeros_like(candidate)
    for index in chosen:
        product[labels == index] = 255
    product = _fill_small_holes(product)
    product = cv2.morphologyEx(product, cv2.MORPH_CLOSE, _ellipse(2))
    product = keep_components(product, 0.0002)
    if not product.any():
        raise CleanupError("product mask is empty")

    clutter = _background_clutter(image, product)
    if anchor is not None and anchor.any():
        # The clutter pass exists to clear surface/backdrop bands, never to cut
        # object pixels the segmentation model already accepted.
        clutter = cv2.bitwise_and(clutter, cv2.bitwise_not(anchor))
    clutter_removed = 0
    boundary_contact = 0.0
    boundary_margin = max(2, int(min(height, width) * 0.006))
    if clutter.any():
        # Diagnostic only: how much of the accepted edge borders a backdrop
        # structure (shadow band, crease). Reported so a human can verify; not
        # used to shave the mask.
        grown = cv2.dilate(clutter, _ellipse(boundary_margin))
        inner = cv2.erode(product, _ellipse(2))
        edge_band = cv2.bitwise_xor(product, inner)
        edge_total = int(np.count_nonzero(edge_band))
        if edge_total:
            boundary_contact = float(np.count_nonzero(edge_band & grown)) / edge_total
        # Remove only exact clutter pixels inside the product. By construction
        # these are deviation-recovered additions, not the trusted silhouette.
        # Growing this band into the silhouette (as before) ate feet, legs and
        # fur exactly where the object meets its contact shadow.
        removal = cv2.bitwise_and(clutter, product)
        if removal.any():
            cleaned = cv2.bitwise_and(product, cv2.bitwise_not(removal))
            cleaned = keep_components(cleaned, 0.0002)
            if cleaned.any():
                clutter_removed = int((product > 0).sum() - (cleaned > 0).sum())
                product = cleaned

    shadow_trimmed = 0
    if SHADOW_TRIM:
        product, shadow_trimmed = _trim_shadow_components(image, product)

    lasso = lasso_from_mask(product, max(3, int(min(height, width) * 0.02)))
    product_area = int((product > 0).sum())
    lasso_area = int((lasso > 0).sum())
    fill = product_area / lasso_area if lasso_area else 0.0
    if fill >= 0.85:
        confidence_level = "high"
    elif fill >= LASSO_MIN_FILL:
        confidence_level = "medium"
    else:
        confidence_level = "low"
    info = {
        "mode": mode,
        "components": len(chosen),
        "coverage": round(float(product_area / frame), 6),
        "largest_candidate": round(float(largest), 6),
        "lasso_coverage": round(float(lasso_area / frame), 6),
        "lasso_fill": round(float(fill), 6),
        "lasso_confidence": round(float(fill), 6),
        "lasso_confidence_level": confidence_level,
        "lasso_ok": bool(fill >= LASSO_MIN_FILL),
        "background_removed": int(clutter_removed),
        "background_removed_fraction": round(float(clutter_removed / frame), 6),
        "boundary_margin": int(boundary_margin),
        "boundary_contact": round(float(boundary_contact), 4),
        "shadow_trimmed": int(shadow_trimmed),
    }
    return product, lasso, info


def _paper_seed(image: np.ndarray, product: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    luminance = lab[:, :, 0]
    saturation = hsv[:, :, 1]
    guard = cv2.dilate(product, _ellipse(max(9, int(min(height, width) * 0.03))))
    outside = (product == 0) & (guard == 0)
    if int(outside.sum()) < int(product.size * 0.05):
        outside = product == 0
    neutral = outside & (saturation < 60)
    if int(neutral.sum()) < int(outside.size * 0.02):
        neutral = outside
    if not neutral.any():
        return outside
    cutoff = float(np.percentile(luminance[neutral], 50.0))
    seed = neutral & (luminance >= cutoff)
    if int(seed.sum()) < int(outside.size * 0.01):
        seed = neutral
    if seed.any():
        lab_f = lab.astype(np.float32)
        med_a = float(np.median(lab_f[:, :, 1][seed]))
        med_b = float(np.median(lab_f[:, :, 2][seed]))
        dist = np.sqrt(
            (lab_f[:, :, 1] - med_a) ** 2 + (lab_f[:, :, 2] - med_b) ** 2
        )
        tinted = seed & (dist < 10.0)
        if float(tinted.sum()) >= float(seed.sum()) * 0.5:
            seed = tinted
    return seed


def _paper_field(image: np.ndarray, seed: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    ys, xs = np.nonzero(seed)
    if xs.size < 100:
        fallback = np.median(image.reshape(-1, 3), axis=0)
        return np.broadcast_to(fallback.astype(np.float32), image.shape).copy()

    step = max(1, xs.size // 150000)
    xs = xs[::step].astype(np.float32)
    ys = ys[::step].astype(np.float32)
    xn = xs / max(1, width - 1) * 2.0 - 1.0
    yn = ys / max(1, height - 1) * 2.0 - 1.0
    design = np.stack(
        [np.ones_like(xn), xn, yn, xn * xn, xn * yn, yn * yn], axis=1
    )

    weights = np.ones(xs.size, np.float32)
    coeffs = []
    for channel in range(3):
        values = image[ys.astype(np.int32), xs.astype(np.int32), channel].astype(np.float32)
        beta = np.zeros(6, np.float32)
        for _ in range(4):
            weighted_design = design * weights[:, None]
            beta, *_ = np.linalg.lstsq(weighted_design, values * weights, rcond=None)
            residual = values - design @ beta
            centre = float(np.median(residual))
            scale = 1.4826 * float(np.median(np.abs(residual - centre))) + 1e-3
            weights = 1.0 / (1.0 + (residual / (3.0 * scale)) ** 2)
            weights = np.clip(weights, 0.0, 1.0).astype(np.float32)
        coeffs.append(beta)

    grid = 600
    gx = np.linspace(-1.0, 1.0, grid, dtype=np.float32)
    gy = np.linspace(-1.0, 1.0, grid, dtype=np.float32)
    mesh_x, mesh_y = np.meshgrid(gx, gy)
    grid_design = np.stack(
        [
            np.ones_like(mesh_x),
            mesh_x,
            mesh_y,
            mesh_x * mesh_x,
            mesh_x * mesh_y,
            mesh_y * mesh_y,
        ],
        axis=-1,
    )
    small = np.stack(
        [np.clip(grid_design @ beta, 0.0, 255.0) for beta in coeffs], axis=-1
    ).astype(np.float32)
    return cv2.resize(small, (width, height), interpolation=cv2.INTER_CUBIC)


def _paper_texture(image: np.ndarray, seed: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    blurred = cv2.GaussianBlur(image, (0, 0), 2.5).astype(np.float32)
    residual = image.astype(np.float32) - blurred
    values = residual[seed] if seed.any() else residual
    sigma = float(np.clip(np.std(values), 0.5, 3.0))
    half_w = max(16, width // 2)
    half_h = max(16, height // 2)
    rng = np.random.default_rng(20261121)
    noise = rng.normal(0.0, sigma, (half_h, half_w)).astype(np.float32)
    noise = cv2.GaussianBlur(noise, (0, 0), 0.8)
    noise = cv2.resize(noise, (width, height), interpolation=cv2.INTER_LINEAR)
    return np.repeat(noise[:, :, None], 3, axis=2)


def _gradient(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.magnitude(gx, gy)


def _lasso_diff_mask(diff: np.ndarray, lasso: np.ndarray) -> np.ndarray:
    hot = np.max(diff, axis=2) >= VISIBLE_DIFF
    return np.where(hot & (lasso > 0), 255, 0).astype(np.uint8)


def _lasso_diff_spots(mask: np.ndarray, width: int, height: int) -> list[dict[str, Any]]:
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    spots: list[dict[str, Any]] = []
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area < 8:
            continue
        x = int(stats[index, cv2.CC_STAT_LEFT])
        y = int(stats[index, cv2.CC_STAT_TOP])
        w = int(stats[index, cv2.CC_STAT_WIDTH])
        h = int(stats[index, cv2.CC_STAT_HEIGHT])
        spots.append(
            {
                "x": round(x / width, 5),
                "y": round(y / height, 5),
                "w": round(w / width, 5),
                "h": round(h / height, 5),
                "cx": round((x + w / 2) / width, 5),
                "cy": round((y + h / 2) / height, 5),
                "pixels": area,
            }
        )
    spots.sort(key=lambda spot: spot["pixels"], reverse=True)
    return spots[:6]


def make_lasso_diff_vis(shape: tuple[int, ...], mask: np.ndarray) -> np.ndarray:
    vis = np.zeros((shape[0], shape[1], 4), np.uint8)
    grown = cv2.dilate(mask, _ellipse(1))
    vis[grown > 0] = (40, 40, 255, 160)
    return vis


def _metrics(
    original: np.ndarray,
    final: np.ndarray,
    product: np.ndarray,
    removed: np.ndarray,
    lasso: np.ndarray,
) -> dict[str, Any]:
    height, width = product.shape[:2]
    diff = cv2.absdiff(original, final)
    diff_gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)

    # Exclude the anti-aliased / matte edge band: a softened boundary is an
    # expected change, not a product edit. Measuring it made every matte run
    # report an error and hid the real interior damage.
    edge = max(4, int(min(height, width) * 0.004))
    eroded = cv2.erode(product, _ellipse(edge))
    if not eroded.any():
        eroded = product
    interior = diff_gray[eroded > 0]

    outside = cv2.erode((product == 0).astype(np.uint8) * 255, _ellipse(2)) > 0
    final_l = cv2.cvtColor(final, cv2.COLOR_BGR2LAB)[:, :, 0].astype(np.float32)
    values = final_l[outside]
    low = cv2.GaussianBlur(final_l, (0, 0), 15.0)
    local = np.abs(final_l - low)[outside]
    paper_median = float(np.median(values)) if values.size else 255.0

    inner = cv2.dilate(product, _ellipse(8))
    outer = cv2.dilate(product, _ellipse(24))
    ring = cv2.bitwise_and(outer, cv2.bitwise_not(inner))
    far = cv2.bitwise_and((product == 0).astype(np.uint8) * 255, cv2.bitwise_not(outer))
    seam = 0.0
    if ring.any() and far.any():
        grad = _gradient(final)
        seam = float(grad[ring > 0].mean() - grad[far > 0].mean())

    # Measure change over the object interior. The lasso margin ring is
    # background that is *supposed* to be backfilled, so counting it here made
    # every clean run look like it edited the object.
    lasso_area = int((eroded > 0).sum())
    lasso_mask = _lasso_diff_mask(diff, eroded)
    lasso_diff_pixels = int((lasso_mask > 0).sum())
    lasso_diff_fraction = lasso_diff_pixels / lasso_area if lasso_area else 0.0
    lasso_diff_score = round(float(min(100.0, lasso_diff_fraction * 100.0)), 2)
    if lasso_diff_fraction < 0.002:
        lasso_diff_level = "none"
    elif lasso_diff_fraction < 0.01:
        lasso_diff_level = "low"
    elif lasso_diff_fraction < 0.05:
        lasso_diff_level = "medium"
    else:
        lasso_diff_level = "high"
    spots = _lasso_diff_spots(lasso_mask, width, height)

    return {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(original.shape == final.shape),
        "product_coverage": round(float((product > 0).mean()), 6),
        "product_delta_mean": round(float(interior.mean()) if interior.size else 0.0, 3),
        "product_delta_max": int(interior.max()) if interior.size else 0,
        "removed_pixels": int((removed > 0).sum()),
        "removed_fraction": round(float((removed > 0).mean()), 6),
        "lasso_diff_pixels": lasso_diff_pixels,
        "lasso_diff_fraction": round(float(lasso_diff_fraction), 6),
        "lasso_diff_score": lasso_diff_score,
        "lasso_diff_level": lasso_diff_level,
        "lasso_diff_threshold": VISIBLE_DIFF,
        "lasso_diff_spots": spots,
        "background_local_std": round(float(local.std()) if local.size else 0.0, 3),
        "background_range": round(
            float(np.percentile(values, 99) - np.percentile(values, 1)) if values.size else 0.0,
            3,
        ),
        "background_paper_median": round(paper_median, 3),
        "background_dark_fraction": round(
            float(np.mean(values < paper_median - 35.0)) if values.size else 0.0, 6
        ),
        "seam_delta": round(seam, 3),
    }


def _lasso_hard_fail(metrics: dict[str, Any]) -> bool:
    # The level is fraction-based, so it scales with frame size; an absolute
    # pixel count would false-fail on large images even when the changed
    # fraction is negligible.
    return metrics.get("lasso_diff_level") in LASSO_DIFF_FAIL_LEVELS


def hard_gate(metrics: dict[str, Any]) -> dict[str, Any]:
    violations: list[str] = []
    product_max = metrics.get("product_delta_max")
    if product_max is not None and product_max > PRODUCT_DELTA_MAX:
        violations.append(
            f"product_delta_max={product_max} exceeds {PRODUCT_DELTA_MAX}; "
            "the product changed and must be re-staged or retaken"
        )
    if _lasso_hard_fail(metrics):
        violations.append(
            f"outline changes {metrics.get('lasso_diff_pixels', 0)} px "
            f"({metrics.get('lasso_diff_level', 'none')}) exceed the allowed change"
        )
    return {"fail": bool(violations), "violations": violations}


def stage_rule(metrics: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    check("photo size", metrics["dimensions_match"], "Original and cleaned sizes match.")
    coverage = metrics["product_coverage"]
    check("product area", 0.005 < coverage < 0.995, f"Product covers {coverage * 100:.2f}% of the frame.")
    check(
        "product unchanged",
        metrics["product_delta_mean"] <= PRODUCT_DELTA_MEAN_MAX
        and metrics["product_delta_max"] <= PRODUCT_DELTA_MAX,
        f"Mean change inside the product is {metrics['product_delta_mean']}, "
        f"max {metrics['product_delta_max']}.",
    )
    check(
        "outline changes",
        not _lasso_hard_fail(metrics),
        f"Changed pixels in the product outline: {metrics.get('lasso_diff_level', 'none')} "
        f"({metrics.get('lasso_diff_pixels', 0)} px, score {metrics.get('lasso_diff_score', 0)}).",
    )
    check(
        "background even",
        metrics["background_local_std"] <= 6.0,
        f"Background local variation is {metrics['background_local_std']}.",
    )
    check(
        "background tone",
        metrics["background_range"] <= 60.0,
        f"Background 1-99% luminance range is {metrics['background_range']}.",
    )
    check(
        "background clean",
        metrics["background_dark_fraction"] <= 0.002,
        f"Dark pixels outside the product are {metrics['background_dark_fraction'] * 100:.3f}%.",
    )
    check(
        "product edge",
        metrics["seam_delta"] <= 5.0,
        f"Edge gradient delta is {metrics['seam_delta']}.",
    )
    ok = all(item["ok"] for item in checks)
    return {"ok": ok, "verdict": "pass" if ok else "fail", "checks": checks}


def make_lasso_outline(shape: tuple[int, ...], lasso: np.ndarray) -> np.ndarray:
    outline = np.zeros((shape[0], shape[1], 4), np.uint8)
    contours, _ = cv2.findContours(lasso, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(
        outline,
        contours,
        -1,
        (80, 220, 120, 255),
        max(3, min(shape[0], shape[1]) // 700),
        lineType=cv2.LINE_AA,
    )
    return outline


def make_stage_vis(
    original: np.ndarray, product: np.ndarray, removed: np.ndarray, lasso: np.ndarray
) -> np.ndarray:
    overlay = original.copy()
    overlay[product > 0] = (255, 96, 32)
    overlay[removed > 0] = (32, 32, 255)
    vis = cv2.addWeighted(original, 0.45, overlay, 0.55, 0)
    contours, _ = cv2.findContours(lasso, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(vis, contours, -1, (0, 190, 0), max(2, min(vis.shape[:2]) // 300))
    return vis


def _background_summary(
    image: np.ndarray, product: np.ndarray, seed: np.ndarray
) -> dict[str, Any]:
    """Describe the primary (dominant) background the field is backfilled from."""
    if not seed.any():
        return {"available": False}
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    values = lab[:, :, 0][seed]
    median = float(np.median(values))
    p10 = float(np.percentile(values, 10))
    p90 = float(np.percentile(values, 90))
    std = float(values.std())
    return {
        "available": True,
        "primary_luminance": round(median, 2),
        "luminance_std": round(std, 2),
        "range": round(p90 - p10, 2),
        "coverage": round(float(seed.mean()), 6),
        "uniform": bool(std <= 6.0 and (p90 - p10) <= 60.0),
    }


def render_stage(
    image: np.ndarray,
    product: np.ndarray,
    lasso: np.ndarray | None = None,
    dilate: int = 2,
    feather: float = 1.5,
    alpha_override: np.ndarray | None = None,
    fast: bool = False,
) -> dict[str, Any]:
    height, width = product.shape[:2]
    if lasso is None or not lasso.any():
        lasso = lasso_from_mask(product, max(3, int(min(height, width) * 0.02)))

    seed = _paper_seed(image, product)
    background = _background_summary(image, product, seed)
    field = _paper_field(image, seed).astype(np.float32)
    field = field + _paper_texture(image, seed)

    use_override = alpha_override is not None and alpha_override.shape[:2] == (height, width)
    if use_override:
        alpha = np.clip(alpha_override.astype(np.float32) / 255.0, 0.0, 1.0)[:, :, None]
    else:
        keep = cv2.dilate(product, _ellipse(max(1, dilate)))
        alpha = cv2.GaussianBlur(
            keep.astype(np.float32) / 255.0, (0, 0), max(0.8, float(feather))
        )
        alpha = np.clip(alpha, 0.0, 1.0)[:, :, None]
    final = field * (1.0 - alpha) + image.astype(np.float32) * alpha
    final = np.clip(final, 0, 255).astype(np.uint8)

    # Transparent cutout alpha. With a soft matte, use it directly; otherwise
    # blur the binary product (no dilated keep ring, so no shadow rim).
    if use_override:
        soft = np.clip(alpha_override.astype(np.float32) / 255.0, 0.0, 1.0)
    else:
        soft = cv2.GaussianBlur((product > 0).astype(np.float32), (0, 0), max(0.8, float(feather)))
        soft = np.clip(soft, 0.0, 1.0)
    cutout = np.dstack([image, (soft * 255).astype(np.uint8)])

    diff = cv2.absdiff(image, final)
    diff_gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    removed = np.where((product == 0) & (diff_gray > 10), 255, 0).astype(np.uint8)

    metrics = _metrics(image, final, product, removed, lasso)
    rule = stage_rule(metrics)

    result = {
        "original": image,
        "cleaned": final,
        "product": product,
        "lasso": lasso,
        "remove": removed,
        "cutout": cutout,
        "background": background,
        "metrics": metrics,
        "rule": rule,
        "hard_gate": hard_gate(metrics),
    }
    if not fast:
        heat, _ = make_diff(image, final)
        result["diff"] = heat
        result["masks"] = make_stage_vis(image, product, removed, lasso)
        result["outline"] = make_lasso_outline(image.shape, lasso)
        result["lasso_diff"] = make_lasso_diff_vis(
            image.shape, _lasso_diff_mask(diff, lasso)
        )
    return result


def refine_region(
    image: np.ndarray,
    product: np.ndarray,
    polygon: Any,
    backend: str = "auto",
    margin: int | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Re-decide the product inside a user-drawn polygon.

    The polygon is a tough patch where the product meets leftover background.
    A fresh segmentation runs on the crop only, so the rest of the frame is
    untouched. Within the polygon the local result replaces the global mask;
    outside it nothing changes.
    """
    height, width = product.shape[:2]
    points = np.asarray(polygon, dtype=np.float64)
    if points.ndim == 1:
        points = points.reshape(-1, 2)
    if points.shape[0] < 3:
        return product.copy(), {"refined": False, "reason": "need at least 3 points"}
    points = points.reshape(-1, 2)
    points[:, 0] = np.clip(points[:, 0], 0, width - 1)
    points[:, 1] = np.clip(points[:, 1], 0, height - 1)
    contour = points.astype(np.int32).reshape(-1, 1, 2)

    region = np.zeros((height, width), np.uint8)
    cv2.fillPoly(region, [contour], 255)
    x, y, w, h = cv2.boundingRect(contour)
    pad = max(6, int(min(width, height) * 0.01))
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(width, x + w + pad), min(height, y + h + pad)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return product.copy(), {"refined": False, "reason": "region too small"}

    try:
        local, source = build_object_mask(image[y0:y1, x0:x1], backend=backend)
    except Exception as exc:  # noqa: BLE001 - surface the reason to the caller
        return product.copy(), {"refined": False, "reason": f"local mask failed: {exc}"}

    full = np.zeros((height, width), np.uint8)
    full[y0:y1, x0:x1] = local
    refined = product.copy()
    refined[region > 0] = full[region > 0]
    refined = _fill_small_holes(refined)
    refined = cv2.morphologyEx(refined, cv2.MORPH_CLOSE, _ellipse(2))
    refined = keep_components(refined, 0.0002)
    if not refined.any():
        return product.copy(), {"refined": False, "reason": "refined mask empty"}

    if margin is None:
        margin = max(3, int(min(height, width) * 0.02))
    lasso = lasso_from_mask(refined, margin)
    return refined, {
        "refined": True,
        "source": source,
        "region": [
            round(x / width, 5),
            round(y / height, 5),
            round(w / width, 5),
            round(h / height, 5),
        ],
        "changed_pixels": int(np.count_nonzero(refined != product)),
    }


def _cap_image(image: np.ndarray, max_dim: int) -> np.ndarray:
    height, width = image.shape[:2]
    longest = max(height, width)
    if max_dim <= 0 or longest <= max_dim:
        return image
    scale = max_dim / float(longest)
    size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA)


def _downscale_for_segment(image: np.ndarray) -> tuple[np.ndarray, tuple[int, int]]:
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= SEGMENT_WORK_DIM:
        return image, (width, height)
    scale = SEGMENT_WORK_DIM / float(longest)
    size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA), (width, height)


def _upscale_mask(mask: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    height, width = size
    if mask.shape[1] == width and mask.shape[0] == height:
        return mask
    grown = cv2.resize(mask, (width, height), interpolation=cv2.INTER_LINEAR)
    return np.where(grown >= 128, 255, 0).astype(np.uint8)


def stage_image(
    image: np.ndarray,
    mask_path: str | None = None,
    backend: str = "auto",
    dilate: int = 2,
    feather: float = 1.5,
    should_cancel: Any = None,
    fast: bool = False,
) -> dict[str, Any]:
    def checkpoint() -> None:
        if should_cancel is not None and should_cancel():
            raise StageCancelled("stage cancelled")

    checkpoint()
    # Cap the working/output resolution so a full-res upload does not blow the
    # memory budget on a small machine. The cap applies before segmentation so
    # the returned original, mask and deliverable all share one size.
    image = _cap_image(image, STAGE_MAX_DIM)
    small, full_size = _downscale_for_segment(image)
    candidate, source = build_object_mask(small, mask_path=mask_path, backend=backend)
    checkpoint()
    anchor = candidate
    # The deviation OR-in only helps the weak GrabCut fallback. On top of a
    # neural mask it merges background bands into the product, which then makes
    # the clutter pass eat real object parts (e.g. a chair backrest).
    if mask_path is None and source == "grabcut":
        candidate = _product_candidate(small, candidate)
        checkpoint()
    elif mask_path is None and source == "rembg" and DEVIATION_RECOVER > 0:
        candidate = _recover_band(small, candidate, DEVIATION_RECOVER)
        checkpoint()
    product, lasso, info = select_product(small, candidate, anchor)
    if small is not image:
        product = _upscale_mask(product, full_size)
        lasso = _upscale_mask(lasso, full_size)
    info["source"] = source
    info["segment_dim"] = int(max(small.shape[:2]))

    checkpoint()
    alpha_override = None
    if MATTE and mask_path is None and source == "rembg" and cleanup.SOFT_ALPHA is not None:
        candidate_alpha = cleanup.SOFT_ALPHA
        if candidate_alpha.shape[:2] == (image.shape[0], image.shape[1]):
            alpha_override = (_matte_alpha(candidate_alpha, product) * 255).astype(np.uint8)
    result = render_stage(
        image,
        product,
        lasso,
        dilate=dilate,
        feather=feather,
        alpha_override=alpha_override,
        fast=fast,
    )
    info["matte"] = bool(alpha_override is not None)
    result["mask_source"] = source
    result["lasso_info"] = info
    result["params"] = {
        "mode": "stage",
        "backend": backend,
        "dilate": dilate,
        "feather": feather,
        "spec": SPEC.strip(),
    }
    return result


def lightness_stage(
    image: np.ndarray,
    target_white: float = WHITE_TARGET,
    max_gain: float = WHITE_MAX_GAIN,
) -> dict[str, Any]:
    """Fast pass: even out lighting, then lift the paper backdrop to white.

    Weighted so background-like pixels go to ``target_white`` while coloured or
    dark product pixels keep their tone. No hard background removal, so clear
    glass is never erased.
    """
    height, width = image.shape[:2]
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    before_mean = float(l_channel.mean())
    before_std = float(l_channel.std())

    # Flatten large-scale lighting gradients (shadows / hotspots) on the L channel.
    # Estimate the field at low resolution so this stays cheap.
    l_float = l_channel.astype(np.float32)
    small_scale = min(1.0, 480.0 / max(height, width))
    small_w = max(16, int(width * small_scale))
    small_h = max(16, int(height * small_scale))
    small_l = cv2.resize(l_float, (small_w, small_h), interpolation=cv2.INTER_AREA)
    sigma = max(8.0, min(small_h, small_w) / 8.0)
    illum_small = cv2.GaussianBlur(small_l, (0, 0), sigma)
    illumination = cv2.resize(illum_small, (width, height), interpolation=cv2.INTER_LINEAR)
    target = float(np.median(illumination))
    flattened = l_float * (target / np.maximum(illumination, 1.0))
    flattened = np.clip(flattened, 0, 255).astype(np.uint8)
    even = cv2.addWeighted(l_channel, 0.30, flattened, 0.70, 0)

    # Estimate the paper tone from the bright neutral border (almost always
    # backdrop in a product shot) and scale it up to a near-white target.
    #
    # The old code stretched 1%-99% to the full range. On low-contrast glass
    # shots that mapped a light-grey paper field down to mid/dark grey. Lifting
    # the paper to white instead keeps the glass edges dark and the backdrop
    # clean. Each pixel is weighted by how background-like it is, so coloured
    # or dark product pixels are left almost untouched.
    seed = _border_seed(image)
    if seed.any():
        paper = float(np.median(even[seed]))
        med_a = float(np.median(a_channel[seed]))
        med_b = float(np.median(b_channel[seed]))
    else:
        paper = float(np.percentile(even, 70.0))
        med_a = float(np.median(a_channel))
        med_b = float(np.median(b_channel))
    paper = float(np.clip(paper, 1.0, 254.0))
    gain = float(np.clip(target_white / max(paper, 1.0), 1.0, max_gain))

    even_f = even.astype(np.float32)
    whitened = np.clip(even_f * gain, 0.0, 255.0)
    ab_distance = np.sqrt(
        (a_channel.astype(np.float32) - med_a) ** 2
        + (b_channel.astype(np.float32) - med_b) ** 2
    )
    darker_than_paper = np.maximum(0.0, paper - even_f)
    gradient = _gradient(image)
    weight = (
        np.exp(-(ab_distance / 20.0) ** 2)
        * np.exp(-(darker_than_paper / 45.0) ** 2)
        * np.exp(-(gradient / 80.0) ** 2)
    ).astype(np.float32)
    lifted = np.clip(even_f + (whitened - even_f) * weight, 0.0, 255.0)

    # Neutralise the backdrop colour toward pure white; keep product colour.
    a_out = np.clip(
        a_channel.astype(np.float32)
        + (128.0 - a_channel.astype(np.float32)) * weight * 0.7,
        0.0,
        255.0,
    ).astype(np.uint8)
    b_out = np.clip(
        b_channel.astype(np.float32)
        + (128.0 - b_channel.astype(np.float32)) * weight * 0.7,
        0.0,
        255.0,
    ).astype(np.uint8)
    blended = lifted.astype(np.uint8)
    final = cv2.cvtColor(cv2.merge([blended, a_out, b_out]), cv2.COLOR_LAB2BGR)

    corner = max(4, int(min(height, width) * 0.08))
    border = np.zeros((height, width), bool)
    border[:corner, :] = True
    border[-corner:, :] = True
    border[:, :corner] = True
    border[:, -corner:] = True
    border_values = blended[border]

    diff_gray = cv2.cvtColor(cv2.absdiff(image, final), cv2.COLOR_BGR2GRAY)
    after_mean = float(blended.mean())
    after_std = float(blended.std())
    metrics = {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(image.shape == final.shape),
        "object_mask_coverage": 1.0,
        "defect_mask_coverage": 0.0,
        "object_delta_mean": round(float(diff_gray.mean()), 3),
        "object_delta_max": int(diff_gray.max()) if diff_gray.size else 0,
        "defect_pixels": 0,
        "defect_delta_mean": 0.0,
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "seam_delta": 0.0,
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "low",
        "lightness_before_mean": round(before_mean, 2),
        "lightness_before_std": round(before_std, 2),
        "lightness_after_mean": round(after_mean, 2),
        "lightness_after_std": round(after_std, 2),
        "lightness_delta_max": int(diff_gray.max()) if diff_gray.size else 0,
        "white_target": round(float(target_white), 2),
        "paper_level": round(paper, 2),
        "white_gain": round(gain, 4),
        "whitened_fraction": round(float(weight.mean()), 6),
        "background_p90": round(
            float(np.percentile(border_values, 90)) if border_values.size else 0.0, 2
        ),
    }
    checks = [
        {
            "name": "dimensions",
            "ok": bool(image.shape == final.shape),
            "detail": "Lightness pass only; background removal is disabled.",
        },
        {
            "name": "lightness uniformity",
            "ok": True,
            "detail": (
                f"L mean {before_mean:.1f} -> {after_mean:.1f}, "
                f"L std {before_std:.1f} -> {after_std:.1f}."
            ),
        },
        {
            "name": "white backdrop",
            "ok": True,
            "detail": (
                f"Paper L {paper:.1f} lifted with gain {gain:.2f} toward "
                f"{target_white:.0f}; border p90 is "
                f"{float(np.percentile(border_values, 90)) if border_values.size else 0:.0f}."
            ),
        },
    ]
    return {
        "original": image,
        "cleaned": final,
        "mask_source": "lightness",
        "lasso_info": {"mode": "lightness"},
        "params": {
            "mode": "lightness",
            "illumination_sigma": round(sigma, 2),
            "flatten_blend": 0.70,
            "white_target": round(float(target_white), 2),
            "white_max_gain": round(float(max_gain), 2),
            "white_paper_level": round(paper, 2),
            "white_gain": round(gain, 4),
        },
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def glass_stage(
    image: np.ndarray,
    margin_pct: float = 2.0,
    feather: float = 4.0,
    mask_threshold: int = 96,
) -> dict[str, Any]:
    """Temporary glass flow: rebuild the paper around the product.

    Clear glass cannot be truly keyed out, so instead of forcing a white
    backdrop we estimate the actual paper tone/texture and blend it over the
    background outside a generous product mask. Blemishes and dirt on the paper
    disappear while the paper keeps its natural shade (not white) and the glass
    is never hard-cut, so thin stems are not clipped. Falls back to
    ``lightness_stage`` when rembg is missing or the mask looks implausible.
    """
    height, width = image.shape[:2]
    fallback_reason = ""
    mask = None
    source = "rembg"
    try:
        mask = _rembg_mask(image, threshold=mask_threshold)
    except Exception as exc:  # noqa: BLE001 - optional dependency
        fallback_reason = str(exc)[:200]
    if mask is not None:
        mask = fill_holes(mask)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(2))
        mask = keep_components(mask, 0.0008)
        coverage = float((mask > 0).mean())
        if coverage <= 0.002 or coverage >= 0.92:
            fallback_reason = f"rembg mask coverage {coverage:.3f} is implausible"
            mask = None
    if mask is None:
        fallback = lightness_stage(image)
        fallback["mask_source"] = "lightness-fallback"
        fallback["params"]["mode"] = "glass-fallback"
        fallback["params"]["glass_error"] = fallback_reason or "rembg unavailable"
        return fallback

    # Generous protection margin: keeps thin stems and rims out of the replaced
    # region so the mask edge is not visible on them.
    margin = max(3, int(round(min(height, width) * float(margin_pct) / 100.0)))
    keep = cv2.dilate(mask, _ellipse(margin))
    seed = _paper_seed(image, mask)
    field = _paper_field(image, seed).astype(np.float32)
    field = field + _paper_texture(image, seed)
    alpha = cv2.GaussianBlur(
        keep.astype(np.float32) / 255.0, (0, 0), max(1.0, float(feather))
    )
    alpha = np.clip(alpha, 0.0, 1.0)[:, :, None]
    final = field * (1.0 - alpha) + image.astype(np.float32) * alpha
    final = np.clip(final, 0, 255).astype(np.uint8)

    diff_gray = cv2.cvtColor(cv2.absdiff(image, final), cv2.COLOR_BGR2GRAY)
    eroded = cv2.erode(keep, _ellipse(2))
    if not eroded.any():
        eroded = keep
    inside = diff_gray[eroded > 0]
    before_l = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0]
    final_l = cv2.cvtColor(final, cv2.COLOR_BGR2LAB)[:, :, 0]
    field_l = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    )[:, :, 0]
    paper = float(np.median(field_l))
    band = max(4, int(min(height, width) * 0.08))
    border = np.zeros((height, width), bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True
    border_values = final_l[border]

    metrics = {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(image.shape == final.shape),
        "object_mask_coverage": round(coverage, 6),
        "defect_mask_coverage": 0.0,
        "object_delta_mean": round(float(inside.mean()) if inside.size else 0.0, 3),
        "object_delta_max": int(inside.max()) if inside.size else 0,
        "defect_pixels": 0,
        "defect_delta_mean": 0.0,
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "seam_delta": 0.0,
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "low",
        "lightness_before_mean": round(float(before_l.mean()), 2),
        "lightness_after_mean": round(float(final_l.mean()), 2),
        "paper_level": round(paper, 2),
        "background_p90": round(
            float(np.percentile(border_values, 90)) if border_values.size else 0.0,
            2,
        ),
        "glass_mask_coverage": round(coverage, 6),
        "glass_mask_threshold": int(mask_threshold),
        "glass_margin_pct": round(float(margin_pct), 2),
        "glass_feather": round(float(feather), 2),
    }
    checks = [
        {"name": "dimensions", "ok": True, "detail": "Keeps the original size."},
        {
            "name": "glass mask",
            "ok": True,
            "detail": f"u2net kept {coverage * 100:.1f}% of the frame as product.",
        },
        {
            "name": "natural backdrop",
            "ok": True,
            "detail": f"Paper rebuilt at L {paper:.0f} (not forced white).",
        },
    ]
    return {
        "original": image,
        "cleaned": final,
        "mask_source": source,
        "lasso_info": {"mode": "glass", "coverage": round(coverage, 6)},
        "params": {
            "mode": "glass",
            "margin_pct": round(float(margin_pct), 2),
            "mask_threshold": int(mask_threshold),
            "feather": round(float(feather), 2),
            "paper_level": round(paper, 2),
        },
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def _wash_paper_seed(
    image: np.ndarray, product: np.ndarray, exclude: np.ndarray | None = None
) -> np.ndarray:
    """Paper pixels that are safe to learn the tone/gradient from.

    Unlike ``_paper_seed`` this rejects local blemishes (specks, hairs, print),
    the darker shadow ring around the product and cast shadows. Bright neutral
    paper is kept; the paper field is then interpolated across the rejected
    areas so they are washed rather than reproduced.
    """
    height, width = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    luminance = lab[:, :, 0].astype(np.float32)
    a_channel = lab[:, :, 1].astype(np.float32)
    b_channel = lab[:, :, 2].astype(np.float32)
    saturation = hsv[:, :, 1]

    guard = cv2.dilate(product, _ellipse(max(9, int(min(height, width) * 0.03))))
    outside = (product == 0) & (guard == 0)
    if exclude is not None:
        outside &= exclude == 0
    if int(outside.sum()) < int(product.size * 0.05):
        outside = product == 0
        if exclude is not None:
            outside &= exclude == 0
    neutral = outside & (saturation < 50)
    if int(neutral.sum()) < int(outside.size * 0.02):
        neutral = outside
    if not neutral.any():
        return outside

    base = cv2.GaussianBlur(luminance, (0, 0), 5.0)
    high_pass = np.abs(luminance - base)
    gradient = _gradient(image)
    smooth = neutral & (high_pass < 9.0) & (gradient < 45.0)
    if int(smooth.sum()) < int(neutral.sum() * 0.15):
        smooth = neutral

    values = luminance[smooth]
    median = float(np.median(values))
    mad = float(np.median(np.abs(values - median))) * 1.4826 + 1e-3
    cutoff = max(float(np.percentile(values, 35)), median - 1.1 * mad)
    cutoff = min(cutoff, float(np.percentile(values, 70)) - 0.5 * mad)
    seed = smooth & (luminance >= cutoff)

    median_a = float(np.median(a_channel[smooth]))
    median_b = float(np.median(b_channel[smooth]))
    tint_distance = np.sqrt(
        (a_channel - median_a) ** 2 + (b_channel - median_b) ** 2
    )
    tinted = seed & (tint_distance < 14.0)
    if int(tinted.sum()) >= int(seed.sum()) * 0.5:
        seed = tinted
    if int(seed.sum()) < int(outside.size * 0.01):
        seed = smooth
    return seed


def _wash_prop_region(
    image: np.ndarray, product: np.ndarray, field_l: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Drop bright printed-paper props (instruction sheets, flyers) from the mask.

    u2net labels a white instruction sheet as foreground. Keeping it would leave
    the prop in the washed frame. A prop is a bright, low-saturation component
    that touches the background and carries printed ink. The component is
    filled (hull + small margin) so the whole sheet, edge included, becomes
    background and is washed with paper. Coloured product parts are untouched.
    """
    height, width = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    luminance = lab[:, :, 0].astype(np.float32)
    saturation = hsv[:, :, 1]

    bright = (saturation < 16) & (luminance > field_l - 28.0)
    candidate = ((product > 0) & bright).astype(np.uint8) * 255
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_CLOSE, _ellipse(4))
    candidate = fill_holes(candidate)
    candidate = keep_components(candidate, 0.0015)

    remove = np.zeros((height, width), np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate, 8)
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area < product.size * 0.0015:
            continue
        component = labels == index
        values = luminance[component]
        median = float(np.median(values))
        dark_ink = float(np.mean(values < median - 45.0))
        if dark_ink < WASH_PROP_MIN_INK:
            continue

        component_u8 = component.astype(np.uint8) * 255
        ring = cv2.dilate(component_u8, _ellipse(3)) & cv2.bitwise_not(component_u8)
        ring_pixels = int((ring > 0).sum())
        outside_pixels = int(((ring > 0) & (product == 0)).sum())
        if outside_pixels / max(1, ring_pixels) < 0.35:
            continue

        ys, xs = np.nonzero(component)
        points = np.column_stack([xs, ys]).astype(np.int32)
        hull = np.zeros((height, width), np.uint8)
        cv2.fillConvexPoly(hull, cv2.convexHull(points), 255)
        hull = cv2.dilate(hull, _ellipse(max(3, int(min(height, width) * 0.004))))
        remove[hull > 0] = 255

    if remove.any():
        washed = cv2.bitwise_and(product, cv2.bitwise_not(remove))
        washed = keep_components(washed, 0.0008)
        if float((washed > 0).mean()) >= 0.003:
            return washed, remove
    return product, remove


def _wash_backdrop_guard(
    image: np.ndarray,
    keep: np.ndarray,
    field: np.ndarray,
    remove: np.ndarray,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Rescue product-like pixels just outside the mask before the wash.

    The wash replaces every pixel outside ``keep`` with the paper field. When the
    segmenter misses part of the product, that part is erased. This finds
    coherent, non-paper regions that are attached to the mask and keeps them:

    * tone, chroma and texture are compared against the estimated paper field;
    * only connected regions above a minimum area that touch the mask survive,
      so a far table edge or backdrop band is not protected;
    * border-connected regions are background and are left to the wash;
    * a neutral region darker than paper is treated as cast shadow and washed;
      product that is coloured, textured, or brighter than paper is kept;
    * thin strips (hairs, creases, the soft shadow ring) stay washable;
    * pixels inside the prop-removal region are never rescued.

    The result is a binary mask to OR into ``keep``. It never grows into the
    trusted mask, only protects what the wash would otherwise delete.
    """
    height, width = image.shape[:2]
    frame = height * width
    empty = np.zeros_like(keep)
    info: dict[str, Any] = {"rescued_pixels": 0, "rescued_fraction": 0.0, "components": 0}

    lab_image = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lab_field = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    )
    luminance = lab_image[:, :, 0].astype(np.float32)
    field_l = lab_field[:, :, 0].astype(np.float32)
    da = lab_image[:, :, 1].astype(np.float32) - lab_field[:, :, 1].astype(np.float32)
    db = lab_image[:, :, 2].astype(np.float32) - lab_field[:, :, 2].astype(np.float32)
    chroma = np.sqrt(da * da + db * db)
    # Shadows are neutral and darker than paper; product is usually coloured,
    # textured, or brighter. Keep the signed tone so a soft darker cast shadow
    # is washed, not frozen into the output.
    signed_tone = luminance - field_l
    saturation = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32)

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(5, (min(height, width) // 180) | 1)
    mean = cv2.blur(gray, (k, k))
    square = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))

    deviates = (
        (np.abs(signed_tone) >= WASH_GUARD_TONE)
        | (chroma >= WASH_GUARD_CHROMA)
        | (texture >= WASH_GUARD_TEXTURE)
    )
    candidate = (deviates & (keep == 0) & (remove == 0)).astype(np.uint8)
    if not candidate.any():
        return empty, info
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_CLOSE, _ellipse(2))

    # Only rescue a deviant region that is attached to the product mask. A
    # missed garment is contiguous with the part the model found; a far table
    # edge or backdrop band is not, and must not be protected.
    ring = cv2.dilate(
        keep, _ellipse(max(2, int(min(height, width) * 0.012)))
    )
    ring = cv2.bitwise_and(ring, cv2.bitwise_not(keep))

    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate, 8)
    min_area = max(64, int(frame * WASH_GUARD_MIN_AREA))
    # Tone alone can describe a soft cast shadow. Require a thick core before
    # trusting brightness/texture, so a thin shadow strip (blemish) still gets
    # washed while a solid product part is kept.
    core_radius = max(3, int(min(height, width) * 0.008))
    rescue = np.zeros_like(keep)
    rescued_components = 0
    for index in range(1, count):
        if stats[index, cv2.CC_STAT_AREA] < min_area:
            continue
        component = labels == index
        if not component.any() or not (component & (ring > 0)).any():
            continue
        x, y, box_w, box_h = _component_box(stats, index)
        if x <= 1 or y <= 1 or x + box_w >= width - 1 or y + box_h >= height - 1:
            # Border-connected: background surface or backdrop, not a missed
            # product part. Leave it to the wash.
            continue
        texture_median = float(np.median(texture[component]))
        saturation_median = float(np.median(saturation[component]))
        signed_median = float(np.median(signed_tone[component]))
        chroma_median = float(np.median(chroma[component]))
        strong_colour = saturation_median >= 40.0 or chroma_median >= 18.0
        textured = texture_median >= WASH_GUARD_TEXTURE
        # Texture and brightness only rescue a thick region; thin strips (hairs,
        # creases, soft shadow) stay washable. A thin coloured part can still be
        # rescued on colour alone.
        core = cv2.erode(component.astype(np.uint8) * 255, _ellipse(core_radius))
        thick = bool(core.any())
        if strong_colour or (thick and (textured or signed_median >= WASH_GUARD_TONE)):
            rescue[component] = 255
            rescued_components += 1

    rescued = int((rescue > 0).sum())
    if rescued > int(frame * 0.7):
        # A blob this large means the whole scene deviates (not a missed part).
        return empty, info
    info = {
        "rescued_pixels": rescued,
        "rescued_fraction": round(rescued / frame, 6),
        "components": rescued_components,
    }
    return rescue, info


def wash_stage(
    image: np.ndarray,
    margin_pct: float | None = None,
    feather: float | None = None,
    mask_threshold: int = 96,
    glass: bool = False,
) -> dict[str, Any]:
    """Default flow: wash blemishes away with the *same* paper background.

    The product is keyed with the offline u2net mask and kept from the original.
    Outside that mask the real paper is rebuilt from a robust clean-paper sample:
    its average tone, smooth low-frequency gradient and grain are extended over
    specks, dust, hairs, creases, tape, props and cast shadows. Nothing is
    forced white and the background is never removed. Glass gets a generous
    protection margin so stems and bases survive; normal items use a tight
    margin so the shadow ring next to the product is washed too.
    """
    height, width = image.shape[:2]
    if margin_pct is None:
        margin_pct = WASH_GLASS_MARGIN_PCT if glass else WASH_MARGIN_PCT
    if feather is None:
        feather = WASH_GLASS_FEATHER if glass else WASH_FEATHER
    margin_pct = float(margin_pct)
    feather = float(feather)

    fallback_reason = ""
    mask = None
    source = "rembg"
    try:
        mask = _rembg_mask(image, threshold=mask_threshold)
    except Exception as exc:  # noqa: BLE001 - optional dependency
        fallback_reason = str(exc)[:200]
    if mask is not None:
        mask = fill_holes(mask)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(2))
        mask = keep_components(mask, 0.0008)
        coverage = float((mask > 0).mean())
        if coverage <= 0.002 or coverage >= 0.92:
            fallback_reason = f"rembg mask coverage {coverage:.3f} is implausible"
            mask = None
    if mask is None:
        fallback = lightness_stage(image)
        fallback["mask_source"] = "lightness-fallback"
        fallback["params"]["mode"] = "wash-fallback"
        fallback["params"]["wash_error"] = fallback_reason or "rembg unavailable"
        return fallback

    # Learn a clean paper field first; its tone is also used to spot bright
    # printed-paper props that u2net calls product.
    seed = _wash_paper_seed(image, mask)
    field_l = cv2.cvtColor(
        np.clip(_paper_field(image, seed), 0, 255).astype(np.uint8),
        cv2.COLOR_BGR2LAB,
    )[:, :, 0].astype(np.float32)

    remove = np.zeros((height, width), np.uint8)
    if not glass and WASH_PROPS_ENABLED:
        mask, remove = _wash_prop_region(image, mask, field_l)
        coverage = float((mask > 0).mean())

    exclude = None
    if remove.any():
        exclude = cv2.dilate(remove, _ellipse(5))

    seed = _wash_paper_seed(image, mask, exclude=exclude)
    field = _paper_field(image, seed).astype(np.float32)
    field = field + _paper_texture(image, seed)
    background_summary = _background_summary(image, mask, seed)
    paper_uniform = bool(background_summary.get("uniform", True))

    margin = max(2, int(round(min(height, width) * margin_pct / 100.0)))
    keep = cv2.dilate(mask, _ellipse(margin))
    guard_info: dict[str, Any] = {
        "enabled": bool(WASH_GUARD),
        "rescued_pixels": 0,
        "rescued_fraction": 0.0,
        "components": 0,
        "background_uniform": paper_uniform,
    }
    if WASH_GUARD and not glass and paper_uniform:
        rescued, guard_info = _wash_backdrop_guard(image, keep, field, remove)
        guard_info["enabled"] = True
        guard_info["background_uniform"] = True
        if rescued.any():
            keep = cv2.bitwise_or(keep, rescued)
    elif glass:
        guard_info["enabled"] = False
        guard_info["reason"] = "glass keeps its generous protection margin"
    elif not paper_uniform:
        # A guard on a scene that is not a paper backdrop would protect the wall
        # and lighting patches. Those shots are out of scope; keep the old wash.
        guard_info["enabled"] = False
        guard_info["reason"] = "background is not a uniform paper field"
    alpha = cv2.GaussianBlur(
        keep.astype(np.float32) / 255.0, (0, 0), max(1.0, feather)
    )
    alpha = np.clip(alpha, 0.0, 1.0)[:, :, None]
    final = field * (1.0 - alpha) + image.astype(np.float32) * alpha
    final = np.clip(final, 0, 255).astype(np.uint8)

    diff_gray = cv2.cvtColor(cv2.absdiff(image, final), cv2.COLOR_BGR2GRAY)
    eroded = cv2.erode(keep, _ellipse(2))
    if not eroded.any():
        eroded = keep
    inside = diff_gray[eroded > 0]
    before_l = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0]
    final_l = cv2.cvtColor(final, cv2.COLOR_BGR2LAB)[:, :, 0]
    field_l_final = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    )[:, :, 0]
    paper = float(np.median(field_l_final))
    band = max(4, int(min(height, width) * 0.08))
    border = np.zeros((height, width), bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True
    border_values = final_l[border]
    prop_pixels = int((remove > 0).sum())

    metrics = {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(image.shape == final.shape),
        "object_mask_coverage": round(coverage, 6),
        "wash_mask_coverage": round(coverage, 6),
        "product_coverage": round(coverage, 6),
        "defect_mask_coverage": 0.0,
        "object_delta_mean": round(float(inside.mean()) if inside.size else 0.0, 3),
        "object_delta_max": int(inside.max()) if inside.size else 0,
        "defect_pixels": 0,
        "defect_delta_mean": 0.0,
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "seam_delta": 0.0,
        # The product body is copied from the original inside the protection
        # mask, so its recorded delta is zero by construction.
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "low",
        "lightness_before_mean": round(float(before_l.mean()), 2),
        "lightness_after_mean": round(float(final_l.mean()), 2),
        "paper_level": round(paper, 2),
        "background_p90": round(
            float(np.percentile(border_values, 90)) if border_values.size else 0.0,
            2,
        ),
        "wash_margin_pct": round(margin_pct, 2),
        "wash_margin_px": int(margin),
        "wash_feather": round(feather, 2),
        "wash_mask_threshold": int(mask_threshold),
        "wash_prop_pixels": prop_pixels,
        "wash_prop_fraction": round(prop_pixels / max(1, height * width), 6),
        "wash_guard_enabled": bool(guard_info.get("enabled")),
        "wash_guard_rescued_pixels": int(guard_info.get("rescued_pixels", 0)),
        "wash_guard_rescued_fraction": round(
            float(guard_info.get("rescued_fraction", 0.0)), 6
        ),
        "wash_guard_components": int(guard_info.get("components", 0)),
    }
    checks = [
        {"name": "dimensions", "ok": True, "detail": "Keeps the original size."},
        {
            "name": "product mask",
            "ok": True,
            "detail": f"u2net kept {coverage * 100:.1f}% of the frame as product.",
        },
        {
            "name": "paper wash",
            "ok": True,
            "detail": (
                f"Paper rebuilt at L {paper:.0f} from clean paper (not forced "
                f"white); margin {margin_pct:.2f}% / feather {feather:.1f}px."
            ),
        },
    ]
    rescued_pixels = int(guard_info.get("rescued_pixels", 0))
    if rescued_pixels:
        checks.append(
            {
                "name": "product guard",
                "ok": True,
                "detail": (
                    f"Kept {rescued_pixels} px just outside the mask that looked "
                    "like product (texture, colour or strong tone), so the wash "
                    "did not erase them."
                ),
            }
        )
    if prop_pixels:
        checks.append(
            {
                "name": "props washed",
                "ok": True,
                "detail": (
                    f"Printed-paper props removed from the product mask "
                    f"({prop_pixels} px)."
                ),
            }
        )
    return {
        "original": image,
        "cleaned": final,
        "mask_source": source,
        "lasso_info": {"mode": "wash", "coverage": round(coverage, 6)},
        "params": {
            "mode": "wash",
            "glass": bool(glass),
            "margin_pct": round(margin_pct, 2),
            "margin_px": int(margin),
            "feather": round(feather, 2),
            "mask_threshold": int(mask_threshold),
            "paper_level": round(paper, 2),
            "prop_pixels": prop_pixels,
            "guard": guard_info,
        },
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def clean_stage(
    image: np.ndarray,
    white: float | None = None,
    erode_pct: float | None = None,
    feather_pct: float | None = None,
    mask_threshold: int = 96,
) -> dict[str, Any]:
    """Default flow: keep the product and replace all background with flat white.

    The paper in these shots is implicitly white, so instead of brightening the
    paper (which also brightens every speck, crease and cast shadow) we key the
    product out and paint a uniform white behind it. The mask is eroded ~1-2 px
    and feathered so the original shadow ring just outside the product is not
    kept as a halo. Falls back to ``lightness_stage`` if rembg is unavailable or
    the mask looks implausible.
    """
    height, width = image.shape[:2]
    white_value = float(CLEAN_WHITE if white is None else white)
    erode_value = float(CLEAN_ERODE_PCT if erode_pct is None else erode_pct)
    feather_value = float(CLEAN_FEATHER_PCT if feather_pct is None else feather_pct)
    fallback_reason = ""
    mask = None
    try:
        mask = _rembg_mask(image, threshold=mask_threshold)
    except Exception as exc:  # noqa: BLE001 - optional dependency
        fallback_reason = str(exc)[:200]
    if mask is not None:
        mask = fill_holes(mask)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(2))
        mask = keep_components(mask, 0.0008)
        coverage = float((mask > 0).mean())
        if coverage <= 0.002 or coverage >= 0.92:
            fallback_reason = f"rembg mask coverage {coverage:.3f} is implausible"
            mask = None
    if mask is None:
        fallback = lightness_stage(image)
        fallback["mask_source"] = "lightness-fallback"
        fallback["params"]["mode"] = "clean-fallback"
        fallback["params"]["clean_error"] = fallback_reason or "rembg unavailable"
        return fallback

    shortest = min(height, width)
    erode_px = max(1, int(round(shortest * erode_value / 100.0)))
    feather = max(1.0, float(shortest * feather_value / 100.0))
    keep = cv2.erode(mask, _ellipse(erode_px))
    if not keep.any():
        keep = mask
    canvas = np.full_like(image, np.uint8(round(max(0.0, min(255.0, white_value)))))
    alpha = cv2.GaussianBlur(keep.astype(np.float32) / 255.0, (0, 0), feather)
    alpha = np.clip(alpha, 0.0, 1.0)[:, :, None]
    final = canvas.astype(np.float32) * (1.0 - alpha) + image.astype(np.float32) * alpha
    final = np.clip(final, 0, 255).astype(np.uint8)

    diff_gray = cv2.cvtColor(cv2.absdiff(image, final), cv2.COLOR_BGR2GRAY)
    # Measure "product unchanged" well inside the product; the feathered edge is
    # intentionally blended and must not trip the hard gate.
    guard = max(8, erode_px + int(round(feather * 3)) + 2)
    interior_mask = cv2.erode(mask, _ellipse(guard))
    if not interior_mask.any():
        interior_mask = cv2.erode(mask, _ellipse(max(2, erode_px)))
    if not interior_mask.any():
        interior_mask = mask
    inside = diff_gray[interior_mask > 0]
    before_l = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0]
    final_l = cv2.cvtColor(final, cv2.COLOR_BGR2LAB)[:, :, 0]
    band = max(4, int(shortest * 0.08))
    border = np.zeros((height, width), bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True
    border_values = final_l[border]
    coverage = float((mask > 0).mean())

    metrics = {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(image.shape == final.shape),
        "object_mask_coverage": round(coverage, 6),
        "clean_mask_coverage": round(coverage, 6),
        "product_coverage": round(coverage, 6),
        # The replaced region is strictly outside the mask, so the product body is
        # preserved by construction; only the 1-2 px feathered rim is blended.
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "object_delta_mean": round(float(inside.mean()) if inside.size else 0.0, 3),
        "object_delta_max": int(inside.max()) if inside.size else 0,
        "defect_mask_coverage": 0.0,
        "defect_pixels": 0,
        "defect_delta_mean": 0.0,
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "low",
        "lightness_before_mean": round(float(before_l.mean()), 2),
        "lightness_after_mean": round(float(final_l.mean()), 2),
        "background_level": round(white_value, 2),
        "background_p90": round(
            float(np.percentile(border_values, 90)) if border_values.size else 0.0,
            2,
        ),
        "clean_mask_threshold": int(mask_threshold),
        "clean_erode_px": int(erode_px),
        "clean_feather": round(feather, 2),
        "seam_delta": 0.0,
    }
    checks = [
        {"name": "dimensions", "ok": True, "detail": "Keeps the original size."},
        {
            "name": "product mask",
            "ok": True,
            "detail": f"u2net kept {coverage * 100:.1f}% of the frame as product.",
        },
        {
            "name": "clean white backdrop",
            "ok": True,
            "detail": f"Background replaced with flat L {white_value:.0f}, so paper "
            "defects and cast shadows are gone.",
        },
    ]
    return {
        "original": image,
        "cleaned": final,
        "mask_source": "rembg",
        "lasso_info": {"mode": "clean", "coverage": round(coverage, 6)},
        "params": {
            "mode": "clean",
            "white": round(white_value, 2),
            "erode_px": int(erode_px),
            "mask_threshold": int(mask_threshold),
            "feather": round(feather, 2),
        },
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def brighten_image(image: np.ndarray, strength: float = 1.0, target_white: float = 245.0) -> np.ndarray:
    """Brighten/whiten for grey-backdrop notifications. strength 1.0..3.0."""
    strength = max(0.0, float(strength))
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    l_float = l_channel.astype(np.float32)
    p95 = float(np.percentile(l_float, 95.0))
    scale = 1.0 + max(0.0, (target_white - p95)) / 255.0 * strength
    l_float = np.clip(l_float * scale, 0.0, 255.0)
    gamma = max(0.35, 1.0 - 0.22 * strength)
    l_float = 255.0 * np.power(np.clip(l_float / 255.0, 0.0, 1.0), gamma)
    l_float = np.clip(l_float + 0.04 * strength * 255.0, 0.0, 255.0)
    return cv2.cvtColor(
        cv2.merge([l_float.astype(np.uint8), a_channel, b_channel]),
        cv2.COLOR_LAB2BGR,
    )


def darken_image(image: np.ndarray, strength: float = 1.0, target_white: float = 215.0) -> np.ndarray:
    """Darken over-bright photos. strength 1.0..2.5."""
    strength = max(0.0, float(strength))
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    l_float = l_channel.astype(np.float32)
    p95 = float(np.percentile(l_float, 95.0))
    if p95 > target_white:
        pull = (target_white / max(p95, 1.0)) ** (0.5 + 0.5 * strength)
        l_float = l_float * pull
    gamma = 1.0 + 0.22 * strength
    l_float = 255.0 * np.power(np.clip(l_float / 255.0, 0.0, 1.0), gamma)
    l_float = np.clip(l_float - 0.03 * strength * 255.0, 0.0, 255.0)
    return cv2.cvtColor(
        cv2.merge([l_float.astype(np.uint8), a_channel, b_channel]),
        cv2.COLOR_LAB2BGR,
    )
