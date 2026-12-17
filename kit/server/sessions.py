"""Disk-backed Bulk Imaging sessions.

Each session is an ordered list of part cards (part number, title, images)
saved under ``DATA_ROOT/sessions/<session-id>``.  Sessions are day-scoped:
whenever a session is created for a new day, every session from an earlier
day is deleted.  A watcher thread re-asserts that rule and writes the result
to ``guard.json`` so a regression is visible instead of silent.

There is also a hard cap (default 100) so a bug can never fill the disk.
"""

import base64
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime, date
from pathlib import Path
from typing import Any

SESSION_ID = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
HASH_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
MAX_CARDS = 300
MAX_IMAGES_PER_CARD = 12
MAX_IMAGE_BYTES = 16 * 1024 * 1024
DEFAULT_GUARD_INTERVAL = 300.0

CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def _now() -> str:
    return datetime.now().astimezone().isoformat()


def _today() -> str:
    return date.today().isoformat()


def _decode_data_url(value: Any) -> tuple[str, bytes] | None:
    if not isinstance(value, str) or not value.startswith("data:"):
        return None
    try:
        header, data = value.split(",", 1)
    except ValueError:
        return None
    if ";base64" not in header:
        return None
    mime = header[5:].split(";")[0].strip().lower() or "image/jpeg"
    try:
        raw = base64.b64decode(data)
    except Exception:  # noqa: BLE001 - a bad frame must not break the store
        return None
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return None
    return mime, raw


