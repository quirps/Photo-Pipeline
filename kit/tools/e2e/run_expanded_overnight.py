"""Run the expanded gold-set evaluation overnight and write a compact verdict report.

Usage:
  python kit\\tools\\e2e\\run_expanded_overnight.py
"""
from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
E2E = Path(__file__).resolve().parent


def write_report(out_dir: Path) -> None:
    summary_path = out_dir / "summary.json"
    if not summary_path.is_file():
        print("no summary.json produced; skipping report")
        return
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    sys.path.insert(0, str(E2E))
    import birthmark_loop as bl

    records = []
    for rec in summary.get("cases") or []:
        r = dict(rec)
        r.setdefault("status", "ok")
        records.append(r)

    fails = []
    modes = collections.Counter()
    mode_examples: dict[str, list[str]] = collections.defaultdict(list)
    for r in records:
        ok = bl._quality_pass(r, "")
        m = bl._failure_modes(r, "")
        for mode in m:
            modes[mode] += 1
            if len(mode_examples[mode]) < 8:
                mode_examples[mode].append(r.get("tag") or "")
        if not ok:
            fails.append((r, m))

    def _num(r: dict, key: str) -> float:
        try:
            return float(r.get(key) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    total = len(records)
    passed = total - len(fails)
    report = {
        "dataset": summary.get("dataset"),
        "count": total,
        "passed": passed,
        "failed": len(fails),
        "pass_rate_pct": round(100.0 * passed / max(1, total), 1),
        "elapsed_s": summary.get("elapsed_s"),
        "model": summary.get("model"),
        "max_dim": summary.get("max_dim"),
        "failure_modes": dict(modes.most_common()),
        "hanger_partial_cases": summary.get("hanger_partial_cases"),
        "hanger_kept_cases": summary.get("hanger_kept_cases"),
        "hanger_removed_cases": summary.get("hanger_removed_cases"),
        "erased_attached_cases": summary.get("erased_attached_cases"),
        "paper_mark_score_total": summary.get("paper_mark_score_total"),
        "paper_shadow_score_total": summary.get("paper_shadow_score_total"),
        "phantom_metric_cases": summary.get("phantom_metric_cases"),
        "top_failures": [],
        "top_erasure_candidates": [],
    }
    for r, m in sorted(
        fails,
        key=lambda x: -(
            _num(x[0], "mark_score")
            + _num(x[0], "shadow_score")
            + _num(x[0], "outline_score")
            + _num(x[0], "prop_score")
            + _num(x[0], "erased_attached_score")
        ),
    )[:50]:
        report["top_failures"].append({
            "tag": r.get("tag"),
            "category": r.get("category"),
            "modes": m,
            "mark": r.get("mark_score"),
            "shadow": r.get("shadow_score"),
            "outline": r.get("outline_score"),
            "outline_kind": r.get("outline_kind"),
            "prop": r.get("prop_score"),
            "hanger_state": r.get("hanger_state"),
            "hanger_loss_pct": r.get("hanger_loss_pct"),
            "erased_pct": r.get("erased_attached_pct"),
            "erased_score": r.get("erased_attached_score"),
            "product_delta": r.get("product_delta_mean"),
            "spot": r.get("product_spot_score"),
        })

    erasure = sorted(
        records,
        key=lambda r: -(_num(r, "erased_attached_score")),
    )[:25]
    for r in erasure:
        if _num(r, "erased_attached_score") <= 0:
            break
        report["top_erasure_candidates"].append({
            "tag": r.get("tag"),
            "category": r.get("category"),
            "erased_pct": r.get("erased_attached_pct"),
            "erased_score": r.get("erased_attached_score"),
            "mark": r.get("mark_score"),
            "shadow": r.get("shadow_score"),
            "outline": r.get("outline_score"),
            "outline_kind": r.get("outline_kind"),
            "prop": r.get("prop_score"),
            "changed_pct": r.get("changed_pct_gt8"),
        })

    (out_dir / "overnight-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [
        f"# Expanded overnight evaluation — {out_dir.name}",
        "",
        f"- Cases: **{total}** | pass **{passed}** ({report['pass_rate_pct']}%) | fail **{len(fails)}**",
        f"- Model: `{report['model']}` | max_dim {report['max_dim']} | elapsed {report['elapsed_s']}s",
        f"- Mark score total {report['paper_mark_score_total']} | shadow score total {report['paper_shadow_score_total']}",
        f"- Hanger: kept {report['hanger_kept_cases']} | partial {report['hanger_partial_cases']} | removed {report['hanger_removed_cases']}",
        f"- Erased-attached candidates {report['erased_attached_cases']} | phantom metric cases {report['phantom_metric_cases']}",
        "",
        "## Failure modes",
        "",
        "| Mode | Cases | Examples |",
        "|---|---:|---|",
    ]
    for mode, count in sorted(modes.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| `{mode}` | {count} | {', '.join(mode_examples.get(mode, [])[:5])} |")
    lines += ["", "## Top failing cases", "", "| Tag | Category | Modes | mark | shadow | outline | prop | hanger | erased% | prodΔ |", "|---|---|---|---:|---:|---:|---:|---|---:|---:|"]
    for item in report["top_failures"]:
        lines.append(
            f"| `{item['tag']}` | {item['category']} | {', '.join(item['modes'])} | "
            f"{item['mark']} | {item['shadow']} | {item['outline']} ({item.get('outline_kind')}) | "
            f"{item['prop']} | {item.get('hanger_state')} {item.get('hanger_loss_pct')}% | "
            f"{item.get('erased_pct')} | {item.get('product_delta')} |"
        )
    lines += ["", "## Top erased-attached candidates (review manually)", "", "| Tag | Category | erased% | score | changed% | other |", "|---|---|---:|---:|---:|---|"]
    for item in report["top_erasure_candidates"]:
        other = f"mark {item['mark']} shadow {item['shadow']} outline {item['outline']}({item.get('outline_kind')}) prop {item['prop']}"
        lines.append(
            f"| `{item['tag']}` | {item['category']} | {item['erased_pct']} | {item['erased_score']} | "
            f"{item['changed_pct']} | {other} |"
        )
    (out_dir / "overnight-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"report={out_dir / 'overnight-report.md'}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(ROOT / ".ai" / "harness" / "birthmark" / "sets" / "expanded-2026-12-15"))
    ap.add_argument("--out", default=str(ROOT / ".ai" / "harness" / "birthmark" / "expanded-overnight-2026-12-15"))
    ap.add_argument("--cache", default=str(ROOT / ".ai" / "harness" / "birthmark" / "maskcache"))
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_py = E2E / "birthmark_eval.py"
    cmd = [
        sys.executable,
        str(eval_py),
        "--dataset", str(args.dataset),
        "--expected-modes",
        "--max-dim", "900",
        "--workers", str(args.workers),
        "--cache", str(args.cache),
        "--out", str(out_dir),
    ]
    started = time.time()
    print("expanded overnight eval starting:", " ".join(cmd), flush=True)
    rc = subprocess.run(cmd, cwd=str(ROOT)).returncode
    print(f"eval finished rc={rc} elapsed={round(time.time()-started,1)}s", flush=True)
    if rc == 0:
        write_report(out_dir)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
