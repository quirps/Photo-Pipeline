#!/usr/bin/env python3
"""Normalize incoming photos into the 7-image test set.

Drop camera/phone uploads into ``photos/12-1-Test/incoming`` (chat attachments
cannot be read directly by the agent; save them there), then run:

    python tools/ingest_incoming.py

Each image is EXIF-oriented, resized so its longest side is ``--max-dim``
(default 1600, the tuning size), written as JPEG into
``photos/12-1-Test/test-1600`` and, if present, mirrored into the evolve
harness input. Processed originals move to ``incoming/processed``.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "photos" / "12-1-Test" / "incoming"
DEFAULT_DEST = ROOT / "photos" / "12-1-Test" / "test-1600"
HARNESS_INPUT = ROOT / ".ai" / "harness" / "bgremover-evolve2" / "input"
EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"}


def _digest(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    ap.add_argument("--max-dim", type=int, default=1600)
    args = ap.parse_args()

    source: Path = args.source
    dest: Path = args.dest
    source.mkdir(parents=True, exist_ok=True)
    dest.mkdir(parents=True, exist_ok=True)
    processed = source / "processed"

    existing = {_digest(p) for p in dest.iterdir() if p.is_file()}
    incoming = sorted(
        p for p in source.iterdir() if p.is_file() and p.suffix.lower() in EXTS
    )
    if not incoming:
        print(f"nothing to ingest in {source}")
        return 0

    count = 0
    for path in incoming:
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                longest = max(im.size)
                if longest > args.max_dim:
                    scale = args.max_dim / float(longest)
                    im = im.resize(
                        (max(1, round(im.width * scale)), max(1, round(im.height * scale))),
                        Image.LANCZOS,
                    )
                name = path.stem + ".JPG"
                target = dest / name
                suffix = 2
                while target.exists():
                    target = dest / f"{path.stem}-{suffix}.JPG"
                    suffix += 1
                im.save(target, "JPEG", quality=92)
        except Exception as exc:  # noqa: BLE001 - keep going, report the file
            print(f"skip {path.name}: {exc}")
            continue
        digest = _digest(target)
        if digest in existing:
            target.unlink()
            print(f"duplicate {path.name} (already in {dest.name})")
        else:
            existing.add(digest)
            count += 1
            if HARNESS_INPUT.is_dir():
                shutil.copy2(target, HARNESS_INPUT / target.name)
            print(f"ingested {path.name} -> {target.name} ({im.width}x{im.height})")
        processed.mkdir(exist_ok=True)
        shutil.move(str(path), str(processed / path.name))

    print(f"done: {count} new image(s) in {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
