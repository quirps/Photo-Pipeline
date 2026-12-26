# Lightroom mask trial handoff — next run: trial-1 (2026-12-26)

Full path: `C:\Users\Joe\Documents\Playground\photo-pipeline\kit\docs\lightroom-mask-trial-1-handoff-2026-12-26.md`

## Naming (going forward)

Call the loop runs **trials**, numbered: `trial-1`, `trial-2`, ...

- Harness folder: `.ai/harness/lightroom-mask-trial-<N>-<YYYY-MM-DD>/` (this handoff targets `lightroom-mask-trial-1-2026-12-26`)
- Job name: `lightroom-mask-trial-<N>`
- Report/view: canonical `reports/<run>/index.html` using `kit/tools/e2e/review_report/` only.
- Old names (`recreation`, `iteration2/3/4`, `overnight`) are historical; do not reuse.

## Objective for trial-1

1. **Fix border jaggedness properly.** The founder still sees light jaggedness on borders; blur sigma 1.5 only gave a small gain. Build an object-spatial-frequency-adaptive boundary smoother (smooth the contour/edge strongly where the object is low-frequency, weakly where the object has genuine fine detail/strands/wires/lace). Evaluate on the 123 Lightroom pairs + labeled passes and inspect 1:1 border crops in the standard report.
2. **Keep progressing remaining product damage:** `corpus_NRC25198__0003` (light-grey full-frame jacket, still missing ~43%; candidate does not recover it), `2026-12-17_0651_NRC25520` (small residual laces sliver), and verify whole-frame candidate results for `2026-12-17_0094_NMB17071` and `2026-12-17_0669_NRC25532`.
3. **Handle leftover shadow/background residue:** new comments call out `new_2026-12-14_0057` (background right not removed), `2026-12-17_0652_NRC25520` (shadows between laces left still remaining), plus `corpus_NMB16656__0007` (shadow artifact blobs), `corpus_NRC25198__0002` and `new_2026-12-14_0094` (shadow-removal artifacts), `corpus_orphan__20261203T215424634111` (rail not removed). Keep leftover-shadow vs shadow-removal-artifact vs hard-background-object separate.
4. **Separate mask-version labels before calibrating evals.** `reports/lightroom-mask-2026-12-23/reviews.json` is shared by the base report and the candidate report. Recent labels (2026-12-26 ~10:52–10:54) are candidate labels; older ones are base labels. Do not mix them. Give the candidate its own review store (copy/split by `updated_at`) or fork the report dir before using labels for training/calibration.
5. **Validate before promotion.** After fixes, run the candidate on the 39 pending Lightroom images (no bria masks computed for them yet; production cached BiRefNet-lite masks exist in `birthmark/maskcache`; bria needs rembg) and only then consider promoting. Production defaults are still untouched.

## Current state (as of handoff)

### Candidate and results

- Best overnight candidate (chosen as review candidate, **not promoted**): `W0.7_b05_w05_bfl`
  - whole-frame override if deleted-product score > 0.7
  - recover large removed non-backdrop blobs (>=5% frame) when studio-white backdrop present (`white_frac > 0.05`)
  - birefnet-lite-only connected-component patch recovery on eval-flagged cases (radius 2 adjacency)
  - gentle boundary blur sigma 1.5
- Safer than the overnight objective winner `any` (`W0.7_b05_w05_any`): `any` over-added background on flagged non-damage cases (hanger rack `2026-12-17_0485_NMB17041`: IoU .923 -> .718). `bfl` still regresses 0485 (.923 -> .883); gate patch recovery by non-backdrop/product evidence next.
- `bfl` candidate metrics: fixes 10/11 known product-damage cases; labeled passes unchanged; mean IoU vs Lightroom .9356 (base .9599; drop is intentional policy whole-frame on Lightroom-wrong close-ups + added base patches); 12 low-IoU cases vs base 8.
- Remaining damage: `corpus_NRC25198__0003` FN .4286 (candidates cover ~1.7% of missed region); `0651` residual FN .0005 with `any` / .0029 with `bfl`.
- Candidate review (canonical report, 15 cards): `http://127.0.0.1:8795/overnight-2026-12-25/index.html`; local path `C:\Users\Joe\Documents\Playground\photo-pipeline\reports\lightroom-mask-2026-12-23\overnight-2026-12-25\index.html`.
- Report server job: `pp-lightroom-mask-report-2` (running, port 8795, venv python, server.py --dir reports/lightroom-mask-2026-12-23). Restart with `start-service.ps1` if stopped.

### Labels (current)

- `reviews.json`: 45 reviewed = 23 pass, 13 maybe, 8 fail, 1 comment-only.
- Current fail ids: `2026-12-17_0094_NMB17071`, `2026-12-17_0651_NRC25520`, `2026-12-17_0669_NRC25532`, `corpus_NMB16656__0007`, `corpus_NRC25198__0002`, `corpus_NRC25198__0003`, `corpus_orphan__20261203T215424634111`, `new_2026-12-14_0094`.
- Recent candidate-page updates made pass: `0043`, `0068`, `0079`, `NRC25253__0005`, `NMB16670__0002`, `0122`; `0057` -> maybe ("background to the right didnt get removed"), `IMG_0104` -> maybe ("top theres some noticable jags").
- Founder policy: product damage is worst; close-ups/full-frame shots keep the whole frame; white/paper background expected; hole/transparent policy unresolved (0281 not damage); jagged shadow outlines are still tracked as border issue.

### Failure-mode evals (in repo)

