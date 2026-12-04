#!/usr/bin/env python3
"""Compare vision judges on staged items, with an optional third adjudicator."""

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import judge as J  # noqa: E402


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def _prompt(directory: Path, first: str, second: str, rows: dict) -> str:
    data: dict = {}
    try:
        data = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    except Exception:
        data = {}
    metrics = data.get("metrics", {})
    a = rows[first]
    b = rows[second]
    return (
        "You are the tie-breaker for two automated audits of the same product photo staging pass. "
        "Return JSON only. Images in order: original, cleaned, diff heatmap, masks. "
        "The product must be identical, the background must be one continuous paper field, and every "
        "non-product item must be gone.\n"
        f"Auditor A ({first}) returned: {json.dumps({k: a.get(k) for k in ('verdict', 'reasons')})}\n"
        f"Auditor B ({second}) returned: {json.dumps({k: b.get(k) for k in ('verdict', 'reasons')})}\n"
        f"Rule checks: {json.dumps(data.get('rule', {}).get('verdict'))}\n"
        f"Metrics: {json.dumps(metrics)}\n"
        'Return exactly: {"winner": "A", "reasons": ["short evidence"]}. '
        'winner must be "A", "B", or "tie". Judge which audit better matches the images.'
    )


def adjudicate(directory: Path, profile: str, first: str, second: str, rows: dict) -> dict:
    cfg = J.profile_config(profile)
    if not cfg["ready"]:
        return {"status": "not_configured", "reason": cfg["reason"]}
    try:
        paths = J._image_paths(directory)
        encoded = [J._encode(path) for path in paths]
    except Exception as exc:
        return {"status": "error", "error": str(exc)}
    prompt = _prompt(directory, first, second, rows)
    timeout = int(__import__("os").environ.get("PIPELINE_JUDGE_TIMEOUT", "120"))
    start = time.perf_counter()
    try:
        if cfg["provider"] == "gemini":
            raw, usage = J._call_gemini(cfg, prompt, encoded, timeout)
        elif cfg["provider"] == "deepseek":
            raw, usage = J._call_openai_compatible(cfg, prompt, encoded, timeout, thinking=cfg.get("thinking"))
        elif cfg["provider"] == "ollama":
            raw, usage = J._call_ollama(cfg, prompt, encoded, timeout)
        else:
            raw, usage = J._call_openai_compatible(cfg, prompt, encoded, timeout)
    except Exception as exc:
        return {"status": "error", "profile": profile, "error": str(exc)}
    latency = round((time.perf_counter() - start) * 1000)
    try:
        parsed = J._extract_json(raw)
    except Exception as exc:
        return {"status": "error", "profile": profile, "error": str(exc), "raw": raw}
    winner = str(parsed.get("winner", "")).strip().lower()
    if winner not in ("a", "b", "tie"):
        winner = "tie"
    reasons = parsed.get("reasons") or []
    if isinstance(reasons, str):
        reasons = [reasons]
    return {
        "status": "ok",
        "profile": profile,
        "winner": {"a": first, "b": second, "tie": "tie"}[winner],
        "reasons": [str(item) for item in reasons][:6],
        "latency_ms": latency,
        "usage": usage,
        "raw": raw,
    }


