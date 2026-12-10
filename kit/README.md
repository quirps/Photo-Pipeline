# Photo Pipeline

Camera to phone to local server, with a sharpness check that flags photos for a retake.

Status: v0.3.0. The server, ordered part board with station titles and reference photos, focus and cleanup pipeline, verification pages, LLM judge, Chrome app, Windows/Unix installers, and the packaged Android relay are implemented.

## Flow

```
Canon EOS Rebel T7
  |  USB PTP or Wi-Fi
  v
Samsung Galaxy S21
  |  folder sync or HTTP upload
  v
Local server  http://<pc-lan-ip>:8787
  |  Laplacian sharpness score
  v
Ordered part board in Chrome  +  focus and cleanup states
```

## What is in v0

- `POST /upload` accepts a JPEG, stores it, scores sharpness, and returns a keep or retake verdict.
- The intake page is an ordered board of part blocks. Each block shows the part number, station title, reference image, and its current photos in rows. Scan order is stable; blocks never swap positions.
- Scanning or clicking a part focuses it. The selected part number has a gold border that circulates clockwise, and a new scan scrolls into view.
- Focus is detected anywhere on the page: a scanner burst is routed to the scan bar even when another control has focus.
- Tabs filter the board by work state: **Regular view**, **Needs reshoot** (red), and **Manual check** (amber), each with a live count.
- New photos open fullscreen with a pulsing focus state: yellow while determining, green when in focus, amber or red when it needs attention. A recent-shot strip keeps the last shots one click away.
- Photos can be dragged onto another part block to fix a mis-scan. Parts can be marked done; new photos reopen a done part.
- The page updates live over SSE, with polling as a fallback, and shows the background-cleanup queue.
- Test tools feed a fixture through the same upload, focus, and cleanup path without a camera.
- The cleanup batch builds an object matte, a defect mask, an inpainted background, a protected composite, a diff, and previews.
- The review page shows a before/after slider, diff heatmap, masks, rule checks, metrics, and the LLM judge.
- The verification cockpit at `/review-cockpit.html` leads with larger edits, then the wipe, diff, masks, product and background evidence, file hashes, checks, per-frame decisions, and a JSON report export.
- The LLM judge supports Gemini 2.5 Flash-Lite, DeepSeek 4.1 Flash, Ollama, and OpenAI-compatible vision endpoints. The rule checks always run.
- One installer updates an existing per-user install or creates a fresh one, plus a dedicated Chrome profile, desktop shortcut, per-user startup entries, and a global uninstall hotkey.

## Blur check

The score is the variance of the Laplacian on a grayscale copy resized to 1024 px on the long edge. It is a sharpness heuristic, not a trained model. Higher is sharper. The default retake threshold is 100. Tune it per lens, aperture, and ISO with `PIPELINE_BLUR_THRESHOLD`.

RAW files do not decode. Shoot JPEG, or RAW plus JPEG, and upload the JPEG.

## Run the server by hand

```
# macOS and Linux
python -m venv .venv
.venv/bin/python -m pip install -r server/requirements.txt
.venv/bin/python -m uvicorn app:app --app-dir server --host 0.0.0.0 --port 8787

# Windows
python -m venv .venv
.venv\Scripts\python -m pip install -r server\requirements.txt
.venv\Scripts\python -m uvicorn app:app --app-dir server --host 0.0.0.0 --port 8787
```

Open http://127.0.0.1:8787/. Upload a test frame:

```
curl -F "file=@shot.jpg" http://127.0.0.1:8787/upload
```

Python 3.10 or newer. The repo pins `3.11.9` in `.python-version` for pyenv.

## Mock flow without a camera

Open the intake page, scan a part number, open **Test tools** in the left rail, pick a fixture, and press **Snap into part**. The photo opens fullscreen with the focus result, lands in the focused part, and starts background cleanup automatically. When cleanup finishes the card says Ready. Open **Check photos**, approve, and the approved list updates.

The fixtures live in `fixtures/simulate/`: a sharp plug, a soft plug, and a synthetic scene. If that folder is missing, the server generates a synthetic scene on first use. The endpoint is `POST /api/simulate` with JSON `{"barcode": "...", "source": "<id from GET /api/simulate>"}`. It honors `PIPELINE_TOKEN` when set. Existing photos that were uploaded without a focused part appear under Unassigned; drag one onto a part number to file it.

