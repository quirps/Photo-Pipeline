"""Build a portable handoff package from a LightroomBgTest workdir.

Reads ``out/state.tsv`` plus the Lightroom plugin artifacts (orig renders,
background mattes, cutouts, white composites, telemetry, logs) and the
shadow-golden manifest, writes a joined manifest with per-mask alpha stats and
timings, copies the original input images and every artifact, and zips the
result under ``exports/``.

Run postprocess.py first so cutouts/ and white/ exist for every mask. The
original customer photos stay only in this local export/zip; do not commit the
package to the public repo.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import shutil
import statistics
import sys
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from postprocess import make_alpha  # noqa: E402

MODELZOO = Path(r"C:\Program Files\Adobe\Adobe Lightroom Classic\Resources\ModelZoo")
MODEL_DIRS = [
    "select_subject_classifier",
    "select_subject",
    "select_subject_v5_on_device",
    "select_subject_matte",
    "select_subject_refinement",
    "refinement_bundle_on_device",
    "refinement_bundle_stuff",
    "stuff_mask_generator",
    "universal_refinement",
    "ultimate_universal_refinement",
]


def find_by_stem(folder: Path, suffix: str | None = None) -> dict[str, Path]:
    found: dict[str, Path] = {}
    if not folder.is_dir():
        return found
    for p in sorted(folder.iterdir()):
        if suffix is not None and p.suffix.lower() != suffix:
            continue
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
            found[p.stem] = p
    return found


def read_state(out: Path) -> dict[str, tuple[str, str]]:
    state: dict[str, tuple[str, str]] = {}
    path = out / "state.tsv"
    if not path.exists():
        return state
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0]:
            state[parts[0]] = (parts[1], parts[2] if len(parts) > 2 else "")
    return state


def read_paths(workdir: Path) -> list[str]:
    path = workdir / "paths.txt"
    if not path.exists():
        return []
    stems = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            stems.append(Path(line).stem)
    return stems


def read_jsonl(path: Path) -> list[dict]:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def mask_stats(mask_path: Path, orig_path: Path | None) -> dict:
    m = Image.open(mask_path)
    g = np.asarray(m.convert("L"), dtype=np.float32) / 255.0
    stats = {
        "mask_width": m.size[0],
        "mask_height": m.size[1],
        "matte_min": round(float(g.min()), 4),
        "matte_p1": round(float(np.percentile(g, 1)), 4),
        "matte_p5": round(float(np.percentile(g, 5)), 4),
        "matte_p50": round(float(np.percentile(g, 50)), 4),
        "matte_p95": round(float(np.percentile(g, 95)), 4),
        "matte_p99": round(float(np.percentile(g, 99)), 4),
        "matte_max": round(float(g.max()), 4),
    }
    if orig_path is not None and orig_path.exists():
        o = Image.open(orig_path)
        stats["width"] = o.size[0]
        stats["height"] = o.size[1]
        alpha = make_alpha(mask_path, o.size)
        stats.update({
            "alpha_mean": round(float(alpha.mean()), 4),
            "subject_fraction": round(float((alpha >= 0.5).mean()), 4),
            "alpha_soft_fraction": round(float(((alpha > 0.05) & (alpha < 0.95)).mean()), 4),
        })
    return stats


def make_contact_sheet(items: list[tuple[str, Path]], dst: Path, cols: int = 5, cell: int = 330) -> None:
    if not items:
        return
    rows = (len(items) + cols - 1) // cols
    cw, ch = cell + 16, cell + 42
    sheet = Image.new("RGB", (cols * cw, rows * ch), (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    for i, (stem, path) in enumerate(items):
        try:
            im = Image.open(path).convert("RGB")
            im.thumbnail((cell, cell), Image.Resampling.LANCZOS)
        except Exception:
            continue
        x = (i % cols) * cw + (cw - im.width) // 2
        y = (i // cols) * ch + 6
        sheet.paste(im, (x, y))
        draw.text(((i % cols) * cw + 8, (i // cols) * ch + ch - 26), stem[:44], fill=(0, 0, 0))
    sheet.save(dst, quality=90)


def copy_model_manifests(dst_root: Path, modelzoo: Path) -> list[dict]:
    summary = []
    dst_root.mkdir(parents=True, exist_ok=True)
    for dname in MODEL_DIRS:
        src_dir = modelzoo / dname
        if not src_dir.is_dir():
            continue
        files = []
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                files.append({"path": str(p.relative_to(modelzoo)).replace("\\", "/"),
                              "bytes": p.stat().st_size})
        for mf in sorted(src_dir.rglob("manifest.json")):
            rel = mf.relative_to(modelzoo)
            dst = dst_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(mf, dst)
            try:
                data = json.loads(mf.read_text(encoding="utf-8", errors="ignore"))
                target = (data.get("targets") or {}).get("WinML") or {}
                summary.append({
                    "dir": dname,
                    "manifest": str(rel).replace("\\", "/"),
                    "name": data.get("name"),
                    "description": data.get("description"),
                    "files": files,
                    "inputs": [
                        {"name": i.get("name"),
                         "shape": (i.get("tensor") or {}).get("shape"),
                         "dtype": (i.get("tensor") or {}).get("dataType")}
                        for i in target.get("inputs", [])
                    ],
                    "outputs": [
                        {"name": o.get("name"),
                         "shape": (o.get("tensor") or {}).get("shape"),
                         "dtype": (o.get("tensor") or {}).get("dataType")}
                        for o in target.get("outputs", [])
                    ],
                })
            except Exception as exc:
                summary.append({"dir": dname, "manifest": str(rel), "error": str(exc)})
    (dst_root / "_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def build(args: argparse.Namespace) -> dict:
    workdir = Path(args.workdir).resolve()
    out = workdir / "out"
    golden_dir = workdir / "incoming" / "extracted" / "shadow-golden-2026-12-19"
    golden_manifest = golden_dir / "manifest.csv"
    name = args.name or ("lightroom-ai-masks-" + datetime.now().strftime("%Y-%m-%d"))
    exports = (args.exports or (workdir / "exports")).resolve()
    pkg = exports / name
    zip_path = exports / (name + ".zip")
    if pkg.exists():
        shutil.rmtree(pkg)
    for sub in ("images", "masks", "cutouts", "white", "telemetry", "logs",
                "catalog_capture", "model_manifests", "tools", "input_renders"):
        (pkg / sub).mkdir(parents=True, exist_ok=True)

    paths = read_paths(workdir)
    state = read_state(out)
    origs = find_by_stem(out / "orig")
    masks = find_by_stem(out / "mask")
    cutouts = find_by_stem(out / "cutout")
    white_map = {}
    if (out / "white").is_dir():
        for p in sorted((out / "white").iterdir()):
            if p.is_file() and p.stem.endswith("_white"):
                white_map[p.stem[:-len("_white")]] = p
    telemetry = read_jsonl(out / "telemetry.jsonl")
    tel_by_stem = {t.get("stem"): t for t in telemetry if t.get("stem")}

    golden = {}
    if golden_manifest.exists():
        with golden_manifest.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                golden[row["id"]] = row

    rows = []
    mask_sheet = []
    white_sheet = []
    counts = collections.Counter()
    for stem in paths:
        status, detail = state.get(stem, ("pending", ""))
        counts[status] += 1
        g = golden.get(stem, {})
        src = golden_dir / "images" / f"{stem}.jpg"
        if not src.exists() and args.source_dir:
            for ext in (".jpg", ".jpeg", ".png"):
                cand = args.source_dir / (stem + ext)
                if cand.exists():
                    src = cand
                    break
        if src.exists():
            shutil.copy2(src, pkg / "images" / src.name)
            counts["inputs_copied"] += 1

        orig = origs.get(stem)
        mask = masks.get(stem)
        cut = cutouts.get(stem)
        white = white_map.get(stem)
        tel = tel_by_stem.get(stem, {})

        row = {
            "id": stem,
            "status": status,
            "detail": detail,
            "bucket": g.get("bucket", ""),
            "category": g.get("category", ""),
            "glass": g.get("glass", ""),
            "hanger_present": g.get("hanger_present", ""),
            "expected_mode": g.get("expected_mode", ""),
            "expected_behavior": g.get("expected_behavior", ""),
            "review_state": g.get("review_state", ""),
            "known_issues": g.get("known_issues", ""),
            "notes": g.get("notes", ""),
            "operator_label": g.get("operator_label", ""),
            "operator_note": g.get("operator_note", ""),
            "operator_verified": g.get("operator_verified", ""),
            "auto_shadow_label": g.get("auto_shadow_label", ""),
            "auto_rim_score": g.get("auto_rim_score", ""),
            "auto_rank_role": g.get("auto_rank_role", ""),
        }
        if orig and orig.exists() and args.include_orig_render:
            shutil.copy2(orig, pkg / "input_renders" / orig.name)
        if mask and mask.exists():
            shutil.copy2(mask, pkg / "masks" / mask.name)
            mask_sheet.append((stem, mask))
            row["mask_file"] = mask.name
        if orig and orig.exists():
            row["orig_render_ext"] = orig.suffix.lower()
        if cut and cut.exists() and args.include_cutouts:
            shutil.copy2(cut, pkg / "cutouts" / cut.name)
            row["cutout_file"] = cut.name
        if white and white.exists():
            shutil.copy2(white, pkg / "white" / white.name)
            white_sheet.append((stem, white))
            row["white_file"] = white.name
        if mask and mask.exists():
            row.update(mask_stats(mask, orig))
        if tel:
            timings = tel.get("timings_ms") or {}
            row["telemetry_status"] = tel.get("status", "")
            row["telemetry_detail"] = tel.get("detail", "")
            row["telemetry_started_at"] = tel.get("started_at", "")
            row["telemetry_ended_at"] = tel.get("ended_at", "")
            row["mask_id"] = tel.get("mask_id", "")
            row["mask_wait_polls"] = tel.get("mask_wait_polls", "")
            row["timing_total_ms"] = timings.get("total", "")
            for k, v in timings.items():
                if k != "total":
                    row[f"timing_{k}_ms"] = v
        rows.append(row)

    # telemetry dirs and logs
    tel_dir = out / "telemetry"
    if tel_dir.is_dir():
        shutil.copytree(tel_dir, pkg / "telemetry" / "per_photo", dirs_exist_ok=True)
    if (out / "telemetry.jsonl").exists():
        shutil.copy2(out / "telemetry.jsonl", pkg / "telemetry" / "telemetry.jsonl")
    for fname in ("batch.log", "bg-test-metrics.csv", "memory-guard.log",
                  "catalog_watch.jsonl", "catalog_watch_stdout.log",
                  "preview-server.log", "download-server.err.log"):
        p = out / "logs" / fname
        if p.exists():
            shutil.copy2(p, pkg / "logs" / fname)
    if (out / "status.txt").exists():
        shutil.copy2(out / "status.txt", pkg / "logs" / "status.txt")
    cap_src = out / "catalog_capture"
    if cap_src.is_dir():
        for p in sorted(cap_src.glob("*.txt")):
            shutil.copy2(p, pkg / "catalog_capture" / p.name)

    # tools and docs from the repo (this script lives in kit/tools/lightroom)
    tools_dst = pkg / "tools" / "lightroom"
    tools_dst.mkdir(parents=True, exist_ok=True)
    for p in sorted(HERE.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            rel = p.relative_to(HERE)
            dst = tools_dst / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    doc_src = HERE.parents[1] / "docs" / "lightroom-mask-recreation.md"
    if doc_src.exists():
        shutil.copy2(doc_src, pkg / "HANDOFF.md")

    # golden reference files
    if golden_manifest.exists():
        shutil.copy2(golden_manifest, pkg / "golden_manifest_original.csv")
    if (golden_dir / "golden_summary.md").exists():
        shutil.copy2(golden_dir / "golden_summary.md", pkg / "golden_summary.md")
    if (golden_dir / "golden_summary.json").exists():
        shutil.copy2(golden_dir / "golden_summary.json", pkg / "golden_summary.json")

    # model manifests
    modelzoo = args.modelzoo if args.modelzoo else Path(os.environ.get("LIGHTROOM_MODELZOO", str(MODELZOO)))
    model_summary = copy_model_manifests(pkg / "model_manifests", modelzoo)
    if not model_summary and args.fallback_model_manifests and args.fallback_model_manifests.is_dir():
        shutil.copytree(args.fallback_model_manifests, pkg / "model_manifests", dirs_exist_ok=True)
        try:
            model_summary = json.loads((pkg / "model_manifests" / "_summary.json").read_text(encoding="utf-8"))
        except Exception:
            model_summary = []

    # manifest_joined.csv
    fieldnames: list[str] = []
    for row in rows:
        for k in row:
            if k not in fieldnames:
                fieldnames.append(k)
    with (pkg / "manifest_joined.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    # dedicated skipped/pending list
    with (pkg / "skipped_and_pending.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "status", "detail", "bucket", "category", "known_issues", "notes"])
        for row in rows:
            if row["status"] != "ok":
                w.writerow([row["id"], row["status"], row["detail"], row["bucket"],
                            row["category"], row["known_issues"], row["notes"]])

    make_contact_sheet(mask_sheet, pkg / "contact_sheet_masks.jpg", cols=5, cell=300)
    make_contact_sheet(white_sheet, pkg / "contact_sheet_white.jpg", cols=5, cell=300)

    # summary
    ok_timings = []
    for r in rows:
        if r.get("status") == "ok" and r.get("timing_total_ms") not in ("", None):
            try:
                ok_timings.append(float(r["timing_total_ms"]) / 1000.0)
            except Exception:
                pass
    outliers = {
        "high_subject_fraction_gt_0.8": [
            {"id": r["id"], "subject_fraction": r.get("subject_fraction")}
            for r in rows if r.get("subject_fraction") is not None and r["subject_fraction"] > 0.8],
        "high_soft_fraction_gt_0.2": [
            {"id": r["id"], "alpha_soft_fraction": r.get("alpha_soft_fraction")}
            for r in rows if r.get("alpha_soft_fraction") is not None and r["alpha_soft_fraction"] > 0.2],
    }
    summary = {
        "generated": datetime.now().isoformat(timespec="seconds"),
        "workdir": str(workdir),
        "package": name,
        "listed": len(paths),
        "counts": dict(counts),
        "masks": len(mask_sheet),
        "cutouts": len([r for r in rows if r.get("cutout_file")]),
        "cutouts_available": len(cutouts),
        "white": len(white_sheet),
        "timings_s": ({
            "n": len(ok_timings),
            "median": round(statistics.median(ok_timings), 2),
            "mean": round(statistics.mean(ok_timings), 2),
            "p90": round(sorted(ok_timings)[int(0.9 * (len(ok_timings) - 1))], 2),
            "min": round(min(ok_timings), 2),
            "max": round(max(ok_timings), 2),
        } if ok_timings else {}),
        "outliers": outliers,
        "skipped": [r["id"] for r in rows if r["status"] == "skipped"],
        "pending": [r["id"] for r in rows if r["status"] == "pending"],
        "model_manifests": len(model_summary),
    }
    (pkg / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    (pkg / "OBSERVATIONS.md").write_text(build_observations(summary, rows), encoding="utf-8")
    (pkg / "README.md").write_text(build_readme(name, summary), encoding="utf-8")

    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(pkg.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(exports))
    total = sum(p.stat().st_size for p in pkg.rglob("*") if p.is_file())
    print(f"package: {pkg} ({total/1048576:.1f} MB uncompressed, {len(mask_sheet)} masks, {len(paths)} listed)")
    print(f"zip: {zip_path} ({zip_path.stat().st_size/1048576:.1f} MB)")
    return summary


def build_observations(summary: dict, rows: list[dict]) -> str:
    outliers = summary.get("outliers") or {}
    skipped = summary.get("skipped") or []
    ok_rows = [r for r in rows if r.get("status") == "ok"]
    t = summary.get("timings_s") or {}
    return f"""# Observed Lightroom background-mask behavior

