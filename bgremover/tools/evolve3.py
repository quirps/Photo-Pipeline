#!/usr/bin/env python3
"""Resumable evolution loop over the larger test batch.

Deterministic-first: score each strategy by mask coverage integrity
(mask_gap, translucency, lasso diff) and background quality, not by a single
noisy LLM pass. State and events live under `.ai/harness/bgremover-evolve3/`,
so the loop can be killed and resumed.

    python bgremover/tools/evolve3.py --wall 1800
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "kit" / "server" if (ROOT / "kit" / "server").is_dir() else ROOT / "server"))
sys.path.insert(0, str(ROOT / "bgremover" / "tools"))

import stage  # noqa: E402
import cleanup  # noqa: E402
import strict_judge  # noqa: E402
from bgremover.batch import BatchOptions, run_batch  # noqa: E402

HARNESS = ROOT / ".ai" / "harness" / "bgremover-evolve3"
SOURCE = ROOT / "photos" / "12-1-Test" / "larger-batxh"

# (name, model, recover, shadow_trim, matte_feather)
STRATEGIES = [
    {"name": "base", "model": "u2net", "recover": 16, "trim": False, "feather": 0.8},
    {"name": "recover8", "model": "u2net", "recover": 8, "trim": False, "feather": 0.8},
    {"name": "recover0", "model": "u2net", "recover": 0, "trim": False, "feather": 0.8},
    {"name": "recover28", "model": "u2net", "recover": 28, "trim": False, "feather": 0.8},
    {"name": "isnet", "model": "isnet-general-use", "recover": 16, "trim": False, "feather": 0.8},
    {"name": "trim", "model": "u2net", "recover": 16, "trim": True, "feather": 0.8},
    {"name": "feather12", "model": "u2net", "recover": 16, "trim": False, "feather": 1.2},
    {"name": "birefnet", "model": "birefnet-general-lite", "recover": 16, "trim": False, "feather": 0.8},
]

GAP_PASS = 0.10
TRANSLUCENT_PASS = 0.02


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _state_root(out_dir: Path) -> Path:
    roots = sorted(
        (p for p in (out_dir / ".bgremover").iterdir() if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
    )
    if not roots:
        raise RuntimeError(f"no state dir under {out_dir}")
    return roots[-1]


def _printer(event: dict) -> None:
    if event.get("type") == "item_done":
        item = event.get("item", {})
        _log(f"  [{event.get('index')}/{event.get('total')}] {item.get('name')} {item.get('status')}")


def judge_item(item_dir: Path, want_llm: bool) -> dict:
    try:
        det = strict_judge.metrics(item_dir)
    except Exception as exc:  # noqa: BLE001
        return {"id": item_dir.name, "error": str(exc), "det_pass": False}
    meta = {}
    try:
        meta = json.loads((item_dir / "result.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    info = meta.get("lasso_info", {}) or {}
    bg = meta.get("background", {}) or {}
    row = {
        "id": item_dir.name,
        "status": meta.get("status"),
        "gap": det.get("mask_gap"),
        "transl": det.get("translucency"),
        "color_loss": det.get("color_loss"),
        "hard": det.get("hard_fail"),
        "gap_level": (meta.get("metrics") or {}).get("lasso_diff_level"),
        "background_uniform": bg.get("uniform"),
        "background_range": bg.get("range"),
        "background_dark": (meta.get("metrics") or {}).get("background_dark_fraction"),
        "boundary_contact": info.get("boundary_contact"),
        "coverage": info.get("coverage"),
        "det_pass": bool(
            not det.get("hard_fail")
            and float(det.get("mask_gap", 1)) <= GAP_PASS
            and float(det.get("translucency", 1)) <= TRANSLUCENT_PASS
            and (meta.get("metrics") or {}).get("lasso_diff_level") in ("none", "low")
            and meta.get("status") != "error"
        ),
    }
    if want_llm:
        j = strict_judge.judge_item(item_dir, strict_judge.DEFAULT_MODELS)
        row["verdict"] = j.get("verdict")
        row["score"] = j.get("score")
        row["defects"] = [d.get("what") for d in j.get("defects", [])][:5]
    return row


def run_strategy(index: int, strat: dict, want_llm: bool) -> dict:
    stage.DEVIATION_RECOVER = int(strat["recover"])
    stage.SHADOW_TRIM = bool(strat["trim"])
    stage.MATTE_FEATHER = float(strat["feather"])
    stage.STAGE_MAX_DIM = int(stage.STAGE_MAX_DIM)  # 2500 default
    cleanup.REMBG_MODEL = strat["model"]
    out_dir = HARNESS / "runs" / f"{index:02d}-{strat['name']}"
    _log(
        f"iter {index}: {strat['name']} (model={strat['model']} recover={strat['recover']} "
        f"trim={strat['trim']} feather={strat['feather']}) -> {out_dir.name}"
    )
    t0 = time.perf_counter()
    summary = run_batch(
        BatchOptions(
            input_dir=SOURCE,
            out_dir=out_dir,
            backend="rembg",
            fmt="png",
            order="natural",
            layout="flat",
            limit=0,
            dilate=0,
            feather=float(strat["feather"]),
            overwrite=True,
        ),
        _printer,
    )
    elapsed = round(time.perf_counter() - t0, 1)
    state_root = _state_root(out_dir)
    items = []
    item_dirs = sorted(d for d in state_root.iterdir() if d.is_dir())
    errors = 0
    for item_dir in item_dirs:
        # A crashed stage writes no result.json; count it as an error instead of
        # trusting the (always-None) meta "status" field, which hid total
        # failures and reported errors=0.
        failed = not (item_dir / "result.json").is_file()
        row = judge_item(item_dir, want_llm)
        if row.get("error"):
            failed = True
        if failed:
            errors += 1
        items.append(row)
        _log(
            f"  det {row.get('id')}: pass={row.get('det_pass')} gap={row.get('gap')} "
            f"transl={row.get('transl')} status={row.get('status')} "
            f"uniform={row.get('background_uniform')}"
        )
    passed = sum(1 for r in items if r.get("det_pass"))
    gaps = [float(r["gap"]) if r.get("gap") is not None else 0.0 for r in items]
    row = {
        "index": index,
        "strategy": strat,
        "at": _now(),
        "elapsed_s": elapsed,
        "total": len(items),
        "det_pass": passed,
        "errors": errors,
        "gap_sum": round(sum(gaps), 4),
        "gap_max": round(max(gaps) if gaps else 0.0, 4),
        "items": items,
        "summary": summary,
    }
    (HARNESS / f"iter-{index:02d}.json").write_text(json.dumps(row, indent=2), encoding="utf-8")
    with (HARNESS / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "index": index, "strategy": strat, "at": row["at"], "elapsed_s": elapsed,
            "total": len(items), "det_pass": passed, "errors": errors,
            "gap_sum": row["gap_sum"], "gap_max": row["gap_max"],
        }) + "\n")
    _log(
        f"iter {index} done: det_pass={passed}/{len(items)} errors={errors} "
        f"gap_sum={row['gap_sum']} gap_max={row['gap_max']} in {elapsed}s"
    )
    return row


def load_state() -> dict:
    path = HARNESS / "state.json"
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return {"created": _now(), "completed": {}, "best": None}


def save_state(state: dict) -> None:
    HARNESS.mkdir(parents=True, exist_ok=True)
    (HARNESS / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Resumable deterministic evolution loop.")
    ap.add_argument("--wall", type=int, default=1800, help="wall-clock cap in seconds")
    ap.add_argument("--max-iters", type=int, default=len(STRATEGIES))
    ap.add_argument("--judge", action="store_true", help="also run the strict LLM judge")
    ap.add_argument("--reset", action="store_true", help="clear completed state")
    args = ap.parse_args()

    HARNESS.mkdir(parents=True, exist_ok=True)
    state = {"created": _now(), "completed": {}, "best": None} if args.reset else load_state()
    if not SOURCE.is_dir():
        _log(f"input not found: {SOURCE}")
        return 2
    total = len([p for p in SOURCE.iterdir() if p.is_file() and p.suffix.lower() in
                 (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")])
    _log(f"run start: {total} images from {SOURCE}, wall={args.wall}s, llm_judge={args.judge}")

    started = time.perf_counter()
    best = state.get("best")
    for index, strat in enumerate(STRATEGIES[: args.max_iters]):
        if str(index) in state.get("completed", {}):
            _log(f"iter {index} already done, skipping")
            continue
        if time.perf_counter() - started > args.wall:
            _log("stop_reason=wall_clock")
            break
        try:
            row = run_strategy(index, strat, args.judge)
        except Exception as exc:  # noqa: BLE001 - log and continue
            _log(f"iter {index} ERROR: {exc}")
            state.setdefault("completed", {})[str(index)] = {"error": str(exc), "at": _now()}
            save_state(state)
            continue
        state.setdefault("completed", {})[str(index)] = {
            "name": strat["name"], "det_pass": row["det_pass"], "errors": row["errors"],
            "gap_sum": row["gap_sum"], "gap_max": row["gap_max"], "total": row["total"],
            "elapsed_s": row["elapsed_s"],
        }
        key = (row["det_pass"], -row["errors"], -row["gap_sum"], -row["gap_max"])
        old = best or {}
        old_key = (
            old.get("det_pass", -1), -old.get("errors", 999),
            -old.get("gap_sum", 999), -old.get("gap_max", 999),
        )
        if best is None or key > old_key:
            best = {
                "index": index, "name": strat["name"], "det_pass": row["det_pass"],
                "errors": row["errors"], "gap_sum": row["gap_sum"],
                "gap_max": row["gap_max"], "total": row["total"], "strategy": strat,
            }
            state["best"] = best
        save_state(state)
        if row["det_pass"] == row["total"]:
            _log("target reached: all images deterministic-pass; stop")
            break
    save_state(state)
    _log(f"run end: best={json.dumps(best)}; state={HARNESS / 'state.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
