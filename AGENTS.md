# Photo Pipeline — session map (AGENTS.md)

> **Push after every commit.** Every agent working in this repo must run
> `git push origin main` immediately after committing. Do not leave commits
> unpushed, and do not start a new task on an unpushed tree.

> **Full E2E is MANDATORY — see `DIRECTIVE-E2E-TESTS.md`.** Unit/pytest is not
> enough. Spawn the real components: an **Android emulator** running the built
> capture APK, and a **headless browser** (Playwright/Chromium) driving the
> staging server + extension on a mocked company page, with real servers and
> real HTTP/files. Cover every feasible variant (relay success/failure, modes,
> glass/transparent, brush hints, retake chain, blank/RAW guards, session
> scoping/rollover, newest-first + relative time + accordion, delete, update
> APK, extension snapshot/push, training capture, concurrency, tokens). A
> change touching upload/stage/board/app/extension is incomplete until it
> passes.

> **Review processed images in the existing before/after page. Do NOT generate
> ad-hoc HTML galleries.** The repo already has a page built exactly for this:
> the **Batch Background Remover** web UI at `bgremover\web\` (served by
> `python -m bgremover serve`, default `http://127.0.0.1:8790`, supervised job
> name `bgremover`). Its viewer has `Result` / `Wipe` / `Diff` / `Masks` /
> `Outline` tabs; `Wipe` is a before/after slider over the original vs result
> (`#wipe` in `bgremover\web\index.html`), and the batch table browses every
> processed image. For pipeline/staging runs the equivalent surface is the
> review cockpit at `/review` (see `kit\server\static\review-cockpit.html`),
> with `/review-classic` as the fallback.
>
> When asked to show before/after or diffs: open that page for the user (or
> point them at it) and land them on the relevant tab. Never stand up a new
> `index.html` gallery (e.g. via `make_preview.py` or `.ai\harness\**\index.html`)
> as the primary way to show results; those are debug artifacts only.
>
> **The Wipe slider is reported non-functioning. Fixing it is in scope; work
> around it is not.** The logic lives in `bgremover\web\app.js` (`updateStage`,
> the `#wipe` input handler, and the stage pointer drag) and
> `bgremover\web\app.css` (`.stage-canvas.wiping #img-base` clip-path). Keep the
> reveal reliable by also setting `#img-base` `clip-path` inline from JS so it
> does not depend on CSS-var inheritance, and cache-bust `/assets/app.js` +
> `/assets/app.css` if a stale script is suspected.