Generated {summary.get('generated')} from {summary.get('workdir')}.

## Batch coverage

- Listed in paths.txt: **{summary.get('listed')}**
- Lightroom mask exported (`ok`): **{summary.get('masks')}**
- Skipped (`no_mask`): **{len(skipped)}**
- Pending/unprocessed: **{len(summary.get('pending') or [])}**
- Cutouts included / available: **{summary.get('cutouts')} / {summary.get('cutouts_available')}**
- White composites included: **{summary.get('white')}**
- Cutouts/white can be regenerated with `postprocess.py`; cutouts are omitted from the zip by default to save space (pass `--include-cutouts` to include them).

Skipped stems: {', '.join(skipped) if skipped else '(none)'}

## Timing on the work PC

{('- total wall time per ok photo: median **%ss**, mean **%ss**, p90 **%ss**, min %ss, max %ss (n=%s).' % (t.get('median'), t.get('mean'), t.get('p90'), t.get('min'), t.get('max'), t.get('n'))) if t else '- telemetry timing unavailable.'}

Most of the cost is Lightroom's async mask wait plus PNG render/export; the
plugin itself is mostly asleep waiting on `createNewMask("aiSelection","background")`.
No OCR/network call is involved.

## Matte semantics and alpha extraction

- The Lightroom render is **white = background/selected mask**, **black = product**.
- Plugin snapshots the original develop settings, exports the clean original,
  creates a temporary AI background mask, sets extreme dark globals
  (`Exposure2012=-5`, Contrast/Highlights/Shadows/Whites/Blacks/Clarity/Vibrance/
  Saturation/Dehaze/Texture `-100`), pushes the selected mask locals toward white
  (+4 exposure, +100 local sliders), exports the matte, then restores settings
  and deletes the mask.