## Part details from the station

When a part is scanned or focused, the server fetches its station record once and caches the title and first reference picture. The title and reference are shown in the part block; the picture is proxied through `/api/parts/<part>/reference`.

The station calls are:

- `GET /hub/Item/GetItemSearchResult?partNumber=<pn>` to resolve the item id.
- `GET /hub/Item/GetItem?itemId=<id>` for `Title` and `Pictures`.

The session comes from the Tessalator headless cookie file by default: `%USERPROFILE%\.crate_fit\headless-auth-cookies.json`. Override with `PIPELINE_STATION_COOKIE_FILE`, or pass a raw `Cookie` header with `PIPELINE_STATION_COOKIE`. `PIPELINE_STATION_ORIGIN` defaults to `https://np.swedemom.com`. Set `PIPELINE_PART_META=0` to disable station lookups.

If the station returns its sign-in page, the block says **Station login needed** and offers Retry. Refresh the Tessalator session, then click Retry. The cookie is used by the server only; it is never sent to the browser or logged. Titles and reference files are cached under `DATA_ROOT/part_meta` and in `items.json`.

## Latency and throughput

Focus is measured per photo on the dev machine. It takes about 1.7-3.0 seconds with the segmentation model. The photo attaches and opens fullscreen immediately with a pulsing yellow "Checking focus" state; the verdict switches it to green, amber, or red. A 2-second shooting cadence is roughly covered if the phone uploads one photo at a time. The pending state absorbs the rest.

Background cleanup is heavier: about 5 seconds per 1600 px fixture and 30 seconds per 4k camera JPEG with two workers. At a 2-second cadence the cleanup queue will lag. The UI shows `Cleaning N` and the fullscreen shows `N in background`; the operator keeps shooting and checks cleaned photos later. `PIPELINE_STAGE_WORKERS` sets the cleanup worker count (default 2). Set it to 1 on a memory-constrained PC.

If you need the cleaned result for every shot at 2-second spacing, the cleaner is the bottleneck. That needs a lower-resolution preview cleanup or a lighter heal path; the current pipeline is designed to keep capture moving and batch the cleaned checks.

For automatic object masks, also install `server/requirements-cleanup.txt`. It is optional. Supplied masks, GrabCut, and the rule checks work without `rembg`.

## Cleanup pipeline

The cleanup stage protects the product and repairs small blemishes in the background. It is not a background remover by default.

`tools/batch_test.py` processes a folder and writes originals, cleaned images, object and defect masks, a diff heatmap, previews, and `result.json`. The review page reads that output.

### Windows test setup

```
powershell -ExecutionPolicy Bypass -File tools\setup-windows.ps1
```

The script creates `.venv`, installs the server, cleanup, and test packages, then runs the synthetic cleanup test, the API test, and the judge parser test. Use `-SkipRembg` for a quick setup without automatic segmentation.

Start the review server:

```
.venv\Scripts\python -m uvicorn app:app --app-dir server --host 127.0.0.1 --port 8787
```

Run a batch on your photo folder:

```
.venv\Scripts\python tools\batch_test.py --input C:\path\to\photos --judge rule
```

Open http://127.0.0.1:8787/review.

Options:

- `--masks C:\path\to\masks`: object masks named `<stem>.png`. Use these for deterministic runs.
- `--defects C:\path\to\defects`: defect masks named `<stem>.png`. Use these when the automatic detector misses large blemishes.
- `--backend auto|rembg|grabcut`: auto tries rembg, then GrabCut. A supplied mask wins.
- `--limit N`: process a sample first.
- `--judge auto|rule|llm`: auto uses the default judge profile when one is configured. `rule` is the fast path. Use the comparison tool below to run both models across a batch.
- `--defect-min`, `--defect-max`, `--object-dilate`, `--feather`, `--inpaint telea|ns`: tuning.

The first rembg run downloads U2Net, about 176 MB, to `%USERPROFILE%\.rembg\models`. The first item is slow while the model loads. Later items reuse the session.

