from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "kit" / "tools" / "e2e"
if str(E2E) not in sys.path:
    sys.path.insert(0, str(E2E))

import training_pipeline as tp


def _make_batch_zip(path: Path, include_meta: bool = True) -> None:
    batch_date = "2026-12-19"
    item = {
        "partNumber": "PART1",
        "title": "Vintage hanger hoodie jacket",
        "description": "grey hoodie garment",
        "itemId": "1",
    }
    manifest = {
        "kind": "photo-pipeline-batch",
        "images": [
            {
                "name": f"{batch_date}_0001_PART1.jpg",
                "zipEntry": f"{batch_date}/images/PART1/{batch_date}_0001_PART1.jpg",
                "partNumber": "PART1",
                "item": item if include_meta else None,
                "itemMetaPath": f"{batch_date}/item_meta/PART1.json" if include_meta else "",
            }
        ],
        "items": [item] if include_meta else [],
    }
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(f"{batch_date}/images/PART1/{batch_date}_0001_PART1.jpg", b"fake-jpeg-bytes")
        zf.writestr(f"{batch_date}/manifest.json", json.dumps(manifest))
        if include_meta:
            zf.writestr(
                f"{batch_date}/item_meta/PART1.json",
                json.dumps({"item": item, "raw": {"Data": {"Partnum": "PART1"}}}),
            )


def test_extract_zip_records_optional_image_metadata(tmp_path):
    zip_path = tmp_path / "batch-staging-2026-12-19.zip"
    _make_batch_zip(zip_path)
    daily_root = tmp_path / "daily"
    state = {"zips": {}, "loose": {}, "batches": {}, "last_run": ""}
    extracted = tp._extract_zip(zip_path, daily_root, state)
    assert extracted["status"] == "ok" and extracted["added"] == 1
    assert extracted["itemMeta"] == 1 and extracted["imageMeta"] == 1

    batch_dir = daily_root / "2026-12-19"
    image_name = "2026-12-19_0001_PART1.jpg"
    meta_map = tp._load_batch_meta_map(batch_dir)
    assert meta_map[image_name]["partNumber"] == "PART1"
    meta, part, rel = tp._load_image_item_meta(batch_dir, image_name)
    assert meta is not None and part == "PART1" and rel == "item_meta/PART1.json"
    assert meta["title"].startswith("Vintage hanger")

    missing, missing_part, missing_rel = tp._load_image_item_meta(batch_dir, "unknown.jpg")
    assert missing is None and missing_part == "" and missing_rel == ""


def test_extract_zip_without_metadata_stays_optional(tmp_path):
    zip_path = tmp_path / "daily-2026-12-19.zip"
    _make_batch_zip(zip_path, include_meta=False)
    daily_root = tmp_path / "daily"
    state = {"zips": {}, "loose": {}, "batches": {}, "last_run": ""}
    extracted = tp._extract_zip(zip_path, daily_root, state)
    assert extracted["status"] == "ok" and extracted["added"] == 1
    assert extracted["imageMeta"] == 0
    batch_dir = daily_root / "2026-12-19"
    meta, part, rel = tp._load_image_item_meta(batch_dir, "2026-12-19_0001_PART1.jpg")
    assert meta is None and part == "" and rel == ""


def test_stage_one_uses_metadata_when_present_and_skips_when_absent(tmp_path, monkeypatch):
    import cv2
    import numpy as np

    sys.path.insert(0, str(ROOT / "kit" / "server"))
    import stage

    image_path = tmp_path / "img.png"
    cv2.imwrite(str(image_path), np.full((32, 32, 3), 240, np.uint8))
    seen: dict = {}

    def fake_wash(image, glass=False, item_meta=None):
        seen["item_meta"] = item_meta
        return {"cleaned": image, "params": {"mode": "wash_heal"}, "lasso_info": {"mode": "wash_heal"}}

    monkeypatch.setattr(stage, "wash_heal_stage", fake_wash)
    out = tmp_path / "out.png"
    meta = {"title": "Vintage hanger hoodie jacket"}
    rec = tp._stage_one(
        {
            "src": str(image_path),
            "out": str(out),
            "max_dim": 0,
            "mode": "wash_heal",
            "item": meta,
            "part": "PART1",
            "meta_file": "item_meta/PART1.json",
        }
    )
    assert rec["status"] == "ok" and rec["has_meta"] is True
    assert seen["item_meta"] is meta
    assert rec["meta_hanger_apparel"] is True
    assert rec["meta_text_product"] is False
    assert rec["partNumber"] == "PART1"

    seen.clear()
    rec2 = tp._stage_one(
        {"src": str(image_path), "out": str(out), "max_dim": 0, "mode": "wash_heal"}
    )
    assert rec2["status"] == "ok" and rec2["has_meta"] is False
    assert seen["item_meta"] is None
