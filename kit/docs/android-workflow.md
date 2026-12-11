# Android capture app: author here, build on the home PC

This PC is **not** the Android build machine. There is no Android SDK / JDK
toolchain here, so the capture app (`kit/capture-app`) cannot be compiled or
installed locally.

## Rule

When working on the Android app on this PC, **do not try to build it here**.
Make the source change, commit it, and push it to `origin/main`. The change is
the "note" to the home PC, which has the SDK and the phone.

```
git add kit/capture-app && git commit -m "capture-app: ..." && git push origin main
```

On the home PC:

```
cd <repo>\kit\capture-app
.\gradlew.bat assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

The installed app is release-signed separately; debug builds are for testing
the change, not for distribution.

## What can be verified on this PC

- Server-side behaviour the app depends on: `/upload` `quality`, `/api/checkpoints`,
  retake endpoint, transparent flag, publish plan.
- The development Status page at `http://127.0.0.1:8787/status`.
- Anything in `kit/server` via the end-to-end suite (`kit/docs/testing.md`).

## What must be verified on the home PC / phone

- Kotlin compilation and Android runtime behaviour.
- Any camera / USB / PTP behaviour.
- The instant blur alert (added 2026-12-10): after a shot lands the app computes
  a local Laplacian sharpness score (`BlurEstimator`) and, below 60.0, shows an
  `AlertDialog` with the captured image and **Accept** / **Retake**.
  - Accept queues the upload as normal.
  - Retake discards the shot (it is never uploaded/staged).
  - Raise/lower `BlurEstimator.ALERT_THRESHOLD` after real shots; the on-device
    number is not the same scale as the server's full-resolution OpenCV pass.
  - Shared pref `blur_alert` (default true) disables it without a rebuild.

## Never

- Do not edit the installed runtime copies (`%LOCALAPPDATA%\PhotoPipeline\...`);
  they are overwritten by `kit\deploy\update.ps1`.
- Do not hex-edit a signed APK. Rebuild from source.
