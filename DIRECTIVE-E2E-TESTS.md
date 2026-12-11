# DIRECTIVE — mandatory full end-to-end tests

Status: **required**. Unit/pytest tests are not sufficient. Recent regressions all
passed the unit suite yet broke real use:

- strict session scoping hid freshly snapped photos from the board,
- the phone → home stage → main-server `prestaged` relay never ran (frames queued),
- the work PC silently ran the CPU-heavy rembg wash as a "stuck relay" fallback,
- the in-app update link 404'd (APK not served / wiped by updates),
- collapsing item cards by default hid photo thumbnails.

So every change to upload/stage/app/extension must be proven by a **real** full
end-to-end run that spawns the actual components.

## One command, real components

Add a single entrypoint (e.g. `powershell -File kit\tools\run-tests.ps1 -Full` or
`python kit\tools\e2e\run_full.py`) that returns non-zero on any failure and
produces a machine-readable report + artifacts. It must:

1. **Boot real servers in isolated temp roots**
   - Work/main FastAPI on a free port with `PIPELINE_STAGE_EXTERNAL=1`,
     `PIPELINE_STAGE_FALLBACK=0`, throwaway `PIPELINE_STORAGE/DATA_ROOT/CLEANUP_ROOT`.
   - Home stage service (`kit/tools/stage_service.py`) on a free port with a
     `--token`, both a **fake backend** and the **real rembg** (u2net) path.
   - Optional `bgremover` app.
2. **Android emulator (the phone app)**
   - Boot an AVD headless (`-no-window -no-audio -gpu swiftshader_indirect`),
     `adb install` the freshly built `capture-app.apk`, and drive the UI with
     UIAutomator/Appium/adb input (or an instrumented test) for real captures.
   - Exercise MainActivity (shutter, burst, zoom/EV/locks, transparent/stage
     mode), StatusActivity (cards, expand, elapsed, delete/retake), Settings
     (server/stage/token/update URL) and the self-updater.
3. **Headless browser (the staging server + extension)**
   - Playwright/Chromium (also a mobile viewport) drives `/stage`, `/review`,
     `/review-classic`, `/verify`, `/capture`, `/mock.html`.
   - Load the unpacked MV3 extension into a persistent Chromium context and drive
     a **mocked company Bulk-Imaging page**: scan, session snapshot, inject
     approved images, relay/publish, notification feedback.
4. **Real data, real files.** No mocking of `/upload`, `/stage`, `/api/items`,
   `/api/stage/*`, the store, or artifact writing. Only external services
   (company site DOM, vision model) may be mocked.

## Mandatory variants (each an automated case)

Capture / relay
- capture → home stage → `prestaged` upload: assert `trace.prestaged==true`,
  `home` present, `stageStatus=="done"`, and `cleanup/<id>/cleaned.png` +
  previews + `result.json` exist.
- stage service down / timeout / wrong token → app must not silently lose the
  photo; it must be visible/tracked on the main server and in the training set.
- raw fallback upload (no `prestaged`) → queued frame visible on the board and
  captured (original) in the training snapshot.
- idempotent retry with the same `upload_id` (no duplicate frame).

Staging modes / edits
- `wash`, `clean`, `heal`, `light`, `legacy`; `glass`; `transparent`.
- brush hints: remove stroke, keep stroke, object-aware grow, hint-only on a
  non-paper/close-up backdrop; over-product fill.
- retake chain: builds on the current cleaned result; `fromOriginal` resets;
  `editCount`/`stageInput` tracked; no stacking on an active stage dir.

Upload guards
- blank/lens-cap rejected (422, not ingested); RAW rejected; corrupt image
  rejected; oversized handled; blank guard can be disabled by env.

Board / session scoping
- no session today → today's snaps visible, previous-day parts hidden, newest
  first by snap time; an old bound session is ignored.
- a new session starts blank; a shift crossing midnight keeps working.
- per-photo status + relative "time ago" tick; delete queued stops it, delete
  disabled while running; error banner for failed frames; accordion open by
  default and collapsible.

Update
- `GET/HEAD /capture-app.apk` → 200, valid APK, correct package/version.
- in-app update installs it; wrong-package APK rejected; update URL field honored.
- `update.ps1` preserves/ships the APK across updates.

Extension
- session snapshot is today-only and never adopts a previous day; append-only
  repair never clears; pending vs on-page behavior; relay/push decisions;
  feedback/notification logging.

Training capture
- every upload's original is captured in `training/all-photos` (hardlink or
  copy) and every staged `cleaned.png` when present; `manifest.csv` correct;
  fully independent of the phone/relay.

Concurrency / safety
- two parts uploading at once; unique stage ids (I1); store integrity; no
  cross-part contamination (I5).
- `/upload` token enforced when `PIPELINE_TOKEN` set; stage token enforced;
  401/403 paths; never log secrets.

## Outputs and gating

- Non-zero exit on any failed case; write JSON + JUnit results.
- On failure keep: Playwright trace/video/screenshots, emulator screenshot +
  logcat, server logs, `items.json`, `trace.jsonl`, and the cleanup dirs.
- Run in CI/nightly and **before any release**. A change touching
  upload/stage/board/app/extension is **incomplete** until this passes for every
  variant above.

## Implementation notes

- Prefer `packages/fixtures`/synthetic images with known defects so assertions are
  deterministic; keep customer photos out of the repo (it is public).
- Reuse `kit/tests` isolated-roots pattern and `kit/tools/e2e/run_suite.py`; add
  the emulator + headless-browser drivers alongside it.
- The emulator + APK build run on the home PC (this PC has no Android SDK); the
  headless-browser + server E2E runs anywhere.

## Implementation status (home PC, 2026-12-11)

Single entrypoint: `python kit\tools\e2e\run_full.py` (also `kit\tools\run-tests.ps1 -Full`).
It spawns the real main FastAPI server + real `stage_service.py` (rembg) + a fake stage
backend in isolated temp roots, drives the phone two-hop relay over real HTTP, and
covers: relay done + artifacts + trace + training snapshot; real rembg modes
(wash/clean/heal/light/glass/transparent); stage-down raw fallback; guards
(corrupt/RAW/blank + disable env); idempotent retry; tokens (upload + stage 401);
update APK GET/HEAD + aapt version; board scoping; concurrency; headless page 200s;
and the **Android emulator** (AVD boots, installs the built `capture-app.apk`,
launches, screenshots).

Latest run: **18 pass / 0 fail / 2 skip**. Writes
`reports/full-latest/{results.json,junit.xml,emulator.png}` plus `main.log`,
`alt.log`, `stage-service.log`, `work/data/items.json`, `work/data/trace.jsonl`
and `work/cleanup/`.

Host-limited skips on this box (install/enable to close):
- Headless Chrome `--dump-dom` hangs on this host (never exits) → skipped.
- Playwright is not installed → the browser page-drive case is skipped;
  enable with `pip install playwright` then `playwright install chromium`.

Still outstanding for full directive coverage: drive `/stage`, `/review`, `/verify`
with Playwright and load the unpacked MV3 extension into a persistent Chromium
context against a mocked company Bulk-Imaging page (scan, session snapshot, inject,
relay/publish, notification feedback).
