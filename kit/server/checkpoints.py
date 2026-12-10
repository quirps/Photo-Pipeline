"""Structured, append-only checkpoint log for every pipeline decision.

Every meaningful step (upload, staging start, mask/model outcome, rule gate,
decisions, restage, retake, relay, publish, revert) is recorded here with a
monotonic id and a UTC timestamp. The developer Status page streams it; nothing
about it affects processing.

Design goals:
  * O(1) append under a lock, safe from worker threads;
  * cheap incremental reads by ``since`` id for polling;
  * bounded memory (last N events) and a size cap on disk;
  * never raise into the pipeline (a logging bug must not break staging).
"""

from __future__ import annotations

import json
import os
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_MEMORY_EVENTS = 6000
MAX_FILE_BYTES = 8 * 1024 * 1024
LEVELS = {"info", "ok", "warn", "error", "decision", "ai"}

_lock = threading.Lock()
_path: Path | None = None
_seq = 0
_events: deque[dict[str, Any]] = deque(maxlen=MAX_MEMORY_EVENTS)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def configure(path: str | Path) -> None:
    """Point the log at a file and recover the last id so ids stay monotonic."""
    global _path, _seq
    with _lock:
        _path = Path(path).resolve()
        _path.parent.mkdir(parents=True, exist_ok=True)
        _seq = _load_last_id(_path)
        _events.clear()
        for event in _tail_events(_path, MAX_MEMORY_EVENTS):
            _events.append(event)


def _load_last_id(path: Path) -> int:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            window = min(size, 256 * 1024)
            handle.seek(size - window)
            tail = handle.read().decode("utf-8", "ignore")
    except OSError:
        return 0
    for line in reversed(tail.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            return int(json.loads(line).get("id") or 0)
        except (ValueError, TypeError):
            continue
    return 0


def _tail_events(path: Path, limit: int) -> list[dict[str, Any]]:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            window = min(size, 512 * 1024)
            handle.seek(size - window)
            lines = handle.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("id"):
            out.append(event)
    return out


def _rotate(handle_path: Path) -> None:
    try:
        if handle_path.stat().st_size >= MAX_FILE_BYTES:
            backup = handle_path.with_suffix(handle_path.suffix + ".1")
            os.replace(handle_path, backup)
    except OSError:
        pass


def record(
    event: str,
    *,
    part: str = "",
    frame_id: str = "",
    stage_id: str = "",
    level: str = "info",
    code: str = "",
    message: str = "",
    data: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Append one checkpoint. Returns the stored record (or None if unconfigured)."""
    global _seq
    try:
        with _lock:
            if _path is None:
                return None
            _seq += 1
            item = {
                "id": _seq,
                "ts": _now(),
                "part": str(part or ""),
                "frameId": str(frame_id or ""),
                "stageId": str(stage_id or ""),
                "level": level if level in LEVELS else "info",
                "event": str(event or ""),
                "code": str(code or ""),
                "message": str(message or ""),
                "data": data or {},
            }
            _events.append(item)
            try:
                _rotate(_path)
                with _path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(item, ensure_ascii=False) + "\n")
            except OSError:
                pass
            return item
    except Exception:  # noqa: BLE001 - logging must never break processing
        return None


def _matches(item: dict[str, Any], part: str | None, frame: str | None) -> bool:
    if part and str(item.get("part") or "").lower() != str(part).lower():
        return False
    if frame and str(item.get("frameId") or "") != str(frame):
        return False
    return True


def query(
    since: int = 0,
    *,
    part: str | None = None,
    frame: str | None = None,
    limit: int = 500,
) -> dict[str, Any]:
    """Return events with id > ``since`` filtered by part/frame (bounded)."""
    try:
        since = int(since)
    except (TypeError, ValueError):
        since = 0
    limit = max(1, min(2000, int(limit)))
    with _lock:
        snapshot = list(_events)
        cursor = _seq
    out = [item for item in snapshot if int(item.get("id") or 0) > since and _matches(item, part, frame)]
    if len(out) > limit:
        out = out[-limit:]
    return {"events": out, "cursor": cursor, "count": len(out)}


def summary() -> dict[str, Any]:
    """Per-part / per-frame rollup for the Status item cards."""
    with _lock:
        snapshot = list(_events)
        cursor = _seq
    parts: dict[str, dict[str, Any]] = {}
    for item in snapshot:
        key = str(item.get("part") or "")
        if not key:
            continue
        entry = parts.setdefault(
            key,
            {"part": key, "count": 0, "last": item, "frames": {}},
        )
        entry["count"] += 1
        entry["last"] = item
        frame = str(item.get("frameId") or "")
        if frame:
            frame_entry = entry["frames"].setdefault(
                frame,
                {"frameId": frame, "count": 0, "last": item},
            )
            frame_entry["count"] += 1
            frame_entry["last"] = item
    items = []
    for entry in parts.values():
        items.append(
            {
                "part": entry["part"],
                "count": entry["count"],
                "last": entry["last"],
                "frames": list(entry["frames"].values()),
            }
        )
    items.sort(key=lambda e: int((e["last"] or {}).get("id") or 0), reverse=True)
    return {"items": items, "cursor": cursor}
