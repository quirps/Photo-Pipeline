# Gold eval loop checkpoint - feedback-2026-12-15

- **Generated:** 2026-12-15T16:20:15.390083+00:00
- **Status:** completed (completed)
- **Iteration:** 1 | **Progress:** 34/34
- **Model:** birefnet-general-lite | **Stage hash:** `0b81dd90f79b4f03`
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

## Iteration result

- Count: 34 | ok: 34 | paper score total: 846.78 | product delta total: 25.24
- Changes: fixed=5, improved=1, unchanged=28
- Pass rate: 14.7% (5 / 34 ok cases)
- Elapsed: 0.0s

### Failure modes

| Failure mode | Cases | Paper score | Product delta | Suggested action |
|---|---:|---:|---:|---|
| `backdrop_patch` | 20 | 796.78 | 2.58 | Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows. |
| `background_objects_remaining` | 4 | 2.96 | 4.84 | Close-up/wash prop removal: detect and heal foreign objects while protecting product. |
| `closeup_washout` | 2 | 0.38 | 1.35 | Cap or skip lightness on close-ups; preserve dark/textured fabric luminance. |
| `hanger_artifact` | 2 | 8.95 | 0.02 | Whole-hanger preservation policy; never partial wire/hook removal. |
| `product_damage` | 2 | 1.44 | 14.00 | Inspect mask/guard; protect product or feature regions and enforce product_delta gate. |
| `capture_unfixable` | 1 | 31.77 | 0.20 | Out of scope for staging; exclude from fix loop and note in review. |
| `clean_numeric` | 1 | 0.00 | 1.97 | No numeric failure; verify against saved comment if marked. |
| `closeup_artifact` | 1 | 0.00 | 0.00 | Check whether close-up score is a real artifact or metric noise; review image. |
| `minor_backdrop_mark` | 1 | 4.50 | 0.27 | Low-priority backdrop polish; batch with backdrop_patch fix. |

### Next focus

- `backdrop_patch` (20 cases, paper score 796.78): Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows.
- `background_objects_remaining` (4 cases, paper score 2.96): Close-up/wash prop removal: detect and heal foreign objects while protecting product.
- `hanger_artifact` (2 cases, paper score 8.95): Whole-hanger preservation policy; never partial wire/hook removal.
- `product_damage` (2 cases, paper score 1.44): Inspect mask/guard; protect product or feature regions and enforce product_delta gate.
- `closeup_washout` (2 cases, paper score 0.38): Cap or skip lightness on close-ups; preserve dark/textured fabric luminance.
- `minor_backdrop_mark` (1 cases, paper score 4.50): Low-priority backdrop polish; batch with backdrop_patch fix.
- `closeup_artifact` (1 cases, paper score 0.00): Check whether close-up score is a real artifact or metric noise; review image.

### Cases to verify / fix

- `debris_20261206T095830_1000002439` [ok/unchanged] modes=backdrop_patch score=34.89 prod=0.148 - not sure what happend here
- `h50_NRR5999__0002` [ok/unchanged] modes=hanger_artifact score=4.45 prod=0.011 - removing part of hanger
- `h50_NSI9326__0007` [ok/fixed] modes=background_objects_remaining score=0.0 prod=0.0 - lotf of foreign objects in background
- `new_2026-12-14_0015` [ok/unchanged] modes=backdrop_patch score=121.01 prod=0.0 - birthmark
- `new_2026-12-14_0019` [ok/unchanged] modes=backdrop_patch score=42.48 prod=0.0 
- `new_2026-12-14_0021` [ok/unchanged] modes=backdrop_patch score=59.37 prod=0.0 - birth marks
- `new_2026-12-14_0025` [ok/unchanged] modes=backdrop_patch score=46.83 prod=0.033 
- `new_2026-12-14_0030` [ok/unchanged] modes=minor_backdrop_mark score=4.5 prod=0.273 
- `new_2026-12-14_0040` [ok/unchanged] modes=backdrop_patch score=66.55 prod=0.009 - birthmark
- `new_2026-12-14_0046` [ok/fixed] modes=closeup_washout score=0.0 prod=0.0 - gets a bit too washed out, need to be careful when lightening, especially close ups
- `new_2026-12-14_0050` [ok/improved] modes=closeup_artifact score=114.33 prod=1.0 - some weird spottong on the right, not sure why thats coming in
- `new_2026-12-14_0066` [ok/unchanged] modes=closeup_washout score=0.38 prod=1.351 - grey spots on black dress
- `new_2026-12-14_0074` [ok/unchanged] modes=backdrop_patch score=23.93 prod=0.036 
- `new_2026-12-14_0099` [ok/unchanged] modes=backdrop_patch score=5.74 prod=0.291 - weird marks around the border where shadow was
- `new_2026-12-14_0109` [ok/unchanged] modes=backdrop_patch score=28.14 prod=0.224 
- `new_2026-12-14_0112` [ok/unchanged] modes=backdrop_patch score=32.61 prod=0.172 
- `new_2026-12-14_0133` [ok/unchanged] modes=backdrop_patch score=29.93 prod=0.003 
- `new_2026-12-14_0135` [ok/unchanged] modes=backdrop_patch score=40.28 prod=0.0 
- `p20_1625_0115` [ok/unchanged] modes=background_objects_remaining score=2.96 prod=0.126 - not removing all foregin objects
- `p20_1625_0117` [ok/fixed] modes=background_objects_remaining score=0.0 prod=2.129 - obivously not removing any of the background is back
- `p20_1625_0118` [ok/fixed] modes=clean_numeric score=0.0 prod=1.969 - foregin objects again
- `p20_1625_0119` [ok/fixed] modes=background_objects_remaining score=0.0 prod=2.581 - background not being removed of foreing objects
- `p20_1629_0008` [ok/unchanged] modes=capture_unfixable score=31.77 prod=0.202 - looks a bit out of focus, not much we can do here
- `p20_1629_0038` [ok/unchanged] modes=backdrop_patch score=26.45 prod=0.504 
- `p20_1629_0041` [ok/unchanged] modes=backdrop_patch score=41.61 prod=0.016 
- `p20_1629_0066` [ok/unchanged] modes=backdrop_patch score=57.45 prod=0.756 
- `p20_1629_0067` [ok/unchanged] modes=backdrop_patch score=37.31 prod=0.358 
- `p20_1629_0082` [ok/unchanged] modes=product_damage score=0.75 prod=1.233 - removed features from teh object
- `p20_1629_0085` [ok/unchanged] modes=backdrop_patch score=44.55 prod=0.01 
- `p20_1629_0092` [ok/unchanged] modes=backdrop_patch score=21.56 prod=0.002 
- `p20_1634_0052` [ok/unchanged] modes=product_damage score=0.69 prod=12.767 - removed features from the object
- `p20_1634_0084` [ok/unchanged] modes=backdrop_patch score=35.53 prod=0.024 
- `wg_NMZ9085__0001` [ok/unchanged] modes=backdrop_patch score=0.56 prod=0.0 - birthmark
- `wg_NRR5999__0002` [ok/unchanged] modes=hanger_artifact score=4.5 prod=0.011 - removing part of hanger

## Steering this loop

- Mark cases and add comments in the birthmark report; the loop reads `data/learning/feedback.jsonl` (`part=GOLD-REPORT`).
- Put free-form direction for the next iteration in `checkpoints/birthmark-loop/directives.md` (included in this checkpoint).
- Resume safely with the same `--loop-id`; completed cases are skipped and missing files are recorded.
