"""End-to-end pipeline emulation + failure-injection suite.

Run with the server venv (plain script, no pytest needed):

    .venv\\Scripts\\python.exe kit\\tools\\test_pipeline_e2e.py

It emulates every stage of the real flow without a phone, camera, rembg, or a
browser:

  extension (scan -> active barcode, sessions)
    -> phone (direct upload / two-hop prestaged upload with a fake stage service)
    -> stage service (contract-faithful fake: returns cleaned PNG + stageinfo)
    -> main server (/upload prestaged, staging, decisions, capacity)
    -> staging page (/api/stage/parts, select, relayed)
    -> main page / extension relay (manifest -> relay bookkeeping)

Each section asserts a desired invariant and prints ok/FAIL.  Exit code is
non-zero if anything fails, so it doubles as a regression gate.

The fake "cleaned" image is generated locally; the real rembg wash is never run
(PIPELINE_STAGE_EXTERNAL=1), which matches the work-PC deployment.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

# Isolate every test run.  Must happen before importing app.
os.environ.setdefault("PIPELINE_DATA_ROOT", tempfile.mkdtemp(prefix="pp-e2e-data-"))
os.environ.setdefault("PIPELINE_STORAGE", tempfile.mkdtemp(prefix="pp-e2e-storage-"))
os.environ.setdefault("PIPELINE_CLEANUP_ROOT", tempfile.mkdtemp(prefix="pp-e2e-cleanup-"))
os.environ.setdefault("PIPELINE_PART_META", "0")
os.environ.setdefault("PIPELINE_STAGE_EXTERNAL", "1")
os.environ.setdefault("PIPELINE_STAGE_WORKERS", "1")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from batch import new_stage_id  # noqa: E402

client = TestClient(appmod.app)
STORE = appmod.STORE
SESSIONS = appmod.SESSIONS
CLEANUP = appmod.CLEANUP_ROOT
STORAGE = appmod.STORAGE

PASS = 0
FAILS: list[str] = []


def check(cond: object, msg: str, detail: object = "") -> None:
    global PASS
    if cond:
        PASS += 1
    else:
        FAILS.append(msg)
        print("  FAIL:", msg, "" if detail == "" else f"({detail!r})")


def section(name: str) -> None:
    print(f"\n## {name}")


# --------------------------------------------------------------------------- #
# image + contract helpers
# --------------------------------------------------------------------------- #
def _img(seed: int, w: int = 96, h: int = 96) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
    # A distinct block so dhash differs between seeds.
    y0 = (seed * 7) % max(1, h - 20)
    x0 = (seed * 11) % max(1, w - 20)
    base[y0:y0 + 16, x0:x0 + 16] = (seed * 37) % 255
    return base


def jpeg(seed: int, w: int = 96, h: int = 96) -> bytes:
    ok, buf = cv2.imencode(".jpg", _img(seed, w, h), [cv2.IMWRITE_JPEG_QUALITY, 92])
    assert ok
    return buf.tobytes()


def png(seed: int, w: int = 96, h: int = 96) -> bytes:
    ok, buf = cv2.imencode(".png", _img(seed, w, h))
    assert ok
    return buf.tobytes()


def fake_stage_service(image_bytes: bytes, mode: str = "clean", ai: dict | None = None) -> dict:
    """Contract-faithful stand-in for kit/tools/stage_service.py POST /stage.

    Returns the same keys the phone's ServerClient.stage reads and the main
    server's _write_prestaged consumes.
    """
    img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    assert img is not None
    # Emulate "cleaned": flatten the border to white, keep the centre.
    cleaned = img.copy()
    cleaned[:6, :] = 250
    cleaned[-6:, :] = 250
    cleaned[:, :6] = 250
    cleaned[:, -6:] = 250
    ok, enc = cv2.imencode(".png", cleaned)
    assert ok
    return {
        "mode": mode,
        "mask_source": "fake-u2net",
        "metrics": {"width": img.shape[1], "height": img.shape[0]},
        "params": {"fake": True},
        "rule": {"ok": True, "verdict": "pass", "checks": []},
        "ai": ai if ai is not None else {"status": "ok", "remove": True, "keep_regions": []},
        "image": base64.b64encode(enc.tobytes()).decode("ascii"),
        "trace": {"fake": True},
    }


def upload(
    *,
    file_bytes: bytes | None = None,
    filename: str = "capture.jpg",
    barcode: str | None = None,
    prestaged: bool = False,
    original_bytes: bytes | None = None,
    stageinfo: dict | None = None,
    fast: bool = True,
    headers: dict | None = None,
):
    files = {"file": (filename, file_bytes if file_bytes is not None else jpeg(1), "image/jpeg")}
    if original_bytes is not None:
        files["original"] = ("original.jpg", original_bytes, "image/jpeg")
    data: dict[str, str] = {}
    if barcode is not None:
        data["barcode"] = barcode
    if prestaged:
        data["prestaged"] = "1"
    if stageinfo is not None:
        data["stageinfo"] = json.dumps(stageinfo)
    data["fast"] = "1" if fast else "0"
    return client.post("/upload", files=files, data=data, headers=headers or {})


def two_hop(barcode: str, seed: int, mode: str = "clean", ai: dict | None = None):
    """Emulate the phone: raw -> home stage service -> main server prestaged."""
    raw = jpeg(seed)
    staged = fake_stage_service(raw, mode=mode, ai=ai)
    cleaned = base64.b64decode(staged["image"])
    info = {k: staged[k] for k in ("mode", "mask_source", "metrics", "params", "rule", "ai")}
    resp = upload(file_bytes=cleaned, filename="capture.png", barcode=barcode,
                  prestaged=True, original_bytes=raw, stageinfo=info)
    return raw, resp


def staged_frame(barcode: str, frame_id: str) -> dict | None:
    data = STORE.get(barcode) or {}
    return next((f for f in data.get("frames", []) if f.get("frameId") == frame_id), None)


def approve(barcode: str, frame_id: str) -> int:
    return client.post(
        f"/api/items/{barcode}/frames/{frame_id}/decision",
        json={"decision": "approved"},
    ).status_code


# --------------------------------------------------------------------------- #
# Stage 1: extension scan -> active barcode + selection state
# --------------------------------------------------------------------------- #
section("1. extension scan -> active barcode / selection")
r = client.post("/api/selection", json={"barcode": "AAA111"})
check(r.status_code == 200 and r.json()["active"] == "AAA111", "scan sets active barcode", r.text)
v1 = r.json().get("version")
r2 = client.post("/api/selection", json={"barcode": "AAA111"})
check(r2.json()["version"] > v1, "re-scan same barcode still bumps version (live update)")
check(client.get("/api/selection").json()["active"] == "AAA111", "GET /api/selection reflects active")
r = client.post("/api/items/active", json={"barcode": ""})
check(r.status_code == 400, "blank active barcode rejected", r.status_code)
client.post("/api/items/active/clear")
check(client.get("/api/selection").json()["active"] == "", "active can be cleared")

# --------------------------------------------------------------------------- #
# Stage 2: phone direct upload (single hop) and barcode attribution
# --------------------------------------------------------------------------- #
section("2. phone direct upload / attribution")
client.post("/api/selection", json={"barcode": "BBB222"})
r = upload(barcode="BBB222", file_bytes=jpeg(10))
body = r.json()
check(r.status_code == 200, "direct upload accepted", r.text)
check(body.get("barcode") == "BBB222", "direct upload tagged with explicit barcode", body)
check(body.get("stageStatus") == "queued", "external mode leaves frame queued", body.get("stageStatus"))
check(bool(body.get("frameId")), "direct upload returns frameId", body)
check(body.get("quality", {}).get("verdict") in ("keep", "retake"), "upload returns quality verdict", body.get("quality"))

# Fallback: no barcode uses the active item.
r = upload(file_bytes=jpeg(11))
check(r.status_code == 200 and r.json().get("barcode") == "BBB222", "no-barcode upload falls back to active", r.text)

# No active + no barcode = stored only, no frame (documented behavior).
client.post("/api/items/active/clear")
r = upload(file_bytes=jpeg(12))
b = r.json()
check(r.status_code == 200 and not b.get("barcode") and not b.get("frameId"),
      "no active + no barcode stores photo without a frame", b)

# BUG GUARD: an explicit-barcode upload must NOT hijack the operator's scan.
client.post("/api/selection", json={"barcode": "OPERATOR"})
r = upload(barcode="STALE_RETRY", file_bytes=jpeg(13))
check(client.get("/api/selection").json()["active"] == "OPERATOR",
      "explicit-barcode upload does not hijack active selection",
      client.get("/api/selection").json()["active"])
check(r.json().get("barcode") == "STALE_RETRY", "explicit upload still lands on its own item", r.json())

# Undecodable raw is rejected and leaves no frame behind.
before = len((STORE.get("BADIMG") or {}).get("frames", []))
r = upload(barcode="BADIMG", file_bytes=b"not-an-image", filename="x.jpg")
check(r.status_code == 422, "undecodable raw upload rejected", r.status_code)
check(len((STORE.get("BADIMG") or {}).get("frames", [])) == before,
      "undecodable raw upload leaves no dangling frame")

# Token auth (only /upload).
saved = appmod.TOKEN
appmod.TOKEN = "secret"
try:
    check(upload(barcode="TOK", file_bytes=jpeg(14)).status_code == 401, "upload without token -> 401")
    check(upload(barcode="TOK", file_bytes=jpeg(15), headers={"X-Pipeline-Token": "secret"}).status_code == 200,
          "upload with correct token -> 200")
finally:
    appmod.TOKEN = saved

# --------------------------------------------------------------------------- #
# Stage 3: two-hop prestaged upload (phone -> stage service -> main server)
# --------------------------------------------------------------------------- #
section("3. two-hop prestaged upload (stage service -> main server)")
raw, r = two_hop("PRE111", seed=20)
body = r.json()
check(r.status_code == 200, "prestaged upload accepted", r.text)
check(body.get("stageStatus") == "done", "prestaged frame is done immediately", body.get("stageStatus"))
fid = body.get("frameId")
sid = body.get("stageId")
check(bool(fid) and bool(sid), "prestaged upload returns frameId+stageId", body)
fdir = CLEANUP / sid
for art in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
    check((fdir / art).is_file(), f"prestaged wrote {art}", sid)
frame = staged_frame("PRE111", fid) or {}
check(frame.get("name", "").endswith(".jpg") and "orig" in frame.get("name", ""),
      "raw original kept as the frame photo (I3/I4)", frame.get("name"))
check(frame.get("path") and Path(frame["path"]).is_file(), "frame.path points at an existing raw", frame.get("path"))
res = json.loads((fdir / "result.json").read_text(encoding="utf-8"))
check(res.get("mode") == "clean", "stageinfo mode recorded (I11)", res.get("mode"))
check(res.get("ai", {}).get("status") == "ok", "stageinfo AI decision recorded (I11)", res.get("ai"))

# BUG GUARD: prestaged with no barcode must 422 and leave no frame.
before = sum(len((it or {}).get("frames", [])) for it in (STORE.snapshot().get("items") or {}).values())
r = upload(file_bytes=png(21), filename="c.png", prestaged=True, original_bytes=jpeg(22), stageinfo={"mode": "clean"})
check(r.status_code == 422, "prestaged with no barcode -> 422 (I5)", r.status_code)
after = sum(len((it or {}).get("frames", [])) for it in (STORE.snapshot().get("items") or {}).values())
check(after == before, "rejected prestaged upload creates no frame")

# BUG GUARD: a corrupt cleaned image must not leave a dangling done-less frame.
before = sum(len((it or {}).get("frames", [])) for it in (STORE.snapshot().get("items") or {}).values())
r = upload(file_bytes=b"corrupt-cleaned", filename="c.png", barcode="BADPRE",
           prestaged=True, original_bytes=jpeg(23), stageinfo={"mode": "clean"})
check(r.status_code == 422, "corrupt cleaned image -> 422", r.status_code)
after = sum(len((it or {}).get("frames", [])) for it in (STORE.snapshot().get("items") or {}).values())
check(after == before, "corrupt prestaged upload leaves no dangling frame (I3)", f"{before}->{after}")

# --------------------------------------------------------------------------- #
# Stage 4: off-machine import (/stage-done) invariants
# --------------------------------------------------------------------------- #
section("4. off-machine import / stage-done")
STORE.add_frame("IMP", {"name": "imp-a.jpg", "path": str(STORAGE / "imp-a.jpg")})
fid_a = STORE.get("IMP")["frames"][-1]["frameId"]
sid_a = new_stage_id("IMP", fid_a)
r = client.post(f"/api/items/IMP/frames/{fid_a}/stage-done",
                json={"stage": {"id": sid_a, "status": "done"}})
check(r.status_code == 409, "import rejects missing stage dir (I2)", r.status_code)
d = CLEANUP / sid_a
d.mkdir(parents=True, exist_ok=True)
(d / "cleaned.png").write_bytes(b"x")
r = client.post(f"/api/items/IMP/frames/{fid_a}/stage-done",
                json={"stage": {"id": sid_a, "status": "done"}})
check(r.status_code == 409, "import rejects missing cleaned-preview/result.json (I2)", r.status_code)
for art in ("cleaned-preview.jpg", "result.json"):
    (d / art).write_bytes(b"x")
r = client.post(f"/api/items/IMP/frames/{fid_a}/stage-done",
                json={"stage": {"id": sid_a, "status": "done", "mode": "clean"}})
check(r.status_code == 200, "import succeeds once artifacts exist", r.text)
STORE.add_frame("IMP", {"name": "imp-b.jpg", "path": str(STORAGE / "imp-b.jpg")})
fid_b = STORE.get("IMP")["frames"][-1]["frameId"]
r = client.post(f"/api/items/IMP/frames/{fid_b}/stage-done",
                json={"stage": {"id": sid_a, "status": "done"}})
check(r.status_code == 409, "import rejects a stage id already used by another frame (I1)", r.status_code)
r = client.post("/api/items/IMP/frames/9999/stage-done", json={"stage": {"id": "z", "status": "done"}})
check(r.status_code in (404, 409), "import unknown frame rejected", r.status_code)

# --------------------------------------------------------------------------- #
# Stage 5: decisions, capacity, manifest
# --------------------------------------------------------------------------- #
section("5. decisions / capacity / manifest")
# Cannot approve a still-queued frame.
r = upload(barcode="DEC", file_bytes=jpeg(30))
qfid = r.json().get("frameId")
check(approve("DEC", qfid) == 400, "cannot approve a queued frame")

# Stage one and approve it.
raw, r = two_hop("DEC", seed=31)
dfid = r.json()["frameId"]
check(approve("DEC", dfid) == 200, "can approve a done+pass frame")
check(approve("DEC", "9999") == 404, "approve unknown frame -> 404")

# Set a failing rule and confirm approval is blocked.
raw, r = two_hop("DECFAIL", seed=32)
ffid = r.json()["frameId"]
STORE.update_frame("DECFAIL", ffid, stage={
    **(staged_frame("DECFAIL", ffid) or {}).get("stage", {}),
    "status": "done", "id": (staged_frame("DECFAIL", ffid) or {}).get("stage", {}).get("id"),
    "rule": {"ok": False, "verdict": "fail"},
})
check(approve("DECFAIL", ffid) == 400, "cannot approve when automatic checks fail")

# Capacity via photoTarget.
for i in range(6):
    two_hop("CAP", seed=40 + i)
pt = client.get("/api/items/CAP").json()["photoTarget"]
check(pt["distinct"] == 6 and pt["ready"] is True and pt["full"] is False,
      "6 staged -> ready, not full", pt)
two_hop("CAP", seed=50)
pt = client.get("/api/items/CAP").json()["photoTarget"]
check(pt["distinct"] == 7 and pt["full"] is True, "7 staged -> full", pt)

# Manifest only includes approved + done + not superseded.
# Stage 3 frames; approve 2, leave 1 rejected; supersede the 2nd.
raw, r = two_hop("MAN", seed=60)
m1 = r.json()["frameId"]
raw, r = two_hop("MAN", seed=61)
m2 = r.json()["frameId"]
raw, r = two_hop("MAN", seed=62)
m3 = r.json()["frameId"]
approve("MAN", m1)
approve("MAN", m2)
client.post(f"/api/items/MAN/frames/{m3}/decision", json={"decision": "rejected"})
STORE.update_frame("MAN", m2, supersededBy=m3)
man = client.get("/api/items/MAN/manifest").json()
ids = [im["frameId"] for im in man["images"]]
check(ids == [m1], "manifest excludes rejected and superseded frames", ids)
check(man["max"] == appmod.MAX_PHOTOS, "manifest max matches configured cap", man["max"])
check({e["frameId"] for e in man["excluded"]} == {m2, m3}, "manifest reports excluded reasons", man["excluded"])

# --------------------------------------------------------------------------- #
# Stage 6: staging page selection + relay bookkeeping (extension emulation)
# --------------------------------------------------------------------------- #
section("6. staging page + relay bookkeeping")
session = client.post("/api/sessions", json={"label": "relay"}).json()["session"]
sid_session = session["id"]
# Snapshot the parts the bulk page shows (extension -> /api/sessions PUT).
client.put(f"/api/sessions/{sid_session}", json={"cards": [
    {"partNumber": "MAN", "title": "Man", "images": []},
]})
parts = client.get(f"/api/stage/parts?session={sid_session}").json()
man_part = next((p for p in parts["parts"] if p["barcode"] == "MAN"), None)
check(man_part is not None, "session-bound staging lists the scanned part (I7)")
check("available" in man_part and "selected" in man_part, "stage part exposes selection", man_part.keys())

# Regression: staging is NOT limited to the session's cards. Every staged part
# from today must appear so "Push all staged" can put them all on the main page
# (this is what the operator means by "every item in staging").
all_parts = client.get("/api/stage/parts").json()
all_barcodes = {p["barcode"] for p in all_parts["parts"]}
staged_other = next(
    (
        item.get("barcode")
        for item in (STORE.snapshot().get("items") or {}).values()
        if item.get("barcode") != "MAN"
        and any((f.get("stage") or {}).get("status") == "done" for f in item.get("frames") or [])
    ),
    None,
)
check(
    staged_other is not None and staged_other in all_barcodes,
    "staging lists staged parts outside the bound session (push-all sees every item)",
    all_barcodes,
)

# Select + relay exactly what is on the page.
sel = client.put("/api/stage/MAN", json={"frameIds": [m1, "9999"]}).json()
check(sel["selected"] == [m1], "staging selection drops unknown frame ids", sel)
rel = client.post("/api/stage/MAN/relayed", json={"frameIds": [m1, "9999"]}).json()
check(rel["relayedFrameIds"] == [m1], "relay bookkeeping drops un-staged/unknown ids (I8)", rel)
parts2 = client.get(f"/api/stage/parts?session={sid_session}").json()
man2 = next(p for p in parts2["parts"] if p["barcode"] == "MAN")
check(man2["pending"] is False, "part is not pending after relay", man2["pending"])
check(man2["relayedFrameIds"] == [m1], "relayed ids persisted", man2["relayedFrameIds"])
# Too many relayed ids is refused.
r = client.post("/api/stage/MAN/relayed", json={"frameIds": [m1] * (appmod.MAX_PHOTOS + 1)})
check(r.status_code == 422, "relay over capacity refused (I6)", r.status_code)

# --------------------------------------------------------------------------- #
# Stage 7: move a frame (preserve cleaned, unique stage dir)
# --------------------------------------------------------------------------- #
section("7. move frame")
_, r = two_hop("MOVEFROM", seed=70)
mfid = r.json()["frameId"]
msid = r.json()["stageId"]
check((CLEANUP / msid / "cleaned.png").is_file(), "source stage artifacts exist before move")
r = client.post(f"/api/items/MOVEFROM/frames/{mfid}/move", json={"to": "MOVETO"})
mb = r.json()
check(r.status_code == 200 and mb.get("status") == "done", "move keeps staged result", mb)
new_sid = mb.get("stageId")
check(new_sid and new_sid != msid, "move mints a fresh stage id (I1)", new_sid)
check((CLEANUP / new_sid / "cleaned.png").is_file(), "moved frame has its own cleaned dir (I1/I4)", new_sid)
check(not (CLEANUP / msid).exists(), "old stage dir removed once unshared", msid)
check(any(f["frameId"] == mb["frameId"] for f in STORE.get("MOVETO")["frames"]), "frame present on target")
check(not any(f["frameId"] == mfid for f in STORE.get("MOVEFROM")["frames"]), "frame removed from source")
check(client.post(f"/api/items/MOVETO/frames/{mb['frameId']}/move", json={"to": "MOVETO"}).status_code == 400,
      "move to same item -> 400")
check(client.post("/api/items/MOVETO/frames/9999/move", json={"to": "X"}).status_code == 404,
      "move unknown frame -> 404")

# --------------------------------------------------------------------------- #
# Stage 8: sessions lifecycle, image dedupe, and empty-wipe guard
# --------------------------------------------------------------------------- #
section("8. sessions lifecycle")
s = client.post("/api/sessions", json={"label": "sess"}).json()["session"]
sid2 = s["id"]
up = client.put(f"/api/sessions/{sid2}/image/abc12345", json={"dataUrl": "data:image/png;base64," + base64.b64encode(png(80)).decode()})
check(up.status_code == 200, "session image put accepted", up.text)
snap = client.put(f"/api/sessions/{sid2}", json={"cards": [
    {"partNumber": "P1", "title": "P1", "images": [{"hash": "abc12345"}]},
]}).json()
check(snap.get("imageCount") == 1, "snapshot keeps referenced image", snap)
got = client.get(f"/api/sessions/{sid2}").json()
check(got["cards"][0]["images"][0]["url"].startswith(f"/api/sessions/{sid2}/image/"),
      "session get returns image url", got["cards"])
# BUG GUARD: a transient empty snapshot must not delete the photos.
r = client.put(f"/api/sessions/{sid2}", json={"cards": []})
check(r.status_code == 409, "empty snapshot refused for a non-empty session (no photo wipe)", r.status_code)
check(client.get(f"/api/sessions/{sid2}").json()["imageCount"] == 1, "photos survive a refused empty snapshot")
# Explicit clear still possible.
r = client.put(f"/api/sessions/{sid2}", json={"cards": [], "allowEmpty": True})
check(r.status_code == 200, "allowEmpty lets an intentional clear through", r.status_code)
check(client.get(f"/api/sessions/{sid2}").json()["imageCount"] == 0, "explicit clear removes cards")
# Shrinking a session must be possible: a single smaller read is refused (a
# transient partial DOM must not drop cards) but the same smaller set twice is a
# real deletion and is accepted (previously this 409'd forever, leaving the
# session permanently stale and out of sync with the main page).
client.put(f"/api/sessions/{sid2}", json={"cards": [
    {"partNumber": "S1", "title": ""},
    {"partNumber": "S2", "title": ""},
]})
r = client.put(f"/api/sessions/{sid2}", json={"cards": [{"partNumber": "S1", "title": ""}]})
check(r.status_code == 409, "one-off smaller snapshot refused (transient guard)", r.status_code)
r = client.put(f"/api/sessions/{sid2}", json={"cards": [{"partNumber": "S1", "title": ""}]})
check(r.status_code == 200, "repeated smaller snapshot accepted (card deletion persists)", r.status_code)
check(len(client.get(f"/api/sessions/{sid2}").json()["cards"]) == 1,
      "session reflects the operator's card deletion")
# Bad hash / bad data rejected.
check(client.put(f"/api/sessions/{sid2}/image/bad hash", json={"dataUrl": "data:image/png;base64,AA=="}).status_code == 400,
      "invalid image hash rejected")
check(client.put(f"/api/sessions/{sid2}/image/validhash1", json={"dataUrl": "notadataurl"}).status_code == 400,
      "invalid dataUrl rejected")

# --------------------------------------------------------------------------- #
# Stage 9: capture endpoints (Java relay contract)
# --------------------------------------------------------------------------- #
section("9. capture endpoints (relay contract)")
client.post("/api/selection", json={"barcode": "CAPT991"})
cap = client.get("/api/capture").json()
check(cap["barcode"] == "CAPT991" and cap["active"] is True, "capture reflects active", cap)
# The Java relay parses token as a long; it must be numeric.
check(isinstance(cap["token"], int), "capture token is numeric (Java optLong parses it)", type(cap["token"]).__name__)
first = cap["token"]
time.sleep(0.01)
forced = client.post("/api/capture", json={}).json()
check(isinstance(forced["token"], int) and forced["token"] != first,
      "capture_force issues a new numeric token (scan triggers capture)", (first, forced.get("token")))
check(client.post("/api/capture", json={}).status_code in (200, 409), "capture_force never 500s")

# --------------------------------------------------------------------------- #
# Stage 10: concurrency - unique frame ids and a valid items.json
# --------------------------------------------------------------------------- #
section("10. concurrency")
client.post("/api/selection", json={"barcode": "RACE"})


# Write distinct raw files then ingest concurrently with explicit barcode.
paths = []
for i in range(12):
    p = STORAGE / f"race_{i}.jpg"
    p.write_bytes(jpeg(100 + i))
    paths.append(p)
threads = [threading.Thread(target=lambda p=p: appmod.ingest_frame(p, "RACE")) for p in paths]
for t in threads:
    t.start()
for t in threads:
    t.join(timeout=30)
frames = STORE.get("RACE")["frames"]
ids = [f["frameId"] for f in frames]
check(len(ids) == 12 and len(set(ids)) == 12, "concurrent uploads get unique frame ids", len(ids))
try:
    json.loads((appmod.DATA_ROOT / "items.json").read_text(encoding="utf-8"))
    check(True, "items.json is valid JSON after concurrent writes")
except (OSError, ValueError) as exc:
    check(False, "items.json corrupt after concurrent writes", exc)

# --------------------------------------------------------------------------- #
# Stage 11: path safety
# --------------------------------------------------------------------------- #
section("11. path safety")
check(client.get("/api/cleanup/..%2f..%2fetc/manifest").status_code == 404, "cleanup id traversal rejected")
check(client.get("/cleanup/..%2f..%2fsecret/cleaned.png").status_code == 404, "cleanup artifact traversal rejected")
check(client.get("/photos/..%2f..%2fsecret").status_code == 404, "photo traversal rejected")

# --------------------------------------------------------------------------- #
# Stage 12: restage / glass / stage-mode / delete / prune
# --------------------------------------------------------------------------- #
section("12. restage / glass / stage-mode / delete / prune")
raw, r = two_hop("CTRL", seed=90)
cfid = r.json()["frameId"]
st = client.post(f"/api/items/CTRL/frames/{cfid}/restage")
check(st.status_code == 200 and st.json()["status"] == "queued", "restage requeues a frame", st.text)
check((staged_frame("CTRL", cfid) or {}).get("stage", {}).get("status") == "queued",
      "restaged frame is queued but keeps its id")
check(client.post("/api/items/CTRL/frames/9999/restage").status_code == 404, "restage unknown frame -> 404")

g = client.post("/api/items/CTRL/glass", json={"glass": True, "restage": False})
check(g.status_code == 200 and g.json()["glass"] is True, "glass flag set", g.text)
check(STORE.get("CTRL")["glass"] is True, "glass persisted on the item")
check(client.post("/api/items/NOPE/glass", json={"glass": True}).status_code == 404, "glass unknown item -> 404")

m = client.post("/api/items/CTRL/stage-mode", json={"mode": "light", "restage": False})
check(m.status_code == 200 and m.json()["stage_mode"] == "light", "stage-mode set", m.text)
check(client.post("/api/items/CTRL/stage-mode", json={"mode": "bogus"}).status_code == 400,
      "invalid stage-mode rejected")

# Delete a frame: raw + cleanup dir + curation selection are cleaned up.
raw, r = two_hop("DEL", seed=91)
delfid = r.json()["frameId"]
delsid = r.json()["stageId"]
client.put("/api/stage/DEL", json={"frameIds": [delfid]})
raw_file = Path((staged_frame("DEL", delfid) or {}).get("path") or "")
d = client.delete(f"/api/stage/DEL/frames/{delfid}")
check(d.status_code == 200 and d.json()["deleted"] == delfid, "delete frame ok", d.text)
check(staged_frame("DEL", delfid) is None, "deleted frame is gone from the item")
check(not (CLEANUP / delsid).exists(), "delete frame removes its cleanup dir")
check(not raw_file.exists(), "delete frame removes its raw photo")
check((appmod.CURATION.get("DEL") or {}).get("frameIds") == [], "delete frame drops it from the selection")

# Cleanup prune: dry-run keeps, real removes only unreferenced dirs.
orphan = CLEANUP / "orphan-stage-dir"
orphan.mkdir(parents=True, exist_ok=True)
dry = client.post("/api/cleanup/prune", json={"dryRun": True}).json()
check(dry["dryRun"] is True and orphan.is_dir(), "cleanup prune dry-run deletes nothing", dry)
real = client.post("/api/cleanup/prune", json={"dryRun": False}).json()
check(real["dryRun"] is False and not orphan.is_dir(), "cleanup prune removes unreferenced dirs", real)

# --------------------------------------------------------------------------- #
# Stage 13: cross-item isolation during relay (stale retries must not hijack)
# --------------------------------------------------------------------------- #
section("13. cross-item isolation")
client.post("/api/selection", json={"barcode": "ITEM_Y"})
raw, r = two_hop("ITEM_X", seed=92)
check(r.status_code == 200 and r.json().get("barcode") == "ITEM_X", "relay lands on its explicit item")
check(client.get("/api/capture").json()["barcode"] == "ITEM_Y",
      "a relayed upload does not hijack the operator's active scan", client.get("/api/capture").json())
r = upload(barcode="ITEM_Y", file_bytes=jpeg(93))
check(r.json().get("barcode") == "ITEM_Y", "the next shot still tags the operator's item")
check(client.get("/api/selection").json()["active"] == "ITEM_Y", "active stays on the operator's item")
check(len(STORE.get("ITEM_X")["frames"]) == 1 and len(STORE.get("ITEM_Y")["frames"]) == 1,
      "frames stay on their own items")

# --------------------------------------------------------------------------- #
# Stage 14: session day guard + duplicate/empty pruning
# --------------------------------------------------------------------------- #
section("14. session day guard / prune")
old_id = "2000-01-01-001"
old_dir = appmod.SESSIONS_ROOT / old_id
old_dir.mkdir(parents=True, exist_ok=True)
(old_dir / "session.json").write_text(json.dumps({
    "id": old_id, "seq": 1, "day": "2000-01-01", "label": "old",
    "createdAt": "2000-01-01T00:00:00+00:00", "updatedAt": "2000-01-01T00:00:00+00:00",
    "cards": [],
}), encoding="utf-8")
r = client.put(f"/api/sessions/{old_id}", json={"cards": []})
check(r.status_code == 409, "snapshot of a previous-day session rejected", r.status_code)
client.get("/api/sessions")  # triggers the day guard
check(not old_dir.exists(), "previous-day session purged once today has sessions (I7)")

c1 = client.post("/api/sessions", json={"label": "empty1"}).json()["session"]["id"]
c2 = client.post("/api/sessions", json={"label": "empty2"}).json()["session"]["id"]
pr = client.post("/api/sessions/prune", json={"dryRun": False}).json()
check(pr["ok"] is True, "sessions prune ok", pr)
check(not (appmod.SESSIONS_ROOT / c1).exists(), "older empty session pruned")
check((appmod.SESSIONS_ROOT / c2).exists(), "newest session kept")

# --------------------------------------------------------------------------- #
# Stage 15: observability + manual rescue (admin overrides, idempotency)
# --------------------------------------------------------------------------- #
section("15. observability + rescue")
ADMIN = {"X-Requested-With": "photopipeline"}

r = client.get("/api/selection", headers={"X-Pipeline-Request": "rid-test-1"})
check(r.headers.get("X-Request-ID") == "rid-test-1", "request id is echoed (correlation)", r.headers.get("X-Request-ID"))

# Idempotent upload: a retry after an ambiguous success must not duplicate.
raw = jpeg(200)
r1 = client.post("/upload", files={"file": ("i.jpg", raw, "image/jpeg")},
                 data={"barcode": "IDEM", "fast": "1", "upload_id": "u-123"})
b1 = r1.json()
check(r1.status_code == 200 and b1.get("frameId"), "idempotent upload #1 ingests", b1)
before = len(STORE.get("IDEM")["frames"])
r2 = client.post("/upload", files={"file": ("i.jpg", raw, "image/jpeg")},
                 data={"barcode": "IDEM", "fast": "1", "upload_id": "u-123"})
b2 = r2.json()
check(b2.get("duplicate") is True, "idempotent upload #2 is a duplicate", b2)
check(b2.get("frameId") == b1.get("frameId"), "duplicate returns the same frame", (b1.get("frameId"), b2.get("frameId")))
check(len(STORE.get("IDEM")["frames"]) == before, "duplicate creates no new frame")

# Client -> server log ingestion and readback.
client.post("/api/log", json={"stage": "client", "event": "relay-test", "barcode": "LOG1", "detail": "hi"})
logs = client.get("/api/logs", params={"stage": "client", "barcode": "LOG1"}).json()
check(any(ev.get("event") == "relay-test" for ev in logs["events"]), "client logs are stored and queryable", logs.get("count"))

# Diagnostics summary.
summ = client.get("/api/diag/summary").json()
check(summ["ok"] is True and "problems" in summ and "counts" in summ, "diag summary returns counts/problems")
check("logPath" in summ, "diag summary exposes the log path")

# Admin overrides are gated.
check(client.post("/api/admin/decision", json={"barcode": "X", "frameId": "1", "decision": "approved"}).status_code == 403,
      "admin override requires the header")
check(client.get("/api/admin/status").status_code == 403, "admin status requires the header")

# Force-approve a frame that failed the automatic gate.
r = upload(barcode="OVR", file_bytes=jpeg(201))
ovr_fid = r.json()["frameId"]
check(approve("OVR", ovr_fid) == 400, "normal approval still blocked for a queued frame")
r = client.post("/api/admin/decision", headers=ADMIN,
                json={"barcode": "OVR", "frameId": ovr_fid, "decision": "approved"})
check(r.status_code == 200 and r.json()["frame"]["decision"] == "approved", "force-approve bypasses the gate", r.text)

# Force stage-done without artifacts on disk.
r = client.post("/api/admin/stage-done", headers=ADMIN,
                json={"barcode": "OVR", "frameId": ovr_fid, "stage": {"id": "manual-stage", "status": "done", "mode": "manual"}})
check(r.status_code == 200 and r.json()["frame"]["stage"]["status"] == "done", "force stage-done bypasses artifact checks", r.text)

# Force relay bookkeeping for arbitrary ids.
r = client.post("/api/admin/relay", headers=ADMIN, json={"barcode": "OVR", "frameIds": ["x", "y"]})
check(r.status_code == 200 and r.json()["relayedFrameIds"] == ["x", "y"], "force-relay records ids", r.text)

# Requeue + recover an errored frame.
raw = jpeg(202)
rp = STORAGE / "ovr-err.jpg"
rp.write_bytes(raw)
STORE.add_frame("OVR", {"name": rp.name, "path": str(rp)})
err_fid = STORE.get("OVR")["frames"][-1]["frameId"]
STORE.update_frame("OVR", err_fid, stage={"status": "error", "id": "bad", "error": "boom"})
rec = client.post("/api/admin/recover/OVR", headers=ADMIN).json()
check(err_fid in rec.get("requeued", []), "recover requeues errored frames", rec)

# Stuck-frame detection.
STORE.update_frame("OVR", err_fid, stage={"status": "queued", "id": "stuck", "queuedAt": "2000-01-01T00:00:00+00:00"})
summ = client.get("/api/diag/summary").json()
check(any(p.get("type") == "stuck" and p.get("frameId") == err_fid for p in summ["problems"]),
      "diag summary flags a stuck frame", [p for p in summ["problems"] if p.get("frameId") == err_fid])

# Adopt/force the active item.
r = client.post("/api/admin/adopt", headers=ADMIN, json={"barcode": "ADOPT1"})
check(r.status_code == 200 and r.json()["barcode"] == "ADOPT1", "adopt forces the active barcode", r.text)
check(client.get("/api/capture").json()["barcode"] == "ADOPT1", "capture reflects the adopted barcode")

# --------------------------------------------------------------------------- #
# summary
# --------------------------------------------------------------------------- #
print("\n" + "=" * 60)
print(f"PASS={PASS} FAIL={len(FAILS)}")
if FAILS:
    print("FAILURES:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("PIPELINE_E2E_OK")