- `postprocess.py` normalizes the matte by p2/p99, inverts it to product alpha,
  and applies a 0.35 alpha floor to suppress low-confidence rim/shadow haze.
- Masks are full resolution and match the Lightroom render dimensions.
- Mask alpha stats live in `manifest_joined.csv` (`subject_fraction`,
  `alpha_mean`, `alpha_soft_fraction`, matte percentiles).

## Outliers worth reviewing

- High subject coverage (>80% of frame): {outliers.get('high_subject_fraction_gt_0.8')}
- High soft-alpha fraction (>20%): {outliers.get('high_soft_fraction_gt_0.2')}

These are likely subject/background selection inversions, product-filling
close-ups, or unusually complex edges; do not treat them as clean labels
without inspecting `cutouts/` and `white/`.

## Failure / skip behavior

- `no_mask` means `getAllMasks()` never reported a new AI mask within 60 polls
  (~15s); the plugin leaves no mask and moves on.
- Skipped items skew toward `paper_product` and close-up/edge cases; see
  `skipped_and_pending.csv`.
- Lightroom's matte is not ground truth for shadow quality: the shadow-golden
  labels include shadow offenders and operator notes that Lightroom can still
  get wrong. Use both the matte and the golden labels for evaluation.
"""


def build_readme(name: str, summary: dict) -> str:
    return f"""# Lightroom AI background masks - {name}

