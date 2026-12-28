---
title: Lightroom mask trial-2 overnight handoff / procedure (2026-12-27)
status: ready-to-run
run: lightroom-mask-trial-2-2026-12-27
previous: kit/docs/lightroom-mask-trial-1-final-handoff-2026-12-27.md
---

# Lightroom mask trial-2 overnight procedure - handoff (written before starting)

## Decision / purpose

Trial-1 is frozen and production defaults are untouched. The next procedure is a
label-free overnight round (trial-2) of candidate fixes + eval v2, validated on a
larger sample (123 Lightroom pairs + 39 pending + 18 Lightroom `no_mask` = 180
items), then a judgment call in the morning on whether to run it for work.

This handoff is written BEFORE the trial-2 work starts so a new session can
initiate or resume the same procedure from this file.

## State at handoff (2026-12-27 evening)

- Trial-1 labels (candidate store): 53 = 41 pass / 6 maybe / 5 fail / 1 note.
  Base store: 45 (older) untouched. Both stores separated.
- Bg-match route reviews: 4 on 8797 (`0212` fail, `0109` fail, `0048` fail,
  `h50_NMB16365__0001` maybe). Router guards + `fill_dark_perforations` added;
  0109 now looks like the original router.
- 123 pairs: policy-adjusted mean IoU .9669 -> .9693, FN .0086 -> .0036;
  11/11 known product-damage cases fixed; base labeled passes unchanged.
- Bg-match routes: pairs 17 bg_match / 96 cutout / 10 whole_frame; no_mask
  3/12/3; pending 4/33/2.
- Code: `kit/tools/lightroom/mask_rules.py` (whole 0.65 + light full-frame,
  shadow-gated blob recovery, bfl patch cov>=.10 gate, rail removal, dark
  perforation fill), `mask_smooth.py` (adaptive soft smoother), `mode_router.py`
  (bg-matcher routing + mask-trust guards), `failure_modes.py` (evals incl.
  white_product_removed, kept_background, background_remnant, jagged rms8).
- Tests: 18 pass. Reports: 8796 trial-1 (162 cards), 8797 bg-match showcase
  (38 cards). Services `pp-lightroom-mask-trial-1-report`,
  `pp-lightroom-mask-bgmatch-report` running.
- Latest commit before trial-2: `a47171f` (pushed main + production).

## Trial-2 procedure (what to do next)

### 1. Candidate round-2 rules (all against existing 123 targets + 53 labels)

Implement in `kit/tools/lightroom/mask_rules.py`, each with tests and a
validation pass over the 123 pairs (gate: 0 base-pass regressions, no new
background on passes):

1. `patch_bright_consensus`: when base is flagged and coverage >= .10, add
   `(isnet & u2net) & ~mask` components adjacent to the mask that are bright
   low-sat (candidate missed product). Evidence: `new_0094` plate notch 3217 px
   gray 197 sat 7 (isnet/u2net recover 100%, bfl 0%); `0651` laces sliver 784 px
   gray 145 sat 8 (isnet 66% / u2net 42%). Sweep gray min / sat max / near radius.
2. `trim_paper_corners` in the `whole_frame_light` branch only: subtract bright
   smooth corner components (gray > 195, sat < 25, smoothed-lap tex < 8, touches
   two adjacent frame borders, area 0.2%-1.5% frame). Evidence:
   `NRC25198__0003` old background top right 6786 px (0.84%), gray 212, sat 12,
   tex 4.9. Watch `NRR5999__0005` (2.3% bright top comp kept by Lightroom) -
   keep area cap or light-branch-only.
3. `release_background_remnants`: subtract the qualifying remnant comps from
   the mask (smooth neutral darker-than-bg, weak boundary, area 0.2-8% frame)
   with a stricter darkness rule (L < bgL - 35) so light product comps are not
   removed. Evidence: `NNB5805__0002` inner-leg shadow 2633 px (L ~111 vs bg
   ~165, boundary grad 4.2); `new_0094` hypothetical comp L 208 vs bg 237 must
   NOT be removed. Validate 0 pass regressions.
4. `fill_white_blotches`: add enclosed bright low-sat removed comps (area >=
   0.18% frame, enclosure >= 0.67) into the mask. Evidence:
   `NRC25253__0005` two white blotches 1771 + 3370 px enclosure .68/.89. Verify
   it fires only on that case across 123 + pending + skipped.
5. `remove_rail` trace extension: grow the selected rail by 2-3 px into dark
   pixels inside the rail band to clear the grey trace (orphan extra 984 px)
   without increasing the over-cut (miss 1086 px). Tune on orphan; verify it
   still fires only on orphan.
6. Model-bound (do NOT force rules): `0670/0673` shadow-vs-black boot,
   `0652` lace-gap shadows, `0334` thin 1-3 px eroded side strips; document as
   open.

