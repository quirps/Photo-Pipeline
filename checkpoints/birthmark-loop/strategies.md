# Birthmark loop - strategy ledger

Small targeted sets first (marked feedback cases <= 50 tags plus a few targeted
controls); only run the full 441-case gold guard when a strategy is being kept.
Every entry: hypothesis -> change -> targeted result -> verdict -> evidence.

Base set (36 tags): the 34 operator-marked cases from `feedback-2026-12-15-strong`
plus `p20_1629_0026` and `new_2026-12-14_0100` (the two guard-gate touched cases).

## S1 - Skip neutral, smooth subject-guard rescues (already in working tree)
- Hypothesis: the add-only subject guard rescues neutral, low-texture paper
  gradient / cast-shadow components that `u2net` left out, freezing them into the
  keep mask as ghost backdrop patches.
- Change: in `_subject_keep_guard`, skip a component when median saturation < 28
  and median local texture < 5 (`SUBJECT_GUARD_MIN_SAT` / `_MIN_TEXTURE`).
- Targeted: 36 cases, pass 14.7% -> 52.8%, paper score 846.8 -> 112.2. Fixed 14,
  improved 8. But 7 regressions, mostly product damage (`p20_1629_0066` prod 91,
  `p20_1629_0082` 63, `p20_1634_0052` 34) and rim/halo changes.
- Verdict: KEEP the skip, fix the regressions it exposed. Evidence:
  `.ai/harness/birthmark/loop/feedback-2026-12-15-fix1/`.

## S2 - Do not let prop removal eat the main product
- Hypothesis: `_wash_prop_region` treats a neutral, shiny, printed product
  (dimmer face, white appliance) as a printed-paper prop. The subject guard used
  to mask this by rescuing the whole blob; once S1 skips neutral blobs the product
  is erased (erased when the hull covers the product mask).
- Change: in `_wash_prop_region`, skip a prop component when its hull covers more
  than 50% of the product mask (`hull > 0.5 * product`).
- Targeted: `new_2026-12-14_0074` with `PIPELINE_WASH_PROPS=0` is NOT a fix: the
  tan base is erased (evaluator misses it because the rembg mask missed it).
- Result: prod delta `p20_1629_0066` 91.2 -> 0.72, `p20_1629_0082` 63.1 -> 1.38,
  `p20_1634_0052` 34.3 -> 1.27; foreign-object fixes unchanged.
- Verdict: KEEP. Evidence: `.ai/harness/birthmark/loop/feedback-2026-12-15-fix1b/`.

## S3 - Widen `_release_edge_shadow` band (REJECTED)
- Hypothesis: remaining backdrop patches are soft cast shadows inside the rembg
  mask beyond the 1.5% edge band. Tried `BGR_SHADOW_BAND_PCT=6`,
  `BGR_SHADOW_MAX_FRAC=0.6` (no code change, env only).
- Result: ate neutral dark products: `p20_1629_0085` prod 2.2 -> 35.0,
  `new_2026-12-14_0135` 2.4 -> 49.3. `p20_1629_0041` score only 41.6 -> 33.1;
  `new_2026-12-14_0074` and debris unchanged.
- Verdict: REJECT. Never widen the band without a product-neutrality guard.

## S4 - Peel shadow connected to the backdrop (KEPT)
- Hypothesis: after S1/S2 the kept patches on `p20_1629_0041`, debris and
  `new_2026-12-14_0074` are soft cast shadows that the wash guard or margin kept
  with the product. Shadow is neutral, mildly darker than the paper field,
  smooth, and contiguous with the washed backdrop; a grey metal product has a
  high-texture edge ring and sits inside the raw rembg mask.
- Change: `_peel_connected_shadow` in `stage.py`, called after the wash guard
  rescue. Peels only shadow-like pixels outside the raw rembg mask whose
  connected component reaches outside `keep`; capped at 50% of keep.
  Env: `PIPELINE_SHADOW_PEEL` (1), `_DEEP` (100), `_MAX_FRAC` (0.5).
- Rejected probe: without the raw-mask protection it ate grey products
  (`p20_1629_0008` prod 0.2 -> 11.3, `p20_1629_0026` 0.17 -> 8.4). With it,
  controls stay at baseline and `0074` keeps its tan base (verified visually).
