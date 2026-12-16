# Gold eval loop checkpoint - feedback-2026-12-15-fix1k

- **Generated:** 2026-12-15T23:25:37.786895+00:00
- **Status:** completed (completed)
- **Iteration:** 1 | **Progress:** 36/36
- **Elapsed:** 118.4s | **Last case:** `new_2026-12-14_0100`
- **Model:** birefnet-general-lite | **Stage hash:** `7eea7d1922ccb5e5`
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

- Count: 36 | ok: 36 | paper score total: 22.84 | product delta total: 2.25
- Changes: fixed=32, improved=2, unchanged=2
- Pass rate: 83.3% (30 / 36 ok cases)
- Timing: p50 2.78s | p95 3.79s | mean 2.67s | elapsed 118.3s
- Strong evals: outline 39.65 | props 160.27 (4 cases) | hanger_loss 5 cases | detail_loss 0.02 | closeup_spot 0.00

### Failure modes

| Failure mode | Cases | Paper score | Product delta | Suggested action |
|---|---:|---:|---:|---|
| `clean_numeric` | 15 | 0.67 | 1.16 | No numeric failure; verify against saved comment if marked. |
| `backdrop_patch` | 7 | 21.42 | 0.51 | Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows. |
| `background_objects_remaining` | 7 | 21.23 | 0.28 | Close-up/wash prop removal: detect and heal foreign objects while protecting product. |
| `closeup_review` | 2 | 0.00 | 0.00 | Human review of close-up result against comment. |
| `closeup_washout` | 2 | 0.38 | 0.04 | Cap or skip lightness on close-ups; preserve dark/textured fabric luminance. |
| `hanger_artifact` | 2 | 0.00 | 0.06 | Whole-hanger preservation policy; never partial wire/hook removal. |
| `product_damage` | 2 | 0.00 | 0.26 | Inspect mask/guard; protect product or feature regions and enforce product_delta gate. |
| `capture_unfixable` | 1 | 0.00 | 0.02 | Out of scope for staging; exclude from fix loop and note in review. |
| `minor_backdrop_mark` | 1 | 0.56 | 0.00 | Low-priority backdrop polish; batch with backdrop_patch fix. |
| `outline_halo` | 1 | 13.70 | 0.01 | Reduce feather/mask edge halo; add outline metric. |

### Next focus

- `backdrop_patch` (7 cases, paper score 21.42): Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows.
- `background_objects_remaining` (7 cases, paper score 21.23): Close-up/wash prop removal: detect and heal foreign objects while protecting product.
- `outline_halo` (1 cases, paper score 13.70): Reduce feather/mask edge halo; add outline metric.
- `closeup_washout` (2 cases, paper score 0.38): Cap or skip lightness on close-ups; preserve dark/textured fabric luminance.
- `closeup_review` (2 cases, paper score 0.00): Human review of close-up result against comment.
- `hanger_artifact` (2 cases, paper score 0.00): Whole-hanger preservation policy; never partial wire/hook removal.
- `product_damage` (2 cases, paper score 0.00): Inspect mask/guard; protect product or feature regions and enforce product_delta gate.
- `minor_backdrop_mark` (1 cases, paper score 0.56): Low-priority backdrop polish; batch with backdrop_patch fix.

### Cases to verify / fix

- `debris_20261206T095830_1000002439` [ok/improved] modes=backdrop_patch,background_objects_remaining score=7.16 prod=0.049 - not sure what happend here
- `h50_NRR5999__0002` [ok/fixed] modes=hanger_artifact score=0.0 prod=0.025 - removing part of hanger
- `h50_NSI9326__0007` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.0 - lotf of foreign objects in background
- `new_2026-12-14_0015` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.083 - birthmark
- `new_2026-12-14_0021` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.161 - birth marks
- `new_2026-12-14_0040` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.156 - birthmark
- `new_2026-12-14_0046` [ok/fixed] modes=closeup_washout score=0.0 prod=0.0 - gets a bit too washed out, need to be careful when lightening, especially close ups
- `new_2026-12-14_0050` [ok/fixed] modes=closeup_review score=0.0 prod=0.0 - some weird spottong on the right, not sure why thats coming in
- `new_2026-12-14_0066` [ok/unchanged] modes=closeup_washout score=0.38 prod=0.042 - grey spots on black dress
- `new_2026-12-14_0099` [ok/fixed] modes=backdrop_patch score=0.0 prod=0.05 - weird marks around the border where shadow was
- `p20_1625_0115` [ok/fixed] modes=background_objects_remaining score=0.37 prod=0.018 - not removing all foregin objects
- `p20_1625_0117` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.064 - obivously not removing any of the background is back
- `p20_1625_0118` [ok/fixed] modes=clean_numeric score=0.0 prod=0.057 - foregin objects again
- `p20_1625_0119` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.07 - background not being removed of foreing objects
- `p20_1629_0008` [ok/fixed] modes=capture_unfixable score=0.0 prod=0.016 - looks a bit out of focus, not much we can do here
- `p20_1629_0041` [ok/improved] modes=backdrop_patch,background_objects_remaining,outline_halo score=13.7 prod=0.008 
- `p20_1629_0082` [ok/fixed] modes=product_damage score=0.0 prod=0.05 - removed features from teh object
- `p20_1634_0052` [ok/fixed] modes=product_damage score=0.0 prod=0.205 - removed features from the object
- `wg_NMZ9085__0001` [ok/unchanged] modes=backdrop_patch,minor_backdrop_mark score=0.56 prod=0.0 - birthmark
- `wg_NRR5999__0002` [ok/fixed] modes=hanger_artifact score=0.0 prod=0.029 - removing part of hanger

## Steering this loop

- Mark cases and add comments in the birthmark report; the loop reads `data/learning/feedback.jsonl` (`part=GOLD-REPORT`).
- Put free-form direction for the next iteration in `checkpoints/birthmark-loop/directives.md` (included in this checkpoint).
- Resume safely with the same `--loop-id`; completed cases are skipped and missing files are recorded.
