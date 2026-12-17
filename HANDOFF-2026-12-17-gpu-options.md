# HANDOFF — GPU options / Azure + GCP blockers (2026-12-17 morning)

## TL;DR

- **No cloud GPU was available tonight.** GCP quota is fixed but all GPU capacity is
  stocked out; Azure is live (Pay-As-You-Go) but GPU quota is 0 and cannot be self-served.
- **50-image GCP/Azure GPU validation is still NOT RUN.** Scripts and local baseline are
  ready (see "Run the 50-image validation").
- Local fallbacks are not viable for GPU validation:
  - Local CPU uncached: **51.4 s / 34.1 s / 29.8 s per image** (3 wash_heal cases, 2 rembg
    threads, empty mask cache). First includes model load. 50 images on 4 workers ≈ 8-10 min
    on this box, but the box OOMs above 4 workers.
  - Local GTX 1060: CUDA EP loads (`onnxruntime-gpu 1.23.2` + CUDA 12.6 + pip
    `nvidia-cudnn-cu12` DLLs) but Conv fails with `CUDNN_FE failure 11` / `err 209 no kernel
    image is available`. This ORT/cuDNN build lacks Pascal (sm_61) kernels; would need an
    older ORT/cuDNN stack. Not usable tonight.
- **Recommended next step:** provision **AWS `g5.xlarge` (A10G)** or **RunPod/Lambda L4**
  (no GCP/Azure stockout, same CUDA 12.4 Docker image), or wait for the Azure support
  ticket. Keep the 50-image run (`--limit 50`) for first pass.

## GCP (project swedemom)

- Quota is no longer the blocker: `GPUS_ALL_REGIONS` limit = **1.0** (usage 0); regional
  `NVIDIA_L4_GPUS` = 1 and `NVIDIA_T4_GPUS` = 1 in all regions.
- Every create attempt returns `ZONE_RESOURCE_POOL_EXHAUSTED`:
  - L4 `g2-standard-4`: us-central1-a/b/c, us-west1-a/b/c, us-east1-b/c/d, us-east4-a/c,
    us-west4-a/c, europe-west1-b/c, europe-west4-a/b/c, northamerica-northeast1-b.
  - L4 `g2-standard-8`/`g2-standard-12`: us-central1-a/b, us-east1-b, us-west1-a,
    europe-west4-a.
  - T4 `n1-standard-8`: us-central1-a/b/c/f, us-east1-b, us-west1-a, us-east4-a, us-west2-a.
- No VM/disk created; only unrelated `crate-fit-hub` exists.
- Retry command: `STAGE_TOKEN=$(cat .ai/gcp-token.txt) ZONE=<zone> kit/deploy/gcp/provision-vm.sh create`

## Azure (subscription "Azure subscription 1", id e98312b1-eb12-4d89-a291-6385ec394c33)

- `az` CLI 2.94.1 installed; logged in as `joecocchi@outlook.com` (tenant Default Directory).
  Subscription is Enabled (upgraded to Pay-As-You-Go). Providers `Microsoft.Compute`,
  `Microsoft.Network`, `Microsoft.Quota` registered.
- **Blocker:** GPU quotas are 0 in eastus2 (and assumed elsewhere): `Standard NCASv3_T4
  Family` (T4), `StandardNVADSA10v5Family` (A10), `StandardNCADSA10v4Family`, A100/H100 all
  limit 0. Only legacy NC/NV (K80/M60) show limit 6.
- Self-serve increase `az quota update --resource-name "Standard NCASv3_T4 Family" --scope
  /subscriptions/e98312b1-eb12-4d89-a291-6385ec394c33/providers/Microsoft.Compute/locations/eastus2
  --limit-object value=4 --resource-type dedicated` fails with
  **`ResourceNotAvailableForOffer`** — new subscriptions need an Azure support ticket for GPU
  quota (usually hours to 1-2 business days).
