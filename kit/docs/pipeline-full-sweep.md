# Photo Pipeline — FULL SWEEP & remediation runbook (home PC)

> Status: **too many inconsistent / bad states**. This is the deep-dive audit +
> fix plan. Run the hardening on the **home PC** (it has rembg/GPU). Do detection
> against the **main server** (the work PC that owns `storage/`, `cleanup/`,
> `data/` — the home PC does not have that live data). Move photos to the home PC
> for heavy re-staging only via the **git stage bus** or the **phone relay** —
> never by committing photos to this **PUBLIC** repo.

---

## 0. Hard rules

1. **Do not run rembg/wash on the work PC** — it OOMs (“bad allocation”). Heavy
   (re)staging only on the home PC.
2. **The repo is PUBLIC.** Never commit photos, tokens, or `stagebus/out`
   binaries. Push code/docs only.
3. **Push after every commit** (`git push origin main`).
4. The **work PC** owns live data; the **home PC** owns compute. Detection runs on
   the work PC; re-staging runs on the home PC; results come back over git/phone.
5. Every fix lands with a test in `bgremover/tests/` or `kit/tools/` where it
   makes sense, so these bad states can’t silently return.

---

## 1. Architecture snapshot

| Piece | Port | Machine | Notes |
|---|---|---|---|
| Main FastAPI server | 8787 | work PC | `server/app.py`; batches, review, sessions, cleanup artifacts |
| Capture HTTPS proxy | 8788 | work PC | `capture_https.py` (phone camera over https) |
| Home stage service | 8789 | home PC | `kit/tools/stage_service.py` (rembg wash + vision check) |
| Batch background remover | 8790 | either | `python -m bgremover serve` (standalone) |
| Chrome extension | — | work PC Chrome | fills bulk-imaging page; `kit/extension` |

External staging: launchers set `PIPELINE_STAGE_EXTERNAL=1`, so the work server
never runs rembg; uploads that aren’t pre-staged stay `queued`.

Data (work PC):
```
storage/            raw originals (…-orig.jpg for relayed shots)
cleanup/<stageId>/  cleaned.png, previews, result.json, trace.json
data/items.json     STORE (items → frames → stage{id,status,mode,metrics,ai})
data/sessions/      per-tab session snapshots (cards)
data/trace.jsonl    append-only event log
```

---

## 2. Invariants — the sweep must prove ALL of these

- **I1 Unique stage dir.** No two frames share a `stage.id`; `cleanup/<id>` exists.
- **I2 Done ⇒ artifacts.** `stage.status==done` implies `cleaned.png` +
  `cleaned-preview.jpg` + `result.json` exist in `cleanup/<id>`.
- **I3 Raw intact.** `frame.name` exists in `storage/`; `frame.path` points at it.
- **I4 Cleaned matches its raw.** The cleaned image is derived from **this**
  frame’s raw, not another item’s (dHash distance small). The old move bug broke
  this.
- **I5 Correct barcode.** Frame belongs to the item the camera targeted at shutter;
  no blank barcode on pre-staged uploads; app “Barcode override” blank; extension
  ON so scanning updates selection.
- **I6 Relay capacity.** Each item has **5–7** selected frames before relay
  (`Update main page` disables at >7).
- **I7 Sessions sane.** One current session per bulk tab; the staging page binds
  to the newest session that **contains the active barcode**; no duplicate / empty
  sessions piling up.
- **I8 Relay integrity.** Relayed previews are distinct (no duplicate images);
  `relayedFrameIds` equals what the page shows; `pending` clears; the page error
  text is captured when a partial attach happens.
- **I9 No stuck work.** No frame stuck `queued`/`running` (external staging leaves
  pre-export frames only; after export it must be `done`).
- **I10 Traced.** Every `upload` / `move` / `decision` has a `data/trace.jsonl`
  line and a `cleanup/<id>/trace.json`.
