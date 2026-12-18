#!/usr/bin/env python
"""Run the frozen validation set through local stage or an HTTP stage service."""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import os
import sys
import time
import urllib.request
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "kit" / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

MODES = ("wash_heal", "heal", "wash", "clean", "light", "glass", "closeup_guard")


def _resize_maxdim(image, max_dim: int):
    import cv2

    h, w = image.shape[:2]
    longest = max(h, w)
    if max_dim > 0 and longest > max_dim:
        scale = max_dim / float(longest)
        image = cv2.resize(
            image,
            (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    return image


def _load_manifest(path: Path) -> list[dict]:
    base = path.parent
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data.get("images") if isinstance(data, dict) else data
    else:
        rows = list(csv.DictReader(path.open(encoding="utf-8")))
    out = []
    for row in rows or []:
        rec = dict(row)
        idv = str(rec.get("id") or "").strip()
        if not idv:
            continue
        mode = str(rec.get("expected_mode") or "wash_heal").strip()
        if mode not in MODES:
            mode = "wash_heal"
        glass = str(rec.get("glass") or "").strip().lower() in ("yes", "true", "1")
        rec["id"] = idv
        rec["orig_path"] = str((base / str(rec.get("file") or "")).resolve())
        rec["mode"] = mode
        rec["glass"] = glass
        meta = rec.get("item_meta")
        if not isinstance(meta, dict) and isinstance(rec.get("item"), dict):
            meta = rec["item"]
        if isinstance(meta, dict) and meta:
            rec["item_meta"] = meta
        out.append(rec)
    return out


def _fit_expected_mode(rec: dict, override: str = "") -> tuple[str, bool]:
    mode = override if override in MODES else rec.get("mode", "wash_heal")
    if mode not in MODES:
        mode = "wash_heal"
    return mode, bool(rec.get("glass"))


def _run_local(job: dict) -> dict:
    os.environ["PIPELINE_MASK_CACHE"] = job["mask_cache"]
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    import cv2
    import numpy as np

    try:
        cv2.setNumThreads(1)
    except Exception:  # noqa: BLE001
        pass
    if str(SERVER) not in sys.path:
        sys.path.insert(0, str(SERVER))
    import cleanup  # noqa: F401
    import stage

    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    image = cv2.imread(job["orig_path"], cv2.IMREAD_COLOR)
    if image is None:
        return {"id": job["id"], "ok": False, "error": "cannot decode source image"}
    image = _resize_maxdim(image, int(job["max_dim"]))
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        return {"id": job["id"], "ok": False, "error": "cannot encode input png"}
    image = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    mode = job["mode"]
    glass = bool(job.get("glass"))
    cleanup.SOFT_ALPHA = None
    started = time.time()
    try:
        if mode == "wash_heal":
            res = stage.wash_heal_stage(image, glass=glass, item_meta={"part": job["id"]})
        elif mode == "closeup_guard":
            res = stage.closeup_guard_stage(image, reason="manifest expected closeup_guard")
        elif mode == "heal":
            res = stage.heal_stage(image, glass=glass)
        elif mode == "wash":
            res = stage.wash_stage(image, glass=glass, item_meta={"part": job["id"]})
        elif mode == "clean":
            res = stage.clean_stage(image)
        elif mode == "light":
            res = stage.lightness_stage(image)
        else:
            res = stage.glass_stage(image)
        elapsed_ms = round((time.time() - started) * 1000.0, 1)
        cleaned = res["cleaned"]
        out_img = out_dir / f"{job['id']}.png"
        cv2.imwrite(str(out_img), cleaned)
        mask_file = None
        soft = getattr(cleanup, "SOFT_ALPHA", None)
        if soft is not None:
            try:
                mask_file = out_dir / f"{job['id']}.mask.png"
                cv2.imwrite(str(mask_file), soft)
            except Exception:  # noqa: BLE001
                mask_file = None
        metrics = res.get("metrics") or {}
        params = res.get("params") or {}
        lasso_info = res.get("lasso_info") or {}
        if params.get("closeup_guard") or lasso_info.get("closeup_guard"):
            actual = "closeup_guard"
        else:
            actual = str(lasso_info.get("mode") or params.get("mode") or mode)
        return {
            "id": job["id"],
            "ok": True,
            "mode_requested": mode,
            "mode_actual": actual,
            "ms": elapsed_ms,
            "image": str(out_img),
            "mask": str(mask_file) if mask_file else "",
            "sha256": hashlib.sha256(cleaned.tobytes()).hexdigest(),
            "metrics": {
                k: metrics.get(k)
                for k in (
                    "changed_fraction",
                    "object_mask_coverage",
                    "wash_guard_rescued_pixels",
                    "wash_guard_rescued_fraction",
                    "hanger_protected_pixels",
                    "product_restored_pixels",
                    "lightness_before_mean",
                    "lightness_after_mean",
                )
            },
        }
    except BaseException as exc:  # noqa: BLE001
        return {"id": job["id"], "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _multipart(fields: dict, file_field: str, filename: str, file_bytes: bytes):
    boundary = "----pp" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        )
    parts.append(
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
            f"filename=\"{filename}\"\r\nContent-Type: image/png\r\n\r\n"
        ).encode()
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return boundary, b"".join(parts)


def _run_http(job: dict) -> dict:
    import cv2

    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        image = cv2.imread(job["orig_path"], cv2.IMREAD_COLOR)
        if image is None:
            return {"id": job["id"], "ok": False, "error": "cannot decode source image"}
        image = _resize_maxdim(image, int(job["max_dim"]))
        ok, buf = cv2.imencode(".png", image)
        if not ok:
            return {"id": job["id"], "ok": False, "error": "cannot encode input png"}
        meta = job.get("item_meta") if isinstance(job.get("item_meta"), dict) else {}
        fields = {
            "mode": job["mode"],
            "glass": "1" if job.get("glass") else "0",
            "fast": "1",
            "transparent": "0",
            "include_mask": "1",
            "part": str(job.get("part") or job["id"]),
            "title": str(meta.get("title") or ""),
            "condition": str(meta.get("condition") or meta.get("conditionDescription") or ""),
            "description": str(meta.get("description") or meta.get("shortDescription") or ""),
            "message": "",
            "item_meta": json.dumps(meta, ensure_ascii=False) if meta else "",
        }
        boundary, body = _multipart(fields, "file", f"{job['id']}.png", buf.tobytes())
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        if job.get("token"):
            headers["X-Stage-Token"] = job["token"]
        req = urllib.request.Request(job["url"].rstrip("/") + "/stage", data=body, headers=headers)
        started = time.time()
        with urllib.request.urlopen(req, timeout=float(job.get("timeout", 300))) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        elapsed_ms = round((time.time() - started) * 1000.0, 1)
        if "image" not in payload:
            return {"id": job["id"], "ok": False, "error": f"no image in response: {str(payload)[:300]}"}
        cleaned_bytes = base64.b64decode(payload["image"])
        out_img = out_dir / f"{job['id']}.png"
        out_img.write_bytes(cleaned_bytes)
        mask_file = None
        if payload.get("mask"):
            mask_bytes = base64.b64decode(payload["mask"])
            mask_file = out_dir / f"{job['id']}.mask.png"
            mask_file.write_bytes(mask_bytes)
        metrics = payload.get("metrics") or {}
        actual = str(payload.get("mode") or job["mode"])
        return {
            "id": job["id"],
            "ok": True,
            "mode_requested": job["mode"],
            "mode_actual": actual,
            "ms": float(payload.get("ms") or 0.0),
            "elapsed_ms": elapsed_ms,
            "image": str(out_img),
            "mask": str(mask_file) if mask_file else "",
            "sha256": hashlib.sha256(cleaned_bytes).hexdigest(),
            "metrics": {
                k: metrics.get(k)
                for k in (
                    "changed_fraction",
                    "object_mask_coverage",
                    "wash_guard_rescued_pixels",
                    "wash_guard_rescued_fraction",
                    "hanger_protected_pixels",
                    "product_restored_pixels",
                    "lightness_before_mean",
                    "lightness_after_mean",
                )
            },
            "url": job["url"],
        }
    except BaseException as exc:  # noqa: BLE001
        return {"id": job["id"], "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", default=str(ROOT / "validation" / "gcp-150" / "manifest.json"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--base-url", default="", help="HTTP stage service URL (comma-separated for replicas)")
    ap.add_argument("--token", default=os.environ.get("STAGE_TOKEN", ""))
    ap.add_argument("--mode", default="", help="override expected_mode for every image")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--max-dim", type=int, default=900)
    ap.add_argument("--mask-cache", default=str(ROOT / ".ai" / "harness" / "birthmark" / "maskcache"))
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", default="", help="comma-separated ids")
    args = ap.parse_args()

    records = _load_manifest(Path(args.manifest))
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        records = [r for r in records if r["id"] in wanted]
    if args.limit > 0:
        records = records[: args.limit]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    urls = [u.strip() for u in args.base_url.split(",") if u.strip()]
    jobs = []
    for idx, rec in enumerate(records):
        mode, glass = _fit_expected_mode(rec, args.mode)
        job = {
            "id": rec["id"],
            "orig_path": rec["orig_path"],
            "out_dir": str(out_dir),
            "mode": mode,
            "glass": glass,
            "max_dim": args.max_dim,
            "mask_cache": args.mask_cache,
            "token": args.token,
            "timeout": args.timeout,
        }
        if isinstance(rec.get("item_meta"), dict) and rec["item_meta"]:
            job["item_meta"] = rec["item_meta"]
            job["part"] = str(rec.get("partNumber") or rec["id"])
        if urls:
            job["url"] = urls[idx % len(urls)]
        jobs.append(job)

    started = time.time()
    results = []
    errors = 0
    done = 0
    if urls:
        workers = max(1, args.workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_run_http, job) for job in jobs]
            for fut in as_completed(futs):
                rec = fut.result()
                results.append(rec)
                done += 1
                if not rec.get("ok"):
                    errors += 1
                if done % 10 == 0 or done == len(jobs):
                    el = int(time.time() - started)
                    print(f"[+{el}s] {done}/{len(jobs)} ok={done-errors} errors={errors} last={rec.get('id')} ok={rec.get('ok')}", flush=True)
    else:
        workers = max(1, args.workers)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_run_local, job) for job in jobs]
            for fut in as_completed(futs):
                rec = fut.result()
                results.append(rec)
                done += 1
                if not rec.get("ok"):
                    errors += 1
                if done % 10 == 0 or done == len(jobs):
                    el = int(time.time() - started)
                    print(f"[+{el}s] {done}/{len(jobs)} ok={done-errors} errors={errors} last={rec.get('id')} ok={rec.get('ok')}", flush=True)

    results.sort(key=lambda r: r["id"])
    result_path = out_dir / "results.jsonl"
    with result_path.open("w", encoding="utf-8") as fh:
        for rec in results:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    times = sorted(float(r.get("ms") or 0.0) for r in results if r.get("ok"))

    def pct(values, q):
        if not values:
            return 0.0
        idx = min(len(values) - 1, max(0, int(round((len(values) - 1) * q))))
        return round(values[idx], 1)

    summary = {
        "manifest": str(args.manifest),
        "out": str(out_dir),
        "target": "http" if urls else "local",
        "urls": urls,
        "count": len(results),
        "ok": len(results) - errors,
        "errors": errors,
        "elapsed_s": round(time.time() - started, 1),
        "ms_p50": pct(times, 0.50),
        "ms_p95": pct(times, 0.95),
        "errors_detail": [{"id": r["id"], "error": r.get("error")} for r in results if not r.get("ok")],
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"summary ok={summary['ok']}/{summary['count']} errors={errors} p50={summary['ms_p50']}ms p95={summary['ms_p95']}ms saved={result_path}", flush=True)
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
