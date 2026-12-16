"""Build a much larger evaluation set for overnight failure-mode discovery.

Combines:
- every row of the labelled gold-set manifest (keeps labels / expected modes)
- original JPEGs from all-photos.zip (__orig.jpg, IMG_*.JPG, orphan__*.jpg)
- raw JPEG/PNG drops from selected local raw folders not already in the gold set

Deduplicates by SHA1, links gold images, extracts zip originals, and writes a
manifest compatible with birthmark_eval.py. Unlabelled images use wash_heal;
close-up guard still runs automatically in the evaluator.

Usage:
  .venv\\Scripts\\python.exe kit\\tools\\e2e\\build_expanded_eval_set.py
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import zipfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
GOLD = ROOT / "gold-set"
ZIP_PATH = ROOT / "all-photos.zip"
DEFAULT_OUT = ROOT / ".ai" / "harness" / "birthmark" / "sets" / "expanded-2026-12-15"

RAW_FOLDERS = [
    ("photos_12_1_test_incoming", ROOT / "photos" / "12-1-Test" / "incoming"),
    ("photos_12_1_test_larger_batxh", ROOT / "photos" / "12-1-Test" / "larger-batxh"),
    ("photos_12_1_test_mini_batch", ROOT / "photos" / "12-1-Test" / "mini-batch"),
    ("daily_2026_12_14_extra", ROOT / "daily" / "2026-12-14"),
]

EXPECTED_COLUMNS = [
    "id", "bucket", "category", "source_path", "gold_path", "sha1", "glass",
    "hanger_present", "expected_mode", "expected_behavior", "review_state",
    "known_issues", "notes",
]


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def safe_tag(value: str) -> str:
    value = re.sub(r"\.(jpg|jpeg|png|webp)$", "", value, flags=re.I)
    value = value.replace("__orig", "").replace("-orig", "")
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "img"


def link_or_copy(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        return "existing"
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default=str(GOLD))
    ap.add_argument("--zip", default=str(ZIP_PATH))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--max-new", type=int, default=0)
    args = ap.parse_args()

    gold_dir = Path(args.gold)
    out_dir = Path(args.out)
    images_dir = out_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, str]] = []
    seen_hashes: dict[str, str] = {}
    seen_ids: set[str] = set()
    source_counts: Counter[str] = Counter()
    skipped_dups = 0

    gold_manifest = gold_dir / "manifest.csv"
    gold_rows = list(csv.DictReader(gold_manifest.open(encoding="utf-8", errors="replace")))
    for row in gold_rows:
        item_id = (row.get("id") or "").strip()
        if not item_id:
            continue
        gold_path = gold_dir / (row.get("gold_path") or "")
        if not gold_path.is_file():
            continue
        sha = (row.get("sha1") or "").strip().lower() or sha1_file(gold_path)
        if sha in seen_hashes:
            skipped_dups += 1
            continue
        bucket = row.get("bucket") or "gold"
        dst_rel = f"images/{bucket}/{item_id}{gold_path.suffix.lower()}"
        link_or_copy(gold_path, out_dir / dst_rel)
        seen_hashes[sha] = item_id
        seen_ids.add(item_id)
        rows.append({
            "id": item_id,
            "bucket": bucket,
            "category": row.get("category") or "",
            "source_path": row.get("source_path") or "",
            "gold_path": dst_rel,
            "sha1": sha,
            "glass": row.get("glass") or "no",
            "hanger_present": row.get("hanger_present") or "no",
            "expected_mode": row.get("expected_mode") or "wash_heal",
            "expected_behavior": row.get("expected_behavior") or "",
            "review_state": row.get("review_state") or "curated",
            "known_issues": row.get("known_issues") or "",
            "notes": row.get("notes") or "",
        })
        source_counts["gold_manifest"] += 1

    def add_image_bytes(
        *,
        item_id: str,
        bucket: str,
        source_path: str,
        suffix: str,
        data: bytes,
        source_key: str,
    ) -> None:
        nonlocal skipped_dups
        sha = sha1_bytes(data)
        if sha in seen_hashes:
            skipped_dups += 1
            return
        dst_rel = f"images/{bucket}/{item_id}{suffix.lower()}"
        dst = out_dir / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            dst.write_bytes(data)
        seen_hashes[sha] = item_id
        seen_ids.add(item_id)
        rows.append({
            "id": item_id,
            "bucket": bucket,
            "category": "unreviewed_batch",
            "source_path": source_path,
            "gold_path": dst_rel,
            "sha1": sha,
            "glass": "no",
            "hanger_present": "no",
            "expected_mode": "wash_heal",
            "expected_behavior": "Blended paper background + heal/clone; no birth marks; product untouched.",
            "review_state": "unreviewed",
            "known_issues": "",
            "notes": f"expanded_set:{source_key}",
        })
        source_counts[source_key] += 1

    added_new = 0
    zip_path = Path(args.zip)
    if zip_path.is_file():
        with zipfile.ZipFile(zip_path) as zf:
            names = sorted(n for n in zf.namelist() if not n.endswith("/"))
            for name in names:
                low = name.lower()
                if not low.endswith((".jpg", ".jpeg")):
                    continue
                base = Path(name).name
                # clean PNGs are excluded; originals only.
                if "__clean" in low:
                    continue
                stem = safe_tag(base)
                bucket = "corpus_zip"
                item_id = f"corpus_{stem}"
                # keep room for duplicate stems inside the zip
                n = 2
                while item_id in seen_ids:
                    item_id = f"corpus_{stem}_{n}"
                    n += 1
                data = zf.read(name)
                before = len(rows)
                add_image_bytes(
                    item_id=item_id,
                    bucket=bucket,
                    source_path=f"all-photos.zip/{name}",
                    suffix=Path(base).suffix or ".jpg",
                    data=data,
                    source_key="all_photos_zip",
                )
                if len(rows) > before:
                    added_new += 1
                if args.max_new and added_new >= args.max_new:
                    break

    for bucket, folder in RAW_FOLDERS:
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            if "clean" in path.stem.lower():
                continue
            # training/all-photos has many expanded PNGs; skip png there
            if bucket == "training_all_photos" and path.suffix.lower() == ".png":
                continue
            # daily extra: only images that look like raw batch frames
            stem = safe_tag(path.name)
            item_id = f"{bucket}_{stem}"
            n = 2
            while item_id in seen_ids:
                item_id = f"{bucket}_{stem}_{n}"
                n += 1
            data = path.read_bytes()
            before = len(rows)
            add_image_bytes(
                item_id=item_id,
                bucket=bucket,
                source_path=str(path.relative_to(ROOT)).replace("\\", "/"),
                suffix=path.suffix.lower(),
                data=data,
                source_key=bucket,
            )
            if len(rows) > before:
                added_new += 1
            if args.max_new and added_new >= args.max_new:
                break
        if args.max_new and added_new >= args.max_new:
            break

    out_manifest = out_dir / "manifest.csv"
    with out_manifest.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=EXPECTED_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    summary = {
        "out": str(out_dir),
        "rows": len(rows),
        "non_keep": sum(1 for r in rows if r.get("expected_mode") != "keep"),
        "added_new": added_new,
        "skipped_duplicates": skipped_dups,
        "sources": dict(source_counts),
        "modes": dict(Counter(r["expected_mode"] for r in rows)),
        "buckets": dict(Counter(r["bucket"] for r in rows)),
    }
    (out_dir / "build-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
