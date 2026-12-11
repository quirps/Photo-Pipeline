"""Learning loop: capture context, feedback dedupe, slots, aggregate."""
from __future__ import annotations

import pytest

from learning import LearningStore


@pytest.fixture
def learning(tmp_path):
    return LearningStore(tmp_path / "learning")


def _new_frame(appmod, barcode):
    appmod.STORE.add_frame(
        barcode,
        {"name": f"{barcode}.jpg", "path": str(appmod.STORAGE / f"{barcode}.jpg")},
    )
    return appmod.STORE.get(barcode)["frames"][-1]["frameId"]


def test_capture_context_round_trips(appmod, learning, make_barcode):
    bc = make_barcode("LRN")
    fid = _new_frame(appmod, bc)
    context = {
        "device": {"model": "S21"},
        "settings": {"zoom": 2.0, "focusDiopters": 2.5, "evValue": -0.3},
        "raw": {"exposureTimeNs": 8000000, "sensorSensitivity": 400},
    }
    stored = learning.record_capture_context(bc, fid, context, appmod.STORE)
    assert stored["device"]["model"] == "S21"
    frame = next(f for f in appmod.STORE.get(bc)["frames"] if f["frameId"] == fid)
    assert frame["capture"]["settings"]["zoom"] == 2.0

    samples = learning.samples()
    assert len(samples) == 1
    assert samples[0]["normalized"]["zoom"] == 2.0


def test_stage_done_and_decision_update_outcome(appmod, learning, make_barcode):
    bc = make_barcode("LRN2")
    fid = _new_frame(appmod, bc)
    appmod.STORE.update_frame(
        bc,
        fid,
        stage={"status": "done", "id": f"{bc}-s", "rule": {"ok": True, "verdict": "pass"}},
    )
    learning.on_stage_done(bc, fid, appmod.STORE)
    assert learning.samples()[0]["outcome"] == "staged"

    appmod.STORE.set_decision(bc, fid, "approved")
    learning.on_decision(bc, fid, "approved", appmod.STORE)
    sample = learning.samples()[0]
    assert sample["outcome"] == "accepted"
    assert learning.summary()["aggregate"]["overall"]["accepted"] == 1


def test_feedback_dedupe_and_query(appmod, learning, make_barcode):
    bc = make_barcode("LRN3")
    fid = _new_frame(appmod, bc)
    payload = {
        "part": bc,
        "frameId": fid,
        "kind": "lighting",
        "text": "too dark",
        "slotIndex": 1,
        "imageHash": "abc12345",
    }
    first = learning.record_feedback(payload, appmod.STORE)
    assert first["ok"] is True and first["duplicate"] is False
    repeat = learning.record_feedback(payload, appmod.STORE)
    assert repeat["duplicate"] is True

    events = learning.feedback_events(part=bc)
    assert len(events) == 1
    assert events[0]["kind"] == "lighting"
    assert learning.summary()["feedbackEvents"] >= 1


def test_slot_order_versions(learning):
    first = learning.set_slot_order("P1", {"order": ["0001", "0002"], "slots": []})
    second = learning.set_slot_order("P1", {"order": ["0002", "0001"], "slots": []})
    assert second["version"] == first["version"] + 1
    assert second["previousOrder"] == ["0001", "0002"]
    assert learning.get_slot_order("P1")["order"] == ["0002", "0001"]
