# HANDOFF — background remover validation, GCP L4 Docker batch, and main-flow integration (2026-12-16)

## Current state (what exists vs gaps)

Existing pieces to build on:
- Stage engine: `kit/server/stage.py` (wash_heal/heal/wash/light/glass/clean, guards,
  close-up/hanger/glass modes), `cleanup.py` (rembg mask), `kit/tools/stage_service.py`
  (token-gated HTTP `/stage`, `/daily-batch`, `/daily-batch/raw`, `/health`, `/daily-batches`).
- Tests:
  - `kit/tools/run-tests.ps1` — pytest + pipeline e2e + fixes + API + smoke + stage-service
    contract (+ node extension logic); `-Full` runs `kit/tools/e2e/run_full.py`
    (real servers + real rembg + Android emulator + headless browser).
  - `kit/tests/` pytest suite (includes `test_staging_modes.py`, `test_birthmark_metrics.py`,
    `test_daily_relay_probe.py`, `test_daily_batch.py`, etc. — isolates staging/rembg).
  - `bgremover/tests/` (`test_engine.py`, `test_batch.py`, `test_api.py`, `live_linux.sh`)
    for the standalone Linux/WSL batch app.
  - Eval/loop tools: `kit/tools/e2e/birthmark_eval.py`, `birthmark_loop.py`,
    `guard_gate.py`, `bench_burst.py`, `training_pipeline.py`, `make_gold_report.py`.
- Data/training plumbing: `training_capture.py` (snapshots live data to
  `training/all-photos`), `training_pipeline.py` (daily zips → `training/daily/<date>` +
  gold-set ingest + optional `--stage`/`--evaluate`), `learning.py` (feedback/samples).
- UI flow: `/` Batch Imaging, `/stage` staging board (session part cards, frames,
  eval badges, Orig/retake/glass/transparent/Update main page), `/review` cockpit,
  `/app` APK, `/daily` daily batch endpoints.

Gaps / not present yet:
- **No Dockerfile / container setup**, no GCP provisioning or L4 deployment scripts.
- **GCP/L4 notes are minimal**: only `kit/docs/gold-eval-loop.md` "Cadence and compute
  plan" (efficiency track: after >=95% quality bar, 50-image bursts on one warm L4,
  measure p50/p95 latency + mask equivalence vs CPU; cost guardrail: cached masks/spot,
  keep GPU off until quality + burst plan validated). `gold-set/README.md` notes this
  box has CPU-only onnxruntime (GTX 1060 6 GB present; GPU needs onnxruntime-gpu +
  cuDNN).
- **No model fine-tune/training script**: "training" today = data capture + labelled
  gold/feedback eval loops + aggregate learning, not a trained model. Confirm whether
  "finalize training" means finalize dataset + eval quality, or also fine-tune a model.
- Main-flow batch console requested (per-item cards with image counts, remove item via
  X + confirm before batch submit, upload/relay monitoring, report with failure-mode
  highlighting, manual tags, GetItem metadata per part) is **not built yet**; `/stage`
  covers part of the per-item viewing/publish flow.
- GetItem metadata capture from the main page is not landed yet; the relay probe and
  manifests already carry `sha1` + `sha256` + normalized GetItem fields.

## Coupled prior decisions / eval-loop state (carry forward, do not contradict)

Read these with this plan:
- `DIRECTIVE-E2E-TESTS.md` — real-component E2E is mandatory (`run-tests.ps1 -Full`
  runs `kit/tools/e2e/run_full.py`: real main+stage servers, real rembg, emulator +
  APK, headless browser). Unit/pytest alone is not enough.
- `AGENTS.md` — hard rules: work PC never runs rembg (it OOMs); home PC owns heavy
  compute; repo is PUBLIC (never commit photos, tokens, secrets, `daily-incoming`/
  training media); push after every commit; pull before starting; source of truth is
  `kit/`.
