#!/usr/bin/env python3
"""HTTP background-removal (stage) service.

Runs the CPU-heavy rembg wash on a fast machine and hands the cleaned image back
over HTTP, so the phone (or another PC) can offload staging.

Run on the fast/home PC:

    venv\\Scripts\\python kit\\tools\\stage_service.py --host 0.0.0.0 --port 8789 --token SECRET

Expose it to the devices that need it, e.g. over Tailscale Funnel:

    tailscale funnel 8789

Then the phone's capture app is pointed at the funnel URL as its "stage server"
with the same token, and this PC can use PIPELINE_STAGE_URL the same way.

API
---
GET  /health                      -> {"ok": true, "version": ...}
POST /stage  (multipart:          -> {"mode", "mask_source", "metrics", "rule",
       file=<image>,                 "image": "<base64 png>"}
       form mode=wash|heal|light|glass|clean, glass=0|1, fast=0|1,
            transparent=0|1, message=<operator note>, hints=<json>)
     header X-Stage-Token: <token> (required when --token is set)
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

HERE = Path(__file__).resolve()
KIT = HERE.parents[1]
REPO = KIT.parent
INCOMING_DIR = Path(
    os.environ.get("PIPELINE_DAILY_INCOMING", str(REPO / "daily-incoming"))
).resolve()
SERVER = KIT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import pipelog  # noqa: E402
from fastapi import BackgroundTasks, FastAPI, File, Form, Header, Request, Response, UploadFile  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402

VERSION = "0.2.3"
TOKEN = ""
MODES = ("wash_heal", "wash", "heal", "light", "glass", "clean", "closeup_guard")
# Vision check: decide whether the background should be replaced at all, and
# which regions are product that must be kept. Runs on this (home) PC where the
# OpenRouter/Gemini (or other vision) key lives. Best-effort: if the model isn't
# reachable the deterministic paper gate in stage.py still protects product.
AI_ENABLED = os.environ.get("PIPELINE_STAGE_AI", "1") != "0"
AI_PROFILE = os.environ.get("PIPELINE_STAGE_AI_PROFILE", "openrouter")
# The vision model may VETO the wash (remove_background=false) only when this is
# on. Off by default: Gemini-Lite is too eager to say "no removal needed" on
# legitimate paper shots, which leaves blemishes. The deterministic paper gate
# in stage.py already refuses to rebuild non-paper backdrops, so the AI's safe
# default use is adding keep_regions, not cancelling the clean.
AI_VETO = os.environ.get("PIPELINE_STAGE_AI_VETO", "0") != "0"
TRACE_PATH = Path(
    os.environ.get("PIPELINE_STAGE_TRACE", str(KIT / "tools" / "stage_service.trace.jsonl"))
)
LOG_PATH = Path(
    os.environ.get("PIPELINE_STAGE_LOG", str(TRACE_PATH.parent / "stage_service.log"))
)
LOG = pipelog.PipelineLog(LOG_PATH)

# Batch zip staging: a zip sent to /daily-batch (or /daily-batch/raw) is saved
# in daily-incoming and, when PIPELINE_BATCH_AUTO is on, staged in the
# background with the item metadata carried by the batch manifest / item_meta.
BATCH_OUT_DIR = Path(
    os.environ.get("PIPELINE_BATCH_OUT", str(REPO / "batch-results"))
).resolve()
BATCH_AUTO = os.environ.get("PIPELINE_BATCH_AUTO", "1") != "0"
BATCH_MAX_DIM = int(
    os.environ.get("PIPELINE_BATCH_MAX_DIM", os.environ.get("PIPELINE_FAST_STAGE_DIM", "1600"))
)
BATCH_MODE = os.environ.get("PIPELINE_BATCH_MODE", "wash_heal")
BATCH_METRIC_KEYS = (
    "changed_fraction",
    "object_mask_coverage",
    "wash_prop_pixels",
    "wash_prop_fraction",
    "wash_guard_rescued_pixels",
    "wash_guard_rescued_fraction",
    "wash_guard_components",
    "hanger_protected_pixels",
    "product_restored_pixels",
    "product_restored_fraction",
    "wash_mask_extend_pixels",
    "wash_mask_extend_fraction",
    "wash_shadow_kept_pixels",
    "wash_shadow_max_drop",
    "wash_rim_smooth_passes",
    "lightness_before_mean",
    "lightness_after_mean",
)
# Batch backend: "local" stages on this PC; "gcp" starts the L4 VM on demand
# when a batch arrives, uploads/stages there, pulls results back here, and
# stops the VM again (the VM is never left running idle).
BATCH_BACKEND = os.environ.get("PIPELINE_BATCH_BACKEND", "local").strip().lower()
GCP_PROJECT = os.environ.get("PIPELINE_GCP_PROJECT", "swedemom")
GCP_ZONE = os.environ.get("PIPELINE_GCP_ZONE", "asia-east1-b")
GCP_VM = os.environ.get("PIPELINE_GCP_VM", "photo-pipeline-l4")
GCP_SNAPSHOT = os.environ.get("PIPELINE_GCP_SNAPSHOT", "photo-pipeline-l4-lean")
GCP_MACHINE_TYPE = os.environ.get("PIPELINE_GCP_MACHINE_TYPE", "g2-standard-4")
GCP_ACCELERATOR = os.environ.get("PIPELINE_GCP_ACCELERATOR", "type=nvidia-l4,count=1")
GCP_REPO_URL = os.environ.get("PIPELINE_GCP_REPO_URL", "https://github.com/quirps/Photo-Pipeline.git")
GCP_STARTUP_SCRIPT = Path(
    os.environ.get("PIPELINE_GCP_STARTUP_SCRIPT", str(KIT / "deploy" / "gcp" / "startup.sh"))
)
GCP_GCLOUD = os.environ.get(
    "PIPELINE_GCLOUD", r"C:\Users\Joe\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"
)
GCP_SSH_BIN = os.environ.get("PIPELINE_SSH_BIN", r"C:\Windows\System32\OpenSSH\ssh.exe")
GCP_SSH_KEY = os.environ.get("PIPELINE_GCP_SSH_KEY", r"C:\Users\Joe\.ssh\google_compute_engine")
GCP_SSH_USER = os.environ.get("PIPELINE_GCP_SSH_USER", "joe")
GCP_BOOT_TIMEOUT = int(os.environ.get("PIPELINE_GCP_BOOT_TIMEOUT", "600"))
GCP_STAGE_TIMEOUT = int(os.environ.get("PIPELINE_GCP_STAGE_TIMEOUT", "1200"))
GCP_LOCK = threading.Lock()
BATCH_STATE: dict[str, dict[str, Any]] = {}
BATCH_LOCK = threading.Lock()

app = FastAPI(title="Photo Pipeline Stage Service", version=VERSION)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    for attempt in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            # Windows: a reader (status polling) can briefly hold the target.
            if attempt == 39:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            time.sleep(0.025)


def _batch_result_dir(zip_path: Path) -> Path:
    return BATCH_OUT_DIR / zip_path.stem


def _read_batch_status(stem: str) -> dict[str, Any] | None:
    with BATCH_LOCK:
        state = BATCH_STATE.get(stem)
    if isinstance(state, dict):
        return dict(state)
    path = BATCH_OUT_DIR / stem / "status.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _batch_manifest(zf: zipfile.ZipFile) -> dict[str, Any]:
    names = [
        n for n in zf.namelist()
        if n.lower().endswith("manifest.json") and "__MACOSX" not in n
    ]
    fallback: dict[str, Any] = {}
    for name in sorted(names, key=lambda n: (n.count("/"), len(n))):
        try:
            data = json.loads(zf.read(name).decode("utf-8"))
        except Exception:  # noqa: BLE001 - try the next manifest candidate
            continue
        if isinstance(data, dict) and isinstance(data.get("images"), list):
            return data
        if isinstance(data, dict) and not fallback:
            fallback = data
    return fallback


def _stage_batch_image(image: np.ndarray, item_meta: dict[str, Any] | None) -> dict[str, Any]:
    from stage import classify_closeup, closeup_guard_stage, wash_heal_stage

    closeup = classify_closeup(image)
    closeup_flag = bool(closeup.get("closeup"))
    if closeup_flag:
        result = closeup_guard_stage(
            image,
            reason=str(closeup.get("reason") or "close-up; kept the real background"),
        )
    else:
        result = wash_heal_stage(image, glass=False, item_meta=item_meta)
    return {
        "result": result,
        "closeup": closeup_flag,
        "closeup_reason": str(closeup.get("reason") or ""),
    }


def _process_batch_zip(zip_path: Path) -> dict[str, Any]:
    """Stage every image in an uploaded batch zip, honoring item metadata."""
    stem = zip_path.stem
    out_dir = BATCH_OUT_DIR / stem
    staged_dir = out_dir / "staged"
    status_path = out_dir / "status.json"
    results_path = out_dir / "results.jsonl"
    created = _now_iso()
    status: dict[str, Any] = {
        "name": zip_path.name,
        "state": "running",
        "createdAt": created,
        "updatedAt": created,
        "total": 0,
        "done": 0,
        "ok": 0,
        "errors": 0,
        "withMeta": 0,
        "maxDim": BATCH_MAX_DIM,
        "incoming": str(zip_path),
        "outDir": str(out_dir),
    }

    def save_status(**updates: Any) -> None:
        status.update(updates)
        status["updatedAt"] = _now_iso()
        _atomic_json(status_path, status)
        with BATCH_LOCK:
            BATCH_STATE[stem] = dict(status)

    try:
        zf = zipfile.ZipFile(zip_path)
    except Exception as exc:  # noqa: BLE001 - not a zip / bad upload
        save_status(state="skipped", error=f"not a zip: {exc}")
        return status

    with zf:
        manifest = _batch_manifest(zf)
        items_by_part: dict[str, dict[str, Any]] = {}
        for entry in manifest.get("items") or []:
            if isinstance(entry, dict) and entry.get("partNumber"):
                item = entry.get("item")
                if isinstance(item, dict) and item:
                    items_by_part[str(entry["partNumber"]).upper()] = item
        meta_by_part: dict[str, dict[str, Any]] = {}
        for name in zf.namelist():
            low = name.lower()
            if "/item_meta/" in low and low.endswith(".json"):
                part = Path(name).stem.upper()
                try:
                    record = json.loads(zf.read(name).decode("utf-8"))
                except Exception:  # noqa: BLE001 - ignore malformed meta
                    continue
                if isinstance(record, dict):
                    item = record.get("item")
                    meta_by_part[part] = item if isinstance(item, dict) and item else record
        entries: list[dict[str, Any]] = []
        for image_row in manifest.get("images") or []:
            if not isinstance(image_row, dict):
                continue
            entry = str(image_row.get("zipEntry") or image_row.get("name") or "")
            if not entry:
                continue
            entries.append({
                "name": str(image_row.get("name") or os.path.basename(entry)),
                "entry": entry,
                "part": str(image_row.get("partNumber") or ""),
                "item": image_row.get("item") if isinstance(image_row.get("item"), dict) else None,
            })
        if not entries:
            for name in zf.namelist():
                if name.endswith("/") or "__MACOSX" in name:
                    continue
                if Path(name).suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"):
                    entries.append({"name": os.path.basename(name), "entry": name, "part": "", "item": None})
        if not entries:
            save_status(state="skipped", reason="no manifest images or image files in zip")
            return status
        staged_dir.mkdir(parents=True, exist_ok=True)
        status["total"] = len(entries)
        save_status()
        try:
            results_path.unlink(missing_ok=True)
        except OSError:
            pass
        from stage import _meta_has_hanger, _meta_is_text_product

        with results_path.open("a", encoding="utf-8") as handle:
            for index, entry in enumerate(entries, 1):
                started = time.perf_counter()
                part = entry["part"]
                item_meta = (
                    entry["item"]
                    or (meta_by_part.get(part.upper()) if part else None)
                    or (items_by_part.get(part.upper()) if part else None)
                )
                if not item_meta and not part:
                    bits = Path(entry["name"]).stem.split("_")
                    if len(bits) >= 3:
                        part = bits[-1]
                        item_meta = meta_by_part.get(part.upper()) or items_by_part.get(part.upper())
                record: dict[str, Any] = {"name": entry["name"], "part": part, "ok": False}
                try:
                    raw = zf.read(entry["entry"])
                    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
                    if image is None:
                        raise ValueError("cannot decode source image")
                    longest = max(image.shape[:2])
                    if BATCH_MAX_DIM > 0 and longest > BATCH_MAX_DIM:
                        scale = BATCH_MAX_DIM / float(longest)
                        image = cv2.resize(
                            image,
                            (max(1, int(round(image.shape[1] * scale))), max(1, int(round(image.shape[0] * scale)))),
                            interpolation=cv2.INTER_AREA,
                        )
                    try:
                        import cleanup as _cleanup

                        _cleanup.SOFT_ALPHA = None
                    except Exception:  # noqa: BLE001 - optional diagnostics state
                        pass
                    meta_arg = item_meta if isinstance(item_meta, dict) and item_meta else None
                    out = _stage_batch_image(image, meta_arg)
                    result = out["result"]
                    cleaned = result["cleaned"]
                    ok_enc, encoded = cv2.imencode(".png", cleaned)
                    if not ok_enc:
                        raise ValueError("could not encode result")
                    out_name = Path(entry["name"]).stem + ".png"
                    out_path = staged_dir / out_name
                    out_path.write_bytes(encoded.tobytes())
                    metrics = result.get("metrics") or {}
                    rule = result.get("rule") or {}
                    hard = result.get("hard_gate") or {}
                    lasso = result.get("lasso_info") or {}
                    params = result.get("params") or {}
                    actual_mode = "closeup_guard" if out.get("closeup") else {
                        "lightness": "light",
                        "wash": "wash",
                        "wash_heal": "wash_heal",
                        "clean": "clean",
                        "heal": "heal",
                        "glass": "glass",
                        "stage": "stage",
                    }.get(str(lasso.get("mode") or params.get("mode") or ""), BATCH_MODE)
                    record.update({
                        "ok": True,
                        "staged": str(out_path.relative_to(out_dir).as_posix()),
                        "sha256": hashlib.sha256(encoded.tobytes()).hexdigest(),
                        "mode": actual_mode,
                        "closeup": bool(out.get("closeup")),
                        "closeup_reason": out.get("closeup_reason") or "",
                        "meta": bool(meta_arg),
                        "meta_flags": {
                            "text_product": bool(_meta_is_text_product(meta_arg)),
                            "hanger_apparel": bool(_meta_has_hanger(meta_arg)),
                        },
                        "rule_verdict": rule.get("verdict", "pass" if rule.get("ok", True) else "fail"),
                        "hard_gate_fail": bool(hard.get("fail")),
                        "ms": round((time.perf_counter() - started) * 1000.0, 1),
                        "metrics": {key: metrics.get(key) for key in BATCH_METRIC_KEYS if key in metrics},
                    })
                    status["ok"] += 1
                    if meta_arg:
                        status["withMeta"] += 1
                except Exception as exc:  # noqa: BLE001 - keep the batch going
                    record["error"] = f"{type(exc).__name__}: {exc}"
                    status["errors"] += 1
                finally:
                    try:
                        import cleanup as _cleanup

                        _cleanup.SOFT_ALPHA = None
                    except Exception:  # noqa: BLE001
                        pass
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()
                status["done"] = index
                save_status()
                LOG.log(
                    "batch",
                    "item",
                    level="error" if not record["ok"] else "info",
                    name=entry["name"],
                    part=part or None,
                    ok=record["ok"],
                    meta=bool(item_meta),
                    ms=record.get("ms"),
                    error=record.get("error"),
                )
        finished = _now_iso()
        summary = {
            "name": zip_path.name,
            "state": "done",
            "total": status["total"],
            "ok": status["ok"],
            "errors": status["errors"],
            "withMeta": status["withMeta"],
            "outDir": str(out_dir),
            "results": str(results_path),
            "finishedAt": finished,
        }
        _atomic_json(out_dir / "summary.json", summary)
        save_status(state="done", finishedAt=finished, summary=str(out_dir / "summary.json"))
        LOG.log("batch", "finished", name=zip_path.name, ok=status["ok"], errors=status["errors"], total=status["total"])
        return status


def _gcp_run(args: list[str], timeout: int = 120) -> tuple[int, str, str]:
    gcloud = GCP_GCLOUD
    if gcloud.lower().endswith((".cmd", ".bat")):
        cmd = [os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"), "/c", gcloud, *args]
    else:
        cmd = [gcloud, *args]
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        return 124, "", f"gcloud timeout after {timeout}s"
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", "replace"),
        proc.stderr.decode("utf-8", "replace"),
    )


def _gcp_ssh(
    ip: str, remote: str, timeout: int = 30, input_bytes: bytes | None = None
) -> tuple[int, bytes, str]:
    cmd = [
        GCP_SSH_BIN,
        "-i",
        GCP_SSH_KEY,
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=NUL",
        "-o",
        "ConnectTimeout=8",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "LogLevel=ERROR",
        f"{GCP_SSH_USER}@{ip}",
        remote,
    ]
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        return 124, b"", f"ssh timeout after {timeout}s"
    return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", "replace")


def _gcp_vm_state() -> tuple[str, str]:
    rc, out, err = _gcp_run(
        [
            "compute",
            "instances",
            "describe",
            GCP_VM,
            "--project",
            GCP_PROJECT,
            "--zone",
            GCP_ZONE,
            "--format=value(status,networkInterfaces[0].accessConfigs[0].natIP)",
        ],
        timeout=60,
    )
    if rc != 0:
        text = (err or out).strip()
        low = text.lower()
        if "not found" in low or "notfound" in low or "http 404" in low or "404" in low:
            return "MISSING", ""
        raise RuntimeError(f"gcloud describe failed: {text[:200]}")
    parts = out.split()
    status = parts[0] if parts else ""
    ip = parts[1] if len(parts) > 1 else ""
    return status, ip


def _gcp_create_from_snapshot() -> None:
    """Ephemeral VM: create from the boot snapshot (no disk kept between batches)."""
    args = [
        "compute",
        "instances",
        "create",
        GCP_VM,
        "--project",
        GCP_PROJECT,
        "--zone",
        GCP_ZONE,
        "--machine-type",
        GCP_MACHINE_TYPE,
        "--accelerator",
        GCP_ACCELERATOR,
        "--maintenance-policy",
        "TERMINATE",
        "--source-snapshot",
        GCP_SNAPSHOT,
        "--boot-disk-type",
        "pd-balanced",
        "--scopes",
        "cloud-platform",
        "--tags",
        "photo-pipeline-l4",
        "--metadata",
        f"repo-url={GCP_REPO_URL}",
        "--metadata-from-file",
        f"startup-script={GCP_STARTUP_SCRIPT}",
        "--restart-on-failure",
        "--quiet",
    ]
    last_err = ""
    for attempt in range(1, 4):
        LOG.log("batch", "gcp-vm-create", name=GCP_VM, zone=GCP_ZONE, snapshot=GCP_SNAPSHOT, attempt=attempt)
        rc, out, err = _gcp_run(args, timeout=480)
        if rc == 0:
            return
        text = f"{out} {err}"
        low = text.lower()
        if "already exists" in low or "alreadyexists" in low or "already_exists" in low:
            LOG.log("batch", "gcp-vm-create-exists", level="warning")
            return
        if rc == 124 or "timeout after" in low:
            # Client timed out; the create operation may still be running.
            try:
                status, _ip = _gcp_vm_state()
            except Exception:  # noqa: BLE001
                status = "MISSING"
            if status != "MISSING":
                LOG.log("batch", "gcp-vm-create-pending", level="warning", status=status)
                return
        last_err = text.strip()[:300]
        LOG.log("batch", "gcp-vm-create-failed", level="warning", attempt=attempt, error=last_err)
        time.sleep(15)
    raise RuntimeError(f"could not create VM: {last_err}")


def _gcp_ensure_running(update: Callable[..., None]) -> str:
    status, ip = _gcp_vm_state()
    if status == "MISSING":
        update(state="starting_vm", detail="creating GCP L4 VM from snapshot")
        _gcp_create_from_snapshot()
        deadline = time.time() + 420
        while time.time() < deadline:
            status, ip = _gcp_vm_state()
            if status == "RUNNING" and ip:
                break
            time.sleep(3)
        else:
            raise RuntimeError("VM did not reach RUNNING with an IP")
    elif status != "RUNNING":
        last_err = ""
        for attempt in range(1, 4):
            update(state="starting_vm", detail=f"starting GCP L4 VM (attempt {attempt})")
            LOG.log("batch", "gcp-vm-start", name=GCP_VM, zone=GCP_ZONE, attempt=attempt)
            rc, out, err = _gcp_run(
                [
                    "compute",
                    "instances",
                    "start",
                    GCP_VM,
                    "--project",
                    GCP_PROJECT,
                    "--zone",
                    GCP_ZONE,
                    "--quiet",
                ],
                timeout=180,
            )
            if rc == 0:
                break
            last_err = (err or out).strip()[:300]
            LOG.log("batch", "gcp-vm-start-failed", level="warning", attempt=attempt, error=last_err)
            time.sleep(15)
        else:
            raise RuntimeError(f"could not start VM: {last_err}")
        deadline = time.time() + 90
        while time.time() < deadline:
            status, ip = _gcp_vm_state()
            if status == "RUNNING" and ip:
                break
            time.sleep(3)
        else:
            raise RuntimeError("VM did not reach RUNNING with an IP")
    return ip


def _gcp_wait_healthy(ip: str, update: Callable[..., None]) -> None:
    deadline = time.time() + GCP_BOOT_TIMEOUT
    last_note = 0.0
    while time.time() < deadline:
        rc, out, _err = _gcp_ssh(
            ip,
            "test $(( $(date +%s) - $(stat -c %Y /opt/pp-ready 2>/dev/null || echo 0) )) -lt 900 "
            "&& curl -fsS --max-time 3 http://127.0.0.1:8789/health >/dev/null && echo ok",
            timeout=15,
        )
        if rc == 0 and b"ok" in out:
            return
        if time.time() - last_note >= 15:
            update(state="starting_vm", detail="waiting for GCP stage service")
            last_note = time.time()
        time.sleep(4)
    raise TimeoutError(f"GCP stage service not healthy within {GCP_BOOT_TIMEOUT}s")


def _gcp_ensure_cuda(ip: str) -> None:
    """Fail fast unless the stage container can actually see the GPU."""

    def visible() -> bool:
        rc, out, _err = _gcp_ssh(
            ip,
            "sudo docker exec photo-pipeline-stage nvidia-smi -L 2>&1 | head -1",
            timeout=20,
        )
        return rc == 0 and b"NVIDIA" in out

    if visible():
        return
    LOG.log("batch", "gcp-cuda-missing", level="warning")
    _gcp_ssh(ip, "sudo docker restart photo-pipeline-stage", timeout=30)
    deadline = time.time() + 60
    while time.time() < deadline:
        rc, out, _err = _gcp_ssh(
            ip, "curl -fsS --max-time 3 http://127.0.0.1:8789/health >/dev/null && echo ok", timeout=15
        )
        if rc == 0 and b"ok" in out:
            break
        time.sleep(2)
    if not visible():
        raise RuntimeError(
            "CUDA not visible in stage container after restart; aborting (GPU is required)"
        )
    LOG.log("batch", "gcp-cuda-ok")


def _run_gcp_batch(
    zip_path: Path, stem: str, state: dict[str, Any], update: Callable[..., None]
) -> None:
    with GCP_LOCK:
        try:
            ip = _gcp_ensure_running(update)
            update(state="starting_vm", detail="waiting for GCP stage service", vmIp=ip)
            _gcp_wait_healthy(ip, update)
            update(state="starting_vm", detail="checking CUDA", vmIp=ip)
            _gcp_ensure_cuda(ip)
            remote_name = zip_path.name
            safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem)
            _gcp_ssh(
                ip,
                f"sudo rm -rf /opt/pp-data/batch-results/{safe_stem} "
                f"/opt/pp-data/daily-incoming/{quote(remote_name, safe='')} 2>/dev/null || true",
                timeout=30,
            )
            update(state="uploading", detail="uploading batch to GCP")
            remote_tmp = f"/tmp/pp-batch-{safe_stem}.zip"
            rc, _out, err = _gcp_ssh(
                ip, f"cat > {remote_tmp}", timeout=180, input_bytes=zip_path.read_bytes()
            )
            if rc != 0:
                raise RuntimeError(f"upload to VM failed: {err[:200]}")
            qname = quote(remote_name, safe="")
            rc, out, err = _gcp_ssh(
                ip,
                f"curl -s --max-time 60 -X POST 'http://127.0.0.1:8789/daily-batch/raw?name={qname}' "
                f"-H 'Content-Type: application/zip' --data-binary @{remote_tmp}; rm -f {remote_tmp}",
                timeout=120,
            )
            text = out.decode("utf-8", "replace").strip()
            try:
                queued_resp = json.loads(text)
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"bad VM upload response: {text[:200]}") from exc
            if not (isinstance(queued_resp, dict) and queued_resp.get("ok")):
                raise RuntimeError(f"VM rejected batch: {text[:200]}")
            LOG.log("batch", "gcp-uploaded", name=remote_name)
            deadline = time.time() + GCP_STAGE_TIMEOUT
            last_logged: Any = None
            while time.time() < deadline:
                rc, out, _err = _gcp_ssh(
                    ip, "curl -s --max-time 5 http://127.0.0.1:8789/daily-batches", timeout=25
                )
                if rc != 0:
                    time.sleep(3)
                    continue
                try:
                    listing = json.loads(out.decode("utf-8", "replace"))
                except Exception:  # noqa: BLE001
                    time.sleep(3)
                    continue
                item = None
                for candidate in listing.get("items") or []:
                    if isinstance(candidate, dict) and candidate.get("name") == remote_name:
                        item = candidate
                stage = (item or {}).get("stage") or {}
                st = str(stage.get("state") or "queued")
                # The remote batch being "done" is not this side being done:
                # results.zip still has to be pulled and unpacked into outDir.
                # Keep state "running" until that finishes so a polling client
                # (the phone) never downloads a stale results.zip.
                update(
                    state="running" if st in ("queued", "running", "done") else st,
                    total=stage.get("total"),
                    done=stage.get("done"),
                    ok=stage.get("ok"),
                    errors=stage.get("errors"),
                    withMeta=stage.get("withMeta"),
                    detail="pulling results" if st == "done" else st,
                )
                key = (st, stage.get("done"), stage.get("total"))
                if key != last_logged:
                    LOG.log(
                        "batch",
                        "gcp-item",
                        name=remote_name,
                        state=st,
                        done=stage.get("done"),
                        total=stage.get("total"),
                        ok=stage.get("ok"),
                        errors=stage.get("errors"),
                    )
                    last_logged = key
                if st == "done":
                    break
                if st in ("failed", "skipped"):
                    raise RuntimeError(f"remote batch {st}: {stage.get('error') or ''}")
                time.sleep(3)
            else:
                raise TimeoutError(f"remote staging exceeded {GCP_STAGE_TIMEOUT}s")
            rc, blob, err = _gcp_ssh(
                ip,
                f"curl -s --max-time 120 http://127.0.0.1:8789/daily-batches/{quote(safe_stem, safe='')}/results.zip",
                timeout=180,
            )
            if rc != 0 or not blob.startswith(b"PK"):
                raise RuntimeError(f"results.zip fetch failed: rc={rc} {err[:160]}")
            out_dir = _batch_result_dir(zip_path)
            staged_dir = out_dir / "staged"
            staged_dir.mkdir(parents=True, exist_ok=True)
            for stale in staged_dir.glob("*.png"):
                try:
                    stale.unlink(missing_ok=True)
                except OSError:
                    pass
            import io

            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                for member in zf.namelist():
                    if member.endswith("/"):
                        continue
                    if member.startswith("staged/"):
                        name = os.path.basename(member)
                        if name:
                            (staged_dir / name).write_bytes(zf.read(member))
                    elif member in ("manifest.json", "results.jsonl", "summary.json", "status.json"):
                        (out_dir / member).write_bytes(zf.read(member))
            summary: dict[str, Any] = {}
            try:
                summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                summary = {}
            update(
                state="done",
                total=summary.get("total", state.get("total")),
                done=summary.get("total", state.get("done")),
                ok=summary.get("ok", state.get("ok")),
                errors=summary.get("errors", 0),
                withMeta=summary.get("withMeta", state.get("withMeta")),
                finishedAt=summary.get("finishedAt") or _now_iso(),
                outDir=str(out_dir),
                results=str(out_dir / "results.jsonl"),
                summary=str(out_dir / "summary.json"),
                backend="gcp",
                detail="done",
            )
            _gcp_ssh(
                ip,
                f"sudo rm -rf /opt/pp-data/batch-results/{safe_stem} "
                f"/opt/pp-data/daily-incoming/{remote_name} 2>/dev/null || true",
                timeout=30,
            )
            LOG.log("batch", "gcp-results-pulled", name=remote_name, bytes=len(blob))
        except Exception as exc:  # noqa: BLE001
            update(state="failed", error=f"{type(exc).__name__}: {exc}"[:400])
            LOG.log("batch", "gcp-failed", level="error", name=zip_path.name, error=str(exc)[:300])
        finally:
            try:
                LOG.log("batch", "gcp-vm-stop", name=GCP_VM)
                rc, _out, err = _gcp_run(
                    [
                        "compute",
                        "instances",
                        "stop",
                        GCP_VM,
                        "--project",
                        GCP_PROJECT,
                        "--zone",
                        GCP_ZONE,
                        "--quiet",
                    ],
                    timeout=180,
                )
                update(detail="gcp vm stopped (lean disk kept)" if rc == 0 else f"gcp vm stop rc={rc}")
            except Exception as exc:  # noqa: BLE001
                LOG.log("batch", "gcp-vm-stop-failed", level="warning", error=str(exc)[:200])


def _queue_batch(zip_path: Path) -> dict[str, Any]:
    if not BATCH_AUTO:
        return {"queued": False, "auto": False}
    stem = zip_path.stem
    with BATCH_LOCK:
        current = BATCH_STATE.get(stem) or {}
        if current.get("state") not in (None, "", "done", "failed", "skipped"):
            return {"queued": False, "auto": True, "state": current.get("state")}
        queued = {
            "name": zip_path.name,
            "state": "queued",
            "queuedAt": _now_iso(),
            "updatedAt": _now_iso(),
            "total": 0,
            "done": 0,
            "ok": 0,
            "errors": 0,
            "withMeta": 0,
            "maxDim": BATCH_MAX_DIM,
            "outDir": str(_batch_result_dir(zip_path)),
            "backend": BATCH_BACKEND,
        }
        BATCH_STATE[stem] = queued
    _atomic_json(_batch_result_dir(zip_path) / "status.json", queued)

    def update(**updates: Any) -> None:
        queued.update(updates)
        queued["updatedAt"] = _now_iso()
        _atomic_json(_batch_result_dir(zip_path) / "status.json", queued)
        with BATCH_LOCK:
            BATCH_STATE[stem] = dict(queued)

    def run() -> None:
        if BATCH_BACKEND == "gcp":
            _run_gcp_batch(zip_path, stem, queued, update)
            return
        try:
            result = _process_batch_zip(zip_path)
        except Exception as exc:  # noqa: BLE001 - surface failure in status.json
            result = {"name": zip_path.name, "state": "failed", "error": str(exc), "updatedAt": _now_iso()}
            _atomic_json(_batch_result_dir(zip_path) / "status.json", result)
            with BATCH_LOCK:
                BATCH_STATE[stem] = dict(result)

    threading.Thread(target=run, name=f"batch-{stem}", daemon=True).start()
    return {"queued": True, "auto": True, "state": "queued", "backend": BATCH_BACKEND}


def _require_token(header_token: str | None) -> bool:
    if not TOKEN:
        return True
    return (header_token or "").strip() == TOKEN


def _hints_have_remove(hints: dict[str, Any] | None) -> bool:
    if not isinstance(hints, dict):
        return False
    strokes = hints.get("strokes")
    if isinstance(strokes, list):
        for stroke in strokes:
            if not isinstance(stroke, dict):
                continue
            kind = str(stroke.get("kind") or stroke.get("type") or "remove").lower()
            if kind in ("remove", "erase") and stroke.get("points"):
                return True
    points = hints.get("points")
    if isinstance(points, list) and points:
        return True
    return False


def _run_stage(
    image: np.ndarray,
    mode: str,
    glass: bool,
    fast: bool,
    protect_boxes: list[list[float]] | None = None,
    transparent: bool = False,
    hints: dict[str, Any] | None = None,
    item_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from stage import (
        classify_closeup,
        clean_stage,
        closeup_guard_stage,
        glass_stage,
        heal_stage,
        lightness_stage,
        stage_image,
        wash_heal_stage,
        wash_stage,
    )

    requested = mode if mode in MODES else "wash_heal"
    if requested == "closeup_guard":
        return closeup_guard_stage(image, reason="requested closeup_guard")
    # A transparent item must never be cut out; heal keeps the real paper and
    # only repairs anomalies, and the wide glass band protects thin edges.
    if requested == "heal":
        return heal_stage(image, glass=glass or transparent, hints=hints)
    if requested == "wash_heal":
        return wash_heal_stage(
            image,
            glass=glass,
            protect_boxes=protect_boxes,
            hints=hints,
            item_meta=item_meta,
        )
    if requested == "wash":
        return wash_stage(
            image,
            glass=glass,
            protect_boxes=protect_boxes,
            item_meta=item_meta,
        )
    if requested == "glass":
        return glass_stage(image)
    if requested == "clean":
        return clean_stage(image, protect_boxes=protect_boxes)
    if requested == "light":
        return lightness_stage(image)
    return stage_image(image, fast=fast)


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "version": VERSION,
        "defaultMode": "wash_heal",
        "modes": list(MODES),
        "ai": {"enabled": AI_ENABLED, "profile": AI_PROFILE},
        "logPath": str(LOG_PATH),
        "dailyIncoming": str(INCOMING_DIR),
        "batchOut": str(BATCH_OUT_DIR),
        "batchAuto": BATCH_AUTO,
        "batchMaxDim": BATCH_MAX_DIM,
        "batchBackend": BATCH_BACKEND,
    }


# Serve the capture APK from this always-on Tailscale service so the phone can
# self-update from http://<home-tailscale>:8789/capture-app.apk without depending
# on the main server being reachable or on a separate static server.
APP_APK = SERVER / "static" / "capture-app.apk"


@app.api_route("/capture-app.apk", methods=["GET", "HEAD"])
def capture_app(request: Request) -> Any:
    if not APP_APK.is_file():
        return JSONResponse({"error": "apk not found", "path": str(APP_APK)}, status_code=404)
    headers = {
        "Content-Type": "application/vnd.android.package-archive",
        "Content-Disposition": 'attachment; filename="capture-app.apk"',
        "Cache-Control": "no-store",
    }
    if request.method == "HEAD":
        headers["Content-Length"] = str(APP_APK.stat().st_size)
        return Response(status_code=200, headers=headers)
    return FileResponse(APP_APK, media_type="application/vnd.android.package-archive",
                        filename="capture-app.apk", headers=headers)


def _safe_batch_name(name: str, upload_name: str) -> str:
    candidate = (name or upload_name or "").strip().replace("\\", "/")
    candidate = os.path.basename(candidate)
    candidate = re.sub(r"[^A-Za-z0-9._-]+", "_", candidate).strip("._")
    if not candidate:
        candidate = f"daily-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.zip"
    if not candidate.lower().endswith(".zip"):
        candidate += ".zip"
    return candidate


@app.post("/daily-batch")
async def daily_batch(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(""),
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
) -> Any:
    started = time.perf_counter()
    client = request.client.host if request.client else ""
    if not _require_token(x_stage_token):
        LOG.log("daily", "denied", level="warning", reason="bad token", client=client)
        return JSONResponse({"error": "bad stage token"}, status_code=401)
    target_name = _safe_batch_name(name, file.filename or "")
    INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    target = INCOMING_DIR / target_name
    tmp = INCOMING_DIR / f".{target_name}.{os.getpid()}.part"
    size = 0
    try:
        with tmp.open("wb") as out:
            while True:
                chunk = await file.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        LOG.log(
            "daily",
            "failed",
            level="error",
            name=target_name,
            bytes=size,
            client=client,
            error=str(exc)[:200],
        )
        return JSONResponse({"ok": False, "error": f"save failed: {exc}"}, status_code=500)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    LOG.log(
        "daily",
        "saved",
        name=target_name,
        bytes=size,
        ms=elapsed_ms,
        client=client,
        path=str(target),
    )
    batch_stage = _queue_batch(target)
    return {"ok": True, "name": target_name, "bytes": size, "path": str(target), "stage": batch_stage}


@app.post("/daily-batch/raw")
async def daily_batch_raw(
    request: Request,
    name: str = "",
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
    x_batch_name: str | None = Header(default=None, alias="X-Batch-Name"),
) -> Any:
    """Stream a raw zip body straight to disk (no multipart temp-file copy).

    The capture app uses this for multi-GB day zips so the home service does not
    need ~2x the zip size in temporary storage (Starlette spools a multipart
    UploadFile, then the handler copies it again). The legacy multipart
    /daily-batch route stays for older clients.
    """
    started = time.perf_counter()
    client = request.client.host if request.client else ""
    if not _require_token(x_stage_token):
        LOG.log("daily", "denied", level="warning", reason="bad token", client=client)
        return JSONResponse({"error": "bad stage token"}, status_code=401)
    target_name = _safe_batch_name(name or (x_batch_name or ""), "")
    INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    target = INCOMING_DIR / target_name
    tmp = INCOMING_DIR / f".{target_name}.{os.getpid()}.part"
    size = 0
    try:
        with tmp.open("wb") as out:
            async for chunk in request.stream():
                if not chunk:
                    continue
                out.write(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, target)
    except Exception as exc:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        LOG.log(
            "daily",
            "raw-failed",
            level="error",
            name=target_name,
            bytes=size,
            client=client,
            error=str(exc)[:200],
        )
        return JSONResponse({"ok": False, "error": f"save failed: {exc}"}, status_code=500)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    LOG.log(
        "daily",
        "raw-saved",
        name=target_name,
        bytes=size,
        ms=elapsed_ms,
        client=client,
        path=str(target),
    )
    batch_stage = _queue_batch(target)
    return {"ok": True, "name": target_name, "bytes": size, "path": str(target), "stage": batch_stage}


@app.get("/daily-batches")
def daily_batches() -> dict[str, Any]:
    INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    items = []
    for path in sorted(INCOMING_DIR.glob("*.zip")):
        stat = path.stat()
        entry: dict[str, Any] = {
            "name": path.name,
            "bytes": stat.st_size,
            "mtime": stat.st_mtime,
        }
        stage = _read_batch_status(path.stem)
        if stage:
            entry["stage"] = {
                "state": stage.get("state"),
                "total": stage.get("total"),
                "done": stage.get("done"),
                "ok": stage.get("ok"),
                "errors": stage.get("errors"),
                "withMeta": stage.get("withMeta"),
                "outDir": stage.get("outDir"),
            }
            if str(stage.get("state") or "") == "done":
                entry["resultsUrl"] = f"/daily-batches/{path.stem}/results.zip"
        items.append(entry)
    return {"ok": True, "folder": str(INCOMING_DIR), "items": items}


def _discard_file(path: Path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


@app.get("/daily-batches/{name}/results.zip")
def daily_batch_results_zip(
    name: str,
    background_tasks: BackgroundTasks,
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
) -> Any:
    """Return the processed (staged) images for a finished batch as one zip.

    Contents: ``manifest.json`` (original batch manifest: part/slot/originalName
    mapping), ``results.jsonl``, ``summary.json``, ``status.json`` and
    ``staged/<name>.png`` for every processed image. The caller polls
    ``/daily-batches`` until ``stage.state == "done"`` and then downloads this.
    """
    client = ""
    if not _require_token(x_stage_token):
        LOG.log("daily", "results-denied", level="warning", reason="bad token")
        return JSONResponse({"error": "bad stage token"}, status_code=401)
    target_name = _safe_batch_name(name, "")
    stem = target_name[:-4] if target_name.lower().endswith(".zip") else target_name
    status = _read_batch_status(stem)
    if not status:
        return JSONResponse({"error": "batch not found", "name": target_name}, status_code=404)
    state = str(status.get("state") or "")
    if state != "done":
        return JSONResponse(
            {"error": f"batch not finished (state={state})", "state": state, "status": status},
            status_code=409,
        )
    out_dir = BATCH_OUT_DIR / stem
    staged_dir = out_dir / "staged"
    pngs = sorted(staged_dir.glob("*.png")) if staged_dir.is_dir() else []
    if not pngs:
        return JSONResponse({"error": "no staged images", "name": target_name}, status_code=404)
    fd, tmp_name = tempfile.mkstemp(prefix=f"pp-results-{stem}-", suffix=".zip")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as zf:
            incoming_zip = INCOMING_DIR / target_name
            if incoming_zip.is_file():
                try:
                    with zipfile.ZipFile(incoming_zip) as src:
                        manifest = _batch_manifest(src)
                    if manifest:
                        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
                except Exception:  # noqa: BLE001 - manifest is best-effort
                    pass
            for alt in sorted(INCOMING_DIR.glob("*.zip")):
                if alt.stem == stem and alt.name != target_name:
                    try:
                        with zipfile.ZipFile(alt) as src:
                            manifest = _batch_manifest(src)
                        if manifest and "manifest.json" not in zf.namelist():
                            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
                    except Exception:  # noqa: BLE001
                        pass
                    break
            for fname in ("results.jsonl", "summary.json", "status.json"):
                src_file = out_dir / fname
                if src_file.is_file():
                    zf.write(src_file, arcname=fname)
            for png in pngs:
                zf.write(png, arcname=f"staged/{png.name}")
    except Exception:
        _discard_file(tmp)
        raise
    total_bytes = tmp.stat().st_size
    LOG.log(
        "daily",
        "results-zip",
        name=target_name,
        files=len(pngs),
        bytes=total_bytes,
        client=client,
    )
    background_tasks.add_task(_discard_file, tmp)
    return FileResponse(tmp, media_type="application/zip", filename=f"{stem}-staged.zip")


@app.get("/api/logs")
def logs(limit: int = 200, level: str = "") -> dict[str, Any]:
    events = LOG.tail(limit=limit, min_level=level)
    return {"events": events, "count": len(events), "path": str(LOG_PATH)}


@app.post("/stage")
async def stage(
    file: UploadFile = File(...),
    mode: str = Form("wash_heal"),
    glass: int = Form(0),
    fast: int = Form(1),
    transparent: int = Form(0),
    include_mask: int = Form(0),
    part: str = Form(""),
    title: str = Form(""),
    condition: str = Form(""),
    description: str = Form(""),
    message: str = Form(""),
    hints: str = Form(""),
    item_meta_json: str = Form("", alias="item_meta"),
    x_stage_token: str | None = Header(default=None, alias="X-Stage-Token"),
    x_pipeline_request: str | None = Header(default=None, alias="X-Pipeline-Request"),
):
    pipelog.set_req_id(x_pipeline_request)
    started = time.perf_counter()
    if not _require_token(x_stage_token):
        LOG.log("stage", "denied", level="warning", part=part or None, reason="bad token")
        return JSONResponse({"error": "bad stage token", "reqId": pipelog.get_req_id()}, status_code=401)
    hint_data: dict[str, Any] = {}
    if hints:
        try:
            parsed_hints = json.loads(hints)
            if isinstance(parsed_hints, dict):
                hint_data = parsed_hints
        except ValueError:
            hint_data = {}
    data = await file.read()
    if not data:
        LOG.log("stage", "empty", level="warning", part=part or None)
        return JSONResponse({"error": "empty image", "reqId": pipelog.get_req_id()}, status_code=422)
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        LOG.log("stage", "undecodable", level="warning", part=part or None, bytes=len(data))
        return JSONResponse({"error": "cannot decode image", "reqId": pipelog.get_req_id()}, status_code=422)
    LOG.log(
        "stage",
        "request",
        part=part or None,
        mode=mode,
        glass=bool(glass),
        transparent=bool(transparent),
        fast=bool(fast),
        message=(message or None),
        hints=len(hint_data) or None,
        file=file.filename,
        bytes=len(data),
        width=image.shape[1],
        height=image.shape[0],
    )

    limit = int(os.environ.get("PIPELINE_FAST_STAGE_DIM", "1600"))
    longest = max(image.shape[:2])
    if longest > limit:
        scale = limit / longest
        image = cv2.resize(
            image,
            (max(1, int(image.shape[1] * scale)), max(1, int(image.shape[0] * scale))),
            interpolation=cv2.INTER_AREA,
        )

    requested = mode if mode in MODES else "wash_heal"
    transparent_mode = bool(transparent) or bool(hint_data.get("transparent"))
    # Default for now: blended paper background + healing/cloning.
    # Legacy phone builds still send "wash" or "clean" as their stored default;
    # route those to the combined action unless PIPELINE_STAGE_LEGACY_MODES=1.
    if (
        not transparent_mode
        and requested in ("wash", "clean")
        and os.environ.get("PIPELINE_STAGE_LEGACY_MODES", "0") != "1"
    ):
        requested = "wash_heal"
    # A transparent item must never be cut out. Route any cut-out mode to heal
    # before the wash-as-clean default treats it as a removal request.
    if transparent_mode and requested in ("wash_heal", "wash", "clean"):
        requested = "heal"
    # Close-up guard parity with the in-process batch path: when the frame is a
    # product close-up with no separable paper backdrop, keep the real
    # background instead of keying/washing the product. An explicit remove
    # stroke is still honoured in heal mode.
    if (
        requested in ("wash_heal", "wash", "heal", "clean")
        and not transparent_mode
        and not (requested == "heal" and _hints_have_remove(hint_data))
    ):
        try:
            from stage import classify_closeup

            closeup_info = classify_closeup(image)
        except Exception:  # noqa: BLE001
            closeup_info = {}
        if closeup_info.get("closeup"):
            requested = "closeup_guard"
            hint_data.setdefault("_closeup_guard", {})
            hint_data["_closeup_guard"] = {
                "reason": closeup_info.get("reason") or "close-up; kept the real background",
                "border_paper_fraction": closeup_info.get("border_paper_fraction"),
            }
    ai = None
    protect_boxes = None
    if AI_ENABLED and requested in ("wash_heal", "wash", "glass", "clean"):
        try:
            from judge import decide_stage

            # The operator's retake instruction ("remove the wire top-left") is
            # context for the vision check, not just a log note.
            ai = decide_stage(
                image,
                part=part,
                title=title,
                condition=condition,
                description=" ".join(part for part in (description, message) if part).strip(),
                profile=AI_PROFILE,
            )
        except Exception as exc:  # noqa: BLE001 - never block staging on the LLM
            ai = {"status": "error", "remove": True, "keep_regions": [], "reason": str(exc)[:200]}
        if ai.get("status") == "ok":
            protect_boxes = ai.get("keep_regions") or None
            # Vetoing the wash is opt-in; by default only keep_regions applies.
            if not ai.get("remove", True) and AI_VETO:
                requested = "light"
        print(
            f"[stage-service] ai={ai.get('status')} remove={ai.get('remove')} "
            f"regions={len(ai.get('keep_regions') or [])} reason={str(ai.get('reason') or '')[:60]}",
            flush=True,
        )
        LOG.log(
            "stage",
            "ai",
            level="warning" if ai.get("status") != "ok" else "info",
            part=part or None,
            status=ai.get("status"),
            remove=ai.get("remove"),
            keep_regions=len(ai.get("keep_regions") or []),
            reason=str(ai.get("reason") or "")[:200],
        )
    # Explicit keep boxes in brush hints are protected just like AI regions.
    keep_hints = hint_data.get("keepRegions") or hint_data.get("keep")
    if isinstance(keep_hints, list):
        boxes = [box for box in keep_hints if isinstance(box, list) and len(box) == 4]
        if boxes:
            protect_boxes = (protect_boxes or []) + boxes

    # Optional rollback: treat wash as flat-white clean. Off by default now that
    # the default is the combined blended-background + heal/clone mode.
    # A transparent item rerouted to heal must never be cut out.
    if (
        requested == "wash"
        and not transparent_mode
        and os.environ.get("PIPELINE_STAGE_WASH_AS_CLEAN", "0") == "1"
    ):
        requested = "clean"

    item_meta: dict[str, Any] = {
        "part": part or "",
        "title": title or "",
        "condition": condition or "",
        "description": description or "",
        "message": message or "",
    }
    if item_meta_json:
        try:
            extra_meta = json.loads(item_meta_json)
        except ValueError:
            extra_meta = None
        if isinstance(extra_meta, dict):
            for key, value in extra_meta.items():
                if value not in (None, "", [], {}):
                    item_meta[key] = value
        elif isinstance(extra_meta, str) and extra_meta.strip():
            item_meta["item_meta_text"] = extra_meta.strip()
    try:
        import cleanup as _cleanup

        _cleanup.SOFT_ALPHA = None
    except Exception:  # noqa: BLE001 - optional diagnostic state
        pass
    try:
        result = _run_stage(
            image,
            requested,
            bool(glass),
            bool(fast),
            protect_boxes=protect_boxes,
            transparent=transparent_mode,
            hints=hint_data or None,
            item_meta=item_meta,
        )
    except Exception as exc:  # noqa: BLE001 - report cause to caller
        LOG.log(
            "stage",
            "failed",
            level="error",
            part=part or None,
            mode=requested,
            error=str(exc)[:300],
            tb=traceback.format_exc(),
            ms=round((time.perf_counter() - started) * 1000, 1),
        )
        return JSONResponse({"error": f"stage failed: {exc}", "reqId": pipelog.get_req_id()}, status_code=500)

    cleaned = result["cleaned"]
    ok, encoded = cv2.imencode(".png", cleaned)
    if not ok:
        return JSONResponse({"error": "could not encode result"}, status_code=500)
    if requested == "glass":
        mode_name = "glass"
    elif requested in ("wash_heal", "wash", "clean", "heal", "closeup_guard"):
        mode_name = requested
    else:
        mode_name = "light"
    # Report the mode that actually ran (clean/wash/heal can fall back to the
    # lightness pass); keep the requested mode separately for traceability.
    _params = result.get("params") or {}
    _li = result.get("lasso_info") or {}
    _actual = str(_li.get("mode") or "").strip()
    if requested == "closeup_guard" or _params.get("closeup_guard") or _li.get("closeup_guard"):
        mode_name = "closeup_guard"
    else:
        actual_mode = {
            "lightness": "light",
            "wash": "wash",
            "wash_heal": "wash_heal",
            "clean": "clean",
            "heal": "heal",
            "glass": "glass",
            "stage": "stage",
        }.get(_actual, mode_name)
        mode_name = actual_mode
    metrics = result.get("metrics", {})
    trace = {
        "at": datetime.now(timezone.utc).isoformat(),
        "file": file.filename,
        "part": part,
        "requested_mode": mode,
        "final_mode": mode_name,
        "transparent": transparent_mode,
        "message": message,
        "hints": hint_data,
        "ai": ai,
        "params": result.get("params", {}),
        "metrics": {
            key: metrics.get(key)
            for key in (
                "changed_fraction",
                "object_mask_coverage",
                "wash_guard_rescued_fraction",
                "wash_protected_regions",
                "wash_protected_pixels",
                "lightness_before_mean",
                "lightness_after_mean",
            )
        },
    }
    try:
        TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with TRACE_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(trace) + "\n")
    except Exception:  # noqa: BLE001 - tracing must never break staging
        pass
    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    fallback = str((result.get("params") or {}).get("wash_skip_reason") or (result.get("params") or {}).get("wash_error") or "")
    LOG.log(
        "stage",
        "done",
        part=part or None,
        requested=mode,
        mode=mode_name,
        fallback=fallback or None,
        ms=elapsed_ms,
        bytes=len(encoded.tobytes()),
    )
    payload = {
        "mode": mode_name,
        "mask_source": result.get("mask_source", ""),
        "metrics": metrics,
        "params": result.get("params", {}),
        "rule": result.get("rule", {}),
        "ai": ai,
        "transparent": transparent_mode,
        "message": message,
        "hints": hint_data,
        "trace": trace,
        "ms": elapsed_ms,
        "reqId": pipelog.get_req_id(),
        "image": base64.b64encode(encoded.tobytes()).decode("ascii"),
    }
    if include_mask:
        try:
            import cleanup

            soft = getattr(cleanup, "SOFT_ALPHA", None)
            if soft is not None:
                ok_mask, enc_mask = cv2.imencode(".png", soft)
                if ok_mask:
                    payload["mask"] = base64.b64encode(enc_mask.tobytes()).decode("ascii")
        except Exception:  # noqa: BLE001 - optional diagnostic field
            pass
    return payload


def main(argv: list[str] | None = None) -> int:
    global TOKEN, AI_ENABLED
    ap = argparse.ArgumentParser(description="HTTP background-removal stage service")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8789)
    ap.add_argument("--token", default=os.environ.get("STAGE_TOKEN", ""))
    ap.add_argument("--no-ai", action="store_true", help="disable the vision keep/wash check")
    args = ap.parse_args(argv)
    TOKEN = args.token.strip()
    if args.no_ai:
        AI_ENABLED = False
    import uvicorn

    print(
        f"[stage-service] http://{args.host}:{args.port}/  token={'set' if TOKEN else 'NONE'} "
        f"ai={'on (' + AI_PROFILE + ')' if AI_ENABLED else 'off'}"
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