Last mapped: 2026-12-04 (paper-wash default)
Canonical source/kit: `%LOCALAPPDATA%\PhotoPipeline\kit`
Installed copy: `%LOCALAPPDATA%\PhotoPipeline`
USB backup (no longer required): `I:\`
Git repo: `origin` = https://github.com/quirps/Photo-Pipeline.git, branch `main`.

## Git workflow

- Remote: `origin` → https://github.com/quirps/Photo-Pipeline.git (branch `main`).
- **Push after every commit** (`git push origin main`). Never leave commits unpushed; every agent must follow this.
- **Pull at the start of every prompt** (`git pull --ff-only origin main`) so work starts from the latest pushed tree.
- Only `kit/` sources and docs are tracked. `/server`, `/extension`, `/tools`, `/venv`, `data/`, `storage/`, `cleanup/`, `chrome/`, `backups/`, logs, `*.onnx` and `*.exe` are gitignored runtime/media.

## Read this first

- Edit the **source** at `%LOCALAPPDATA%\PhotoPipeline\kit`. The install root `%LOCALAPPDATA%\PhotoPipeline` is the runtime copy produced by `kit\deploy\update.ps1`; direct edits to the installed `server`/`extension`/`tools` are overwritten on the next update.
- The Android relay is only a **compiled APK** (`kit\pipeline-relay.apk`, also `kit\server\static\pipeline-relay.apk`). Its Java source (`CanonPtp.java`, `CanonCamera.java`, `UploadService.java`, `MainActivity.java`, `UsbDiagnostics.java`) is **not in the kit or on this machine**. Any fix requires finding or rebuilding that source.
- Opencode is installed locally at `%LOCALAPPDATA%\PhotoPipeline\opencode\opencode.exe` (added to user PATH). Auth lives at `%USERPROFILE%\.local\share\opencode\auth.json`; config at `%USERPROFILE%\.config\opencode\opencode.jsonc`. An older auth copy remains at `I:\opencode\auth.json` as a USB backup. Never print, copy, or commit these keys.
- `pipeline-relay.apk` is byte-identical in `kit\`, `kit\server\static\`, and `server\static\` (current 0.2.2 build SHA-256 `DC4AECDC…CBA045C`).
- `packages\PhotoPipeline-0.2.2.zip` is the downloaded kit archive; `backups\pp-backup-20261123-131059` is the pre-update source/storage backup.
- Background tuning notes are in `glass-notes.md`. Default staging is **`wash_heal`** (`batch.STAGE_MODE=wash_heal`, `stage.wash_heal_stage()`): heal/clone paper anomalies first (`heal_stage`), then wash the backdrop with the blended clean-paper field (`wash_stage`); product copied untouched. Legacy clients sending `wash`/`clean` to `stage_service.py` are remapped to `wash_heal` unless `PIPELINE_STAGE_LEGACY_MODES=1`. `wash` alone means keep the real paper background and wash blemishes/props/shadows with a robust clean-paper field (tone + smooth gradient + grain), product copied untouched. Normal margin 0.5% / feather 3 px; glass (`glass=true`) margin 2.5% / feather 6 px, stems/bases protected. Env: `PIPELINE_WASH_MARGIN_PCT`, `PIPELINE_WASH_FEATHER`, `PIPELINE_WASH_GLASS_MARGIN_PCT`, `PIPELINE_WASH_GLASS_FEATHER`, `PIPELINE_WASH_PROP_MIN_INK`. `clean_stage()` is still available as an optional pure-white mode (`PIPELINE_CLEAN_WHITE` 250); `lightness_stage()` uses `PIPELINE_WHITE_TARGET` (238) / `PIPELINE_WHITE_MAX_GAIN` (2.2); `legacy` remains. Per-item override: `stage_mode` (`wash`/`heal`/`clean`/`light`/`legacy`, empty = default) via `POST /api/items/{barcode}/stage-mode`; NMZ9086 is forced to `light` because u2net misses its left stem. Any change needs a server restart + re-stage. Tough-sample report: `http://127.0.0.1:8787/reports/samples-latest/`.
- Weak-background **`heal`** mode (opt-in, added 2026-12-05) keeps the *real* paper instead of rebuilding it. It detects anomalies outside the product (dust, hairs, specks, faint scratches via a black-hat pass, ink/tape, creases) and clones them from nearby real paper with fast per-component inpainting; large smooth cast shadows are filled with a local paper target (field + an offset measured only on clean paper, with anomalies excluded, so the shadow is not learned back). A soft band around the product is blended toward that local paper (no halo); the product plus margin is copied through. It no-ops unless the backdrop reads as bright neutral paper (`paper_like`), so wall/table shots are untouched. Small isolated dark islands that the segmenter mislabels as a second object (an ink blob or dust clump on the paper) are released from the product mask and healed instead of frozen in; isolated-debris drop only fires for compact neutral islands far from and small relative to the main product. A grain-flooded black-hat pass is re-run on a lightly denoised copy so real defects stay separate. A **remove brush stroke is a seed** (`objectAware`, default on): heal grows it to the touched object's visible colour/shape mask inside a thin seed-axis band (a tiny mark on a rack/bar removes the whole bar), subtracts the u2net product mask to preserve the item and boundary, and fills the strip over the product from the nearest product rows; turning `objectAware` off makes it patch-only. A remove stroke also bypasses the close-up guard and is inpainted when the backdrop is not paper or the mask is unusable (`hint_only`, mask-size checks skipped). Select with per-item `stage_mode=heal` or `PIPELINE_STAGE_MODE=heal`; glass uses a wide, gentle band. Env: `PIPELINE_HEAL_TONE/CHROMA/TEXTURE/LINE`, `_LINE_FLOOD_PCT` (0.05), `_INPAINT_MAX_AREA` (6000), `_FILL_MAX_PCT` (12), `_INPAINT_RADIUS` (5), `_DEBRIS` (1), `_DEBRIS_MAX_PCT` (0.02), `_DEBRIS_MAX_REL` (0.25), `_DEBRIS_GAP_PCT` (1.5), `_DEBRIS_DARK` (40), `_DEBRIS_MAX_CHROMA` (14), `_DEBRIS_MIN_FILL` (0.45), `_DEBRIS_MAX_ASPECT` (2.5), `_MARGIN_PCT` (0.4), `_BAND_PCT` (0.8), `_BAND_STRENGTH` (0.6), glass variants `_GLASS_MARGIN_PCT`/`_GLASS_BAND_PCT`/`_GLASS_BAND_STRENGTH`, `_PAPER_MIN_L` (150), `_PAPER_MAX_SAT` (60). Audit/compare tool: `bgremover\tools\heal_audit.py` (heal vs wash, before/after/changed/diff + CSV under `.ai\harness\heal\<stamp>`); unit test `bgremover\tests\test_heal.py`.

## What it is

Camera → phone → local FastAPI server → automatic cleanup/stage → review → Chrome extension fills the company bulk-imaging page.

- Target camera: Canon EOS Rebel T7 (per README), USB PTP.
- Phone: Samsung Galaxy S21; PWA intake at `/mobile`, optional Android app "Pipeline Relay".
- Server: FastAPI on port **8787**, bound to `0.0.0.0`.
- Review/verification is local. Only the optional LLM judge sends images off-machine.

## Layout (`%LOCALAPPDATA%\PhotoPipeline`)

```
kit\               SOURCE KIT — edit here
  server\          FastAPI app + image processing + static pages
    app.py         routes, upload/storage, page serving (~620 lines, includes /diag)
    batch.py       BatchStore (items.json) + StageQueue worker
    stage.py       product/background staging rules and image edits
    cleanup.py     object masks, defect detection, inpainting, metrics
    focus.py       subject-aware focus assessment
    blur.py        Laplacian sharpness score (fast pre-check)
    judge.py       optional Gemini/DeepSeek/OpenRouter/Ollama/OpenAI judge
    static\        index.html (Batch Imaging), mobile.html, review.html,
                   review-cockpit.html, verify.html, sw.js, manifest, icons, APK
    data\items.json checked-in demo data (stale paths — see Gotchas)
  deploy\          install.ps1, update.ps1, start-server.ps1, hotkey.ps1, uninstall.ps1
  extension\       optional Chrome MV3 "Photo Pipeline Filler"
  tools\           setup, batch runner, synthetic/API/judge tests, audit helpers
  models\u2net\    offline copy of the rembg U2Net model (~176 MB)
  python-3.11.9-amd64.exe, RUN-INSTALL.cmd, RUN-UPDATE.cmd, INSTALL.txt, README.md
  pipeline-relay.apk
server\            INSTALLED runtime (copied from kit\server)
extension\         INSTALLED extension (copied from kit\extension)
tools\             INSTALLED tools (copied from kit\tools)
venv\              installed Python env (source/dev uses kit\.venv)
storage\ data\ cleanup\ chrome\   live frames, items, staged artifacts, Chrome profile
opencode\          local opencode.exe + opencode.json (auth/config stay under %USERPROFILE%)
packages\          PhotoPipeline-0.2.2.zip
backups\           pp-backup-20261123-131059 (pre-update source + installed data)
start-server.ps1, server-start.bat, hotkey.ps1, uninstall.ps1
AGENTS.md
```

