"""Streamline new training photos into the gold set, staged pairs and scores.

Intake sources (all optional, processed incrementally and deduped by hash):
  * zips relayed to the home stage service: ``daily-incoming/*.zip``
  * loose files in ``gold-set/incoming-tonight`` (or ``--drop <dir|zip|file>``)
  * the local ``training/daily`` folder keeps extracted originals by date

Pipeline stages:
  1. Extract new zips / loose files into ``training/daily/<batch>/images``
     with a per-batch ``manifest.csv`` (original name, source, sha1, size).
  2. Rebuild the gold set manifest/images (``build_gold_set.py --ingest
     training/daily``), auto-flagging close-ups and marking entries unreviewed.
  3. Optional ``--stage``: render cleaned pairs (default wash_heal, 1600 px)
     into ``training/daily/<batch>/staged`` + ``pairs.csv``; resumable.
  4. Optional ``--evaluate``: run the birth-mark evaluator on each batch's
     images and save ``.ai/harness/birthmark/daily-<batch>``.

Usage:
  .venv\\Scripts\\python.exe kit\\tools\\e2e\\training_pipeline.py run
  .venv\\Scripts\\python.exe kit\\tools\\e2e\\training_pipeline.py status
  .venv\\Scripts\\python.exe kit\\tools\\e2e\\training_pipeline.py run --stage --evaluate
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_INCOMING = ROOT / "daily-incoming"
DEFAULT_DROP = ROOT / "gold-set" / "incoming-tonight"
DEFAULT_DAILY = ROOT / "training" / "daily"
DEFAULT_GOLD = ROOT / "gold-set"
STATE_PATH = ROOT / "training" / "pipeline-state.json"
BUILDER = ROOT / "kit" / "tools" / "e2e" / "build_gold_set.py"
EVALUATOR = ROOT / "kit" / "tools" / "e2e" / "birthmark_eval.py"

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
SKIP_NAMES = {".ds_store", "thumbs.db"}


def _sha1(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _file_hashes(path: Path) -> tuple[str, str]:
    sha1 = hashlib.sha1()
    sha256 = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            sha1.update(chunk)
            sha256.update(chunk)
    return sha1.hexdigest(), sha256.hexdigest()


def _load_state() -> dict:
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {
        "zips": {},
        "loose": {},
        "batches": {},
        "last_run": "",
    }


def _save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, STATE_PATH)


def _safe_name(name: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
    return keep.strip("._") or "file"


def _batch_date_from_zip(zip_path: Path) -> str:
    stem = zip_path.stem  # e.g. daily-2026-12-14 or 2026-12-14
    parts = [p for p in stem.replace("_", "-").split("-") if p]
    for i in range(len(parts) - 2):
        candidate = "-".join(parts[i : i + 3])
        if len(candidate) == 10 and candidate[4] == "-" and candidate[7] == "-":
            if candidate[:4].isdigit() and candidate[5:7].isdigit() and candidate[8:10].isdigit():
                return candidate
    return datetime.now().strftime("%Y-%m-%d")


def _read_daily_manifest(zf: zipfile.ZipFile) -> dict[str, dict[str, str]]:
    mapping: dict[str, dict[str, str]] = {}
    for name in zf.namelist():
        if name.lower().endswith("manifest.csv") and not name.startswith("__MACOSX"):
            try:
                text = zf.read(name).decode("utf-8", errors="replace")
            except (OSError, KeyError):
                continue
            for row in csv.DictReader(text.splitlines()):
                fname = str(row.get("name") or "")
                if fname:
                    mapping[fname] = row
    return mapping


def _read_item_manifest(zf: zipfile.ZipFile) -> Any:
    """Return the JSON item manifest carried inside a daily/probe zip, if any."""
    for name in zf.namelist():
        normalized = name.replace("\\", "/")
        if normalized.startswith("__MACOSX/") or normalized.startswith("."):
            continue
        base = os.path.basename(normalized).lower()
        if base not in ("manifest.json", "item-manifest.json"):
            continue
        try:
            payload = json.loads(zf.read(name).decode("utf-8", errors="replace"))
        except (OSError, KeyError, ValueError):
            continue
        if isinstance(payload, (dict, list)):
            return payload
    return None


def _normalize_item_meta(payload: Any) -> dict[str, Any] | None:
    """Return the item dict from a stored item_meta payload, or None."""
    if not isinstance(payload, dict):
        return None
    item = payload.get("item")
    if isinstance(item, dict) and item:
        return item
    return payload if payload else None


def _image_meta_map(item_manifest: Any) -> dict[str, dict[str, str]]:
    """Map zip image basenames to their optional part/meta file."""
    mapping: dict[str, dict[str, str]] = {}
    if not isinstance(item_manifest, dict):
        return mapping
    for row in item_manifest.get("images") or []:
        if not isinstance(row, dict):
            continue
        name = os.path.basename(str(row.get("name") or row.get("zipEntry") or ""))
        if not name:
            continue
        part = str(row.get("partNumber") or "")
        raw_item = row.get("item") if isinstance(row.get("item"), dict) else None
        meta_name = os.path.basename(str(row.get("itemMetaPath") or ""))
        if not meta_name and part and raw_item:
            meta_name = f"{_safe_name(part)}.json"
        if not raw_item and not meta_name:
            continue
        mapping[name] = {"partNumber": part, "metaFile": meta_name}
    return mapping


def _batch_meta_map_path(batch_dir: Path) -> Path:
    return batch_dir / "image_meta.json"


def _load_batch_meta_map(batch_dir: Path) -> dict[str, dict[str, str]]:
    path = _batch_meta_map_path(batch_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def _merge_batch_meta_map(batch_dir: Path, entries: dict[str, dict[str, str]]) -> None:
    if not entries:
        return
    merged = _load_batch_meta_map(batch_dir)
    merged.update(entries)
    path = _batch_meta_map_path(batch_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _load_image_item_meta(
    batch_dir: Path,
    image_name: str,
    meta_map: dict[str, dict[str, str]] | None = None,
) -> tuple[dict[str, Any] | None, str, str]:
    """Return (optional item metadata, partNumber, relative meta file)."""
    mapping = meta_map if meta_map is not None else _load_batch_meta_map(batch_dir)
    entry = mapping.get(image_name)
    if not isinstance(entry, dict):
        return None, "", ""
    part = str(entry.get("partNumber") or "")
    meta_name = os.path.basename(str(entry.get("metaFile") or ""))
    if not meta_name:
        return None, part, ""
    meta_path = batch_dir / "item_meta" / meta_name
    if not meta_path.is_file():
        return None, part, ""
    try:
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, part, ""
    item = _normalize_item_meta(payload)
    if not item:
        return None, part, ""
    return item, part, f"item_meta/{meta_name}"


def _write_batch_manifest(batch_dir: Path, rows: dict[str, dict[str, str]]) -> None:
    manifest = batch_dir / "manifest.csv"
    fields = [
        "file",
        "sha1",
        "sha256",
        "bytes",
        "originalName",
        "source",
        "sourceZip",
        "zipEntry",
        "addedAt",
    ]
    existing: dict[str, dict[str, str]] = {}
    if manifest.is_file():
        try:
            for row in csv.DictReader(manifest.read_text(encoding="utf-8").splitlines()):
                if row.get("file"):
                    existing[row["file"]] = row
        except OSError:
            pass
    existing.update(rows)
    ordered = sorted(existing.values(), key=lambda r: r["file"])
    tmp = manifest.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(ordered)
    os.replace(tmp, manifest)


def _existing_daily_hashes(daily_root: Path) -> set[str]:
    hashes: set[str] = set()
    if not daily_root.is_dir():
        return hashes
    for manifest in daily_root.glob("*/manifest.csv"):
        try:
            for row in csv.DictReader(manifest.read_text(encoding="utf-8").splitlines()):
                if row.get("sha1"):
                    hashes.add(row["sha1"])
        except OSError:
            pass
    return hashes


def _link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _extract_zip(zip_path: Path, daily_root: Path, state: dict) -> dict:
    key = str(zip_path.resolve())
    digest = _sha256(zip_path)
    prev = state["zips"].get(key)
    if prev and prev.get("sha256") == digest:
        return {"zip": str(zip_path), "status": "skipped", "added": 0}
    batch_date = _batch_date_from_zip(zip_path)
    batch_dir = daily_root / batch_date
    images_dir = batch_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    added = 0
    dupes = 0
    skipped = 0
    extracted_meta = 0
    rows: dict[str, dict[str, str]] = {}
    existing = _existing_daily_hashes(daily_root)
    item_meta_dir = batch_dir / "item_meta"
    try:
        zf = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as exc:
        return {"zip": str(zip_path), "status": "bad-zip", "error": str(exc), "added": 0}
    extra_meta: dict[str, dict[str, str]] = {}
    with zf:
        inner_manifest = _read_daily_manifest(zf)
        item_manifest = _read_item_manifest(zf)
        name_meta = _image_meta_map(item_manifest)
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if name.startswith("__MACOSX/") or name.startswith("."):
                continue
            base = os.path.basename(name)
            if base.lower() in SKIP_NAMES or base.lower().endswith("manifest.csv"):
                continue
            if base.lower() in ("manifest.json", "item-manifest.json"):
                continue
            suffix = Path(base).suffix.lower()
            if "/item_meta/" in name and suffix == ".json":
                # Preserve raw GetItem metadata bundled by batch-staging zips.
                try:
                    payload = zf.read(info)
                    item_meta_dir.mkdir(parents=True, exist_ok=True)
                    meta_target = item_meta_dir / _safe_name(base)
                    meta_target.write_bytes(payload)
                    extracted_meta += 1
                except (OSError, KeyError):
                    skipped += 1
                continue
            if suffix not in IMAGE_SUFFIXES:
                skipped += 1
                continue
            entry_meta = inner_manifest.get(base, {})
            original_name = str(entry_meta.get("originalName") or base)
            # Preserve a readable name; prefix batch date when the entry lacks one.
            out_name = _safe_name(base) if base.startswith(batch_date) else _safe_name(f"{batch_date}_{base}")
            meta_entry = name_meta.get(base) or name_meta.get(original_name)
            if meta_entry:
                extra_meta[out_name] = meta_entry
            dest = images_dir / out_name
            tmp = dest.with_name(dest.name + ".part")
            try:
                with zf.open(info) as src, tmp.open("wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                digest_file, digest_sha256 = _file_hashes(tmp)
            except (OSError, KeyError):
                tmp.unlink(missing_ok=True)
                skipped += 1
                continue
            if digest_file in existing:
                tmp.unlink(missing_ok=True)
                dupes += 1
                continue
            os.replace(tmp, dest)
            existing.add(digest_file)
            added += 1
            rows[out_name] = {
                "file": out_name,
                "sha1": digest_file,
                "sha256": digest_sha256,
                "bytes": str(dest.stat().st_size),
                "originalName": original_name,
                "source": str(zip_path),
                "sourceZip": zipfile_basename(zip_path),
                "zipEntry": name,
                "addedAt": datetime.now().isoformat(timespec="seconds"),
            }
    if rows:
        _write_batch_manifest(batch_dir, rows)
    _merge_batch_meta_map(batch_dir, extra_meta)
    if item_manifest is not None:
        item_dir = batch_dir / "item-manifests"
        item_dir.mkdir(parents=True, exist_ok=True)
        item_target = item_dir / (Path(zipfile_basename(zip_path)).stem + ".json")
        item_tmp = item_target.with_suffix(".json.tmp")
        item_tmp.write_text(
            json.dumps(
                {
                    "zip": zipfile_basename(zip_path),
                    "processedAt": datetime.now().isoformat(timespec="seconds"),
                    "manifest": item_manifest,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.replace(item_tmp, item_target)
    state["zips"][key] = {
        "sha256": digest,
        "batch": batch_date,
        "added": added,
        "duplicates": dupes,
        "itemMeta": extracted_meta,
        "imageMeta": len(_load_batch_meta_map(batch_dir)),
        "processedAt": datetime.now().isoformat(timespec="seconds"),
    }
    state["batches"][batch_date] = {
        "updated": datetime.now().isoformat(timespec="seconds"),
        "images": len(list(images_dir.glob("*"))) if images_dir.is_dir() else 0,
        "itemMeta": len(list(item_meta_dir.glob("*.json"))) if item_meta_dir.is_dir() else 0,
    }
    return {
        "zip": str(zip_path),
        "status": "ok",
        "batch": batch_date,
        "added": added,
        "duplicates": dupes,
        "skipped": skipped,
        "itemMeta": extracted_meta,
        "imageMeta": len(extra_meta),
    }


def zipfile_basename(path: Path) -> str:
    return os.path.basename(str(path))


def _ingest_drops(drop_paths: list[Path], daily_root: Path, state: dict) -> list[dict]:
    results: list[dict] = []
    existing = _existing_daily_hashes(daily_root)
    today = datetime.now().strftime("%Y-%m-%d")
    for drop in drop_paths:
        if not drop.exists():
            continue
        if drop.is_file() and drop.suffix.lower() == ".zip":
            results.append(_extract_zip(drop, daily_root, state))
            continue
        files: list[Path] = []
        if drop.is_dir():
            files = sorted(
                p for p in drop.rglob("*")
                if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES and p.name.lower() not in SKIP_NAMES
            )
        elif drop.is_file() and drop.suffix.lower() in IMAGE_SUFFIXES:
            files = [drop]
        added = 0
        dupes = 0
        rows: dict[str, dict[str, str]] = {}
        batch_date = today
        batch_dir = daily_root / batch_date
        images_dir = batch_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        for src in files:
            try:
                digest_file, digest_sha256 = _file_hashes(src)
            except OSError:
                continue
            key = str(src.resolve())
            if digest_file in existing:
                dupes += 1
                state["loose"][key] = {"sha1": digest_file, "status": "duplicate"}
                continue
            out_name = _safe_name(f"{batch_date}_{src.name}")
            dest = images_dir / out_name
            _link_or_copy(src, dest)
            existing.add(digest_file)
            added += 1
            rows[out_name] = {
                "file": out_name,
                "sha1": digest_file,
                "sha256": digest_sha256,
                "bytes": str(dest.stat().st_size),
                "originalName": src.name,
                "source": str(src),
                "sourceZip": "",
                "zipEntry": "",
                "addedAt": datetime.now().isoformat(timespec="seconds"),
            }
            state["loose"][key] = {"sha1": digest_file, "status": "added", "batch": batch_date}
        if rows:
            _write_batch_manifest(batch_dir, rows)
        results.append(
            {
                "drop": str(drop),
                "status": "ok",
                "batch": batch_date,
                "added": added,
                "duplicates": dupes,
            }
        )
    return results


def _rebuild_gold(daily_root: Path, gold_dir: Path) -> dict:
    if not daily_root.is_dir():
        return {"status": "no-daily"}
    cmd = [
        sys.executable,
        str(BUILDER),
        "--out",
        str(gold_dir),
        "--ingest",
        str(daily_root),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if proc.returncode != 0:
        return {"status": "error", "stderr": proc.stderr[-2000:]}
    try:
        return {"status": "ok", "summary": json.loads(proc.stdout)}
    except ValueError:
        return {"status": "ok", "stdout": proc.stdout[-1000:]}


def _stage_one(job: dict) -> dict:
    import cv2

    src = Path(job["src"])
    out = Path(job["out"])
    max_dim = int(job["max_dim"])
    mode = job["mode"]
    item_meta = job.get("item") if isinstance(job.get("item"), dict) and job.get("item") else None
    base = {
        "src": str(src),
        "out": "",
        "has_meta": bool(item_meta),
        "partNumber": str(job.get("part") or ""),
        "meta_file": str(job.get("meta_file") or ""),
        "meta_text_product": False,
        "meta_hanger_apparel": False,
    }
    started = time.time()
    try:
        sys.path.insert(0, str(ROOT / "kit" / "server"))
        import stage

        image = cv2.imread(str(src), cv2.IMREAD_COLOR)
        if image is None:
            return {**base, "status": "error", "error": "unreadable"}
        h, w = image.shape[:2]
        longest = max(h, w)
        if max_dim and longest > max_dim:
            scale = max_dim / float(longest)
            image = cv2.resize(
                image, (int(round(w * scale)), int(round(h * scale))), interpolation=cv2.INTER_AREA
            )
        if item_meta:
            meta_flags = {
                "meta_text_product": bool(stage._meta_is_text_product(item_meta)),
                "meta_hanger_apparel": bool(stage._meta_has_hanger(item_meta)),
            }
        else:
            meta_flags = {}
        result = (
            stage.wash_heal_stage(image, item_meta=item_meta)
            if mode == "wash_heal"
            else stage.heal_stage(image)
            if mode == "heal"
            else stage.lightness_stage(image)
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out), result["cleaned"])
        params = result.get("params") or {}
        info = result.get("lasso_info") or {}
        return {
            **base,
            **meta_flags,
            "out": str(out),
            "status": "ok",
            "mode": info.get("mode") or params.get("mode") or mode,
            "elapsed_s": round(time.time() - started, 2),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001
        return {**base, "status": "error", "error": str(exc)[:400]}


def _stage_batches(daily_root: Path, workers: int, max_dim: int, mode: str, limit: int = 0) -> list[dict]:
    retry_errors = os.environ.get("PIPELINE_TRAIN_RETRY_ERRORS", "0").strip().lower() in ("1", "true", "yes")
    jobs: list[dict] = []
    for batch_dir in sorted(daily_root.iterdir()):
        if not batch_dir.is_dir():
            continue
        images_dir = batch_dir / "images"
        if not images_dir.is_dir():
            continue
        staged_dir = batch_dir / "staged"
        staged_dir.mkdir(parents=True, exist_ok=True)
        pairs_path = batch_dir / "pairs.csv"
        done_srcs: set[str] = set()
        if pairs_path.is_file():
            try:
                for row in csv.DictReader(pairs_path.read_text(encoding="utf-8").splitlines()):
                    original = row.get("original") or ""
                    if not original:
                        continue
                    status = (row.get("status") or "").strip().lower()
                    if status == "ok" or (status == "error" and not retry_errors):
                        done_srcs.add(original)
            except OSError:
                pass
        meta_map = _load_batch_meta_map(batch_dir)
        for src in sorted(images_dir.glob("*")):
            if src.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            if src.name in done_srcs:
                continue
            out = staged_dir / f"{src.stem}__clean.png"
            item_meta, part, meta_file = _load_image_item_meta(batch_dir, src.name, meta_map)
            jobs.append(
                {
                    "batch": batch_dir.name,
                    "src": str(src),
                    "out": str(out),
                    "original": src.name,
                    "max_dim": max_dim,
                    "mode": mode,
                    "item": item_meta,
                    "part": part,
                    "meta_file": meta_file,
                }
            )
    if limit and limit > 0:
        jobs = jobs[:limit]
    results: list[dict] = []
    if not jobs:
        return results
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_stage_one, job) for job in jobs]
            for fut in as_completed(futures):
                rec = fut.result()
                job = next(j for j in jobs if j["src"] == rec["src"])
                rec["batch"] = job["batch"]
                results.append(rec)
    else:
        for job in jobs:
            rec = _stage_one(job)
            rec["batch"] = job["batch"]
            results.append(rec)
    by_batch: dict[str, list[dict]] = {}
    for rec in results:
        by_batch.setdefault(rec["batch"], []).append(rec)
    for batch, recs in by_batch.items():
        batch_dir = daily_root / batch
        pairs_path = batch_dir / "pairs.csv"
        existing: dict[str, dict[str, str]] = {}
        if pairs_path.is_file():
            try:
                for row in csv.DictReader(pairs_path.read_text(encoding="utf-8").splitlines()):
                    if row.get("original"):
                        existing[row["original"]] = row
            except OSError:
                pass
        for rec in recs:
            src = Path(rec["src"])
            existing[src.name] = {
                "original": src.name,
                "cleaned": os.path.basename(rec["out"]) if rec.get("out") else "",
                "mode": rec.get("mode", ""),
                "status": rec.get("status", ""),
                "elapsed_s": str(rec.get("elapsed_s", "")),
                "error": rec.get("error", ""),
                "has_meta": "yes" if rec.get("has_meta") else "no",
                "partNumber": rec.get("partNumber", ""),
                "meta_file": rec.get("meta_file", ""),
                "meta_text_product": "yes" if rec.get("meta_text_product") else "no",
                "meta_hanger_apparel": "yes" if rec.get("meta_hanger_apparel") else "no",
            }
        fields = [
            "original",
            "cleaned",
            "mode",
            "status",
            "elapsed_s",
            "error",
            "has_meta",
            "partNumber",
            "meta_file",
            "meta_text_product",
            "meta_hanger_apparel",
        ]
        tmp = pairs_path.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields, lineterminator="\n")
            writer.writeheader()
            writer.writerows(sorted(existing.values(), key=lambda r: r["original"]))
        os.replace(tmp, pairs_path)
    return results


def _evaluate_batches(daily_root: Path, max_dim: int) -> list[dict]:
    results = []
    cache = ROOT / ".ai" / "harness" / "birthmark" / "maskcache"
    for batch_dir in sorted(daily_root.iterdir()):
        images_dir = batch_dir / "images"
        if not batch_dir.is_dir() or not images_dir.is_dir():
            continue
        if not any(p.suffix.lower() in IMAGE_SUFFIXES for p in images_dir.iterdir() if p.is_file()):
            continue
        out_dir = ROOT / ".ai" / "harness" / "birthmark" / f"daily-{batch_dir.name}"
        cmd = [
            sys.executable,
            str(EVALUATOR),
            "--dataset",
            str(images_dir),
            "--mode",
            "wash_heal",
            "--max-dim",
            str(max_dim),
            "--cache",
            str(cache),
            "--out",
            str(out_dir),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=24 * 3600)
        results.append(
            {
                "batch": batch_dir.name,
                "status": "ok" if proc.returncode == 0 else "error",
                "out": str(out_dir),
                "stdout_tail": proc.stdout[-1000:],
                "stderr_tail": proc.stderr[-1000:],
            }
        )
    return results


def _write_last_run(payload: dict) -> None:
    path = ROOT / "training" / "pipeline-last-run.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def cmd_status(args: argparse.Namespace) -> int:
    state = _load_state()
    incoming = Path(args.incoming)
    pending = []
    if incoming.is_dir():
        for z in sorted(incoming.glob("*.zip")):
            key = str(z.resolve())
            digest = _sha256(z)
            if state.get("zips", {}).get(key, {}).get("sha256") != digest:
                pending.append(z.name)
    daily = Path(args.daily)
    batches = []
    if daily.is_dir():
        for batch in sorted(daily.iterdir()):
            if not batch.is_dir():
                continue
            imgs = batch / "images"
            pairs = batch / "pairs.csv"
            n_pairs = 0
            if pairs.is_file():
                try:
                    n_pairs = sum(1 for _ in csv.DictReader(pairs.read_text(encoding="utf-8").splitlines()))
                except OSError:
                    pass
            batches.append(
                {
                    "batch": batch.name,
                    "images": sum(1 for p in imgs.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
                    if imgs.is_dir()
                    else 0,
                    "pairs": n_pairs,
                }
            )
    gold_path = Path(args.gold) / "manifest.json"
    gold = json.loads(gold_path.read_text(encoding="utf-8")) if gold_path.is_file() else {}
    payload = {
        "incoming": str(incoming),
        "pendingZips": pending,
        "dailyBatches": batches,
        "goldCount": gold.get("count", 0),
        "goldUnreviewed": sum(
            1 for r in csv.DictReader((Path(args.gold) / "manifest.csv").open(encoding="utf-8"))
            if r.get("review_state") == "unreviewed"
        )
        if (Path(args.gold) / "manifest.csv").is_file()
        else 0,
        "lastRun": state.get("last_run", ""),
        "statePath": str(STATE_PATH),
    }
    print(json.dumps(payload, indent=2))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    incoming = Path(args.incoming)
    daily_root = Path(args.daily)
    gold_dir = Path(args.gold)
    state = _load_state()
    daily_root.mkdir(parents=True, exist_ok=True)

    zip_results = []
    if incoming.is_dir():
        for z in sorted(incoming.glob("*.zip")):
            zip_results.append(_extract_zip(z, daily_root, state))
    drop_paths = list(args.drop or [])
    default_drop = Path(args.drop_dir) if args.drop_dir else DEFAULT_DROP
    if default_drop.is_dir():
        drop_paths.append(default_drop)
    drop_results = _ingest_drops(drop_paths, daily_root, state)

    gold_result = _rebuild_gold(daily_root, gold_dir)
    stage_results = []
    if args.stage:
        stage_results = _stage_batches(daily_root, args.workers, args.stage_dim, args.mode)
    eval_results = []
    if args.evaluate:
        eval_results = _evaluate_batches(daily_root, args.eval_dim)

    state["last_run"] = datetime.now().isoformat(timespec="seconds")
    _save_state(state)
    payload = {
        "at": state["last_run"],
        "zips": zip_results,
        "drops": drop_results,
        "gold": gold_result,
        "stage": {
            "processed": len(stage_results),
            "ok": sum(1 for r in stage_results if r.get("status") == "ok"),
            "error": sum(1 for r in stage_results if r.get("status") == "error"),
            "errors": [r for r in stage_results if r.get("status") == "error"][:10],
        }
        if args.stage
        else None,
        "evaluate": eval_results,
    }
    _write_last_run(payload)
    print(json.dumps(payload, indent=2))
    return 0


def cmd_stage(args: argparse.Namespace) -> int:
    """Stage pending pairs only (resumable, optional chunk limit for overnight runs)."""
    daily_root = Path(args.daily)
    daily_root.mkdir(parents=True, exist_ok=True)
    started = time.time()
    results = _stage_batches(
        daily_root,
        args.workers,
        args.stage_dim,
        args.mode,
        limit=args.limit,
    )
    payload = {
        "processed": len(results),
        "ok": sum(1 for r in results if r.get("status") == "ok"),
        "error": sum(1 for r in results if r.get("status") == "error"),
        "withMeta": sum(1 for r in results if r.get("has_meta")),
        "elapsed_s": round(time.time() - started, 1),
        "errors": [r for r in results if r.get("status") == "error"][:10],
    }
    print(json.dumps(payload, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Training data intake pipeline for Photo Pipeline.")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("run", "status"):
        p = sub.add_parser(name)
        p.add_argument("--incoming", default=str(DEFAULT_INCOMING))
        p.add_argument("--daily", default=str(DEFAULT_DAILY))
        p.add_argument("--gold", default=str(DEFAULT_GOLD))
        p.add_argument("--drop", action="append", default=[])
        p.add_argument("--drop-dir", default=str(DEFAULT_DROP))
        if name == "run":
            p.add_argument("--stage", action="store_true", help="render cleaned pairs (slow)")
            p.add_argument("--evaluate", action="store_true", help="run birth-mark evaluator on each batch")
            p.add_argument("--stage-dim", type=int, default=1600)
            p.add_argument("--eval-dim", type=int, default=900)
            p.add_argument("--workers", type=int, default=1)
            p.add_argument("--mode", default="wash_heal")
    p_stage = sub.add_parser("stage")
    p_stage.add_argument("--daily", default=str(DEFAULT_DAILY))
    p_stage.add_argument("--stage-dim", type=int, default=1600)
    p_stage.add_argument("--workers", type=int, default=1)
    p_stage.add_argument("--mode", default="wash_heal")
    p_stage.add_argument("--limit", type=int, default=0, help="max images to stage this invocation (0=all)")
    args = ap.parse_args()
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "stage":
        return cmd_stage(args)
    return cmd_run(args)


if __name__ == "__main__":
    raise SystemExit(main())
