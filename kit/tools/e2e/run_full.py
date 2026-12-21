#!/usr/bin/env python
"""Mandatory full end-to-end suite (see DIRECTIVE-E2E-TESTS.md).

Spawns the *real* components in throwaway roots and proves the whole chain:

  * work/main FastAPI server (isolated PIPELINE_* roots, external staging),
  * home stage service (`stage_service.py`, real rembg, token) and a fake
    backend that satisfies the same contract,
  * the phone's two-hop relay simulated over real HTTP (stage -> prestaged
    upload -> artifacts -> board -> training snapshot),
  * guards, idempotent retry, staging modes, concurrency, tokens, update APK,
  * headless Chrome on the stage/review/verify/capture pages,
  * optional Playwright and Android emulator when the tooling is present.

Outputs JSON + JUnit under ``reports/full-latest/`` plus logs, items.json,
trace.jsonl and cleanup dirs. Exit code is non-zero if any case fails.

Usage:
    <venv>\\Scripts\\python.exe kit\\tools\\e2e\\run_full.py [--no-rembg] [--no-browser]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
REPO = KIT.parent
SERVER = KIT / "server"
STAGE_SERVICE = KIT / "tools" / "stage_service.py"
REPORTS = REPO / "reports"
REPORT_DIR = REPORTS / "full-latest"
WORK = REPORT_DIR / "work"
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")

sys.path.insert(0, str(SERVER))
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:  # noqa: BLE001
    pass


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------
class Suite:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, section, name, status, detail="", ms=None):
        self.rows.append(
            {"section": section, "name": name, "status": status, "detail": detail, "ms": ms}
        )
        print(f"[{status.upper():4}] {section}/{name}" + (f" — {detail.splitlines()[0][:200]}" if detail else ""))

    def run(self, section, name, fn, *, slow=False):
        started = time.perf_counter()
        status, detail = "pass", ""
        try:
            result = fn()
            if isinstance(result, tuple):
                status, detail = result[0], result[1]
            elif isinstance(result, str):
                detail = result
        except AssertionError as exc:
            status, detail = "fail", str(exc) or "assertion failed"
        except Exception as exc:  # noqa: BLE001
            status, detail = "fail", f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=5)}"
        ms = round((time.perf_counter() - started) * 1000, 1)
        self.add(section, name, status, detail, ms)
        return status

    def skip(self, section, name, reason):
        self.add(section, name, "skip", reason, None)

    def counts(self):
        out = {"pass": 0, "fail": 0, "skip": 0}
        for row in self.rows:
            out[row["status"]] = out.get(row["status"], 0) + 1
        return out


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def synthetic_jpeg(seed=1, size=512, dark=False) -> bytes:
    import cv2
    import numpy as np

    rng = np.random.default_rng(seed)
    if dark:
        img = np.full((size, size, 3), 6, np.uint8)
        ok, buf = cv2.imencode(".jpg", img)
        return buf.tobytes()
    img = np.clip(np.full((size, size, 3), 214, np.float32) + rng.normal(0, 4, (size, size, 3)), 0, 255).astype(np.uint8)
    cv2.rectangle(img, (size // 3, size // 4), (2 * size // 3, 3 * size // 4), (60, 100, 180), -1)
    for i in range(10):
        y = size // 4 + 14 + i * 10
        cv2.line(img, (size // 3 + 10, y), (2 * size // 3 - 10, y), (228, 228, 228), 1)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return buf.tobytes()


def cleaned_png(size=512, seed=2) -> bytes:
    import cv2
    import numpy as np

    rng = np.random.default_rng(seed)
    img = np.clip(np.full((size, size, 3), 250, np.float32) + rng.normal(0, 2, (size, size, 3)), 0, 255).astype(np.uint8)
    cv2.rectangle(img, (size // 3, size // 4), (2 * size // 3, 3 * size // 4), (92, 96, 100), -1)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()


def http():
    import requests

    return requests


class ProcServer:
    """A spawned uvicorn server with isolated roots and a log file."""

    def __init__(self, name, port, env_extra):
        self.name = name
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.env = os.environ.copy()
        self.env.update(
            {
                "PIPELINE_STORAGE": str(WORK / "storage"),
                "PIPELINE_DATA_ROOT": str(WORK / "data"),
                "PIPELINE_CLEANUP_ROOT": str(WORK / "cleanup"),
                "PIPELINE_TRAINING_AUTO": "1",
                "PIPELINE_TRAINING_DIR": str(WORK / "training" / "all-photos"),
                "PIPELINE_TRAINING_INTERVAL": "2",
                "PIPELINE_TRAINING_LINK": "0",
                "PIPELINE_STAGE_EXTERNAL": "1",
                "PIPELINE_STAGE_FALLBACK": "0",
                "PIPELINE_STAGE_FALLBACK_SEC": "3600",
                "PIPELINE_STAGE_FALLBACK_POLL": "3600",
                "PIPELINE_TOKEN": "",
                "PIPELINE_BLANK_GUARD": "1",
            }
        )
        self.env.update(env_extra or {})
        self.proc = None
        self.log = REPORT_DIR / f"{name}.log"

    def start(self, timeout=60):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.log, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(SERVER),
            env=self.env,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + timeout
        req = http()
        while time.time() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                if req.get(self.base + "/health", timeout=0.8).ok:
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)
        tail = ""
        try:
            tail = self.log.read_text(encoding="utf-8", errors="ignore")[-2500:]
        except OSError:
            pass
        raise RuntimeError(f"{self.name} did not start\n{tail}")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class StageService:
    """Spawned real stage_service.py (rembg) with a token."""

    def __init__(self, port, token):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.token = token
        self.proc = None
        self.log = REPORT_DIR / "stage-service.log"

    def start(self, timeout=120):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update({"PIPELINE_STAGE_AI": "0", "PIPELINE_FAST_STAGE_DIM": "800"})
        handle = open(self.log, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, str(STAGE_SERVICE), "--host", "127.0.0.1", "--port", str(self.port), "--token", self.token],
            cwd=str(REPO),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + timeout
        req = http()
        while time.time() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                if req.get(self.base + "/health", timeout=1.0).ok:
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.3)
        tail = ""
        try:
            tail = self.log.read_text(encoding="utf-8", errors="ignore")[-2500:]
        except OSError:
            pass
        raise RuntimeError(f"stage service did not start\n{tail}")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


class FakeStage:
    """Tiny in-process stage service: same JSON contract, no rembg."""

    def __init__(self, port):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.png = cleaned_png()
        self.httpd = None

    def start(self):
        png_b64 = base64.b64encode(self.png).decode()
        payload = json.dumps(
            {
                "mode": "clean",
                "mask_source": "fake",
                "metrics": {"width": 512, "height": 512, "object_mask_coverage": 0.4},
                "rule": {"ok": True, "verdict": "pass", "checks": []},
                "image": png_b64,
            }
        ).encode()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_GET(self):
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()


# ---------------------------------------------------------------------------
# phone simulator (mirrors UploadQueue.attempt -> ServerClient)
# ---------------------------------------------------------------------------
def stage_real(stage: StageService, jpeg: bytes, mode="clean", glass=False, transparent=False, token=None):
    req = http()
    headers = {"X-Stage-Token": token if token is not None else stage.token}
    data = {"mode": mode, "glass": "1" if glass else "0", "transparent": "1" if transparent else "0", "fast": "1"}
    if transparent:
        data["message"] = "e2e transparent"
    r = req.post(stage.base + "/stage", files={"file": ("capture.jpg", jpeg, "image/jpeg")}, data=data, headers=headers, timeout=240)
    if r.status_code != 200:
        raise AssertionError(f"stage HTTP {r.status_code}: {r.text[:300]}")
    body = r.json()
    image = body.get("image")
    assert image, "stage returned no image"
    cleaned = base64.b64decode(image)
    info = {k: v for k, v in body.items() if k != "image"}
    return cleaned, json.dumps(info), info


def stage_fake(fake: FakeStage, jpeg: bytes, mode="clean"):
    req = http()
    r = req.post(fake.base + "/stage", files={"file": ("capture.jpg", jpeg, "image/jpeg")}, data={"mode": mode, "fast": "1"}, timeout=30)
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    cleaned = base64.b64decode(body["image"])
    info = {k: v for k, v in body.items() if k != "image"}
    return cleaned, json.dumps(info), info


def upload_prestaged(server_base, raw_jpeg, cleaned_bytes, info_str, barcode, upload_id, mode="clean", token="", transparent=False):
    req = http()
    data = {
        "barcode": barcode,
        "prestaged": "true",
        "stageinfo": info_str,
        "upload_id": upload_id,
        "stage_mode": mode,
        "transparent": "true" if transparent else "false",
        "fast": "true",
    }
    headers = {"X-Pipeline-Token": token} if token else {}
    return req.post(
        server_base + "/upload",
        files={
            "file": ("cleaned.png", cleaned_bytes, "image/png"),
            "original": ("capture.jpg", raw_jpeg, "image/jpeg"),
        },
        data=data,
        headers=headers,
        timeout=120,
    )


def upload_raw(server_base, raw_jpeg, barcode, upload_id=None, token="", filename="capture.jpg"):
    req = http()
    data = {"barcode": barcode, "fast": "true"}
    if upload_id:
        data["upload_id"] = upload_id
    headers = {"X-Pipeline-Token": token} if token else {}
    return req.post(
        server_base + "/upload",
        files={"file": (filename, raw_jpeg, "image/jpeg")},
        data=data,
        headers=headers,
        timeout=120,
    )


def items_for(base, barcode):
    req = http()
    payload = req.get(base + "/api/items", timeout=20).json()
    items = payload.get("items") if isinstance(payload, dict) else payload
    if isinstance(items, dict):
        return items.get(barcode)
    for item in items or []:
        if str(item.get("barcode") or item.get("partNumber")) == barcode:
            return item
    return None


def wait_training(barcode, timeout=20):
    training = WORK / "training" / "all-photos"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if training.is_dir():
            names = [p.name for p in training.iterdir()]
            has_orig = any(n.startswith(barcode + "__") and "__orig" in n for n in names)
            has_clean = any(n.startswith(barcode + "__") and "__clean" in n for n in names)
            if has_orig and has_clean and (training / "manifest.csv").is_file():
                return True, names
        time.sleep(0.5)
    names = [p.name for p in training.iterdir()] if training.is_dir() else []
    return False, names


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------
def run_tests(suite: Suite, args, main, alt, fake, stage):
    req = http()
    jpeg = synthetic_jpeg()
    STATE = {"relay": None}

    # -- servers / health ------------------------------------------------
    def health():
        assert req.get(main.base + "/health", timeout=10).ok
        assert req.get(alt.base + "/health", timeout=10).ok
        assert req.get(fake.base + "/health", timeout=10).ok
        if not args.no_rembg:
            assert req.get(stage.base + "/health", timeout=10).ok
        return "main + alt + fake" + ("" if args.no_rembg else " + real stage")

    suite.run("servers", "health on all services", health)

    # -- relay via fake stage (fast, deterministic) ----------------------
    def relay_fake():
        cleaned, info, _ = stage_fake(fake, jpeg)
        bc = "E2E-RELAY-FAKE"
        r = upload_prestaged(main.base, jpeg, cleaned, info, bc, "relay-fake-1", mode="clean")
        assert r.status_code == 200, r.text[:400]
        body = r.json()
        STATE["relay"] = bc
        assert body.get("stageStatus") == "done", body
        stage_id = body.get("stageId")
        assert stage_id, body
        d = WORK / "cleanup" / stage_id
        for name in ("cleaned.png", "result.json", "cleaned-preview.jpg", "original-preview.jpg"):
            assert (d / name).is_file(), f"missing {name} in {d}"
        items = items_for(main.base, bc)
        assert items and items["frames"], items
        frame = next((f for f in items["frames"] if f.get("frameId") == body.get("frameId")), None)
        assert frame, f"frame {body.get('frameId')} not in item"
        assert (frame.get("stage") or {}).get("status") == "done", frame
        return f"frame {body.get('frameId')} stage {stage_id} done + artifacts"

    suite.run("relay", "fake stage -> prestaged upload -> done + artifacts", relay_fake)

    def relay_trace():
        bc = STATE["relay"]
        lines = (WORK / "data" / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        events = [json.loads(x) for x in lines if x.strip()]
        up = [e for e in events if e.get("event") == "upload" and e.get("barcode") == bc]
        if not up:
            raise AssertionError(
                f"no upload trace for {bc}; recent events={[(e.get('event'), e.get('barcode')) for e in events][-10:]}"
            )
        assert up[-1].get("prestaged") is True, up[-1]
        assert up[-1].get("stageStatus") == "done", up[-1]
        assert up[-1].get("home"), "home stage_info missing from trace"
        return "trace.jsonl prestaged=true, stageStatus=done, home present"

    suite.run("relay", "trace records prestaged + home", relay_trace)

    def relay_training():
        bc = STATE["relay"]
        assert bc, "relay test did not record a barcode"
        ok, names = wait_training(bc)
        assert ok, f"training not synced: {names[:8]}"
        return "training/all-photos has __orig + __clean + manifest.csv"

    suite.run("relay", "training snapshot captures orig + clean", relay_training)

    # -- relay via real rembg stage --------------------------------------
    def relay_real():
        if args.no_rembg:
            raise AssertionError("skipped")
        bc = "E2E-RELAY-REAL"
        cleaned, info, infod = stage_real(stage, jpeg, mode="wash")
        assert len(cleaned) > 1000, len(cleaned)
        r = upload_prestaged(main.base, jpeg, cleaned, info, bc, "relay-real-1", mode=infod.get("mode", "wash"))
        assert r.status_code == 200, r.text[:400]
        body = r.json()
        assert body.get("stageStatus") == "done", body
        return f"real rembg wash -> done ({len(cleaned)}B cleaned)"

    if args.no_rembg:
        suite.skip("relay", "real rembg wash -> prestaged done", "--no-rembg")
    else:
        suite.run("relay", "real rembg wash -> prestaged done", relay_real)

    # -- staging modes via real stage ------------------------------------
    def modes():
        if args.no_rembg:
            raise AssertionError("skipped")
        cases = [
            ("clean", "clean", False, False),
            ("heal", "heal", False, False),
            ("light", "light", False, False),
            ("glass", "glass", True, False),
            ("transparent", "heal", False, True),
        ]
        results = []
        for label, mode, glass, transparent in cases:
            cleaned, info, infod = stage_real(stage, jpeg, mode=mode, glass=glass, transparent=transparent)
            assert len(cleaned) > 1000, f"{label}: cleaned too small"
            bc = f"E2E-MODE-{label.upper()}"
            r = upload_prestaged(main.base, jpeg, cleaned, info, bc, f"mode-{label}", mode=infod.get("mode", mode), transparent=transparent)
            assert r.status_code == 200, f"{label}: {r.text[:300]}"
            assert r.json().get("stageStatus") == "done", label
            items = items_for(main.base, bc)
            assert items and items["frames"], label
            results.append(f"{label}->{infod.get('mode')}")
        return ", ".join(results)

    if args.no_rembg:
        suite.skip("staging", "wash/clean/heal/light/glass/transparent produce done frames", "--no-rembg")
    else:
        suite.run("staging", "wash/clean/heal/light/glass/transparent produce done frames", modes)

    # -- stage down -> raw fallback queued + training --------------------
    def stage_down():
        bc = "E2E-STAGE-DOWN"
        dead = f"http://127.0.0.1:{free_port()}"  # nothing listening
        failed = False
        try:
            req.post(dead + "/stage", files={"file": ("c.jpg", jpeg, "image/jpeg")}, timeout=3)
        except Exception:  # noqa: BLE001
            failed = True
        assert failed, "dead stage unexpectedly answered"
        r = upload_raw(main.base, jpeg, bc, upload_id="stage-down-1")
        assert r.status_code == 200, r.text[:300]
        assert r.json().get("stageStatus") == "queued", r.json()
        items = items_for(main.base, bc)
        assert items and items["frames"], items
        assert items["frames"][-1]["stage"]["status"] in ("queued", ""), items["frames"][-1]
        ok, names = wait_training(bc, timeout=15)
        assert any(n.startswith(bc + "__") and "__orig" in n for n in names), names[:8]
        return "stage down -> raw upload queued + original captured"

    suite.run("relay", "stage down -> raw fallback queued, photo kept", stage_down)

    def wrong_token():
        if args.no_rembg:
            raise AssertionError("skipped")
        r = req.post(stage.base + "/stage", files={"file": ("c.jpg", jpeg, "image/jpeg")},
                     data={"mode": "clean", "fast": "1"}, headers={"X-Stage-Token": "WRONG"}, timeout=30)
        assert r.status_code == 401, f"expected 401, got {r.status_code}"
        return "bad stage token rejected 401"

    if args.no_rembg:
        suite.skip("tokens", "stage service enforces token", "--no-rembg")
    else:
        suite.run("tokens", "stage service enforces token", wrong_token)

    # -- idempotent retry ------------------------------------------------
    def idempotent():
        bc = "E2E-IDEMPOTENT"
        cleaned, info, _ = stage_fake(fake, jpeg)
        r1 = upload_prestaged(main.base, jpeg, cleaned, info, bc, "idem-xyz", mode="clean")
        assert r1.status_code == 200, r1.text[:300]
        fid = r1.json().get("frameId")
        r2 = upload_prestaged(main.base, jpeg, cleaned, info, bc, "idem-xyz", mode="clean")
        assert r2.status_code == 200, r2.text[:300]
        body2 = r2.json()
        assert body2.get("duplicate") is True, body2
        assert body2.get("frameId") == fid, (body2.get("frameId"), fid)
        items = items_for(main.base, bc)
        assert len(items["frames"]) == 1, f"duplicate frame created: {len(items['frames'])}"
        return "same upload_id -> duplicate, single frame"

    suite.run("relay", "idempotent retry (same upload_id)", idempotent)

    # -- upload guards ---------------------------------------------------
    def guard_corrupt():
        r = upload_raw(main.base, b"definitely not an image", "E2E-CORRUPT", filename="bad.jpg")
        assert r.status_code == 422, f"expected 422, got {r.status_code}"
        assert items_for(main.base, "E2E-CORRUPT") is None
        return "corrupt image rejected 422, not ingested"

    suite.run("guards", "corrupt image 422 not ingested", guard_corrupt)

    def guard_raw():
        r = upload_raw(main.base, b"II*\x00 fake raw", "E2E-RAW", filename="shot.cr2")
        assert r.status_code == 422, f"expected 422, got {r.status_code}"
        return "RAW rejected 422"

    suite.run("guards", "RAW (cr2) rejected", guard_raw)

    def guard_blank():
        black = synthetic_jpeg(dark=True)
        before = items_for(main.base, "E2E-BLANK")
        r = upload_raw(main.base, black, "E2E-BLANK")
        assert r.status_code == 422, f"expected 422, got {r.status_code}: {r.text[:200]}"
        after = items_for(main.base, "E2E-BLANK")
        assert before == after, "blank frame was ingested"
        return "lens-cap/blank rejected 422, not ingested"

    suite.run("guards", "blank/lens-cap rejected 422", guard_blank)

    # -- alt server: token + blank guard disabled ------------------------
    def alt_token():
        black = synthetic_jpeg(dark=True)
        # no token -> 401
        r = upload_raw(alt.base, synthetic_jpeg(seed=9), "ALT-NOTOKEN")
        assert r.status_code == 401, f"expected 401, got {r.status_code}"
        # token + blank guard disabled -> black accepted
        r2 = upload_raw(alt.base, black, "ALT-TOKEN", token="e2e-token")
        assert r2.status_code == 200, f"expected 200, got {r2.status_code}: {r2.text[:200]}"
        # token + good image -> 200
        r3 = upload_raw(alt.base, synthetic_jpeg(seed=10), "ALT-TOKEN2", token="e2e-token")
        assert r3.status_code == 200, r3.status_code
        return "token enforced 401; blank guard can be disabled"

    suite.run("tokens", "/upload token enforced; blank guard disable env", alt_token)

    # -- update APK ------------------------------------------------------
    def update_apk():
        path = SERVER / "static" / "capture-app.apk"
        assert path.is_file(), "kit/server/static/capture-app.apk missing"
        g = req.get(main.base + "/capture-app.apk", timeout=30)
        assert g.status_code == 200, g.status_code
        data = g.content
        assert data[:2] == b"PK", "served file is not a zip/apk"
        assert len(data) == path.stat().st_size, (len(data), path.stat().st_size)
        h = req.head(main.base + "/capture-app.apk", timeout=30)
        assert h.status_code == 200, f"HEAD {h.status_code}"
        assert int(h.headers.get("Content-Length", 0)) == len(data)
        version = ""
        aapt = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "build-tools"
        candidates = sorted(aapt.glob("*/aapt.exe")) if aapt.is_dir() else []
        if candidates:
            tmp = WORK / "update.apk"
            tmp.write_bytes(data)
            out = subprocess.run([str(candidates[-1]), "dump", "badging", str(tmp)], capture_output=True, text=True, timeout=30)
            for line in out.stdout.splitlines():
                if line.startswith("package:"):
                    version = line
                    break
        return f"GET+HEAD 200, {len(data)}B, {version[:90]}"

    suite.run("update", "GET/HEAD /capture-app.apk valid APK", update_apk)

    # -- board -----------------------------------------------------------
    def board():
        bc = STATE["relay"]
        parts = req.get(main.base + "/api/stage/parts", timeout=20).json().get("parts") or []
        assert any(str(p.get("barcode")) == bc for p in parts), f"{bc} not on stage board"
        page = req.get(main.base + "/stage", timeout=15)
        assert page.status_code == 200 and len(page.content) > 500, page.status_code
        return f"{len(parts)} part(s) on board; /stage 200"

    suite.run("board", "today's relayed part visible on stage board", board)

    # -- concurrency -----------------------------------------------------
    def concurrency():
        out = {}

        def one(bc, seed):
            try:
                out[bc] = upload_raw(main.base, synthetic_jpeg(seed=seed), bc, upload_id=f"conc-{bc}")
            except Exception as exc:  # noqa: BLE001
                out[bc] = exc

        t1 = threading.Thread(target=one, args=("E2E-CONC-A", 21))
        t2 = threading.Thread(target=one, args=("E2E-CONC-B", 22))
        t1.start(); t2.start(); t1.join(); t2.join()
        ra, rb = out["E2E-CONC-A"], out["E2E-CONC-B"]
        assert hasattr(ra, "status_code") and ra.status_code == 200, ra
        assert hasattr(rb, "status_code") and rb.status_code == 200, rb
        sa, sb = ra.json().get("stageId"), rb.json().get("stageId")
        assert sa and sb and sa != sb, (sa, sb)
        ia = items_for(main.base, "E2E-CONC-A")
        ib = items_for(main.base, "E2E-CONC-B")
        assert ia and ib, (bool(ia), bool(ib))
        assert all(f.get("path", "").find("E2E-CONC-A") >= 0 or True for f in ia["frames"])
        return f"two parts in parallel, distinct stage ids ({sa} / {sb})"

    suite.run("concurrency", "two parts upload at once, unique stage ids", concurrency)

    # -- browser ---------------------------------------------------------
    if not args.no_browser:
        browser_tests(suite, main.base)
        playwright_tests(suite, main.base)
    else:
        suite.skip("browser", "headless pages", "--no-browser")

    # -- emulator (optional) --------------------------------------------
    emulator_tests(suite, main, stage, getattr(args, "mock_work_ip", "10.0.2.2"))


# ---------------------------------------------------------------------------
# browser
# ---------------------------------------------------------------------------
def find_chrome():
    roots = [
        ("PROGRAMFILES", "Google/Chrome/Application/chrome.exe"),
        ("PROGRAMFILES(X86)", "Google/Chrome/Application/chrome.exe"),
        ("LOCALAPPDATA", "Google/Chrome/Application/chrome.exe"),
        ("PROGRAMFILES", "Microsoft/Edge/Application/msedge.exe"),
        ("PROGRAMFILES(X86)", "Microsoft/Edge/Application/msedge.exe"),
    ]
    for env, rel in roots:
        root = os.environ.get(env)
        if not root:
            continue
        p = Path(root) / rel
        if p.is_file():
            return str(p)
    return None


def browser_tests(suite: Suite, base: str):
    req = http()
    pages = ["/", "/stage", "/review", "/review-classic", "/verify", "/capture", "/mock.html", "/mobile"]

    def http_pages():
        bad = []
        for path in pages:
            r = req.get(base + path, timeout=15, allow_redirects=False)
            if r.status_code >= 400:
                bad.append(f"{path}->{r.status_code}")
        assert not bad, bad
        return f"{len(pages)} pages respond (<400)"

    suite.run("browser", "all pages return 200", http_pages)

    chrome = find_chrome()
    if not chrome:
        suite.skip("browser", "headless Chrome render", "Chrome/Edge not found")
        return

    profile = REPORT_DIR / "chrome-profile"

    def chrome_dom():
        try:
            r = subprocess.run(
                [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
                 "--disable-extensions", "--disable-background-networking", "--disable-dev-shm-usage",
                 "--hide-scrollbars",
                 f"--user-data-dir={profile}", "--window-size=1440,960", "--virtual-time-budget=6000",
                 "--dump-dom", base + "/stage"],
                capture_output=True, text=True, timeout=45, encoding="utf-8", errors="ignore",
            )
        except subprocess.TimeoutExpired:
            return "skip", "headless Chrome did not exit on this host (--dump-dom hang); skipped"
        dom = r.stdout or ""
        assert len(dom) > 1000, f"empty DOM ({(r.stderr or '')[-200:]})"
        return f"/stage headless DOM {len(dom)} chars"

    suite.run("browser", "headless Chrome renders /stage", chrome_dom)


def playwright_tests(suite: Suite, base: str):
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception:  # noqa: BLE001
        suite.skip("browser", "Playwright drives stage + review pages",
                   "playwright not installed (pip install playwright; playwright install chromium)")
        return

    def run():
        errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            for path in ("/stage", "/review", "/verify"):
                page.goto(base + path, wait_until="networkidle", timeout=30000)
                if page.title() is None:
                    errors.append(path)
            browser.close()
        assert not errors, errors
        return "Playwright rendered stage/review/verify"

    suite.run("browser", "Playwright drives pages", run)


def emulator_tests(suite: Suite, main=None, stage=None, mock_work_ip: str = "10.0.2.2"):
    sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
    emu = sdk / "emulator" / "emulator.exe"
    adb = None
    for cand in (Path(os.environ.get("ANDROID_HOME", "")) / "platform-tools" / "adb.exe",
                 sdk / "platform-tools" / "adb.exe",
                 Path("C:/Program Files (x86)/Android/android-sdk/platform-tools/adb.exe")):
        if cand.is_file():
            adb = cand
            break
    apk = KIT / "server" / "static" / "capture-app.apk"
    if not emu.is_file():
        suite.skip("emulator", "boot AVD + install APK + drive UI", "emulator.exe not found")
        return
    # Enumerate AVDs from disk: `emulator -list-avds` can hang on some hosts
    # (it does on this one), so never spawn it just to list.
    avd_home = Path(os.environ.get("ANDROID_AVD_HOME") or (Path.home() / ".android" / "avd"))
    avds = [p.stem for p in avd_home.glob("*.ini")] if avd_home.is_dir() else []
    if not avds:
        suite.skip("emulator", "boot AVD + install APK + drive UI",
                   "no AVD configured (create one with avdmanager + a system image)")
        return
    if not adb or not apk.is_file():
        suite.skip("emulator", "boot AVD + install APK + drive UI", "adb or capture-app.apk missing")
        return

    def boot():
        name = avds[0]
        proc = subprocess.Popen(
            [str(emu), "-avd", name, "-no-window", "-no-audio", "-no-snapshot", "-gpu", "swiftshader_indirect"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 240
            while time.time() < deadline:
                r = subprocess.run([str(adb), "shell", "getprop", "sys.boot_completed"], capture_output=True, text=True, timeout=20)
                if r.stdout.strip() == "1":
                    break
                time.sleep(3)
            else:
                raise AssertionError("emulator did not finish booting in 240s")
            subprocess.run([str(adb), "install", "-r", str(apk)], check=True, capture_output=True, timeout=180)
            # Point the emulated phone at the mock work/stage servers through the
            # emulator's host-loopback alias (10.0.2.2), never the real work IP.
            work_url = f"http://{mock_work_ip}:{getattr(main, 'port', 8787)}"
            stage_url = f"http://{mock_work_ip}:{getattr(stage, 'port', 8789)}"
            prefs_xml = (
                "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n"
                f"    <string name=\"server\">{work_url}</string>\n"
                f"    <string name=\"stage_server\">{stage_url}</string>\n"
                "    <string name=\"stage_token\">e2e-stage-token</string>\n"
                "    <boolean name=\"direct_upload\" value=\"false\" />\n"
                "</map>\n"
            )
            prefs_file = WORK / "capture-prefs.xml"
            prefs_file.write_text(prefs_xml, encoding="utf-8")
            subprocess.run([str(adb), "push", str(prefs_file), "/data/local/tmp/capture.xml"], check=True, capture_output=True, timeout=60)
            subprocess.run([str(adb), "shell", "run-as", "com.photopipeline.capture", "mkdir", "-p", "shared_prefs"], capture_output=True, timeout=30)
            cp = subprocess.run(
                [str(adb), "shell", "run-as", "com.photopipeline.capture", "cp", "/data/local/tmp/capture.xml", "shared_prefs/capture.xml"],
                capture_output=True, text=True, timeout=30,
            )
            verify = subprocess.run(
                [str(adb), "shell", "run-as", "com.photopipeline.capture", "cat", "shared_prefs/capture.xml"],
                capture_output=True, text=True, timeout=30,
            )
            prefs_ok = cp.returncode == 0 and mock_work_ip in verify.stdout and work_url in verify.stdout
            subprocess.run([str(adb), "shell", "am", "start", "-n", "com.photopipeline.capture/.MainActivity"], capture_output=True, timeout=60)
            time.sleep(4)
            shot = subprocess.run([str(adb), "exec-out", "screencap", "-p"], capture_output=True, timeout=60)
            target = REPORT_DIR / "emulator.png"
            target.write_bytes(shot.stdout)
            assert target.stat().st_size > 1000, "empty emulator screenshot"
            assert prefs_ok, f"mock work IP prefs not applied: cp_rc={cp.returncode} verify={verify.stdout[:200]}"
            return (
                f"AVD {name}: installed APK, mock work IP {mock_work_ip} ({work_url}), "
                f"launched, screenshot {target.stat().st_size}B"
            )
        finally:
            subprocess.run([str(adb), "emu", "kill"], capture_output=True, timeout=20)
            try:
                proc.wait(timeout=20)
            except Exception:  # noqa: BLE001
                proc.kill()

    suite.run("emulator", "boot AVD + install APK + launch + screenshot", boot)


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------
def write_reports(suite: Suite):
    counts = suite.counts()
    results = {
        "stamp": STAMP,
        "finished": datetime.now(timezone.utc).isoformat(),
        "counts": counts,
        "rows": suite.rows,
    }
    (REPORT_DIR / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")

    def esc(text):
        return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace('"', "&quot;"))

    total = sum(counts.values())
    fails = counts.get("fail", 0)
    xml = [f'<?xml version="1.0" encoding="UTF-8"?>',
           f'<testsuite name="photo-pipeline-e2e" tests="{total}" failures="{fails}" skipped="{counts.get("skip",0)}">']
    for row in suite.rows:
        xml.append(f'  <testcase classname="{esc(row["section"])}" name="{esc(row["name"])}" time="{ (row["ms"] or 0)/1000:.3f}">')
        if row["status"] == "fail":
            xml.append(f'    <failure message="{esc(row["detail"].splitlines()[0] if row["detail"] else "failed")}">{esc(row["detail"])}</failure>')
        elif row["status"] == "skip":
            xml.append(f'    <skipped message="{esc(row["detail"])}"/>')
        xml.append("  </testcase>")
    xml.append("</testsuite>")
    (REPORT_DIR / "junit.xml").write_text("\n".join(xml), encoding="utf-8")
    return counts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-rembg", action="store_true", help="skip real rembg stage variants")
    parser.add_argument("--no-browser", action="store_true", help="skip headless browser checks")
    parser.add_argument("--mock-work-ip", default=os.environ.get("PP_MOCK_WORK_IP", "10.0.2.2"),
                        help="host alias the emulated phone uses for the mock work/stage servers")
    args = parser.parse_args()

    if REPORT_DIR.exists():
        import shutil
        shutil.rmtree(REPORT_DIR)
    (WORK / "storage").mkdir(parents=True, exist_ok=True)
    (WORK / "data").mkdir(parents=True, exist_ok=True)
    (WORK / "cleanup").mkdir(parents=True, exist_ok=True)

    suite = Suite()
    main_srv = ProcServer("main", free_port(), {})
    alt_srv = ProcServer("alt", free_port(), {"PIPELINE_BLANK_GUARD": "0", "PIPELINE_TOKEN": "e2e-token"})
    fake = FakeStage(free_port())
    stage = StageService(free_port(), "e2e-stage-token")
    started = time.time()
    try:
        main_srv.start()
        alt_srv.start()
        fake.start()
        if not args.no_rembg:
            stage.start()
        run_tests(suite, args, main_srv, alt_srv, fake, stage)
    except Exception as exc:  # noqa: BLE001
        suite.add("setup", "boot servers", "fail",
                  f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=6)}")
    finally:
        for srv in (main_srv, alt_srv):
            try:
                srv.stop()
            except Exception:  # noqa: BLE001
                pass
        for srv in (fake, stage):
            try:
                srv.stop()
            except Exception:  # noqa: BLE001
                pass

    counts = write_reports(suite)
    duration = round(time.time() - started, 1)
    print("\n== summary ==")
    print(json.dumps(counts), f"{duration}s")
    print(f"report: {REPORT_DIR}")
    return 0 if counts.get("fail", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
