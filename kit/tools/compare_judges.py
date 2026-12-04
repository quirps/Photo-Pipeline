import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

import judge


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path: Path, data: dict) -> None:
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for _ in range(8):
        try:
            os.replace(temp, path)
            return
        except OSError:
            time.sleep(0.1)
    temp.unlink(missing_ok=True)
    raise OSError(f"could not write {path}")


def profile_summary(items: list[dict], name: str) -> dict:
    verdicts = [
        (item["judges"].get(name, {}).get("verdict")
         or item["judges"].get(name, {}).get("status")
         or "missing")
        for item in items
    ]
    counts = Counter(verdicts)
    compared = 0
    agree = 0
    for item in items:
        rule = item.get("rule")
        expected = "pass" if rule in ("pass", "no_defects") else ("fail" if rule == "fail" else None)
        got = item["judges"].get(name, {}).get("verdict")
        if expected in ("pass", "fail") and got in ("pass", "fail"):
            compared += 1
            if expected == got:
                agree += 1
    return {
        "counts": dict(counts),
        "rule_agreement": {
            "compared": compared,
            "agree": agree,
            "rate": round(agree / compared, 3) if compared else None,
        },
    }


def pairwise_summary(items: list[dict], left: str, right: str) -> dict:
    compared = 0
    same = 0
    for item in items:
        a = item["judges"].get(left, {}).get("verdict")
        b = item["judges"].get(right, {}).get("verdict")
        if a in ("pass", "fail", "review") and b in ("pass", "fail", "review"):
            compared += 1
            if a == b:
                same += 1
    return {
        "compared": compared,
        "same": same,
        "rate": round(same / compared, 3) if compared else None,
    }


