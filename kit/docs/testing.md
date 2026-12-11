# End-to-end and eval tests

One command runs the whole developer suite and writes an HTML report:

```
<venv>\Scripts\python.exe kit\tools\e2e\run_suite.py
```

Report: `%LOCALAPPDATA%\PhotoPipeline\reports\e2e-latest\index.html` (a
timestamped copy is kept beside it). The report embeds before/after images for
the spot-retake eval and a screenshot of the live Status page.

## What it covers

1. **Eval matrix** (`kit/server/evals.py`) - every publish-gate failure mode:
   clean->light fallback, mask too large/small, low-coverage product loss,
   product pixels changed, rule rejection, hard-gate failure, transparent
   cut-out, glass, superseded frame, and `use original` override.
2. **Brightness / lightness eval** (`kit/server/brightness.py` + `evals.py`) -
   measures paper L, product L, product/paper contrast and highlight clipping
   from the staged image, then recommends the whitest safe target. Glass,
   transparent and white-on-white items use a lower target and a higher contrast
   floor; clipping or low contrast blocks publish.
3. **Live API** - starts a temporary server on a free port with throwaway
   storage/data/cleanup and exercises upload (good + corrupt), checkpoints,
   fabricated stage-done, publish plan, publish revisions, transparent,
   use-original, decision, sessions (create / idempotent snapshot / shrink
   refusal), retake-with-message-and-hints, and failure paths.
4. **Headless browser** - drives headless Chrome against `/status` and checks the
   rendered DOM (items + checkpoint log), and captures a screenshot for the
   report. Also checks `/`, `/review`, `/verify` respond.
5. **Spot retake / heal** (`--slow`, on by default) - builds a synthetic paper
   scene with a dark blemish outside the product, runs `heal_stage`, and reports
   the spot reduction and product preservation with before/after images.

## Flags

- `--skip-slow` - skip the rembg-backed heal eval (it can take ~2 min on CPU).
- `--keep` - keep the temporary server data directory (default: kept under the
  report folder for debugging anyway).
- `--port N` - force a port.

## Notes

- The live server runs with `PIPELINE_STAGE_EXTERNAL=1` so it never runs rembg
  during HTTP tests; stage results are fabricated for the publish/eval paths.
- The suite uses the kit venv (`fastapi`, `uvicorn`, `opencv`, `numpy`, `PIL`,
  `requests`, and `rembg` for the slow heal eval). It does not need Node.
- Android/Kotlin is not tested here - see `android-workflow.md`.
