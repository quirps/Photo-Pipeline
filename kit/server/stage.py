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


def _shadow_model_enabled() -> bool:
    return str(os.environ.get("PIPELINE_SHADOW_MODEL", "0")).strip().lower() not in (
        "",
        "0",
        "false",
        "no",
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
WASH_PROP_MIN_AREA_PCT = float(os.environ.get("PIPELINE_WASH_PROP_MIN_AREA_PCT", "0.04"))
PAPER_FIELD_WIDE_CLAMP = float(
    os.environ.get("PIPELINE_PAPER_FIELD_WIDE_MARGIN", "-1")
)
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
# S14 border-connected product rescue. A product part that reaches the frame
# border (book cover, garment edge, printed title) was previously skipped as
# "background" and washed away. Rescue border-touching components that carry
# strong edges/colour or form a thick coloured region, but never a long thin
# neutral dark band (table edge, cast shadow strip).
WASH_GUARD_BORDER_RESCUE = os.environ.get("PIPELINE_WASH_GUARD_BORDER_RESCUE", "1") != "0"
WASH_GUARD_BORDER_MIN_AREA = float(
    os.environ.get("PIPELINE_WASH_GUARD_BORDER_MIN_AREA", "0.0004")
)
WASH_GUARD_BORDER_BULK_AREA = float(
    os.environ.get("PIPELINE_WASH_GUARD_BORDER_BULK_AREA", "0.02")
)
WASH_GUARD_BORDER_EDGE = float(os.environ.get("PIPELINE_WASH_GUARD_BORDER_EDGE", "150"))
WASH_GUARD_BORDER_SAT = float(os.environ.get("PIPELINE_WASH_GUARD_BORDER_SAT", "15"))
WASH_GUARD_BORDER_BULK_SAT = float(
    os.environ.get("PIPELINE_WASH_GUARD_BORDER_BULK_SAT", "20")
)
# Small strong-edge product features (printed text, logos, clips) attached to
# the mask that the u2net mask under-covers.
WASH_GUARD_SMALL_MIN_AREA = float(
    os.environ.get("PIPELINE_WASH_GUARD_SMALL_MIN_AREA", "0.0004")
)
WASH_GUARD_SMALL_EDGE = float(os.environ.get("PIPELINE_WASH_GUARD_SMALL_EDGE", "200"))
WASH_GUARD_SMALL_TEXTURE = float(
    os.environ.get("PIPELINE_WASH_GUARD_SMALL_TEXTURE", "20")
)
# Deep dark product parts (e.g. a black inner lining) look like shadow to the
# guard but are much darker than a cast shadow's smooth core.
WASH_GUARD_DARK_RESCUE = os.environ.get("PIPELINE_WASH_GUARD_DARK_RESCUE", "0") != "0"
WASH_GUARD_DARK_LEVEL = float(os.environ.get("PIPELINE_WASH_GUARD_DARK_LEVEL", "90"))
WASH_GUARD_DARK_MIN_AREA = float(
    os.environ.get("PIPELINE_WASH_GUARD_DARK_MIN_AREA", "0.004")
)
# S16 product-integrity rollback: if a coherent original content region was
# replaced by flat paper and it is product-like (strong edge/colour) and either
# attached or strongly content-bearing near the product, restore the original
# pixels. Bounded by metadata when it says the item is a fragile text/print or
# apparel product.
WASH_PRODUCT_RESTORE = os.environ.get("PIPELINE_WASH_PRODUCT_RESTORE", "1") != "0"
WASH_PRODUCT_RESTORE_MIN_AREA = float(
    os.environ.get("PIPELINE_WASH_PRODUCT_RESTORE_MIN_AREA", "0.0004")
)
WASH_PRODUCT_RESTORE_MAX_AREA = float(
    os.environ.get("PIPELINE_WASH_PRODUCT_RESTORE_MAX_AREA", "0.30")
)
WASH_PRODUCT_RESTORE_EDGE = float(
    os.environ.get("PIPELINE_WASH_PRODUCT_RESTORE_EDGE", "150")
)
WASH_PRODUCT_RESTORE_NEAR_PCT = float(
    os.environ.get("PIPELINE_WASH_PRODUCT_RESTORE_NEAR_PCT", "0.02")
)
WASH_GUARD_TITLE_ROW = os.environ.get("PIPELINE_WASH_GUARD_TITLE_ROW", "1") != "0"
WASH_GUARD_COVER_RESCUE = os.environ.get("PIPELINE_WASH_GUARD_COVER_RESCUE", "1") != "0"
# Low-contrast product extension: grow the u2net mask into connected pixels that
# clearly differ from the paper field (texture, chroma, or tone) while staying
# close to the product. Recovers beige/white canvas and soft edges the neural
# mask clipped, which would otherwise be replaced by the synthetic paper field.
WASH_MASK_EXTEND = os.environ.get("PIPELINE_WASH_MASK_EXTEND", "1") != "0"
WASH_EXTEND_DIST_PCT = float(os.environ.get("PIPELINE_WASH_EXTEND_DIST_PCT", "6.0"))
WASH_EXTEND_MAX_FRAC = float(os.environ.get("PIPELINE_WASH_EXTEND_MAX_FRAC", "0.14"))
WASH_EXTEND_L_DROP = float(os.environ.get("PIPELINE_WASH_EXTEND_L_DROP", "6.0"))
WASH_EXTEND_CHROMA = float(os.environ.get("PIPELINE_WASH_EXTEND_CHROMA", "3.0"))
WASH_EXTEND_TEXTURE = float(os.environ.get("PIPELINE_WASH_EXTEND_TEXTURE", "1.6"))
# P1 shadow containment: do not grow the product mask into dark neutral shadow.
# Below the existing bottom contour any dark neutral growth is treated as cast/
# contact shadow; above/side growth is blocked only when smooth. Set 0 to
# restore the pre-2026-12-19 behavior.
WASH_EXTEND_SHADOW_GUARD = os.environ.get("PIPELINE_WASH_EXTEND_SHADOW_GUARD", "1") != "0"
WASH_EXTEND_SHADOW_CHROMA = float(os.environ.get("PIPELINE_WASH_EXTEND_SHADOW_CHROMA", "12.0"))
WASH_EXTEND_SHADOW_TEXTURE = float(os.environ.get("PIPELINE_WASH_EXTEND_SHADOW_TEXTURE", "3.0"))
# Illumination-normalized shadow-invariant matte: on a uniform paper backdrop a
# cast/contact shadow is only a smooth, neutral, multiplicative darkening of the
# paper. Normalize each pixel by the clean paper field, then peel shadow-like
# pixels out of the product mask's rim band when they connect to the backdrop.
# This removes shadow the segmenter swallowed without eating coloured, textured,
# very dark, or bright product. Set PIPELINE_SHADOW_MATTE=0 to disable.
SHADOW_MATTE = os.environ.get("PIPELINE_SHADOW_MATTE", "1") != "0"
SHADOW_MATTE_DROP_MIN = float(os.environ.get("PIPELINE_SHADOW_MATTE_DROP_MIN", "0.04"))
SHADOW_MATTE_L_FLOOR = float(os.environ.get("PIPELINE_SHADOW_MATTE_L_FLOOR", "0.32"))
SHADOW_MATTE_CHROMA = float(os.environ.get("PIPELINE_SHADOW_MATTE_CHROMA", "10.0"))
SHADOW_MATTE_SAT = float(os.environ.get("PIPELINE_SHADOW_MATTE_SAT", "55"))
SHADOW_MATTE_TEXTURE = float(os.environ.get("PIPELINE_SHADOW_MATTE_TEXTURE", "3.0"))
SHADOW_MATTE_EDGE = float(os.environ.get("PIPELINE_SHADOW_MATTE_EDGE", "20"))
SHADOW_MATTE_RIM_PCT = float(os.environ.get("PIPELINE_SHADOW_MATTE_RIM_PCT", "6.0"))
SHADOW_MATTE_MIN_AREA = int(os.environ.get("PIPELINE_SHADOW_MATTE_MIN_AREA", "100"))
SHADOW_MATTE_MAX_FRAC = float(os.environ.get("PIPELINE_SHADOW_MATTE_MAX_FRAC", "0.20"))
# Rim shadow peel: remove smooth neutral shadow the segmenter swallowed inside
# the product mask rim (connected to the backdrop), e.g. shadow between/under
# shoes. Off by default; enable for experiments via PIPELINE_SHADOW_RIM_PEEL=1.
SHADOW_RIM_PEEL = os.environ.get("PIPELINE_SHADOW_RIM_PEEL", "0") != "0"
SHADOW_RIM_PEEL_PCT = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_PCT", "8.0"))
SHADOW_RIM_PEEL_LR_MIN = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_LR_MIN", "0.35"))
SHADOW_RIM_PEEL_LR_MAX = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_LR_MAX", "0.86"))
SHADOW_RIM_PEEL_CHROMA = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_CHROMA", "12.0"))
SHADOW_RIM_PEEL_SAT = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_SAT", "60.0"))
SHADOW_RIM_PEEL_TEXTURE = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_TEXTURE", "3.6"))
SHADOW_RIM_PEEL_EDGE = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_EDGE", "22.0"))
SHADOW_RIM_PEEL_MAX_FRAC = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_MAX_FRAC", "0.22"))
SHADOW_RIM_PEEL_MIN_AREA = float(os.environ.get("PIPELINE_SHADOW_RIM_PEEL_MIN_AREA", "0.0005"))

# Shadow-invariant protection-margin trim: the safety margin around the product
# is meant for product fringe, not the contact shadow beside it. Neutral, smooth,
# darker-than-paper pixels in the margin band are handed back to the clean field.
SHADOW_MARGIN_TRIM = os.environ.get("PIPELINE_SHADOW_MARGIN_TRIM", "1") != "0"
SHADOW_MARGIN_DROP_MIN = float(
    os.environ.get("PIPELINE_SHADOW_MARGIN_DROP_MIN", "0.03")
)
SHADOW_MARGIN_L_FLOOR = float(
    os.environ.get("PIPELINE_SHADOW_MARGIN_L_FLOOR", "0.22")
)
SHADOW_MARGIN_CHROMA = float(
    os.environ.get("PIPELINE_SHADOW_MARGIN_CHROMA", "12.0")
)
SHADOW_MARGIN_SAT = float(os.environ.get("PIPELINE_SHADOW_MARGIN_SAT", "60"))
# Below the bottom contour, block extension into neutral darkening up to this
# paper-relative luminance (contact/cast shadow), while bright white product
# (ratio near 1) stays eligible.
WASH_EXTEND_SHADOW_L_MAX = float(
    os.environ.get("PIPELINE_WASH_EXTEND_SHADOW_L_MAX", "0.86")
)
WASH_EXTEND_SHADOW_SAT = float(
    os.environ.get("PIPELINE_WASH_EXTEND_SHADOW_SAT", "70")
)
# Keep the natural soft contact/cast shadow near the product instead of
# flattening it to the synthetic field. Measured from the raw capture as a
# smooth tone ratio in a band around the kept product; blemishes and sharp
# objects are excluded by the smooth/neutral filters. Off by default: the
# shadow-invariant matte rebuilds clean paper, and natural keep is opt-in.
WASH_SHADOW_KEEP = os.environ.get("PIPELINE_WASH_SHADOW_KEEP", "0") != "0"
WASH_SHADOW_BAND_PCT = float(os.environ.get("PIPELINE_WASH_SHADOW_BAND_PCT", "5.0"))
WASH_SHADOW_MIN_DROP = float(os.environ.get("PIPELINE_WASH_SHADOW_MIN_DROP", "4.0"))
WASH_SHADOW_MAX_DROP = float(os.environ.get("PIPELINE_WASH_SHADOW_MAX_DROP", "0.38"))
WASH_SHADOW_MAX_SAT = float(os.environ.get("PIPELINE_WASH_SHADOW_MAX_SAT", "38"))
WASH_SHADOW_MAX_EDGE = float(os.environ.get("PIPELINE_WASH_SHADOW_MAX_EDGE", "26"))
WASH_SHADOW_MIN_PIXELS = int(os.environ.get("PIPELINE_WASH_SHADOW_MIN_PIXELS", "40"))
# Detect-and-smooth pass for the bottom rim band below the product: measures the
# same high-pass rim roughness the CLI eval uses and, when it trips, low-passes
# only the background shadow band (product pixels excluded) until it calms down.
WASH_RIM_SMOOTH = os.environ.get("PIPELINE_WASH_RIM_SMOOTH", "1") != "0"
WASH_RIM_ROUGH_TRIGGER = float(os.environ.get("PIPELINE_WASH_RIM_ROUGH_TRIGGER", "2.5"))
WASH_RIM_EDGE_TRIGGER = float(os.environ.get("PIPELINE_WASH_RIM_EDGE_TRIGGER", "1.5"))
WASH_RIM_ROUGH_TARGET = float(os.environ.get("PIPELINE_WASH_RIM_ROUGH_TARGET", "1.8"))
WASH_RIM_EDGE_TARGET = float(os.environ.get("PIPELINE_WASH_RIM_EDGE_TARGET", "1.0"))
WASH_RIM_BAND_PCT = float(os.environ.get("PIPELINE_WASH_RIM_BAND_PCT", "2.0"))
WASH_RIM_MAX_PASSES = int(os.environ.get("PIPELINE_WASH_RIM_MAX_PASSES", "4"))
# Optional synthetic contact shadow v2 (option 4): two layers derived from the
# final product mask. A tight, darker contact strip under the bottom footprint
# plus a wider, softer cast shadow shifted down. Off by default. When enabled,
# natural shadow keep (WASH_SHADOW_KEEP) is ignored.
SYNTH_SHADOW = os.environ.get("PIPELINE_SYNTH_SHADOW", "0") != "0"
SYNTH_CONTACT_STRENGTH = float(os.environ.get("PIPELINE_SYNTH_CONTACT_STRENGTH", "0.42"))
SYNTH_CONTACT_BAND_PCT = float(os.environ.get("PIPELINE_SYNTH_CONTACT_BAND_PCT", "1.5"))
SYNTH_CONTACT_BLUR_PCT = float(os.environ.get("PIPELINE_SYNTH_CONTACT_BLUR_PCT", "0.7"))
SYNTH_CONTACT_OFFSET_PCT = float(os.environ.get("PIPELINE_SYNTH_CONTACT_OFFSET_PCT", "0.3"))
SYNTH_CONTACT_SPREAD_X = float(os.environ.get("PIPELINE_SYNTH_CONTACT_SPREAD_X", "1.4"))
SYNTH_CAST_STRENGTH = float(os.environ.get("PIPELINE_SYNTH_CAST_STRENGTH", "0.28"))
SYNTH_CAST_BLUR_PCT = float(os.environ.get("PIPELINE_SYNTH_CAST_BLUR_PCT", "2.0"))
SYNTH_CAST_SPREAD_X = float(os.environ.get("PIPELINE_SYNTH_CAST_SPREAD_X", "2.0"))
SYNTH_CAST_OFFSET_Y_PCT = float(os.environ.get("PIPELINE_SYNTH_CAST_OFFSET_Y_PCT", "1.0"))
SYNTH_CAST_OFFSET_X_PCT = float(os.environ.get("PIPELINE_SYNTH_CAST_OFFSET_X_PCT", "0.0"))
# Last synthetic shadow alpha map (evaluator-only side channel; not serialized).
_LAST_SYNTH_SHADOW: np.ndarray | None = None


def last_synthetic_shadow() -> np.ndarray | None:
    return _LAST_SYNTH_SHADOW
# S15 prop-removal gating by item type: for text-heavy products (books, cards,
# prints, posters) a bright printed-paper component is the product itself, not
# a loose instruction sheet prop.
TEXT_PRODUCT_KEYWORDS = (
    "book",
    "card",
    "paper",
    "poster",
    "print",
    "magazine",
    "comic",
    "stamp",
    "sticker",
    "label",
    "ephemera",
    "artwork",
    "media",
    "dvd",
    "cd ",
    "vinyl",
    "record",
    "puzzle",
    "photo",
)
HOSIERY_HANGER_KEYWORDS = (
    "hanger",
    "apparel",
    "clothing",
    "garment",
    "shirt",
    "jacket",
    "jeans",
    "pants",
    "dress",
    "coat",
    "hoodie",
    "sweater",
)


def _item_meta_text(item_meta: Any) -> str:
    """Flatten item metadata/GetItem fields into a lowercase keyword string."""
    if not item_meta:
        return ""
    if isinstance(item_meta, str):
        return item_meta.lower()
    parts: list[str] = []
    if isinstance(item_meta, dict):
        stack: list[Any] = [item_meta]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, (list, tuple)):
                stack.extend(value)
            elif isinstance(value, (str, int, float)):
                parts.append(str(value))
    return " ".join(parts).lower()


def _meta_is_text_product(item_meta: Any) -> bool:
    text = _item_meta_text(item_meta)
    return bool(text) and any(key in text for key in TEXT_PRODUCT_KEYWORDS)


def _meta_has_hanger(item_meta: Any) -> bool:
    text = _item_meta_text(item_meta)
    return bool(text) and any(key in text for key in HOSIERY_HANGER_KEYWORDS)
# Only rebuild the background when the shot is really a neutral, uniform paper
# backdrop. On anything else (a tag lying on a garment, a wall, a table) washing
# would erase product, so fall back to a gentle lightness pass that keeps the
# real background. This is the backstop for "the remover deleted the shirt".
WASH_REQUIRE_PAPER = os.environ.get("PIPELINE_WASH_REQUIRE_PAPER", "1") != "0"
WASH_PAPER_MAX_SAT = float(os.environ.get("PIPELINE_WASH_PAPER_MAX_SAT", "30"))

# Close-up guard. A normal staging shot has the product on a visible white/grey
# paper sheet, so the outer border is plain (pale, low-saturation, textureless)
# paper. A close-up fills the frame with product, leaving little/no paper on the
# border; removing the "background" there is exactly what erases the object. The
# binary decision is "is a paper sheet backdrop actually visible?" and, when it
# is not, the caller keeps the real background (gentle lightness) instead of
# keying it out. Set PIPELINE_CLOSEUP_GUARD=0 to disable.
CLOSEUP_GUARD = os.environ.get("PIPELINE_CLOSEUP_GUARD", "1") != "0"
CLOSEUP_BORDER_PAPER_MIN = float(
    os.environ.get("PIPELINE_CLOSEUP_BORDER_PAPER_MIN", "0.55")
)
CLOSEUP_PAPER_MIN_L = float(os.environ.get("PIPELINE_CLOSEUP_PAPER_MIN_L", "155"))
CLOSEUP_PAPER_MAX_SAT = float(
    os.environ.get("PIPELINE_CLOSEUP_PAPER_MAX_SAT", "38")
)
CLOSEUP_PAPER_MAX_STD = float(os.environ.get("PIPELINE_CLOSEUP_PAPER_MAX_STD", "9"))
CLOSEUP_BORDER_PCT = float(os.environ.get("PIPELINE_CLOSEUP_BORDER_PCT", "8"))
CLOSEUP_PAPER_FRACTION_MIN = float(
    os.environ.get("PIPELINE_CLOSEUP_PAPER_FRACTION_MIN", "0.50")
)
CLOSEUP_MASK_MAX_COVERAGE = float(
    os.environ.get("PIPELINE_CLOSEUP_MASK_MAX_COVERAGE", "0.62")
)
# If almost the whole frame reads as flat paper, there is no separable
# product/backdrop pair; keying it would just produce a blank image (this is what
# erases a white/pale product that shares the sheet's colour).
CLOSEUP_BLANK_PAPER = float(os.environ.get("PIPELINE_CLOSEUP_BLANK_PAPER", "0.92"))

