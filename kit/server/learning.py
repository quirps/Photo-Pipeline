"""Capture + post-processing feedback store.

One append-only event log, one latest snapshot per frame, and a small
aggregate.  Everything is local JSON/JSONL so it can be exported and trained
on later.  The store is intentionally dependency-free.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
FEEDBACK_DEDUPE_SECONDS = 120


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_part(part: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(part or "").strip())[:80] or "unknown"
    digest = hashlib.sha1(str(part or "").encode("utf-8")).hexdigest()[:8]
    return f"{cleaned}_{digest}"


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def _append_jsonl(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _read_jsonl(path: Path, limit: int = 0) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    lines: list[str] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    lines.append(line)
    except OSError:
        return []
    if limit and len(lines) > limit:
        lines = lines[-limit:]
    events: list[dict[str, Any]] = []
    for line in lines:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    return events


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(entry) for entry in value if str(entry or "").strip()]


class LearningStore:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.feedback_path = root / "feedback.jsonl"
        self.samples_path = root / "samples.jsonl"
        self.aggregate_path = root / "aggregate.json"
        self.reverts_path = root / "reverts.jsonl"
        self.reverts_aggregate_path = root / "reverts.json"
        self.slots_dir = root / "slots"
        self.samples_dir = root / "samples"
        self.slots_dir.mkdir(parents=True, exist_ok=True)
        self.samples_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._seen: dict[str, float] = {}
        self._latest: dict[str, dict[str, Any]] = {}
        self.aggregate = self._empty_aggregate()
        self.reverts_aggregate: dict[str, Any] = self._empty_reverts_aggregate()
        self._load_latest()
        self._rebuild_aggregate()
        self._rebuild_reverts()
        self._load_seen()

    # ------------------------------------------------------------------
    # storage helpers
    # ------------------------------------------------------------------
    def _empty_aggregate(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "updatedAt": _now(),
            "overall": {
                "samples": 0,
                "accepted": 0,
                "rejected": 0,
                "staged": 0,
                "superseded": 0,
                "pending": 0,
                "negative": 0,
                "feedback": 0,
            },
            "byPart": {},
            "byPreset": {},
            "feedback": {},
        }

    def _empty_reverts_aggregate(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "updatedAt": _now(),
            "count": 0,
            "byMode": {},
            "byGlass": {},
            "byRule": {},
            "byPreset": {},
            "byCoverageBucket": {},
            "byPart": {},
            "insights": [],
        }

    def _sample_path(self, part: str, frame_id: str) -> Path:
        return self.samples_dir / _safe_part(part) / f"{_safe_part(frame_id)}.json"

    def _slot_path(self, part: str) -> Path:
        return self.slots_dir / f"{_safe_part(part)}.json"

    def _load_latest(self) -> None:
        for path in self.samples_dir.rglob("*.json"):
            try:
                sample = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(sample, dict):
                continue
            part = str(sample.get("part") or "")
            frame = str(sample.get("frameId") or "")
            if part and frame:
                self._latest[self._key(part, frame)] = sample

    def _load_seen(self) -> None:
        now = time.monotonic()
        for event in _read_jsonl(self.feedback_path, limit=5000):
            fingerprint = str(event.get("fingerprint") or "")
            if fingerprint:
                self._seen[fingerprint] = now

    def _rebuild_aggregate(self) -> None:
        aggregate = self._empty_aggregate()
        for sample in self._latest.values():
            self._apply_aggregate(aggregate, sample, 1)
        self.aggregate = aggregate
        _atomic_json(self.aggregate_path, self.aggregate)

    # ------------------------------------------------------------------
    # revert-to-original learning
    # ------------------------------------------------------------------
    def _revert_record(
        self, part: str, frame_id: str, store: Any, extra: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """A rich record of one manual revert, joined with the stage sample.

        Captures the pipeline context that was rejected (stage mode, rule,
        coverage/background metrics, glass flag, capture preset/settings) plus
        the operator's match/position, so we can learn which washes to avoid.
        """
        extra = extra or {}
        sample = self._build_sample(part, frame_id, store)
        if sample is None:
            return None
        stage = sample.get("stage") or {}
        metrics = stage.get("metrics") or {}
        part_meta = sample.get("partMeta") or {}
        stage_id = str(stage.get("id") or "")
        coverage = metrics.get("object_mask_coverage")
        if coverage is None:
            coverage = metrics.get("product_coverage")
        return {
            "schemaVersion": SCHEMA_VERSION,
            "kind": "revert-original",
            "key": f"{part}|{frame_id}|{stage_id}",
            "part": sample.get("part") or part,
            "partNumber": sample.get("partNumber") or "",
            "frameId": sample.get("frameId") or frame_id,
            "order": sample.get("order"),
            "slotIndex": extra.get("slotIndex"),
            "stageId": stage_id,
            "stageMode": str(stage.get("mode") or part_meta.get("stageMode") or ""),
            "requestedMode": str(stage.get("requestedMode") or ""),
            "stageRule": (stage.get("rule") or {}).get("verdict"),
            "glass": bool(part_meta.get("glass")),
            "coverage": coverage,
            "changedFraction": metrics.get("changed_fraction"),
            "backgroundLevel": metrics.get("background_level"),
            "lightnessBefore": metrics.get("lightness_before_mean"),
            "lightnessAfter": metrics.get("lightness_after_mean"),
            "preset": (sample.get("preset") or {}).get("label"),
            "settings": sample.get("settings") or {},
            "captureReceivedAt": sample.get("received"),
            "matchDistance": extra.get("matchDistance"),
            "source": extra.get("source") or "company-ui",
            "reason": "operator restored the un-background-removed original",
            "receivedAt": _now(),
        }

    def _rebuild_reverts(self) -> None:
        events = _read_jsonl(self.reverts_path, limit=50000)
        agg = self._empty_reverts_aggregate()
        agg["count"] = len(events)

        def bump(bucket: dict[str, int], key: str) -> None:
            bucket[key] = _as_int(bucket.get(key)) + 1

        for event in events:
            bump(agg["byMode"], str(event.get("stageMode") or "unknown"))
            bump(agg["byGlass"], "glass" if event.get("glass") else "normal")
            bump(agg["byRule"], str(event.get("stageRule") or "unknown"))
            bump(agg["byPreset"], str(event.get("preset") or "custom"))
            bump(agg["byPart"], str(event.get("part") or "unknown"))
            coverage = event.get("coverage")
            try:
                value = float(coverage) if coverage is not None else 0.0
            except (TypeError, ValueError):
                value = 0.0
            if value < 0.15:
                bucket = "0-15%"
            elif value < 0.30:
                bucket = "15-30%"
            elif value < 0.50:
                bucket = "30-50%"
            else:
                bucket = "50%+"
            bump(agg["byCoverageBucket"], bucket)

        # Plain-language insight for the dominant rejected mode.
        if events:
            modes = sorted(agg["byMode"].items(), key=lambda kv: kv[1], reverse=True)
            top_mode, top_count = modes[0]
            agg["insights"].append(
                f"{top_count} of {len(events)} reverts were on '{top_mode}' stage mode; "
                "prefer the original or a gentler mode for similar product."
            )
            if agg["byGlass"].get("glass"):
                agg["insights"].append(
                    f"{agg['byGlass']['glass']} revert(s) on glass parts (strong margins recommended)."
                )
        agg["updatedAt"] = _now()
        self.reverts_aggregate = agg
        _atomic_json(self.reverts_aggregate_path, agg)

    def record_revert(
        self, part: str, frame_id: str, store: Any, extra: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        part = str(part or "").strip()
        frame_id = str(frame_id or "").strip()
        if not part or not frame_id:
            return None
        with self.lock:
            record = self._revert_record(part, frame_id, store, extra)
            if record is None:
                return None
            existing = {str(e.get("key") or "") for e in _read_jsonl(self.reverts_path, limit=50000)}
            if record["key"] not in existing:
                _append_jsonl(self.reverts_path, record)
            # Remember the decision on the frame so re-staging/pushing keeps it.
            store.update_frame(part, frame_id, useOriginal=True)
            self._rebuild_reverts()
            sample = self._build_sample(part, frame_id, store)
            if sample is not None:
                self._commit_sample(sample, "revert")
            return record

    def backfill_reverts(self, store: Any) -> int:
        """Import reverts that happened before this learning schema existed.

        Scans every frame already flagged (feedback kind ``revert-original`` or
        ``useOriginal``) and writes the rich revert records, marking the frames.
        """
        added = 0
        with self.lock:
            snapshot = store.snapshot() if hasattr(store, "snapshot") else {}
            items = (snapshot or {}).get("items") or {}
            existing = {str(e.get("key") or "") for e in _read_jsonl(self.reverts_path, limit=50000)}
            for barcode, item in items.items():
                for frame in item.get("frames") or []:
                    kinds = frame.get("feedbackKinds") or {}
                    if not (kinds.get("revert-original") or frame.get("useOriginal")):
                        continue
                    frame_id = str(frame.get("frameId") or "")
                    record = self._revert_record(barcode, frame_id, store, {"source": "backfill"})
                    if record and record["key"] not in existing:
                        _append_jsonl(self.reverts_path, record)
                        existing.add(record["key"])
                        added += 1
                    if record and not frame.get("useOriginal"):
                        store.update_frame(barcode, frame_id, useOriginal=True)
            if added:
                self._rebuild_reverts()
        return added

    def reverts_summary(self) -> dict[str, Any]:
        with self.lock:
            events = _read_jsonl(self.reverts_path, limit=50000)
        return {
            "aggregate": self.reverts_aggregate,
            "recent": events[-50:],
            "count": len(events),
        }

    @staticmethod
    def _key(part: str, frame_id: str) -> str:
        return f"{part}|{frame_id}"

    # ------------------------------------------------------------------
    # public ingestion
    # ------------------------------------------------------------------
    def record_capture_context(self, part: str, frame_id: str, context: Any, store: Any) -> dict[str, Any] | None:
        part = str(part or "").strip()
        frame_id = str(frame_id or "").strip()
        if not part or not frame_id:
            return None
        parsed = _as_dict(context)
        if not parsed and isinstance(context, str) and context.strip():
            parsed = {"raw": context}
        if not parsed:
            return None
        parsed["schemaVersion"] = parsed.get("schemaVersion") or SCHEMA_VERSION
        parsed["receivedAt"] = _now()
        with self.lock:
            store.update_frame(part, frame_id, capture=parsed)
            sample = self._build_sample(part, frame_id, store)
            if sample is None:
                return parsed
            self._commit_sample(sample, "capture")
        return parsed

    def record_feedback(self, payload: dict[str, Any], store: Any) -> dict[str, Any]:
        body = payload or {}
        part = str(body.get("part") or body.get("barcode") or "").strip()
        slot_index = _as_int(body.get("slotIndex") or body.get("slot") or body.get("photoIndex"))
        order = _string_list(body.get("orderSnapshot"))
        frame_id = str(body.get("frameId") or "").strip()
        if not frame_id and slot_index > 0 and slot_index <= len(order):
            frame_id = order[slot_index - 1]
        text = str(body.get("text") or "").strip()
        kind = str(body.get("kind") or "other").strip().lower() or "other"
        severity = str(body.get("severity") or "warn").strip().lower() or "warn"
        captured_at = str(body.get("capturedAt") or _now())
        image_hash = str(body.get("imageHash") or "")
        fingerprint = "|".join(
            [
                part,
                frame_id,
                str(slot_index),
                kind,
                image_hash,
                text[:160],
            ]
        )
        now_monotonic = time.monotonic()
        with self.lock:
            last = self._seen.get(fingerprint, 0.0)
            if last and now_monotonic - last < FEEDBACK_DEDUPE_SECONDS:
                return {
                    "ok": True,
                    "duplicate": True,
                    "fingerprint": fingerprint,
                }
            self._seen[fingerprint] = now_monotonic
            # keep the in-memory dedupe table bounded
            if len(self._seen) > 20000:
                cutoff = now_monotonic - FEEDBACK_DEDUPE_SECONDS
                self._seen = {key: value for key, value in self._seen.items() if value >= cutoff}

            stage_id = str(body.get("stageId") or "").strip()
            if not stage_id and part and frame_id:
                item = store.get(part)
                if item is not None:
                    frame = next(
                        (entry for entry in item.get("frames", []) if entry.get("frameId") == frame_id),
                        None,
                    )
                    if frame is not None:
                        stage = frame.get("stage") if isinstance(frame.get("stage"), dict) else {}
                        stage_id = str(stage.get("id") or "")
            event = {
                "id": str(uuid.uuid4()),
                "schemaVersion": SCHEMA_VERSION,
                "fingerprint": fingerprint,
                "receivedAt": _now(),
                "capturedAt": captured_at,
                "part": part,
                "frameId": frame_id,
                "slotIndex": slot_index,
                "orderSnapshot": order,
                "stageId": stage_id,
                "imageHash": image_hash,
                "text": text,
                "kind": kind,
                "severity": severity,
                "source": str(body.get("source") or "company-ui"),
                "pageUrl": str(body.get("pageUrl") or ""),
                "autoFix": body.get("autoFix") if isinstance(body.get("autoFix"), dict) else None,
                "match": body.get("match") if isinstance(body.get("match"), dict) else None,
            }
            _append_jsonl(self.feedback_path, event)
            if part and frame_id:
                self._attach_feedback(part, frame_id, event, store)
                sample = self._build_sample(part, frame_id, store)
                if sample is not None:
                    self._commit_sample(sample, "feedback")
                if kind == "revert-original":
                    auto_fix = event.get("autoFix") if isinstance(event.get("autoFix"), dict) else {}
                    self.record_revert(
                        part,
                        frame_id,
                        store,
                        {
                            "slotIndex": slot_index,
                            "matchDistance": auto_fix.get("matchDistance"),
                            "source": event.get("source"),
                        },
                    )
            return {"ok": True, "duplicate": False, "event": event}

    def set_slot_order(self, part: str, payload: dict[str, Any]) -> dict[str, Any]:
        part = str(part or "").strip()
        order = _string_list((payload or {}).get("order"))
        slots = (payload or {}).get("slots")
        if not isinstance(slots, list):
            slots = []
        now = _now()
        previous = self.get_slot_order(part)
        version = int(previous.get("version") or 0) + 1
        record = {
            "schemaVersion": SCHEMA_VERSION,
            "part": part,
            "order": order,
            "slots": slots,
            "version": version,
            "updatedAt": now,
            "previousOrder": previous.get("order") or [],
        }
        with self.lock:
            _atomic_json(self._slot_path(part), record)
        return record

    def get_slot_order(self, part: str) -> dict[str, Any]:
        part = str(part or "").strip()
        path = self._slot_path(part)
        if not path.is_file():
            return {"part": part, "order": [], "slots": [], "version": 0, "updatedAt": None}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"part": part, "order": [], "slots": [], "version": 0, "updatedAt": None}
        return value if isinstance(value, dict) else {"part": part, "order": [], "slots": [], "version": 0, "updatedAt": None}

    def on_stage_done(self, part: str, frame_id: str, store: Any) -> dict[str, Any] | None:
        with self.lock:
            sample = self._build_sample(part, frame_id, store)
            if sample is None:
                return None
            self._commit_sample(sample, "stage")
            return sample

    def on_decision(self, part: str, frame_id: str, decision: str, store: Any) -> dict[str, Any] | None:
        with self.lock:
            sample = self._build_sample(part, frame_id, store)
            if sample is None:
                return None
            sample["lastDecision"] = decision
            self._commit_sample(sample, "decision")
            return sample

    # ------------------------------------------------------------------
    # sample / aggregate
    # ------------------------------------------------------------------
    def _attach_feedback(self, part: str, frame_id: str, event: dict[str, Any], store: Any) -> None:
        item = store.get(part)
        if item is None:
            return
        frame = next((entry for entry in item.get("frames", []) if entry.get("frameId") == frame_id), None)
        if frame is None:
            return
        feedback = frame.get("feedback")
        if not isinstance(feedback, list):
            feedback = []
        feedback.append(
            {
                "kind": event.get("kind"),
                "severity": event.get("severity"),
                "text": event.get("text"),
                "slotIndex": event.get("slotIndex"),
                "frameId": event.get("frameId"),
                "stageId": event.get("stageId"),
                "imageHash": event.get("imageHash"),
                "capturedAt": event.get("capturedAt"),
                "receivedAt": event.get("receivedAt"),
                "autoFix": event.get("autoFix"),
            }
        )
        feedback = feedback[-30:]
        kinds = frame.get("feedbackKinds")
        if not isinstance(kinds, dict):
            kinds = {}
        kind = str(event.get("kind") or "other")
        kinds[kind] = _as_int(kinds.get(kind)) + 1
        store.update_frame(
            part,
            frame_id,
            feedback=feedback,
            feedbackKinds=kinds,
            lastFeedbackAt=event.get("receivedAt"),
        )

    def _build_sample(self, part: str, frame_id: str, store: Any) -> dict[str, Any] | None:
        item = store.get(part)
        if item is None:
            return None
        frame = next((entry for entry in item.get("frames", []) if entry.get("frameId") == frame_id), None)
        if frame is None:
            return None
        capture = _as_dict(frame.get("capture"))
        settings = _as_dict(capture.get("settings"))
        stage = frame.get("stage") if isinstance(frame.get("stage"), dict) else {}
        rule = stage.get("rule") if isinstance(stage.get("rule"), dict) else {}
        feedback = frame.get("feedback") if isinstance(frame.get("feedback"), list) else []
        feedback_kinds = frame.get("feedbackKinds") if isinstance(frame.get("feedbackKinds"), dict) else {}
        negative = sum(
            _as_int(count)
            for kind, count in feedback_kinds.items()
            if str(kind) not in ("ok", "info", "none", "auto-fix")
        )
        if frame.get("supersededBy"):
            outcome = "superseded"
        elif frame.get("decision") == "approved":
            outcome = "accepted"
        elif frame.get("decision") == "rejected":
            outcome = "rejected"
        elif stage.get("status") == "done" and rule.get("verdict") == "pass":
            outcome = "staged"
        else:
            outcome = "pending"
        raw = capture.get("raw") if isinstance(capture.get("raw"), dict) else {}
        focus_d = _as_float(settings.get("focusDiopters"))
        ev_value = _as_float(settings.get("evValue"))
        zoom = _as_float(settings.get("zoom"))
        actual_focus = _as_float(raw.get("lensFocusDistance"))
        exposure_ns = _as_int(raw.get("exposureTimeNs"))
        iso = _as_int(raw.get("sensorSensitivity"))
        return {
            "schemaVersion": SCHEMA_VERSION,
            "part": item.get("barcode") or part,
            "partNumber": item.get("partNumber") or "",
            "frameId": frame.get("frameId"),
            "order": frame.get("order"),
            "created": frame.get("created"),
            "received": frame.get("received"),
            "capture": capture,
            "settings": settings,
            "raw": raw,
            "normalized": {
                "requestedFocusDiopters": focus_d,
                "focusCm": (100.0 / focus_d) if focus_d and focus_d > 0 else None,
                "actualFocusDiopters": actual_focus,
                "actualFocusCm": (100.0 / actual_focus) if actual_focus and actual_focus > 0 else None,
                "evValue": ev_value,
                "zoom": zoom,
                "aeLock": bool(settings.get("aeLock")),
                "wbLock": bool(settings.get("wbLock")),
                "torch": bool(settings.get("torch")),
                "exposureTimeNs": exposure_ns,
                "iso": iso,
                "exposureProduct": (exposure_ns * iso) if exposure_ns and iso else None,
                "afState": raw.get("afStateName") or raw.get("afState"),
                "aeState": raw.get("aeStateName") or raw.get("aeState"),
                "awbState": raw.get("awbStateName") or raw.get("awbState"),
                "colorGains": raw.get("colorCorrectionGains"),
            },
            "framing": capture.get("framing") if isinstance(capture.get("framing"), dict) else {},
            "device": capture.get("device") if isinstance(capture.get("device"), dict) else {},
            "camera": capture.get("camera") if isinstance(capture.get("camera"), dict) else {},
            "preset": capture.get("preset") if isinstance(capture.get("preset"), dict) else {},
            "overrides": capture.get("overrides") if isinstance(capture.get("overrides"), list) else [],
            "sharpness": frame.get("sharpness"),
            "verdict": frame.get("verdict"),
            "focus": frame.get("focus"),
            "stage": stage,
            "decision": frame.get("decision"),
            "note": frame.get("note"),
            "supersededBy": frame.get("supersededBy"),
            "lastFeedbackAt": frame.get("lastFeedbackAt"),
            "feedback": feedback,
            "feedbackKinds": feedback_kinds,
            "negativeFeedback": negative,
            "outcome": outcome,
            "partMeta": {
                "title": item.get("title") or "",
                "referenceUrl": item.get("referenceUrl") or "",
                "glass": bool(item.get("glass")),
                "stageMode": item.get("stage_mode") or "",
            },
            "updatedAt": _now(),
        }

    def _preset_key(self, sample: dict[str, Any]) -> str:
        settings = sample.get("settings") or {}
        device = sample.get("device") or {}
        payload = {
            "model": device.get("model"),
            "cameraId": sample.get("camera", {}).get("id"),
            "zoom": settings.get("zoom"),
            "focusDiopters": settings.get("focusDiopters"),
            "evValue": settings.get("evValue"),
            "aeLock": settings.get("aeLock"),
            "wbLock": settings.get("wbLock"),
            "torch": settings.get("torch"),
        }
        return hashlib.sha1(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def _apply_aggregate(self, aggregate: dict[str, Any], sample: dict[str, Any], sign: int) -> None:
        overall = aggregate["overall"]
        overall["samples"] = max(0, _as_int(overall.get("samples")) + sign)
        outcome = str(sample.get("outcome") or "pending")
        if outcome in ("accepted", "rejected", "staged", "superseded", "pending"):
            overall[outcome] = max(0, _as_int(overall.get(outcome)) + sign)
        negative = _as_int(sample.get("negativeFeedback"))
        overall["negative"] = max(0, _as_int(overall.get("negative")) + negative * sign)
        feedback = sample.get("feedbackKinds") if isinstance(sample.get("feedbackKinds"), dict) else {}
        feedback_total = sum(_as_int(value) for value in feedback.values())
        overall["feedback"] = max(0, _as_int(overall.get("feedback")) + feedback_total * sign)
        for kind, count in feedback.items():
            key = str(kind or "other")
            bucket = aggregate["feedback"].setdefault(key, {"count": 0, "negative": 0})
            bucket["count"] = max(0, _as_int(bucket.get("count")) + _as_int(count) * sign)
            if key not in ("ok", "info", "none", "auto-fix"):
                bucket["negative"] = max(0, _as_int(bucket.get("negative")) + _as_int(count) * sign)

        part = str(sample.get("part") or "")
        part_entry = aggregate["byPart"].setdefault(
            part,
            {
                "samples": 0,
                "accepted": 0,
                "rejected": 0,
                "staged": 0,
                "superseded": 0,
                "pending": 0,
                "negative": 0,
                "feedback": {},
                "lastCapture": None,
                "lastFeedbackAt": None,
                "bestCapture": None,
            },
        )
        part_entry["samples"] = max(0, _as_int(part_entry.get("samples")) + sign)
        if outcome in ("accepted", "rejected", "staged", "superseded", "pending"):
            part_entry[outcome] = max(0, _as_int(part_entry.get(outcome)) + sign)
        part_entry["negative"] = max(0, _as_int(part_entry.get("negative")) + negative * sign)
        for kind, count in feedback.items():
            key = str(kind or "other")
            part_entry["feedback"][key] = max(
                0, _as_int(part_entry["feedback"].get(key)) + _as_int(count) * sign
            )
        if sign > 0:
            if sample.get("capture"):
                part_entry["lastCapture"] = sample.get("capture")
            if sample.get("lastFeedbackAt"):
                part_entry["lastFeedbackAt"] = sample.get("lastFeedbackAt")
            if outcome in ("accepted", "staged") and negative == 0 and sample.get("settings"):
                part_entry["bestCapture"] = sample.get("capture")

        preset_key = self._preset_key(sample)
        preset_entry = aggregate["byPreset"].setdefault(
            preset_key,
            {
                "samples": 0,
                "accepted": 0,
                "rejected": 0,
                "staged": 0,
                "superseded": 0,
                "pending": 0,
                "negative": 0,
                "settings": sample.get("settings") or {},
                "device": sample.get("device") or {},
                "lastPart": part,
                "outcomes": {},
            },
        )
        preset_entry["samples"] = max(0, _as_int(preset_entry.get("samples")) + sign)
        if outcome in ("accepted", "rejected", "staged", "superseded", "pending"):
            preset_entry[outcome] = max(0, _as_int(preset_entry.get(outcome)) + sign)
        preset_entry["negative"] = max(0, _as_int(preset_entry.get("negative")) + negative * sign)
        preset_entry["outcomes"][outcome] = max(
            0, _as_int(preset_entry["outcomes"].get(outcome)) + sign
        )
        if sign > 0:
            preset_entry["lastPart"] = part
        aggregate["updatedAt"] = _now()

    def _commit_sample(self, sample: dict[str, Any], event: str) -> None:
        part = str(sample.get("part") or "")
        frame_id = str(sample.get("frameId") or "")
        if not part or not frame_id:
            return
        key = self._key(part, frame_id)
        previous = self._latest.get(key)
        if previous is not None:
            self._apply_aggregate(self.aggregate, previous, -1)
        self._apply_aggregate(self.aggregate, sample, 1)
        self._latest[key] = sample
        _atomic_json(self._sample_path(part, frame_id), sample)
        _append_jsonl(self.samples_path, {"event": event, **sample})
        _atomic_json(self.aggregate_path, self.aggregate)

    # ------------------------------------------------------------------
    # reads / export
    # ------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        with self.lock:
            return {
                "schemaVersion": SCHEMA_VERSION,
                "samples": len(self._latest),
                "feedbackEvents": len(_read_jsonl(self.feedback_path)),
                "reverts": self.reverts_aggregate,
                "aggregate": self.aggregate,
                "paths": {
                    "samples": str(self.samples_path),
                    "feedback": str(self.feedback_path),
                    "aggregate": str(self.aggregate_path),
                    "reverts": str(self.reverts_aggregate_path),
                },
            }

    def feedback_events(self, part: str = "", limit: int = 200) -> list[dict[str, Any]]:
        events = _read_jsonl(self.feedback_path)
        if part:
            events = [event for event in events if str(event.get("part") or "") == part]
        if limit > 0:
            events = events[-limit:]
        return events

    def samples(self, limit: int = 0) -> list[dict[str, Any]]:
        with self.lock:
            values = list(self._latest.values())
        values.sort(key=lambda entry: str(entry.get("updatedAt") or ""))
        if limit > 0:
            values = values[-limit:]
        return values

    def refresh(self) -> None:
        with self.lock:
            self._load_latest()
            self._rebuild_aggregate()

