# Daily USB batch -> phone relay -> home

Workflow for camera-card images that arrive on a USB card reader at the work PC.

## Work PC (automatic)

The main server starts a daily watcher (`kit/server/daily_batch.py`) on startup.
While the server is up (09:00-17:00 by `server-hours.ps1`) it scans removable
drives plus `%USERPROFILE%\Documents\Temp` (`PIPELINE_DAILY_EXTRA_SOURCES`)
every 15 seconds, copies every new image into one folder per day with a fresh
sequential name, and writes `manifest.csv`. Duplicate files (same SHA-256 across
cards/folders) are skipped, so only unique photos are numbered:

```
%LOCALAPPDATA%\PhotoPipeline\daily\<YYYY-MM-DD>\<YYYY-MM-DD>_0001.jpg
%LOCALAPPDATA%\PhotoPipeline\daily\<YYYY-MM-DD>\manifest.csv   (sha256 + sha1 per image)
%LOCALAPPDATA%\PhotoPipeline\daily\<YYYY-MM-DD>.zip
%LOCALAPPDATA%\PhotoPipeline\daily\imported.json   (dedupe across days/drives)
```

Already-imported files are skipped by drive volume + relative path + size +
mtime, so replugging the card does not duplicate photos. Existing camera files
are copied, never moved.

At 17:00 `server-hours.ps1 -Action stop` asks the server to finalize the day's
zip before stopping. The zip is also rebuilt on demand whenever it is stale.

HTTP endpoints on the work server:

- `GET /api/daily/status` (date, image count, zip path/size, latest date)
- `POST /api/daily/import` (scan removable drives now)
- `POST /api/daily/finalize` (`{}` or `{"date":"YYYY-MM-DD"}`)
- `GET /api/daily/latest.zip` (downloads today's / latest batch)

Manual CLI:

```powershell
$env:PIPELINE_DAILY_ROOT="$env:LOCALAPPDATA\PhotoPipeline\daily"
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  "$env:LOCALAPPDATA\PhotoPipeline\server\daily_batch.py" status
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  "$env:LOCALAPPDATA\PhotoPipeline\server\daily_batch.py" import
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  "$env:LOCALAPPDATA\PhotoPipeline\server\daily_batch.py" zip
```

## Home PC (receives the zip)

`kit/tools/stage_service.py` (the always-on service on :8789) has a token-gated
upload endpoint:

- `POST /daily-batch` multipart `file=<zip>` (optional `name=`), header
  `X-Stage-Token: <stage token>` -> saves into `<repo>\daily-incoming\`
- `GET /daily-batches` lists received zips
- `GET /health` reports `dailyIncoming`

`daily-incoming/` is gitignored (`/daily-incoming/`). Home PC steps after
pulling this change:

1. Restart the home stage service with the same `--token`.
2. Build/install the capture app if the phone needs the new button:
   `cd kit\capture-app; .\gradlew.bat assembleDebug` (home PC has the SDK/keystore).
3. Copy the built APK to `kit\server\static\capture-app.apk` so `/capture-app.apk`
   (and the "Check for app update" button) serves v0.4.9.

## Phone app (capture app v0.4.9+, versionCode 22)

Settings -> **Send today's batch to home**:

1. Calls the work server (`Server URL` pref) `/api/daily/status` and downloads
   `/api/daily/latest.zip` to app storage (streamed to disk).
2. Streams that zip to the home stage server (`Stage server` pref, default
   `http://100.67.69.72:8789`) `/daily-batch` with `Stage token`.
3. Shows the result in the Settings status line and logs `daily` events to the
   app log.

The download/upload are streamed (not held in memory) with 30-minute timeouts
to handle a full day of camera JPEGs.

## Debugging the home relay (single-photo probe)

Full day zips are 2-3 GB, so a failed phone relay is slow to reproduce. Use the
single-photo probe from any machine that can reach the home Tailscale endpoint:

```powershell
# 1) Reachability only: DNS -> TCP -> GET /health -> GET /daily-batches
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  "$env:LOCALAPPDATA\PhotoPipeline\kit\tools\daily_relay_probe.py" --check

# 2) Build a one-photo daily-style zip + manifests (no upload)
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  "$env:LOCALAPPDATA\PhotoPipeline\kit\tools\daily_relay_probe.py" `
  --photo "$env:LOCALAPPDATA\PhotoPipeline\daily\2026-12-16\2026-12-16_0001.jpg" `
  --part NMB16350 --title "Set of 3 Dinner Plates" --spec "Brand=Nikko" `
  --item-json getitem.json --dry-run

# 3) Upload it to the home service (token = stage service --token)
& "$env:LOCALAPPDATA\PhotoPipeline\venv\Scripts\python.exe" `
  "$env:LOCALAPPDATA\PhotoPipeline\kit\tools\daily_relay_probe.py" `
  --photo ... --item-json getitem.json --base http://100.67.69.72:8789 `
  --token SECRET
```

The probe zip mimics the daily layout (`<date>/<date>_0001.jpg`,
`<date>/manifest.csv`, `<date>/manifest.json`, `<date>/item.json`) and includes
`sha1` + `sha256` + normalized GetItem info (title, description, condition,
category, `Specifications`, pictures) so the photo can be linked later by hash.
The home stage service saves it under `daily-incoming/`.

`training_pipeline.py run` now reads both hashes into the per-batch
`manifest.csv` and preserves the zip's `manifest.json` item info under
`training/daily/<batch>/item-manifests/<zip>.json`.

### Manual home-relay troubleshooting

- Phone Settings now has **Test home server** (`/health` + `/daily-batches`,
  result shown at the top of Settings + Toast, including the incoming folder
  and latest zip name), **Send test zip to home** (uploads a tiny
  `phone-probe-<date>.zip` with sha1/sha256 manifest to `/daily-batch/raw`
  without downloading the day batch), and the daily relay opens a modal
  progress dialog (download/upload bytes, %, phase). The failure text names the
  phase (`work server status`, `download`, `upload`) and the exact HTTP
  status/body is in **Share log**.
- On a failed attempt the phone now deletes its temporary `daily-batch.zip` so
  retries do not exhaust internal storage.
- The capture app posts to `POST /daily-batch/raw` (raw zip body, no multipart
  temp copy) and falls back to `POST /daily-batch` when an older home service
  answers 404. The raw route avoids needing ~2x the zip size in temporary disk
  on the home PC (3 GB zip -> 3 GB temp + 3 GB saved previously).
- `GET /api/daily/status` exposing `files: 0` or a `404` on
  `/api/daily/latest.zip` means the work server has not built today's zip yet;
  `POST /api/daily/finalize` builds it (takes ~30-60s for a full day).
- A 401 means the phone's **Stage token** differs from the home service
  `--token`; check the saved value via **Copy log** (`stage_token set|blank`).
- If the probe works from the home PC (`http://127.0.0.1:8789`) or from another
  tailnet device but fails from the phone, the issue is the phone's Tailscale
  VPN/tailnet route, not the stage service.
