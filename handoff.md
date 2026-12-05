# PhotoPipeline handoff - 2026-12-04

Status: bug #1 and bug #2 patched and deployed 2026-12-04 12:58; rest of this
doc still applies. This supersedes `HANDOFF-2026-12-03.md`.
Server is running on 8787 (FastAPI) and 8788 (HTTPS capture proxy).
Extension is **0.6.6** (`site.js` 0.4.7, `sessions.js` 0.6.2, `background.js` current).

### Default stage is now a paper wash 2026-12-04 15:43

Operator rejected the flat-white `clean_stage()` background and the "easy"
sample set. New default is `wash`, implemented in `kit/server/stage.py ->
wash_stage()` and used by `batch.STAGE_MODE=wash`:

- Keeps the **same paper** background: robust clean-paper seed (ignores specks,
  print, shadow ring, cast shadows), low-frequency field + paper grain, blended
  over the background outside the product. No flat white, no background
  removal, no hard cutout.
- Product copied untouched. Normal items use margin **0.5% / feather 3 px** so
  the shadow ring is washed; glass (`glass: true`) uses **2.5% / 6 px** and
  drops prop suppression, so stems/bases survive.
- Printed-paper props (instruction sheets/flyers) that u2net labels as product
  are detected (bright, low saturation, printed ink, touches background), hulled
  and removed from the product mask so the wash covers them. This fixes NMZ9080
  and NMZ9082.
- Env: `PIPELINE_WASH_MARGIN_PCT`, `PIPELINE_WASH_FEATHER`,
  `PIPELINE_WASH_GLASS_MARGIN_PCT`, `PIPELINE_WASH_GLASS_FEATHER`,
  `PIPELINE_WASH_PROP_MIN_INK`, `PIPELINE_WASH_PROPS` (0 disables prop
  suppression). `clean` stays as an optional pure-white mode;
  `light` and `legacy` still exist. `stage_mode` now accepts `wash`.
- Restaged the tough frames in `wash`: NCM9339/0001, NMB16350/0001,
  NRC25052/0001, NMZ9079/0001, NMB16398/0001, NMZ9082/0002, NNB5805/0001,
  NMZ9091/0001 (NMZ9080/0001 and NMZ9093/0001 were also restaged). All report
  `mode=wash`, `mask_source=rembg`, `product_delta_max=0`, rule pass, hard gate
  false.
- New report: `http://127.0.0.1:8787/reports/samples-latest/` ->
  `samples-20261204-155027` (8 cards, reordered with 3 featured examples:
  NCM9339 dark backdrop/prop, NMZ9082 printed sheets, NRC25052 hanger/creases;
  plus NMZ9079 RC-truck sheet, NMB16398 crease, NMB16350 shadow band, NNB5805
  doll, NMZ9091 glass). Featured quick-look contact sheet link is in the intro.
  Size slider + draggable before/after + diff heat map.
- Files: `kit/server/stage.py`, `batch.py`, `app.py`, `static/stage.html`;
  installed copies updated; server restarted. Backup:
  `backups/pp-backup-20261204-152952-wash-stage`.

### Patch applied 2026-12-04 12:58 (bug #1 + bug #2)

- `kit/server/app.py -> stage_parts()`: every session card now becomes a `parts`
  entry even with no staged frames; it gets `frames: []`, `available: []`,
  `selected: []`, `pending: true`, `missing: true`, and `noItem: <bool>` (true =
  no pipeline item exists yet). The separate `missing` list is now empty.
- `kit/server/static/stage.html`: those cards render normally; badge shows
  "No item yet" / "No photos yet"; Add photos works, Update stays disabled at 0.
- `kit/extension/site.js`: grid MutationObserver now tracks `knownParts`, takes
  the newest unseen card, debounces 400ms, and calls `select()` so a scan shifts
  the target. Grow-only `knownParts` prevents a same-card re-render from firing.
