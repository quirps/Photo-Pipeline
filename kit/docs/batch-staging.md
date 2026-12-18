# Batch staging console (work PC test flow)

A lightweight work-PC staging view used to test the capture → review → package
path before the home/GCP batch pipeline is wired in.

## What happens

1. The Chrome extension (0.7.22) auto-captures the open Bulk Imaging page:
   - saves the current page cards/images as today's session
     (`data/sessions/<id>/`, SHA-256 image hashes),
   - fetches the full GetItem payload per card from the logged-in page session
     and POSTs it to `POST /api/items/{part}/item-info` (stored under
     `data/item_meta/<part>.json`; raw JSON + normalized title/description/
     condition/category/`Specifications`/pictures).
   - The Sessions panel also has **Capture batch** (force immediate capture)
     and **Batch page** buttons; auto-capture is debounced on card mutations and
     checks every 15s.
2. Open `http://127.0.0.1:8787/batch` on the work PC:
   - header summary: items, included/removed, images, missing GetItem, local
     frame counts staged/queued/error,
   - one card per part number with title, GetItem badge, image count, frame
     status pills, and collapsible image thumbnails (source + sha1/sha256 in
     hover title),
   - **X** on a card asks to confirm, then excludes that part from packaging
     (`POST /api/batch/exclude`); removed cards move to a Removed section with
     **Restore**,
   - **Package batch zip** downloads
     `GET /api/batch/package.zip?session=<id>`.
3. The package zip (`batch-<date>-<stamp>.zip` in `data/batch_exports/`):
   - `<date>/manifest.json` — `kind=photo-pipeline-batch`, flat `images` (name,
     zipEntry, originalName, sha1, sha256, bytes, source card/frame_raw/
     frame_cleaned, partNumber, slot, normalized item, itemMetaPath) and grouped
     `items`,
   - `<date>/manifest.csv` — daily-compatible per-image rows (`name`,
     `originalName`, `sha256`, `sha1`, `partNumber`, ...),
   - `<date>/item_meta/<part>.json` — stored raw GetItem record,
   - `<date>/images/<part>/<date>_<seq>_<part>.<ext>` — unique images per part
     (deduped by sha256 per part; card images and local raw/cleaned frames are
     both captured, deduped when bytes match).
   Only included (not removed) items are packaged.

## API summary

- `POST /api/items/{barcode}/item-info` — body `{source, raw}` (raw GetItem
  payload); returns normalized `item`.
- `GET /api/items/{barcode}/item-info` — stored record.
- `GET /api/batch/overview?session=` — live overview for the page.
- `POST /api/batch/exclude` — `{partNumber, excluded: true|false}`.
- `GET /api/batch/package.zip?session=` — build + download batch zip.
- `GET /api/batch/latest.zip` — newest built package.
- `GET /batch` — the staging console page.

## Item data captured

`item_meta/<part>.json` keeps the raw GetItem payload plus a normalized summary:
title, short/full description, condition/conditionDescription, brand/MPN/UPC/
ISBN, qty/startPrice, item/package dimensions & weight, eBay/store category,
pictures, and specifications. `ItemSpecs` is an eBay-style XML string
(`<ItemSpecifics><NameValueList><Name>..</Name><Value>..</Value>...`) and is
parsed into the `specifications` map alongside JSON `Specifications`/aspects
shapes. The batch card shows all specs, full description, dimensions/extra
fields, and links to the raw JSON.

## Phone upload latency: direct raw upload

Normally the capture app calls the home stage service first (`/stage`, rembg +
vision check ~20–35 s on the home CPU), then uploads the cleaned result to the
work PC — so a phone snap can take ~40 s to appear even on LAN. For the
work-first batch staging flow, enable **Direct raw upload to work PC (skip home
stage; stage later)** in capture app Settings (0.5.4+); the phone then POSTs
the raw JPEG to the work server immediately and staging happens later in the
batch pipeline. Until the new APK is installed, clearing/altering the **Stage
token** on the phone makes the home `/stage` call fail fast (401) and triggers
the same raw fallback (the app logs `stage FAILED ... -> RAW fallback`).

## Sending the staging package to home

- Work PC: `GET /api/batch/package.zip` builds and downloads the zip; no
  `?session=` falls back to the newest/best today session. `GET
  /api/batch/latest.zip` returns the most recent built export.
- Capture app 0.5.4+ Settings has **Send batch staging to home**: downloads
  `/api/batch/package.zip` from the work server, then uploads it to the home
  stage service as `batch-staging-<date>.zip` via `/daily-batch/raw` (multipart
  fallback on 404) with the progress dialog.
- Home side: file appears under `daily-incoming/batch-staging-<date>.zip`;
  `training_pipeline.py run` extracts images into `training/daily/<date>/images`,
  raw GetItem records into `training/daily/<date>/item_meta/<part>.json`, and
  preserves the item manifest under
  `training/daily/<date>/item-manifests/batch-staging-<date>.json`.
