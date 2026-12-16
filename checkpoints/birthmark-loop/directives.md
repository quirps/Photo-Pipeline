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

## 2026-12-16 pre-GCP validation / Docker / main-flow coupling

- Before any Docker/GCP/L4 deployment or production-default change, run the pre-GCP
  home validation in `HANDOFF-background-remover-gcp-2026-12-16.md`: full regression +
  `run-tests.ps1 -Full` (real rembg/emulator/browser), bgremover/Linux live tests,
  full gold guard baseline + `guard_gate.py`, `bench_burst.py` timing baseline, and a
  frozen 150-image stratified validation set (local outputs + metrics saved locally;
  never commit photos).
- Keep iterating this loop on the calib5 failure modes in priority order:
  `product_damage` -> `hanger_artifact` -> `edge_shadow_artifact` -> `backdrop_patch`
  (then remaining clusters). Keep S10-S13 evaluator/taxonomy calibration and
  operator-label agreement >= 20/21; log every kept/rejected strategy in
  `strategies.md`; run full gold guard after each kept change; re-run the full
  992/1075 expanded set after the feedback subset is stable.
- Metadata-aware staging (S14-S18, once a raw GetItem payload is captured and persisted
  by the extension): border-connected product rescue, prop-removal gating by item
  type, product-integrity rollback to original, metadata-scoped whole-hanger
  protection, rim shadow peel + inner-rim contour metric. All images belong to a part
  number; join GetItem title/description/category/`Specifications`/pictures by part
  number, with `sha1` + `sha256` linkage from the daily/probe manifests.
- Deployment order: 150-image local-vs-Docker comparison on GCP L4 must show no
  quality regressions and be documented before integrating with the work/home/phone
  batch flow. Reuse the same `/stage`, `/daily-batch`, `/daily-batch/raw` contract;
  keep home CPU/GTX path as fallback; keep the public repo free of photos/tokens.
- See also `HANDOFF-daily-relay-2026-12-16.md` for the single-photo relay probe and
  manifest/hash scheme, and `HANDOFF-background-remover-gcp-2026-12-16.md` for the full
  phase plan and main-flow UI requirements (item cards with image counts, X+confirm
  removal, per-image relay/stage monitoring, reports/failure modes, manual tags, and
  GetItem metadata per part).