- **I11 Staging honest.** `result.json` records `mode`, `mask_source`, `params`,
  and `ai` (vision decision). AI veto is OFF by default (`PIPELINE_STAGE_AI_VETO=0`).
  Paper gate skips record `wash_skip_reason`.

---

## 3. Bug classes observed (root cause → status)

| Symptom | Root cause | Status |
|---|---|---|
| “Can’t move a photo to another item” | `move_frame` re-queued staging; external → never finished; artifacts deleted | **Fixed** (move preserves cleaned) |
| New 154 photo shows old 158 (wrong image) | `move` reused source `stage.id` → two frames shared one cleaned dir | **Fixed** (move copies to a fresh unique dir); 1 legacy case repaired |
| NCP149 5 staged but 4 on page + error | two frames shared one cleaned image → company page deduped → relay waited for 5 | **Fixed** for new moves; re-relay NCP149 |
| Staging “not syncing” on scan / NCP159 overwrote NCP161 | staging bound to a stale session; a hack injected only the active item | **Fixed** (bind newest session containing active; hack removed) |
| Background not removed, blemishes survive | Gemini-Lite vetoed the wash (`remove=false`) | **Fixed** (AI veto opt-in; default off) |
| Shirt around tag erased | wash rebuilt non-paper background | **Fixed** (paper gate: only neutral uniform paper is rebuilt) |
| Photos land on wrong item | app target stale (selection lag / extension off / barcode override) | **Mitigated** (freshest target at shot, 0.7s poll); verify override blank |

Residual risk to sweep: **legacy cross-linked stage dirs** created before the move
fix (a frame can still show another item’s cleaned image). Detection below finds
these; re-stage on the home PC.

---

## 4. Detection — run on the MAIN-SERVER PC (light, no rembg)

Save as `kit/tools/sweep_report.py` and run with the server’s venv:

```python
#!/usr/bin/env python3
"""Audit the live pipeline for bad states. Read-only. No rembg."""
import base64, collections, json, os, sys, urllib.request
import cv2, numpy as np

BASE = os.environ.get("PIPELINE_SERVER_URL", "http://127.0.0.1:8787")
ROOT = os.environ.get("PIPELINE_ROOT", ".")
STORAGE = os.path.join(ROOT, "storage")
CLEANUP = os.path.join(ROOT, "cleanup")

def get(path):
    return json.load(urllib.request.urlopen(BASE + path, timeout=15))

def dhash(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, (9, 8))
    diff = g[:, 1:] > g[:, :-1]
    return "".join("1" if b else "0" for b in diff.flatten())

def hamming(a, b):
    return sum(c1 != c2 for c1, c2 in zip(a, b)) if a and b else 99

def main():
    items = get("/api/items")["items"]
    shared = collections.defaultdict(list)
    problems = []
    for it in items:
        bc = it["barcode"]
        frames = it.get("frames", [])
        if len(frames) > 7:
            problems.append((bc, "-", f"over capacity: {len(frames)}/7 cannot relay"))
        for f in frames:
            sid = (f.get("stage") or {}).get("id") or ""
            if sid:
                shared[sid].append((bc, f["frameId"]))
            st = f.get("stage") or {}
            if st.get("status") in ("queued", "running"):
                problems.append((bc, f["frameId"], f"stuck stage {st.get('status')}"))
            d = os.path.join(CLEANUP, sid)
            if st.get("status") == "done":
                for art in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
                    if not os.path.isfile(os.path.join(d, art)):
                        problems.append((bc, f["frameId"], f"missing artifact {art}"))
            raw = os.path.join(STORAGE, f.get("name") or "")
            cp = os.path.join(d, "cleaned-preview.jpg")
            if os.path.isfile(raw) and os.path.isfile(cp):
                a = cv2.imread(raw); b = cv2.imread(cp)
                if a is not None and b is not None:
                    dist = hamming(dhash(a), dhash(b))
                    if dist > 20:
                        problems.append((bc, f["frameId"], f"cleaned/raw mismatch dhash={dist} (stage {sid})"))
    for sid, refs in shared.items():
        if len(refs) > 1:
            problems.append(("SHARED", sid, f"shared stage dir by {refs}"))

    print(f"items={len(items)} problems={len(problems)}")
    for bc, fid, msg in problems:
        print(f"  [{bc}/{fid}] {msg}")
    out = os.path.join(ROOT, "data", "sweep_report.csv")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("barcode,frame,problem\n")
        for bc, fid, msg in problems:
            fh.write(f'"{bc}","{fid}","{msg}"\n')
    print("wrote", out)

if __name__ == "__main__":
    main()
```

