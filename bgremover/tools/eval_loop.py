"""Score several batch output folders and rank them.

Each candidate is a bgremover batch output folder. The primary gate is the
semantic identity test from eval_batch (product RGB must match the source);
candidates that fail it are ranked last regardless of secondary scores. Among
candidates that pass, a lower quality score (white holes + dark linear props +
residual shadow) wins.

Usage:
    python -m bgremover.tools.eval_loop name=path name2=path2 ...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import eval_batch as eb  # noqa: E402


def score_batch(label: str, out_dir: str, state: str | None = None) -> dict:
    resolved = Path(out_dir).resolve()
    state_dir = eb.find_state(resolved, state)
    rows = [eb.eval_item(item) for item in sorted(state_dir.iterdir()) if item.is_dir()]
    summary = eb.summarise(rows)
    summary["label"] = label
    summary["out"] = str(resolved)
    summary["state"] = str(state_dir)
    summary["items_detail"] = rows
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("batches", nargs="+", help="name=path pairs")
    parser.add_argument("--report", default=None, help="leaderboard json output path")
    args = parser.parse_args()

    results = []
    for spec in args.batches:
        if "=" not in spec:
            raise SystemExit(f"expected name=path, got {spec}")
        label, path = spec.split("=", 1)
        results.append(score_batch(label, path))

    ranked = sorted(
        results,
        key=lambda r: (0 if r["identity_pass"] else 1, r["quality_score_lower_is_better"]),
    )
    print(f"{'rank':<5}{'label':<22}{'identity':<10}{'quality':<10}{'rail_px':<10}{'white_hole':<12}{'shadow'}")
    for i, r in enumerate(ranked, 1):
        print(
            f"{i:<5}{r['label']:<22}{str(r['identity_pass']):<10}"
            f"{r['quality_score_lower_is_better']:<10}{r['total_rail_px']:<10}"
            f"{r['mean_white_hole_frac']:<12}{r['mean_shadow_frac']}"
        )

    report = args.report or str(HERE.parent.parent / ".ai" / "harness" / "eval" / "leaderboard.json")
    report_path = Path(report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps({"ranked": ranked}, indent=2), encoding="utf-8")
    print(f"\nwrote {report_path}")


if __name__ == "__main__":
    main()
