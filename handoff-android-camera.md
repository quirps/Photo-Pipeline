# Handoff — Android capture app for PhotoPipeline (S21)

**Created:** 2026-12-04
**Status:** DESIGNED, NOT BUILT. This machine has no JDK / Android SDK / Android Studio / Node.
Build it on the home machine. Nothing here has been compiled or tested on-device.

Read this with `AGENTS.md`, `handoff-wash-stage.md`, and `glass-notes.md`.

---

## 0. Two separate problems — do not conflate them

1. **Capture quality / control** → this Android app. Zoom, focus, exposure, framing,
   full-res stills, reliable uploads. Improves the *input*.
2. **Debris removal + white/transparent contrast** → server-side Python, NOT the app.
   The other session has already:
   - Implemented `wash_stage()` and made it the default (`batch.py` → `STAGE_MODE=wash`,
     `stage.py` `wash_stage`). It rebuilds clean paper *around* the product (u2net mask),
     washing background specks/hairs/creases/tape/props/shadows while keeping the real
     paper tone. Glass uses a generous 2.5% margin so stems survive.
   - Left `cleanup.py` `detect_defects()` + `inpaint_defects()` (OpenCV TELEA/NS) in the
     old `cleanup_image` path only. `wash` reports `defect_mask_coverage: 0.0`, i.e. it
     does NOT remove debris on/over the product or inside the glass protection zone.
   - White/transparent contrast is still unsolved (wash keeps the grey paper).
   - Progress report: `server/static/reports/samples-latest/` (regenerated today).

The app's job is to make each capture sharper, well-filled, well-exposed, and reliably
delivered. The app does NOT touch background/defect processing.

---

## 1. DELIVERABLE A (do first): S21 camera-capability probe APK

Goal: confirm what the S21's rear cameras actually expose **before** building UI, so we
don't design around APIs the phone doesn't support (especially manual focus).

### What it does
- Enumerates `CameraManager.cameraIdList` and dumps `getCameraCharacteristics()` for each.
- For every camera: facing, hardware level, sensor/pixel-array size, physical camera IDs
  (logical multi-camera), max JPEG size, fps ranges.
- **Zoom:** `CONTROL_ZOOM_RATIO_RANGE` (API 30+) and legacy
  `SCALER_AVAILABLE_MAX_DIGITAL_ZOOM`.
- **Focus:** `LENS_INFO_MINIMUM_FOCUS_DISTANCE` (diopters; `0` = fixed focus) and
  `CONTROL_AF_AVAILABLE_MODES`. **Manual focus is supported iff** `minimumFocusDistance > 0`
  **and** `CONTROL_AF_MODE_OFF` is in the AF modes.
- **Exposure:** `CONTROL_AE_COMPENSATION_RANGE` + `CONTROL_AE_COMPENSATION_STEP` +
  `CONTROL_AE_AVAILABLE_MODES`.
- **White balance:** `CONTROL_AWB_AVAILABLE_MODES`.
- **Flash/torch:** `FLASH_INFO_AVAILABLE`.
- Optional live check: open a session and `applyConstraints`-equivalent a capture request
  with `CONTROL_AF_MODE_OFF` + a `LENS_FOCUS_DISTANCE` value; confirm the request is
  accepted (catches devices that report the key but ignore it).

### Output
- On-screen text + `Logcat`.
- A "Send to PC" button that POSTs the JSON to the **existing** `/diag` endpoint
  (`kit/server/app.py` `@app.post("/diag")`), exactly like the relay app's
  "Send USB diagnostics to PC". Body = JSON, header `X-Diag-Name: s21-camera-capabilities.json`.
  Result lands in `%LOCALAPPDATA%\PhotoPipeline\server\diag\<UTC>_s21-camera-capabilities.json`.
- Also a Share intent fallback (`ACTION_SEND`) in case the PC isn't reachable.

### Probe JSON shape
```json
{
  "device": {"manufacturer": "...", "model": "...", "androidSdk": 34, "build": "..."},
  "cameras": [
    {
      "id": "0",
      "facing": "BACK",
      "hardwareLevel": "LIMITED|FULL|LEVEL_3|EXTERNAL",
      "physicalIds": ["2","3","4"],
      "sensorPixels": "4080x3060",
      "activeArray": "4000x3000",
      "maxJpeg": "4000x3000",
      "zoom": {"controlZoomRatioRange": [1.0, 10.0], "maxDigitalZoomLegacy": 10.0},
      "focus": {"minFocusDistanceDiopters": 1.0, "availableAfModes": ["AUTO","CONTINUOUS_VIDEO","CONTINUOUS_PICTURE","OFF"], "manualSupported": true},
      "ae": {"compRange": [-2, 2], "compStep": 0.166, "availableAeModes": ["ON","ON_AUTO_FLASH","OFF"]},
      "awb": {"availableModes": ["AUTO","INCANDESCENT","DAYLIGHT","CLOUDY_DAYLIGHT"]},
      "flash": true,
      "fpsRanges": [[15,30],[30,30],[60,60]]
    }
  ]
}
```

