"""Deterministic pre-publish evaluation layers for staged frames.

These are pure, side-effect-free checks over the ``stage`` record that the
staging engine already writes (mode, rule, metrics, hard gate). They exist so
the review/editor can flag the failure modes that the old rule gate passed:
a requested removal that silently degraded to a lightness lift, a mask that
covered almost nothing (or everything), and a frame the operator later reverted.

Verdicts:
  ``ok``    - safe to publish
  ``warn``  - publishable but should be reviewed
  ``block`` - must not be published without an explicit override / fix

No image decoding happens here, so it is cheap enough to run for every frame
on every plan request.
"""

from typing import Any

# A removal mode was requested, but the engine only produced a gentle lightness
# pass. This is exactly the "intended to remove, did not" case.
REMOVAL_MODES = {"clean", "wash", "heal", "glass"}
FALLBACK_MODES = {"light", "legacy", "lightness", "clean-fallback"}


def _num(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _brightness(
    metrics: dict[str, Any], *, glass: bool, transparent: bool, mode: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Lightness/contrast layers: whitest possible paper without losing the item.

    Background L is measured from the paper border, product L from the product
    mask, so ``contrast`` is how separated the item is from the paper. The
    recommended target is lower for glass, transparent and white-on-white items,
    because lifting the paper eats their contrast first.
    """
    checks: list[dict[str, Any]] = []
    background = _num(metrics.get("background_l"))
    if background is None:
        background = _num(metrics.get("background_p90"))
    if background is None:
        background = _num(metrics.get("background_level"))
    product = _num(metrics.get("product_l"))
    contrast = _num(metrics.get("product_contrast"))
    clip = _num(metrics.get("highlight_clip_fraction"))
    if contrast is None and background is not None and product is not None:
        contrast = abs(background - product)
    if contrast is not None and product is not None and background is not None:
        if abs(background - product) > contrast:
            contrast = abs(background - product)

    light_product = bool(transparent) or bool(
        product is not None and product >= 200.0 and (contrast or 0.0) < 35.0
    )
    if transparent:
        target, min_contrast = 224.0, 36.0
    elif glass:
        target, min_contrast = 230.0, 30.0
    elif light_product:
        target, min_contrast = 226.0, 30.0
    else:
        target, min_contrast = 238.0, 24.0

    headroom = max(0.0, target - background) if background is not None else 0.0
    can_lighten = headroom > 4.0

    if background is None:
        checks.append(
            {
                "level": "info",
                "code": "brightness-unmeasured",
                "detail": "No background lightness metric yet; re-stage to measure it.",
            }
        )
    else:
        detail = f"Paper L {background:.0f}, target {target:.0f}"
        if product is not None:
            detail += f", product L {product:.0f}"
        if contrast is not None:
            detail += f", contrast {contrast:.0f} (floor {min_contrast:.0f})"
        if background >= target - 3.0:
            checks.append({"level": "ok", "code": "background-bright", "detail": detail + "."})
        elif can_lighten:
            if contrast is not None and contrast - headroom < min_contrast:
                checks.append(
                    {
                        "level": "warn",
                        "code": "lighten-would-remove-contrast",
                        "detail": detail
                        + f"; lifting by {headroom:.0f} would leave only {contrast - headroom:.0f}.",
                    }
                )
            else:
                checks.append(
                    {
                        "level": "info",
                        "code": "can-lighten",
                        "detail": detail + f"; can lift ~{headroom:.0f} and still keep {min_contrast:.0f}+.",
                    }
                )
        else:
            checks.append(
                {
                    "level": "info",
                    "code": "brightness-headroom-small",
                    "detail": detail + "; little safe headroom.",
                }
            )

    if clip is not None and clip > 0.015:
        checks.append(
            {
                "level": "block",
                "code": "highlight-clipping",
                "detail": f"{clip * 100:.1f}% of the product is clipped at pure white.",
            }
        )
    if contrast is not None and contrast < min_contrast:
        checks.append(
            {
                "level": "block",
                "code": "low-contrast",
                "detail": f"Product/paper contrast {contrast:.0f} is below the {min_contrast:.0f} floor for this item type.",
            }
        )

    summary = {
        "backgroundL": background,
        "productL": product,
        "contrast": contrast,
        "highlightClip": clip,
        "target": target,
        "minContrast": min_contrast,
        "headroom": round(headroom, 1),
        "canLighten": can_lighten,
        "lightProduct": light_product,
        "mode": mode,
    }
    return checks, summary


def evaluate_frame(
    stage: dict[str, Any] | None,
    *,
    glass: bool = False,
    transparent: bool = False,
    requested_mode: str = "",
    use_original: bool = False,
    superseded: bool = False,
) -> dict[str, Any]:
    """Return ``{verdict, score, checks, recommendation, mode, requestedMode}``."""
    stage = stage or {}
    metrics = stage.get("metrics") or {}
    rule = stage.get("rule") or {}
    hard = stage.get("hard_gate") or stage.get("hardGate") or {}
    mode = str(stage.get("mode") or "").strip().lower()
    requested = str(requested_mode or "").strip().lower()

    checks: list[dict[str, Any]] = []

    def add(level: str, code: str, detail: str) -> None:
        checks.append({"level": level, "code": code, "detail": detail})

    # The operator already chose the untouched original: that always wins.
    if use_original:
        return {
            "verdict": "ok",
            "score": 100,
            "checks": [{"level": "info", "code": "original", "detail": "Operator chose the un-edited original."}],
            "recommendation": "original",
            "mode": mode,
            "requestedMode": requested,
            "brightness": None,
        }

    coverage = _num(metrics.get("object_mask_coverage"))
    if coverage is None:
        coverage = _num(metrics.get("product_coverage"))
    if coverage is None:
        coverage = _num(metrics.get("clean_mask_coverage"))
    changed = _num(metrics.get("changed_fraction"))
    product_delta = _num(metrics.get("product_delta_max"))
    seam = _num(metrics.get("seam_delta"))
    background = _num(metrics.get("background_p90"))
    if background is None:
        background = _num(metrics.get("background_level"))

    if hard.get("fail"):
        violations = hard.get("violations") or []
        add("block", "hard-gate", "Hard gate failed: " + ", ".join(str(v) for v in violations)[:200])

    verdict = str(rule.get("verdict") or "").strip().lower()
    if verdict and verdict != "pass":
        add("block", "rule", "Size/quality rule gate did not pass (" + verdict + ").")

    hint_only = bool(stage.get("hintOnly"))
    hint_pixels = _num(metrics.get("heal_hint_remove_pixels")) or 0
    if hint_only:
        # The mask was implausible/none (close-up, wall, rembg failed), so the
        # operator's brush repaired only the marked pixels. Mask coverage is
        # meaningless here; do not block on it.
        add(
            "info",
            "brush-remove",
            f"Operator brush repaired {int(hint_pixels)} px; mask-size checks skipped.",
        )
    elif coverage is not None:
        if coverage >= 0.90:
            add("block", "mask-too-large", f"Mask covers {coverage * 100:.0f}% of the frame; product/backdrop were not separated.")
        elif coverage <= 0.02:
            add("block", "mask-too-small", f"Mask covers only {coverage * 100:.1f}% of the frame; almost nothing was protected.")
        elif coverage < 0.15 and (changed or 0) > 0.85:
            add("warn", "mask-likely-missed", f"Mask kept {coverage * 100:.0f}% but {changed * 100:.0f}% of the frame was rewritten; verify no product was erased.")

    if mode in FALLBACK_MODES:
        if requested in REMOVAL_MODES:
            add("block", "fallback", f"Requested background removal but produced '{mode}' only.")
        elif not requested:
            add("warn", "fallback-auto", "Automatic staging fell back to a lightness pass; background was not removed.")

    if product_delta is not None and product_delta > 25:
        add("block", "product-changed", f"Product pixels changed by up to {product_delta:.0f} levels.")

    if seam is not None and seam > 30:
        add("warn", "seam", f"Visible seam (delta {seam:.0f}) between product and background.")

    if changed is not None and changed > 0.95:
        add("warn", "all-changed", f"{changed * 100:.0f}% of the frame was rewritten; confirm the shot is right.")

    if background is not None and mode == "clean" and background < 200:
        add("warn", "background", f"Background is only L {background:.0f}; expected a flat white field.")

    if glass:
        add("warn", "glass", "Glass part: check edges, stems and reflections before publishing.")

    if transparent:
        if mode in ("wash", "clean"):
            add("block", "transparent-cutout", "Transparent item was cut out; stage with heal/clone instead.")
        else:
            add("info", "transparent", "Transparent item: heal/clone is the right path.")

    if superseded:
        add("warn", "superseded", "A newer near-identical shot supersedes this frame.")

    brightness_checks, brightness_summary = _brightness(
        metrics, glass=glass, transparent=transparent, mode=mode
    )
    checks.extend(brightness_checks)

    blocks = sum(1 for c in checks if c["level"] == "block")
    warns = sum(1 for c in checks if c["level"] == "warn")
    score = max(0, 100 - blocks * 45 - warns * 12)
    if blocks:
        recommendation = "use-original" if "fallback" in {c["code"] for c in checks} else "restage"
    elif warns:
        recommendation = "review"
    else:
        recommendation = "ready"

    return {
        "verdict": "block" if blocks else ("warn" if warns else "ok"),
        "score": score,
        "blocks": blocks,
        "warnings": warns,
        "checks": checks,
        "recommendation": recommendation,
        "mode": mode,
        "requestedMode": requested,
        "brightness": brightness_summary,
    }


def summarise(evals: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate frame evals for a part / publish plan."""
    blocks = [e for e in evals if e.get("verdict") == "block"]
    warns = [e for e in evals if e.get("verdict") == "warn"]
    score = min((e.get("score", 100) for e in evals), default=100)
    return {
        "verdict": "block" if blocks else ("warn" if warns else "ok"),
        "score": score,
        "blocks": len(blocks),
        "warnings": len(warns),
        "ready": not blocks,
        "overall": [e for e in evals if e.get("verdict") == "block"][:8],
    }
