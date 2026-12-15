"""Build the gold-set manifest and image links from local photo collections.

The gold set is the labelled regression/training set for staging quality:
- wider-guard morning test shots (with evaluator scores)
- hard-50 tough cases
- all 209 photos in photos/ (dated 2026-11-20 batches)
- root negatives (text photos + UI screenshots) and incoming debris shots
- reference index of all 448 pairs inside all-photos.zip

Images are hard-linked (fallback copy) into gold-set/images/ so the folder is
self-contained without duplicating disk space. New batches can be added with
--ingest <dir>; they enter as unreviewed_new_batch and get auto closeup flags.

Usage:
  .venv\\Scripts\\python.exe kit\\tools\\e2e\\build_gold_set.py
  .venv\\Scripts\\python.exe kit\\tools\\e2e\\build_gold_set.py --ingest "C:\\path\\to\\tonight"
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import shutil
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "gold-set"
IMAGES = OUT / "images"

HANGER_1634 = {"0028", "0029", "0038", "0039", "0054", "0055", "0059", "0060", "0069", "0070", "0071"}
APPAREL_MACRO_1634 = {"0030", "0031", "0032", "0042", "0047", "0048", "0058", "0063", "0074", "0075", "0085"}
APPAREL_EDGE_1634 = {"0040", "0041", "0056", "0057", "0061", "0062", "0072", "0073"}
STAMP_1634 = (
    {f"{i:04d}" for i in range(1, 7)}
    | {f"{i:04d}" for i in range(12, 17)}
    | {f"{i:04d}" for i in range(22, 28)}
    | {f"{i:04d}" for i in range(33, 38)}
)
WOOD_1634 = {f"{i:04d}" for i in range(7, 12)}
CUTOUT_1634 = {f"{i:04d}" for i in range(17, 22)}


def esc(value: object) -> str:
    return "" if value is None else str(value)


def slug(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in value).strip("_")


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


def sha1_file(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--ingest", action="append", default=[], help="extra directory of new photos")
    args = ap.parse_args()

    out = Path(args.out)
    images = out / "images"
    images.mkdir(parents=True, exist_ok=True)

    labels_path = out / "labels.csv"
    labels: dict[str, dict[str, str]] = {}
    if labels_path.is_file():
        with labels_path.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                item_id = (row.get("id") or "").strip()
                if item_id:
                    labels[item_id] = row

    import sys

    sys.path.insert(0, str(ROOT / "kit" / "server"))
    import stage  # noqa: E402

    rows: list[dict[str, str]] = []
    seen_hashes: dict[str, str] = {}
    skipped_duplicates: list[str] = []
    link_stats = Counter()

    def add(
        *,
        item_id: str,
        bucket: str,
        source_path: Path,
        category: str,
        expected_mode: str,
        expected_behavior: str,
        glass: bool = False,
        hanger: bool = False,
        review_state: str = "curated",
        notes: str = "",
        known_issues: str = "",
        auto_closeup: bool | None = None,
    ) -> None:
        if not source_path.is_file():
            return
        digest = sha1_file(source_path)
        if digest in seen_hashes:
            skipped_duplicates.append(f"{source_path} == {seen_hashes[digest]}")
            return
        seen_hashes[digest] = str(source_path)
        rel = f"images/{slug(bucket)}/{item_id}{source_path.suffix.lower()}"
        mode = link_or_copy(source_path, out / rel)
        link_stats[mode] += 1
        rows.append(
            {
                "id": item_id,
                "bucket": bucket,
                "category": category,
                "source_path": str(source_path.relative_to(ROOT)).replace("\\", "/")
                if source_path.is_relative_to(ROOT)
                else str(source_path),
                "gold_path": rel,
                "sha1": digest,
                "glass": "yes" if glass else "no",
                "hanger_present": "yes" if hanger else "no",
                "expected_mode": expected_mode,
                "expected_behavior": expected_behavior,
                "review_state": review_state,
                "known_issues": known_issues,
                "notes": notes,
            }
        )

    # 1) Wider-guard morning test set (24) with evaluator scores.
    wg_dir = ROOT / "reports" / "wider-guard" / "img"
    wg_results = ROOT / "reports" / "wider-guard" / "results.json"
    wg_kind = {}
    if wg_results.is_file():
        for row in json.loads(wg_results.read_text(encoding="utf-8")):
            wg_kind[str(row.get("tag") or "")] = str(row.get("kind") or "")
    eval_path = ROOT / ".ai" / "harness" / "birthmark" / "iter8_full" / "summary.json"
    eval_cases = {}
    if eval_path.is_file():
        for rec in json.loads(eval_path.read_text(encoding="utf-8")).get("cases", []):
            eval_cases[rec["tag"]] = rec
    for orig in sorted(wg_dir.glob("*__orig.jpg")):
        tag = orig.name[: -len("__orig.jpg")]
        rec = eval_cases.get(tag, {})
        kind = wg_kind.get(tag, "")
        is_glass = kind == "glass"
        is_closeup = bool(rec.get("closeup_guard"))
        if is_closeup:
            category = "closeup_product"
            expected_mode = "closeup_guard"
            behavior = "Keep real background; no wash. Product untouched."
        elif is_glass:
            category = "glassware"
            expected_mode = "heal"
            behavior = "Heal/clone on real paper; preserve glass show-through and stems; no grey/ghost patch."
        else:
            category = "paper_product"
            expected_mode = "wash_heal"
            behavior = "Blended paper background + heal/clone; no birth marks; product untouched."
        issues = []
        if rec.get("birthmark_score", 0) > 0:
            issues.append(f"birthmark_minor_{rec['birthmark_score']:.2f}")
        if is_glass:
            issues.append("transparent_showthrough")
        add(
            item_id=slug(f"wg_{tag}"),
            bucket="wider_guard_2026-12-14",
            source_path=orig,
            category=category,
            expected_mode=expected_mode,
            expected_behavior=behavior,
            glass=is_glass,
            notes=f"eval_birthmark={rec.get('birthmark_score', '')} product_delta={rec.get('product_delta_mean', '')}",
            known_issues=",".join(issues),
        )

    # 2) Hard-50 tough set.
    h50_dir = ROOT / "reports" / "hard-50"
    h50 = json.loads((h50_dir / "hard50.json").read_text(encoding="utf-8"))
    for c in h50.get("chosen") or []:
        tag = f"{c['barcode']}__{c['frame']}"
        orig = h50_dir / str(c.get("dir") or tag) / "orig.jpg"
        is_glass = str(c.get("pick") or "") == "glass"
        add(
            item_id=slug(f"h50_{tag}"),
            bucket="hard_50",
            source_path=orig,
            category="glassware" if is_glass else "paper_product",
            expected_mode="heal" if is_glass else "wash_heal",
            expected_behavior=(
                "Heal/clone on real paper; preserve glass show-through; no birth marks."
                if is_glass
                else "Blended paper background + heal/clone; no birth marks; product untouched."
            ),
            glass=is_glass,
            notes=f"barcode={c['barcode']} frame={c['frame']} history_mode={c.get('mode', '')} score={c.get('score', '')}",
        )

    # 3) photos/ (2026-11-20 batches) with manual apparel/hanger labels + auto closeup guard.
    photos_dir = ROOT / "photos"
    for image in sorted(photos_dir.glob("*.JPG")):
        name = image.stem  # e.g. 20261120_1634_IMG_0054
        parts = name.split("_")
        session = parts[1] if len(parts) > 1 else ""
        number = parts[-1].replace("IMG_", "")
        item_id = slug(f"p20_{session}_{number}")
        is_hanger = session == "1634" and number in HANGER_1634
        is_macro = session == "1634" and number in APPAREL_MACRO_1634
        is_edge = session == "1634" and number in APPAREL_EDGE_1634
        if is_hanger:
            category = "hanger_apparel"
            expected_mode = "wash_heal"
            behavior = "Preserve the whole hanger, or leave it unchanged. Never partial wire/hook removal. No grey outline on garment."
            issues = "hanger_partial_removal_risk,grey_outline_risk"
        elif is_macro:
            category = "apparel_macro_closeup"
            expected_mode = "closeup_guard"
            behavior = "Keep real background and fabric detail; no wash and no outline halo."
            issues = "closeup_guard"
        elif is_edge:
            category = "apparel_edge"
            expected_mode = "wash_heal"
            behavior = "No grey border/outline around garment edges; product untouched."
            issues = "grey_outline_risk"
        else:
            closeup = False
            try:
                import cv2

                img = cv2.imread(str(image), cv2.IMREAD_COLOR)
                if img is not None:
                    closeup = bool(stage.classify_closeup(img).get("closeup"))
            except Exception:  # noqa: BLE001
                closeup = False
            if closeup:
                category = "closeup_product"
                expected_mode = "closeup_guard"
                behavior = "Keep real background; no wash. Product untouched."
                issues = "closeup_guard"
            elif session == "1625":
                category = "electronics_power_supply"
                expected_mode = "wash_heal"
                behavior = "Blended paper background + heal/clone; no birth marks; product untouched."
                issues = ""
            elif session == "1629":
                category = "electronics_cables_hardware"
                expected_mode = "wash_heal"
                behavior = "Blended paper background + heal/clone; no birth marks; product untouched."
                issues = ""
            elif session == "1634":
                if number in STAMP_1634:
                    category = "stamps_prints"
                elif number in WOOD_1634:
                    category = "wood_cutout_parts"
                elif number in CUTOUT_1634:
                    category = "paper_cutouts"
                elif "0086" <= number <= "0090":
                    category = "mixed_product"
                else:
                    category = "paper_product"
                expected_mode = "wash_heal"
                behavior = "Blended paper background + heal/clone; no birth marks; product untouched."
                issues = ""
            else:
                category = "paper_product"
                expected_mode = "wash_heal"
                behavior = "Blended paper background + heal/clone; no birth marks; product untouched."
                issues = ""
        add(
            item_id=item_id,
            bucket="photos_20261120",
            source_path=image,
            category=category,
            expected_mode=expected_mode,
            expected_behavior=behavior,
            hanger=is_hanger,
            notes=f"session={session} frame={number}",
            known_issues=issues,
        )

    # 4) Root negatives and incoming debris shots.
    for name in ("20261123_122917.jpg", "20261123_122930.jpg"):
        add(
            item_id=slug(f"root_{name}"),
            bucket="root_photos",
            source_path=ROOT / name,
            category="negative_non_paper_text",
            expected_mode="keep",
            expected_behavior="Leave text/document photo unchanged. Do not wash or erase content.",
            notes="non-paper negative control",
            known_issues="negative_control",
        )
    for image in sorted(ROOT.glob("Screenshot_*.jpg")):
        add(
            item_id=slug(f"shot_{image.stem}"),
            bucket="root_screenshots",
            source_path=image,
            category="negative_ui_screenshot",
            expected_mode="keep",
            expected_behavior="Leave UI screenshot unchanged; negative control.",
            notes="not a product photo",
            known_issues="negative_control",
        )
    for image in sorted((ROOT / "incoming-debris").glob("*")):
        if image.suffix.lower() in (".jpg", ".jpeg", ".png"):
            add(
                item_id=slug(f"debris_{image.stem}"),
                bucket="incoming_debris",
                source_path=image,
                category="debris_clutter",
                expected_mode="wash_heal",
                expected_behavior="Clean debris/backdrop while keeping product intact; no ghost patch.",
                notes="edge debris/clutter sample",
            )

    # 5) New batches (tonight's 500+): ingested as unreviewed and auto closeup flagged.
    for extra in args.ingest:
        root = Path(extra)
        if not root.is_dir():
            continue
        for image in sorted(root.rglob("*")):
            if image.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
                continue
            if not image.is_file():
                continue
            try:
                import cv2

                img = cv2.imread(str(image), cv2.IMREAD_COLOR)
                closeup = bool(stage.classify_closeup(img).get("closeup")) if img is not None else False
            except Exception:  # noqa: BLE001
                closeup = False
            rel = image.relative_to(root)
            batch = rel.parts[0] if len(rel.parts) > 1 else root.name
            bucket_name = f"daily_{batch}" if len(rel.parts) > 1 else f"incoming_{root.name}"
            stem_tag = image.stem if image.stem.startswith(batch) else f"{batch}_{image.stem}"
            item_id = slug(f"new_{stem_tag}")
            category = "closeup_product" if closeup else "unreviewed_new_batch"
            expected_mode = "closeup_guard" if closeup else "wash_heal"
            expected_behavior = "Needs manual review. Preserve product, no grey outline, preserve whole hangers."
            review_state = "unreviewed"
            known_issues = "auto_generated"
            notes = f"auto_closeup={closeup} source_file={rel.as_posix()}"
            glass = False
            hanger = False
            override = labels.get(item_id)
            if override:
                category = override.get("category") or category
                expected_mode = override.get("expected_mode") or expected_mode
                expected_behavior = override.get("expected_behavior") or expected_behavior
                glass = (override.get("glass") or "").strip().lower() in ("yes", "true", "1")
                hanger = (override.get("hanger_present") or "").strip().lower() in ("yes", "true", "1")
                review_state = override.get("review_state") or "reviewed"
                known_issues = override.get("known_issues") or ""
                extra_notes = (override.get("notes") or "").strip()
                if extra_notes:
                    notes = f"{notes} {extra_notes}"
            add(
                item_id=item_id,
                bucket=bucket_name,
                source_path=image,
                category=category,
                expected_mode=expected_mode,
                expected_behavior=expected_behavior,
                glass=glass,
                hanger=hanger,
                review_state=review_state,
                notes=notes,
                known_issues=known_issues,
            )

    # 6) Reference index of all-photos.zip pairs.
    pairs: list[dict[str, str]] = []
    zip_path = ROOT / "all-photos.zip"
    if zip_path.is_file():
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            manifest_name = next((n for n in names if n.lower().endswith(".csv")), "")
            if manifest_name:
                raw_rows = list(
                    csv.DictReader(io.StringIO(zf.read(manifest_name).decode("utf-8", errors="replace")))
                )
                for r in raw_rows:
                    pairs.append(
                        {
                            "barcode": r.get("barcode", ""),
                            "frameId": r.get("frameId", ""),
                            "mode": r.get("mode", ""),
                            "requestedMode": r.get("requestedMode", ""),
                            "stageStatus": r.get("stageStatus", ""),
                            "original": r.get("original", ""),
                            "cleaned": r.get("cleaned", ""),
                            "width": r.get("width", ""),
                            "height": r.get("height", ""),
                            "product_delta_max": r.get("product_delta_max", ""),
                            "source_zip": "all-photos.zip",
                        }
                    )

    # Write manifest.csv / json
    fieldnames = [
        "id",
        "bucket",
        "category",
        "source_path",
        "gold_path",
        "sha1",
        "glass",
        "hanger_present",
        "expected_mode",
        "expected_behavior",
        "review_state",
        "known_issues",
        "notes",
    ]
    out.mkdir(parents=True, exist_ok=True)
    with (out / "manifest.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    with (out / "corpus_pairs.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(pairs[0].keys()) if pairs else ["barcode"])
        if pairs:
            writer.writeheader()
            writer.writerows(pairs)
    summary = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "count": len(rows),
        "buckets": dict(Counter(r["bucket"] for r in rows)),
        "categories": dict(Counter(r["category"] for r in rows)),
        "expected_modes": dict(Counter(r["expected_mode"] for r in rows)),
        "hanger_items": sum(1 for r in rows if r["hanger_present"] == "yes"),
        "glass_items": sum(1 for r in rows if r["glass"] == "yes"),
        "skipped_duplicates": skipped_duplicates,
        "corpus_pairs": len(pairs),
        "corpus_modes": dict(Counter(p["mode"] for p in pairs)),
        "link_stats": dict(link_stats),
        "ingested_dirs": args.ingest,
    }
    (out / "manifest.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
