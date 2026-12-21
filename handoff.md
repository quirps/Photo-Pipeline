# Photo Pipeline session handoff (2026-12-21, overnight shadow-matte CNN)

Branch: `feature/shadow-matte-model` (cut from `production` at `1f6a133`, pushed to
`origin/feature/shadow-matte-model`). Previous handoff: `.ai` ignored; see git history /
`HANDOFF-2026-12-19-shadow.md`.

## TL;DR

- Resumed expanded shadow eval (timeboxed 3h): **1,134 / 1,281 done** (1,047 new), 0 errors,
  **336 shadow_residue** in expanded (was 42) -> combined with the 1,755 big set: 2,889 cases,
  **820 shadow_residue**. **147 cases left** (123 in `expanded_daily_2026-12-17`, 24 in 12-18/root).
- Generated synthetic shadow training data from 737 passing clean plates -> **5,159 patches**
  (4,634 train / 525 val; 192px; exact shadow labels).
- Trained a small depthwise U-Net shadow matte (PyTorch CPU 2.16.0+cpu, 143,929 params) 10 epochs
  in ~108 min: **val dice 0.9487 / IoU 0.9025** (best epoch 8) on synthetic val.
- Small held-out golden test (30 cases, final config threshold 0.6, rim band 3%, max peel 0.15):
  **gate NOT passed** - shadow residue 12 -> 11 (1 fixed, 8.3% reduction), 0 control
  regressions, 0 numeric product_damage, inference 0.52s/image, rim median 39.6 -> 33.5.
  **Visually the model still damages dark/grey product edges** (black box `p20_1625_0116`,
  grey box wall `2026-12-17_0377_NMB17086`: white bites) that the numeric product_damage
  check misses. Model is not production-ready; keep `PIPELINE_SHADOW_MODEL` off by default.
- Report (standard review format): `reports/shadow-matte-test-2026-12-20/index.html`,
  served by tracked job `pp-shadow-matte-report` at **http://127.0.0.1:8799/** (test config:
  wipe between Orig / model and Baseline / model).

## What was built (feature branch)

- `kit/server/shadow_model.py`: paper-relative 9-channel features (`compute_features`), small
  U-Net (~144k params), torch/onnx loader, `shadow_prob_map`, and
  `refine_mask_with_shadow_model` (peels predicted shadow comps that touch the silhouette;
  optional rim band `PIPELINE_SHADOW_MODEL_BAND_PCT`, cap `PIPELINE_SHADOW_MODEL_MAX_PEEL`,
  threshold `PIPELINE_SHADOW_MODEL_THRESHOLD`; never peels isolated interior islands).
- `kit/server/stage.py`: env-gated hook. `PIPELINE_SHADOW_MODEL=1` +
  `PIPELINE_SHADOW_MODEL_PATH=<pt|onnx>` refines the u2net mask in `wash_heal_stage` (and
  `wash_stage` when it computes its own mask). Metrics: `wash_shadow_model_*`.
- `kit/tools/shadow_model/`: `synthetic.py` (silhouette + contact/cast/penumbra shadow renderer),
  `dataset.py` (patches from big-set passing plates; golden/commented holdouts excluded by
  sha1+id), `train.py`, `eval_model.py` (mimics stage_set closeup guard; accepts threshold/band/
  cap), `build_report.py` (standard `review_report` builder).
- `kit/tests/test_shadow_model.py` (5 tests; passed with `test_shadow_policy.py` +
  `test_staging_modes.py` = 33 passed).

## Overnight artifacts (`.ai/harness/shadow-matte-2026-12-20/`, gitignored)

- `run.json`, `checkpoint.json`, `events.jsonl`, `logs/` (dataset/train/test/report).
- `dataset/` (X.npy 5159x192x192x3, Y.npy, meta.jsonl, summary.json), `train/best.pt` (epoch 8).
- `test/` results_base/model.jsonl, summary.json, images (final config).
- `sweep/sweep.json`: 12-config sweep (threshold 0.4/0.5/0.6/0.7 x band 0/3/6%):
  lower thresholds peel more but add damage/regressions; 0.6 + band 3% gave the best
  pass count (11 -> 12) with only closeup/black-box damage.
- `montage_0114.png`: visual check of 0114 (closeup, now guarded), p20_1625, 0377, 0673.
- Expanded eval: `.ai/research/shadow-fix-2026-12-20/expanded-set/out/all/results.jsonl`
  (1,134 rows; timebox summary `.ai/harness/shadow-matte-2026-12-20/eval_timebox.json`).

## Key findings for next session

