# Pipeline Capture (Kotlin)

Native Android capture app for the S21. This is the Kotlin replacement for
`server/static/capture.html` described in `handoff-android-camera.md`.

**State: MVP capture app.** It previews the main rear camera, polls the PC for
the active barcode, captures full-resolution JPEGs, crops them to the on-screen
1:1 guide, and uploads through a persistent retry queue. The camera probe from
the first build is still available under Settings.

## Camera controls

- Tap the preview to focus on that point.
- Right rail: zoom, focus mode (Auto / Lock / Manual), manual focus distance in
  diopters, exposure compensation, AE lock, WB lock, torch.
- **Preset menu** (top panel, `Preset: ...`): pins the phone's auto behavior.
  - `Auto` - 0 EV, no locks, torch off.
  - `Glass` - +0.3 EV, AE/WB locked, torch on; also flags the active part as
    glass on the server so staging uses the generous glass margin. Turn the
    torch off if it reflects in the glass.
  - `Bright paper` - +0.6 EV, AE/WB locked, torch on; for a grey/underexposed
    backdrop on opaque products.
  - `Shiny` - -0.3 EV, AE/WB locked, torch off; avoids blowing highlights on
    metal/gloss.
  Any manual change to EV/AE/WB/torch flips the label to `Custom`.
- Shutter: tap for one shot, press and hold for a burst (up to 9 frames).
- The 1:1 guide is the same framing the saved crop uses.

The probe confirmed on this S21 (`SM-G991U1`, Android 15):

- Main rear camera id `0`: LEVEL_3, 4032x3024 JPEG, 1-8x zoom.
- Manual focus is real: AF mode OFF + focus distance accepted and reported back.
  Closest focus is about 7 cm.
- Second rear camera id `2`: ultrawide, fixed focus.
- No addressable telephoto camera: zoom above 1x is digital/hybrid.

## HUD and upload

- Top panel: active barcode, `distinct/max` photos, ready/need more, server
  state, and sent/queued/failed counts.
- Captures are stored under the app's files directory and uploaded to
  `POST /upload` with `fast=1`. Up to two uploads run at once; failures retry
  with backoff (2 s to 30 s). The queue survives app restarts.
- `PIPELINE_TOKEN` is sent as `X-Pipeline-Token` when configured.
- Server discovery is manual: set the PC base URL in Settings. The default is
  the relay's Tailscale address.

## Capture telemetry

Every upload now carries a `context` JSON field:

- device and camera profile (model, camera id, sensor orientation, preview/JPEG sizes, zoom/focus limits)
- requested settings at shutter time (zoom, focus, EV, AE/WB locks, torch)
- framing (view size, guide rectangle)
- the still `CaptureResult` raw signals (exposure time, ISO, focus distance, AF/AE/AWB state, color gains/transform, crop region, flicker, JPEG orientation)

The server stores it on the frame and folds it into `data/learning/`. `/upload` also returns a quick
`quality` block (Laplacian sharpness, keep/retake) so the phone can show “Sharp”/“Soft” immediately.
The upload queue persists the context with the JPEG, so retries keep the original capture state.

## Screens

| Screen | Purpose |
|---|---|
| `MainActivity` | Preview, guide, HUD, controls, shutter, capture |
| `SettingsActivity` | Server URL, token, barcode override, test server, probe |
| `ProbeActivity` | Original camera-capability probe and `/diag` upload |

## Build

Requires JDK 17 and Android SDK 35. Android Studio can open
`kit/capture-app/` directly, or:

```powershell
cd kit\capture-app
.\gradlew.bat assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

Set `ANDROID_HOME` or create `local.properties` with `sdk.dir=...` if Gradle
cannot find the SDK. The debug APK is signed with the standard debug key.

## Run

1. Start the pipeline server on the PC and note its LAN or Tailscale base URL.
2. In the app, open **Settings**, set the server URL (and token if used), save.
3. Select a part on the PC Bulk Imaging page, or set a barcode override.
4. Frame the product inside the 1:1 guide and shoot.
5. Watch the counts in the HUD; queued frames retry automatically.

## Notes / next steps

- The app performs no background removal or staging; that stays in
  `server/stage.py`.
- The preview/capture path is raw camera2. If a future device reports manual
  focus but ignores it, fall back to tap-to-focus or CameraX.
- The upload worker is in-process for now. A foreground service would let
  uploads continue after the app is swiped away.
- Auto-advance to the next part when `photoTarget.ready` is not implemented.