`kit\README.md` mentions `android/` and `docs/`, but neither directory exists. README's "phone relay documented, not yet packaged" is stale: an APK now exists, but its source was never added.

## Run / install / update

**Install on Windows (source kit):**

```
%LOCALAPPDATA%\PhotoPipeline\kit\RUN-INSTALL.cmd
# or: powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\PhotoPipeline\kit\deploy\install.ps1"
```

`install.ps1` run from `kit\deploy` targets the parent `%LOCALAPPDATA%\PhotoPipeline`. It refuses to overwrite existing photos/data unless `-Force`. After the first install, use `update.ps1`.

Installer behavior (`kit\deploy\install.ps1`):
- Installs to `%LOCALAPPDATA%\PhotoPipeline`.
- Creates `venv\` (installed) and installs `kit\server\requirements.txt` + optional cleanup deps.
- Copies `kit\server`, `kit\extension`, `kit\tools`; copies `start-server.ps1`, `uninstall.ps1`, `hotkey.ps1`.
- Removes `server\storage` from the copy, creates/keeps `%LOCALAPPDATA%\PhotoPipeline\storage`.
- Copies `kit\models\u2net\u2net.onnx` to `%USERPROFILE%\.rembg\models\u2net\`.
- Adds desktop shortcut "Batch Imaging", startup VBS entries, and private-network firewall rule for TCP 8787.
- Writes `.installed` (currently version `0.2.2`).

**Update (preserves storage/cleanup/data/chrome profile):**

```
%LOCALAPPDATA%\PhotoPipeline\kit\RUN-UPDATE.cmd
# or: powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\PhotoPipeline\kit\deploy\update.ps1"
```

Use the kit copy, not `%LOCALAPPDATA%\PhotoPipeline\update.ps1`: the install-root copy computes its repo from the wrong parent.

**Start the installed server:**

```
%LOCALAPPDATA%\PhotoPipeline\server-start.bat
# or: powershell -ExecutionPolicy Bypass -File %LOCALAPPDATA%\PhotoPipeline\start-server.ps1
```

Both set `PIPELINE_STORAGE=%LOCALAPPDATA%\PhotoPipeline\storage`, `PIPELINE_CLEANUP_ROOT=...\cleanup`, `PORT=8787`, then run uvicorn from `...\server`. The installer's login VBS runs `start-server.ps1`; the uninstall hotkey is **Ctrl+Alt+Shift+X** (`hotkey.ps1`).

**Opencode (local):** `%LOCALAPPDATA%\PhotoPipeline\opencode\opencode.exe`. The folder was added to the user PATH, so a new terminal can run `opencode`. Auth/config live at `%USERPROFILE%\.local\share\opencode\auth.json` and `%USERPROFILE%\.config\opencode\opencode.jsonc`. If the current session was launched from `I:\opencode`, it ends when the USB is removed; relaunch the local exe first.

**Run from source (dev):** from `%LOCALAPPDATA%\PhotoPipeline\kit`:

```
python -m venv .venv
.venv\Scripts\python -m pip install -r server\requirements.txt
.venv\Scripts\python -m uvicorn app:app --app-dir server --host 0.0.0.0 --port 8787
```

Note the naming mismatch: source/dev uses `.venv`; the installed tree uses `venv`. `tools\play.ps1` and `tools\setup-windows.ps1` assume `.venv` and hard-code a `C:\Users\Joe\...` launcher/auth path — do not trust those paths here.

**Tests:** run the whole suite with `powershell -ExecutionPolicy Bypass -File kit\tools\run-tests.ps1` (or individually with the venv Python). It runs:
- `python -m pytest kit\tests -q` — the main regression suite (pytest; needs `pytest` + `httpx`; `kit\pytest.ini` sets `testpaths=tests`). Covers API/pages, invariants I1-I11, staging modes/fallbacks, image engine, sessions, curation, learning, partmeta, concurrency, admin rescue, and the bgremover identity gate (`kit\tests\test_eval_identity.py`).
- `kit\tools\test_pipeline_e2e.py` (contract emulation, ~120 checks), `test_fixes.py`, `test_api.py`, `smoke_test.py`, `test_stage_service.py`.
- `node kit\extension\tests\pp-logic.test.js` — pure relay/push decisions.

The pytest suite isolates into throwaway `PIPELINE_DATA_ROOT/STORAGE/CLEANUP_ROOT` temp dirs and forces `PIPELINE_STAGE_EXTERNAL=1`, so it never runs rembg or touches live data. Staging tests drive `batch.render_to_dir` with a monkeypatched `stage._rembg_mask`.

**Iterative retakes:** a retake stages from the current cleaned image (snapshotted into `storage/work` before the cleanup dir is overwritten), so edits compound instead of reverting to the raw capture. The raw stays at `/photos/<name>` for **Orig**; `fromOriginal` / the retake dialog's **Start from original** resets. A retake on a frame that is already queued/running is refused.

**URLs:** `/` = Batch Imaging, `/mobile` = phone intake PWA, `/capture` = browser capture, `/mock.html` = folder import for UI/UX testing (instant prestaged or real stage), `/stage` = staging board, `/review` = cockpit, `/review-classic`, `/verify`, `/app` = APK download, `/health`, `/api/info`.

## Configuration (env vars)

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | 8787 | HTTP port |
| `PIPELINE_STORAGE` | `server\storage` | uploaded frames |
| `PIPELINE_DATA_ROOT` | `STORAGE.parent\data` | `items.json` |
| `PIPELINE_CLEANUP_ROOT` | `server\..\cleanup` | staged artifacts |
| `PIPELINE_BLUR_THRESHOLD` | 100 | retake cutoff |
| `PIPELINE_BLANK_GUARD` | 1 | reject blank/near-black uploads at `/upload` |
| `PIPELINE_BLANK_MEAN` / `_BLANK_DARK_LEVEL` / `_BLANK_DARK_PCT` | 24 / 18 / 0.98 | blank guard thresholds |
| `PIPELINE_STAGE_MODE` | `wash` | default stage mode (`wash`/`clean`/`light`/`legacy`) |
| `PIPELINE_WASH_MARGIN_PCT` | 0.5 | normal product protection margin (% short side) |
| `PIPELINE_WASH_FEATHER` | 3.0 | normal wash blend feather (px) |
| `PIPELINE_WASH_GLASS_MARGIN_PCT` | 2.5 | glass protection margin (% short side) |
| `PIPELINE_WASH_GLASS_FEATHER` | 6.0 | glass wash blend feather (px) |
| `PIPELINE_WASH_PROP_MIN_INK` | 0.02 | printed-ink fraction to treat a bright component as a paper prop |
| `PIPELINE_WASH_PROPS` | 1 | set `0` to disable paper-prop suppression |
| `PIPELINE_WASH_REQUIRE_PAPER` | 1 | only rebuild the background on a neutral uniform paper backdrop; otherwise fall back to `light` and keep the real background (fixes tag-on-garment erasure) |
| `PIPELINE_WASH_PAPER_MAX_SAT` | 30 | max median saturation for a backdrop to count as paper |
| `PIPELINE_STAGE_AI` | 1 | in `stage_service.py`: vision-check whether to wash and which regions to keep |
| `PIPELINE_STAGE_AI_PROFILE` | openrouter | judge profile for the vision check (Gemini 2.5 Lite; DeepSeek is text-only) |
| `PIPELINE_STAGE_AI_VETO` | 0 | let the vision model cancel the wash (off: it can only add keep_regions) |
| `PIPELINE_CLEAN_WHITE` | 250 | optional `clean` mode flat-white level |
| `PIPELINE_TOKEN` | empty | if set, `/upload` requires `X-Pipeline-Token` |
| `PIPELINE_STAGE_EXTERNAL` | `1` in launchers | don't run rembg locally; leave frames `queued` for the git stage bus |
| `PIPELINE_STAGEBUS` | `<repo>\stagebus` | git transport dir for `kit\tools\stage_bus.py` |
| `PIPELINE_JUDGE_PROFILE` / `_PROVIDER` | first ready profile | default judge |
| `PIPELINE_GEMINI_*`, `PIPELINE_DEEPSEEK_*`, `PIPELINE_OPENROUTER_*`, `PIPELINE_OLLAMA_*`, `PIPELINE_OPENAI_*` | — | judge models/URLs/keys |

Important: `server\app.py:21-29` computes storage/data/cleanup defaults from its own directory. The installed launchers override them to the **install root** via env. If you start uvicorn manually from `...\PhotoPipeline\server` without those env vars, it uses `server\storage` and `server\data` instead — that is how the stray files in the installed `server\storage` / `server\data` likely appeared.

## Offloading the rembg wash to a second PC (git relay)

This PC is too slow to run the CPU-heavy rembg wash inline, and it has no Tailscale to reach the home PC (`100.67.69.72`); the two PCs only share git. So staging is **asynchronous over git**:

- Launchers set `PIPELINE_STAGE_EXTERNAL=1`, so the server never runs rembg; uploads stay `queued`.
- `kit\tools\stage_bus.py export` copies queued frames into `stagebus\in\<stageId>\` (job.json + raw jpg). Push.
- Home PC (Windows, has the kit venv + rembg): pull, `stage_bus.py worker --push` runs the wash and writes `stagebus\out\<stageId>\`.
- This PC: pull, `stage_bus.py import` copies artifacts into `cleanup\<stageId>\` and flips frames to `done` via `POST /api/items/{barcode}/frames/{frameId}/stage-done` (falls back to a direct `items.json` write if the server is down).
- `render_to_dir()` in `batch.py` is shared by the in-process queue and the worker, so output/metrics are identical. Full walkthrough: `kit\docs\offload-home.md`. Set `PIPELINE_STAGE_EXTERNAL=0` to stage locally again.

**Preferred: phone-relayed staging (no git, no photos leaving the machines).** The phone can reach both PCs, so it carries each photo through the home wash: capture app → home `kit\tools\stage_service.py` (Tailscale `100.67.69.72:8789`, `--token`) returns a cleaned image → app uploads it to the main server with `prestaged=1`, which stores artifacts and marks the frame `done` (`_write_prestaged` in `app.py`) without rembg. The capture app (`kit\capture-app`, now v0.2.0) has a **Stage server** + **Stage token** setting, a **Transparent** toggle (routes to heal) and a stage-mode setting; the two-hop upload is in `UploadQueue.attempt` → `ServerClient.stage`. `stage_service.py` supports `wash/heal/light/glass/clean`, `transparent`, `message` and `hints`, and applies brush hints in heal. The repo is PUBLIC, so do not commit customer photos. Build the APK on the home PC (this PC has no Android SDK). Full steps: `kit\docs\phone-relay.md`.

**Prevention: don't erase product.** `wash_stage` only rebuilds a neutral uniform paper backdrop (`PIPELINE_WASH_REQUIRE_PAPER`, saturation check); any other scene falls back to `light` and keeps the real background. On top of that, `stage_service.py` can ask a **vision model** (`judge.decide_stage`, profile `PIPELINE_STAGE_AI_PROFILE=openrouter` → Gemini 2.5 Lite) whether removal is safe and for `keep_regions` boxes that are forced into the product mask (`wash_stage(protect_boxes=...)`). The vision call runs on the home PC (where the OpenRouter key and the wash live); if the model is unreachable the deterministic gate still protects. Setup for the home PC: `kit\docs\ai-stage-setup.md`. DeepSeek is text-only, so use OpenRouter/Gemini for the image check.

## Data flow

1. `POST /upload` (`app.py:137`) writes a timestamped file into `STORAGE` (UTC stamp), computes sharpness (`blur.py`) and focus (`focus.py`), caches the record, then, if an active barcode exists, adds a frame to `BatchStore` and submits a stage job.
2. `BatchStore` (`batch.py:52`) persists `items.json` atomically. Frame IDs are `0001`-style; decisions are `approved|rejected|held|""`. Approval is refused unless stage status is `done`, the rule verdict is `pass`, and the hard gate did not fail.
3. `StageQueue` (`batch.py:264`) is a daemon thread. `_stage` runs `stage.py:stage_image` (`stage.py:553`), writes artifacts and `result.json` to `CLEANUP_ROOT\<stage_id>`, then updates the frame stage. Jobs whose frames were still queued are resumed at startup (`QUEUE.resume()` in `app.py:37`).
4. Review pages read `result.json` + artifacts; `/verify` and the cockpit show hashes/metrics/checks; decisions are written back through the item endpoints.
5. The Chrome extension (`extension\background.js`) reads `/api/items` + `/api/items/{barcode}/manifest`, fetches image bytes, and injects approved staged images into `https://np.swedemom.com/hub/Account/BulkImagingPage*`. It never submits.

