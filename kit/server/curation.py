"""Per-part photo curation for the desktop staging page.

Each part stores an ordered list of frame IDs the operator wants relayed to the
company Bulk Imaging page.  The store is a small atomic JSON file so selections
survive restarts and are visible to both the page and the extension.

A ``relayedSignature`` records what was last sent.  When the current selection
hash differs, the part is marked pending so the page can show "Updated 10:42"
versus "Unsaved changes".
"""

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class CurationStore:
    def __init__(self, path: Path):
        self.path = Path(path).resolve()
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {"parts": {}}
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("parts"), dict):
                self.data = data
        except (OSError, ValueError):
            self.data = {"parts": {}}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    @staticmethod
    def signature(frame_ids: list[str]) -> str:
        joined = "|".join(str(value) for value in frame_ids)
        return hashlib.sha1(joined.encode("utf-8")).hexdigest()

    def get(self, barcode: str) -> dict[str, Any] | None:
        with self.lock:
            entry = self.data["parts"].get(str(barcode))
            return json.loads(json.dumps(entry)) if isinstance(entry, dict) else None

    def set_selection(self, barcode: str, frame_ids: list[str]) -> dict[str, Any]:
        key = str(barcode)
        ids = [str(value) for value in (frame_ids or []) if str(value).strip()]
        with self.lock:
            entry = self.data["parts"].get(key) or {}
            entry["frameIds"] = ids
            entry["updatedAt"] = _now()
            entry.setdefault("relayedAt", None)
            entry.setdefault("relayedFrameIds", [])
            entry.setdefault("relayedSignature", None)
            entry.setdefault("publishedAt", None)
            entry.setdefault("publishedFrameIds", [])
            entry.setdefault("publishedSignature", None)
            entry.setdefault("publishRev", 0)
            self.data["parts"][key] = entry
            self._save()
            return json.loads(json.dumps(entry))

    def mark_relayed(self, barcode: str, frame_ids: list[str]) -> dict[str, Any]:
        key = str(barcode)
        ids = [str(value) for value in (frame_ids or []) if str(value).strip()]
        signature = self.signature(ids)
        with self.lock:
            entry = self.data["parts"].get(key) or {}
            # Relaying records what actually reached the page; it must never
            # rewrite the operator's selection. Overwriting frameIds here used
            # to shrink a 5-frame selection to whatever subset was present.
            if entry.get("relayedSignature") == signature and entry.get("relayedAt"):
                return json.loads(json.dumps(entry))
            entry.setdefault("frameIds", [])
            entry["relayedFrameIds"] = ids
            entry["relayedAt"] = _now()
            entry["relayedSignature"] = signature
            entry["updatedAt"] = entry.get("updatedAt") or _now()
            self.data["parts"][key] = entry
            self._save()
            return json.loads(json.dumps(entry))

    def mark_published(self, barcode: str, frame_ids: list[str]) -> dict[str, Any]:
        key = str(barcode)
        ids = [str(value) for value in (frame_ids or []) if str(value).strip()]
        signature = self.signature(ids)
        with self.lock:
            entry = self.data["parts"].get(key) or {}
            entry.setdefault("frameIds", [])
            entry.setdefault("relayedAt", None)
            entry.setdefault("relayedFrameIds", [])
            entry.setdefault("relayedSignature", None)
            entry.setdefault("publishedAt", None)
            entry.setdefault("publishedFrameIds", [])
            entry.setdefault("publishedSignature", None)
            entry.setdefault("publishRev", 0)
            # Idempotent: publishing the exact same set again is a no-op.
            if entry.get("publishedSignature") == signature and entry.get("publishedAt"):
                return json.loads(json.dumps(entry))
            entry["publishedFrameIds"] = ids
            entry["publishedSignature"] = signature
            entry["publishedAt"] = _now()
            entry["publishRev"] = int(entry.get("publishRev") or 0) + 1
            self.data["parts"][key] = entry
            self._save()
            return json.loads(json.dumps(entry))

    def clear_relayed(self, barcode: str) -> dict[str, Any] | None:
        """Keep the selection but mark the part as needing a re-relay.

        Re-staging rewrites the cleaned image without changing frame ids, so a
        previously recorded relay no longer reflects what is on the page.
        """
        key = str(barcode)
        with self.lock:
            entry = self.data["parts"].get(key)
            if not isinstance(entry, dict):
                return None
            entry["relayedAt"] = None
            entry["relayedFrameIds"] = []
            entry["relayedSignature"] = None
            entry["updatedAt"] = _now()
            self._save()
            return json.loads(json.dumps(entry))

    def clear_published(self, barcode: str) -> dict[str, Any] | None:
        """Invalidate the published marker after a re-stage/re-encode.

        The frame ids do not change when a cleaned image is rewritten, so without
        this the board would think the old publish still matches. ``publishRev``
        is left monotonic.
        """
        key = str(barcode)
        with self.lock:
            entry = self.data["parts"].get(key)
            if not isinstance(entry, dict):
                return None
            entry["publishedAt"] = None
            entry["publishedFrameIds"] = []
            entry["publishedSignature"] = None
            entry["updatedAt"] = _now()
            self._save()
            return json.loads(json.dumps(entry))

    def reset(self, barcode: str) -> None:
        key = str(barcode)
        with self.lock:
            self.data["parts"].pop(key, None)
            self._save()
