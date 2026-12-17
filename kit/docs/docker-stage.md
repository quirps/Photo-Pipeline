# Docker staging service

Container packaging for `kit/tools/stage_service.py` so the same HTTP contract
(`/health`, `/stage`, `/daily-batch`, `/daily-batch/raw`, `/daily-batches`,
`/api/logs`) runs on a second machine or a GCP L4 VM.

## Images

- `kit/deploy/docker/Dockerfile` — CPU image (`python:3.11-slim`, `rembg[cpu]`,
  `onnxruntime` CPU). Used for local/WSL equivalence checks.
- `kit/deploy/docker/Dockerfile.gpu` — GPU image based on
  `nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04` with Python 3.10 and
  `onnxruntime-gpu`. Used on GCP L4 (`--gpus all`).
- The BiRefNet model (`birefnet-general-lite.onnx`, ~224 MB) is baked into the
  image at `/models/models/birefnet-general-lite/birefnet-general-lite.onnx`
  with `REMBG_HOME=/models`.
- `PIPELINE_STAGE_AI=0` by default inside the container (no OpenRouter key);
  deterministic guards run unchanged.
- The container binds `0.0.0.0:8789` inside Docker; publish it to localhost only
  (`-p 127.0.0.1:8789:8789`) and reach it through an SSH tunnel or private
  network (Tailscale). Set `STAGE_TOKEN` so `/stage`, `/daily-batch*` require
  `X-Stage-Token`.

## Build

Run on Linux/WSL or the GPU VM (model path defaults to
`~/.rembg/models/birefnet-general-lite/birefnet-general-lite.onnx`, then the
Windows user path when running under WSL):

```bash
kit/deploy/docker/build-image.sh              # photo-pipeline-stage:cpu
kit/deploy/docker/build-image.sh --gpu        # photo-pipeline-stage:gpu
# or: MODEL_FILE=/path/birefnet-general-lite.onnx kit/deploy/docker/build-image.sh --gpu
```

The build script stages a clean context (`kit/server`, `kit/tools`, model,
Dockerfile) in a temp dir so photos, traces and local caches never enter the
image.

## Run

```bash
# CPU, local/WSL
kit/deploy/docker/run-container.sh --port 8789 --token "$STAGE_TOKEN"

# GPU VM
kit/deploy/docker/run-container.sh --gpu --port 8789 --token "$STAGE_TOKEN"

curl -fsS http://127.0.0.1:8789/health
```

Container data (logs/trace/daily incoming) lives under `/data` (mount a named
volume or host directory). The first `/stage` request warms the model; on CPU
BiRefNet inference takes ~70 s/image (use the mask cache for equivalence
tests); on L4 it is seconds or less.

## Validation (150-image local vs container)

The frozen set is `validation/gcp-150/` (manifest + hashes tracked; images and
outputs ignored). Both local baseline and container validation use the same
pre-resized inputs (longest side 900) and the shared mask cache so the run is
about the stage engine, not model download or CPU inference time:

1. Run the local in-process baseline (uses `PIPELINE_MASK_CACHE`):

```powershell
.venv\Scripts\python.exe kit\tools\e2e\gcp_validate_run.py `
  --out validation\gcp-150\out-local --workers 6
```

2. Start one or more CPU containers with the mask cache mounted:

```bash
docker run -d --name pp-val-1 -p 8789:8789 \
  -v pp-data:/data \
  -v /mnt/c/Users/Joe/Documents/Playground/photo-pipeline/.ai/harness/birthmark/maskcache:/maskcache:ro \
  -e STAGE_TOKEN=... -e PIPELINE_MASK_CACHE=/maskcache photo-pipeline-stage:cpu
# optional replicas on 8790..8792 for parallel HTTP validation
```

3. Run the HTTP validation and compare:

```powershell
.venv\Scripts\python.exe kit\tools\e2e\gcp_validate_run.py `
  --base-url http://127.0.0.1:8789 --token ... `
  --out validation\gcp-150\out-docker-cpu --workers 2
.venv\Scripts\python.exe kit\tools\e2e\gcp_validate_compare.py `
  --local validation\gcp-150\out-local `
  --remote validation\gcp-150\out-docker-cpu `
  --out validation\gcp-150\compare-docker-cpu.json `
  --md validation\gcp-150\compare-docker-cpu.md
```

The runner sends PNG bytes and requests `include_mask=1`; the compare report
covers processed counts, pixel diff/SSIM, mask IoU, stage metric deltas,
birthmark/product-delta/quality-pass deltas, failure-mode differences, and
latency p50/p95.

Recorded 2026-12-17 run (`validation/gcp-150/compare-docker-cpu.md`):

- local baseline 150/150; Docker CPU 4-replica HTTP 150/150 (0 errors).
- compare passed=True: 136/150 pixel-identical, max case mean abs diff 0.001,
  max pct pixels diff>8 0.0%, SSIM min 0.99999, mask IoU 1.0 (147 mask cases),
  eval quality pass 116/150 on both sides, 0 failure-mode differences, max eval
  metric delta 0.0 (outline 0.01).
- Latency: local p50 17.6 s / p95 37.8 s (6-worker memory-pressured run; clean
  single-case stage time was 1.9-4.1 s and 3-4 workers is recommended); Docker
  CPU 4 replicas p50 12.9 s / p95 19.9 s. Container on WSL needed a keepalive
  shell so WSL idle shutdown did not kill dockerd; on Linux/GCE this is not an
  issue. `/stage` with mode `light`/`lightness` does not compute a mask, so the
  service resets `SOFT_ALPHA` per request and omits `mask` in that case; the
  compare script falls back to the cached neural mask for evaluation.

## Notes

- The container image does not include `bgremover` (standalone UI) or photos.
- `PIPELINE_MASK_CACHE` is an optional diagnostic cache keyed like
  `birthmark_eval._mask_path` (model + max dim + threshold + shape + pixels).
  Leave it unset in production so the model runs normally.
- The `include_mask` form field on `/stage` is optional and returns a base64 PNG
  of the last neural mask (`SOFT_ALPHA`) for GPU-vs-CPU mask equivalence checks.
- On WSL, keep the distro alive while containers run (a background
  `wsl -d Ubuntu-24.04 sleep 3600` or an attached shell); WSL idle shutdown
  stops containers and leaves them in `Exited (255)`.