- Result (36-case set, `feedback-2026-12-15-fix1c`): pass 61.1%, paper score
  112.2 -> **37.52** (from 846.8 at start). Fixed 17, improved 11, unchanged 4,
  regressed 4 (same 3 rim/halo cases + closeup `0100`, no new regressions).
  `p20_1629_0041` 41.6 -> 13.7, debris 34.9 -> 12.1, `new_0074` 23.9 -> 0.0.
- Verdict: KEEP. Evidence:
  `.ai/harness/birthmark/loop/feedback-2026-12-15-fix1c/`.

## S4b - Recursive peel / rim peel / chroma peel (no gain or rejected)
- Fixed-point peel (`SHADOW_PEEL_PASSES` up to 6): identical scores to one pass
  on 10 tags; default left at 1.
- Rim peel into raw mask (`PIPELINE_SHADOW_PEEL_RIM_PCT=1.2`): no score change
  on `0041`/debris, prod-delta harm on controls (`0038` 1.99 -> 4.79,
  `0135` 2.56 -> 3.85). Rejected, default 0.
- Chroma-aware peel for debris warm shadow: unsafe; stats overlap the tan bag
  base on `0074` (debris chroma p50 20 / sat 79 / tex 1.0 vs base 29.5 / 115 /
  1.3). Not implemented.
- `0041` residual 13.7 = 2 small synthetic blobs (0.53% + 0.16%): a dark strip
  at the right frame edge (contrast 114) plus a small left seam.
- Debris 12.05 = seam from peeling 29k px of outer shadow but keeping the
  warm/dark 33.9k px core. Needs full shadow removal or none, not partial.

## S5 - Close-up guard: keep original when segmentation unusable (KEPT)
- Hypothesis: `new_2026-12-14_0050` (114.3) and `0100` (23.3) hit
  `heal-fallback` -> `lightness_stage`, a global lift washing out dark fabric
  and amplifying noise (the "spotting" the operator saw).
- Change: in `closeup_guard_stage`, when heal mode ends with `fallback` or has
  `heal_error`, return the original frame unchanged (`closeup-kept`).
- Result (36-case set, `feedback-2026-12-15-fix1d`): pass **63.9%** (19 fixed,
  10 improved, 4 unchanged, 3 regressed). `0050` 114.3 -> 0 (prod 1.0 -> 0),
  `0100` 23.3 -> 0 (prod 7.68 -> 0). Controls unchanged.
- Verdict: KEEP.

## S6 - Rim policy: shrink edge-shadow release band 1.5% -> 0.4% (KEPT)
- Hypothesis: the rim prod-delta regressions come from `_release_edge_shadow`
  peeling a 4-13 px ring inside the rembg mask; keeping the release within the
  evaluator's 4 px erosion margin removes the metric hit without losing the wash.
- Env probe `BGR_SHADOW_BAND_PCT=0.4` on 12 tags: `0133` prod 6.92 -> 0.26,
  `0135` 2.56 -> 0.19, `0085` 2.29 -> 0.08, `0038` 1.99 -> 0.13, scores unchanged.
- Result (`feedback-2026-12-15-fix1e`): 36-set pass **80.6%** (29 fixed, 3
  improved, 4 unchanged, **0 regressed**), paper score 37.54.
- Full 441 gold gate (`gold-fix1e-2026-12-15`): birthmark total **1293.9 -> 274.7**
  (-79%), but 6 case regressions -> gate fail (see S7).

## S7 - Fix the 6 full-gold gate regressions (KEPT)
- Attribution via env probes + runtime guard trace:
  - `p20_1625_0116` birthmark 0 -> 187: peel removed the outer part of a deep
    shadow band -> ragged seam. Fix: `_peel_connected_shadow` aborts a component
    that touches a large deep (tone < -DEEP) smooth neutral core (>0.3% frame).
  - `NRC25245` pair birthmark 0 -> 6.05: guard skip washed a far left border
    band (overlap 0, median dev 32). Fix: skip only if overlap >= 0.1 or
    median dev < 25 (`SUBJECT_GUARD_SKIP_OVERLAP`, `_SKIP_DEV`).
  - `p20_1629_0063` prod 4.51, `0091` 6.93: prop removal removed small bright
    neutral product pieces (2-3% frame, ink ~3-4%). Fix: `WASH_PROP_MIN_AREA_PCT`
    0.04 (min 4% frame, env `PIPELINE_WASH_PROP_MIN_AREA_PCT`).
  - `p20_1634_0012` prod 19.66 (stamps): after blocking the dominant hull, the
    remaining smaller stamps were still "removed". Fix: when the dominant hull
    is the product, skip prop removal for the whole frame.
