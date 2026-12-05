# Glass backdrop notes

Living notes for tuning the staging whitening on clear glass. Update this table
whenever a glass item is shot/restaged so the default can be improved.

## Current default: paper wash (2026-12-04)

Set in `kit\server\stage.py` (and installed `server\stage.py`):

- Default stage mode is **`wash`** (`batch.STAGE_MODE=wash`,
  `stage.wash_stage()`). It keeps the real paper background instead of replacing
  it with flat white.
- Algorithm: build the offline u2net product mask; drop printed-paper props
  (instruction sheets/flyers) from it; learn a robust clean-paper sample
  (ignores specks, print, shadow ring and cast shadows); rebuild the paper tone,
  smooth gradient and grain; blend that paper over everything outside the
  product so the product itself is copied untouched from the original.
- Margins: normal items **0.5% of the short side**, feather **3 px** (washes the
  shadow ring close to the product). Glass (`glass: true`) uses **2.5%**,
  feather **6 px**, and no prop suppression, so thin stems/bases are protected.
- Env overrides: `PIPELINE_WASH_MARGIN_PCT` (0.5),
  `PIPELINE_WASH_FEATHER` (3.0), `PIPELINE_WASH_GLASS_MARGIN_PCT` (2.5),
  `PIPELINE_WASH_GLASS_FEATHER` (6.0), `PIPELINE_WASH_PROP_MIN_INK` (0.02),
  `PIPELINE_WASH_PROPS` (1; set `0` to disable prop suppression).
- `wash` is also allowed as a per-item `stage_mode`. `clean` remains an
  optional pure-white mode; `light` (the old lift) and `legacy` still exist.
- `PIPELINE_WHITE_TARGET` = **238** and `PIPELINE_WHITE_MAX_GAIN` = **2.2** now
  only matter for `lightness_stage()` and the wash fallback.
- Report: `http://127.0.0.1:8787/reports/samples-latest/` (the tough originals).

Read at import time; change the env var in `start-server.ps1` (or the caller)
and restart the server. Re-stage a frame to apply.

**Scope 2026-12-04:** the earlier flat-white `clean_stage()` was rejected by the
operator. `wash` is the new default; glass keeps the same real-paper background
with a wider protection margin. NMZ9086 still uses `light` because u2net misses
its left stem (a generous margin cannot invent a missing stem).

## Tuning rule for the optional `light` lift (inch up, do not jump)

1. Start at 238. Re-stage one representative frame of the glass item.
2. Look at `background_p90` in `cleanup\<stageId>\result.json`.
3. If the backdrop still reads grey and the glass/stem is not washed out,
   raise by 4: 238 -> 242 -> 246 -> 250. Restart + re-stage between steps.
4. Stop when the stem/thin edges start to fade or `object_delta_mean` climbs
   above ~75 on clear glass (currently the light glass items sit at 72-90).
5. Record the result below, including the barcode and the target that looked
   best.

Camera side (phone capture): use the new 1x-4x zoom to fill the frame with the
item; a tighter capture means the paper dominates the frame and whitens more
evenly. Keep the paper smooth and lit, avoid shadows crossing the label.

## Glass natural-paper flow (kept as fallback; batch now calls wash)

Implemented 2026-12-04 as a stopgap, then folded into `wash_stage(glass=True)`.
`glass_stage()` remains in `stage.py` for old callers, but the batch queue now
uses the wash flow for glass too. The mask backend can still be swapped on
Monday without changing the flag/API/UI/restage plumbing.

First attempt composited the cutout onto pure white. That was wrong for clear
glass: white looked unnatural and the tight mask clipped stems. Current version
rebuilds the *actual* paper around the product instead:

- Per-item flag: `items.json` -> `glass: true/false`. Toggle it on the staging
  page with the **Glass** button on a part card, or:
  `POST /api/items/{barcode}/glass` body `{"glass": true}` (default also
  re-stages every frame). Turning it off re-stages back to the normal lift.
- Staging: `batch._stage` sees the flag and calls `stage.glass_stage()` instead
  of `lightness_stage()` / `stage_image()`.
- Mask: `cleanup._rembg_mask` (u2net, offline model already installed) with
  threshold 96, holes filled, small components dropped.
- Protection: the mask is dilated by `margin_pct` = 2% of the short side and
  feathered by `feather` = 4 px. This is deliberately generous so thin stems and
  rims are not clipped; it is *not* a hard cutout.
