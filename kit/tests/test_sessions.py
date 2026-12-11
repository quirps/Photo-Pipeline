"""Session store lifecycle: snapshots, image dedupe, day guard, prune."""
from __future__ import annotations

import base64
import json

import numpy as np
import pytest

import sessions as sessions_mod
from helpers import encode_png, noise_scene
from sessions import SessionStore


def _data_url(seed: int = 0) -> str:
    image, _ = noise_scene(seed, w=32, h=32)
    return "data:image/png;base64," + base64.b64encode(encode_png(image)).decode()


def test_create_and_list(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    a = store.create("first")
    b = store.create("second")
    assert a["id"] != b["id"]
    listed = store.list()["sessions"]
    assert {a["id"], b["id"]} <= {entry["id"] for entry in listed}


def test_put_image_and_snapshot_reference(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    sid = store.create()["id"]
    store.put_image(sid, "abc12345", _data_url(1))
    snap = store.snapshot(
        sid,
        [{"partNumber": "P1", "title": "Part", "images": [{"hash": "abc12345"}]}],
    )
    assert snap["imageCount"] == 1
    got = store.get(sid)
    assert got["imageCount"] == 1
    assert got["cards"][0]["images"][0]["url"] == f"/api/sessions/{sid}/image/abc12345"
    assert store.image_path(sid, "abc12345").is_file()


def test_empty_snapshot_guard(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    sid = store.create()["id"]
    store.put_image(sid, "abc12345", _data_url(2))
    store.snapshot(sid, [{"partNumber": "P1", "images": [{"hash": "abc12345"}]}])
    with pytest.raises(ValueError):
        store.snapshot(sid, [])
    # Explicit clear is allowed.
    assert store.snapshot(sid, [], allow_empty=True)["imageCount"] == 0
    assert store.get(sid)["imageCount"] == 0


def test_invalid_hash_and_data_url_rejected(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    sid = store.create()["id"]
    with pytest.raises(ValueError):
        store.put_image(sid, "bad hash", _data_url(3))
    with pytest.raises(ValueError):
        store.put_image(sid, "goodhash1", "notadataurl")


def test_previous_day_session_purged_when_today_exists(tmp_path):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    # Create a stale previous-day session on disk.
    old_id = "2000-01-01-001"
    old_dir = root / old_id
    old_dir.mkdir(parents=True)
    (old_dir / "session.json").write_text(
        json.dumps(
            {
                "id": old_id,
                "seq": 1,
                "day": "2000-01-01",
                "label": "old",
                "createdAt": "2000-01-01T00:00:00+00:00",
                "updatedAt": "2000-01-01T00:00:00+00:00",
                "cards": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        store.snapshot(old_id, [])
    store.create()  # establishes today
    store.list()  # triggers guard
    assert not old_dir.exists()


def test_corrupt_session_removed(tmp_path):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    broken = root / "broken-001"
    broken.mkdir(parents=True)
    (broken / "session.json").write_text("{not json", encoding="utf-8")
    store.create()
    store.list()
    assert not broken.exists()