- `checkpoints/birthmark-loop/UPDATE-2026-12-16.md`, `latest.md`, `directives.md`,
  `strategies.md`, `operator-feedback-2026-12-16.md` — latest loop state
  (`feedback-2026-12-16-calib5`): 37-case loop 83.8% pass (31/37), operator label
  agreement 20/21 (95.2%, only miss `new_2026-12-14_0007` subtle inner-rim jagged
  shadow); top failure modes product_damage (5), backdrop_patch (5), closeup_review
  (7), background_objects_remaining (4), edge_shadow_artifact (3), hanger_artifact
  (1); kept strategies S1-S13 (guard skips, prop hull guard, shadow peel, close-up
  keep-original, rim policy, hanger whole-protect, evaluator v2, EXIF preview fix,
  operator-review calibration S10-S12, border-band skip S13). Open stage work:
  jagged shadow peel (0002/0004/0007), erased cover/garment parts (0037, 0040),
  title text protection (0047), hanger partial (`h50_NRR5999__0002`).
- `kit/docs/gold-eval-loop.md` — quality bar >= 95% + full gold guard (441 cases,
  expected modes) with 0 regressions before GPU/faster path or production default
  changes; 50-image L4 burst + mask-equivalence + cost guardrails on the efficiency
  track; `bench_burst.py` scaffold (`--require-gate` refuses until quality+guard pass).
- `kit/docs/pipeline-full-sweep.md` — invariants I1-I11 (unique stage dir, artifacts
  match raw, no shared/moved wrong image, barcode attribution, 5-7 relay capacity,
  sessions sane, relay integrity, no stuck work, trace, staging honest).
- `kit/docs/operator-flow.md`, `kit/docs/testing.md`, `kit/docs/daily-batch.md`.
- `HANDOFF-daily-relay-2026-12-16.md` — daily relay probe + single-photo manifest
  (sha1/sha256 + GetItem fields), `/daily-batch/raw` streaming endpoint (stage service
  0.2.3), phone Test home server / Send test zip (0.5.3), stage_service log inspection.
  The 150-image/validation and GetItem packaging work must reuse that manifest and
  hash scheme (sha1+sha256, part number join, raw GetItem preserved).
- Item-aware staging strategy discussed for the next loop (S14-S18): border-connected
  product rescue in `_wash_backdrop_guard`; prop-removal gating by item type;
  product-integrity rollback to original; metadata-scoped whole-hanger protection;
  rim shadow peel + inner-rim contour metric; metadata/reference-image priors from
  GetItem title/description/category/`Specifications`/pictures. Keep operator priority:
  product_damage > hanger > edge_shadow > backdrop_patch.

### GetItem metadata status (audited 2026-12-16)

No structured GetItem payloads were persisted today. The extension only fetches
GetItem in the page session in memory (target-card condition panel /
`pipeline:analyze-condition`; server `CONDITION_CACHE` is in-memory only). On the work
PC today: `data/sessions/2026-12-16-001/session.json` has 0 cards;
`data/items.json` has 0 populated titles/stationItemIds; `data/part_meta/` empty;
no `/api/analyze-condition` requests in `data/pipeline.log`. `data/learning/feedback.jsonl`
has 31 events today (brighter/other/request/color/focus/background) that mention
titles/descriptions in text, but not raw GetItem schema. Therefore the extension must
persist the full GetItem response per part (server endpoint/local store) before
metadata-aware staging can train/eval on it; capture one raw payload first to lock the
`Specifications` shape.

## Phase 1 — home PC background-remover validation BEFORE Docker/GCP

Run on home PC. Do not run rembg on the work PC.

1. Pull `origin/main` (latest at time of writing: `7ee6230`; stage_service `0.2.3`).
2. Run regression/contract suites:
   ```powershell
   .venv\Scripts\python.exe -m pytest kit\tests -q
   .venv\Scripts\python.exe kit\tools\test_stage_service.py
   .venv\Scripts\python.exe bgremover\tests\test_engine.py
   .venv\Scripts\python.exe bgremover\tests\test_batch.py
   .venv\Scripts\python.exe bgremover\tests\test_api.py
   ```
   Optional full E2E (needs emulator/browser/rembg): `run-tests.ps1 -Full`.
   Optional Linux/WSL bgremover live test: `bash bgremover/tests/live_linux.sh`.
