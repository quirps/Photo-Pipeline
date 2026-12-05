# Batch Background Remover

A standalone batch app for product photos. It removes everything that is not the product and replaces it with a paper field matched to the shot, then gives you a brush and a smart lasso to fix what the automatic mask missed. It uses Chrome as the client and reuses the staging engine in `kit/server/stage.py`.

**Decision:** this is a uniform-background remover, not a transparent cutout. The output is an opaque image whose background matches the paper. That matches the existing engine and makes the diff-lasso integrity check meaningful. A transparent-cutout mode would be a separate feature.

## Run it

Linux, WSL, or an Ubuntu VM:

```bash
bash bgremover/run.sh
# http://127.0.0.1:8790/
```

- `HOST=0.0.0.0 PORT=9000 bash bgremover/run.sh` exposes it on the LAN.
- `bash bgremover/run.sh --no-rembg` skips the neural mask and uses GrabCut.
- The first run creates `.venv-linux` and installs the dependencies.

Windows with the repo venv:

```bat
.venv\Scripts\python.exe -m bgremover serve --port 8790 --open
```

The first rembg image downloads U2Net (about 176 MB) to `~/.rembg/models` or `%USERPROFILE%\.rembg\models`. Later images reuse the loaded session.

CLI batch without the browser:

```bash
python -m bgremover batch --input ~/photos --out ~/photos-removed --backend auto
```

## What it guarantees

- **Order:** images are sorted by relative path (natural order by default, or `--order name|mtime`) and written as `00001__<stem>.png`, `00002__<stem>.png`, and so on. `--layout mirror` keeps source subfolders.
- **Timestamps:** every deliverable gets the source file's atime and mtime.
- **Originals are read only.** The input folder is never modified.
- **Manifest:** `<out>/.bgremover/<job>/manifest.json` and `<out>/bgremover-manifest.csv`, rows in input order.
- **Per-item state:** `<out>/.bgremover/<job>/<item>/` holds the original copy, product mask, lasso, diff, previews, and `result.json`.

## The diff lasso score

`kit/server/stage.py` draws a convex lasso around the product and compares the original with the result only inside it.

- `lasso_diff_pixels`: changed pixels (difference of 24 or more out of 255) inside the lasso.
- `lasso_diff_fraction`: changed pixels divided by the lasso area.
- `lasso_diff_score`: `min(100, fraction * 100)`. **A score of 0 means no edits inside the product outline.**
- `lasso_diff_level`: `none` below 0.2%, `low` below 1%, `medium` below 5%, `high` at 5% or more.

The hard gate fails at `medium`/`high`, at 2000 changed pixels, or when `product_delta_max` is above 3. The checks are deterministic. The UI shows the score for every item and explains any alert. The lasso answers "did I cut into the object", but it does not replace looking at the product edge.

## Scrubber

Open an item in the viewer.

- **Remove** paints leftover background away (clears the product mask under the brush).
- **Protect** puts product pixels back (sets the mask under the brush).
- **Smart lasso** draws a loop around a tough patch. The engine re-segments only that crop, keeps the local product, and removes the rest, so it minimizes damage to the object.
- **Apply edits** rebuilds from the automatic mask plus the complete edit list. Edit state is stored in `result.json`, so undo and reset are just different lists.
- **Undo** drops the last edit and re-renders. **Reset to auto** returns to the automatic mask.
- **Wipe** compares original and result. **Diff**, **Masks**, and **Outline** show the evidence.
- Painting inside the product raises the lasso score. That is the guardrail.

## Alerts

Every item is triaged so a large batch can be reviewed by exception.

| Alert | Meaning |
| --- | --- |
| `product_changed` | Max delta inside the eroded product is above 3. The object itself was edited. |
| `object_edits` / `object_edits_low` | Changed pixels inside the product outline. High or medium is an error. |
| `background_leftover` | More than 0.2% of outside pixels are 35+ L levels darker than the paper. A prop or shadow survived. |
| `background_uneven` | Local background variation above 6. Check tape, creases, or a gradient. |
| `background_range` | 1-99 percentile background luminance span above 60. |
| `seam` | Boundary gradient delta above 5. A visible edge may remain. |
| `outline_spots` | Hot spots inside the product outline. Zoom in to confirm. |
| `product_missing` / `product_fills_frame` | Product coverage below 0.5% or above 99.5%. |
| `mask_fallback` | GrabCut was used because rembg is unavailable. Accuracy is lower. |
| `mask_full_frame` | The product was treated as the full frame. Confirm the shot. |