- Targeted recheck of all 6 + 14 controls: all 6 fixed (`0116` 0, NRC 0/0,
  `0063` 0.10, `0091` 0.05, `0012` 0.04); 0041 becomes 27.7 (still < 41.6
  baseline) as the tradeoff. Gate-fix probe under `eval-gatefix*` temp dirs.

## Full gold guard after S6+S7: PASSED
- Candidate: `.ai/harness/birthmark/gold-fix1g-2026-12-15/summary.json`
  (441 cases, 3 workers, 958s). Paper birthmark total **88.78** vs 1293.92
  baseline (-93%). 0 fallbacks. paper prod delta mean 0.073.
- `guard_gate`: **passed=True, regressions=0, warnings=9**, reason ok
  (`gold-fix1g-2026-12-15/guard_gate.md`).
- 36-case loop `feedback-2026-12-15-fix1g`: pass 80.6% (29 fixed, 3 improved,
  4 unchanged, 0 regressed), paper score 51.51.
- Top gold paper offenders left: `p20_1629_0041` 27.67, debris 12.08, hanger
  pair `NRR5999` 4.5, then <=3.9 marks (`h50_NRR5993__0001`, `NMB16398__0004`,
  `NRR6000__0002`, `NMB16337__0004`, `NRR5997__0002`).

## Self-loop 2026-12-15 (after c029d8e)

### L1 - Border-banded local paper-field residual correction (REJECTED)
- Hypothesis: faint border/corner synthetic blobs on hanger/garment shots
  (4.5, 4.44, 3.9, 2.8, 2.73) come from the quadratic field ignoring real
  low-frequency paper tone.
- Probe: `WASH_LOCAL_FIELD` with residual blur from clean seed (PCT 2%,
  border ramp 25% frame): 12-tag total 58.96 -> 37.8; hanger pair/NRR5993/
  NRR6000 -> 0; center marks preserved.
- Full 36-set `fix1i`: pass 77.8%, paper 37.05 (outline fails rose on 0025).
- Full gold `gold-fix1i-2026-12-15`: gate FAILED with 6 new regressions
  (`NRC25052` pair 2.6/2.65, `NRC25180` pair 4.34/4.38, `new_0001` 2.64,
  `new_0142` 5.5). Reverted the local-field code.

### L2 - Deep-shadow abort only when core is large (KEPT, committed b67d546)
- `SHADOW_PEEL_DEEP_ABORT_FRAC` 0.02: 0041 deep core 0.72% frame (peel now
  runs, 27.66 -> 13.72); 0116 deep core 8.3% (still aborts, stays 0).
- Full gold `gold-fix1l-2026-12-15`: total **74.81** (from 88.78), gate
  **passed**, 0 regressions, 10 warnings. 36-loop `fix1j`: pass 80.6%, paper
  37.54.

### L3 - `_paper_field` clamp only for confined seeds (REJECTED)
- Gold gate `gold-fix1k-2026-12-15`: total 61.25 (best) but 3 new regressions
  (`h50_NRR5998__0003` 6.58, `new_0054` 3.86, `new_0055` 2.41). Margin sweep
  10/15/20/35 is non-monotonic and trades hanger fixes against those cases
  (margin 10: hanger pair 10.7, margin 15: NRR5998 12.4). Not robust; reverted
  to hard clamp (default `PIPELINE_PAPER_FIELD_WIDE_MARGIN=-1`).

### L3 old note - `_paper_field` clamp only for confined seeds
- Hypothesis: unconditional clamp of the quadratic to the seed 2-98 percentile
  flattens natural border gradient into a ~6 L band read as synthetic patch.
