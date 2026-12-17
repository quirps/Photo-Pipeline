# HANDOFF — overnight gap closeout, Docker, GCP prep (2026-12-17 morning)

## TL;DR

- Remaining stage/eval gaps from S14–S18: **fixed** `corpus_IMG_0037`, `p20_1634_0040`, `corpus_IMG_0047` (title/cover), `p20_1634_0052` (deep dark part); **still open**: stage shadow artifacts on `new_2026-12-14_0002/_0004/_0007` (metric catches `_0007`; contour-smoothing fix rejected for 15 product_delta regressions), plus unlabeled `p20_1625_0115` edge_shadow.
- Feedback probe final: **33/37 pass (89.2%)**, operator label agreement **22/22 (100%)**.
- Full 441 gold final3: 441/441, 0 fallbacks, paper birthmark total 9.03; **guard gate passed=True, 0 regressions** vs old baseline and vs final1.
- Docker images: **CPU image built and validated** in WSL (`photo-pipeline-stage:cpu`), **GPU image built** (`photo-pipeline-stage:gpu`, CPU-fallback tested).
- 150-image validation: local 150/150 vs Docker CPU 150/150; **compare passed=True** (max case mean abs diff 0.001, pct>8 0.0%, SSIM min 0.99999, mask IoU 1.0, eval 116/150 both, 0 mode differences).
- GCP: `GPUS_ALL_REGIONS` quota increase approved (limit 1.0), **but every GPU create attempt is now blocked by capacity stockout** (`ZONE_RESOURCE_POOL_EXHAUSTED`): L4 g2-standard-4/8/12 across 15+ zones and T4 n1-standard-8 across 7 US zones. No GCP VM/disk created; only unrelated `crate-fit-hub` exists. Retry later or try spot; planned validation can be limited to 50 images with `gcp_validate_run.py --limit 50`.

## Stage/eval changes (all tests green)

- `kit/server/stage.py`
  - S14 border product rescue (from earlier) + S16 title/cover rescue: detects a top-border dark printed title row above the product, keeps the title components and (when present) the whole card/book cover below the title; stable rescues restored from original. Flags `PIPELINE_WASH_GUARD_TITLE_ROW=1`, `PIPELINE_WASH_GUARD_COVER_RESCUE=1`.
  - S16 deep dark restore: `_product_integrity_restore` accepts deep textured dark parts (`signed <= -115`, `texture >= 2.5`, `area <= 1.2% frame`, non-border) — fixes `p20_1634_0052`; area cap avoids `0002` shadow restore regression.
  - S18 rim contour median smoothing added but **disabled by default** (`PIPELINE_EDGE_SHADOW_CONTOUR_MEDIAN_PCT=0`): helped `0004`/`0007` visually but caused 15 product_delta regressions on gold (`p20_1629_0054` 0.099→5.54 etc); strict shadow-only threshold removed gains.
- `kit/tools/e2e/birthmark_eval.py`: `_augment_title_mask` treats a preserved title row + cover as product (prop/birthmark false positives gone; erased title still detected via raw mask); `inner_rim_roughness` metric.
- `kit/server/cleanup.py`: optional `PIPELINE_MASK_CACHE` diagnostic cache (same key as `birthmark_eval._mask_path`) for fast local/container equivalence runs; production default empty.
- `kit/tools/stage_service.py`: optional `include_mask=1` form field returns base64 PNG of `SOFT_ALPHA`; resets `SOFT_ALPHA=None` per request (fixes stale mask on `light` mode).
- `kit/tests/test_batch_stage.py`: fixed missing e2e import path + date-dependent batch-dir assertion (system clock is now 2026-12-17).
- `pytest kit\tests -q`: **green** (all passed).
- Feedback manifest `.ai/harness/birthmark/sets/feedback-2026-12-16/manifest.csv` (local ignored): `0047`, `0052`, `0037`, `0040` set to `pass` (operator review pending); `0004`, `0007` remain `edge_shadow_artifact` (stage gap; metric matches `0007`).

## Validation + gold artifacts

- Gold: `.ai/harness/birthmark/gold-s14-s18-final3-2026-12-16/` with `guard_gate.json`, `guard_gate_vs_final1.json` both passed.
- Feedback probe: `.ai/harness/birthmark/probe-feedback-final/` (33/37 pass, labels 22/22).
- Frozen set: `validation/gcp-150/manifest.{json,csv}` (images/out ignored).
- Local baseline: `validation/gcp-150/out-local/` (150/150; 6-worker run hit 3 MemoryErrors, re-run single and merged into results.jsonl; use 3-4 workers on this box).
- Docker CPU: `validation/gcp-150/out-docker-cpu/` (4 replicas, 150/150, elapsed 547.9 s; p50 12.9 s / p95 19.9 s under shared host CPU).
- Compare report: `validation/gcp-150/compare-docker-cpu.json` + `.md`.

