"""HTTP surface: pages, health/info, selection, diagnostics, admin gating."""
from __future__ import annotations

import json


def test_health_and_info(client, appmod):
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body.get("ok") is True
    assert "version" in body

    info = client.get("/api/info")
    assert info.status_code == 200
    payload = info.json()
    assert "upload" in payload and "lan_ip" in payload


def test_pages_serve(client):
    for path in ("/", "/review", "/review-classic", "/verify", "/mobile", "/stage", "/capture", "/mock.html"):
        resp = client.get(path)
        assert resp.status_code == 200, (path, resp.status_code)
        assert resp.text
    mock = client.get("/mock.html").text
    assert "Mock folder import" in mock and "Instant mock" in mock


def test_service_worker_and_manifest(client):
    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert "cache" in sw.text.lower() or "addEventListener" in sw.text

    manifest = client.get("/mobile.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json().get("name")


def test_apk_route_matches_file_presence(client):
    from pathlib import Path

    import app as appmod

    apk = Path(appmod.BASE) / "static" / "pipeline-relay.apk"
    resp = client.get("/app")
    if apk.is_file():
        assert resp.status_code == 200
        assert resp.content[:2] == b"PK"
    else:  # pragma: no cover - kit always ships the apk
        assert resp.status_code in (404, 500)


def test_unknown_cleanup_is_404(client):
    assert client.get("/api/cleanup/does-not-exist").status_code == 404
    assert client.get("/api/cleanup/does-not-exist/manifest").status_code == 404


def test_judge_requires_custom_header(client):
    blocked = client.post("/api/cleanup/does-not-exist/judge")
    assert blocked.status_code == 403


def test_selection_roundtrip_and_validation(client, make_barcode):
    bc = make_barcode("SEL")
    resp = client.post("/api/selection", json={"barcode": bc})
    assert resp.status_code == 200
    version = resp.json()["version"]
    assert resp.json()["active"] == bc

    # Re-scanning the same part bumps the version so the relay can react.
    again = client.post("/api/selection", json={"barcode": bc}).json()
    assert again["version"] > version

    assert client.get("/api/selection").json()["active"] == bc
    assert client.post("/api/selection", json={"barcode": "  "}).status_code == 400

    cleared = client.post("/api/items/active/clear")
    assert cleared.json()["active"] == ""
    assert client.get("/api/selection").json()["active"] == ""


def test_items_and_manifest_404(client):
    items = client.get("/api/items")
    assert items.status_code == 200
    assert isinstance(items.json().get("items"), list)
    assert client.get("/api/items/NOPE-DOES-NOT-EXIST").status_code == 404
    assert client.get("/api/items/NOPE-DOES-NOT-EXIST/manifest").status_code == 404


def test_capture_contract(client, make_barcode):
    bc = make_barcode("CAP")
    client.post("/api/selection", json={"barcode": bc})
    state = client.get("/api/capture").json()
    assert state["barcode"] == bc and state["active"] is True
    assert isinstance(state["token"], int)  # Java relay parses a long

    forced = client.post("/api/capture", json={}).json()
    assert isinstance(forced["token"], int)
    assert forced["token"] != state["token"]

    client.post("/api/items/active/clear")
    assert client.post("/api/capture", json={}).status_code == 409


def test_logs_and_diag(client, make_barcode):
    bc = make_barcode("LOG")
    posted = client.post("/api/log", json={"stage": "client", "event": "pytest", "barcode": bc})
    assert posted.status_code == 200
    logs = client.get("/api/logs", params={"stage": "client", "barcode": bc}).json()
    assert logs["count"] >= 1
    assert any(ev.get("event") == "pytest" for ev in logs["events"])
    assert logs["path"]

    summary = client.get("/api/diag/summary").json()
    assert summary["ok"] is True
    assert {"counts", "problems", "problemCount", "logPath"} <= set(summary)


def test_request_id_is_echoed(client):
    rid = "pytest-rid-1"
    resp = client.get("/api/selection", headers={"X-Pipeline-Request": rid})
    assert resp.headers.get("X-Request-ID") == rid


def test_admin_endpoints_are_gated(client, make_barcode):
    assert client.get("/api/admin/status").status_code == 403
    resp = client.post(
        "/api/admin/decision",
        json={"barcode": make_barcode("A"), "frameId": "9999", "decision": "approved"},
    )
    assert resp.status_code == 403

    admin = client.get("/api/admin/status", headers={"X-Requested-With": "photopipeline"})
    assert admin.status_code == 200


def test_path_traversal_rejected(client):
    assert client.get("/api/cleanup/..%2f..%2fetc/manifest").status_code == 404
    assert client.get("/cleanup/..%2f..%2fsecret/cleaned.png").status_code == 404
    assert client.get("/photos/..%2f..%2fsecret").status_code == 404
