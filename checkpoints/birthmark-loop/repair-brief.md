# Repair brief - feedback-2026-12-15-strong

- **Iteration:** 1 | **Status:** completed (completed)
- **Pass rate:** 14.7% vs target 0.95%
- **Counts:** 34 cases, 34 ok, changes {'unchanged': 28, 'fixed': 5, 'improved': 1}
- **Timing:** p50 2.58s, p95 3.22s, mean 2.47s, total 104.9s
- **Guard:** passed=None reason=not run
- **Stage hash:** `0b81dd90f79b4f03` | **Model:** birefnet-general-lite

## Operator directives

# Directives for the gold evaluation loop

The loop reads this file and includes it in each checkpoint.

Current direction:

- Iterate on marked failures until the gold quality pass rate is >= 95%.
- Priority order: product damage / removed features -> background objects remaining -> cookware/cables backdrop patches -> close-up washout -> hanger/outline.
- Do not enable GPU, dynamic warming, or production default changes until the full gold guard passes.
- Keep checkpoints updated after every iteration; missing images must never stall a run.

Add new priorities, constraints, or case-specific notes below this line.

## Next focus (ranked)

- `backdrop_patch` (21 cases, paper score 828.55): Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows.
- `background_objects_remaining` (13 cases, paper score 347.53): Close-up/wash prop removal: detect and heal foreign objects while protecting product.
- `outline_halo` (8 cases, paper score 294.31): Reduce feather/mask edge halo; add outline metric.
- `minor_backdrop_mark` (7 cases, paper score 18.41): Low-priority backdrop polish; batch with backdrop_patch fix.
- `product_damage` (4 cases, paper score 1.44): Inspect mask/guard; protect product or feature regions and enforce product_delta gate.
- `hanger_artifact` (2 cases, paper score 8.95): Whole-hanger preservation policy; never partial wire/hook removal.
- `closeup_washout` (2 cases, paper score 0.38): Cap or skip lightness on close-ups; preserve dark/textured fabric luminance.
- `closeup_review` (1 cases, paper score 0.00): Human review of close-up result against comment.

## Failure modes

| Mode | Cases | Paper score | Product delta | Action |
|---|---:|---:|---:|---|
| `backdrop_patch` | 21 | 828.55 | 2.78 | Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows. |
| `background_objects_remaining` | 13 | 347.53 | 5.56 | Close-up/wash prop removal: detect and heal foreign objects while protecting product. |
| `outline_halo` | 8 | 294.31 | 0.59 | Reduce feather/mask edge halo; add outline metric. |
| `minor_backdrop_mark` | 7 | 18.41 | 14.42 | Low-priority backdrop polish; batch with backdrop_patch fix. |
| `product_damage` | 4 | 1.44 | 18.71 | Inspect mask/guard; protect product or feature regions and enforce product_delta gate. |
| `closeup_washout` | 2 | 0.38 | 1.35 | Cap or skip lightness on close-ups; preserve dark/textured fabric luminance. |
| `hanger_artifact` | 2 | 8.95 | 0.02 | Whole-hanger preservation policy; never partial wire/hook removal. |
| `capture_unfixable` | 1 | 31.77 | 0.20 | Out of scope for staging; exclude from fix loop and note in review. |
| `clean_numeric` | 1 | 0.00 | 1.97 | No numeric failure; verify against saved comment if marked. |
| `closeup_review` | 1 | 0.00 | 0.00 | Human review of close-up result against comment. |

## Cases to fix / verify

