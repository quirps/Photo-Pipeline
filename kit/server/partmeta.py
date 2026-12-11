import hashlib
import json
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_IMAGE_BYTES = 8 * 1024 * 1024
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
PICTURE_KEYS = ("pictures", "ebaypictures", "imageurl", "image")
AUTH_MARKERS = (
    "name=\"__requestverificationtoken\"",
    "<title>sign in",
    "<title>login",
)


class StationAuthError(RuntimeError):
    pass


class StationFetchError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _pick(obj: Any, *names: str) -> Any:
    wanted = {name.lower() for name in names}
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).lower() in wanted and value not in (None, ""):
                return value
    return None


def _find_key(obj: Any, names: set[str]) -> Any:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).lower() in names and value not in (None, ""):
                return value
        for value in obj.values():
            found = _find_key(value, names)
            if found not in (None, ""):
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = _find_key(value, names)
            if found not in (None, ""):
                return found
    return None


def _text(value: Any, limit: int = 300) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _first_picture(obj: Any) -> str:
    for name in PICTURE_KEYS:
        value = _find_key(obj, {name})
        if isinstance(value, str):
            candidates = [value]
        elif isinstance(value, list):
            candidates = value
        else:
            continue
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
                return candidate
            if isinstance(candidate, dict):
                nested = _pick(candidate, "Url", "URL", "Href", "Src")
                if isinstance(nested, str) and nested.startswith(("http://", "https://")):
                    return nested
    return ""


