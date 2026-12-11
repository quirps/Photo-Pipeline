"""Negative paths and edit endpoints: error codes must be honest, not 500."""
from __future__ import annotations

import base64
import json

import cv2
import numpy as np

from helpers import encode_jpeg, encode_png, random_image


def _two_hop(client, barcode: str, seed: int) -> dict:
    raw = encode_jpeg(random_image(seed))
    resp = client.post(
        "/upload",
        files={
            "file": ("cleaned.png", encode_png(random_image(seed)), "image/png"),
            "original": ("orig.jpg", raw, "image/jpeg"),
        },
        data={
            "barcode": barcode,
            "prestaged": "1",
            "stageinfo": json.dumps(
                {
                    "mode": "clean",
                    "metrics": {"width": 96, "height": 96},
                    "rule": {"ok": True, "verdict": "pass", "checks": []},
                    "ai": {"status": "ok"},
                }
            ),
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_attach_frame_errors(client, appmod, make_barcode):
    bc = make_barcode("ATT")
    assert client.post(f"/api/items/{bc}/frames", json={"name": "missing.jpg"}).status_code == 404

    name = f"{bc}.jpg"
    (appmod.STORAGE / name).write_bytes(encode_jpeg(random_image(4)))
    first = client.post(f"/api/items/{bc}/frames", json={"name": name})
    assert first.status_code == 200, first.text
    again = client.post(f"/api/items/{bc}/frames", json={"name": name})
    assert again.status_code == 400  # already attached somewhere


def test_brighten_and_adjust_endpoints(client, appmod, make_barcode):
    bc = make_barcode("EDIT")
    assert client.post(f"/api/items/{bc}/frames/9999/brighten").status_code == 404
    assert client.post(f"/api/items/{bc}/frames/9999/adjust").status_code == 404
    body = _two_hop(client, bc, 12)
    fid = body["frameId"]
    bright = client.post(f"/api/items/{bc}/frames/{fid}/brighten", json={"strength": 1.2})
    assert bright.status_code == 200
    assert bright.headers["content-type"].startswith("image/jpeg")
    assert bright.content[:2] == b"\xff\xd8"
    dark = client.post(
        f"/api/items/{bc}/frames/{fid}/adjust", json={"direction": "darken", "strength": 1.1}
    )
    assert dark.status_code == 200 and dark.content[:2] == b"\xff\xd8"


def test_blank_upload_is_rejected(client, make_barcode):
    bc = make_barcode("BLANK")
    black = np.zeros((160, 160, 3), np.uint8)
    resp = client.post(
        "/upload",
        files={"file": ("blank.jpg", encode_jpeg(black), "image/jpeg")},
        data={"barcode": bc},
    )
    assert resp.status_code == 422, resp.text
    assert "blank" in resp.json()["error"].lower()
    assert resp.json()["blank"]["mean"] < 5

    # A normal paper scene still uploads (the guard is not a darkness filter).
    normal = np.full((160, 160, 3), 220, np.uint8)
    cv2.rectangle(normal, (40, 40), (120, 120), (60, 90, 180), -1)
    ok = client.post(
        "/upload",
        files={"file": ("ok.jpg", encode_jpeg(normal), "image/jpeg")},
        data={"barcode": bc},
    )
    assert ok.status_code == 200, ok.text


def test_cleanup_judge_missing_with_header(client):
    resp = client.post(
        "/api/cleanup/does-not-exist/judge", headers={"X-Requested-With": "photopipeline"}
    )
    assert resp.status_code == 404


def test_session_endpoint_validation(client, make_barcode):
    assert client.get("/api/sessions/nope-000").status_code == 404
    assert client.put("/api/sessions/nope-000", json={"cards": []}).status_code == 404
    assert client.put("/api/sessions/nope-000/image/abc12345", json={"dataUrl": "x"}).status_code in (400, 404)

    sid = client.post("/api/sessions", json={"label": "pytest"}).json()["session"]["id"]
    assert client.put(f"/api/sessions/{sid}/image/bad hash", json={"dataUrl": "x"}).status_code == 400
    assert client.put(f"/api/sessions/{sid}/image/goodhash1", json={"dataUrl": "nope"}).status_code == 400
    img = "data:image/png;base64," + base64.b64encode(encode_png(random_image(5, 16, 16))).decode()
    ok = client.put(f"/api/sessions/{sid}/image/goodhash1", json={"dataUrl": img})
    assert ok.status_code == 200
    fetched = client.get(f"/api/sessions/{sid}/image/goodhash1")
    assert fetched.status_code == 200 and fetched.content[:4] == b"\x89PNG"


def test_match_photo_requires_image(client, make_barcode):
    bc = make_barcode("MATCH")
    assert client.post("/api/items/NOPE-X/match-photo", json={"image": ""}).status_code == 404
    client.post("/api/selection", json={"barcode": bc})  # create the item
    assert client.post(f"/api/items/{bc}/match-photo", json={"image": ""}).status_code == 400


def test_item_staged_and_frames_shapes(client, make_barcode):
    bc = make_barcode("SHAP")
    body = _two_hop(client, bc, 13)
    staged = client.get(f"/api/items/{bc}/staged").json()
    assert staged["count"] >= 1
    assert any(img["frameId"] == body["frameId"] for img in staged["images"])
    frames = client.get(f"/api/items/{bc}/frames").json()
    assert frames["barcode"] == bc
    assert frames["frames"][0]["stage"]["status"] == "done"
    assert client.get("/api/items/NOPE-Y/staged").status_code == 404