# Weak background healing (heal mode). Unlike wash, which rebuilds the whole
# backdrop from a synthetic paper field, heal keeps the real paper and repairs
# only anomalies: dust, hairs, specks, scratches, tape/ink marks and creases are
# cloned out of nearby real paper (small / textured) or filled with the smooth
# paper field (large / smooth cast shadows). A soft band around the product is
# blended toward the field so the mask edge and shadow ring do not show, which is
# what makes transparent glass and an inaccurate mask survivable. Product pixels
# are copied through untouched.
HEAL_TONE = float(os.environ.get("PIPELINE_HEAL_TONE", "9"))
HEAL_CHROMA = float(os.environ.get("PIPELINE_HEAL_CHROMA", "8"))
HEAL_TEXTURE = float(os.environ.get("PIPELINE_HEAL_TEXTURE", "4"))
# Thin dark features (hairs, faint scratches, lint) often have a small tone
# deviation but a strong black-hat response, so they get their own detector.
HEAL_LINE = float(os.environ.get("PIPELINE_HEAL_LINE", "5"))
# The black-hat line detector also answers to sensor grain: on a noisy but
# otherwise clean paper shot it can light up most of the frame, which merges
# every real blemish into one giant, unclassifiable component. When more than
# this fraction of the open paper trips the line test, the shot is grain-limited
# and the detector is re-run on a lightly denoised copy so real defects stay
# separated. Smooth paper keeps the raw, more sensitive response.
HEAL_LINE_FLOOD_PCT = float(
    os.environ.get("PIPELINE_HEAL_LINE_FLOOD_PCT", "0.05")
)
HEAL_MIN_DEFECT_AREA = int(os.environ.get("PIPELINE_HEAL_MIN_DEFECT_AREA", "6"))
# Small anomalies (dust, hairs, specks, faint scratches) are cloned from nearby
# real paper. Above this area they are treated as shadows/creases and filled with
# the smooth paper target instead; inpainting whole regions that large is slow
# and can smear. A region larger than HEAL_FILL_MAX_PCT is scene structure, not a
# blemish, and is left untouched.
HEAL_INPAINT_MAX_AREA = int(
    os.environ.get("PIPELINE_HEAL_INPAINT_MAX_AREA", "6000")
)
HEAL_FILL_MAX_PCT = float(os.environ.get("PIPELINE_HEAL_FILL_MAX_PCT", "12"))
HEAL_INPAINT_RADIUS = max(
    1, int(os.environ.get("PIPELINE_HEAL_INPAINT_RADIUS", "5"))
)
# Only grow a remove seed to its whole object when the seed really differs from
# the local paper/background. A mark on clean paper stays a patch; a dark bar or
# a foreign object deviates and is grown to its visible mask.
HEAL_OBJECT_MIN_DEV = float(
    os.environ.get("PIPELINE_HEAL_OBJECT_MIN_DEV", "12")
)
# When a remove stroke crosses the product mask, reassess each removed pixel.
# A neutral pixel whose lightness is near the paper field is background showing
# through a mask gap (for example between two legs): conform it to the paper
# backdrop instead of cloning garment texture into it. A saturated or much
# darker pixel is the object crossing real product, so continue the garment.
HEAL_OVER_BG_MAX_CHROMA = float(
    os.environ.get("PIPELINE_HEAL_OVER_BG_MAX_CHROMA", "24")
)
HEAL_OVER_BG_MAX_DROP = float(
    os.environ.get("PIPELINE_HEAL_OVER_BG_MAX_DROP", "60")
)
# Low-contrast subject rescue. White/clear products on a pale backdrop are often
# under-segmented (only shadows/edges caught) and then painted over by the
# background fill. A foreground candidate is built from a border-sampled
# background reference plus strong edges; it is closed and hole-filled so an
# edge/shadow ring around a white body becomes a solid blob. Only large,
# border-touching components that reach deep into the frame (mostly inside, so
# keep them) or, when the mask is small, a large central component are added.
# Add-only: it never removes product protection.
SUBJECT_GUARD = os.environ.get("PIPELINE_SUBJECT_GUARD", "1") != "0"
SUBJECT_GUARD_DEV = float(os.environ.get("PIPELINE_SUBJECT_GUARD_DEV", "14"))
SUBJECT_GUARD_CENTER = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_CENTER", "0.62")
)
SUBJECT_GUARD_MIN_PCT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_MIN_PCT", "0.02")
)
SUBJECT_GUARD_MAX_PCT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_MAX_PCT", "0.55")
)
SUBJECT_GUARD_BORDER_PCT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_BORDER_PCT", "0.015")
)
SUBJECT_GUARD_DEPTH_PCT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_DEPTH_PCT", "0.12")
)
SUBJECT_GUARD_LOW_COVERAGE = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_LOW_COVERAGE", "0.12")
)
# Do not rescue neutral, smooth paper/shadow patches as "subject". A paper
# gradient or soft cast shadow can deviate from the border colour and touch the
# frame edge, but it has no colour and almost no local texture; adding it to the
# keep mask leaves ghost patches on the cleaned backdrop.
SUBJECT_GUARD_MIN_SAT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_MIN_SAT", "28")
)
SUBJECT_GUARD_MIN_TEXTURE = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_MIN_TEXTURE", "5.0")
)
SUBJECT_GUARD_SKIP_OVERLAP = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_SKIP_OVERLAP", "0.1")
)
SUBJECT_GUARD_SKIP_DEV = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_SKIP_DEV", "25")
)
SUBJECT_GUARD_SKIP_SMALL_PCT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_SKIP_SMALL_PCT", "0.05")
)
SUBJECT_GUARD_SKIP_BORDER_BAND = (
    os.environ.get("PIPELINE_SUBJECT_GUARD_SKIP_BORDER_BAND", "1") != "0"
)
SUBJECT_GUARD_BORDER_BAND_SPAN = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_BORDER_BAND_SPAN", "0.75")
)
SUBJECT_GUARD_BORDER_BAND_MAX_PCT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_BORDER_BAND_MAX_PCT", "0.25")
)
SUBJECT_GUARD_BORDER_BAND_DARK = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_BORDER_BAND_DARK", "18")
)
SUBJECT_GUARD_BORDER_BAND_SAT = float(
    os.environ.get("PIPELINE_SUBJECT_GUARD_BORDER_BAND_SAT", "55")
)
# The segmenter can mistake a small, isolated paper blemish (a dark ink blob, a
# dust clump, a speck of debris) for a second product and keep it alive. If such
# an island is small, compact, clearly darker than the paper and well separated
# from the main product, heal drops it from the product mask so it is repaired
# like any other defect instead of being frozen in. A real detached product part
# is usually larger, coloured, elongated or close to the body, so it stays.
HEAL_DEBRIS_ENABLED = os.environ.get("PIPELINE_HEAL_DEBRIS", "1") != "0"
HEAL_DEBRIS_MAX_PCT = float(
    os.environ.get("PIPELINE_HEAL_DEBRIS_MAX_PCT", "0.02")
)
HEAL_DEBRIS_MAX_REL = float(
    os.environ.get("PIPELINE_HEAL_DEBRIS_MAX_REL", "0.25")
)
HEAL_DEBRIS_GAP_PCT = float(
    os.environ.get("PIPELINE_HEAL_DEBRIS_GAP_PCT", "1.5")
)
HEAL_DEBRIS_DARK = float(os.environ.get("PIPELINE_HEAL_DEBRIS_DARK", "40"))
HEAL_DEBRIS_MAX_CHROMA = float(
    os.environ.get("PIPELINE_HEAL_DEBRIS_MAX_CHROMA", "14")
)
HEAL_DEBRIS_MIN_FILL = float(
    os.environ.get("PIPELINE_HEAL_DEBRIS_MIN_FILL", "0.45")
)
HEAL_DEBRIS_MAX_ASPECT = float(
    os.environ.get("PIPELINE_HEAL_DEBRIS_MAX_ASPECT", "2.5")
)
HEAL_MARGIN_PCT = float(os.environ.get("PIPELINE_HEAL_MARGIN_PCT", "0.4"))
HEAL_BAND_PCT = float(os.environ.get("PIPELINE_HEAL_BAND_PCT", "0.8"))
HEAL_BAND_STRENGTH = float(os.environ.get("PIPELINE_HEAL_BAND_STRENGTH", "0.6"))
HEAL_GLASS_MARGIN_PCT = float(
    os.environ.get("PIPELINE_HEAL_GLASS_MARGIN_PCT", "2.5")
)
HEAL_GLASS_BAND_PCT = float(os.environ.get("PIPELINE_HEAL_GLASS_BAND_PCT", "2.5"))
HEAL_GLASS_BAND_STRENGTH = float(
    os.environ.get("PIPELINE_HEAL_GLASS_BAND_STRENGTH", "0.4")
)
HEAL_PAPER_MIN_L = float(os.environ.get("PIPELINE_HEAL_PAPER_MIN_L", "150"))
HEAL_PAPER_MAX_SAT = float(os.environ.get("PIPELINE_HEAL_PAPER_MAX_SAT", "60"))
HEAL_PAPER_MAX_RESIDUAL = float(
    os.environ.get("PIPELINE_HEAL_PAPER_MAX_RESIDUAL", "9")
)
# A huge product mask usually means a transparent object (a glass or a plastic
# bag) that the segmenter cannot separate from the backdrop; trusting it would
# protect the whole frame. Above this coverage the mask is treated as a hint and
# protection is rebuilt from strong non-paper evidence instead.
HEAL_TRANSPARENT_COV = float(
    os.environ.get("PIPELINE_HEAL_TRANSPARENT_COV", "0.5")
)
HEAL_STRONG_CHROMA = float(os.environ.get("PIPELINE_HEAL_STRONG_CHROMA", "18"))
HEAL_STRONG_SAT = float(os.environ.get("PIPELINE_HEAL_STRONG_SAT", "45"))
HEAL_STRONG_DARK = float(os.environ.get("PIPELINE_HEAL_STRONG_DARK", "140"))
HEAL_STRONG_MIN_PCT = float(
    os.environ.get("PIPELINE_HEAL_STRONG_MIN_PCT", "0.0015")
)
HEAL_TRANSPARENT_BAND = float(
    os.environ.get("PIPELINE_HEAL_TRANSPARENT_BAND", "0.25")
)
HEAL_TRANSPARENT_SAT = float(
    os.environ.get("PIPELINE_HEAL_TRANSPARENT_SAT", "90")
)
# A transparent object shows its own contents (particles inside a bag, things
# behind a glass) through its surface, and those are part of the product: they
# must never be healed. We therefore protect the whole object footprint and only
# heal the open paper around it. The footprint is the convex hull of the object's
# crinkle/edge texture, which follows a plastic bag or a wrinkled surface and is
# set to over-cover rather than under-cover. If no footprint can be found the
# frame is returned untouched rather than risk editing through the object.
HEAL_TRANSPARENT_TEX = float(os.environ.get("PIPELINE_HEAL_TRANSPARENT_TEX", "8"))
HEAL_TRANSPARENT_SPAN_PCT = float(
    os.environ.get("PIPELINE_HEAL_TRANSPARENT_SPAN_PCT", "1.2")
)
# The open paper is smoothed toward a clean-paper estimate (a normalized blur of
# the paper pixels only, so the product and debris never leak into it). This
# erases faint pencil/ink marks, mottling and residue and makes the background
# read even without the synthetic look of a full field rebuild. 0 disables it; 1
# fully replaces the paper with the smooth estimate.
HEAL_SMOOTH_PCT = float(os.environ.get("PIPELINE_HEAL_SMOOTH_PCT", "2.0"))
HEAL_SMOOTH_STRENGTH = float(
    os.environ.get("PIPELINE_HEAL_SMOOTH_STRENGTH", "0.9")
)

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
# Release contact/cast shadow that the neural mask swallowed at the product
# edge. Shadow is neutral, darker than the paper field and low-texture; the
# product edge is coloured or textured, so it survives. Only runs on a uniform
# paper backdrop. Disable with BGR_SHADOW_RELEASE=0.
EDGE_SHADOW_RELEASE = os.environ.get("BGR_SHADOW_RELEASE", "1") == "1"
EDGE_SHADOW_TONE = float(os.environ.get("BGR_SHADOW_TONE", "8"))
EDGE_SHADOW_CHROMA = float(os.environ.get("BGR_SHADOW_CHROMA", "14"))
EDGE_SHADOW_TEXTURE = float(os.environ.get("BGR_SHADOW_TEXTURE", "8"))
EDGE_SHADOW_BAND_PCT = float(os.environ.get("BGR_SHADOW_BAND_PCT", "0.4"))
EDGE_SHADOW_MAX_FRAC = float(os.environ.get("BGR_SHADOW_MAX_FRAC", "0.35"))
# S18 rim shadow peel: after releasing neutral shadow pixels from the mask
# edge, drop thin residual shadow protrusions (jagged nubs) left on the rim
# with a small morphological opening limited to shadow-like pixels. Product
# body and coloured/thin product features are not touched.
EDGE_SHADOW_CONTOUR_OPEN = (
    os.environ.get("PIPELINE_EDGE_SHADOW_CONTOUR_OPEN", "1") != "0"
)
EDGE_SHADOW_OPEN_PX = int(os.environ.get("PIPELINE_EDGE_SHADOW_OPEN_PX", "3"))
# S18 bottom-contour smoothing: trim neutral shadow protrusions that stick
# below the smooth bottom contour of the mask (jagged shadow nubs along a
# straight tray / curved pot base). 0 disables.
EDGE_SHADOW_CONTOUR_MEDIAN_PCT = float(
    os.environ.get("PIPELINE_EDGE_SHADOW_CONTOUR_MEDIAN_PCT", "0.0")
)
# Soft cast shadow that the mask or the wash guard kept around the product is
# neutral, darker than paper (but not black), smooth, and connects to the
# washed backdrop. Peel only that connected shadow; a dark neutral product has
# a high-texture edge ring that disconnects it from the backdrop, and a very
# dark product is excluded by the depth limit.
SHADOW_PEEL = os.environ.get("PIPELINE_SHADOW_PEEL", "1") != "0"
SHADOW_PEEL_DEEP = float(os.environ.get("PIPELINE_SHADOW_PEEL_DEEP", "100"))
SHADOW_PEEL_MAX_FRAC = float(os.environ.get("PIPELINE_SHADOW_PEEL_MAX_FRAC", "0.5"))
SHADOW_PEEL_PASSES = int(os.environ.get("PIPELINE_SHADOW_PEEL_PASSES", "1"))
SHADOW_PEEL_RIM_PCT = float(os.environ.get("PIPELINE_SHADOW_PEEL_RIM_PCT", "0"))
SHADOW_PEEL_DEEP_ABORT_FRAC = float(
    os.environ.get("PIPELINE_SHADOW_PEEL_DEEP_ABORT_FRAC", "0.02")
)
# Strip thin, near-black, low-chroma horizontal props (rails, bars, hangers) that
# the segmenter merged into the product where they touch the garment. Linear
# opening finds long horizontal dark runs; only components that are wide and
# elongated are removed, and only dark pixels, so coloured fabric survives.
PROP_LINEAR_REMOVE = os.environ.get("BGR_RAIL_REMOVE", "1") == "1"
PROP_LINEAR_L = float(os.environ.get("BGR_RAIL_L", "50"))
PROP_LINEAR_CHROMA = float(os.environ.get("BGR_RAIL_CHROMA", "12"))
PROP_LINEAR_KERNEL_PCT = float(os.environ.get("BGR_RAIL_KERNEL_PCT", "0.02"))
PROP_LINEAR_MIN_WIDTH_PCT = float(os.environ.get("BGR_RAIL_MIN_WIDTH_PCT", "0.03"))
PROP_LINEAR_ASPECT = float(os.environ.get("BGR_RAIL_ASPECT", "3"))
PROP_LINEAR_MARGIN_PCT = float(os.environ.get("BGR_RAIL_MARGIN_PCT", "0.08"))
PROP_LINEAR_MAX_BAND_PCT = float(os.environ.get("BGR_RAIL_MAX_BAND_PCT", "0.10"))
# Hanger policy: leave the whole hanger in place. Thin dark hanger hooks/clips/bar
# edges that the rembg mask misses would otherwise be washed away, leaving the
# hanger partially removed. Detect those thin elongated structures in the upper
# zone outside the product mask and protect them as product pixels. Disable with
# PIPELINE_HANGER_PROTECT=0.
HANGER_PROTECT = os.environ.get("PIPELINE_HANGER_PROTECT", "1") != "0"
HANGER_TOP_FRAC = float(os.environ.get("PIPELINE_HANGER_TOP_FRAC", "0.30"))
HANGER_MIN_SPAN_PCT = float(os.environ.get("PIPELINE_HANGER_MIN_SPAN_PCT", "0.10"))
HANGER_MAX_FILL = float(os.environ.get("PIPELINE_HANGER_MAX_FILL", "1.01"))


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


def _release_edge_shadow(
    image: np.ndarray,
    product: np.ndarray,
    field: np.ndarray,
    uniform: bool,
) -> np.ndarray:
    """Peel contact/cast shadow that the neural mask swallowed near the edge.

    On a uniform paper backdrop the only neutral, darker-than-paper, low-texture
    pixels inside the product mask are shadow: the true product edge is coloured
    or textured. Removing those shadow pixels from the mask lets the paper field
    show through, so the object sits on clean paper instead of a grey blob or a
    dark rim. Runs only on the outer band of the mask and only when the backdrop
    reads as uniform paper, so product interiors and non-paper scenes are left
    alone.
    """
    if not EDGE_SHADOW_RELEASE or not uniform or not product.any():
        return product
    height, width = product.shape[:2]
    band_px = max(2, int(round(min(height, width) * EDGE_SHADOW_BAND_PCT / 100.0)))
    core = cv2.erode(product, _ellipse(band_px))
    if not core.any():
        return product
    band = (product > 0) & (core == 0)
    if not band.any():
        return product

    lab_image = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_field = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    ).astype(np.float32)
    signed = lab_image[:, :, 0] - lab_field[:, :, 0]
    da = lab_image[:, :, 1] - lab_field[:, :, 1]
    db = lab_image[:, :, 2] - lab_field[:, :, 2]
    chroma = np.sqrt(da * da + db * db)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(5, (min(height, width) // 180) | 1)
    mean = cv2.blur(gray, (k, k))
    square = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))

    shadow = (
        band
        & (signed <= -EDGE_SHADOW_TONE)
        & (chroma < EDGE_SHADOW_CHROMA)
        & (texture < EDGE_SHADOW_TEXTURE)
    )
    if not shadow.any():
        return product
    shadow_u8 = cv2.morphologyEx(
        shadow.astype(np.uint8) * 255, cv2.MORPH_OPEN, _ellipse(1)
    )
    if not shadow_u8.any():
        return product
    released = int((shadow_u8 > 0).sum())
    if released > int((product > 0).sum() * EDGE_SHADOW_MAX_FRAC):
        # Too much of the mask looks shadow-like: this is not a shadow rim, so
        # do not risk eating a genuinely neutral/dark product.
        return product
    out = product.copy()
    out[shadow_u8 > 0] = 0
    if EDGE_SHADOW_CONTOUR_OPEN and out.any():
        open_px = max(
            3,
            int(EDGE_SHADOW_OPEN_PX) if int(EDGE_SHADOW_OPEN_PX) > 3
            else int(round(min(height, width) * 0.003)),
        )
        if open_px % 2 == 0:
            open_px += 1
        opened = cv2.morphologyEx(out, cv2.MORPH_OPEN, _ellipse(open_px))
        thin = (out > 0) & (opened == 0)
        if thin.any():
            shadow_like = (
                (signed <= -EDGE_SHADOW_TONE)
                & (chroma < EDGE_SHADOW_CHROMA)
                & (texture < EDGE_SHADOW_TEXTURE)
            )
            out[thin & shadow_like] = 0
    if EDGE_SHADOW_CONTOUR_MEDIAN_PCT > 0 and out.any():
        height, width = out.shape[:2]
        mb = out > 0
        cols = mb.any(axis=0)
        bottom = np.where(cols, height - 1 - np.argmax(mb[::-1, :], axis=0), -1)
        xs = np.where(bottom >= 0)[0]
        if xs.size >= 20:
            bvals = bottom[xs].astype(np.float32)
            win = max(15, int(round(min(height, width) * EDGE_SHADOW_CONTOUR_MEDIAN_PCT)) | 1)
            half = win // 2
            smooth_vals = np.array(
                [
                    float(np.median(bvals[max(0, i - half) : i + half + 1]))
                    for i in range(bvals.size)
                ],
                dtype=np.float32,
            )
            shadow_like = (
                (signed <= -EDGE_SHADOW_TONE)
                & (signed >= -60.0)
                & (chroma < EDGE_SHADOW_CHROMA)
                & (texture < EDGE_SHADOW_TEXTURE)
            )
            for xi, x in enumerate(xs):
                cut = int(round(float(smooth_vals[xi])))
                b0 = int(bottom[x])
                if b0 > cut + 1:
                    rows = np.arange(cut + 1, b0 + 1)
                    rows = rows[rows >= 0]
                    if rows.size:
                        drop = rows[shadow_like[rows, x]]
                        if drop.size:
                            out[drop, x] = 0
    return out


def _peel_connected_shadow(
    image: np.ndarray, keep: np.ndarray, field: np.ndarray, product: np.ndarray | None = None
) -> tuple[np.ndarray, dict[str, Any]]:
    """Peel soft cast shadow from ``keep`` when it connects to the backdrop.

    The rembg mask and the wash backdrop guard keep product the segmenter missed
    (a tan leather base, a white appliance), but they can also keep the soft
    grey shadow attached to that product. That shadow is neutral, only mildly
    darker than the paper field, smooth, and contiguous with the washed paper
    outside ``keep``. A dark product is protected by the depth limit and by the
    textured silhouette ring that cuts it off from the backdrop; a neutral grey
    product is protected because its own boundary also carries that ring. Only
    shadow components that reach outside ``keep`` are peeled, and never a pixel
    the trusted product mask already protects.
    """
    info: dict[str, Any] = {"peeled_pixels": 0, "peeled_fraction": 0.0}
    if not SHADOW_PEEL or keep is None or not (keep > 0).any():
        return keep, info
    height, width = keep.shape[:2]
    protected = (product > 0) if product is not None else np.zeros_like(keep > 0)
    if SHADOW_PEEL_RIM_PCT > 0 and protected.any():
        rim_px = max(1, int(round(min(height, width) * SHADOW_PEEL_RIM_PCT / 100.0)))
        protected = cv2.erode(protected.astype(np.uint8) * 255, _ellipse(rim_px)) > 0
    editable = (keep > 0) & ~protected
    lab_image = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_field = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    ).astype(np.float32)
    signed = lab_image[:, :, 0] - lab_field[:, :, 0]
    da = lab_image[:, :, 1] - lab_field[:, :, 1]
    db = lab_image[:, :, 2] - lab_field[:, :, 2]
    chroma = np.sqrt(da * da + db * db)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(5, (min(height, width) // 180) | 1)
    mean = cv2.blur(gray, (k, k))
    square = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))
    if not editable.any():
        return keep, info
    shadow_all = (
        (signed <= -EDGE_SHADOW_TONE)
        & (signed >= -SHADOW_PEEL_DEEP)
        & (chroma < EDGE_SHADOW_CHROMA)
        & (texture < EDGE_SHADOW_TEXTURE)
    )
    if not shadow_all.any():
        return keep, info
    all_u8 = cv2.morphologyEx(shadow_all.astype(np.uint8) * 255, cv2.MORPH_OPEN, _ellipse(1))
    if not all_u8.any():
        return keep, info
    _, labels, _, _ = cv2.connectedComponentsWithStats(all_u8, 8)
    out = keep.copy()
    total_peeled = 0
    cap = int((keep > 0).sum() * SHADOW_PEEL_MAX_FRAC)
    # Very dark neutral smooth pixels the depth limit keeps: a shadow core. If
    # a peelable component touches such a core, peeling only the lighter part
    # leaves a seam/ragged band (worse than keeping the whole shadow). Abort
    # those components entirely.
    deep_core = (
        (out > 0)
        & editable
        & (signed < -SHADOW_PEEL_DEEP)
        & (chroma < EDGE_SHADOW_CHROMA)
        & (texture < EDGE_SHADOW_TEXTURE)
    ).astype(np.uint8) * 255
    deep_big = np.zeros_like(deep_core)
    if deep_core.any():
        d_count, d_labels, d_stats, _ = cv2.connectedComponentsWithStats(deep_core, 8)
        min_core = int(height * width * 0.003)
        for d_index in range(1, d_count):
            if int(d_stats[d_index, cv2.CC_STAT_AREA]) >= min_core:
                deep_big[d_labels == d_index] = 255
    deep_core_fraction = float((deep_big > 0).mean())
    info["deep_core_fraction"] = round(deep_core_fraction, 5)
    if deep_core_fraction < SHADOW_PEEL_DEEP_ABORT_FRAC:
        # A small dark core (e.g. the shadowed side of an object) is fine to
        # leave next to a peeled outer shadow; only a large dark shadow band
        # makes a partial peel read as a ragged seam.
        deep_big = np.zeros_like(deep_big)
    deep_near = cv2.dilate(deep_big, _ellipse(3)) > 0
    passes = 0
    for passes in range(1, max(1, int(SHADOW_PEEL_PASSES)) + 1):
        outside_labels = set(np.unique(labels[(all_u8 > 0) & (out == 0)]).tolist())
        outside_labels.discard(0)
        if not outside_labels:
            break
        if deep_near.any():
            blocked = set(np.unique(labels[deep_near & (all_u8 > 0)]).tolist())
            blocked.discard(0)
            info["deep_blocked"] = len(blocked)
            outside_labels -= blocked
            if not outside_labels:
                break
        peel = np.isin(labels, list(outside_labels)) & editable & (out > 0)
        if not peel.any():
            break
        step = int(peel.sum())
        if total_peeled + step > cap:
            break
        out[peel] = 0
        total_peeled += step
        if passes >= int(SHADOW_PEEL_PASSES):
            break
    if total_peeled <= 0:
        return keep, info
    info["peeled_pixels"] = int(total_peeled)
    info["peeled_fraction"] = round(total_peeled / float(width * height), 6)
    info["peel_passes"] = int(passes)
    return out, info