- `kit/tools/lightroom/failure_modes.py` (tracked, commit `c21779e`):
  - product damage split: non-boundary/bulk and boundary-cut
  - leftover shadow fragments (extra dark/low-sat included blob vs Lightroom target, original image)
  - jagged boundary: contour residual RMS after Gaussian smoothing sigma 4 (threshold .30) + object HF level
  - hole policy bucket (many enclosed small holes)
- Last audit on 43 labels (before the final 2 updates): non-boundary 27 total / 10 fail / 0 pass; boundary 46 / 7 fail / 0 pass; leftover shadow 14 / 3 fail / 0 pass; jagged 92 total / 11 fail / 8 pass; hole policy 5 / 1 fail / 1 pass.
- Jaggedness over-flags: every 900px binary mask has pixel stair-stepping; threshold .30 catches 7/7 comment hints but 8 pass flags. Overnight threshold grid shows no clean cutoff (0.45 -> 2/7 hints, 3 pass; 0.5 -> 0/7 hints, 2 pass). Better metric/smoother needed.
- Shadow threshold grid best from overnight (`evals/eval_calibration.json`): gray<130, sat<50, biggest extra blob > 0.001 frame -> 0 pass flags, hits `NMB16656__0007`, total 7; proposal only, not applied.
- `mask_bench.py` now also emits `missed_product_light`, `removed_blob_flag`, `deleted_product_flag`; report builder has chips/KPIs for these. Tests: `kit/tests/test_lightroom_tools.py` (8 tests passing at commit c21779e; run with iteration3 venv).

### Smoother findings

- Sweep in `.ai/harness/lightroom-mask-overnight-2026-12-25/smoother/` (34 variants: morph open/close, close/open, signed-distance Gaussian, blur, adaptive roughness/HF-gated):
  - best by objective was `blur_s1.5`: jag RMS .3837 -> .3768, hint cases .369 -> .3688, IoU .9599 -> .9599, pass FN delta max 0.00001, damage FN delta max .00737.
  - stronger `dist_s2.5/3/4` reduces RMS more but damages product (damage FN delta max .058/.093/.174) and pass IoU drop; adaptive grid was too coarse/weak and did not beat blur.
- Border crops are 2x nearest in candidate report; light jaggedness remains on `IMG_0104` top, `0485` hanger top, and visible on other borders. This is the main trial-1 target.

### Key paths (full local)

- Repo: `C:\Users\Joe\Documents\Playground\photo-pipeline`
- Bundle (900px, 123 pairs): `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\lightroom-mask-iteration2-2026-12-24\sonnet_bundle`
- Lightroom package (180 images incl 39 pending): `C:\PhotoPipeline\lightroom-work\lightroom-ai-masks-2026-12-22`
- Production mask cache: `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\birthmark\maskcache`
- Candidate caches: `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\lightroom-mask-recreation-2026-12-23\cache` (bria/isnet/u2net for 123)
- Overnight run: `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\lightroom-mask-overnight-2026-12-25` (has `variants`, `smoother`, `evals`, `SUMMARY.md`, supervisor pattern, best masks)
- Overnight job log: `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\jobs\lightroom-mask-overnight-2026-12-25.out.log`
- Main report / reviews: `C:\Users\Joe\Documents\Playground\photo-pipeline\reports\lightroom-mask-2026-12-23` (`reviews.json`, `index.html`, `overnight-2026-12-25/`)
- Eval module: `C:\Users\Joe\Documents\Playground\photo-pipeline\kit\tools\lightroom\failure_modes.py`
- Lightroom tools: `mask_bench.py`, `mask_fuse.py`, `deleted_product_flag.py`, `failure_modes.py`
- Python venv used (numpy/cv2/PIL/pytest): `C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\lightroom-mask-iteration3-2026-12-25\.venv\Scripts\python.exe`
- AIUniverse job launcher: `C:\Users\Joe\Documents\Playground\AIUniverse\runtime\scripts\start-service.ps1`

## Resume / run protocol

- Open harness run `.ai/harness/lightroom-mask-trial-1-2026-12-26/` with `run.json`, `checkpoint.json`, `events.jsonl`, supervisor-style bounded phases.
- Never foreground long jobs; launch as tracked job with `start-service.ps1`; caps: wall clock, per-phase timeouts, stop file `STOP`; child scripts print `[+<n>s] phase=...` heartbeat at least every 10s.
- Always build HTML views with `kit/tools/e2e/review_report/` (`template.py`, `report.css`, `report.js`, `server.py`) — no custom themes/galleries.
- Commit kit changes and push `origin HEAD:main` (current branch is `production`; prior commits pushed both main and production).
- Tests: `"C:\Users\Joe\Documents\Playground\photo-pipeline\.ai\harness\lightroom-mask-iteration3-2026-12-25\.venv\Scripts\python.exe" -m pytest "C:\Users\Joe\Documents\Playground\photo-pipeline\kit\tests\test_lightroom_tools.py" -q`

## Open risks / notes

- Mixed label store: separate base vs candidate labels before any calibration; consider copying `reviews.json` to a candidate-specific report dir/port.
- Candidate patch recovery still has collateral on thin-object / shadow cases (`0485`, possibly `0652`); objective must penalize extra background and non-damage changes, not only maximize damage-fail repair.
- `NRC25198__0003` is not solvable by cached candidates; whole-frame/full-frame detection or a semantic model is needed.
- Shadow/background residue and jaggedness need clearer positive/negative labels; founder's newest comments are the current ground truth.
- 39 pending Lightroom images: only cached BiRefNet-lite masks available; bria masks not generated; any flag test on pending currently uses production masks, not candidate masks.
