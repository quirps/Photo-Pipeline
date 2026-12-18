"""Contract tests for the home background-removal stage service (/stage).

Run with the server venv:

    .venv\\Scripts\\python.exe kit\\tools\\test_stage_service.py

Deliberately uses mode=light (pure numpy) so it never loads rembg/onnx and can
run on the work PC. The two-hop main-server side is covered by
test_pipeline_e2e.py; this checks the stage service's own request/response
contract (token, decode, mode reporting, base64 PNG handoff).
"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "server"))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

# Do not append to the repo's stage_service trace/log files during tests.
_stage_tmp = Path(tempfile.mkdtemp(prefix="pp-stage-trace-"))
os.environ["PIPELINE_STAGE_TRACE"] = str(_stage_tmp / "trace.jsonl")
os.environ["PIPELINE_STAGE_LOG"] = str(_stage_tmp / "stage.log")
os.environ["PIPELINE_DAILY_INCOMING"] = str(_stage_tmp / "daily-incoming")
os.environ["PIPELINE_BATCH_OUT"] = str(_stage_tmp / "batch-results")
os.environ["PIPELINE_BATCH_AUTO"] = "0"

import stage_service as svc  # noqa: E402

# No LLM / no rembg during this test.
svc.AI_ENABLED = False
svc.TOKEN = "sekret"
client = TestClient(svc.app)

PASS = 0
FAILS: list[str] = []


def check(cond: object, msg: str, detail: object = "") -> None:
    global PASS
    if cond:
        PASS += 1
    else:
        FAILS.append(msg)
        print("  FAIL:", msg, "" if detail == "" else f"({detail!r})")


def jpeg(seed: int = 0) -> bytes:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, (80, 120, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


print("## stage service contract")
check(client.get("/health").json().get("ok") is True, "health ok")
check(client.get("/health").json().get("ai", {}).get("enabled") is False, "AI disabled in test")

r = client.post("/stage", files={"file": ("x.jpg", jpeg(), "image/jpeg")}, data={"mode": "light"})
check(r.status_code == 401, "stage requires token when configured", r.status_code)

files = {"file": ("x.jpg", jpeg(1), "image/jpeg")}
r = client.post("/stage", files=files, data={"mode": "light"}, headers={"X-Stage-Token": "sekret"})
check(r.status_code == 200, "light stage succeeds with token", r.text[:200])

empty = client.post("/stage", files={"file": ("x.jpg", b"", "image/jpeg")}, data={"mode": "light"},
                    headers={"X-Stage-Token": "sekret"})
check(empty.status_code == 422, "empty image rejected", empty.status_code)

bad = client.post("/stage", files={"file": ("x.jpg", b"not-an-image", "image/jpeg")}, data={"mode": "light"},
                  headers={"X-Stage-Token": "sekret"})
check(bad.status_code == 422, "undecodable image rejected", bad.status_code)

r = client.post("/stage", files={"file": ("x.jpg", jpeg(2), "image/jpeg")}, data={"mode": "light"},
                headers={"X-Stage-Token": "sekret", "X-Pipeline-Request": "stage-req-1"})
body = r.json()
check(r.status_code == 200, "second stage ok", r.text[:200])
check(body.get("reqId") == "stage-req-1", "stage echoes the correlation id", body.get("reqId"))
check("image" in body and body["image"], "returns a base64 image")
try:
    raw = base64.b64decode(body["image"])
    decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    check(decoded is not None and decoded.ndim == 3, "image decodes as an image")
except Exception as exc:  # noqa: BLE001
    check(False, "image base64 decodes", exc)
check(body.get("mode") == "light", "reports the mode that actually ran", body.get("mode"))
check("mask_source" in body and "rule" in body and "metrics" in body,
      "returns mask_source/rule/metrics", list(body))
# The phone removes "image" before storing stageinfo; the remaining keys must be
# JSON-safe (they are posted back as the `stageinfo` form field).
try:
    import json as _json
    info = {k: v for k, v in body.items() if k != "image"}
    _json.dumps(info)
    check(True, "stageinfo (minus image) is JSON-serializable")
except Exception as exc:  # noqa: BLE001
    check(False, "stageinfo is JSON-serializable", exc)

logs = client.get("/api/logs").json()
check(any(ev.get("stage") == "stage" and ev.get("event") == "request" for ev in logs["events"]),
      "stage service stores structured request logs", logs.get("count"))
check(any(ev.get("event") == "done" for ev in logs["events"]), "stage service logs completion")

# --- relay parity: heal + transparent + operator message/hints -----------------
print("## relay parity (heal/transparent)")
import json  # noqa: E402

import stage  # noqa: E402

calls: dict[str, object] = {}


def fake_heal(image: np.ndarray, glass: bool = False, hints: dict | None = None) -> dict:
    calls["glass"] = glass
    calls["hints"] = hints
    return {
        "cleaned": image.copy(),
        "mask_source": "fake-heal",
        "lasso_info": {"mode": "heal"},
        "metrics": {"heal_debris_pixels": 0},
        "params": {"mode": "heal"},
        "rule": {"ok": True, "verdict": "pass", "checks": []},
    }


_original_heal = stage.heal_stage
stage.heal_stage = fake_heal  # type: ignore[assignment]
try:
    check("heal" in client.get("/health").json().get("modes", []),
          "health advertises heal mode")

    r = client.post(
        "/stage",
        files={"file": ("x.jpg", jpeg(3), "image/jpeg")},
        data={
            "mode": "heal",
            "transparent": "1",
            "message": "remove the wire top-left",
            "hints": json.dumps({"points": [[0.5, 0.5]], "transparent": True}),
        },
        headers={"X-Stage-Token": "sekret"},
    )
    body = r.json()
    check(r.status_code == 200, "heal stage succeeds", r.text[:200])
    check(body.get("mode") == "heal", "reports heal", body.get("mode"))
    check(body.get("transparent") is True, "echoes transparent", body.get("transparent"))
    check(body.get("message") == "remove the wire top-left",
          "echoes the operator message", body.get("message"))
    check(body.get("hints", {}).get("points") == [[0.5, 0.5]],
          "echoes brush hints", body.get("hints"))
    check(calls.get("glass") is True, "transparent heal uses the wide glass band",
          calls.get("glass"))
    check((calls.get("hints") or {}).get("points") == [[0.5, 0.5]],
          "brush hints reach heal", calls.get("hints"))

    calls.clear()
    r = client.post(
        "/stage",
        files={"file": ("x.jpg", jpeg(4), "image/jpeg")},
        data={"mode": "wash", "transparent": "1"},
        headers={"X-Stage-Token": "sekret"},
    )
    check(r.status_code == 200, "transparent wash succeeds", r.text[:200])
    check(r.json().get("mode") == "heal",
          "transparent wash reroutes to heal (never a cut-out)", r.json().get("mode"))
    check(calls.get("glass") is True, "transparent reroute uses the wide band")
finally:
    stage.heal_stage = _original_heal  # type: ignore[assignment]

print("## daily batch relay")
payload = b"PK\x03\x04fake-zip-content"
r = client.post(
    "/daily-batch",
    files={"file": ("daily-2026-12-14.zip", payload, "application/zip")},
    data={"name": "../../evil/../daily-2026-12-14.zip"},
)
check(r.status_code == 401, "daily-batch requires token when configured", r.status_code)
r = client.post(
    "/daily-batch",
    files={"file": ("daily-2026-12-14.zip", payload, "application/zip")},
    data={"name": "../../evil/../daily-2026-12-14.zip"},
    headers={"X-Stage-Token": "sekret"},
)
check(r.status_code == 200 and r.json().get("ok") is True, "daily-batch saves with token", r.status_code)
saved = svc.INCOMING_DIR / "daily-2026-12-14.zip"
check(saved.is_file() and saved.read_bytes() == payload, "daily zip stored in incoming folder", str(saved))
listing = client.get("/daily-batches").json()
check(any(item.get("name") == "daily-2026-12-14.zip" for item in listing.get("items", [])),
      "daily-batches lists the saved zip", listing)

raw_name = "probe-2026-12-14.zip"
r = client.post(
    f"/daily-batch/raw?name={raw_name}",
    content=payload,
    headers={"Content-Type": "application/zip"},
)
check(r.status_code == 401, "daily-batch/raw requires token", r.status_code)
r = client.post(
    "/daily-batch/raw",
    content=payload,
    headers={"Content-Type": "application/zip", "X-Stage-Token": "sekret", "X-Batch-Name": raw_name},
)
check(r.status_code == 200 and r.json().get("ok") is True, "daily-batch/raw saves with token", r.status_code)
raw_saved = svc.INCOMING_DIR / raw_name
check(raw_saved.is_file() and raw_saved.read_bytes() == payload, "raw zip stored in incoming folder", str(raw_saved))

print("\n" + "=" * 50)
print(f"PASS={PASS} FAIL={len(FAILS)}")
if FAILS:
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("STAGE_SERVICE_OK")
