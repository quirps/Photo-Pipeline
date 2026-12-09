# Offloading the background-removal wash to a second PC (git relay)

The CPU-heavy part of staging is the rembg mask/wash in `stage.py`. On a slow PC
it pins the whole machine for the duration of each batch. This splits the work:

- **Slow PC (the one doing review + Chrome extension):** keeps the server, the
  `items.json` batch, review, and the extension. It no longer runs rembg.
- **Fast PC (home, `100.67.69.72`):** pulls the raw frames over **git**, runs the
  wash, and pushes results back.
- The two PCs share no network — only the git remote (`origin`).

This is an **asynchronous / batch** workflow: photos stage after one git round
trip, not instantly. Leave enough time between uploading and filling the bulk
imaging page.

## Enabling it on the slow PC

The launchers set `PIPELINE_STAGE_EXTERNAL=1` (in `start-server.ps1` /
`server-start.bat`). With it on, new uploads stay `queued` and are never washed
locally. Restart the server after changing it. To go back to local staging, set
it to `0` and restart.

Check state any time:

```
python kit\tools\stage_bus.py status
```

## Round trip

### 1. Slow PC — export queued frames

```
python kit\tools\stage_bus.py export
git add stagebus
git commit -m "stagebus: export jobs"
git push origin main
```

This copies each queued raw frame into `stagebus/in/<stageId>/` with a
`job.json` recording barcode, frame id, and the resolved stage mode
(`wash`/`clean`/`light`/`legacy`) plus the glass flag.

### 2. Fast PC — pull, wash, push

One-time setup (Windows, from the repo root of the clone):

```
python -m venv venv
venv\Scripts\python -m pip install -r kit\server\requirements.txt
venv\Scripts\python -m pip install -r kit\server\requirements-cleanup.txt
```

`rembg` downloads the U2Net model on first use (`%USERPROFILE%\.rembg\models`).
If it OOMs on a heavy model, set `BGR_MODEL=u2net` before running.

Each batch:

```
git pull
venv\Scripts\python kit\tools\stage_bus.py worker --push
```

`worker` writes `stagebus/out/<stageId>/` (cleaned.png + previews + result.json
+ done.json) and `--push` commits and pushes the results. Use `--limit N` to do
a few at a time and `--bus <dir>` to point at a different queue.

### 3. Slow PC — import results

```
git pull
python kit\tools\stage_bus.py import
```

`import` copies the artifacts into `cleanup/<stageId>/` and flips each frame to
`done` by POSTing to `http://127.0.0.1:8787/api/items/{barcode}/frames/{frameId}/stage-done`.
If the server is down it writes `items.json` directly (restart the server after).
Imported jobs are pruned from `stagebus/`; commit that removal.

Then review as normal and let the extension fill the page.

## Notes

- `stagebus/in` and `stagebus/out` carry image binaries through git. They are
  deleted after import; commit the prune so history stays lean-ish.
- The worker uses the exact same `stage.render_to_dir` as the in-process queue,
  so artifacts and metrics are identical.
- Per-item `stage_mode` and the `glass` flag are honored (resolved at export
  time from `items.json`).
- Change the stage default with `PIPELINE_STAGE_MODE` on the fast PC if needed;
  export already bakes the resolved mode into each `job.json`.
- Stale demo frames with missing source paths are skipped by `export`.