def _collect_item_dicts(obj: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(obj, dict):
        # Only a dict that *directly* carries an item id is an item. Using the
        # recursive ``_find_key`` here made every ancestor wrapper dict qualify
        # too, duplicating the result list and making the "exact match" search
        # see phantom candidates.
        direct = any(
            str(key).lower() in {"itemid"} and value not in (None, "", 0, "0")
            for key, value in obj.items()
        )
        if direct:
            out.append(obj)
        for value in obj.values():
            _collect_item_dicts(value, out)
    elif isinstance(obj, list):
        for value in obj:
            _collect_item_dicts(value, out)


def cookie_header(cookie_file: Path, raw_cookie: str = "") -> str:
    raw = (raw_cookie or "").strip()
    if raw:
        return raw
    try:
        cookies = json.loads(cookie_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    pairs: list[str] = []
    for cookie in cookies if isinstance(cookies, list) else []:
        if not (isinstance(cookie, dict) and cookie.get("name") and cookie.get("value")):
            continue
        domain = str(cookie.get("domain") or "")
        if domain and "swedemom.com" not in domain:
            continue
        pairs.append(f"{cookie['name']}={cookie['value']}")
    return "; ".join(pairs)


def _get(url: str, cookie: str = "", accept: str = "application/json", timeout: float = 20.0) -> tuple[int, bytes, str]:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(MAX_IMAGE_BYTES + 1), response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(MAX_IMAGE_BYTES + 1), exc.headers.get("Content-Type", "")
    except Exception as exc:
        raise StationFetchError(f"station request failed: {exc}") from exc


def _get_json(url: str, cookie: str) -> Any:
    status, body, content_type = _get(url, cookie)
    text = body.decode("utf-8", errors="replace")
    lowered = text[:400].lower()
    if status in (401, 403) or any(marker in lowered for marker in AUTH_MARKERS) or text.lstrip().startswith("<"):
        raise StationAuthError("station session expired")
    if status >= 400:
        raise StationFetchError(f"station returned HTTP {status}")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise StationFetchError("station returned non-JSON") from exc


def resolve_part(part_no: str, cookie: str, origin: str) -> dict[str, Any]:
    origin = origin.rstrip("/")
    part = part_no.strip()
    search_url = f"{origin}/hub/Item/GetItemSearchResult?partNumber={urllib.parse.quote(part)}"
    search = _get_json(search_url, cookie)
    entries: list[dict[str, Any]] = []
    _collect_item_dicts(search, entries)

    chosen: dict[str, Any] | None = None
    for entry in entries:
        value = _pick(entry, "Partnum", "PartNumber", "PartNo", "PartNum", "Sku")
        if value and _text(value, 64).lower() == part.lower():
            chosen = entry
            break
    if chosen is None and entries:
        # No exact part-number match. Only trust the search when it is
        # unambiguous (a single candidate); otherwise attaching the first hit
        # could give this item another part's title/reference photo.
        if len(entries) == 1:
            chosen = entries[0]
        else:
            raise StationFetchError(
                f"no exact station match for {part} ({len(entries)} candidates); "
                "refusing to attach an ambiguous part"
            )

    item_id = _find_key(chosen, {"itemid"}) if chosen else None
    title = _text(_pick(chosen, "Title", "ShortDescription", "Description")) if chosen else ""
    picture = _first_picture(chosen) if chosen else ""

    if item_id:
        item_url = f"{origin}/hub/Item/GetItem?itemId={urllib.parse.quote(str(item_id))}"
        payload = _get_json(item_url, cookie)
        data = payload.get("Data") if isinstance(payload, dict) else payload
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            title = _text(_pick(data, "Title", "ShortDescription")) or title
            picture = _first_picture(data) or picture

    if not item_id and not title and not picture:
        raise StationFetchError("no station item found")
    return {"itemId": str(item_id) if item_id else "", "title": title, "picture": picture}


def download_reference(picture: str, target_dir: Path, barcode: str, cookie: str) -> tuple[str, str, str] | None:
    if not picture:
        return None
    suffix = Path(urllib.parse.urlparse(picture).path).suffix.lower()
    if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
        suffix = ".jpg"
    name = hashlib.sha1(barcode.encode("utf-8")).hexdigest() + suffix
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / name

    status = 0
    body = b""
    content_type = ""
    try:
        status, body, content_type = _get(picture, "", accept="image/*", timeout=30.0)
    except StationFetchError:
        status = 0
    if status >= 400 or not body:
        try:
            status, body, content_type = _get(picture, cookie, accept="image/*", timeout=30.0)
        except StationFetchError:
            return None
    if status >= 400 or not body or len(body) > MAX_IMAGE_BYTES:
        return None
    target.write_bytes(body)
    return name, content_type or "image/jpeg", str(target)


class PartMetaQueue:
    def __init__(
        self,
        store: Any,
        meta_root: Path,
        origin: str,
        cookie_file: Path,
        raw_cookie: str = "",
    ):
        self.store = store
        self.meta_root = meta_root
        self.origin = origin
        self.cookie_file = cookie_file
        self.raw_cookie = raw_cookie
        self.jobs: queue.Queue[str] = queue.Queue()
        self.queued: set[str] = set()
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()

    def submit(self, barcode: str) -> None:
        with self.lock:
            if barcode in self.queued:
                return
            self.queued.add(barcode)
            self._start_locked()
            self.jobs.put(barcode)

    def _start_locked(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, name="part-meta-worker", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while True:
            barcode = self.jobs.get()
            try:
                self._fetch(barcode)
            except StationAuthError:
                self.store.set_part_meta(
                    barcode,
                    metaState="auth",
                    metaError="Station login needed. Refresh the Tessalator session, then retry.",
                    metaFetchedAt=_now(),
                )
            except StationFetchError as exc:
                self.store.set_part_meta(
                    barcode,
                    metaState="error",
                    metaError=str(exc)[:240],
                    metaFetchedAt=_now(),
                )
            except Exception as exc:
                self.store.set_part_meta(
                    barcode,
                    metaState="error",
                    metaError=("Could not fetch part details: " + str(exc))[:240],
                    metaFetchedAt=_now(),
                )
            finally:
                with self.lock:
                    self.queued.discard(barcode)
                self.jobs.task_done()

    def _fetch(self, barcode: str) -> None:
        cookie = cookie_header(self.cookie_file, self.raw_cookie)
        if not cookie:
            self.store.set_part_meta(
                barcode,
                metaState="auth",
                metaError="No station session cookie. Refresh the Tessalator login.",
                metaFetchedAt=_now(),
            )
            return
        resolved = resolve_part(barcode, cookie, self.origin)
        title = _text(resolved.get("title"))
        picture = str(resolved.get("picture") or "")
        item_id = str(resolved.get("itemId") or "")
        reference_file = ""
        reference_type = ""
        reference_url = ""
        if picture:
            downloaded = download_reference(picture, self.meta_root, barcode, cookie)
            if downloaded:
                reference_file, reference_type, _path = downloaded
                reference_url = (
                    "/api/parts/" + urllib.parse.quote(barcode, safe="") + "/reference"
                    + "?v=" + str(int(time.time()))
                )
            else:
                reference_url = picture
        state = "ok" if (title or reference_url) else "missing"
        self.store.set_part_meta(
            barcode,
            title=title,
            referenceUrl=reference_url,
            referenceFile=reference_file,
            referenceType=reference_type,
            stationItemId=item_id,
            metaState=state,
            metaError="",
            metaFetchedAt=_now(),
        )