- Change: if seed spans >50% of width and height, allow extrapolation with a
  +/-20 L margin instead of hard clamp.
- Probes: +/-20 best (vs +/-35 or unbounded: unbounded caused wash fallback on
  wg_NRR5999). 36-set `fix1k`: pass **83.3%** (30/36), paper score **22.84**;
  hanger pair 4.5/4.44 -> 0, 0026 0.84 -> 0, debris 12.08 -> 7.16, 0041 13.7.
  Remaining fails: 0041 13.7, debris 7.16, wg_NMZ9085 0.56.
- Full gold running as `guard-fix1k`.

## Remaining after S5 (36-case set)
- Score left: `p20_1629_0041` 13.7, debris 12.1 (shadow core deeper than the
  peel or inside the raw mask), plus small marks (<= 4.5): hanger pair
  `h50_NRR5999__0002` / `wg_NRR5999__0002` 4.5, `new_0019` 0.38, `wg_NMZ9085`
  0.56, `new_0025` 0.29, `p20_1629_0026` 0.84. Closeup: `new_0050` 114.3
  spotting, `new_0066` 0.38, `new_0100` 23.3 (prod fell 8.07 -> 7.68).
- Rim/prod-delta tension: `0133` 6.7, `0135` 2.5, `0085` 2.3 come from the heal
  band removing the grey edge ring (outline halo fix) inside the rembg mask.
  Guard gate will flag these as product_delta regressions even though the
  visual product is intact; needs an operator/guard decision or a rim policy.
- Evaluator blind spot: `product_delta_mean` is measured inside the rembg mask.
  When u2net misses a product part (e.g. tan leather base on
  `new_2026-12-14_0074`), deleting it lowers both scores. `PIPELINE_WASH_GUARD=0`
  "fixes" `0074` 23.93 -> 0.0 and debris 34.89 -> 5.56 by deleting real product
  (the wash backdrop guard had rescued the missed base). Do not take those wins.
- Residual "regressed" cases after S2 are rim/halo changes inside the mask
  boundary (verified visually): `new_2026-12-14_0133` prod 6.70,
  `new_2026-12-14_0135` 2.39, `p20_1629_0085` 2.25; closeup `new_2026-12-14_0100`
  14.82 -> 23.33 (guard-gate warning, prod delta actually fell 8.07 -> 7.68).
- Still failing: `new_2026-12-14_0050` closeup spotting 114.3; `p20_1629_0041`
  shadow 41.6; debris 34.9; `new_2026-12-14_0074` 23.9 (shadow only, product base
  must stay); hanger cases `wg_NRR5999__0002` / `h50_NRR5999__0002` 4.5.

## S7 - Hanger policy: keep the whole hanger (KEEP)
- Decision: do not partially remove hangers. The policy accepts either the whole hanger kept or fully removed; partial removal fails. Implementation chose keep because it is non-destructive to garment/collar pixels and matches the manual label rule.
- Change: `stage._hanger_protect_mask` detects thin dark neutral hanger structures (bar/clips/hook) in the top 30% of the frame as full-image components, then unions them into the product mask/keep so wash/heal cannot lighten them. Env toggle `PIPELINE_HANGER_PROTECT=1`.
- Targeted result (30 hanger/jeans tags): hanger partial cases dropped to 0 in the metrics-v2 probe; e.g. `new_2026-12-14_0054` 78.3% -> 0.4% loss, `new_2026-12-14_0055` 97.8% -> 0.3%, `wg_NRR5999__0002` 34.3% -> 3.0%, `h50_NRR5999__0002` 43.0% -> 2.4%, `h50_NRR5997__0002` 70.9% -> 6.5%, `wg_NRR5997__0002` 67.5% -> 7.5%.
- False positives removed from the hanger metric: sleeve/collar shadows and bottom hems are no longer counted (top-zone outside-mask thin components only).
- Verdict: KEEP (whole-hanger preservation).