Output defaults to `cleanup\` at the repo root. The dev server reads the same folder. The installed server reads `%LOCALAPPDATA%\PhotoPipeline\cleanup`; run the installed batch from `%LOCALAPPDATA%\PhotoPipeline\tools` or pass `--out` to that folder.

### LLM judge

The judge sends four downscaled images to a vision model: original, cleaned, diff heatmap, and masks. It asks for structured JSON covering object preservation, defect repair, new artifacts, and a verdict. The rule checks are deterministic and always run. The LLM verdicts are advisory.

The default profiles are Gemini 2.5 Flash-Lite and DeepSeek 4.1 Flash. DeepSeek serves 4.1 Flash under the model name `deepseek-flash`.

```
$env:PIPELINE_GEMINI_API_KEY="..."
$env:PIPELINE_DEEPSEEK_API_KEY="..."
```

Optional overrides:

```
$env:PIPELINE_GEMINI_MODEL="gemini-2.5-flash-lite"
$env:PIPELINE_DEEPSEEK_MODEL="deepseek-flash"
$env:PIPELINE_JUDGE_PROFILE="gemini"
```

Gemini note: Google limits Gemini 2.5 API access to users who already used it. If your key cannot use 2.5, set `PIPELINE_GEMINI_MODEL="gemini-3.5-flash-lite"`, Google's recommended replacement, without changing the code.

DeepSeek note: use `deepseek-flash`, which the API maps to DeepSeek-V4.1-Flash-1017. `deepseek-v4-pro` does not support vision and is not suitable for this judge.

The review page has a model selector, Run selected, and Run all. Each result is stored per profile.

To compare both models across a batch:

```
.venv\Scripts\python tools\compare_judges.py --root cleanup --profiles gemini,deepseek --limit 5
```

The comparison writes `cleanup\_comparison\<timestamp>\comparison.md` and `.json`, and updates each result so the review page shows both verdicts.

Optional local or other providers:

```
$env:PIPELINE_OLLAMA_MODEL="qwen2.5vl:7b"
$env:PIPELINE_JUDGE_URL="http://127.0.0.1:11434"
```

or `PIPELINE_OPENAI_API_KEY` and `PIPELINE_OPENAI_MODEL` for an OpenAI-compatible endpoint. `PIPELINE_JUDGE_PROVIDER=gemini|deepseek|ollama|openai` selects a default profile. Set variables in the shell that starts the server and the shell that runs the batch. Use local providers for sensitive photos; the configured endpoint receives the images.

### What the checks mean

- Object delta: mean pixel change inside the protected object. It should be zero.
- Defect delta: mean change inside the defect mask. It should be clearly above zero.
- Changed area: fraction of the frame that changed. Keep it small.
- Seam delta: gradient change at the object boundary. A spike suggests a visible seam.
- Defect coverage: fraction of the frame marked as defects. Large values mean the detector is too aggressive.

## Install on Windows

```
powershell -ExecutionPolicy Bypass -File deploy\install.ps1
```

The installer:

- copies the app to `%LOCALAPPDATA%\PhotoPipeline`
- creates a virtual environment and installs the server and cleanup packages
- adds a `Batch Imaging` desktop shortcut that opens a dedicated Chrome profile with the batch page and its retake queue
- starts the server and the hotkey agent at logon through `shell:startup`
- adds a private-network firewall rule for port 8787 when run as admin

Options: `-NoStart` skips the first launch. `-AutoOpen` opens the batch window after the health check passes. `-SkipCleanup` skips rembg and the cleanup packages.

The installed batch tools are in `%LOCALAPPDATA%\PhotoPipeline\tools`. Uninstall with `Ctrl+Alt+Shift+X` from any window. The agent runs `uninstall.ps1`, which stops the processes, removes the startup entries, the shortcut, the Chrome profile, the firewall rule, and the install folder. Run `uninstall.ps1 -KeepPhotos` by hand to move the frames and cleanup results to Pictures first. The hotkey path deletes them.

Windows does not autorun programs from USB. Inserting the phone or camera cannot install this. Run `install.ps1` once. Silent USB execution is blocked by the OS and is indistinguishable from malware, so it is not part of this project.

## Install on macOS and Linux

```
chmod +x deploy/install.sh
./deploy/install.sh
```

The script installs to `${XDG_DATA_HOME:-$HOME/.local/share}/photo-pipeline` and creates:

- a Chrome app launcher: a `.desktop` entry on Linux, `~/Applications/Photo Pipeline.app` on macOS
- startup entries: `~/.config/autostart/photo-pipeline-*.desktop` on Linux, `~/Library/LaunchAgents/com.photopipeline.*.plist` on macOS
- an uninstall menu entry on Linux

Options: `--no-start`, `--auto-open`, `--skip-cleanup`. The installed batch tools are in `${XDG_DATA_HOME:-$HOME/.local/share}/photo-pipeline/tools`.

Uninstall with `Ctrl+Alt+Shift+X`, or run `~/.local/share/photo-pipeline/uninstall.sh`. Add `--keep-photos` to move frames and cleanup results to Pictures first. On Linux, the Uninstall menu entry runs the script with a prompt.

Platform notes:

- macOS: the hotkey agent needs Accessibility permission, and Input Monitoring permission if macOS asks. If the hotkey does nothing, open System Settings > Privacy & Security > Accessibility, add `~/.local/share/photo-pipeline/venv/bin/python`, then run `launchctl kickstart -k gui/$(id -u)/com.photopipeline.hotkey`.
- Linux Wayland: global hotkeys are restricted. Use the Uninstall menu entry or run the script.
- Phone access: allow TCP 8787 on the private network. Linux with ufw: `sudo ufw allow 8787/tcp`. macOS may prompt on the first inbound connection.

## Chrome extension (optional)

Recent Chrome builds no longer honor the `--load-extension` command line flag, so the installers do not auto-load the extension. The batch page has its own retake queue. To add the extra status panel, open `chrome://extensions`, enable Developer mode, choose Load unpacked, and select the `extension` folder. To remove it while Chrome is running, open the popup and click **Remove extension** (uses `chrome.management.uninstallSelf`, no extra permission), or remove it from `chrome://extensions`. The uninstall hotkey does not touch extensions you load by hand.

