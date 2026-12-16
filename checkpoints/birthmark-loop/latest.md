# Gold eval loop checkpoint - feedback-2026-12-16-calib3

- **Generated:** 2026-12-16T16:21:45.436173+00:00
- **Status:** completed (completed)
- **Iteration:** 1 | **Progress:** 37/37
- **Elapsed:** 116.1s | **Last case:** `wg_NMZ9085__0001`
- **Model:** birefnet-general-lite | **Stage hash:** `283817a8e97e84c0`
- **Baseline:** `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\birthmark\expanded-overnight-2026-12-15\summary.json`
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

## 2026-12-16 operator review calibration

- Review the expanded-overnight report feedback in `operator-feedback-2026-12-16.md` before any new stage change.
- Report preview orientation must respect EXIF (`ImageOps.exif_transpose`): rotated previews made real successes look like overlaid/stacked images.
- Calibrate metrics against the labeled feedback set first (`sets/feedback-2026-12-16`, `operator_label` column) and report label agreement in every checkpoint.
- Primary false-positive cleanup:
  - close-ups: never raise erasure/product-damage on close-up guards; spot failures need real visible change.
  - outline halo threshold >= 10; low-score (<10) outlines are not failures.
  - props fail only when the scene actually changed (changed_pct_gt8 >= 2) and prop score is meaningful.
  - do not count peeled horizontal neutral shadow strips as erased product parts.
- Primary missed-failure cleanup:
  - product damage: erased attached/cover/title/garment parts must fail as `product_damage` even with small area when strong edge/chroma; large erased foreground patches too.
  - jagged dark shadow nubs along the product base edge are `edge_shadow_artifact` (bottom tight-band high-pass delta), not normal shadow.
- Keep `product_damage` as the single operator-facing label for erased/missing product parts (legacy `product_erasure_mask_miss` detail may stay in metrics).
- Next big test only after the labeled feedback set matches and the targeted loop has no unexplained regressions.

## 2026-12-16 operator answers (autonomous loop)

- `new_2026-12-14_0007` is the same jagged-shadow class as `_0002`/`_0004`; subtle inner-rim nubs should fail too. Treat as a known metric miss until contour/inner-rim detection captures it.
- `corpus_IMG_0047`: the removed top title belongs to the product cover; `product_damage` is the correct primary mode (suppress consequence modes like `backdrop_patch` when border erasure is the cause).
- `corpus_NMB16350__0001`: the bottom table shadow/edge is expected background removal; `background_objects_remaining` is correct and the stage should peel/remove that border band without eating the camera.

## Iteration result

- Count: 37 | ok: 37 | paper score total: 24.21 | product delta total: 2.49
- Changes: unchanged=37
- Pass rate: 81.1% (30 / 37 ok cases)
- Timing: p50 2.42s | p95 3.36s | mean 2.2s | elapsed 116.0s
- Strong evals: outline 71.35 | props 191.54 (3 cases) | hanger_loss 0 cases | detail_loss 0.07 | closeup_spot 1.28

### Failure modes

| Failure mode | Cases | Paper score | Product delta | Suggested action |
|---|---:|---:|---:|---|
| `clean_numeric` | 8 | 6.78 | 0.67 | No numeric failure; verify against saved comment if marked. |
| `closeup_review` | 7 | 0.00 | 0.00 | Human review of close-up result against comment. |
| `backdrop_patch` | 5 | 0.00 | 0.45 | Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows. |
| `background_objects_remaining` | 5 | 0.00 | 0.41 | Close-up/wash prop removal: detect and heal foreign objects while protecting product. |
| `product_damage` | 5 | 17.43 | 0.36 | Inspect mask/guard; protect product or feature regions and enforce product_delta gate. |
| `edge_shadow_artifact` | 3 | 0.00 | 0.32 | Jagged dark shadow nubs remain along the product base edge; remove the edge shadow cleanly without biting the product. |
| `closeup_washout` | 2 | 0.00 | 0.04 | Cap or skip lightness on close-ups; preserve dark/textured fabric luminance. |
| `visual_review` | 2 | 0.00 | 0.19 | No threshold failure matched; inspect image to confirm. |
| `hanger_artifact` | 1 | 0.00 | 0.05 | Whole-hanger preservation policy; never partial wire/hook removal. |

### Operator label calibration

- Matched 20 / 21 (95.2%)
- `new_2026-12-14_0007` expected `edge_shadow_artifact` got passed=True modes=clean_numeric [missed_failure:passed]

### Next focus

- `product_damage` (5 cases, paper score 17.43): Inspect mask/guard; protect product or feature regions and enforce product_delta gate.
- `closeup_review` (7 cases, paper score 0.00): Human review of close-up result against comment.
- `backdrop_patch` (5 cases, paper score 0.00): Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows.
- `background_objects_remaining` (5 cases, paper score 0.00): Close-up/wash prop removal: detect and heal foreign objects while protecting product.
- `edge_shadow_artifact` (3 cases, paper score 0.00): Jagged dark shadow nubs remain along the product base edge; remove the edge shadow cleanly without biting the product.
- `closeup_washout` (2 cases, paper score 0.00): Cap or skip lightness on close-ups; preserve dark/textured fabric luminance.
- `visual_review` (2 cases, paper score 0.00): No threshold failure matched; inspect image to confirm.
- `hanger_artifact` (1 cases, paper score 0.00): Whole-hanger preservation policy; never partial wire/hook removal.

