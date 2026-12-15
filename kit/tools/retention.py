"""End-of-day retention for capture frames.

A frame is training-worthy when it was edited several times (editCount >=
--min-edits), had a retake (retakeMessage/retakeHints), or was rejected. Those
are archived first (raw + latest cleaned + result.json + manifest) into
data/learning/training/<barcode>/<frameId>/ so they survive cleanup and can
seed the lighting/background learning loop.

Default is a read-only report. Deletion requires --prune --before <YYYY-MM-DD>
--yes; training-worthy frames are never deleted unless --include-training is
also passed.

Usage:
  python kit/tools/retention.py
  python kit/tools/retention.py --archive-training
  python kit/tools/retention.py --prune --before 2026-12-11 --yes
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STORAGE = Path(os.environ.get("PIPELINE_STORAGE", REPO / "storage")).resolve()
DATA_ROOT = Path(os.environ.get("PIPELINE_DATA_ROOT", REPO / "data")).resolve()
CLEANUP = Path(os.environ.get("PIPELINE_CLEANUP_ROOT", REPO / "cleanup")).resolve()
ITEMS = DATA_ROOT / "items.json"
TRAINING = DATA_ROOT / "learning" / "training"


def load_items() -> dict:
    if not ITEMS.is_file():
        raise SystemExit(f"items.json not found: {ITEMS}")
    return json.loads(ITEMS.read_text(encoding="utf-8"))


def save_items(doc: dict) -> None:
    tmp = ITEMS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    tmp.replace(ITEMS)


def parse_created(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_training(frame: dict, min_edits: int) -> bool:
    edits = int(frame.get("editCount") or 0)
    return (
        edits >= min_edits
        or bool(frame.get("retakeMessage"))
        or bool(frame.get("retakeHints"))
        or (frame.get("decision") == "rejected")
    )


def stage_id(frame: dict) -> str:
    stage = frame.get("stage") or {}
    return str(stage.get("id") or "")


def archive_frame(barcode: str, item: dict, frame: dict) -> Path | None:
    src = Path(str(frame.get("path") or ""))
    if not src.is_file():
        return None
    frame_id = str(frame.get("frameId") or "unknown")
    dest = TRAINING / barcode / frame_id
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest / ("raw" + src.suffix.lower()))
    sid = stage_id(frame)
    if sid:
        stage_dir = CLEANUP / sid
        for name in ("cleaned.png", "cleaned-preview.jpg", "result.json"):
            candidate = stage_dir / name
            if candidate.is_file():
                shutil.copy2(candidate, dest / name)
    manifest = {
        "barcode": barcode,
        "title": item.get("title", ""),
        "frameId": frame_id,
        "created": frame.get("created"),
        "editCount": int(frame.get("editCount") or 0),
        "stageInput": frame.get("stageInput", ""),
        "retakeMessage": frame.get("retakeMessage", ""),
        "decision": frame.get("decision", ""),
        "stageId": sid,
        "archivedAt": datetime.now(timezone.utc).isoformat(),
    }
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return dest


def main() -> int:
    parser = argparse.ArgumentParser(description="Archive training frames and prune old captures.")
    parser.add_argument("--min-edits", type=int, default=2)
    parser.add_argument("--archive-training", action="store_true")
    parser.add_argument("--prune", action="store_true")
    parser.add_argument("--before", help="cutoff date YYYY-MM-DD (frames created before it are eligible)")
    parser.add_argument("--yes", action="store_true", help="confirm deletion")
    parser.add_argument("--include-training", action="store_true", help="also delete training-worthy frames")
    args = parser.parse_args()

    doc = load_items()
    items = doc.get("items") or {}
    cutoff = None
    if args.before:
        cutoff = datetime.fromisoformat(args.before).replace(tzinfo=timezone.utc)

    training_frames = []
    prune_frames = []
    for barcode, item in items.items():
        for frame in item.get("frames") or []:
            worthy = is_training(frame, args.min_edits)
            created = parse_created(frame.get("created", ""))
            if worthy:
                training_frames.append((barcode, item, frame))
            elif args.prune and cutoff and created and created < cutoff:
                prune_frames.append((barcode, frame))

    print(f"items={len(items)} training_worthy={len(training_frames)} prune_eligible={len(prune_frames)}")

    if args.archive_training:
        saved = 0
        for barcode, item, frame in training_frames:
            if archive_frame(barcode, item, frame):
                saved += 1
        print(f"archived={saved} -> {TRAINING}")

    if not args.prune:
        if training_frames:
            print("training candidates:")
            for barcode, _item, frame in training_frames[:50]:
                print(f"  {barcode}/{frame.get('frameId')} edits={frame.get('editCount')} decision={frame.get('decision','')}")
        return 0

    if not cutoff:
        raise SystemExit("--prune needs --before YYYY-MM-DD")
    if not args.yes:
        print("dry run: pass --yes to delete the frames above")
        return 0

    prunable_ids = set()
    deleted = 0
    for barcode, frame in prune_frames:
        if is_training(frame, args.min_edits) and not args.include_training:
            continue
        path = Path(str(frame.get("path") or ""))
        if path.is_file():
            path.unlink()
            deleted += 1
        prunable_ids.add((barcode, str(frame.get("frameId"))))

    if prunable_ids:
        for barcode, item in items.items():
            kept = [f for f in item.get("frames") or [] if (barcode, str(f.get("frameId"))) not in prunable_ids]
            item["frames"] = kept
        save_items(doc)

    referenced = {stage_id(f) for item in items.values() for f in item.get("frames") or []}
    removed_dirs = 0
    if CLEANUP.is_dir():
        for entry in CLEANUP.iterdir():
            if not entry.is_dir() or entry.name in referenced:
                continue
            mtime = datetime.fromtimestamp(entry.stat().st_mtime, tz=timezone.utc)
            if mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed_dirs += 1

    print(f"deleted_frames={deleted} removed_cleanup_dirs={removed_dirs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
