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
3. **Evaluate**
   - Persistent worker process; per-case timeout 120 s, retry 1, wall-clock cap (default 30 min), no-progress stop 180 s.
   - Resume with the same `--loop-id`: completed cases are skipped, missing cases stay recorded, cache masks are reused.
4. **Failure-mode classification (stronger eval)**
   - Numeric gates: fallback, product damage (`product_delta_mean > 2`), birthmark (`birthmark_score > 0.5` paper, `> 5` high), close-up artifact/review.
   - Comment keywords: backdrop patch, product damage, background objects remaining, close-up washout, hanger artifact, outline halo, capture unfixable, missing image/eval error.
   - Each case is labeled with one or more modes; summary rolls up count, paper score, product delta, pass rate and next focus.
5. **Change classification**
   - `fixed`, `improved`, `unchanged`, `regressed`, `new` versus baseline/previous iteration; marked comments stay attached and require human verification before being considered closed.
6. **Iterate**
   - Between iterations run `--fix-command` (or land a stage change externally). Next iteration only proceeds if the `stage.py` hash changed; otherwise the loop stops with an explicit reason.
7. **Stop gates**
   - Target pass rate reached, max iterations, no code change, fix command failed, regression detected, wall-clock budget, or no progress. State/checkpoint always written.

## Self-evolving strategy

- Each iteration updates a ranked `failure_modes` table and `next_focus` list in the checkpoint.
- Priority = paper score contribution + case count; capture-unfixable and clean-numeric cases are excluded from next focus.
- A mode is only considered closed when the subset improves **and** the full gold guard passes; otherwise revert the change and record the rejected hypothesis in `events.jsonl`.
- After two stale iterations on the same mode, freeze that mode, keep its cases marked, and move to the next cluster.
- Marked cases with comments remain in `failed_cases` even if numeric score goes to zero; they need visual verification in the report.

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