- Deployed to installed `server\`, `server\static\`, `extension\`; server
  restarted; `/api/stage/parts?session=...` verified to return zero-frame cards.
  Backups: `backups\pp-backup-20261204-125817-staging-fix`.
- Operator must reload the extension in `chrome://extensions` AND reload the
  company page (content scripts do not re-inject into an already-open tab).

### Patch applied 2026-12-04 13:16 (photos landing in the upload area)

Symptom: one relay/auto-push put staged photos in the page's global upload area
instead of on the part card. Cause: `setCardPhotosInPage()` captured the item
object and card node, then clicked Reset (which re-renders `items`/the grid) and
handed the now-stale object to `processFilesForItem`, so the site routed the
files to the upload area.

- `background.js`: `setCardPhotosInPage` no longer clicks the card's Reset
  button. The site labels Reset "Return photos to the upload area", so clearing
  with it is what sent the card's staged photos there. Relay now deletes each
  old photo via the per-photo Remove button (confirm modal), then adds the
  curated set.
- `setCardPhotosInPage`, `pushPageImages`, and `replaceCardPhotoInPage` now
  re-resolve the live item/card after any re-render (and wait for the card to
  reappear) before calling `processFilesForItem`.
- They also verify the files actually attached (poll card thumbnails /
  `item.images`); on failure they return an error instead of a false success, so
  `/relayed` is not marked and the staging keeps the photos for a retry.
- Auto-push (`autoPush`) no longer assumes success when the page returns no
  frame ids; it reports only confirmed frames, and `site.js` surfaces a rejected
  auto-push instead of silently swallowing it. So a misrouted frame is retried
  rather than marked done.
- `site.js` bumped to 0.4.7; content-script version guard means the company tab
  must be reloaded for it to take effect.
- Manifest bumped to 0.6.6. Backups:
  `backups\pp-backup-20261204-131607-relay-attach-fix`.
- Reload the extension in `chrome://extensions` to load the new service worker.

### Patch applied 2026-12-04 13:23 (glass photos: dark-grey backdrop -> white)

Symptom: staged glass shots came out with a very dark grey backdrop. Cause:
`stage.lightness_stage()` (default `STAGE_MODE=light`) did a 1%-99% percentile
stretch, which on a low-contrast light-grey paper dragged the background down to
mid/dark grey.

- `kit/server/stage.py -> lightness_stage()` now estimates the paper tone from
  the bright neutral border and scales it to `target_white` (252), weighting
  each pixel by how background-like it is (LAB distance, darker-than-paper,
  gradient). Background goes white; coloured/dark product and glass edges keep
  their tone (no hard background removal, so clear glass is not erased).
- New metrics/params: `paper_level`, `white_gain`, `background_p90`,
  `whitened_fraction`, `white_target`.
- Restaged the recent glass/test items NMZ9082/9086/9079/9093; verified
  `background_p90` 253-254. Backups:
  `backups\pp-backup-20261204-132314-white-backdrop`.
- Keep `PIPELINE_STAGE_MODE` unset/`light`; `legacy` still composites the raw
  paper field and can stay grey.
- `restage_frame` now calls `CURATION.clear_relayed(barcode)`: re-staging
  rewrites the cleaned image without changing frame ids, so the old relayed
  marker is cleared and staging shows the part as pending again. Adds a
  `clear_relayed()` method in `curation.py`.
- The four glass/test parts are now all `pending=True`; click Update main page
  from staging to replace the dark-background copies on the company page.

### Glass whitening default lowered 2026-12-04 13:44

NMZ9091 (ANKENY glasses) at target 252 was too bright / washed out. The default
is now **238** (`PIPELINE_WHITE_TARGET`) with `PIPELINE_WHITE_MAX_GAIN=2.2`;
NMZ9091 was re-staged at 238 (`background_p90` 239, `object_delta_mean` 72.9).
The target is env-configurable in `stage.py`, so it can be inched up
(238 -> 242 -> 246) after a restart + re-stage. See `glass-notes.md` (same
folder) for the glass-item log and tuning procedure; update it whenever a glass
item is shot/restaged.

