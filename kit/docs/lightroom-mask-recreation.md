# Lightroom background-mask handoff and recreation plan

Home-PC handoff for the Lightroom Classic AI background-mask experiments run on
the work PC (2026-12-21/22). The Lightroom output is a high-quality soft matte
for the same product-on-paper shots PhotoPipeline currently stages, so the goal
is to use these pairs to recreate Lightroom's subject/background matte in
PhotoPipeline without making weak work PCs run Lightroom or a heavy model
locally.

Canonical tools/templates: `kit/tools/lightroom/`. Do not commit the customer
images or the export zip; only code/docs are tracked.

## Current status (work PC)

- Workdir: `C:\Users\SwedeMom\Desktop\LightroomBgTest`
- Lightroom plugin: `BgTest.lrplugin/RunBackgroundTest.lua` (crash-safe version;
  snapshots/recovery, state resume, temp-mask cleanup; see below).
- Shadow-golden source set: 180 stems in `paths.txt` / `incoming/extracted/shadow-golden-2026-12-19/`.
- Batch results so far: **123 `ok` masks**, **18 `skipped` (`no_mask`)**, **39 not yet run**.
- Paused cleanly at `Batch stopped: ok=52 skipped=6 failed=0 (resume skipped 83)`.
  Lightroom is closed; resume by running `preflight-batch.ps1`, opening
  Lightroom Classic, switching to Library (`Ctrl+Alt+1`), and running
  **Library > Plug-in Extras > Export AI Background Masks (Test)...**
  (`background.flag` makes it dialog-free; it skips finished stems).
- Export package (built by `kit/tools/lightroom/build_export.py`):
  `Desktop\LightroomBgTest\exports\lightroom-ai-masks-2026-12-22.zip` plus the
  expanded folder of the same name. The work PC's lightweight `upload_server.py`
  serves `exports/` on port 8791 (`http://192.168.1.145:8791/lightroom-ai-masks-2026-12-22.zip`
  on the work LAN; the phone can reach both PCs if the work PC is unavailable).
- Compute policy: keep compute local unless the founder explicitly authorizes
  GCP/cloud. The existing `kit/docs/gcp-l4-batch.md` / `gcp-direct-results.md`
  path is available only after that authorization.

## What is in the handoff package

`README.md`, `OBSERVATIONS.md`, `HANDOFF.md` (this doc), `summary.json`,
`manifest_joined.csv`, `skipped_and_pending.csv`, `contact_sheet_masks.jpg`,
`contact_sheet_white.jpg`.

- `images/` — original source JPEGs (all 180 shadow-golden inputs; 900/2302/4000 px etc.)
- `masks/` — Lightroom white-on-black background matte PNGs (123; full
  resolution, matching the input dimensions)
- `white/` — white-background product JPEG composites from `postprocess.py`
- `telemetry/` — per-photo `settings_before/after_create/peak/after_restore`,
  `masks_before/after_create/peak/after_cleanup`, `telemetry.json`, plus
  `telemetry.jsonl`
- `logs/`, `catalog_capture/` — plugin batch log/status, catalog watcher samples,
  raw develop-settings text snapshots showing the temporary `CorrectionMasks`
  structure
- `model_manifests/` — Lightroom Classic `Resources/ModelZoo` WinML manifests +
  `_summary.json` (tensor shapes and model files/sizes)
- `tools/lightroom/` — plugin source, `postprocess.py`, `build_export.py`,
  `catalog_watch.py`, `serve_preview.py`, `upload_server.py`, and the safety
  scripts (`backup_catalog.py`, `check_catalog.py`, `preflight-batch.ps1`,
  `watch-memory.ps1`)

`manifest_joined.csv` joins every shadow-golden label column (bucket, category,
glass, hanger, expected mode/behavior, review state, known issues, operator
labels/notes, auto-shadow label/rim score/rank role) with Lightroom batch status
and mask statistics (`subject_fraction`, `alpha_mean`, `alpha_soft_fraction`,
matte percentiles, dimensions) and telemetry timings/poll counts.
`skipped_and_pending.csv` lists the 18 `no_mask` skips and 39 unprocessed stems.

## How Lightroom's matte is extracted (observed behavior)

