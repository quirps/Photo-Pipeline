# Architecture

## Components

| Piece | Where | Job |
| --- | --- | --- |
| Camera | Canon EOS Rebel T7 | Capture JPEG |
| Relay | Samsung Galaxy S21 | Pull frames, push to the server |
| Server | `%LOCALAPPDATA%\PhotoPipeline\server` on Windows, `~/.local/share/photo-pipeline/server` on macOS and Linux | Accept files, score sharpness, serve pages and cleanup results |
| Cleanup | `server/cleanup.py`, `tools/batch_test.py` | Object matte, defect mask, inpaint, protected composite, diff |
| Judge | `server/judge.py` | Deterministic rule checks plus Gemini, DeepSeek, Ollama, or OpenAI-compatible audits |
| Review | Chrome app window plus `/review` | Frames, retakes, before/after, diff, masks, judge |
| Agent | Per-user startup scripts | Run the server and the uninstall hotkey |

## Data path

1. The camera writes a frame over USB PTP or Wi-Fi to the phone.
2. The phone syncs the file to the PC, or posts it to `POST /upload`.
3. The server stores the file and, when a part is focused, attaches it to that part with `verdict: pending`, then starts background cleanup on the worker.
4. It computes the focus score and updates the photo. A score below `PIPELINE_BLUR_THRESHOLD` is marked `retake`.
5. The intake page receives part and cleanup changes over `/api/events` (SSE) and falls back to `/api/photos` polling. It renders an ordered board: every part block has the part number, station title, reference image, and current photos. The focused part number has a gold border that circulates clockwise.
6. New photos open fullscreen with a pulsing focus state: yellow while determining, green when in focus, amber or red when it needs attention. A recent-shot strip stays available. Cleanup runs in the background; the operator does not wait for it to keep shooting.
7. New photos go to the focused part. Scanning anywhere routes the burst to the scan bar, focuses the part, and scrolls the block into view. Blocks stay in scan order; the page never re-sorts them.
8. Tabs filter by work state: Regular view, Needs reshoot (red), and Manual check (amber), with live counts. A part with a retake or a sent-back decision is Needs reshoot. A part with a check-focus photo, a cleanup failure, or a cleaned photo waiting for approval is Manual check.
9. A photo can be moved to another part; the move clears its decision and restarts cleanup there.
10. A part-meta worker resolves the station item (search by part, then GetItem), caches the title and first picture, and proxies the picture from `/api/parts/<part>/reference`.
11. The cleanup writes one folder per photo under `cleanup/<id>/`.
12. `/verify` reads the part frames and previews, posts approvals, and the LLM judge is optional. `/review` shows the full cleanup audit.

## Ports and paths

- Server: `0.0.0.0:8787`. The PC binds all interfaces so the phone can reach it. Chrome uses `127.0.0.1`.
- Storage: `%LOCALAPPDATA%\PhotoPipeline\storage` on Windows, `~/.local/share/photo-pipeline/storage` on macOS and Linux. `server\storage` or `server/storage` in a manual run.
- Logs: `server.log` and `hotkey.log` in the install folder.
- Chrome profile: `%LOCALAPPDATA%\PhotoPipeline\chrome` on Windows, `~/.local/share/photo-pipeline/chrome` on macOS and Linux. The dedicated profile is separate from the main profile. The optional extension is loaded by hand, not by the installers.
- Cleanup results: `cleanup/` at the repo root in dev. `%LOCALAPPDATA%\PhotoPipeline\cleanup` or `$INSTALL/cleanup` when installed.
- Tools: `tools/` in the repo, copied into the install folder.
- Model cache: `%USERPROFILE%\.rembg\models` on Windows, `~/.rembg/models` on macOS and Linux.

## Failure modes

