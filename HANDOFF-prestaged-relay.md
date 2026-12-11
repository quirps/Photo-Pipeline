# HANDOFF — prestaged (phone → home stage → work server) not landing

Date: 2026-12-11
Owner for fixes: **home PC** (builds the capture APK + runs the home stage service)
Work PC: `%LOCALAPPDATA%\PhotoPipeline` (FastAPI on :8787, `PIPELINE_STAGE_EXTERNAL=1`)

## Symptom

The phone says a batch is "washed and staged", but the work server's staging board
shows those photos **queued** (for many minutes). Example: barcode `NSI9326`,
frames `0002`–`0005`, received 20:21 UTC.

## Smoking-gun evidence (work server `data/trace.jsonl`)

Every upload from the phone arrived **raw**, never relayed:

```
{"event":"upload","barcode":"NSI9326","frameId":"0002","prestaged":false,
 "stageStatus":"queued", "home":null, ...}
{"event":"upload","barcode":"NSI9326","frameId":"0003","prestaged":false,
 "stageStatus":"queued", "home":null, ...}
{"event":"upload","barcode":"NSI9326","frameId":"0004","prestaged":false,
 "stageStatus":"queued", "home":null, ...}
{"event":"upload","barcode":"NSI9326","frameId":"0005","prestaged":false,
 "stageStatus":"queued", "home":null, ...}
```

`prestaged:false` + `home:null` means the `/upload` request had **no** `prestaged=1`
and **no** `stageinfo`. So the two-hop (`UploadQueue.attempt` → `ServerClient.stage`
→ `ServerClient.upload(prestaged=true, original=raw, stageinfo=...)`) did **not**
happen for these frames. The work server therefore stores a normal queued frame
(no `cleanup/<stageId>/` artifacts exist for 0004/0005).

Related frames 0001–0003 are `done` only because the work PC's old "stuck relay"
fallback staged them locally (slow). That fallback is now **disabled** on the work
PC (`PIPELINE_STAGE_FALLBACK=0`), so from now on raw uploads stay queued forever.

## Expected flow (must produce `prestaged:true` + `home`)

1. `UploadQueue.attempt` (`kit/capture-app/.../UploadQueue.kt:238`) sets
   `relayed = entry.stageServer.isNotBlank()`.
2. If relayed, calls `ServerClient.stage(base=stageServer, token=stageToken, ...)`
   (`ServerClient.kt:18`) → POST `{stageServer}/stage` with header `X-Stage-Token`.
   Home `kit/tools/stage_service.py` returns JSON with base64 `image` + trace.
3. Then `ServerClient.upload(..., prestaged=relayed, original=raw, stageinfo=...)`
   (`ServerClient.kt:172`) → work `/upload`.
4. Work `app.py::upload` sees `prestaged` and calls `_write_prestaged`
   (`app.py:445`), marking the frame `done` and writing artifacts.

Any break in steps 1–3 silently degrades to a **raw** upload (queued).

## Where it breaks (ranked — check in this order)

1. **Installed APK is older than the two-hop code.** If the phone's capture app
   predates the "Stage server / Stage token" setting, it never calls
   `ServerClient.stage`. Confirm: Settings screen shows "Installed v…" (source is
   `versionCode 14`, `versionName 0.4.1`). If older → the app **cannot** relay.
   This is coupled to the broken update link: the APK was being wiped by
   `update.ps1` on the work PC (now fixed to preserve
   `server/static/capture-app.apk`). Restore the built APK so the phone can update.
2. **`stage_server` pref is blank (token set, URL not).** `relayed` is only true if
   `entry.stageServer.isNotBlank()`. Confirm on the phone: Settings →
   "Share log"/Status dump prints `stage_server …` and `stage_token set|blank`
   (`SettingsActivity.kt`). A set token with a blank server URL → raw upload.
3. **`ServerClient.stage` throws and is swallowed.** Any exception (401 bad token,
   home service down/unreachable over Tailscale, 5xx, "stage returned no image",
   or the **60 s `readTimeout`** on a big rembg run) hits
   `UploadQueue.kt:269 catch { relayed = false; payload = raw }` → raw upload with
   no log of *why*. The 60 s timeout (`ServerClient.kt:64`) is a prime suspect on
   heavy images.
4. **Prestaged upload itself rejected.** If `ServerClient.upload(prestaged=true)`
   returns a non-401/403 HTTP error, `UploadQueue.kt:299` silently retries as a
   **raw** upload (same `uploadId`) → queued frame. The work `/upload` returns 422
   if `_write_prestaged` cannot decode the cleaned file, or if the payload is bad.
   Note: the cleaned PNG is currently sent as `filename="capture.jpg"` +
   `Content-Type: image/jpeg` (`ServerClient.kt:224`); harmless for cv2 today, but
   fix it to `.png`/`image/png` to avoid strict-parser rejection.

## Concrete fixes for the home PC

- **Log, don't swallow.** In `UploadQueue.attempt`, keep the stage failure reason
  (HTTP code + body) and surface it (`AppLog` + operator message). Add a distinct
  log line when the raw fallback happens.
- **Send correct content type** for the prestaged file: `filename="cleaned.png"`,
  `Content-Type: image/png`.
- **Make the stage read timeout generous/configurable** (e.g. 180 s) or retry the
  stage before degrading to raw.
- **Distinguish the two uploads** in logs: prestaged vs raw, with the server
  response (`prestaged`, `stageStatus`). The work server already records this in
  `trace.jsonl`.
- **Verify installed APK version** and that Settings has `stage_server` +
  `stage_token`. If the APK is old, serve the freshly built APK at
  `/capture-app.apk` (copy `app/build/outputs/apk/debug/app-debug.apk` to
  `server/static/capture-app.apk` on the work PC — `update.ps1` now preserves it).

## How to verify a fix

1. On the phone, shoot one photo (Stage server + token set).
2. Work server `data/trace.jsonl` must show:
   `"prestaged": true, "home": {…}, "stageStatus": "done"`.
3. `cleanup/<stageId>/` on the work server must contain `cleaned.png`,
   `cleaned-preview.jpg`, `original-preview.jpg`, `result.json`.
4. `/api/stage/parts` should show the frame `stageStatus:"done"` (not queued).

## Current work-PC state (do not regress)

- `PIPELINE_STAGE_EXTERNAL=1` and `PIPELINE_STAGE_FALLBACK=0`: the work PC only
  queues; it must never run rembg. Queued frames wait for the phone/home relay.
- `update.ps1` preserves `server/static/capture-app.apk` and `server/diag`.

## File references

- `kit/capture-app/app/src/main/java/com/photopipeline/capture/UploadQueue.kt:238` (`attempt`)
- `kit/capture-app/app/src/main/java/com/photopipeline/capture/ServerClient.kt:18` (`stage`), `:172` (`upload`)
- `kit/capture-app/app/src/main/java/com/photopipeline/capture/SettingsActivity.kt` (stage_server/token UI + status dump)
- `kit/tools/stage_service.py` (`/stage` response `image` + trace)
- `kit/server/app.py:445` (`_write_prestaged`), `:796` (`/upload`)