3. Freeze a pre-GCP baseline on home CPU/GTX:
   - Full gold guard (441 non-negative cases, expected modes, max-dim 900, one worker on
     16 GB):
     ```powershell
     .venv\Scripts\python.exe kit\tools\e2e\birthmark_eval.py --dataset gold-set `
       --expected-modes --max-dim 900 --workers 1 `
       --cache .ai\harness\birthmark\maskcache `
       --out .ai\harness\birthmark\pre-gcp-gold-2026-12-16
     .venv\Scripts\python.exe kit\tools\e2e\guard_gate.py `
       --baseline .ai\harness\birthmark\gold-birefnet-2026-12-14\summary.json `
       --candidate .ai\harness\birthmark\pre-gcp-gold-2026-12-16\summary.json `
       --out .ai\harness\birthmark\pre-gcp-gold-2026-12-16\guard_gate.json
     ```
     Record: pass rate, failure-mode counts, product delta, fallbacks, regressions,
     stage hash + model hash.
   - Timing baseline: `bench_burst.py --burst-size 50 --bursts 1` (do not pass
     `--require-gate` unless using a valid >=95% quality summary + guard baseline);
     save `bench.json` p50/p95/mean.
   - Service contract: `/health` version 0.2.3, `/daily-batch/raw`, `/daily-batches`,
     `daily_relay_probe.py --check` + one-photo upload (see
     `HANDOFF-daily-relay-2026-12-16.md`).
4. Build a **frozen 150-image validation set** for local-vs-Docker comparison: stratify
   across glass/transparent, close-ups, hanger apparel, apparel edge, electronics/cords,
   paper/ephemera, cookware, debris/birthmark cases, and a few negatives; save manifest
   with `sha1`/`sha256` + expected mode. Prefer self-contained files under
   `validation/gcp-150/` (or reuse gold-set ids + link/copy).

Exit criteria for Phase 1:
- All unit/contract suites pass; `test_stage_service.py` passes incl. `/daily-batch/raw`.
- Full gold guard runs cleanly with 0 gate regressions vs
  `gold-birefnet-2026-12-14` (or record exact regressions to resolve first); known
  gaps logged (latest feedback checkpoint `feedback-2026-12-16-calib5`: 37-case loop
  83.8% pass, label agreement 20/21 (95.2%); top modes product_damage 5,
  backdrop_patch 5, background_objects 4, closeup_review 7, edge_shadow 3, hanger 1;
  full expanded set not re-run with new metrics; known miss `new_2026-12-14_0007`
  contour/inner-rim shadow).
- 150-image baseline outputs + metrics stored under a tracked/ignored split that
  never commits photos (e.g. local validation set + tracked manifest/hashes only).

## Phase 2 — more eval loops / finalize quality

- Continue the birthmark loop on the operator-labelled feedback set
  (`checkpoints/birthmark-loop/directives.md`; resume with same `--loop-id`) addressing
  highest-impact modes first: product_damage -> hanger -> edge_shadow -> backdrop_patch.
- Carry forward the S10-S13 calibration/eval rules and the retained S1-S9 stage fixes
  from `checkpoints/birthmark-loop/strategies.md`; do not regress the operator-label
  agreement (20/21) or the current pass rate; add every new labeled case to the
  feedback manifest and keep label calibration reported in each checkpoint.
- Re-run full gold guard after each kept strategy; log kept/rejected hypotheses in
  `checkpoints/birthmark-loop/strategies.md`. Re-run the full 992/1075 expanded set
  once the feedback subset is stable; capture label coverage and false positives/negatives.
- Re-run `kit\tools\run-tests.ps1 -Full`, `bgremover/tests/live_linux.sh`, and the
  150-image Docker comparison (Phase 3) after each accepted strategy before advancing
  the quality bar or GPU path.
- Extend with item-aware priors from GetItem (title/description/category/specs +
  reference pictures) once a raw GetItem payload is captured; planned strategies
  S14-S18: border-connected product rescue, prop-removal gating, product-integrity
  rollback to original, metadata-scoped whole-hanger protection, rim shadow peel +
  inner-rim metric. Couple these with the existing feedback loop and operator marking
  UI (tags/failure modes saved to `data/learning/feedback.jsonl` / gold labels).
