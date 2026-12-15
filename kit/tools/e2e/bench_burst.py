#!/usr/bin/env python
"""50-image burst benchmark and dynamic-warming gate scaffold.

Measures per-image stage time on a deterministic, bucket-spread gold subset in
bursts (default 50 images per burst), reports p50/p95/mean, and refuses to mark
the pipeline eligible for GPU/dynamic-warming trials until the quality gate is
respectable (>=95% quality pass on the supplied summary and no guard
regressions).

Does NOT change production defaults or enable GPU. Use it after a fix to size
the burst behavior; production settings stay untouched until the guard passes.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "kit" / "tools" / "e2e"
if str(E2E) not in sys.path:
    sys.path.insert(0, str(E2E))
if str(ROOT / "kit" / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "kit" / "server"))


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
    return ordered[idx]


def _quality_gate(summary_path: Path, baseline_path: Path | None) -> dict:
    if not summary_path or not summary_path.is_file():
        return {"available": False, "eligible": False, "reason": "quality summary missing"}
    summary = json.loads(summary_path.read_text(encoding="utf-8-sig"))
    import birthmark_loop as bl

    cases = summary.get("cases") or []
    passed = 0
    for rec in cases:
        try:
            if bl._quality_pass(rec, ""):
                passed += 1
        except Exception:  # noqa: BLE001
            pass
    total = max(1, len(cases))
    pass_rate = round(100.0 * passed / total, 1)
    reason = []
    if pass_rate < 95.0:
        reason.append(f"quality pass {pass_rate}% < 95%")
    if int(summary.get("fallback_cases") or 0) > 0:
        reason.append(f"fallback_cases={summary.get('fallback_cases')}")
    guard_result = None
    if baseline_path and baseline_path.is_file():
        try:
            import guard_gate

            guard_result = guard_gate.compare_summaries(
                json.loads(baseline_path.read_text(encoding="utf-8-sig")),
                summary,
                max_regressions=0,
                baseline_path=str(baseline_path),
                candidate_path=str(summary_path),
            )
            if not guard_result.get("passed"):
                reason.append(f"guard: {guard_result.get('reason')}")
        except Exception as exc:  # noqa: BLE001
            reason.append(f"guard error: {type(exc).__name__}: {exc}")
    eligible = not reason
    return {
        "available": True,
        "eligible": eligible,
        "pass_rate": pass_rate,
        "quality_pass": passed,
        "count": len(cases),
        "target_pass_rate": 95.0,
        "reason": "; ".join(reason) if reason else "ok",
        "summary": str(summary_path),
        "guard": guard_result,
    }


def _select_cases(gold_set: Path, burst_size: int) -> list[tuple[str, Path, bool, dict]]:
    import birthmark_eval as be

    cases = be._discover_dataset(str(gold_set), 0)
    buckets: dict[str, list[tuple[str, Path, bool, dict]]] = {}
    for case in cases:
        bucket = str((case[3] or {}).get("bucket") or "misc")
        buckets.setdefault(bucket, []).append(case)
    selected: list[tuple[str, Path, bool, dict]] = []
    keys = sorted(buckets)
    idx = {k: 0 for k in keys}
    while len(selected) < burst_size and any(idx[k] < len(buckets[k]) for k in keys):
        for k in keys:
            if idx[k] < len(buckets[k]) and len(selected) < burst_size:
                selected.append(buckets[k][idx[k]])
                idx[k] += 1
    return selected


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold-set", default=str(ROOT / "gold-set"))
    ap.add_argument("--burst-size", type=int, default=50)
    ap.add_argument("--bursts", type=int, default=1)
    ap.add_argument("--max-dim", type=int, default=900)
    ap.add_argument("--cache", default=str(ROOT / ".ai" / "harness" / "birthmark" / "maskcache"))
    ap.add_argument("--out", default=str(ROOT / ".ai" / "harness" / "birthmark" / "bench-burst"))
    ap.add_argument("--quality-summary", default="")
    ap.add_argument("--baseline-summary", default=str(ROOT / ".ai" / "harness" / "birthmark" / "gold-birefnet-2026-12-14" / "summary.json"))
    ap.add_argument("--require-gate", action="store_true", help="refuse to run unless the efficacy gate passes")
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    gate = _quality_gate(Path(args.quality_summary) if args.quality_summary else None, Path(args.baseline_summary))
    print(f"efficacy_gate eligible={gate.get('eligible')} reason={gate.get('reason')}", flush=True)
    if args.require_gate and not gate.get("eligible"):
        (out_dir / "bench.json").write_text(json.dumps({"gate": gate, "ran": False}, indent=2), encoding="utf-8")
        print("refusing to run burst benchmark: efficacy gate not passed")
        return 3

    import birthmark_eval as be

    cases = _select_cases(Path(args.gold_set), args.burst_size)
    print(f"benchmarking {len(cases)} images x {args.bursts} burst(s), max_dim={args.max_dim}", flush=True)
    all_times: list[float] = []
    bursts: list[dict] = []
    records: list[dict] = []
    for burst_idx in range(1, args.bursts + 1):
        burst_out = out_dir / f"burst-{burst_idx:02d}"
        burst_out.mkdir(parents=True, exist_ok=True)
        times: list[float] = []
        started = time.time()
        for n, (tag, path, glass, meta) in enumerate(cases, 1):
            expected = str(meta.get("expected_mode") or "wash_heal")
            force_closeup = expected == "closeup_guard"
            mode = "closeup_guard" if force_closeup else expected
            job = {
                "tag": tag,
                "orig": str(path),
                "out_dir": str(burst_out),
                "cache_dir": args.cache,
                "mode": mode,
                "max_dim": args.max_dim,
                "glass": bool(glass),
                "force_closeup": force_closeup,
                "bucket": meta.get("bucket", ""),
                "category": meta.get("category", ""),
                "expected_mode": expected,
            }
            try:
                rec = be._eval_case(job)
                elapsed = float(rec.get("elapsed_s") or 0.0)
                times.append(elapsed)
                all_times.append(elapsed)
                records.append({"tag": tag, "burst": burst_idx, "elapsed_s": elapsed, "status": "ok"})
            except Exception as exc:  # noqa: BLE001
                records.append({"tag": tag, "burst": burst_idx, "status": "error", "error": f"{type(exc).__name__}: {exc}"})
            if n % 10 == 0 or n == len(cases):
                print(
                    f"[burst {burst_idx}] {n}/{len(cases)} last={tag} p50={_percentile(times, 0.5):.2f}s "
                    f"p95={_percentile(times, 0.95):.2f}s",
                    flush=True,
                )
        bursts.append(
            {
                "burst": burst_idx,
                "count": len(times),
                "elapsed_s": round(time.time() - started, 2),
                "p50_s": round(_percentile(times, 0.50), 2),
                "p95_s": round(_percentile(times, 0.95), 2),
                "mean_s": round(sum(times) / max(1, len(times)), 2),
                "min_s": round(min(times), 2) if times else 0.0,
                "max_s": round(max(times), 2) if times else 0.0,
            }
        )
    result = {
        "dataset": str(args.gold_set),
        "burst_size": args.burst_size,
        "bursts": bursts,
        "count": len(all_times),
        "p50_s": round(_percentile(all_times, 0.50), 2),
        "p95_s": round(_percentile(all_times, 0.95), 2),
        "mean_s": round(sum(all_times) / max(1, len(all_times)), 2),
        "max_dim": args.max_dim,
        "gate": gate,
        "dynamic_warming_eligible": bool(gate.get("eligible")),
        "notes": [
            "Scaffold only: does not enable GPU or change production defaults.",
            "Enable dynamic warming / GPU trial only when efficacy gate passes.",
        ],
        "records": records,
    }
    (out_dir / "bench.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(
        f"BENCH count={result['count']} p50={result['p50_s']}s p95={result['p95_s']}s "
        f"mean={result['mean_s']}s eligible={result['dynamic_warming_eligible']} saved={out_dir / 'bench.json'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
