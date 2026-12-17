from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "kit" / "tools" / "e2e"
if str(E2E) not in sys.path:
    sys.path.insert(0, str(E2E))

import birthmark_loop as bl
import guard_gate
import repair_brief


def test_stronger_eval_failure_modes_and_pass_gate():
    paper = {
        "tag": "x",
        "status": "ok",
        "category": "paper_product",
        "birthmark_score": 0.0,
        "product_delta_mean": 0.0,
        "outline_score": 12.0,
        "prop_score": 0.0,
        "hanger_loss_pct": 0.0,
        "closeup_guard": False,
    }
    modes = bl._failure_modes(paper, "")
    assert "outline_halo" in modes
    assert bl._quality_pass(paper, "") is False

    # Calibration: low-score (<10) outlines are not failures.
    low_outline = dict(paper, outline_score=6.0)
    assert "outline_halo" not in bl._failure_modes(low_outline, "")
    assert bl._quality_pass(low_outline, "") is True

    paper_outline_clean = dict(paper, outline_score=0.0, prop_score=12.0, changed_pct_gt8=3.0)
    assert "background_objects_remaining" in bl._failure_modes(paper_outline_clean, "")
    assert bl._quality_pass(paper_outline_clean, "") is False

    # Calibration: a high prop score alone on an unchanged frame is not a prop failure.
    prop_no_change = dict(paper, outline_score=0.0, prop_score=12.0, changed_pct_gt8=0.0)
    assert "background_objects_remaining" not in bl._failure_modes(prop_no_change, "")
    assert bl._quality_pass(prop_no_change, "") is True

    damaged = dict(paper, outline_score=0.0, product_delta_mean=1.0, product_detail_changed_pct=12.0)
    assert "product_damage" in bl._failure_modes(damaged, "")
    assert bl._quality_pass(damaged, "") is False

    closeup = {
        "tag": "c",
        "status": "ok",
        "category": "apparel_macro_closeup",
        "birthmark_score": 0.0,
        "product_delta_mean": 0.0,
        "product_spot_score": 12.0,
        "product_lift_mean": 0.0,
        "changed_pct_gt8": 3.0,
        "closeup_guard": True,
    }
    assert "closeup_artifact" in bl._failure_modes(closeup, "")
    assert bl._quality_pass(closeup, "") is False

    hanger = {
        "tag": "h",
        "status": "ok",
        "category": "hanger_apparel",
        "birthmark_score": 0.0,
        "product_delta_mean": 0.0,
        "hanger_loss_pct": 20.0,
        "closeup_guard": False,
    }
    assert "hanger_artifact" in bl._failure_modes(hanger, "removing part of hanger")
    assert bl._quality_pass(hanger, "removing part of hanger") is False


def _summary(cases, total_score=None, fallback=0):
    return {
        "count": len(cases),
        "cases": cases,
        "paper_birthmark_score_total": total_score if total_score is not None else sum(float(c.get("birthmark_score") or 0) for c in cases),
        "fallback_cases": fallback,
    }


def test_guard_gate_flags_regressions_and_missing_cases():
    base = _summary([
        {"tag": "a", "birthmark_score": 10.0, "product_delta_mean": 0.1, "category": "paper_product"},
        {"tag": "b", "birthmark_score": 0.0, "product_delta_mean": 0.1, "category": "paper_product"},
    ])
    same = _summary(base["cases"])
    ok = guard_gate.compare_summaries(base, same)
    assert ok["passed"] is True

    regressed = _summary([
        {"tag": "a", "birthmark_score": 16.0, "product_delta_mean": 0.1, "category": "paper_product"},
        {"tag": "b", "birthmark_score": 0.0, "product_delta_mean": 0.1, "category": "paper_product"},
    ])
    bad = guard_gate.compare_summaries(base, regressed)
    assert bad["passed"] is False
    assert any(r["tag"] == "a" and r["metric"] == "birthmark_score" for r in bad["case_regressions"])

    missing = _summary([base["cases"][0]])
    miss = guard_gate.compare_summaries(base, missing)
    assert miss["passed"] is False
    assert miss["missing_tags"] == ["b"]


def test_repair_brief_contains_directives_and_cases(tmp_path):
    checkpoint = tmp_path / "cp"
    checkpoint.mkdir()
    (checkpoint / "directives.md").write_text("- fix backdrop first\n", encoding="utf-8")
    latest = {
        "loop_id": "demo",
        "iteration": 1,
        "status": "completed",
        "exit_reason": "completed",
        "stage_hash": "abc",
        "model": "m",
        "target_pass_rate": 0.95,
        "summary": {
            "count": 1,
            "ok": 1,
            "changes": {"unchanged": 1},
            "pass_rate": 0.0,
            "timing_p50_s": 1.0,
            "timing_p95_s": 2.0,
            "timing_mean_s": 1.5,
            "elapsed_s": 2.0,
            "failure_modes": {"backdrop_patch": {"count": 1, "paper_score_total": 10.0, "product_delta_total": 0.0, "action": "fix it"}},
            "next_focus": ["`backdrop_patch` (1 cases, paper score 10.00): fix it"],
            "failed_cases": [{"tag": "t1", "status": "ok", "change": "unchanged", "failure_modes": ["backdrop_patch"], "score": 10.0, "product_delta": 0.0, "comment": "birthmark"}],
        },
    }
    (checkpoint / "latest.json").write_text(json.dumps(latest), encoding="utf-8")
    text, meta = repair_brief.build_brief(checkpoint, tmp_path / "loops")
    assert meta["loop_id"] == "demo"
    assert "fix backdrop first" in text
    assert "`t1`" in text
    assert "backdrop_patch" in text