Severity is `ok`, `warn`, or `error`. The batch table and the alert list show the worst alert per item.

## Tests

Windows, using the repo venv:

```bat
.venv\Scripts\python.exe bgremover\tests\test_engine.py
.venv\Scripts\python.exe bgremover\tests\test_batch.py
.venv\Scripts\python.exe bgremover\tests\test_api.py
```

Linux, WSL, or an Ubuntu VM:

```bash
bash bgremover/tests/live_linux.sh
```

The live harness creates a venv (using `uv` when available), installs the dependencies, runs all three suites, then starts the server on port 8799, creates a real batch over HTTP, and checks ordering, timestamps, artifacts, edit, reset, and the manifest. It needs no display and no rembg (the tests use supplied masks). The venv defaults to `~/.cache/bgremover-venv`; override with `BGREMOVER_LINUX_VENV`.

Ubuntu VM setup:

```bash
sudo apt update
sudo apt install -y python3 python3-venv git
# or: curl -LsSf https://astral.sh/uv/install.sh | sh
git clone <repo> photo-pipeline    # or copy the folder
cd photo-pipeline
bash bgremover/tests/live_linux.sh
bash bgremover/run.sh
```

## UI audit (UX loop)

The UI loop is a real-browser pass over the running app:

```bash
python -c "import sys; sys.path.insert(0,'bgremover/tests'); from make_fixture import write_fixtures; print(write_fixtures('bgremover/tools/out/fixtures', 4))"
node bgremover/tools/audit.mjs http://127.0.0.1:8790
```

It drives the form, waits for the batch, opens an item, paints a Remove stroke, applies it, switches views, and repeats at 390x844. It checks console errors, horizontal overflow, unnamed controls, controls under 32px, and text under 12px at desktop, mobile, and dark mode. Screenshots and `ux-audit.json` land in `bgremover/tools/out/`.

It needs `playwright-core` and Chrome or Edge. Override the module path with `PLAYWRIGHT_CORE` and the browser with `BROWSER_CHANNEL`. The checked-in default points at a local Playwright install; adjust it for another machine.

## API

- `POST /api/jobs` with `{input, out?, masks?, backend, format, order, layout, limit, dilate, feather}` starts a batch.
- `GET /api/jobs`, `GET /api/jobs/{id}`, `GET /api/jobs/{id}/items`, `GET /api/jobs/{id}/items/{item}`
- `GET /api/jobs/{id}/events` streams SSE progress.
- `POST /api/jobs/{id}/items/{item}/edit` with `{strokes, regions}`
- `POST /api/jobs/{id}/items/{item}/reset`, `POST /api/jobs/{id}/items/{item}/accept` with `{accepted}`
- `GET /api/jobs/{id}/items/{item}/artifact/{name}`
- `GET /api/jobs/{id}/manifest?format=csv|json`
- `POST /api/jobs/{id}/cancel`, `GET /health`, `GET /api/info`

## Limits

- Output is a uniform background, not an alpha cutout.
- rembg and GrabCut can miss thin parts such as straps and handles. The scrubber and smart lasso are the fix.
- Smart lasso runs segmentation on the selected crop, so it costs more than a brush stroke.
- Jobs live in server memory. Results and manifests persist on disk, but the recent list starts empty after a server restart.
- The app reads server-side paths. It is a local tool, not an upload service.
- The synthetic test images deliberately trigger a background-even warning. Tune thresholds against real photos.

## Layout

```
bgremover/
  __main__.py        serve and batch CLI
  engine.py          render, brush strokes, smart lasso, alerts, artifacts
  batch.py           discovery, order, timestamps, progress, manifest
  jobs.py            in-process job manager and edit rebuild
  server.py          FastAPI routes, SSE, static app
  web/               index.html, app.css, app.js
  tests/             engine, batch, API, live Linux harness, fixtures
  tools/audit.mjs    Playwright UI audit and screenshots
  run.sh
```