1. **Rim eval still has dark-product false positives.** Golden top failures `p20_1629_0099`,
   `p20_1629_0097`, `new_2026-12-14_0004` (black pan), `corpus_NRC25197__0001` (navy cloth),
   `p20_1629_0004`, `p20_1634_0046`, `corpus_IMG_0082`, `h50_NRR6001__0002` mostly have model
   shadow prob ~0 inside the product mask and barely change. Audit labels before trusting
   shadow-reduction totals (REPORT.md gap #1).
2. **Dark/grey smooth product edges are the failure mode of the synthetic-trained matte.**
   Model confidence is high (0.7-0.9) on dark label/box surfaces -> visible damage. A band +
   threshold + cap reduced but did not remove it. Needed: hard-negative training on dark/grey
   product surfaces (and dark plates), a mask-prior/geometry channel (peel must hug the outer
   silhouette and be thin), and real human-corrected shadow cases for fine-tuning.
3. **What worked:** genuine ground/rim shadow cases improved modestly or passed -
   `2026-12-17_0673_NRC25532` 6.32 -> 2.72 (pass), `p20_1625_0116` 37.3 -> 29.5,
   `2026-12-17_0377_NMB17086` 41.9 -> 37.5; no control regressions; inference 0.52s/image
   (target <=2s met); CPU training is viable (~11 min/epoch for 4,634 patches at 192px).

## Services / jobs (tracked in `.ai/jobs/`)

- Running: `pp-shadow-matte-report` (port 8799, review report server); plus pre-existing
  8787 main server, 8789 stage service, 8795/8796/8797 reports, and an unrelated company
  reports http.server on port 8798 (bound to Tailscale IP; do not reuse 8798).
- Stopped/finished: `shadow-expanded-eval2` (timeboxed, stopped at deadline),
  `shadow-matte-pipeline` (completed all phases), `shadow-model-sweep` (exited),
  `shadow-model-test-final` (exited), `pip-torch-cpu` (installed torch 2.16.0+cpu).

## Next steps (in order)

1. **Finish expanded eval** (147 left): resume with
   `& "C:\Users\Joe\Documents\Playground\AIUniverse\runtime\scripts\start-service.ps1" -Name shadow-expanded-eval2 -Cwd "C:\Users\Joe\Documents\Playground\photo-pipeline" -FilePath "C:\Users\Joe\Documents\Playground\photo-pipeline\.venv\Scripts\python.exe" -ArgumentList "-u","C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\shadow-matte-2026-12-20\eval_timebox.py","--deadline-min","120","--max-new","200"`
   then merge counts with big set (2,889 + 147).
2. **Audit dark-product rim FPs** in the golden report (8796) and store verdicts; add a
   product-material guard to `_boundary_shadow_residual` before re-ranking.
3. **Retrain v2** on `feature/shadow-matte-model`: add hard negatives (dark/grey smooth product
   surfaces, dark plates, synthetic shadow on dark plates), feed the u2net mask prior as an input
   channel (training prior = silhouette U shadow-near-silhouette), and/or restrict peel to a thin
   silhouette-hugging band with an edge-crossing guard. Re-run the 30-case test until
   shadow reduction >=50% with zero visible damage; then operator review via the standard report.
4. **Do not enable `PIPELINE_SHADOW_MODEL` in production** until the gate passes; `PIPELINE_SHADOW_MODEL_BAND_PCT`
   and `PIPELINE_SHADOW_MODEL_MAX_PEEL`/`THRESHOLD` are the tuning knobs if revisited.

## Test / report commands

```powershell
# unit tests
.venv\Scripts\python.exe -m pytest kit\tests\test_shadow_model.py kit\tests\test_shadow_policy.py kit\tests\test_staging_modes.py -q
# rebuild dataset / train / test / report (dataset 5 min, train ~108 min, test ~6 min)
.venv\Scripts\python.exe kit\tools\shadow_model\dataset.py --max-plates 1000 --variants 4
.venv\Scripts\python.exe kit\tools\shadow_model\train.py --dataset .ai\harness\shadow-matte-2026-12-20\dataset --out .ai\harness\shadow-matte-2026-12-20\train --epochs 10 --batch 16 --lr 0.001 --threads 8 --time-limit-min 210
.venv\Scripts\python.exe kit\tools\shadow_model\eval_model.py --model .ai\harness\shadow-matte-2026-12-20\train\best.pt --out .ai\harness\shadow-matte-2026-12-20\test --limit 30 --threshold 0.6 --band-pct 3 --max-peel 0.15
.venv\Scripts\python.exe kit\tools\shadow_model\build_report.py --test-dir .ai\harness\shadow-matte-2026-12-20\test --out reports\shadow-matte-test-2026-12-20
# report server (already running as pp-shadow-matte-report on 8799)
& "C:\Users\Joe\Documents\Playground\AIUniverse\runtime\scripts\start-service.ps1" -Name pp-shadow-matte-report -Cwd "C:\Users\Joe\Documents\Playground\photo-pipeline" -FilePath "C:\Users\Joe\Documents\Playground\photo-pipeline\.venv\Scripts\python.exe" -ArgumentList "kit\tools\e2e\review_report\server.py","--dir","reports\shadow-matte-test-2026-12-20","--port","8799","--bind","0.0.0.0" -Ports 8799 -HealthUrl "http://127.0.0.1:8799/" -HealthTimeoutSeconds 15 -Owner "opencode"
```
