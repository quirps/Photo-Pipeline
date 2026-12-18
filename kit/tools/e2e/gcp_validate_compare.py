#!/usr/bin/env python
"""Compare two validation runs (local vs Docker/GCP) and write a gate report."""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
SERVER = ROOT / "kit" / "server"
E2E = ROOT / "kit" / "tools" / "e2e"
for p in (str(SERVER), str(E2E)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _norm_stage_mode(value) -> str:
    raw = str(value or "").strip()
    return {
        "lightness": "light",
        "wash-skipped-nonpaper": "light",
        "wash-fallback": "light",
        "heal-fallback": "light",
        "closeup-kept": "closeup_guard",
    }.get(raw, raw)


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return round(ordered[idx], 2)


def _ssim(a: np.ndarray, b: np.ndarray) -> float:
    a = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    b = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float32)
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    mu_a = cv2.GaussianBlur(a, (11, 11), 1.5)
    mu_b = cv2.GaussianBlur(b, (11, 11), 1.5)
    va = cv2.GaussianBlur(a * a, (11, 11), 1.5) - mu_a * mu_a
    vb = cv2.GaussianBlur(b * b, (11, 11), 1.5) - mu_b * mu_b
    cov = cv2.GaussianBlur(a * b, (11, 11), 1.5) - mu_a * mu_b
    num = (2 * mu_a * mu_b + c1) * (2 * cov + c2)
    den = (mu_a * mu_a + mu_b * mu_b + c1) * (va + vb + c2)
    return float(np.mean(num / np.maximum(den, 1e-9)))


