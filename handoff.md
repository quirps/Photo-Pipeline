# Photo Pipeline — session handoff (2026-12-17)

Continuation of the S14–S18 / pre-GCP work. Full morning report is in
`HANDOFF-2026-12-17-overnight.md`; this file is the conversation resume point.

## Current state

- Commits pushed to `origin/main`: `b70e6ba` (S14–S18), `117102a` (gap closeout,
  Docker CPU/GPU images, GCP scripts, 150-image comparison).
- **Stage/eval gaps**
  - Fixed: `corpus_IMG_0037`, `p20_1634_0040`, `corpus_IMG_0047`
    (title/cover preserved), `p20_1634_0052` (deep dark part restored).
  - Still open: `new_2026-12-14_0002/_0004/_0007` stage shadow residue and
    `p20_1625_0115` edge shadow. Contour-median smoothing was rejected after 15
    product_delta regressions; leave `PIPELINE_EDGE_SHADOW_CONTOUR_MEDIAN_PCT=0`.
  - Feedback probe final: 33/37 pass (89.2%), operator label agreement 22/22
    (100%). `.ai/harness/birthmark/probe-feedback-final/`.
  - Gold final3 `.ai/harness/birthmark/gold-s14-s18-final3-2026-12-16/`:
    441/441, 0 fallbacks, birthmark total 9.03; guard gate passed=True 0
    regressions vs old baseline and vs final1.
- **Docker**
  - Images built in WSL Docker: `photo-pipeline-stage:cpu` (latest
    `sha256:e7aeca3b083e…`) and `photo-pipeline-stage:gpu`
    (`sha256:695552f45528…`, CUDA 12.4/cuDNN runtime, `onnxruntime-gpu 1.23.2`).
  - 150-image validation (`validation/gcp-150`): local 150/150 vs Docker CPU
    150/150; compare passed=True: 136/150 pixel-identical, max case mean abs
    diff 0.001, pct>8 0.0%, SSIM min 0.99999, mask IoU 1.0, eval pass 116/150
    both sides, 0 failure-mode differences. Reports:
    `validation/gcp-150/compare-docker-cpu.{json,md}`.
  - Validation containers and WSL keepalive were stopped/removed.
- **GCP**
  - Files: `kit/deploy/gcp/{startup.sh,provision-vm.sh,validate-on-gcp.sh}`;
    docs `kit/docs/gcp-l4-batch.md`; local token in ignored `.ai/gcp-token.txt`.
  - Project `swedemom`, billing `01C4E8-3CB996-CC478B`, compute API enabled,
    DLVM image family `common-cu129-ubuntu-2204-nvidia-580` in
    `deeplearning-platform-release`, regional `NVIDIA_L4_GPUS` = 1 in
    us-central1/us-west1, L4 available in us-central1-a/b/c and us-west1-a/b/c.
  - Existing unrelated VM `crate-fit-hub` (us-west1-b, e2-micro) untouched.

## GPU spawning unlock (done this session)

The blocker was **not** the regional L4 quota (it was already 1): the
project-level global quota `GPUS_ALL_REGIONS` was **0.0**.
- Enabled `cloudquotas.googleapis.com` on `swedemom`.
- Queried Cloud Quotas: quota id `GPUS-ALL-REGIONS-per-project` was
  precise and eligible (`isEligible: true`).
- Submitted a quota preference (auto-approved, no console waiting):
  ```powershell
  gcloud quotas preferences create `
    --service=compute.googleapis.com --project=swedemom `
    --quota-id=GPUS-ALL-REGIONS-per-project --preferred-value=1 `
    --preference-id=gpus-all-regions-1 --email=moosepaw9@gmail.com `
    --justification="Single NVIDIA L4 GPU VM for Photo Pipeline background-removal batch validation; one L4 at a time, stopped/deleted after validation."
  ```
- Verified `gcloud compute project-info describe --project swedemom` now shows
  `GPUS_ALL_REGIONS` limit **1.0**, usage 0.0.
- Earlier failed zone attempts (before quota unlock): `us-central1-a`
  `ZONE_RESOURCE_POOL_EXHAUSTED`, others `GPUS_ALL_REGIONS exceeded 0.0`.
  After unlocking, spawn may still need a zone with L4 capacity; try
  `us-central1-a`, then `us-central1-b/c`, then `us-west1-a/b/c`.

## Resume commands (next session)