### Temporary glass flow 2026-12-04 (natural paper, not white)

Added a separate glass flow as a stopgap until the real background remover lands
Monday. Per-item `glass` flag; staging page has a **Glass** button that toggles
it and re-stages the part (`POST /api/items/{barcode}/glass`).

- `batch._stage` calls `stage.glass_stage()` when the item is glass.
- `glass_stage()` uses the installed offline rembg/u2net mask
  (`cleanup._rembg_mask`, threshold 96), fills holes and drops specks, dilates
  by 2% of the short side + 4 px feather (generous, so thin stems are not
  clipped), then blends the estimated real paper (`_paper_field` +
  `_paper_texture`) over the background outside that mask. Blemishes are
  covered but the paper keeps its natural tone; it is **not** forced white.
- Falls back to `lightness_stage` if rembg is missing or the mask coverage is
  implausible. Result: `mode=glass`, `mask_source=rembg`,
  `metrics.paper_level`, `metrics.background_p90` (natural ~163-173),
  `metrics.glass_mask_coverage`.
- NMZ9091 (ANKENY) and NMZ9093 (plain) are `glass=true`: grey paper tone kept,
  blemishes gone, stems intact. NMZ9086 (REDHAWK) u2net still misses the left
  stem/base, so leave Glass off for that one until Monday's remover/retake.
- Files: `kit/server/stage.py`, `batch.py`, `cleanup.py`, `app.py`,
  `static/stage.html`. Backups: `pp-backup-20261204-135453-glass-mode` (flow),
  `pp-backup-20261204-140640-glass-natural` (natural fill).
- Monday: swap the mask source inside `glass_stage()`; the flag/API/UI/restage
  flow stays. Details and the glass-item log are in `glass-notes.md`.

### Comparison report

`server/static/reports/compare-latest/` redirects to the latest before/after
report. Each card has a draggable before/after and a pixel-change heat map, plus
a size slider for thumbnails. Regenerate with the script pattern in the
opencode temp notes; regenerate after any restage.

### (Superseded 15:43) Clean white background for every non-glass item 2026-12-04 14:23

> This flat-white approach was **rejected by the operator**; the default is now
> the paper `wash` (see the 15:43 section at the top). Kept for history.

Operator: even normal items show paper defects/shadows far more than the Canon
T7 shots; remove them at all costs. The old white-lift made every speck and cast
shadow *more* visible because it brightened the paper without removing anything.
New default stage mode is `clean`:

- `stage.clean_stage()`: rembg/u2net product mask (threshold 96), fill holes,
  drop specks, erode ~0.1% of the short side (1-2 px) + feather ~0.15%, then
  replace **all** background with flat white (`PIPELINE_CLEAN_WHITE`, default
  250). Defects and cast shadows are gone; the product body is untouched. Falls
  back to `lightness_stage` if rembg is missing or coverage is implausible.
- `batch.STAGE_MODE` default is now `clean`; glass items still take the natural
  paper flow (`glass=true`), and `stage_mode` per item overrides the default:
  `POST /api/items/{barcode}/stage-mode` body `{"mode":"clean|light|legacy|auto",
  "restage":true}`. `auto` clears the override/uses the default.
- NMZ9086 is set to `stage_mode="light"`: clean's u2net mask misses its left
  stem/base, so flat white would erase it. Leave that one on the lift until the
  Monday remover.
- Restaged NMZ9082 (5 frames), NMZ9079 (6), NRC25052 (2); all report
  `mode=clean`, `background_p90=251`. Report: `compare-latest` -> the 14:23 run.
- 6-type sample page for review: `reports/samples-latest` (camera, balloon
  lights, sweater, RC truck, action figures, doll). One frame per item.
- Phone capture: JPEG quality 0.92 -> 0.95; the HUD now shows the actual stream
  resolution and flags a low-res stream (<1440 short side). 4K is still
  requested. The remaining sharpness gap vs the T7 is the phone video
  stream/sensor; the processing was what made the defects so obvious.
