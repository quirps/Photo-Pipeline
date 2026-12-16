# HANDOFF — daily relay probe + item manifest (2026-12-16)

## Context

The nightly USB batch goes daily zip (2.6–2.8 GB) → work server
`/api/daily/latest.zip` → phone "Send today's batch to home" →
home stage service `POST http://100.67.69.72:8789/daily-batch` →
`daily-incoming/`. Last night the phone reported a relay failure while the home
endpoint was up. This change adds a single-photo probe, item-aware manifests
(sha1 + sha256 + GetItem info), and a streaming raw upload route to make that
path debuggable and safer for multi-GB zips.

This is the transport/manifest piece of the broader pre-GCP background-remover,
150-image Docker comparison, and main-flow batch UI plan in
`HANDOFF-background-remover-gcp-2026-12-16.md`; keep the `sha1` + `sha256` +
partNumber/GetItem manifest scheme consistent with that plan.

## What is already in this commit (tested locally)

- `kit/tools/daily_relay_probe.py` — single-photo daily-style zip builder +
  endpoint diagnostics + uploader. Builds:
  - `<date>/<date>_0001.jpg`
  - `<date>/manifest.csv` (sha1 + sha256)
  - `<date>/manifest.json` (full record incl. normalized GetItem fields)
  - `<date>/item.json` (raw GetItem payload, or normalized item)
- `kit/tools/stage_service.py` — new `POST /daily-batch/raw` (raw zip body
  streamed straight to `daily-incoming/`, no multipart temp-file copy); legacy
  `POST /daily-batch` still works; daily logs now include bytes/ms/client.
- `kit/server/daily_batch.py` — daily `manifest.csv` now also writes `sha1`
  (new imports only); zip rebuild is lock-serialized with unique `.part` names.
- `kit/tools/e2e/training_pipeline.py` — per-batch manifest keeps
  `sha1`+`sha256`; zip `manifest.json` is preserved under
  `training/daily/<batch>/item-manifests/<zip>.json`.
- `kit/capture-app` source — `Test home server` button (shows stage version,
  incoming folder + latest zip name), `Send test zip to home` button (builds a
  tiny `phone-probe-<date>.zip` with manifest + sha1/sha256 and posts it to
  `/daily-batch/raw`, no full-day download), visible status at the top, modal
  transfer dialog with download/upload progress bar, phase-aware daily relay
  errors, raw upload with multipart fallback on HTTP 404, 30-minute timeouts,
  temp zip cleanup in `finally`; version `0.5.3` (versionCode 26).
- `kit/docs/daily-batch.md` — probe usage + manual troubleshooting.
- Tests: `kit/tests/test_daily_relay_probe.py` + `test_daily_batch.py` (9
  passed), `py_compile` clean, CLI dry-run verified against a real daily photo.

Not done on the work PC: Tailscale is not reachable from here; capture APK was
not compiled (no JDK/Android SDK here). Work/runtime copies were not redeployed.

## Do this on the home PC (has Tailscale + Android SDK)

1. Pull:
   ```powershell
   git pull --ff-only origin main
   ```
2. Restart the home stage service so `/daily-batch/raw` and the new logs are
   live (same token/port):
   ```powershell
   # stop old stage_service, then from repo root:
   .venv\Scripts\python.exe kit\tools\stage_service.py --host 0.0.0.0 --port 8789 --token <STAGE_TOKEN>
   ```
   Confirm `GET http://100.67.69.72:8789/health` shows `dailyIncoming`.
3. Live probe (single photo — fast, no multi-GB zip):
   ```powershell
   .venv\Scripts\python.exe kit\tools\daily_relay_probe.py `
     --base http://100.67.69.72:8789 --check

   .venv\Scripts\python.exe kit\tools\daily_relay_probe.py `
     --photo "$env:LOCALAPPDATA\PhotoPipeline\daily\2026-12-16\2026-12-16_0001.jpg" `
     --part NMB16350 --title "Set of 3 Nikko Blue Peony Dinner Plates" `
     --spec "Brand=Nikko" --base http://100.67.69.72:8789 `
     --token <STAGE_TOKEN>
   ```
   Expected: `/health` + `/daily-batches` pass, upload returns `{"ok":true,...}`,
   and a `daily-probe-2026-12-16.zip` appears in `daily-incoming/`.
   Also run once with `--endpoint /daily-batch/raw` to test the new streaming
   path (and re-run the default multipart path to confirm legacy works).
   Optional: `training_pipeline.py run` and confirm the probe's item manifest
   lands in `training/daily/2026-12-16/item-manifests/daily-probe-2026-12-16.json`
   (delete the probe zip from `daily-incoming/` afterward if you don't want it
   in training).
4. Rebuild the capture APK (source is already bumped to `0.5.3` /
   versionCode 26):
   ```powershell
   cd kit\capture-app
   .\gradlew.bat assembleDebug
   ```
   Copy `app\build\outputs\apk\debug\app-debug.apk` to
   `kit\server\static\capture-app.apk` (home stage serves it at
   `http://100.67.69.72:8789/capture-app.apk`).
5. On the phone: update the app, then Settings → **Test home server**
   (should report stage version + incoming zip count). Then run **Send today's
   batch to home**; on failure use **Share log** — it now reports the failing
   phase (`work server status` / `download from work server` /
   `upload to home server <url>`) and exact HTTP status/body.
6. Capture the real GetItem schema sample (locally; do not commit cookies or
   sensitive data): from the logged-in Bulk page session fetch
   `/hub/Item/GetItemSearchResult?partNumber=<parts>`,
   `/hub/Item/GetItem?itemId=<id>` / `GetItemDetails`, save one raw JSON
   payload, and inspect the actual `Specifications` (and category) key shape.
   Send the key names / a redacted sample back so the normalizer can be locked
   with a fixture (currently handles dict `{name: value}`, list of
   `{Name/Value}`, and nested `ItemSpecifics`/`Aspects` shapes defensively).

## Do this on the work PC

1. Pull and deploy updated source via the normal update flow
   (`kit\RUN-UPDATE.cmd` / `update.ps1`), then restart the work server so
   `server\daily_batch.py` writes `sha1` into new daily manifests and
   `kit\tools\e2e\training_pipeline.py` is current.
2. Confirm `http://127.0.0.1:8787/api/daily/status` works after restart.
3. Copy the new `capture-app.apk` to `server\static\capture-app.apk` as well if
   the work server serves `/capture-app.apk`.

## Also collect from last night's failure

- Home stage service trace/log (`kit\tools\stage_service.log` or
  `PIPELINE_STAGE_TRACE`) around 2026-12-16T00:40–01:00Z for `/daily-batch`
  entries/errors (and check home disk free space for a 2.8 GB zip).
- Phone **Share log** (`AppLog` daily lines).
- Work server log note: at 2026-12-16T00:40:20Z it logged
  `HEAD /api/daily/latest.zip` → 404, then `POST /api/daily/finalize` +
  `POST /api/daily/import` at 00:41Z, then `GET /api/daily/latest.zip` 200s.
  Check who issued the HEAD / whether the phone tapped while the day zip was
  not built yet.

## Success criteria

- Home probe upload succeeds (both `/daily-batch` and `/daily-batch/raw`).
- Phone "Test home server" succeeds and a full day relay completes, or its
  Share log names the exact failing phase/status.
- One real GetItem payload captured with its `Specifications` shape documented.
