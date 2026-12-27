"""Problems found by the audit of December 2026: devices that do not open, devices that come back, a writer that fails."""
from __future__ import annotations

from meetmerge.audio import recorder as rec_mod
from meetmerge.contracts.recorder import DeviceChanged, RecorderProblem, RecorderState
from meetmerge.contracts.types import StreamKind

MIC = StreamKind.MIC
FIXED = "{0.0.1.00000000}.{fake-mic-fixed}"


def test_a_chosen_device_that_does_not_open_does_not_cut_the_recording(rig):
    rig.backend.add_device(FIXED, "Desk Microphone", MIC)
    rig.backend.fail_open.add(FIXED) if hasattr(rig.backend.fail_open, "add") else rig.backend.fail_open.append(FIXED)
    rig.start(mic_device_id=FIXED)
    rig.run(60.0)
    restarts = [e for e in rig.journal_events() if e.get("kind") in ("stream_restarted", "device_changed", "stream_lost")]
    assert len(restarts) <= 2 and len(rig.backend.sources[MIC]) <= 10, restarts
    rig.backend.fail_open.remove(FIXED)  # the other program lets go of it
    rig.run(90.0)
    assert rig.of(DeviceChanged)[-1].new_name == "Desk Microphone"


def test_a_device_that_comes_back_is_looked_for_again(rig):
    headset = "{0.0.1.00000000}.{fake-mic-3}"
    rig.start()
    rig.run(2.0)
    rig.backend.remove_device(rig.backend.default_id(MIC))
    rig.backend.add_device(headset, "Headset", MIC, default=True, known=False)
    rig.run(4.0)
    assert rig.of(DeviceChanged)[-1].new_name == "Headset"
    rig.backend.remove_device(headset)
    rig.run(2.0)
    rig.backend.devices[headset].present, rig.backend.devices[headset].known = True, False
    rig.backend.set_default(MIC, headset)
    rig.run(rec_mod.RESCAN_MIN_SECONDS + 5.0)
    assert rig.of(DeviceChanged)[-1].new_name == "Headset"


def test_when_nothing_can_be_written_the_recording_ends_and_is_saved(rig, monkeypatch):
    rig.start()
    rig.run(2.0)
    normal = rig.rec._tick_locked

    def broken(s):
        raise ValueError("bug")

    monkeypatch.setattr(rig.rec, "_tick_locked", broken)
    rig.run(1.0)
    monkeypatch.setattr(rig.rec, "_tick_locked", normal)
    rig.run(1.0)
    assert rig.rec.state() is RecorderState.RECORDING  # a short problem does not end the meeting
    monkeypatch.setattr(rig.rec, "_tick_locked", broken)
    rig.run(0.1 * rec_mod.MAX_TICK_FAILURES + 1.0)
    assert rig.rec.state() is RecorderState.IDLE
    assert [e.fatal for e in rig.of(RecorderProblem)] == [False]
    assert (rig.folder / "system.wav").exists()