### Build (home machine)
- New Android Studio project, **Kotlin**, `minSdk 26`, `compileSdk/targetSdk 35` (match
  relay). No third-party libraries: pure `android.hardware.camera2`.
- `AndroidManifest.xml`: `<uses-permission android:name="android.permission.CAMERA"/>`,
  `INTERNET`, `android:usesCleartextTraffic="true"` (LAN HTTP to `/diag`).
- `uses-feature android.hardware.camera` not required (probe should run even if camera perm
  denied, then prompt).
- Sideload via `adb install -r app-debug.apk` or file transfer; debug-signed is fine.

### Acceptance
We can state for the S21 main rear camera:
- zoom ratio range + whether zoom is optical-switching or digital,
- `manualSupported` true/false and the diopter range,
- AE compensations range/step,
- torch availability.
Send the `/diag` JSON back before building the full app.

---

## 2. DELIVERABLE B: full capture app (Kotlin)

A native replacement for `kit/server/static/capture.html` that keeps the same server.

### Stack recommendation
- **CameraX** for lifecycle, `PreviewView`, `ImageCapture`, zoom, tap-to-focus, exposure
  compensation, torch (fast to get right). Use `CameraControl.setZoomRatio`,
  `startFocusAndMetering(FocusMeteringAction)`, `setExposureCompensationIndex`,
  `enableTorch`.
- **Manual focus distance is the one missing CameraX API.** Implement it with
  `Camera2Interop` on a repeating capture request: `CONTROL_AF_MODE = OFF` +
  `LENS_FOCUS_DISTANCE` (diopters, `0..minimumFocusDistance`). If the probe shows
  `manualSupported` and the interop is flaky, fall back to **pure Camera2** for the whole
  camera path (still a small app; the probe de-risks it).
- Networking: OkHttp (or `HttpURLConnection`) + Kotlin coroutines.
- Persistence for the upload queue: Room + WorkManager (survive app kill / Wi‑Fi drops).
- Barcode scanning (optional feature): ML Kit `barcode-scanning`.

### Core screens / UI
- Full-screen live preview + **1:1 square guide** (same as capture.html).
- HUD: active target barcode, "changed Xs ago", `count/max`, ready/full, Sent/Queued/Failed.
- Right-edge control rail (big touch targets):
  - Zoom: `-` / level / `+` slider (real `setZoomRatio`, not CSS crop).
  - Focus: Auto / Lock / Manual slider (diopters). Focus-peaking overlay + magnifier loupe.
  - Exposure: AE on/off, AE-Lock, exposure-comp slider.
  - White balance: Auto / Lock (optional grey-card calibrate).
  - Torch toggle.
- Big shutter: tap = one shot; press-hold = burst (copy `capture.html` behavior).
- Settings: server base URL, optional `X-Pipeline-Token`, target mode.

### Capture path
- Use **full sensor JPEG** via `ImageCapture` (much better than capture.html, which crops
  the video stream and downsamples to `800–1600 px`, `capture.html:457`). Then crop to the
  1:1 guide in-app (reference math: `capture.html:418-469`), or upload full and let the
  server handle it.
- Apply correct rotation (`JPEG_ORIENTATION` / EXIF) so the server isn't sideways.
- JPEG quality ~0.95 (matches capture.html).

### Target polling
- Poll `GET /api/selection` → `{active, activeAt, version}` and `GET /api/items` →
  `{active, activeAt, items:[{barcode, photoTarget:{distinct,superseded,min,max,ready}, frames:[...]}]}`
  (same logic as `capture.html` `refreshTarget`). Poll ~1–1.2 s, pause when backgrounded.
- Optional: `GET /api/events` (SSE) instead of polling.

### Upload
- `POST /upload` multipart: field `file` (JPEG), `barcode`, `fast=1`.
  Optional header `X-Pipeline-Token` when `PIPELINE_TOKEN` is set.
- Response JSON includes `frameId`, `stageId`, `stageStatus`, `timings{ingestMs,saveMs,totalMs}`
  (see `app.py:311-462`). Show `Last Xms (srv Yms)` like capture.html.
- Queue: persist pending uploads, retry with backoff, max ~2 concurrent (capture.html uses
  `MAX_CONCURRENT = 2`). Never silently drop a frame.
- Server discovery: `GET /api/info` → `{lan_ip, port, upload, active_barcode, ...}`; default
  to that, but allow manual entry.

### Known endpoints / contracts (copy exactly)
- `GET /health`, `GET /api/info`
- `GET /api/selection` → `{active, activeAt, version}`
- `GET /api/items` (adds `photoTarget` per item), `GET /api/items/{barcode}`
- `POST /api/items/active` `{barcode}`, `POST /api/items/active/clear`
- `POST /upload` multipart `file`, `barcode`, `fast`; headers `X-Pipeline-Token`, `X-Pipeline-Barcode`, `X-Pipeline-Fast`
- `POST /diag` body + header `X-Diag-Name` → writes `server/diag/<UTC>_<name>`
- Server URLs in use: LAN `http://192.168.1.145:8787`; HTTPS capture proxy
  `https://192.168.1.145:8788/`; relay's Tailscale default `http://100.67.69.72:8787`.