- Next: open a support ticket (Portal -> Quotas -> Compute -> GPU) requesting:
  - `Standard NCASv3_T4 Family vCPUs` = 4 (or 8) in eastus2 (1× T4, 16 GB)
  - `Standard NVADSA10v5 Family vCPUs` = 12 (1/3 A10) or 36 (full A10 24 GB) in eastus2
  After approval, reuse the GCP startup flow (Ubuntu 22.04 + NVIDIA driver + Docker +
  `nvidia-container-toolkit`, build `kit/deploy/docker/Dockerfile.gpu`, run container on
  127.0.0.1:8789, SSH/local tunnel). No Azure deploy script exists yet.
- No Azure resources were created.

## Other providers (fastest path for GPU tonight)

- **AWS `g5.xlarge`** (1× A10G 24 GB, ~$1/hr on-demand, spot cheaper): Ubuntu 22.04 DLAMI or
  plain Ubuntu + NVIDIA driver + Docker + nvidia-container-toolkit; clone repo; run
  `MODEL_FILE=... bash kit/deploy/docker/build-image.sh --gpu`; `docker run --gpus all -p
  127.0.0.1:8789:8789 -e STAGE_TOKEN=... -e PIPELINE_STAGE_AI=0 photo-pipeline-stage:gpu`;
  SSH-tunnel port 8789; run the 50-image validation below. Same image works unchanged.
- **RunPod / Lambda / CoreWeave L4/A10**: same image; expose port only via tunnel/private.

## Run the 50-image validation (once a GPU host is reachable)

The frozen set is `validation/gcp-150/` (150 images in `images/`, `manifest.json/csv`).
Local baseline is `validation/gcp-150/out-local/` (150/150, cached masks; clean per-case
stage 1.9-4.1 s). `gcp_validate_run.py` supports `--limit 50`; run with `PIPELINE_MASK_CACHE`
**unset** on the remote service so masks are actually computed on GPU (first-seen timing).

```powershell
# on the host with the repo + tunnel to the stage service at 127.0.0.1:18789
.venv\Scripts\python.exe kit\tools\e2e\gcp_validate_run.py `
  --base-url http://127.0.0.1:18789 --token $env:STAGE_TOKEN `
  --out validation\gcp-50\out-gcp-l4 --limit 50 --workers 2 --timeout 180
```

Note: `gcp_validate_compare.py` iterates the full manifest, so build a 50-case subset manifest
(rows with `file` rewritten relative to the subset dir, or symlink/copy `images/`) before
comparing, e.g.:

```powershell
.venv\Scripts\python.exe -c "import json,pathlib; root=pathlib.Path('validation/gcp-150'); m=json.loads((root/'manifest.json').read_text()); imgs=m['images'] if isinstance(m,dict) else m; sub=imgs[:50]; out=pathlib.Path('validation/gcp-50'); out.mkdir(parents=True,exist_ok=True); [r.__setitem__('file','../gcp-150/'+str(r['file']).replace('\\\\','/')) for r in sub]; json.dump({'images':sub} if isinstance(m,dict) else sub, open(out/'manifest.json','w'), indent=1)"
.venv\Scripts\python.exe kit\tools\e2e\gcp_validate_compare.py `
  --manifest validation\gcp-50\manifest.json --local validation\gcp-150\out-local `
  --remote validation\gcp-50\out-gcp-l4 --out validation\gcp-50\compare.json `
  --md validation\gcp-50\compare.md --eval-workers 4
```

## Housekeeping / leftovers

- GCP: no `photo-pipeline-l4` VM; only `crate-fit-hub` running (untouched).
- Azure: no resources created. az login tokens are in the user profile (do not commit).
- Temp probe venv for the GTX experiment: `%TEMP%\opencode\ortgpu-venv` (safe to delete);
  probe script `%TEMP%\opencode\ort_cuda_probe.py`.
- Local listener on **port 8789** (stage service PID 4060, parent 12128, started
  2026-12-16) is still running; kill was access-denied without Administrator. Main pipeline
  server on 8787 is healthy. Kill 8789 from an elevated prompt when convenient:
  `taskkill /PID 4060 /F /T`.
- `git status`: `handoff.md` had a pre-existing unstaged modification (not touched here).
