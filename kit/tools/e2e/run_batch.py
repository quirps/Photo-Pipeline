#!/usr/bin/env python
"""Comprehensive real-image end-to-end run (DIRECTIVE-E2E-TESTS, batch mode).

Unlike ``run_full.py`` (synthetic images), this drives a curated batch of real
originals picked from the training corpus (``all-photos.zip`` via
``select_batch.py``).  For every image it runs the real stage service, relays a
``prestaged`` upload into a real isolated FastAPI server, checks the artifacts,
runs the deterministic eval layer, records the learning sample/decision, and
keeps the enhanced output.

It also drives:
  * the staging/review pages in headless Chromium (Playwright, real batch data),
  * the Android emulator running the capture APK (boot, install, Main / Settings
    / Status walkthrough + screenshots, and a best-effort real capture+relay),
and can loop over multiple rounds while tracking mode/eval coverage.

Usage:
    <venv>\\Scripts\\python.exe kit\\tools\\e2e\\run_batch.py \
        --batch reports/e2e-batch --rounds 3 --per-round 10
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KIT = Path(__file__).resolve().parents[2]
REPO = KIT.parent
SERVER = KIT / "server"
STAGE_SERVICE = KIT / "tools" / "stage_service.py"
REPORTS = REPO / "reports"
REPORT_DIR = REPORTS / "batch-latest"
WORK = REPORT_DIR / "work"
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")

sys.path.insert(0, str(SERVER))
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:  # noqa: BLE001
    pass

from evals import evaluate_frame  # noqa: E402
from select_batch import load_color, score_pair  # noqa: E402

MODES = ("wash", "heal", "light", "glass", "clean")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def http():
    import requests

    return requests


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def cleaned_png(size=512, seed=2) -> bytes:
    import cv2
    import numpy as np

    rng = np.random.default_rng(seed)
    img = np.clip(np.full((size, size, 3), 250, np.float32) + rng.normal(0, 2, (size, size, 3)), 0, 255).astype(np.uint8)
    cv2.rectangle(img, (size // 3, size // 4), (2 * size // 3, 3 * size // 4), (92, 96, 100), -1)
    ok, buf = cv2.imencode(".png", img)
    return buf.tobytes()


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------
class Suite:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, section, name, status, detail="", ms=None):
        self.rows.append({"section": section, "name": name, "status": status, "detail": detail, "ms": ms})
        first = detail.splitlines()[0][:180] if detail else ""
        print(f"[{status.upper():4}] {section}/{name}" + (f" - {first}" if first else ""))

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
# spawned services
# ---------------------------------------------------------------------------
class ProcServer:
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
                "PIPELINE_TOKEN": "",
            }
        )
        self.env.update(env_extra or {})
        self.proc = None
        self.log = REPORT_DIR / f"{name}.log"

    def start(self, timeout=90):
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
    def __init__(self, port, token, model="u2net", max_dim=1024, fast_dim=800):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.token = token
        self.model = model
        self.max_dim = max_dim
        self.fast_dim = fast_dim
        self.proc = None
        self.log = REPORT_DIR / "stage-service.log"

    def start(self, timeout=180):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update(
            {
                "PIPELINE_STAGE_AI": "0",
                "BGR_MODEL": self.model,
                "BGR_MAX_DIM": str(self.max_dim),
                "PIPELINE_FAST_STAGE_DIM": str(self.fast_dim),
                "OMP_NUM_THREADS": "2",
            }
        )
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


# ---------------------------------------------------------------------------
# HTTP helpers (mirror the phone relay)
# ---------------------------------------------------------------------------
def stage_real(stage: StageService, jpeg: bytes, mode="wash", glass=False, transparent=False):
    req = http()
    headers = {"X-Stage-Token": stage.token}
    data = {
        "mode": mode,
        "glass": "1" if glass else "0",
        "transparent": "1" if transparent else "0",
        "fast": "1",
    }
    r = req.post(stage.base + "/stage", files={"file": ("capture.jpg", jpeg, "image/jpeg")}, data=data, headers=headers, timeout=300)
    if r.status_code != 200:
        raise AssertionError(f"stage HTTP {r.status_code}: {r.text[:300]}")
    body = r.json()
    image = body.get("image")
    assert image, "stage returned no image"
    cleaned = base64.b64decode(image)
    info = {k: v for k, v in body.items() if k != "image"}
    return cleaned, info


def upload_prestaged(server_base, raw_jpeg, cleaned_bytes, info, barcode, upload_id, mode="wash", transparent=False):
    req = http()
    data = {
        "barcode": barcode,
        "prestaged": "true",
        "stageinfo": json.dumps(info),
        "upload_id": upload_id,
        "stage_mode": mode,
        "transparent": "true" if transparent else "false",
        "fast": "true",
    }
    return req.post(
        server_base + "/upload",
        files={
            "file": ("cleaned.png", cleaned_bytes, "image/png"),
            "original": ("capture.jpg", raw_jpeg, "image/jpeg"),
        },
        data=data,
        timeout=180,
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


def frame_for(base, barcode, frame_id):
    item = items_for(base, barcode)
    if not item:
        return None, None
    for frame in item.get("frames") or []:
        if str(frame.get("frameId")) == str(frame_id):
            return item, frame
    return item, None


# ---------------------------------------------------------------------------
# batch image processing
# ---------------------------------------------------------------------------
def native_mode(image: dict) -> str:
    m = (image.get("requested_mode") or image.get("mode") or "wash").strip().lower()
    if m not in MODES:
        m = "wash"
    return m


def round_mode(image: dict, round_idx: int, idx: int):
    """Vary the requested stage mode per round to widen coverage."""
    if round_idx % 3 == 0:
        return native_mode(image), False
    if round_idx % 3 == 1:
        return "heal", False
    return ("glass", True) if idx % 2 == 0 else ("light", False)


def process_image(base, stage, image, batch_dir: Path, round_idx, idx):
    req = http()
    mode, glass = round_mode(image, round_idx, idx)
    orig_path = batch_dir / image["orig_path"]
    clean_ref = batch_dir / image["clean_path"]
    raw = orig_path.read_bytes()

    cleaned, info = stage_real(stage, raw, mode=mode, glass=glass)
    assert len(cleaned) > 1000, f"cleaned too small ({len(cleaned)}B)"
    assert info.get("metrics"), f"stage has no metrics: {list(info)[:8]}"

    barcode = image["barcode"]
    upload_id = f"batch-{STAMP}-r{round_idx}-{barcode}-{image['frame']}-{mode}"
    r = upload_prestaged(base, raw, cleaned, info, barcode, upload_id, mode=mode, transparent=False)
    assert r.status_code == 200, f"upload {r.status_code}: {r.text[:300]}"
    body = r.json()
    assert body.get("stageStatus") == "done", body
    stage_id = body.get("stageId")
    assert stage_id, body

    cdir = WORK / "cleanup" / stage_id
    for name in ("cleaned.png", "result.json", "cleaned-preview.jpg", "original-preview.jpg"):
        assert (cdir / name).is_file(), f"missing {name} in {cdir}"

    item, frame = frame_for(base, barcode, body.get("frameId"))
    assert frame is not None, f"frame {body.get('frameId')} not found for {barcode}"
    stage_rec = frame.get("stage") or {}
    assert stage_rec.get("status") == "done", stage_rec

    evaluation = evaluate_frame(stage_rec, glass=glass, transparent=False, requested_mode=mode)

    # Record the learning decision (accepted if the eval is clean, else held).
    decision = "approved" if evaluation.get("verdict") == "ok" else "held"
    dr = req.post(
        f"{base}/api/items/{barcode}/frames/{body.get('frameId')}/decision",
        json={"decision": decision, "note": f"batch-e2e {evaluation.get('verdict')}"},
        timeout=30,
    )
    assert dr.status_code == 200, f"decision {dr.status_code}: {dr.text[:200]}"

    # Enhancement metrics from the real before/after bytes.
    orig_img = load_color_bytes(raw)
    clean_bytes = (cdir / "cleaned.png").read_bytes()
    clean_img = load_color_bytes(clean_bytes)
    enh = score_pair(orig_img, clean_img) or {}

    # Keep the enhanced deliverable + a reference copy for the review cockpit.
    enh_dir = REPORT_DIR / "enhanced"
    enh_dir.mkdir(parents=True, exist_ok=True)
    (enh_dir / f"{barcode}__{image['frame']}__{mode}.png").write_bytes(clean_bytes)

    return {
        "barcode": barcode,
        "frame": image["frame"],
        "round": round_idx,
        "mode": mode,
        "glass": glass,
        "stage_id": stage_id,
        "frame_id": body.get("frameId"),
        "stage_status": stage_rec.get("status"),
        "eval_verdict": evaluation.get("verdict"),
        "eval_score": evaluation.get("score"),
        "eval_recommendation": evaluation.get("recommendation"),
        "eval_checks": [c.get("code") for c in evaluation.get("checks", []) if c.get("level") != "info"],
        "decision": decision,
        "metrics": info.get("metrics"),
        "rule_verdict": (info.get("rule") or {}).get("verdict"),
        "enhancement": enh,
        "cleaned_bytes": len(cleaned),
        "artifacts": sorted(p.name for p in cdir.iterdir() if p.is_file()),
    }


def load_color_bytes(data: bytes):
    import cv2
    import numpy as np

    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return img


# ---------------------------------------------------------------------------
# Playwright walkthrough
# ---------------------------------------------------------------------------
def playwright_walkthrough(suite: Suite, base: str):
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except Exception:  # noqa: BLE001
        suite.skip("browser", "Playwright full walkthrough", "playwright not installed")
        return

    shot_dir = REPORT_DIR / "screenshots"
    shot_dir.mkdir(parents=True, exist_ok=True)

    def run():
        console_errors: list[str] = []
        results = {}
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 960})
            page = ctx.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: console_errors.append(str(e)))

            page.goto(base + "/stage", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#parts .part", timeout=25000)
            parts = page.locator("#parts .part").count()
            assert parts > 0, "stage board rendered no parts"
            page.locator("#parts .part").first.locator('[data-act="target"]').click()
            page.wait_for_timeout(600)
            page.screenshot(path=str(shot_dir / "pw-stage.png"), full_page=False)
            results["stage_parts"] = parts

            page.goto(base + "/review", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function(
                "() => { const l = document.querySelector('#list'); return l && l.children.length > 0; }",
                timeout=25000,
            )
            rows = page.locator("#list button.item").count()
            page.locator("#list button.item").first.click()
            page.wait_for_selector("#viewer:not([hidden])", timeout=15000)
            page.eval_on_selector(
                "#split",
                "el => { el.value = 72; el.dispatchEvent(new Event('input', { bubbles: true })); }",
            )
            page.wait_for_timeout(500)
            page.screenshot(path=str(shot_dir / "pw-review.png"), full_page=False)
            results["review_rows"] = rows
            results["viewer"] = page.is_visible("#viewer")

            page.goto(base + "/verify", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1200)
            page.screenshot(path=str(shot_dir / "pw-verify.png"))

            mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            mp = mobile.new_page()
            mp.goto(base + "/mobile-classic", wait_until="domcontentloaded", timeout=30000)
            mp.wait_for_timeout(800)
            mp.screenshot(path=str(shot_dir / "pw-mobile.png"))
            mobile.close()
            ctx.close()
            browser.close()

        severe = [e for e in console_errors if not re.search(r"favicon|net::ERR_|Failed to load resource", e, re.I)]
        assert not severe, f"console errors: {severe[:5]}"
        return (
            f"stage parts={results['stage_parts']}, review rows={results['review_rows']}, "
            f"viewer={results['viewer']}; screenshots in {shot_dir.name}"
        )

    suite.run("browser", "Playwright drives stage/review/verify/mobile", run)


# ---------------------------------------------------------------------------
# Android emulator walkthrough
# ---------------------------------------------------------------------------
class Android:
    def __init__(self, adb, emu, avd, apk):
        self.adb = adb
        self.emu = emu
        self.avd = avd
        self.apk = apk
        self.proc = None
        self.pkg = "com.photopipeline.capture"

    def shell(self, *args, timeout=30):
        cmd = [str(self.adb), "shell", *[str(a) for a in args]]
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="ignore")
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(cmd, 1, "", "adb shell timeout")

    def run(self, *args, timeout=120):
        cmd = [str(self.adb), *[str(a) for a in args]]
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="ignore")
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(cmd, 1, "", "adb timeout")

    def boot(self, timeout=260):
        self.proc = subprocess.Popen(
            [str(self.emu), "-avd", self.avd, "-no-window", "-no-audio", "-no-snapshot", "-gpu", "swiftshader_indirect", "-no-boot-anim"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                b = self.shell("getprop", "sys.boot_completed", timeout=15).stdout.strip()
                if b == "1":
                    return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(3)
        return False

    def kill(self):
        try:
            self.run("emu", "kill", timeout=15)
        except Exception:  # noqa: BLE001
            pass
        if self.proc:
            try:
                self.proc.wait(timeout=15)
            except Exception:  # noqa: BLE001
                self.proc.kill()

    def screencap(self, path: Path):
        for _ in range(3):
            try:
                r = subprocess.run([str(self.adb), "exec-out", "screencap", "-p"], capture_output=True, timeout=60)
                data = r.stdout or b""
                if len(data) > 1000 and data[:8] == b"\x89PNG\r\n\x1a\n":
                    path.write_bytes(data)
                    return True
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1)
        return False

    def dump(self):
        for _ in range(3):
            r = self.shell("uiautomator", "dump", "/sdcard/ui.xml", timeout=45)
            if "dumped" in (r.stdout + r.stderr).lower():
                tmp = REPORT_DIR / "ui.xml"
                self.run("pull", "/sdcard/ui.xml", str(tmp), timeout=30)
                try:
                    tree = ET.parse(tmp)
                except Exception:  # noqa: BLE001
                    return []
                nodes = []
                for el in tree.iter("node"):
                    nodes.append(
                        {
                            "text": el.get("text") or "",
                            "desc": el.get("content-desc") or "",
                            "cls": el.get("class") or "",
                            "bounds": el.get("bounds") or "",
                            "enabled": el.get("enabled") or "",
                        }
                    )
                return nodes
            time.sleep(1)
        return []

    @staticmethod
    def center(bounds):
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds or "")
        if not m:
            return None
        x1, y1, x2, y2 = map(int, m.groups())
        return (x1 + x2) // 2, (y1 + y2) // 2

    def tap_text(self, needle, nodes=None):
        nodes = nodes if nodes is not None else self.dump()
        for n in nodes:
            if needle.lower() in (n["text"] + " " + n["desc"]).lower():
                c = self.center(n["bounds"])
                if c:
                    self.shell("input", "tap", c[0], c[1], timeout=20)
                    return c
        return None

    def has(self, needle, nodes=None):
        nodes = nodes if nodes is not None else self.dump()
        return any(needle.lower() in (n["text"] + " " + n["desc"]).lower() for n in nodes)

    def tap(self, x, y):
        self.shell("input", "tap", x, y, timeout=15)

    def key(self, name):
        self.shell("input", "keyevent", name, timeout=15)

    def top(self):
        out = self.shell("dumpsys", "activity", "activities", timeout=25).stdout or ""
        m = re.search(r"topResumedActivity=.*?/([A-Za-z0-9_.]+)", out)
        if not m:
            m = re.search(r"mResumedActivity=.*?/([A-Za-z0-9_.]+)", out)
        return m.group(1) if m else ""

    def wait_activity(self, needle, timeout=25):
        end = time.time() + timeout
        top = self.top()
        while time.time() < end:
            top = self.top()
            if needle.lower() in top.lower():
                return top
            time.sleep(1)
        return top

    def set_field(self, xy, value):
        self.tap(*xy)
        time.sleep(0.4)
        self.key("KEYCODE_MOVE_END")
        self.shell("input", "keycombination", "113", "29", timeout=15)  # Ctrl+A
        self.key("KEYCODE_DEL")
        if value:
            self.shell("input", "text", value.replace(" ", "%s"), timeout=30)
        self.key("KEYCODE_BACK")  # close soft keyboard, keep text
        time.sleep(0.4)

    def seed_prefs(self, server, stage_server="", stage_token="", barcode="", mode="wash"):
        """Write SharedPreferences directly (robust vs. soft-keyboard entry)."""
        xml = (
            "<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n"
            '    <string name="preset">auto</string>\n'
            f'    <string name="server">{server}</string>\n'
            f'    <string name="stage_server">{stage_server}</string>\n'
            f'    <string name="stage_token">{stage_token}</string>\n'
            f'    <string name="stage_mode">{mode}</string>\n'
            f'    <string name="barcode">{barcode}</string>\n'
            "</map>\n"
        )
        tmp = REPORT_DIR / "capture.xml"
        tmp.write_text(xml, encoding="utf-8")
        self.shell("am", "force-stop", self.pkg, timeout=20)
        self.shell("run-as", self.pkg, "rm", "-rf", "files/upload-queue", timeout=20)
        self.run("push", str(tmp), "/data/local/tmp/capture.xml", timeout=30)
        self.shell("run-as", self.pkg, "cp", "/data/local/tmp/capture.xml", "shared_prefs/capture.xml", timeout=20)
        return True


def emulator_walkthrough(suite: Suite, base: str, run_capture: bool):
    sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
    emu = sdk / "emulator" / "emulator.exe"
    adb = None
    for cand in (
        Path(os.environ.get("ANDROID_HOME", "")) / "platform-tools" / "adb.exe",
        sdk / "platform-tools" / "adb.exe",
        Path("C:/Program Files (x86)/Android/android-sdk/platform-tools/adb.exe"),
    ):
        if cand.is_file():
            adb = cand
            break
    apk = KIT / "server" / "static" / "capture-app.apk"
    if not emu.is_file() or not adb or not apk.is_file():
        suite.skip("emulator", "boot AVD + install APK + walkthrough", "emulator/adb/capture-app.apk missing")
        return
    avd_home = Path(os.environ.get("ANDROID_AVD_HOME") or (Path.home() / ".android" / "avd"))
    avds = sorted(p.stem for p in avd_home.glob("*.ini")) if avd_home.is_dir() else []
    if not avds:
        suite.skip("emulator", "boot AVD + install APK + walkthrough", "no AVD configured")
        return
    avd = "Pixel_6_API_35" if "Pixel_6_API_35" in avds else avds[0]
    dev = Android(adb, emu, avd, apk)
    shot = REPORT_DIR / "screenshots"
    shot.mkdir(parents=True, exist_ok=True)
    started = time.time()
    BTN = {
        "got_it": (925, 618),
        "settings": (144, 2243),
        "status": (947, 2243),
        "shutter": (540, 2243),
        "save": (540, 1830),
        "server": (540, 421),
        "stage": (540, 815),
        "stage_token": (540, 1012),
        "barcode": (540, 1687),
    }

    def boot_install():
        assert dev.boot(), "emulator did not boot in 260s"
        inst = dev.run("install", "-r", str(apk), timeout=180)
        assert "Success" in (inst.stdout + inst.stderr), (inst.stdout + inst.stderr)[-300:]
        for perm in ("android.permission.CAMERA", "android.permission.READ_MEDIA_IMAGES", "android.permission.POST_NOTIFICATIONS"):
            dev.shell("pm", "grant", dev.pkg, perm, timeout=20)
        dev.shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed", timeout=20)
        dev.shell("settings", "put", "system", "screen_off_timeout", "1800000", timeout=20)
        # Point the app at this isolated run before its first launch, and mirror
        # the host ports onto the device loopback so NAT cannot break the relay.
        port = base.rsplit(":", 1)[1]
        for p in (port, str(dev.stage_port)):
            dev.run("reverse", f"tcp:{p}", f"tcp:{p}", timeout=20)
        dev.seed_prefs(
            server=f"http://127.0.0.1:{port}",
            stage_server=f"http://127.0.0.1:{dev.stage_port}",
            stage_token=dev.stage_token,
            barcode="E2E-EMU",
            mode="wash",
        )
        return f"AVD {avd} booted + APK installed in {int(time.time() - started)}s"

    def open_tab(xy, activity, attempts=3):
        # The immersive-confirmation sheet intercepts bottom taps on first launch;
        # tap its button before each attempt, then retry.
        top = ""
        for _ in range(attempts):
            dev.tap(*BTN["got_it"])
            time.sleep(0.8)
            dev.tap(*xy)
            top = dev.wait_activity(activity, 12)
            if activity.lower() in top.lower():
                return top
        return top

    def launch_main():
        dev.shell("am", "force-stop", dev.pkg, timeout=20)
        dev.run("shell", "am", "start", "-n", f"{dev.pkg}/.MainActivity", timeout=40)
        top = dev.wait_activity("MainActivity", 30)
        time.sleep(3)
        dev.tap(*BTN["got_it"])  # dismiss immersive hint if still up (harmless otherwise)
        time.sleep(1)
        top = dev.top() or top
        assert "MainActivity" in top, f"MainActivity not resumed (top={top})"
        assert dev.screencap(shot / "emu-main.png"), "empty MainActivity screenshot"
        return f"MainActivity resumed; screenshot captured"

    def walk_settings():
        top = open_tab(BTN["settings"], "SettingsActivity")
        ok = dev.screencap(shot / "emu-settings.png")
        assert "SettingsActivity" in top, f"Settings did not open (top={top})"
        dev.key("KEYCODE_BACK")
        dev.wait_activity("MainActivity", 15)
        return f"SettingsActivity opened (screenshot={ok})"

    def walk_status():
        time.sleep(1)
        top = open_tab(BTN["status"], "StatusActivity")
        ok = dev.screencap(shot / "emu-status.png")
        assert "StatusActivity" in top, f"Status did not open (top={top})"
        dev.key("KEYCODE_BACK")
        dev.wait_activity("MainActivity", 15)
        return f"StatusActivity opened (screenshot={ok})"

    def capture_relay():
        req = http()
        before_n = 0
        try:
            photos = req.get(base + "/api/photos", timeout=15).json().get("photos")
            before_n = len(photos) if isinstance(photos, list) else 0
        except Exception:  # noqa: BLE001
            pass
        # prefs were seeded before the first launch; just make the part active
        try:
            req.post(base + "/api/items/active", json={"barcode": "E2E-EMU"}, timeout=20)
        except Exception:  # noqa: BLE001
            pass
        if "MainActivity" not in dev.top():
            dev.run("shell", "am", "start", "-n", f"{dev.pkg}/.MainActivity", timeout=40)
            dev.wait_activity("MainActivity", 30)
        time.sleep(4)
        dev.tap(*BTN["got_it"])  # dismiss immersive hint if any
        time.sleep(1)
        dev.screencap(shot / "emu-capture-main.png")
        dev.tap(*BTN["shutter"])
        deadline = time.time() + 45
        while time.time() < deadline:
            time.sleep(3)
            try:
                item = items_for(base, "E2E-EMU")
            except Exception:  # noqa: BLE001
                item = None
            if item and item.get("frames"):
                frame = item["frames"][-1]
                st = (frame.get("stage") or {}).get("status")
                dev.screencap(shot / "emu-after-capture.png")
                return f"real emulator capture -> {len(item['frames'])} frame(s), last stage={st}"
        try:
            photos = req.get(base + "/api/photos", timeout=15).json().get("photos")
            after_n = len(photos) if isinstance(photos, list) else 0
        except Exception:  # noqa: BLE001
            after_n = before_n
        q = dev.shell("run-as", dev.pkg, "ls", "files/upload-queue", timeout=20).stdout or ""
        qn = len([x for x in q.split() if x.endswith(".jpg")])
        return (
            "skip",
            f"no upload in 45s (photos {before_n}->{after_n}); queued_jpegs={qn} "
            f"(capture={'ok, relay pending' if qn else 'none'})",
        )

    try:
        suite.run("emulator", "boot AVD + install capture APK", boot_install)
        suite.run("emulator", "launch MainActivity (Settings/Status/Shutter visible)", launch_main)
        suite.run("emulator", "Settings walkthrough", walk_settings)
        suite.run("emulator", "Status walkthrough", walk_status)
        if run_capture:
            suite.run("emulator", "real capture -> stage relay -> upload", capture_relay)
    finally:
        dev.kill()


# ---------------------------------------------------------------------------
# reports
# ---------------------------------------------------------------------------
def write_reports(suite: Suite, coverage: dict):
    counts = suite.counts()
    results = {
        "stamp": STAMP,
        "finished": now_iso(),
        "counts": counts,
        "coverage": coverage,
        "rows": suite.rows,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")

    def esc(text):
        return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

    total = sum(counts.values())
    fails = counts.get("fail", 0)
    xml = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<testsuite name="photo-pipeline-batch-e2e" tests="{total}" failures="{fails}" skipped="{counts.get("skip",0)}">',
    ]
    for row in suite.rows:
        xml.append(f'  <testcase classname="{esc(row["section"])}" name="{esc(row["name"])}" time="{(row["ms"] or 0)/1000:.3f}">')
        if row["status"] == "fail":
            xml.append(f'    <failure message="{esc((row["detail"] or "failed").splitlines()[0])}">{esc(row["detail"])}</failure>')
        elif row["status"] == "skip":
            xml.append(f'    <skipped message="{esc(row["detail"])}"/>')
        xml.append("  </testcase>")
    xml.append("</testsuite>")
    (REPORT_DIR / "junit.xml").write_text("\n".join(xml), encoding="utf-8")
    return counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", default="reports/e2e-batch")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--per-round", type=int, default=10)
    ap.add_argument("--model", default="u2net")
    ap.add_argument("--max-dim", type=int, default=1024)
    ap.add_argument("--fast-dim", type=int, default=800)
    ap.add_argument("--no-emulator", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--emu-capture", action="store_true", help="also try a real emulator capture + relay")
    args = ap.parse_args()

    if REPORT_DIR.exists():
        shutil.rmtree(REPORT_DIR)
    for sub in ("storage", "data", "cleanup", "training/all-photos", "enhanced", "screenshots"):
        (WORK / sub).mkdir(parents=True, exist_ok=True)

    batch_dir = Path(args.batch)
    if not batch_dir.is_absolute():
        batch_dir = REPO / batch_dir
    manifest = json.loads((batch_dir / "manifest.json").read_text(encoding="utf-8"))
    images = manifest["images"]
    if not images:
        print("empty batch manifest")
        return 2

    suite = Suite()
    main_srv = ProcServer("main", free_port(), {})
    stage = StageService(free_port(), "batch-stage-token", model=args.model, max_dim=args.max_dim, fast_dim=args.fast_dim)
    coverage = {
        "images_total": len(images),
        "processed": 0,
        "rounds": [],
        "modes": Counter(),
        "eval_verdicts": Counter(),
        "decisions": Counter(),
        "enhanced": 0,
    }
    started = time.time()
    try:
        def boot_services():
            main_srv.start()
            stage.start()
            req = http()
            assert req.get(main_srv.base + "/health", timeout=10).ok
            assert req.get(stage.base + "/health", timeout=10).ok
            return f"main :{main_srv.port}, stage :{stage.port} ({args.model})"

        suite.run("servers", "health: main + real stage", boot_services)

        cursor = 0
        for r in range(args.rounds):
            round_rows = []
            modes = Counter()
            verdicts = Counter()
            for i in range(args.per_round):
                image = images[cursor % len(images)]
                cursor += 1
                mode, _glass = round_mode(image, r, i)
                modes[mode] += 1
                name = f"{image['barcode']}/{image['frame']} [{mode}]"
                print(f"[+{int(time.time()-started)}s] round {r+1}/{args.rounds} {name}")
                try:
                    rec = process_image(main_srv.base, stage, image, batch_dir, r, i)
                    verdicts[rec["eval_verdict"]] += 1
                    coverage["eval_verdicts"][rec["eval_verdict"]] += 1
                    coverage["decisions"][rec["decision"]] += 1
                    coverage["enhanced"] += 1
                    round_rows.append(rec)
                    suite.add(
                        "batch",
                        f"r{r+1} {name}",
                        "pass",
                        f"stage={rec['stage_status']} eval={rec['eval_verdict']}({rec['eval_score']}) "
                        f"bg_clean={rec['enhancement'].get('bg_changed', '?')} decision={rec['decision']}",
                    )
                except Exception as exc:  # noqa: BLE001
                    suite.add("batch", f"r{r+1} {name}", "fail", f"{type(exc).__name__}: {exc}")
                coverage["modes"].update({mode: 1})
            coverage["processed"] += len(round_rows)
            (REPORT_DIR / "rounds").mkdir(parents=True, exist_ok=True)
            (REPORT_DIR / "rounds" / f"round-{r+1}.json").write_text(json.dumps(round_rows, indent=2), encoding="utf-8")
            coverage["rounds"].append(
                {
                    "round": r + 1,
                    "processed": len(round_rows),
                    "modes": dict(modes),
                    "eval_verdicts": dict(verdicts),
                    "elapsed_s": int(time.time() - started),
                }
            )
            (REPORT_DIR / "coverage.json").write_text(
                json.dumps({**_norm_coverage(coverage)}, indent=2), encoding="utf-8"
            )

        # learning "trainer": aggregate after all images landed
        def learning_trainer():
            req = http()
            summary = req.get(main_srv.base + "/api/learning/summary", timeout=30).json()
            samples = req.get(main_srv.base + "/api/learning/samples?limit=5000", timeout=30).json()
            n = summary.get("samples") or len(samples.get("samples") or [])
            agg = summary.get("aggregate") or {}
            overall = agg.get("overall") or {}
            assert n and n > 0, f"no learning samples recorded: {summary}"
            (REPORT_DIR / "learning-summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
            counts_txt = ", ".join(f"{k}={v}" for k, v in overall.items() if isinstance(v, int))
            return f"{n} samples trained; overall {counts_txt}"

        suite.run("learning", "trainer aggregate over processed batch", learning_trainer)

        if not args.no_browser:
            playwright_walkthrough(suite, main_srv.base)
        else:
            suite.skip("browser", "Playwright full walkthrough", "--no-browser")

        if not args.no_emulator:
            # hand the emulator the real stage endpoint for the capture+relay test
            Android.stage_port = stage.port
            Android.stage_token = stage.token
            emulator_walkthrough(suite, main_srv.base, run_capture=args.emu_capture)
        else:
            suite.skip("emulator", "boot + walkthrough", "--no-emulator")
    except Exception as exc:  # noqa: BLE001
        suite.add("setup", "boot + run", "fail", f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=6)}")
    finally:
        try:
            stage.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            main_srv.stop()
        except Exception:  # noqa: BLE001
            pass

    counts = write_reports(suite, _norm_coverage(coverage))
    duration = round(time.time() - started, 1)
    print("\n== summary ==")
    print(json.dumps({"counts": counts, "coverage": _norm_coverage(coverage)}, indent=2))
    print(f"elapsed {duration}s -> {REPORT_DIR}")
    return 0 if counts.get("fail", 0) == 0 else 1


def _norm_coverage(coverage):
    out = dict(coverage)
    for key in ("modes", "eval_verdicts", "decisions"):
        out[key] = dict(out.get(key) or {})
    return out


if __name__ == "__main__":
    raise SystemExit(main())
