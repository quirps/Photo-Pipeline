"""Batch staging exclusions for the work-PC batch console.

The batch overview is composed live from the current main-page session, local
item frames and stored GetItem metadata. This store just remembers which items
the operator removed (X + confirm) for the current day, so the packaging step
skips them without mutating the company page or the session store.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any


class BatchStageStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.RLock()

    @staticmethod
    def _today() -> str:
        return datetime.now().astimezone().date().isoformat()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        today = self._today()
        if str(data.get("day") or "") != today:
            return {"day": today, "excluded": {}, "updatedAt": None}
        if not isinstance(data.get("excluded"), dict):
            data["excluded"] = {}
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def state(self) -> dict[str, Any]:
        with self.lock:
            return self._read()

    def excluded(self) -> set[str]:
        with self.lock:
            data = self._read()
        return {str(key).upper() for key in (data.get("excluded") or {}) if str(key).strip()}

    def set_excluded(self, part: str, excluded: bool = True) -> dict[str, Any]:
        key = str(part or "").strip().upper()
        with self.lock:
            data = self._read()
            table = data["excluded"]
            if excluded:
                table[key] = {
                    "partNumber": key,
                    "excludedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            else:
                table.pop(key, None)
                for existing in list(table):
                    if str(existing).upper() == key:
                        table.pop(existing, None)
            data["updatedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
            self._write(data)
            return data