## HTTP surface (`server\app.py`)

- `GET /health`, `GET /api/info`
- `POST /upload` — multipart `file`, optional form `barcode`; also `X-Pipeline-Token`, `X-Pipeline-Barcode`
- `GET /api/photos` — raw uploads with sharpness/focus
- `GET /api/items`, `GET /api/items/{barcode}`
- `GET /api/items/{barcode}/audit` — per-frame invariants I1-I4 (artifacts, raw, shared stage id, product delta) + `problems`; the one-call version of the sweep
- `POST /api/items/active` (`{"barcode": ...}`), `POST /api/items/active/clear`
- `POST /api/items/{barcode}/frames/{frame_id}/decision` (`{"decision":"approved|rejected|held","note":...}`)
- `POST /api/items/{barcode}/frames/{frame_id}/restage`
- `GET /api/items/{barcode}/manifest`
- `GET /photos/{name}`
- `GET /api/cleanup/config|summary|results`, `GET /api/cleanup/{id}`, `GET /api/cleanup/{id}/manifest`, `POST /api/cleanup/{id}/judge` (requires header `X-Requested-With: photopipeline`)
- `GET /cleanup/{id}/{artifact}`
- Pages: `/review`, `/review-classic`, `/verify`, `/mobile`, `/sw.js`, `/mobile.webmanifest`, `/app`, then static mount at `/`.