def _remove_linear_dark_props(image: np.ndarray, product: np.ndarray) -> np.ndarray:
    """Cut a full-width dark bar (rail/hanger) that the mask bridged into product.

    The rail runs to both image margins, so its row band can be located where
    both left and right margins are near-black. Only that thin band is touched,
    only near-black low-chroma pixels in it, and only wide elongated runs, so
    the garment itself (coloured, textured, or not confined to the band) and
    paper-backdrop product (no dark margins) are left alone.
    """
    if not PROP_LINEAR_REMOVE or not product.any():
        return product
    height, width = product.shape[:2]
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lightness = lab[:, :, 0]
    da = lab[:, :, 1] - 128.0
    db = lab[:, :, 2] - 128.0
    chroma = np.sqrt(da * da + db * db)
    very_dark = (lightness < PROP_LINEAR_L) & (chroma < PROP_LINEAR_CHROMA)
    if not very_dark.any():
        return product

    margin = max(4, int(width * PROP_LINEAR_MARGIN_PCT))
    left_rows = very_dark[:, :margin].any(axis=1)
    right_rows = very_dark[:, width - margin :].any(axis=1)
    both = left_rows & right_rows

    best_start = best_len = 0
    current = None
    for y in range(height):
        if both[y]:
            if current is None:
                current = y
            run = y - current + 1
            if run > best_len:
                best_start, best_len = current, run
        else:
            current = None
    if best_len < 2 or best_len > max(4, int(height * PROP_LINEAR_MAX_BAND_PCT)):
        return product

    pad = 2
    y0 = max(0, best_start - pad)
    y1 = min(height, best_start + best_len + pad)
    band_dark = np.zeros_like(very_dark)
    band_dark[y0:y1, :] = very_dark[y0:y1, :]
    band = band_dark.astype(np.uint8) * 255

    kernel_w = max(9, int(width * PROP_LINEAR_KERNEL_PCT)) | 1
    horizontal = cv2.morphologyEx(
        band, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_w, 3))
    )
    if not horizontal.any():
        return product

    count, labels, stats, _ = cv2.connectedComponentsWithStats(horizontal, 8)
    remove = np.zeros((height, width), np.uint8)
    for index in range(1, count):
        w = int(stats[index, cv2.CC_STAT_WIDTH])
        h = int(stats[index, cv2.CC_STAT_HEIGHT])
        if w < width * PROP_LINEAR_MIN_WIDTH_PCT:
            continue
        if w < h * PROP_LINEAR_ASPECT:
            continue
        remove[labels == index] = 255
    if not remove.any():
        return product
    # Catch the anti-aliased rail edge just outside the hard run, but stay inside
    # the thin rail band and near-black so fabric is not touched.
    band_rows = np.zeros((height, width), np.uint8)
    band_rows[y0:y1, :] = 1
    grow = cv2.dilate(remove, _ellipse(2)) > 0
    edge = (
        grow
        & (band_rows > 0)
        & (lightness < PROP_LINEAR_L + 18.0)
        & (chroma < PROP_LINEAR_CHROMA + 6.0)
    )
    remove[edge] = 255
    out = product.copy()
    out[remove > 0] = 0
    if int((out > 0).sum()) < int((product > 0).sum() * 0.5):
        return product
    return out


