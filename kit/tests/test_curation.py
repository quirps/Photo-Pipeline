"""Curation store: selection, relay bookkeeping, pending signature."""
from __future__ import annotations

from curation import CurationStore


def test_selection_and_relay_lifecycle(tmp_path):
    store = CurationStore(tmp_path / "curation.json")
    entry = store.set_selection("PART1", ["0001", "0002", ""])
    assert entry["frameIds"] == ["0001", "0002"]

    # Relay with the same ids clears pending.
    relayed = store.mark_relayed("PART1", ["0001", "0002"])
    assert relayed["relayedFrameIds"] == ["0001", "0002"]
    assert relayed["relayedSignature"] == CurationStore.signature(["0001", "0002"])

    # Changing the selection makes the part pending again.
    changed = store.set_selection("PART1", ["0001", "0002", "0003"])
    assert changed["relayedSignature"] != CurationStore.signature(changed["frameIds"])

    cleared = store.clear_relayed("PART1")
    assert cleared["relayedAt"] is None
    assert cleared["relayedFrameIds"] == []
    assert cleared["relayedSignature"] is None
    assert cleared["frameIds"] == ["0001", "0002", "0003"]  # selection preserved


def test_persistence_and_reset(tmp_path):
    path = tmp_path / "curation.json"
    first = CurationStore(path)
    first.set_selection("PART2", ["0009"])
    del first

    second = CurationStore(path)
    assert second.get("PART2")["frameIds"] == ["0009"]
    second.reset("PART2")
    assert second.get("PART2") is None


def test_signature_is_order_sensitive():
    assert CurationStore.signature(["a", "b"]) != CurationStore.signature(["b", "a"])
    assert CurationStore.signature([]) == CurationStore.signature([])