## S8 - Evaluator v2: separate real failure modes from metric noise
- `mark_score` vs `shadow_score`: smooth neutral darker patches (including cast-shadow remnants) are scored separately from compact/coloured/sharp marks; unchanged pixels are not counted as introduced blobs.
- `changed_pct_gt8/30/60` + phantom rule: metric-only failures on practically unchanged frames are ignored (`metric_noise_only`).
- `prop_score` only counts isolated leftover objects; components attached/near the product silhouette are reported as `attached_props` (fixes tan pouch false fail `new_2026-12-14_0074` prop 65.1 -> 0).
- `erased_attached_*`: diagnostic for product parts outside the mask that were washed away (e.g. Belkin SurgeStrip cord `p20_1629_0041`); used as a candidate signal, not blindly gated.
- `outline_kind`: halo only when introduced edge darkening surrounds the silhouette (>=3 quadrants); smooth one-sided edge darkening is `shadow_edge` (removes false halos like `h50_NMB16398__0004`).
- `hanger_state`: kept <=15% loss, removed >=90%, partial in between; partial fails under the keep-or-fully-remove policy.

## S9 - Report preview EXIF orientation (FIXED, report bug not stage)
- Hypothesis: the "image stacked on another image" reports on EXIF-orientation photos
  were caused by the original preview ignoring EXIF while cv2 output was auto-oriented.
- Evidence: `corpus_NMB16350__0001`, `debris_...2439/2440`, `h50_NMB16398__0004`
  have EXIF orientation 6; originals are landscape storage, results portrait.
  Corrected previews align and show the real failure (e.g. table shadow on NMB16350).
- Change: `ImageOps.exif_transpose` in `make_gold_report.py` and the review report builder.
- Verdict: KEEP. Report-only fix; no stage change.

## S10 - Eval false-positive calibration from operator review (KEEP)
- Close-ups (204 auto/forced) now skip erasure/prop/outline scoring; spot failure needs
  changed_pct_gt8 >= 2.0. Fixes `corpus_IMG_0064`, `corpus_IMG_0124`, `NRC25198/25199/25253`.
- `outline_halo` threshold raised 5 -> 10. Removes low-score false positives
  `corpus_IMG_0071` 7.84, `corpus_IMG_0107` 6.22, `corpus_NRR5995__0001` 5.96.
- Props require changed_pct_gt8 >= 2.0. Fixes `corpus_IMG_0163` (prop 30, changed 1.4).
- Shadow residue threshold 5 -> 8 and peeled horizontal neutral shadow strips excluded from
  erased-attached. Fixes `debris_...2439` (clean_numeric) without losing `NRR6003`.
- Evidence: loop `feedback-2026-12-16-calib2`, label agreement 20/21 (95.2%), all 14
  operator pass labels now pass.

## S11 - New failure modes / missed failures (KEEP, one known miss)
- `product_damage`: strong erased attached parts (edge90>=150, chroma>=5), large erased
  attached (>=1.0%, score>=8), and neutral border-erased text/foreground (edge90>=120,
  chroma90<=12, total>=0.25%). Fixes `corpus_IMG_0037`, `p20_1634_0040`, `corpus_IMG_0047`
  (product_damage included); historical `p20_1625_*` controls stay background-props only.
- `edge_shadow_artifact`: bottom tight-band high-pass delta (result - original) >= 1.5.
  Catches `new_2026-12-14_0002` (3.43) and `_0004` (1.77).
- Known miss: `new_2026-12-14_0007` delta 0.10 (nubs sit inside mask rim); needs contour
  roughness / inner-rim feature next.
- Evidence: `verify-2026-12-16-baseline` vs `v1`, loop `feedback-2026-12-16-calib2`.

## S12 - Border-erased product damage mode suppression (KEEP)
- If erased_border_pct indicates neutral title/cover text erased to paper, report primary product_damage only; suppress consequence ackdrop_patch/minor_backdrop_mark/shadow_residue/edge_shadow_artifact triggered by the same edit.
- Result: corpus_IMG_0047 modes now product_damage only; loop eedback-2026-12-16-calib3 label agreement 20/21 (95.2%).
- Remaining known miss: 
ew_2026-12-14_0007 subtle inner-rim jagged shadow.