- Camera not detected: check the cable, the PTP setting, and the USB host permission.
- Phone cannot reach the server: check the LAN IP, the private-network firewall rule, and that the camera is not holding the phone in AP mode.
- Server offline: the page shows the failed request and points at `server.log`. The retake queue keeps the last good list and marks it stale.
- Partial file: the scorer rejects files OpenCV cannot decode and deletes the upload. With folder sync, a partial copy may still appear. Use staging plus rename if it happens.
- RAW upload: rejected with a 422 and a message. Score the JPEG.
- Unreadable file: a file OpenCV cannot decode is listed with an unreadable verdict and no score. It is not counted as a retake.
- Hotkey missing: on macOS grant Accessibility to the venv Python; on Wayland use the Uninstall menu entry or run `uninstall.sh`.
- rembg missing: the batch falls back to GrabCut. Install the cleanup extras or pass `--masks`.
- Model download fails: the first rembg run needs network. Use `--masks` or `--backend grabcut`, then retry.
- Defect false positives: raise `--defect-min` or pass `--defects` masks.
- LLM judge not configured: the rule checks still run. Set `PIPELINE_GEMINI_API_KEY` or `PIPELINE_DEEPSEEK_API_KEY` before starting the server and the batch.
- Gemini 2.5 access: Google limits 2.5 API access to existing users. Set `PIPELINE_GEMINI_MODEL=gemini-3.5-flash-lite` if the key cannot use 2.5.
- DeepSeek model: use `deepseek-flash`, which serves DeepSeek-V4.1-Flash-1017 with vision. `deepseek-v4-pro` is text-only.
- LLM endpoint timeout: the review page shows the error. Check the endpoint, model, and `PIPELINE_JUDGE_TIMEOUT`.

## Deployment model

- Per-user install. No service account, no admin required except the optional firewall rule.
- Chrome install is a per-user app shortcut and profile. Recent Chrome builds no longer honor the `--load-extension` flag, so the overlay is part of the page. The extension in the repo is optional and loaded by hand.
- Startup uses per-user entries: `shell:startup` on Windows, `~/.config/autostart` on Linux, and `~/Library/LaunchAgents` on macOS. The matching uninstall script removes them.
- No USB autorun. Desktop operating systems do not run installers from removable media by default, and silent execution from removable media is not implemented.
- The installers install the cleanup extras by default. Use `-SkipCleanup` or `--skip-cleanup` to skip them.
- `/upload` has no authentication unless `PIPELINE_TOKEN` is set. The review page has no authentication. Keep the server on a trusted network. The judge endpoint requires the `X-Requested-With: photopipeline` header to avoid accidental cross-site triggers.

## Blur score

`variance(Laplacian(gray))` after resizing the long edge to 1024 px. Higher is sharper. The score depends on scene texture, lens, aperture, and ISO, so tune the threshold with real frames. It is a heuristic, not a trained model. A classifier can replace `server/blur.py` without changing the HTTP contract.

## Cleanup stage

Implemented in `server/cleanup.py` and `tools/batch_test.py`. The batch writes an object matte, a separate defect mask, a repaired background, a protected composite, a diff heatmap, and a result JSON. The review page shows the comparison and both judges. The design and limits are in [defect-cleanup.md](defect-cleanup.md). The area outside the object matte is background, not a defect.

`StageQueue` runs `PIPELINE_STAGE_WORKERS` cleanup workers (default 2). Focus scoring is the immediate signal; cleanup is a background queue. In the dev measurements focus is 1.7-3.0 s per photo. Cleanup is about 5 s per 1600 px fixture and 30 s per 4k camera JPEG with two workers. A 2-second capture cadence outruns cleanup, so the UI shows the queue depth and never blocks capture on cleanup. Lower the worker count on memory-constrained PCs.

## Judge profiles

The judge has four named profiles: `gemini`, `deepseek`, `ollama`, and `openai`.

