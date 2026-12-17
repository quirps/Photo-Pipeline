# GCP L4 batch / staging prep

Goal: run the same staging HTTP service on a single NVIDIA L4 GPU VM, validate
the frozen 150-image set against the local baseline, then keep the home CPU/GTX
path as fallback until the comparison gate passes and the operator flips the
relay.

## Project readiness (audited 2026-12-16/17)

- gcloud authenticated account `moosepaw9@gmail.com`, project `swedemom`.
- Billing enabled: `billingAccounts/01C4E8-3CB996-CC478B`.
- `compute.googleapis.com` enabled.
- L4 quota in `us-central1`: `NVIDIA_L4_GPUS` limit 1, usage 0 (preemptible 1
  also available). `us-west1` also shows L4 quota 1.
- L4 accelerator type available in `us-central1-a/b/c` (and `us-west1-a/b/c`).
- Existing VM `crate-fit-hub` (e2-micro, us-west1-b) is unrelated; do not touch.
- Default network `default`; SSH firewall open; no public port for staging.
- Deep Learning VM image family confirmed:
  `common-cu129-ubuntu-2204-nvidia-580` in project
  `deeplearning-platform-release` (CUDA 12.9 + NVIDIA driver 580, Ubuntu 22.04).
- **Quota resolved (2026-12-17 later):** `GPUS_ALL_REGIONS` is now **limit 1.0**
  (usage 0); regional `NVIDIA_L4_GPUS` = 1 and `NVIDIA_T4_GPUS` = 1 everywhere.
  The quota block is gone.
- **New blocker: GPU capacity stockout.** Every create attempt returns
  `ZONE_RESOURCE_POOL_EXHAUSTED`:
  - L4 `g2-standard-4`: us-central1-a/b/c, us-west1-a/b/c, us-east1-b/c/d,
    us-east4-a/c, us-west4-a/c, europe-west1-b/c, europe-west4-a/b/c,
    northamerica-northeast1-b.
  - L4 `g2-standard-8`/`g2-standard-12`: us-central1-a/b, us-east1-b,
    us-west1-a, europe-west4-a.
  - T4 `n1-standard-8`: us-central1-a/b/c/f, us-east1-b, us-west1-a, us-east4-a,
    us-west2-a.
  - No VM or disk was created; only the unrelated `crate-fit-hub` remains.
  - Options: retry later (capacity fluctuates), try spot (`--provisioning-model=SPOT`),
    request GPU capacity/reservation from Google, or run the 50-image validation on
    the local GPU/CPU path in the meantime. For a 50-image run pass `--limit 50` to
    `gcp_validate_run.py` and compare against the 50-case subset (full 150 baseline
    is in `validation/gcp-150/out-local`).

## Files

- `kit/deploy/docker/Dockerfile.gpu` — CUDA/cuDNN runtime + `onnxruntime-gpu` +
  baked BiRefNet model; same `stage_service.py` contract.
- `kit/deploy/gcp/startup.sh` — GCE startup script: installs Docker +
  nvidia-container-toolkit, downloads `birefnet-general-lite.onnx`, clones this
  public repo, builds `photo-pipeline-stage:gpu`, runs it bound to
  `127.0.0.1:8789` with `/opt/pp-data` volume, writes `/opt/pp-ready` when
  healthy.
- `kit/deploy/gcp/provision-vm.sh` — create/status/stop/start/delete the VM.
- `kit/deploy/gcp/validate-on-gcp.sh` — provision (optional), wait for
  `/opt/pp-ready`, open an SSH tunnel, run the 150-image validation runner and
  compare against `validation/gcp-150/out-local`, optionally delete the VM.

## Provision + validate

```bash
# 1. Local baseline (Windows or Linux) — once, uses the shared mask cache
.venv\Scripts\python.exe kit\tools\e2e\gcp_validate_run.py \
  --out validation\gcp-150\out-local --workers 6

# 2. Create the L4 VM (about 1-2 min) and start the startup build (about 5-10 min)
export STAGE_TOKEN="$(openssl rand -hex 24)"   # save this value
kit/deploy/gcp/provision-vm.sh create

# 3. Watch startup
gcloud compute ssh photo-pipeline-l4 --project swedemom --zone us-central1-a \
  --command 'sudo tail -n 60 /var/log/pp-stage-startup.log'

# 4. Tunnel + 150-image validation + compare (the tunnel binds local 18789)
kit/deploy/gcp/validate-on-gcp.sh

# 5. Review
#    validation/gcp-150/out-gcp-l4/summary.json
#    validation/gcp-150/compare-gcp-l4.json/.md

# 6. Cost guardrail: stop or delete when done
kit/deploy/gcp/provision-vm.sh stop      # releases L4/CPU, keeps disk (small charge)
kit/deploy/gcp/provision-vm.sh delete    # removes instance + boot disk
```