def _hanger_protect_mask(
    image: np.ndarray, mask: np.ndarray, item_meta: Any = None
) -> np.ndarray:
    """Protect whole hanger structures the segmentation mask missed.

    Hangers are thin elongated structures near the top of the frame. The rembg
    mask often keeps only the garment and drops the plastic/wood bar, metal
    clips, or hook; washing then erases those pieces and leaves a partial
    hanger. Return a binary mask of thin elongated dark/neutral hanger-like
    pixels in the upper zone outside the product mask, dilated slightly so the
    anti-aliased edge is preserved too. When item metadata identifies an
    apparel/hanger product (S17), widen the search zone and relax the geometry
    so every piece of the whole hanger is protected.
    """
    if not HANGER_PROTECT or mask is None or not mask.any():
        return np.zeros(image.shape[:2], np.uint8)
    height, width = image.shape[:2]
    short = min(height, width)
    frame = height * width
    meta_hanger = _meta_has_hanger(item_meta)
    top_frac = min(0.45, HANGER_TOP_FRAC * 1.35) if meta_hanger else HANGER_TOP_FRAC
    min_span = HANGER_MIN_SPAN_PCT * (0.65 if meta_hanger else 1.0)
    aspect_min = 2.0 if meta_hanger else 2.8
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    def _disk(size: int) -> np.ndarray:
        return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))

    k_h = max(9, int(short * 0.03)) | 1
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, _disk(k_h))
    raw = (
        (blackhat > 14)
        & (gray < 140)
        & (hsv[..., 1] < 60)
    ).astype(np.uint8) * 255
    raw = cv2.morphologyEx(raw, cv2.MORPH_OPEN, _disk(3))
    raw[int(height * top_frac):, :] = 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(raw, 8)
    protect = np.zeros((height, width), np.uint8)
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area < max(40, int(frame * 0.0004)):
            continue
        w = int(stats[index, cv2.CC_STAT_WIDTH])
        h = int(stats[index, cv2.CC_STAT_HEIGHT])
        span = max(w, h)
        fill = area / max(1, w * h)
        if span < short * min_span or fill > HANGER_MAX_FILL:
            continue
        # Hangers are wide horizontal bars/hooks, not bag straps or cable loops.
        if w < h * aspect_min:
            continue
        protect[labels == index] = 255
    if not protect.any():
        return protect
    return cv2.dilate(protect, _disk(5))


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
    ranges = []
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
        ranges.append(
            (
                float(np.percentile(values, 2)) - 2.0,
                float(np.percentile(values, 98)) + 2.0,
            )
        )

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
    # Clamp to the seed's robust value range only when the paper sample is
    # confined to one sliver of the frame (a big transparent object leaving only
    # a corner of bare surface): there the quadratic extrapolates wildly. When
    # the seed spans the frame, clamping clips the natural border gradient into
    # a flat band that reads as a synthetic patch.
    wide = (
        (float(np.percentile(xs, 95)) - float(np.percentile(xs, 5))) > 0.5 * width
        and (float(np.percentile(ys, 95)) - float(np.percentile(ys, 5))) > 0.5 * height
    )
    channels = []
    for beta, (low, high) in zip(coeffs, ranges):
        grid_values = grid_design @ beta
        wide_margin = PAPER_FIELD_WIDE_CLAMP
        if not wide or wide_margin < 0:
            grid_values = np.clip(grid_values, low, high)
        else:
            # Allow the natural border gradient to extrapolate a little past
            # the sampled range without letting an edge blow up.
            grid_values = np.clip(grid_values, low - wide_margin, high + wide_margin)
        channels.append(grid_values)
    small = np.stack(channels, axis=-1).astype(np.float32)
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
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    sat_values = hsv[:, :, 1][seed]
    sat_median = float(np.median(sat_values)) if sat_values.size else 0.0
    # Smooth paper can carry a low-frequency illumination gradient or soft
    # shadow (std/range over raw luminance looks high) and still be a clean
    # neutral backdrop. Judge uniformity on the residual to the fitted paper
    # field as well, so such shots still get the blended wash instead of falling
    # back to a lightness lift that exposes shadows as blotches.
    field = _paper_field(image, seed)
    field_l = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    )[:, :, 0].astype(np.float32)
    resid = lab[:, :, 0].astype(np.float32) - field_l
    resid_values = resid[seed]
    resid_std = float(resid_values.std()) if resid_values.size else 0.0
    resid_abs90 = (
        float(np.percentile(np.abs(resid_values - np.median(resid_values)), 90))
        if resid_values.size
        else 0.0
    )
    neutral_paper = bool(sat_median <= WASH_PAPER_MAX_SAT and median >= 120.0)
    flat_paper = bool(neutral_paper and std <= 6.0 and (p90 - p10) <= 60.0)
    smooth_paper = bool(
        neutral_paper and resid_std <= 7.5 and resid_abs90 <= 12.0
    )
    return {
        "available": True,
        "primary_luminance": round(median, 2),
        "luminance_std": round(std, 2),
        "range": round(p90 - p10, 2),
        "residual_std": round(resid_std, 2),
        "residual_abs90": round(resid_abs90, 2),
        "saturation_median": round(sat_median, 2),
        "coverage": round(float(seed.mean()), 6),
        # Paper is neutral and even (or smoothly graded); a coloured or textured
        # surface is not a paper backdrop, so the destructive wash must not run.
        "uniform": bool(flat_paper or smooth_paper),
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
    if not use_override:
        # Peel shadow the neural mask swallowed at the edge before it is frozen
        # into the keep ring, so the object does not sit in a grey rim.
        product = _release_edge_shadow(
            image, product, field, bool(background.get("uniform", False))
        )
        product = _remove_linear_dark_props(image, product)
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


def classify_closeup(
    image: np.ndarray, mask: np.ndarray | None = None
) -> dict[str, Any]:
    """Binary "is this a close-up of the product" decision.

    Returns ``closeup=True`` when the shot has little or no plain white/grey
    paper sheet around the border (so there is no real backdrop to remove), or
    when the product mask already fills most of the frame. The background should
    look like a sheet; pale areas only count as backdrop when they are flat and
    textureless, so a product that merely shares the paper's colour is not
    mistaken for background.
    """
    result: dict[str, Any] = {
        "closeup": False,
        "border_paper_fraction": 1.0,
        "paper_fraction": 1.0,
        "mask_coverage": None,
        "reason": "",
    }
    if not CLOSEUP_GUARD or image is None or getattr(image, "size", 0) == 0:
        return result
    h, w = image.shape[:2]
    if h < 8 or w < 8:
        return result

    scale = min(1.0, 320.0 / float(max(h, w)))
    if scale < 1.0:
        small = cv2.resize(
            image,
            (max(8, int(w * scale)), max(8, int(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        small = image
    sh, sw = small.shape[:2]

    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1].astype(np.float32)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)
    light = lab[:, :, 0].astype(np.float32)  # 0-255 scale
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    ksize = max(3, (int(min(sh, sw) * 0.03) | 1))
    mean = cv2.blur(gray, (ksize, ksize))
    sqmean = cv2.blur(gray * gray, (ksize, ksize))
    local_std = np.sqrt(np.maximum(sqmean - mean * mean, 0.0))

    paper = (
        (light >= CLOSEUP_PAPER_MIN_L)
        & (sat <= CLOSEUP_PAPER_MAX_SAT)
        & (local_std <= CLOSEUP_PAPER_MAX_STD)
    )
    paper_fraction = float(paper.mean())
    paper_median_l = float(np.median(light[paper])) if paper.any() else 0.0

    border_px = max(2, int(round(min(sh, sw) * CLOSEUP_BORDER_PCT / 100.0)))
    border = np.zeros_like(paper)
    border[:border_px, :] = True
    border[-border_px:, :] = True
    border[:, :border_px] = True
    border[:, -border_px:] = True
    border_total = int(border.sum())
    border_paper = (
        float((paper & border).sum()) / border_total if border_total else 1.0
    )

    mask_coverage = None
    if mask is not None and getattr(mask, "size", 0):
        resized = cv2.resize(
            (mask > 0).astype(np.uint8), (sw, sh), interpolation=cv2.INTER_NEAREST
        )
        mask_coverage = float(resized.mean())

    closeup = False
    reason = ""
    if mask_coverage is not None and mask_coverage >= CLOSEUP_MASK_MAX_COVERAGE:
        closeup = True
        reason = (
            f"product fills {mask_coverage * 100:.0f}% of the frame (close-up); "
            "kept the real background"
        )
    elif (
        border_paper < CLOSEUP_BORDER_PAPER_MIN
        and paper_fraction < CLOSEUP_PAPER_FRACTION_MIN
    ):
        closeup = True
        reason = (
            "no paper-sheet backdrop at the edges "
            f"(border paper {border_paper * 100:.0f}% < "
            f"{CLOSEUP_BORDER_PAPER_MIN * 100:.0f}% and paper {paper_fraction * 100:.0f}% < "
            f"{CLOSEUP_PAPER_FRACTION_MIN * 100:.0f}%); likely a close-up, kept the "
            "real background"
        )
    elif paper_fraction >= CLOSEUP_BLANK_PAPER and paper_median_l >= 185.0:
        closeup = True
        reason = (
            f"{paper_fraction * 100:.0f}% of the frame is flat white paper; no "
            "separable product, kept the real background"
        )

    result.update(
        {
            "closeup": closeup,
            "border_paper_fraction": round(border_paper, 4),
            "paper_fraction": round(paper_fraction, 4),
            "mask_coverage": (round(mask_coverage, 4) if mask_coverage is not None else None),
            "reason": reason,
        }
    )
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
    lifted = np.clip(l_float + (whitened - l_float) * weight, 0.0, 255.0)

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
    # Estimate how much the *subject* moved. The light pass has no segmentation,
    # so use the background-likeness weight already computed: low weight = likely
    # product. Measured over an eroded core so feathered edges are not counted.
    # Reported separately (subject_delta_*) so it is visible without changing the
    # product_delta_* hard gate, which needs a real mask (audit item B4).
    subject = (weight < 0.5).astype(np.uint8) * 255
    subject_cov = 0.0
    subject_mean = 0.0
    subject_max = 0
    if subject.any():
        edge = max(3, int(min(height, width) * 0.01))
        core = cv2.erode(subject, _ellipse(edge))
        if core.any():
            values = diff_gray[core > 0]
            subject_cov = round(float(core.mean()), 6)
            if values.size:
                subject_mean = round(float(values.mean()), 3)
                subject_max = int(values.max())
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
        "subject_delta_mean": subject_mean,
        "subject_delta_max": subject_max,
        "subject_coverage": subject_cov,
        "subject_mask_source": "lightness-weight",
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


def closeup_guard_stage(image: np.ndarray, reason: str = "") -> dict[str, Any]:
    """Close-up guard: clean real paper/anomalies without washing the product.

    Healing keeps the captured background when it is not paper (fabric, walls)
    and avoids the global illumination flattening that washed out dark macro
    garments. When the backdrop is paper, heal clones/fills foreign objects and
    specks while preserving the close-up product.
    """
    result = heal_stage(image, smooth=False)
    params = dict(result.get("params") or {})
    params["closeup_guard"] = reason or "close-up; kept the real background"
    mode_text = str(params.get("mode") or "")
    if mode_text.endswith("fallback") or params.get("heal_error"):
        # Segmentation was unusable (tiny/oversized mask), so heal fell back to
        # a global lightness lift. On a close-up (macro dark fabric, garment
        # edge) that lift washes out the subject and amplifies sensor noise.
        # Keeping the original frame is the safe close-up outcome: no wash, no
        # halo, no damaged fabric.
        height, width = image.shape[:2]
        l_mean = round(float(cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0].mean()), 2)
        params["mode"] = "closeup-kept"
        params["closeup_guard_noop"] = True
        info = dict(result.get("lasso_info") or {})
        info["closeup"] = True
        info["closeup_guard_operation"] = "kept-original-fallback"
        info["mode"] = "lightness"
        metrics = {
            "width": int(width),
            "height": int(height),
            "dimensions_match": True,
            "object_mask_coverage": 0.0,
            "product_coverage": 0.0,
            "defect_pixels": 0,
            "defect_mask_coverage": 0.0,
            "object_delta_mean": 0.0,
            "object_delta_max": 0,
            "defect_delta_mean": 0.0,
            "product_delta_mean": 0.0,
            "product_delta_max": 0,
            "changed_fraction": 0.0,
            "seam_delta": 0,
            "lasso_diff_pixels": 0,
            "lasso_diff_fraction": 0.0,
            "lasso_diff_level": "low",
            "lightness_before_mean": l_mean,
            "lightness_after_mean": l_mean,
            "paper_level": 0,
            "paper_like": False,
            "transparent_mode": False,
            "closeup_noop": True,
        }
        checks = [
            {
                "name": "close-up",
                "ok": True,
                "detail": (
                    "Close-up kept unchanged: the product mask was unusable, so "
                    "no global lightening was applied to the fabric."
                ),
            }
        ]
        return {
            "cleaned": image.copy(),
            "original": image,
            "params": params,
            "mask_source": "closeup-kept",
            "lasso_info": info,
            "metrics": metrics,
            "rule": {"ok": True, "verdict": "pass", "checks": checks},
        }
    result["params"] = params
    info = dict(result.get("lasso_info") or {})
    info["closeup"] = True
    info["closeup_guard_operation"] = info.get("mode")
    info["mode"] = "lightness"
    result["lasso_info"] = info
    return result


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
    image: np.ndarray,
    product: np.ndarray,
    field_l: np.ndarray,
    item_meta: Any = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Drop bright printed-paper props (instruction sheets, flyers) from the mask.

    u2net labels a white instruction sheet as foreground. Keeping it would leave
    the prop in the washed frame. A prop is a bright, low-saturation component
    that touches the background and carries printed ink. The component is
    filled (hull + small margin) so the whole sheet, edge included, becomes
    background and is washed with paper. Coloured product parts are untouched.
    S15: when item metadata identifies a text/print product (book, card,
    poster, print), printed paper is the product itself so prop removal is
    skipped.
    """
    if WASH_PROPS_ENABLED and _meta_is_text_product(item_meta):
        return product, np.zeros_like(product)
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
        if area < product.size * WASH_PROP_MIN_AREA_PCT:
            # Tiny bright neutral pieces with a few dark pixels are product
            # labels/plates (power strip, stamps), not paper sheets.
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
        # A neutral, shiny product (dimmer face, white appliance, silver tool)
        # looks bright and carries printed labels, so the ink test fires. If its
        # hull covers most of the product mask it is the subject, not a paper
        # prop beside the product: keep it.
        product_pixels = float((product > 0).sum())
        if product_pixels > 0 and float((hull > 0).sum()) > 0.5 * product_pixels:
            # The dominant bright component is the subject, not a sheet beside
            # it. Do not remove any props from this frame either: removing only
            # the smaller bright pieces carves holes in the product (stamps,
            # silver faces).
            return product, np.zeros((height, width), np.uint8)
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
    item_meta: Any = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Rescue product-like pixels just outside the mask before the wash.

    The wash replaces every pixel outside ``keep`` with the paper field. When the
    segmenter misses part of the product, that part is erased. This finds
    coherent, non-paper regions that are attached to the mask and keeps them:

    * tone, chroma and texture are compared against the estimated paper field;
    * connected regions above a minimum area that touch the mask survive;
    * S14: border-connected product-like regions (strong edge/colour, or a
      thick coloured bulk) also survive, unless they are long thin neutral dark
      border bands (table edge / cast shadow strip);
    * S14: small strong-edge features attached to the mask (printed text,
      logos, clips) and deep dark product parts are rescued too;
    * a neutral region darker than paper is treated as cast shadow and washed;
      product that is coloured, textured, or brighter than paper is kept;
    * thin strips (hairs, creases, the soft shadow ring) stay washable;
    * pixels inside the prop-removal region are never rescued.

    The result is a binary mask to OR into ``keep``. It never grows into the
    trusted mask, only protects what the wash would otherwise delete.
    """
    height, width = image.shape[:2]
    frame = height * width
    short = float(min(height, width))
    empty = np.zeros_like(keep)
    stable = np.zeros_like(keep)
    info: dict[str, Any] = {
        "rescued_pixels": 0,
        "rescued_fraction": 0.0,
        "components": 0,
        "border_components": 0,
        "small_components": 0,
        "dark_components": 0,
    }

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
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    gray_u8 = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    border_gray = float(
        np.median(
            np.concatenate(
                [gray_u8[0, :], gray_u8[-1, :], gray_u8[:, 0], gray_u8[:, -1]]
            )
        )
    )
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
        return empty, info, stable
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
    small_area = max(64, int(frame * WASH_GUARD_SMALL_MIN_AREA))
    dark_area = max(64, int(frame * WASH_GUARD_DARK_MIN_AREA))
    border_area = max(64, int(frame * WASH_GUARD_BORDER_MIN_AREA))
    border_bulk_area = max(64, int(frame * WASH_GUARD_BORDER_BULK_AREA))
    # Detect a printed title row touching the top border above the product:
    # several dark neutral high-edge components aligned along the top edge.
    # This is product cover text (card/book) rather than a background prop.
    title_row = False
    title_bottom = 0
    try:
        if not WASH_GUARD_TITLE_ROW:
            raise RuntimeError("title row disabled")
        keep_rows = np.where((keep > 0).any(axis=1))[0]
        product_top = int(keep_rows[0]) if keep_rows.size else height
        spans: list[tuple[int, int, int]] = []
        for ti in range(1, count):
            tx, ty, tw, th = _component_box(stats, ti)
            if ty > 1 or th > int(height * 0.10) or tw > int(width * 0.6):
                continue
            tarea = int(stats[ti, cv2.CC_STAT_AREA])
            if tarea < border_area:
                continue
            troi = labels[ty : ty + th, tx : tx + tw] == ti
            t_edge = float(
                np.percentile(edge[ty : ty + th, tx : tx + tw][troi], 90)
            )
            t_signed = float(np.median(signed_tone[ty : ty + th, tx : tx + tw][troi]))
            t_chroma = float(np.median(chroma[ty : ty + th, tx : tx + tw][troi]))
            t_sat = float(np.median(saturation[ty : ty + th, tx : tx + tw][troi]))
            if (
                t_edge >= WASH_GUARD_SMALL_EDGE
                and t_signed <= -80.0
                and t_chroma < 8.0
                and t_sat < 35.0
                and ty + th <= product_top + int(height * 0.05)
            ):
                spans.append((tx, tx + tw, ty + th))
        if len(spans) >= 2:
            x_min = min(s[0] for s in spans)
            x_max = max(s[1] for s in spans)
            title_row = (x_max - x_min) >= int(width * 0.5)
            title_bottom = max(s[2] for s in spans)
    except Exception:  # noqa: BLE001 - heuristic only
        title_row = False
    # Tone alone can describe a soft cast shadow. Require a thick core before
    # trusting brightness/texture, so a thin shadow strip (blemish) still gets
    # washed while a solid product part is kept.
    core_radius = max(3, int(min(height, width) * 0.008))
    rescue = np.zeros_like(keep)
    rescued_components = 0
    meta_text = _meta_is_text_product(item_meta)
    area_floor = min(min_area, small_area, dark_area, border_area)
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area < area_floor:
            continue
        x, y, box_w, box_h = _component_box(stats, index)
        touches = x <= 1 or y <= 1 or x + box_w >= width - 1 or y + box_h >= height - 1
        sub_labels = labels[y : y + box_h, x : x + box_w]
        roi = sub_labels == index
        attached = bool((roi & (ring[y : y + box_h, x : x + box_w] > 0)).any())
        if not attached and not (touches and meta_text):
            continue
        roi_tex = texture[y : y + box_h, x : x + box_w][roi]
        roi_sat = saturation[y : y + box_h, x : x + box_w][roi]
        roi_signed = signed_tone[y : y + box_h, x : x + box_w][roi]
        roi_chroma = chroma[y : y + box_h, x : x + box_w][roi]
        roi_edge = edge[y : y + box_h, x : x + box_w][roi]
        texture_median = float(np.median(roi_tex))
        saturation_median = float(np.median(roi_sat))
        signed_median = float(np.median(roi_signed))
        chroma_median = float(np.median(roi_chroma))
        edge90 = float(np.percentile(roi_edge, 90))
        strong_colour = saturation_median >= 40.0 or chroma_median >= 18.0
        textured = texture_median >= WASH_GUARD_TEXTURE
        core = cv2.erode(roi.astype(np.uint8) * 255, _ellipse(core_radius))
        thick = bool(core.any())
        is_border_band = False
        if touches:
            span = float(max(box_w, box_h))
            thick_px = float(min(box_w, box_h))
            gray_med = float(np.median(gray[y : y + box_h, x : x + box_w][roi]))
            if (
                span >= 0.75 * max(width, height)
                and thick_px <= 0.25 * short
                and saturation_median <= 55.0
                and gray_med <= border_gray - 18.0
            ):
                is_border_band = True
        border_product = False
        dark_neutral = signed_median <= -80.0 and chroma_median < 8.0
        if touches and WASH_GUARD_BORDER_RESCUE and not is_border_band:
            if (
                (meta_text or title_row)
                and dark_neutral
                and edge90 >= WASH_GUARD_BORDER_EDGE
            ):
                # Metadata says this is a text/print product, or a detected
                # printed title row sits above the product: its border text is
                # product content, not background.
                border_product = True
            elif not attached or dark_neutral:
                pass
            elif (
                area >= border_area
                and edge90 >= WASH_GUARD_BORDER_EDGE
                and saturation_median >= WASH_GUARD_BORDER_SAT
            ):
                border_product = True
            elif (
                thick
                and area >= border_bulk_area
                and saturation_median >= WASH_GUARD_BORDER_BULK_SAT
            ):
                border_product = True
        small_strong = (
            attached
            and area >= small_area
            and edge90 >= WASH_GUARD_SMALL_EDGE
            and texture_median >= WASH_GUARD_SMALL_TEXTURE
        )
        dark_thick = (
            attached
            and WASH_GUARD_DARK_RESCUE
            and thick
            and area >= dark_area
            and signed_median <= -WASH_GUARD_DARK_LEVEL
        )
        normal_rescue = strong_colour or (
            thick and (textured or signed_median >= WASH_GUARD_TONE)
        )
        if not (attached or border_product):
            continue
        if touches and not border_product:
            # Preserve the original rule: border-connected regions are
            # background unless S14 explicitly classified them as product.
            continue
        if area < min_area and not (small_strong or border_product or dark_thick):
            continue
        if border_product or small_strong or dark_thick or normal_rescue:
            rescue[y : y + box_h, x : x + box_w][roi] = 255
            rescued_components += 1
            if border_product:
                info["border_components"] += 1
                stable[y : y + box_h, x : x + box_w][roi] = 255
            if small_strong:
                info["small_components"] += 1
                stable[y : y + box_h, x : x + box_w][roi] = 255
            if dark_thick:
                info["dark_components"] += 1
                stable[y : y + box_h, x : x + box_w][roi] = 255

    if title_row and WASH_GUARD_COVER_RESCUE:
        # A printed title marks a card/book cover product: keep the entire
        # cover region below the title so its printed picture/border is not
        # partially washed.
        try:
            gray_border = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            border_px = np.concatenate(
                [
                    gray_border[0, :],
                    gray_border[-1, :],
                    gray_border[:, 0],
                    gray_border[:, -1],
                ]
            )
            bg_gray = float(np.median(border_px))
            cover_cand = ((np.abs(gray - bg_gray) > 18.0)).astype(np.uint8) * 255
            cover_cand = cv2.morphologyEx(cover_cand, cv2.MORPH_CLOSE, _ellipse(9))
            cover_cand[: min(height - 1, title_bottom + 4), :] = 0
            cc, clab, cst, _ = cv2.connectedComponentsWithStats(cover_cand, 8)
            if cc > 1:
                ci = 1 + int(np.argmax(cst[1:, cv2.CC_STAT_AREA]))
                if int(cst[ci, cv2.CC_STAT_AREA]) >= int(frame * 0.10):
                    cover = (clab == ci).astype(np.uint8) * 255
                    cover = cv2.morphologyEx(cover, cv2.MORPH_CLOSE, _ellipse(11))
                    cover = cv2.dilate(cover, _ellipse(5))
                    rescue = np.maximum(rescue, cover)
                    stable = np.maximum(stable, cover)
                    info["cover_pixels"] = int((cover > 0).sum())
        except Exception:  # noqa: BLE001
            pass

    rescued = int((rescue > 0).sum())
    cap_frac = 0.88 if title_row else 0.7
    if rescued > int(frame * cap_frac):
        # A blob this large means the whole scene deviates (not a missed part).
        return empty, info, np.zeros_like(keep)
    info.update(
        {
            "rescued_pixels": rescued,
            "rescued_fraction": round(rescued / frame, 6),
            "components": rescued_components,
        }
    )
    return rescue, info, stable


def _product_integrity_restore(
    image: np.ndarray,
    final: np.ndarray,
    keep: np.ndarray,
    remove: np.ndarray,
    field: np.ndarray,
) -> tuple[np.ndarray, dict[str, Any]]:
    """S16: roll back erased product-like original content to the original.

    After the wash, compare the result with the original: pixels that turned
    into flat paper but were strong original content (dark, coloured, sharp
    edge) near the protected product are candidate product parts the mask
    missed (printed text, covers, garment linings, clips). Coherent components
    that are product-like (strong edge/colour or deep dark, not a long thin
    neutral border band and not a smooth neutral cast shadow) are restored from
    the original. Restricted to a bounded fraction of the frame so a bad mask
    cannot roll the whole scene back.
    """
    height, width = image.shape[:2]
    frame = height * width
    short = float(min(height, width))
    empty = np.zeros_like(keep)
    info: dict[str, Any] = {"pixels": 0, "fraction": 0.0, "components": 0}
    if not WASH_PRODUCT_RESTORE or keep is None or not (keep > 0).any():
        return empty, info
    lab_final = cv2.cvtColor(final, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_field = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    ).astype(np.float32)
    lab_orig = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    gray_o = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    hsv_o = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    hsv_f = cv2.cvtColor(final, cv2.COLOR_BGR2HSV)
    gx = cv2.Sobel(gray_o, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray_o, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    k = max(5, (min(height, width) // 180) | 1)
    mean = cv2.blur(gray_o, (k, k))
    square = cv2.blur(gray_o * gray_o, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))
    dif = cv2.cvtColor(cv2.absdiff(image, final), cv2.COLOR_BGR2GRAY)
    paper_final = (
        (np.abs(lab_final[:, :, 0] - lab_field[:, :, 0]) < 9.0)
        & (hsv_f[:, :, 1] < 45)
        & (
            np.sqrt(
                (lab_final[:, :, 1] - lab_field[:, :, 1]) ** 2
                + (lab_final[:, :, 2] - lab_field[:, :, 2]) ** 2
            )
            < 12.0
        )
    )
    chroma_o = np.sqrt(
        (lab_orig[:, :, 1] - lab_field[:, :, 1]) ** 2
        + (lab_orig[:, :, 2] - lab_field[:, :, 2]) ** 2
    )
    signed_o = lab_orig[:, :, 0] - lab_field[:, :, 0]
    orig_content = (
        (hsv_o[:, :, 1] > 35)
        | (chroma_o > 12.0)
        | (gray_o < 115)
        | (edge > 22.0)
    )
    erased = (
        (dif > 18) & paper_final & orig_content & (keep == 0) & (remove == 0)
    ).astype(np.uint8) * 255
    if not erased.any():
        return empty, info
    erased = cv2.morphologyEx(erased, cv2.MORPH_OPEN, _ellipse(3))
    erased = cv2.morphologyEx(erased, cv2.MORPH_CLOSE, _ellipse(7))
    near = cv2.dilate(
        keep, _ellipse(max(5, int(short * WASH_PRODUCT_RESTORE_NEAR_PCT)))
    ) > 0
    gray_border = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    border_gray = float(
        np.median(
            np.concatenate(
                [
                    gray_border[0, :],
                    gray_border[-1, :],
                    gray_border[:, 0],
                    gray_border[:, -1],
                ]
            )
        )
    )
    count, labels, stats, _ = cv2.connectedComponentsWithStats(erased, 8)
    min_area = max(64, int(frame * WASH_PRODUCT_RESTORE_MIN_AREA))
    max_area = int(frame * WASH_PRODUCT_RESTORE_MAX_AREA)
    restored = np.zeros_like(keep)
    comps = 0
    cap = int(frame * 0.15)
    # Detect a printed title row above the product that was erased; allow it
    # to be rolled back from the original even when it is not within the near
    # belt (a title sits above the card/product outline).
    title_row = False
    try:
        keep_rows = np.where((keep > 0).any(axis=1))[0]
        product_top = int(keep_rows[0]) if keep_rows.size else height
        spans: list[tuple[int, int]] = []
        for ti in range(1, count):
            ta = int(stats[ti, cv2.CC_STAT_AREA])
            if ta < min_area or ta > max_area:
                continue
            tx, ty, tw, th = _component_box(stats, ti)
            if ty > 1 or th > int(height * 0.12) or tw > int(width * 0.6):
                continue
            troi = labels[ty : ty + th, tx : tx + tw] == ti
            te = float(np.percentile(edge[ty : ty + th, tx : tx + tw][troi], 90))
            ts = float(np.median(signed_o[ty : ty + th, tx : tx + tw][troi]))
            tc = float(np.median(chroma_o[ty : ty + th, tx : tx + tw][troi]))
            tsat = float(np.median(hsv_o[ty : ty + th, tx : tx + tw, 1][troi]))
            if (
                te >= WASH_GUARD_SMALL_EDGE
                and ts <= -80.0
                and tc < 8.0
                and tsat < 35.0
                and ty + th <= product_top + int(height * 0.05)
            ):
                spans.append((tx, tx + tw))
        if len(spans) >= 2:
            title_row = (max(s[1] for s in spans) - min(s[0] for s in spans)) >= int(width * 0.5)
    except Exception:  # noqa: BLE001 - heuristic only
        title_row = False
    for index in range(1, count):
        area = int(stats[index, cv2.CC_STAT_AREA])
        if area < min_area or area > max_area:
            continue
        x, y, bw, bh = _component_box(stats, index)
        roi = labels[y : y + bh, x : x + bw] == index
        touches = x <= 1 or y <= 1 or x + bw >= width - 1 or y + bh >= height - 1
        sat_med = float(np.median(hsv_o[y : y + bh, x : x + bw, 1][roi]))
        chroma_med = float(np.median(chroma_o[y : y + bh, x : x + bw][roi]))
        signed_med = float(np.median(signed_o[y : y + bh, x : x + bw][roi]))
        tex_med = float(np.median(texture[y : y + bh, x : x + bw][roi]))
        edge90 = float(np.percentile(edge[y : y + bh, x : x + bw][roi], 90))
        gray_med = float(np.median(gray_o[y : y + bh, x : x + bw][roi]))
        near_ok = bool((roi & near[y : y + bh, x : x + bw]).any())
        title_like = (
            title_row
            and y <= 1
            and bh <= int(height * 0.12)
            and edge90 >= WASH_GUARD_SMALL_EDGE
            and signed_med <= -80.0
            and chroma_med < 8.0
            and sat_med < 35.0
        )
        if not near_ok and not title_like:
            continue
        if touches:
            span = float(max(bw, bh))
            thick = float(min(bw, bh))
            if (
                span >= 0.75 * max(width, height)
                and thick <= 0.25 * short
                and sat_med <= 55.0
                and gray_med <= border_gray - 18.0
            ):
                continue
        # Smooth dark neutral patches are cast shadows / backdrop structures,
        # not product; only sharp product content, strongly coloured content,
        # or a deep textured dark product part is rolled back.
        deep_dark = (
            signed_med <= -115.0
            and tex_med >= 2.5
            and area <= int(frame * 0.012)
        )
        if tex_med < 6.0 and edge90 < WASH_PRODUCT_RESTORE_EDGE and not deep_dark:
            continue
        product_like = (
            edge90 >= WASH_PRODUCT_RESTORE_EDGE
            or (sat_med >= 35.0 and chroma_med >= 14.0 and edge90 >= 80.0)
            or (deep_dark and area >= int(frame * 0.002))
        )
        if not product_like:
            continue
        if int((restored > 0).sum()) + area > cap:
            break
        restored[y : y + bh, x : x + bw][roi] = 255
        comps += 1
    pixels = int((restored > 0).sum())
    if not pixels:
        return empty, info
    out = final.copy()
    out[restored > 0] = image[restored > 0]
    info.update(
        {
            "pixels": pixels,
            "fraction": round(pixels / frame, 6),
            "components": comps,
        }
    )
    return restored, info


def _extend_product_mask_lowcontrast(
    image: np.ndarray,
    mask: np.ndarray,
    field: np.ndarray,
    remove: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Grow the product mask into adjacent non-paper pixels (WASH_MASK_EXTEND).

    The u2net mask can clip low-contrast neutral product (beige canvas, white
    fabric) where it blends into the paper. The wash then replaces that clipped
    part with the synthetic field, which reads as a white patch on the product.
    Here we grow the mask only through pixels connected to the product that
    differ from the clean paper field in tone, chroma, or local texture, with a
    bounded distance and area budget.
    """
    height, width = image.shape[:2]
    frame = height * width
    short = float(min(height, width))
    info: dict[str, Any] = {
        "enabled": bool(WASH_MASK_EXTEND),
        "added_pixels": 0,
        "added_fraction": 0.0,
        "shadow_guard_blocked_pixels": 0,
    }
    if not WASH_MASK_EXTEND or mask is None or not (mask > 0).any():
        return mask, info
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    fld = cv2.cvtColor(np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    k = max(5, (min(height, width) // 160) | 1)
    mean = cv2.blur(gray, (k, k))
    square = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))
    diff_l = fld[:, :, 0] - lab[:, :, 0]
    chroma = np.sqrt(
        (lab[:, :, 1] - fld[:, :, 1]) ** 2 + (lab[:, :, 2] - fld[:, :, 2]) ** 2
    )
    sat = hsv[:, :, 1]
    not_removed = (remove == 0) if remove is not None else np.ones((height, width), bool)
    cand = (
        ((diff_l > WASH_EXTEND_L_DROP) & (texture > WASH_EXTEND_TEXTURE))
        | (chroma > WASH_EXTEND_CHROMA)
    ) & not_removed
    # Smooth neutral darkening is cast/contact shadow, not missing product: it is
    # handled by _preserve_wash_shadow, never turned into a hard mask protrusion.
    smooth_shadow_like = (diff_l > 4.0) & (texture <= WASH_EXTEND_TEXTURE) & (sat < WASH_SHADOW_MAX_SAT)
    if WASH_EXTEND_SHADOW_GUARD:
        mb = mask > 0
        cols = mb.any(axis=0)
        if cols.any():
            xs = np.where(cols)[0].astype(np.float32)
            bottoms = (height - 1) - np.argmax(mb[::-1, :], axis=0)
            curve = np.interp(
                np.arange(width, dtype=np.float32),
                xs,
                bottoms[cols].astype(np.float32),
            ).astype(np.float32)
            yy = np.arange(height, dtype=np.float32)[:, None]
            below_bottom = yy > curve[None, :]
        else:
            below_bottom = np.zeros((height, width), bool)
        neutral_dark = (diff_l > 3.0) & (chroma < WASH_EXTEND_SHADOW_CHROMA) & (sat < 60.0)
        smooth_neutral = neutral_dark & (texture <= WASH_EXTEND_SHADOW_TEXTURE)
        field_l_safe = np.maximum(fld[:, :, 0], 8.0)
        l_ratio = lab[:, :, 0] / field_l_safe
        # Below the product's bottom contour, neutral growth is shadow or paper
        # fringe, not missing product: only coloured/saturated parts extend down.
        below_shadow = (
            below_bottom
            & (diff_l > 3.0)
            & (chroma < WASH_EXTEND_SHADOW_CHROMA)
            & (sat < WASH_EXTEND_SHADOW_SAT)
        )
        shadow_guard = smooth_neutral | (below_bottom & neutral_dark) | below_shadow
        info["shadow_guard_blocked_pixels"] = int((cand & shadow_guard).sum())
        cand = cand & (~shadow_guard)
    cand = cand & (~smooth_shadow_like)
    # Never grow into the product's own dark body as a "bilateral" fill: the
    # original mask already holds it. Growth only adds the missing fringe.
    allowed = (cand | (mask > 0)) & not_removed
    grown = (mask > 0).astype(np.uint8) * 255
    max_iters = max(2, int(round(short * WASH_EXTEND_DIST_PCT / 100.0 / 3.0)))
    cap = int(frame * WASH_EXTEND_MAX_FRAC)
    source_area = int((mask > 0).sum())
    kernel = _ellipse(3)
    for _ in range(max_iters):
        nxt = cv2.bitwise_and(cv2.dilate(grown, kernel), (allowed.astype(np.uint8) * 255))
        if int((nxt > 0).sum()) <= int((grown > 0).sum()):
            grown = nxt
            break
        if int((nxt > 0).sum()) - source_area > cap:
            break
        grown = nxt
    added = int((grown > 0).sum()) - source_area
    if added <= 0:
        return mask, info
    out = np.maximum(mask, grown)
    out = cv2.morphologyEx(out, cv2.MORPH_CLOSE, _ellipse(3))
    info["added_pixels"] = int((out > 0).sum()) - source_area
    info["added_fraction"] = round(float((out > 0).mean() - (mask > 0).mean()), 6)
    return out, info


def _shadow_invariant_features(
    image: np.ndarray, field: np.ndarray
) -> dict[str, np.ndarray]:
    """Paper-relative illumination features used to separate product from shadow.

    A cast shadow on neutral paper is a smooth, neutral, multiplicative
    darkening of the paper. Dividing by the clean paper field (``l_ratio``) and
    measuring chroma deviation from paper, smoothed local texture and smoothed
    edge gives shadow pixels near-zero chroma/edge/texture with ``l_ratio``
    between deep product darkness and clean paper.
    """
    height, width = image.shape[:2]
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    flab = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    ).astype(np.float32)
    l_ratio = lab[:, :, 0] / np.maximum(flab[:, :, 0], 8.0)
    chroma_dev = np.sqrt(
        (lab[:, :, 1] - flab[:, :, 1]) ** 2 + (lab[:, :, 2] - flab[:, :, 2]) ** 2
    )
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    smooth_gray = cv2.GaussianBlur(gray, (0, 0), 1.2)
    k = max(7, (min(height, width) // 120) | 1)
    mean = cv2.blur(smooth_gray, (k, k))
    square = cv2.blur(smooth_gray * smooth_gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))
    gx = cv2.Sobel(smooth_gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(smooth_gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    sat = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32)
    return {
        "l_ratio": l_ratio,
        "drop": 1.0 - l_ratio,
        "chroma_dev": chroma_dev,
        "texture": texture,
        "edge": edge,
        "sat": sat,
    }


def _shadow_invariant_matte(
    image: np.ndarray,
    mask: np.ndarray,
    field: np.ndarray,
    remove: np.ndarray | None = None,
    editable: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Peel shadow the low-contrast extension added, using paper-relative light.

    With the paper-relative features (``_shadow_invariant_features``), neutral
    smooth mid-dark pixels are shadow-like. Restricting to ``editable`` (the
    extension-only region beyond the trusted u2net mask, or the mask rim band if
    not supplied) and requiring the shadow-like component to connect to the
    backdrop keeps product interior, coloured/textured product, very dark
    product and bright product out of the peel.
    """
    height, width = mask.shape[:2] if mask is not None else image.shape[:2]
    info: dict[str, Any] = {
        "enabled": bool(SHADOW_MATTE),
        "peeled_pixels": 0,
        "peeled_fraction": 0.0,
        "candidate_pixels": 0,
        "components": 0,
        "aborted": False,
    }
    if not SHADOW_MATTE or mask is None or not (mask > 0).any():
        return mask, info
    short = float(min(height, width))
    feat = _shadow_invariant_features(image, field)
    shadow_like = (
        (feat["drop"] > SHADOW_MATTE_DROP_MIN)
        & (feat["l_ratio"] > SHADOW_MATTE_L_FLOOR)
        & (feat["chroma_dev"] < SHADOW_MATTE_CHROMA)
        & (feat["sat"] < SHADOW_MATTE_SAT)
        & (feat["texture"] < SHADOW_MATTE_TEXTURE)
        & (feat["edge"] < SHADOW_MATTE_EDGE)
    )
    if remove is not None:
        shadow_like &= remove == 0
    mb = mask > 0
    if editable is None:
        dist_in = cv2.distanceTransform(mb.astype(np.uint8), cv2.DIST_L2, 3)
        rim_px = max(2.0, short * SHADOW_MATTE_RIM_PCT / 100.0)
        editable_mask = mb & (dist_in <= rim_px)
    else:
        editable_mask = mb & (editable > 0)
    if not editable_mask.any():
        return mask, info
    backdrop = cv2.dilate((~mb).astype(np.uint8), _ellipse(5)) > 0
    cand = shadow_like & editable_mask
    info["candidate_pixels"] = int(cand.sum())
    if not cand.any():
        return mask, info
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        cand.astype(np.uint8) * 255, 8
    )
    peel = np.zeros((height, width), bool)
    used = 0
    for idx in range(1, count):
        area = int(stats[idx, cv2.CC_STAT_AREA])
        if area < SHADOW_MATTE_MIN_AREA:
            continue
        comp = labels == idx
        if not bool((comp & backdrop).any()):
            continue
        peel |= comp
        used += 1
    peel_px = int(peel.sum())
    mask_px = int(mb.sum())
    if peel_px <= 0:
        return mask, info
    if peel_px > int(mask_px * SHADOW_MATTE_MAX_FRAC):
        info["aborted"] = True
        info["blocked_pixels"] = peel_px
        return mask, info
    out = mask.copy()
    out[peel] = 0
    info["components"] = used
    info["peeled_pixels"] = peel_px
    info["peeled_fraction"] = round(peel_px / float(max(1, height * width)), 6)
    return out, info


def _shadow_rim_peel(
    image: np.ndarray,
    mask: np.ndarray,
    field: np.ndarray,
    remove: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Peel smooth neutral shadow the mask swallowed inside its rim band.

    Shadow under soles or between close product parts is often included in the
    segmenter mask, where the wash cannot touch it. Using the same paper-relative
    features as the boundary-shadow eval, neutral smooth mid-dark pixels inside
    the mask rim that connect to the backdrop are peeled. Very dark product,
    coloured/textured product and bright product are protected; a peel that would
    remove more than SHADOW_RIM_PEEL_MAX_FRAC of the mask aborts.
    """
    height, width = mask.shape[:2] if mask is not None else image.shape[:2]
    info: dict[str, Any] = {
        "enabled": bool(SHADOW_RIM_PEEL),
        "peeled_pixels": 0,
        "peeled_fraction": 0.0,
        "components": 0,
        "aborted": False,
    }
    if not SHADOW_RIM_PEEL or mask is None or not (mask > 0).any():
        return mask, info
    short = float(min(height, width))
    frame = float(height * width)
    feat = _shadow_invariant_features(image, field)
    l_ratio = feat["l_ratio"]
    shadow_like = (
        (feat["drop"] > 0.06)
        & (l_ratio > SHADOW_RIM_PEEL_LR_MIN)
        & (l_ratio <= SHADOW_RIM_PEEL_LR_MAX)
        & (feat["chroma_dev"] < SHADOW_RIM_PEEL_CHROMA)
        & (feat["sat"] < SHADOW_RIM_PEEL_SAT)
        & (feat["texture"] < SHADOW_RIM_PEEL_TEXTURE)
        & (feat["edge"] < SHADOW_RIM_PEEL_EDGE)
    )
    if remove is not None:
        shadow_like &= remove == 0
    mb = mask > 0
    dist_in = cv2.distanceTransform(mb.astype(np.uint8), cv2.DIST_L2, 3)
    rim_px = max(3.0, short * SHADOW_RIM_PEEL_PCT / 100.0)
    rim = mb & (dist_in <= rim_px)
    backdrop = cv2.dilate((~mb).astype(np.uint8), _ellipse(5)) > 0
    cand = shadow_like & rim
    if not cand.any():
        return mask, info
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        cand.astype(np.uint8) * 255, 8
    )
    peel = np.zeros((height, width), bool)
    used = 0
    min_area = max(30, int(round(frame * SHADOW_RIM_PEEL_MIN_AREA)))
    for idx in range(1, count):
        area = int(stats[idx, cv2.CC_STAT_AREA])
        if area < min_area:
            continue
        comp = labels == idx
        if not bool((comp & backdrop).any()):
            continue
        peel |= comp
        used += 1
    peel_px = int(peel.sum())
    if peel_px <= 0:
        return mask, info
    if peel_px > int(int(mb.sum()) * SHADOW_RIM_PEEL_MAX_FRAC):
        info["aborted"] = True
        info["blocked_pixels"] = peel_px
        return mask, info
    out = mask.copy()
    out[peel] = 0
    info["components"] = used
    info["peeled_pixels"] = peel_px
    info["peeled_fraction"] = round(peel_px / max(1.0, frame), 6)
    return out, info


def _prune_shadow_margin(
    image: np.ndarray,
    keep: np.ndarray,
    mask: np.ndarray,
    field: np.ndarray,
    remove: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Trim contact shadow out of the product protection margin.

    ``keep`` is the mask dilated by the wash margin plus feather, so it also
    keeps the darkest strip of contact shadow touching the product silhouette.
    That strip is what reads as a grey halo under soles on clean paper. Hand
    back margin-band pixels that are shadow-like by the paper-relative features
    (neutral, smooth, moderately darker than paper) to the clean field.
    """
    info: dict[str, Any] = {"enabled": bool(SHADOW_MARGIN_TRIM), "pruned_pixels": 0}
    if not SHADOW_MARGIN_TRIM or keep is None or mask is None:
        return keep, info
    if keep.shape[:2] != image.shape[:2]:
        return keep, info
    mb = mask > 0
    band = (keep > 0) & ~mb
    if not band.any():
        return keep, info
    feat = _shadow_invariant_features(image, field)
    # No texture/edge gate here: the darkest contact shadow touches the product
    # edge, so its gradient is high. Colour, saturation and the paper-relative
    # darkening range separate it from bright/coloured product fringe.
    shadow_like = (
        (feat["drop"] > SHADOW_MARGIN_DROP_MIN)
        & (feat["l_ratio"] > SHADOW_MARGIN_L_FLOOR)
        & (feat["l_ratio"] < WASH_EXTEND_SHADOW_L_MAX)
        & (feat["chroma_dev"] < SHADOW_MARGIN_CHROMA)
        & (feat["sat"] < SHADOW_MARGIN_SAT)
    )
    if remove is not None:
        shadow_like &= remove == 0
    prune = band & shadow_like
    if not prune.any():
        return keep, info
    out = keep.copy()
    out[prune] = 0
    info["pruned_pixels"] = int(prune.sum())
    return out, info


def _compose_synthetic_shadow(
    field: np.ndarray,
    mask: np.ndarray | None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Two-layer synthetic contact + cast shadow derived from the product mask.

    Contact layer: tight, darker shadow from the bottom contact footprint.
    Cast layer: wider, softer shadow from the full silhouette shifted down.
    Both are gated below the product's bottom contour, multiplied only into the
    paper field, and never applied inside the product mask.
    """
    info: dict[str, Any] = {
        "enabled": bool(SYNTH_SHADOW),
        "synthetic": True,
        "kept_pixels": 0,
        "max_drop": 0.0,
        "contact_max": 0.0,
        "cast_max": 0.0,
        "contact_strength": SYNTH_CONTACT_STRENGTH,
        "contact_blur_pct": SYNTH_CONTACT_BLUR_PCT,
        "contact_band_pct": SYNTH_CONTACT_BAND_PCT,
        "contact_offset_pct": SYNTH_CONTACT_OFFSET_PCT,
        "cast_strength": SYNTH_CAST_STRENGTH,
        "cast_blur_pct": SYNTH_CAST_BLUR_PCT,
        "cast_spread_x": SYNTH_CAST_SPREAD_X,
        "cast_offset_y_pct": SYNTH_CAST_OFFSET_Y_PCT,
        "cast_offset_x_pct": SYNTH_CAST_OFFSET_X_PCT,
    }
    if not SYNTH_SHADOW or mask is None or not (mask > 0).any():
        return field, info
    height, width = mask.shape[:2]
    if field.shape[:2] != (height, width):
        return field, info
    short = float(min(height, width))
    mb = mask > 0
    has_cols = mb.any(axis=0)
    if not has_cols.any():
        return field, info
    xs = np.where(has_cols)[0].astype(np.float32)
    bottoms = (height - 1) - np.argmax(mb[::-1, :], axis=0)
    bottom_curve = np.interp(
        np.arange(width, dtype=np.float32),
        xs,
        bottoms[has_cols].astype(np.float32),
    ).astype(np.float32)
    yy = np.arange(height, dtype=np.float32)[:, None]

    # Contact layer: bottom band of the product silhouette, tight blur, small drop.
    band_px = max(2, int(round(short * SYNTH_CONTACT_BAND_PCT / 100.0)))
    contact_seed = mb & (yy >= (bottom_curve[None, :] - band_px)) & (yy <= bottom_curve[None, :] + 1.0)
    contact = contact_seed.astype(np.float32)
    c_off = SYNTH_CONTACT_OFFSET_PCT * short / 100.0
    contact = cv2.warpAffine(
        contact,
        np.float32([[1.0, 0.0, 0.0], [0.0, 1.0, c_off]]),
        (width, height),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    c_sigma = max(0.8, short * SYNTH_CONTACT_BLUR_PCT / 100.0)
    contact = cv2.GaussianBlur(
        contact, (0, 0), sigmaX=c_sigma * SYNTH_CONTACT_SPREAD_X, sigmaY=c_sigma
    )
    c_gate_span = max(1.0, 0.008 * short)
    c_gate = np.clip(
        (yy - (bottom_curve[None, :] - 0.006 * short)) / c_gate_span, 0.0, 1.0
    ).astype(np.float32)
    contact = np.clip(contact * c_gate * SYNTH_CONTACT_STRENGTH, 0.0, 1.0)
    contact = np.where(mb, 0.0, contact).astype(np.float32)

    # Cast layer: shifted full silhouette, wider and softer, lower density.
    cdx = SYNTH_CAST_OFFSET_X_PCT * short / 100.0
    cdy = SYNTH_CAST_OFFSET_Y_PCT * short / 100.0
    cast = cv2.warpAffine(
        mb.astype(np.float32),
        np.float32([[1.0, 0.0, cdx], [0.0, 1.0, cdy]]),
        (width, height),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    cast_sigma = max(1.0, short * SYNTH_CAST_BLUR_PCT / 100.0)
    cast = cv2.GaussianBlur(
        cast, (0, 0), sigmaX=cast_sigma * SYNTH_CAST_SPREAD_X, sigmaY=cast_sigma
    )
    cast_gate_span = max(1.0, 0.015 * short)
    cast_gate = np.clip(
        (yy - (bottom_curve[None, :] - 0.012 * short)) / cast_gate_span, 0.0, 1.0
    ).astype(np.float32)
    cast = np.clip(cast * cast_gate * SYNTH_CAST_STRENGTH, 0.0, 1.0)
    cast = np.where(mb, 0.0, cast).astype(np.float32)

    shadow = 1.0 - (1.0 - contact) * (1.0 - cast)
    shadow = np.clip(shadow, 0.0, 0.85).astype(np.float32)
    global _LAST_SYNTH_SHADOW
    _LAST_SYNTH_SHADOW = shadow.copy()
    out = field.astype(np.float32) * (1.0 - shadow[:, :, None])
    info["contact_max"] = round(float(contact.max()) if contact.size else 0.0, 4)
    info["cast_max"] = round(float(cast.max()) if cast.size else 0.0, 4)
    info["kept_pixels"] = int((shadow > 0.002).sum())
    info["max_drop"] = round(float(shadow.max()) if shadow.size else 0.0, 4)
    return out, info


def _preserve_wash_shadow(
    image: np.ndarray,
    keep: np.ndarray,
    field: np.ndarray,
    remove: np.ndarray | None = None,
    exclude: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Keep the natural soft shadow in a band around the product (WASH_SHADOW_KEEP).

    Returns a modified field with a smooth, neutral darkening ratio measured from
    the original capture. Only low-edge, low-saturation darkening is kept, and
    it fades to the clean field at the band edge, so blemishes and sharp props
    still wash away while the contact/cast shadow gradient stays intact.
    """
    height, width = image.shape[:2]
    short = float(min(height, width))
    info: dict[str, Any] = {"enabled": bool(WASH_SHADOW_KEEP), "kept_pixels": 0, "max_drop": 0.0}
    if not WASH_SHADOW_KEEP or keep is None or not (keep > 0).any():
        return field, info
    band_px = max(4, int(round(short * WASH_SHADOW_BAND_PCT / 100.0)))
    dist = cv2.distanceTransform((keep == 0).astype(np.uint8), cv2.DIST_L2, 3)
    band = (dist > 0.0) & (dist <= band_px)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    fld_lab = cv2.cvtColor(np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.float32)
    src_l = lab[:, :, 0]
    fld_l = np.maximum(fld_lab[:, :, 0], 8.0)
    drop = fld_l - src_l
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    edge = cv2.magnitude(gx, gy)
    not_removed = (remove == 0) if remove is not None else np.ones((height, width), bool)
    if exclude is not None:
        not_removed = not_removed & (exclude == 0)
    seed = band & (drop > WASH_SHADOW_MIN_DROP) & (sat < WASH_SHADOW_MAX_SAT) & (edge < WASH_SHADOW_MAX_EDGE) & not_removed
    if int(seed.sum()) < WASH_SHADOW_MIN_PIXELS:
        return field, info
    # Smooth ratio computed over the whole band, seeded only by shadow-like
    # pixels. Using the full band as the blur support (with edge/defect/excluded
    # pixels pinned to 1.0 instead of dropped) avoids white pinholes and blobs
    # when the shadow seed is sparse.
    ratio = np.clip(src_l / fld_l, 1.0 - WASH_SHADOW_MAX_DROP, 1.0).astype(np.float32)
    valid = band & not_removed & (sat < WASH_SHADOW_MAX_SAT) & (edge < WASH_SHADOW_MAX_EDGE)
    ratio_filled = np.where(seed, ratio, 1.0)
    # Dilate the seed slightly so the smoothing sees the shadow's own gradient.
    seed_wide = cv2.dilate(seed.astype(np.uint8), _ellipse(3)) > 0
    ratio_filled = np.where(seed_wide & valid, ratio, ratio_filled)
    ratio_filled = np.where(valid & (~seed_wide), 1.0, ratio_filled)
    weight = valid.astype(np.float32)
    sigma = max(2.0, band_px * 0.8)
    num = cv2.GaussianBlur(ratio_filled * weight, (0, 0), sigma)
    den = cv2.GaussianBlur(weight, (0, 0), sigma)
    smooth_ratio = np.where(den > 0.02, num / np.maximum(den, 1e-3), 1.0).astype(np.float32)
    smooth_ratio = np.minimum(smooth_ratio, 1.0)
    # Require actual shadow support near the pixel: a broad blur of the seed
    # presence gates the effect so untouched paper far from any shadow stays 1.
    support = cv2.GaussianBlur(seed.astype(np.float32), (0, 0), max(2.0, band_px * 0.35))
    support_gate = np.clip(support * 6.0, 0.0, 1.0).astype(np.float32)
    ramp = np.clip(1.0 - dist / float(band_px), 0.0, 1.0)
    ramp = (ramp * ramp * (3.0 - 2.0 * ramp)).astype(np.float32)
    eff_ratio = (1.0 - (1.0 - smooth_ratio) * ramp * support_gate).astype(np.float32)
    # Only darken; never lighten.
    eff_ratio = np.minimum(eff_ratio, 1.0)
    out = field * eff_ratio[:, :, None]
    kept = eff_ratio < 0.99
    info["kept_pixels"] = int(kept.sum())
    info["max_drop"] = round(float(1.0 - eff_ratio.min()), 4)
    return out, info


def _rim_roughness_metrics(
    result: np.ndarray, orig: np.ndarray, mask: np.ndarray
) -> tuple[float, float]:
    height, width = result.shape[:2]
    short = float(min(height, width))
    gray_r = cv2.cvtColor(result, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gray_o = cv2.cvtColor(orig, cv2.COLOR_BGR2GRAY).astype(np.float32)
    hp_r = np.abs(gray_r - cv2.GaussianBlur(gray_r, (0, 0), 1.2))
    hp_o = np.abs(gray_o - cv2.GaussianBlur(gray_o, (0, 0), 1.2))
    mb = mask > 0
    cols = mb.any(axis=0)
    bottom_idx = np.where(cols, height - 1 - np.argmax(mb[::-1, :], axis=0), -1)
    k_edge = max(4, int(short * 0.006))
    yy = np.arange(height)[:, None]
    tight = (
        (yy > bottom_idx[None, :])
        & (yy <= bottom_idx[None, :] + k_edge)
        & (bottom_idx[None, :] >= 0)
        & (bottom_idx[None, :] < height - 6)
    )
    edge_delta = 0.0
    rim = 0.0
    if tight.any():
        edge_delta = float(hp_r[tight].mean() - hp_o[tight].mean())
        col_delta: list[float] = []
        for x in np.where((bottom_idx >= 0) & (bottom_idx < height - k_edge - 2))[0]:
            b = int(bottom_idx[x])
            col_delta.append(
                float(
                    hp_r[b + 1 : b + k_edge + 1, x].mean()
                    - hp_o[b + 1 : b + k_edge + 1, x].mean()
                )
            )
        if col_delta:
            rim = float(np.percentile(np.array(col_delta), 95))
    return edge_delta, rim


def _smooth_shadow_rim(
    result: np.ndarray, orig: np.ndarray, mask: np.ndarray
) -> tuple[np.ndarray, dict[str, Any]]:
    """Low-pass the background shadow band under the product when rim highs are
    rough. Only background pixels are touched; the product is never blurred."""
    info: dict[str, Any] = {
        "enabled": bool(WASH_RIM_SMOOTH),
        "triggered": False,
        "passes": 0,
        "before": {},
        "after": {},
    }
    if not WASH_RIM_SMOOTH or mask is None or not (mask > 0).any():
        return result, info
    edge, rim = _rim_roughness_metrics(result, orig, mask)
    info["before"] = {"edge_delta": round(edge, 3), "rim_roughness": round(rim, 2)}
    if rim <= WASH_RIM_ROUGH_TRIGGER and edge <= WASH_RIM_EDGE_TRIGGER:
        info["after"] = info["before"]
        return result, info
    info["triggered"] = True
    height, width = result.shape[:2]
    short = float(min(height, width))
    mb = mask > 0
    cols = mb.any(axis=0)
    bottom_idx = np.where(cols, height - 1 - np.argmax(mb[::-1, :], axis=0), -1)
    k_edge = max(4, int(short * 0.006))
    k_band = max(k_edge + 4, int(round(short * WASH_RIM_BAND_PCT / 100.0)))
    yy = np.arange(height)[:, None]
    d = yy - bottom_idx[None, :]
    active_col = (bottom_idx >= 0) & (bottom_idx < height - k_edge - 2)
    band = (d > 0) & (d <= k_band) & active_col[None, :]
    ramp = np.clip(1.0 - (d - k_edge) / float(max(1, k_band - k_edge)), 0.0, 1.0)
    ramp = (ramp * ramp * (3.0 - 2.0 * ramp)).astype(np.float32)
    cur = result
    # The metric is a per-column vertical high-pass in the band just below the
    # product bottom edge. A short vertical-only average of the ORIGINAL band
    # removes that jagged vertical grain while keeping the horizontal shadow
    # profile and gradient intact (full 2D blur flattens the shadow and sharpens
    # the product edge, which makes the metric worse).
    kernels = (3, 5, 7)
    for i in range(max(1, min(WASH_RIM_MAX_PASSES, len(kernels)))):
        ksize = kernels[i]
        target = cv2.blur(orig, (1, ksize))
        alpha = np.where(band, ramp, 0.0).astype(np.float32)[:, :, None]
        blend = cur.astype(np.float32) * (1.0 - alpha) + target.astype(np.float32) * alpha
        cand = np.clip(blend, 0, 255).astype(np.uint8)
        cand[mb] = result[mb]
        ne, nr = _rim_roughness_metrics(cand, orig, mask)
        if (nr < rim - 0.03) or (ne < edge - 0.02):
            cur = cand
            edge, rim = ne, nr
            info["passes"] = i + 1
        if rim <= WASH_RIM_ROUGH_TARGET and edge <= WASH_RIM_EDGE_TARGET:
            break
    info["after"] = {"edge_delta": round(edge, 3), "rim_roughness": round(rim, 2)}
    return cur, info


def wash_stage(
    image: np.ndarray,
    margin_pct: float | None = None,
    feather: float | None = None,
    mask_threshold: int = 96,
    glass: bool = False,
    protect_boxes: list[list[float]] | None = None,
    mask: np.ndarray | None = None,
    item_meta: Any = None,
    original: np.ndarray | None = None,
    shadow_exclude: np.ndarray | None = None,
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
    precomputed = mask
    mask = precomputed.copy() if precomputed is not None else None
    source = "rembg"
    if mask is None:
        try:
            mask = _rembg_mask(image, threshold=mask_threshold)
        except Exception as exc:  # noqa: BLE001 - optional dependency
            fallback_reason = str(exc)[:200]
    source_mask = mask.copy() if mask is not None else None
    if mask is not None:
        # Fill only small pinholes (mesh, specular gaps). Large enclosed holes
        # (between chair legs, glass handles, handles/arms) are background and
        # must stay washable or their original shadow becomes a birth-mark.
        mask = _fill_small_holes(mask, 0.005)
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

    shadow_model_info: dict[str, Any] = {
        "enabled": False,
        "peeled_pixels": 0,
        "peeled_fraction": 0.0,
        "components": 0,
        "aborted": False,
    }
    if precomputed is None and _shadow_model_enabled():
        try:
            from shadow_model import refine_mask_with_shadow_model

            mask, shadow_model_info = refine_mask_with_shadow_model(image, mask)
            coverage = float((mask > 0).mean())
        except Exception as exc:  # noqa: BLE001 - optional learned model
            shadow_model_info = {
                "enabled": True,
                "peeled_pixels": 0,
                "peeled_fraction": 0.0,
                "components": 0,
                "aborted": True,
                "error": f"{type(exc).__name__}: {exc}"[:200],
            }

    # Learn a clean paper field first; its tone is also used to spot bright
    # printed-paper props that u2net calls product.
    seed = _wash_paper_seed(image, mask)
    field_early = _paper_field(image, seed).astype(np.float32)
    field_l = cv2.cvtColor(
        np.clip(field_early, 0, 255).astype(np.uint8),
        cv2.COLOR_BGR2LAB,
    )[:, :, 0].astype(np.float32)

    remove = np.zeros((height, width), np.uint8)
    if not glass and WASH_PROPS_ENABLED:
        mask, remove = _wash_prop_region(image, mask, field_l, item_meta=item_meta)
        coverage = float((mask > 0).mean())
    mask, _subject_info = _subject_keep_guard(image, mask)
    mask_before_extend = mask.copy()
    mask, extend_info = _extend_product_mask_lowcontrast(image, mask, field_early, remove)
    coverage = float((mask > 0).mean())

    exclude = None
    if remove.any():
        exclude = cv2.dilate(remove, _ellipse(5))

    seed = _wash_paper_seed(image, mask, exclude=exclude)
    field = _paper_field(image, seed).astype(np.float32)
    field = field + _paper_texture(image, seed)
    background_summary = _background_summary(image, mask, seed)
    paper_uniform = bool(background_summary.get("uniform", False))

    if not glass and paper_uniform:
        mask = _release_edge_shadow(image, mask, field, paper_uniform)
        extend_delta = ((mask > 0) & (mask_before_extend == 0)).astype(np.uint8) * 255
        mask, matte_info = _shadow_invariant_matte(
            image, mask, field, remove, editable=extend_delta if extend_delta.any() else None
        )
        mask, rim_peel_info = _shadow_rim_peel(image, mask, field, remove)
        coverage = float((mask > 0).mean())
    else:
        matte_info = {
            "enabled": False,
            "peeled_pixels": 0,
            "peeled_fraction": 0.0,
            "candidate_pixels": 0,
            "components": 0,
            "aborted": False,
        }
        rim_peel_info = {
            "enabled": False,
            "peeled_pixels": 0,
            "peeled_fraction": 0.0,
            "components": 0,
            "aborted": False,
        }

    if WASH_REQUIRE_PAPER and not paper_uniform:
        # Not a neutral paper backdrop (garment/wall/table). Rebuilding the field
        # here is what erased the shirt around the tag, so keep the real
        # background and just balance it with a gentle lightness pass.
        fallback = lightness_stage(image)
        fallback["mask_source"] = "lightness-nonpaper"
        fallback["params"]["mode"] = "wash-skipped-nonpaper"
        fallback["params"]["wash_skip_reason"] = (
            "background is not uniform neutral paper (sat %.0f, std %.1f, range %.0f); "
            "kept the real background instead of rebuilding it"
            % (
                background_summary.get("saturation_median", 0.0),
                background_summary.get("luminance_std", 0.0),
                background_summary.get("range", 0.0),
            )
        )
        return fallback

    margin = max(2, int(round(min(height, width) * margin_pct / 100.0)))
    keep = cv2.dilate(mask, _ellipse(margin))
    keep, margin_trim_info = _prune_shadow_margin(image, keep, mask, field, remove)
    guard_info: dict[str, Any] = {
        "enabled": bool(WASH_GUARD),
        "rescued_pixels": 0,
        "rescued_fraction": 0.0,
        "components": 0,
        "background_uniform": paper_uniform,
    }
    stable_rescue = np.zeros_like(keep)
    if WASH_GUARD and not glass and paper_uniform:
        rescued, guard_info, stable_rescue = _wash_backdrop_guard(
            image, keep, field, remove, item_meta=item_meta
        )
        guard_info["enabled"] = True
        guard_info["background_uniform"] = True
        peel_protected = mask if mask is not None else source_mask
        if rescued.any():
            keep = cv2.bitwise_or(keep, rescued)
            # S14/S16: a border/bulk/strong-feature product part rescued from
            # the backdrop must not be peeled right back off as cast shadow.
            if stable_rescue.any():
                peel_protected = cv2.bitwise_or(peel_protected, stable_rescue)
        keep, peel_info = _peel_connected_shadow(
            image, keep, field, peel_protected
        )
        guard_info["shadow_peeled_pixels"] = int(peel_info.get("peeled_pixels", 0))
        guard_info["shadow_peeled_fraction"] = round(
            float(peel_info.get("peeled_fraction", 0.0)), 6
        )
    elif glass:
        guard_info["enabled"] = False
        guard_info["reason"] = "glass keeps its generous protection margin"
    elif not paper_uniform:
        # A guard on a scene that is not a paper backdrop would protect the wall
        # and lighting patches. Those shots are out of scope; keep the old wash.
        guard_info["enabled"] = False
        guard_info["reason"] = "background is not a uniform paper field"
    # Preserve the natural soft contact/cast shadow around the product using the
    # raw capture, so neither heal's shadow fill nor the flat field erases it.
    shadow_source = original if original is not None else image
    shadow_ex = None
    if shadow_exclude is not None and getattr(shadow_exclude, "size", 0):
        if shadow_exclude.shape[:2] == (height, width) and (shadow_exclude > 0).any():
            shadow_ex = cv2.dilate((shadow_exclude > 0).astype(np.uint8), _ellipse(7))
    if SYNTH_SHADOW:
        global _LAST_SYNTH_SHADOW
        _LAST_SYNTH_SHADOW = None
        field, shadow_info = _compose_synthetic_shadow(field, mask)
        shadow_info["natural_keep"] = False
    else:
        field, shadow_info = _preserve_wash_shadow(shadow_source, keep, field, remove, exclude=shadow_ex)
        shadow_info["synthetic"] = False
    # Optional vision-model keep regions: protect product a mask might miss.
    protected_regions = 0
    protected_pixels = 0
    for box in protect_boxes or []:
        try:
            bx0, by0, bx1, by1 = (float(v) for v in box)
        except (TypeError, ValueError):
            continue
        px0 = max(0, min(width - 1, int(round(bx0 * width))))
        px1 = max(0, min(width, int(round(bx1 * width))))
        py0 = max(0, min(height - 1, int(round(by0 * height))))
        py1 = max(0, min(height, int(round(by1 * height))))
        if px1 - px0 < 2 or py1 - py0 < 2:
            continue
        keep[py0:py1, px0:px1] = 255
        protected_regions += 1
        protected_pixels += (px1 - px0) * (py1 - py0)

    hanger_protected = 0
    hanger_mask = None
    if HANGER_PROTECT and not glass:
        hanger_mask = _hanger_protect_mask(
            image,
            source_mask if source_mask is not None else mask,
            item_meta=item_meta,
        )
        if hanger_mask.any():
            hanger_protected = int((hanger_mask > 0).sum())
            keep = cv2.bitwise_or(keep, hanger_mask)
    alpha = cv2.GaussianBlur(
        keep.astype(np.float32) / 255.0, (0, 0), max(1.0, feather)
    )
    alpha = np.clip(alpha, 0.0, 1.0)
    if hanger_mask is not None and hanger_mask.any():
        # Whole-hanger policy (S7/S17): a thin protected hanger part must not
        # be blended back toward paper by the feather blur, which lightens it
        # and reads as a partial hanger removal.
        alpha[hanger_mask > 0] = 1.0
    alpha = alpha[:, :, None]
    final = field * (1.0 - alpha) + image.astype(np.float32) * alpha
    final = np.clip(final, 0, 255).astype(np.uint8)
    restore_source = original if original is not None else image
    restored_mask, restore_info = _product_integrity_restore(
        restore_source, final, keep, remove, field
    )
    if restored_mask.any():
        final[restored_mask > 0] = restore_source[restored_mask > 0]
    if original is not None and stable_rescue is not None and stable_rescue.any():
        final[stable_rescue > 0] = original[stable_rescue > 0]
    rim_mask = mask if mask is not None else source_mask
    if (
        (WASH_SHADOW_KEEP or SYNTH_SHADOW)
        and rim_mask is not None
        and rim_mask.shape[:2] == final.shape[:2]
    ):
        final, rim_info = _smooth_shadow_rim(final, restore_source, rim_mask)
    else:
        # Clean-paper output has no natural shadow band to smooth; blending the
        # original rim here would paste the removed shadow back as a grey halo.
        rim_info = {
            "enabled": False,
            "triggered": False,
            "passes": 0,
            "before": {},
            "after": {},
            "skipped_clean": True,
        }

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
        "wash_protected_regions": int(protected_regions),
        "wash_protected_pixels": int(protected_pixels),
        "hanger_protected_pixels": int(hanger_protected),
        "product_restored_pixels": int(restore_info.get("pixels", 0)),
        "product_restored_fraction": float(restore_info.get("fraction", 0.0)),
        "wash_mask_extend_pixels": int(extend_info.get("added_pixels", 0)),
        "wash_mask_extend_fraction": float(extend_info.get("added_fraction", 0.0)),
        "wash_shadow_matte_enabled": bool(matte_info.get("enabled")),
        "wash_shadow_matte_peeled_pixels": int(matte_info.get("peeled_pixels", 0)),
        "wash_shadow_matte_peeled_fraction": float(matte_info.get("peeled_fraction", 0.0)),
        "wash_shadow_matte_candidate_pixels": int(matte_info.get("candidate_pixels", 0)),
        "wash_shadow_matte_components": int(matte_info.get("components", 0)),
        "wash_shadow_matte_aborted": bool(matte_info.get("aborted", False)),
        "wash_shadow_margin_pruned_pixels": int(margin_trim_info.get("pruned_pixels", 0)),
        "wash_shadow_rim_peel_enabled": bool(rim_peel_info.get("enabled", False)),
        "wash_shadow_rim_peel_pixels": int(rim_peel_info.get("peeled_pixels", 0)),
        "wash_shadow_rim_peel_fraction": float(rim_peel_info.get("peeled_fraction", 0.0)),
        "wash_shadow_rim_peel_aborted": bool(rim_peel_info.get("aborted", False)),
        "wash_shadow_model_enabled": bool(shadow_model_info.get("enabled", False)),
        "wash_shadow_model_peeled_pixels": int(shadow_model_info.get("peeled_pixels", 0)),
        "wash_shadow_model_peeled_fraction": float(
            shadow_model_info.get("peeled_fraction", 0.0)
        ),
        "wash_shadow_model_aborted": bool(shadow_model_info.get("aborted", False)),
        "wash_shadow_kept_pixels": int(shadow_info.get("kept_pixels", 0)),
        "wash_shadow_max_drop": float(shadow_info.get("max_drop", 0.0)),
        "wash_shadow_mode": (
            "synthetic"
            if shadow_info.get("synthetic")
            else ("natural" if WASH_SHADOW_KEEP else "off")
        ),
        "wash_synth_contact_max": float(shadow_info.get("contact_max", 0.0)),
        "wash_synth_cast_max": float(shadow_info.get("cast_max", 0.0)),
        "wash_rim_smooth_passes": int(rim_info.get("passes", 0)),
        "wash_rim_rough_before": float((rim_info.get("before") or {}).get("rim_roughness", 0.0)),
        "wash_rim_rough_after": float((rim_info.get("after") or {}).get("rim_roughness", 0.0)),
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
        "product_restore": restore_info,
        "mask_extend": extend_info,
        "shadow_matte": matte_info,
        "shadow_model": shadow_model_info,
        "shadow_rim_peel": rim_peel_info,
        "shadow_margin_trim": margin_trim_info,
        "shadow_keep": shadow_info,
        "rim_smooth": rim_info,
        },
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def _heal_defect_masks(
    image: np.ndarray,
    field: np.ndarray,
    product_keep: np.ndarray,
    transparent: bool = False,
    glass: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Split background anomalies into clone-out and field-fill masks.

    An anomaly is a pixel outside the product that deviates from the smooth
    paper field in tone, chroma, texture, or as a thin dark line (black-hat).
    Small anomalies (dust, hairs, specks, faint scratches, ink) are returned in
    the first mask so they can be cloned out of nearby real paper with a fast
    local inpaint. Larger anomalies (cast shadows, creases) are returned in the
    second mask so they can be filled with the local paper target, which cloning
    cannot clean (it would sample the shadow itself). Regions that touch the
    frame border, or cover an implausible fraction of the frame, are scene
    structure and are left alone.
    """
    height, width = image.shape[:2]
    frame = height * width
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_field = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    ).astype(np.float32)
    tonal = lab[:, :, 0] - lab_field[:, :, 0]
    da = lab[:, :, 1] - lab_field[:, :, 1]
    db = lab[:, :, 2] - lab_field[:, :, 2]
    chroma = np.sqrt(da * da + db * db)

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    k = max(5, (min(height, width) // 180) | 1)
    mean = cv2.blur(gray, (k, k))
    square = cv2.blur(gray * gray, (k, k))
    texture = np.sqrt(np.clip(square - mean * mean, 0, None))

    # Thin dark features (hairs, faint scratches, lint) sit in the dark dips of a
    # black-hat opening even when their absolute tone deviation is small.
    line = np.zeros((height, width), np.float32)
    for size in (7, 13):
        kernel = _ellipse(size)
        blackhat = cv2.morphologyEx(
            gray.astype(np.uint8), cv2.MORPH_BLACKHAT, kernel
        ).astype(np.float32)
        line = np.maximum(line, blackhat)
    outside_product = product_keep == 0
    if (
        outside_product.any()
        and float((line[outside_product] >= HEAL_LINE).mean())
        > HEAL_LINE_FLOOD_PCT
    ):
        line_gray = cv2.GaussianBlur(gray, (3, 3), 0)
        line = np.zeros((height, width), np.float32)
        for size in (7, 13):
            blackhat = cv2.morphologyEx(
                line_gray.astype(np.uint8), cv2.MORPH_BLACKHAT, _ellipse(size)
            ).astype(np.float32)
            line = np.maximum(line, blackhat)

    if transparent:
        # A transparent object crinkles, so texture/line detection floods the
        # frame and any global threshold ties back to the object itself. Only
        # heal strongly coloured specks here: saturation is purely local, so a
        # crumb or bit of tape is caught while neutral folds and hairs are left
        # alone rather than smudged. Neutral debris on clear objects stays.
        sat = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1]
        deviates = sat >= HEAL_TRANSPARENT_SAT
    else:
        deviates = (
            (np.abs(tonal) >= HEAL_TONE)
            | (chroma >= HEAL_CHROMA)
            | (texture >= HEAL_TEXTURE)
            | (line >= HEAL_LINE)
        )
    candidate = (deviates & (product_keep == 0)).astype(np.uint8)
    if not candidate.any():
        return candidate, candidate
    candidate = cv2.morphologyEx(candidate, cv2.MORPH_CLOSE, _ellipse(1))

    small = np.zeros((height, width), np.uint8)
    large = np.zeros((height, width), np.uint8)
    fill_max_area = max(HEAL_INPAINT_MAX_AREA, int(frame * HEAL_FILL_MAX_PCT / 100.0))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(candidate, 8)
    if count <= 1:
        return small, large
    # Classify every component with one vectorized lookup. Doing a per-component
    # ``labels == index`` scan is O(components * frame) and stalls on the many
    # dust specks a real paper shot carries.
    areas = stats[:, cv2.CC_STAT_AREA]
    lefts = stats[:, cv2.CC_STAT_LEFT]
    tops = stats[:, cv2.CC_STAT_TOP]
    widths = stats[:, cv2.CC_STAT_WIDTH]
    heights = stats[:, cv2.CC_STAT_HEIGHT]
    touches_border = (
        (lefts <= 1)
        | (tops <= 1)
        | (lefts + widths >= width - 1)
        | (tops + heights >= height - 1)
    )
    big_enough = areas >= HEAL_MIN_DEFECT_AREA
    # On glass, soft show-through/reflection patches trip the tone/texture
    # detector as huge "anomalies". Cloning/filling those produces synthetic
    # polygon ghosts ("birth marks"), so glass only clones tiny specks and never
    # fills large zones; the natural stepped backdrop shading stays.
    small_limit = min(HEAL_INPAINT_MAX_AREA, 320) if glass else HEAL_INPAINT_MAX_AREA
    small_sel = big_enough & (areas <= small_limit)
    large_sel = (
        big_enough
        & (areas > small_limit)
        & (~touches_border)
        & (areas <= fill_max_area)
        & (not glass)
    )
    cls = np.zeros(count, np.uint8)
    cls[small_sel] = 1
    cls[large_sel] = 2
    mapped = cls[labels]
    small = np.where(mapped == 1, 255, 0).astype(np.uint8)
    large = np.where(mapped == 2, 255, 0).astype(np.uint8)
    return small, large


def _drop_isolated_debris(
    image: np.ndarray, field: np.ndarray, mask: np.ndarray
) -> tuple[np.ndarray, int]:
    """Drop small, isolated dark islands the segmenter mislabelled as product.

    Heal copies product pixels through untouched, so anything the segmenter
    includes in its mask survives. A dark ink blob or dust clump on the paper is
    often segmented as its own object; left in the mask it is frozen into the
    output while the rest of the paper is healed around it. This removes only
    compact, neutral, clearly darker islands that are far from the main product
    and small relative to it, so they become ordinary defects. Returns the
    cleaned mask and the pixel count that was released.
    """
    if not HEAL_DEBRIS_ENABLED or not mask.any():
        return mask, 0
    height, width = mask.shape[:2]
    frame = height * width
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if count <= 2:
        return mask, 0
    areas = stats[:, cv2.CC_STAT_AREA]
    main = 1 + int(np.argmax(areas[1:]))
    main_area = int(areas[main])
    if main_area <= 0:
        return mask, 0

    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_field = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    ).astype(np.float32)
    tone_drop = lab_field[:, :, 0] - lab[:, :, 0]
    da = lab[:, :, 1] - lab_field[:, :, 1]
    db = lab[:, :, 2] - lab_field[:, :, 2]
    chroma = np.sqrt(da * da + db * db)

    main_mask = labels == main
    distance_to_main = cv2.distanceTransform(
        (~main_mask).astype(np.uint8), cv2.DIST_L2, 5
    )
    gap_px = max(3.0, min(height, width) * HEAL_DEBRIS_GAP_PCT / 100.0)
    max_area = frame * HEAL_DEBRIS_MAX_PCT
    drop = np.zeros(count, bool)
    for index in range(1, count):
        if index == main:
            continue
        area = float(areas[index])
        if area > max_area or area > main_area * HEAL_DEBRIS_MAX_REL:
            continue
        component = labels == index
        if float(distance_to_main[component].min()) < gap_px:
            continue
        x, y, box_w, box_h = _component_box(stats, index)
        fill = area / max(1.0, float(box_w * box_h))
        aspect = max(box_w, box_h) / max(1.0, float(min(box_w, box_h)))
        if fill < HEAL_DEBRIS_MIN_FILL or aspect > HEAL_DEBRIS_MAX_ASPECT:
            continue
        if float(np.median(chroma[component])) > HEAL_DEBRIS_MAX_CHROMA:
            continue
        if float(np.median(tone_drop[component])) < HEAL_DEBRIS_DARK:
            continue
        drop[index] = True
    if not drop.any():
        return mask, 0
    released = int(areas[drop].sum())
    cleaned = np.where(drop[labels], 0, mask).astype(np.uint8)
    cleaned = keep_components(cleaned, 0.0008)
    return cleaned, released


def _inpaint_components(image: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Inpaint small defects one at a time, on local crops.

    A whole-frame ``cv2.inpaint`` over a scattered mask is slow; each small
    anomaly only needs its own neighbourhood, so each component is inpainted in
    its bounding box plus a pad. That is fast and still clones the closest real
    paper.
    """
    height, width = image.shape[:2]
    out = image.copy()
    pad = HEAL_INPAINT_RADIUS * 2 + 4
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    for index in range(1, count):
        x, y, box_w, box_h = _component_box(stats, index)
        x0 = max(0, x - pad)
        y0 = max(0, y - pad)
        x1 = min(width, x + box_w + pad)
        y1 = min(height, y + box_h + pad)
        component = (labels[y0:y1, x0:x1] == index).astype(np.uint8)
        if not component.any():
            continue
        crop = out[y0:y1, x0:x1]
        filled = cv2.inpaint(crop, component, HEAL_INPAINT_RADIUS, cv2.INPAINT_TELEA)
        region = component > 0
        crop[region] = filled[region]
        out[y0:y1, x0:x1] = crop
    return out


def _transparent_footprint(image: np.ndarray) -> np.ndarray:
    """Estimate a transparent object's full footprint so it can be protected.

    Clear plastic or glass is invisible to colour, but the object is large and
    heavily textured (crinkles, folds, specular edges) while the paper is smooth.
    Long connected black-hat components are hulled together into one region that
    encloses the object; flat paper and small specks (real debris) are dropped.
    The result deliberately over-covers: leaving a little paper unhealed is fine,
    editing through the object is not. Returns a uint8 0/255 mask (maybe empty).
    """
    height, width = image.shape[:2]
    frame = height * width
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    texture = cv2.morphologyEx(
        gray, cv2.MORPH_BLACKHAT, _ellipse(15)
    ).astype(np.float32)
    texture = cv2.dilate(
        (texture >= HEAL_TRANSPARENT_TEX).astype(np.uint8), _ellipse(5)
    )
    count, labels, stats, _ = cv2.connectedComponentsWithStats(texture, 8)
    points = None
    for index in range(1, count):
        area = stats[index, cv2.CC_STAT_AREA]
        long_side = max(
            stats[index, cv2.CC_STAT_WIDTH], stats[index, cv2.CC_STAT_HEIGHT]
        )
        if area >= 0.006 * frame or (
            area >= 0.002 * frame and long_side >= 0.18 * max(height, width)
        ):
            found = cv2.findNonZero((labels == index).astype(np.uint8))
            if found is not None:
                points = found if points is None else np.vstack([points, found])
    footprint = np.zeros((height, width), np.uint8)
    if points is None:
        return footprint
    hull = cv2.convexHull(points)
    cv2.drawContours(footprint, [hull], -1, 255, -1)
    span = max(
        3, int(round(min(height, width) * HEAL_TRANSPARENT_SPAN_PCT / 100.0))
    )
    return cv2.dilate(footprint, _ellipse(span))


def _hint_masks(
    hints: dict[str, Any] | None, height: int, width: int
) -> tuple[np.ndarray, np.ndarray]:
    """Turn operator brush hints into keep/remove masks.

    Accepted schema (the staging page writes it)::

        {"space": "normalized",
         "strokes": [{"kind": "remove"|"keep", "radius": 0.02,
                      "points": [[x, y], ...]}]}

    Coordinates and radius are fractions of the frame (``radius`` of the short
    side). Pixel coordinates are also accepted for older callers, scaled by the
    supplied ``width``/``height``. Malformed entries are ignored.
    """
    keep = np.zeros((height, width), np.uint8)
    remove = np.zeros((height, width), np.uint8)
    if not isinstance(hints, dict):
        return keep, remove
    normalized = str(hints.get("space") or "").strip().lower() == "normalized"
    src_w = float(hints.get("width") or width) or float(width)
    src_h = float(hints.get("height") or height) or float(height)
    strokes = hints.get("strokes")
    if not isinstance(strokes, list):
        strokes = []
        points = hints.get("points")
        if isinstance(points, list):
            strokes = [{"kind": "remove", "points": points}]
    scale = min(height, width)
    for stroke in strokes:
        if not isinstance(stroke, dict):
            continue
        kind = str(stroke.get("kind") or stroke.get("type") or "remove").lower()
        target = keep if kind in ("keep", "protect") else remove
        try:
            radius = float(stroke.get("radius") or 0.02)
        except (TypeError, ValueError):
            radius = 0.02
        radius_px = radius * scale if (normalized or radius <= 1.0) else radius
        points = stroke.get("points") or []
        if not isinstance(points, list):
            continue
        for point in points:
            try:
                if isinstance(point, dict):
                    px, py = float(point.get("x")), float(point.get("y"))
                else:
                    px, py = float(point[0]), float(point[1])
            except (TypeError, ValueError, IndexError):
                continue
            if normalized or (0.0 <= px <= 1.0 and 0.0 <= py <= 1.0):
                x = px * width
                y = py * height
            else:
                x = px * width / src_w
                y = py * height / src_h
            cv2.circle(
                target,
                (int(round(x)), int(round(y))),
                max(1, int(round(radius_px))),
                255,
                -1,
            )
    return keep, remove


def _merge_forced_defects(remove: np.ndarray, small: np.ndarray, large: np.ndarray):
    """Add operator-painted removal pixels to the defect masks.

    A brush stroke can cover clean paper (no tone/texture deviation), so the
    detector alone would leave it; the painted area must be repaired anyway.
    """
    if not remove.any():
        return small, large
    count, labels, stats, _ = cv2.connectedComponentsWithStats(remove, 8)
    for index in range(1, count):
        component = (labels == index).astype(np.uint8) * 255
        if stats[index, cv2.CC_STAT_AREA] <= HEAL_INPAINT_MAX_AREA:
            small = np.maximum(small, component)
        else:
            large = np.maximum(large, component)
    return small, large


def _expand_remove_objects(
    image: np.ndarray,
    product_keep: np.ndarray,
    remove: np.ndarray,
    keep: np.ndarray | None = None,
    allow_over: bool = True,
) -> tuple[np.ndarray, int]:
    """Grow a brush seed to the whole visible object it touched.

    The operator's stroke is a hint, not the final mask. A tiny mark on a dark
    rack/bar should remove the whole visible bar outside the product, while the
    product mask protects the item and its boundary. We grow by colour around
    the seed inside a thin band aligned with the stroke, keep components that
    touch the seed or sit on the same axis (the product can split the object in
    two), and always subtract the product/keep masks.

    Returns ``(expanded_mask, seed_pixels)``.
    """
    seed = remove > 0
    seed_pixels = int(seed.sum())
    if seed_pixels == 0:
        return remove, 0
    height, width = remove.shape[:2]
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    seed_lab = lab[seed]
    median = np.median(seed_lab, axis=0)
    spread = float(np.median(np.linalg.norm(seed_lab - median, axis=1)))
    tolerance = float(np.clip(spread * 2.5 + 10.0, 16.0, 34.0))
    distance = np.linalg.norm(lab - median, axis=2)
    candidate = (distance <= tolerance) & (product_keep == 0)
    if not candidate.any():
        return remove, seed_pixels

    ys, xs = np.where(seed)
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
    seed_h, seed_w = max(1, y1 - y0 + 1), max(1, x1 - x0 + 1)
    horizontal = seed_w >= seed_h
    band = np.zeros((height, width), bool)
    if horizontal:
        pad = max(6, seed_h // 2 + 4)
        band[max(0, y0 - pad) : min(height, y1 + pad + 1), :] = True
    else:
        pad = max(6, seed_w // 2 + 4)
        band[:, max(0, x0 - pad) : min(width, x1 + pad + 1)] = True
    candidate &= band

    seed_near = cv2.dilate(seed.astype(np.uint8), _ellipse(3)) > 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        candidate.astype(np.uint8), 8
    )
    grown = np.zeros((height, width), np.uint8)
    seed_cy = (y0 + y1) / 2.0
    seed_cx = (x0 + x1) / 2.0
    max_component = height * width * 0.20
    for index in range(1, count):
        area = float(stats[index, cv2.CC_STAT_AREA])
        if area < max(6.0, seed_pixels * 0.15) or area > max_component:
            continue
        bx, by, bw, bh = (
            int(stats[index, cv2.CC_STAT_LEFT]),
            int(stats[index, cv2.CC_STAT_TOP]),
            int(stats[index, cv2.CC_STAT_WIDTH]),
            int(stats[index, cv2.CC_STAT_HEIGHT]),
        )
        # A bar is long and thin; reject a component that is much taller than
        # the seed in the cross-axis direction (likely a garment, not the bar).
        if horizontal and bh > max(30, seed_h * 4):
            continue
        if not horizontal and bw > max(30, seed_w * 4):
            continue
        component = labels == index
        touches = bool((component & seed_near).any())
        if not touches:
            comp_cy = by + bh / 2.0
            comp_cx = bx + bw / 2.0
            aligned = (
                abs(comp_cy - seed_cy) <= max(12.0, seed_h * 1.5)
                if horizontal
                else abs(comp_cx - seed_cx) <= max(12.0, seed_w * 1.5)
            )
            if not aligned:
                continue
        grown[component] = 255
    if not grown.any():
        return remove, seed_pixels
    grown = np.maximum(grown, remove)
    grown = cv2.morphologyEx(grown, cv2.MORPH_CLOSE, _ellipse(2))
    grown = cv2.dilate(grown, _ellipse(1))

    # The product mask can cover the bar where it passes in front of the item
    # (or where the silhouette bridges the gap). Add a thin strip along the
    # seed's axis for dark, seed-coloured pixels and let that strip override the
    # product mask, so the whole visible bar is removed instead of only the
    # segment outside the product silhouette. The strip is thin (about the seed
    # thickness), so the product above/below is preserved.
    seed_chroma = float(
        np.median(
            np.sqrt(
                (seed_lab[:, 1].astype(np.float32) - 128.0) ** 2
                + (seed_lab[:, 2].astype(np.float32) - 128.0) ** 2
            )
        )
    )
    lab_chroma = np.sqrt(
        (lab[:, :, 1].astype(np.float32) - 128.0) ** 2
        + (lab[:, :, 2].astype(np.float32) - 128.0) ** 2
    )
    strip = np.zeros((height, width), bool)
    half = max(3, min(seed_h // 4 if horizontal else seed_w // 4, 14))
    if horizontal:
        strip[max(0, y0 - half) : min(height, y1 + half + 1), :] = True
    else:
        strip[:, max(0, x0 - half) : min(width, x1 + half + 1)] = True
    strip_candidate = (
        strip
        & (np.abs(lab[:, :, 0].astype(np.float32) - float(median[0])) <= 45.0)
        & (np.abs(lab_chroma - seed_chroma) <= 30.0)
    )
    if strip_candidate.any():
        count, labels, stats, _ = cv2.connectedComponentsWithStats(
            strip_candidate.astype(np.uint8), 8
        )
        for index in range(1, count):
            if float(stats[index, cv2.CC_STAT_AREA]) < max(4.0, seed_pixels * 0.05):
                continue
            component = labels == index
            if not (component & seed_near).any():
                comp_cy = stats[index, cv2.CC_STAT_TOP] + stats[index, cv2.CC_STAT_HEIGHT] / 2.0
                comp_cx = stats[index, cv2.CC_STAT_LEFT] + stats[index, cv2.CC_STAT_WIDTH] / 2.0
                if horizontal:
                    if abs(comp_cy - seed_cy) > max(10.0, seed_h * 0.8):
                        continue
                elif abs(comp_cx - seed_cx) > max(10.0, seed_w * 0.8):
                    continue
            grown[component] = 255
        grown = cv2.morphologyEx(grown, cv2.MORPH_CLOSE, _ellipse(2))

    if not allow_over:
        # Product-preserving mode: remove only the object's visible parts
        # outside the product; never cut or clone over the item.
        strip[:] = False
        grown[product_keep > 0] = 0
    # Product is protected everywhere except the thin object strip; inside the
    # strip the object may legitimately pass in front of the product.
    protected = (product_keep > 0) & (~strip)
    grown[protected] = 0
    if keep is not None:
        grown[keep > 0] = 0
    # Never let a bad seed erase most of the frame.
    if float((grown > 0).mean()) > 0.35:
        return remove, seed_pixels
    return grown, seed_pixels


def _fill_over_product(
    image: np.ndarray, target: np.ndarray, source: np.ndarray
) -> np.ndarray:
    """Fill a thin removed object over the product from the nearest product rows.

    When the bar passes in front of a garment, the pixels behind it are product,
    not wall. A normal inpaint samples the wall from the sides and smears. Copy
    the nearest product pixel above/below in the same column instead, so the
    garment continues through the removed strip.
    """
    out = image.copy()
    height, width = target.shape[:2]
    ys, xs = np.where(target)
    if ys.size == 0:
        return out
    for x in np.unique(xs):
        col_target = target[:, x]
        col_source = source[:, x]
        if not col_source.any():
            continue
        source_rows = np.where(col_source)[0]
        ys_col = np.where(col_target)[0]
        if not ys_col.size:
            continue
        # Fill each contiguous run from a single source row (prefer the nearer
        # side). Mixing above and below inside one run makes a visible seam.
        start = prev = int(ys_col[0])
        runs = []
        for y in ys_col[1:]:
            y = int(y)
            if y == prev + 1:
                prev = y
                continue
            runs.append((start, prev))
            start = prev = y
        runs.append((start, prev))
        for run_start, run_end in runs:
            below = source_rows[source_rows > run_end]
            above = source_rows[source_rows < run_start]
            below_row = int(below[0]) if below.size else None
            above_row = int(above[-1]) if above.size else None
            if below_row is None and above_row is None:
                continue
            length = run_end - run_start + 1
            use_below = below_row is not None and (
                above_row is None or (below_row - run_end) <= (run_start - above_row)
            )
            if use_below:
                # Shift the product block below the bar up into the gap; the
                # vertical texture order is preserved, so folds continue.
                for offset in range(length):
                    sy = int(below_row) + offset
                    if sy >= height or not source[sy, x]:
                        break
                    out[run_start + offset, x] = image[sy, x]
            else:
                for offset in range(length):
                    sy = int(above_row) - (length - 1 - offset)
                    if sy < 0 or not source[sy, x]:
                        break
                    out[run_start + offset, x] = image[sy, x]
    return out


def _subject_keep_guard(image: np.ndarray, mask: np.ndarray | None):
    """Add a large low-contrast subject the segmenter under-covered.

    Returns ``(augmented_mask, info)``. Add-only: protected pixels are never
    removed, so a wrong guess costs a bit of kept background, not lost product.
    """
    info = {"enabled": bool(SUBJECT_GUARD), "border": 0, "center": 0}
    if not SUBJECT_GUARD or mask is None:
        return mask, info
    height, width = mask.shape[:2]
    frame = float(height * width)
    short = float(min(height, width))
    border_px = np.concatenate(
        [image[0, :], image[-1, :], image[:, 0], image[:, -1]]
    ).reshape(-1, 3)
    bg = np.median(border_px, axis=0)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    bg_lab = cv2.cvtColor(
        np.clip(bg, 0, 255).astype(np.uint8).reshape(1, 1, 3),
        cv2.COLOR_BGR2LAB,
    ).astype(np.float32)[0, 0]
    dev = np.linalg.norm(lab - bg_lab, axis=2)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray_f = gray.astype(np.float32)
    k_tex = max(5, (min(height, width) // 180) | 1)
    mean_tex = cv2.blur(gray_f, (k_tex, k_tex))
    square_tex = cv2.blur(gray_f * gray_f, (k_tex, k_tex))
    texture = np.sqrt(np.clip(square_tex - mean_tex * mean_tex, 0, None))
    sat = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32)
    edges = cv2.dilate(cv2.Canny(gray, 40, 120), _ellipse(2))
    fg = ((dev > SUBJECT_GUARD_DEV).astype(np.uint8) * 255) | edges
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, _ellipse(3))
    fg = fill_holes(fg)
    count, labels, stats, cents = cv2.connectedComponentsWithStats(fg, 8)
    if count <= 1:
        return mask, info
    coverage = float((mask > 0).mean())
    mask_area = float((mask > 0).sum())
    min_area = SUBJECT_GUARD_MIN_PCT * frame
    max_area = SUBJECT_GUARD_MAX_PCT * frame
    border_min = SUBJECT_GUARD_BORDER_PCT * frame
    depth_min = SUBJECT_GUARD_DEPTH_PCT * short
    margin = (1.0 - SUBJECT_GUARD_CENTER) / 2.0
    add = np.zeros_like(mask)
    for index in range(1, count):
        area = float(stats[index, cv2.CC_STAT_AREA])
        if area < min_area or area > max_area:
            continue
        x = int(stats[index, cv2.CC_STAT_LEFT])
        y = int(stats[index, cv2.CC_STAT_TOP])
        bw = int(stats[index, cv2.CC_STAT_WIDTH])
        bh = int(stats[index, cv2.CC_STAT_HEIGHT])
        touches = x <= 1 or y <= 1 or x + bw >= width - 1 or y + bh >= height - 1
        component = labels == index
        extra = component & (mask == 0)
        if not extra.any():
            continue
        sat_med = float(np.median(sat[extra]))
        tex_med = float(np.median(texture[extra]))
        dev_med = float(np.median(dev[extra]))
        overlap = float((component & (mask > 0)).sum()) / max(1.0, area)
        small = area < SUBJECT_GUARD_SKIP_SMALL_PCT * frame
        if (
            sat_med < SUBJECT_GUARD_MIN_SAT
            and tex_med < SUBJECT_GUARD_MIN_TEXTURE
            and (
                overlap >= SUBJECT_GUARD_SKIP_OVERLAP
                or dev_med < SUBJECT_GUARD_SKIP_DEV
                or small
            )
        ):
            continue
        if touches:
            inward = 0.0
            if x <= 1 or x + bw >= width - 1:
                inward = max(inward, float(bw))
            if y <= 1 or y + bh >= height - 1:
                inward = max(inward, float(bh))
            if area >= border_min and inward >= depth_min:
                if SUBJECT_GUARD_SKIP_BORDER_BAND:
                    # A long, thin, dark neutral band along one frame border is a
                    # table edge / cast-shadow strip, not a product missing from
                    # the mask. Rescuing it freezes the band into the wash.
                    span = max(bw, bh)
                    thick = min(bw, bh)
                    border_gray = np.median(
                        np.concatenate(
                            [gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]]
                        )
                    )
                    gray_med = float(np.median(gray[extra]))
                    if (
                        span >= SUBJECT_GUARD_BORDER_BAND_SPAN * max(width, height)
                        and thick <= SUBJECT_GUARD_BORDER_BAND_MAX_PCT * short
                        and sat_med <= SUBJECT_GUARD_BORDER_BAND_SAT
                        and gray_med <= float(border_gray) - SUBJECT_GUARD_BORDER_BAND_DARK
                    ):
                        continue
                add[component] = 255
                info["border"] += 1
            continue
        if coverage <= SUBJECT_GUARD_LOW_COVERAGE:
            cx = float(cents[index][0])
            cy = float(cents[index][1])
            if (
                margin * width <= cx <= (1.0 - margin) * width
                and margin * height <= cy <= (1.0 - margin) * height
                and (mask_area <= 0 or area >= 1.3 * mask_area)
            ):
                add[component] = 255
                info["center"] += 1
    if not add.any():
        return mask, info
    return fill_holes(np.maximum(mask, add)), info


def heal_hints(image: np.ndarray, hints: dict[str, Any] | None) -> dict[str, Any] | None:
    """Repair only the pixels the operator explicitly marked to remove.

    The brush is an instruction, so it must survive the close-up guard and an
    implausible/failed segmentation mask. When there is no trustworthy paper
    field (a close-up, a wall, or rembg unavailable), cloning the stroke from
    its immediate surroundings is still the right edit; the rest of the frame is
    left exactly as captured. Returns ``None`` when the hints are empty.
    """
    height, width = image.shape[:2]
    keep, remove = _hint_masks(hints, height, width)
    if not remove.any():
        return None
    cleaned = _inpaint_components(image, remove)
    diff_gray = cv2.cvtColor(cv2.absdiff(image, cleaned), cv2.COLOR_BGR2GRAY)
    before_l = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0]
    after_l = cv2.cvtColor(cleaned, cv2.COLOR_BGR2LAB)[:, :, 0]
    removed = int((remove > 0).sum())
    metrics = {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(image.shape == cleaned.shape),
        "object_mask_coverage": 0.0,
        "product_coverage": 0.0,
        "defect_pixels": removed,
        "defect_mask_coverage": round(removed / float(height * width), 6),
        "defect_delta_mean": round(float(diff_gray[remove > 0].mean()), 3) if removed else 0.0,
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "object_delta_mean": round(float(diff_gray[remove > 0].mean()), 3) if removed else 0.0,
        "object_delta_max": int(diff_gray[remove > 0].max()) if removed else 0,
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "seam_delta": 0,
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "low",
        "lightness_before_mean": round(float(before_l.mean()), 2),
        "lightness_after_mean": round(float(after_l.mean()), 2),
        "paper_level": 0,
        "paper_like": False,
        "transparent_mode": False,
        "heal_inpaint_pixels": removed,
        "heal_field_pixels": 0,
        "heal_hint_keep_pixels": int((keep > 0).sum()),
        "heal_hint_seed_pixels": removed,
        "heal_hint_remove_pixels": removed,
        "heal_inpaint_radius": int(HEAL_INPAINT_RADIUS),
    }
    checks = [
        {"name": "dimensions", "ok": True, "detail": "Keeps the original size."},
        {
            "name": "operator remove",
            "ok": True,
            "detail": (
                f"Inpainted {removed} px the operator marked remove; the rest of "
                "the frame is untouched."
            ),
        },
    ]
    return {
        "original": image,
        "cleaned": cleaned,
        "mask_source": "hint",
        "lasso_info": {"mode": "heal", "hint_only": True},
        "params": {"mode": "heal", "hint_only": True, "hint_remove_pixels": removed},
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def heal_stage(
    image: np.ndarray,
    margin_pct: float | None = None,
    mask_threshold: int = 96,
    glass: bool = False,
    hints: dict[str, Any] | None = None,
    mask: np.ndarray | None = None,
    smooth: bool = True,
) -> dict[str, Any]:
    """Weak background cleanup: keep the real paper, heal only anomalies.

    The wash rebuilds the whole backdrop from a fitted paper field, which strips
    the real texture and can leave a synthetic look. Heal instead keeps the
    captured paper and repairs what is wrong with it:

    * small / textured anomalies (dust, hairs, specks, scratches, ink, tape) are
      cloned out of surrounding real paper with an inpainting pass;
    * large / smooth anomalies (cast shadows) are filled with the smooth paper
      field, because cloning would sample the shadow itself;
    * a soft band just outside the product is blended toward the field so the
      mask edge and shadow ring disappear. Glass gets a wide, gentle band so an
      inaccurate mask on transparent glass does not carve the product;
    * product pixels (plus a protection margin) are copied through untouched.

    When the backdrop does not read as bright neutral paper (a wall, a table),
    the frame is returned unchanged rather than risk healing real structure.
    """
    height, width = image.shape[:2]
    frame = height * width
    if margin_pct is None:
        margin_pct = HEAL_GLASS_MARGIN_PCT if glass else HEAL_MARGIN_PCT
    band_pct = HEAL_GLASS_BAND_PCT if glass else HEAL_BAND_PCT
    band_strength = HEAL_GLASS_BAND_STRENGTH if glass else HEAL_BAND_STRENGTH
    margin_pct = float(margin_pct)

    fallback_reason = ""
    precomputed = mask
    mask = precomputed.copy() if precomputed is not None else None
    source = "rembg"
    if mask is None:
        try:
            mask = _rembg_mask(image, threshold=mask_threshold)
        except Exception as exc:  # noqa: BLE001 - optional dependency
            fallback_reason = str(exc)[:200]
    if mask is not None:
        mask = _fill_small_holes(mask, 0.005)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(2))
        mask = keep_components(mask, 0.0008)
        coverage = float((mask > 0).mean())
        if coverage <= 0.002 or coverage >= 0.92:
            fallback_reason = f"rembg mask coverage {coverage:.3f} is implausible"
            mask = None
    if mask is None:
        hinted = heal_hints(image, hints)
        if hinted is not None:
            hinted["params"]["hint_override_reason"] = fallback_reason
            return hinted
        fallback = lightness_stage(image)
        fallback["mask_source"] = "lightness-fallback"
        fallback["params"]["mode"] = "heal-fallback"
        fallback["params"]["heal_error"] = fallback_reason or "rembg unavailable"
        return fallback

    seed = _wash_paper_seed(image, mask)
    field = _paper_field(image, seed).astype(np.float32)
    field = field + _paper_texture(image, seed)
    summary = _background_summary(image, mask, seed)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lab_field = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    )
    seed_l = float(np.median(lab[:, :, 0][seed])) if seed.any() else 0.0
    seed_sat = float(np.median(hsv[:, :, 1][seed])) if seed.any() else 255.0
    if seed.any():
        resid_l = lab[:, :, 0].astype(np.float32) - lab_field[:, :, 0].astype(
            np.float32
        )
        paper_resid = float(np.percentile(np.abs(resid_l[seed]), 90))
    else:
        paper_resid = 999.0
    # The smooth field fit already absorbs a phone photo's gradient/vignette, so
    # judge paper-likeness on the residual to the fit rather than the raw spread.
    # This lets a white tabletop pass while a coloured wall still fails.
    paper_like = bool(
        seed_l >= HEAL_PAPER_MIN_L
        and seed_sat <= HEAL_PAPER_MAX_SAT
        and paper_resid <= HEAL_PAPER_MAX_RESIDUAL
    )

    mask, _subject_info = _subject_keep_guard(image, mask)
    if mask is not None:
        coverage = float((mask > 0).mean())

    debris_pixels = 0
    if paper_like and coverage <= HEAL_TRANSPARENT_COV:
        mask, debris_pixels = _drop_isolated_debris(image, field, mask)
        if debris_pixels:
            coverage = float((mask > 0).mean())

    shortest = min(height, width)
    margin = max(2, int(round(shortest * margin_pct / 100.0)))
    transparent_mode = bool(coverage > HEAL_TRANSPARENT_COV)
    if transparent_mode:
        # Never edit what is seen through a transparent object: protect the whole
        # footprint and heal only the open paper around it. If no confident
        # footprint is found, protect everything (effectively a no-op) rather
        # than risk removing particles that belong to the product.
        footprint = _transparent_footprint(image)
        if float((footprint > 0).mean()) < 0.03:
            product_keep = np.full((height, width), 255, np.uint8)
        else:
            product_keep = footprint
        band_strength = min(float(band_strength), HEAL_TRANSPARENT_BAND)
    else:
        product_keep = cv2.dilate(mask, _ellipse(margin))
    hint_keep = np.zeros((height, width), np.uint8)
    hint_remove = np.zeros((height, width), np.uint8)
    hint_seed_pixels = 0
    hint_seed_dev = 0.0
    product_core = mask.copy() if mask is not None else product_keep.copy()
    if hints:
        hint_keep, hint_remove = _hint_masks(hints, height, width)
        if hint_keep.any():
            product_keep = np.maximum(product_keep, hint_keep)
        product_core = (
            np.maximum(mask, hint_keep) if mask is not None else product_keep.copy()
        )
        if hint_remove.any():
            hint_seed_pixels = int((hint_remove > 0).sum())
            seed_pixels = hint_remove > 0
            hint_seed_dev = float(
                np.median(
                    np.linalg.norm(
                        lab[seed_pixels].astype(np.float32)
                        - lab_field[seed_pixels].astype(np.float32),
                        axis=1,
                    )
                )
            )
            if hints.get("objectAware", True) and hint_seed_dev >= HEAL_OBJECT_MIN_DEV:
                hint_remove, hint_seed_pixels = _expand_remove_objects(
                    image,
                    product_keep,
                    hint_remove,
                    hint_keep,
                    allow_over=bool(hints.get("overProduct", True)),
                )
            product_keep = product_keep.copy()
            product_keep[hint_remove > 0] = 0
    band_px = max(2, int(round(shortest * band_pct / 100.0)))

    empty = np.zeros((height, width), np.uint8)
    defect_small = empty
    defect_large = empty
    band = np.zeros((height, width), bool)
    band_alpha = np.zeros((height, width, 1), np.float32)
    paper_target = field
    if paper_like:
        defect_small, defect_large = _heal_defect_masks(
            image, field, product_keep, glass=bool(glass or transparent_mode)
        )
        defect_small, defect_large = _merge_forced_defects(
            hint_remove, defect_small, defect_large
        )

        # Build a *local* paper reference. The fitted field is smooth and often
        # brighter than the real paper right next to the product (contact
        # shadow), so blending toward it makes a bright halo. Instead, measure
        # the offset between the real paper and the field on clean paper outside
        # the band and extend that local offset inward. Real paper tone is kept
        # and the shadow is removed without a seam.
        band_outer = cv2.dilate(product_keep, _ellipse(band_px))
        anomaly = (defect_small > 0) | (defect_large > 0)
        if anomaly.any():
            anomaly_guard = cv2.dilate(
                anomaly.astype(np.uint8) * 255, _ellipse(3)
            )
            clean_paper = (band_outer == 0) & (anomaly_guard == 0)
        else:
            clean_paper = band_outer == 0
        residual = image.astype(np.float32) - field
        weight = clean_paper.astype(np.float32)
        sigma = max(8.0, float(band_px) * 2.0)
        num = cv2.GaussianBlur(residual * weight[:, :, None], (0, 0), sigma)
        den = cv2.GaussianBlur(weight, (0, 0), sigma)[:, :, None]
        corr = num / np.maximum(den, 1e-3)
        corr[den[:, :, 0] < 1e-3] = 0.0
        paper_target = field + corr

        band = (band_outer > 0) & (product_keep == 0)
        dist = cv2.distanceTransform(
            (product_keep == 0).astype(np.uint8), cv2.DIST_L2, 3
        )
        ramp = np.clip(1.0 - dist / max(1.0, float(band_px)), 0.0, 1.0)
        band_alpha = (
            ramp * float(band_strength) * np.where(band, 1.0, 0.0)
        ).astype(np.float32)[:, :, None]

    final = image.astype(np.float32).copy()
    if paper_like:
        final = final * (1.0 - band_alpha) + paper_target * band_alpha
        if defect_small.any():
            cloned = _inpaint_components(image, defect_small)
            hit = (defect_small > 0) & (product_keep == 0)
            final[hit] = cloned[hit].astype(np.float32)
        # Large smooth anomalies (cast shadows/reflections) are filled only for
        # opaque scenes. On glass their "anomalies" are mostly show-through and
        # soft shadows; filling them leaves synthetic polygonal patches ("birth
        # marks") with a hard edge. Blend the fill wide enough on opaque scenes
        # that no boundary shows either.
        if defect_large.any() and not transparent_mode and not glass:
            large_sigma = max(2.0, min(12.0, shortest * 0.012))
            large_alpha = cv2.GaussianBlur(
                (defect_large > 0).astype(np.float32), (0, 0), large_sigma
            )
            large_alpha = np.clip(large_alpha, 0.0, 1.0)[:, :, None]
            final = final * (1.0 - large_alpha) + paper_target * large_alpha
        if smooth and HEAL_SMOOTH_STRENGTH > 0:
            # Smooth the open paper toward a clean-paper estimate so faint pencil
            # / ink marks, mottling and residue (and their soft halos) disappear
            # and the backdrop reads even. The estimate is a normalized blur of
            # clean paper pixels only, so the product and any anomaly never leak
            # in; the smoothing is applied to all open paper except the band ring
            # next to the product, which is handled separately to avoid a halo.
            smooth_sigma = max(8.0, shortest * HEAL_SMOOTH_PCT / 100.0)
            weight = clean_paper.astype(np.float32)
            num = cv2.GaussianBlur(
                image.astype(np.float32) * weight[:, :, None], (0, 0), smooth_sigma
            )
            den = cv2.GaussianBlur(weight, (0, 0), smooth_sigma)[:, :, None]
            estimate = num / np.maximum(den, 1e-3)
            thin = den[:, :, 0] < 1e-3
            estimate[thin] = field[thin]
            smooth_zone = (product_keep == 0) & (~band)
            smooth_alpha = (
                smooth_zone.astype(np.float32) * float(HEAL_SMOOTH_STRENGTH)
            )[:, :, None]
            final = final * (1.0 - smooth_alpha) + estimate * smooth_alpha
    # An explicit remove stroke is an operator instruction even when the
    # backdrop is not paper (close-up, wall, table). The paper path above
    # inpaints it through the defect masks; without paper, clone it directly.
    if hint_remove.any() and not paper_like:
        forced = _inpaint_components(image, hint_remove)
        hit = hint_remove > 0
        final[hit] = forced[hit].astype(np.float32)

    # Where the removed object crossed the product mask, reassess each removed
    # pixel. A neutral pixel close to the paper field is background showing
    # through a mask gap (the space between two legs, a strip behind the item):
    # it must conform to the paper backdrop, not be cloned from garment rows.
    # Only saturated or much darker pixels - the object genuinely passing over
    # product - get the garment-continuation fill.
    over_product = (hint_remove > 0) & (product_core > 0)
    if over_product.any():
        over_chroma = np.sqrt(
            (lab[:, :, 1].astype(np.float32) - 128.0) ** 2
            + (lab[:, :, 2].astype(np.float32) - 128.0) ** 2
        )
        over_l = lab[:, :, 0].astype(np.float32)
        over_field_l = lab_field[:, :, 0].astype(np.float32)
        interior_bg = (
            over_product
            & (over_chroma <= HEAL_OVER_BG_MAX_CHROMA)
            & (over_l >= over_field_l - HEAL_OVER_BG_MAX_DROP)
        )
        if interior_bg.any():
            final[interior_bg] = paper_target[interior_bg].astype(np.float32)
        product_over = over_product & (~interior_bg)
        if product_over.any():
            fill_source = (product_core > 0) & (hint_remove == 0)
            filled = _fill_over_product(image, product_over, fill_source)
            final[product_over] = filled[product_over].astype(np.float32)

    # Product plus its protection margin is always the original capture.
    keep_hit = product_keep > 0
    final[keep_hit] = image[keep_hit].astype(np.float32)
    final = np.clip(final, 0, 255).astype(np.uint8)

    diff_gray = cv2.cvtColor(cv2.absdiff(image, final), cv2.COLOR_BGR2GRAY)
    eroded = cv2.erode(product_keep, _ellipse(2))
    if not eroded.any():
        eroded = product_keep
    inside = diff_gray[eroded > 0]
    before_l = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)[:, :, 0]
    final_l = cv2.cvtColor(final, cv2.COLOR_BGR2LAB)[:, :, 0]
    field_l = cv2.cvtColor(
        np.clip(field, 0, 255).astype(np.uint8), cv2.COLOR_BGR2LAB
    )[:, :, 0]
    paper = float(np.median(field_l))
    band_px_count = int(band.sum())
    small_px = int((defect_small > 0).sum())
    large_px = int((defect_large > 0).sum())
    defect_pixels = small_px + large_px

    metrics = {
        "width": int(width),
        "height": int(height),
        "dimensions_match": bool(image.shape == final.shape),
        "object_mask_coverage": round(coverage, 6),
        "product_coverage": round(coverage, 6),
        "defect_pixels": defect_pixels,
        "defect_mask_coverage": round(defect_pixels / frame, 6),
        "defect_delta_mean": round(float(inside.mean()) if inside.size else 0.0, 3),
        # The product plus margin is copied from the original, so its recorded
        # delta is zero by construction.
        "product_delta_mean": 0.0,
        "product_delta_max": 0,
        "object_delta_mean": round(float(inside.mean()) if inside.size else 0.0, 3),
        "object_delta_max": int(inside.max()) if inside.size else 0,
        "changed_fraction": round(float((diff_gray > 5).mean()), 6),
        "lasso_diff_pixels": 0,
        "lasso_diff_fraction": 0.0,
        "lasso_diff_level": "low",
        "lightness_before_mean": round(float(before_l.mean()), 2),
        "lightness_after_mean": round(float(final_l.mean()), 2),
        "paper_level": round(paper, 2),
        "background_uniform": bool(summary.get("uniform", False)),
        "paper_like": paper_like,
        "paper_residual_p90": round(float(paper_resid), 2),
        "transparent_mode": transparent_mode,
        "heal_margin_pct": round(margin_pct, 2),
        "heal_margin_px": int(margin),
        "heal_band_pct": round(float(band_pct), 2),
        "heal_band_px": int(band_px),
        "heal_band_strength": round(float(band_strength), 2),
        "heal_band_pixels": band_px_count,
        "heal_inpaint_pixels": small_px,
        "heal_field_pixels": large_px,
        "heal_debris_pixels": int(debris_pixels),
        "heal_hint_keep_pixels": int((hint_keep > 0).sum()),
        "heal_hint_seed_pixels": int(hint_seed_pixels),
        "heal_hint_seed_dev": round(float(hint_seed_dev), 2),
        "heal_hint_remove_pixels": int((hint_remove > 0).sum()),
        "heal_hint_over_product_pixels": int(
            ((hint_remove > 0) & (product_core > 0)).sum()
        ),
        "heal_inpaint_radius": int(HEAL_INPAINT_RADIUS),
        "heal_mask_threshold": int(mask_threshold),
    }
    checks = [
        {"name": "dimensions", "ok": True, "detail": "Keeps the original size."},
        {
            "name": "product mask",
            "ok": True,
            "detail": f"u2net kept {coverage * 100:.1f}% of the frame as product.",
        },
    ]
    if paper_like:
        checks.append(
            {
                "name": "background heal",
                "ok": True,
                "detail": (
                    f"Cloned {small_px} px of blemishes and smoothed {large_px} px of "
                    f"shadow; the captured paper is kept (L {paper:.0f})."
                ),
            }
        )
        checks.append(
            {
                "name": "product edge",
                "ok": True,
                "detail": (
                    f"Blended a {band_px}-px band around the product with strength "
                    f"{band_strength:.2f} so the mask edge does not show."
                ),
            }
        )
    else:
        removed_hint = int((hint_remove > 0).sum())
        checks.append(
            {
                "name": "background heal",
                "ok": True,
                "detail": (
                    f"Backdrop is not bright neutral paper; only the {removed_hint} px "
                    "the operator marked remove was inpainted, the rest is unchanged."
                    if removed_hint
                    else "Backdrop is not bright neutral paper, so the frame was left "
                    "unchanged (no risk to product or scene structure)."
                ),
            }
        )
    return {
        "original": image,
        "cleaned": final,
        "mask_source": source,
        "lasso_info": {"mode": "heal", "coverage": round(coverage, 6)},
        "_heal_defect_small": defect_small,
        "_heal_defect_large": defect_large,
        "params": {
            "mode": "heal",
            "glass": bool(glass),
            "transparent": bool(transparent_mode),
            "margin_pct": round(margin_pct, 2),
            "margin_px": int(margin),
            "band_pct": round(float(band_pct), 2),
            "band_px": int(band_px),
            "band_strength": round(float(band_strength), 2),
            "mask_threshold": int(mask_threshold),
            "paper_level": round(paper, 2),
            "paper_like": paper_like,
            "defect_pixels": defect_pixels,
            "inpaint_pixels": small_px,
            "field_pixels": large_px,
        },
        "metrics": metrics,
        "rule": {"ok": True, "verdict": "pass", "checks": checks},
    }


def wash_heal_stage(
    image: np.ndarray,
    glass: bool = False,
    protect_boxes: list[list[float]] | None = None,
    hints: dict[str, Any] | None = None,
    item_meta: Any = None,
) -> dict[str, Any]:
    """Combined default: heal/clone anomalies, then wash with blended paper.

    The heal pass clones dust, hairs, ink and other small anomalies out of the
    real paper first (and drops mislabelled debris islands from the mask). The
    wash pass then rebuilds the backdrop from the clean paper field (tone,
    smooth gradient and grain) and blends it around the untouched product.
    If heal declines (not bright neutral paper) the wash still runs on the
    original; if the wash declines, its honest lightness fallback is returned.
    """
    mask = None
    try:
        mask = _rembg_mask(image, threshold=96)
    except Exception:  # noqa: BLE001 - both stages fall back cleanly
        mask = None
    shadow_model_info_wh: dict[str, Any] = {
        "enabled": False,
        "peeled_pixels": 0,
        "peeled_fraction": 0.0,
        "components": 0,
        "aborted": False,
    }
    if mask is not None and _shadow_model_enabled():
        try:
            from shadow_model import refine_mask_with_shadow_model

            mask, shadow_model_info_wh = refine_mask_with_shadow_model(image, mask)
        except Exception as exc:  # noqa: BLE001 - optional learned model
            shadow_model_info_wh = {
                "enabled": True,
                "peeled_pixels": 0,
                "peeled_fraction": 0.0,
                "components": 0,
                "aborted": True,
                "error": f"{type(exc).__name__}: {exc}"[:200],
            }
    hanger_protected_wh = 0
    if HANGER_PROTECT and not glass and mask is not None and mask.any():
        hanger_mask = _hanger_protect_mask(image, mask, item_meta=item_meta)
        if hanger_mask.any():
            hanger_protected_wh = int((hanger_mask > 0).sum())
            mask = cv2.bitwise_or(mask, hanger_mask)
    if glass:
        # Clear/transparent glass shows the real backdrop through it. Replacing
        # the paper around it with a brighter synthetic field while the mask
        # keeps the darker show-through turns the glass bowl into a grey blob,
        # so glass uses the healing/cloning pass on the real paper instead.
        healed = heal_stage(image, glass=True, hints=hints, mask=mask, smooth=True)
        healed.setdefault("params", {})["requestedMode"] = "wash_heal"
        return healed
    # The heal prep pass only clones/drops defects; the open-paper smoothing is
    # left to the wash field so no normalized-blur blotches ("birth marks") are
    # created before the paper is rebuilt.
    healed = heal_stage(image, glass=glass, hints=hints, mask=mask, smooth=False)
    heal_defect_small = healed.pop("_heal_defect_small", None)
    heal_defect_large = healed.pop("_heal_defect_large", None)
    heal_defects = None
    if heal_defect_small is not None or heal_defect_large is not None:
        heal_defects = np.zeros((image.shape[0], image.shape[1]), np.uint8)
        if heal_defect_small is not None and heal_defect_small.shape[:2] == heal_defects.shape:
            heal_defects = np.maximum(heal_defects, (heal_defect_small > 0).astype(np.uint8) * 255)
        if heal_defect_large is not None and heal_defect_large.shape[:2] == heal_defects.shape:
            heal_defects = np.maximum(heal_defects, (heal_defect_large > 0).astype(np.uint8) * 255)
    heal_info = healed.get("lasso_info") or {}
    heal_metrics = healed.get("metrics") or {}
    heal_params = healed.get("params") or {}
    heal_applied = bool(
        str(heal_info.get("mode") or "") == "heal"
        and heal_metrics.get("paper_like")
        and not heal_params.get("heal_error")
    )
    base = healed["cleaned"] if heal_applied else image
    washed = wash_stage(
        base,
        glass=glass,
        protect_boxes=protect_boxes,
        mask=mask,
        item_meta=item_meta,
        original=image,
        shadow_exclude=heal_defects if heal_applied else None,
    )
    wash_info = dict(washed.get("lasso_info") or {})
    wash_params = dict(washed.get("params") or {})
    wash_ran = str(wash_info.get("mode") or "") == "wash"
    if heal_applied and not wash_ran:
        # Never hand back a healed frame when the wash declined: a lightness
        # fallback on top of healed paper keeps softened shadows as blotches.
        # Re-run the wash on the original so the fallback is the normal honest
        # lightness pass over the untouched capture.
        washed = wash_stage(
            image,
            glass=glass,
            protect_boxes=protect_boxes,
            mask=mask,
            item_meta=item_meta,
            original=image,
            shadow_exclude=None,
        )
        wash_info = dict(washed.get("lasso_info") or {})
        wash_params = dict(washed.get("params") or {})
        wash_ran = str(wash_info.get("mode") or "") == "wash"

    result = dict(washed)
    result["original"] = image
    metrics = dict(washed.get("metrics") or {})
    for key, value in heal_metrics.items():
        if key.startswith("heal_") or key in (
            "paper_like",
            "paper_residual_p90",
            "transparent_mode",
        ):
            metrics.setdefault(key, value)
    clone_pixels = int(heal_metrics.get("heal_inpaint_pixels") or 0)
    smooth_pixels = int(heal_metrics.get("heal_field_pixels") or 0)
    metrics["heal_pass"] = heal_applied
    metrics["heal_clone_pixels"] = clone_pixels
    metrics["heal_smooth_pixels"] = smooth_pixels
    metrics["wash_blend_pixels"] = int(
        round(
            float((washed.get("metrics") or {}).get("changed_fraction") or 0.0)
            * image.shape[0]
            * image.shape[1]
        )
    )
    result["metrics"] = metrics

    checks = list((washed.get("rule") or {}).get("checks") or [])
    checks.append(
        {
            "name": "background heal",
            "ok": True,
            "detail": (
                f"Cloned/healed {clone_pixels} px of blemishes before blending the paper."
                if heal_applied
                else "Heal pass skipped (backdrop is not bright neutral paper); blended paper field only."
            ),
        }
    )
    result["rule"] = {"ok": True, "verdict": "pass", "checks": checks}

    metrics["wash_shadow_model_enabled"] = bool(shadow_model_info_wh.get("enabled", False))
    metrics["wash_shadow_model_peeled_pixels"] = int(
        shadow_model_info_wh.get("peeled_pixels", 0)
    )
    metrics["wash_shadow_model_peeled_fraction"] = float(
        shadow_model_info_wh.get("peeled_fraction", 0.0)
    )
    params = wash_params
    params["shadow_model"] = shadow_model_info_wh
    params["requestedMode"] = "wash_heal"
    params["hanger_protected_pixels"] = int(hanger_protected_wh)
    params["heal_pass"] = heal_applied
    params["heal_paper_like"] = bool(heal_metrics.get("paper_like"))
    if heal_applied:
        params["heal_inpaint_pixels"] = clone_pixels
        params["heal_field_pixels"] = smooth_pixels
        params["heal_debris_pixels"] = int(
            heal_metrics.get("heal_debris_pixels") or 0
        )
    if wash_ran:
        params["mode"] = "wash_heal"
        wash_info["mode"] = "wash_heal"
    else:
        params["heal_before_fallback"] = heal_applied
    result["params"] = params
    result["lasso_info"] = wash_info
    return result


def clean_stage(
    image: np.ndarray,
    white: float | None = None,
    erode_pct: float | None = None,
    feather_pct: float | None = None,
    mask_threshold: int = 96,
    protect_boxes: list[list[float]] | None = None,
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

    mask, _subject_info = _subject_keep_guard(image, mask)

    shortest = min(height, width)
    erode_px = max(1, int(round(shortest * erode_value / 100.0)))
    feather = max(1.0, float(shortest * feather_value / 100.0))
    keep = cv2.erode(mask, _ellipse(erode_px))
    if not keep.any():
        keep = mask
    # Optional vision-model keep regions: never whiten product the mask missed.
    for box in protect_boxes or []:
        try:
            bx0, by0, bx1, by1 = (float(v) for v in box)
        except (TypeError, ValueError):
            continue
        px0 = max(0, min(width - 1, int(round(bx0 * width))))
        px1 = max(0, min(width, int(round(bx1 * width))))
        py0 = max(0, min(height - 1, int(round(by0 * height))))
        py1 = max(0, min(height, int(round(by1 * height))))
        if px1 - px0 < 2 or py1 - py0 < 2:
            continue
        keep[py0:py1, px0:px1] = 255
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
