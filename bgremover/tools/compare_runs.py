"""Compare two batch runs, item by item.

Useful for the host-to-host check: run the same folder on Windows, run it again
on Linux or WSL, then compare the manifests and per-item metrics. Paths are
translated between `C:\\...` and `/mnt/c/...` automatically, so the tool works
from either side.

    python bgremover/tools/compare_runs.py \
      --a win-out/.bgremover/<job>/manifest.json \
      --b linux-out/.bgremover/<job>/manifest.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

METRIC_KEYS = [
    ("lasso_diff_score", 1.0),
    ("lasso_diff_fraction", 0.002),
    ("product_delta_max", 1.0),
    ("product_coverage", 0.002),
    ("background_local_std", 0.5),
    ("background_range", 2.0),
    ("seam_delta", 1.0),
]


def normalize_path(value: str) -> str:
    if not value:
        return value
    if os.name == "nt":
        match = re.match(r"^/mnt/([A-Za-z])/(.*)$", value)
        if match:
            return f"{match.group(1).upper()}:\\" + match.group(2).replace("/", "\\")
        return value
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", value)
    if match:
        return f"/mnt/{match.group(1).lower()}/" + match.group(2).replace("\\", "/")
    return value


def load_manifest(value: str) -> tuple[dict[str, Any], Path, Path]:
    path = Path(normalize_path(value))
    if path.is_dir():
        path = path / "manifest.json"
    if not path.is_file():
        raise SystemExit(f"manifest not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    state = Path(normalize_path(data.get("state") or "")) if data.get("state") else path.parent
    return data, state, path


def load_result(state: Path, item_id: str) -> dict[str, Any] | None:
    path = state / item_id / "result.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare two batch runs.")
    parser.add_argument("--a", required=True, help="Base manifest.json or job state folder")
    parser.add_argument("--b", required=True, help="Other manifest.json or job state folder")
    parser.add_argument("--out", default=None, help="Optional JSON report path")
    parser.add_argument("--mtime-tolerance", type=float, default=1.0)
    args = parser.parse_args()

    a, a_state, a_path = load_manifest(args.a)
    b, b_state, b_path = load_manifest(args.b)
    report: dict[str, Any] = {"a": str(a_path), "b": str(b_path), "ok": True, "checks": [], "items": []}

    def check(name: str, ok: bool, detail: Any = None) -> None:
        report["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            report["ok"] = False
        print(("ok   " if ok else "FAIL ") + name + ("" if detail is None else f"  {detail}"))

    check("total matches", a.get("total") == b.get("total"), [a.get("total"), b.get("total")])
    items_a = {int(item["order"]): item for item in a.get("items", [])}
    items_b = {int(item["order"]): item for item in b.get("items", [])}
    check("same order keys", sorted(items_a) == sorted(items_b), [sorted(items_a), sorted(items_b)])

    for order in sorted(set(items_a) & set(items_b)):
        item_a = items_a[order]
        item_b = items_b[order]
        result_a = load_result(a_state, item_a["id"]) or {}
        result_b = load_result(b_state, item_b["id"]) or {}
        metrics_a = result_a.get("metrics") or {}
        metrics_b = result_b.get("metrics") or {}
        row: dict[str, Any] = {"order": order, "name": item_a.get("name"), "checks": []}

        def rcheck(name: str, ok: bool, detail: Any = None) -> None:
            row["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
            if not ok:
                report["ok"] = False

        name_a = Path(normalize_path(item_a.get("source_rel") or item_a.get("source") or "")).name
        name_b = Path(normalize_path(item_b.get("source_rel") or item_b.get("source") or "")).name
        rcheck("source name", name_a == name_b, [name_a, name_b])
        out_a = Path(normalize_path(item_a.get("output") or "")).name
        out_b = Path(normalize_path(item_b.get("output") or "")).name
        rcheck("output name", out_a == out_b, [out_a, out_b])
        rcheck("status", item_a.get("status") == item_b.get("status"), [item_a.get("status"), item_b.get("status")])
        rcheck(
            "lasso level",
            metrics_a.get("lasso_diff_level") == metrics_b.get("lasso_diff_level"),
            [metrics_a.get("lasso_diff_level"), metrics_b.get("lasso_diff_level")],
        )
        if result_a and result_b:
            rcheck(
                "hard gate",
                (result_a.get("hard_gate") or {}).get("fail") == (result_b.get("hard_gate") or {}).get("fail"),
                [result_a.get("hard_gate"), result_b.get("hard_gate")],
            )
            rcheck(
                "rule verdict",
                (result_a.get("rule") or {}).get("verdict") == (result_b.get("rule") or {}).get("verdict"),
                [(result_a.get("rule") or {}).get("verdict"), (result_b.get("rule") or {}).get("verdict")],
            )
            rcheck(
                "assessment",
                (result_a.get("assessment") or {}).get("level") == (result_b.get("assessment") or {}).get("level"),
                [
                    (result_a.get("assessment") or {}).get("level"),
                    (result_b.get("assessment") or {}).get("level"),
                ],
            )
            rcheck("mask source", result_a.get("mask_source") == result_b.get("mask_source"), [result_a.get("mask_source"), result_b.get("mask_source")])

        for key, tolerance in METRIC_KEYS:
            value_a = metrics_a.get(key)
            value_b = metrics_b.get(key)
            if value_a is None and value_b is None:
                continue
            if value_a is None or value_b is None:
                rcheck(key, False, [value_a, value_b])
                continue
            delta = abs(float(value_a) - float(value_b))
            rcheck(key, delta <= tolerance, [value_a, value_b, round(delta, 4)])

        for label, item, state in (("a", item_a, a_state), ("b", item_b, b_state)):
            source = Path(normalize_path(item.get("source") or ""))
            output = Path(normalize_path(item.get("output") or ""))
            if source.is_file() and output.is_file():
                delta = abs(source.stat().st_mtime - output.stat().st_mtime)
                rcheck(f"{label} mtime preserved", delta <= args.mtime_tolerance, round(delta, 3))

        failed = [entry for entry in row["checks"] if not entry["ok"]]
        print(f"[{order:>3}] {row['name']} {'ok' if not failed else 'FAIL'}")
        for entry in failed:
            print(f"      {entry['name']}: {entry['detail']}")
        report["items"].append(row)

    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"report {args.out}")
    print("COMPARE_OK" if report["ok"] else "COMPARE_FAIL")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