```powershell
$r = "C:\Users\Joe\Documents\Playground\photo-pipeline"
$tok = Get-Content "$r\.ai\gcp-token.txt" -Raw

# Spawn the L4 VM (startup installs docker/nvidia runtime, builds GPU image, starts service on 127.0.0.1:8789)
& "C:\Program Files\Git\bin\bash.exe" -lc "cd /c/Users/Joe/Documents/Playground/photo-pipeline && STAGE_TOKEN='$tok' ZONE=us-central1-a bash kit/deploy/gcp/provision-vm.sh create"
# if ZONE_RESOURCE_POOL_EXHAUSTED retry with ZONE=us-central1-b / us-central1-c / us-west1-a / us-west1-b / us-west1-c

# Watch startup ready marker
gcloud compute ssh photo-pipeline-l4 --project swedemom --zone us-central1-a --command 'sudo tail -n 80 /var/log/pp-stage-startup.log'

# Run 150-image L4 validation + compare to local baseline (opens SSH tunnel on 18789)
# first: cd repo; run: .venv\Scripts\python.exe kit\tools\e2e\gcp_validate_run.py --out validation\gcp-150\out-local --workers 4
# then:  STAGE_TOKEN=$tok bash kit/deploy/gcp/validate-on-gcp.sh --skip-provision

# Cost guardrail after validation
& "C:\Program Files\Git\bin\bash.exe" -lc "cd /c/Users/Joe/Documents/Playground/photo-pipeline && bash kit/deploy/gcp/provision-vm.sh stop"   # or delete
```

## Decisions / notes for continuation

- Do not re-enable rim contour median smoothing without a product-safe selector.
- Local validation on this machine: use 3–4 workers (6 workers hit transient
  MemoryErrors); local baseline already has 150/150 merged in `out-local`.
- Docker GPU image was CPU-fallback tested only; real CUDA provider check awaits
  the L4 VM. Run GCP validation with `PIPELINE_MASK_CACHE` unset (real model) to
  measure GPU-vs-local mask IoU and latency; target gate defaults in
  `gcp_validate_compare.py` (mask IoU >= 0.98, pixel/SSIM/metric tolerances).
- WSL Docker containers die when WSL has no attached process (`Exited 255`);
  keep `wsl -d Ubuntu-24.04 sleep 3600` attached when running local containers
  (not an issue on GCP Linux).
- `handoff.md` is currently uncommitted; `HANDOFF-2026-12-17-overnight.md` and
  all code/docs/validation manifests are already committed at `117102a`.

## Compute policy (2026-12-18)

- **NO NONLOCAL / CLOUD COMPUTE until the founder explicitly authorizes it.**
  This includes GCP, Azure, AWS, RunPod, Lambda, remote workers, and any
  off-machine upload for validation/staging. Run everything locally. The
  authorization state is recorded in
  `.ai/harness/batch-2026-12-17/run.json` (`compute_policy`,
  `compute_authorized_nonlocal: false`).

## Batch 2026-12-17 meta vs non-meta test (in progress)

- Harness: `.ai/harness/batch-2026-12-17/` (`run_batch_meta_test.py`,
  `run-overnight.ps1`); results `validation/batch-2026-12-17/results/results.jsonl`,
  previews `validation/batch-2026-12-17/report/web/<id>/`.
- 88 items / 725 images; latest pipeline defaults (`birefnet-general-lite`,
  max_dim 900, `wash_heal_stage` + `closeup_guard_stage`), comparing
  `item_meta=<manifest item>` vs `item_meta=None`.
- Memory: one BiRefNet worker needs ~5-11 GB working set / ~17 GB pagefile on
  this 16 GB box. Never run >1 worker. 4 workers OOM'd (ONNX/OpenCV) at 150/725.
  `ProcessPoolExecutor(max_tasks_per_child=6)` deadlocked; use the chunked
  supervisor (one in-process python per 5 images, detached via
  `AIUniverse/runtime/scripts/start-service.ps1` as job `batch-overnight`).
- Progress: 541/725 ok at 2026-12-18 08:56, 184 pending; resumed via the
  supervisor. One prior OpenCV OOM record (`2026-12-17_0147_NMB17064`) was
  retried. Non-pertinent apps (firefox/discord/steam/battlenet/ollama/edge
  webview) were stopped to free RAM.
- No-flag items (both metadata flags false) run a single pass because
  `item_meta` is only read by `_meta_is_text_product` / `_meta_has_hanger`
  gates; flagged items run both passes.
- Still to do after completion: mobile-friendly report
  (`validation/batch-2026-12-17/report/index.html`), failure-mode retrieval,
  per-mode plans of attack and suggestions; serve report locally.
