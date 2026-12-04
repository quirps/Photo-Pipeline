# Handoff prompt: PhotoPipeline background wash (keep the paper, remove blemishes)

## Role and goal

You are continuing work on PhotoPipeline at
`C:\Users\SwedeMom\AppData\Local\PhotoPipeline`.

The operator rejected the current flat-white background replacement and the
"easy" sample set. Implement a new default staging flow that uses the existing
paper background to **wash over blemishes** (specks, dust, hairs, creases, tape,
props, cast shadows) while keeping the paper's own tone, gradient and texture.
Do not remove or replace the background with flat white. For glass, true
background removal is not possible; the wash must use the given background.

## User's exact feedback (preserve intent)

- "you're not using any of the tough images with specs and shit everywhere."
- "you're also removing the background which we likely can't do anyway with
  glass. so i thought you were going to make something using the given
  background to wash over all the blemishes and use the same background"

Interpretation: the sample report must use the dirtiest originals; the output
background must look like the same paper, only cleaner. The product stays
untouched. Glass stems and bases must not be clipped.

## Current state (2026-12-04)

- Server: FastAPI on 8787, HTTPS capture proxy on 8788. Source is in
  `kit\server`; installed runtime copies are in `server\`. Edit the kit, copy to
  `server\`, restart.
- `batch.STAGE_MODE` currently defaults to `clean`. `stage.clean_stage()`
  replaces the background with flat white 250. This is the rejected approach.
- `stage.lightness_stage()` is the old brighten/lift.
- `stage.glass_stage()` already does the natural paper-field rebuild (u2net
  mask, margin 2%, feather 4, `_paper_seed` / `_paper_field` /
  `_paper_texture`). This is the correct starting point, not `clean_stage`.
- Batch flow: glass flag -> `glass_stage`; otherwise clean/light/legacy.
  Per-item `stage_mode` override (`clean` / `light` / `legacy` / empty) via
  `POST /api/items/{barcode}/stage-mode`. NMZ9086 is forced to `light` because
  u2net misses its left stem.
- `clean_stage` and `glass_stage` are deployed; server was restarted.
  Reports: `reports/compare-latest` (full) and `reports/samples-latest`
  (6 "easy" samples). Both reflect the rejected approach; do not use them as
  the acceptance target.
- Phone capture is already improved: JPEG quality 0.95, 4K request, HUD shows
  the actual stream resolution. Do not redo unless needed.
- rembg/u2net is installed offline (`~/.rembg/models/u2net`), ~1-2 s/frame warm.
  Slower is OK per the operator.
- `app.py` has a BOM; read it with `utf-8-sig`.

## Required implementation

1. Add `wash_stage(image, margin_pct=..., feather=..., mask_threshold=96)` in
   `kit/server/stage.py`, based on `glass_stage`:
   - Build the u2net product mask; fill holes; keep components.
   - Build a **clean paper field** from the background: use the existing
     `_paper_seed` / `_paper_field` / `_paper_texture`, but make the field
     robust to blemishes and cast shadows so it does not reproduce them. The
     field should preserve the paper's average tone, low-frequency
     gradient/curve, and texture. Do not force white or grey.
   - Blend the field over the background outside the product mask. The product
     (and, for glass, a generous dilated protection zone) is copied from the
     original.
   - No flat-white replacement; no hard cutout; no background removal.
   - Suggested margins: normal items small (0.3-1%) to wash shadows near the
     product; glass generous (2%+) so stems/bases are protected. Tune by eye on
     the tough samples.
   - Return a result dict like `glass_stage` with mode `wash`, mask_source
     `rembg`, and metrics (`paper_level`, `background_p90`, coverage,
     `product_delta_max=0`), plus params.
2. Make `wash` the default in `batch.py` (`STAGE_MODE` default `wash`; add it to
   the allowed item `stage_mode` values). Keep `clean` only as an optional
   pure-white mode; keep `light` and `legacy`.
3. Improve the field estimation if needed:
   - Exclude product and local defect/shadow pixels from the seed.
   - Estimate a smooth low-frequency paper field (robust quantile/median/plane,
     inpainting) and add texture from clean paper.
   - Ensure the dark band, tape, blue prop and curved backdrop in the camera
     shots are treated as background and washed with paper, not kept.
   - Avoid a dark halo around the product: do not let the seed include the
     shadow ring; extend the field under the feather zone.
4. Generate a compact report at
   `server/static/reports/samples-<stamp>/` with a `samples-latest` redirect.
   Include 6-8 cards, one frame per item, before/after/diff, a size slider and
   open links. Restage the chosen tough frames in `wash` mode first.
5. Update `glass-notes.md`, `handoff.md` and `AGENTS.md` with the new mode,
   parameters and report URL.

## Tough sample candidates (verify by eye; use the worst 6-8, one per type)

Ranked by background dark fraction / high-frequency detail (first frames):

- `NCM9339` camera; dark curved backdrop, tape/blue prop, ~19% dark bg; frame `0001`
- `NMB16350` camera; ~16% dark bg; `0001`
- `NMB16323` / `NMB16386` camera; ~6-7% dark; `0001`
- `NRC25052` sweater; creases/shadows, high high-frequency; `0001`
- `NMZ9079` RC truck; ~3.3% dark, high high-frequency; `0001`
- `NMZ9081` action figures; high high-frequency; `0001`
- `NMB16398` balloon lights; creases; `0001`
- Glass: `NMZ9091` (true), `NMZ9093` (true), `NMZ9092`, `NMZ9085`,
  `NMZ9080` (glassware; dirty paper/specks); `0001`
- Dolls: `NNB5805` / `NNB5803` (creases/shadows); `0001`
- `NMZ9082` RC truck + props/papers; `0002`

Include at least 2-3 camera/curved-backdrop shots, 1-2 glass/spec shots, one
clothing, one toy and one doll. Do not pick only easy solid objects.

## Acceptance criteria

- After images keep the paper's own tone, gradient and texture; blemishes,
  dust, hairs, creases, tape, props and cast shadows are gone.
- No flat-white/uniform background; no hard mask edge; no dark halo.
- Product body unchanged; glass stems/bases intact.
- The tough samples clearly demonstrate the wash; the report is compact with a
  size control.
- Result JSON reports `mode=wash`; server is running.

## Validation

- Restage via `POST /api/items/{barcode}/frames/{frame_id}/restage`.
- Check `cleanup/<stageId>/result.json` metrics and view `cleaned-preview.jpg`.
- Parse the report's last `<script>` with esprima using the venv Python.
- Restart: stop the listener on 8787, then
  `Start-Process powershell -ArgumentList "-NoProfile","-ExecutionPolicy","Bypass","-WindowStyle","Hidden","-File","$root\start-server.ps1"`.
- Backups: current `pp-backup-20261204-1423-clean-bg`; pre-clean
  `pp-backup-20261204-135453-glass-mode` +
  `pp-backup-20261204-140640-glass-natural`. Take a new backup before edits.