- Decide/record "training finalized" definition: dataset/manifest completeness and
  eval bar (>=95% pass, 0 guard regressions) vs model fine-tune (would need a new
  training script + GPU environment).

## Phase 3 — Docker + GCP L4

Deployment sketch:
- Build a Linux container (Python 3.11 + kit server stage engine + `stage_service.py`
  + `bgremover` optional), bake `birefnet-general-lite`/u2net model files into the image
  or a mounted model cache; install `onnxruntime-gpu` (CUDA/cuDNN matching the L4
  driver) and verify `CUDAExecutionProvider` is used; keep CPU fallback.
- Same HTTP contract as home stage service (`/health`, `/stage`, `/daily-batch`,
  `/daily-batch/raw`, `/api/logs`) so the phone/work flow does not change; token auth.
- GCP: L4 (g2-standard-* or N1+T4/L4 per quota), Deep Learning VM/COS image or plain
  Ubuntu + NVIDIA driver; container on a persistent/spot instance; firewall only
  Tailscale/VPN/private IP; model + incoming/results on persistent disk; auto-stop
  idle/cost guardrail. Document gcloud commands + IAM/firewall in a new doc (none exist
  yet beyond the efficiency-track note).
- Test: run the frozen 150-image set through the container and compare against the
  local Phase 1 baseline: output SHA/SSIM/pixel diff, mask IoU (if masks exposed),
  metrics deltas, fallback/error counts, p50/p95/mean latency, cost. Acceptance:
  no quality regressions beyond small GPU numerical tolerance; all 150 processed;
  same failure modes; documented latency/cost.
- Then integrate: route work→home queue → GCP batch → results return; keep home CPU
  path as fallback; do not flip production defaults until guard gate passes.

## Phase 4 — main-flow relay/batch UI (work + phone + home + GCP)

Desired flow:
1. Work PC is ingress + live data (`storage/`, `data/items.json`, per-part frames,
   GetItem metadata): camera/daily USB/phone uploads land here; images also relayed
   onward (not only home-side).
2. Work UI staging/batch console: each item (part number) is a card with tucked
   images + count + upload/relay status; per-item X to remove with confirm; live
   monitoring of every image (received / packed / relayed / staged / failed) and per-item
   counts. Nothing removed/submitted without confirmation.
3. Packaging: request manifest per batch with partNumber, image list, sha1/sha256,
   GetItem data (title/description/condition/category/Specifications/reference
   pictures), plus source paths; extension/session capture supplies metadata.
4. Phone relay: operator hits **Batch** on phone when ready; phone pulls the packaged
   batch zip/manifest from work server (`/api/batch/latest.zip` or similar) and posts to
   home (`/daily-batch/raw`), with progress/modal + per-item receipt. Home queues piles
   (status endpoint) and dispatches to GCP L4 Docker batch; results/report/images come
   back to home, then to work (via phone pull or direct relay).
5. Work report/review: per-image eval scores + failure modes (reuse evals.py +
   birthmark metrics), highlight likely edit candidates; allow operator decisions/tags
   (failure category, notes) saved to learning feedback + gold labels; consistent tag
   taxonomy; monitor operator edits in the staging area to feed learning.
6. All images keyed by part number + content hashes, with GetItem metadata attached.

Open decisions:
- Direct work↔home Tailscale link vs phone-only relay (current work PC has no Tailscale).
- Where the batch queue state lives (work server vs home service) and how receipts reconcile.
- Fine-tune a custom model vs keep BiRefNet/U2Net + heuristic stage.
- UI surface: extend `/stage` vs new `/batch` console (probably extend API + new page).

## Immediate next actions for home

1. Run Phase 1 suites + baseline eval + 150-image set creation; report results.
2. Continue eval loops on top failure modes until guard gate passes; report progress.
3. Capture one raw GetItem JSON for `Specifications` schema and hand back key names/sample.
4. Confirm L4 quota/project and write the first Dockerfile + GCP provisioning notes.