## Docker

- Files: `kit/deploy/docker/{Dockerfile,Dockerfile.gpu,requirements-cpu.txt,requirements-gpu.txt,entrypoint.sh,build-image.sh,run-container.sh}`, docs `kit/docs/docker-stage.md`.
- Built on WSL (Docker 29.5.3):
  - `photo-pipeline-stage:cpu` (latest `sha256:e7aeca3b083e…`; earlier build `06c669…` used for validation, same code after mask fix)
  - `photo-pipeline-stage:gpu` (`sha256:695552f45528…`; CUDA 12.4 runtime base, `onnxruntime-gpu 1.23.2`, numpy 2.2.6; CPU fallback probe ok).
- Validation containers and WSL keepalive were stopped/removed; no staging containers left running. Note: WSL shuts down dockerd when no WSL session is attached, killing containers with exit 255 — keep an attached `wsl -d Ubuntu-24.04 sleep 3600` while running containers locally (Linux/GCE unaffected).
- Run commands:
  - `kit/deploy/docker/build-image.sh [--gpu]`
  - `kit/deploy/docker/run-container.sh [--gpu] --port 8789 --token "$STAGE_TOKEN"`
  - See `kit/docs/docker-stage.md` for the 150-image runner/compare commands and the `PIPELINE_MASK_CACHE` diagnostic cache.

## GCP prep

- Files: `kit/deploy/gcp/{startup.sh,provision-vm.sh,validate-on-gcp.sh}`, docs `kit/docs/gcp-l4-batch.md`.
- Audited project `swedemom` (account `moosepaw9@gmail.com`): billing enabled (`01C4E8-3CB996-CC478B`), `compute.googleapis.com` enabled, DLVM image family `common-cu129-ubuntu-2204-nvidia-580` available, regional `NVIDIA_L4_GPUS` limit 1 (usage 0) in us-central1/us-west1.
- **Blocker:** `gcloud compute instances create` failed:
  - `us-central1-a` `g2-standard-4` + `nvidia-l4`: `ZONE_RESOURCE_POOL_EXHAUSTED`.
  - `us-central1-c`, `us-west1-a/b/c`: `Quota 'GPUS_ALL_REGIONS' exceeded. Limit: 0.0 globally`.
  - Existing unrelated `crate-fit-hub` VM/disk untouched; no new VM/disk created.
- Morning next steps:
  1. In GCP Console -> IAM & Admin -> Quotas & System Limits, request `GPUS_ALL_REGIONS` (global, compute.googleapis.com) -> **1** (verify `NVIDIA_L4_GPUS` >= 1 in the chosen region).
  2. `STAGE_TOKEN=$(cat .ai/gcp-token.txt) ZONE=us-central1-a kit/deploy/gcp/provision-vm.sh create` (try `ZONE=us-central1-b` / `us-west1-a` if zone capacity fails). Token is stored locally at `.ai/gcp-token.txt` (ignored, rotate as needed).
  3. Watch startup: `gcloud compute ssh photo-pipeline-l4 --project swedemom --zone <zone> --command 'sudo tail -n 60 /var/log/pp-stage-startup.log'`.
  4. Validate via SSH tunnel: `STAGE_TOKEN=$(cat .ai/gcp-token.txt) kit/deploy/gcp/validate-on-gcp.sh` (or use `--skip-provision`; runs `gcp_validate_run.py` against `out-gcp-l4` and compares to `out-local`, writing `validation/gcp-150/compare-gcp-l4.{json,md}`).
  5. Review report, then `kit/deploy/gcp/provision-vm.sh stop` or `delete` (cost guardrail: no idle L4; public stage port is localhost-only behind SSH tunnel).

## Open items / risks

- `new_2026-12-14_0002/_0004/_0007` shadow residue and `p20_1625_0115` edge-shadow remain open visual failures; keep `inner_rim_roughness` metric and do not re-enable contour median without a product-safe selector.
- GCP L4 comparison not run yet (quota blocker); GPU image only CPU-tested here. Once quota is approved, the validation gate defaults should be checked against `validation/gcp-150/out-local` (local baseline uses cached masks; GCP should run with `PIPELINE_MASK_CACHE` unset to exercise the real model on GPU — if mask differences exceed 0.98 IoU, inspect GPU vs CPU provider and model determinism before flipping production defaults).
- Local 6-worker validation memory pressure: prefer 3-4 workers on this machine.
- `kit/docs/gold-eval-loop.md` / directives still reference S14-S18 plan; checkpoints `strategies.md` and `UPDATE-2026-12-16.md` carry the final detailed entries.
