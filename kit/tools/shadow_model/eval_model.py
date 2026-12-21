"""Small held-out real test for the shadow matte model.

Runs the held-out golden shadow cases through wash_heal_stage twice (baseline
vs PIPELINE_SHADOW_MODEL=1), evaluates both with the standard birthmark/shadow
evaluator, and writes per-case metrics + images for the review report.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "kit" / "server"))
sys.path.insert(0, str(ROOT / "kit" / "tools" / "e2e"))

MASK_CACHE = ROOT / ".ai" / "harness" / "birthmark" / "maskcache"
GOLDEN_DIR = ROOT / ".ai" / "harness" / "birthmark" / "sets" / "shadow-golden-2026-12-19"


def _f(row: dict, key: str) -> float:
    try:
        return float(row.get(key) or 0.0)
    except Exception:
        return 0.0


def select_cases(rows: list[dict], limit: int) -> list[dict]:
    fails = [r for r in rows if str(r.get("auto_shadow_label") or "") != "pass"]
    fails.sort(key=lambda r: (r.get("operator_label") == "fail", _f(r, "auto_rim_score")), reverse=True)
    passes = [r for r in rows if str(r.get("auto_shadow_label") or "") == "pass"]
    passes.sort(key=lambda r: _f(r, "auto_rim_score"))
    chosen: list[dict] = []
    chosen_ids: set[str] = set()

    def add(row: dict) -> None:
        rid = str(row.get("id"))
        if rid not in chosen_ids and len(chosen) < limit:
            chosen.append(row)
            chosen_ids.add(rid)

    n_top = min(12, limit // 3)
    for row in fails[:n_top]:
        add(row)
    controls = passes[:: max(1, len(passes) // 8)][:8]
    for row in controls:
        add(row)
    rest = [r for r in sorted(rows, key=lambda r: _f(r, "auto_rim_score"), reverse=True) if str(r.get("id")) not in chosen_ids]
    mid_want = max(0, limit - len(chosen))
    if mid_want and rest:
        step = max(1, len(rest) // mid_want)
        for row in rest[::step][:mid_want]:
            add(row)
    chosen.sort(key=lambda r: _f(r, "auto_rim_score"), reverse=True)
    return chosen


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--golden-dir", default=str(GOLDEN_DIR))
    ap.add_argument("--model", default=str(ROOT / ".ai" / "harness" / "shadow-matte-2026-12-20" / "train" / "best.pt"))
    ap.add_argument("--out", default=str(ROOT / ".ai" / "harness" / "shadow-matte-2026-12-20" / "test"))
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--max-dim", type=int, default=900)
    ap.add_argument("--threshold", type=float, default=None)
    ap.add_argument("--band-pct", type=float, default=None)
    ap.add_argument("--max-peel", type=float, default=None)
    args = ap.parse_args()

    import birthmark_eval as be
    import birthmark_loop as bl
    import stage
    from cleanup import _rembg_mask as raw_rembg
    from shadow_model import shadow_prob_map

    golden_dir = Path(args.golden_dir)
    out_dir = Path(args.out)
    for sub in ("orig", "base", "model"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)
    rows = list(csv.DictReader((golden_dir / "manifest.csv").open(encoding="utf-8")))
    selected = select_cases(rows, args.limit)
    print(f"[test] golden rows={len(rows)} selected={len(selected)} model={args.model}", flush=True)

    def cached_rembg_factory():
        holder: dict[tuple, np.ndarray] = {}

        def cached_rembg(image, threshold=127, _cache=holder):
            key = (image.shape, threshold)
            if key in _cache:
                return _cache[key]
            p = be._mask_path(MASK_CACHE, image, threshold)
            if p.is_file():
                arr = np.load(str(p))
            else:
                arr = raw_rembg(image, threshold)
                try:
                    np.save(str(p), arr)
                except OSError:
                    pass
            _cache[key] = arr
            return arr

        return cached_rembg

    def run_stage(orig, glass, closeup_info):
        stage._rembg_mask = cached_rembg_factory()
        t0 = time.time()
        if closeup_info.get("closeup"):
            result = stage.closeup_guard_stage(
                orig, reason=closeup_info.get("reason") or "close-up"
            )
        else:
            result = stage.wash_heal_stage(orig, glass=glass)
        return result, time.time() - t0

    def evaluate(row, tag, orig, cleaned, base_metrics, closeup_guard):
        mask96 = stage._rembg_mask(orig, 96)
        metrics = be._analyze(orig, cleaned, mask96, shadow_mode="off")
        rec = {
            "tag": tag,
            "id": tag,
            "operator_label": row.get("operator_label", ""),
            "operator_note": row.get("operator_note", ""),
            "review_state": row.get("review_state", ""),
            "category": row.get("category", ""),
            "closeup_guard": bool(closeup_guard),
            "fallback": False,
            **metrics,
            **base_metrics,
        }
        rec["status"] = "ok"
        rec["pass"] = bool(bl._quality_pass(rec, ""))
        rec["modes"] = bl._failure_modes(rec, "")
        return rec

    base_recs = []
    model_recs = []
    inf_times = []
    t_all = time.time()
    for idx, row in enumerate(selected, 1):
        rid = str(row.get("id"))
        img_path = golden_dir / (row.get("gold_path") or row.get("source_path") or "")
        orig = be._load_orig(img_path, args.max_dim)
        glass = str(row.get("glass") or "").strip().lower() in ("yes", "1", "true")
        closeup_info = stage.classify_closeup(orig)
        closeup_guard = bool(closeup_info.get("closeup"))

        os.environ["PIPELINE_SHADOW_MODEL"] = "0"
        base_res, base_s = run_stage(orig, glass, closeup_info)
        base_cleaned = base_res["cleaned"]
        os.environ["PIPELINE_SHADOW_MODEL"] = "1"
        os.environ["PIPELINE_SHADOW_MODEL_PATH"] = str(args.model)
        if args.threshold is not None:
            os.environ["PIPELINE_SHADOW_MODEL_THRESHOLD"] = str(args.threshold)
        if args.band_pct is not None:
            os.environ["PIPELINE_SHADOW_MODEL_BAND_PCT"] = str(args.band_pct)
        if args.max_peel is not None:
            os.environ["PIPELINE_SHADOW_MODEL_MAX_PEEL"] = str(args.max_peel)
        model_res, model_s = run_stage(orig, glass, closeup_info)
        model_cleaned = model_res["cleaned"]
        os.environ["PIPELINE_SHADOW_MODEL"] = "0"

        cv2.imwrite(str(out_dir / "orig" / f"{rid}.jpg"), orig, [cv2.IMWRITE_JPEG_QUALITY, 92])
        cv2.imwrite(str(out_dir / "base" / f"{rid}.jpg"), base_cleaned, [cv2.IMWRITE_JPEG_QUALITY, 92])
        cv2.imwrite(str(out_dir / "model" / f"{rid}.jpg"), model_cleaned, [cv2.IMWRITE_JPEG_QUALITY, 92])

        brec = evaluate(row, rid, orig, base_cleaned, base_res.get("metrics") or {}, closeup_guard)
        brec["elapsed_s"] = round(base_s, 2)
        mrec = evaluate(row, rid, orig, model_cleaned, model_res.get("metrics") or {}, closeup_guard)
        mrec["elapsed_s"] = round(model_s, 2)
        mrec["shadow_model"] = (model_res.get("params") or {}).get("shadow_model")
        base_recs.append(brec)
        model_recs.append(mrec)
        print(
            f"[test {idx}/{len(selected)} +{int(time.time() - t_all)}s] {rid} "
            f"rim {brec.get('rim_shadow_score'):.2f}->{mrec.get('rim_shadow_score'):.2f} "
            f"base={','.join(brec['modes'])} model={','.join(mrec['modes'])} "
            f"peel={((mrec.get('shadow_model') or {}).get('peeled_pixels', 0))} "
            f"t={model_s:.1f}s",
            flush=True,
        )

    # quick inference timing on one image
    if selected:
        row = selected[0]
        orig = be._load_orig(golden_dir / (row.get("gold_path") or row.get("source_path") or ""), args.max_dim)
        for _ in range(2):
            t0 = time.time()
            shadow_prob_map(orig, path=args.model)
            inf_times.append(round(time.time() - t0, 3))

    def summarize(recs):
        n = len(recs)
        rim = [float(r.get("rim_shadow_score") or 0.0) for r in recs]
        shadow_fail = [r for r in recs if "shadow_residue" in (r.get("modes") or [])]
        damage = [r for r in recs if "product_damage" in (r.get("modes") or [])]
        return {
            "n": n,
            "pass": sum(1 for r in recs if r.get("pass")),
            "shadow_residue": len(shadow_fail),
            "product_damage": len(damage),
            "rim_mean": round(float(np.mean(rim)) if rim else 0.0, 3),
            "rim_median": round(float(np.median(rim)) if rim else 0.0, 3),
            "rim_p90": round(float(np.percentile(rim, 90)) if rim else 0.0, 3),
        }

    base_sum = summarize(base_recs)
    model_sum = summarize(model_recs)
    base_shadow_ids = {r["tag"] for r in base_recs if "shadow_residue" in (r.get("modes") or [])}
    model_shadow_ids = {r["tag"] for r in model_recs if "shadow_residue" in (r.get("modes") or [])}
    cleaned_ids = base_shadow_ids - model_shadow_ids
    new_shadow_ids = model_shadow_ids - base_shadow_ids
    base_pass_ids = {r["tag"] for r in base_recs if r.get("pass")}
    model_pass_ids = {r["tag"] for r in model_recs if r.get("pass")}
    control_regressions = sorted(base_pass_ids - model_pass_ids)
    base_damage_ids = {r["tag"] for r in base_recs if "product_damage" in (r.get("modes") or [])}
    new_damage_ids = sorted(
        {r["tag"] for r in model_recs if "product_damage" in (r.get("modes") or [])} - base_damage_ids
    )
    shadow_reduction_pct = (
        100.0 * len(cleaned_ids) / len(base_shadow_ids) if base_shadow_ids else 0.0
    )
    gate = {
        "shadow_residue_before": len(base_shadow_ids),
        "shadow_residue_after": len(model_shadow_ids),
        "shadow_fixed": len(cleaned_ids),
        "shadow_new": len(new_shadow_ids),
        "shadow_reduction_pct": round(shadow_reduction_pct, 1),
        "control_regressions": control_regressions,
        "new_product_damage": new_damage_ids,
        "inference_s": inf_times,
        "passed": bool(
            shadow_reduction_pct >= 50.0
            and not control_regressions
            and len(new_damage_ids) == 0
            and (not inf_times or max(inf_times) <= 2.0)
        ),
    }
    summary = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "model": str(args.model),
        "limit": args.limit,
        "config": {
            "threshold": args.threshold,
            "band_pct": args.band_pct,
            "max_peel": args.max_peel,
        },
        "elapsed_s": round(time.time() - t_all, 1),
        "baseline": base_sum,
        "model_run": model_sum,
        "gate": gate,
    }
    with (out_dir / "results_base.jsonl").open("w", encoding="utf-8") as fh:
        for r in base_recs:
            fh.write(json.dumps(r) + "\n")
    with (out_dir / "results_model.jsonl").open("w", encoding="utf-8") as fh:
        for r in model_recs:
            fh.write(json.dumps(r) + "\n")
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[test] summary {json.dumps({'baseline': base_sum, 'model_run': model_sum, 'gate': gate})}", flush=True)
    print(f"[test] done out={out_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
