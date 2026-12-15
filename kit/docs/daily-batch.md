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
%LOCALAPPDATA%\PhotoPipeline\daily\<YYYY-MM-DD>\manifest.csv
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

The download/upload are streamed (not held in memory) with 10-minute timeouts
to handle a full day of camera JPEGs.