- `gemini`: native Gemini `generateContent`, default model `gemini-2.5-flash-lite`, key `PIPELINE_GEMINI_API_KEY`.
- `deepseek`: OpenAI-compatible `/chat/completions`, default model `deepseek-flash` (DeepSeek-V4.1-Flash-1017), key `PIPELINE_DEEPSEEK_API_KEY`, thinking disabled by default. Vision is supported.
- `ollama`: local vision model through `PIPELINE_OLLAMA_MODEL`.
- `openai`: OpenAI-compatible endpoint through `PIPELINE_OPENAI_API_KEY` and `PIPELINE_OPENAI_MODEL`.

`PIPELINE_JUDGE_PROFILE` or the legacy `PIPELINE_JUDGE_PROVIDER` selects the default. The batch uses the default. The review page can run one profile or all ready profiles. Results are stored under `llm_judges` keyed by profile, with `llm_judge` kept as the latest result for older views.

`tools/compare_judges.py` runs the selected profiles over the cleanup results, updates each `result.json`, and writes a markdown and JSON comparison with verdict counts, rule agreement, and pairwise agreement.

## Review API

- `GET /review`: review page.
- `GET /api/cleanup/results`: run summaries, including per-profile judge verdicts.
- `GET /api/cleanup/{id}`: full result JSON.
- `POST /api/cleanup/{id}/judge`: body `{"profile": "gemini" | "deepseek" | "all" | "default"}`. Requires `X-Requested-With: photopipeline`. `all` runs every ready profile and returns `{"status": "ok", "results": [...]}`.
- `GET /cleanup/{id}/{artifact}`: generated images. Only the allowlisted artifacts are served.

The judge sends four downscaled images to the configured endpoint. When no profile is configured, the endpoint returns `status: not_configured` and the rule checks remain the source of truth.

## Intake API

- `POST /upload`: phone upload. Optional `barcode` form field or headers.
- `GET /api/photos`: scored frames, newest first. Scores persist in `DATA_ROOT/photos_cache.json`.
- `GET /api/events`: SSE snapshots of items and stage states. Trimmed to the fields the batch page needs.
- `GET /api/simulate`: fixture catalog and default barcode for Test phone snap.
- `POST /api/simulate`: body `{"barcode": "...", "source": "<id>"}`. Copies a fixture into storage and runs the same ingest path as `/upload`. Honors `PIPELINE_TOKEN`.
- `GET /api/items`: parts with frames, `completed`, `completedAt`, station title/reference fields, and a store `version` for stale-refresh protection.
- `POST /api/items/active`: body `{"barcode": "..."}`. Focuses a part for new photos. `POST /api/items/active/clear` clears it.
- `POST /api/items/{barcode}/completed`: body `{"completed": true|false}`. Marking done clears the active part.
- `POST /api/items/{barcode}/frames/{frameId}/move`: body `{"to": "<barcode>"}`. Moves the photo, clears its decision, and restarts cleanup under the target.
- `POST /api/items/{barcode}/frames`: body `{"name": "<stored file>"}`. Attaches an unassigned photo.
- `POST /api/items/{barcode}/frames/{frameId}/decision`: body `{"decision": "approved"|"rejected"|"held"}`.
- `GET /api/items/{barcode}/manifest`: approved photos in capture order, max 7.
- `GET /api/parts/{barcode}`: cached station title, reference URL, and meta state.
- `POST /api/parts/{barcode}/fetch`: body `{"force": true|false}`. Queues a station lookup; force retries an auth/error state.
- `GET /api/parts/{barcode}/reference`: proxies the cached reference picture.

The station lookup is configured with `PIPELINE_STATION_ORIGIN` (default `https://np.swedemom.com`), `PIPELINE_STATION_COOKIE` (raw cookie header), and `PIPELINE_STATION_COOKIE_FILE` (default `~/.crate_fit/headless-auth-cookies.json`, or under `CRATE_FIT_DATA_DIR`). `PIPELINE_PART_META=0` disables it. A sign-in response sets `metaState=auth`; the UI offers Retry. The cookie is read by the server only and never logged.
