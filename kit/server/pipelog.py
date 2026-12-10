"""Structured, rotating pipeline log + request correlation.

Every stage (main server, phone relay, stage service, extension) can append
one-line JSON records to a single log so a failure can be traced end to end.
Records carry a ``reqId`` derived from the ``X-Pipeline-Request`` header (or a
generated id) so a client action and the server work it triggered share a key.

No third-party deps; safe to import from the server, tools and stage service.
"""

from __future__ import annotations

import contextvars
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

REQ_ID: contextvars.ContextVar[str] = contextvars.ContextVar("pp_req_id", default="")
_LOCK = threading.Lock()
_LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40, "critical": 50}
MAX_BYTES = int(os.environ.get("PIPELINE_LOG_MAX_BYTES", "5000000"))
BACKUPS = max(1, int(os.environ.get("PIPELINE_LOG_BACKUPS", "3")))


def set_req_id(value: str | None) -> str:
    rid = str(value or "").strip()[:80]
    REQ_ID.set(rid)
    return rid


def get_req_id() -> str:
    return REQ_ID.get() or ""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PipelineLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _rotate_locked(self) -> None:
        try:
            if not self.path.is_file() or self.path.stat().st_size <= MAX_BYTES:
                return
            for index in range(BACKUPS - 1, 0, -1):
                src = self.path.with_name(f"{self.path.name}.{index}")
                dst = self.path.with_name(f"{self.path.name}.{index + 1}")
                if src.is_file():
                    os.replace(src, dst)
            os.replace(self.path, self.path.with_name(f"{self.path.name}.1"))
        except OSError:
            pass

    def log(self, stage: str, event: str, level: str = "info", **fields: Any) -> dict[str, Any]:
        level = str(level or "info").lower()
        if level not in _LEVELS:
            level = "info"
        record: dict[str, Any] = {
            "ts": now_iso(),
            "level": level,
            "stage": str(stage or "app"),
            "event": str(event or "event"),
            "reqId": get_req_id(),
            "pid": os.getpid(),
            "thread": threading.current_thread().name,
        }
        for key, value in fields.items():
            if key in record:
                record["_" + key] = value
            else:
                record[key] = value
        line = json.dumps(record, default=str, ensure_ascii=False)
        with _LOCK:
            self._rotate_locked()
            try:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError:
                pass
        return record

    def _lines(self) -> list[str]:
        lines: list[str] = []
        # Include rotated files oldest -> newest so tail() sees continuity.
        for index in range(BACKUPS, 0, -1):
            rotated = self.path.with_name(f"{self.path.name}.{index}")
            if rotated.is_file():
                try:
                    lines.extend(rotated.read_text(encoding="utf-8", errors="ignore").splitlines())
                except OSError:
                    pass
        if self.path.is_file():
            try:
                lines.extend(self.path.read_text(encoding="utf-8", errors="ignore").splitlines())
            except OSError:
                pass
        return lines

    def tail(
        self,
        limit: int = 200,
        min_level: str = "",
        stage: str = "",
        barcode: str = "",
        since: str = "",
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 5000))
        threshold = _LEVELS.get(str(min_level or "").lower(), 0)
        want_stage = str(stage or "").strip().lower()
        want_barcode = str(barcode or "").strip()
        out: list[dict[str, Any]] = []
        for line in reversed(self._lines()):
            if len(out) >= limit:
                break
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if threshold and _LEVELS.get(str(record.get("level")), 0) < threshold:
                continue
            if want_stage and str(record.get("stage") or "").lower() != want_stage:
                continue
            if want_barcode and str(record.get("barcode") or "") != want_barcode:
                continue
            if since and str(record.get("ts") or "") < since:
                continue
            out.append(record)
        out.reverse()
        return out

    def recent_errors(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.tail(limit=limit, min_level="warning")


def tail_any(path: str | Path, **kwargs: Any) -> list[dict[str, Any]]:
    return PipelineLog(Path(path)).tail(**kwargs)


def filter_records(records: Iterable[dict[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
    return list(records)
