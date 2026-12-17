#!/usr/bin/env python
"""Build a frozen, stratified 150-image validation set from gold-set.

Local outputs (never commit photos): validation/gcp-150/images/
Tracked artifacts: validation/gcp-150/manifest.json + manifest.csv (hashes only).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _hash_file(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha1_file(path: Path) -> str:
    return _hash_file(path, "sha1")


def sha256_file(path: Path) -> str:
    return _hash_file(path, "sha256")


GROUPS = [
    # (name, categories, count, preferred_modes/notes)
    ("glass_transparent", {"glassware"}, 18, {"heal"}),
    ("closeups", {"apparel_macro_closeup", "closeup_product"}, 28, None),
    ("hanger_apparel", {"hanger_apparel"}, 15, None),
    ("apparel_edge", {"apparel_edge"}, 8, None),
    ("electronics_cords", {"electronics_cables_hardware", "electronics_power_supply", "electronics_beauty_tool"}, 25, None),
    ("paper_ephemera", {"paper_product", "stamps_prints", "paper_cutouts", "wood_cutout_parts"}, 25, None),
    ("cookware_houseware", {"cookware_houseware"}, 15, None),
    ("bags_craft_mixed", {"bags_accessories", "craft_decor", "mixed_product", "plush_toy"}, 10, None),
    ("debris_birthmark", {"debris_clutter"}, 2, None),
    ("negatives", {"negative_ui_screenshot", "negative_non_paper_text"}, 4, None),
]


def build(gold_root: Path, out_root: Path, total: int, seed: int) -> dict:
    manifest_rows = list(csv.DictReader((gold_root / "manifest.csv").open(encoding="utf-8")))
    rng = random.Random(seed)
    selected: list[dict] = []
    used_ids: set[str] = set()

    # Birthmark-heavy paper cases from the prior baseline summary, when present.
    birthmark_rank: dict[str, float] = {}
    prior_summary = ROOT / ".ai" / "harness" / "birthmark" / "gold-birefnet-2026-12-14" / "summary.json"
    if prior_summary.exists():
        try:
            data = json.loads(prior_summary.read_text(encoding="utf-8"))
            for case in data.get("cases", []):
                tag = case.get("tag")
                score = case.get("birthmark_score")
                if tag and isinstance(score, (int, float)):
                    birthmark_rank[str(tag)] = float(score)
        except Exception:
            pass

    for group, cats, count, modes in GROUPS:
        pool = [r for r in manifest_rows
                if r.get("category") in cats
                and r.get("id") not in used_ids
                and (modes is None or r.get("expected_mode") in modes)]
        if group == "paper_ephemera":
            pool.sort(key=lambda r: (-birthmark_rank.get(r["id"], -1.0), r["id"]))
        else:
            pool.sort(key=lambda r: r["id"])
            rng.shuffle(pool)
        picks = pool[: min(count, len(pool))]
        for row in picks:
            used_ids.add(row["id"])
            selected.append({
                "id": row["id"],
                "group": group,
                "source": "gold-set",
                "source_gold_path": row.get("gold_path", ""),
                "bucket": row.get("bucket", ""),
                "category": row.get("category", ""),
                "expected_mode": row.get("expected_mode", ""),
                "glass": row.get("glass", ""),
                "hanger_present": row.get("hanger_present", ""),
                "sha1": row.get("sha1", ""),
                "notes": row.get("notes", ""),
            })

    if len(selected) < total:
        remaining = [r for r in manifest_rows if r.get("id") not in used_ids]
        remaining.sort(key=lambda r: r["id"])
        rng.shuffle(remaining)
        for row in remaining[: total - len(selected)]:
            used_ids.add(row["id"])
            selected.append({
                "id": row["id"], "group": "fill", "source": "gold-set",
                "source_gold_path": row.get("gold_path", ""),
                "bucket": row.get("bucket", ""), "category": row.get("category", ""),
                "expected_mode": row.get("expected_mode", ""), "glass": row.get("glass", ""),
                "hanger_present": row.get("hanger_present", ""), "sha1": row.get("sha1", ""),
                "notes": row.get("notes", ""),
            })
    selected = selected[:total]
    selected.sort(key=lambda r: (r["group"], r["id"]))

    images_dir = out_root / "images"
    if images_dir.exists():
        shutil.rmtree(images_dir)
    images_dir.mkdir(parents=True, exist_ok=True)

    records = []
    for item in selected:
        src = gold_root / item["source_gold_path"]
        if not src.exists():
            raise SystemExit(f"missing gold image: {src}")
        suffix = src.suffix.lower() or ".jpg"
        dest = images_dir / f"{item['id']}{suffix}"
        shutil.copy2(src, dest)
        item["file"] = f"images/{dest.name}"
        item["bytes"] = dest.stat().st_size
        local_sha1 = sha1_file(dest)
        if item.get("sha1") and local_sha1 != item["sha1"]:
            raise SystemExit(f"sha1 mismatch for {item['id']}: manifest {item['sha1']} != copy {local_sha1}")
        item["sha1"] = local_sha1
        item["sha256"] = sha256_file(dest)
        records.append(item)

    out_root.mkdir(parents=True, exist_ok=True)
    payload = {
        "kind": "photo-pipeline-validation-set",
        "name": "gcp-150",
        "frozen_date": "2026-12-16",
        "seed": seed,
        "count": len(records),
        "source": "gold-set manifest.csv",
        "hash_scheme": "sha1 from gold-set manifest, sha256 of local validation copy, sha256/sha1 verified at build",
        "groups": {g: sum(1 for r in records if r["group"] == g) for g, _, _, _ in GROUPS},
        "images": records,
    }
    (out_root / "manifest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    with (out_root / "manifest.csv").open("w", newline="", encoding="utf-8") as f:
        cols = ["id", "group", "category", "expected_mode", "glass", "hanger_present",
                "sha1", "sha256", "bytes", "file", "source_gold_path"]
        writer = csv.DictWriter(f, fieldnames=cols)
        writer.writeheader()
        for r in records:
            writer.writerow({k: r.get(k, "") for k in cols})
    return payload


def verify(out_root: Path) -> dict:
    manifest_path = out_root / "manifest.json"
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    records = payload.get("images", [])
    missing: list[str] = []
    mismatched: list[str] = []
    for item in records:
        path = out_root / item["file"]
        if not path.is_file():
            missing.append(item["id"])
            continue
        if sha256_file(path) != item.get("sha256") or sha1_file(path) != item.get("sha1"):
            mismatched.append(item["id"])
    ids = [item["id"] for item in records]
    return {
        "ok": not missing and not mismatched and len(ids) == len(set(ids)) == payload.get("count"),
        "count": len(records),
        "expected_count": payload.get("count"),
        "unique_ids": len(set(ids)),
        "missing": missing,
        "mismatched": mismatched,
        "groups": payload.get("groups", {}),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default=str(ROOT / "gold-set"))
    ap.add_argument("--out", default=str(ROOT / "validation" / "gcp-150"))
    ap.add_argument("--count", type=int, default=150)
    ap.add_argument("--seed", type=int, default=20261216)
    ap.add_argument("--verify", action="store_true", help="verify an existing frozen set and exit")
    args = ap.parse_args()
    if args.verify:
        result = verify(Path(args.out))
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    payload = build(Path(args.gold), Path(args.out), args.count, args.seed)
    result = verify(Path(args.out))
    print(json.dumps({"out": args.out, "count": payload["count"], "groups": payload["groups"], "verify": result}, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