- Files: `kit/server/stage.py`, `batch.py`, `app.py`,
  `static/capture.html`; installed copies updated; server restarted. New-state
  backup: `pp-backup-20261204-1423-clean-bg`. To roll back to the pre-clean
  behavior: restore `pp-backup-20261204-135453-glass-mode` (server logic) +
  `pp-backup-20261204-140640-glass-natural` (natural glass stage.py) +
  `pp-backup-20261204-133246-capture-zoom` (capture.html).

### Patch applied 2026-12-04 13:32 (phone capture zoom)

Symptom: no way to zoom on the phone capture page, so tiny labels were hard to
shoot close-up.

- `kit/server/static/capture.html`: added digital zoom (1x-4x) with a right-side
  +/- control, pinch-to-zoom, mouse wheel, and double-tap to reset.
- The video is CSS-scaled for preview; `captureFrame()` now maps the guide using
  the *untransformed* layout size and shrinks the source crop by the zoom factor,
  so the saved 1:1 photo matches the zoomed view.
- Requests a bigger stream (`3840x2160` ideal) so zoomed crops still have real
  pixels; output is clamped to 800-1600 px for legibility.
- Served from the installed `server\static` immediately; reload `/capture` on the
  phone. Backup: `backups\pp-backup-20261204-133246-capture-zoom`.
- Note: the Android relay APK drives the Canon over PTP; its Java source is not
  in the kit, so there is no software zoom there. This zoom is the phone-camera
  capture page.

## The two bugs the operator reported last

1. **"Open staging page doesn't show the part at all."**
2. **"When scanning a new item it doesn't shift the target to that item."**

### Root cause for #1 (confirmed from live data)

The staging page is **strictly session-scoped** and only renders parts that have at
least one **staged** frame (`stage.status == "done"`). Parts in the session that
have no staged frames are only listed as plain text under "missing", not as cards.

Live evidence at handoff time:

```
session 2026-12-04-001: cards=[NRC25052]              stageParts=[NRC25052]
session 2026-12-04-002: cards=[NRC25081,NMB4843]      stageParts=[]   missing=[NRC25081,NMB4843]
session 2026-12-04-003: cards=[NRC25086,NRC25084]     stageParts=[]   missing=[NRC25086,NRC25084]

NRC25052 frames=2 stageStates=done,done
NRC25081 frames=0
NMB4843  item does not exist
NRC25086 item does not exist
NRC25084 item does not exist
```

So the page is behaving as coded: those parts have no staged photos, so no card.
The operator expects to see the part even with zero photos so they can add photos
from staging. Fix: render session cards even when `frames` is empty.

Where:
- `kit/server/app.py` -> `stage_parts()`. It builds `parts` only from
  `_stage_frames(item)` and pushes unmatched session cards into `missing`.
- `kit/server/static/stage.html` -> `refresh()`, `renderPart()`. Cards are only
  created for `data.parts`; `data.missing` is rendered as a text line.

Recommended change:
- In `stage_parts()`, for every session card not present in `parts`, emit a part
  entry with `barcode/partNumber/title`, `frames: []`, `available: []`,
  `missing: true`, and `pending: true`. Mark the item as "no item in pipeline yet".
- In `stage.html`, render those as normal cards (0 photos, "Add photos" available).
  Keep the missing text list or remove it.
- Note: a company-page scan alone does **not** create a pipeline item. A pipeline
  item only exists after a photo is uploaded for that barcode (see `ingest_frame`
  in `app.py`). That is why some session cards have no item at all.

### Root cause for #2

`site.js` never auto-selects a newly scanned card. It only:
- selects when the operator clicks a card (document click handler), and
- repaints the gold ring in the grid `MutationObserver` (`paint()` only).

There is no "new card appeared -> select it" logic.

Where:
- `kit/extension/site.js` -> click handler (~"Click any part card").
- `kit/extension/site.js` -> grid `MutationObserver` near the bottom; it calls
  `paint()` in a `requestAnimationFrame`.

