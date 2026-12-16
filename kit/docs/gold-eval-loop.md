# Gold evaluation loop and iteration strategy

## Goal and bar

- **Bar:** every marked failure resolved and quality pass rate >= 95% on the gold set before enabling any faster inference path (GPU/server) or changing production defaults.
- **Current unit of iteration:** marked feedback cases + optional top automatic offenders, evaluated with cached masks (~2-4 s/image).
- **Milestone gate:** full gold guard (`441` non-negative cases, expected modes) must show no regressions in birthmark score, product delta, fallback, hanger, glass, close-up or negative controls.

## Loop algorithm (`kit/tools/e2e/birthmark_loop.py`)

1. **Intake**
   - Pull marked cases/comments from `data/learning/feedback.jsonl` (`part=GOLD-REPORT`) or `/api/feedback`.
   - Optional `--include-top N` adds the worst unmarked paper cases from the baseline summary.
   - Validate every case against `gold-set/manifest.csv` and source file. Missing files go to `state.missing` and the case list continues; they never stall the queue.
2. **Snapshot**
   - Record baseline summary, model, manifest, `stage.py` hash, caps, target list.
   - Per-case results are append-only in `iter-NN/results.jsonl`, written after every case.
   - `checkpoints/birthmark-loop/latest.md` / `latest.json` are refreshed during a run (throttled live progress, last case, elapsed) as well as at iteration end.
3. **Evaluate**
   - Persistent worker process; per-case timeout 120 s, retry 1, wall-clock cap (default 30 min), no-progress stop 180 s.
   - Resume with the same `--loop-id`: completed cases are skipped, missing cases stay recorded, cache masks are reused.
   - Per-case timing is summarized as p50/p95/mean in the checkpoint and iteration summary.
4. **Failure-mode classification (stronger eval)**
   - `birthmark_eval.py` now also reports:
     - `outline_score` / `outline_pct` - introduced dark neutral ring just outside the product mask (grey outline/halo).
     - `prop_count` / `prop_area_pct` / `prop_score` - textured/coloured foreign objects still on the paper backdrop.
     - `hanger_loss_pct` - fraction of thin elongated dark structures (hanger/hook/rail) present in the original that got lightened.
     - `product_detail_loss_pct` / `product_detail_changed_pct` - product detail/feature pixels lifted or changed (localized feature loss).
     - `product_lift_mean` / `product_spot_score` - close-up washout/luminance lift and introduced spots inside the product.
   - Numeric gates add to comment keywords: fallback, product damage (`product_delta_mean >= 2` or detail change >= 10%), birthmark (`>= 5` mode, `> 0.5` minor), outline (`>= 5`), remaining props (`prop_score >= 10`), hanger loss (`>= 15%` on hanger comments/categories), close-up artifacts (`spot_score >= 10`, lift >= 6).
   - Comment keywords: backdrop patch, product damage, background objects remaining, close-up washout, hanger artifact, outline halo, capture unfixable, missing image/eval error.
   - Each case is labeled with one or more modes; summary rolls up count, paper score, product delta, pass rate and next focus.
5. **Change classification**
   - `fixed`, `improved`, `unchanged`, `regressed`, `new` versus baseline/previous iteration; marked comments stay attached and require human verification before being considered closed.
6. **Iterate**
   - Between iterations run `--fix-command` (or land a stage change externally). Next iteration only proceeds if the `stage.py` hash changed; otherwise the loop stops with an explicit reason.
   - Optional `--guard-command` runs the full gold eval after any subset improvement with no regressions; `guard_gate.py` compares it to the baseline and the loop pauses with `guard_regression` if the guard fails.
7. **Stop gates**
   - Target pass rate reached, max iterations, no code change, fix command failed, regression detected, guard regression, wall-clock budget, or no progress. State/checkpoint always written.

## Guard gate (`kit/tools/e2e/guard_gate.py`)

- Compares a candidate `summary.json` against a baseline: missing cases, new fallbacks, paper birthmark-score regressions, product-delta regressions, and stronger-eval regressions (outline/props/detail-loss/spots/hanger).
- Close-up cases are judged on product delta/lift/spots/fallback rather than backdrop birth-mark score.
- Run after every accepted subset fix before changing production defaults:
  ```powershell
  .venv\Scripts\python.exe kit\tools\e2e\birthmark_eval.py --dataset gold-set --expected-modes --max-dim 900 --workers 1 --cache .ai\harness\birthmark\maskcache --out .ai\harness\birthmark\guard-iterN
  .venv\Scripts\python.exe kit\tools\e2e\guard_gate.py --baseline .ai\harness\birthmark\gold-birefnet-2026-12-14\summary.json --candidate .ai\harness\birthmark\guard-iterN\summary.json --out .ai\harness\birthmark\guard-iterN\guard_gate.json --md checkpoints\birthmark-loop\guard-status.md
  ```
