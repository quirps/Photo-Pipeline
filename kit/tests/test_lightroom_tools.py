import csv
import json
import sys
from pathlib import Path

from PIL import Image


def _load_build_export():
    tools = Path(__file__).resolve().parents[1] / "tools" / "lightroom"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import build_export  # type: ignore

    return build_export


def test_build_export_packages_ok_and_skipped_rows(tmp_path):
    import argparse

    be = _load_build_export()
    work = tmp_path / "work"
    golden = work / "incoming" / "extracted" / "shadow-golden-2026-12-19"
    images = golden / "images"
    images.mkdir(parents=True)
    out = work / "out"
    for sub in ("orig", "mask", "cutout", "white", "logs", "telemetry"):
        (out / sub).mkdir(parents=True)

    stem_ok = "2026-12-17_0001_TEST1"
    stem_skip = "2026-12-17_0002_TEST2"
    Image.new("RGB", (32, 32), (220, 220, 210)).save(images / f"{stem_ok}.jpg")
    Image.new("RGB", (32, 32), (200, 200, 200)).save(images / f"{stem_skip}.jpg")
    Image.new("RGB", (32, 32), (220, 220, 210)).save(out / "orig" / f"{stem_ok}.png")
    Image.new("RGB", (32, 32), (200, 200, 200)).save(out / "orig" / f"{stem_skip}.png")
    mask = Image.new("L", (32, 32), 255)
    for x in range(8, 24):
        for y in range(8, 24):
            mask.putpixel((x, y), 0)
    mask.save(out / "mask" / f"{stem_ok}.png")
    Image.new("RGB", (32, 32), (255, 255, 255)).save(out / "white" / f"{stem_ok}_white.jpg")

    (work / "paths.txt").write_text(
        f"C:\\x\\{stem_ok}.jpg\nC:\\x\\{stem_skip}.jpg\n", encoding="utf-8")
    (out / "state.tsv").write_text(
        f"{stem_ok}\tok\tok\n{stem_skip}\tskipped\tno_mask\n", encoding="utf-8")
    (out / "telemetry.jsonl").write_text(
        json.dumps({"stem": stem_ok, "status": "ok", "detail": "ok",
                    "timings_ms": {"total": 25000}}) + "\n",
        encoding="utf-8")
    with (golden / "manifest.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "bucket", "category", "operator_label", "operator_note"])
        w.writerow([stem_ok, "batch_test", "paper_product", "", ""])
        w.writerow([stem_skip, "batch_test", "paper_product", "", ""])

    args = argparse.Namespace(
        workdir=work,
        name="test-pkg",
        exports=work / "exports",
        source_dir=None,
        modelzoo=tmp_path / "no-modelzoo",
        fallback_model_manifests=None,
        include_orig_render=False,
        include_cutouts=False,
    )
    summary = be.build(args)
    assert summary["counts"]["ok"] == 1
    assert summary["counts"]["skipped"] == 1
    assert summary["masks"] == 1
    pkg = work / "exports" / "test-pkg"
    rows = list(csv.DictReader((pkg / "manifest_joined.csv").open(encoding="utf-8")))
    by_id = {r["id"]: r for r in rows}
    assert by_id[stem_ok]["status"] == "ok"
    assert float(by_id[stem_ok]["subject_fraction"]) > 0.2
    assert by_id[stem_skip]["status"] == "skipped"
    assert by_id[stem_skip]["detail"] == "no_mask"
    assert (pkg / "images" / f"{stem_ok}.jpg").is_file()
    assert (pkg / "masks" / f"{stem_ok}.png").is_file()
    assert (work / "exports" / "test-pkg.zip").is_file()
    assert (pkg / "HANDOFF.md").is_file()
