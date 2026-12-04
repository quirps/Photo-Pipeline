import os
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("PIPELINE_DATA_ROOT", tempfile.mkdtemp(prefix="pp-test-data-"))
os.environ.setdefault("PIPELINE_STORAGE", tempfile.mkdtemp(prefix="pp-test-storage-"))
os.environ.setdefault("PIPELINE_CLEANUP_ROOT", tempfile.mkdtemp(prefix="pp-test-cleanup-"))
os.environ.setdefault("PIPELINE_PART_META", "0")

from app import app

client = TestClient(app)

health = client.get("/health")
assert health.status_code == 200, health.text

review = client.get("/review")
assert review.status_code == 200, review.text
assert "Cleanup details" in review.text

config = client.get("/api/cleanup/config")
assert config.status_code == 200, config.text
body = config.json()
assert "ready" in body
assert isinstance(body.get("profiles"), list)
assert any(profile.get("name") == "gemini" for profile in body["profiles"])
assert any(profile.get("name") == "deepseek" for profile in body["profiles"])

results = client.get("/api/cleanup/results")
assert results.status_code == 200, results.text
assert isinstance(results.json().get("items"), list)

missing = client.get("/api/cleanup/does-not-exist")
assert missing.status_code == 404, missing.text

blocked = client.post("/api/cleanup/does-not-exist/judge")
assert blocked.status_code == 403, blocked.text

active = client.post("/api/items/active", json={"barcode": "TEST-ITEM"})
assert active.status_code == 200, active.text
assert active.json()["active"] == "TEST-ITEM"

items = client.get("/api/items")
assert items.status_code == 200, items.text
assert items.json()["active"] == "TEST-ITEM"
assert any(item["barcode"] == "TEST-ITEM" for item in items.json()["items"])

unknown_manifest = client.get("/api/items/NOPE/manifest")
assert unknown_manifest.status_code == 404, unknown_manifest.text

sim_options = client.get("/api/simulate")
assert sim_options.status_code == 200, sim_options.text
sources = sim_options.json()["sources"]
assert sources, sim_options.text
sim = client.post("/api/simulate", json={"barcode": "TEST-SIM", "source": sources[0]["id"]})
assert sim.status_code == 200, sim.text
sim_body = sim.json()
assert sim_body["barcode"] == "TEST-SIM", sim_body
assert sim_body.get("frameId"), sim_body
assert sim_body.get("stageId"), sim_body
assert sim_body.get("stageStatus") == "queued", sim_body

sim_item = client.get("/api/items/TEST-SIM")
assert sim_item.status_code == 200, sim_item.text
assert any(
    frame["frameId"] == sim_body["frameId"]
    for frame in sim_item.json()["frames"]
), sim_item.text

sim_manifest = client.get("/api/items/TEST-SIM/manifest")
assert sim_manifest.status_code == 200, sim_manifest.text
assert sim_manifest.json()["count"] == 0, sim_manifest.text

completed = client.post("/api/items/TEST-SIM/completed", json={"completed": True})
assert completed.status_code == 200, completed.text
assert completed.json()["item"]["completed"] is True, completed.text
assert completed.json()["active"] == "", completed.text

missing_complete = client.post("/api/items/NOPE/completed", json={"completed": True})
assert missing_complete.status_code == 404, missing_complete.text

move = client.post(
    f"/api/items/TEST-SIM/frames/{sim_body['frameId']}/move",
    json={"to": "TEST-SIM-B"},
)
assert move.status_code == 200, move.text
moved = move.json()
assert moved["to"] == "TEST-SIM-B", moved
assert moved["status"] == "queued", moved

source_item = client.get("/api/items/TEST-SIM").json()
assert source_item["frames"] == [], source_item
target_item = client.get("/api/items/TEST-SIM-B").json()
assert len(target_item["frames"]) == 1, target_item
assert target_item["frames"][0]["frameId"] == moved["frameId"], target_item
assert target_item["completed"] is False, target_item

same_move = client.post(
    f"/api/items/TEST-SIM-B/frames/{moved['frameId']}/move",
    json={"to": "TEST-SIM-B"},
)
assert same_move.status_code == 400, same_move.text

missing_move = client.post(
    "/api/items/TEST-SIM-B/frames/9999/move",
    json={"to": "TEST-SIM-C"},
)
assert missing_move.status_code == 404, missing_move.text

cleared = client.post("/api/items/active/clear")
assert cleared.status_code == 200, cleared.text
fixture = (ROOT / "fixtures" / "simulate" / "plug-sharp.jpg").read_bytes()
upload = client.post(
    "/upload",
    files={"file": ("attach.jpg", fixture, "image/jpeg")},
)
assert upload.status_code == 200, upload.text
uploaded = upload.json()
assert not uploaded.get("barcode"), uploaded
attach = client.post("/api/items/TEST-SIM-B/frames", json={"name": uploaded["name"]})
assert attach.status_code == 200, attach.text
assert attach.json()["barcode"] == "TEST-SIM-B", attach.text
target_item = client.get("/api/items/TEST-SIM-B").json()
assert len(target_item["frames"]) == 2, target_item
assert target_item["completed"] is False, target_item

cleared = client.post("/api/items/active/clear")
assert cleared.status_code == 200, cleared.text
assert cleared.json()["active"] == ""

print("API_OK")
