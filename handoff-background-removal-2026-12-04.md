# Handoff: background remover is deleting product (mask overreach)

Date: 2026-12-04
Scope: default `wash` staging against the current live kit.

## User feedback (verbatim)

- "this background remover preprocesser is removing things it shouldnt, like
  assuming a tag shot inside a shirt, removing the shirt around the tag.."
- "we cant have that, its always suppsoed to be a white grey background, and we
  shoiuldnt be removing it... just cleaning blemishes most of the time.."

## Problem

The product mask (rembg/u2net) drives `wash_stage`, `glass_stage` and
`clean_stage`. On low-contrast subjects (e.g. a hang tag resting on or inside a
shirt), u2net can label part of the shirt/garment as background. The wash then
rebuilds that area with the clean-paper field, so the product is erased around
the tag. This is unacceptable: product pixels must never be removed.

## Intent / constraints

- The capture scene is always a white/grey paper backdrop. We are not trying to
  remove the background; it is known and should be kept, just cleaned.
- Normal operation is **blemish cleaning**: dust, hairs, specks, creases, tape,
  props and cast shadows washed with the same paper tone/gradient/texture.
- Preserve the product. When a region is uncertain, leave the original pixel
  alone rather than washing it.
- Do not let segmentation alone decide what is background. Treat u2net as a
  product-protection hint, not as permission to wash everything outside it.

## Suggested direction for the next session

- Gate washing by backdrop similarity: only replace pixels that clearly match
  the estimated clean-paper field (tone/saturation/brightness) plus deliberate
  blemish/prop regions. Leave anything that looks like product (edges, color,
  non-paper texture) untouched.
- Add a conservative product guard so a wrongly-classified garment area is not
  washed, even if it falls outside the u2net mask.
- For tag-on-fabric and other low-contrast subjects, default to light blemish
  cleanup (or `light`) instead of a full wash. Consider an automatic fallback
  when mask coverage is implausibly large or backdrop similarity is low.
- Keep `wash` as the default, but make it fail safe: leaving the image unchanged
  is always better than erasing product.

## Files

- `kit/server/stage.py` - `wash_stage`, `glass_stage`, `clean_stage`, `_paper_*`
  helpers.
- `kit/server/batch.py` - `STAGE_MODE` default and per-item `stage_mode`.
- `kit/server/app.py` - `/api/items/{barcode}/stage-mode`, restage endpoints.
- `handoff-wash-stage.md` - prior background-wash design. Its "wash the whole
  non-product area" assumption is what breaks on low-contrast subjects; this
  note narrows that.

## Acceptance criteria

- A tag shot inside a shirt keeps the shirt intact around the tag.
- No product pixels are replaced with paper; only backdrop/blemishes are cleaned.
- Uncertain regions remain unchanged.
- Re-stage and inspect `cleanup/<stageId>/cleaned-preview.jpg`, especially the
  tag/clothing tough samples.

## 2026-12-04 session: fail-safe wash guard implemented

`wash_stage` now runs a backdrop/product guard before it rebuilds the paper
field. Outside the u2net mask it rescues a region only when all of these hold:

- it deviates from the estimated paper field in chroma, texture, or brightness;
- it is at least `WASH_GUARD_MIN_AREA` (0.4% of frame);
- it touches the product mask (a missed garment is contiguous with the found
  part), is not border-connected, and is not in the prop-removal region;
- it has a thick core (thin hairs/creases/soft shadow strips stay washable) and
  is coloured/textured/brighter than paper (a neutral darker region is treated
  as cast shadow and washed).

The guard only runs when the background reads as a uniform paper field
(`_background_summary(...).uniform`). On a non-paper scene the old wash is
unchanged, so the guard cannot start protecting a wall.

New: `bgremover/tests/test_wash_guard.py` (synthetic missed-garment case) and
`bgremover/tools/wash_guard_audit.py` (guard off vs on, saves overlays + CSV).
Env: `PIPELINE_WASH_GUARD` (default 1), `PIPELINE_WASH_GUARD_TONE` (18),
`_CHROMA` (12), `_TEXTURE` (6), `_MIN_AREA` (0.004).

Evidence (`u2net`, 10-image `larger-batxh`): only `IMG_7778` changes; it keeps
75524 px of the pillow's striped underside that the mask missed. The other 6
studio shots are byte-identical to the old wash. The 3 non-paper hoodie shots
report `uniform=False`, so the guard is disabled and they are unchanged.

Still open: the original tag-in-shirt frame is not in the repo. Drop it in
`photos/12-1-Test/incoming` (or pass it to `wash_guard_audit.py --input`) and
check the `__guard.png` overlay before calling the acceptance criteria met.
The installed `server/stage.py` is a copy; run `kit\deploy\update.ps1` (or copy
the source) and restart before testing in the live app.

Note: the bgremover merge (`02762c0`) changed the default rembg model in
`kit/server/cleanup.py` from `u2net` to `birefnet-general-lite`. On this box the
evolve3 birefnet run OOM'd (82 MB allocation failure) when several models were
resident; confirm it loads alone at 1600 before relying on it in production, or
set `BGR_MODEL=u2net`. All evidence above was produced with `u2net`.