The VM binds the container to `127.0.0.1:8789` only; reach it through the SSH
tunnel (or join the VM to Tailscale if the phone/home path needs direct
access). `STAGE_TOKEN` is passed as instance metadata and `X-Stage-Token` to
the service; rotate it if the VM outlives the validation.

## Image / VM defaults

- Instance: `photo-pipeline-l4`, zone `us-central1-a`, `g2-standard-4`
  (4 vCPU, 16 GB, 1× NVIDIA L4), 100 GB pd-balanced boot disk, terminate on
  maintenance, restart on failure.
- Image: `deeplearning-platform-release` family
  `common-cu129-ubuntu-2204-nvidia-580` (NVIDIA driver + CUDA preinstalled).
- Container runs with `--gpus all`; `onnxruntime` should select
  `CUDAExecutionProvider` (it falls back to CPU with a warning if libraries are
  mismatched). Verify GPU use in container logs / `/api/logs` and by latency.
- Model: `birefnet-general-lite.onnx` (224,005,088 bytes, md5
  `4fab47adc4ff364be1713e97b7e66334`) from the rembg release URL, baked into
  the image.

## Acceptance criteria for the L4 comparison

From `HANDOFF-background-remover-gcp-2026-12-16.md`:

- All 150 images processed by the GCP container with zero errors/fallbacks.
- No quality regressions beyond small GPU numerical tolerance:
  - `gcp_validate_compare.py` gate: pixel mean abs diff / pct>8 / SSIM, mask IoU
    >= 0.98, birthmark and product delta tolerances, same failure modes and
    quality-pass count.
  - Same failure modes across the set; any differences listed by case.
- Latency: p50/p95/mean for GCP L4 vs local baseline + home CPU; record cost
  basis (L4 on-demand ~$0.7/hr, exact price from console/billing).
- Stop/delete the VM after validation unless deliberately kept for a batch.

## Preparation results (2026-12-17)

- GPU image build: `kit/deploy/docker/build-image.sh --gpu` (see
  `.ai/jobs/docker-gpu-build.log`) builds `photo-pipeline-stage:gpu` from the
  Deep Learning CUDA base with `onnxruntime-gpu` and the baked BiRefNet model;
  validated at build time on WSL (no GPU attached). Runtime GPU selection still
  needs the L4 VM once quota is approved.
- CPU container equivalence (validation/gcp-150, 150 images, longest side 900,
  shared mask cache):
  - Local baseline: 150/150 ok, 0 errors; clean per-case stage time 1.9-4.1 s
    when run without memory pressure (6-worker run took 654 s with three
    MemoryError retries that were re-run singly and merged; use 3-4 workers).
  - Docker CPU (4 replicas, HTTP `/stage` with `include_mask=1`): 150/150 ok,
    0 errors, elapsed 547.9 s, p50 12.9 s / p95 19.9 s (4 containers sharing
    host CPU).
  - Comparison (`validation/gcp-150/compare-docker-cpu.json/.md`):
    **passed=True**, processed 150/150 both, pixel identical 136/150, max case
    mean abs diff 0.001, max pct>8 0.0%, SSIM mean 1.0 min 0.99999, mask IoU
    mean/min 1.0 (147 mask cases), eval quality pass 116/150 both sides,
    0 failure-mode differences, max eval metric deltas 0.0 (outline 0.01).
- GCP L4 validation not run yet because of the `GPUS_ALL_REGIONS` = 0 quota
  block above; scripts and gate are ready to run the moment quota is approved.

## Security and cost guardrails

- Do not commit photos, tokens or VM IPs; the repo is public.
- Keep the stage port off the public internet; localhost + SSH tunnel or
  Tailscale only.
- Do not leave an L4 GPU VM running idle. `provision-vm.sh stop` releases the
  GPU; `delete` removes the disk. Keep the home CPU patch as fallback and do not
  flip production defaults until the comparison report passes.
- Vision AI (`PIPELINE_STAGE_AI`) is disabled in the container; deterministic
  guards still run. If the AI keep-regions check is wanted on GCP, inject the
  OpenRouter key as a secret/env var, never in the image.