### Cases to verify / fix

- `corpus_IMG_0064` [ok/unchanged] modes=closeup_review score=1.53 prod=0.0
- `corpus_IMG_0071` [ok/unchanged] modes=clean_numeric score=0.0 prod=0.152
- `corpus_IMG_0107` [ok/unchanged] modes=clean_numeric score=0.0 prod=0.153
- `corpus_IMG_0124` [ok/unchanged] modes=closeup_review score=0.0 prod=0.0
- `corpus_IMG_0163` [ok/unchanged] modes=visual_review score=0.0 prod=0.003
- `corpus_NRC25197__0003` [ok/unchanged] modes=clean_numeric score=0.0 prod=0.099
- `corpus_NRC25198__0003` [ok/unchanged] modes=closeup_review score=0.0 prod=0.0
- `corpus_NRC25198__0005` [ok/unchanged] modes=closeup_review score=0.0 prod=0.0
- `corpus_NRC25199__0005` [ok/unchanged] modes=closeup_review score=0.0 prod=0.0
- `corpus_NRC25253__0005` [ok/unchanged] modes=closeup_review score=0.0 prod=0.0
- `corpus_NRR5995__0001` [ok/unchanged] modes=clean_numeric score=0.0 prod=0.096
- `debris_20261206T095830_1000002439` [ok/unchanged] modes=clean_numeric score=6.78 prod=0.049 - not sure what happend here
- `debris_20261206T095830_1000002440` [ok/unchanged] modes=clean_numeric score=0.0 prod=0.033
- `h50_NMB16398__0004` [ok/unchanged] modes=visual_review score=0.0 prod=0.191
- `corpus_NMB16350__0001` [ok/unchanged] modes=background_objects_remaining score=0.0 prod=0.258
- `corpus_IMG_0037` [ok/unchanged] modes=product_damage score=0.0 prod=0.054
- `new_2026-12-14_0004` [ok/unchanged] modes=edge_shadow_artifact score=0.0 prod=0.174
- `new_2026-12-14_0002` [ok/unchanged] modes=edge_shadow_artifact score=0.0 prod=0.133
- `new_2026-12-14_0007` [ok/unchanged] modes=clean_numeric score=0.0 prod=0.026
- `p20_1634_0040` [ok/unchanged] modes=product_damage score=0.0 prod=0.063
- `corpus_IMG_0047` [ok/unchanged] modes=product_damage score=17.43 prod=0.0
- `h50_NRR5999__0002` [ok/unchanged] modes=hanger_artifact score=0.0 prod=0.054 - removing part of hanger
- `h50_NSI9326__0007` [ok/unchanged] modes=background_objects_remaining score=0.0 prod=0.0 - lotf of foreign objects in background
- `new_2026-12-14_0015` [ok/unchanged] modes=backdrop_patch score=0.0 prod=0.083 - birthmark
- `new_2026-12-14_0021` [ok/unchanged] modes=backdrop_patch score=0.0 prod=0.161 - birth marks
- `new_2026-12-14_0040` [ok/unchanged] modes=backdrop_patch score=0.0 prod=0.156 - birthmark
- `new_2026-12-14_0046` [ok/unchanged] modes=closeup_washout score=0.0 prod=0.0 - gets a bit too washed out, need to be careful when lightening, especially close ups
- `new_2026-12-14_0050` [ok/unchanged] modes=closeup_review score=0.0 prod=0.0 - some weird spottong on the right, not sure why thats coming in
- `new_2026-12-14_0066` [ok/unchanged] modes=closeup_washout score=0.0 prod=0.042 - grey spots on black dress
- `new_2026-12-14_0099` [ok/unchanged] modes=backdrop_patch score=0.0 prod=0.051 - weird marks around the border where shadow was
- `p20_1625_0115` [ok/unchanged] modes=background_objects_remaining,edge_shadow_artifact score=0.0 prod=0.018 - not removing all foregin objects
- `p20_1625_0117` [ok/unchanged] modes=background_objects_remaining score=0.0 prod=0.064 - obivously not removing any of the background is back
- `p20_1625_0118` [ok/unchanged] modes=clean_numeric score=0.0 prod=0.057 - foregin objects again
- `p20_1625_0119` [ok/unchanged] modes=background_objects_remaining score=0.0 prod=0.07 - background not being removed of foreing objects
- `p20_1629_0082` [ok/unchanged] modes=product_damage score=0.0 prod=0.05 - removed features from teh object
- `p20_1634_0052` [ok/unchanged] modes=product_damage score=0.0 prod=0.204 - removed features from the object
- `wg_NMZ9085__0001` [ok/unchanged] modes=backdrop_patch score=0.0 prod=0.0 - birthmark

## Steering this loop

- Mark cases and add comments in the birthmark report; the loop reads `data/learning/feedback.jsonl` (`part=GOLD-REPORT`).
- Put free-form direction for the next iteration in `checkpoints/birthmark-loop/directives.md` (included in this checkpoint).
- Resume safely with the same `--loop-id`; completed cases are skipped and missing files are recorded.