- **Do not confuse with "Send today's batch to home"**: that button downloads
  `/api/daily/latest.zip` (the USB/daily corpus zip built from `daily/<date>/`,
  images + daily `manifest.csv` only, no GetItem/part linkage). The
  metadata-rich staging package is `batch-staging-<date>.zip` via
  **Send batch staging to home**.

## Container / GCP batch staging with metadata

- `POST /daily-batch` and `POST /daily-batch/raw` on `stage_service.py` still save
  the zip into `daily-incoming` (container: `/data/daily-incoming`) and now also
  queue it for staging when `PIPELINE_BATCH_AUTO=1` (default). Set `=0` to keep
  upload-only behavior.
- The background worker extracts `<date>/manifest.json` (+ `item_meta/<part>.json`
  or each manifest image's `item`), stages every image `wash_heal` (close-up guard
  first) with `item_meta` attached, and writes to `PIPELINE_BATCH_OUT/<zip-stem>/`
  (container: `/data/batch-results`): `staged/<name>.png`, `results.jsonl`,
  `summary.json`, `status.json`.
- `GET /daily-batches` lists incoming zips and their `stage` status
  (`state/total/done/ok/errors/withMeta/outDir`); finished batches also carry
  `resultsUrl`. `GET /health` reports `batchOut`, `batchAuto`, `batchMaxDim`.
- `GET /daily-batches/{name}/results.zip` (`X-Stage-Token`) returns the processed
  images for a finished batch as one zip: `manifest.json` (original
  part/slot/sha mapping), `results.jsonl`, `summary.json`, `status.json`, and
  `staged/<name>.png` for every staged image. Returns 401 on bad token, 404 when
  the batch/output is missing, 409 while the batch is still queued/running. This
  is the return leg the capture app / work server pull after
  `stage.state == "done"`.
- On-demand GCP backend: set `PIPELINE_BATCH_BACKEND=gcp` on the home service
  (`PIPELINE_GCP_PROJECT/ZONE/VM`, defaults `swedemom` / `asia-east1-b` /
  `photo-pipeline-l4`). On upload it starts the L4 VM, waits for health,
  uploads the zip to the VM, mirrors stage progress into local status, pulls
  `results.zip` back into local `batch-results/<stem>`, then stops the VM. The
  VM stays off when idle, and `/daily-batches` + `/results.zip` keep serving
  from the local copy after the VM is stopped.
- Return leg (implicit): after the capture app uploads a batch it waits for
  `stage.state == "done"`, downloads `/daily-batches/<name>/results.zip`, and
  POSTs it to the work server `POST /api/batch/results` (`X-Stage-Token` or
  `X-Pipeline-Token` when `PIPELINE_TOKEN` is set, name via `?name=` or
  `X-Batch-Name`). The work server writes `cleanup/<stageId>/` artifacts for
  each frame found by partNumber + slot/frameId (fallback originalName), marks
  the frame `done`, and stores the zip under `data/batch-results/<stem>/`.
  `GET /api/batch/results` lists them; `GET /api/batch/results/{stem}` returns
  the zip.
- Heal failed returns: `GET /api/batch/returns/failed` lists every included
  image of the current batch whose staged result has not landed on the work
  server (frame not done, card not staged, frame missing) plus recent ingest
  rejections and `counts {total, returned, failed}`. `GET
  /api/batch/returns/failed.zip` repackages just those images (same manifest
  schema) so they can be sent back to home for reprocessing. Card/tracked
  images are now accepted by `/api/batch/results` too: the staged PNG is stored
  through `PartImageStore.mark_staged` (`staged_<hash>.png`). The capture app
  (0.5.6) persists the pending return job in SharedPreferences, resumes it on
  launch, and on launch with nothing pending re-posts the latest finished home
  results when `/api/batch/returns/failed` reports unreturned images.
- Env: `PIPELINE_BATCH_MAX_DIM` (default `PIPELINE_FAST_STAGE_DIM` = 1600),
  `PIPELINE_BATCH_MODE` (default `wash_heal`).
- `POST /stage` accepts an `item_meta` multipart form field (JSON) merged with
  the flat `part/title/condition/description/message` fields; `kit/server/batch.py`
  (`StageQueue`) and `kit/tools/stage_bus.py` now pass per-item metadata too.
- The GCP VM binds the container to `127.0.0.1:8789`; reach it through the SSH
  tunnel (or join the VM to Tailscale) to upload a batch.

## Test notes

- `kit/tests/test_batch_stage.py` covers GetItem normalization/store, exclusion
  store, session card image hashes, overview, exclude/restore, and package zip
  manifest/hashes.
- Runtime copies on the work PC (`server/`, `extension/`) need the updated
  files and the Chrome extension reloaded at `chrome://extensions` after pulling
  source changes.
- Source-side: `kit/server/iteminfo.py`, `kit/server/batch_stage.py`,
  `kit/server/static/batch.html`, `kit/server/app.py`,
  `kit/extension/background.js`, `kit/extension/sessions.js`.
