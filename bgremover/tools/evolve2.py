#!/usr/bin/env python3
"""Resumable evolution loop for the staging pipeline.

Fixes the mask (band-limited deviation recovery), runs the strict
customer-facing judge, and keeps the best strategy. State and events live under
`.ai/harness/bgremover-evolve2/`, so the loop can be killed and resumed.

    python bgremover/tools/evolve2.py --wall 2400
"""

from __future__ import annotations

import argparse
import json
import shutil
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

HARNESS = ROOT / ".ai" / "harness" / "bgremover-evolve2"
SOURCE = ROOT / "photos" / "12-1-Test" / "test-1600"
STRESS = ROOT / "photos" / "12-1-Test" / "stress"
INPUT = HARNESS / "input"

STRATEGIES = [
    {"name": "base", "recover": 0, "model": "u2net", "dilate": 0, "feather": 1.5, "trim": False},
    {"name": "rec16", "recover": 16, "model": "u2net", "dilate": 0, "feather": 1.5, "trim": False},
    {"name": "rec28", "recover": 28, "model": "u2net", "dilate": 0, "feather": 1.5, "trim": False},
    {"name": "rec40", "recover": 40, "model": "u2net", "dilate": 0, "feather": 1.5, "trim": False},
    {"name": "rec28_isnet", "recover": 28, "model": "isnet-general-use", "dilate": 0, "feather": 1.5, "trim": False},
    {"name": "rec28_trim", "recover": 28, "model": "u2net", "dilate": 0, "feather": 1.5, "trim": True},
    {"name": "rec28_isnet_trim", "recover": 28, "model": "isnet-general-use", "dilate": 0, "feather": 1.5, "trim": True},
    {"name": "rec28_d1", "recover": 28, "model": "u2net", "dilate": 1, "feather": 1.5, "trim": False},
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def build_input(reset: bool = False) -> int:
    if INPUT.exists() and not reset:
        return len([p for p in INPUT.iterdir() if p.is_file()])
    if INPUT.exists():
        shutil.rmtree(INPUT)
    INPUT.mkdir(parents=True, exist_ok=True)
    count = 0
    for path in sorted(SOURCE.glob("*.JPG")):
        shutil.copy2(path, INPUT / path.name)
        count += 1
    if STRESS.is_dir():
        for path in sorted(STRESS.iterdir()):
            if path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                shutil.copy2(path, INPUT / f"stress-{path.name}")
                count += 1
    return count


def _state_root(out_dir: Path) -> Path:
    roots = sorted(
        (p for p in (out_dir / ".bgremover").iterdir() if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
    )
    if not roots:
        raise RuntimeError(f"no state dir under {out_dir}")
    return roots[-1]


def _printer(event: dict) -> None:
    kind = event.get("type")
    if kind == "item_done":
        item = event.get("item", {})
        _log(f"  [{event.get('index')}/{event.get('total')}] {item.get('name')} {item.get('status')}")


def run_strategy(index: int, strat: dict, models: tuple[str, ...]) -> dict:
    stage.DEVIATION_RECOVER = int(strat["recover"])
    stage.SHADOW_TRIM = bool(strat["trim"])
    cleanup.REMBG_MODEL = strat["model"]
    out_dir = HARNESS / "runs" / f"{index:02d}-{strat['name']}"
    _log(f"iter {index}: {strat['name']} (recover={strat['recover']} model={strat['model']} "
         f"dilate={strat['dilate']} trim={strat['trim']}) -> {out_dir.name}")
    options = BatchOptions(
        input_dir=INPUT,
        out_dir=out_dir,
        backend="rembg",
        fmt="png",
        order="natural",
        layout="flat",
        limit=0,
        dilate=int(strat["dilate"]),
        feather=float(strat["feather"]),
        overwrite=True,
    )
    summary = run_batch(options, _printer)
    state_root = _state_root(out_dir)
    items = []
    for item_dir in sorted(d for d in state_root.iterdir() if d.is_dir()):
        result = strict_judge.judge_item(item_dir, models)
        items.append(result)
        mt = result.get("metrics", {})
        _log(f"  judge {item_dir.name}: {result.get('verdict')} gap={mt.get('mask_gap')} "
             f"transl={mt.get('translucency')} color_loss={mt.get('color_loss')}")
        time.sleep(0.4)
    passed = sum(1 for r in items if r.get("verdict") == "pass")
    failed = sum(1 for r in items if r.get("verdict") == "fail")
    review = sum(1 for r in items if r.get("verdict") == "review")
    hard = sum(1 for r in items if r.get("metrics", {}).get("hard_fail"))
    gap_sum = sum(float(r.get("metrics", {}).get("mask_gap", 0.0)) for r in items)
    scores = [r["score"] for r in items if isinstance(r.get("score"), int)]
    mean_score = round(sum(scores) / len(scores), 1) if scores else 0.0
    row = {
        "index": index,
        "strategy": strat,
        "at": _now(),
        "total": len(items),
        "passed": passed,
        "failed": failed,
        "review": review,
        "hard_fail": hard,
        "gap_sum": round(gap_sum, 4),
        "mean_score": mean_score,
        "summary": summary,
        "items": items,
    }
    (HARNESS / f"iter-{index:02d}.json").write_text(json.dumps(row, indent=2), encoding="utf-8")
    with (HARNESS / "events.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({k: row[k] for k in ("index", "strategy", "at", "total", "passed",
                                                 "failed", "review", "hard_fail", "gap_sum",
                                                 "mean_score")}) + "\n")
    _log(f"iter {index} done: pass={passed}/{len(items)} mean={mean_score} fail={failed} "
         f"review={review} hard={hard}")
    return row


