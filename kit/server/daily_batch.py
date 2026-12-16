"""Daily batch importer for removable USB camera media.

Scans removable drives for images, copies every new file into one per-day
folder with a fresh sequential name, and builds a zip of that folder. The work
server runs the watcher while it is up; the phone downloads the latest zip
from the work server and relays it to the home stage service.

Layout under the daily root (``<install>\\daily`` by default):

  <daily>/2026-12-14/2026-12-14_0001.JPG
  <daily>/2026-12-14/manifest.csv
  <daily>/2026-12-14.zip             (folder + manifest inside)
  <daily>/imported.json              (dedupe index across days/drives)

Env:
  PIPELINE_DAILY_ROOT=<dir>       override daily root
  PIPELINE_DAILY_SOURCES=<a;b>    extra/override source folders (tests, manual)
  PIPELINE_DAILY_AUTO=0           disable the background watcher
  PIPELINE_DAILY_INTERVAL=15      seconds between watcher scans
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import hashlib
import json
import os
import re
import shutil
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

IMAGE_SUFFIXES = {
    ".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic",
    ".cr2", ".cr3", ".nef", ".arw", ".dng",
}
MANIFEST_FIELDS = [
    "name", "originalName", "source", "sourceKey", "size", "mtime",
    "importedAt", "sha256", "sha1",
]
SKIP_DIRS = {"System Volume Information", "$RECYCLE.BIN", "MISC", ".Trashes"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_(\d+)\.", re.IGNORECASE)

_LOCK = threading.RLock()
_ZIP_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STOP = threading.Event()
_LOG: list[str] = []


def default_root() -> Path:
    value = os.environ.get("PIPELINE_DAILY_ROOT")
    if value:
        return Path(value).resolve()
    return (Path(__file__).resolve().parents[1] / "daily").resolve()


def _now() -> datetime:
    return datetime.now()


def _log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[daily {stamp}] {message}"
    _LOG.append(line)
    if len(_LOG) > 200:
        del _LOG[:-200]
    print(line, flush=True)


def _safe_name(text: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(text))
    return keep.strip("._") or "x"


def _atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _load_imported(root: Path) -> dict[str, Any]:
    path = root / "imported.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_imported(root: Path, state: dict[str, Any]) -> None:
    try:
        _atomic_json(root / "imported.json", state)
    except OSError:
        pass


def _volume_key(root: Path) -> str:
    if os.name == "nt":
        try:
            serial = ctypes.c_ulong(0)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(str(root)),
                None, 0, ctypes.byref(serial), None, None, None, 0,
            )
            if ok:
                return f"vol:{serial.value:08X}"
        except Exception:
            pass
    return f"path:{str(root).lower()}"


def _drive_type(root: Path) -> int:
    if os.name != "nt":
        return 0
    try:
        return int(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(str(root))))
    except Exception:
        return 0


def _split_paths(value: str) -> list[Path]:
    roots: list[Path] = []
    for part in value.split(";"):
        if part.strip():
            path = Path(part.strip())
            if path.exists():
                roots.append(path.resolve())
    return roots


def removable_roots() -> list[Path]:
    env_value = os.environ.get("PIPELINE_DAILY_SOURCES", "").strip()
    if env_value:
        return _split_paths(env_value)
    roots: list[Path] = []
    if os.name == "nt":
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for index in range(26):
            if not (mask & (1 << index)):
                continue
            root = Path(f"{chr(65 + index)}:\\")
            if _drive_type(root) == 2 and root.exists():
                roots.append(root)
    seen = {str(p).lower() for p in roots}
    for extra in _split_paths(os.environ.get("PIPELINE_DAILY_EXTRA_SOURCES", "")):
        if str(extra).lower() not in seen:
            roots.append(extra)
            seen.add(str(extra).lower())
    return roots


def _iter_images(root: Path) -> Iterable[Path]:
    for dirpath, dirnames, filenames in os.walk(root, topdown=True):
        dirnames[:] = [
            name for name in dirnames
            if name not in SKIP_DIRS and not name.startswith(".")
        ]
        for filename in filenames:
            if filename.startswith("._") or filename.startswith("."):
                continue
            path = Path(dirpath) / filename
            if path.suffix.lower() in IMAGE_SUFFIXES:
                yield path


def _read_manifest(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    try:
        with path.open("r", newline="", encoding="utf-8") as handle:
            return [dict(row) for row in csv.DictReader(handle)]
    except (OSError, csv.Error):
        return []


def _write_manifest(path: Path, rows: list[dict[str, str]]) -> None:
    tmp = path.with_name(f"{path.name}.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in MANIFEST_FIELDS})
    os.replace(tmp, path)


def _next_number(batch_dir: Path, date_key: str, rows: list[dict[str, str]]) -> int:
    highest = 0
    names = [row.get("name", "") for row in rows]
    if batch_dir.is_dir():
        names.extend(p.name for p in batch_dir.iterdir() if p.is_file())
    prefix = f"{date_key}_"
    for name in names:
        if not name.startswith(prefix):
            continue
        match = NAME_RE.match(name)
        if match:
            try:
                highest = max(highest, int(match.group(1)))
            except ValueError:
                pass
    return highest + 1


def _copy_with_hash(src: Path, dest: Path, *digests) -> None:
    tmp = dest.with_name(dest.name + ".part")
    with src.open("rb") as reader, tmp.open("wb") as writer:
        while True:
            chunk = reader.read(1 << 20)
            if not chunk:
                break
            for digest in digests:
                digest.update(chunk)
            writer.write(chunk)
        writer.flush()
        os.fsync(writer.fileno())
    shutil.copystat(src, tmp)
    os.replace(tmp, dest)


def import_sources(
    root: Path | None = None,
    sources: Iterable[Path] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    root = (root or default_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    date_key = (now or _now()).strftime("%Y-%m-%d")
    batch_dir = root / date_key
    batch_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = batch_dir / "manifest.csv"

    with _LOCK:
        state = _load_imported(root)
        rows = _read_manifest(manifest_path)
        next_num = _next_number(batch_dir, date_key, rows)
        source_list = list(sources) if sources is not None else removable_roots()
        candidates: list[tuple[float, str, Path, Path, str, os.stat_result]] = []
        for source in source_list:
            try:
                source = source.resolve()
            except OSError:
                continue
            if not source.is_dir():
                continue
            root_key = _volume_key(source)
            for path in _iter_images(source):
                try:
                    stat = path.stat()
                    rel = path.relative_to(source).as_posix()
                except (OSError, ValueError):
                    continue
                key_source = f"{root_key}|{rel.lower()}|{stat.st_size}|{stat.st_mtime_ns}"
                key = hashlib.sha1(key_source.encode("utf-8", "surrogatepass")).hexdigest()
                if key in state:
                    continue
                candidates.append((stat.st_mtime, rel.lower(), path, source, rel, stat))
        candidates.sort(key=lambda item: (item[0], item[1]))
        seen_hashes: dict[str, str] = {}
        for row in rows:
            sha = str(row.get("sha256") or "").strip()
            if sha:
                seen_hashes.setdefault(sha, str(row.get("name") or ""))
        for record in state.values():
            if isinstance(record, dict):
                sha = str(record.get("sha256") or "").strip()
                if sha:
                    seen_hashes.setdefault(sha, str(record.get("name") or ""))
        added: list[dict[str, str]] = []
        duplicates = 0
        state_changed = False
        for _mtime, _rel_key, path, source, rel, stat in candidates:
            key_source = f"{_volume_key(source)}|{rel.lower()}|{stat.st_size}|{stat.st_mtime_ns}"
            key = hashlib.sha1(key_source.encode("utf-8", "surrogatepass")).hexdigest()
            if key in state:
                continue
            digest = hashlib.sha256()
            try:
                with path.open("rb") as handle:
                    while True:
                        chunk = handle.read(1 << 20)
                        if not chunk:
                            break
                        digest.update(chunk)
            except OSError as exc:
                _log(f"read failed {path}: {exc}")
                continue
            sha = digest.hexdigest()
            if sha in seen_hashes:
                duplicates += 1
                state[key] = {
                    "batch": date_key,
                    "duplicate": True,
                    "duplicateOf": seen_hashes[sha],
                    "originalName": path.name,
                    "importedAt": datetime.now().isoformat(timespec="seconds"),
                }
                state_changed = True
                continue
            suffix = path.suffix.lower()
            if suffix not in IMAGE_SUFFIXES:
                suffix = ".jpg"
            name = f"{date_key}_{next_num:04d}{suffix}"
            next_num += 1
            dest = batch_dir / name
            copy_digest = hashlib.sha256()
            copy_sha1 = hashlib.sha1()
            try:
                _copy_with_hash(path, dest, copy_digest, copy_sha1)
            except OSError as exc:
                _log(f"copy failed {path}: {exc}")
                continue
            row = {
                "name": name,
                "originalName": path.name,
                "source": str(source),
                "sourceKey": rel,
                "size": str(stat.st_size),
                "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "importedAt": datetime.now().isoformat(timespec="seconds"),
                "sha256": copy_digest.hexdigest(),
                "sha1": copy_sha1.hexdigest(),
            }
            rows.append(row)
            added.append(row)
            seen_hashes[sha] = name
            state[key] = {
                "batch": date_key,
                "name": name,
                "originalName": path.name,
                "sha256": sha,
                "sha1": copy_sha1.hexdigest(),
                "importedAt": row["importedAt"],
                "bytes": stat.st_size,
            }
            state_changed = True
        if added:
            _write_manifest(manifest_path, rows)
        if state_changed:
            _save_imported(root, state)
        if added or duplicates:
            _log(
                f"imported {len(added)} image(s), skipped {duplicates} duplicate(s) "
                f"into {batch_dir.name} (total {len(rows)})"
            )
        result = {
            "ok": True,
            "date": date_key,
            "folder": str(batch_dir),
            "imported": len(added),
            "duplicates": duplicates,
            "files": len(rows),
            "added": [row["name"] for row in added],
            "sources": [str(p) for p in source_list],
        }
        return result


def batch_files(root: Path, date_key: str) -> list[Path]:
    folder = root / date_key
    if not folder.is_dir():
        return []
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and not p.name.endswith(".part")
    )


def ensure_zip(root: Path | None = None, date_key: str | None = None) -> dict[str, Any]:
    root = (root or default_root()).resolve()
    date_key = date_key or _now().strftime("%Y-%m-%d")
    if not DATE_RE.match(date_key):
        raise ValueError("invalid date key")
    batch_dir = root / date_key
    files = batch_files(root, date_key)
    if not files:
        return {"ok": False, "date": date_key, "files": 0, "zip": ""}
    out = root / f"{date_key}.zip"
    newest = max(p.stat().st_mtime for p in files)

    def _needs_rebuild() -> bool:
        if not out.is_file():
            return True
        try:
            with zipfile.ZipFile(out) as zf:
                names = set(zf.namelist())
            expected = {f"{date_key}/{p.name}" for p in files}
            return out.stat().st_mtime < newest - 1 or names != expected
        except (OSError, zipfile.BadZipFile):
            return True

    rebuild = _needs_rebuild()
    if rebuild:
        # Serialize rebuilds: the watcher and /api/daily/finalize can race, and
        # two writers on one .part file corrupt the day zip. Re-check inside the
        # lock so a waiter reuses the fresh zip.
        with _ZIP_LOCK:
            rebuild = _needs_rebuild()
            if rebuild:
                tmp = out.with_name(
                    f"{out.name}.{os.getpid()}.{threading.get_ident()}.part"
                )
                try:
                    with zipfile.ZipFile(
                        tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True
                    ) as zf:
                        for path in files:
                            zf.write(path, arcname=f"{date_key}/{path.name}")
                    os.replace(tmp, out)
                finally:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                _log(f"zipped {len(files)} file(s) -> {out.name} ({out.stat().st_size} bytes)")
    image_count = sum(1 for p in files if p.suffix.lower() in IMAGE_SUFFIXES)
    return {
        "ok": True,
        "date": date_key,
        "folder": str(batch_dir),
        "files": image_count,
        "entries": len(files),
        "zip": str(out),
        "bytes": out.stat().st_size,
        "mtime": out.stat().st_mtime,
        "built": rebuild,
    }


def find_latest(root: Path | None = None) -> str:
    root = (root or default_root()).resolve()
    today = _now().strftime("%Y-%m-%d")
    if batch_files(root, today):
        return today
    dates = []
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir() and DATE_RE.match(child.name) and batch_files(root, child.name):
                dates.append(child.name)
    return max(dates) if dates else today


def status(root: Path | None = None, date_key: str | None = None) -> dict[str, Any]:
    root = (root or default_root()).resolve()
    date_key = date_key or _now().strftime("%Y-%m-%d")
    files = batch_files(root, date_key)
    zip_path = root / f"{date_key}.zip"
    return {
        "ok": True,
        "root": str(root),
        "date": date_key,
        "folder": str(root / date_key),
        "files": sum(1 for p in files if p.suffix.lower() in IMAGE_SUFFIXES),
        "images": sum(1 for p in files if p.suffix.lower() in IMAGE_SUFFIXES),
        "folderFiles": len(files),
        "zip": str(zip_path),
        "zipExists": zip_path.is_file(),
        "zipBytes": zip_path.stat().st_size if zip_path.is_file() else 0,
        "zipMtime": zip_path.stat().st_mtime if zip_path.is_file() else 0,
        "latest": find_latest(root),
        "watcher": bool(_THREAD and _THREAD.is_alive()),
        "recentLog": _LOG[-10:],
    }


def _watch_loop(root: Path, interval: float, stop_hour: int) -> None:
    zipped_date = ""
    try:
        latest = find_latest(root)
        if latest and latest != _now().strftime("%Y-%m-%d") and batch_files(root, latest):
            ensure_zip(root, latest)
    except Exception as exc:
        _log(f"startup finalize error: {exc}")
    while not _STOP.is_set():
        try:
            result = import_sources(root)
            now = _now()
            date_key = now.strftime("%Y-%m-%d")
            if stop_hour >= 0 and now.hour >= stop_hour and zipped_date != date_key:
                info = ensure_zip(root, date_key)
                if info.get("ok"):
                    zipped_date = date_key
        except Exception as exc:
            _log(f"watch error: {exc}")
        _STOP.wait(interval)


def start_watcher(root: Path | None = None, interval: float | None = None) -> bool:
    global _THREAD
    if os.environ.get("PIPELINE_DAILY_AUTO", "1") == "0":
        return False
    if _THREAD and _THREAD.is_alive():
        return True
    root = (root or default_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        interval = float(interval if interval is not None else os.environ.get("PIPELINE_DAILY_INTERVAL", "15"))
    except ValueError:
        interval = 15.0
    try:
        stop_hour = int(os.environ.get("PIPELINE_DAILY_STOP_HOUR", "17"))
    except ValueError:
        stop_hour = 17
    _STOP.clear()
    _THREAD = threading.Thread(
        target=_watch_loop, args=(root, max(1.0, interval), stop_hour),
        name="daily-batch-watcher", daemon=True,
    )
    _THREAD.start()
    _log(f"watcher started on {root} (every {max(1.0, interval):g}s)")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Daily USB image batch importer")
    parser.add_argument("action", choices=["import", "zip", "status", "watch"])
    parser.add_argument("--root", default="")
    parser.add_argument("--date", default="")
    parser.add_argument("--source", action="append", default=[])
    parser.add_argument("--interval", type=float, default=15.0)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve() if args.root else default_root()
    sources = [Path(p) for p in args.source] if args.source else None
    if args.action == "import":
        result = import_sources(root, sources=sources)
    elif args.action == "zip":
        date_key = args.date or find_latest(root)
        result = ensure_zip(root, date_key)
    elif args.action == "status":
        result = status(root, args.date or None)
    else:
        _log(f"watching {root}; Ctrl+C to stop")
        try:
            while True:
                import_sources(root, sources=sources)
                time.sleep(max(1.0, args.interval))
        except KeyboardInterrupt:
            pass
        result = status(root, args.date or None)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