There is no auth on reads or decisions. Only `/upload` honors `PIPELINE_TOKEN`; the judge endpoint trusts a custom header. Keep it on LAN/Tailscale.

## Android relay ("Pipeline Relay")

Decoded from the APK (binary only):

- Package `com.photopipeline.relay`; current kit APK versionName `0.2.2` (versionCode 4); minSdk 26, targetSdk/compileSdk 35; `usesCleartextTraffic=true`. The earlier 0.2.0 (code 2) APK had the bad USB filter.
- Classes: `MainActivity`, `CanonCamera`, `CanonPtp`, `UploadService`, `BootReceiver`, `UsbDiagnostics`.
- 0.2.2 adds USB diagnostics UI: "USB diagnostics (list all devices)", "Share USB diagnostics", "Send USB diagnostics to PC". The last one POSTs text to `/diag` with header `X-Diag-Name`; the server writes it to `server\diag\<UTC-stamp>_<name>`. Same signing cert as 0.2.0 (SHA-1 thumbprint `74ABC1CC…854E`), so it installs over the old app.
- Permissions: INTERNET, READ_MEDIA_IMAGES, READ_MEDIA_VISUAL_USER_SELECTED, READ_EXTERNAL_STORAGE (≤32), WRITE_EXTERNAL_STORAGE (≤28), POST_NOTIFICATIONS, FOREGROUND_SERVICE(+DATA_SYNC), RECEIVE_BOOT_COMPLETED.
- `uses-feature android.hardware.usb.host` with `required="false"` (so it also installs on non-OTG phones).
- `UploadService.DEFAULT_SERVER = "http://100.67.69.72:8787"` (hard-coded; looks like a Tailscale address). The UI also has a server field and active-barcode override.
- `CanonPtp.CANON_VENDOR = 1193` = **0x04A9 (Canon)**. Supported PTP ops: OpenSession 0x1002, CloseSession, GetDeviceInfo 0x1001, GetStorageIDs 0x1004, GetObjectHandles 0x1007, GetObjectInfo 0x1008, GetObject 0x1009; max object 120 MiB.
- Flow: `CanonCamera.findCanon` enumerates `UsbManager.getDeviceList()`, opens the Canon device, requests USB permission (`com.photopipeline.relay.USB_PERMISSION`), `CanonPtp` opens a session, lists storage/object handles, downloads newest JPEGs to `DCIM/PipelineCamera`, tracks imported keys in SharedPreferences (`cam_imported`, `cam_baseline`, `cam_force`), then `UploadService` POSTs multipart to `/upload` with optional barcode, retrying; it also watches the phone library and handles `SEND`/`SEND_MULTIPLE` shares.
- Fallbacks in the UI: phone camera, gallery picker, Wi-Fi Canon Camera Connect, qDslrDashboard. The APK is served at `/app`.