Recommended change:
- In the grid observer, track previously seen part numbers (`knownParts` Set).
- On mutation, compute current parts; for any new part, call `select(part)`.
- Only auto-select when the operator has not manually locked a target, or always
  select the newest card (the operator explicitly wants scanning to shift target).
- Keep a guard so a re-render of the same cards does not re-trigger.

## Secondary bug found while diagnosing

**Session images are not captured.** Sessions show `imageCount: 0` even with
`cardCount > 0`. `sessions.js -> readCards()` only includes images whose
`data-img`/`src` starts with `data:`; company cards may hold remote URLs or no
image bytes at snapshot time. Staging itself does not depend on session images
(it uses pipeline staged frames), but session restore does.

Decision needed: either capture card image URLs/blobs on snapshot, or stop storing
session images and rely on pipeline frames.

## Current architecture (as built)

Flow: camera/phone -> local FastAPI -> staged frames -> desktop staging page ->
extension relays curated set to company Bulk Imaging card.

### Server (`%LOCALAPPDATA%\PhotoPipeline\kit\server`, installed copy at `..\server`)

- `app.py` - all routes; `sessions.py` - day-scoped session store; `curation.py` -
  per-part selected frame IDs for staging; `batch.py` - items.json + stage queue;
  `stage.py`, `cleanup.py`, `focus.py`, `blur.py`, `judge.py`, `partmeta.py`.
- HTTPS camera proxy: `capture_https.py` on 8788 (CA-signed cert; CA at
  `/ca.crt`; phone installs it once).
- Static pages: `static/index.html` (local Batch Imaging), `static/stage.html`
  (staging), `static/capture.html` (phone 1:1 camera), `static/mobile.html`,
  review/verify, `static/pipeline-relay.apk`.

Key endpoints:
- Sessions: `GET/POST /api/sessions`, `GET/PUT/DELETE /api/sessions/{id}`,
  `PUT/GET /api/sessions/{id}/image/{hash}`, `GET /api/sessions/status`.
- Staging: `GET /stage`, `GET /api/stage/parts?session=<id>`,
  `PUT /api/stage/{barcode}`, `POST /api/stage/{barcode}/relayed`,
  `DELETE /api/stage/{barcode}` (reset curation),
  `DELETE /api/stage/{barcode}/frames/{frame_id}` (delete one photo; removes the
  source JPEG under `STORAGE` and the `CLEANUP_ROOT/<stageId>` folder).
- Items/frames: `/api/items`, `/api/items/{barcode}`, `/api/items/{barcode}/staged`,
  `/api/items/{barcode}/manifest`, `/upload`, `/api/selection`.
- `stage.status` values: queued / running / done / error. Only `done` frames are
  staged/exposed to staging.

Data paths (installed root `%LOCALAPPDATA%\PhotoPipeline`):
- `storage\` uploaded frames
- `cleanup\<stageId>\` cleaned artifacts (deleted with a frame)
- `data\items.json` pipeline items
- `data\sessions\` sessions (+ `guard.json` daily-rule guard)
- `data\curation.json` per-part selection for staging
- `data\certs\` capture CA + leaf cert

### Extension (`%LOCALAPPDATA%\PhotoPipeline\kit\extension`, installed copy at `..\extension`)

Manifest 0.6.4 content scripts:
- `http://127.0.0.1/*`, `http://localhost/*` -> `content.js`, `stage.js`
- company Bulk Imaging / `/hub/` -> `site.js`, `notify.js`, `sessions.js`

Scripts:
- `site.js` - bottom-right "Pipeline fill" dock, target ring, click-to-target,
  auto-push staged images, "Open staging" button, "Sessions" button.
- `sessions.js` - session per tab (sessionStorage key `pp-session-id`), snapshots
  company cards/images, session pill/panel, session restore, `__ppSessionsEnsure`.
- `notify.js` - AI flag watcher, brightness/darken fix (remove/replace modal),
  condition notifications.
