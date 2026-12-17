"""Daily USB batch importer: new names, dedupe, manifest, zip."""
from __future__ import annotations

import csv
import os
import zipfile
from datetime import datetime
from pathlib import Path

import daily_batch


def _make_tree(root: Path, files: dict[str, tuple[bytes, float]]) -> None:
    for rel, (data, mtime) in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (mtime, mtime))


def test_import_renames_merges_and_dedupes(tmp_path):
    source = tmp_path / "usb"
    root = tmp_path / "daily"
    _make_tree(source, {
        "DCIM/103CANON/IMG_0002.JPG": (b"second", 1700000200),
        "DCIM/103CANON/IMG_0001.JPG": (b"first", 1700000100),
        "DCIM/104CANON/IMG_0001.JPG": (b"other-folder", 1700000300),
        "MISC/notes.txt": (b"ignore", 1700000000),
    })
    first = daily_batch.import_sources(root, sources=[source], now=datetime(2026, 12, 14, 9, 30))
    assert first["imported"] == 3
    folder = root / "2026-12-14"
    names = sorted(p.name for p in folder.iterdir() if p.suffix != ".csv")
    assert names == [
        "2026-12-14_0001.jpg",
        "2026-12-14_0002.jpg",
        "2026-12-14_0003.jpg",
    ]
    assert (folder / names[0]).read_bytes() == b"first"
    assert (folder / names[1]).read_bytes() == b"second"
    assert (folder / names[2]).read_bytes() == b"other-folder"

    with (folder / "manifest.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 3
    assert rows[0]["originalName"] == "IMG_0001.JPG"
    assert rows[0]["sourceKey"] == "DCIM/103CANON/IMG_0001.JPG"
    assert all(len(row["sha256"]) == 64 for row in rows)

    again = daily_batch.import_sources(root, sources=[source], now=datetime(2026, 12, 14, 9, 31))
    assert again["imported"] == 0 and again["files"] == 3

    _make_tree(source, {"DCIM/103CANON/IMG_0003.JPG": (b"third", 1700000400)})
    later = daily_batch.import_sources(root, sources=[source], now=datetime(2026, 12, 14, 10, 0))
    assert later["imported"] == 1
    assert later["added"] == ["2026-12-14_0004.jpg"]

    info = daily_batch.ensure_zip(root, "2026-12-14")
    assert info["ok"] and info["files"] == 4
    zip_path = Path(info["zip"])
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        entries = set(zf.namelist())
    assert "2026-12-14/2026-12-14_0001.jpg" in entries
    assert "2026-12-14/2026-12-14_0004.jpg" in entries
    assert "2026-12-14/manifest.csv" in entries

    again_zip = daily_batch.ensure_zip(root, "2026-12-14")
    assert again_zip["ok"] and again_zip["built"] is False


def test_latest_and_status(tmp_path):
    root = tmp_path / "daily"
    source = tmp_path / "usb"
    _make_tree(source, {"DCIM/IMG_0001.JPG": (b"day1", 1700000100)})
    daily_batch.import_sources(root, sources=[source], now=datetime(2026, 12, 13, 12, 0))
    assert daily_batch.find_latest(root) == "2026-12-13"
    st = daily_batch.status(root, "2026-12-13")
    assert st["files"] == 1 and st["images"] == 1 and st["zipExists"] is False
    assert daily_batch.ensure_zip(root, "2026-12-13")["ok"]
    st = daily_batch.status(root, "2026-12-13")
    assert st["zipExists"] is True and st["zipBytes"] > 0


def test_content_duplicates_are_skipped_across_sources(tmp_path):
    source_a = tmp_path / "cardA"
    source_b = tmp_path / "cardB"
    root = tmp_path / "daily"
    _make_tree(source_a, {"IMG_0001.JPG": (b"same", 1700000100), "IMG_0002.JPG": (b"two", 1700000200)})
    _make_tree(source_b, {"IMG_0001.JPG": (b"same", 1700000100), "IMG_0003.JPG": (b"three", 1700000300)})
    result = daily_batch.import_sources(
        root, sources=[source_a, source_b], now=datetime(2026, 12, 14, 9, 30)
    )
    assert result["imported"] == 3
    assert result["duplicates"] == 1
    folder = root / "2026-12-14"
    names = sorted(p.name for p in folder.glob("*.jpg"))
    assert names == [
        "2026-12-14_0001.jpg",
        "2026-12-14_0002.jpg",
        "2026-12-14_0003.jpg",
    ]
    again = daily_batch.import_sources(
        root, sources=[source_a, source_b], now=datetime(2026, 12, 14, 9, 31)
    )
    assert again["imported"] == 0 and again["duplicates"] == 0


def test_daily_routes(client, appmod, tmp_path, monkeypatch):
    root = tmp_path / "daily"
    source = tmp_path / "usb"
    _make_tree(source, {"DCIM/IMG_0001.JPG": (b"route", 1700000100)})
    monkeypatch.setattr(appmod, "DAILY_ROOT", root)
    monkeypatch.setenv("PIPELINE_DAILY_SOURCES", str(source))
    status = client.get("/api/daily/status").json()
    assert status["ok"] and Path(status["root"]).resolve() == root.resolve()
    imported = client.post("/api/daily/import").json()
    assert imported["ok"] and imported["imported"] == 1
    finalized = client.post("/api/daily/finalize", json={}).json()
    assert finalized["ok"] and finalized["files"] == 1
    resp = client.get("/api/daily/latest.zip")
    assert resp.status_code == 200
    assert resp.content[:2] == b"PK"
    assert client.get("/api/daily/status?date=bad").status_code == 400