- `debris_20261206T095830_1000002439` [ok/unchanged] modes=backdrop_patch,background_objects_remaining score=34.89 prod=0.148 - not sure what happend here
- `h50_NRR5999__0002` [ok/unchanged] modes=hanger_artifact,minor_backdrop_mark,outline_halo score=4.45 prod=0.011 - removing part of hanger
- `h50_NSI9326__0007` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.0 - lotf of foreign objects in background
- `new_2026-12-14_0015` [ok/unchanged] modes=backdrop_patch score=121.01 prod=0.0 - birthmark
- `new_2026-12-14_0019` [ok/unchanged] modes=backdrop_patch score=42.48 prod=0.0
- `new_2026-12-14_0021` [ok/unchanged] modes=backdrop_patch,background_objects_remaining,outline_halo score=59.37 prod=0.0 - birth marks
- `new_2026-12-14_0025` [ok/unchanged] modes=backdrop_patch,outline_halo score=46.83 prod=0.033
- `new_2026-12-14_0030` [ok/unchanged] modes=minor_backdrop_mark score=4.5 prod=0.273
- `new_2026-12-14_0040` [ok/unchanged] modes=backdrop_patch,background_objects_remaining,outline_halo score=66.55 prod=0.009 - birthmark
- `new_2026-12-14_0046` [ok/fixed] modes=closeup_washout score=0.0 prod=0.0 - gets a bit too washed out, need to be careful when lightening, especially close ups
- `new_2026-12-14_0050` [ok/improved] modes=closeup_review score=114.33 prod=1.0 - some weird spottong on the right, not sure why thats coming in
- `new_2026-12-14_0066` [ok/unchanged] modes=closeup_washout score=0.38 prod=1.351 - grey spots on black dress
- `new_2026-12-14_0074` [ok/unchanged] modes=backdrop_patch,background_objects_remaining score=23.93 prod=0.036
- `new_2026-12-14_0099` [ok/unchanged] modes=backdrop_patch score=5.74 prod=0.291 - weird marks around the border where shadow was
- `new_2026-12-14_0109` [ok/unchanged] modes=backdrop_patch score=28.14 prod=0.224
- `new_2026-12-14_0112` [ok/unchanged] modes=backdrop_patch score=32.61 prod=0.172
- `new_2026-12-14_0133` [ok/unchanged] modes=backdrop_patch,background_objects_remaining score=29.93 prod=0.003
- `new_2026-12-14_0135` [ok/unchanged] modes=backdrop_patch,background_objects_remaining score=40.28 prod=0.0
- `p20_1625_0115` [ok/unchanged] modes=background_objects_remaining,minor_backdrop_mark score=2.96 prod=0.126 - not removing all foregin objects
- `p20_1625_0117` [ok/fixed] modes=background_objects_remaining,product_damage score=0.0 prod=2.129 - obivously not removing any of the background is back
- `p20_1625_0118` [ok/fixed] modes=clean_numeric score=0.0 prod=1.969 - foregin objects again
- `p20_1625_0119` [ok/fixed] modes=background_objects_remaining,product_damage score=0.0 prod=2.581 - background not being removed of foreing objects
- `p20_1629_0008` [ok/unchanged] modes=backdrop_patch,capture_unfixable score=31.77 prod=0.202 - looks a bit out of focus, not much we can do here
- `p20_1629_0038` [ok/unchanged] modes=backdrop_patch,background_objects_remaining,outline_halo score=26.45 prod=0.504
- `p20_1629_0041` [ok/unchanged] modes=backdrop_patch,background_objects_remaining,outline_halo score=41.61 prod=0.016
- `p20_1629_0066` [ok/unchanged] modes=backdrop_patch score=57.45 prod=0.756
- `p20_1629_0067` [ok/unchanged] modes=backdrop_patch score=37.31 prod=0.358
- `p20_1629_0082` [ok/unchanged] modes=minor_backdrop_mark,product_damage score=0.75 prod=1.233 - removed features from teh object
- `p20_1629_0085` [ok/unchanged] modes=backdrop_patch,outline_halo score=44.55 prod=0.01
- `p20_1629_0092` [ok/unchanged] modes=backdrop_patch,background_objects_remaining score=21.56 prod=0.002
- `p20_1634_0052` [ok/unchanged] modes=minor_backdrop_mark,product_damage score=0.69 prod=12.767 - removed features from the object
- `p20_1634_0084` [ok/unchanged] modes=backdrop_patch score=35.53 prod=0.024
- `wg_NMZ9085__0001` [ok/unchanged] modes=backdrop_patch,minor_backdrop_mark score=0.56 prod=0.0 - birthmark
- `wg_NRR5999__0002` [ok/unchanged] modes=hanger_artifact,minor_backdrop_mark,outline_halo score=4.5 prod=0.011 - removing part of hanger

## Resume / iterate commands

```powershell
# 1) Evaluate the marked subset on the current stage code (resumable, same loop id)
.venv\Scripts\python.exe kit\tools\e2e\birthmark_loop.py --loop-id feedback-2026-12-15-strong --iterations 1

# 2) Full-gold guard gate after a candidate fix (cached masks, ~25 min)
.venv\Scripts\python.exe kit\tools\e2e\birthmark_eval.py --dataset gold-set --expected-modes --max-dim 900 --workers 1 --cache .ai\harness\birthmark\maskcache --out .ai\harness\birthmark\guard-iter2
.venv\Scripts\python.exe kit\tools\e2e\guard_gate.py --baseline .ai\harness\birthmark\gold-birefnet-2026-12-14\summary.json --candidate .ai\harness\birthmark\guard-iter2\summary.json --md checkpoints\birthmark-loop\guard-status.md
```

## Hard constraints

- Do not enable GPU / dynamic warming / production default changes until the full gold guard passes.
- Missing images must be recorded and skipped, never stall the loop.
- A mode is closed only when the subset improves AND the full guard gate passes; otherwise revert and log the rejected hypothesis.
- Every run keeps state in `.ai/harness/birthmark/loop/<loop-id>/` and checkpoints in `checkpoints/birthmark-loop/`.
