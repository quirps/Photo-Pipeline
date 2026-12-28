---
title: Lightroom mask trial-2 results (overnight 2026-12-27, ready for the 2026-12-28 workday)
status: gate-pass-with-residuals (nothing promoted)
run: lightroom-mask-trial-2-2026-12-27
reports:
  trial2: http://127.0.0.1:8798/
  bgmatch: http://127.0.0.1:8797/
  trial1: http://127.0.0.1:8796/
---

# Lightroom mask trial-2 results - overnight round-2

## Decision

Trial-2 candidate is ready for the morning judgment call on the work run:
**gate = PASS_WITH_RESIDUALS** (2 accepted residuals, below eval resolution).
4 of 5 trial-1 fails fixed, 0 base-pass regressions, 180-item sample, eval v2
false flags cut sharply. Nothing promoted; production defaults untouched.

## Round-2 rules (all fired only on their target case across 123 pairs)

| Rule | Case | Before -> after |
|---|---|---|
| `bright_consensus_patch` (isnet & u2net, bright low-sat, area 0.2-1% frame, adjacent, flagged) | `new_2026-12-14_0094` | FN .0045 -> 0, IoU .994 -> .999 |
| `trim_paper_corners` (whole_frame_light branch, bright smooth corner 0.2-1.5% frame) | `corpus_NRC25198__0003` | IoU .992 -> .999 (old background corner removed) |
| `white_blotches_filled` (enclosed bright low-sat removed comps >= 0.18% frame, enclosure >= .67, flagged) | `corpus_NRC25253__0005` | FN .0003 -> .0002; two white blotches restored (intentionally > Lightroom, which also missed them) |
| `release_background_remnants` (smooth mid-dark neutral shadow inside mask across weak boundary, flagged, gray 70-200) | `corpus_NNB5805__0002` | extra .0092 -> .0051, IoU .966 -> .980 (inner-leg shadow released) |

Guardrails learned during the overnight run:
- Remnant release and white-blotch fill are gated to eval-flagged cases only
  (otherwise the dark router `p20_1629_0109` lost 6.4% of its mask as a "remnant"
  and white-blotch fill fired on 8 pending masks).
- Paper-corner trim is light-full-frame-branch only and area-capped <= 1.5%
  frame (avoids NRR5999's 2.3% top comp that Lightroom keeps).
- Rail trace extension was tested and dropped: growing the rail by 2-5 px
  reduced extra 984 -> 700 but increased miss 1086 -> 1413, IoU flat (.9874 vs .9876).

## Metrics (trial-2 vs trial-1, 123 pairs)

- Base-pass preservation: max FN delta 1e-5, min IoU delta -5e-5 (17 base passes).
- Policy-adjusted mean IoU .9669 (base) -> .9694; mean FN .0086 -> .0036.
- Waviness rms8 .795 -> .742; rms4 .384 -> .358.
- Changed masks vs trial-1: exactly 4 pairs (.73%, .67%, .40%, .33% frame) = the 4 fixed cases.
- Pending 39 (trial-2): 13 changed (2 whole-frame close-ups, 10 removed_blob, 1 perforations_filled on 0109); 0 errors. 0109 unchanged from the founder-reviewed fix (cov .698, vents intact).
- Lightroom `no_mask` 18: 7 changed (2 whole-frame close-ups, 5 removed_blob).

## Eval v2 (calibrated on the 53 trial-1 labels with trial-2 masks)

- `jagged_boundary` now flags on `rms8 > 1.0` (rms4 kept as info): pass false
  flags 23 -> 4/41.
- `product_damage_boundary`: thresholds 0.006 / (0.003 & coherent 0.05%): 9 -> 5 pass flags.
- `leftover_shadow_fragment`: skips whole-frame masks, blob floor 0.1%: 5 -> 2 pass flags.
- `white_product_removed`: requires texture >= 8 (smooth paper corners are not
  white blotches) -> 0 false flags after NRC25253 fix.
- `kept_background`: requires the corner to be inside the mask -> 0 false flags
  after NRC25198 trim.
- `hole_policy`: min hole count 40 (drops the cable-bundle false flag).
- Signals still available: `background_remnant` (0 pass flags), nonboundary (1 pass flag).

## Promotion gate output (`out/promotion_gate.json`)

- gate: **PASS_WITH_RESIDUALS**
- base_pass_preservation: pass (17 passes, worst IoU delta -5e-5)
- pass_false_flags: nonboundary 1, boundary 5, shadow 2, jagged 4, white_blotch 0, kept_bg 0, remnant 0, hole 0
- addressed (fixed) fails: new_0094, NRC25198__0003, NRC25253__0005, NNB5805__0002
- accepted residuals (unflagged, below eval resolution): 0651 laces sliver (fail, FN .0029), 0334 thin side strips (maybe)
- budget: 177 ms/item incl. eval scoring -> projected 150-item batch ~27 s compute (excludes render/rembg)
- pending: 39, 0 errors, 13 changed; changed vs trial-1: 4

## Morning review (short)

1. Open **http://127.0.0.1:8798/** (trial-2, 180 cards). Filter **Round-2 fixed (4)**:
   `new_2026-12-14_0094`, `corpus_NRC25198__0003`, `corpus_NRC25253__0005`,
   `corpus_NNB5805__0002` - use the *Trial-1 / Trial-2* button to see the change.
   Note NRC25253 now keeps the two white areas (above Lightroom): confirm they
   are product.
2. Check **Still open (7)**: 0651 (fail), 0334, 0485, 0652, 0670, IMG_0104,
   orphan. 0651/0334 are the accepted residuals in the gate.
3. Skim pending (39) and no_mask (18) cards (candidate vs production bfl).
4. Open **http://127.0.0.1:8797/** (bg-match showcase rebuilt with trial-2 masks;
   your 4 route reviews preserved).