## Current issue: camera → phone USB import

**Symptom:** phone→server uploads work; Canon camera→phone does not. Cable and camera are reported good.

**Status (2026-11-23 13:12):** the kit now contains the 0.2.2 (versionCode 4) APK, which **fixes the USB attach filter** (`vendor-id="1193"`) and adds USB diagnostics. The server is running that code and `/app` serves the new APK. The phone must actually install 0.2.2 code 4; an old installed app keeps the old behavior.

**Original 0.2.0 defect (now fixed):** `res/xml/device_filter.xml` was `<usb-device vendor-id="1129">` = **0x0469** while `CanonPtp.CANON_VENDOR` is **1193 = 0x04A9**. That filter could never auto-launch the app for a Canon. Verify every rebuilt APK, not just the source file.

**Use the new diagnostics first if import still fails on 0.2.2:**

1. Plug in the camera, open Pipeline Relay, tap "USB diagnostics (list all devices)".
2. Tap "Send USB diagnostics to PC" (or Share). The server writes the text to `%LOCALAPPDATA%\PhotoPipeline\server\diag\<UTC>_<name>`.
3. Read the summary keys: `canon_present`, `expected_canon_vendor`, `interfaces`, `endpoints`, `hasPermission`, and the list of devices/vendor IDs.
   - "No USB devices enumerated at all" → phone is not acting as host, or the cable is charge-only.
   - Devices present but no 0x04A9 → camera is not in PTP mode, is behind a hub, or the cable carries power only.
   - Canon 0x04A9 present but import fails → USB permission, interface/endpoint selection, or PTP session conflict.

**Ranked hypotheses if diagnostics still point at the app/phone:**

1. **Old APK still installed.** Check Android Settings → Apps → Pipeline Relay: versionName `0.2.2`, versionCode `4`. Reinstall from `/app` if it is still 0.2.0/2.
2. **Camera not in PTP / Wi-Fi blocking USB.** Canon T7: turn Wi-Fi/Canon Camera Connect off, set the camera's PC/communication mode to PTP (not print/upload), power-cycle, then replug. Canon bodies commonly disable or change USB behavior while Wi-Fi is active.
3. **Phone is not acting as USB host / cable is charge-only.** S21 supports OTG, but a USB-C→Mini-B cable may be power-only or the phone may not enter host mode. Try a known-good USB-C OTG adapter + the camera's own Mini-B cable, or another OTG phone. The app itself says "USB-C to Mini-B".
4. **USB permission denied or stale.** Check Android app settings for Pipeline Relay → USB permissions; deny/reset, replug, tap Import Canon, allow. Error strings: "USB access denied. Tap Import Canon and allow it.", "Could not open the camera…".
5. **Another app owns the PTP session.** Close Canon Camera Connect, qDslrDashboard, EOS Utility-style apps; force-stop them, replug.
6. **Device enumerates but PTP session fails / no images.** Confirm camera storage has JPEGs (RAW-only will not import), use "Upload recent", "Reset upload history"; check `DCIM/PipelineCamera`. Errors: "No Canon camera on USB. Check PTP mode and the cable.", "bad PTP length", "USB read timeout".

**Diagnostics to run on the phone (USB debugging):**

```
adb shell dumpsys usb            # look for VID 04a9 / Canon PTP interface
adb logcat | findstr /i "PipelineRelay Canon PTP usb"
```

`adb` is **not installed/on PATH** on this PC as of mapping. A USB device-info app also works: with the camera attached you should see vendor ID `04a9`, interface class 6 (Still Image/PTP).

**Fix path:** the filter fix is already in 0.2.2 code 4; replace both `%LOCALAPPDATA%\PhotoPipeline\kit\pipeline-relay.apk` and `%LOCALAPPDATA%\PhotoPipeline\kit\server\static\pipeline-relay.apk` (and installed `server\static`) whenever a new APK is produced. The Java source is still absent, so any further change to `CanonCamera`/`CanonPtp`/`UsbDiagnostics` requires locating or rebuilding the source project. Do not hex-edit the signed APK. The manual import path scans all USB devices with `getDeviceList()`, so a wrong filter alone would not explain a failed manual import; use the diagnostics above to separate host/cable/PTP-mode issues from app issues.

