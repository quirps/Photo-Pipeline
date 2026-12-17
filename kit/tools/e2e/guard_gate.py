#!/usr/bin/env python
"""Full-gold guard gate: reject candidate stage changes that regress the gold set.

Compares a candidate ``birthmark_eval.py`` summary against a baseline summary:

* missing cases / fallback introduced -> regression
* paper birthmark-score increases beyond tolerance -> regression
* product-delta increases beyond tolerance -> regression
* stronger-eval regressions when both summaries carry them
  (outline/halo, remaining props, product detail loss, introduced spots, hanger loss)
* close-up cases are judged on product delta / lift / spots / fallback, not the
  backdrop birth-mark score (which is noisy on non-paper close-ups)

Exit code 0 when the guard passes, 1 on regression, 2 on bad input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _fmt(value) -> str:
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".")
    return str(value)


def compare_summaries(
    base: dict,
    cand: dict,
    max_regressions: int = 0,
    baseline_path: str = "",
    candidate_path: str = "",
) -> dict:
    base_cases = {str(c.get("tag") or ""): c for c in base.get("cases") or [] if c.get("tag")}
    cand_cases = {str(c.get("tag") or ""): c for c in cand.get("cases") or [] if c.get("tag")}
    missing = sorted(t for t in base_cases if t not in cand_cases)
    extra = sorted(t for t in cand_cases if t not in base_cases)

    regressions: list[dict] = []
    warnings: list[dict] = []

    def add(reg_list: list[dict], tag: str, kind: str, metric: str, old: float, new: float, row: dict, note: str = ""):
        reg_list.append(
            {
                "tag": tag,
                "kind": kind,
                "metric": metric,
                "baseline": round(old, 3),
                "candidate": round(new, 3),
                "delta": round(new - old, 3),
                "category": row.get("category", ""),
                "closeup_guard": bool(row.get("closeup_guard")),
                "note": note,
            }
        )

    for tag in sorted(base_cases):
        if tag not in cand_cases:
            continue
        b = base_cases[tag]
        c = cand_cases[tag]
        closeup = bool(b.get("closeup_guard")) and bool(c.get("closeup_guard"))

        # Fallback introduced (always a regression).
        if bool(c.get("fallback")) and not bool(b.get("fallback")):
            add(regressions, tag, "regression", "fallback", 0.0, 1.0, c, "new fallback")

        old_score = _num(b.get("birthmark_score"))
        new_score = _num(c.get("birthmark_score"))
        if closeup:
            if new_score > old_score + max(4.0, 0.25 * max(old_score, 1.0)):
                add(warnings, tag, "warning", "birthmark_score(closeup)", old_score, new_score, c)
        else:
            if new_score > old_score + max(2.0, 0.10 * max(old_score, 1.0)):
                add(regressions, tag, "regression", "birthmark_score", old_score, new_score, c)

        old_prod = _num(b.get("product_delta_mean"))
        new_prod = _num(c.get("product_delta_mean"))
        if new_prod > old_prod + max(0.75, 0.15 * max(old_prod, 1.0)):
            add(regressions, tag, "regression", "product_delta_mean", old_prod, new_prod, c)

        old_loss = _num(b.get("product_detail_loss_pct"))
        new_loss = _num(c.get("product_detail_loss_pct"))
        if "product_detail_loss_pct" in b and "product_detail_loss_pct" in c:
            if new_loss > old_loss + max(3.0, 0.20 * max(old_loss, 1.0)):
                add(regressions, tag, "regression", "product_detail_loss_pct", old_loss, new_loss, c)

        old_changed = _num(b.get("product_detail_changed_pct"))
        new_changed = _num(c.get("product_detail_changed_pct"))
        if "product_detail_changed_pct" in b and "product_detail_changed_pct" in c:
            if new_changed > old_changed + max(4.0, 0.20 * max(old_changed, 1.0)):
                add(regressions, tag, "regression", "product_detail_changed_pct", old_changed, new_changed, c)
        elif new_changed >= 12.0:
            add(warnings, tag, "warning", "product_detail_changed_pct", old_changed, new_changed, c, "no baseline metric")

        if not closeup:
            old_outline = _num(b.get("outline_score"))
            new_outline = _num(c.get("outline_score"))
            if "outline_score" in b and "outline_score" in c:
                if new_outline > old_outline + max(5.0, 0.25 * max(old_outline, 1.0)):
                    add(regressions, tag, "regression", "outline_score", old_outline, new_outline, c)
            elif new_outline >= 8.0:
                add(warnings, tag, "warning", "outline_score", old_outline, new_outline, c, "no baseline metric")

            old_prop = _num(b.get("prop_score"))
            new_prop = _num(c.get("prop_score"))
            if "prop_score" in b and "prop_score" in c:
                if new_prop > old_prop + max(10.0, 0.25 * max(old_prop, 1.0)):
                    add(regressions, tag, "regression", "prop_score", old_prop, new_prop, c)
            elif new_prop >= 15.0:
                add(warnings, tag, "warning", "prop_score", old_prop, new_prop, c, "no baseline metric")

        old_spot = _num(b.get("product_spot_score"))
        new_spot = _num(c.get("product_spot_score"))
        if "product_spot_score" in b and "product_spot_score" in c:
            if new_spot > old_spot + max(12.0, 0.25 * max(old_spot, 1.0)):
                add(regressions, tag, "regression", "product_spot_score", old_spot, new_spot, c)
        elif new_spot >= 20.0:
            add(warnings, tag, "warning", "product_spot_score", old_spot, new_spot, c, "no baseline metric")

        old_hanger = _num(b.get("hanger_loss_pct"))
        new_hanger = _num(c.get("hanger_loss_pct"))
        if "hanger_loss_pct" in b and "hanger_loss_pct" in c:
            if new_hanger > old_hanger + max(12.0, 0.25 * max(old_hanger, 1.0)):
                add(regressions, tag, "regression", "hanger_loss_pct", old_hanger, new_hanger, c)
        if "hanger_state" not in b:
            if c.get("hanger_state") == "partial":
                add(warnings, tag, "warning", "hanger_partial", 0.0, 1.0, c, "no baseline metric")
        elif b.get("hanger_state") != "partial" and c.get("hanger_state") == "partial":
            add(regressions, tag, "regression", "hanger_partial", 0.0, 1.0, c, "partial hanger removal")

        if "erased_attached_pct" in b and "erased_attached_pct" in c:
            old_erased = _num(b.get("erased_attached_pct"))
            new_erased = _num(c.get("erased_attached_pct"))
            if new_erased > old_erased + max(0.15, 0.25 * max(old_erased, 1.0)):
                add(regressions, tag, "regression", "erased_attached_pct", old_erased, new_erased, c)

        if "mark_score" in b and "mark_score" in c and not closeup:
            old_mark = _num(b.get("mark_score"))
            new_mark = _num(c.get("mark_score"))
            if new_mark > old_mark + max(2.0, 0.15 * max(old_mark, 1.0)):
                add(regressions, tag, "regression", "mark_score", old_mark, new_mark, c)

        if "shadow_score" in b and "shadow_score" in c and not closeup:
            old_shadow = _num(b.get("shadow_score"))
            new_shadow = _num(c.get("shadow_score"))
            if new_shadow > old_shadow + max(5.0, 0.25 * max(old_shadow, 1.0)):
                add(regressions, tag, "regression", "shadow_score", old_shadow, new_shadow, c)

    # Global gates (missing cases, fallback count, aggregate paper score).
    base_fb = int(base.get("fallback_cases") or sum(1 for c in base_cases.values() if c.get("fallback")))
    cand_fb = int(cand.get("fallback_cases") or sum(1 for c in cand_cases.values() if c.get("fallback")))
    base_score = _num(base.get("paper_birthmark_score_total"))
    cand_score = _num(cand.get("paper_birthmark_score_total"))
    score_tolerance = max(5.0, 0.02 * max(base_score, 1.0))
    checks = [
        {
            "name": "missing_cases",
            "passed": not missing,
            "detail": f"missing={len(missing)} (baseline {len(base_cases)}, candidate {len(cand_cases)})",
        },
        {
            "name": "fallback_count",
            "passed": cand_fb <= base_fb,
            "detail": f"{base_fb} -> {cand_fb}",
        },
        {
            "name": "paper_birthmark_score_total",
            "passed": cand_score <= base_score + score_tolerance,
            "detail": f"{base_score:.2f} -> {cand_score:.2f} (tolerance +{score_tolerance:.2f})",
        },
        {
            "name": "case_regressions",
            "passed": len(regressions) <= int(max_regressions),
            "detail": f"{len(regressions)} regressions (allowed {max_regressions})",
        },
    ]
    failed_checks = [c for c in checks if not c["passed"]]
    passed = not failed_checks
    reason = "ok" if passed else "; ".join(f"{c['name']}: {c['detail']}" for c in failed_checks)
    return {
        "passed": passed,
        "reason": reason,
        "baseline": baseline_path,
        "candidate": candidate_path,
        "baseline_count": len(base_cases),
        "candidate_count": len(cand_cases),
        "missing_tags": missing,
        "extra_tags": extra,
        "checks": checks,
        "case_regressions": regressions,
        "warnings": warnings,
        "max_regressions": int(max_regressions),
        "global": {
            "fallback_cases": {"baseline": base_fb, "candidate": cand_fb},
            "paper_birthmark_score_total": {"baseline": round(base_score, 2), "candidate": round(cand_score, 2)},
            "paper_product_delta_mean": {
                "baseline": round(_num(base.get("paper_product_delta_mean")), 3),
                "candidate": round(_num(cand.get("paper_product_delta_mean")), 3),
            },
            "closeup_product_delta_mean": {
                "baseline": round(_num(base.get("closeup_product_delta_mean")), 3),
                "candidate": round(_num(cand.get("closeup_product_delta_mean")), 3),
            },
            "paper_outline_score_total": {
                "baseline": round(_num(base.get("paper_outline_score_total")), 2),
                "candidate": round(_num(cand.get("paper_outline_score_total")), 2),
            },
            "paper_prop_score_total": {
                "baseline": round(_num(base.get("paper_prop_score_total")), 2),
                "candidate": round(_num(cand.get("paper_prop_score_total")), 2),
            },
        },
    }


def write_markdown(result: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Gold guard gate",
        "",
        f"- **Passed:** {result.get('passed')}",
        f"- **Reason:** {result.get('reason')}",
        f"- **Baseline:** `{result.get('baseline')}`",
        f"- **Candidate:** `{result.get('candidate')}`",
        f"- **Cases:** {result.get('baseline_count')} -> {result.get('candidate_count')} | missing {len(result.get('missing_tags') or [])}",
        f"- **Case regressions:** {len(result.get('case_regressions') or [])} | warnings: {len(result.get('warnings') or [])}",
        "",
        "## Checks",
        "",
        "| Check | Passed | Detail |",
        "|---|---|---|",
    ]
    for check in result.get("checks") or []:
        lines.append(f"| `{check.get('name')}` | {check.get('passed')} | {check.get('detail')} |")
    lines += [
        "",
        "## Regressions",
        "",
    ]
    for item in result.get("case_regressions") or []:
        lines.append(
            f"- `{item.get('tag')}` [{item.get('category')}] `{item.get('metric')}` "
            f"{_fmt(item.get('baseline'))} -> {_fmt(item.get('candidate'))} "
            f"(delta {item.get('delta'):+.3f}){' - ' + item.get('note') if item.get('note') else ''}"
        )
    if not result.get("case_regressions"):
        lines.append("- none")
    if result.get("warnings"):
        lines += ["", "## Warnings", ""]
        for item in result.get("warnings") or []:
            lines.append(
                f"- `{item.get('tag')}` `{item.get('metric')}` "
                f"{_fmt(item.get('baseline'))} -> {_fmt(item.get('candidate'))}"
            )
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--md", default="")
    ap.add_argument("--max-regressions", type=int, default=0)
    args = ap.parse_args()
    base_path = Path(args.baseline)
    cand_path = Path(args.candidate)
    try:
        base = json.loads(base_path.read_text(encoding="utf-8-sig"))
        cand = json.loads(cand_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        print(f"guard_gate: cannot read summaries: {exc}", file=sys.stderr)
        return 2
    result = compare_summaries(
        base, cand, max_regressions=args.max_regressions,
        baseline_path=str(base_path), candidate_path=str(cand_path),
    )
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    if args.md:
        write_markdown(result, Path(args.md))
    print(
        f"guard_gate passed={result['passed']} regressions={len(result['case_regressions'])} "
        f"warnings={len(result['warnings'])} reason={result['reason']}"
    )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
