#!/usr/bin/env python
"""Generate a concrete repair brief from the latest loop checkpoint.

This is the handoff between a loop iteration and the next repair session/agent:
failure modes ranked, exact cases + comments, verified evals, constraints from
directives.md, timing, guard state, and copy-paste resume commands.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _load(path: Path, default):
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    return default


def build_brief(checkpoint_dir: Path, loop_root: Path) -> tuple[str, dict]:
    latest = _load(checkpoint_dir / "latest.json", {})
    loop_id = latest.get("loop_id") or ""
    summary = latest.get("summary") or {}
    if not summary and loop_id:
        state = _load(loop_root / loop_id / "state.json", {})
        last = state.get("last_iteration_summary") or ""
        if last and Path(last).is_file():
            summary = _load(Path(last), {})
    failure_modes = summary.get("failure_modes") or {}
    failed_cases = summary.get("failed_cases") or []
    directives_path = checkpoint_dir / "directives.md"
    directives = directives_path.read_text(encoding="utf-8").strip() if directives_path.is_file() else ""
    target = latest.get("target_pass_rate", 0.95)
    pass_rate = summary.get("pass_rate")
    guard = latest.get("guard") or {}
    frozen = latest.get("frozen_modes") or summary.get("frozen_modes") or []
    timing = {
        "p50_s": summary.get("timing_p50_s"),
        "p95_s": summary.get("timing_p95_s"),
        "mean_s": summary.get("timing_mean_s"),
        "elapsed_s": summary.get("elapsed_s"),
    }
    lines = [
        f"# Repair brief - {loop_id or 'latest'}",
        "",
        f"- **Iteration:** {latest.get('iteration')} | **Status:** {latest.get('status')} ({latest.get('exit_reason')})",
        f"- **Pass rate:** {pass_rate}% vs target {target}%" if pass_rate is not None else "- **Pass rate:** unknown",
        f"- **Counts:** {summary.get('count')} cases, {summary.get('ok')} ok, changes {summary.get('changes')}",
        f"- **Timing:** p50 {timing['p50_s']}s, p95 {timing['p95_s']}s, mean {timing['mean_s']}s, total {timing['elapsed_s']}s",
        f"- **Guard:** passed={guard.get('passed')} reason={guard.get('reason') or 'not run'}",
        f"- **Stage hash:** `{latest.get('stage_hash')}` | **Model:** {latest.get('model')}",
    ]
    if frozen:
        lines.append("- **Frozen modes:** " + ", ".join(f"`{m}`" for m in frozen))
    lines += ["", "## Operator directives", "", directives or "(none)", "", "## Next focus (ranked)", ""]
    for item in summary.get("next_focus") or []:
        lines.append(f"- {item}")
    if not summary.get("next_focus"):
        lines.append("- none")
    lines += ["", "## Failure modes", "", "| Mode | Cases | Paper score | Product delta | Action |", "|---|---:|---:|---:|---|"]
    for mode, info in sorted(failure_modes.items(), key=lambda kv: (-kv[1].get("count", 0), kv[0])):
        lines.append(
            f"| `{mode}` | {info.get('count', 0)} | {float(info.get('paper_score_total') or 0):.2f} | "
            f"{float(info.get('product_delta_total') or 0):.2f} | {info.get('action', '')} |"
        )
    lines += ["", "## Cases to fix / verify", ""]
    for item in failed_cases[:60]:
        comment = item.get("comment") or ""
        modes = ",".join(item.get("failure_modes") or [])
        lines.append(
            f"- `{item.get('tag')}` [{item.get('status')}/{item.get('change')}] modes={modes} "
            f"score={item.get('score')} prod={item.get('product_delta')}"
            + (f" - {comment}" if comment else "")
        )
    if not failed_cases:
        lines.append("- none")
    if summary.get("missing"):
        lines += ["", "## Missing / skipped", ""]
        for item in summary.get("missing") or []:
            lines.append(f"- `{item.get('tag')}`: {item.get('reason')}")
    lines += [
        "",
        "## Resume / iterate commands",
        "",
        "```powershell",
        "# 1) Evaluate the marked subset on the current stage code (resumable, same loop id)",
        f".venv\\Scripts\\python.exe kit\\tools\\e2e\\birthmark_loop.py --loop-id {loop_id or '<loop-id>'} --iterations 1",
        "",
        "# 2) Full-gold guard gate after a candidate fix (cached masks, ~25 min)",
        ".venv\\Scripts\\python.exe kit\\tools\\e2e\\birthmark_eval.py --dataset gold-set --expected-modes --max-dim 900 --workers 1 --cache .ai\\harness\\birthmark\\maskcache --out .ai\\harness\\birthmark\\guard-iter2",
        ".venv\\Scripts\\python.exe kit\\tools\\e2e\\guard_gate.py --baseline .ai\\harness\\birthmark\\gold-birefnet-2026-12-14\\summary.json --candidate .ai\\harness\\birthmark\\guard-iter2\\summary.json --md checkpoints\\birthmark-loop\\guard-status.md",
        "```",
        "",
        "## Hard constraints",
        "",
        "- Do not enable GPU / dynamic warming / production default changes until the full gold guard passes.",
        "- Missing images must be recorded and skipped, never stall the loop.",
        "- A mode is closed only when the subset improves AND the full guard gate passes; otherwise revert and log the rejected hypothesis.",
        "- Every run keeps state in `.ai/harness/birthmark/loop/<loop-id>/` and checkpoints in `checkpoints/birthmark-loop/`.",
        "",
    ]
    return "\n".join(lines), {"loop_id": loop_id, "summary": summary}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkpoint-dir", default=str(ROOT / "checkpoints" / "birthmark-loop"))
    ap.add_argument("--loop-root", default=str(ROOT / ".ai" / "harness" / "birthmark" / "loop"))
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    checkpoint_dir = Path(args.checkpoint_dir)
    text, meta = build_brief(checkpoint_dir, Path(args.loop_root))
    out = Path(args.out) if args.out else checkpoint_dir / "repair-brief.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"repair brief written: {out} (loop {meta.get('loop_id')})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
