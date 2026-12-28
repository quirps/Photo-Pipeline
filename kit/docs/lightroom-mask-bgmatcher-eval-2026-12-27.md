---
title: Background-matcher vs cutout routing eval (2026-12-27)
status: eval-ready-for-review
module: kit/tools/lightroom/mode_router.py
report: http://127.0.0.1:8797/
---

# Background-matcher routing eval - 2026-12-27

## Decision

Add a per-item routing eval (`kit/tools/lightroom/mode_router.py`) that recommends
**background matcher** (opaque, clean paper field matched to the shot) instead of a
**transparent cutout** for the classes where full background removal is fragile:
transparent/translucent items, white/light fabrics, and items with many little
gaps/holes to the background. Whole-frame close-ups route to `whole_frame`.

Nothing is wired into production yet. Review the 38-card A/B page at
`http://127.0.0.1:8797/` (job `pp-lightroom-mask-bgmatch-report`): every bg_match
route across 123 pairs, 18 Lightroom `no_mask` items, and 39 pending, plus borderline
cutout controls. Each card wipes **cutout (on a checkerboard so transparency is
visible) vs the real background-matcher output** rendered with
`kit/server/stage.py render_stage(alpha_override=...)` on the same mask.

## Routes (calibrated on the 2026-12-26/27 labels)

| Set | n | bg_match | cutout | whole_frame |
|---|---|---|---|---|
| 123 Lightroom pairs | 123 | 17 | 96 | 10 |
| 18 Lightroom `no_mask` | 18 | 4 | 11 | 3 |
| 39 pending (bfl masks) | 39 | 6 | 31 | 2 |

Calibration facts:
- Of the founder's 41 passed pair cases, only 4 route `bg_match`:
  `2026-12-17_0131_NMB17063` and `0132` (grey translucent domes) and
  `2026-12-17_0245_NRC25530` / `0250` (white crochet doilies). These are exactly the
  named classes, offered as safer alternatives, not failures.
- 0 failed/maybe pair cases route `bg_match` (their issues are slivers, whole-frame
  background, shadows, not the transparent/white/gap class).
- 18 `no_mask` items: 4 bg_match (2 clear plastic domes, 2 low-contrast white
  cards/tags), 3 whole-frame close-ups, 11 high-contrast multi-item / close-up
  cases where Lightroom failed for reasons other than transparency (cards, power
  supplies, hanger jacket). `no_mask` is not a pure bg_match label.
- Pending bg_match: `p20_1629_0109` (223 holes), `p20_1634_0010` (low-contrast
  white), `0011` (light wood cutout parts), `0051` (white paper product),
  `0057` (white/light apparel edge), `0048` (low-contrast dark apparel macro).

## Signals and thresholds

Score 0-100 = max of three evidence families; `bg_match` at score >= 45 unless
coverage >= 0.85 (`whole_frame`).

- **Transparency / low contrast**: CIELAB contrast between product core and
  backdrop < 25 (normalised 25 -> 0), show-through (core pixels within delta 30 of
  backdrop mean) > 55%, or `neutral_translucent` (product sat < 15, lum > 130,
  edge gradient median < 60) - catches clear/translucent glass and plastic.
- **White / light product**: bright low-saturation core > 40% of core, or a bright
  neutral core (lum > 195, sat < 35, contrast < 60) / (lum > 160, sat < 35,
  contrast < 35, edge < 60) - catches white doilies/lace, white paper products.
- **Gaps / holes**: enclosed holes >= 40, or narrow-gap area (background inside a
  17 px morphological closing) > 9% of mask - catches crochet/doily, grilles,
  mesh, cable coils. A single handle-loop hole or a few holes with high contrast
  does not fire.
- Rejected signals during calibration: standalone soft-edge (fired on yellow bowls
  and a cable bundle), hole-area ratio (fired on a basket handle loop), pure hole
  count (fired on a red printed sticker and a cable bundle).

## Use

```python
from mode_router import assess
rec = assess(rgb, product_mask)   # dict: recommended, bg_match_score, reasons, features
```

CLI over a directory:

```
python kit/tools/lightroom/mode_router.py IMAGES_DIR MASKS_DIR out.csv
```

Masks may be `.npy` or `.png`; images `<id>.jpg`.

## Limits / next

- Thresholds are calibrated on one batch; confirm on the 8797 A/B page and label
  a handful (Pass = route right, Fail = wrong). If the founder prefers cutout on
  some flagged doilies/domes, raise `bg_match_score` threshold or add a per-route
  override.
- A routing decision only picks the output mode; the mask still drives product
  protection. Where the mask misses product (e.g. white blotches), neither mode
  repairs it - that stays with the mask fix (white-blotch eval + consensus patch).
- Production integration (next): call `assess` in the stage/mask provider; when
  `bg_match`, render with the existing wash/heal paper-matched path; when
  `cutout`, keep the transparent alpha; when `whole_frame`, keep the frame.

## Previewer showcase (updated)

The 8797 report now opens on the **Showcase: bg_match** view (all 27 bg_match routes first, sorted by set and score, with a jump table); switch to All to see the borderline cutout controls. The trial-1 report at 8796 also tags every card with its routing call and adds a **Background-match candidates (23)** chip (17 pairs + 6 pending).