Portable handoff package from the work PC's Lightroom Classic extraction batch.

Start with `HANDOFF.md` for the full handoff and next-step plan for recreating
Lightroom's background remover in PhotoPipeline. `OBSERVATIONS.md` summarizes
what was measured in this batch. `manifest_joined.csv` joins the shadow-golden
labels with per-photo mask stats and Lightroom timings. `contact_sheet_masks.jpg`
and `contact_sheet_white.jpg` are quick visual indexes.

Folders:
- `images/` original source JPEGs
- `masks/` Lightroom white-on-black background matte PNGs
- `white/` white-background JPEG composites (cutouts omitted by default; run `tools/lightroom/postprocess.py` to regenerate)
- `telemetry/` per-photo develop-settings/mask dumps and timings
- `logs/`, `catalog_capture/` plugin run and catalog evidence
- `model_manifests/` extracted Lightroom ModelZoo WinML manifests
- `tools/lightroom/` plugin + postprocess + export/guard scripts

Counts: {summary.get('masks')} masks, {summary.get('white')} white composites,
{summary.get('listed')} listed stems. Do not commit the customer images or this
package to the public git repo.
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workdir", default=os.environ.get("LIGHTROOM_WORKDIR") or os.getcwd())
    ap.add_argument("--name", default=None)
    ap.add_argument("--exports", default=None)
    ap.add_argument("--source-dir", type=Path, default=None)
    ap.add_argument("--modelzoo", type=Path, default=None)
    ap.add_argument("--fallback-model-manifests", type=Path, default=None)
    ap.add_argument("--include-orig-render", action="store_true")
    ap.add_argument("--include-cutouts", action="store_true")
    args = ap.parse_args()
    summary = build(args)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