Sessions audit (duplicates / which session holds the active item):

```python
import json, urllib.request
def get(p): return json.load(urllib.request.urlopen("http://127.0.0.1:8787"+p, timeout=15))
active = get("/api/selection").get("active","")
by_card = {}
for s in get("/api/sessions").get("sessions", []):
    print(s["id"], "cards=", [c.get("partNumber") for c in s.get("cards", [])])
    for c in s.get("cards", []):
        by_card.setdefault(c.get("partNumber"), []).append(s["id"])
print("active:", active, "appears in sessions:", by_card.get(active))
print("duplicate-card sessions:", {k: v for k, v in by_card.items() if len(v) > 1})
```

Trace audit: `curl http://127.0.0.1:8787/api/trace?limit=500` and confirm each
`move`/`upload`/`decision` is present and `keptStaged:true` on moves.

---

## 5. Correction workflow (home PC re-stages; work PC imports)

The home PC can’t see the live data, so corrections travel over the **git stage
bus** (`kit/tools/stage_bus.py`) or the **phone relay**.

### 5a. Work PC — requeue suspects with a fresh id (light)

For each frame flagged in §4 (mismatch / shared / lost cleaned), give it a new
unique stage id and mark it `queued`, deleting the bad dir only if no other frame
uses it:

```python
# run on the WORK PC (light; no rembg)
import json, pathlib, sys, urllib.request
sys.path.insert(0, "kit/server")
import batch
store = batch.BatchStore(pathlib.Path("data"))
root = pathlib.Path("cleanup")
targets = [("NCP149","0003"), ("NCP149","0004")]  # from sweep_report
for bc, fid in targets:
    item = store.get(bc); frame = next(f for f in item["frames"] if f["frameId"] == fid)
    old = (frame.get("stage") or {}).get("id")
    new = batch.new_stage_id(bc, fid)
    store.update_frame(bc, fid, stage={"status": "queued", "id": new, "queuedAt": batch.now()}, decision=None)
    # leave old dir until import succeeds; remove manually if unshared
    print("requeued", bc, fid, old, "->", new)
```

### 5b. Work PC — export + push

```
python kit\tools\stage_bus.py export
git add stagebus && git commit -m "stagebus: correction export" && git push
```
(For a PUBLIC repo prefer the **phone relay**: delete those frames and re-shoot,
which re-stages on the home PC without putting photos in git.)

### 5c. Home PC — wash + push

```
cd C:\PhotoPipeline
git pull
venv\Scripts\python kit\tools\stage_bus.py worker --push
```

### 5d. Work PC — import

```
git pull
python kit\tools\stage_bus.py import
```
This copies fresh `cleanup/<newId>/` and flips the frames `done` (via
`POST /api/items/{barcode}/frames/{frameId}/stage-done`).

---

## 6. Code hardening tasks (home PC agent — the real fix)

Do these in the repo and push (with tests):

1. **Stage id uniqueness (I1/I4).** In `BatchStore.move_frame` /
   `app.move_frame`, always mint a new id and copy artifacts (already done for
   move). Add a guard at ingest and import: if `stage.id` already used by another
   frame, reject/rename. Test: move a frame twice, assert unique dirs.
2. **No blank barcode on relay.** In `/upload`, if `prestaged` and no barcode →
   `422` (never fall back to `STORE.active()`; that’s a cross-item hazard). Test.
