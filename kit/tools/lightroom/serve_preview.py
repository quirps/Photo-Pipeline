import argparse
import json
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PREVIEW_ROOT = ROOT / "out" / "preview" / ".bgremover"
PHOTO_PIPELINE = Path(r"C:\Users\SwedeMom\AppData\Local\PhotoPipeline")
if not PHOTO_PIPELINE.is_dir():
    PHOTO_PIPELINE = Path(r"C:\Users\SwedeMom\AppData\Local\PhotoPipeline\kit")
if str(PHOTO_PIPELINE) not in sys.path:
    sys.path.insert(0, str(PHOTO_PIPELINE))

import uvicorn  # noqa: E402
from bgremover import server as bgserver  # noqa: E402
from bgremover.batch import BatchOptions, public_item  # noqa: E402
from bgremover.jobs import Job  # noqa: E402


def load_preview_job(job_dir: Path) -> Job:
    manifest = json.loads((job_dir / "manifest.json").read_text(encoding="utf-8"))
    job_id = manifest["job_id"]
    options = BatchOptions(
        input_dir=Path(manifest["input"]),
        out_dir=Path(manifest["out"]),
        backend="lightroom-ai",
        fmt="jpg",
        order="name",
        job_id=job_id,
    )
    job = Job(options, job_dir)
    items = manifest.get("items") or []
    job.id = job_id
    job.state = "done"
    job.created = manifest.get("created")
    job.started = manifest.get("created")
    job.finished = manifest.get("finished")
    job.total = len(items)
    job.current = len(items)
    job.counts = {"ok": len(items), "warn": 0, "error": 0}
    job.elapsed = 0.0
    job.input = manifest["input"]
    job.out = manifest["out"]
    job.state_root = str(job_dir)
    for meta in items:
        meta.setdefault("artifacts", list(manifest.get("artifact_names") or []))
        item = public_item(meta, job.id)
        job.items[item["id"]] = item
        job.raw[item["id"]] = meta
    return job


def register_preview_jobs() -> list[str]:
    ids = []
    if not PREVIEW_ROOT.is_dir():
        return ids
    for job_dir in sorted(PREVIEW_ROOT.iterdir()):
        manifest_path = job_dir / "manifest.json"
        if job_dir.is_dir() and manifest_path.is_file():
            try:
                job = load_preview_job(job_dir)
                bgserver.MANAGER.jobs[job.id] = job
                ids.append(job.id)
            except Exception as exc:  # noqa: BLE001
                print(f"warning: could not load preview job {job_dir}: {exc}")
    return ids


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve Lightroom AI results in the existing bgremover previewer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--job", default=None)
    args = parser.parse_args()

    ids = register_preview_jobs()
    job_id = args.job or (ids[0] if ids else None)
    url_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{url_host}:{args.port}/"
    if job_id:
        url += f"?job={job_id}"
    print(f"[lightroom-preview] serving {url}")
    if ids:
        print("[lightroom-preview] jobs: " + ", ".join(ids))
    if args.open:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(bgserver.app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
