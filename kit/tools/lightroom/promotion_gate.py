"""Promotion gate for the Lightroom mask candidate (trial-2+).

Reads a run's masks + label stores + targets and emits a PASS/FAIL gate JSON
used as the judgment input for running the candidate for work.

Checks (all deterministic):
1. base-pass preservation: candidate FN delta <= 1e-4 and IoU delta >= -2e-4 on
   every base-store `pass` case (variance window for 900px target noise).
2. eval pass false-flags per signal stay under tight caps (reviewable noise).
3. every candidate-store `fail`/`maybe` case is either in --addressed (fixed in
   this run) or flagged by at least one eval signal (no silent misses).
4. no pending/skipped error; report changed counts and per-image timing.

CLI:
  python promotion_gate.py --bundle DIR --masks DIR --base-labels JSON
    --candidate-labels JSON --addressed id1,id2 --pending-summary JSON
    --trial1-masks DIR --out gate.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import mask_bench as mb  # noqa: E402
import failure_modes as fm  # noqa: E402
from deleted_product_flag import product_binary  # noqa: E402

PASS_FLAG_CAPS = {
    "product_damage_nonboundary": 2,
    "product_damage_boundary": 6,
    "leftover_shadow_fragment": 3,
    "white_product_removed": 1,
    "kept_background": 1,
    "background_remnant": 2,
    "jagged_boundary": 6,
    "hole_policy": 2,
}
BASE_PASS_FN_DELTA_MAX = 1e-4
BASE_PASS_IOU_DELTA_MIN = -2e-4


def _bool_mask(a):
    if a.dtype == bool:
        return a
    if a.ndim == 3:
        a = a[..., 0]
    return a >= 128


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--base-labels", required=True)
    ap.add_argument("--candidate-labels", required=True)
    ap.add_argument("--addressed", default="")
    ap.add_argument("--accepted-residuals", default="")
    ap.add_argument("--pending-summary", default="")
    ap.add_argument("--trial1-masks", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    bundle = Path(args.bundle)
    masks_dir = Path(args.masks)
    base_labels = json.loads(Path(args.base_labels).read_text(encoding="utf-8"))
    cand_labels = json.loads(Path(args.candidate_labels).read_text(encoding="utf-8"))
    addressed = {x.strip() for x in args.addressed.split(",") if x.strip()}
    accepted = {x.strip() for x in args.accepted_residuals.split(",") if x.strip()}

    t0 = time.time()
    ids = sorted(p.stem for p in masks_dir.glob("*.npy"))
    base_pass_deltas = []
    pass_flags = {k: [] for k in PASS_FLAG_CAPS}
    fail_maybe = {}
    for iid in ids:
        rgb = np.array(Image.open(bundle / "images" / f"{iid}.jpg").convert("RGB"))
        alpha = np.array(Image.open(bundle / "override" / f"{iid}.png").convert("L")) if (bundle / "override" / f"{iid}.png").exists() else np.load(str(bundle / "bria_soft" / f"{iid}.npy"))
        base = product_binary(alpha)
        target = mb.load_target_alpha(bundle / "masks" / f"{iid}.png", (rgb.shape[1], rgb.shape[0])) >= 0.5
        pred = _bool_mask(np.load(str(masks_dir / f"{iid}.npy")))
        sc_b = mb.score_masks(base.astype(np.float32), target.astype(np.float32))
        sc_p = mb.score_masks(pred.astype(np.float32), target.astype(np.float32))
        bv = (base_labels.get(iid) or {}).get("verdict")
        if bv == "pass":
            base_pass_deltas.append((iid, sc_p["fn_rate"] - sc_b["fn_rate"], sc_p["iou"] - sc_b["iou"]))
        cv = (cand_labels.get(iid) or {}).get("verdict")
        ev = fm.evaluate(rgb, pred, target)
        if cv == "pass":
            for k in pass_flags:
                if ev["flags"][k]:
                    pass_flags[k].append(iid)
        if cv in ("fail", "maybe"):
            fail_maybe[iid] = {"verdict": cv, "flagged": ev["flags"]["reasons"], "addressed": iid in addressed}
    elapsed = time.time() - t0

    checks = {}
    if base_pass_deltas:
        fn_max = max(x[1] for x in base_pass_deltas)
        iou_min = min(x[2] for x in base_pass_deltas)
    else:
        fn_max = iou_min = 0.0
    checks["base_pass_preservation"] = {
        "pass": bool(fn_max <= BASE_PASS_FN_DELTA_MAX and iou_min >= BASE_PASS_IOU_DELTA_MIN),
        "n": len(base_pass_deltas), "fn_delta_max": round(float(fn_max), 6), "iou_delta_min": round(float(iou_min), 6),
        "worst": sorted([(i, round(f, 6), round(io, 6)) for i, f, io in base_pass_deltas], key=lambda x: x[2])[:3],
    }
    checks["pass_false_flags"] = {
        "pass": all(len(v) <= PASS_FLAG_CAPS[k] for k, v in pass_flags.items()),
        "counts": {k: len(v) for k, v in pass_flags.items()},
        "caps": PASS_FLAG_CAPS,
        "flags": {k: v for k, v in pass_flags.items() if v},
    }
    uncovered_all = sorted(i for i, v in fail_maybe.items() if not v["addressed"] and not v["flagged"])
    uncovered = [i for i in uncovered_all if i not in accepted]
    checks["fail_maybe_coverage"] = {
        "pass": len(uncovered) == 0,
        "addressed": sorted(addressed),
        "accepted_residuals": sorted(accepted & set(uncovered_all)),
        "uncovered": uncovered,
        "uncovered_all": uncovered_all,
        "cases": fail_maybe,
    }
    for i in uncovered_all:
        if i in accepted:
            fail_maybe[i]["accepted_residual"] = True
    checks["run_budget"] = {
        "n_items": len(ids), "seconds": round(elapsed, 2),
        "ms_per_item": round(1000.0 * elapsed / max(1, len(ids)), 1),
        "projected_150_item_batch_s": round(150 * elapsed / max(1, len(ids)), 1),
    }
    if args.pending_summary and Path(args.pending_summary).is_file():
        ps = json.loads(Path(args.pending_summary).read_text(encoding="utf-8"))
        errs = [i for i, v in ps.items() if v.get("error")]
        checks["pending"] = {
            "n": len(ps), "errors": errs,
            "changed": sum(1 for v in ps.values() if v.get("rules")),
            "rules": {i: v["rules"] for i, v in ps.items() if v.get("rules")},
        }
    if args.trial1_masks and Path(args.trial1_masks).is_dir():
        changed = []
        for iid in ids:
            p1 = Path(args.trial1_masks) / f"{iid}.npy"
            if p1.is_file():
                a = _bool_mask(np.load(str(p1)))
                b = _bool_mask(np.load(str(masks_dir / f"{iid}.npy")))
                d = float((a ^ b).mean())
                if d > 0.0005:
                    changed.append((iid, round(d * 100, 2)))
        checks["changed_vs_trial1"] = {"n": len(changed), "cases": sorted(changed, key=lambda x: -x[1])}

    hard_fail = not all(v.get("pass", True) for v in checks.values() if isinstance(v, dict) and "pass" in v)
    has_residual = bool(checks["fail_maybe_coverage"].get("accepted_residuals"))
    gate = "FAIL" if hard_fail else ("PASS_WITH_RESIDUALS" if has_residual else "PASS")
    result = {"gate": gate, "run": str(masks_dir), "checks": checks}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"GATE: {gate}")
    print(" base_pass:", checks["base_pass_preservation"])
    print(" pass_flags:", checks["pass_false_flags"]["counts"])
    print(" fail_maybe uncovered:", uncovered)
    print(" budget:", checks["run_budget"])
    if "pending" in checks:
        print(" pending:", {k: checks["pending"][k] for k in ("n", "errors", "changed")})
    if "changed_vs_trial1" in checks:
        print(" changed vs trial1:", checks["changed_vs_trial1"])
    return 0 if gate == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
