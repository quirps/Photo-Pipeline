# Gold eval loop checkpoint - feedback-2026-12-15-fix1g

- **Generated:** 2026-12-15T20:52:54.940125+00:00
- **Status:** completed (completed)
- **Iteration:** 1 | **Progress:** 36/36
- **Elapsed:** 116.9s | **Last case:** `new_2026-12-14_0100`
- **Model:** birefnet-general-lite | **Stage hash:** `95301ec09eefaca9`
- **Baseline:** `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\birthmark\gold-birefnet-2026-12-14\summary.json`
- **Target pass rate:** 95%

## Operator directives

# Directives for the gold evaluation loop

The loop reads this file and includes it in each checkpoint.

Current direction:

- Iterate on marked failures until the gold quality pass rate is >= 95%.
- Priority order: product damage / removed features -> background objects remaining -> cookware/cables backdrop patches -> close-up washout -> hanger/outline.
- Do not enable GPU, dynamic warming, or production default changes until the full gold guard passes.
- Keep checkpoints updated after every iteration; missing images must never stall a run.

Add new priorities, constraints, or case-specific notes below this line.

- Target sets stay small: the marked feedback cases plus a few controls, never
  more than 50 tags; use fewer (5-15) when testing one specific failure mode.
- Keep a variety of failure modes in the set; rotate strategy hypotheses every
  iteration and log them in `strategies.md` (kept / rejected / evidence).
- Never count a score win that deletes a product part the rembg mask missed;
  check `product_delta_mean` blind spots visually on changed cases.
- Run the full 441-case gold guard only when keeping a strategy, not per probe.

## Iteration result

- Count: 36 | ok: 36 | paper score total: 51.51 | product delta total: 2.3
- Changes: fixed=29, improved=3, unchanged=4
- Pass rate: 80.6% (29 / 36 ok cases)
- Timing: p50 2.8s | p95 3.78s | mean 2.64s | elapsed 116.9s
- Strong evals: outline 57.36 | props 136.04 (3 cases) | hanger_loss 5 cases | detail_loss 0.02 | closeup_spot 0.00

### Failure modes

| Failure mode | Cases | Paper score | Product delta | Suggested action |
|---|---:|---:|---:|---|
| `clean_numeric` | 14 | 0.67 | 1.12 | No numeric failure; verify against saved comment if marked. |
| `backdrop_patch` | 7 | 40.31 | 0.51 | Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows. |
| `background_objects_remaining` | 6 | 12.45 | 0.27 | Close-up/wash prop removal: detect and heal foreign objects while protecting product. |
| `minor_backdrop_mark` | 4 | 10.34 | 0.15 | Low-priority backdrop polish; batch with backdrop_patch fix. |
| `closeup_review` | 2 | 0.00 | 0.00 | Human review of close-up result against comment. |
| `closeup_washout` | 2 | 0.38 | 0.04 | Cap or skip lightness on close-ups; preserve dark/textured fabric luminance. |
| `hanger_artifact` | 2 | 8.94 | 0.11 | Whole-hanger preservation policy; never partial wire/hook removal. |
| `outline_halo` | 2 | 8.94 | 0.11 | Reduce feather/mask edge halo; add outline metric. |
| `product_damage` | 2 | 0.00 | 0.26 | Inspect mask/guard; protect product or feature regions and enforce product_delta gate. |
| `capture_unfixable` | 1 | 0.00 | 0.02 | Out of scope for staging; exclude from fix loop and note in review. |

### Next focus

- `backdrop_patch` (7 cases, paper score 40.31): Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows.
- `background_objects_remaining` (6 cases, paper score 12.45): Close-up/wash prop removal: detect and heal foreign objects while protecting product.
- `minor_backdrop_mark` (4 cases, paper score 10.34): Low-priority backdrop polish; batch with backdrop_patch fix.
- `hanger_artifact` (2 cases, paper score 8.94): Whole-hanger preservation policy; never partial wire/hook removal.
- `outline_halo` (2 cases, paper score 8.94): Reduce feather/mask edge halo; add outline metric.
- `closeup_washout` (2 cases, paper score 0.38): Cap or skip lightness on close-ups; preserve dark/textured fabric luminance.
- `closeup_review` (2 cases, paper score 0.00): Human review of close-up result against comment.
- `product_damage` (2 cases, paper score 0.00): Inspect mask/guard; protect product or feature regions and enforce product_delta gate.

### Cases to verify / fix

- `debris_20261206T095830_1000002439` [ok/improved] modes=backdrop_patch,background_objects_remaining score=12.08 prod=0.049 - not sure what happend here
- `h50_NRR5999__0002` [ok/unchanged] modes=hanger_artifact,minor_backdrop_mark,outline_halo score=4.44 prod=0.056 - removing part of hanger
- `h50_NSI9326__0007` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.0 - lotf of foreign objects in background
- `new_2026-12-14_0015` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.083 - birthmark
- `new_2026-12-14_0021` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.161 - birth marks
- `new_2026-12-14_0040` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.156 - birthmark
- `new_2026-12-14_0046` [ok/fixed] modes=closeup_washout score=0.0 prod=0.0 - gets a bit too washed out, need to be careful when lightening, especially close ups
- `new_2026-12-14_0050` [ok/fixed] modes=closeup_review score=0.0 prod=0.0 - some weird spottong on the right, not sure why thats coming in
- `new_2026-12-14_0066` [ok/unchanged] modes=closeup_washout score=0.38 prod=0.042 - grey spots on black dress
- `new_2026-12-14_0099` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.051 - weird marks around the border where shadow was
- `p20_1625_0115` [ok/fixed] modes=background_objects_remaining score=0.37 prod=0.018 - not removing all foregin objects
- `p20_1625_0117` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.064 - obivously not removing any of the background is back
- `p20_1625_0118` [ok/fixed] modes=clean_numeric score=0.0 prod=0.057 - foregin objects again
- `p20_1625_0119` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.07 - background not being removed of foreing objects
- `p20_1629_0008` [ok/fixed] modes=capture_unfixable score=0.0 prod=0.016 - looks a bit out of focus, not much we can do here
- `p20_1629_0026` [ok/improved] modes=minor_backdrop_mark score=0.84 prod=0.04 
- `p20_1629_0041` [ok/improved] modes=backdrop_patch score=27.67 prod=0.007 
- `p20_1629_0082` [ok/fixed] modes=product_damage score=0.0 prod=0.05 - removed features from teh object
- `p20_1634_0052` [ok/fixed] modes=product_damage score=0.0 prod=0.205 - removed features from the object
- `wg_NMZ9085__0001` [ok/unchanged] modes=backdrop_patch,minor_backdrop_mark score=0.56 prod=0.0 - birthmark
- `wg_NRR5999__0002` [ok/unchanged] modes=hanger_artifact,minor_backdrop_mark,outline_halo score=4.5 prod=0.052 - removing part of hanger

## Steering this loop

- Mark cases and add comments in the birthmark report; the loop reads `data/learning/feedback.jsonl` (`part=GOLD-REPORT`).
- Put free-form direction for the next iteration in `checkpoints/birthmark-loop/directives.md` (included in this checkpoint).
- Resume safely with the same `--loop-id`; completed cases are skipped and missing files are recorded.
