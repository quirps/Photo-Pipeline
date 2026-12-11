"""Pipeline invariants I1-I11 exercised through the HTTP surface.

Each test creates its own barcode so the session-shared BatchStore cannot leak
state between tests.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np

from helpers import encode_jpeg, encode_png, random_image


def _jpeg(seed: int) -> bytes:
    return encode_jpeg(random_image(seed))


def _png(seed: int) -> bytes:
    return encode_png(random_image(seed))


def _two_hop(client, barcode: str, seed: int) -> dict:
    raw = _jpeg(seed)
    resp = client.post(
        "/upload",
        files={
            "file": ("cleaned.png", _png(seed), "image/png"),
            "original": ("orig.jpg", raw, "image/jpeg"),
        },
        data={
            "barcode": barcode,
            "prestaged": "1",
            "stageinfo": json.dumps(
                {
                    "mode": "clean",
                    "mask_source": "fake-u2net",
                    "metrics": {"width": 320, "height": 240},
                    "params": {"fake": True},
                    "rule": {"ok": True, "verdict": "pass", "checks": []},
                    "ai": {"status": "ok", "remove": True, "keep_regions": []},
                }
            ),
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _frame(appmod, barcode: str, frame_id: str) -> dict | None:
    item = appmod.STORE.get(barcode) or {}
    return next((f for f in item.get("frames", []) if f.get("frameId") == frame_id), None)


def _session_with(appmod, *barcodes: str) -> str:
    """Create today's session containing the given barcodes.

    The staging board is strictly scoped to the current session, so board tests
    must put their barcode on the session before asserting it appears.
    """
    session = appmod.SESSIONS.create("pytest")
    sid = str(session["id"])
    appmod.SESSIONS.snapshot(
        sid, [{"partNumber": bc, "title": "", "images": []} for bc in barcodes]
    )
    return sid


def test_direct_upload_keeps_raw_and_tags_barcode(client, appmod, make_barcode):
    bc = make_barcode("UP")
    resp = client.post(
        "/upload",
        files={"file": ("shot.jpg", _jpeg(1), "image/jpeg")},
        data={"barcode": bc, "fast": "1"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["barcode"] == bc
    assert body["stageStatus"] == "queued"  # external staging leaves it queued
    assert body.get("quality", {}).get("verdict") in ("keep", "retake")

    frame = _frame(appmod, bc, body["frameId"])
    assert frame is not None
    raw = Path(frame["path"])
    assert raw.is_file()  # I3 raw intact
    assert frame["name"] == raw.name
    assert frame["stage"]["status"] == "queued"
    assert frame["stage"]["id"].startswith(bc)


def test_no_barcode_no_active_stores_only(client, make_barcode):
    client.post("/api/items/active/clear")
    resp = client.post(
        "/upload", files={"file": ("loose.jpg", _jpeg(2), "image/jpeg")}, data={"fast": "1"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert not body.get("barcode") and not body.get("frameId")


def test_no_barcode_uses_active(client, make_barcode):
    bc = make_barcode("ACT")
    client.post("/api/selection", json={"barcode": bc})
    resp = client.post(
        "/upload", files={"file": ("active.jpg", _jpeg(3), "image/jpeg")}, data={"fast": "1"}
    )
    assert resp.json()["barcode"] == bc
    client.post("/api/items/active/clear")


def test_undecodable_upload_rejected_without_frame(client, appmod, make_barcode):
    bc = make_barcode("BAD")
    client.post("/api/selection", json={"barcode": bc})
    before = len((appmod.STORE.get(bc) or {}).get("frames", []))
    resp = client.post(
        "/upload", files={"file": ("x.jpg", b"not-an-image", "image/jpeg")}, data={"barcode": bc}
    )
    assert resp.status_code == 422
    after = len((appmod.STORE.get(bc) or {}).get("frames", []))
    assert after == before
    client.post("/api/items/active/clear")


def test_prestaged_requires_barcode(client, appmod, make_barcode):
    total_before = sum(
        len(item.get("frames", []))
        for item in appmod.STORE.snapshot().get("items", {}).values()
    )
    resp = client.post(
        "/upload",
        files={
            "file": ("c.png", _png(4), "image/png"),
            "original": ("o.jpg", _jpeg(4), "image/jpeg"),
        },
        data={"prestaged": "1", "stageinfo": json.dumps({"mode": "clean"})},
    )
    assert resp.status_code == 422  # I5/A1
    total_after = sum(
        len(item.get("frames", []))
        for item in appmod.STORE.snapshot().get("items", {}).values()
    )
    assert total_after == total_before


def test_prestaged_corrupt_leaves_no_frame(client, appmod, make_barcode):
    bc = make_barcode("CPRE")
    resp = client.post(
        "/upload",
        files={
            "file": ("c.png", b"corrupt", "image/png"),
            "original": ("o.jpg", _jpeg(5), "image/jpeg"),
        },
        data={"barcode": bc, "prestaged": "1", "stageinfo": json.dumps({"mode": "clean"})},
    )
    assert resp.status_code == 422
    assert (appmod.STORE.get(bc) or {}).get("frames", []) == []


def test_prestaged_writes_done_artifacts(client, appmod, make_barcode):
    bc = make_barcode("PRE")
    body = _two_hop(client, bc, 6)
    assert body["stageStatus"] == "done"
    sid = body["stageId"]
    directory = appmod.CLEANUP_ROOT / sid
    for artifact in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
        assert (directory / artifact).is_file()  # I2
    result = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    assert result["mode"] == "clean"  # I11 staging honest
    assert result["ai"]["status"] == "ok"

    frame = _frame(appmod, bc, body["frameId"])
    assert frame["stage"]["status"] == "done"
    assert frame["frameId"] and frame["stage"]["id"] == sid


def test_stage_done_import_guards(client, appmod, make_barcode):
    bc = make_barcode("IMP")
    appmod.STORE.add_frame(bc, {"name": "imp.jpg", "path": str(appmod.STORAGE / "imp.jpg")})
    fids = [f["frameId"] for f in appmod.STORE.get(bc)["frames"]]
    fid = fids[0]
    from batch import new_stage_id

    sid = new_stage_id(bc, fid)

    # Missing directory.
    assert (
        client.post(f"/api/items/{bc}/frames/{fid}/stage-done", json={"stage": {"id": sid}}).status_code
        == 409
    )
    directory = appmod.CLEANUP_ROOT / sid
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cleaned.png").write_bytes(b"x")
    # Missing preview/result.json.
    assert (
        client.post(f"/api/items/{bc}/frames/{fid}/stage-done", json={"stage": {"id": sid}}).status_code
        == 409
    )
    for art in ("cleaned-preview.jpg", "result.json"):
        (directory / art).write_bytes(b"x")
    ok = client.post(
        f"/api/items/{bc}/frames/{fid}/stage-done",
        json={"stage": {"id": sid, "status": "done", "mode": "clean"}},
    )
    assert ok.status_code == 200, ok.text

    # A second frame may not claim the same stage id (I1).
    appmod.STORE.add_frame(bc, {"name": "imp2.jpg", "path": str(appmod.STORAGE / "imp2.jpg")})
    fid2 = [f["frameId"] for f in appmod.STORE.get(bc)["frames"] if f["frameId"] != fid][0]
    shared = client.post(
        f"/api/items/{bc}/frames/{fid2}/stage-done", json={"stage": {"id": sid}}
    )
    assert shared.status_code == 409
    unknown = client.post(
        f"/api/items/{bc}/frames/9999/stage-done", json={"stage": {"id": "z"}}
    )
    assert unknown.status_code in (404, 409)


def test_decision_gate(client, appmod, make_barcode):
    bc = make_barcode("DEC")
    # Queued frame cannot be approved.
    up = client.post(
        "/upload", files={"file": ("q.jpg", _jpeg(7), "image/jpeg")}, data={"barcode": bc, "fast": "1"}
    ).json()
    queued = client.post(
        f"/api/items/{bc}/frames/{up['frameId']}/decision", json={"decision": "approved"}
    )
    assert queued.status_code == 400

    body = _two_hop(client, bc, 8)
    fid = body["frameId"]
    assert (
        client.post(f"/api/items/{bc}/frames/{fid}/decision", json={"decision": "approved"}).status_code
        == 200
    )
    # Failing rule blocks approval even when done.
    frame = _frame(appmod, bc, fid)
    appmod.STORE.update_frame(
        bc,
        fid,
        stage={**frame["stage"], "rule": {"ok": False, "verdict": "fail"}},
    )
    assert (
        client.post(f"/api/items/{bc}/frames/{fid}/decision", json={"decision": "approved"}).status_code
        == 400
    )
    assert client.post(f"/api/items/{bc}/frames/9999/decision", json={"decision": "held"}).status_code == 404


def test_manifest_only_approved_done_unless_superseded(client, appmod, make_barcode):
    bc = make_barcode("MAN")
    ids = []
    for seed in (10, 11, 12):
        body = _two_hop(client, bc, seed)
        ids.append(body["frameId"])
    for fid in ids[:2]:
        client.post(f"/api/items/{bc}/frames/{fid}/decision", json={"decision": "approved"})
    client.post(f"/api/items/{bc}/frames/{ids[2]}/decision", json={"decision": "rejected"})
    appmod.STORE.update_frame(bc, ids[1], supersededBy=ids[2])

    manifest = client.get(f"/api/items/{bc}/manifest").json()
    assert [im["frameId"] for im in manifest["images"]] == [ids[0]]
    assert manifest["max"] == appmod.MAX_PHOTOS
    excluded = {e["frameId"] for e in manifest["excluded"]}
    assert excluded == {ids[1], ids[2]}


def test_move_mints_unique_stage_and_copies_artifacts(client, appmod, make_barcode):
    src, dst = make_barcode("MVF"), make_barcode("MVT")
    body = _two_hop(client, src, 20)
    fid, old_sid = body["frameId"], body["stageId"]
    assert (appmod.CLEANUP_ROOT / old_sid / "cleaned.png").is_file()

    moved = client.post(f"/api/items/{src}/frames/{fid}/move", json={"to": dst})
    assert moved.status_code == 200, moved.text
    info = moved.json()
    new_sid = info["stageId"]
    assert info["status"] == "done"
    assert new_sid and new_sid != old_sid  # I1
    assert (appmod.CLEANUP_ROOT / new_sid / "cleaned.png").is_file()  # I4
    assert not (appmod.CLEANUP_ROOT / old_sid).exists()
    assert (appmod.STORE.get(src) or {}).get("frames") == []
    assert any(f["frameId"] == info["frameId"] for f in appmod.STORE.get(dst)["frames"])

    # Guards.
    assert client.post(f"/api/items/{dst}/frames/{info['frameId']}/move", json={"to": dst}).status_code == 400
    assert client.post(f"/api/items/{dst}/frames/9999/move", json={"to": "X"}).status_code == 404


def test_capacity_counts_distinct_frames(client, appmod, make_barcode):
    bc = make_barcode("CAP")
    for seed in range(6):
        _two_hop(client, bc, 30 + seed)
    target = client.get(f"/api/items/{bc}").json()["photoTarget"]
    assert target["distinct"] == 6 and target["ready"] is True and target["full"] is False
    _two_hop(client, bc, 40)
    target = client.get(f"/api/items/{bc}").json()["photoTarget"]
    assert target["distinct"] == 7 and target["full"] is True


def test_relay_filters_unknown_and_caps(client, appmod, make_barcode):
    bc = make_barcode("RLY")
    body = _two_hop(client, bc, 50)
    fid = body["frameId"]
    selection = client.put(f"/api/stage/{bc}", json={"frameIds": [fid, "9999"]}).json()
    assert selection["selected"] == [fid]

    relay = client.post(f"/api/stage/{bc}/relayed", json={"frameIds": [fid, "9999"]}).json()
    assert relay["relayedFrameIds"] == [fid]

    over = client.post(
        f"/api/stage/{bc}/relayed", json={"frameIds": [fid] * (appmod.MAX_PHOTOS + 1)}
    )
    assert over.status_code == 422  # I6


def test_delete_frame_removes_raw_dir_and_selection(client, appmod, make_barcode):
    bc = make_barcode("DEL")
    body = _two_hop(client, bc, 60)
    fid, sid = body["frameId"], body["stageId"]
    client.put(f"/api/stage/{bc}", json={"frameIds": [fid]})
    raw = Path(_frame(appmod, bc, fid)["path"])
    assert raw.is_file()

    resp = client.delete(f"/api/stage/{bc}/frames/{fid}")
    assert resp.status_code == 200 and resp.json()["deleted"] == fid
    assert _frame(appmod, bc, fid) is None
    assert not (appmod.CLEANUP_ROOT / sid).exists()
    assert not raw.exists()
    assert (appmod.CURATION.get(bc) or {}).get("frameIds") == []


def test_cleanup_prune_dry_run_then_real(client, appmod, make_barcode):
    orphan = appmod.CLEANUP_ROOT / make_barcode("ORPHAN")
    orphan.mkdir(parents=True, exist_ok=True)
    dry = client.post("/api/cleanup/prune", json={"dryRun": True}).json()
    assert dry["dryRun"] is True and orphan.is_dir()
    real = client.post("/api/cleanup/prune", json={"dryRun": False}).json()
    assert real["dryRun"] is False and not orphan.is_dir()


def test_trace_records_core_events(client, appmod, make_barcode):
    bc = make_barcode("TRC")
    body = _two_hop(client, bc, 70)
    fid = body["frameId"]
    client.post(f"/api/items/{bc}/frames/{fid}/decision", json={"decision": "approved"})
    client.put(f"/api/stage/{bc}", json={"frameIds": [fid]})
    client.post(f"/api/stage/{bc}/relayed", json={"frameIds": [fid]})

    events = client.get("/api/trace", params={"part": bc, "limit": 500}).json()["events"]
    kinds = {e.get("event") for e in events}
    assert {"upload", "decision", "selection", "relay"} <= kinds


def test_glass_and_stage_mode_overrides(client, appmod, make_barcode):
    bc = make_barcode("GL")
    _two_hop(client, bc, 80)
    glass = client.post(f"/api/items/{bc}/glass", json={"glass": True, "restage": False})
    assert glass.status_code == 200 and glass.json()["glass"] is True
    assert appmod.STORE.get(bc)["glass"] is True
    assert client.post("/api/items/NOPE-X/glass", json={"glass": True}).status_code == 404

    mode = client.post(f"/api/items/{bc}/stage-mode", json={"mode": "light", "restage": False})
    assert mode.status_code == 200 and mode.json()["stage_mode"] == "light"
    assert client.post(f"/api/items/{bc}/stage-mode", json={"mode": "bogus"}).status_code == 400


def test_upload_persists_stage_mode_and_transparent(client, appmod, make_barcode):
    # The phone/relay sends its stage intent; the main server must remember it so
    # a later restage does not cut out a transparent item.
    bc = make_barcode("META")
    image = np.full((160, 160, 3), 220, np.uint8)
    cv2.rectangle(image, (40, 40), (120, 120), (60, 90, 180), -1)
    resp = client.post(
        "/upload",
        files={"file": ("meta.jpg", encode_jpeg(image), "image/jpeg")},
        data={"barcode": bc, "stage_mode": "heal", "transparent": "1"},
    )
    assert resp.status_code == 200, resp.text
    item = appmod.STORE.get(bc)
    assert item["stage_mode"] == "heal"
    assert item["transparent"] is True


def test_retake_stores_message_mode_and_hints(client, appmod, make_barcode):
    bc = make_barcode("BRH")
    body = _two_hop(client, bc, 91)
    fid = body["frameId"]
    hints = {
        "space": "normalized",
        "strokes": [{"kind": "remove", "radius": 0.02, "points": [[0.1, 0.1]]}],
    }
    resp = client.post(
        f"/api/items/{bc}/frames/{fid}/retake",
        json={"message": "remove the wire top-left", "mode": "heal", "hints": hints},
    )
    assert resp.status_code == 200, resp.text
    frame = _frame(appmod, bc, fid)
    assert frame["retakeMessage"] == "remove the wire top-left"
    assert frame["retakeHints"] == hints
    assert appmod.STORE.get(bc)["stage_mode"] == "heal"


def test_reset_edits_restores_original_chain(client, appmod, make_barcode):
    bc = make_barcode("RSET")
    body = _two_hop(client, bc, 81)
    fid = body["frameId"]
    appmod.STORE.update_frame(
        bc,
        fid,
        retakeMessage="edit me",
        retakeHints={"space": "normalized", "strokes": [{"kind": "remove", "radius": 0.02, "points": [[0.2, 0.4]]}]},
        stageInput="current",
        editCount=2,
        useOriginal=True,
    )
    resp = client.post(f"/api/items/{bc}/reset-edits")
    assert resp.status_code == 200, resp.text
    assert resp.json()["queued"] >= 1
    frame = _frame(appmod, bc, fid)
    assert frame["stageInput"] == "original"
    assert int(frame.get("editCount") or 0) == 0
    assert not frame.get("retakeHints")
    assert not frame.get("useOriginal")
    assert frame["stage"]["status"] == "queued"


def test_stage_board_window_crosses_midnight(appmod):
    # The board must not go blank at local midnight while a shift is running.
    now = datetime.now(timezone.utc)
    assert appmod._item_staged_today(
        {"created": (now - timedelta(hours=5)).isoformat()}, "whatever"
    )
    assert not appmod._item_staged_today(
        {"created": (now - timedelta(hours=48)).isoformat()}, "whatever"
    )
    assert appmod._item_staged_today({"created": now.isoformat()}, "whatever")


def test_retake_builds_on_current_stage(client, appmod, make_barcode):
    # Retakes must compound: start from the last cleaned result, keep the raw
    # capture intact, and never stack a second stage on the same cleanup dir.
    bc = make_barcode("CMPD")
    body = _two_hop(client, bc, 71)
    fid = body["frameId"]
    raw = Path(_frame(appmod, bc, fid)["path"])
    cleaned = Path(appmod.CLEANUP_ROOT) / body["stageId"] / "cleaned.png"
    assert cleaned.is_file()

    hints = {"space": "normalized", "strokes": [{"kind": "remove", "radius": 0.02, "points": [[0.5, 0.5]]}]}
    resp = client.post(
        f"/api/items/{bc}/frames/{fid}/retake",
        json={"message": "finish the bar", "mode": "heal", "hints": hints},
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["input"] == "current"
    frame = _frame(appmod, bc, fid)
    assert frame["stageInput"] == "current"
    assert Path(frame["path"]) == raw
    work = Path(frame["stageInputPath"])
    assert work.is_file() and work.parent.name == "work"
    assert work.read_bytes() == cleaned.read_bytes()

    # A second retake while queued must not race the same cleanup directory.
    again = client.post(
        f"/api/items/{bc}/frames/{fid}/retake",
        json={"message": "", "mode": "heal", "hints": {}},
    )
    assert again.status_code == 200
    assert again.json().get("already") is True

    # Explicit reset stages from the raw capture again.
    appmod.STORE.update_frame(
        bc,
        fid,
        stage={"status": "done", "id": body["stageId"], "updated": datetime.now(timezone.utc).isoformat()},
    )
    reset = client.post(
        f"/api/items/{bc}/frames/{fid}/retake",
        json={"message": "", "mode": "heal", "hints": {}, "fromOriginal": True},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["input"] == "original"
    assert Path(_frame(appmod, bc, fid)["stageInputPath"]) == raw

    # "Use original" is an output choice, not a retake reset: only the explicit
    # fromOriginal flag discards the edit chain.
    appmod.STORE.update_frame(
        bc,
        fid,
        useOriginal=True,
        stage={"status": "done", "id": body["stageId"], "updated": datetime.now(timezone.utc).isoformat()},
    )
    keep = client.post(
        f"/api/items/{bc}/frames/{fid}/retake",
        json={"message": "", "mode": "heal", "hints": {}},
    )
    assert keep.status_code == 200, keep.text
    assert keep.json()["input"] == "current"


def test_stage_parts_shows_pending_and_versions(client, appmod, make_barcode):
    # The board must keep a photo visible while it re-stages and its preview URL
    # must change so the browser reloads the fresh image after the retake.
    bc = make_barcode("PEND")
    up = client.post(
        "/upload",
        files={"file": ("shot.jpg", _jpeg(61), "image/jpeg")},
        data={"barcode": bc, "fast": "1"},
    )
    assert up.status_code == 200, up.text
    body = up.json()
    fid = body["frameId"]
    sid = body["stageId"]
    sess = _session_with(appmod, bc)

    parts = client.get(f"/api/stage/parts?session={sess}").json()
    part = next(p for p in parts["parts"] if p["barcode"] == bc)
    frame = next(f for f in part["frames"] if f["frameId"] == fid)
    assert frame["stageStatus"] == "queued"
    assert frame["eval"] is None
    assert part["selected"] == []
    assert frame["previewUrl"].startswith("/photos/")

    # Complete the stage out-of-band, as the external worker would, and write
    # the preview artifact the board links to.
    stage_dir = Path(appmod.CLEANUP_ROOT) / sid
    stage_dir.mkdir(parents=True, exist_ok=True)
    (stage_dir / "cleaned-preview.jpg").write_bytes(_png(62))
    appmod.STORE.update_frame(
        bc,
        fid,
        stage={
            "status": "done",
            "id": sid,
            "mode": "heal",
            "requestedMode": "heal",
            "updated": datetime.now(timezone.utc).isoformat(),
            "rule": {"ok": True, "verdict": "pass", "checks": []},
            "metrics": {"width": 320, "height": 240},
            "hard_gate": {"fail": False, "violations": []},
        },
    )
    parts = client.get(f"/api/stage/parts?session={sess}").json()
    part = next(p for p in parts["parts"] if p["barcode"] == bc)
    frame = next(f for f in part["frames"] if f["frameId"] == fid)
    assert frame["stageStatus"] == "done"
    assert "/cleanup/" in frame["previewUrl"] and "?v=" in frame["previewUrl"]
    assert frame["eval"] and frame["eval"]["verdict"] == "ok"
    assert fid in part["selected"]

    # Re-stage: the frame stays on the board as pending, is not relayable, and
    # the preview URL carries the new stage version.
    restage = client.post(f"/api/items/{bc}/frames/{fid}/restage")
    assert restage.status_code == 200
    parts = client.get(f"/api/stage/parts?session={sess}").json()
    part = next(p for p in parts["parts"] if p["barcode"] == bc)
    frame = next(f for f in part["frames"] if f["frameId"] == fid)
    assert frame["stageStatus"] == "queued"
    assert part["selected"] == []
    assert "?v=" in frame["previewUrl"]


def test_restage_requeues_without_changing_ids(client, appmod, make_barcode):
    bc = make_barcode("RST")
    body = _two_hop(client, bc, 90)
    fid = body["frameId"]
    restaged = client.post(f"/api/items/{bc}/frames/{fid}/restage")
    assert restaged.status_code == 200 and restaged.json()["status"] == "queued"
    frame = _frame(appmod, bc, fid)
    assert frame["stage"]["status"] == "queued"
    assert client.post(f"/api/items/{bc}/frames/9999/restage").status_code == 404


def test_upload_records_barcode_source(client, appmod, make_barcode):
    bc = make_barcode("SRC")
    form = client.post(
        "/upload",
        files={"file": ("f.jpg", _jpeg(1), "image/jpeg")},
        data={"barcode": bc, "fast": "1"},
    )
    assert form.json()["barcodeSource"] == "form"

    client.post("/api/items/active/clear")
    header = client.post(
        "/upload",
        files={"file": ("h.jpg", _jpeg(2), "image/jpeg")},
        headers={"X-Pipeline-Barcode": bc},
        data={"fast": "1"},
    )
    assert header.json()["barcodeSource"] == "header"

    client.post("/api/selection", json={"barcode": bc})
    active = client.post(
        "/upload", files={"file": ("a.jpg", _jpeg(3), "image/jpeg")}, data={"fast": "1"}
    )
    assert active.json()["barcodeSource"] == "active"

    client.post("/api/items/active/clear")
    none = client.post(
        "/upload", files={"file": ("n.jpg", _jpeg(4), "image/jpeg")}, data={"fast": "1"}
    )
    assert none.json()["barcodeSource"] == "none"


def test_audit_reports_clean_item(client, appmod, make_barcode):
    bc = make_barcode("AUD")
    body = _two_hop(client, bc, 95)
    audit = client.get(f"/api/items/{bc}/audit")
    assert audit.status_code == 200, audit.text
    report = audit.json()
    assert report["ok"] is True
    assert report["frameCount"] == 1
    frame = report["frames"][0]
    assert frame["frameId"] == body["frameId"]
    assert frame["rawExists"] is True
    assert all(frame["artifacts"].values())
    assert client.get("/api/items/NOPE-X/audit").status_code == 404


def test_audit_flags_missing_artifact_and_shared_stage(client, appmod, make_barcode):
    bc = make_barcode("AUDBAD")
    appmod.STORE.add_frame(bc, {"name": "a.jpg", "path": str(appmod.STORAGE / "a.jpg")})
    appmod.STORE.add_frame(bc, {"name": "b.jpg", "path": str(appmod.STORAGE / "b.jpg")})
    frames = appmod.STORE.get(bc)["frames"]
    for frame in frames:
        appmod.STORE.update_frame(
            bc, frame["frameId"], stage={"status": "done", "id": "shared-missing-dir"}
        )
    report = client.get(f"/api/items/{bc}/audit").json()
    assert report["ok"] is False
    problems = {p["problem"] for p in report["problems"]}
    assert "stage dir missing" in problems
    assert "shared stage id" in problems
    assert "shared-missing-dir" in report["sharedStageIds"]


def test_relay_of_nothing_keeps_pending(client, appmod, make_barcode):
    bc = make_barcode("RLY0")
    body = _two_hop(client, bc, 97)
    fid = body["frameId"]
    client.put(f"/api/stage/{bc}", json={"frameIds": [fid]})
    assert (appmod.CURATION.get(bc) or {}).get("relayedFrameIds") in (None, [])

    empty = client.post(f"/api/stage/{bc}/relayed", json={"frameIds": ["9999"]})
    assert empty.status_code == 200
    assert empty.json()["relayed"] is False
    # The empty relay must not overwrite/clear stored relay state (I8).
    after_empty = appmod.CURATION.get(bc) or {}
    assert after_empty.get("relayedFrameIds") in (None, [])
    assert after_empty.get("relayedSignature") is None

    real = client.post(f"/api/stage/{bc}/relayed", json={"frameIds": [fid]})
    assert real.json()["relayed"] is True and real.json()["relayedFrameIds"] == [fid]
    assert (appmod.CURATION.get(bc) or {}).get("relayedFrameIds") == [fid]


def test_stage_parts_surfaces_stage_errors(client, appmod, make_barcode):
    bc = make_barcode("ERRP")
    body = _two_hop(client, bc, 96)
    sess = _session_with(appmod, bc)
    # Add a second, failed frame so the part still lists (it has one done frame)
    # and the failure is visible instead of silently lowering the count.
    appmod.STORE.add_frame(bc, {"name": "bad.jpg", "path": str(appmod.STORAGE / "bad.jpg")})
    bad_id = appmod.STORE.get(bc)["frames"][-1]["frameId"]
    appmod.STORE.update_frame(
        bc, bad_id, stage={"status": "error", "id": "bad-stage", "error": "rembg OOM"}
    )
    parts = client.get(f"/api/stage/parts?session={sess}").json()["parts"]
    part = next(p for p in parts if p["barcode"] == bc)
    assert part["errorCount"] == 1
    assert part["errors"][0]["frameId"] == bad_id
    assert "OOM" in part["errors"][0]["error"]
    # The successful frame is still relayable.
    assert body["frameId"] in part["available"]


def test_stage_parts_shows_today_snap_without_session(client, appmod, make_barcode):
    # A fresh snap must appear even before the extension registers a session;
    # only parts last snapped on a previous day are sanitized off the board.
    for entry in appmod.SESSIONS.list().get("sessions", []):
        appmod.SESSIONS.delete(entry["id"])
    bc = make_barcode("TODAY")
    up = client.post(
        "/upload",
        files={"file": ("shot.jpg", _jpeg(47), "image/jpeg")},
        data={"barcode": bc, "fast": "1"},
    )
    assert up.status_code == 200, up.text
    board = client.get("/api/stage/parts").json()
    assert any(part["barcode"] == bc for part in board["parts"])


def test_item_snapped_today_sanitizes_old(appmod):
    now = datetime.now(timezone.utc)
    today = now.astimezone().date().isoformat()
    old = (now - timedelta(days=3)).isoformat()
    assert appmod._item_snapped_today({"created": now.isoformat()}, today)
    assert not appmod._item_snapped_today(
        {"created": old, "frames": [{"received": old}]}, today
    )
    # A re-snap on an old barcode still counts as today's work.
    assert appmod._item_snapped_today(
        {"created": old, "frames": [{"received": now.isoformat()}]}, today
    )