- Iteration 1 guard status is recorded in `checkpoints/birthmark-loop/guard-status.md` (1 regression: `p20_1629_0026`; 1 close-up warning).

## Self-evolving strategy

- Each iteration updates a ranked `failure_modes` table and `next_focus` list in the checkpoint.
- Priority = paper score contribution + case count; capture-unfixable and clean-numeric cases are excluded from next focus.
- A mode is only considered closed when the subset improves **and** the full gold guard passes; otherwise revert the change and record the rejected hypothesis in `events.jsonl`.
- Mode history is persisted in `state.json` (`mode_history`, `frozen_modes`). After `--stale-iterations` (default 2) iterations without improvement, the mode is frozen, its cases stay marked, and `next_focus` moves to the next cluster.
- `--allow-regressions` records per-case regressions without stopping; default stops with `regression_detected`.
- Marked cases with comments remain in `failed_cases` even if numeric score goes to zero; they need visual verification in the report.

## Repair brief and session handoff (`kit/tools/e2e/repair_brief.py`)

- Writes `checkpoints/birthmark-loop/repair-brief.md` from the latest checkpoint: ranked failure modes, cases+comments, timing, guard state, directives, hard constraints, and exact resume/guard commands.
- This is the brief a follow-up repair session/agent works from; after landing a fix, rerun the loop (or pass `--fix-command` + `--guard-command` to the loop) and push results.

## Burst benchmark / dynamic-warming scaffold (`kit/tools/e2e/bench_burst.py`)

- Runs deterministic bucket-spread gold subsets in bursts (default 50 images) and reports per-burst and overall p50/p95/mean stage time.
- `--quality-summary` + `--baseline-summary` evaluate the efficacy/guard gate; `--require-gate` refuses to run unless pass rate >= 95% and the guard passes.
- Scaffold only: does not enable GPU or change production defaults. GPU/dynamic-warming trials stay blocked until the guard gate passes.


## Checkpoints and steering

Tracked checkpoint output lives in `checkpoints/birthmark-loop/`:

- `latest.md` — human summary: status, counts, changes, failure-mode table, next focus, cases to verify, missing files.
- `latest.json` — machine-readable copy for scripts.
- `history.md` — one line per loop run.
- `directives.md` — free-form operator direction included in the next checkpoint and loop run.

Steer the loop by:

- Marking cases and adding comments in `http://127.0.0.1:8787/birthmark/`.
- Editing `checkpoints/birthmark-loop/directives.md` with priorities or constraints.
- Re-running the loop with the same `--loop-id` to resume or a new id for a new round.

## Failure modes to watch

| Mode | Signal | Typical fix |
|---|---|---|
| `backdrop_patch` | paper birthmark score; comments "birth mark/ghost/smudge" | wash/heal paper field, mask margin and shadow release |
| `product_damage` | product delta > 2; comments "removed features" | protect mask/features, subject guard, hard gate |
| `background_objects_remaining` | "foreign objects/background not removed" | close-up/wash prop removal with product protection |
| `closeup_washout` | close-up comments "washed out/spots" | cap or skip lightness; preserve fabric luminance |
| `hanger_artifact` | "hanger" comments | whole-hanger preservation policy |
| `outline_halo` | "outline/halo" comments | edge feather/band tuning + outline metric |
| `fallback_used` | fallback flag | inspect mask/paper gate cause; make fallback visible |
| `missing_image` | manifest/source missing | repair data path; skipped safely, never stalls |
| `capture_unfixable` | out-of-focus/blur | exclude from fix loop |

## Cadence and compute plan

- **Subset iterations:** 30-60 min cycles on marked cases + cluster slicing; cached mask evaluation is cheap.
- **Guard runs:** full gold after every accepted subset improvement.
- **Efficiency track:** enable GPU/dynamic warming only after >= 95% quality bar; start with 50-image bursts on one warm L4 GPU, measure p50/p95 latency and mask equivalence against CPU, then scale to larger models if needed.
- **Cost guardrail:** keep batch/evals on cached masks or spot; keep a warm GPU off until the quality bar and burst plan are validated.
- **Pre-GCP validation & Docker/local comparison:** before building the GCP L4 Docker
  batch, run the home pre-GCP baseline + 150-image stratified validation set and
  compare local vs container metrics/latency/cost as specified in
  `HANDOFF-background-remover-gcp-2026-12-16.md`. Reuse the daily/probe manifest
  (`sha1` + `sha256` + GetItem) and `HANDOFF-daily-relay-2026-12-16.md` relay contract.
