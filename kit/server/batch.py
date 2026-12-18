from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import checkpoints

SAFE = re.compile(r"[^A-Za-z0-9._-]+")
BARCODE_MAX = 120
FAST_STAGE_DIM = max(512, int(os.environ.get("PIPELINE_FAST_STAGE_DIM", "1600")))
STAGE_MODE = os.environ.get("PIPELINE_STAGE_MODE", "wash_heal").strip().lower()
# When set, this server never runs the (CPU-heavy) rembg wash itself. Uploads
# stay "queued"; kit/tools/stage_bus.py exports them for a worker on another
# machine and imports the finished artifacts back. See kit/docs/offload-home.md.
STAGE_EXTERNAL = os.environ.get("PIPELINE_STAGE_EXTERNAL", "").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
# Even in external mode, a frame that stays "queued" this long is assumed to
# have lost its relay (home stage service unreachable, phone relay failed, git
# worker down). The fallback sweeper stages such frames locally so a photo can
# never be stranded in "queued" forever. Tunable for slow external workers.
STAGE_FALLBACK = os.environ.get("PIPELINE_STAGE_FALLBACK", "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)
STAGE_FALLBACK_SEC = float(os.environ.get("PIPELINE_STAGE_FALLBACK_SEC", "120"))
STAGE_FALLBACK_POLL = float(os.environ.get("PIPELINE_STAGE_FALLBACK_POLL", "20"))
# Only rescue frames that were queued recently. Ancient frames left over from
# old bugs are NOT re-staged automatically (that would churn the whole backlog);
# they are left for an explicit clean-up. Window is the max age, in seconds.
STAGE_FALLBACK_MAX_AGE = float(
    os.environ.get("PIPELINE_STAGE_FALLBACK_MAX_AGE", "2700")
)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_barcode(value: str | None) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    return text[:BARCODE_MAX]


def safe_slug(value: str, limit: int = 40) -> str:
    slug = SAFE.sub("_", value).strip("._-")[:limit]
    return slug or "item"


def barcode_hash(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:8]


def atomic_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for _ in range(8):
        try:
            os.replace(temp, path)
            return
        except OSError:
            time.sleep(0.1)
    temp.unlink(missing_ok=True)
    raise OSError(f"could not write {path}")


class BatchStore:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = root / "items.json"
        self.lock = threading.RLock()
        self.changed = threading.Condition()
        self.version = 0
        self.data = self._load()

    def _empty(self) -> dict[str, Any]:
        return {"version": 1, "active": "", "activeAt": "", "items": {}}

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._empty()
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            return self._empty()
        data.setdefault("version", 1)
        data.setdefault("active", "")
        for item in data["items"].values():
            item.setdefault("completed", False)
            item.setdefault("completedAt", None)
            item.setdefault("title", "")
            item.setdefault("referenceUrl", "")
            item.setdefault("referenceFile", "")
            item.setdefault("referenceType", "")
            item.setdefault("stationItemId", "")
            item.setdefault("metaState", "")
            item.setdefault("metaError", "")
            item.setdefault("metaFetchedAt", None)
            item.setdefault("glass", False)
            item.setdefault("transparent", False)
        return data

    def _save(self) -> None:
        atomic_json(self.path, self.data)
        with self.changed:
            self.version += 1
            self.changed.notify_all()

    def wait_version(self, since: int, timeout: float = 15.0) -> int:
        deadline = time.monotonic() + max(0.0, timeout)
        with self.changed:
            while self.version == since:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.changed.wait(remaining)
            return self.version

    def _item(self, barcode: str, create: bool = True) -> dict[str, Any] | None:
        key = normalize_barcode(barcode)
        if not key:
            return None
        item = self.data["items"].get(key)
        if item is None and create:
            stamp = now()
            item = {
                "barcode": key,
                "partNumber": key,
                "created": stamp,
                "updated": stamp,
                "completed": False,
                "completedAt": None,
                "title": "",
                "referenceUrl": "",
                "referenceFile": "",
                "referenceType": "",
                "stationItemId": "",
                "metaState": "",
                "metaError": "",
                "metaFetchedAt": None,
                "glass": False,
                "transparent": False,
                "frames": [],
            }
            self.data["items"][key] = item
        return item

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return json.loads(json.dumps(self.data))

    def active(self) -> str:
        with self.lock:
            return self.data.get("active", "")

    def active_at(self) -> str:
        with self.lock:
            return self.data.get("activeAt", "")

    def activate(self, barcode: str) -> dict[str, Any]:
        key = normalize_barcode(barcode)
        if not key:
            raise ValueError("barcode is required")
        with self.lock:
            item = self._item(key)
            if self.data.get("active") != key or not self.data.get("activeAt"):
                self.data["activeAt"] = now()
            self.data["active"] = key
            item["updated"] = now()
            self._save()
            return json.loads(json.dumps(item))

    def clear_active(self) -> None:
        with self.lock:
            self.data["active"] = ""
            self.data["activeAt"] = ""
            self._save()

    def get(self, barcode: str) -> dict[str, Any] | None:
        with self.lock:
            item = self._item(barcode, create=False)
            return json.loads(json.dumps(item)) if item else None

    def list_items(self) -> dict[str, Any]:
        with self.lock:
            items = sorted(
                self.data["items"].values(),
                key=lambda item: item.get("updated") or "",
                reverse=True,
            )
            return {
                "version": self.version,
                "active": self.data.get("active", ""),
                "activeAt": self.data.get("activeAt", ""),
                "items": json.loads(json.dumps(items)),
            }

    def next_frame_id(self, item: dict[str, Any]) -> str:
        used = {frame.get("frameId") for frame in item.get("frames", [])}
        index = 1
        while f"{index:04d}" in used:
            index += 1
        return f"{index:04d}"

    def add_frame(self, barcode: str, frame: dict[str, Any]) -> dict[str, Any]:
        key = normalize_barcode(barcode)
        with self.lock:
            item = self._item(key)
            if item is None:
                raise ValueError("barcode is required")
            frame.setdefault("frameId", self.next_frame_id(item))
            frame.setdefault("order", len(item["frames"]) + 1)
            frame.setdefault("created", now())
            frame.setdefault("decision", None)
            item["frames"].append(frame)
            item["completed"] = False
            item["completedAt"] = None
            item["updated"] = now()
            self._save()
            return json.loads(json.dumps(frame))

    def remove_frame(self, barcode: str, frame_id: str) -> dict[str, Any] | None:
        key = normalize_barcode(barcode)
        with self.lock:
            item = self._item(key, create=False)
            if item is None:
                return None
            before = len(item["frames"])
            item["frames"] = [frame for frame in item["frames"] if frame.get("frameId") != frame_id]
            if len(item["frames"]) == before:
                return None
            item["updated"] = now()
            self._save()
            return json.loads(json.dumps(item))

    def update_frame(self, barcode: str, frame_id: str, **fields: Any) -> dict[str, Any] | None:
        with self.lock:
            item = self._item(barcode, create=False)
            if item is None:
                return None
            for frame in item["frames"]:
                if frame.get("frameId") == frame_id:
                    frame.update(fields)
                    frame["updated"] = now()
                    item["updated"] = now()
                    self._save()
                    return json.loads(json.dumps(frame))
            return None

    def set_decision(self, barcode: str, frame_id: str, decision: str, note: str = "") -> dict[str, Any]:
        key = normalize_barcode(barcode)
        with self.lock:
            item = self._item(key, create=False)
            if item is None:
                raise KeyError("unknown barcode")
            frame = next((f for f in item["frames"] if f.get("frameId") == frame_id), None)
            if frame is None:
                raise KeyError("unknown frame")
            if decision not in ("approved", "rejected", "held", ""):
                raise ValueError("decision must be approved, rejected, or held")
            stage = frame.get("stage") or {}
            rule = (stage.get("rule") or {}).get("verdict")
            if decision == "approved":
                if stage.get("status") != "done":
                    raise ValueError("photo is still being cleaned")
                if rule != "pass":
                    raise ValueError("automatic checks failed; cannot approve")
                if (stage.get("hard_gate") or {}).get("fail"):
                    raise ValueError("photo checks failed; cannot approve")
            frame["decision"] = decision
            frame["decidedAt"] = now() if decision else None
            frame["note"] = note
            item["updated"] = now()
            self._save()
            return json.loads(json.dumps(frame))

    def set_completed(self, barcode: str, completed: bool) -> dict[str, Any]:
        key = normalize_barcode(barcode)
        with self.lock:
            item = self._item(key, create=False)
            if item is None:
                raise KeyError("unknown part number")
            item["completed"] = bool(completed)
            item["completedAt"] = now() if completed else None
            item["updated"] = now()
            if completed and self.data.get("active") == key:
                self.data["active"] = ""
                self.data["activeAt"] = ""
            self._save()
            return json.loads(json.dumps(item))

    def set_glass(self, barcode: str, glass: bool) -> dict[str, Any]:
        key = normalize_barcode(barcode)
        with self.lock:
            item = self._item(key, create=False)
            if item is None:
                raise KeyError("unknown part number")
            item["glass"] = bool(glass)
            item["updated"] = now()
            self._save()
            return json.loads(json.dumps(item))

    def set_transparent(self, barcode: str, transparent: bool) -> dict[str, Any]:
        """Transparent items are healed/cloned, never cut out (see _stage)."""
        key = normalize_barcode(barcode)
        with self.lock:
            item = self._item(key, create=False)
            if item is None:
                raise KeyError("unknown part number")
            item["transparent"] = bool(transparent)
            item["updated"] = now()
            self._save()
            return json.loads(json.dumps(item))

    def set_part_meta(self, barcode: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title",
            "referenceUrl",
            "referenceFile",
            "referenceType",
            "stationItemId",
            "metaState",
            "metaError",
            "metaFetchedAt",
            "stage_mode",
        }
        key = normalize_barcode(barcode)
        with self.lock:
            item = self._item(key, create=False)
            if item is None:
                return None
            for name, value in fields.items():
                if name in allowed:
                    item[name] = value
            item["updated"] = now()
            self._save()
            return json.loads(json.dumps(item))

    def move_frame(self, from_barcode: str, frame_id: str, to_barcode: str) -> dict[str, Any]:
        source_key = normalize_barcode(from_barcode)
        target_key = normalize_barcode(to_barcode)
        if not source_key or not target_key:
            raise ValueError("both part numbers are required")
        if source_key == target_key:
            raise ValueError("the photo is already in that part number")
        with self.lock:
            source = self._item(source_key, create=False)
            if source is None:
                raise KeyError("unknown source part number")
            frame = next((f for f in source["frames"] if f.get("frameId") == frame_id), None)
            if frame is None:
                raise KeyError("unknown photo")
            target = self._item(target_key)
            if target is None:
                raise ValueError("target part number is required")
            source["frames"].remove(frame)
            frame["frameId"] = self.next_frame_id(target)
            frame["order"] = len(target["frames"]) + 1
            # Give the moved frame its own fresh stage id. Never carry the source
            # stage id, which could share a cleanup dir with the original frame.
            # Copying the cleaned artifacts is the caller's job (app.move_frame).
            frame["stage"] = {
                "status": "queued",
                "id": new_stage_id(target_key, frame["frameId"]),
                "queuedAt": now(),
            }
            frame["decision"] = None
            frame["decidedAt"] = None
            frame["note"] = ""
            frame["movedFrom"] = source_key
            frame["updated"] = now()
            target["frames"].append(frame)
            for item in (source, target):
                item["completed"] = False
                item["completedAt"] = None
                item["updated"] = now()
            self._save()
            return {
                "from": source_key,
                "to": target_key,
                "frame": json.loads(json.dumps(frame)),
                "source": json.loads(json.dumps(source)),
                "target": json.loads(json.dumps(target)),
            }

    def manifest(self, barcode: str, base_url: str) -> dict[str, Any] | None:
        with self.lock:
            item = self._item(barcode, create=False)
            if item is None:
                return None
            approved: list[dict[str, Any]] = []
            excluded: list[dict[str, Any]] = []
            for frame in item["frames"]:
                stage = frame.get("stage") or {}
                if frame.get("supersededBy"):
                    excluded.append(
                        {
                            "frameId": frame.get("frameId"),
                            "reason": "similar to a newer shot",
                        }
                    )
                    continue
                if frame.get("decision") != "approved":
                    excluded.append(
                        {
                            "frameId": frame.get("frameId"),
                            "reason": frame.get("decision") or stage.get("status") or "undecided",
                        }
                    )
                    continue
                stage_id = stage.get("id")
                url = f"/cleanup/{stage_id}/cleaned.png"
                preview = f"/cleanup/{stage_id}/cleaned-preview.jpg"
                raw = frame.get("url") or (
                    f"/photos/{frame.get('name')}" if frame.get("name") else ""
                )
                approved.append(
                    {
                        "frameId": frame.get("frameId"),
                        "order": frame.get("order"),
                        "id": stage_id,
                        "url": url,
                        "absoluteUrl": base_url.rstrip("/") + url,
                        "preview": preview,
                        "previewAbsoluteUrl": base_url.rstrip("/") + preview,
                        "originalUrl": raw,
                        "originalAbsoluteUrl": (base_url.rstrip("/") + raw) if raw else "",
                        "useOriginal": bool(frame.get("useOriginal")),
                        "width": (stage.get("metrics") or {}).get("width"),
                        "height": (stage.get("metrics") or {}).get("height"),
                        "productDeltaMax": (stage.get("metrics") or {}).get("product_delta_max"),
                        "lassoDiffPixels": (stage.get("metrics") or {}).get("lasso_diff_pixels"),
                        "rule": (stage.get("rule") or {}).get("verdict"),
                        "mode": (stage.get("params") or {}).get("mode") or stage.get("mode") or frame.get("stage_mode") or "",
                        "stageStatus": stage.get("status") or "",
                    }
                )
            approved.sort(key=lambda entry: entry.get("order") or 0)
            return {
                "barcode": item.get("barcode"),
                "partNumber": item.get("partNumber"),
                "count": len(approved),
                "max": max(1, int(os.environ.get("PIPELINE_MAX_PHOTOS", "7"))),
                "images": approved,
                "excluded": excluded,
                "generatedAt": now(),
            }

    def pending_frames(self) -> list[dict[str, Any]]:
        with self.lock:
            jobs: list[dict[str, Any]] = []
            for barcode, item in self.data["items"].items():
                for frame in item["frames"]:
                    stage = frame.get("stage") or {}
                    if stage.get("status") in ("queued", "running"):
                        jobs.append(
                            {
                                "barcode": barcode,
                                "frameId": frame.get("frameId"),
                                "path": frame.get("path"),
                                "stageId": stage.get("id"),
                                "queuedAt": frame.get("created"),
                            }
                        )
            return jobs


def write_stage_artifacts(item_dir: Path, result: dict[str, Any], fast: bool = False) -> None:
    import cv2

    def png(key: str) -> None:
        if not cv2.imwrite(str(item_dir / f"{key}.png"), result[key]):
            raise OSError(f"could not write {key}.png")

    def preview(name: str, key: str) -> None:
        image = result[key]
        height, width = image.shape[:2]
        longest = max(height, width)
        if longest > 1600:
            scale = 1600 / longest
            image = cv2.resize(
                image,
                (int(width * scale), int(height * scale)),
                interpolation=cv2.INTER_AREA,
            )
        if not cv2.imwrite(
            str(item_dir / name), image, [cv2.IMWRITE_JPEG_QUALITY, 88]
        ):
            raise OSError(f"could not write {name}")

    if fast:
        png("cleaned")
        preview("original-preview.jpg", "original")
        preview("cleaned-preview.jpg", "cleaned")
        return
    png("original")
    png("cleaned")
    png("diff")
    png("masks")
    png("outline")
    png("lasso_diff")
    preview("original-preview.jpg", "original")
    preview("cleaned-preview.jpg", "cleaned")
    preview("diff-preview.jpg", "diff")
    preview("masks-preview.jpg", "masks")


def _has_remove_hints(hints: dict[str, Any] | None) -> bool:
    """True when the operator painted at least one remove stroke."""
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
    return isinstance(points, list) and bool(points)


def render_to_dir(
    source: Path,
    item_dir: Path,
    *,
    mode: str,
    glass: bool,
    fast: bool,
    barcode: str,
    frame_id: str,
    stage_id: str,
    started_iso: str | None = None,
    hints: dict[str, Any] | None = None,
    original_source: Path | None = None,
    item_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Stage ``source`` and write artifacts + result.json into ``item_dir``.

    Returns ``{"data": <result.json>, "stage": <frame stage dict>}``. Shared by
    the in-process :class:`StageQueue` and the git-relayed external worker so
    both paths produce identical output.
    """
    import cv2
    from stage import (
        classify_closeup,
        clean_stage,
        closeup_guard_stage,
        glass_stage,
        hard_gate,
        heal_stage,
        lightness_stage,
        stage_image,
        wash_heal_stage,
        wash_stage,
    )

    requested_mode = (
        mode
        if mode in ("wash_heal", "wash", "heal", "clean", "light", "legacy")
        else STAGE_MODE
    )
    wash_heal_mode = requested_mode == "wash_heal"
    wash_mode = requested_mode == "wash"
    heal_mode = requested_mode == "heal"
    clean_mode = requested_mode == "clean"
    legacy_mode = requested_mode == "legacy"
    light_mode = not legacy_mode
    artifact_fast = (
        fast or wash_heal_mode or wash_mode or heal_mode or light_mode or glass
    )

    image = cv2.imread(str(source), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("cannot decode source frame")
    if fast or light_mode:
        height, width = image.shape[:2]
        longest = max(height, width)
        if longest > FAST_STAGE_DIM:
            scale = FAST_STAGE_DIM / longest
            image = cv2.resize(
                image,
                (max(1, int(width * scale)), max(1, int(height * scale))),
                interpolation=cv2.INTER_AREA,
            )

    stage_started = time.perf_counter()
    closeup_info = classify_closeup(image)
    # The close-up guard must not swallow an explicit brush instruction: the
    # operator marked exact pixels to remove, so heal runs and inpaints them
    # while leaving the rest of the close-up as captured.
    painted_remove = heal_mode and _has_remove_hints(hints)
    if closeup_info.get("closeup") and not painted_remove:
        # Close-up of the product: there is little/no paper sheet to remove, so
        # keying the background out would erase the object. Keep the real
        # background with a gentle lightness pass.
        result = closeup_guard_stage(
            image, reason=closeup_info.get("reason") or "close-up; kept the real background"
        )
        _li = result.get("lasso_info") if isinstance(result.get("lasso_info"), dict) else {}
        _li["closeup"] = True
        _li["border_paper_fraction"] = closeup_info.get("border_paper_fraction")
        result["lasso_info"] = _li
    elif wash_heal_mode:
        result = wash_heal_stage(
            image, glass=glass, hints=hints, item_meta=item_meta
        )
    elif heal_mode:
        result = heal_stage(image, glass=glass, hints=hints)
    elif wash_mode:
        result = wash_stage(image, glass=glass, item_meta=item_meta)
    elif glass:
        result = glass_stage(image)
    elif clean_mode:
        result = clean_stage(image)
    elif legacy_mode:
        result = stage_image(image, fast=fast)
    else:
        result = lightness_stage(image)
    stage_ms = round((time.perf_counter() - stage_started) * 1000, 1)
    mode_name = (
        "wash_heal"
        if wash_heal_mode
        else (
            "heal"
            if heal_mode
            else (
                "wash"
                if wash_mode
                else (
                    "glass"
                    if glass
                    else (
                        "clean"
                        if clean_mode
                        else ("stage" if legacy_mode else "light")
                    )
                )
            )
        )
    )
    # Report the mode that ACTUALLY ran, not just the requested one. wash/heal/
    # clean/glass silently fall back to lightness_stage() on a missing or
    # implausible mask or a non-paper backdrop; the top-level mode must reflect
    # that (and surface the reason) so staging stays honest (invariant I11).
    _actual_raw = str((result.get("lasso_info") or {}).get("mode") or "").strip()
    actual_mode = {
        "lightness": "light",
        "wash": "wash",
        "wash_heal": "wash_heal",
        "clean": "clean",
        "heal": "heal",
        "glass": "glass",
        "stage": "stage",
    }.get(_actual_raw, mode_name)
    _params = result.get("params") or {}
    fallback_reason = str(
        _params.get("wash_error")
        or _params.get("wash_skip_reason")
        or _params.get("clean_error")
        or _params.get("glass_error")
        or _params.get("heal_error")
        or _params.get("closeup_guard")
        or ""
    )

    # Brightness/contrast measurement for the lightness eval: how white the paper
    # ended up and how much contrast the product kept against it.
    try:
        from brightness import measure as measure_brightness

        result.setdefault("metrics", {}).update(
            measure_brightness(result.get("original"), result.get("cleaned"))
        )
    except Exception:  # noqa: BLE001 - measurement must never break staging
        pass

    item_dir.mkdir(parents=True, exist_ok=True)
    write_started = time.perf_counter()
    write_stage_artifacts(item_dir, result, fast=artifact_fast)
    # Keep the true raw capture as the displayed "original" even when this stage
    # built on a previous cleaned edit. The diff/metrics still compare against
    # the stage input; only the preview is restored from the raw.
    if original_source is not None and original_source.is_file():
        try:
            raw_image = cv2.imread(str(original_source), cv2.IMREAD_COLOR)
            if raw_image is not None:
                height, width = result["original"].shape[:2]
                if raw_image.shape[:2] != (height, width):
                    raw_image = cv2.resize(
                        raw_image, (width, height), interpolation=cv2.INTER_AREA
                    )
                longest = max(height, width)
                if longest > 1600:
                    scale = 1600 / longest
                    raw_image = cv2.resize(
                        raw_image,
                        (int(width * scale), int(height * scale)),
                        interpolation=cv2.INTER_AREA,
                    )
                cv2.imwrite(
                    str(item_dir / "original-preview.jpg"),
                    raw_image,
                    [cv2.IMWRITE_JPEG_QUALITY, 88],
                )
        except Exception:  # noqa: BLE001 - preview restoration is best effort
            pass
    write_ms = round((time.perf_counter() - write_started) * 1000, 1)

    artifacts = (
        ["cleaned.png", "original-preview.jpg", "cleaned-preview.jpg"]
        if artifact_fast
        else [
            "original.png",
            "cleaned.png",
            "diff.png",
            "masks.png",
            "outline.png",
            "lasso_diff.png",
            "original-preview.jpg",
            "cleaned-preview.jpg",
            "diff-preview.jpg",
            "masks-preview.jpg",
        ]
    )
    hard_gate_info = hard_gate(result["metrics"])
    created = now()
    data = {
        "id": stage_id,
        "stem": source.stem,
        "input": str(source),
        "created": created,
        "mask_source": result["mask_source"],
        "mode": actual_mode,
        "requestedMode": mode_name,
        "fallbackReason": fallback_reason,
        "identityVerified": (not fallback_reason and actual_mode != "light"),
        "barcode": barcode,
        "part_number": barcode,
        "frame_id": frame_id,
        "stage_info": result.get("lasso_info", {}),
        "params": result["params"],
        "metrics": result["metrics"],
        "rule": result["rule"],
        "hard_gate": hard_gate_info,
        "artifacts": artifacts,
        "fast": fast,
        "timings": {"stageMs": stage_ms, "writeMs": write_ms},
    }
    atomic_json(item_dir / "result.json", data)
    done_iso = now()
    stage = {
        "status": "done",
        "id": stage_id,
        "mode": actual_mode,
        "requestedMode": mode_name,
        "fallback": bool(fallback_reason),
        "fallbackReason": fallback_reason,
        "rule": result["rule"],
        "metrics": result["metrics"],
        "hardGate": hard_gate_info,
        "hard_gate": hard_gate_info,
        "hintOnly": bool((result.get("params") or {}).get("hint_only")),
        "hintRemovePixels": int(
            (result.get("metrics") or {}).get("heal_hint_remove_pixels") or 0
        ),
        "fast": fast,
        "stageMs": stage_ms,
        "writeMs": write_ms,
        "startedAt": started_iso or created,
        "updated": done_iso,
    }
    return {"data": data, "stage": stage}


class StageQueue:
    def __init__(self, store: BatchStore, cleanup_root: Path, workers: int = 1, item_info: Any = None):
        self.store = store
        self.cleanup_root = cleanup_root
        self.jobs: queue.Queue[dict[str, Any]] = queue.Queue()
        self.workers = max(1, int(workers))
        self.threads: list[threading.Thread] = []
        self.lock = threading.Lock()
        self.learning: Any = None
        self.item_info = item_info
        self._sweeping: set[str] = set()
        self._sweeper: threading.Thread | None = None

    def _item_meta_for(self, barcode: str, item: dict[str, Any] | None) -> dict[str, Any] | None:
        if self.item_info is not None:
            record = None
            try:
                record = self.item_info.get(barcode)
            except Exception:  # noqa: BLE001 - metadata is best-effort
                record = None
            if isinstance(record, dict):
                meta = record.get("item")
                if isinstance(meta, dict) and meta:
                    return meta
                fields = {
                    key: record.get(key)
                    for key in ("title", "description", "condition", "specifications", "category", "brand")
                    if record.get(key)
                }
                if fields:
                    return fields
        if isinstance(item, dict):
            fields = {
                key: item.get(key)
                for key in ("title", "description", "condition", "specifications", "category", "brand")
                if item.get(key)
            }
            if fields:
                return fields
        return None

    def start(self) -> None:
        with self.lock:
            self.threads = [thread for thread in self.threads if thread.is_alive()]
            while len(self.threads) < self.workers:
                index = len(self.threads) + 1
                thread = threading.Thread(
                    target=self._run,
                    name=f"stage-worker-{index}",
                    daemon=True,
                )
                thread.start()
                self.threads.append(thread)
            # In external mode, a background sweeper rescues frames whose relay
            # never completed so they are never stuck queued forever.
            if (
                STAGE_EXTERNAL
                and STAGE_FALLBACK
                and (self._sweeper is None or not self._sweeper.is_alive())
            ):
                self._sweeper = threading.Thread(
                    target=self._sweeper_loop,
                    name="stage-fallback",
                    daemon=True,
                )
                self._sweeper.start()

    @staticmethod
    def _parse_iso(value: Any) -> datetime | None:
        if not value:
            return None
        try:
            text = str(value)
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except Exception:
            return None

    def _sweeper_loop(self) -> None:
        while True:
            try:
                self._sweep_once()
            except Exception:
                pass
            time.sleep(STAGE_FALLBACK_POLL)

    def _sweep_once(self) -> None:
        if not STAGE_EXTERNAL:
            return
        try:
            pending = self.store.pending_frames()
        except Exception:
            return
        now = datetime.now(timezone.utc)
        for job in pending:
            stage_id = str(job.get("stageId") or "")
            if not stage_id:
                continue
            if not Path(str(job.get("path") or "")).is_file():
                continue
            created = self._parse_iso(job.get("queuedAt"))
            if created is None:
                continue
            age = (now - created).total_seconds()
            # Only rescue a relay that recently failed: skip brand-new frames
            # (give the external/phone path time) and skip the old backlog.
            if age < STAGE_FALLBACK_SEC or age > STAGE_FALLBACK_MAX_AGE:
                continue
            with self.lock:
                if stage_id in self._sweeping:
                    continue
                self._sweeping.add(stage_id)
            # Fallback jobs bypass the external short-circuit in _stage().
            self.submit({**job, "fast": True, "fallback": True})

    def resume(self) -> int:
        jobs = self.store.pending_frames()
        if STAGE_EXTERNAL:
            # This process never stages locally, so any frame still marked
            # "running" is a local fallback that was interrupted when the
            # process stopped. Reset it to "queued" so the external relay can
            # stage it; never leave it stuck on "running" forever.
            for job in jobs:
                barcode = str(job.get("barcode") or "")
                frame_id = str(job.get("frameId") or "")
                item = self.store.get(barcode) or {}
                frame = next(
                    (f for f in item.get("frames", []) if f.get("frameId") == frame_id),
                    None,
                )
                if not frame:
                    continue
                stage = dict(frame.get("stage") or {})
                if str(stage.get("status") or "") == "running":
                    stage["status"] = "queued"
                    stage.pop("error", None)
                    try:
                        self.store.update_frame(barcode, frame_id, stage=stage)
                    except Exception:
                        pass
        for job in jobs:
            self.jobs.put(job)
        self.start()
        return len(jobs)

    def submit(self, job: dict[str, Any]) -> None:
        self.start()
        self.jobs.put(job)

    def _run(self) -> None:
        while True:
            job = self.jobs.get()
            try:
                self._stage(job)
            except Exception as exc:
                self._fail(job, exc)
            finally:
                stage_id = str(job.get("stageId") or "")
                if stage_id:
                    with self.lock:
                        self._sweeping.discard(stage_id)
                self.jobs.task_done()

    def _fail(self, job: dict[str, Any], exc: Exception) -> None:
        barcode = job.get("barcode") or ""
        frame_id = job.get("frameId") or ""
        try:
            self.store.update_frame(
                barcode,
                frame_id,
                stage={
                    "status": "error",
                    "id": job.get("stageId"),
                    "error": str(exc),
                    "updated": now(),
                },
            )
        except Exception:
            pass
        checkpoints.record(
            "stage.error",
            part=barcode,
            frame_id=frame_id,
            stage_id=str(job.get("stageId") or ""),
            level="error",
            message=str(exc),
        )

    def _stage(self, job: dict[str, Any]) -> None:
        if STAGE_EXTERNAL and not job.get("fallback"):
            # Offloaded: leave the frame "queued" for kit/tools/stage_bus.py to
            # export to the remote worker. Never burn local CPU on the wash.
            # Fallback jobs from the sweeper are staged here instead so a failed
            # relay does not strand a photo in "queued" forever.
            return

        barcode = job.get("barcode") or ""
        frame_id = job.get("frameId") or ""
        source = Path(str(job.get("path") or ""))
        stage_id = str(job.get("stageId") or "")
        fast = bool(job.get("fast"))
        item = self.store.get(barcode)
        item_mode = str((item or {}).get("stage_mode") or "").strip().lower()
        requested_mode = (
            item_mode
            if item_mode in ("wash_heal", "wash", "heal", "clean", "light", "legacy")
            else STAGE_MODE
        )
        glass_mode = bool((item or {}).get("glass"))
        transparent_mode = bool((item or {}).get("transparent"))
        requested_before = requested_mode
        # Transparent items must never go through a cut-out; heal keeps the real
        # paper and only repairs anomalies (cloning), so route them to heal.
        if transparent_mode and requested_mode in ("wash_heal", "wash", "clean"):
            requested_mode = "heal"
        transparent_routed = (
            transparent_mode
            and requested_mode == "heal"
            and requested_before in ("wash_heal", "wash", "clean")
        )
        if not source.is_file() or not stage_id:
            raise ValueError("missing source frame or stage id")

        started_iso = now()
        checkpoints.record(
            "stage.start",
            part=barcode,
            frame_id=frame_id,
            stage_id=stage_id,
            level="info",
            message="Staging in " + requested_mode + " mode" + (" (transparent → heal)" if transparent_routed else ""),
            data={
                "mode": requested_mode,
                "glass": glass_mode,
                "transparent": transparent_mode,
                "fast": fast,
                "operatorMessage": str(job.get("operatorMessage") or ""),
                "retakeHints": job.get("retakeHints") or {},
            },
        )
        self.store.update_frame(
            barcode,
            frame_id,
            stage={
                "status": "running",
                "id": stage_id,
                "startedAt": started_iso,
                "requestedMode": requested_mode,
                "fallback": False,
                "fast": fast,
            },
        )
        out = render_to_dir(
            source,
            self.cleanup_root / stage_id,
            mode=requested_mode,
            glass=glass_mode,
            fast=fast,
            barcode=barcode,
            frame_id=frame_id,
            stage_id=stage_id,
            started_iso=started_iso,
            hints=job.get("retakeHints") or None,
            original_source=Path(job["originalPath"])
            if job.get("originalPath")
            else None,
            item_meta=self._item_meta_for(barcode, item),
        )
        self.store.update_frame(barcode, frame_id, stage=out["stage"])
        data = out.get("data") or {}
        metrics = data.get("metrics") or {}
        rule = data.get("rule") or {}
        hard = data.get("hard_gate") or {}
        actual_mode = str(data.get("mode") or out["stage"].get("mode") or "")
        requested_actual = str(data.get("requestedMode") or requested_mode)
        fallback_reason = str(data.get("fallbackReason") or "")
        level = "ok"
        if hard.get("fail") or str(rule.get("verdict") or "pass") != "pass":
            level = "error"
        elif fallback_reason or actual_mode != requested_actual:
            level = "warn"
        try:
            coverage = float(metrics.get("object_mask_coverage") or 0.0) * 100.0
            changed = float(metrics.get("changed_fraction") or 0.0) * 100.0
        except (TypeError, ValueError):
            coverage = 0.0
            changed = 0.0
        checkpoints.record(
            "stage.done",
            part=barcode,
            frame_id=frame_id,
            stage_id=stage_id,
            level=level,
            message=(
                f"{requested_actual} → {actual_mode}"
                + (f" (fallback: {fallback_reason})" if fallback_reason else "")
                + f" · mask {coverage:.0f}% · changed {changed:.0f}%"
            ),
            data={
                "mode": actual_mode,
                "requestedMode": requested_actual,
                "fallbackReason": fallback_reason,
                "maskSource": data.get("mask_source"),
                "rule": rule.get("verdict"),
                "checks": rule.get("checks"),
                "hardGate": hard,
                "objectMaskCoverage": metrics.get("object_mask_coverage"),
                "changedFraction": metrics.get("changed_fraction"),
                "productDeltaMax": metrics.get("product_delta_max"),
                "backgroundP90": metrics.get("background_p90"),
                "backgroundL": metrics.get("background_l"),
                "productL": metrics.get("product_l"),
                "productContrast": metrics.get("product_contrast"),
                "highlightClip": metrics.get("highlight_clip_fraction"),
                "timings": data.get("timings"),
            },
        )
        if self.learning is not None:
            try:
                self.learning.on_stage_done(barcode, frame_id, self.store)
            except Exception as exc:  # learning must never break staging
                print(f"[learning] stage sample failed {barcode} {frame_id}: {exc}", flush=True)
        print(
            f"[stage] {barcode} {frame_id} mode={out['stage']['mode']} "
            f"fast={fast} stage_ms={out['stage']['stageMs']} "
            f"write_ms={out['stage']['writeMs']}",
            flush=True,
        )


def new_stage_id(barcode: str, frame_id: str) -> str:
    return f"{safe_slug(barcode)}-{barcode_hash(barcode)}-{frame_id}"