class SessionStore:
    def __init__(self, root: Path, max_sessions: int = 100, guard_interval: float = DEFAULT_GUARD_INTERVAL):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_sessions = max(1, int(max_sessions))
        self.guard_interval = max(30.0, float(guard_interval))
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Last rejected shrink per session: a single partial DOM read must not
        # shrink a session, but the identical smaller set seen twice is a real
        # operator deletion and is accepted.
        self._pending_shrink: dict[str, tuple[str, ...]] = {}
        self.guard: dict[str, Any] = {
            "ok": True,
            "day": _today(),
            "checkedAt": _now(),
            "sessions": 0,
            "message": "not checked yet",
        }

    # -- helpers ---------------------------------------------------------
    def _session_dir(self, session_id: str) -> Path | None:
        if not SESSION_ID.fullmatch(str(session_id or "")):
            return None
        path = (self.root / session_id).resolve()
        if path.parent != self.root:
            return None
        return path

    def _read(self, directory: Path) -> dict[str, Any] | None:
        try:
            data = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _write(self, directory: Path, data: dict[str, Any]) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        temp = directory / "session.json.tmp"
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, directory / "session.json")

    def _day_of(self, directory: Path, data: dict[str, Any] | None) -> str:
        if data and data.get("day"):
            return str(data["day"])
        return datetime.fromtimestamp(directory.stat().st_mtime).date().isoformat()

    def _image_file(self, directory: Path, image_hash: str) -> Path | None:
        for suffix in CONTENT_TYPES:
            candidate = directory / (image_hash + suffix)
            if candidate.is_file():
                return candidate
        return None

    @staticmethod
    def _cards_key(cards: list[dict[str, Any]]) -> str:
        """Stable identity of the saved card set, for no-op snapshot detection."""
        return json.dumps(
            [
                [
                    str(card.get("partNumber") or ""),
                    str(card.get("title") or ""),
                    [str(image.get("hash") or "") for image in (card.get("images") or [])],
                ]
                for card in cards
            ],
            ensure_ascii=False,
        )

    def _summaries(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for child in self.root.iterdir():
            if not child.is_dir():
                continue
            data = self._read(child)
            if not data:
                continue
            cards = data.get("cards") or []
            preview = []
            for card in cards:
                images = card.get("images") or []
                preview.append({
                    "partNumber": card.get("partNumber", ""),
                    "title": card.get("title", ""),
                    "primary": images[0].get("hash", "") if images else "",
                    "imageCount": len(images),
                })
            out.append({
                "id": data.get("id", child.name),
                "seq": int(data.get("seq", 0) or 0),
                "day": data.get("day", ""),
                "label": data.get("label", ""),
                "createdAt": data.get("createdAt", ""),
                "updatedAt": data.get("updatedAt", ""),
                "cardCount": len(cards),
                "imageCount": sum(len(card.get("images") or []) for card in cards),
                "cards": preview,
            })
        out.sort(key=lambda entry: (entry["day"], entry["seq"], entry["createdAt"]))
        return out

    # -- live daily rule -------------------------------------------------
    def _purge_locked(self, today: str) -> list[str]:
        removed: list[str] = []
        for child in list(self.root.iterdir()):
            if not child.is_dir():
                continue
            data = self._read(child)
            # A missing/corrupt session.json means an incomplete or broken
            # session. Atomic writes make that safe to remove.
            if data is None or self._day_of(child, data) != today:
                try:
                    shutil.rmtree(child, ignore_errors=True)
                    removed.append(child.name)
                except OSError:
                    pass
        return removed

    def _enforce_cap_locked(self) -> list[str]:
        removed: list[str] = []
        entries = self._summaries()
        if len(entries) <= self.max_sessions:
            return removed
        for entry in entries[: len(entries) - self.max_sessions]:
            directory = self._session_dir(entry["id"])
            if directory is not None and directory.is_dir():
                shutil.rmtree(directory, ignore_errors=True)
                removed.append(entry["id"])
        return removed

    def check(self) -> dict[str, Any]:
        """Assert the once-a-day rule without deleting a prior day early."""
        with self.lock:
            self._assert_locked(_today())
            return dict(self.guard)

    def purge(self) -> dict[str, Any]:
        today = _today()
        with self.lock:
            removed = self._purge_locked(today)
            removed += self._enforce_cap_locked()
            self._assert_locked(today)
            return {"day": today, "removed": removed, "guard": dict(self.guard)}

    def _assert_locked(self, today: str) -> None:
        today_ids: list[str] = []
        other: list[tuple[str, str]] = []
        broken: list[str] = []
        for child in self.root.iterdir():
            if not child.is_dir():
                continue
            data = self._read(child)
            if data is None:
                broken.append(child.name)
                continue
            day = self._day_of(child, data)
            if day == today:
                today_ids.append(child.name)
            else:
                other.append((child.name, day))

        removed = list(broken)
        for name in broken:
            shutil.rmtree(self.root / name, ignore_errors=True)

        # The rule is enforced as soon as a session exists for today: at that
        # point every earlier day must be gone.  Before then, a previous day's
        # sessions are retained so they can still be restored.
        if today_ids and other:
            for name, _day in other:
                shutil.rmtree(self.root / name, ignore_errors=True)
                removed.append(name)

        kept = len(today_ids) + (0 if today_ids else len(other))
        message = "ok"
        if removed:
            message = "removed stale sessions: " + ", ".join(removed)
        elif not today_ids and other:
            message = "no session for today yet; retaining " + ", ".join(name for name, _day in other)
        self.guard = {
            "ok": True,
            "day": today,
            "checkedAt": _now(),
            "sessions": kept,
            "message": message,
        }
        try:
            (self.root / "guard.json").write_text(json.dumps(self.guard, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        if removed:
            print("[sessions] GUARD removed stale sessions:", ", ".join(removed), flush=True)

    def start_watcher(self) -> None:
        with self.lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._watch, name="session-day-watcher", daemon=True)
            self._thread.start()

    def stop_watcher(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        while not self._stop.wait(self.guard_interval):
            try:
                self.check()
            except Exception as exc:  # noqa: BLE001 - watcher must never die
                print("[sessions] watcher error:", exc, flush=True)

    # -- API operations --------------------------------------------------
    def create(self, label: str = "") -> dict[str, Any]:
        today = _today()
        with self.lock:
            self._purge_locked(today)
            existing = [entry for entry in self._summaries() if entry["day"] == today]
            seq = max((entry["seq"] for entry in existing), default=0) + 1
            session_id = f"{today}-{seq:03d}"
            directory = self._session_dir(session_id)
            if directory is None:
                raise ValueError("invalid session id")
            # Never collide even if a file is left over.
            while directory.exists():
                seq += 1
                session_id = f"{today}-{seq:03d}"
                directory = self._session_dir(session_id)
                if directory is None:
                    raise ValueError("invalid session id")
            data = {
                "id": session_id,
                "seq": seq,
                "day": today,
                "label": str(label or "")[:80],
                "createdAt": _now(),
                "updatedAt": _now(),
                "rev": 0,
                "cards": [],
            }
            self._write(directory, data)
            self._enforce_cap_locked()
            self._assert_locked(today)
        return self.summary(session_id) or data

    def summary(self, session_id: str) -> dict[str, Any] | None:
        directory = self._session_dir(session_id)
        if directory is None or not directory.is_dir():
            return None
        data = self._read(directory)
        if not data:
            return None
        for entry in self._summaries():
            if entry["id"] == data.get("id", session_id):
                return entry
        return None

    def list(self) -> dict[str, Any]:
        with self.lock:
            self._assert_locked(_today())
            return {"sessions": self._summaries(), "guard": dict(self.guard)}

    def get(self, session_id: str) -> dict[str, Any] | None:
        directory = self._session_dir(session_id)
        if directory is None or not directory.is_dir():
            return None
        data = self._read(directory)
        if not data:
            return None
        cards = []
        for index, card in enumerate(data.get("cards") or []):
            images = []
            for image in card.get("images") or []:
                image_hash = str(image.get("hash") or "")
                images.append({
                    "hash": image_hash,
                    "width": image.get("width"),
                    "height": image.get("height"),
                    "contentType": image.get("contentType", "image/jpeg"),
                    "url": f"/api/sessions/{session_id}/image/{image_hash}",
                })
            cards.append({
                "partNumber": card.get("partNumber", ""),
                "title": card.get("title", ""),
                "images": images,
            })
        result = dict(data)
        result["cards"] = cards
        result["imageCount"] = sum(len(card["images"]) for card in cards)
        return result

    def snapshot(self, session_id: str, cards: Any, allow_empty: bool = False) -> dict[str, Any]:
        today = _today()
        directory = self._session_dir(session_id)
        if directory is None or not directory.is_dir():
            raise KeyError("session not found")
        with self.lock:
            data = self._read(directory)
            if not data:
                raise KeyError("session not found")
            if str(data.get("day") or "") != today:
                raise ValueError("session belongs to a previous day")
            if not isinstance(cards, list):
                raise ValueError("cards must be a list")

            existing_cards = data.get("cards") or []
            existing_by_part: dict[str, dict[str, Any]] = {}
            for existing_card in existing_cards:
                if not isinstance(existing_card, dict):
                    continue
                key = str(existing_card.get("partNumber") or "").strip().lower()
                if key:
                    existing_by_part[key] = existing_card
            clean_cards = []
            referenced: set[str] = set()
            for card in cards[:MAX_CARDS]:
                if not isinstance(card, dict):
                    continue
                part = str(card.get("partNumber") or "").strip()[:80]
                if not part:
                    continue
                title = str(card.get("title") or "")[:400]
                clean_images = []
                for image in (card.get("images") or [])[:MAX_IMAGES_PER_CARD]:
                    if not isinstance(image, dict):
                        continue
                    image_hash = str(image.get("hash") or "").strip()
                    if not HASH_RE.fullmatch(image_hash):
                        continue
                    existing = self._image_file(directory, image_hash)
                    decoded = _decode_data_url(image.get("dataUrl"))
                    if decoded:
                        mime, raw = decoded
                        ext = EXT_BY_MIME.get(mime, ".jpg")
                        target = directory / (image_hash + ext)
                        target.write_bytes(raw)
                        if existing and existing != target:
                            try:
                                existing.unlink()
                            except OSError:
                                pass
                        existing = target
                        content_type = mime
                    else:
                        content_type = (existing and CONTENT_TYPES.get(existing.suffix.lower())) or "image/jpeg"
                    if existing is None:
                        continue  # no bytes and no stored file
                    referenced.add(existing.name)
                    clean_images.append({
                        "hash": image_hash,
                        "file": existing.name,
                        "contentType": content_type,
                        "width": image.get("width"),
                        "height": image.get("height"),
                    })
                # Never drop already-captured images for a card just because a
                # later snapshot saw the card before its images loaded (or
                # after the page moved on). Merge the prior image set in.
                prior = existing_by_part.get(part.lower())
                if prior:
                    seen_hashes = {str(image.get("hash") or "") for image in clean_images}
                    for old_image in prior.get("images") or []:
                        if not isinstance(old_image, dict):
                            continue
                        old_hash = str(old_image.get("hash") or "")
                        if not old_hash or old_hash in seen_hashes:
                            continue
                        old_file = directory / str(old_image.get("file") or "")
                        if not old_file.is_file():
                            continue
                        seen_hashes.add(old_hash)
                        referenced.add(old_file.name)
                        clean_images.append({
                            "hash": old_hash,
                            "file": old_file.name,
                            "contentType": old_image.get("contentType") or CONTENT_TYPES.get(old_file.suffix.lower()) or "image/jpeg",
                            "width": old_image.get("width"),
                            "height": old_image.get("height"),
                        })
                clean_cards.append({"partNumber": part, "title": title, "images": clean_images})
            # Idempotent writes: an identical snapshot is a no-op. This is what
            # keeps a well-behaved client from generating hundreds of rewrites.
            if self._cards_key(clean_cards) == self._cards_key(existing_cards):
                self._pending_shrink.pop(session_id, None)
                return {
                    "ok": True,
                    "id": session_id,
                    "cardCount": len(clean_cards),
                    "imageCount": len(referenced),
                    "updatedAt": data.get("updatedAt"),
                    "rev": int(data.get("rev") or 0),
                    "unchanged": True,
                }

            # A transient/partial DOM read on the bulk page must never shrink or
            # wipe a session.  Refuse the first time a smaller set is seen, but
            # accept it when the *same* smaller set is reported again: that is a
            # real operator deletion (removing a card from the main page), which
            # previously 409'd forever and left the session permanently stale.
            if not allow_empty and len(clean_cards) < len(existing_cards):
                signature = tuple(
                    sorted(str(card.get("partNumber") or "").lower() for card in clean_cards)
                )
                if self._pending_shrink.get(session_id) != signature:
                    self._pending_shrink[session_id] = signature
                    raise ValueError(
                        "refusing to drop session cards ("
                        + str(len(clean_cards))
                        + " < "
                        + str(len(existing_cards))
                        + "); snapshot again to confirm the smaller set"
                    )
                # Second identical smaller read: honour the deletion.
                self._pending_shrink.pop(session_id, None)
            else:
                self._pending_shrink.pop(session_id, None)
            if (
                not clean_cards
                and not allow_empty
                and any((card.get("images") for card in existing_cards))
            ):
                raise ValueError(
                    "refusing to clear a non-empty session; pass allowEmpty to confirm"
                )

            # Drop image files that are no longer referenced.
            for child in directory.iterdir():
                if not child.is_file() or child.name in ("session.json", "session.json.tmp"):
                    continue
                if child.name not in referenced:
                    try:
                        child.unlink()
                    except OSError:
                        pass

            data["cards"] = clean_cards
            data["rev"] = int(data.get("rev") or 0) + 1
            data["updatedAt"] = _now()
            data["day"] = today
            self._write(directory, data)
            self._assert_locked(today)
        return {
            "ok": True,
            "id": session_id,
            "cardCount": len(clean_cards),
            "imageCount": len(referenced),
            "updatedAt": data["updatedAt"],
            "rev": data["rev"],
        }

    def put_image(self, session_id: str, image_hash: str, data_url: Any) -> dict[str, Any]:
        today = _today()
        directory = self._session_dir(session_id)
        if directory is None or not directory.is_dir():
            raise KeyError("session not found")
        if not HASH_RE.fullmatch(str(image_hash or "")):
            raise ValueError("invalid image hash")
        decoded = _decode_data_url(data_url)
        if decoded is None:
            raise ValueError("invalid image data")
        mime, raw = decoded
        ext = EXT_BY_MIME.get(mime, ".jpg")
        with self.lock:
            data = self._read(directory)
            if not data:
                raise KeyError("session not found")
            if str(data.get("day") or "") != today:
                raise ValueError("session belongs to a previous day")
            target = directory / (image_hash + ext)
            target.write_bytes(raw)
            for suffix in CONTENT_TYPES:
                other = directory / (image_hash + suffix)
                if other != target and other.is_file():
                    try:
                        other.unlink()
                    except OSError:
                        pass
        return {"ok": True, "hash": image_hash, "file": target.name, "contentType": mime}

    def image_path(self, session_id: str, image_hash: str) -> Path | None:
        directory = self._session_dir(session_id)
        if directory is None or not directory.is_dir():
            return None
        if not HASH_RE.fullmatch(str(image_hash or "")):
            return None
        return self._image_file(directory, image_hash)

    def delete(self, session_id: str) -> bool:
        directory = self._session_dir(session_id)
        if directory is None or not directory.is_dir():
            return False
        with self.lock:
            shutil.rmtree(directory, ignore_errors=True)
            self._assert_locked(_today())
        return True