3. **Relay robustness.** In `extension/background.js` `setCardPhotosInPage`:
   dedupe identical `dataUrl`s before adding; treat partial attach as success
   with an explicit `added`/`total` and surface the page’s error text; never hang
   25s silently. Mirror `added` into the toast.
4. **Sessions lifecycle.** Collapse duplicate/empty sessions per tab; delete
   sessions whose tab is gone; guarantee the staging page binds to the session
   containing the active barcode (done) and never accumulates 005/006/007/009-style
   duplicates. Add `/api/sessions/prune`.
5. **Trace + audit endpoint.** `/api/items/{barcode}/audit` returning per-frame
   invariants (I1–I4) so the sweep is one call. Record relay results and page
   errors into `data/trace.jsonl`.
6. **Barcode attribution.** App: keep sending the freshest focused barcode
   (done). Server: log the barcode source (`form|header|active`) per upload.
7. **Tests.** `bgremover/tests/test_move.py` (unique dirs, preserved cleaned),
   `test_relay_payload.py` (dedupe), `test_sessions_bind.py`, `test_paper_gate.py`,
   `test_ai_veto.py`.
8. **APK.** Rebuild `kit/capture-app` (v bumped), install over the phone; confirm
   **Barcode override is blank** in Settings.

---

## 7. Full sweep — run order (checklist)

- [ ] Work PC: `git pull`; confirm `/health` and version.
- [ ] Work PC: run `sweep_report.py` → fix list + `data/sweep_report.csv`.
- [ ] Work PC: run sessions audit; note stale/duplicate sessions; prune.
- [ ] Work PC: `curl /api/trace?limit=500`; confirm moves show `keptStaged`.
- [ ] Work PC: for every flagged frame, requeue with a fresh id (§5a).
- [ ] Work PC: export + push (or delete+re-shoot via phone relay).
- [ ] Home PC: pull, `stage_bus worker --push` (or run the phone's stage service).
- [ ] Work PC: pull, `stage_bus import`; re-run `sweep_report.py` until **0 problems**.
- [ ] For each corrected item: re-relay (`Update main page`), verify count and no
      error toast; items must be 5–7.
- [ ] Hard-refresh staging page; confirm it follows the active scan.
- [ ] Home PC: rebuild APK; phone updates; settings reviewed (no override).
- [ ] Push code + docs.

---

## 8. Acceptance criteria

- `sweep_report.py` reports **0 problems** (no shared dirs, no mismatches, no
  stuck frames, no missing artifacts, no >7 items).
- No frame’s cleaned image differs from its raw by more than dHash 20.
- Each relay attaches exactly the selected 5–7 and shows no error toast.
- Staging follows scans (N active item always visible; no cross-item overwrite).
- `data/trace.jsonl` has an `upload`/`move`/`decision` line for every action.
- APK ≥ the version that sends `stageinfo` + freshest barcode; override blank.

---

## 9. Cheat sheet

```powershell
# Health / versions
Invoke-RestMethod http://127.0.0.1:8787/health
(Invoke-RestMethod http://127.0.0.1:8787/api/info) | ConvertTo-Json

# Trace one item
Invoke-RestMethod "http://127.0.0.1:8787/api/trace?part=NCP149" | ConvertTo-Json -Depth 5

# Sessions
Invoke-RestMethod http://127.0.0.1:8787/api/sessions | ConvertTo-Json -Depth 5

# Stage/parts for the current session
Invoke-RestMethod "http://127.0.0.1:8787/api/stage/parts?session=<id>" | ConvertTo-Json -Depth 6

# Git stage bus (corrections)
python kit\tools\stage_bus.py status
python kit\tools\stage_bus.py export
python kit\tools\stage_bus.py worker   # HOME PC
python kit\tools\stage_bus.py import   # work PC
```

> Reminder: the **work PC cannot run rembg** (OOM). Any real re-cleaning happens on
> the **home PC** — via the phone relay or the git stage bus — and comes back by
> import. Detection and requeue here are light and safe.
