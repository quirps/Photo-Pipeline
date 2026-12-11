"""Concurrency: unique frame ids and a valid items.json under parallel ingest."""
from __future__ import annotations

import json
import threading

from helpers import encode_jpeg, noise_scene


def test_parallel_ingest_unique_ids(appmod, make_barcode):
    bc = make_barcode("RACE")
    paths = []
    for i in range(10):
        image, _ = noise_scene(i, w=64, h=64)
        path = appmod.STORAGE / f"race_{bc}_{i}.jpg"
        path.write_bytes(encode_jpeg(image))
        paths.append(path)

    errors: list[BaseException] = []

    def worker(path):
        try:
            appmod.ingest_frame(path, bc, fast=True)
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(p,)) for p in paths]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors

    frames = appmod.STORE.get(bc)["frames"]
    ids = [frame["frameId"] for frame in frames]
    assert len(ids) == len(paths) == 10
    assert len(set(ids)) == 10
    # The persisted store must still be valid JSON.
    data = json.loads((appmod.DATA_ROOT / "items.json").read_text(encoding="utf-8"))
    assert bc in data["items"]