- `stage.js` - bridge on the local staging page: forwards `relay` and `context`
  postMessages to the service worker and replies.
- `background.js` - service worker: server calls, tab injection, all message
  handlers (`pipeline:stage-relay`, `pipeline:open-stage`,
  `pipeline:stage-context`, session handlers, fill/adjust/match).
- `content.js` - small overlay for the local pipeline page.

Message flow for staging:
1. Company page scan adds a card; `sessions.js` snapshots cards into a session and
   stores id in that tab's `sessionStorage`.
2. "Open staging" -> `pipeline:open-stage` with sender tab id + session ->
   background `openStage()` opens `/stage?session=<id>&tab=<tabId>`.
3. `stage.html` gets context (`pipeline:stage-context`) and fetches
   `/api/stage/parts?session=<id>` (strict filter server-side).
4. Operator deletes unwanted photos (`DELETE /api/stage/{barcode}/frames/{id}`),
   then "Update main page" posts `relay` -> `stage.js` ->
   `pipeline:stage-relay` -> `stageRelay()`.
5. `stageRelay()` finds the company tab (trusts provided `tabId` first, else
   `looksLikeBulkPage`), fetches selected previews as data URLs, executes
   `setCardPhotosInPage()` in the company page MAIN world, then POSTs
   `/api/stage/{barcode}/relayed`.
6. `setCardPhotosInPage()` clears the card (site Reset button, modal fallback),
   adds curated files via `processFilesForItem`, never exceeds 7.

Staging page behavior now:
- Strictly session-only. No "show all parts" fallback.
- All photos on a card are the relay set; red X deletes a photo and frees disk.
- Click part header or Target button to set `/api/selection` (camera target).
- Update disabled above 7 photos; shows "need X more" below 5.
- If no session: message "Scan a part on the Bulk Imaging page for this tab, then
  open staging from there."

## What was fixed recently

- Camera HTTPS now uses a private CA (phone installs `/ca.crt`); 1:1 square guide
  and square capture in `capture.html`.
- Perceptual-hash dedup: `app.py` stores `dhash`, marks older near-duplicates
  `supersededBy`; `/staged` groups to newest and exposes `receivedMs`.
  `background.js` holds auto-push until the item is quiet and only pushes newest.
- Remove-photo modal hardened in `replaceCardPhotoInPage()` (force-close, timeouts).
- Sessions: disk-backed, day-scoped, 100 cap, watcher/guard.
- Staging relocation: strict session filter, delete-photo endpoint, tab-trust relay.
- Dock auto-injection broadened to company `/hub/` pages; dock opens by default.
- Relay no longer requires URL to contain `BulkImagingPage`; it trusts `?tab=`.

## Known landmines

- **Concurrent edits happened.** Files were modified by another process around
  11:38-11:40 on 2026-12-04. `kit` and installed copies are currently in sync after
  our deploys, but always edit `kit` and redeploy. Backups are under `backups\`.
- **Content-script version guards.** `notify.js` and `sessions.js` refuse to start
  if an older instance is already in the page. After updating the extension you
  must reload the company page (not just the extension) or the old watcher stays.
- **Two copies.** Edit `...\PhotoPipeline\kit\...`; the install `server\`,
  `extension\`, `tools\` are runtime copies. Static files copied to installed
  `server\static` are served immediately; Python changes need a server restart.
- **Two uvicorn risk.** Start the installed server only with `start-server.ps1`
  (sets `PIPELINE_STORAGE/DATA` to install root). Manual uvicorn from
  `...\server` writes `server\storage|data` (stray data). Use `Get-NetTCPConnection`.
- **Session semantics.** A session is created from the cards present on the company
  page in that tab. Scanning on the company page alone does not create a pipeline
  item; uploading a photo does. A clean session needs a fresh/empty company page
  in a new tab before the first scan.
- **`readCards()` selector.** `sessions.js` uses
  `container.querySelectorAll(":scope > .bi-card")`; `site.js` uses
  `#itemsContainer .bi-card` (descendant). If the site nests cards, sessions may
  capture fewer cards than site.js. Consider making both descendant selectors.
