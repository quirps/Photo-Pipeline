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
        ("hanger_artifact", ("hanger",)),
        ("outline_halo", ("outline", "halo", "grey border", "gray border")),
        ("backdrop_patch", ("birth mark", "birthmark", "grey mark", "gray mark", "patch", "smudge", "ghost", "weird mark")),
    )
    for mode, needles in keyword_map:
        if any(needle in text for needle in needles):
            modes.add(mode)
    if not modes:
        score = float(rec.get("birthmark_score") or 0.0)
        prod = float(rec.get("product_delta_mean") or 0.0)
        if rec.get("closeup_guard"):
            if prod >= 2.0:
                modes.add("product_damage")
            elif score > 2.0:
                modes.add("closeup_artifact")
            else:
                modes.add("closeup_review")
        elif score >= 5.0:
            modes.add("backdrop_patch")
        elif prod >= 2.0:
            modes.add("product_damage")
        elif score > 0.5:
            modes.add("minor_backdrop_mark")
        else:
            modes.add("clean_numeric")
    return sorted(modes)


def _quality_pass(rec: dict) -> bool:
    if rec.get("status") != "ok" or rec.get("fallback"):
        return False
    prod = float(rec.get("product_delta_mean") or 0.0)
    if prod > 2.0:
        return False
    if rec.get("closeup_guard"):
        return True
    return float(rec.get("birthmark_score") or 0.0) <= 0.5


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
        f"- **Model:** {payload['model']} | **Stage hash:** `{payload['stage_hash']}`",
        f"- **Baseline:** `{baseline_path}`",
        f"- **Target pass rate:** 95%",
        "",
    ]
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
            f"- Elapsed: {summary.get('elapsed_s')}s",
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
            by_category: dict[str, dict] = {}
            for rec in ok_records:
                cat = str(rec.get("category") or "unknown")
                entry = by_category.setdefault(cat, {"count": 0, "closed": 0, "paper_score_total": 0.0, "product_delta_total": 0.0})
                entry["count"] += 1
                if rec.get("change") in ("fixed", "improved"):
                    entry["closed"] += 1
                if not rec.get("closeup_guard"):
                    entry["paper_score_total"] = round(entry["paper_score_total"] + float(rec.get("birthmark_score") or 0.0), 2)
                    entry["product_delta_total"] = round(entry["product_delta_total"] + float(rec.get("product_delta_mean") or 0.0), 2)
            failure_modes: dict[str, dict] = {}
            failed_cases = []
            quality_pass = 0
            for r in records:
                tag = str(r.get("tag") or "")
                comment = (marks.get(tag) or {}).get("comment", "")
                modes = _failure_modes(r, comment)
                r["failure_modes"] = modes
                if _quality_pass(r):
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
            next_focus = [
                f"`{mode}` ({info['count']} cases, paper score {info['paper_score_total']:.2f}): {info['action']}"
                for mode, info in sorted(
                    failure_modes.items(),
                    key=lambda kv: (-(kv[1]["paper_score_total"] + kv[1]["count"] * 5.0), kv[0]),
                )
                if mode not in ("clean_numeric", "capture_unfixable")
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
                "next_focus": next_focus[:8],
                "by_category": by_category,
                "failed_cases": failed_cases,
                "elapsed_s": round(time.monotonic() - iteration_start, 1),
                "results_jsonl": str(results_path),
                "images_dir": str(iter_out),
            }
            _write_json(iter_dir / "summary.json", iteration_summary)
            state["last_iteration_summary"] = str(iter_dir / "summary.json")
            state["iteration_summary"] = {k: iteration_summary[k] for k in ("count", "ok", "changes", "paper_score_total", "paper_product_delta_total", "quality_pass", "pass_rate", "elapsed_s")}
            state["failure_modes"] = {k: v["count"] for k, v in failure_modes.items()}
            state["checkpoint_dir"] = str(checkpoint_dir)
            state["status"] = "iteration_complete"
            _advance_state(state_path, state, events_path, "iteration_done", iteration=iteration, **state["iteration_summary"])
            _write_checkpoint(checkpoint_dir, loop_id, state, iteration_summary, marks, args.baseline_summary)
            print(
                f"[iter {iteration}] done count={len(records)} ok={len(ok_records)} changes={changes} "
                f"pass_rate={pass_rate}% paper_score={score_total} elapsed={iteration_summary['elapsed_s']}s",
                flush=True,
            )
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
        if state.get("status") not in ("paused_budget", "paused_no_progress", "failed"):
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
