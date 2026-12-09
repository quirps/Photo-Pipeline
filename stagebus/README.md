# stagebus — git transport for offloaded background removal

This folder is a **transport queue** on git, not a runtime store. It lets a slow
PC skip the CPU-heavy rembg wash and hand it to a fast PC.

Flow (see `kit/docs/offload-home.md` for the full walkthrough):

1. Slow PC: `python kit/tools/stage_bus.py export` copies queued raw frames +
   `job.json` into `stagebus/in/<stageId>/`. Commit and push.
2. Fast PC: pull, `python kit/tools/stage_bus.py worker --push` runs the wash and
   writes `stagebus/out/<stageId>/` (artifacts + `result.json` + `done.json`).
3. Slow PC: pull, `python kit/tools/stage_bus.py import` copies the artifacts
   into the server's `cleanup/<stageId>/` and flips the frames to `done`
   (via `POST /api/items/{barcode}/frames/{frameId}/stage-done`, or directly
   into `items.json` if the server is down). Imported jobs are pruned.

`in/` and `out/` contain image binaries. They are removed after import; keep the
bus small by committing the prune. Everything here is safe to delete once
imported.
