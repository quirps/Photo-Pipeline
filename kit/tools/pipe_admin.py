#!/usr/bin/env python3
"""Operator commands for the running pipeline (diagnostics + manual overrides).

Run with any Python 3 (stdlib only), against the live server:

    python kit\\tools\\pipe_admin.py status
    python kit\\tools\\pipe_admin.py logs --limit 80 --level warning
    python kit\\tools\\pipe_admin.py requeue --barcode NCP149
    python kit\\tools\\pipe_admin.py recover --barcode NCP149
    python kit\\tools\\pipe_admin.py decision --barcode NCP149 --frame 0003 --decision approved
    python kit\\tools\\pipe_admin.py stage-done --barcode NCP149 --frame 0003 --stage-id NCP149-abcd1234-0003
    python kit\\tools\\pipe_admin.py relay --barcode NCP149 --frames 0001,0002,0003
    python kit\\tools\\pipe_admin.py adopt --barcode NCP149

Base URL: PIPELINE_SERVER_URL (default http://127.0.0.1:8787).
Admin calls send X-Requested-With: photopipeline (or X-Admin-Token if
PIPELINE_ADMIN_TOKEN is set).

These are intentionally explicit: every override is logged at warning level in
the server's pipeline.log so it is visible in `logs`.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("PIPELINE_SERVER_URL", "http://127.0.0.1:8787").rstrip("/")
ADMIN_TOKEN = os.environ.get("PIPELINE_ADMIN_TOKEN", "").strip()


def _headers(admin: bool) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if admin:
        headers["X-Requested-With"] = "photopipeline"
        headers["Content-Type"] = "application/json"
        if ADMIN_TOKEN:
            headers["X-Admin-Token"] = ADMIN_TOKEN
    return headers


def _call(method: str, path: str, body: dict | None = None, admin: bool = False, timeout: float = 15.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method, headers=_headers(admin))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8", errors="replace")
            return response.status, json.loads(payload) if payload else {}
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(payload)
        except ValueError:
            parsed = {"error": payload[:400]}
        return exc.code, parsed
    except Exception as exc:  # noqa: BLE001 - report, do not traceback
        return 0, {"error": str(exc)}


def _print(status: int, body: object) -> int:
    print(json.dumps(body, indent=2, default=str))
    return 0 if 200 <= status < 300 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Photo Pipeline operator commands")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="live diagnostics (problems, counts, recent errors)")

    logs = sub.add_parser("logs", help="tail the unified log")
    logs.add_argument("--limit", type=int, default=100)
    logs.add_argument("--level", default="", choices=["", "debug", "info", "warning", "error", "critical"])
    logs.add_argument("--stage", default="")
    logs.add_argument("--barcode", default="")
    logs.add_argument("--since", default="")

    req = sub.add_parser("requeue", help="requeue stuck/errored frames")
    req.add_argument("--barcode", default="")
    req.add_argument("--frame", default="")
    req.add_argument("--all", action="store_true", help="requeue every frame, not just stuck/error")

    rec = sub.add_parser("recover", help="requeue stuck frames + clear relayed state for a part")
    rec.add_argument("--barcode", required=True)

    dec = sub.add_parser("decision", help="force approve/reject/held (bypasses gates)")
    dec.add_argument("--barcode", required=True)
    dec.add_argument("--frame", required=True)
    dec.add_argument("--decision", required=True, choices=["approved", "rejected", "held", ""])
    dec.add_argument("--note", default="manual override")

    sd = sub.add_parser("stage-done", help="force a frame to done without artifact checks")
    sd.add_argument("--barcode", required=True)
    sd.add_argument("--frame", required=True)
    sd.add_argument("--stage-id", required=True)
    sd.add_argument("--mode", default="manual")

    relay = sub.add_parser("relay", help="force relay bookkeeping for frame ids")
    relay.add_argument("--barcode", required=True)
    relay.add_argument("--frames", required=True, help="comma-separated frame ids")

    adopt = sub.add_parser("adopt", help="force the active barcode")
    adopt.add_argument("--barcode", required=True)

    cs = sub.add_parser("clear-session", help="delete a saved session")
    cs.add_argument("--session", required=True)

    lg = sub.add_parser("log", help="append a client log event")
    lg.add_argument("--stage", default="cli")
    lg.add_argument("--event", required=True)
    lg.add_argument("--level", default="info")
    lg.add_argument("--data", default="", help="k=v,k2=v2")
    lg.add_argument("--barcode", default="")

    args = parser.parse_args(argv)

    if args.command == "status":
        return _print(*_call("GET", "/api/diag/summary", admin=True))
    if args.command == "logs":
        params = []
        if args.level:
            params.append(f"level={args.level}")
        if args.stage:
            params.append(f"stage={args.stage}")
        if args.barcode:
            params.append(f"barcode={args.barcode}")
        if args.since:
            params.append(f"since={args.since}")
        params.append(f"limit={args.limit}")
        return _print(*_call("GET", "/api/logs?" + "&".join(params)))
    if args.command == "requeue":
        body = {"all": bool(args.all)}
        if args.barcode:
            body["barcode"] = args.barcode
        if args.frame:
            body["frameId"] = args.frame
        return _print(*_call("POST", "/api/admin/requeue", body, admin=True))
    if args.command == "recover":
        return _print(*_call("POST", f"/api/admin/recover/{args.barcode}", {}, admin=True))
    if args.command == "decision":
        return _print(*_call("POST", "/api/admin/decision", {
            "barcode": args.barcode, "frameId": args.frame,
            "decision": args.decision, "note": args.note,
        }, admin=True))
    if args.command == "stage-done":
        return _print(*_call("POST", "/api/admin/stage-done", {
            "barcode": args.barcode, "frameId": args.frame,
            "stage": {"id": args.stage_id, "status": "done", "mode": args.mode},
        }, admin=True))
    if args.command == "relay":
        ids = [value.strip() for value in args.frames.split(",") if value.strip()]
        return _print(*_call("POST", "/api/admin/relay", {"barcode": args.barcode, "frameIds": ids}, admin=True))
    if args.command == "adopt":
        return _print(*_call("POST", "/api/admin/adopt", {"barcode": args.barcode}, admin=True))
    if args.command == "clear-session":
        return _print(*_call("POST", "/api/admin/clear-session", {"sessionId": args.session}, admin=True))
    if args.command == "log":
        body = {"stage": args.stage, "event": args.event, "level": args.level}
        if args.barcode:
            body["barcode"] = args.barcode
        for pair in args.data.split(","):
            if "=" in pair:
                key, value = pair.split("=", 1)
                body[key.strip()] = value.strip()
        return _print(*_call("POST", "/api/log", body))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
