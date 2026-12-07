"""Serve the bgremover viewer over pre-built heal-stage results.

The batch server keeps jobs in memory only, so a harness heal run (bag, bottle,
...) cannot be opened in the shared UI by dropping files on disk. This helper
takes ``<name>__orig.png`` / ``<name>__heal.png`` pairs, writes the artifacts the
viewer expects, registers one finished job, and serves the normal app.

Usage::

    .venv\\Scripts\\python.exe bgremover\\tools\\preview_heal.py \
        --dir .ai\\harness\\heal\\final3 --port 8791
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bgremover import engine
from bgremover.batch import BatchOptions, public_item
from bgremover.jobs import Job


def _heat(original: np.ndarray, healed: np.ndarray) -> np.ndarray:
    diff = cv2.absdiff(original, healed)
    return np.clip(diff.astype(np.int16) * 5, 0, 255).astype(np.uint8)


def _item(state_dir: Path, src: Path, item_id: str, order: int, stem: str, job_id: str) -> dict:
    orig_path = src / f"{stem}__orig.png"
    heal_path = src / f"{stem}__heal.png"
    original = cv2.imread(str(orig_path), cv2.IMREAD_COLOR)
    healed = cv2.imread(str(heal_path), cv2.IMREAD_COLOR)
    if original is None or healed is None:
        raise SystemExit(f"missing or unreadable image pair for {stem}")
    if original.shape[:2] != healed.shape[:2]:
        healed = cv2.resize(healed, (original.shape[1], original.shape[0]))

    heat = _heat(original, healed)
    changed = float((cv2.cvtColor(heat, cv2.COLOR_BGR2GRAY) > 5).mean())

    state_dir.mkdir(parents=True, exist_ok=True)
    engine.write_png(state_dir / "stage.png", healed)
    engine.write_png(state_dir / "diff.png", heat)
    engine.write_preview(state_dir / "stage-preview.jpg", healed)
    engine.write_preview(state_dir / "original-preview.jpg", original)
    engine.write_preview(state_dir / "diff-preview.jpg", heat)

    artifacts = [
        "stage.png",
        "diff.png",
        "stage-preview.jpg",
        "original-preview.jpg",
        "diff-preview.jpg",
    ]
    meta = {
        "id": item_id,
        "order": order,
        "source": str(orig_path),
        "source_rel": orig_path.name,
        "output": str(state_dir / "stage.png"),
        "status": "ok",
        "error": None,
        "mask_source": "rembg",
        "lasso_info": {"mode": "heal"},
        "params": {"mode": "heal"},
        "metrics": {"changed_fraction": round(changed, 6)},
        "rule": {"verdict": "pass", "checks": []},
        "hard_gate": None,
        "assessment": {"level": "ok", "ok": True, "alerts": [], "needs_review": False},
        "artifacts": artifacts,
        "edits": {"strokes": [], "regions": []},
        "accepted": False,
    }
    return public_item(meta, job_id)


def main() -> int:
    import uvicorn

    from bgremover import server as srv

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", required=True, help="folder with <name>__orig.png / __heal.png")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--name", default="heal")
    parser.add_argument("--out", default=None, help="job folder (default: <dir>/webjob)")
    args = parser.parse_args()

    src = Path(args.dir).resolve()
    stems = sorted(
        p.name[: -len("__orig.png")]
        for p in src.glob("*__orig.png")
        if (src / p.name.replace("__orig", "__heal")).is_file()
    )
    if not stems:
        raise SystemExit(f"no <name>__orig.png / __heal.png pairs in {src}")

    out = Path(args.out).resolve() if args.out else src / "webjob"
    job_id = f"{args.name}-{time.strftime('%Y%m%dT%H%M%S')}"
    options = BatchOptions(input_dir=src, out_dir=out, job_id=job_id)
    state_root = out / ".bgremover" / job_id
    job = Job(options, state_root)

    for order, stem in enumerate(stems, 1):
        item_id = f"{order:05d}-{stem}"
        item = _item(state_root / item_id, src, item_id, order, stem, job_id)
        job.items[item["id"]] = item

    job.state = "done"
    job.total = len(stems)
    job.counts = {"ok": len(stems), "warn": 0, "error": 0}
    job.finished = job.created
    srv.MANAGER.jobs[job_id] = job

    print(f"[preview_heal] job={job_id} items={len(stems)} url=http://{args.host}:{args.port}/?job={job_id}", flush=True)
    uvicorn.run(srv.app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
