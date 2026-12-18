"""Stage-service batch zip flow: item metadata reaches staging and results."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest

KIT = Path(__file__).resolve().parents[1]
for path in (KIT / "tools", KIT / "server"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

_TMP = Path(tempfile.mkdtemp(prefix="pp-stage-batch-test-"))
os.environ.setdefault("PIPELINE_STAGE_TRACE", str(_TMP / "trace.jsonl"))
os.environ.setdefault("PIPELINE_STAGE_LOG", str(_TMP / "stage.log"))
os.environ.setdefault("PIPELINE_DAILY_INCOMING", str(_TMP / "daily-incoming"))
os.environ.setdefault("PIPELINE_BATCH_OUT", str(_TMP / "batch-results"))
os.environ.setdefault("PIPELINE_BATCH_AUTO", "0")

import stage_service as svc  # noqa: E402


def _jpg(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    image = rng.integers(0, 255, (64, 96, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", image)
    assert ok
    return buf.tobytes()


def _batch_zip(path: Path) -> Path:
    manifest = {
        "images": [
            {
                "name": "2026-12-17_0001_BOOK1.jpg",
                "zipEntry": "2026-12-17/images/BOOK1/2026-12-17_0001_BOOK1.jpg",
                "partNumber": "BOOK1",
                "itemMetaPath": "2026-12-17/item_meta/BOOK1.json",
                "item": {"partNumber": "BOOK1", "title": "Rare comic book"},
            },
            {
                "name": "2026-12-17_0002_SHIRT1.jpg",
                "zipEntry": "2026-12-17/images/SHIRT1/2026-12-17_0002_SHIRT1.jpg",
                "partNumber": "SHIRT1",
                "itemMetaPath": "2026-12-17/item_meta/SHIRT1.json",
            },
            {
                "name": "2026-12-17_0003_PLAIN1.jpg",
                "zipEntry": "2026-12-17/images/PLAIN1/2026-12-17_0003_PLAIN1.jpg",
                "partNumber": "PLAIN1",
            },
        ],
        "items": [],
    }
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("2026-12-17/manifest.json", json.dumps(manifest))
        zf.writestr("2026-12-17/images/BOOK1/2026-12-17_0001_BOOK1.jpg", _jpg(1))
        zf.writestr("2026-12-17/images/SHIRT1/2026-12-17_0002_SHIRT1.jpg", _jpg(2))
        zf.writestr("2026-12-17/images/PLAIN1/2026-12-17_0003_PLAIN1.jpg", _jpg(3))
        zf.writestr(
            "2026-12-17/item_meta/SHIRT1.json",
            json.dumps({"partNumber": "SHIRT1", "item": {"title": "Cotton shirt on hanger"}}),
        )
    return path


def _fake_stage(seen: list):
    def _stage(image, item_meta):
        seen.append(item_meta)
        return {
            "result": {
                "cleaned": image.copy(),
                "metrics": {"changed_fraction": 0.2, "wash_prop_pixels": 0},
                "rule": {"verdict": "pass"},
                "hard_gate": {"fail": False},
                "lasso_info": {"mode": "wash_heal"},
                "params": {},
            },
            "closeup": False,
            "closeup_reason": "",
        }

    return _stage


def test_batch_zip_stages_with_item_metadata(tmp_path, monkeypatch):
    zip_path = _batch_zip(tmp_path / "batch-test.zip")
    mod = tmp_path / "out"
    monkeypatch.setattr(svc, "BATCH_OUT_DIR", mod)
    monkeypatch.setattr(svc, "BATCH_MAX_DIM", 900)
    seen: list = []
    monkeypatch.setattr(svc, "_stage_batch_image", _fake_stage(seen))

    status = svc._process_batch_zip(zip_path)

    assert status["state"] == "done"
    assert status["total"] == 3 and status["ok"] == 3 and status["errors"] == 0
    assert status["withMeta"] == 2
    by_name = {
        "2026-12-17_0001_BOOK1.jpg": seen[0],
        "2026-12-17_0002_SHIRT1.jpg": seen[1],
        "2026-12-17_0003_PLAIN1.jpg": seen[2],
    }
    assert by_name["2026-12-17_0001_BOOK1.jpg"]["title"] == "Rare comic book"
    assert by_name["2026-12-17_0002_SHIRT1.jpg"]["title"] == "Cotton shirt on hanger"
    assert by_name["2026-12-17_0003_PLAIN1.jpg"] is None

    rows = [
        json.loads(line)
        for line in (mod / "batch-test" / "results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 3
    flags = {row["part"]: row["meta_flags"] for row in rows}
    assert flags["BOOK1"]["text_product"] is True
    assert flags["SHIRT1"]["hanger_apparel"] is True
    assert flags["PLAIN1"] == {"text_product": False, "hanger_apparel": False}
    for row in rows:
        assert row["ok"] is True
        assert (mod / "batch-test" / row["staged"]).is_file()
    summary = json.loads((mod / "batch-test" / "summary.json").read_text(encoding="utf-8"))
    assert summary["ok"] == 3 and summary["withMeta"] == 2


def test_stage_endpoint_accepts_item_meta_json(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    captured: dict = {}

    def _fake_run(image, mode, glass, fast, protect_boxes=None, transparent=False, hints=None, item_meta=None):
        captured["item_meta"] = item_meta
        return {
            "cleaned": image.copy(),
            "metrics": {},
            "rule": {"verdict": "pass"},
            "hard_gate": {"fail": False},
            "lasso_info": {"mode": "wash_heal"},
            "params": {},
        }

    monkeypatch.setattr(svc, "TOKEN", "")
    monkeypatch.setattr(svc, "AI_ENABLED", False)
    monkeypatch.setattr(svc, "_run_stage", _fake_run)
    client = TestClient(svc.app)
    r = client.post(
        "/stage",
        files={"file": ("x.jpg", _jpg(9), "image/jpeg")},
        data={
            "mode": "wash_heal",
            "part": "BOOK1",
            "title": "Rare comic book",
            "item_meta": json.dumps({"description": "Vintage comic", "specifications": {"Type": ["Comic"]}}),
        },
    )
    assert r.status_code == 200
    meta = captured["item_meta"]
    assert meta["title"] == "Rare comic book"
    assert meta["description"] == "Vintage comic"
    assert meta["specifications"] == {"Type": ["Comic"]}


def test_daily_batch_raw_queues_staging(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    zip_path = _batch_zip(tmp_path / "smoke.zip")
    incoming = tmp_path / "incoming"
    mod = tmp_path / "out"
    monkeypatch.setattr(svc, "INCOMING_DIR", incoming)
    monkeypatch.setattr(svc, "BATCH_OUT_DIR", mod)
    monkeypatch.setattr(svc, "BATCH_AUTO", True)
    monkeypatch.setattr(svc, "TOKEN", "t")
    monkeypatch.setattr(svc, "BATCH_STATE", {})
    seen: list = []
    monkeypatch.setattr(svc, "_stage_batch_image", _fake_stage(seen))
    client = TestClient(svc.app)

    r = client.post(
        "/daily-batch/raw?name=smoke.zip",
        content=zip_path.read_bytes(),
        headers={"Content-Type": "application/zip", "X-Stage-Token": "t"},
    )
    assert r.status_code == 200
    assert r.json()["stage"]["queued"] is True

    deadline = time.time() + 10.0
    status_path = mod / "smoke" / "status.json"
    status = {}
    while time.time() < deadline:
        if status_path.is_file():
            status = json.loads(status_path.read_text(encoding="utf-8"))
            if status.get("state") in ("done", "failed", "skipped"):
                break
        time.sleep(0.05)
    assert status.get("state") == "done"
    assert status.get("ok") == 3 and status.get("withMeta") == 2
    listing = client.get("/daily-batches").json()
    entry = next(item for item in listing["items"] if item["name"] == "smoke.zip")
    assert entry["stage"]["state"] == "done"


def test_daily_batch_results_zip_returns_staged_pngs(tmp_path, monkeypatch):
    import io

    from fastapi.testclient import TestClient

    zip_path = _batch_zip(tmp_path / "smoke2.zip")
    incoming = tmp_path / "incoming"
    mod = tmp_path / "out"
    monkeypatch.setattr(svc, "INCOMING_DIR", incoming)
    monkeypatch.setattr(svc, "BATCH_OUT_DIR", mod)
    monkeypatch.setattr(svc, "BATCH_AUTO", True)
    monkeypatch.setattr(svc, "TOKEN", "t")
    monkeypatch.setattr(svc, "BATCH_STATE", {})
    seen: list = []
    monkeypatch.setattr(svc, "_stage_batch_image", _fake_stage(seen))
    client = TestClient(svc.app)

    r = client.post(
        "/daily-batch/raw?name=smoke2.zip",
        content=zip_path.read_bytes(),
        headers={"Content-Type": "application/zip", "X-Stage-Token": "t"},
    )
    assert r.status_code == 200
    deadline = time.time() + 10.0
    status_path = mod / "smoke2" / "status.json"
    status = {}
    while time.time() < deadline:
        if status_path.is_file():
            status = json.loads(status_path.read_text(encoding="utf-8"))
            if status.get("state") in ("done", "failed", "skipped"):
                break
        time.sleep(0.05)
    assert status.get("state") == "done"

    listing = client.get("/daily-batches").json()
    entry = next(item for item in listing["items"] if item["name"] == "smoke2.zip")
    assert entry["resultsUrl"] == "/daily-batches/smoke2/results.zip"

    assert client.get("/daily-batches/smoke2/results.zip").status_code == 401

    resp = client.get("/daily-batches/smoke2/results.zip", headers={"X-Stage-Token": "t"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        names = set(zf.namelist())
        pngs = sorted(n for n in names if n.startswith("staged/") and n.endswith(".png"))
        assert len(pngs) == 3, names
        assert {"manifest.json", "results.jsonl", "summary.json"} <= names
        manifest = json.loads(zf.read("manifest.json"))
        assert len(manifest["images"]) == 3
        img = cv2.imdecode(np.frombuffer(zf.read(pngs[0]), np.uint8), cv2.IMREAD_COLOR)
        assert img is not None and img.shape[:2] == (64, 96)

    assert (
        client.get("/daily-batches/nope/results.zip", headers={"X-Stage-Token": "t"}).status_code
        == 404
    )
    running = mod / "pending" / "status.json"
    running.parent.mkdir(parents=True, exist_ok=True)
    running.write_text(json.dumps({"state": "running"}), encoding="utf-8")
    assert (
        client.get("/daily-batches/pending/results.zip", headers={"X-Stage-Token": "t"}).status_code
        == 409
    )


def test_daily_batch_raw_dispatches_to_gcp_backend(tmp_path, monkeypatch):
    import threading

    from fastapi.testclient import TestClient

    zip_path = _batch_zip(tmp_path / "gcp-smoke.zip")
    incoming = tmp_path / "incoming"
    mod = tmp_path / "out"
    monkeypatch.setattr(svc, "INCOMING_DIR", incoming)
    monkeypatch.setattr(svc, "BATCH_OUT_DIR", mod)
    monkeypatch.setattr(svc, "BATCH_AUTO", True)
    monkeypatch.setattr(svc, "BATCH_BACKEND", "gcp")
    monkeypatch.setattr(svc, "TOKEN", "")
    monkeypatch.setattr(svc, "BATCH_STATE", {})
    called: list = []
    done_event = threading.Event()

    def fake_gcp(zip_file, stem, state, update):
        called.append((zip_file.name, stem, state.get("state")))
        update(state="done", ok=3, total=3, errors=0, withMeta=2)
        done_event.set()

    monkeypatch.setattr(svc, "_run_gcp_batch", fake_gcp)
    client = TestClient(svc.app)
    r = client.post(
        "/daily-batch/raw?name=gcp-smoke.zip",
        content=zip_path.read_bytes(),
        headers={"Content-Type": "application/zip"},
    )
    assert r.status_code == 200
    assert r.json()["stage"]["backend"] == "gcp"
    assert done_event.wait(5.0)
    assert called and called[0][0] == "gcp-smoke.zip"
    listing = client.get("/daily-batches").json()
    entry = next(item for item in listing["items"] if item["name"] == "gcp-smoke.zip")
    assert entry["stage"]["state"] == "done"
    assert entry.get("resultsUrl") == "/daily-batches/gcp-smoke/results.zip"
