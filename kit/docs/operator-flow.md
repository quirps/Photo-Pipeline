# Operator flow (current state, end to end)

This is the flow as it exists after the 2026-12-10 work. Use it to test the
pipeline on the home PC, and to see what is deliberately still missing.

## 1. Capture (phone)

- Shutter -> JPEG -> `ImageProcessor` crops to the 1:1 guide -> **local blur
  check** (`BlurEstimator`).
- If the score is below 60, a dialog shows the captured image with **Accept** /
  **Retake**. Retake discards the shot (never uploaded); Accept queues it.
- Upload queue is file-backed; failures stay in Status to retry/remove.
- No transparent / retake-message / brush controls on the phone UI yet (see
  gaps). Glass is a preset, not a per-item flag on the phone.

## 2. Upload (server)

- `POST /upload` validates the image, computes sharpness, returns
  `quality { sharpness, verdict, threshold }`, attaches the active barcode, and
  creates a queued frame.
- Every step is written to the checkpoint log (`/api/checkpoints`), visible on
  `/status`.

## 3. Staging (home PC or git relay)

- Two transports:
  - **Git stage bus** (`kit/tools/stage_bus.py`): `job.json` now carries
    `transparent`, `operatorMessage`, `retakeHints`; the worker routes
    transparent items to `heal` and returns the normal result.
  - **Phone relay** (`kit/tools/stage_service.py`): still only
    `wash / light / glass / clean`, no heal, no transparent, no message/hints.
- Modes: `heal` = keep real paper, clone out blemishes (recommended for paper and
  transparent items); `wash` = rebuild paper from the field; `clean` = flat white;
  `light` = gentle brightness only.
- Transparent items are forced to `heal` locally.

## 4. Review (staging board `/stage`)

- Each part card shows: photos, per-photo **eval badge** (OK / CHECK / BLOCK with
  hover detail), **Orig** toggle (untouched upload), **Retake** prompt
  (operator message + mode), glass toggle, transparent toggle, target, and
  **Update main page**.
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

## Known gaps (before/alongside the major test)

1. **Touch/brush mask editor** (smart background removal) is not built. The
   server accepts brush hints on retake, but no UI produces them yet.
2. **Phone relay parity**: `stage_service` lacks `heal`, transparent and
   message/hints; the Android UI has no transparent/retake-message controls.
   Use the git stage bus (or local staging) for those until this is done.
3. **Spot heal quality**: the e2e report shows a real blemish is *not* removed by
   `heal_stage` on the synthetic sample (product untouched). Tune
   `_heal_defect_masks` before relying on spot removal.
4. **Brightness metrics on old frames**: frames staged before this change have no
   `background_l/product_l`; re-stage to measure contrast. The eval falls back to
   background level only for those.
5. **Android build**: this PC cannot build the capture app; use the home PC
   (`kit/docs/android-workflow.md`).
6. **Stage page headless render** is not asserted in the e2e suite (Chrome
   `--dump-dom` hung on its polling timers); the page is checked by HTTP 200 and
   the `/api/stage/parts` contract instead.

## Suggested home-PC test order

1. Build + install the capture app; verify the blur alert Accept/Retake behavior
   and tune the threshold.
2. Upload a part; confirm `/status` shows upload -> queued -> (home stage) done.
3. On `/stage`, confirm eval badges, use-original, transparent, retake prompt,
   and that a blocked part refuses a silent publish.
4. Publish a ready part; confirm `publishedRev` and that a re-stage marks it
   dirty.
5. Run `kit/tools/e2e/run_suite.py` and open the report.