### Constraints
- Server rejects **RAW**; only JPEG/PNG/WebP (`AGENTS.md` gotchas). Do not add DNG.
- Pipeline wants the item to **fill the frame**, even lighting, no shadow across the label
  (`glass-notes.md:50-52`). The guide + framing aids should encourage this.
- Android 13+ needs runtime `CAMERA` permission; external HTTP needs cleartext allowed
  (`usesCleartextTraffic="true"` or a network-security-config limited to the LAN IPs).
- Keep screen on during capture; optionally boost viewfinder screen brightness.

---

## 3. Feature ideas for mass imaging random eBay products (curated)

### Must-have (MVP = A + these)
- Probe-confirmed real zoom, tap-to-focus + **focus lock**, AE + **AE-lock** + exposure
  compensation, torch.
- **Full-resolution** stills + 1:1 guide crop.
- Target barcode polling from the PC + counts/ready.
- **Persistent upload queue** with retry (survives reload/kill/Wi‑Fi blip).
- Configurable server URL + token; `/api/info` discovery.

### High value (do soon after)
- **White-balance lock** / grey-card calibrate — biggest consistency win across random
  items (white, grey, colored, glass); AE alone drifts color.
- **Focus peaking + magnifier loupe** — nail focus on tiny labels/serials/marks.
- **Capture presets**: Standard / Macro (close) / Glass / White-item — save zoom, focus
  distance, exposure, WB.
- **Burst + best-shot** selection (pick sharpest frame by sharpness score).
- **Large one-hand controls**, haptics, keep-screen-on, viewfinder brightness boost.
- Live readouts: focus distance, EV comp, zoom, WB mode.

### Nice-to-have (workflow multipliers)
- **Phone barcode scan to target a part** (ML Kit) so the PC isn't required to select.
- **Guided multi-angle sequence** (front / back / label / defect) with per-frame angle tags
  added to upload metadata — better eBay listings and ties into the condition panel.
- **Defect close-up mode** (macro) for condition photos, tied to the "photo needs from
  condition" panel from the 2026-12-03 handoff.
- **Auto-advance** to the next part when `photoTarget.ready` (via `/api/items/active`).
- **Viewfinder brightness auto** (screen brightness tied to ambient light sensor; Android
  apps can set their own window brightness, not the system auto-brightness toggle).
- AE bracketing for tricky white/glass; pick best in staging.
- Server setup by QR code (encode base URL) to avoid typing IPs.
- Multi-phone sessions (each phone targets a different part).

Out of scope for the app: background/defect removal, brightness normalization of the
saved file. Those stay server-side (`stage.py`, `cleanup.py`).

---

## 4. Build / run on the home machine (checklist)

1. Install **Android Studio** (bundles JDK 17+, Android SDK, Gradle). Accept SDK licenses.
2. New Kotlin project; `minSdk 26`, `targetSdk 35`, `compileSdk 35` (match relay).
3. Manifest: `CAMERA`, `INTERNET`, `usesCleartextTraffic="true"`; add
   `android.permission.POST_NOTIFICATIONS` only if you add WorkManager notifications.
4. Probe first (Deliverable A). Run on the S21, "Send to PC" → verify JSON in
   `%LOCALAPPDATA%\PhotoPipeline\server\diag\`.
5. Only then build Deliverable B using the confirmed capabilities.
6. Sideload for testing (`adb install -r app-debug.apk` or file transfer); debug signing.
7. Keep the APK and any future source in the kit so it isn't lost like the relay source
   (`AGENTS.md:12`). Suggested home: `kit/android/` (does not exist yet).

### Send back from home machine
- The probe `/diag` JSON (or a logcat dump) so we can finalize focus/zoom/AE design.
- Build errors / SDK version issues, if any.

---

## 5. Risks / open questions

- **Manual focus may be reported but ignored** by Samsung; the live-check in the probe
  catches that. If live check fails, use tap-to-focus + lock (still a big win) and skip the
  slider.
- **CameraX + Camera2Interop manual-focus repeating request** is the fiddliest part; pure
  Camera2 is the fallback if it misbehaves.
- **Cleartext HTTP + self-signed HTTPS**: native app can just use `http://<lan>:8787`
  (cleartext) and avoid the 8788 self-signed cert entirely.
- **Relay source is lost** (`AGENTS.md:12`); this is a brand-new project, not an edit of the
  relay APK.
- Keep the capture/staging separation: improving the app does not fix debris/contrast.

---

## 6. Reference files
- `kit/server/static/capture.html` — current PWA to replace (crop math, target poll,
  queue, burst).
- `kit/server/app.py` — `/upload`, `/api/selection`, `/api/items`, `/api/info`, `/diag`.
- `kit/server/batch.py` — `STAGE_MODE` default `wash`, per-item `stage_mode`.
- `kit/server/stage.py` — `wash_stage`, `glass_stage`, `clean_stage`, `lightness_stage`.
- `kit/server/cleanup.py` — `detect_defects`, `inpaint_defects` (for the server-side gap).
- `glass-notes.md`, `handoff-wash-stage.md`, `HANDOFF-2026-12-03.md`, `AGENTS.md`.
