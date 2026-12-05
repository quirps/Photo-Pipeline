"""HTTP smoke against a running server. Uses only the standard library."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from make_fixture import write_fixtures  # noqa: E402


def call(base: str, path: str, method: str = "GET", payload=None) -> tuple[int, bytes]:
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8799")
    args = parser.parse_args()
    base = args.base.rstrip("/")

    status, body = call(base, "/health")
    assert status == 200, (status, body)
    print("[live] health ok")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixtures = write_fixtures(root / "src", 3)
        out = root / "out"
        status, body = call(
            base,
            "/api/jobs",
            "POST",
            {
                "input": fixtures["in"],
                "out": str(out),
                "masks": fixtures["masks"],
                "backend": "grabcut",
                "format": "png",
                "order": "natural",
            },
        )
        assert status == 201, (status, body)
        job = json.loads(body)
        job_id = job["id"]
        print(f"[live] job {job_id} created")

        deadline = time.time() + 180
        while time.time() < deadline:
            status, body = call(base, f"/api/jobs/{job_id}")
            assert status == 200, (status, body)
            job = json.loads(body)
            if job["state"] in ("done", "error", "cancelled"):
                break
            time.sleep(0.5)
        assert job["state"] == "done", job
        assert job["counts"]["error"] == 0, job
        assert job["counts"]["ok"] + job["counts"]["warn"] == 3, job
        print(f"[live] finished {job['counts']} in {job.get('elapsed')}s")

        status, body = call(base, f"/api/jobs/{job_id}/items")
        assert status == 200, (status, body)
        items = json.loads(body)["items"]
        assert [item["order"] for item in items] == [1, 2, 3], items
        for item in items:
            source = Path(item["source"])
            deliverable = Path(item["output"])
            assert deliverable.is_file(), deliverable
            assert abs(source.stat().st_mtime - deliverable.stat().st_mtime) < 1e-6, (
                "timestamp not preserved",
                source,
                deliverable,
            )
        print("[live] order and timestamps preserved")

        first = items[0]
        status, data = call(
            base, f"/api/jobs/{job_id}/items/{first['id']}/artifact/stage-preview.jpg"
        )
        assert status == 200 and len(data) > 100, (status, len(data))

        status, body = call(
            base,
            f"/api/jobs/{job_id}/items/{first['id']}/edit",
            "POST",
            {"strokes": [{"mode": "remove", "radius": 0.03, "points": [[0.2, 0.2]]}], "regions": []},
        )
        assert status == 200, (status, body)
        assert len(json.loads(body)["edits"]["strokes"]) == 1, body

        status, body = call(base, f"/api/jobs/{job_id}/items/{first['id']}/reset", "POST")
        assert status == 200, (status, body)
        assert json.loads(body)["edits"] == {"strokes": [], "regions": []}, body

        status, body = call(base, f"/api/jobs/{job_id}/manifest")
        assert status == 200 and b"order" in body, (status, body)

    print("LIVE_HTTP_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
