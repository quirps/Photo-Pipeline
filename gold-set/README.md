# Gold set for staging quality and training

Built 2026-12-14 from every local photo source. This is the labelled benchmark for
the background pipeline: birth marks, grey outlines on clothes, hanger handling,
glass, close-ups and non-paper negatives.

## Contents

- `manifest.csv` / `manifest.json` - photos hard-linked under
  `images/<bucket>/` so the set is self-contained without using extra disk space.
- `labels.csv` - durable manual labels for ingested batches, keyed by manifest
  `id` (category, expected mode, glass/hanger flags, review state, issues).
  `build_gold_set.py` applies these overrides on every rebuild, so relabelling
  survives `training_pipeline.py run`.
- `corpus_pairs.csv` - index of all 448 original/cleaned pairs inside
  `../all-photos.zip` (86 barcodes; wash/clean/light/relay modes). The zip stays
  in place because it is 2.3 GB; extract selected pairs later when training.
- `incoming-tonight/` - drop the new 500+ photos here, then register them (below).

## Buckets (448 photos; 156 from daily-2026-12-14, all manually triaged)

| Bucket | Count | What it covers |
|---|---:|---|
| `wider_guard_2026-12-14` | 24 | Morning test set with evaluator scores and baseline renders |
| `hard_50` | 50 | Tough hard-50 cases (19 glassware, 31 scene) |
| `photos_20261120` | 209 | Full 209-photo root corpus: electronics, apparel, stamps, hats, umbrella |
| `root_photos` | 2 | Non-paper text/document negatives |
| `root_screenshots` | 5 | UI screenshot negatives |
| `incoming_debris` | 2 | Debris/clutter edge cases |
| `daily_2026-12-14` | 156 | Reviewed nightly batch: cookware/parts, hanging apparel, bags, craft/decor, plush, hair tools and closeups |

## Categories and expected behaviour

| Category | Count | Expected mode | Must-pass behaviour |
|---|---:|---|---|
| `hanger_apparel` | 21 | `wash_heal` | Preserve the WHOLE hanger or leave it unchanged. Never partial wire/hook removal. No grey garment outline. |
| `apparel_edge` | 8 | `wash_heal` | No grey border/halo around clothes; product pixels untouched. |
| `apparel_macro_closeup` | 38 | `closeup_guard` | Keep real background and fabric detail; no wash. |
| `glassware` | 26 | `heal` | Heal/clone on real paper; preserve transparent show-through and stems; no ghost patch. |
| `closeup_product` | 65 | `closeup_guard` | Keep real background; product untouched. |
| `paper_product` | 68 | `wash_heal` | Blended paper background + heal/clone; no birth marks; product untouched. |
| `cookware_houseware` | 40 | `wash_heal` | Blended paper background + heal/clone; preserve handles/stems and product detail; no birth marks. |
| `bags_accessories` | 13 | `wash_heal` | Blended paper background + heal/clone; preserve straps/handles; product untouched. |
| `plush_toy` | 2 | `wash_heal` | Blended paper background + heal/clone; preserve fuzzy edge detail; no birth marks. |
| `craft_decor` | 15 | `wash_heal` | Blended paper background + heal/clone; no birth marks; product untouched. |
| `electronics_*` | 113 | `wash_heal` | Product untouched; cables/labels preserved; no birth marks. |
| `stamps_prints`, `wood_cutout_parts`, `paper_cutouts` | 25 | `wash_heal` | Flat paper items preserved; no clipping or wash-out. |
| `mixed_product` | 5 | `wash_heal` | Umbrella and mixed product; no birth marks. |
| `debris_clutter` | 2 | `wash_heal` | Clean debris/backdrop while keeping product intact. |
| `negative_*` | 7 | `keep` | Must stay unchanged; no wash on text photos or UI screenshots. |

## Daily USB batch -> training pipeline

The work PC writes one zip per day (`daily/<date>.zip`), the phone relays it to
the home stage service (`POST /daily-batch`, stored under `daily-incoming/`).
One command turns pending zips and dropped photos into training data:

```powershell
.venv\Scripts\python.exe kit\tools\e2e\training_pipeline.py run
```

What `run` does:
1. Extracts new `daily-incoming/*.zip` into `training/daily/<date>/images/` with
   `manifest.csv` (original name, source, sha1, bytes) and skips already-seen
   zips/images by hash. Loose files in `gold-set/incoming-tonight/` (or
   `--drop <dir|zip|file>`) go into today's batch the same way.
2. Rebuilds `gold-set/manifest.csv` and images, adding new entries under
   `daily_<date>` / `incoming_*` buckets as `unreviewed_new_batch` (or
   `closeup_product` when the close-up guard triggers).
