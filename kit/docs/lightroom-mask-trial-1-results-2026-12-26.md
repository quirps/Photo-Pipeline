---
title: Lightroom mask trial-1 results (2026-12-26) + next directions
status: candidate-ready-for-review
run: lightroom-mask-trial-1-2026-12-26
report: http://127.0.0.1:8796/
---

# Lightroom mask trial-1 - results and next directions

## Decision

**Trial-1 candidate is ready for founder review, not promoted.** It fixes 11/11 known
product-damage cases, ships a real object-frequency-adaptive boundary smoother with
soft antialiased edges, separates the base vs candidate label stores, and ran clean on
the 39 pending images. Trial loop stopped on stagnation: the remaining gaps need a
founder policy call (shadows/holes/transparent), more labels, or a stronger
segmentation model, not more threshold tuning.

## Results (123 Lightroom pairs)

| Metric | Base | Trial-1 | Note |
|---|---|---|---|
| Product-damage fails fixed (final FN <= .005) | 2/11 | **11/11** | 0651 residual FN .0029 |
| Base labeled passes changed | - | **0** | FN delta max 1e-5, IoU delta min -5e-5 |
| Policy-adjusted mean IoU | .9669 | **.9693** | excludes 6 whole-frame close-ups where Lightroom deletes product |
| Policy-adjusted mean FN | .0086 | **.0036** | bad_fn (FN > .05) 3 -> 1 |
| Mean contour rms4 | .3837 | **.3582** | pixel stair-stepping |
| Mean waviness rms8 | .7952 | **.7417** | Lightroom binary targets .7721 |
| All-123 mean IoU | .9599 | .9382 | drop is intentional whole-frame policy |

Key case results:

- `corpus_NRC25198__0003`: IoU .567 -> .992 (whole-frame light detector; was fail).
- `2026-12-17_0669_NRC25532`: whole-frame per founder (Lightroom had removed shoe around tag).
- `corpus_IMG_0104`: old blob recovery added a 20% shadow; now IoU .983 (was .721 in old candidate).
- `2026-12-17_0485_NMB17041`: hanger-rack regression removed (.883 -> .923); smoother keeps thin wires.
- `corpus_orphan__20261203T215424634111`: rail removed, IoU .920 -> .985.
- `new_2026-12-14_0094`: candidate already fixes base shadow-removal artifact FN .049 -> .004.
- `2026-12-17_0651_NRC25520`: residual laces sliver FN .0029.

## What changed (tracked code)

- `kit/tools/lightroom/mask_smooth.py`: object-spatial-frequency-adaptive boundary smoother.
  Detail is measured on the *interior* of the object (ignores mask-edge contrast); thin
  structures (< 4.5 px) are protected; multi-scale SDF smoothing sigma 1.0-3.5; soft
  logistic alpha (antialiased edge, no ramp at frame borders).
- `kit/tools/lightroom/mask_rules.py`: whole-frame override (del_score > .65 + light
  full-frame detector), shadow-gated removed-blob recovery, bfl patch base-coverage gate,
  rail removal.
- `kit/tools/lightroom/failure_modes.py`: added `jagged_rms8` waviness, fixed small-contour
  smoothing; base-side damage uses the normalized binary mask.
- `kit/tests/test_lightroom_tools.py`: 13 tests pass.

Rejected hypotheses (documented in the module and harness events): whole-mask spatial
sigma, bfl-disagreement shadow subtraction (removed real product), union/isnet/u2net patch
(lower IoU), shadow cleanup for 0652/0007 (not target-separable).

## Labels + evals

- Base labels: 34 (older). Candidate labels: 11 (2026-12-26 10:52-10:54). Split files:
  `.ai/harness/lightroom-mask-trial-1-2026-12-26/labels/`.
- The trial-1 report has its own `reviews.json` (seeded with the 11 candidate labels);
  base report store untouched.
- Eval calibration is now run per mask version (`out/evals_split.json`). rms4 does not
  separate base from Lightroom (both mean .384); use rms8 waviness and the 1:1 crops.
- Residue taxonomy kept separate: leftover_shadow_fragment, shadow_removal_artifact,
  hard_background_object.

## Pending validation (39 images)

- Ran candidate on all 39 pending with production BiRefNet-lite masks (bria masks not
  generated; needs rembg). 12 changed: 2 whole-frame close-ups (`p20_1629_0094`,
  `p20_1634_0085`), 10 removed_blob. `p20_1629_0012` adds a large dark blob (+0.143 cov):
  review flag. Cards in the same report (filter: Pending validation).

## Major directions for trial-2 (ranked)

1. **Founder review + re-label (decision gate).** Open `http://127.0.0.1:8796/` and judge
   the 11 candidate-labeled cases + 6 residues + unlabelled `0114_NMB17062` (fires the
   light full-frame rule; founder policy says keep whole frame for close-ups). If the
   candidate passes, promote.
2. **Promote into the mask pipeline behind a flag.** Wire `mask_rules.repair_mask` +
   `mask_smooth.adaptive_smooth` into the Lightroom mask provider/production stage
   (candidate -> soft alpha), keeping `heal`/`light` fallbacks. Add a promotion gate that
   requires: 0 base-pass regressions, product-damage FN <= .005, no extra background on
   non-damage cases. Then run E2E per repo rules.
3. **Stronger segmentation model (highest expected gain).** Cached bria/bfl/isnet/u2net
   are exhausted on low-contrast/patterned product. Evaluate BiRefNet full/HR, BRIA RMBG
   v2, or SAM/Matte refinement on the 123 pairs; NRC25198__0003 was only solved by
   geometry and 0057/0652/0007 need better mattes. This is the only path to fixing the
   inside-mask shadow fragments and pale background slivers.