def render_markdown(summary: dict) -> str:
    profiles = summary["profiles"]
    lines = [
        "# Judge comparison",
        "",
        f"Created: {summary['created']}",
        f"Root: {summary['root']}",
        "",
        "| Item | Rule | " + " | ".join(profile["name"] for profile in profiles) + " |",
        "| --- | --- | " + " | ".join("---" for _ in profiles) + " |",
    ]
    for item in summary["items"]:
        cells = []
        for profile in profiles:
            result = item["judges"].get(profile["name"], {})
            cells.append(result.get("verdict") or result.get("status") or "missing")
        lines.append(f"| {item['id']} | {item.get('rule') or '-'} | " + " | ".join(cells) + " |")
    lines.extend(["", "## Profile summary", ""])
    for name, data in summary["summary"].items():
        counts = ", ".join(f"{key}={value}" for key, value in data["counts"].items())
        agreement = data["rule_agreement"]
        lines.append(
            f"- {name}: counts {counts}. Rule agreement "
            f"{agreement['agree']}/{agreement['compared']} "
            f"({agreement['rate']})."
        )
    if summary["pairwise"]:
        lines.extend(["", "## Pairwise", ""])
        for key, data in summary["pairwise"].items():
            lines.append(
                f"- {key}: {data['same']}/{data['compared']} same ({data['rate']})."
            )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare LLM judges over cleanup results.")
    parser.add_argument("--root", default=None, help="Cleanup root. Defaults to PIPELINE_CLEANUP_ROOT or ROOT/cleanup.")
    parser.add_argument("--profiles", default="gemini,deepseek", help="Comma-separated judge profiles.")
    parser.add_argument("--limit", type=int, default=0, help="Compare at most N items.")
    parser.add_argument("--sleep", type=float, default=0.5, help="Seconds between API calls.")
    parser.add_argument("--out", default=None, help="Comparison output folder. Defaults to <root>/_comparison.")
    args = parser.parse_args()

    root = Path(
        args.root
        or os.environ.get("PIPELINE_CLEANUP_ROOT")
        or str(ROOT / "cleanup")
    ).expanduser().resolve()
    if not root.is_dir():
        print(f"[compare] cleanup root not found: {root}")
        return 2

    names = [name.strip().lower() for name in args.profiles.split(",") if name.strip()]
    if not names:
        names = ["gemini", "deepseek"]

    configs: dict[str, dict] = {}
    for name in names:
        try:
            cfg = judge.profile_config(name)
        except judge.JudgeError as exc:
            print(f"[compare] {name}: {exc}")
            continue
        configs[name] = cfg
        state = "ready" if cfg["ready"] else "not configured: " + cfg["reason"]
        print(f"[compare] {name}: {cfg['model']} ({state})")

    ready = [name for name in names if name in configs and configs[name]["ready"]]
    if not ready:
        print("[compare] no configured judge profiles.")
        print("[compare] Set PIPELINE_GEMINI_API_KEY and PIPELINE_DEEPSEEK_API_KEY.")
        return 2

    items = []
    for entry in sorted(root.iterdir(), key=lambda path: path.name):
        try:
            if not entry.is_dir() or entry.name.startswith("_"):
                continue
        except OSError:
            continue
        result_path = entry / "result.json"
        if not result_path.is_file():
            continue
        try:
            data = json.loads(result_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[compare] skip {entry.name}: {exc}")
            continue
        if data.get("error"):
            print(f"[compare] skip {entry.name}: {data['error']}")
            continue
        items.append((entry, data))
    if args.limit > 0:
        items = items[: args.limit]
    if not items:
        print(f"[compare] no cleanup results in {root}")
        return 2

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    out_root = Path(args.out).expanduser().resolve() if args.out else root / "_comparison"
    out_dir = out_root / stamp
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for index, (entry, data) in enumerate(items, 1):
        row = {
            "id": entry.name,
            "stem": data.get("stem", entry.name),
            "input": data.get("input", ""),
            "rule": data.get("rule", {}).get("verdict"),
            "judges": {},
        }
        judges = data.get("llm_judges") or {}
        for name in ready:
            print(
                f"[{index}/{len(items)}] {entry.name} -> {name} "
                f"({configs[name]['model']}) ...",
                flush=True,
            )
            result = judge.judge_item(entry, profile=name)
            judges[name] = result
            row["judges"][name] = {
                "status": result.get("status"),
                "verdict": result.get("verdict"),
                "object_preserved": result.get("object_preserved"),
                "defects_repaired": result.get("defects_repaired"),
                "new_artifacts": result.get("new_artifacts"),
                "latency_ms": result.get("latency_ms"),
                "error": result.get("error"),
                "reasons": result.get("reasons", []),
            }
            verdict = result.get("verdict") or result.get("status") or "?"
            latency = f" ({result['latency_ms']} ms)" if result.get("latency_ms") else ""
            print(f"    {name}: {verdict}{latency}")
            if result.get("status") != "ok":
                print("    " + str(result.get("error") or result.get("reason") or ""))
            time.sleep(max(0.0, args.sleep))
        data["llm_judges"] = judges
        if judges:
            default = judge.default_profile()["name"]
            data["llm_judge"] = judges.get(default, list(judges.values())[-1])
        atomic_json(entry / "result.json", data)
        rows.append(row)

    summary = {
        "created": now(),
        "root": str(root),
        "profiles": [
            {key: value for key, value in configs[name].items() if key != "key"}
            for name in ready
        ],
        "items": rows,
        "summary": {name: profile_summary(rows, name) for name in ready},
        "pairwise": {},
    }
    for left_index in range(len(ready)):
        for right_index in range(left_index + 1, len(ready)):
            left = ready[left_index]
            right = ready[right_index]
            summary["pairwise"][f"{left}_vs_{right}"] = pairwise_summary(rows, left, right)

    atomic_json(out_dir / "comparison.json", summary)
    (out_dir / "comparison.md").write_text(render_markdown(summary), encoding="utf-8")

    print("")
    print("[compare] item | rule | " + " | ".join(ready))
    for row in rows:
        cells = []
        for name in ready:
            result = row["judges"].get(name, {})
            cells.append(result.get("verdict") or result.get("status") or "-")
        print(f"[compare] {row['id']} | {row.get('rule') or '-'} | " + " | ".join(cells))
    print("")
    print(f"[compare] report {out_dir / 'comparison.md'}")
    print(f"[compare] json   {out_dir / 'comparison.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
