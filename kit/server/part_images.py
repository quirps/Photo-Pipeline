"""Durable per-day tracking of card images by part number.

Sessions are page snapshots: when the Bulk Imaging page moves on to the next
card set (or a transient re-render reports cards before their images load), the
session's card list is replaced and its old image files are pruned. This store
keeps a copy of every image once seen, keyed by the card's part number + the
image's SHA-256, so images are never lost when a session changes or a later
snapshot has no images for the card.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any


class PartImageStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.files = self.root / "files"
        self.index_path = self.root / "index.json"
        self.lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.files.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        days = data.get("days")
        if not isinstance(days, dict):
            days = {}
        return {"version": 1, "days": days}

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.index_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def record(
        self,
        day: str,
        part: str,
        image_hash: str,
        source_path: Path,
        *,
        width: Any = None,
        height: Any = None,
        session_id: str = "",
        source: str = "session",
    ) -> None:
        part = str(part or "").strip()
        image_hash = str(image_hash or "").strip()
        path = Path(source_path)
        if not day or not part or not image_hash or not path.is_file():
            return
        suffix = path.suffix.lower()
        if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
            suffix = ".jpg"
        target_name = image_hash + suffix
        with self.lock:
            target = self.files / target_name
            if not target.is_file():
                try:
                    # Prefer a hardlink so large daily source files are not
                    # duplicated on disk; fall back to a copy across volumes.
                    os.link(path, target)
                except OSError:
                    try:
                        shutil.copyfile(path, target)
                    except OSError:
                        return
            data = self._read()
            day_bucket = data["days"].setdefault(day, {})
            part_key = part.upper()
            entry = day_bucket.get(part_key)
            if not isinstance(entry, dict):
                entry = {"partNumber": part, "images": []}
                day_bucket[part_key] = entry
            images = entry.setdefault("images", [])
            for existing in images:
                if str(existing.get("hash") or "") == image_hash:
                    if width is not None and existing.get("width") is None:
                        existing["width"] = width
                    if height is not None and existing.get("height") is None:
                        existing["height"] = height
                    self._write(data)
                    return
            images.append(
                {
                    "hash": image_hash,
                    "file": target_name,
                    "width": width,
                    "height": height,
                    "sessionId": session_id,
                    "source": str(source or "session"),
                    "addedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            )
            self._write(data)

    def images(self, day: str, part: str) -> list[dict[str, Any]]:
        with self.lock:
            data = self._read()
        bucket = (data.get("days") or {}).get(day) or {}
        key = str(part or "").strip().upper()
        entry = bucket.get(key)
        if not isinstance(entry, dict):
            for candidate, value in bucket.items():
                if str(candidate).upper() == key and isinstance(value, dict):
                    entry = value
                    break
        if not isinstance(entry, dict):
            return []
        return [dict(image) for image in entry.get("images") or [] if isinstance(image, dict)]

    def parts(self, day: str) -> list[str]:
        with self.lock:
            data = self._read()
        bucket = (data.get("days") or {}).get(day) or {}
        return sorted(
            str(value.get("partNumber") or key) if isinstance(value, dict) else str(key)
            for key, value in bucket.items()
        )

    def file_path(self, file_name: str) -> Path | None:
        name = Path(str(file_name or "")).name
        if not name:
            return None
        path = self.files / name
        return path if path.is_file() else None

    def mark_staged(
        self,
        day: str,
        part: str,
        image_hash: str,
        png_bytes: bytes,
        meta: dict[str, Any] | None = None,
    ) -> Path:
        """Store a staged PNG returned from the home/GCP batch pipeline."""
        image_hash = str(image_hash or "").strip()
        if not image_hash:
            raise ValueError("image hash required")
        parts = Path(image_hash).name
        if not parts:
            raise ValueError("image hash required")
        target = self.files / f"staged_{parts}.png"
        tmp = target.with_suffix(".png.tmp")
        tmp.write_bytes(png_bytes)
        os.replace(tmp, target)
        with self.lock:
            data = self._read()
            day_bucket = data["days"].setdefault(str(day), {})
            part_key = str(part or "").strip().upper()
            entry = day_bucket.get(part_key)
            if not isinstance(entry, dict):
                entry = {"partNumber": part, "images": []}
                day_bucket[part_key] = entry
            images = entry.setdefault("images", [])
            found = None
            for existing in images:
                if str(existing.get("hash") or "") == parts:
                    found = existing
                    break
            if found is None:
                found = {"hash": parts, "file": parts + ".jpg", "source": "batch"}
                images.append(found)
            found["stagedFile"] = target.name
            found["stagedAt"] = datetime.now().astimezone().isoformat(timespec="seconds")
            if meta:
                found["stagedMeta"] = meta
            self._write(data)
        return target

    def staged_file(self, day: str, part: str, image_hash: str) -> Path | None:
        image_hash = str(image_hash or "").strip()
        if not image_hash:
            return None
        key = str(part or "").strip().upper()
        with self.lock:
            data = self._read()
        days = data.get("days") or {}
        ordered_days = [day] + [d for d in days if d != day]
        for d in ordered_days:
            bucket = days.get(d) or {}
            entry = bucket.get(key)
            if not isinstance(entry, dict):
                for candidate, value in bucket.items():
                    if str(candidate).upper() == key and isinstance(value, dict):
                        entry = value
                        break
            if not isinstance(entry, dict):
                continue
            for existing in entry.get("images") or []:
                if (
                    str(existing.get("hash") or "") == image_hash
                    and existing.get("stagedFile")
                ):
                    path = self.files / str(existing["stagedFile"])
                    if path.is_file():
                        return path
        return None
