"""Single-photo daily relay probe + item manifest + raw upload endpoint."""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
for path in (KIT / "tools", KIT / "tools" / "e2e"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import daily_relay_probe as probe  # noqa: E402


SAMPLE_ITEM = {
    "Data": {
        "ItemId": 1796344001906,
        "Partnum": "NMB16350",
        "Title": "Set of 3 Nikko Blue Peony Dinner Plates Scalloped Rim FLAWED",
        "ShortDescription": "Nikko blue peony plates",
        "Description": "<b>Set of 3</b> porcelain dinner plates",
        "ConditionDescription": "Used, flawed rim",
        "CategoryName": "Dinnerware & Serveware",
        "PrimaryCategoryId": 1234,
        "EbayCategoryName": "Dinnerware",
        "Specifications": [
            {"Name": "Brand", "Value": "Nikko"},
            {"Name": "Color", "Values": ["Blue", "White"]},
            {"Name": "Material", "Value": "Porcelain"},
            {"Name": "Number of Items", "Value": "3"},
        ],
        "EbayPictures": [
            {"Url": "https://np.swedemom.com/img/plate-1.jpg"},
            {"URL": "https://np.swedemom.com/img/plate-2.jpg"},
        ],
    }
}


def test_normalize_get_item_flattens_specs_and_pictures():
    item = probe.normalize_get_item(SAMPLE_ITEM, "NMB16350")
    assert item["itemId"] == "1796344001906"
    assert item["partNumber"] == "NMB16350"
    assert item["title"].startswith("Set of 3 Nikko")
    assert item["description"] == "Set of 3 porcelain dinner plates"
    assert item["conditionDescription"] == "Used, flawed rim"
    assert item["category"]["id"] == "1234"
    assert item["category"]["name"] == "Dinnerware & Serveware"
    assert item["specifications"]["Brand"] == ["Nikko"]
    assert item["specifications"]["Color"] == ["Blue", "White"]
    assert item["specifications"]["Number of Items"] == ["3"]
    assert item["pictures"] == [
        "https://np.swedemom.com/img/plate-1.jpg",
        "https://np.swedemom.com/img/plate-2.jpg",
    ]


def test_build_probe_zip_roundtrips_through_training_pipeline(tmp_path):
    photo = tmp_path / "IMG_0001.JPG"
    payload = b"fake-jpeg-bytes-for-the-probe"
    photo.write_bytes(payload)
    item = probe.normalize_get_item(SAMPLE_ITEM, "NMB16350")
    built = probe.build_probe_zip(
        photo,
        tmp_path / "out",
        item,
        raw_item=SAMPLE_ITEM,
        name="daily-probe-2026-12-16.zip",
        batch_date="2026-12-16",
    )
    zip_path = Path(built["zip"])
    assert zip_path.is_file()
    assert built["sha1"] == hashlib.sha1(payload).hexdigest()
    assert built["sha256"] == hashlib.sha256(payload).hexdigest()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "2026-12-16/2026-12-16_0001.jpg" in names
        assert "2026-12-16/manifest.csv" in names
        assert "2026-12-16/manifest.json" in names
        assert "2026-12-16/item.json" in names
        manifest = json.loads(zf.read("2026-12-16/manifest.json"))
    row = manifest["images"][0]
    assert row["sha1"] == built["sha1"]
    assert row["sha256"] == built["sha256"]
    assert row["partNumber"] == "NMB16350"
    assert row["item"]["specifications"]["Brand"] == ["Nikko"]
    with Path(built["manifestCsv"]).open(encoding="utf-8") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert csv_rows[0]["sha1"] == built["sha1"]
    assert csv_rows[0]["sha256"] == built["sha256"]

    import training_pipeline

    daily_root = tmp_path / "training-daily"
    state = {"zips": {}, "loose": {}, "batches": {}, "last_run": ""}
    result = training_pipeline._extract_zip(zip_path, daily_root, state)
    assert result["status"] == "ok" and result["added"] == 1
    batch_dir = daily_root / "2026-12-16"
    extracted = batch_dir / "images" / "2026-12-16_0001.jpg"
    assert extracted.read_bytes() == payload
    with (batch_dir / "manifest.csv").open(encoding="utf-8") as handle:
        batch_rows = list(csv.DictReader(handle))
    assert batch_rows[0]["sha1"] == built["sha1"]
    assert batch_rows[0]["sha256"] == built["sha256"]
    item_manifest = batch_dir / "item-manifests" / "daily-probe-2026-12-16.json"
    assert item_manifest.is_file()
    saved = json.loads(item_manifest.read_text(encoding="utf-8"))
    assert saved["manifest"]["images"][0]["partNumber"] == "NMB16350"


class _ProbeHandler(BaseHTTPRequestHandler):
    token = "tok"
    requests: list[dict] = []

    def log_message(self, *_args):  # noqa: D401 - quiet test server
        return

    def _send(self, code: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        type(self).requests.append({"method": "GET", "path": self.path})
        if self.path.startswith("/health"):
            self._send(200, {"ok": True, "version": "test"})
        elif self.path.startswith("/daily-batches"):
            self._send(200, {"ok": True, "items": []})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        type(self).requests.append(
            {
                "method": "POST",
                "path": self.path,
                "token": self.headers.get("X-Stage-Token"),
                "batch": self.headers.get("X-Batch-Name"),
                "content_type": self.headers.get("Content-Type"),
                "length": len(body),
            }
        )
        if self.headers.get("X-Stage-Token") != self.token:
            self._send(401, {"error": "bad stage token"})
            return
        self._send(200, {"ok": True, "name": "probe.zip", "bytes": len(body)})


def test_probe_endpoint_and_uploads_against_local_server(tmp_path):
    _ProbeHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ProbeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        photo = tmp_path / "photo.jpg"
        photo.write_bytes(b"photo-bytes")
        item = probe.normalize_get_item(SAMPLE_ITEM, "NMB16350")
        built = probe.build_probe_zip(photo, tmp_path / "out", item)
        zip_path = Path(built["zip"])

        checked = probe.probe_endpoint(base)
        assert checked["ok"] is True
        assert [step["step"] for step in checked["steps"]] == [
            "dns",
            "tcp",
            "health",
            "daily-batches",
        ]

        upload = probe.upload_probe(base, "tok", zip_path, zip_name="probe.zip", endpoint="/daily-batch")
        assert upload["ok"] is True and upload["status"] == 200
        raw = probe.upload_probe(base, "tok", zip_path, zip_name="probe.zip", endpoint="/daily-batch/raw")
        assert raw["ok"] is True and raw["status"] == 200
        posts = [entry for entry in _ProbeHandler.requests if entry["method"] == "POST"]
        assert posts[0]["path"] == "/daily-batch"
        assert posts[0]["content_type"].startswith("multipart/form-data")
        assert posts[1]["path"].startswith("/daily-batch/raw")
        assert posts[1]["batch"] == "probe.zip"
        assert posts[0]["length"] > zip_path.stat().st_size - 1

        bad = probe.upload_probe(base, "wrong", zip_path, zip_name="probe.zip")
        assert bad["ok"] is False and bad["status"] == 401
        assert any("Token mismatch" in hint for hint in probe._diagnosis(bad))
    finally:
        server.shutdown()
        server.server_close()


def test_probe_main_dry_run(tmp_path):
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"dry-run-photo")
    rc = probe.main(
        [
            "--photo",
            str(photo),
            "--part",
            "NMB16350",
            "--title",
            "Test Plates",
            "--spec",
            "Brand=Nikko",
            "--dry-run",
            "--out-dir",
            str(tmp_path / "out"),
        ]
    )
    assert rc == 0
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text(encoding="utf-8"))
    row = manifest["images"][0]
    assert row["partNumber"] == "NMB16350"
    assert row["item"]["title"] == "Test Plates"
    assert row["item"]["specifications"]["Brand"] == ["Nikko"]
    assert row["sha1"] and row["sha256"]


def test_stage_service_daily_raw_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPELINE_DAILY_INCOMING", str(tmp_path / "incoming"))
    monkeypatch.setenv("PIPELINE_STAGE_LOG", str(tmp_path / "stage.log"))
    monkeypatch.setenv("PIPELINE_STAGE_TRACE", str(tmp_path / "trace.jsonl"))
    import importlib

    import stage_service

    importlib.reload(stage_service)
    stage_service.TOKEN = "sekret"
    stage_service.INCOMING_DIR = tmp_path / "incoming"
    from fastapi.testclient import TestClient

    client = TestClient(stage_service.app)
    payload = b"PK\x03\x04raw-probe"
    assert client.post("/daily-batch/raw?name=x.zip", content=payload).status_code == 401
    response = client.post(
        "/daily-batch/raw",
        content=payload,
        headers={"X-Stage-Token": "sekret", "X-Batch-Name": "probe-2026-12-16.zip"},
    )
    assert response.status_code == 200 and response.json()["ok"] is True
    saved = tmp_path / "incoming" / "probe-2026-12-16.zip"
    assert saved.read_bytes() == payload
