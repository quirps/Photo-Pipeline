"""More HTTP surface: learning, sessions prune, admin rescue, idempotency."""
from __future__ import annotations

import base64
import json

from helpers import encode_jpeg, encode_png, random_image
from sessions import SessionStore

ADMIN = {"X-Requested-With": "photopipeline"}


def _upload(client, barcode, seed=1, **extra):
    return client.post(
        "/upload",
        files={"file": ("shot.jpg", encode_jpeg(random_image(seed)), "image/jpeg")},
        data={"barcode": barcode, "fast": "1", **extra},
    )


def test_learning_endpoints(client, appmod, make_barcode):
    bc = make_barcode("LAPI")
    appmod.STORE.add_frame(
        bc, {"name": f"{bc}.jpg", "path": str(appmod.STORAGE / f"{bc}.jpg")}
    )
    fid = appmod.STORE.get(bc)["frames"][-1]["frameId"]
    payload = {
        "part": bc,
        "frameId": fid,
        "kind": "focus",
        "text": "subject soft",
        "slotIndex": 1,
        "imageHash": "deadbeef",
    }
    first = client.post("/api/feedback", json=payload)
    assert first.status_code == 200 and first.json()["duplicate"] is False
    repeat = client.post("/api/feedback", json=payload)
    assert repeat.json()["duplicate"] is True

    events = client.get("/api/feedback", params={"part": bc}).json()["events"]
    assert any(ev.get("kind") == "focus" for ev in events)

    slots = client.post(f"/api/items/{bc}/slots", json={"order": [fid], "slots": []})
    assert slots.status_code == 200
    got = client.get(f"/api/items/{bc}/slots").json()
    assert got["order"] == [fid]

    summary = client.get("/api/learning/summary").json()
    assert "aggregate" in summary and "samples" in summary
    samples = client.get("/api/learning/samples", params={"limit": 5}).json()
    assert isinstance(samples["samples"], list)
    export = client.get("/api/learning/export", params={"kind": "feedback"})
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("application/x-ndjson")


def test_sessions_prune_endpoint(monkeypatch, appmod, tmp_path):
    store = SessionStore(tmp_path / "sessions")
    monkeypatch.setattr(appmod, "SESSIONS", store)

    keep = store.create("keep")["id"]
    store.put_image(
        keep,
        "abc12345",
        "data:image/png;base64," + base64.b64encode(encode_png(random_image(3, 16, 16))).decode(),
    )
    store.snapshot(keep, [{"partNumber": "P1", "images": [{"hash": "abc12345"}]}])
    old_empty = store.create("empty-old")["id"]
    new_empty = store.create("empty-new")["id"]

    dry = appmod.sessions_prune({"dryRun": True})
    assert dry["dryRun"] is True and dry["removed"] >= 1

    real = appmod.sessions_prune({"dryRun": False})
    assert real["removed"] >= 1
    assert store.get(keep) is not None  # non-empty kept
    assert store.get(new_empty) is not None  # newest kept
    assert store.get(old_empty) is None  # older empty pruned


def test_idempotent_upload(client, appmod, make_barcode):
    bc = make_barcode("IDEM")
    raw = encode_jpeg(random_image(7))
    first = client.post(
        "/upload",
        files={"file": ("i.jpg", raw, "image/jpeg")},
        data={"barcode": bc, "fast": "1", "upload_id": "pytest-upload-1"},
    ).json()
    before = len(appmod.STORE.get(bc)["frames"])
    second = client.post(
        "/upload",
        files={"file": ("i.jpg", raw, "image/jpeg")},
        data={"barcode": bc, "fast": "1", "upload_id": "pytest-upload-1"},
    ).json()
    assert second["duplicate"] is True
    assert second["frameId"] == first["frameId"]
    assert len(appmod.STORE.get(bc)["frames"]) == before


def test_admin_rescue_flow(client, appmod, make_barcode):
    bc = make_barcode("ADM")
    up = _upload(client, bc, seed=8).json()
    fid = up["frameId"]

    # Normal approval is blocked for a queued frame; admin can override.
    assert client.post(f"/api/items/{bc}/frames/{fid}/decision", json={"decision": "approved"}).status_code == 400
    forced = client.post(
        "/api/admin/decision",
        headers=ADMIN,
        json={"barcode": bc, "frameId": fid, "decision": "approved"},
    )
    assert forced.status_code == 200 and forced.json()["frame"]["decision"] == "approved"

    done = client.post(
        "/api/admin/stage-done",
        headers=ADMIN,
        json={"barcode": bc, "frameId": fid, "stage": {"id": "manual", "mode": "manual"}},
    )
    assert done.status_code == 200 and done.json()["frame"]["stage"]["status"] == "done"

    relay = client.post("/api/admin/relay", headers=ADMIN, json={"barcode": bc, "frameIds": ["x", "y"]})
    assert relay.status_code == 200 and relay.json()["relayedFrameIds"] == ["x", "y"]

    adopt = client.post("/api/admin/adopt", headers=ADMIN, json={"barcode": bc})
    assert adopt.status_code == 200 and adopt.json()["barcode"] == bc
    assert client.get("/api/capture").json()["barcode"] == bc

    # Recover an errored frame (its raw must exist for a requeue).
    err_path = appmod.STORAGE / "err.jpg"
    err_path.write_bytes(encode_jpeg(random_image(9)))
    appmod.STORE.add_frame(bc, {"name": "err.jpg", "path": str(err_path)})
    err_id = appmod.STORE.get(bc)["frames"][-1]["frameId"]
    appmod.STORE.update_frame(bc, err_id, stage={"status": "error", "id": "bad", "error": "boom"})
    recover = client.post(f"/api/admin/recover/{bc}", headers=ADMIN)
    assert recover.status_code == 200 and err_id in recover.json()["requeued"]

    assert client.get("/api/admin/status", headers=ADMIN).status_code == 200