3. Optional `--stage`: renders default `wash_heal` pairs at 1600 px into
   `training/daily/<date>/staged/*__clean.png` and appends `pairs.csv`. It is
   resumable (skips existing ok pairs) and supports `--workers N`; this is the
   slow step (mask inference dominates, ~15-30 s/photo per worker).
4. Optional `--evaluate`: runs `birthmark_eval.py` on each batch's images into
   `.ai/harness/birthmark/daily-<date>` (reuses the mask cache; also resumable).

Check state any time:

```powershell
.venv\Scripts\python.exe kit\tools\e2e\training_pipeline.py status
```

Outputs: `training/pipeline-state.json`, `training/pipeline-last-run.json`,
`gold-set/` entries, and (with flags) staged pairs and evaluator summaries.
After review, add the labels under the item `id` in `gold-set/labels.csv` so
`category`, `expected_mode`, `glass`, `hanger_present` and `known_issues`
record hanger, apparel-edge, glass and negative rules; every rebuild reapplies
them.

## Adding tonight's 500+ photos manually

Put photos or a zip in `gold-set/incoming-tonight/` and run the pipeline above,
or pass individual paths with `--drop`. Everything is deduped by content hash;
already known photos are recorded in `skipped_duplicates` and not linked twice.

## How to run the quality loop

```powershell
# Birth-mark score on the gold set (masks are cached after the first pass)
.venv\Scripts\python.exe kit\tools\e2e\birthmark_eval.py --dataset gold-set --mode wash_heal --out .ai\harness\birthmark\gold-run

# One bucket/category only (keep negative controls excluded unless --include-keep)
.venv\Scripts\python.exe kit\tools\e2e\birthmark_eval.py --dataset gold-set --bucket daily_2026-12-14 --mode wash_heal --out .ai\harness\birthmark\daily-run
.venv\Scripts\python.exe kit\tools\e2e\birthmark_eval.py --dataset gold-set --category hanger_apparel --mode wash_heal --out .ai\harness\birthmark\hanger-run

# Full gold run using each row's expected mode (heal / wash_heal / closeup_guard)
.venv\Scripts\python.exe kit\tools\e2e\birthmark_eval.py --dataset gold-set --expected-modes --max-dim 900 --out .ai\harness\birthmark\gold-run
```

The evaluator also supports `wider-guard`, `hard-50` and any folder of images
(and manifest-backed datasets like `gold-set` with `--bucket` / `--category`).
Mask cache keys include `BGR_MODEL` and `BGR_MAX_DIM`, so switching models does
not reuse another model's masks. On this 16 GB box, `birefnet-general-lite` at
900 px uses ~4.5 GB with `PIPELINE_REMBG_THREADS=4`; use one worker, not two.
Current known gaps for the next iteration are recorded in
`.ai\notes\feedback-goldset-efficiency-2026-12-14.md`: grey garment outlines,
all-or-nothing hanger preservation, and stage runtime (21-33 s per 2302 px photo).

## Feedback-driven loop

Mark cases and comments in `http://127.0.0.1:8787/birthmark/`; they are stored
in `data/learning/feedback.jsonl` as `part=GOLD-REPORT`. The loop runner pulls
those marks, evaluates them with cached masks, and records resumable progress:

```powershell
.venv\Scripts\python.exe kit\tools\e2e\birthmark_loop.py ^
  --loop-id feedback-2026-12-15 --iterations 1 --max-wall-minutes 30
```

State is under `.ai\harness\birthmark\loop\<loop-id>\`: `state.json` (status,
counts, elapsed, caps, missing files), `events.jsonl` (heartbeat/case events),
`iter-NN/results.jsonl` (one checkpointed record per case) and
`iter-NN/summary.json` (changes: fixed/improved/unchanged/regressed, per-category
totals). Re-run with the same `--loop-id` after a crash/reboot/missing image;
completed cases are skipped, missing source files are recorded in
`state.missing` and never block the rest. Per-case timeout defaults to 120 s
with one retry; the runner stops cleanly on wall-clock budget, no-progress
timeout, or no stage-code change between iterations. Use `--include-top N` to
add the worst unmarked paper cases, and `--fix-command \"...\"` between
iterations when a repair step should run automatically.

Current timing on this box (CPU, `birefnet-general-lite`): full live stage is
21-33 s/image (mask inference is ~85-95% of that); cached-mask loop evaluation
is ~2-4 s/image. `PIPELINE_REMBG_THREADS=4` roughly halves cold mask time vs the
default 2 threads, but two 4-thread workers exhaust 16 GB RAM; run one worker.
The GTX 1060 6 GB is present, but the venv has CPU-only `onnxruntime`; GPU needs
`onnxruntime-gpu` + cuDNN before rembg can select `CUDAExecutionProvider`.