4. **Shadow / hole / transparent policy.** Get an explicit keep/remove rule for: shadows
   under product and between laces (0652, 0007, 0122), shadow-removal artifacts (0002,
   new_0094), glass/transparent holes (0281). Once defined, add labels and an eval class;
   do not optimize shadow removal against these 123 targets, which mix keep/remove.
5. **Complete pending validation with real Lightroom masks.** When the 39 Lightroom
   masks are exported, compare the candidate on them; generate bria masks for the 39
   (rembg) so the bfl patch rule can be tested there too.
6. **Eval v2.** Make the jagged signal rms8 + detail-normalized; keep per-mask-version
   review stores; add hard-negative labels (hanger racks, shadow cases) so the objective
   penalizes extra background, not only FN.

## Key paths / commands

- Report: `reports\lightroom-mask-trial-1-2026-12-26\index.html` (service
  `pp-lightroom-mask-trial-1-report`, port 8796, its own `reviews.json`).
- Harness: `.ai/harness/lightroom-mask-trial-1-2026-12-26/` (summary, final masks/alphas,
  pending, evals, scripts).
- Tests: `.ai\harness\lightroom-mask-iteration3-2026-12-25\.venv\Scripts\python.exe -m pytest kit\tests\test_lightroom_tools.py -q`.
- Re-run pipeline: `finalize_candidate.py` -> `run_pending.py` -> `run_evals.py` -> `build_report.py`.
- Prior handoff: `kit/docs/lightroom-mask-trial-1-handoff-2026-12-26.md`.

## Update 2026-12-27: new founder labels, efficacy + eval status

- Trial-1 label store now has 53 labels: **41 pass, 6 maybe, 5 fail, 1 note** (45 new
  since 2026-12-26 14:00: 36 pass, 3 maybe, 5 fail, 1 note). Candidate page verdicts
  improved substantially; the 5 current fails are:
  - `corpus_NRC25198__0003` "old background showing top right": the whole-frame light
    rule kept a 6.8k px bright paper corner (0.84% frame, gray 212, sat 12).
  - `corpus_NRC25253__0005` "two white blotches at top of shirt": mask (and Lightroom)
    removed 1771 + 3370 px bright regions enclosed by the shirt.
  - `new_2026-12-14_0094`: residual 3217 px light-grey plate chunk; isnet/u2net recover
    100%, bfl 0%.
  - `2026-12-17_0651_NRC25520`: laces sliver 784 px; isnet 66% / u2net 42%.
  - `corpus_NNB5805__0002` "shadow in inner leg": 3633 px extra blob between legs,
    84% already in base (shadow/bounce tint, gray 106 sat 69).
- 6 maybes: `IMG_0104` (top jags), `0652` (lace shadows), `0485` (hanger top jags),
  `0334` (thin 1-3 px side strips missing, eroded indents), `orphan` (rail trace 984 px
  + 1,086 px over-cut at pants), `0670` (shadow vs black boot); `0673` note = same.
- New review-only eval signals in `failure_modes.py`:
  - `white_product_removed` (removed bright low-sat region enclosed >= 0.67 by product,
    area >= 0.18% frame): catches `NRC25253__0005`, 0 pass false flags.
  - `kept_background` (whole-frame mask with a bright smooth paper corner >= 0.3%
    frame): catches `NRC25198__0003`, 0 pass false flags.
  - `jagged_rms8` already added; existing eval over-flags on the 53 labels:
    jagged rms4 23/41 passes, boundary 9/41, shadow 5/41 - needs eval v2 thresholds.
- Eval coverage on the 5 fails: 0094 (nonboundary), 0651 (boundary/jagged),
  NNB5805 (jagged only - shadow miss), NRC25198__0003 (kept_background),
  NRC25253__0005 (white_product_removed). Shadow-vs-dark-product (0670/0673) and
  shadow-in-gap (0652, NNB5805) remain uncovered.
- Background-matcher routing eval: `kit/docs/lightroom-mask-bgmatcher-eval-2026-12-27.md`
  (`kit/tools/lightroom/mode_router.py`, report `http://127.0.0.1:8797/`).
- Added `background_remnant` (smooth neutral region darker than the backdrop, connected to the outside across a very weak edge, 0.2-8% frame; neutral product-dominant items skipped): catches `corpus_NNB5805__0002` inner-leg shadow and `new_2026-12-14_0094`, 0 pass false flags (4 flags/123, 2 unlabelled).
- Previewers refreshed: trial-1 `http://127.0.0.1:8796/` has a "Background-match candidates (23)" chip + badges and the updated eval table (53 candidate labels, new signals); background-matcher showcase `http://127.0.0.1:8797/` now opens on the bg_match showcase (27 items, table with anchors, cutout vs real paper-matched render).
- 2026-12-27 follow-up from founder bg-match showcase review (4 items): router guards added (`mask_misses_product` bg-leak > 45%; `fragmented_white_product`; holes/gaps only justify bg_match on light/transparent products). `0212`, `p20_1629_0109`, `p20_1634_0048` now route `cutout`; `h50_NMB16365__0001` stays `bg_match` with a glass-gradient rendering note. Routes now: pairs 17 bg_match / 96 cutout / 10 whole_frame; no_mask 3 / 12 / 3; pending 4 / 33 / 2. Trial-1 report bg-match chip is 21.
