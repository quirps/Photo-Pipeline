# Operator flow (current state, end to end)

This is the flow as it exists after the 2026-12-10 work. Use it to test the
pipeline on the home PC, and to see what is deliberately still missing.

## 1. Capture (phone)

- Shutter -> JPEG -> `ImageProcessor` crops to the 1:1 guide -> **local blur
  check** (`BlurEstimator`).
- If the score is below 60, a dialog shows the captured image with **Accept** /
  **Retake**. Retake discards the shot (never uploaded); Accept queues it.
- Upload queue is file-backed; failures stay in Status to retry/remove.
- The main screen has a **Transparent** toggle (routes the shot to heal, never a
  cut-out) and Settings has a **stage mode** field (`clean`/`heal`/`wash`/`light`).
  Both travel with every upload so the server keeps the same route on a restage.
- Retake-message/brush controls live on the staging board, not the phone UI.
- **Mock folder import** (`/mock.html`, also linked from `/stage` and `/capture`):
  pick a folder of product images and import them as one part. *Instant mock*
  uploads each image as both original and cleaned (`prestaged=1`) with synthetic
  pass metrics, so the board/review/brush UI populates immediately without
  rembg. *Real stage* runs the normal pipeline with the chosen mode.

## 2. Upload (server)

- `POST /upload` validates the image, computes sharpness, and rejects a
  blank/near-black frame (`PIPELINE_BLANK_*`) before it becomes a stuck frame.
  It returns `quality { sharpness, verdict, threshold }`, attaches the active
  barcode, and creates a queued frame.
- Relay uploads may also carry `stage_mode` and `transparent`; the server
  persists them on the part so a later restage uses the same route.
- Every step is written to the checkpoint log (`/api/checkpoints`), visible on
  `/status`.

## 3. Staging (home PC or git relay)

- Two transports:
  - **Git stage bus** (`kit/tools/stage_bus.py`): `job.json` carries
    `transparent`, `operatorMessage`, `retakeHints`; the worker routes
    transparent items to `heal` and passes brush hints to the heal pass.
  - **Phone relay** (`kit/tools/stage_service.py`): supports
    `wash / heal / light / glass / clean` plus `transparent`, `message` and
    `hints`; a transparent wash is rerouted to heal and hints are applied.
- Modes: `heal` = keep real paper, clone out blemishes (recommended for paper and
  transparent items); `wash` = rebuild paper from the field; `clean` = flat white;
  `light` = gentle brightness only.
- Transparent items are forced to `heal` everywhere.

## 4. Review (staging board `/stage`)

- Each part card shows: photos, per-photo **eval badge** (OK / CHECK / BLOCK with
  hover detail), **Orig** toggle (untouched upload), **Retake** brush editor,
  glass toggle, transparent toggle, target, and **Update main page**.
- **Retake** opens the cleaned image with a brush: paint **Remove** over
  blemishes or **Keep** over product, add an optional instruction, then queue.
  Hints are normalized and sent to the heal pass as keep/remove mask strokes.
  A remove stroke is an explicit operator instruction: it bypasses the close-up
  guard and is inpainted even when the backdrop is not paper or the segmenter
  mask is unusable. Those stages report mode `heal` with `hint_only` metrics and
  skip the mask-size block; the rest of the frame is left untouched.
- **Remove whole object** (default on) treats the stroke as a seed: it grows to
  the touched object's visible colour/shape mask inside a thin band (so a tiny
  mark on a rack/bar removes the whole bar), while the u2net product mask
  protects the item and its boundary. Where the object crosses in front of the
  product, the strip is filled from the nearest product rows (may clone/repeat
  garment texture); turn the option off for a patch-only edit that preserves
  the product untouched.
- **Retakes compound.** Each retake stages from the current cleaned image (a
  snapshot is taken before the cleanup dir is overwritten), not the raw capture,
  so a fine-tune builds on the previous edit. The raw original stays available
  via **Orig** and `/photos/<raw>`; **Start from original** in the retake dialog
  discards prior edits explicitly. A second retake while one is queued is
  refused instead of racing the same cleanup directory.
- While a retake stages, the frame stays on the board with a **Queued** /
  **Staging…** chip, a top **staging bar** counts running/queued work and names
  the frame, and **Update main page** is disabled. On completion the bar shows
  `heal→light (fallback) · eval BLOCK` (plus a toast) so a silent fallback is
  visible. Preview URLs carry a per-stage version, so the image reloads after
  every retake instead of showing the cached previous result.
- The card is marked **blocked** when any frame eval blocks; the Update button
  reads "Blocked - review" and the publish needs an explicit confirmation.
- "Put all in main page" skips blocked parts and reports how many were skipped.
- The developer trace lives on `/status`: foldable item cards, clickable images,
  live color-coded checkpoint log with times and data.

## 5. Publish (explicit)

- The only write path is explicit Publish. There is no background sync.
- Blocked parts are skipped by "Publish session"/"Put all"; a blocked part can be
  published only by confirming on that card.
- After publish, final edits happen on the company Bulk Imaging page. A published
  revision (`publishedRev`) is recorded; re-staging or use-original marks the part
  dirty for the next publish.

## Remaining gaps (2026-12-10 update)

1. **Android build**: this PC cannot build the capture app; the source changes
   (transparent toggle, stage mode, heal/transparent relay) must be built and
   installed on the home PC (`kit/docs/android-workflow.md`).
2. **Brightness metrics on old frames**: frames staged before this change have no
   `background_l/product_l`; re-stage to measure contrast. The eval falls back to
   background level only for those.
3. **Stage page headless render** is not asserted in the e2e suite (Chrome
   `--dump-dom` hung on its polling timers); the page is checked by HTTP 200 and
   the `/api/stage/parts` contract instead.
4. **Model-level tuning** (BiRefNet OOM sizing, mask holes, vision-judge remove
   flapping, identity-vs-quality) remains; it is inference tuning, not pipeline
   plumbing.
5. **Spot heal/brush hints** are deterministic; the home stage service's vision
   prompt still sees the operator message as text only.

## Suggested home-PC test order

1. Build + install the capture app; verify the blur alert Accept/Retake behavior
   and tune the threshold.
2. Upload a part; confirm `/status` shows upload -> queued -> (home stage) done.
3. On `/stage`, confirm eval badges, use-original, transparent, brush retake,
   and that a blocked part refuses a silent publish.
4. Publish a ready part; confirm `publishedRev` and that a re-stage marks it
   dirty.
5. Run `kit/tools/e2e/run_suite.py` and open the report.