- **Staging only shows staged frames.** Parts with queued/running/error stage, or
  no uploaded frames, do not render as cards (see bug #1).
- **Phone/app paths.** Phone camera: `https://192.168.1.145:8788/capture`; staging:
  `http://127.0.0.1:8787/stage` (use 127.0.0.1 on the desktop so the extension
  bridge is active); local intake `http://127.0.0.1:8787/`.
- **CA install.** Android: Settings -> Security and privacy -> search "certificate"
  -> Install a certificate -> CA certificate -> `photopipeline-ca.crt`.

## Next steps (in order)

1. **Bug #1 - render session parts with zero staged frames.**
   - `app.py stage_parts()`: add session cards missing from `parts` as entries with
     `frames: []` and `missing: true`; include whether a pipeline item exists.
   - `stage.html refresh()/renderPart()`: render those cards (0 photos, Add photos,
     Update disabled until >0). Keep "missing" text if useful.
   - Optional: surface stage errors (`stage.status == "error"`) with the error text.
2. **Bug #2 - auto-target on scan.**
   - `site.js`: add `knownParts` and select new card(s) in the grid MutationObserver.
   - Ensure manual target clicks are respected; decide whether a newly scanned card
     always wins (operator asked for it to shift, so yes).
3. **Session images.** Decide capture strategy or drop image storage from sessions.
4. **End-to-end test relay** with a part that has staged frames (e.g. NRC25052):
   open staging from the company tab, delete down to <=7, Update, confirm the card
   is replaced. If it fails, capture the exact error and the console `[PP-*]` logs.
5. Clean up stale test sessions/items if desired (`DELETE /api/sessions/{id}`;
   no item-delete route exists, remove frames individually).
6. Update `AGENTS.md` after the next stable pass; this file is the live handoff.

## Handy commands

```powershell
$root = "$env:LOCALAPPDATA\PhotoPipeline"

# health / ports
Invoke-RestMethod http://127.0.0.1:8787/health
Get-NetTCPConnection -LocalPort 8787,8788 -State Listen

# sessions and what staging sees
Invoke-RestMethod http://127.0.0.1:8787/api/sessions
$id = "2026-12-04-001"
Invoke-RestMethod "http://127.0.0.1:8787/api/sessions/$id" | ConvertTo-Json -Depth 6
Invoke-RestMethod "http://127.0.0.1:8787/api/stage/parts?session=$id" | ConvertTo-Json -Depth 6
Invoke-RestMethod "http://127.0.0.1:8787/api/stage/parts"   # all staged parts

# inspect one part's frames + stage states
Invoke-RestMethod "http://127.0.0.1:8787/api/items/NRC25052" |
  Select-Object -ExpandProperty frames |
  Select-Object frameId,@{n='stage';e={$_.stage.status}}

# restart installed server (sets correct storage paths)
$l = Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue
if ($l) { Stop-Process -Id $l.OwningProcess -Force }
Start-Process powershell -ArgumentList "-NoProfile","-ExecutionPolicy","Bypass","-WindowStyle","Hidden","-File","$root\start-server.ps1"

# restart HTTPS capture proxy
$p = Get-NetTCPConnection -LocalPort 8788 -State Listen -ErrorAction SilentlyContinue
if ($p) { Stop-Process -Id $p.OwningProcess -Force }
Start-Process powershell -ArgumentList "-NoProfile","-ExecutionPolicy","Bypass","-WindowStyle","Hidden","-File","$root\start-capture-https.ps1"
```

Browser checks on the company page console:
- `[PP] target script loaded ...`
- `[PP-sess] session manager loaded ...`
- `new MutationObserver` + `select()` after scan (once bug #2 is fixed)
- `document.querySelectorAll("#itemsContainer > .bi-card").length`
  vs `document.querySelectorAll("#itemsContainer .bi-card").length`