1. The plugin loads each photo into Lightroom Classic 16.1 Develop, switches to
   the masking panel, and calls `LrDevelopController.createNewMask("aiSelection", "background")`.
   It waits up to 60 × 0.25 s for a new mask ID in `getAllMasks()`.
2. It snapshots develop settings (`BG Test Before <stem>`), exports a clean
   original render (`out/orig/<stem>.png`), then temporarily applies:
   - global dark matte sliders: `Exposure2012=-5`, and Contrast/Highlights/
     Shadows/Whites/Blacks/Clarity/Vibrance/Saturation/Dehaze/Texture `-100`;
   - selected-mask local sliders pushed to white: local exposure `+4`, local
     Contrast/Highlights/Shadows/Whites/Blacks/Clarity `+100`;
3. A PNG render in that state is the **white-on-black background matte**
   (white = Lightroom's selected background, black = product). It is exported
   before restoring settings and deleting the temporary mask.
4. `postprocess.py` turns the matte into product alpha:
   - map matte gray `g` using robust white/black points (`p99`/`p2`);
   - `alpha = clip((1 - g - (1 - wht)) / (wht - blk), 0, 1)` then an alpha floor
     of `0.35` (suppresses low-confidence rim/shadow haze);
   - writes RGBA cutout PNG and white-background JPEG, plus preview artifacts
     for the existing Batch Background Remover UI (`serve_preview.py`).
5. The plugin restores the previous develop settings and deletes any mask not
   in the before set; progress is checkpointed to `out/state.tsv` after every
   photo and existing `orig`+`mask` pairs are skipped on resume.

The matte is a **soft alpha** (not a hard binary mask); `alpha_soft_fraction`
median is ~0.5% of frame pixels, p90 ~1.2%, with a few very soft exceptions.

### Crash safety added on 2026-12-22

The work PC has only 8 GB RAM and Lightroom/Chrome can OOM mid-photo. The
plugin now self-heals interrupted items on resume: if `telemetry/<stem>/settings_before.json`
exists but `telemetry.json` is missing, it deletes any masks not in
`masks_before.json`, re-applies `settings_before.json`, then reprocesses. It
also tracks a start-of-attempt mask baseline so normal cleanup never deletes
operator masks. Catalog state was verified clean after the crash using
`check_catalog.py`; `backup_catalog.py` makes consistent online/offline catalog
backups (hardlink-incremental for the 4.4 GB `.lrcat-data` blobs so repeated
backups cost ~200 MB). `preflight-batch.ps1` checks RAM, backups, catalog
cleanliness, starts `watch-memory.ps1` (auto-writes `stop.flag` under 2.5 GB
free virtual memory) and clears stale temp dirs.

## Observed batch statistics (work PC, 2026-12-22)

- Coverage: **123/180 masks**; 18 skipped; 39 pending.
  Skipped stems are mostly `paper_product`/batch-2026-12-17 (12), plus corpus
  and close-up/electronics examples; `no_mask` means no new AI mask appeared
  within the 15 s poll window.
- Timing (`telemetry.jsonl`, n=113 ok entries with timings): total per-photo
  wall time **median 25.4 s, mean 40.4 s, p90 91.9 s, min 15.5 s, max 113.8 s**.
  Median components: mask wait 7.8 s, clean export 4.2 s, local boost 3.5 s,
  matte export 2.9 s, selection 1.8 s. Most time is Lightroom's async mask/render,
  not plugin overhead.
- Alpha: `subject_fraction` median **0.327**, mean 0.355, p10 0.080, p90 0.611,
  min 0.026, max 0.993. Mask dimension distribution: 58× 900², 31× 4000²,
  25× 2302², 7× 909², 1× 2299², 1× 1600² (matching Lightroom exports).
- **Outliers to inspect before using as training labels**:
  - high subject coverage (>80%): `2026-12-17_0281_NRC25525` (90.8%),
    `2026-12-17_0342_NMB17093` (81.4%), `new_2026-12-14_0094` (88.5%),
    `corpus_NRR5999__0005` (94.9%), `corpus_NRC25199__0004` (96.8%),
    `corpus_NRC25198__0003` (99.2%), `corpus_NRC25253__0005` (99.3%)
    (likely product fills the frame or background selection chose the wrong
    region);
  - high soft fraction (>20%): `2026-12-17_0669_NRC25532` (58.3%),
    `2026-12-17_0265_NRC25527` (21.1%);
  - `no_mask` skips and shadow-golden operator notes are also useful negative
    cases. Lightroom is not ground truth for paper shadow quality: the
    shadow-golden set contains 81 `shadow_offender` cases and operator notes
    where Lightroom's matte may still include shadow or miss product parts.
- The local model evidence in `model_manifests/` (shapes, not runtime logs)
  shows Lightroom's stack is an on-device multi-stage pipeline:
  - `select_subject_classifier` (C42 portrait/subject classifier, 224² -> 2)
  - `select_subject_v5_on_device` (EfficientViT-style 1024² -> 5×1024² + 5×2)
  - `select_subject_matte` (salient matting 384×512 -> 1×384×512)
  - `select_subject_refinement` (4-channel coarse 320² -> 2×320², fine 640² -> 2×640²)
  - `refinement_bundle_on_device` (EfficientViT B0 BF16 4ch×768² -> 1×768²)
  - `refinement_bundle_stuff` (4ch×768² -> 1×768², ~83 MB)
  - `stuff_mask_generator` (3ch×768² -> 8×768²)
  - `universal_refinement` (image+seg 480² -> 480²) and
    `ultimate_universal_refinement` (image+seg 576² -> 576²)
  The exact call order is inferred from names/shapes; Adobe does not log it.
  The practical takeaway: **coarse subject segmentation -> soft matting ->
  coarse/fine edge refinement -> stuff/universal refinement**, at multiple
  resolutions, then a soft alpha output. Reproducing that architecture/behavior
  with open models is more important than matching Adobe's proprietary weights.

## Major next steps to recreate Lightroom's remover in PhotoPipeline

1. **Bring up the data package on the home PC**
   - Pull the repo; copy/extract the package outside git into a workdir (e.g.
     `C:\PhotoPipeline\lightroom-work\`); confirm `summary.json`,
     `manifest_joined.csv`, and 123 mask/source pairs.
   - Do not commit `images/`, `masks/`, `white/`, or the zip; the repo is public.
     Keep labels/manifests and scripts in `kit/tools/lightroom/`.
   - Run `postprocess.py` only if cutouts/white need regeneration:
     `set LIGHTROOM_WORKDIR=<workdir>` then
     `venv\Scripts\python kit\tools\lightroom\postprocess.py`.
2. **Baseline the existing pipeline against the Lightroom matte**
   - Run the current `stage.py` / `stage_service.py` `wash_heal` (and `heal`/`light`)
     on the same source images on the home PC. Save `cleaned.png`/mask outputs per stem.
   - Evaluate against Lightroom alpha and the shadow-golden labels: mask IoU /
     Dice, alpha MAE, boundary/rim shadow metrics, product_delta/identity gate,
     and the existing operator categories (`shadow_offender`, `shadow_medium`,
     `control`, `operator_commented`, plus close-up/glass/hanger slices).
   - Split by category/bucket; find where current wash/heal already beats
     Lightroom (shadow cases) and where Lightroom wins (soft edges/complex
     silhouettes). This determines whether the next model is a replacement or
     an edge-refinement/matting add-on.
3. **Recreate the matte model in stages (home PC, GPU if available; CPU fallback)**
   - **Stage A — coarse subject/background mask:** use a strong open subject
     model already in the stack (BiRefNet-general-lite is the current default;
     EfficientViT/SAM/SegFormer variants are candidates) and compare to the
     Lightroom alpha thresholded at 0.5. Track `no_mask`/high-coverage failures.
   - **Stage B — soft alpha refinement:** train or apply a matting/refinement
     head (e.g. salient matting/trimap refinement, or fine-tune BiRefNet/U2Net
     with Lightroom masks as soft targets) to reproduce Lightroom's soft edges
     instead of a hard mask. Use alpha-target loss (BCE/Dice + boundary/L1 on
     soft pixels), weight the shadow-golden shadow offenders and operator notes.
     Consider a lightweight universal refinement pass (image + coarse mask ->
     refined alpha) mirroring Lightroom's coarse/fine refinement idea.
   - **Stage C — data/label hygiene:** exclude or downweight the 7 high-coverage
     outliers and 2 very-soft outliers from automatic labels until visually
     reviewed; keep the 18 `no_mask` cases as fallback/negative examples; add
     more Lightroom masks from the remaining 39 + future batches via
     `build_export.py` when available.
   - **Stage D — shadow/boundary postprocess:** reproduce the Lightroom matte
     normalization first (`p2/p99` + alpha floor 0.35), then tune the
     paper-safe wash/heal boundary specifically for `shadow_offender` cases;
     do not regress `product_delta`/identity gate or glass/stems.
4. **Evaluation gate before integration**
   - Hold out a fixed slice (at least the 20 operator-commented cases + a mix
     of shadow_offenders/controls/close-ups) and report per-bucket metrics,
     failure images, and runtime. Target: match or beat Lightroom mask IoU/Dice
     and improve shadow/operator labels over current wash_heal without
     regressing product preservation.
   - Use the existing review surfaces (`/review` / `/review-cockpit`, or the
     package contact sheets / `bgremover` viewer locally); do not create new
     ad-hoc galleries as the primary review UI.
5. **Integrate into PhotoPipeline once the model passes the gate**
   - Add the new stage as a selectable matte mode in `stage.py`/
     `stage_service.py`/`batch.render_to_dir` with fallbacks:
     new matte -> `heal`/`wash_heal` -> `light` (no-mask/close-up/glass safety
     rules stay in force). Keep `stage_mode` per-item overrides.
   - Run inference on the home PC (stage service) or an authorized GPU worker;
     work PCs should only upload/consume, never run the heavy model. Reuse the
     existing phone-relay / batch-staging / direct-results return legs so work
     PCs stay responsive.
   - Only use GCP/L4 after explicit founder authorization (see compute policy in
     `AGENTS.md`); otherwise use the home PC's local path and CPU fallback.
6. **Fallback / layering plan (last resort)**
   - If the work PC must produce Lightroom masks itself for a difficult set,
     use the tracked plugin + safety scripts as a chunked sidecar: run
     `preflight-batch.ps1`, trigger the plugin in Library, watch
     `out/status.txt`, and pause/close Lightroom between chunks to keep 8 GB
     work PCs alive. `watch-memory.ps1` auto-pauses below 2.5 GB free virtual
     memory; `backup_catalog.py`/`check_catalog.py` protect/verify catalog edits;
     interrupted items self-heal on resume.
   - This is slow (median ~25 s/photo, p90 ~92 s, peaks 114 s) and memory-heavy
     on weak work PCs (browser/Edge OOM when Lightroom + AI rendering overlaps);
     use Lightroom masks as an oracle/layer for training or exceptional items,
     not as the primary production path.
   - Current Lightroom batch is paused with 39 remaining; resume only when the
     work PC has memory headroom (close browsers/Teams; Lightroom + plugin
     recovery is enabled).

## Commands for the home/work handoff

```powershell
# On work PC: rebuild the full package (after postprocess has produced cutouts/white)
$env:LIGHTROOM_WORKDIR = "$env:USERPROFILE\Desktop\LightroomBgTest"
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  kit\tools\lightroom\postprocess.py
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  kit\tools\lightroom\build_export.py --workdir $env:LIGHTROOM_WORKDIR `
  --name lightroom-ai-masks-2026-12-22

# Download from work PC if reachable on LAN (upload_server serves exports/)
# http://192.168.1.145:8791/lightroom-ai-masks-2026-12-22.zip

# On home PC: inspect package
# (extract zip outside the git repo; do not commit images)
Get-Content <pkg>\summary.json
Import-Csv <pkg>\manifest_joined.csv | Format-Table id,status,subject_fraction,timing_total_ms
```

For the fallback Lightroom sidecar on a work PC, run
`preflight-batch.ps1` before starting the plugin; it backs up the catalog,
checks for leftover edits/temp masks, clears stale `out/tmp`, and starts the
memory guard. If Lightroom crashes mid-photo, resume the same menu command; the
plugin removes leftover temp masks, restores `settings_before.json`, and
continues from `state.tsv`.
