#!/usr/bin/env python
"""End-to-end + eval suite for Photo Pipeline.

Runs the deterministic eval matrix, the brightness eval, live HTTP tests
against a throwaway server, headless-Chrome checks of the Status page, and an
optional (default on) spot-retake heal eval with before/after images.

Writes a self-contained HTML report to ``<install>/reports/e2e-latest/``.

Usage:
    <venv>\\Scripts\\python.exe kit\\tools\\e2e\\run_suite.py [--skip-slow] [--port N]
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
SERVER = KIT / "server"
INSTALL = KIT.parent
REPORTS = INSTALL / "reports"
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")
REPORT_DIR = REPORTS / "e2e-latest"
WORK = REPORT_DIR / "work"
IMGDIR = REPORT_DIR / "img"

sys.path.insert(0, str(SERVER))


# ---------------------------------------------------------------------------
# result collection
# ---------------------------------------------------------------------------
class Suite:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, section: str, name: str, status: str, detail: str = "", ms: float | None = None,
            images: list[dict] | None = None) -> None:
        self.rows.append(
            {
                "section": section,
                "name": name,
                "status": status,
                "detail": detail,
                "ms": ms,
                "images": images or [],
            }
        )

    def run(self, section: str, name: str, fn) -> dict:
        started = time.perf_counter()
        status, detail = "pass", ""
        try:
            result = fn()
            if isinstance(result, tuple):
                status, detail = result[0], result[1]
            elif isinstance(result, dict):
                status = result.get("status", "pass")
                detail = result.get("detail", "")
            elif isinstance(result, str):
                detail = result
        except AssertionError as exc:
            status, detail = "fail", str(exc) or "assertion failed"
        except Exception as exc:  # noqa: BLE001 - a test must not kill the suite
            status = "fail"
            detail = f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=4)}"
        ms = round((time.perf_counter() - started) * 1000, 1)
        self.add(section, name, status, detail, ms)
        print(f"[{status.upper():4}] {section}/{name} ({ms} ms)")
        if status != "pass" and detail:
            print("       " + detail.splitlines()[0][:300])
        return self.rows[-1]

    def counts(self) -> dict[str, int]:
        out = {"pass": 0, "fail": 0, "warn": 0, "skip": 0}
        for row in self.rows:
            out[row["status"]] = out.get(row["status"], 0) + 1
        return out


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def base_stage(**overrides):
    stage = {
        "mode": "wash",
        "requestedMode": "wash",
        "fallback": False,
        "rule": {"verdict": "pass", "checks": []},
        "hard_gate": {"fail": False, "violations": []},
        "metrics": {
            "object_mask_coverage": 0.40,
            "changed_fraction": 0.55,
            "product_delta_max": 0,
            "seam_delta": 0,
            "background_p90": 238,
            "background_l": 236,
            "product_l": 90,
            "product_contrast": 146,
            "highlight_clip_fraction": 0.0,
        },
    }
    metrics = overrides.pop("metrics", None)
    if metrics:
        stage["metrics"].update(metrics)
    stage.update(overrides)
    return stage


def synthetic_jpeg(seed: int = 1, size: int = 900) -> bytes:
    import cv2
    import numpy as np

    rng = np.random.default_rng(seed)
    img = np.clip(
        np.full((size, size, 3), 205, np.float32) + rng.normal(0, 6, (size, size, 3)),
        0,
        255,
    ).astype(np.uint8)
    cv2.rectangle(img, (size // 3, size // 4), (2 * size // 3, 3 * size // 4), (70, 110, 190), -1)
    cv2.circle(img, (size // 2, size // 2), size // 8, (40, 70, 150), -1)
    for i in range(12):
        y = size // 4 + 18 + i * 12
        cv2.line(img, (size // 3 + 12, y), (2 * size // 3 - 12, y), (225, 225, 225), 1)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise RuntimeError("could not encode synthetic jpeg")
    return buf.tobytes()


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def find_chrome() -> str | None:
    roots = [
        (os.environ.get("PROGRAMFILES"), "Google/Chrome/Application/chrome.exe"),
        (os.environ.get("PROGRAMFILES(X86)"), "Google/Chrome/Application/chrome.exe"),
        (os.environ.get("LOCALAPPDATA"), "Google/Chrome/Application/chrome.exe"),
        (os.environ.get("PROGRAMFILES"), "Microsoft/Edge/Application/msedge.exe"),
        (os.environ.get("PROGRAMFILES(X86)"), "Microsoft/Edge/Application/msedge.exe"),
    ]
    for root, relative in roots:
        if not root:
            continue
        candidate = Path(root) / relative
        if candidate.is_file():
            return str(candidate)
    return None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# 1. eval matrix
# ---------------------------------------------------------------------------
def eval_tests(suite: Suite) -> None:
    from evals import evaluate_frame

    def case(name, stage, *, expect_verdict, expect_codes=(), glass=False, transparent=False,
             requested="", use_original=False, superseded=False):
        def fn():
            result = evaluate_frame(
                stage,
                glass=glass,
                transparent=transparent,
                requested_mode=requested,
                use_original=use_original,
                superseded=superseded,
            )
            codes = {c["code"] for c in result["checks"]}
            missing = [c for c in expect_codes if c not in codes]
            assert not missing, f"missing checks {missing}; got {sorted(codes)}"
            assert result["verdict"] == expect_verdict, f"verdict {result['verdict']} != {expect_verdict}"
            return "pass", f"verdict={result['verdict']} score={result['score']} codes={sorted(codes)}"

        suite.run("evals", name, fn)

    case(
        "clean requested but produced light -> block",
        base_stage(mode="light", metrics={"object_mask_coverage": 1.0, "changed_fraction": 0.89}),
        requested="clean",
        expect_verdict="block",
        expect_codes=["fallback"],
    )
    case(
        "auto fell back to light -> warn",
        base_stage(mode="light"),
        expect_verdict="warn",
        expect_codes=["fallback-auto"],
    )
    case(
        "mask covers whole frame -> block",
        base_stage(metrics={"object_mask_coverage": 0.99}),
        expect_verdict="block",
        expect_codes=["mask-too-large"],
    )
    case(
        "mask covers almost nothing -> block",
        base_stage(metrics={"object_mask_coverage": 0.01}),
        expect_verdict="block",
        expect_codes=["mask-too-small"],
    )
    case(
        "low coverage + heavy rewrite -> warn",
        base_stage(metrics={"object_mask_coverage": 0.07, "changed_fraction": 0.94}),
        expect_verdict="warn",
        expect_codes=["mask-likely-missed"],
    )
    case(
        "product pixels changed -> block",
        base_stage(metrics={"product_delta_max": 40}),
        expect_verdict="block",
        expect_codes=["product-changed"],
    )
    case(
        "rule gate rejected -> block",
        base_stage(rule={"verdict": "fail", "checks": []}),
        expect_verdict="block",
        expect_codes=["rule"],
    )
    case(
        "hard gate failed -> block",
        base_stage(hard_gate={"fail": True, "violations": ["seam"]}),
        expect_verdict="block",
        expect_codes=["hard-gate"],
    )
    case(
        "transparent item cut out -> block",
        base_stage(mode="wash"),
        transparent=True,
        expect_verdict="block",
        expect_codes=["transparent-cutout"],
    )
    case(
        "transparent item healed -> ok",
        base_stage(mode="heal", requestedMode="heal"),
        transparent=True,
        expect_verdict="ok",
        expect_codes=["transparent"],
    )
    case(
        "glass part -> warn",
        base_stage(),
        glass=True,
        expect_verdict="warn",
        expect_codes=["glass"],
    )
    case(
        "superseded shot -> warn",
        base_stage(),
        superseded=True,
        expect_verdict="warn",
        expect_codes=["superseded"],
    )
    case(
        "use original overrides a bad wash -> ok",
        base_stage(mode="light", rule={"verdict": "fail", "checks": []}),
        use_original=True,
        expect_verdict="ok",
        expect_codes=["original"],
    )
    # brightness / contrast layers
    case(
        "dark paper with headroom -> can lighten",
        base_stage(metrics={"background_l": 202, "product_l": 90, "product_contrast": 112}),
        expect_verdict="ok",
        expect_codes=["can-lighten"],
    )
    case(
        "bright background, low contrast -> block",
        base_stage(metrics={"background_l": 250, "product_l": 235, "product_contrast": 15}),
        expect_verdict="block",
        expect_codes=["low-contrast"],
    )
    case(
        "transparent uses a higher contrast floor -> block",
        base_stage(metrics={"background_l": 240, "product_l": 215, "product_contrast": 25}),
        transparent=True,
        expect_verdict="block",
        expect_codes=["low-contrast"],
    )
    case(
        "highlight clipping -> block",
        base_stage(metrics={"background_l": 240, "product_l": 100, "product_contrast": 140,
                            "highlight_clip_fraction": 0.05}),
        expect_verdict="block",
        expect_codes=["highlight-clipping"],
    )
    case(
        "handled brightness, whiteness headroom -> can lighten",
        base_stage(metrics={"background_l": 214, "product_l": 80, "product_contrast": 150}),
        expect_verdict="ok",
        expect_codes=["can-lighten"],
    )


# ---------------------------------------------------------------------------
# 2. brightness measurement
# ---------------------------------------------------------------------------
def brightness_tests(suite: Suite) -> None:
    import cv2
    import numpy as np

    from brightness import measure

    def fn():
        size = 400
        original = np.full((size, size, 3), 200, np.uint8)
        cv2.rectangle(original, (140, 120), (260, 300), (60, 80, 160), -1)
        cleaned = original.copy()
        band = 20
        border = np.zeros((size, size), bool)
        border[:band, :] = border[-band:, :] = True
        border[:, :band] = border[:, -band:] = True
        cleaned[border] = np.clip(cleaned[border].astype(np.int16) + 35, 0, 255).astype(np.uint8)
        metrics = measure(original, cleaned)
        assert metrics.get("background_l", 0) > 225, metrics
        assert metrics.get("product_l", 999) < 140, metrics
        assert metrics.get("product_contrast", 0) > 80, metrics
        assert metrics.get("highlight_clip_fraction") is not None, metrics
        return "pass", json.dumps({k: metrics.get(k) for k in
                                   ("background_l", "product_l", "product_contrast",
                                    "highlight_clip_fraction")})

    suite.run("brightness", "paper lift measured with product contrast preserved", fn)

    def render_hook():
        import tempfile

        from batch import render_to_dir

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src.jpg"
            size = 600
            rng = np.random.default_rng(3)
            image = np.clip(
                np.full((size, size, 3), 200, np.float32) + rng.normal(0, 4, (size, size, 3)),
                0,
                255,
            ).astype(np.uint8)
            cv2.rectangle(image, (200, 160), (400, 440), (70, 110, 190), -1)
            cv2.imwrite(str(source), image)
            out = render_to_dir(
                source,
                root / "out",
                mode="light",
                glass=False,
                fast=True,
                barcode="BRIGHT1",
                frame_id="0001",
                stage_id="BRIGHT1-0001",
            )
            metrics = out["stage"]["metrics"]
            for key in ("background_l", "product_l", "product_contrast", "highlight_clip_fraction"):
                assert key in metrics, f"{key} missing from stage metrics"
            assert metrics["product_contrast"] > 40, metrics
            return "pass", json.dumps({k: metrics.get(k) for k in
                                       ("background_l", "product_l", "product_contrast",
                                        "highlight_clip_fraction")})

    suite.run("brightness", "render_to_dir emits brightness metrics", render_hook)


# ---------------------------------------------------------------------------
# 3/4. live server + headless browser
# ---------------------------------------------------------------------------
class Live:
    def __init__(self, port: int):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.proc: subprocess.Popen | None = None
        self.log_path = WORK / "server.log"

    def start(self) -> None:
        env = os.environ.copy()
        env.update(
            PIPELINE_STORAGE=str(WORK / "storage"),
            PIPELINE_CLEANUP_ROOT=str(WORK / "cleanup"),
            PIPELINE_DATA_ROOT=str(WORK / "data"),
            PIPELINE_STAGE_EXTERNAL="1",
            PIPELINE_STAGE_FALLBACK_SEC="3600",
            PIPELINE_STAGE_FALLBACK_POLL="3600",
            PIPELINE_TOKEN="",
        )
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(self.log_path, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(SERVER),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                import requests

                if requests.get(self.base + "/health", timeout=0.6).ok:
                    return
            except Exception:  # noqa: BLE001
                pass
            if self.proc.poll() is not None:
                break
            time.sleep(0.2)
        tail = ""
        try:
            tail = self.log_path.read_text(encoding="utf-8", errors="ignore")[-2000:]
        except OSError:
            pass
        raise RuntimeError("server did not start\n" + tail)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def live_tests(suite: Suite, live: Live) -> None:
    import requests

    state: dict = {}

    def r(name, fn):
        suite.run("live", name, fn)

    def health():
        response = requests.get(live.base + "/health", timeout=5)
        assert response.ok, response.text
        return "pass", response.text

    r("GET /health", health)

    def upload_good():
        files = {"file": ("good.jpg", synthetic_jpeg(1), "image/jpeg")}
        response = requests.post(
            live.base + "/upload", files=files, data={"barcode": "TEST0001"}, timeout=30
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body.get("frameId"), body
        assert body.get("stageId"), body
        quality = body.get("quality") or {}
        assert quality.get("verdict") in ("keep", "retake"), quality
        state.update(body)
        return "pass", json.dumps({k: body.get(k) for k in ("barcode", "frameId", "stageId", "stageStatus")}
                                  | {"quality": quality})

    r("POST /upload (valid) returns frame + quality", upload_good)

    def upload_corrupt():
        files = {"file": ("bad.jpg", b"not an image at all", "image/jpeg")}
        response = requests.post(
            live.base + "/upload", files=files, data={"barcode": "TEST0001"}, timeout=20
        )
        assert response.status_code == 422, f"expected 422, got {response.status_code}: {response.text[:200]}"
        return "pass", "corrupt image rejected with 422"

    r("POST /upload (corrupt) rejected 422", upload_corrupt)

    def checkpoints_upload():
        response = requests.get(live.base + "/api/checkpoints?since=0", timeout=10)
        assert response.ok, response.text
        events = response.json().get("events") or []
        assert any(e.get("event") == "upload.received" for e in events), [e.get("event") for e in events]
        state["cursor"] = response.json().get("cursor", 0)
        return "pass", f"{len(events)} checkpoint(s), includes upload.received"

    r("GET /api/checkpoints records upload", checkpoints_upload)

    def fabricate_done():
        import cv2
        import numpy as np

        stage_id = state["stageId"]
        directory = WORK / "cleanup" / stage_id
        directory.mkdir(parents=True, exist_ok=True)
        image = np.full((600, 600, 3), 240, np.uint8)
        cv2.rectangle(image, (200, 160), (400, 460), (70, 110, 190), -1)
        cv2.imwrite(str(directory / "cleaned.png"), image)
        cv2.imwrite(str(directory / "cleaned-preview.jpg"), image)
        (directory / "result.json").write_text(json.dumps({"id": stage_id}), encoding="utf-8")
        stage = {
            "status": "done",
            "id": stage_id,
            "mode": "wash",
            "requestedMode": "wash",
            "fallback": False,
            "rule": {"verdict": "pass", "checks": []},
            "hard_gate": {"fail": False, "violations": []},
            "metrics": {
                "width": 600,
                "height": 600,
                "dimensions_match": True,
                "object_mask_coverage": 0.40,
                "changed_fraction": 0.55,
                "product_delta_max": 0,
                "seam_delta": 0,
                "background_p90": 238,
                "background_l": 236,
                "product_l": 90,
                "product_contrast": 146,
                "highlight_clip_fraction": 0.0,
            },
            "stageMs": 10,
            "writeMs": 5,
            "startedAt": now_iso(),
            "updated": now_iso(),
        }
        response = requests.post(
            live.base + f"/api/items/TEST0001/frames/{state['frameId']}/stage-done",
            json={"stage": stage},
            timeout=20,
        )
        assert response.status_code == 200, response.text
        return "pass", "frame marked done with fabricated artifacts"

    r("POST stage-done accepts finished artifacts", fabricate_done)

    def plan_ready():
        response = requests.get(live.base + "/api/publish/plan", timeout=15)
        assert response.ok, response.text
        plan = response.json()
        parts = plan.get("parts") or []
        part = next((p for p in parts if p.get("barcode") == "TEST0001"), None)
        assert part is not None, [p.get("barcode") for p in parts]
        assert part.get("ready") is True, part
        frame = (part.get("evals") or [{}])[0]
        assert frame.get("verdict") == "ok", frame
        assert (frame.get("brightness") or {}).get("target"), frame
        state["selected"] = part.get("selected") or []
        state["signature"] = part.get("signature")
        return "pass", json.dumps({"ready": part.get("ready"), "selected": state["selected"],
                                   "brightnessTarget": (frame.get("brightness") or {}).get("target")})

    r("GET /api/publish/plan is ready with eval + brightness", plan_ready)

    def stage_ready():
        response = requests.get(live.base + "/api/stage/parts", timeout=15)
        assert response.ok, response.text
        parts = response.json().get("parts") or []
        part = next((p for p in parts if p.get("barcode") == "TEST0001"), None)
        assert part is not None, [p.get("barcode") for p in parts]
        assert part.get("ready") is True, part.get("evalSummary")
        assert (part.get("evalSummary") or {}).get("verdict") == "ok", part.get("evalSummary")
        frame = (part.get("frames") or [{}])[0]
        brightness = (frame.get("eval") or {}).get("brightness") or {}
        assert brightness.get("target") is not None, frame
        return "pass", json.dumps({"ready": part.get("ready"),
                                   "frames": len(part.get("frames") or []),
                                   "brightnessTarget": brightness.get("target")})

    r("GET /api/stage/parts exposes eval + ready", stage_ready)

    def publish_once():
        response = requests.post(
            live.base + "/api/stage/TEST0001/published",
            json={"frameIds": state["selected"]},
            timeout=15,
        )
        assert response.ok, response.text
        body = response.json()
        assert body.get("publishedRev") == 1, body
        state["rev"] = body.get("publishedRev")
        return "pass", json.dumps({k: body.get(k) for k in ("publishedRev", "publishedFrameIds")})

    r("POST published records revision 1", publish_once)

    def publish_idempotent():
        response = requests.post(
            live.base + "/api/stage/TEST0001/published",
            json={"frameIds": state["selected"]},
            timeout=15,
        )
        assert response.ok, response.text
        assert response.json().get("publishedRev") == 1, response.text
        plan = requests.get(live.base + "/api/publish/plan", timeout=15).json()
        part = next(p for p in plan["parts"] if p.get("barcode") == "TEST0001")
        assert part.get("dirty") is False, part
        return "pass", "repeat publish is a no-op; board is clean"

    r("POST published is idempotent; board clean", publish_idempotent)

    def transparent_blocks():
        response = requests.post(
            live.base + "/api/items/TEST0001/transparent",
            json={"transparent": True, "restage": False},
            timeout=15,
        )
        assert response.ok, response.text
        plan = requests.get(live.base + "/api/publish/plan", timeout=15).json()
        part = next(p for p in plan["parts"] if p.get("barcode") == "TEST0001")
        assert part.get("ready") is False, part
        codes = {c["code"] for e in part.get("evals") or [] for c in e.get("checks") or []}
        assert "transparent-cutout" in codes, sorted(codes)
        requests.post(
            live.base + "/api/items/TEST0001/transparent",
            json={"transparent": False, "restage": False},
            timeout=15,
        )
        return "pass", "transparent cut-out blocked, then cleared"

    r("transparent item blocks a cut-out", transparent_blocks)

    def use_original_ok():
        response = requests.post(
            live.base + f"/api/items/TEST0001/frames/{state['frameId']}/use-original",
            json={"value": True},
            timeout=15,
        )
        assert response.ok, response.text
        plan = requests.get(live.base + "/api/publish/plan", timeout=15).json()
        part = next(p for p in plan["parts"] if p.get("barcode") == "TEST0001")
        assert part.get("ready") is True, part
        requests.post(
            live.base + f"/api/items/TEST0001/frames/{state['frameId']}/use-original",
            json={"value": False},
            timeout=15,
        )
        return "pass", "use-original clears the gate"

    r("use-original is publishable", use_original_ok)

    def decision_ok():
        response = requests.post(
            live.base + f"/api/items/TEST0001/frames/{state['frameId']}/decision",
            json={"decision": "approved", "note": "e2e"},
            timeout=15,
        )
        assert response.status_code == 200, response.text
        return "pass", "approved after stage done + rule pass"

    r("POST decision approved", decision_ok)

    def session_flow():
        created = requests.post(live.base + "/api/sessions", json={"label": "e2e"}, timeout=15)
        assert created.ok, created.text
        session_id = created.json()["session"]["id"]
        cards = [{"partNumber": "TEST0001", "title": "", "images": []}]
        first = requests.put(live.base + f"/api/sessions/{session_id}", json={"cards": cards}, timeout=15)
        assert first.ok, first.text
        second = requests.put(live.base + f"/api/sessions/{session_id}", json={"cards": cards}, timeout=15)
        assert second.ok, second.text
        assert second.json().get("unchanged") is True, second.text
        shrink = requests.put(live.base + f"/api/sessions/{session_id}", json={"cards": []}, timeout=15)
        assert shrink.status_code == 409, f"expected 409, got {shrink.status_code}"
        return "pass", "create + idempotent snapshot + shrink refused"

    r("sessions: idempotent snapshot, shrink refused", session_flow)

    def retake_message():
        hints = {"imageWidth": 900, "imageHeight": 900,
                 "points": [{"x": 0.8, "y": 0.2, "r": 0.06, "action": "remove"}]}
        response = requests.post(
            live.base + f"/api/items/TEST0001/frames/{state['frameId']}/retake",
            json={"message": "remove the dark spot top-right", "mode": "heal", "hints": hints},
            timeout=15,
        )
        assert response.ok, response.text
        item = requests.get(live.base + "/api/items/TEST0001", timeout=10).json()
        item = item.get("item") or item
        frame = next(f for f in item["frames"] if f["frameId"] == state["frameId"])
        assert frame.get("retakeMessage") == "remove the dark spot top-right", frame
        assert frame.get("retakeHints"), frame
        events = requests.get(live.base + "/api/checkpoints?since=0", timeout=10).json()["events"]
        assert any(e.get("event") == "retake.requested" for e in events), [e.get("event") for e in events]
        return "pass", "message + hints stored and checkpointed"

    r("retake carries message + brush hints", retake_message)

    def failure_paths():
        restage = requests.post(live.base + "/api/items/TEST0001/frames/NOPE/restage", timeout=10)
        assert restage.status_code == 404, restage.status_code
        published = requests.post(live.base + "/api/stage/TEST0001/published",
                                  json={"frameIds": []}, timeout=10)
        assert published.status_code == 422, published.status_code
        return "pass", "missing frame 404; empty publish 422"

    r("failure paths return correct codes", failure_paths)


def browser_tests(suite: Suite, live: Live) -> None:
    import requests

    chrome = find_chrome()
    if not chrome:
        suite.add("browser", "headless Chrome available", "skip", "Chrome/Edge not found")
        return

    for path in ("/", "/review", "/verify", "/status", "/stage"):
        def check(path=path):
            response = requests.get(live.base + path, timeout=10)
            assert response.status_code == 200, f"{path} -> {response.status_code}"
            return "pass", f"{path} -> 200 ({len(response.content)} bytes)"

        suite.run("browser", f"GET {path}", check)

    screenshot = IMGDIR / "status.png"
    profile = Path(tempfile.mkdtemp(prefix="ppchrome-"))
    common = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--no-first-run",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-dev-shm-usage",
        "--hide-scrollbars",
        f"--user-data-dir={profile}",
        "--window-size=1440,960",
        "--virtual-time-budget=6000",
        "--run-all-compositor-stages-before-draw",
    ]

    def dump_dom(url: str) -> str:
        result = subprocess.run(
            common + ["--dump-dom", url],
            capture_output=True,
            text=True,
            timeout=90,
            encoding="utf-8",
            errors="ignore",
        )
        return result.stdout or ""

    def status_dom():
        dom = dump_dom(live.base + "/status")
        assert "Pipeline Status" in dom, "title marker missing"
        assert "Checkpoints" in dom, "log marker missing"
        assert "TEST0001" in dom, "test item not rendered"
        return "pass", f"Status DOM rendered with item + log ({len(dom)} chars)"

    suite.run("browser", "status page renders items + checkpoint log", status_dom)

    def status_screenshot():
        IMGDIR.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            common + [f"--screenshot={screenshot}", live.base + "/status"],
            capture_output=True,
            text=True,
            timeout=90,
            encoding="utf-8",
            errors="ignore",
        )
        assert screenshot.is_file() and screenshot.stat().st_size > 1000, (result.stderr or "")[-500:]
        return "pass", f"screenshot {screenshot.stat().st_size} bytes"

    row = suite.run("browser", "status screenshot captured", status_screenshot)
    if row["status"] == "pass":
        row["images"].append(
            {"path": "img/status.png", "caption": "Headless Chrome: live Status page"}
        )
    shutil.rmtree(profile, ignore_errors=True)


# ---------------------------------------------------------------------------
# 5. spot retake / heal eval (slow, rembg)
# ---------------------------------------------------------------------------
def spot_retake_tests(suite: Suite) -> None:
    def fn():
        import cv2
        import numpy as np

        from stage import heal_stage

        size = 512
        rng = np.random.default_rng(7)
        image = np.clip(
            np.full((size, size, 3), 214, np.float32) + rng.normal(0, 3, (size, size, 3)),
            0,
            255,
        ).astype(np.uint8)
        cv2.rectangle(image, (170, 160), (342, 360), (80, 110, 185), -1)
        cv2.circle(image, (256, 260), 52, (55, 85, 165), -1)
        # dark blemish on the open paper, away from the product
        cv2.circle(image, (415, 130), 22, (35, 35, 40), -1)
        spot = (slice(104, 156), slice(389, 441))
        product = (slice(200, 330), slice(200, 312))
        before = image.copy()

        IMGDIR.mkdir(parents=True, exist_ok=True)
        before_path = IMGDIR / "spot-before.png"
        after_path = IMGDIR / "spot-after.png"
        cv2.imwrite(str(before_path), before)

        result = heal_stage(image, glass=False)
        cleaned = result.get("cleaned")
        assert cleaned is not None, "heal_stage returned no cleaned image"
        cv2.imwrite(str(after_path), cleaned)
        if isinstance(result.get("masks"), np.ndarray):
            cv2.imwrite(str(IMGDIR / "spot-masks.png"), result["masks"])

        spot_before = float(before[spot].mean())
        spot_after = float(cleaned[spot].mean())
        product_before = float(before[product].mean())
        product_after = float(cleaned[product].mean())
        # The blemish is dark on bright paper, so a successful heal *raises* the
        # mean. Measure the lightening, not the (negative) darkening.
        spot_removed = spot_after - spot_before
        product_delta = abs(product_after - product_before)

        images = [
            {"path": "img/spot-before.png", "caption": "Before: dark blemish on paper"},
            {"path": "img/spot-after.png", "caption": "After: healed / cloned paper"},
        ]
        detail = (
            f"spot mean {spot_before:.1f} -> {spot_after:.1f} (lightened {spot_removed:.1f}); "
            f"product mean {product_before:.1f} -> {product_after:.1f} (delta {product_delta:.2f}); "
            f"mode={(result.get('lasso_info') or {}).get('mode')}"
        )
        status = "pass" if (spot_removed >= 8.0 and product_delta <= 4.0) else "warn"
        suite.add("spot", "spot retake heal removes blemish, keeps product", status, detail,
                  round((time.perf_counter() - started) * 1000, 1), images)
        print(f"[{status.upper():4}] spot/spot retake heal removes blemish, keeps product")
        return status, detail

    started = time.perf_counter()
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        suite.add("spot", "spot retake heal removes blemish, keeps product", "fail",
                  f"{type(exc).__name__}: {exc}", round((time.perf_counter() - started) * 1000, 1))
        print("[FAIL] spot/spot retake heal removes blemish, keeps product")


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------
CSS = """
:root{--bg:#0b0e13;--panel:#121722;--line:#232b39;--text:#e8ecf4;--muted:#94a0b3;
--ok:#34d399;--warn:#f5b94c;--err:#f87171;--accent:#8b5cf6;--info:#60a5fa}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.55 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:28px 20px 80px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:34px 0 10px;border-bottom:1px solid var(--line);padding-bottom:6px}
h3{font-size:14px;margin:18px 0 6px;color:var(--muted);text-transform:uppercase;letter-spacing:.08em}
p{color:#c4cddb;margin:8px 0}
.meta{color:var(--muted);font-size:12.5px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}
.card{flex:1;min-width:150px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px}
.card .n{font-size:28px;font-weight:700}.card .l{color:var(--muted);font-size:12px}
.pass{color:var(--ok)}.fail{color:var(--err)}.warn{color:var(--warn)}.skip{color:var(--muted)}
table{width:100%;border-collapse:collapse;margin:10px 0;font-size:12.5px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600}code{font-family:ui-monospace,Consolas,monospace;font-size:12px;color:#c4a6ff}
.pill{display:inline-block;font-size:10.5px;font-weight:700;text-transform:uppercase;border-radius:999px;padding:1px 8px}
.pill.pass{background:#052e1c;color:#bbf7d0}.pill.fail{background:#3a1010;color:#fecaca}
.pill.warn{background:#3a2a06;color:#fde68a}.pill.skip{background:#1c2230;color:#c3cad6}
details{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:8px 10px;margin:6px 0}
summary{cursor:pointer;color:#c4cddb}pre{white-space:pre-wrap;color:#9aa2ad;font-size:11.5px;margin:8px 0 0}
img{max-width:100%;border:1px solid var(--line);border-radius:8px;background:#05070a}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
figure{margin:0}figcaption{color:var(--muted);font-size:12px;margin-top:5px}
.note{background:#141a24;border-left:3px solid var(--accent);padding:10px 14px;border-radius:6px;margin:14px 0}
"""

SECTION_TITLES = {
    "evals": "1. Eval matrix - publish-gate failure modes",
    "brightness": "2. Brightness / lightness eval",
    "live": "3. Live API tests",
    "browser": "4. Headless browser",
    "spot": "5. Spot retake / heal eval",
}


def build_report(suite: Suite, live: Live, started: str, duration: float) -> Path:
    counts = suite.counts()
    ok = counts.get("pass", 0)
    bad = counts.get("fail", 0)
    warn = counts.get("warn", 0)
    head = []
    head.append("<!doctype html><html><head><meta charset='utf-8'>")
    head.append("<meta name='viewport' content='width=device-width,initial-scale=1'>")
    head.append("<title>Photo Pipeline - E2E & Eval Report</title>")
    head.append("<style>" + CSS + "</style></head><body><div class='wrap'>")
    head.append("<h1>Photo Pipeline - End-to-End &amp; Eval Report</h1>")
    head.append(
        f"<div class='meta'>Run {html.escape(started)} &middot; {duration:.1f}s &middot; "
        f"server {html.escape(live.base)} &middot; id {html.escape(STAMP)}</div>"
    )
    head.append("<div class='cards'>")
    head.append(f"<div class='card'><div class='n pass'>{ok}</div><div class='l'>passed</div></div>")
    head.append(f"<div class='card'><div class='n fail'>{bad}</div><div class='l'>failed</div></div>")
    head.append(f"<div class='card'><div class='n warn'>{warn}</div><div class='l'>warned</div></div>")
    head.append(f"<div class='card'><div class='n skip'>{counts.get('skip',0)}</div><div class='l'>skipped</div></div>")
    head.append("</div>")
    head.append(
        "<div class='note'><strong>What this covers.</strong> The publish gate's failure modes are "
        "checked as pure functions, the brightest-safe-background eval is exercised on synthetic "
        "images, and a throwaway server is driven end-to-end (upload, stage result, publish plan, "
        "published revisions, transparent/use-original, retake with message + brush hints, sessions). "
        "Headless Chrome renders the live Status page, and the spot-retake eval measures whether the "
        "heal pass removes a paper blemish without touching the product.</div>"
    )
    body = []
    order = []
    for row in suite.rows:
        if row["section"] not in order:
            order.append(row["section"])
    for section in order:
        rows = [r for r in suite.rows if r["section"] == section]
        body.append(f"<h2>{html.escape(SECTION_TITLES.get(section, section))}</h2>")
        body.append("<table><thead><tr><th>Test</th><th>Status</th><th>Time</th></tr></thead><tbody>")
        for row in rows:
            status = row["status"]
            body.append(
                "<tr><td><strong>" + html.escape(row["name"]) + "</strong>"
                + (f"<br><span class='meta'>{html.escape(row['detail'].splitlines()[0])}</span>" if row["detail"] else "")
                + "</td>"
                + f"<td><span class='pill {status}'>{status}</span></td>"
                + f"<td class='meta'>{'' if row['ms'] is None else str(row['ms']) + ' ms'}</td></tr>"
            )
            if row["detail"] and (status in ("fail", "warn") or len(row["detail"]) > 90):
                body.append(
                    "<tr><td colspan='3'><details><summary>detail</summary><pre>"
                    + html.escape(row["detail"]) + "</pre></details></td></tr>"
                )
            if row["images"]:
                body.append("<tr><td colspan='3'><div class='grid'>")
                for image in row["images"]:
                    body.append(
                        "<figure><img src='" + html.escape(image["path"]) + "' alt=''>"
                        "<figcaption>" + html.escape(image.get("caption", "")) + "</figcaption></figure>"
                    )
                body.append("</div></td></tr>")
        body.append("</tbody></table>")
    body.append("<h2>Reproduce</h2>")
    body.append("<p>Run the same suite with:</p><pre>&lt;venv&gt;\\Scripts\\python.exe "
                "kit\\tools\\e2e\\run_suite.py</pre>")
    body.append("<p>Add <code>--skip-slow</code> to skip the rembg-backed heal eval. "
                "The temporary server's storage, data, cleanup and log are under "
                "<code>reports/e2e-latest/work/</code>.</p>")
    body.append("<h2>Scope note</h2>")
    body.append("<p>Android/Kotlin is not built or tested on this PC (no Android SDK). "
                "Capture-app source changes are pushed for the home PC to build; see "
                "<code>kit/docs/android-workflow.md</code>.</p>")
    body.append("</div></body></html>")
    target = REPORT_DIR / "index.html"
    target.write_text("".join(head + body), encoding="utf-8")
    (REPORT_DIR / "results.json").write_text(
        json.dumps({"stamp": STAMP, "started": started, "duration": duration,
                    "counts": counts, "rows": suite.rows}, indent=2),
        encoding="utf-8",
    )
    return target


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-slow", action="store_true", help="skip the rembg heal eval")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()

    if REPORT_DIR.exists():
        shutil.rmtree(REPORT_DIR)
    WORK.mkdir(parents=True, exist_ok=True)
    IMGDIR.mkdir(parents=True, exist_ok=True)

    started = datetime.now().astimezone().isoformat(timespec="seconds")
    suite = Suite()
    print("== eval matrix ==")
    eval_tests(suite)
    print("== brightness eval ==")
    brightness_tests(suite)

    live = Live(args.port or free_port())
    print(f"== live server on {live.base} ==")
    try:
        live.start()
        live_tests(suite, live)
        print("== headless browser ==")
        browser_tests(suite, live)
    except Exception as exc:  # noqa: BLE001
        suite.add("live", "server/browser phase", "fail", f"{type(exc).__name__}: {exc}")
    finally:
        live.stop()

    if not args.skip_slow:
        print("== spot retake / heal (slow) ==")
        spot_retake_tests(suite)
    else:
        suite.add("spot", "spot retake heal removes blemish, keeps product", "skip",
                  "--skip-slow set")

    duration = (datetime.now().astimezone() - datetime.fromisoformat(started)).total_seconds()
    report = build_report(suite, live, started, duration)
    counts = suite.counts()
    print("\n== summary ==")
    print(json.dumps(counts))
    print(f"report: {report}")
    copy = REPORTS / f"e2e-{STAMP}"
    try:
        shutil.copytree(REPORT_DIR, copy)
    except OSError:
        pass
    return 0 if counts.get("fail", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