## S13 - Subject guard: skip long dark neutral border bands (KEEP)
- Hypothesis: corpus_NMB16350__0001 kept the table edge because _subject_keep_guard rescued the wide dark neutral bottom band as a border subject component (raw mask bottom band 0 -> guard bottom band 83%).
- Change: skip long thin dark neutral border components in _subject_keep_guard (span >=75% max dim, thickness <=25% short, sat<=55, >=18 gray darker than border). Env PIPELINE_SUBJECT_GUARD_SKIP_BORDER_BAND=1 default.
- Result: NMB16350 prop 159.7 -> 0.0, clean_numeric pass; 37-case loop calib4 pass rate 81.1% -> 83.8%, no regressions in set. Evidence .ai/harness/birthmark/probe-2026-12-16-borderband, loop eedback-2026-12-16-calib4.

## S14 - Border-connected product rescue (KEEP)
- Hypothesis: product parts touching the frame border were skipped by `_wash_backdrop_guard` as background; the book cover strip on `corpus_IMG_0037` and the grey floral garment piece on `p20_1634_0040` were erased.
- Change: `_wash_backdrop_guard` rescues border-connected components when attached to the mask and either strongly edged (edge90 >= 150, sat >= 15) or a thick coloured bulk (area >= 2% frame, sat >= 20), rejecting long thin neutral dark border bands (span >= 75% max dim, thickness <= 25% short). Stable rescued product pixels are protected from `_peel_connected_shadow`. Env `PIPELINE_WASH_GUARD_BORDER_RESCUE=1`.
- Result: `corpus_IMG_0037` erased_attached 0.105 -> 0.0, left cover strip restored; `p20_1634_0040` erased_attached 1.377 -> 0.345, grey piece preserved; 37-case probe `probe-s14-full3` pass rate 83.8% -> 86.5%, label agreement 20/21 -> 21/21 after updating the two fixed labels. Evidence `.ai/harness/birthmark/probe-s14-full3`.

## S15 - Prop-removal gating by item type (KEEP)
- Hypothesis: on text/print products (books, cards, prints, posters) a bright printed-paper component is product content, not a loose instruction-sheet prop.
- Change: `item_meta` is threaded from stage_service form fields and the batch renderer into `wash_heal_stage`/`wash_stage`; `_wash_prop_region` skips when metadata matches text-product keywords (`_meta_is_text_product`). Existing non-text behavior unchanged. Unit test `test_metadata_gates_text_product_prop_removal_and_hanger_scope`.
- Evidence: unit tests + syntax checks; metadata comes from live form fields (`/stage` part/title/condition/description).

## S16 - Product-integrity rollback to original (KEEP)
- Hypothesis: after wash/heal some product-like original content can still be replaced by flat paper (small attached logos/text, dark inner parts). A final integrity guard should roll back only strong content near the product.
- Change: `_product_integrity_restore` runs at the end of `wash_stage` against the original capture (passed from `wash_heal_stage`), restoring components with strong edges (edge90 >= 150, texture >= 6) or strong colour near the kept product (within 2% short side), rejecting smooth neutral dark shadows and long thin border bands; capped at 15% frame. Combined with S14 small-edge rescue (edge90 >= 200, area >= 0.04% frame). Env `PIPELINE_WASH_PRODUCT_RESTORE=1`.
- Result: no false restores on pass controls (`corpus_IMG_0071`/`_0107` stay clean after tightening); `p20_1634_0052` dark lining still unresolved (smooth neutral dark component, known gap). Unit test `test_product_integrity_restores_sharp_content_but_not_smooth_shadow`.

## S17 - Whole-hanger protection (crisp alpha + metadata scope) (KEEP)
- Hypothesis: `_hanger_protect_mask` caught the hanger bar, but the wash feather blurred thin protected hanger pixels toward paper, reading as partial hanger removal (`h50_NRR5999__0002`, guard-gate `h50_NRR5991__0001`).
- Change: wash alpha is set to 1.0 on hanger-mask pixels (no feather lightening); metadata mentioning hanger/apparel widens the hanger search zone and relaxes geometry (`_hanger_protect_mask(..., item_meta=...)`). Hanger metric ignores spread-out thin cable bands (band > 12% or < 0.1% frame pixels -> none) and guard_gate treats hanger partial as a warning when the baseline lacks the hanger metric. Env `PIPELINE_HANGER_PROTECT=1`.
- Result: `h50_NRR5999__0002` hanger_loss 2.44 -> 0.0; `h50_NRR5991__0001` partial (20.38%) -> kept (0.0); `p20_1629_0062` cable false partial -> kept. Unit test `test_hanger_protection_keeps_thin_bar_crisp_in_wash`.