def load_state() -> dict:
    path = HARNESS / "state.json"
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"created": _now(), "completed": {}, "best": None}


def save_state(state: dict) -> None:
    (HARNESS / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Resumable evolution loop for staging.")
    ap.add_argument("--wall", type=int, default=2400, help="wall-clock cap in seconds")
    ap.add_argument("--max-iters", type=int, default=len(STRATEGIES))
    ap.add_argument("--models", default=",".join(strict_judge.DEFAULT_MODELS))
    ap.add_argument("--reset", action="store_true", help="clear state and input, start over")
    args = ap.parse_args()
    models = tuple(x.strip() for x in args.models.split(",") if x.strip())

    HARNESS.mkdir(parents=True, exist_ok=True)
    if args.reset:
        state = {"created": _now(), "completed": {}, "best": None}
    else:
        state = load_state()
    total = build_input(reset=args.reset)
    _log(f"run start: {total} images, models={','.join(models)}, wall={args.wall}s, "
         f"harness={HARNESS}")
    if total == 0:
        _log("no input images")
        return 2

    started = time.perf_counter()
    best = state.get("best")
    for index, strat in enumerate(STRATEGIES[: args.max_iters]):
        if str(index) in state["completed"]:
            _log(f"iter {index} already done, skipping")
            continue
        if time.perf_counter() - started > args.wall:
            _log("stop_reason=wall_clock")
            break
        try:
            row = run_strategy(index, strat, models)
        except Exception as exc:  # noqa: BLE001 - log and move on
            _log(f"iter {index} ERROR: {exc}")
            state["completed"][str(index)] = {"error": str(exc), "at": _now()}
            save_state(state)
            continue
        state["completed"][str(index)] = {
            "name": strat["name"], "passed": row["passed"], "failed": row["failed"],
            "review": row["review"], "hard_fail": row["hard_fail"], "gap_sum": row["gap_sum"],
            "mean_score": row["mean_score"], "total": row["total"],
        }
        if best is None or (
            row["passed"], row["mean_score"], -row["hard_fail"], -row["gap_sum"]
        ) > (
            best.get("passed", -1), best.get("mean_score", -1),
            -best.get("hard_fail", 999), -best.get("gap_sum", 999)
        ):
            best = {"index": index, "name": strat["name"], "passed": row["passed"],
                    "failed": row["failed"], "review": row["review"],
                    "hard_fail": row["hard_fail"], "gap_sum": row["gap_sum"],
                    "mean_score": row["mean_score"],
                    "total": row["total"], "strategy": strat}
            state["best"] = best
            save_state(state)
        save_state(state)
        if row["passed"] == row["total"] and row["hard_fail"] == 0:
            _log(f"target reached: all {row['total']} pass strict judge; stop")
            break
    save_state(state)
    _log(f"run end: best={json.dumps(best)}; state={HARNESS / 'state.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