5. Judgment call: if the 4 fixed cards look right, promote behind a flag:
   wire `mask_rules.repair_mask(isnet=..., u2net=...)` + `mask_smooth.adaptive_smooth`
   + `mode_router.assess` into the mask provider; run E2E (`kit/tools/run-tests.ps1 -Full`).
   Trial-2 report has a fresh empty label store for trial-2 verdicts; trial-1
   store (53) is untouched and shown read-only as prior badges.

## Open items (not forced; model-bound or next loop)

- 0651 laces sliver (0.29% FN): isnet/u2net intersection too fragmented for the
  strict bright-consensus gate; needs a lace/high-detail patch or stronger model.
- 0334 thin eroded side strips (1-3 px): boundary metric does not separate from
  passed ceramic bowls; needs a detail-aware boundary model.
- 0670/0673 shadow-vs-black boot, 0652 lace-gap shadow: dark neutral like black
  product; needs texture/learned discrimination or the Lightroom soft-matte tail.
- 0485 hanger top jags, IMG_0104 top jags: smoother intentionally weak on thin
  wires / low-detail; founder previously accepted as cosmetic.
- orphan rail grey trace: rail growth trades extra for miss (net IoU flat).
- bg-match glass gradient (h50_NMB16365__0001 note): renderer refinement in the
  bg-match paper field for transparent cores; not done tonight.
- Stronger segmentation model eval (BiRefNet full/HR, BRIA RMBG v2) on home PC.

## Paths

- Harness: `.ai/harness/lightroom-mask-trial-2-2026-12-27/` (`out/final_masks`,
  `out/final_alpha`, `out/pending_*`, `out/skipped_*`, `out/final_summary.json`,
  `out/evals_split.json`, `out/bgmatch_eval.json`, `out/promotion_gate.json`,
  scripts `finalize_candidate.py`, `trial2_pending.py`, `run_evals.py`,
  `bgmatch_eval.py`, `build_report_t2.py`, `bgmatch_report.py`).
- Code: `kit/tools/lightroom/mask_rules.py` (round-2 rules), `mask_smooth.py`,
  `mode_router.py`, `failure_modes.py` (eval v2), `promotion_gate.py`; tests
  `kit/tests/test_lightroom_tools.py` (20 pass).
- Reports: `reports/lightroom-mask-trial-2-2026-12-27/` (180 cards, port 8798),
  `reports/lightroom-mask-bgmatch-2026-12-27/` (port 8797),
  `reports/lightroom-mask-trial-1-2026-12-26/` (unchanged, port 8796).
- Services: `pp-lightroom-mask-trial-2-report` (8798),
  `pp-lightroom-mask-bgmatch-report` (8797), `pp-lightroom-mask-trial-1-report` (8796).
