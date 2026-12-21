#!/usr/bin/env python
from __future__ import annotations

import argparse
import csv
import json
import multiprocessing as mp
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "kit" / "tools" / "e2e"
SERVER = ROOT / "kit" / "server"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stage_hash() -> str:
    import hashlib

    p = SERVER / "stage.py"
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.is_file() else ""


def _worker_main(conn) -> None:
    if str(E2E) not in sys.path:
        sys.path.insert(0, str(E2E))
    if str(SERVER) not in sys.path:
        sys.path.insert(0, str(SERVER))
    try:
        import birthmark_eval as be

        while True:
            try:
                job = conn.recv()
            except EOFError:
                break
            if job is None:
                break
            try:
                rec = be._eval_case(job)
                conn.send(("ok", rec))
            except BaseException as exc:  # noqa: BLE001
                conn.send(("error", f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1200:]}"))
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _read_json(path: Path, default):
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    return default


def _append_jsonl(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _load_marks(args) -> dict[str, dict]:
    events: list[dict] = []
    if args.marks_url:
        try:
            from urllib.request import urlopen

            with urlopen(args.marks_url, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            events = data.get("events") if isinstance(data, dict) else (data or [])
        except Exception:  # noqa: BLE001
            events = []
    if not events and args.marks_file:
        p = Path(args.marks_file)
        if p.is_file():
            if p.suffix == ".jsonl":
                for line in p.read_text(encoding="utf-8-sig").splitlines():
                    if line.strip():
                        try:
                            events.append(json.loads(line))
                        except ValueError:
                            pass
            else:
                data = _read_json(p, [])
                events = data.get("events") if isinstance(data, dict) else (data or [])
    if not events:
        p = ROOT / "data" / "learning" / "feedback.jsonl"
        if p.is_file():
            for line in p.read_text(encoding="utf-8-sig").splitlines():
                if not line.strip():
                    continue
                try:
                    evt = json.loads(line)
                except ValueError:
                    continue
                if str(evt.get("part") or "") == "GOLD-REPORT":
                    events.append(evt)
    latest: dict[str, dict] = {}
    for evt in events:
        if not isinstance(evt, dict):
            continue
        tag = str(evt.get("frameId") or "").strip()
        if not tag:
            continue
        latest[tag] = evt
    marks: dict[str, dict] = {}
    for tag, evt in latest.items():
        if str(evt.get("kind") or "") == "gold-unmark":
            continue
        af = evt.get("autoFix") if isinstance(evt.get("autoFix"), dict) else {}
        marks[tag] = {
            "tag": tag,
            "comment": str(evt.get("text") or af.get("comment") or ""),
            "kind": str(evt.get("kind") or ""),
            "updated_at": str(evt.get("receivedAt") or evt.get("capturedAt") or ""),
            "bucket": str(af.get("bucket") or ""),
            "category": str(af.get("category") or ""),
            "score": af.get("score"),
            "product_delta_mean": af.get("product_delta_mean"),
        }
    return marks


def _cases_from_manifest(gold_set: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    manifest = gold_set / "manifest.csv"
    if manifest.is_file():
        for row in csv.DictReader(manifest.open(encoding="utf-8")):
            out[row["id"]] = row
    return out


def _build_jobs(
    tags: list[str],
    manifest: dict[str, dict],
    gold_set: Path,
    out_dir: Path,
    cache_dir: Path,
    max_dim: int,
) -> tuple[list[dict], list[dict]]:
    jobs: list[dict] = []
    missing: list[dict] = []
    for tag in tags:
        row = manifest.get(tag)
        if not row:
            missing.append({"tag": tag, "reason": "missing_from_manifest"})
            continue
        orig = gold_set / str(row.get("gold_path") or "")
        if not orig.is_file():
            missing.append({"tag": tag, "reason": "missing_source_file", "path": str(orig)})
            continue
        expected = str(row.get("expected_mode") or "wash_heal")
        glass = str(row.get("glass") or "").strip().lower() in ("yes", "true", "1")
        force_closeup = expected == "closeup_guard"
        mode = "closeup_guard" if force_closeup else expected
        jobs.append(
            {
                "tag": tag,
                "orig": str(orig),
                "out_dir": str(out_dir),
                "cache_dir": str(cache_dir),
                "mode": mode,
                "max_dim": max_dim,
                "glass": glass,
                "force_closeup": force_closeup,
                "bucket": str(row.get("bucket") or ""),
                "category": str(row.get("category") or ""),
                "expected_mode": expected,
                "operator_label": str(row.get("operator_label") or ""),
                "operator_note": str(row.get("operator_note") or ""),
            }
        )
    return jobs, missing


def _classify_change(old: dict | None, new: dict) -> str:
    if not old:
        return "new"
    old_score = float(old.get("birthmark_score") or 0.0)
    new_score = float(new.get("birthmark_score") or 0.0)
    old_prod = float(old.get("product_delta_mean") or 0.0)
    new_prod = float(new.get("product_delta_mean") or 0.0)
    old_fb = bool(old.get("fallback"))
    new_fb = bool(new.get("fallback"))
    if new_fb and not old_fb:
        return "regressed"
    if old_score > 0.5 and new_score <= 0.5 and new_prod <= max(old_prod, 0.5):
        return "fixed"
    if new_score > old_score + max(1.0, old_score * 0.25):
        return "regressed"
    if new_prod > old_prod + 2.0:
        return "regressed"
    if new_score < old_score - 0.5 or (old_prod >= 2.0 and new_prod < old_prod * 0.5):
        return "improved"
    return "unchanged"


# Visual-vs-metric calibration. Phantom metric noise is suppressed when the
# staged frame barely changed; cast shadows are judged separately from marks.
PHANTOM_CHANGED_PCT = 0.15
SHADOW_RESIDUE_FAIL = 8.0
OUTLINE_HALO_FAIL = 10.0
PROP_FAIL = 10.0
PROP_MIN_CHANGED_PCT = 2.0
CLOSEUP_SPOT_MIN_CHANGED_PCT = 2.0
EDGE_SHADOW_DELTA_FAIL = 1.5
INNER_RIM_ROUGHNESS_FAIL = 2.5
SUBTLE_EDIT_CHANGED_PCT = 8.0
ABS_SHADOW_FAIL = float(os.environ.get("PIPELINE_ABS_SHADOW_FAIL", "8.0"))
RIM_SHADOW_FAIL = float(os.environ.get("PIPELINE_RIM_SHADOW_FAIL", "3.0"))
ERASED_ATTACHED_PCT_FAIL = 1.0
ERASED_ATTACHED_SCORE_FAIL = 8.0
ERASED_ATTACHED_STRONG_EDGE = 150.0
ERASED_ATTACHED_STRONG_CHROMA = 5.0
ERASED_BORDER_PCT_FAIL = 0.25


def _erased_attached_signal(rec: dict) -> bool:
    if rec.get("closeup_guard"):
        return False
    erased_pct = float(rec.get("erased_attached_pct") or 0.0)
    erased_score = float(rec.get("erased_attached_score") or 0.0)
    if erased_pct >= ERASED_ATTACHED_PCT_FAIL and erased_score >= ERASED_ATTACHED_SCORE_FAIL:
        return True
    if erased_pct >= 0.08:
        for comp in rec.get("erased_attached") or []:
            if not isinstance(comp, dict):
                continue
            try:
                area = float(comp.get("area_pct") or 0.0)
                edge = float(comp.get("edge90") or 0.0)
                chroma = float(comp.get("chroma") or 0.0)
            except (TypeError, ValueError):
                continue
            if (
                area >= 0.08
                and edge >= ERASED_ATTACHED_STRONG_EDGE
                and chroma >= ERASED_ATTACHED_STRONG_CHROMA
            ):
                return True
    return False


def _erased_border_signal(rec: dict) -> bool:
    if rec.get("closeup_guard"):
        return False
    return float(rec.get("erased_border_pct") or 0.0) >= ERASED_BORDER_PCT_FAIL


def _hanger_partial(rec: dict, comment: str = "") -> bool:
    if rec.get("closeup_guard"):
        return False
    category = str(rec.get("category") or "").lower()
    text = (comment or "").lower()
    is_hanger = bool(rec.get("hanger_present")) or "hanger" in category or "hanger" in text
    state = str(rec.get("hanger_state") or "")
    if state:
        # The geometry detector already restricted candidates to thin top-zone
        # structures outside the product mask; a partial edit is a failure.
        return state == "partial"
    # Backward-compatible fallback for legacy records without hanger_state.
    loss = float(rec.get("hanger_loss_pct") or 0.0)
    if is_hanger:
        return 15.0 < loss < 90.0
    return False


def _is_phantom(rec: dict) -> bool:
    if "changed_pct_gt8" not in rec:
        return False
    if float(rec.get("changed_pct_gt8") or 0.0) >= PHANTOM_CHANGED_PCT:
        return False
    return bool(
        float(rec.get("birthmark_score") or 0.0) > 0.5
        or float(rec.get("outline_score") or 0.0) >= OUTLINE_HALO_FAIL
        or float(rec.get("prop_score") or 0.0) >= PROP_FAIL
    )


def _failure_modes(rec: dict, comment: str) -> list[str]:
    text = (comment or "").lower()
    status = str(rec.get("status") or "ok")
    modes: set[str] = set()
    if status == "missing":
        modes.add("missing_image")
    elif status in ("timeout", "error"):
        modes.add("eval_error")
    if rec.get("fallback"):
        modes.add("fallback_used")
    keyword_map = (
        ("hanger_artifact", ("hanger",)),
        ("background_objects_remaining", ("foreign object", "background not", "not removing", "clutter", "left in background", "objects in background")),
        ("closeup_washout", ("washed out", "wash out", "spotting", "spots", "overexpos", "too light", "too bright")),
        ("product_damage", ("removed feature", "features removed", "missing feature", "damaged", "erased", "cut off", "partially removed")),
        ("capture_unfixable", ("out of focus", "blurry", "blur", "not much we can do")),
        ("outline_halo", ("outline", "halo", "grey border", "gray border")),
        ("backdrop_patch", ("birth mark", "birthmark", "grey mark", "gray mark", "patch", "smudge", "ghost", "weird mark")),
    )
    for mode, needles in keyword_map:
        if any(needle in text for needle in needles):
            modes.add(mode)

    # Numeric failure-mode signals from the stronger evaluator. These add to
    # comment keywords instead of only firing when no comment matched.
    score = float(rec.get("birthmark_score") or 0.0)
    mark_score = float(rec["mark_score"]) if "mark_score" in rec else score
    shadow_score = float(rec.get("shadow_score") or 0.0)
    abs_shadow = float(rec.get("abs_shadow_score") or 0.0)
    rim_shadow = float(rec.get("rim_shadow_score") or 0.0)
    changed_pct = float(rec.get("changed_pct_gt8") or 0.0)
    erased_pct = float(rec.get("erased_attached_pct") or 0.0)
    erased_score = float(rec.get("erased_attached_score") or 0.0)
    prod = float(rec.get("product_delta_mean") or 0.0)
    detail_loss = float(rec.get("product_detail_loss_pct") or 0.0)
    detail_changed = float(rec.get("product_detail_changed_pct") or 0.0)
    outline = float(rec.get("outline_score") or 0.0)
    prop_score = float(rec.get("prop_score") or 0.0)
    prop_count = int(rec.get("prop_count") or 0)
    prop_area = float(rec.get("prop_area_pct") or 0.0)
    spot_score = float(rec.get("product_spot_score") or 0.0)
    lift = float(rec.get("product_lift_mean") or 0.0)
    hanger_loss = float(rec.get("hanger_loss_pct") or 0.0)
    edge_shadow = float(rec.get("edge_shadow_delta") or 0.0)
    category = str(rec.get("category") or "").lower()
    is_closeup = bool(rec.get("closeup_guard"))
    phantom = _is_phantom(rec)
    if rec.get("status") == "ok":
        damage = prod >= 2.0 or detail_loss >= 10.0 or detail_changed >= 10.0
        if not is_closeup and (
            _erased_attached_signal(rec) or _erased_border_signal(rec)
        ):
            damage = True
        if damage:
            modes.add("product_damage")
        if _hanger_partial(rec, comment):
            modes.add("hanger_artifact")
        if is_closeup:
            if prod >= 2.0 or lift >= 6.0:
                modes.add("closeup_washout")
            if spot_score >= 10.0 and changed_pct >= CLOSEUP_SPOT_MIN_CHANGED_PCT:
                modes.add("closeup_artifact")
        else:
            if rim_shadow >= RIM_SHADOW_FAIL:
                modes.add("shadow_residue")
            if not phantom:
                border_erased = _erased_border_signal(rec)
                if not border_erased:
                    if mark_score >= 5.0:
                        modes.add("backdrop_patch")
                    elif mark_score > 0.5:
                        modes.add("minor_backdrop_mark")
                    if shadow_score >= SHADOW_RESIDUE_FAIL or abs_shadow >= ABS_SHADOW_FAIL:
                        modes.add("shadow_residue")
                outline_kind = str(rec.get("outline_kind") or "halo")
                if outline >= OUTLINE_HALO_FAIL and outline_kind != "shadow_edge":
                    modes.add("outline_halo")
                prop_signal = changed_pct >= PROP_MIN_CHANGED_PCT and (
                    prop_score >= PROP_FAIL or (prop_count >= 1 and prop_area >= 0.75)
                )
                if prop_signal:
                    modes.add("background_objects_remaining")
                inner_rim = float(rec.get("inner_rim_roughness") or 0.0)
                subtle_rim = (
                    inner_rim >= INNER_RIM_ROUGHNESS_FAIL
                    and changed_pct < SUBTLE_EDIT_CHANGED_PCT
                )
                if (
                    (edge_shadow >= EDGE_SHADOW_DELTA_FAIL or subtle_rim)
                    and not border_erased
                ):
                    modes.add("edge_shadow_artifact")
    if not modes:
        if is_closeup:
            modes.add("closeup_review")
        elif phantom:
            modes.add("metric_noise_only")
        elif (
            mark_score <= 0.5
            and shadow_score < SHADOW_RESIDUE_FAIL
            and abs_shadow < ABS_SHADOW_FAIL
            and rim_shadow < RIM_SHADOW_FAIL
            and prod <= 2.0
            and outline < OUTLINE_HALO_FAIL
            and prop_score < PROP_FAIL
            and edge_shadow < EDGE_SHADOW_DELTA_FAIL
            and not _erased_attached_signal(rec)
            and not _erased_border_signal(rec)
        ):
            modes.add("clean_numeric")
        elif rec.get("status") == "ok":
            modes.add("visual_review")
    return sorted(modes)


def _quality_pass(rec: dict, comment: str = "") -> bool:
    if rec.get("status") != "ok" or rec.get("fallback"):
        return False
    prod = float(rec.get("product_delta_mean") or 0.0)
    if prod > 2.0:
        return False
    detail_changed = float(rec.get("product_detail_changed_pct") or 0.0)
    if detail_changed >= 10.0:
        return False
    # Hanger policy: whole hanger kept or fully removed is fine; partial fails.
    if _hanger_partial(rec, comment):
        return False
    if rec.get("closeup_guard"):
        if float(rec.get("product_lift_mean") or 0.0) >= 6.0:
            return False
        changed_pct = float(rec.get("changed_pct_gt8") or 0.0)
        if (
            float(rec.get("product_spot_score") or 0.0) >= 10.0
            and changed_pct >= CLOSEUP_SPOT_MIN_CHANGED_PCT
        ):
            return False
        return True
    if _erased_attached_signal(rec) or _erased_border_signal(rec):
        return False
    rim_shadow = float(rec.get("rim_shadow_score") or 0.0)
    # Phantom metric noise on a practically unchanged frame is not a failure,
    # but shadow bordering the product still counts even when little changed.
    if _is_phantom(rec) and rim_shadow < RIM_SHADOW_FAIL:
        return True
    mark_score = float(rec["mark_score"]) if "mark_score" in rec else float(rec.get("birthmark_score") or 0.0)
    shadow_score = float(rec.get("shadow_score") or 0.0)
    abs_shadow = float(rec.get("abs_shadow_score") or 0.0)
    if mark_score > 0.5:
        return False
    if (
        shadow_score >= SHADOW_RESIDUE_FAIL
        or abs_shadow >= ABS_SHADOW_FAIL
        or rim_shadow >= RIM_SHADOW_FAIL
    ):
        return False
    outline_score = float(rec.get("outline_score") or 0.0)
    if outline_score >= OUTLINE_HALO_FAIL and str(rec.get("outline_kind") or "halo") != "shadow_edge":
        return False
    changed_pct = float(rec.get("changed_pct_gt8") or 0.0)
    if changed_pct >= PROP_MIN_CHANGED_PCT and float(rec.get("prop_score") or 0.0) >= PROP_FAIL:
        return False
    inner_rim = float(rec.get("inner_rim_roughness") or 0.0)
    subtle_rim = (
        inner_rim >= INNER_RIM_ROUGHNESS_FAIL
        and changed_pct < SUBTLE_EDIT_CHANGED_PCT
    )
    if (
        (float(rec.get("edge_shadow_delta") or 0.0) >= EDGE_SHADOW_DELTA_FAIL
         or subtle_rim)
        and not _erased_border_signal(rec)
    ):
        return False
    return True


def _suggest_action(mode: str) -> str:
    return {
        "backdrop_patch": "Inspect top cases; fix wash paper field/mask margin around dark/thin objects and shadows.",
        "product_damage": "Inspect mask/guard; protect product or feature regions and enforce product_delta gate.",
        "background_objects_remaining": "Close-up/wash prop removal: detect and heal foreign objects while protecting product.",
        "closeup_washout": "Cap or skip lightness on close-ups; preserve dark/textured fabric luminance.",
        "hanger_artifact": "Whole-hanger preservation policy; never partial wire/hook removal.",
        "outline_halo": "Reduce feather/mask edge halo; add outline metric.",
        "fallback_used": "Inspect fallback cause (mask/paper gate); make fallback safe and visible.",
        "eval_error": "Check worker/case timeout and missing/corrupt input handling.",
        "missing_image": "Repair source manifest/path; missing cases are recorded and skipped safely.",
        "capture_unfixable": "Out of scope for staging; exclude from fix loop and note in review.",
        "closeup_artifact": "Check whether close-up score is a real artifact or metric noise; review image.",
        "closeup_review": "Human review of close-up result against comment.",
        "product_erasure_mask_miss": "Product part the mask missed was washed away (attached cord/tag/hanger); recover it into the mask and protect it.",
        "shadow_residue": "Shadow peel is partial/jagged; either remove the whole shadow cleanly or leave it consistent.",
        "edge_shadow_artifact": "Jagged dark shadow nubs remain along the product base edge; remove the edge shadow cleanly without biting the product.",
        "metric_noise_only": "Frame is practically unchanged; metric flags are field noise, ignore visual pass/fail.",
        "visual_review": "No threshold failure matched; inspect image to confirm.",
        "minor_backdrop_mark": "Low-priority backdrop polish; batch with backdrop_patch fix.",
        "clean_numeric": "No numeric failure; verify against saved comment if marked.",
    }.get(mode, "Review case.")


def _write_checkpoint(
    checkpoint_dir: Path,
    loop_id: str,
    state: dict,
    summary: dict | None,
    marks: dict[str, dict],
    baseline_path: str,
) -> None:
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    directives = checkpoint_dir / "directives.md"
    directive_text = directives.read_text(encoding="utf-8").strip() if directives.is_file() else ""
    payload = {
        "generated_at": _now(),
        "loop_id": loop_id,
        "status": state.get("status"),
        "exit_reason": state.get("exit_reason"),
        "iteration": state.get("iteration"),
        "completed": state.get("completed"),
        "total": state.get("total"),
        "elapsed_s": state.get("elapsed_s"),
        "last_case": state.get("last_case"),
        "frozen_modes": state.get("frozen_modes") or [],
        "mode_history": state.get("mode_history") or {},
        "guard": state.get("guard") or {},
        "stage_hash": state.get("stage_hash") or state.get("baseline_stage_hash"),
        "model": state.get("model"),
        "baseline_summary": baseline_path,
        "target_pass_rate": 0.95,
        "missing": state.get("missing") or [],
        "summary": summary or {},
        "directives": directive_text,
        "checkpoint": str(checkpoint_dir),
    }
    _write_json(checkpoint_dir / "latest.json", payload)
    lines = [
        f"# Gold eval loop checkpoint - {loop_id}",
        "",
        f"- **Generated:** {payload['generated_at']}",
        f"- **Status:** {payload['status']} ({payload['exit_reason']})",
        f"- **Iteration:** {payload['iteration']} | **Progress:** {payload['completed']}/{payload['total']}",
        f"- **Elapsed:** {payload.get('elapsed_s')}s | **Last case:** `{payload.get('last_case') or ''}`",
        f"- **Model:** {payload['model']} | **Stage hash:** `{payload['stage_hash']}`",
        f"- **Baseline:** `{baseline_path}`",
        f"- **Target pass rate:** 95%",
    ]
    if payload.get("frozen_modes"):
        lines.append(f"- **Frozen modes:** " + ", ".join(f"`{m}`" for m in payload["frozen_modes"]))
    if payload.get("guard"):
        g = payload["guard"]
        lines.append(f"- **Guard:** passed={g.get('passed')} regressions={len(g.get('case_regressions') or [])} reason={g.get('reason') or ''}")
    lines.append("")
    if directive_text:
        lines += ["## Operator directives", "", directive_text, ""]
    if summary:
        changes = summary.get("changes") or {}
        lines += [
            "## Iteration result",
            "",
            f"- Count: {summary.get('count')} | ok: {summary.get('ok')} | paper score total: {summary.get('paper_score_total')} | product delta total: {summary.get('paper_product_delta_total')}",
            f"- Changes: " + ", ".join(f"{k}={v}" for k, v in sorted(changes.items())),
            f"- Pass rate: {summary.get('pass_rate')}% ({summary.get('quality_pass')} / {summary.get('ok')} ok cases)",
            f"- Timing: p50 {summary.get('timing_p50_s')}s | p95 {summary.get('timing_p95_s')}s | mean {summary.get('timing_mean_s')}s | elapsed {summary.get('elapsed_s')}s",
            f"- Strong evals: outline {summary.get('outline_score_total', 0):.2f} | props {summary.get('prop_score_total', 0):.2f} ({summary.get('prop_cases', 0)} cases) | hanger_loss {summary.get('hanger_loss_cases', 0)} cases | detail_loss {summary.get('product_detail_loss_mean', 0):.2f} | closeup_spot {summary.get('closeup_product_spot_score_total', 0):.2f}",
            "",
            "### Failure modes",
            "",
            "| Failure mode | Cases | Paper score | Product delta | Suggested action |",
            "|---|---:|---:|---:|---|",
        ]
        for mode, info in sorted((summary.get("failure_modes") or {}).items(), key=lambda kv: (-kv[1].get("count", 0), kv[0])):
            lines.append(
                f"| `{mode}` | {info.get('count', 0)} | {info.get('paper_score_total', 0):.2f} | "
                f"{info.get('product_delta_total', 0):.2f} | {info.get('action', '')} |"
            )
        cal = summary.get("label_calibration") or {}
        if cal.get("labeled"):
            lines += [
                "",
                "### Operator label calibration",
                "",
                f"- Matched {cal.get('matched')} / {cal.get('labeled')} (" + str(cal.get("accuracy_pct")) + "%)",
            ]
            for item in cal.get("mismatches") or []:
                lines.append(
                    f"- `{item.get('tag')}` expected `{item.get('expected')}` got "
                    f"passed={item.get('passed')} modes={','.join(item.get('modes') or [])} "
                    f"[{item.get('reason')}]"
                )
        lines += ["", "### Next focus", ""]
        for item in summary.get("next_focus") or []:
            lines.append(f"- {item}")
        lines += ["", "### Cases to verify / fix", ""]
        for item in (summary.get("failed_cases") or [])[:40]:
            comment = item.get("comment") or ""
            lines.append(
                f"- `{item.get('tag')}` [{item.get('status')}/{item.get('change')}] "
                f"modes={','.join(item.get('failure_modes') or [])} score={item.get('score')} "
                f"prod={item.get('product_delta')} {('- ' + comment) if comment else ''}"
            )
        if summary.get("missing"):
            lines += ["", "### Missing / skipped", ""]
            for item in summary.get("missing") or []:
                lines.append(f"- `{item.get('tag')}`: {item.get('reason')}")
        lines.append("")
    lines += [
        "## Steering this loop",
        "",
        "- Mark cases and add comments in the birthmark report; the loop reads `data/learning/feedback.jsonl` (`part=GOLD-REPORT`).",
        "- Put free-form direction for the next iteration in `checkpoints/birthmark-loop/directives.md` (included in this checkpoint).",
        "- Resume safely with the same `--loop-id`; completed cases are skipped and missing files are recorded.",
        "",
    ]
    (checkpoint_dir / "latest.md").write_text("\n".join(lines), encoding="utf-8")
    history = checkpoint_dir / "history.md"
    row = (
        f"- {_now()} | `{loop_id}` | iter {state.get('iteration')} | {state.get('status')} "
        f"· progress {state.get('completed')}/{state.get('total')} | stage `{payload['stage_hash']}`"
    )
    if summary:
        row += f" | changes {summary.get('changes')} | pass {summary.get('pass_rate')}%"
    if state.get("status") != "running":
        prev = history.read_text(encoding="utf-8") if history.is_file() else "# Loop history\n\n"
        if not prev.rstrip().endswith(row):
            history.write_text(prev.rstrip() + "\n" + row + "\n", encoding="utf-8")


def _advance_state(state_path: Path, state: dict, events: Path, event: str, **extra) -> None:
    state["updated_at"] = _now()
    _write_json(state_path, state)
    _append_jsonl(events, {"ts": _now(), "event": event, **extra})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop-id", default="")
    ap.add_argument("--gold-set", default=str(ROOT / "gold-set"))
    ap.add_argument("--out-root", default=str(ROOT / ".ai" / "harness" / "birthmark" / "loop"))
    ap.add_argument("--checkpoint-dir", default=str(ROOT / "checkpoints" / "birthmark-loop"))
    ap.add_argument("--cache", default=str(ROOT / ".ai" / "harness" / "birthmark" / "maskcache"))
    ap.add_argument("--marks-url", default="http://127.0.0.1:8787/api/feedback?part=GOLD-REPORT&limit=5000")
    ap.add_argument("--marks-file", default="")
    ap.add_argument("--tags", default="")
    ap.add_argument("--baseline-summary", default=str(ROOT / ".ai" / "harness" / "birthmark" / "gold-birefnet-2026-12-14" / "summary.json"))
    ap.add_argument("--include-top", type=int, default=0)
    ap.add_argument("--max-dim", type=int, default=900)
    ap.add_argument("--case-timeout-seconds", type=float, default=120.0)
    ap.add_argument("--case-retries", type=int, default=1)
    ap.add_argument("--max-wall-minutes", type=float, default=30.0)
    ap.add_argument("--progress-timeout-seconds", type=float, default=180.0)
    ap.add_argument("--iterations", type=int, default=1)
    ap.add_argument("--fix-command", default="")
    ap.add_argument("--fixed-threshold", type=float, default=0.5)
    ap.add_argument("--allow-regressions", action="store_true", help="record regressions but do not stop the loop")
    ap.add_argument("--guard-summary", default="", help="optional candidate full-gold summary.json to gate on")
    ap.add_argument("--guard-baseline", default="", help="baseline summary for the guard gate (default: --baseline-summary)")
    ap.add_argument("--guard-command", default="", help="shell command to run full gold guard after an improved iteration; supports {out}, {iter}, {loop_id}")
    ap.add_argument("--guard-timeout-minutes", type=float, default=0.0, help="guard command timeout (0 = remaining wall budget, min 10m)")
    ap.add_argument("--guard-max-regressions", type=int, default=0)
    ap.add_argument("--stale-iterations", type=int, default=2, help="freeze a failure mode after this many stale iterations")
    args = ap.parse_args()

    loop_id = args.loop_id or ("loop-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    loop_dir = Path(args.out_root) / loop_id
    loop_dir.mkdir(parents=True, exist_ok=True)
    state_path = loop_dir / "state.json"
    events_path = loop_dir / "events.jsonl"
    checkpoint_dir = Path(args.checkpoint_dir)
    gold_set = Path(args.gold_set)
    manifest = _cases_from_manifest(gold_set)
    marks = _load_marks(args)
    baseline_summary = _read_json(Path(args.baseline_summary), {})
    baseline_tags = [str(c.get("tag") or "") for c in baseline_summary.get("cases") or []]
    baseline_map = {str(c.get("tag") or ""): c for c in baseline_summary.get("cases") or []}

    explicit = [t.strip() for t in args.tags.split(",") if t.strip()]
    if explicit:
        targets = explicit
    else:
        targets = sorted(marks)
        if args.include_top > 0:
            paper = [c for c in baseline_summary.get("cases") or [] if not c.get("closeup_guard")]
            paper.sort(key=lambda c: (-(float(c.get("birthmark_score") or 0.0)), str(c.get("tag") or "")))
            for rec in paper:
                tag = str(rec.get("tag") or "")
                if tag and tag not in targets:
                    targets.append(tag)
                if len(targets) >= len(marks) + args.include_top:
                    break
    if not targets:
        print("no marked/target cases; nothing to do")
        return 2

    state = _read_json(state_path, {})
    if not state:
        state = {
            "loop_id": loop_id,
            "objective": "Feedback-driven resumable birthmark stage evaluation loop",
            "status": "queued",
            "created_at": _now(),
            "updated_at": _now(),
            "baseline_summary": str(args.baseline_summary),
            "baseline_stage_hash": _stage_hash(),
            "model": os.environ.get("BGR_MODEL", "birefnet-general-lite"),
            "dataset": str(gold_set),
            "max_dim": args.max_dim,
            "targets": targets,
            "marks_count": len(marks),
            "missing": [],
            "completed": 0,
            "total": len(targets),
            "iteration": 1,
            "iterations_requested": args.iterations,
            "caps": {
                "case_timeout_seconds": args.case_timeout_seconds,
                "case_retries": args.case_retries,
                "max_wall_minutes": args.max_wall_minutes,
                "progress_timeout_seconds": args.progress_timeout_seconds,
                "iterations": args.iterations,
            },
        }
        _write_json(state_path, state)
        _append_jsonl(events_path, {"ts": _now(), "event": "loop_created", "targets": len(targets), "marks": len(marks)})
    else:
        state["status"] = "resuming"
        state["targets"] = sorted(set(state.get("targets") or []) | set(targets))
        state["total"] = len(state["targets"])
        _advance_state(state_path, state, events_path, "resume", completed=state.get("completed", 0), total=state["total"])

    wall_start = time.monotonic()
    wall_cap_s = float(args.max_wall_minutes) * 60.0
    ctx = mp.get_context("spawn")
    worker = None
    parent_conn = None

    def start_worker():
        nonlocal worker, parent_conn
        parent_conn, child_conn = ctx.Pipe()
        worker = ctx.Process(target=_worker_main, args=(child_conn,), daemon=False)
        worker.start()
        child_conn.close()

    def stop_worker():
        nonlocal worker, parent_conn
        try:
            if parent_conn is not None:
                try:
                    parent_conn.send(None)
                except Exception:
                    pass
                parent_conn.close()
        except Exception:
            pass
        if worker is not None and worker.is_alive():
            worker.join(timeout=3)
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=3)
        parent_conn = None
        worker = None

    last_iteration_summary = Path(args.baseline_summary)
    failed_iters = 0
    exit_reason = "completed"

    try:
        for iteration in range(int(state.get("iteration") or 1), int(args.iterations) + 1):
            iter_dir = loop_dir / f"iter-{iteration:02d}"
            iter_out = iter_dir / "images"
            iter_out.mkdir(parents=True, exist_ok=True)
            results_path = iter_dir / "results.jsonl"
            done: dict[str, dict] = {}
            if results_path.is_file():
                for line in results_path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("status") == "ok" and rec.get("tag"):
                        done[rec["tag"]] = rec
            jobs, missing = _build_jobs(
                state["targets"], manifest, gold_set, iter_out, Path(args.cache), args.max_dim
            )
            state["iteration"] = iteration
            state["missing"] = missing
            for item in missing:
                _append_jsonl(events_path, {"ts": _now(), "event": "case_missing", **item})
            pending = [j for j in jobs if j["tag"] not in done]
            state["status"] = "running"
            state["total"] = len(state["targets"])
            state["completed"] = len(done)
            state["stage_hash"] = _stage_hash()
            _advance_state(
                state_path,
                state,
                events_path,
                "iteration_start",
                iteration=iteration,
                targets=len(state["targets"]),
                pending=len(pending),
                missing=len(missing),
                stage_hash=state["stage_hash"],
            )
            iteration_start = time.monotonic()
            last_progress = time.monotonic()
            last_checkpoint = time.monotonic()
            attempts: dict[str, int] = {}
            if pending:
                start_worker()
            for idx, job in enumerate(pending, start=1):
                if time.monotonic() - wall_start > wall_cap_s:
                    exit_reason = "wall_clock_cap"
                    state["status"] = "paused_budget"
                    break
                if time.monotonic() - last_progress > args.progress_timeout_seconds:
                    exit_reason = "no_progress"
                    state["status"] = "paused_no_progress"
                    break
                tag = job["tag"]
                attempt = 0
                record = None
                while attempt <= args.case_retries and record is None:
                    attempt += 1
                    if worker is None or not worker.is_alive():
                        start_worker()
                    assert parent_conn is not None
                    parent_conn.send(job)
                    case_start = time.monotonic()
                    last_heartbeat = case_start
                    while True:
                        if parent_conn.poll(0.5):
                            status, payload = parent_conn.recv()
                            if status == "ok":
                                record = payload
                            else:
                                record = {"tag": tag, "status": "error", "attempts": attempt, "error": str(payload)[:2000]}
                            break
                        now = time.monotonic()
                        if now - case_start > args.case_timeout_seconds:
                            record = {
                                "tag": tag,
                                "status": "timeout",
                                "attempts": attempt,
                                "error": f"case exceeded {args.case_timeout_seconds:.0f}s",
                            }
                            stop_worker()
                            break
                        if now - last_heartbeat >= 15.0 and not (worker and worker.is_alive() and False):
                            last_heartbeat = now
                            state["elapsed_s"] = round(now - wall_start, 1)
                            state["last_event"] = "case_heartbeat"
                            state["last_case"] = tag
                            _write_json(state_path, state)
                            if now - last_checkpoint >= 15.0:
                                last_checkpoint = now
                                _write_checkpoint(checkpoint_dir, loop_id, state, None, marks, args.baseline_summary)
                        if now - wall_start > wall_cap_s:
                            record = {"tag": tag, "status": "paused_budget", "attempts": attempt}
                            break
                        if now - last_progress > args.progress_timeout_seconds:
                            record = {"tag": tag, "status": "paused_no_progress", "attempts": attempt}
                            break
                    if record and record.get("status") in ("error", "timeout") and attempt <= args.case_retries:
                        _append_jsonl(events_path, {"ts": _now(), "event": "case_retry", "tag": tag, "attempt": attempt, "error": record.get("error")})
                        record = None
                if record is None:
                    record = {"tag": tag, "status": "error", "attempts": attempt, "error": "no result"}
                rec_out = dict(record)
                rec_out.setdefault("tag", tag)
                rec_out.setdefault("status", "ok")
                rec_out["iteration"] = iteration
                rec_out["attempts"] = attempt
                rec_out["bucket"] = job.get("bucket", "")
                rec_out["category"] = job.get("category", "")
                rec_out["expected_mode"] = job.get("expected_mode", "")
                rec_out.setdefault("operator_label", job.get("operator_label", ""))
                rec_out.setdefault("operator_note", job.get("operator_note", ""))
                old = baseline_map.get(tag) if iteration == 1 else (done.get(tag))
                if iteration > 1:
                    prev_path = loop_dir / f"iter-{iteration - 1:02d}" / "results.jsonl"
                    if prev_path.is_file():
                        for line in reversed(prev_path.read_text(encoding="utf-8").splitlines()):
                            try:
                                prev_rec = json.loads(line)
                            except ValueError:
                                continue
                            if prev_rec.get("tag") == tag and prev_rec.get("status") == "ok":
                                old = prev_rec
                                break
                rec_out["change"] = _classify_change(old if rec_out.get("status") == "ok" else None, rec_out) if rec_out.get("status") == "ok" else rec_out.get("status")
                rec_out["baseline_score"] = (old or {}).get("birthmark_score")
                rec_out["baseline_product_delta"] = (old or {}).get("product_delta_mean")
                _append_jsonl(results_path, rec_out)
                done[tag] = rec_out
                last_progress = time.monotonic()
                state["completed"] = len(done)
                state["elapsed_s"] = round(time.monotonic() - wall_start, 1)
                state["last_case"] = tag
                state["last_event"] = "case_done"
                _write_json(state_path, state)
                _append_jsonl(
                    events_path,
                    {
                        "ts": _now(),
                        "event": "case_done",
                        "iteration": iteration,
                        "tag": tag,
                        "status": rec_out.get("status"),
                        "change": rec_out.get("change"),
                        "score": rec_out.get("birthmark_score"),
                        "product_delta": rec_out.get("product_delta_mean"),
                    },
                )
                if idx % 5 == 0 or idx == len(pending):
                    print(
                        f"[iter {iteration}] {len(done)}/{state['total']} tag={tag} "
                        f"status={rec_out.get('status')} change={rec_out.get('change')} "
                        f"score={rec_out.get('birthmark_score')}",
                        flush=True,
                    )
                if time.monotonic() - last_checkpoint >= 10.0 or idx == len(pending):
                    last_checkpoint = time.monotonic()
                    state["elapsed_s"] = round(last_checkpoint - wall_start, 1)
                    _write_json(state_path, state)
                    _write_checkpoint(checkpoint_dir, loop_id, state, None, marks, args.baseline_summary)
            if exit_reason in ("wall_clock_cap", "no_progress"):
                break
            stop_worker()
            records = list(done.values())
            ok_records = [r for r in records if r.get("status") == "ok"]
            papers = [r for r in ok_records if not r.get("closeup_guard")]
            changes: dict[str, int] = {}
            for rec in records:
                changes[str(rec.get("change") or "unknown")] = changes.get(str(rec.get("change") or "unknown"), 0) + 1
            score_total = round(sum(float(r.get("birthmark_score") or 0.0) for r in papers), 2)
            prod_total = round(sum(float(r.get("product_delta_mean") or 0.0) for r in papers), 2)
            timings = [float(r.get("elapsed_s") or 0.0) for r in records]

            def _pct_vals(values: list[float], q: float) -> float:
                if not values:
                    return 0.0
                ordered = sorted(values)
                idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * q))))
                return ordered[idx]

            outline_total = round(sum(float(r.get("outline_score") or 0.0) for r in papers), 2)
            prop_total = round(sum(float(r.get("prop_score") or 0.0) for r in papers), 2)
            prop_cases = sum(1 for r in papers if int(r.get("prop_count") or 0) > 0)
            hanger_loss_cases = sum(1 for r in records if float(r.get("hanger_loss_pct") or 0.0) >= 15.0)
            detail_loss_mean = round(
                sum(float(r.get("product_detail_loss_pct") or 0.0) for r in papers) / max(1, len(papers)), 2
            )
            closeups = [r for r in ok_records if r.get("closeup_guard")]
            closeup_spot_total = round(
                sum(float(r.get("product_spot_score") or 0.0) for r in closeups), 2
            )
            by_category: dict[str, dict] = {}
            for rec in ok_records:
                cat = str(rec.get("category") or "unknown")
                entry = by_category.setdefault(
                    cat,
                    {
                        "count": 0,
                        "closed": 0,
                        "paper_score_total": 0.0,
                        "product_delta_total": 0.0,
                        "outline_score_total": 0.0,
                        "prop_score_total": 0.0,
                    },
                )
                entry["count"] += 1
                if rec.get("change") in ("fixed", "improved"):
                    entry["closed"] += 1
                if not rec.get("closeup_guard"):
                    entry["paper_score_total"] = round(entry["paper_score_total"] + float(rec.get("birthmark_score") or 0.0), 2)
                    entry["product_delta_total"] = round(entry["product_delta_total"] + float(rec.get("product_delta_mean") or 0.0), 2)
                    entry["outline_score_total"] = round(entry["outline_score_total"] + float(rec.get("outline_score") or 0.0), 2)
                    entry["prop_score_total"] = round(entry["prop_score_total"] + float(rec.get("prop_score") or 0.0), 2)
            failure_modes: dict[str, dict] = {}
            failed_cases = []
            quality_pass = 0
            for r in records:
                tag = str(r.get("tag") or "")
                comment = (marks.get(tag) or {}).get("comment", "")
                modes = _failure_modes(r, comment)
                r["failure_modes"] = modes
                if _quality_pass(r, comment):
                    quality_pass += 1
                is_paper = not r.get("closeup_guard")
                for mode in modes:
                    entry = failure_modes.setdefault(
                        mode,
                        {
                            "count": 0,
                            "paper_score_total": 0.0,
                            "product_delta_total": 0.0,
                            "action": _suggest_action(mode),
                        },
                    )
                    entry["count"] += 1
                    if is_paper and r.get("status") == "ok":
                        entry["paper_score_total"] = round(entry["paper_score_total"] + float(r.get("birthmark_score") or 0.0), 2)
                        entry["product_delta_total"] = round(entry["product_delta_total"] + float(r.get("product_delta_mean") or 0.0), 2)
                marked = tag in marks
                unresolved = (
                    r.get("status") != "ok"
                    or r.get("change") in ("unchanged", "improved", "regressed", "new")
                    or (marked and bool(comment))
                )
                if unresolved:
                    failed_cases.append(
                        {
                            "tag": tag,
                            "category": r.get("category"),
                            "score": r.get("birthmark_score"),
                            "product_delta": r.get("product_delta_mean"),
                            "status": r.get("status"),
                            "change": r.get("change"),
                            "closeup_guard": r.get("closeup_guard"),
                            "marked": marked,
                            "comment": comment,
                            "failure_modes": modes,
                        }
                    )
            for item in missing:
                mode = "missing_image"
                entry = failure_modes.setdefault(mode, {"count": 0, "paper_score_total": 0.0, "product_delta_total": 0.0, "action": _suggest_action(mode)})
                entry["count"] += 1
                failed_cases.append({"tag": item.get("tag"), "status": "missing", "change": "missing", "comment": "", "failure_modes": [mode]})
            total_ok = max(1, len(ok_records))
            pass_rate = round(100.0 * quality_pass / total_ok, 1)

            label_total = 0
            label_matched = 0
            label_mismatches = []
            ok_review_modes = {
                "clean_numeric", "visual_review", "closeup_review",
                "metric_noise_only", "capture_unfixable",
            }
            for r in records:
                expected = str(r.get("operator_label") or "").strip()
                if not expected:
                    continue
                label_total += 1
                tag = str(r.get("tag") or "")
                comment = (marks.get(tag) or {}).get("comment", "")
                modes = list(r.get("failure_modes") or _failure_modes(r, comment))
                passed = _quality_pass(r, comment)
                if expected == "pass":
                    matched = passed and not any(m not in ok_review_modes for m in modes)
                    reason = "" if matched else ("false_alarm:" + ",".join(modes or []))
                else:
                    if expected in modes and not passed:
                        matched = True
                        reason = ""
                    elif passed:
                        matched = False
                        reason = "missed_failure:passed"
                    else:
                        matched = False
                        reason = "mode_mismatch:" + ",".join(modes or [])
                if matched:
                    label_matched += 1
                else:
                    label_mismatches.append(
                        {
                            "tag": tag,
                            "expected": expected,
                            "modes": modes,
                            "passed": passed,
                            "reason": reason,
                            "note": str(r.get("operator_note") or ""),
                        }
                    )
            label_calibration = {
                "labeled": label_total,
                "matched": label_matched,
                "accuracy_pct": round(100.0 * label_matched / max(1, label_total), 1),
                "mismatches": label_mismatches,
            }

            # Self-evolving strategy: track each failure mode across iterations;
            # freeze a mode after N stale iterations so the loop moves to the next
            # cluster instead of retrying the same thing.
            prior_modes = state.get("mode_history") or {}
            frozen = set(state.get("frozen_modes") or [])
            for mode, info in failure_modes.items():
                if mode in ("clean_numeric", "capture_unfixable"):
                    continue
                prev = prior_modes.get(mode) or {}
                prev_count = int(prev.get("count", 0))
                prev_score = float(prev.get("paper_score_total", 0.0))
                cur_count = int(info.get("count", 0))
                cur_score = float(info.get("paper_score_total", 0.0))
                stale_n = int(prev.get("stale_iterations", 0))
                improved = False
                if prev_count > 0:
                    improved = (
                        cur_count < prev_count
                        or cur_score < prev_score - max(1.0, 0.02 * max(1.0, prev_score))
                    )
                if prev_count > 0 and not improved:
                    stale_n += 1
                elif improved:
                    stale_n = 0
                if stale_n >= int(args.stale_iterations) and mode not in frozen:
                    frozen.add(mode)
                    _append_jsonl(
                        events_path,
                        {
                            "ts": _now(),
                            "event": "mode_frozen",
                            "iteration": iteration,
                            "mode": mode,
                            "stale_iterations": stale_n,
                        },
                    )
                prior_modes[mode] = {
                    "count": cur_count,
                    "paper_score_total": cur_score,
                    "stale_iterations": stale_n,
                }
            state["mode_history"] = prior_modes
            state["frozen_modes"] = sorted(frozen)

            next_focus = [
                f"`{mode}` ({info['count']} cases, paper score {info['paper_score_total']:.2f}): {info['action']}"
                for mode, info in sorted(
                    failure_modes.items(),
                    key=lambda kv: (-(kv[1]["paper_score_total"] + kv[1]["count"] * 5.0), kv[0]),
                )
                if mode not in ("clean_numeric", "capture_unfixable") and mode not in frozen
            ]
            iteration_summary = {
                "loop_id": loop_id,
                "iteration": iteration,
                "stage_hash": state.get("stage_hash"),
                "model": state.get("model"),
                "dataset": state.get("dataset"),
                "count": len(records),
                "ok": len(ok_records),
                "missing": missing,
                "changes": changes,
                "paper_score_total": score_total,
                "paper_product_delta_total": prod_total,
                "quality_pass": quality_pass,
                "pass_rate": pass_rate,
                "target_pass_rate": 95.0,
                "failure_modes": failure_modes,
                "label_calibration": label_calibration,
                "next_focus": next_focus[:8],
                "by_category": by_category,
                "failed_cases": failed_cases,
                "timing_p50_s": round(_pct_vals(timings, 0.50), 2),
                "timing_p95_s": round(_pct_vals(timings, 0.95), 2),
                "timing_mean_s": round(sum(timings) / max(1, len(timings)), 2),
                "outline_score_total": outline_total,
                "prop_score_total": prop_total,
                "prop_cases": prop_cases,
                "hanger_loss_cases": hanger_loss_cases,
                "product_detail_loss_mean": detail_loss_mean,
                "closeup_product_spot_score_total": closeup_spot_total,
                "frozen_modes": sorted(frozen),
                "elapsed_s": round(time.monotonic() - iteration_start, 1),
                "results_jsonl": str(results_path),
                "images_dir": str(iter_out),
            }
            _write_json(iter_dir / "summary.json", iteration_summary)
            state["last_iteration_summary"] = str(iter_dir / "summary.json")
            state["iteration_summary"] = {
                k: iteration_summary[k]
                for k in (
                    "count", "ok", "changes", "paper_score_total", "paper_product_delta_total",
                    "quality_pass", "pass_rate", "timing_p50_s", "timing_p95_s", "timing_mean_s", "elapsed_s",
                )
            }
            state["failure_modes"] = {k: v["count"] for k, v in failure_modes.items()}
            state["checkpoint_dir"] = str(checkpoint_dir)
            state["status"] = "iteration_complete"
            _advance_state(state_path, state, events_path, "iteration_done", iteration=iteration, **state["iteration_summary"])
            _write_checkpoint(checkpoint_dir, loop_id, state, iteration_summary, marks, args.baseline_summary)
            print(
                f"[iter {iteration}] done count={len(records)} ok={len(ok_records)} changes={changes} "
                f"pass_rate={pass_rate}% paper_score={score_total} elapsed={iteration_summary['elapsed_s']}s "
                f"p50={iteration_summary['timing_p50_s']}s p95={iteration_summary['timing_p95_s']}s",
                flush=True,
            )

            # Guard gate: if a full-gold summary was supplied, compare it against
            # the baseline before promoting/continuing.
            if args.guard_summary:
                try:
                    if str(E2E) not in sys.path:
                        sys.path.insert(0, str(E2E))
                    import guard_gate  # type: ignore
                    guard_path = Path(args.guard_summary)
                    guard_base_path = Path(args.guard_baseline or args.baseline_summary)
                    guard = guard_gate.compare_summaries(
                        _read_json(guard_base_path, {}),
                        _read_json(guard_path, {}),
                        max_regressions=int(args.guard_max_regressions),
                        baseline_path=str(guard_base_path),
                        candidate_path=str(guard_path),
                    )
                    guard["baseline"] = str(guard_base_path)
                    guard["candidate"] = str(guard_path)
                    state["guard"] = guard
                    _write_json(guard_path.parent / "guard_gate.json", guard)
                    _append_jsonl(
                        events_path,
                        {
                            "ts": _now(),
                            "event": "guard_gate",
                            "iteration": iteration,
                            "passed": bool(guard.get("passed")),
                            "regressions": len(guard.get("case_regressions") or []),
                            "reason": guard.get("reason"),
                        },
                    )
                    _write_checkpoint(checkpoint_dir, loop_id, state, iteration_summary, marks, args.baseline_summary)
                    if not guard.get("passed"):
                        exit_reason = "guard_regression"
                        state["status"] = "paused_regression"
                        break
                except Exception as exc:  # noqa: BLE001
                    _append_jsonl(events_path, {"ts": _now(), "event": "guard_error", "error": f"{type(exc).__name__}: {exc}"})
                    exit_reason = "guard_error"
                    state["status"] = "failed"
                    break

            # Optional autonomous full-gold guard command: only run after a subset
            # improvement with no regressions; a failing guard pauses the loop.
            improved_count = int(changes.get("fixed", 0)) + int(changes.get("improved", 0))
            if args.guard_command and improved_count > 0 and int(changes.get("regressed", 0)) == 0:
                guard_out = loop_dir / f"guard-iter-{iteration:02d}"
                guard_out.mkdir(parents=True, exist_ok=True)
                cmd = args.guard_command.format(out=str(guard_out), iter=iteration, loop_id=loop_id)
                remaining_s = wall_cap_s - (time.monotonic() - wall_start)
                timeout_min = float(args.guard_timeout_minutes) or max(10.0, remaining_s / 60.0)
                env = dict(os.environ)
                env["PIPELINE_GUARD_OUT"] = str(guard_out)
                _append_jsonl(
                    events_path,
                    {
                        "ts": _now(),
                        "event": "guard_start",
                        "iteration": iteration,
                        "command": cmd,
                        "out": str(guard_out),
                        "timeout_minutes": round(timeout_min, 2),
                    },
                )
                try:
                    proc = subprocess.run(
                        cmd, shell=True, cwd=str(ROOT), capture_output=True, text=True,
                        timeout=max(10.0, timeout_min * 60.0), env=env,
                    )
                except subprocess.TimeoutExpired:
                    _append_jsonl(events_path, {"ts": _now(), "event": "guard_timeout", "iteration": iteration, "command": cmd})
                    exit_reason = "guard_timeout"
                    state["status"] = "failed"
                    break
                _append_jsonl(
                    events_path,
                    {
                        "ts": _now(),
                        "event": "guard_command",
                        "iteration": iteration,
                        "command": cmd,
                        "returncode": proc.returncode,
                        "stdout_tail": proc.stdout[-800:],
                        "stderr_tail": proc.stderr[-800:],
                    },
                )
                if proc.returncode != 0:
                    exit_reason = "guard_command_failed"
                    state["status"] = "failed"
                    break
                guard_summary_path = None
                for line in reversed([ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]):
                    cand_line = line[6:].strip() if line.startswith("saved ") else line
                    p = Path(cand_line)
                    if p.is_file() and p.name == "summary.json":
                        guard_summary_path = p
                        break
                if guard_summary_path is None:
                    cand = guard_out / "summary.json"
                    if cand.is_file():
                        guard_summary_path = cand
                if guard_summary_path is None:
                    exit_reason = "guard_summary_missing"
                    state["status"] = "failed"
                    break
                try:
                    if str(E2E) not in sys.path:
                        sys.path.insert(0, str(E2E))
                    import guard_gate  # type: ignore
                    guard_base_path = Path(args.guard_baseline or args.baseline_summary)
                    guard = guard_gate.compare_summaries(
                        _read_json(guard_base_path, {}),
                        _read_json(guard_summary_path, {}),
                        max_regressions=int(args.guard_max_regressions),
                        baseline_path=str(guard_base_path),
                        candidate_path=str(guard_summary_path),
                    )
                    guard["baseline"] = str(guard_base_path)
                    guard["candidate"] = str(guard_summary_path)
                    state["guard"] = guard
                    _write_json(guard_out / "guard_gate.json", guard)
                    _append_jsonl(
                        events_path,
                        {
                            "ts": _now(),
                            "event": "guard_gate",
                            "iteration": iteration,
                            "passed": bool(guard.get("passed")),
                            "regressions": len(guard.get("case_regressions") or []),
                            "reason": guard.get("reason"),
                        },
                    )
                    _write_checkpoint(checkpoint_dir, loop_id, state, iteration_summary, marks, args.baseline_summary)
                    if not guard.get("passed"):
                        exit_reason = "guard_regression"
                        state["status"] = "paused_regression"
                        break
                except Exception as exc:  # noqa: BLE001
                    _append_jsonl(events_path, {"ts": _now(), "event": "guard_error", "error": f"{type(exc).__name__}: {exc}"})
                    exit_reason = "guard_error"
                    state["status"] = "failed"
                    break

            if int(changes.get("regressed", 0)) > 0 and not args.allow_regressions:
                _append_jsonl(
                    events_path,
                    {"ts": _now(), "event": "regression_detected", "iteration": iteration, "changes": changes},
                )
                exit_reason = "regression_detected"
                state["status"] = "paused_regression"
                break
            if iteration >= int(args.iterations):
                exit_reason = "completed"
                state["status"] = "completed"
                break
            if not args.fix_command:
                exit_reason = "no_fix_command_for_next_iteration"
                state["status"] = "completed"
                break
            before_hash = _stage_hash()
            proc = subprocess.run(args.fix_command, shell=True, cwd=str(ROOT), capture_output=True, text=True, timeout=max(10.0, args.max_wall_minutes * 60.0))
            _append_jsonl(events_path, {"ts": _now(), "event": "fix_command", "command": args.fix_command, "returncode": proc.returncode, "stdout_tail": proc.stdout[-800:], "stderr_tail": proc.stderr[-800:]})
            if proc.returncode != 0:
                exit_reason = "fix_command_failed"
                state["status"] = "failed"
                break
            if _stage_hash() == before_hash:
                failed_iters += 1
                if failed_iters >= 1:
                    exit_reason = "no_code_change_after_fix"
                    state["status"] = "completed"
                    break
            else:
                failed_iters = 0
            state["iteration"] = iteration + 1
            state["status"] = "queued"
            _write_json(state_path, state)
    finally:
        stop_worker()
        state["updated_at"] = _now()
        state["exit_reason"] = exit_reason
        state["elapsed_s"] = round(time.monotonic() - wall_start, 1)
        if state.get("status") not in ("paused_budget", "paused_no_progress", "paused_regression", "failed"):
            state["status"] = "completed" if exit_reason in ("completed", "no_fix_command_for_next_iteration", "no_code_change_after_fix") else state.get("status")
        _write_json(state_path, state)
        _append_jsonl(events_path, {"ts": _now(), "event": "loop_stop", "reason": exit_reason, "status": state.get("status"), "elapsed_s": state.get("elapsed_s")})
        last_summary = None
        if state.get("last_iteration_summary"):
            last_summary = _read_json(Path(state["last_iteration_summary"]), None)
        _write_checkpoint(checkpoint_dir, loop_id, state, last_summary, marks, args.baseline_summary)
    print(f"loop={loop_id} status={state.get('status')} reason={exit_reason} state={state_path}", flush=True)
    return 0 if state.get("status") == "completed" else 3


if __name__ == "__main__":
    raise SystemExit(main())
