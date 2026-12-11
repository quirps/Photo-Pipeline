# Photo Pipeline — handoff (2026-12-11)

Live target: **tomorrow 09:00**. Current hosted test UI: http://127.0.0.1:8787/stage
(LAN http://192.168.1.158:8787/stage). Background remover UI: http://127.0.0.1:8790/.

## Current state

- Main server is running from `photo-pipeline/server/` (synced from `kit/server/`),
  local staging, **u2net** (`BGR_MODEL=u2net`, cap 1024) for speed. `/api/info`
  reports the active model.
- Bgremover UI runs `u2net` too. Both jobs are managed by
  `AIUniverse/runtime/scripts/start-service.ps1` as `photo-pipeline` and `bgremover`.
- Test data on the board: `MOCK-LARGER-BATXH-1210-213800` (10 frames, the
  clothing-rack bar test), `MOCK-PHONE-1` (6 mock), `MOCK-TEST-1`, `UITEST-001`,
  `SMOKE1`.
- All code changes are **uncommitted**. Tests green: `kit/tests` pytest, every
  `run-tests.ps1` gate, headless e2e 43/0 (with slow spot test).

## What was built / fixed

1. **Iterative retakes compound.** A retake stages from the current cleaned image
   (snapshotted into `storage/work`) instead of the raw upload, so fine-tuning
   builds on the previous edit.
2. **Raw original is preserved.** `frame.path` always points at the raw; `/photos/<name>`
   is the original; `original-preview.jpg` is restored from the raw after every
   compounded stage. Orig toggle now shows the raw thumbnail.
3. **Object-aware marker.** A remove stroke is a seed: it grows to the touched
   object's visible colour/shape mask in a thin seed-axis band (tiny mark on the
   bar → whole visible bar, ~1.2k seed → ~35k px mask), while the u2net product
   mask protects the item and boundary. Strip over the product is filled from the
   nearest product rows (can repeat garment texture). UI checkboxes:
   **Remove whole object** (default on), **over product** (default on; uncheck to
   keep the product untouched), **Start from original**, **Show original**,
   **Reset** (clears strokes/options), Undo/Clear.
4. **Staging progress/versioning.** Queued/running frames stay on the board with a
   chip; top staging bar shows running/queued and the last result; preview URLs
   carry `?v=<stage version>`; evals are re-rendered; Update is disabled while
   staging.
5. **Midnight board fix.** `_item_staged_today` uses a 36h rolling window
   (`PIPELINE_STAGE_BOARD_HOURS`), fixing the board going blank after local
   midnight.
6. **Mock folder import.** `/mock.html` (link on `/stage`, `/capture`) imports a
   folder as one part; Instant mock uses `prestaged=1` (no rembg) for fast UI/UX
   testing; Real stage runs the pipeline.
7. **Reset demo.** Top **Reset demo** button re-stages every `MOCK*`/`UITEST*`/
   `SMOKE*`/`TEST*` part from the raw capture (discards edits). Endpoint:
   `POST /api/items/{barcode}/reset-edits`.
8. **No stage stacking.** A retake/restage on a queued/running frame is refused
   (`already: true`).

## Known tradeoffs / open issues

- Removing a bar that passes **in front of** the product requires reconstructing
  the garment behind it. Without a generative inpaint model, the fill clones
  nearby product rows and can look repeated/smeared. Use **over product off** for
  a clean product-preserving result, or mark Keep.
- Model is u2net for speed. Switch to `BGR_MODEL=birefnet-general-lite` if quality
  matters more; birefnet used ~7.4 GB at 1600 px and made the box tight when
  0.8 GB was free.
- The hosted test data are disposable; Reset demo re-stages, it does not delete
  parts.
- APK rebuild still needs the home PC (`kit/docs/android-workflow.md`).
- Broad best-effort `except` blocks remain (intentional resilience); 1600 px
  fast-stage cap remains.

## Commands

```powershell
$r="C:\Users\Joe\Documents\Playground\photo-pipeline"
$s="C:\Users\Joe\Documents\Playground\AIUniverse\runtime\scripts\start-service.ps1"

# status / stop
& $s -Name photo-pipeline -Cwd $r -Status
& $s -Name bgremover -Cwd $r -Status
& $s -Name photo-pipeline -Cwd $r -Stop
& $s -Name bgremover -Cwd $r -Stop

# restart main server with u2net
& $s -Name photo-pipeline -Cwd $r -FilePath "$r\.ai\start-main-server.cmd" -Ports 8787 `
  -HealthUrl "http://127.0.0.1:8787/health" -HealthTimeoutSeconds 25 `
  -Environment @{ BGR_MODEL='u2net'; BGR_MAX_DIM='1024'; PIPELINE_FAST_STAGE_DIM='1024'; OMP_NUM_THREADS='2' }

# tests
powershell -NoProfile -ExecutionPolicy Bypass -File "$r\kit\tools\run-tests.ps1"
& "$r\.venv\Scripts\python.exe" -m pytest "$r\kit\tests" -q
& "$r\.venv\Scripts\python.exe" "$r\kit\tools\e2e\run_suite.py"
```

Logs: `.ai\jobs\photo-pipeline.out.log` / `.err.log`, `.ai\jobs\bgremover.*`.
Data: `data\items.json`, `cleanup\<stageId>\`, `storage\work\` (retake inputs).

## Key files touched

- `kit/server/stage.py` — heal hints, object-aware expansion, over-product fill,
  close-up bypass, original handling.
- `kit/server/batch.py` — compounding input path, raw original preview restore,
  stage record fields (`fallbackReason`, `hintOnly`, `hintRemovePixels`).
- `kit/server/app.py` — `_queue_restage` current-vs-original input, editCount,
  reset endpoint, pending/versioned stage frames, 36h board window.
- `kit/server/evals.py` — hint-only skip of mask-size blocks.
- `kit/server/static/stage.html` — retake brush UI, progress bar, edit count,
  compare, resets, mock link.
- `kit/server/static/mock.html` — folder import.
- `kit/tests/test_staging_modes.py`, `kit/tests/test_invariants.py` — object-aware
  removal, compounding, original preview, pending frames, 36h window.
- `kit/docs/operator-flow.md`, `AGENTS.md`.

## Next steps for the new session

1. Decide default for **over product** at go-live (full removal with clone fill vs
   clean product-preserving).
2. Inspect the live `MOCK-LARGER-BATXH-1210-213800/0002` result; if acceptable,
   commit/push the uncommitted changes.
3. If quality must be better, evaluate birefnet or a real inpaint model (SAM +
   LaMa) for over-product fills.
4. Rebuild/install the capture APK on the home PC if phone intake is needed.
5. Run the go-live checklist: health, stage board, one real upload/relay, audit 0,
   publish plan, model/RAM.
