---
title: Lightroom mask trial-1 final handoff (2026-12-27, ready for the 2026-12-28 workday)
status: ready-for-review
reports:
  trial1: http://127.0.0.1:8796/
  bgmatch: http://127.0.0.1:8797/
---

# Lightroom mask trial-1 final handoff - ready for tomorrow

## Decision

Trial-1 candidate is frozen for the workday:
`mask_rules.repair_mask` + `mask_smooth.adaptive_smooth` + `mode_router.assess`.
Nothing promoted to production defaults yet; reports are live and both label
stores are intact.

Last adjustment (2026-12-27, founder bg-match review):
- `p20_1629_0109` (NETGEAR router): the vent triangles ARE real gaps, but punching
  them transparent/paper made the product look wrong. Added
  `mask_rules.fill_dark_perforations`: when a solid dark mask has >= 10 small dark
  enclosed holes, fill the perforations (and small glare/border notches up to
  0.6% frame, never the main backdrop). Pending rerun: 13 changed, 0109 coverage
  .611 -> .698, holes 0 -> cutout now looks like the original router. Route:
  `cutout` (bg_match score 0).
- Router mask-trust guards kept: `mask_misses_product` (0048 -> cutout),
  `fragmented_white_product` (0212 -> cutout). `h50_NMB16365__0001` stays
  `bg_match` (maybe; renderer note: match the gradient inside transparent glass).

## State

- Trial-1 labels (candidate store): 53 = 41 pass / 6 maybe / 5 fail / 1 note.
- Product damage: 11/11 known cases fixed (final FN <= 0.5%); base labeled passes
  unchanged (FN delta max 1e-5). Policy-adjusted mean IoU .9669 -> .9693,
  FN .0086 -> .0036. Waviness rms8 .795 -> .742 (LR binary .772).
- Eval signals: `product_damage_nonboundary`, `product_damage_boundary`,
  `leftover_shadow_fragment`, `white_product_removed` (NRC25253__0005),
  `kept_background` (NRC25198__0003), `background_remnant` (NNB5805__0002), plus
  `jagged_rms4`/`jagged_rms8`; new signals have 0 pass false flags.
- Background-matcher routes: 123 pairs 17 bg_match / 96 cutout / 10 whole_frame;
  18 Lightroom `no_mask` 3 / 12 / 3; 39 pending 4 / 33 / 2. Pending changed: 13
  (2 whole-frame close-ups, 10 removed_blob, 1 perforations_filled on 0109).
- Tests: 18 pass (`kit/tests/test_lightroom_tools.py`). Commits: 768816e,
  d19a994, 35546be, 8823200, + this handoff commit; pushed `main` and
  `production`.
- Services: `pp-lightroom-mask-trial-1-report` (8796, 162 cards),
  `pp-lightroom-mask-bgmatch-report` (8797, 38 cards, opens on the bg_match
  showcase with all 4 founder-reviewed items retained).

## Open items (candidate rules for the next loop, not applied today)

- `corpus_NRC25198__0003` fail "old background top right": trim bright smooth
  paper corners from whole-frame masks (eval `kept_background` already catches it;
  probe showed the corner is 6.8k px, gray 212, sat 12, tex 4.9; check NRR5999
  before enabling).
- `corpus_NRC25253__0005` fail "white blotches": bfl patch leaves 3.2k px
  light-grey plate chunk on `new_0094` and laces sliver on `0651`; isnet/u2net
  recover them (100% / 66%) - try a bright-only consensus (isnet & u2net) patch
  gated to flagged cases.
- `corpus_NNB5805__0002` fail inner-leg shadow: eval caught (`background_remnant`),
  no candidate rule yet (shadow/bounce tint, sat 69).
- `orphan` maybe: extend rail removal 2-3px into the dark trace, avoid over-cut at
  pants (current extra 984 px, miss 1086 px).
- `0670/0673` shadow vs black boot, `0334` thin eroded side strips, `0652` lace
  shadow: need texture/semantic cue or soft-matte comparison; not color-separable.
- Eval v2: jagged rms4 over-flags 23/41 passes (Lightroom targets have equal
  rms4); use rms8 and detail-normalized thresholds.
- Pending: run with real Lightroom masks when exported; generate bria masks for
  the 39 pending (rembg needed) to test bfl patch there.

## Tomorrow checklist

1. Open `http://127.0.0.1:8796/` (trial-1) and `http://127.0.0.1:8797/` (bg-match
   showcase). Spot-check `p20_1629_0109` (perforations filled), controls `0048`,
   `0212`, and `h50_NMB16365__0001` (glass gradient note).
2. If approved, promote behind a config flag: wire `repair_mask` +
   `adaptive_smooth` into the mask provider; use `mode_router.assess` to pick
   `bg_match` (existing paper-matched wash/heal path), `cutout` (transparent
   alpha), `whole_frame` (keep frame). Run E2E per repo rules
   (`kit/tools/run-tests.ps1 -Full`, real servers + rembg + browser).
3. Keep the base vs candidate label stores separate; the trial-1 report owns the
   53 candidate labels, bgmatch report owns its 4 route reviews.
4. Re-run only if candidate rules change: `finalize_candidate.py` (123) ->
   `run_pending.py` -> `run_evals.py` -> `bgmatch_eval.py` -> `build_report.py`
   -> `bgmatch_report.py` (harness `.ai/harness/lightroom-mask-trial-1-2026-12-26/`).

## Key paths

- Harness: `.ai/harness/lightroom-mask-trial-1-2026-12-26/` (`out/final_alpha`,
  `out/final_masks`, `out/pending_alpha`, `out/pending_masks`, `out/bgmatch_eval.json`,
  `out/evals_split.json`, `out/final_summary.json`).
- Code: `kit/tools/lightroom/mask_rules.py`, `mask_smooth.py`, `mode_router.py`,
  `failure_modes.py`; tests `kit/tests/test_lightroom_tools.py`.
- Docs: `kit/docs/lightroom-mask-trial-1-results-2026-12-26.md`,
  `kit/docs/lightroom-mask-bgmatcher-eval-2026-12-27.md`.
- Reports: `reports/lightroom-mask-trial-1-2026-12-26/`,
  `reports/lightroom-mask-bgmatch-2026-12-27/`.
