# Standard review report (`review_report`)

The canonical HTML viewing format for Photo Pipeline test runs, validations and batch
reviews (same visual system as `reports/birthmark-2026-12-16/index.html` and
`kit/tools/e2e/make_gold_report.py`):

- warm paper theme with light/dark support, serif headings
- hero + KPI strip, breakdown panels/tables
- filter chips + selects + search + sort
- gallery of wipe cards (original vs result slider) and large side-by-side lightbox
- hover close-up loupe on every comparison image, anchored in a corner; scroll over the
  image to zoom the loupe (1.5x-12x)
- per-case verdict (pass / maybe / fail) + comment box that auto-saves

## Files

| File | Purpose |
|---|---|
| `report.css` | Full standard theme + loupe + review-box styles |
| `report.js` | Wipe sliders, meta/no-meta variant toggle, lightbox, filters/sort, hover loupe zoom, auto-saving reviews (`/api/reviews`) |
| `template.py` | `write_report(out_file, title, body_html, ids=[...])` assembles `<head>` + CSS + body + lightbox/loupe markup + JS and writes `ids.json` |
| `server.py` | Static server + review API (`GET/POST /api/reviews`) persisted to `<report_dir>/reviews.json` |

## DOM contract

`report.js` expects:

- `#gallery-grid` containing `.photo-card` articles with:
  - `data-tag`, `data-part`, `data-mode`, `data-changed` (`1`/`0`), `data-flag`,
    `data-reasons`, `data-diff` (fraction), `data-search`, `data-orig`, `data-with`,
    `data-without`, `data-diffimg`
  - `.compare` containing `<img class="after">`, `<img class="before">`,
    `.tag-before`, `.tag-after`; followed by an `input[type=range]` wipe slider
  - optional `.variant-btn[data-view="orig-meta"|"meta-nometa"]`
  - review box: `[data-rv-badge]`, `.seg-btn[data-verdict="pass|maybe|fail"]`,
    `textarea[data-comment]`, `[data-save]`
- `#state-chips .chip[data-state="changed|big|hanger|text|all"]` (optional)
- `#f-reason`, `#f-flag`, `#f-mode`, `#f-review`, `#f-search`, `#f-sort`, `#showing`,
  `#empty-note`
- `#export-reviews` (optional button)
- lightbox + loupe markup is emitted by `template.py`; do not duplicate it.

Minimal builder:

```python
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[...]
sys.path.insert(0, str(ROOT / "kit" / "tools" / "e2e" / "review_report"))
import template

body_html = build_header_hero_kpis_panels_gallery_footer(...)  # cards follow the contract above
template.write_report(
    ROOT / "validation" / "<run>" / "report" / "index.html",
    "<Run title> - Photo Pipeline",
    body_html,
    ids=[case["id"] for case in cases],
)
```

Reference implementation: `.ai/harness/weekend-2026-12-19/build_batch_meta_report.py`
(batch 2026-12-17 meta vs no-meta report).

## Serve

Use `server.py` (not `python -m http.server`) so verdicts/comments auto-save:

```powershell
& "C:\Users\Joe\Documents\Playground\AIUniverse\runtime\scripts\start-service.ps1" `
  -Name "pp-<run>-report" `
  -Cwd "C:\Users\Joe\Documents\Playground\photo-pipeline" `
  -FilePath "C:\Users\Joe\Documents\Playground\photo-pipeline\.venv\Scripts\python.exe" `
  -ArgumentList "kit\tools\e2e\review_report\server.py","--dir","validation\<run>\report","--port","8794","--bind","0.0.0.0" `
  -Ports 8794 -HealthUrl "http://127.0.0.1:8794/" -HealthTimeoutSeconds 15 -Owner "opencode"
```

Reviews persist to `validation/<run>/report/reviews.json` (atomic write; GET/POST
`/api/reviews`). View ids are validated against `ids.json` written by `write_report`.

## Agent skill

Load/read `.opencode/skills/photo-pipeline-review-report/SKILL.md` when asked to show or
build a test-run viewing. Never hand-roll a new theme or ad-hoc gallery for a viewing.