### 2. Eval v2 calibration on the 53 candidate labels

- `jagged_boundary`: replace rms4 > .30 flag (over-flags 23/41 passes; Lightroom
  binaries have equal rms4) with detail-aware/rms8 criterion; target <= 2 pass
  flags while keeping 0485/0652/0670/0673-class recall.
- `product_damage_boundary`: currently 9/41 pass flags -> tighten (band_rate /
  coherent largest thresholds) without losing 0485/0652/orphan/0094.
- `leftover_shadow_fragment`: currently 5/41 pass flags (includes whole-frame
  0068) -> skip whole-frame masks, tune color/threshold; keep 0007/IMG_0104.
- Keep `white_product_removed`, `kept_background`, `background_remnant`
  (0 pass false flags each).
- Output precision/recall per signal on the 53 labels into
  `out/evals_split.json`.

### 3. Trial-2 larger sample + morning reports

- New harness dir `.ai/harness/lightroom-mask-trial-2-2026-12-27/` (copy trial-1
  `common.py`, scripts; point at `out/` there). Do not overwrite trial-1 `out/`.
- Run the round-2 candidate on 180 items: 123 pairs + 39 pending (production bfl
  base) + 18 Lightroom `no_mask` (production bfl base). Save binary + soft alpha.
- Build new canonical report `reports/lightroom-mask-trial-2-2026-12-27/index.html`
  served on port **8798** (job `pp-lightroom-mask-trial-2-report`): 180 cards
  (123 pairs candidate vs Lightroom, 39 pending + 18 no_mask candidate vs
  production bfl), 1:1 border crops, prior trial-1 verdicts as read-only badges,
  fresh empty `reviews.json` (new label store for trial-2 masks), evals table +
  routing chip.
- Rebuild bg-match report 8797 with trial-2 masks/pending (preserve its 4
  reviews.json entries); keep 8796 trial-1 report untouched.
- Include a "changed vs trial-1" filter/section so the morning review is short.

### 4. Promotion gate (the judgment input for the work run)

Add `kit/tools/lightroom/promotion_gate.py` + harness run: reads trial-2 masks,
labels, evals, pending; emits PASS/FAIL JSON with:
- 0 base-pass regressions (FN delta max <= 1e-5, IoU delta min >= -1e-4),
- product-damage known set: fixed count and remaining fails each flagged by an
  eval signal,
- pending 39: 0 errors, no rule fires on a case with a prior founder fail
  unless it is one of the addressed items,
- timing/memory summary (per image) and route counts.
Use this gate in the morning before deciding to do the work run.

### 5. Close-out

- Update `kit/docs/lightroom-mask-trial-2-results-2026-12-27.md` (results +
  what to do in the morning), commit + push `main` and `production`, leave both
  report services healthy, write `.ai/jobs` handles in the results doc.

## Commands / paths

- venv: `.ai\harness\lightroom-mask-iteration3-2026-12-25\.venv\Scripts\python.exe`
- tests: `...python.exe -m pytest kit\tests\test_lightroom_tools.py -q`
- trial-1 harness scripts to copy/adapt: `common.py`, `finalize_candidate.py`,
  `run_pending.py`, `run_evals.py`, `bgmatch_eval.py`, `build_report.py`,
  `bgmatch_report.py`, `probe_bgmatch.py`, `diagnose_new_labels.py`.
- Data: bundle `...\lightroom-mask-iteration2-2026-12-24\sonnet_bundle`,
  caches `...\birthmark\maskcache` (bfl), `...\lightroom-mask-recreation-2026-12-23\cache`
  (isnet/u2net), package `C:\PhotoPipeline\lightroom-work\lightroom-ai-masks-2026-12-22`.
- Labels: trial-1 `reports\lightroom-mask-trial-1-2026-12-26\reviews.json` (53),
  bg reviews `reports\lightroom-mask-bgmatch-2026-12-27\reviews.json` (4),
  base `reports\lightroom-mask-2026-12-23\reviews.json` (45). Never pool stores.

## Risks / rollback

- No production defaults changed; all rules stay in trial modules behind tests.
- Work PC must not run rembg/big models (OOM); no photo commits (repo public).
- If a round-2 rule regresses a base pass or adds background on a pass, revert
  that rule and record it in the results doc; trial-1 artifacts remain intact.

## Addendum (executed 2026-12-27 overnight)

Trial-2 completed: gate PASS_WITH_RESIDUALS, 4/5 trial-1 fails fixed, 180-item
sample, reports 8798 (trial-2) and 8797 (bg-match rebuilt, 4 reviews kept).
See `kit/docs/lightroom-mask-trial-2-results-2026-12-27.md`. Nothing promoted.