def summarise(profiles: list[str], items: list[dict]) -> dict:
    counts: dict[str, dict] = {}
    latencies: dict[str, list[float]] = {}
    for name in profiles:
        counts[name] = {"ok": 0, "pass": 0, "fail": 0, "review": 0, "error": 0, "not_configured": 0}
        latencies[name] = []
    for row in items:
        for name in profiles:
            entry = row.get(name) or {}
            status = entry.get("status")
            if status == "ok":
                counts[name]["ok"] += 1
                verdict = entry.get("verdict")
                if verdict in counts[name]:
                    counts[name][verdict] += 1
                if isinstance(entry.get("latency_ms"), (int, float)):
                    latencies[name].append(float(entry["latency_ms"]))
            elif status in ("error", "not_configured"):
                counts[name][status] += 1
    pairs = []
    for index, first in enumerate(profiles):
        for second in profiles[index + 1:]:
            agree = disagree = skipped = 0
            conflicts = []
            for row in items:
                a, b = row.get(first) or {}, row.get(second) or {}
                if a.get("status") != "ok" or b.get("status") != "ok":
                    skipped += 1
                    continue
                if a.get("verdict") == b.get("verdict"):
                    agree += 1
                else:
                    disagree += 1
                    conflicts.append({"id": row.get("id"), first: a.get("verdict"), second: b.get("verdict")})
            pairs.append({
                "pair": [first, second],
                "agree": agree,
                "disagree": disagree,
                "skipped": skipped,
                "conflicts": conflicts,
            })
    return {
        "profiles": counts,
        "median_latency_ms": {name: _median(values) for name, values in latencies.items()},
        "pairs": pairs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare vision judges over staged items.")
    parser.add_argument("--input", default=str(ROOT / "cleanup"))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--profiles", default="gemini,deepseek")
    parser.add_argument("--adjudicate", default="", help="Optional third profile for tied verdicts.")
    parser.add_argument("--out", default=str(ROOT / ".ai" / "judge-compare.json"))
    args = parser.parse_args()

    profiles = [name.strip() for name in args.profiles.split(",") if name.strip()]
    if len(profiles) < 2:
        print("[compare] need at least two profiles", file=sys.stderr)
        return 2
    for name in profiles:
        cfg = J.profile_config(name)
        state = "ready" if cfg["ready"] else "not configured: " + cfg["reason"]
        print(f"[compare] {name}: {cfg['model']} ({cfg['provider']}) {state}")

    directories = sorted(
        path for path in Path(args.input).iterdir()
        if path.is_dir() and (path / "result.json").is_file()
    )
    if args.limit:
        directories = directories[: args.limit]
    if not directories:
        print("[compare] no item directories with result.json", file=sys.stderr)
        return 2

    items: list[dict] = []
    started = time.perf_counter()
    for index, directory in enumerate(directories, 1):
        row: dict = {"id": directory.name}
        parts = []
        for name in profiles:
            result = J.judge_item(directory, profile=name)
            row[name] = {
                key: result.get(key)
                for key in ("status", "verdict", "latency_ms", "usage", "reasons", "error", "reason")
            }
            parts.append(f"{name}={result.get('verdict') or result.get('status')}")
        if args.adjudicate:
            first, second = profiles[0], profiles[1]
            a, b = row.get(first) or {}, row.get(second) or {}
            if a.get("status") == "ok" and b.get("status") == "ok" and a.get("verdict") != b.get("verdict"):
                row["adjudication"] = adjudicate(directory, args.adjudicate, first, second, row)
                parts.append("judge=" + str(row["adjudication"].get("winner") or row["adjudication"].get("status")))
        items.append(row)
        print(f"[{index}/{len(directories)}] {directory.name} " + " ".join(parts))

    summary = summarise(profiles, items)
    payload = {
        "created": _now(),
        "input": str(Path(args.input).resolve()),
        "profiles": profiles,
        "adjudicator": args.adjudicate or None,
        "elapsed_seconds": round(time.perf_counter() - started, 1),
        "items": items,
        "summary": summary,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("")
    for name in profiles:
        entry = summary["profiles"][name]
        latency = summary["median_latency_ms"][name]
        print(
            f"[summary] {name}: pass={entry['pass']} fail={entry['fail']} review={entry['review']} "
            f"error={entry['error']} not_configured={entry['not_configured']} "
            f"median={round(latency) if latency is not None else 'n/a'}ms"
        )
    for pair in summary["pairs"]:
        first, second = pair["pair"]
        print(
            f"[summary] {first} vs {second}: agree={pair['agree']} disagree={pair['disagree']} "
            f"skipped={pair['skipped']}"
        )
        for conflict in pair["conflicts"]:
            print(f"           {conflict['id']}: {first}={conflict[first]} {second}={conflict[second]}")
    if args.adjudicate:
        wins = [item.get("adjudication", {}).get("winner") for item in items if item.get("adjudication")]
        decided = [win for win in wins if win in ("tie", *profiles[:2])]
        if decided:
            print(f"[summary] adjudicator {args.adjudicate}: " + json.dumps({name: decided.count(name) for name in set(decided)}))
    print(f"[compare] wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
