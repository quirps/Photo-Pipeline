"""POST /api/batch/results: staged batch results attach back to item frames."""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import cv2
import numpy as np


def _jpg_bytes(seed: int) -> bytes:
    rng = np.random.default_rng(seed)
    img = rng.integers(0, 255, (64, 96, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def _png_bytes() -> bytes:
    img = np.full((64, 96, 3), 240, dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _results_zip(part: str, frame_id: str, raw_name: str, staged_name: str) -> bytes:
    manifest = {
        "images": [
            {
                "name": staged_name,
                "partNumber": part,
                "slot": frame_id,
                "originalName": raw_name,
                "source": "frame_raw",
            }
        ],
        "items": [],
    }
    record = {
        "name": staged_name,
        "part": part,
        "ok": True,
        "mode": "wash_heal",
        "rule_verdict": "pass",
        "hard_gate_fail": False,
        "metrics": {"changed_fraction": 0.1},
        "ms": 123.4,
        "meta": True,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("results.jsonl", json.dumps(record) + "\n")
        zf.writestr("staged/" + Path(staged_name).stem + ".png", _png_bytes())
        zf.writestr(
            "summary.json", json.dumps({"state": "done", "total": 1, "ok": 1, "errors": 0})
        )
    return buf.getvalue()


def test_batch_results_ingest_attaches_to_frame(
    appmod, client, make_barcode, monkeypatch
):
    part = make_barcode("BR")
    raw = appmod.STORAGE / f"20261218T000000{part[-4:]}.jpg"
    raw.write_bytes(_jpg_bytes(1))
    frame = appmod.STORE.add_frame(
        part, {"name": raw.name, "path": str(raw), "verdict": "pending"}
    )
    fid = frame["frameId"]
    staged_name = f"2026-12-18_0001_{part}.jpg"
    blob = _results_zip(part, fid, raw.name, staged_name)
    monkeypatch.setattr(appmod, "TOKEN", "secret")
    denied = client.post("/api/batch/results?name=batch-staging-2026-12-18.zip", content=blob)
    assert denied.status_code == 401
    r = client.post(
        "/api/batch/results?name=batch-staging-2026-12-18.zip",
        content=blob,
        headers={"Content-Type": "application/zip", "X-Stage-Token": "secret"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["applied"] == 1 and body["skipped"] == 0 and body["errors"] == 0
    item = appmod.STORE.get(part)
    out = next(fr for fr in item["frames"] if fr["frameId"] == fid)
    assert out["stage"]["status"] == "done"
    stage_id = out["stage"]["id"]
    assert (appmod.CLEANUP_ROOT / stage_id / "cleaned.png").is_file()
    listing = client.get("/api/batch/results").json()
    assert any(
        it["name"] == "batch-staging-2026-12-18.zip" and it["applied"] == 1
        for it in listing["items"]
    )
    got = client.get("/api/batch/results/batch-staging-2026-12-18")
    assert got.status_code == 200 and got.content == blob


def test_batch_results_ingest_card_and_failed_returns_heal(
    appmod, client, make_barcode, monkeypatch
):
    import datetime as _dt

    part = make_barcode("BC")
    day = _dt.datetime.now().astimezone().date().isoformat()
    raw = appmod.STORAGE / f"20261218T010101{part[-4:]}.jpg"
    raw.write_bytes(_jpg_bytes(2))
    h = "a" * 64
    appmod.PART_IMAGES.record(day, part, h, raw, source="session")
    card_name = f"{day}_0001_{part}.jpg"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(
                {
                    "batchDate": day,
                    "images": [
                        {
                            "name": card_name,
                            "partNumber": part,
                            "slot": 1,
                            "source": "card",
                            "originalName": h + ".jpg",
                            "hash": h,
                        }
                    ],
                    "items": [],
                }
            ),
        )
        zf.writestr(
            "results.jsonl",
            json.dumps(
                {
                    "name": card_name,
                    "ok": True,
                    "mode": "wash_heal",
                    "rule_verdict": "pass",
                    "metrics": {},
                }
            )
            + "\n",
        )
        zf.writestr("staged/" + Path(card_name).stem + ".png", _png_bytes())
    monkeypatch.setattr(appmod, "TOKEN", "secret")
    r = client.post(
        "/api/batch/results?name=batch-staging-test-cards.zip",
        content=buf.getvalue(),
        headers={"Content-Type": "application/zip", "X-Stage-Token": "secret"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == 1
    staged = appmod.PART_IMAGES.staged_file(day, part, h)
    assert staged is not None and staged.is_file()

    frame_part = make_barcode("BF")
    frame_raw = appmod.STORAGE / f"20261218T020202{frame_part[-4:]}.jpg"
    frame_raw.write_bytes(_jpg_bytes(3))
    frame = appmod.STORE.add_frame(
        frame_part, {"name": frame_raw.name, "path": str(frame_raw), "verdict": "pending"}
    )
    fid = frame["frameId"]
    failed = client.get("/api/batch/returns/failed").json()
    hit = [f for f in failed["failed"] if f["partNumber"] == frame_part]
    assert hit and hit[0]["reason"].startswith("stage_")

    z = client.get("/api/batch/returns/failed.zip")
    assert z.status_code == 200
    with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
        manifest = json.loads(
            zf.read([n for n in zf.namelist() if n.endswith("manifest.json")][0])
        )
        rows = [i for i in manifest["images"] if i["partNumber"] == frame_part]
        assert rows and rows[0]["slot"] == fid

    row = rows[0]
    fix = _results_zip(frame_part, fid, frame_raw.name, row["name"])
    r2 = client.post(
        "/api/batch/results?name=batch-retry-test.zip",
        content=fix,
        headers={"Content-Type": "application/zip", "X-Stage-Token": "secret"},
    )
    assert r2.status_code == 200 and r2.json()["applied"] == 1, r2.text
    failed2 = client.get("/api/batch/returns/failed").json()
    assert not [f for f in failed2["failed"] if f["partNumber"] == frame_part]