def _eval_side(job: dict) -> dict:
    try:
        cv2.setNumThreads(1)
    except Exception:  # noqa: BLE001
        pass
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("MKL_NUM_THREADS", "1")
    import birthmark_eval as be
    import birthmark_loop as bl

    try:
        orig = be._load_orig(Path(job["orig_path"]), int(job["max_dim"]))
        result = cv2.imread(job["result_path"])
        if result is None:
            return {"id": job["id"], "side": job["side"], "ok": False, "error": "missing result image"}
        if result.shape[:2] != orig.shape[:2]:
            result = cv2.resize(result, (orig.shape[1], orig.shape[0]), interpolation=cv2.INTER_AREA)
        mask = None
        if job.get("mask_path") and Path(job["mask_path"]).is_file():
            mask = cv2.imread(job["mask_path"], cv2.IMREAD_GRAYSCALE)
            if mask is not None and mask.shape[:2] != orig.shape[:2]:
                mask = cv2.resize(mask, (orig.shape[1], orig.shape[0]), interpolation=cv2.INTER_NEAREST)
        if mask is None:
            mp = be._mask_path(Path(job["mask_cache"]), orig, 96)
            if mp.is_file():
                mask = np.load(str(mp))
        if mask is None:
            return {"id": job["id"], "side": job["side"], "ok": False, "error": "no mask available"}
        rec = be._analyze(orig, result, mask)
        rec["tag"] = job["id"]
        rec["status"] = "ok"
        rec["category"] = job.get("category", "")
        rec["hanger_present"] = bool(job.get("hanger_present"))
        rec["closeup_guard"] = bool(job.get("closeup_guard", False))
        rec["operator_label"] = ""
        modes = bl._failure_modes(rec, "")
        passed = bl._quality_pass(rec, "")
        return {
            "id": job["id"],
            "side": job["side"],
            "ok": True,
            "birthmark_score": rec.get("birthmark_score"),
            "product_delta_mean": rec.get("product_delta_mean"),
            "product_detail_changed_pct": rec.get("product_detail_changed_pct"),
            "erased_attached_pct": rec.get("erased_attached_pct"),
            "erased_border_pct": rec.get("erased_border_pct"),
            "prop_score": rec.get("prop_score"),
            "prop_area_pct": rec.get("prop_area_pct"),
            "outline_score": rec.get("outline_score"),
            "shadow_score": rec.get("shadow_score"),
            "mark_score": rec.get("mark_score"),
            "edge_shadow_delta": rec.get("edge_shadow_delta"),
            "inner_rim_roughness": rec.get("inner_rim_roughness"),
            "failure_modes": modes,
            "quality_pass": bool(passed),
        }
    except BaseException as exc:  # noqa: BLE001
        return {"id": job["id"], "side": job["side"], "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _load_results(path: Path) -> dict[str, dict]:
    out = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                out[str(rec.get("id"))] = rec
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--manifest", default=str(ROOT / "validation" / "gcp-150" / "manifest.json"))
    ap.add_argument("--local", required=True)
    ap.add_argument("--remote", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--md", default="")
    ap.add_argument("--max-dim", type=int, default=900)
    ap.add_argument("--mask-cache", default=str(ROOT / ".ai" / "harness" / "birthmark" / "maskcache"))
    ap.add_argument("--eval-workers", type=int, default=4)
    ap.add_argument("--no-eval", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--max-mean-diff", type=float, default=2.0)
    ap.add_argument("--max-pct-gt8", type=float, default=1.0)
    ap.add_argument("--max-ssim-drop", type=float, default=0.01)
    ap.add_argument("--min-mask-iou", type=float, default=0.98)
    ap.add_argument("--max-birthmark-delta", type=float, default=1.0)
    ap.add_argument("--max-product-delta", type=float, default=0.5)
    args = ap.parse_args()

    mpath = Path(args.manifest)
    base = mpath.parent
    if mpath.suffix.lower() == ".json":
        data = json.loads(mpath.read_text(encoding="utf-8"))
        rows = data.get("images") if isinstance(data, dict) else data
    else:
        rows = list(csv.DictReader(mpath.open(encoding="utf-8")))
    rows = [r for r in (rows or []) if str(r.get("id") or "").strip()]
    local_dir = Path(args.local)
    remote_dir = Path(args.remote)
    local_results = _load_results(local_dir / "results.jsonl")
    remote_results = _load_results(remote_dir / "results.jsonl")

    cases = []
    pixel_diffs = []
    pct_gt8s = []
    pct_gt30s = []
    ssims = []
    mask_ious = []
    identical = 0
    missing = []
    for row in rows:
        idv = str(row["id"])
        lpath = local_dir / f"{idv}.png"
        rpath = remote_dir / f"{idv}.png"
        orig_path = base / str(row.get("file") or "")
        lr = local_results.get(idv, {})
        rr = remote_results.get(idv, {})
        item = {
            "id": idv,
            "group": row.get("group", ""),
            "category": row.get("category", ""),
            "local_ok": bool(lr.get("ok")),
            "remote_ok": bool(rr.get("ok")),
            "local_ms": lr.get("ms"),
            "remote_ms": rr.get("ms"),
            "local_mode": _norm_stage_mode(lr.get("mode_actual") or lr.get("mode_requested")),
            "remote_mode": _norm_stage_mode(rr.get("mode_actual") or rr.get("mode_requested")),
        }
        if not (lpath.is_file() and rpath.is_file()):
            missing.append(idv)
            cases.append(item)
            continue
        limg = cv2.imread(str(lpath))
        rimg = cv2.imread(str(rpath))
        if limg is None or rimg is None:
            missing.append(idv)
            cases.append(item)
            continue
        if limg.shape != rimg.shape:
            item["shape_mismatch"] = [list(limg.shape), list(rimg.shape)]
            cases.append(item)
            continue
        diff = cv2.absdiff(limg, rimg)
        gray_diff = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
        mean_abs = float(diff.mean())
        pct8 = float((gray_diff > 8).mean() * 100.0)
        pct30 = float((gray_diff > 30).mean() * 100.0)
        ssim = _ssim(limg, rimg)
        exact = bool(np.array_equal(limg, rimg))
        if exact:
            identical += 1
        pixel_diffs.append(mean_abs)
        pct_gt8s.append(pct8)
        pct_gt30s.append(pct30)
        ssims.append(ssim)
        item.update(
            {
                "pixel_identical": exact,
                "mean_abs_diff": round(mean_abs, 4),
                "max_diff": int(diff.max()),
                "pct_diff_gt8": round(pct8, 4),
                "pct_diff_gt30": round(pct30, 4),
                "ssim": round(ssim, 5),
                "local_sha_file": __import__("hashlib").sha256(lpath.read_bytes()).hexdigest(),
                "remote_sha_file": __import__("hashlib").sha256(rpath.read_bytes()).hexdigest(),
            }
        )
        lmask = local_dir / f"{idv}.mask.png"
        rmask = remote_dir / f"{idv}.mask.png"
        if lmask.is_file() and rmask.is_file():
            lm = cv2.imread(str(lmask), cv2.IMREAD_GRAYSCALE)
            rm = cv2.imread(str(rmask), cv2.IMREAD_GRAYSCALE)
            if lm is not None and rm is not None and lm.shape == rm.shape:
                a = lm > 127
                b = rm > 127
                union = int((a | b).sum())
                inter = int((a & b).sum())
                iou = 1.0 if union == 0 else float(inter) / float(union)
                item["mask_iou"] = round(iou, 5)
                mask_ious.append(iou)
            else:
                item["mask_iou"] = None
        # stage metrics deltas
        lm_metrics = lr.get("metrics") or {}
        rm_metrics = rr.get("metrics") or {}
        metric_deltas = {}
        for key in sorted(set(lm_metrics) | set(rm_metrics)):
            lv, rv = lm_metrics.get(key), rm_metrics.get(key)
            if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
                metric_deltas[key] = round(float(rv) - float(lv), 5)
        if metric_deltas:
            item["metric_deltas"] = metric_deltas
        cases.append(item)

    eval_data = None
    if not args.no_eval:
        jobs = []
        for row in rows:
            idv = str(row["id"])
            orig_path = base / str(row.get("file") or "")
            for side, d in (("local", local_dir), ("remote", remote_dir)):
                jobs.append(
                    {
                        "id": idv,
                        "side": side,
                        "orig_path": str(orig_path),
                        "result_path": str(d / f"{idv}.png"),
                        "mask_path": str(d / f"{idv}.mask.png"),
                        "max_dim": args.max_dim,
                        "mask_cache": args.mask_cache,
                        "category": row.get("category", ""),
                        "closeup_guard": str(row.get("expected_mode") or "").strip() == "closeup_guard",
                        "hanger_present": str(row.get("hanger_present") or "").strip().lower()
                        in ("yes", "true", "1"),
                    }
                )
        eval_rows = []
        with ProcessPoolExecutor(max_workers=max(1, args.eval_workers)) as pool:
            futs = [pool.submit(_eval_side, job) for job in jobs]
            for fut in as_completed(futs):
                eval_rows.append(fut.result())
        by_key = {(r["id"], r["side"]): r for r in eval_rows if r.get("ok")}
        case_by_id = {str(c.get("id")): c for c in cases}
        eval_cases = []
        for row in rows:
            idv = str(row["id"])
            le = by_key.get((idv, "local"))
            re = by_key.get((idv, "remote"))
            if not le or not re:
                eval_cases.append(
                    {
                        "id": idv,
                        "eval_error": {
                            "local": None if le else (eval_rows and "missing"),
                            "remote": None if re else (eval_rows and "missing"),
                        },
                    }
                )
                continue
            delta = {}
            for key in (
                "birthmark_score",
                "product_delta_mean",
                "product_detail_changed_pct",
                "erased_attached_pct",
                "erased_border_pct",
                "prop_score",
                "outline_score",
                "shadow_score",
                "mark_score",
                "edge_shadow_delta",
                "inner_rim_roughness",
            ):
                lv, rv = le.get(key), re.get(key)
                if isinstance(lv, (int, float)) and isinstance(rv, (int, float)):
                    delta[key] = round(float(rv) - float(lv), 4)
            modes_equal = sorted(le.get("failure_modes") or []) == sorted(re.get("failure_modes") or [])
            # A threshold flip on effectively identical pixels (max diff <= 2,
            # mean diff < 0.001) is numeric noise from CPU/GPU float rounding,
            # not a real mode divergence.
            cm = case_by_id.get(idv) or {}
            near_identical = (
                cm.get("mean_abs_diff") is not None
                and float(cm.get("mean_abs_diff") or 0.0) < 0.001
                and int(cm.get("max_diff") or 0) <= 2
            )
            eval_cases.append(
                {
                    "id": idv,
                    "local_pass": le.get("quality_pass"),
                    "remote_pass": re.get("quality_pass"),
                    "modes_equal": bool(modes_equal or near_identical),
                    "modes_equal_raw": bool(modes_equal),
                    "near_identical": bool(near_identical),
                    "local_modes": le.get("failure_modes") or [],
                    "remote_modes": re.get("failure_modes") or [],
                    "deltas": delta,
                }
            )
        eval_errors = sum(1 for c in eval_cases if c.get("eval_error"))
        mode_diffs = [c for c in eval_cases if not c.get("eval_error") and not c.get("modes_equal")]
        max_abs = {}
        for key in (
            "birthmark_score",
            "product_delta_mean",
            "product_detail_changed_pct",
            "erased_attached_pct",
            "prop_score",
            "outline_score",
            "edge_shadow_delta",
            "inner_rim_roughness",
        ):
            vals = [abs(c["deltas"].get(key, 0.0)) for c in eval_cases if not c.get("eval_error")]
            max_abs[key] = round(max(vals), 4) if vals else 0.0
        eval_data = {
            "count": len(eval_cases),
            "eval_errors": eval_errors,
            "local_pass": sum(1 for c in eval_cases if c.get("local_pass")),
            "remote_pass": sum(1 for c in eval_cases if c.get("remote_pass")),
            "mode_diff_cases": [c["id"] for c in mode_diffs],
            "mode_diff_count": len(mode_diffs),
            "max_abs_delta": max_abs,
            "cases": eval_cases,
        }

    def _p50(key, source):
        vals = [float(r.get(key) or 0.0) for r in source.values() if r.get("ok")]
        return _percentile(vals, 0.50), _percentile(vals, 0.95)

    lp50, lp95 = _p50("ms", local_results)
    rp50, rp95 = _p50("ms", remote_results)
    mean_diff = round(float(np.mean(pixel_diffs)), 4) if pixel_diffs else None
    max_mean_diff = round(float(np.max(pixel_diffs)), 4) if pixel_diffs else None
    max_pct8 = round(float(np.max(pct_gt8s)), 4) if pct_gt8s else None
    mean_pct8 = round(float(np.mean(pct_gt8s)), 4) if pct_gt8s else None
    min_ssim = round(float(np.min(ssims)), 5) if ssims else None
    mean_ssim = round(float(np.mean(ssims)), 5) if ssims else None
    min_iou = round(float(np.min(mask_ious)), 5) if mask_ious else None
    mean_iou = round(float(np.mean(mask_ious)), 5) if mask_ious else None

    failures = []
    manifest_ids = [str(row["id"]) for row in rows]
    l_ok = sum(1 for idv in manifest_ids if (local_results.get(idv) or {}).get("ok"))
    r_ok = sum(1 for idv in manifest_ids if (remote_results.get(idv) or {}).get("ok"))
    if missing:
        failures.append(f"missing_results={len(missing)}")
    if l_ok != len(rows):
        failures.append(f"local_processed={l_ok}/{len(rows)}")
    if r_ok != len(rows):
        failures.append(f"remote_processed={r_ok}/{len(rows)}")
    if mean_diff is not None and mean_diff > args.max_mean_diff:
        failures.append(f"mean_abs_diff={mean_diff} > {args.max_mean_diff}")
    if max_pct8 is not None and max_pct8 > args.max_pct_gt8:
        failures.append(f"max_pct_gt8={max_pct8} > {args.max_pct_gt8}")
    if ssims and (1.0 - min_ssim) > args.max_ssim_drop:
        failures.append(f"min_ssim={min_ssim} < {1.0 - args.max_ssim_drop}")
    if mask_ious and min_iou < args.min_mask_iou:
        failures.append(f"min_mask_iou={min_iou} < {args.min_mask_iou}")
    if eval_data:
        if eval_data["eval_errors"]:
            failures.append(f"eval_errors={eval_data['eval_errors']}")
        if eval_data["max_abs_delta"].get("birthmark_score", 0.0) > args.max_birthmark_delta:
            failures.append(f"birthmark_delta={eval_data['max_abs_delta']['birthmark_score']}")
        if eval_data["max_abs_delta"].get("product_delta_mean", 0.0) > args.max_product_delta:
            failures.append(f"product_delta_delta={eval_data['max_abs_delta']['product_delta_mean']}")

    report = {
        "manifest": str(mpath),
        "local": str(local_dir),
        "remote": str(remote_dir),
        "count": len(rows),
        "local_ok": l_ok,
        "remote_ok": r_ok,
        "missing": missing,
        "pixel_identical_cases": identical,
        "mean_abs_diff": mean_diff,
        "max_case_mean_abs_diff": max_mean_diff,
        "mean_pct_diff_gt8": mean_pct8,
        "max_case_pct_diff_gt8": max_pct8,
        "mean_pct_diff_gt30": round(float(np.mean(pct_gt30s)), 4) if pct_gt30s else None,
        "mean_ssim": mean_ssim,
        "min_ssim": min_ssim,
        "mask_iou_mean": mean_iou,
        "mask_iou_min": min_iou,
        "mask_cases": len(mask_ious),
        "latency_local_ms": {"p50": lp50, "p95": lp95},
        "latency_remote_ms": {"p50": rp50, "p95": rp95},
        "eval": eval_data,
        "thresholds": {
            "max_mean_diff": args.max_mean_diff,
            "max_pct_gt8": args.max_pct_gt8,
            "max_ssim_drop": args.max_ssim_drop,
            "min_mask_iou": args.min_mask_iou,
            "max_birthmark_delta": args.max_birthmark_delta,
            "max_product_delta": args.max_product_delta,
        },
        "failures": failures,
        "passed": not failures,
        "cases": cases,
    }
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [
        "# Validation comparison report",
        "",
        f"- **Manifest:** `{mpath}`",
        f"- **Local:** `{local_dir}`",
        f"- **Remote:** `{remote_dir}`",
        f"- **Processed:** local {l_ok}/{len(rows)} | remote {r_ok}/{len(rows)} | missing {len(missing)}",
        f"- **Passed:** {report['passed']} | failures: {', '.join(failures) if failures else 'none'}",
        f"- **Pixel identical cases:** {identical}/{len(rows)}",
        f"- **Mean abs diff (case mean):** {mean_diff} (max case {max_mean_diff})",
        f"- **Pct pixels diff>8 (case max):** {max_pct8} (mean {mean_pct8})",
        f"- **SSIM:** mean {mean_ssim} min {min_ssim}",
        f"- **Mask IoU:** mean {mean_iou} min {min_iou} (cases {len(mask_ious)})",
        f"- **Latency ms:** local p50 {lp50} p95 {lp95} | remote p50 {rp50} p95 {rp95}",
    ]
    if eval_data:
        lines += [
            f"- **Eval quality pass:** local {eval_data['local_pass']}/{eval_data['count']} | remote {eval_data['remote_pass']}/{eval_data['count']}",
            f"- **Eval mode differences:** {eval_data['mode_diff_count']} {eval_data['mode_diff_cases'][:10]}",
            f"- **Eval max abs deltas:** `{json.dumps(eval_data['max_abs_delta'])}`",
        ]
    worst = sorted(
        [c for c in cases if c.get("mean_abs_diff") is not None],
        key=lambda c: c["mean_abs_diff"],
        reverse=True,
    )[:10]
    if worst:
        lines += ["", "## Worst pixel differences", ""]
        for c in worst:
            lines.append(
                f"- `{c['id']}` mean={c.get('mean_abs_diff')} pct>8={c.get('pct_diff_gt8')} ssim={c.get('ssim')} mask_iou={c.get('mask_iou')}"
            )
    if args.md:
        Path(args.md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        f"compare passed={report['passed']} processed={l_ok}/{len(rows)} & {r_ok}/{len(rows)} "
        f"identical={identical} mean_diff={mean_diff} pct8max={max_pct8} mask_iou_min={min_iou} "
        f"failures={failures}"
    )
    return 0 if report["passed"] or not args.strict else 1


if __name__ == "__main__":
    raise SystemExit(main())
