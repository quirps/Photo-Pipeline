"""Self-evolving background-removal loop.

propose strategy -> run batch -> judge -> keep best -> checkpoint -> stop when
every image passes or caps are hit. Resumable; state under .ai/harness/.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "kit" / "server" if (REPO / "kit" / "server").is_dir() else REPO / "server"))
sys.path.insert(0, str(REPO / "bgremover" / "tools"))

import cleanup  # noqa: E402
import stage  # noqa: E402
import judge as J  # noqa: E402
from bgremover.batch import BatchOptions, run_batch  # noqa: E402

ROOT = REPO / "photos" / "12-1-Test"
WORK = ROOT / "test-1600"
HARNESS = REPO / ".ai" / "harness" / "bgremover-evolve"

STRATEGIES = [
    {"name": "u2net_d0_f15", "model": "u2net", "shadow_trim": False, "dilate": 0, "feather": 1.5},
    {"name": "u2net_d0_f10", "model": "u2net", "shadow_trim": False, "dilate": 0, "feather": 1.0},
    {"name": "u2net_d1_f15", "model": "u2net", "shadow_trim": False, "dilate": 1, "feather": 1.5},
    {"name": "u2net_trim_d0", "model": "u2net", "shadow_trim": True, "dilate": 0, "feather": 1.5},
    {"name": "isnet_d0", "model": "isnet-general-use", "shadow_trim": False, "dilate": 0, "feather": 1.5},
    {"name": "birefnet_d0", "model": "birefnet-general-lite", "shadow_trim": False, "dilate": 0, "feather": 1.5},
]


def log(event: Path, data: dict) -> None:
    with event.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(data) + "\n")


def judge_run(iter_dir: Path) -> dict:
    job = J.latest_job(iter_dir)
    items = [d for d in sorted(job.iterdir()) if d.is_dir() and (d / "result.json").is_file()]
    results = [r for d in items if (r := J.judge_item(d)) is not None]
    return {
        "job": str(job),
        "count": len(results),
        "pass": sum(r["verdict"] == "pass" for r in results),
        "warn": sum(r["verdict"] == "warn" for r in results),
        "fail": sum(r["verdict"] == "fail" for r in results),
        "min_score": min((r["score"] for r in results), default=0),
        "mean_score": round(sum(r["score"] for r in results) / max(1, len(results)), 1),
        "items": [{"id": r["id"], "score": r["score"], "verdict": r["verdict"], "tags": r["tags"]} for r in results],
    }


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="images per run (0 = all)")
    ap.add_argument("--max-iters", type=int, default=len(STRATEGIES))
    ap.add_argument("--wall-s", type=float, default=1800)
    ap.add_argument("--target", type=float, default=85.0)
    args = ap.parse_args()

    HARNESS.mkdir(parents=True, exist_ok=True)
    state_path = HARNESS / "state.json"
    event_path = HARNESS / "events.jsonl"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"iter": 0, "best": None, "history": []}
    start = time.time()

    for strategy in STRATEGIES[state["iter"]:args.max_iters]:
        if time.time() - start > args.wall_s:
            log(event_path, {"type": "stop", "reason": "wall_clock", "elapsed": round(time.time() - start, 1)})
            break
        idx = state["iter"]
        iter_dir = ROOT / f"evolve-{idx:02d}-{strategy['name']}"
        log(event_path, {"type": "iter_start", "iter": idx, "strategy": strategy, "t": round(time.time() - start, 1)})
        cleanup.REMBG_MODEL = strategy["model"]
        stage.SHADOW_TRIM = strategy["shadow_trim"]
        opts = BatchOptions(
            input_dir=WORK, out_dir=iter_dir, backend="rembg",
            dilate=strategy["dilate"], feather=strategy["feather"], limit=args.limit,
        )
        try:
            run_batch(opts)
            summary = judge_run(iter_dir)
        except Exception as exc:  # noqa: BLE001
            log(event_path, {"type": "iter_error", "iter": idx, "error": str(exc)})
            state["iter"] = idx + 1
            state_path.write_text(json.dumps(state, indent=2))
            continue

        summary["strategy"] = strategy
        summary["iter"] = idx
        state["history"].append(summary)
        score_key = (summary["pass"], summary["mean_score"], summary["min_score"])
        best_key = tuple(state["best"]["key"]) if state.get("best") else None
        if best_key is None or score_key > best_key:
            state["best"] = {"key": list(score_key), "iter": idx, "strategy": strategy, "summary": {k: summary[k] for k in ("pass", "warn", "fail", "min_score", "mean_score")}}
        converged = summary["count"] > 0 and summary["pass"] == summary["count"] and summary["min_score"] >= args.target
        log(event_path, {"type": "iter_done", "iter": idx, "pass": summary["pass"], "warn": summary["warn"], "fail": summary["fail"], "min_score": summary["min_score"], "mean_score": summary["mean_score"], "converged": converged})
        state["iter"] = idx + 1
        state_path.write_text(json.dumps(state, indent=2))
        print(f"[iter {idx}] {strategy['name']:16s} pass={summary['pass']} warn={summary['warn']} fail={summary['fail']} min={summary['min_score']} mean={summary['mean_score']}", flush=True)
        if converged:
            log(event_path, {"type": "converged", "iter": idx, "elapsed": round(time.time() - start, 1)})
            print(f"CONVERGED at iter {idx}", flush=True)
            break
    else:
        log(event_path, {"type": "stop", "reason": "max_iters", "elapsed": round(time.time() - start, 1)})

    print(f"state: {state_path}", flush=True)
    print(f"best: {json.dumps(state['best'])}", flush=True)


if __name__ == "__main__":
    main()