- Background: `_paper_field` + `_paper_texture` estimate the real paper tone,
  gradient and grain, and that paper is blended over everything outside the
  protected mask. Blemishes/dirt on the paper are covered, and the paper keeps
  its natural shade (e.g. L ~163-173), not white.
- Fallback: if rembg is missing or the mask coverage is < 0.2% or > 92%, it
  falls back to `lightness_stage` and records `glass_error` in the result params.
- Result markers: `mode: glass`, `mask_source: rembg`,
  `metrics.paper_level`, `metrics.background_p90` (natural paper tone, not 255),
  `metrics.glass_mask_coverage`.
- Cost: ~1-2 s warm per 909 px frame on this PC (first call ~4-8 s loads the
  model). Fine for the staging queue, not for real-time.
- Limitation: u2net can miss very faint thin stems (NMZ9086 left glass). Check
  the preview; if a stem/base vanishes, leave Glass off for that item or retake
  with more edge contrast. Good results: NMZ9091, NMZ9093.
- Swap point on Monday: replace the mask source inside `glass_stage()`; the
  flag/API/UI/restage plumbing stays.

## Glass items log

| Date | Barcode | What it is | Paper L | Target | Gain | bg_p90 | L before->after | object delta mean | Outcome / note |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-04 | NMZ9091 | ANKENY VINEYARD stemmed glasses | 165/168 | 238 lift | 1.44 | 239 | 160.6 -> 228.1 | 72.9 | Lift at 238 OK; 252 too bright. **Now natural-paper glass flow**: paper L 168, bg p90 168, mask 26.8%, inside delta 0.08, stems intact, blemishes gone. |
| 2026-12-04 | NMZ9086 | REDHAWK printed stemmed glasses | 168-173 | 252 lift | 1.47-1.50 | 254 | ~166 -> ~240-248 | 80-87 | Lift at 252 looked clean. Natural-paper flow is good for the bowls but u2net misses the left stem/base; keep Glass off for this item or retake with more edge contrast. |
| 2026-12-04 | NMZ9093 | Plain clear stemmed glasses | 162/163 | lift 252 | 1.56 | 253 | 159.6 -> 243.1 | 90.2 | **Now natural-paper glass flow**: paper L 163, bg p90 163, mask 24.2%, stems/bases intact, blemishes gone. |

2026-12-04 15:43 wash re-stage: NMZ9091 paper L 168 / bg p90 168,
NMZ9093 paper L 163 / bg p90 163, both `mode=wash`, stems/bases intact
(`reports/samples-latest`).

Non-glass recent items for reference (do not use for the glass default):
NMZ9082 and NMZ9079 are the RC truck + controller; NRC25052 is a red sweater.

## History

- 2026-12-04 (before this note): default `lightness_stage` did a 1%-99%
  percentile stretch. On light-grey paper this dragged the whole backdrop down
  to a dark grey (e.g. NMZ9091 `background_p90` ~232). Replaced with the
  weighted paper lift.
- 2026-12-04: first lift default was 252. NMZ9091 came out too bright (stem
  nearly gone; `object_delta_mean` 85.7). Lowered the default to 238 and
  re-staged NMZ9091 (delta 72.9, backdrop 239).
- 2026-12-04 offline check on NMZ9091: 242 -> bg 243, delta 76.8 (still clean,
  stem visible); 244 -> bg 245, delta 78.7 (starting to wash). 238 kept as the
  safe floor. Next: try 242 on a real re-stage, then 246 on NMZ9093.
- Next: test 242 then 246 on NMZ9091 and NMZ9093; if clean, consider raising the
  default. Keep 238 as the safe floor.
- 2026-12-04: glass cutout first used a pure-white composite. Operator rejected
  it: glass is transparent, so white looks unnatural, and the tight mask clipped
  the stem. Replaced with the natural-paper rebuild (blend the estimated paper
  over the background outside a generous 2% / 4px-feathered mask). NMZ9091 and
  NMZ9093 re-staged; both keep the grey paper tone and neither clips the stems.

## Where the numbers come from

`cleanup\<barcode>-<hash>-<frame>\result.json` -> `metrics`:

- `paper_level`: estimated paper tone (0-255).
- `white_gain`: multiplier applied (target / paper, capped).
- `background_p90`: 90th percentile of the finished border (higher = whiter).
- `lightness_before_mean` -> `lightness_after_mean`: overall brightness move.
- `object_delta_mean`: average pixel change; very high means over-processed.
