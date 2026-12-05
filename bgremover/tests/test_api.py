"""API checks with a real batch. Run: python bgremover/tests/test_api.py"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402
from bgremover.server import app  # noqa: E402
from make_fixture import write_fixtures  # noqa: E402

client = TestClient(app)


def wait_for(job_id: str, timeout: float = 120.0) -> dict:
    started = time.time()
    while time.time() - started < timeout:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        job = response.json()
        if job["state"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} did not finish in {timeout}s")


def main() -> None:
    health = client.get("/health")
    assert health.status_code == 200, health.text
    assert health.json()["ok"] is True

    index = client.get("/")
    assert index.status_code == 200, index.text
    assert "Batch Background Remover" in index.text

    info = client.get("/api/info")
    assert info.status_code == 200, info.text
    assert "rembg" in info.json()

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fixtures = write_fixtures(root / "src", 3)
        out = root / "out"

        created = client.post(
            "/api/jobs",
            json={
                "input": fixtures["in"],
                "out": str(out),
                "masks": fixtures["masks"],
                "backend": "grabcut",
                "format": "png",
                "order": "natural",
                "layout": "flat",
            },
        )
        assert created.status_code == 201, created.text
        job = created.json()
        job_id = job["id"]
        assert job["state"] in ("queued", "running"), job
        assert job["total"] == 0, job

        done = wait_for(job_id)
        assert done["state"] == "done", done
        assert done["counts"]["error"] == 0, done
        assert done["counts"]["ok"] + done["counts"]["warn"] == 3, done

        listing = client.get(f"/api/jobs/{job_id}/items")
        assert listing.status_code == 200, listing.text
        items = listing.json()["items"]
        assert [item["order"] for item in items] == [1, 2, 3], items
        first = items[0]
        assert first["metrics"]["lasso_diff_level"] in ("none", "low"), first["metrics"]
        assert first["artifacts"]["stage-preview.jpg"].endswith("stage-preview.jpg")

        detail = client.get(f"/api/jobs/{job_id}/items/{first['id']}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["edits"] == {"strokes": [], "regions": []}

        for name in ("stage-preview.jpg", "original-preview.jpg", "diff-preview.jpg", "outline.png"):
            art = client.get(f"/api/jobs/{job_id}/items/{first['id']}/artifact/{name}")
            assert art.status_code == 200, (name, art.text)
            assert art.content, name

        edited = client.post(
            f"/api/jobs/{job_id}/items/{first['id']}/edit",
            json={"strokes": [{"mode": "remove", "radius": 0.03, "points": [[0.2, 0.2]]}], "regions": []},
        )
        assert edited.status_code == 200, edited.text
        edited_item = edited.json()
        assert len(edited_item["edits"]["strokes"]) == 1, edited_item
        assert edited_item["metrics"]["lasso_diff_score"] is not None

        reset = client.post(f"/api/jobs/{job_id}/items/{first['id']}/reset")
        assert reset.status_code == 200, reset.text
        assert reset.json()["edits"] == {"strokes": [], "regions": []}, reset.text

        accepted = client.post(
            f"/api/jobs/{job_id}/items/{first['id']}/accept", json={"accepted": True}
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["accepted"] is True

        manifest = client.get(f"/api/jobs/{job_id}/manifest")
        assert manifest.status_code == 200, manifest.text
        assert "order" in manifest.text

        manifest_json = client.get(f"/api/jobs/{job_id}/manifest?format=json")
        assert manifest_json.status_code == 200, manifest_json.text
        assert manifest_json.json()["total"] == 3

        jobs = client.get("/api/jobs")
        assert jobs.status_code == 200, jobs.text
        assert any(entry["id"] == job_id for entry in jobs.json()["jobs"])

        missing_job = client.get("/api/jobs/nope")
        assert missing_job.status_code == 404, missing_job.text
        missing_item = client.get(f"/api/jobs/{job_id}/items/nope")
        assert missing_item.status_code == 404, missing_item.text
        missing_artifact = client.get(f"/api/jobs/{job_id}/items/{first['id']}/artifact/nope.png")
        assert missing_artifact.status_code == 404, missing_artifact.text

        bad_input = client.post("/api/jobs", json={"input": str(root / "missing")})
        assert bad_input.status_code == 400, bad_input.text

        same_out = client.post(
            "/api/jobs", json={"input": fixtures["in"], "out": fixtures["in"]}
        )
        assert same_out.status_code == 400, same_out.text

    print("API_OK")


if __name__ == "__main__":
    main()