## Capture app + learning loop (2026-12-06)

- `kit/capture-app/` is the Kotlin camera app (Gradle 8.7, AGP 8.6.1, compile/target 35, min 26). It builds with `.\gradlew.bat assembleDebug`; the debug APK is installed on the S21 (`SM-G991U1`). Uses `gridle.properties` with `-Xmx1024m` because this PC is memory-tight.
- UI: preview with 1:1 guide clear of all controls; top HUD + focus mode + large slow focus wheel; bottom zoom/EV/AE-L/WB-L/Torch + shutter. Pinch zoom, tap-to-focus, volume-key shutter, burst, and one-tap quality toast.
- Every upload sends a `context` form field (device/camera profile, requested zoom/focus/EV/locks/torch, framing/guide rect) plus the still `CaptureResult` raw block from the app: exposure time, ISO, frame duration, lens focus distance, AF/AE/AWB states, color gains/transform, crop region, flicker, JPEG orientation. The queue persists this context with the JPEG across retries.
- Server: `server/learning.py` stores `data/learning/feedback.jsonl`, `samples.jsonl`, `samples/<part>/<frame>.json`, `slots/<part>.json`, and `aggregate.json`. Hooks: `StageQueue.learning` calls `on_stage_done` after each stage; `POST /api/items/{barcode}/frames/{frame_id}/decision` calls `on_decision`; `/upload` calls `record_capture_context`. Each sample carries capture settings, raw signals, normalized focus/exposure/color, stage mode/rule/metrics, decision, feedback kinds, and outcome (`accepted|staged|rejected|superseded|pending`).
- New HTTP: `POST /api/feedback`, `GET /api/feedback?part=`, `POST|GET /api/items/{barcode}/slots`, `GET /api/learning/summary`, `GET /api/learning/samples?limit=`, `GET /api/learning/export?kind=samples|feedback`. `/upload` now returns `quality` (`sharpness`, `verdict`, `threshold`). No auth on these local endpoints.
- Extension `kit/extension/` is 0.6.7 and now needs the `storage` permission. `notify.js` logs every company `.ai-agent-row-flag` notification (lighting/background/focus/color/framing/duplicate/label/request/brightness) to `/api/feedback` with part/slot/order snapshot/frame/stage/image hash/auto-fix; brightness auto-fixes are logged separately as `auto-fix`. `background.js` tags injected thumbs with `data-pp-frame-id`, keeps an image-hash→frame map, and syncs current order to `/api/items/{barcode}/slots` after relay/add/remove/edit/replacement. Reload the unpacked extension after changing it.
- Learning is incremental data collection + aggregate now, not a trained model yet. Shadow logging, dynamic categories, preset application, and reference-image/LLM refinement are the next phase. The server is currently the tracked job `photo-pipeline`; the phone reaches it over Tailscale `http://100.67.69.72:8787` (LAN `192.168.1.158` was unreachable from the phone). Test item `TEST123` exists in `data/items.json` with frames `0001`-`0004`.

## Lightroom Classic background-mask experiments (2026-12-22)

