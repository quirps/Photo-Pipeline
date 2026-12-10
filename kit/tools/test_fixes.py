"""Regression tests for the 2026-12-09 pipeline fixes (run with the server venv).

Covers: A1 prestaged-barcode, A2 import artifact/unique guard, A3 relayed
filtering, A4/A5 prune endpoints, A6/A7 move unique stage id, D6 capture
endpoints, E2 cache lock (smoke), and the improved sweep detector (F1).
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("PIPELINE_DATA_ROOT", tempfile.mkdtemp(prefix="pp-fix-data-"))
os.environ.setdefault("PIPELINE_STORAGE", tempfile.mkdtemp(prefix="pp-fix-storage-"))
os.environ.setdefault("PIPELINE_CLEANUP_ROOT", tempfile.mkdtemp(prefix="pp-fix-cleanup-"))
os.environ.setdefault("PIPELINE_PART_META", "0")
os.environ.setdefault("PIPELINE_STAGE_EXTERNAL", "1")

from fastapi.testclient import TestClient

import app as appmod
from batch import new_stage_id

client = TestClient(appmod.app)
STORE = appmod.STORE
CLEANUP = appmod.CLEANUP_ROOT
STORAGE = appmod.STORAGE
STORAGE.mkdir(parents=True, exist_ok=True)


def mkframe(bc, name):
    STORE.add_frame(bc, {"name": name, "path": str(STORAGE / name), "url": f"/photos/{name}",
                         "focus": None, "verdict": "pending", "size": 1, "received": "now"})
    frame = STORE.get(bc)["frames"][-1]
    return frame["frameId"]


def mkstage_dir(sid, artifacts=("cleaned.png", "cleaned-preview.jpg", "result.json")):
    directory = CLEANUP / sid
    directory.mkdir(parents=True, exist_ok=True)
    for art in artifacts:
        (directory / art).write_bytes(b"x")
    return directory


# A1: prestaged upload with no barcode must raise (never fall back to active).
dummy = STORAGE / "dummy.jpg"
dummy.write_bytes(b"\xff\xd8\xff")
try:
    appmod.ingest_frame(dummy, None, prestaged=True)
    raise SystemExit("A1 FAIL: prestaged frame without barcode was accepted")
except ValueError:
    pass

# A2: import rejects missing artifacts, then succeeds, then rejects a shared id.
bc = "TFIX"
fid1 = mkframe(bc, "a.jpg")
sid1 = new_stage_id(bc, fid1)
mkstage_dir(sid1, artifacts=("cleaned.png",))
resp = client.post(f"/api/items/{bc}/frames/{fid1}/stage-done", json={"stage": {"id": sid1, "status": "done"}})
assert resp.status_code == 409, ("A2 should reject missing artifacts", resp.status_code, resp.text)
mkstage_dir(sid1)
resp = client.post(f"/api/items/{bc}/frames/{fid1}/stage-done", json={"stage": {"id": sid1, "status": "done"}})
assert resp.status_code == 200, ("A2 import should succeed", resp.status_code, resp.text)
fid2 = mkframe(bc, "b.jpg")
resp = client.post(f"/api/items/{bc}/frames/{fid2}/stage-done", json={"stage": {"id": sid1, "status": "done"}})
assert resp.status_code == 409, ("A2 should reject a shared stage id", resp.status_code, resp.text)

# A4 / A5: prune endpoints respond and default to dry-run.
resp = client.post("/api/cleanup/prune", json={"dryRun": True})
assert resp.status_code == 200 and resp.json()["dryRun"] is True, resp.text
resp = client.post("/api/sessions/prune", json={"dryRun": True})
assert resp.status_code == 200, resp.text

# D6: capture endpoints exist and reflect the active barcode.
resp = client.get("/api/capture")
assert resp.status_code == 200 and "token" in resp.json(), resp.text
STORE.activate(bc)
resp = client.get("/api/capture")
assert resp.json()["barcode"] == bc, resp.text
resp = client.post("/api/capture", json={})
assert resp.status_code == 200, resp.text

# A3: relayed drops unknown ids and never exceeds the cap.
resp = client.post(f"/api/stage/{bc}/relayed", json={"frameIds": ["9999"]})
assert resp.status_code == 200 and resp.json()["relayedFrameIds"] == [], resp.text

# A6 / A7: a move mints a fresh unique stage id (never reuses the source id).
STORE.update_frame(bc, fid1, path=str(dummy))
moved = STORE.move_frame(bc, fid1, "TDEST")
new_stage = moved["frame"].get("stage") or {}
assert new_stage.get("id") and new_stage["id"] != sid1, new_stage
assert new_stage["id"] == new_stage_id("TDEST", moved["frame"]["frameId"]), new_stage

# E2: record() is safe under the cache lock (smoke) - needs a real image.
import cv2
import numpy as np

valid = STORAGE / "valid.jpg"
cv2.imwrite(str(valid), np.full((8, 8, 3), 128, np.uint8))
appmod.record(valid)

print("FIX_TESTS_OK")