## S18 - Rim shadow peel + inner-rim contour metric (KEEP)
- Hypothesis: jagged shadow nubs at the bottom rim are partial shadow release + thin neutral protrusions; `new_2026-12-14_0007` is too subtle for the mean edge delta but shows in the localized rim contour tail.
- Change: after `_release_edge_shadow`, a small morphological opening limited to neutral shadow pixels drops thin shadow protrusions (`PIPELINE_EDGE_SHADOW_CONTOUR_OPEN=1`); `birthmark_eval` adds `inner_rim_roughness` = p95 per-column high-pass change in the tight rim band below the bottom mask edge; the loop flags `edge_shadow_artifact` when `edge_shadow_delta >= 1.5` OR (`inner_rim_roughness >= 2.5` and `changed_pct_gt8 < 8.0`, i.e. subtle residue on a lightly edited frame). Also calibrated attached-prop belt to 12% short side and single small prop cluster threshold to 0.75% area.
- Result: `new_2026-12-14_0007` inner_rim_roughness 3.04 -> flagged edge_shadow_artifact (label match restored); `new_2026-12-14_0004` edge 1.774 -> 1.505 (still flagged); `new_2026-12-14_0002` 3.429 -> 3.12; `p20_1634_0040` prop 7.08/0.948 -> 4.27/0.688, modes clean.
- Evidence: `.ai/harness/birthmark/probe-s14-full3`, unit test `test_inner_rim_roughness_flags_subtle_subtle_shadow_artifact`.

## S14-S18 gap closeout (overnight 2026-12-16/17)

- S16 title/cover rescue: detected top-border printed title row (>=2 dark neutral high-edge components spanning >=50% width above the product) rescues the title row in `_wash_backdrop_guard`; when a title row is present the whole card/book cover below the title is kept (`PIPELINE_WASH_GUARD_TITLE_ROW=1`, `PIPELINE_WASH_GUARD_COVER_RESCUE=1`) and stable rescue pixels are restored from the original capture. Evaluator `_augment_title_mask` treats a preserved title row + cover region as product (no prop/birthmark false positives); erased title still leaves the raw mask so `product_damage` still fires. Result: `corpus_IMG_0047` clean_numeric pass, product_delta 0.002, title visible; `corpus_IMG_0037` clean pass.
- S16 deep dark product part: `_product_integrity_restore` rolls back deep textured dark parts (`signed <= -115`, `texture >= 2.5`, `area <= 1.2% frame`) not touching border bands; fixes `p20_1634_0052` erased_attached 0.586 -> 0.0, clean_numeric pass. Area cap prevents the `new_2026-12-14_0002` shadow restore regression found during tuning.
- S18 rim contour median smoothing (REJECTED default off): bottom-contour rolling-median trim reduced `0004` edge 1.774->1.055 and `0007` inner rim 3.04->0.75, but broad neutral trimming also removed product/tray edge pixels and caused 15 product_delta regressions on gold (e.g. `p20_1629_0054` 0.099->5.54); strict shadow-only threshold removed the gains. Default `PIPELINE_EDGE_SHADOW_CONTOUR_MEDIAN_PCT=0`; kept metric `inner_rim_roughness` detects `0007` (3.04) while stage shadow artifacts on 0002/0004/0007 remain known gaps.
- Final gold `.ai/harness/birthmark/gold-s14-s18-final3-2026-12-16`: 441/441, fallbacks 0, paper_birthmark_score_total 9.03; guard gate vs `gold-birefnet-2026-12-14` passed=True 0 regressions 7 warnings; vs final1 passed=True 0 regressions.
- Feedback set final labels: 0047 pass, 0052 pass, 0037 pass, 0040 pass, 0002/0004/0007 edge_shadow_artifact (0007 metric matched, 0004/0002 stage gaps), 0007 note updated.