- Workdir on the work PC: `C:\Users\SwedeMom\Desktop\LightroomBgTest` (not tracked). Tracked tools/templates live in `kit\tools\lightroom\` (`BgTest.lrplugin`, `postprocess.py`, `build_export.py`, catalog backup/check/preflight/watch-memory scripts). Full observations + recreation plan: **`kit\docs\lightroom-mask-recreation.md`**.
- Current batch: **123 `ok` masks, 18 `no_mask` skipped, 39 pending** of 180 shadow-golden stems; paused cleanly. Resume with `preflight-batch.ps1` then Lightroom Library (`Ctrl+Alt+1`) > Plug-in Extras > Export AI Background Masks (Test)... (background flag makes it dialog-free; the plugin self-heals an interrupted photo by restoring `settings_before.json` and deleting leftover temp masks). 8 GB work PCs OOM when Lightroom + browser run together; use `watch-memory.ps1` / preflight and avoid running the preview browser during batches.
- Handoff package (built by `kit\tools\lightroom\build_export.py`, served from `exports/` on port 8791): `Desktop\LightroomBgTest\exports\lightroom-ai-masks-2026-12-22.zip` (~691 MB) with 180 input images, 123 Lightroom mattes, 123 white composites, telemetry, model manifests, tools, `HANDOFF.md`/`OBSERVATIONS.md`/`manifest_joined.csv`. **Never commit customer photos, masks, or the zip to the public repo** — only `kit/` code/docs/tests.
- Home-PC next steps: baseline current `wash_heal`/BiRefNet against Lightroom alpha on these pairs, then recreate Lightroom's coarse segmentation -> soft matte -> refinement pipeline and integrate as a new stage mode with `heal`/`light` fallbacks; GCP only after explicit founder authorization. Fallback (last resort): chunked Lightroom sidecar on work PCs; slow (median ~25 s/photo, p90 ~92 s) and memory-heavy.

## Gotchas / traps

- **Git, not the runtime tree.** The repo tracks `kit/` sources and docs; `/server`, `/extension`, `/tools`, `/venv`, `data/`, `storage/`, `cleanup/`, `chrome/`, `backups/`, logs, `*.onnx` and `*.exe` are gitignored. Commit and push after every change. `install.ps1 -Force` wipes the installed tree including photos; `uninstall.ps1` (and the hotkey) deletes photos unless run with `-KeepPhotos`.
- **USB no longer required.** The kit, models, Python installer, APK, opencode, package archive, and backups are all under `%LOCALAPPDATA%\PhotoPipeline`. `I:\` is only a backup now. Before wiping/disposing of the USB, verify `kit\server\app.py` matches the installed copy and `/app` still serves SHA-256 `DC4AECDC…CBA045C`; then wipe the USB, which still contains `opencode\auth.json`.
- **Two storage/data roots.** Installed launchers use `%LOCALAPPDATA%\PhotoPipeline\storage|cleanup|data`; a manual uvicorn started inside `...\PhotoPipeline\server` uses `server\storage|data`. Check `/api/photos` and the upload timestamp file location before debugging "missing" photos. As mapped after the 0.2.2 update: root `storage` has two phone uploads from 13:12; root `data|cleanup` are empty; installed `server\data\items.json` still exists (copied demo data, unused by the installed launcher); the old `server\storage` stray JPEG was backed up and removed by `update.ps1`.
- **Stale absolute paths in `items.json`.** `%LOCALAPPDATA%\PhotoPipeline\kit\server\data\items.json` (and the installed copy) references `C:\Users\Joe\Documents\Playground\photo-pipeline\server\storage\...`. Restaging those frames will fail ("source frame missing"). Safe demo data, but do not assume frames resolve.
- **`server\data\items.json` ships with demo items.** It is copied by install/update. Live installed server uses root `data`; the server-side copy is usually irrelevant unless launched manually.
- **Log noise.** `start-server.ps1` redirects stderr with `*>>`, so uvicorn INFO lines appear as PowerShell `NativeCommandError` blocks. Harmless.
- **Stray photo / manual server.** The old installed `server\storage` JPEG (2026-11-23 10:30) was backed up to `%LOCALAPPDATA%\PhotoPipeline\backups\pp-backup-20261123-131059\installed-server-storage` before the 0.2.2 update removed it. A manual server started from `...\PhotoPipeline\server` writes there again and is **not** stopped by `update.ps1` (its command line does not contain the install path). The installed server was running on the new code as of 13:12 (uvicorn PID 3404, launched via `server-start.bat`); it uses root `storage|data`.
- **USB diagnostics endpoint.** `POST /diag` (new in app.py, ~line 201) requires no auth and writes the body to `server\diag\<UTC>_<X-Diag-Name>`; the 0.2.2 app's "Send USB diagnostics to PC" uses it. Check that folder first for camera/USB evidence. Confirm the route exists with `/openapi.json`; a stale manual server from the old code will not have it.
- **Service worker.** `server\static\sw.js` caches the `/mobile` shell. If the phone shows stale UI, bump cache name or clear site data.
- **RAW is rejected.** Only JPEG/PNG/WebP decode; `focus.py`/`blur.py` return "Upload JPEG, not RAW."
- **Phone intake is not camera intake.** `/mobile` only uploads phone gallery/camera images. The camera bridge is the APK. The `/app` download and PWA install are separate paths.
- **Hard-coded relay server.** If the PC/Tailscale address changes, the APK default `http://100.67.69.72:8787` must be changed in the app's UI or the APK rebuilt.
- **Tools scripts are stale.** `tools\setup-windows.ps1`/`play.ps1` reference `.venv`, `C:\Users\Joe\...`, and say "Phone intake: $base/" (actually `/mobile`). `tools\play.ps1` also expects `photos/` and a Joe-specific service launcher.
- **Port/firewall.** Phone must reach `http://<PC-LAN-IP>:8787/health`; firewall rule is private-profile only. The relay can use a Tailscale URL instead.

## Useful commands

```powershell
# Is the server up and which storage is live?
Invoke-RestMethod http://127.0.0.1:8787/health
Invoke-RestMethod http://127.0.0.1:8787/api/info
Invoke-RestMethod http://127.0.0.1:8787/api/photos

# Confirm source vs installed drift
Get-FileHash "$env:LOCALAPPDATA\PhotoPipeline\kit\server\app.py", "$env:LOCALAPPDATA\PhotoPipeline\server\app.py"

# Find the server process / port owner
Get-NetTCPConnection -LocalPort 8787 -State Listen
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Select ProcessId,CommandLine

# Inspect the APK (binary Android XML; use apktool/jadx if available)
$tmp = "$env:TEMP\apk"; Expand-Archive "$env:LOCALAPPDATA\PhotoPipeline\kit\pipeline-relay.apk" -DestinationPath $tmp -Force
# Manifest: package com.photopipeline.relay, targetSdk 35, versionCode 4, versionName 0.2.2
# Filter:   res\xml\device_filter.xml -> vendor-id 1193 (Canon 0x04A9)

# New USB diagnostics from the 0.2.2 app ("Send USB diagnostics to PC")
Get-ChildItem "$env:LOCALAPPDATA\PhotoPipeline\server\diag"
Invoke-RestMethod http://127.0.0.1:8787/openapi.json | Select-Object -ExpandProperty paths | ConvertTo-Json -Depth 2

# Confirm /app serves the current APK
(Get-FileHash "$env:LOCALAPPDATA\PhotoPipeline\server\static\pipeline-relay.apk" -Algorithm SHA256).Hash

# Start fresh dev server from source
.venv\Scripts\python -m uvicorn app:app --app-dir server --host 0.0.0.0 --port 8787
```