## Defect cleanup

The baseline is in `server/cleanup.py`: a supplied mask or rembg/GrabCut object matte, a conservative speck detector, Telea inpainting, and a protected composite. The diff and rule checks make each change auditable. See [docs/defect-cleanup.md](docs/defect-cleanup.md) for the two-mask model, limits, and upgrade path: SAM 2 masks, LaMa for larger areas, and manual strokes.

## Phone relay

See [android/README.md](android/README.md). Short version: pull frames over USB OTG with a Canon PTP app, then sync the download folder to the PC. The server also exposes `/upload` for a custom Android client.

## Layout

```
server/      FastAPI, blur, cleanup, judge, batch and review pages
extension/   Optional Chrome MV3 overlay
deploy/      Windows and Unix installers, startup, hotkey
tools/       Windows setup, batch runner, synthetic and API tests
android/     capture and transfer notes
docs/        architecture, upload contract, cleanup design
cleanup/     Generated cleanup results (gitignored)
```

## Standalone background remover

`../bgremover/` is a separate browser app and CLI that reuses the staging engine
to remove product backgrounds from a folder, without the camera pipeline. It
preserves source timestamps and order, scores edits inside the product outline
(diff lasso), and adds a brush plus smart-lasso scrubber. Run it from the repo
root:

```
bash bgremover/run.sh          # http://127.0.0.1:8790
python -m bgremover batch --input photos --out photos-removed
```

See [../bgremover/README.md](../bgremover/README.md) for the output contract,
alerts, tests, and the Linux/WSL live harness.

## Next

- Run a real batch and tune the defect detector on your photos.
- Set both judge keys and run the Gemini vs DeepSeek comparison on the first real batch.
- Add manual defect strokes to the review page.
- Add LaMa inpainting for larger defects and SAM 2 prompting for tighter masks.
- Add a cutout mode if you need transparent output.
- Pick the phone relay: Syncthing folder sync or a custom Kotlin app.
- Tune the blur threshold on real frames.
- Optional: swap the sharpness heuristic for a trained blur or closed-eye model behind the same API.

