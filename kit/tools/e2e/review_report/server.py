"""Static review report server with auto-saving case reviews.

Serves a report directory (index.html + images) and exposes:
  GET  /api/reviews  -> {"updated_at": ..., "cases": {id: {verdict, comment, updated_at}}}
  POST /api/reviews  -> {"id", "verdict", "comment"} -> saves to reviews.json

Usage:
  .venv\\Scripts\\python.exe kit\\tools\\e2e\\review_report\\server.py \
    --dir validation\\batch-2026-12-17\\report --port 8794 --bind 0.0.0.0
"""
from __future__ import annotations

import argparse
import json
import os
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERDICTS = {"", "pass", "maybe", "fail"}
LOCK = threading.Lock()


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def _load_json(path: Path, default: dict) -> dict:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return default


def _load_ids(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(x) for x in data}
        if isinstance(data, dict):
            return {str(x) for x in (data.get("ids") or [])}
    except (OSError, ValueError):
        pass
    return set()


def make_handler(report_dir: Path, reviews_path: Path, ids_path: Path):
    ids = _load_ids(ids_path)

    def load_reviews() -> dict:
        with LOCK:
            data = _load_json(reviews_path, {"updated_at": None, "cases": {}})
            data.setdefault("cases", {})
            if not isinstance(data.get("cases"), dict):
                data["cases"] = {}
            return data

    def save_review(case_id: str, verdict: str, comment: str) -> dict:
        with LOCK:
            data = _load_json(reviews_path, {"updated_at": None, "cases": {}})
            data.setdefault("cases", {})
            if not isinstance(data.get("cases"), dict):
                data["cases"] = {}
            now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            rec = {"verdict": verdict, "comment": comment, "updated_at": now}
            if verdict == "" and comment == "":
                data["cases"].pop(case_id, None)
            else:
                data["cases"][case_id] = rec
            data["updated_at"] = now
            reviews_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = reviews_path.with_suffix(reviews_path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, reviews_path)
            return {
                "ok": True,
                "id": case_id,
                "record": rec if (verdict or comment) else None,
                "updated_at": now,
            }

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(report_dir), **kwargs)

        def log_message(self, fmt, *args):
            target = args[0] if args else ""
            if isinstance(target, str) and target.startswith("/api/"):
                super().log_message(fmt, *args)

        def _json(self, code: int, obj: dict) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/api/reviews":
                data = load_reviews()
                if ids:
                    data["ids"] = sorted(ids)
                self._json(200, data)
                return
            if path.lower().endswith(".html") or path in ("/", ""):
                self._no_cache = True
            super().do_GET()

        def end_headers(self):
            if getattr(self, "_no_cache", False):
                self.send_header("Cache-Control", "no-cache")
                self._no_cache = False
            super().end_headers()

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path != "/api/reviews":
                self._json(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 100_000:
                    self._json(400, {"ok": False, "error": "invalid body size"})
                    return
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                case_id = str(payload.get("id") or "")
                verdict = str(payload.get("verdict") or "")
                comment = str(payload.get("comment") or "")[:4000]
                if not case_id or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in case_id):
                    self._json(400, {"ok": False, "error": "invalid case id"})
                    return
                if ids and case_id not in ids:
                    self._json(400, {"ok": False, "error": f"unknown case id: {case_id}"})
                    return
                if verdict not in VERDICTS:
                    self._json(400, {"ok": False, "error": f"invalid verdict: {verdict}"})
                    return
                result = save_review(case_id, verdict, comment)
                self._json(200, result)
            except Exception as exc:  # noqa: BLE001
                self._json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser(description="Photo Pipeline review report server")
    ap.add_argument("--dir", required=True, help="report directory containing index.html")
    ap.add_argument("--port", type=int, default=8794)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--reviews", default="", help="reviews JSON path (default <dir>/reviews.json)")
    ap.add_argument("--ids", default="", help="allowed case ids JSON (default <dir>/ids.json)")
    args = ap.parse_args()
    report_dir = Path(args.dir).resolve()
    if not report_dir.is_dir():
        raise SystemExit(f"report dir not found: {report_dir}")
    reviews_path = Path(args.reviews).resolve() if args.reviews else report_dir / "reviews.json"
    ids_path = Path(args.ids).resolve() if args.ids else report_dir / "ids.json"
    ids = _load_ids(ids_path)
    handler = make_handler(report_dir, reviews_path, ids_path)
    srv = ReusableThreadingHTTPServer((args.bind, args.port), handler)
    print(
        f"serving {report_dir} on http://{args.bind}:{args.port}/ "
        f"ids={len(ids)} reviews={reviews_path}",
        flush=True,
    )
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
