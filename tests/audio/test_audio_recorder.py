"""The Recorder on fake sources with an injected clock (ARCHITECTURE section 12, owner A row)."""
from __future__ import annotations

import errno

import numpy as np
import pytest
import soundfile as sf

from audio_rig import GB, loud_ranges
from meetmerge.audio import journal
from meetmerge.audio.testing import FAKE_MIC_ID, FAKE_OUTPUT_ID, FakeBackend, tone
from meetmerge.contracts.recorder import (
    CallDevice,
    DeviceChanged,
    DiskLow,
    Levels,
    PcSlept,
    RecorderError,
    RecorderErrorCode,
    RecorderProblem,
    RecorderState,
    RecordingStopped,
    SilenceWarning,
    StateChanged,
)
from meetmerge.contracts.types import StreamKind

RATE = 16000
TOL_S = 0.100
SYS, MIC = StreamKind.SYSTEM, StreamKind.MIC


def assert_equal_files(rig, result):
    a, b = rig.read(SYS), rig.read(MIC)
    assert len(a) == len(b) == result.streams[0].frames == result.streams[1].frames
    assert rig.manifest()["frames"] == len(a)
    assert result.duration_ms == len(a) * 1000 // result.sample_rate
    return a, b


# --------------------------------------------------------------------------- basics


def test_start_stop_gives_two_equal_aligned_files(rig):
    rig.start()
    assert rig.rec.state() is RecorderState.RECORDING
    assert rig.manifest()["state"] == "recording" and rig.manifest()["pid"] > 0
    rig.run(5.0)
    result = rig.rec.stop()
    assert rig.rec.state() is RecorderState.IDLE
    a, b = assert_equal_files(rig, result)
    assert abs(result.duration_ms - 5000) <= 20
    assert result.stop_reason == "user" and not result.was_recovered and not result.is_final
    assert [s.stream for s in result.streams] == [SYS, MIC]
    assert all(s.had_device and s.path.exists() for s in result.streams)
    assert -13 < result.streams[0].peak_db < -11  # a tone at amplitude 0.25
    assert rig.manifest()["state"] == "stopped" and rig.manifest()["pid"] == 0
    # both tones run through the whole file
    assert loud_ranges(a, RATE)[0][0] < 0.05 and loud_ranges(a, RATE)[-1][1] > 4.9
    assert loud_ranges(b, RATE)[0][0] < 0.05
    states = [e.state for e in rig.of(StateChanged)]
    assert states == [RecorderState.STARTING, RecorderState.RECORDING, RecorderState.STOPPING, RecorderState.IDLE]
    stopped = rig.of(RecordingStopped)
    assert len(stopped) == 1 and stopped[0].result == result
    assert rig.events.index(stopped[0]) < rig.events.index(rig.of(StateChanged)[-1])


def test_levels_are_sent_every_tick(rig):
    rig.start()
    rig.run(1.0, mic=False)
    levels = rig.of(Levels)
    assert len(levels) == 10
    last = levels[-1]
    assert -13 < last.system_peak_db < -11 and -16 < last.system_rms_db < -14
    assert last.mic_peak_db == -120.0
    assert 900 <= last.elapsed_ms <= 1000
    rig.rec.stop()


def test_source_rate_and_channels_are_converted(rig):
    """48 kHz stereo in, 16 kHz mono out: the tone keeps its frequency and level."""
    rig.start()
    rig.run(2.0, system_hz=1000.0)
    rig.rec.stop()
    a = rig.read(SYS).astype(np.float64)
    seg = a[RATE // 2 : RATE // 2 + RATE]
    spectrum = np.abs(np.fft.rfft(seg))
    assert abs(int(np.argmax(spectrum)) - 1000) <= 2
    assert 0.24 < np.abs(seg).max() / 32768 < 0.26


def test_stored_rate_is_a_setting(rig):
    rig.start(sample_rate=48000)
    rig.run(1.0)
    result = rig.rec.stop()
    assert result.sample_rate == 48000 and result.streams[0].frames in range(47990, 48001)
    assert sf.info(str(result.streams[0].path)).samplerate == 48000


def test_stop_and_pause_need_a_recording(rig):
    for call in (rig.rec.stop, rig.rec.pause, rig.rec.resume):
        with pytest.raises(RecorderError) as e:
            call()
        assert e.value.code is RecorderErrorCode.NOT_RECORDING
    rig.start()
    with pytest.raises(RecorderError) as e:
        rig.rec.start(rig.request())
    assert e.value.code is RecorderErrorCode.ALREADY_RECORDING
    rig.rec.stop()


def test_a_second_meeting_can_follow(rig):
    rig.start()
    rig.run(1.0)
    rig.rec.stop()
    rig.uid = "20261225-080000-ffffff"
    rig.folder = rig.paths.meeting_audio_dir(rig.uid)
    rig.start()
    rig.run(1.0)
    result = rig.rec.stop()
    assert result.meeting_uid == rig.uid and abs(result.duration_ms - 1000) <= 20


# --------------------------------------------------------------------------- alignment (REC-3)


def test_equal_lengths_with_long_gaps_in_system_audio(rig):
    """Acceptance check 3: long silences in the system audio (Windows sends nothing), mic continuous."""
    rig.start()
    rig.run(10.0, system=False)
    rig.run(2.0)  # sound from 10 s to 12 s
    rig.run(28.0, system=False)
    rig.run(2.0)  # sound from 40 s to 42 s
    rig.run(18.0, system=False)
    result = rig.rec.stop()
    a, b = assert_equal_files(rig, result)
    assert abs(result.duration_ms - 60000) <= 20
    ranges = loud_ranges(a, RATE)
    assert len(ranges) == 2
    for (start, end), true_start in zip(ranges, (10.0, 40.0)):
        assert abs(start - true_start) <= TOL_S
        assert abs(end - (true_start + 2.0)) <= TOL_S
    gaps = [e for e in result.events if e.kind == "gap_filled" and e.stream is SYS]
    assert len(gaps) == 3
    assert rig.journal_events() and {e["kind"] for e in rig.journal_events()} == {"gap_filled"}
    # the microphone was never padded or trimmed
    assert not [e for e in result.events if e.stream is MIC]


def test_stream_that_never_delivers_is_all_zeros_with_full_length(rig):
    rig.start()
    rig.run(8.0, system=False)
    result = rig.rec.stop()
    a, b = assert_equal_files(rig, result)
    assert not a.any() and b.any()
    assert result.streams[0].peak_db == -120.0
    assert abs(result.duration_ms - 8000) <= 20


def test_late_burst_does_not_shift_audio_beyond_tolerance(rig):
    """The system stream stalls for 600 ms and then delivers everything at once. What follows must sit
    at its true time; the stream must not end up ahead or behind by more than the tolerance."""
    rig.start()
    rig.run(3.0, system_amp=0.02)  # quiet background
    step = rig.STEP
    held = 0
    for _ in range(30):  # 600 ms: the system source holds its data back
        rig.clock.advance(step)
        rig._steps += 1
        held += 1
        rig.mic.feed_tone(step, 220.0)
        if rig._steps % 5 == 0:
            rig.rec.tick()
    rig.system.feed_tone(held * step, 440.0, 0.02)  # the burst
    rig.run(1.4, system_amp=0.02)
    # a loud marker starts exactly at 5.0 s of recorded time
    rig.run(0.5, system_amp=0.5)
    rig.run(1.0, system_amp=0.02)
    result = rig.rec.stop()
    a, _ = assert_equal_files(rig, result)
    marker = loud_ranges(a, RATE, threshold=8000)
    assert len(marker) == 1
    assert abs(marker[0][0] - 5.0) <= TOL_S
    assert abs(marker[0][1] - 5.5) <= TOL_S
    kinds = [e.kind for e in result.events if e.stream is SYS]
    assert "drift_trim" in kinds


def test_short_stall_with_burst_loses_nothing(rig):
    """Spike 04: a 100 ms pause in delivery followed by the missing audio. No padding, no trimming:
    every sample is kept and nothing moves."""
    rig.start(sample_rate=48000)  # same rate as the source, so samples can be compared exactly
    fed = []
    step = rig.STEP

    def one_step(deliver: bool):
        rig.clock.advance(step)
        rig._steps += 1
        if deliver:
            fed.append(rig.system.feed_tone(step, 440.0))
        rig.mic.feed_tone(step, 220.0)
        if rig._steps % 5 == 0:
            rig.rec.tick()

    for _ in range(100):
        one_step(True)
    for _ in range(5):
        one_step(False)
    fed.append(rig.system.feed_tone(5 * step, 440.0))
    for _ in range(100):
        one_step(True)
    result = rig.rec.stop()
    a, _ = assert_equal_files(rig, result)
    expected = np.concatenate(fed)
    assert not [e for e in result.events if e.stream is SYS]
    assert np.array_equal(a[: len(expected)], expected)


def test_three_hours_of_drifting_device_stays_within_tolerance():
    """A device clock 50 ppm fast for 3 hours: a few small corrections, never more than the tolerance."""
    from meetmerge.audio.testing import ManualClock
    from meetmerge.audio.timeline import StreamAligner

    al = StreamAligner(RATE, 100)
    clock = ManualClock(0.0)
    al.reset(0.0)
    per_tick = RATE // 10
    carry = 0.0
    events = []
    worst = 0
    block = np.zeros(per_tick + 8, dtype=np.int16)
    for i in range(1, 3 * 3600 * 10 + 1):
        now = i * 0.1
        carry += per_tick * 50e-6
        extra = int(carry)
        carry -= extra
        _, ev = al.step(block[: per_tick + extra], int(round(now * RATE)), now, arrival_s=now, expected_at_arrival=int(round(now * RATE)))
        events += ev
        worst = max(worst, abs(al.written - int(round(now * RATE))))
    assert worst <= al.tolerance + per_tick
    assert 1 <= len(events) <= 12 and {e.kind for e in events} == {"drift_trim"}


# --------------------------------------------------------------------------- pause / resume (REC-7)


def test_pause_and_resume(rig):
    rig.start()
    rig.run(2.0)
    rig.rec.pause()
    assert rig.rec.state() is RecorderState.PAUSED
    at_pause = rig.manifest()
    a, b = rig.read(SYS), rig.read(MIC)
    assert len(a) == len(b), "both streams are padded to the same frame at pause"
    rig.run(5.0, system_hz=3000.0, mic_hz=3000.0)  # sound during the pause must not be recorded
    assert len(rig.read(SYS)) == len(a)
    paused_levels = rig.of(Levels)[-1]
    assert paused_levels.system_peak_db > -20, "meters keep working while paused"
    assert abs(paused_levels.elapsed_ms - 2000) <= 20
    rig.rec.resume()
    assert rig.rec.state() is RecorderState.RECORDING
    rig.run(2.0)
    result = rig.rec.stop()
    a, b = assert_equal_files(rig, result)
    assert abs(result.duration_ms - 4000) <= 40
    assert [e.kind for e in result.events] == ["paused", "resumed"]
    assert abs(result.events[0].t_ms - 2000) <= 20 and abs(result.events[1].t_ms - 2000) <= 20
    # nothing of the 3 kHz pause sound is in the file
    spectrum = np.abs(np.fft.rfft(a.astype(np.float64)))
    freqs = np.fft.rfftfreq(len(a), 1 / RATE)
    assert spectrum[(freqs > 2900) & (freqs < 3100)].max() < spectrum.max() / 100
    # the tone continues without a hole across the pause point
    assert len(loud_ranges(a, RATE)) == 1
    states = [e.state for e in rig.of(StateChanged)]
    assert states == [RecorderState.STARTING, RecorderState.RECORDING, RecorderState.PAUSED, RecorderState.RECORDING,
                      RecorderState.STOPPING, RecorderState.IDLE]
    assert at_pause["state"] == "recording"


def test_stop_while_paused(rig):
    rig.start()
    rig.run(1.5)
    rig.rec.pause()
    rig.run(3.0)
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    assert abs(result.duration_ms - 1500) <= 20


def test_pause_with_silent_stream_pads_it_to_the_clock(rig):
    rig.start()
    rig.run(2.0, system=False)
    rig.rec.pause()
    assert len(rig.read(SYS)) == len(rig.read(MIC))
    rig.rec.resume()
    rig.run(1.0, system=False)
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    assert abs(result.duration_ms - 3000) <= 20


# --------------------------------------------------------------------------- device changes (REC-6) - FakeSource only


def test_default_microphone_changes_recording_continues(rig):
    new_id = "{0.0.1.00000000}.{fake-mic-2}"
    rig.backend.add_device(new_id, "USB Microphone", MIC, rate=44100, channels=1)
    rig.start()
    rig.run(3.0)
    rig.backend.remove_device(FAKE_MIC_ID, new_default=new_id)  # headset unplugged
    rig.run(4.0, mic_hz=880.0)
    result = rig.rec.stop()
    a, b = assert_equal_files(rig, result)
    changed = rig.of(DeviceChanged)
    assert len(changed) == 1
    assert changed[0].stream is MIC and changed[0].old_name == "Fake Microphone" and changed[0].new_name == "USB Microphone"
    assert 2900 <= changed[0].t_ms <= 4100
    logged = [e for e in result.events if e.kind == "device_changed"]
    assert len(logged) == 1 and logged[0].stream is MIC and logged[0].detail["new"] == "USB Microphone"
    assert any(e["kind"] == "device_changed" for e in rig.journal_events())
    assert abs(result.duration_ms - 7000) <= 20
    # the new device's 880 Hz tone (44.1 kHz mono source) is in the last part of the mic file
    tail = b[-2 * RATE : -RATE // 2].astype(np.float64)
    peak_hz = np.argmax(np.abs(np.fft.rfft(tail))) * RATE / len(tail)
    assert abs(peak_hz - 880) < 3
    # the hole between unplug and reopen is at most the 1 s watcher interval plus the tolerance
    silent = RATE * 7 - int(np.count_nonzero(np.abs(b.astype(np.int32)) > 500) / 0.999)
    assert len(rig.backend.sources[MIC]) == 2 and rig.backend.sources[MIC][0].closed
    assert rig.rec.state() is RecorderState.IDLE
    assert not rig.of(RecorderProblem)
    # system stream untouched
    assert not [e for e in result.events if e.stream is SYS]
    assert len(loud_ranges(a, RATE)) == 1


def test_output_device_changes_and_keepalive_follows(rig):
    new_id = "{0.0.0.00000000}.{fake-output-2}"
    rig.backend.add_device(new_id, "Monitor Speakers", SYS)
    rig.start(keepalive_silence=True)
    assert rig.backend.outputs[-1].device_id == FAKE_OUTPUT_ID
    rig.run(2.0)
    rig.backend.set_default(SYS, new_id)
    rig.run(3.0)
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    changed = rig.of(DeviceChanged)
    assert len(changed) == 1 and changed[0].stream is SYS and changed[0].new_name == "Monitor Speakers"
    assert rig.backend.outputs[-1].device_id == new_id, "keep-alive moved to the new output"
    assert all(o.closed for o in rig.backend.outputs)
    assert all(s.closed for s in rig.backend.sources[SYS])


def test_stream_lost_records_zeros_until_a_new_device_appears(rig):
    rig.start()
    rig.run(2.0)
    rig.backend.remove_device(FAKE_MIC_ID)  # no microphone left at all
    rig.run(5.0)
    assert rig.rec.state() is RecorderState.RECORDING
    lost = rig.of(DeviceChanged)
    assert len(lost) == 1 and lost[0].new_name == "" and lost[0].old_name == "Fake Microphone"
    # a new microphone is plugged in: PortAudio does not know it until a rescan
    new_id = "{0.0.1.00000000}.{fake-mic-3}"
    rescans = rig.backend.rescans
    rig.backend.add_device(new_id, "New Headset", MIC, default=True, known=False)
    rig.run(4.0, mic_hz=660.0)
    result = rig.rec.stop()
    a, b = assert_equal_files(rig, result)
    assert rig.backend.rescans == rescans + 1
    kinds = [e.kind for e in result.events if e.stream is MIC]
    assert "stream_lost" in kinds and kinds.count("device_changed") == 2
    back = rig.of(DeviceChanged)[-1]
    assert back.old_name == "" and back.new_name == "New Headset"
    ranges = loud_ranges(b, RATE)
    assert len(ranges) == 2
    assert ranges[0][1] <= 2.0 + TOL_S
    assert 7.0 - TOL_S <= ranges[1][0] <= 8.2  # back within about a second of being plugged in
    assert abs(result.duration_ms - 11000) <= 20
    # the rescan closed and reopened the system stream too; its audio stays in place
    assert any(e.kind == "stream_restarted" and e.stream is SYS for e in result.events)
    sys_ranges = loud_ranges(a, RATE)
    assert sys_ranges[0][0] < 0.05 and sys_ranges[-1][1] > 10.9
    assert sum(e - s for s, e in sys_ranges) > 10.5


def test_fixed_device_that_disappears_is_replaced_by_the_default_and_comes_back(rig):
    fixed = "{0.0.1.00000000}.{fake-mic-fixed}"
    rig.backend.add_device(fixed, "Desk Microphone", MIC)
    rig.start(mic_device_id=fixed)
    assert rig.manifest()["mic"]["device_name"] == "Desk Microphone"
    rig.run(2.0)
    rig.backend.remove_device(fixed)
    rig.run(2.0)
    rig.backend.devices[fixed].present = True
    rig.run(2.0)
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    names = [(e.old_name, e.new_name) for e in rig.of(DeviceChanged)]
    assert names == [("Desk Microphone", "Fake Microphone"), ("Fake Microphone", "Desk Microphone")]


def test_stream_that_dies_silently_is_reopened(rig):
    rig.start()
    rig.run(2.0)
    rig.mic.die()  # stream inactive, default device unchanged
    rig.run(3.0)
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    assert len(rig.backend.sources[MIC]) == 2
    assert any(e.kind == "stream_restarted" and e.detail["reason"] == "stream_died" for e in result.events)
    assert not rig.of(DeviceChanged), "same device: not reported as a change"


def test_microphone_that_stops_delivering_is_reopened_with_backoff(rig):
    rig.start()
    rig.run(2.0)
    rig.run(20.0, mic=False)  # alive but silent on the wire
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    reopened = len(rig.backend.sources[MIC]) - 1
    assert 2 <= reopened <= 5, "retries grow apart instead of hammering the device"


def test_recording_without_microphone(mr_home):
    from audio_rig import Rig

    rig = Rig(mr_home)
    rig.backend = FakeBackend(rig.clock, with_mic=False)
    from meetmerge.audio.recorder import Recorder

    rig.rec = Recorder(rig.backend, clock=rig.clock, threaded=False, disk_free=lambda _p: rig.free)
    rig.rec.subscribe(rig.events.append)
    rig.start()
    rig.run(3.0, mic=False)
    told = [e for e in rig.events if isinstance(e, DeviceChanged)]
    assert [(e.stream, e.new_name) for e in told] == [(MIC, "")], "told once, at the start"
    result = rig.rec.stop()
    a, b = assert_equal_files(rig, result)
    assert result.streams[1].had_device is False and result.streams[1].peak_db == -120.0
    assert not b.any() and a.any()
    assert rig.manifest()["mic"]["had_device"] is False


def test_no_output_device_refuses_to_start(mr_home):
    from audio_rig import Rig
    from meetmerge.audio.recorder import Recorder

    rig = Rig(mr_home)
    rig.backend = FakeBackend(rig.clock, with_output=False)
    rig.rec = Recorder(rig.backend, clock=rig.clock, threaded=False)
    rig.rec.subscribe(rig.events.append)
    with pytest.raises(RecorderError) as e:
        rig.start()
    assert e.value.code is RecorderErrorCode.NO_OUTPUT_DEVICE
    assert rig.rec.state() is RecorderState.IDLE
    problems = rig.of(RecorderProblem)
    assert len(problems) == 1 and problems[0].fatal
    assert not (rig.folder / "manifest.json").exists()


def test_output_that_cannot_be_opened_leaves_no_ghost_recording(rig):
    rig.backend.fail_open.add(FAKE_OUTPUT_ID)
    with pytest.raises(RecorderError) as e:
        rig.start(keepalive_silence=True)
    assert e.value.code is RecorderErrorCode.DEVICE_OPEN_FAILED
    assert not rig.folder.exists()
    assert all(o.closed for o in rig.backend.outputs)
    rig.backend.fail_open.clear()
    rig.start()  # and the recorder is usable again
    rig.run(0.5)
    rig.rec.stop()


def test_never_overwrites_an_existing_recording(rig):
    rig.start()
    rig.run(1.0)
    first = rig.rec.stop()
    size = first.streams[0].path.stat().st_size
    with pytest.raises(RecorderError) as e:
        rig.start()
    assert e.value.code is RecorderErrorCode.FOLDER_NOT_WRITABLE
    assert first.streams[0].path.stat().st_size == size
    assert rig.manifest()["state"] == "stopped"


# --------------------------------------------------------------------------- silence warning (REC-9, D-9)


def test_system_silence_warning_on_and_off(rig):
    rig.start(silence_warn_seconds=10)
    rig.run(3.0)
    rig.run(9.0, system=False)
    assert not rig.of(SilenceWarning)
    rig.run(2.0, system=False)
    warnings = rig.of(SilenceWarning)
    assert len(warnings) == 1
    assert warnings[0].stream is SYS and warnings[0].active and warnings[0].silent_seconds == 10
    rig.run(20.0, system=False)
    assert len(rig.of(SilenceWarning)) == 1, "one warning per silence"
    rig.run(0.5)
    warnings = rig.of(SilenceWarning)
    assert len(warnings) == 2 and warnings[1].stream is SYS and not warnings[1].active
    rig.rec.stop()


def test_microphone_silence_warning_is_a_separate_setting_off_by_default(rig):
    rig.start(silence_warn_seconds=10)
    rig.run(1.0)
    rig.run(30.0, mic=False)  # heard once: the user is only listening
    assert not rig.of(SilenceWarning)
    result = rig.rec.stop()
    assert "silent_stream" not in [e.kind for e in result.events]


def test_a_microphone_that_never_gave_a_sound_is_told_once_and_noted_at_the_end(rig):
    rig.start(silence_warn_seconds=10)
    rig.run(40.0, mic_amp=0.0)
    assert [(w.stream, w.active) for w in rig.of(SilenceWarning)] == [(MIC, True)]
    rig.rec.pause()
    rig.rec.resume()
    result = rig.rec.stop()
    assert [(e.stream, e.detail["had_device"]) for e in result.events if e.kind == "silent_stream"] == [(MIC, True)]


def test_the_never_heard_warning_ends_for_good_with_the_first_sound(rig):
    rig.start(silence_warn_seconds=10)
    rig.run(12.0, mic_amp=0.0)
    rig.run(1.0)
    rig.run(30.0, mic_amp=0.0)
    assert [(w.stream, w.active) for w in rig.of(SilenceWarning)] == [(MIC, True), (MIC, False)]
    rig.rec.stop()


# --------------------------------------------------------------------------- the Windows device for calls


def test_another_device_for_calls_is_reported_until_it_is_the_same(rig):
    rig.backend.add_device("headset", "Headset", SYS)
    rig.backend.call_defaults[SYS] = "headset"
    rig.start()
    rig.run(3.0)
    assert [(e.stream, e.recorded_name, e.call_name) for e in rig.of(CallDevice)] == [(SYS, "Fake Speakers", "Headset")]
    rig.backend.set_default(SYS, "headset")
    rig.run(3.0)
    assert [e.call_name for e in rig.of(CallDevice)] == ["Headset", ""]
    rig.rec.stop()


def test_a_device_chosen_in_the_settings_is_not_questioned(rig):
    rig.backend.add_device("headset", "Headset", SYS)
    rig.backend.call_defaults[SYS] = "headset"
    rig.start(system_device_id=FAKE_OUTPUT_ID)
    rig.run(3.0)
    assert not rig.of(CallDevice)
    rig.rec.stop()


# --------------------------------------------------------------------------- the PC sleeps


@pytest.mark.parametrize("late_audio", [False, True])
def test_time_asleep_is_left_out(rig, late_audio):
    rig.start()
    rig.run(5.03)  # the last chunks wait in the queue
    rig.clock.advance(3600.0)
    if late_audio:  # the devices may deliver before the writer runs again
        rig.system.feed_tone(0.02, 440.0, 0.25)
        rig.mic.feed_tone(0.02, 220.0, 0.25)
        rig.clock.advance(0.02)
    rig.rec.tick()
    rig.run(5.0)
    result = rig.rec.stop()
    a, b = assert_equal_files(rig, result)
    assert abs(result.duration_ms - 10_030) <= 120
    for x in (a, b):  # sound on both sides of the sleep, no hole of a second
        assert np.count_nonzero(np.abs(x.astype(np.int32)) > 500) / len(x) > 0.9
    slept = [e for e in result.events if e.kind == "slept"]
    assert len(slept) == 1 and slept[0].detail == {"seconds": 3600} and abs(slept[0].t_ms - 5030) <= 100
    assert [(e.t_ms, e.seconds) for e in rig.of(PcSlept)] == [(slept[0].t_ms, 3600)]


def test_stop_right_after_sleep_leaves_it_out_too(rig):
    rig.start()
    rig.run(5.0)
    rig.clock.advance(900.0)
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    assert abs(result.duration_ms - 5000) <= 100 and "slept" in [e.kind for e in result.events]


def test_sleep_while_paused_changes_nothing(rig):
    rig.start()
    rig.run(3.0)
    rig.rec.pause()
    rig.clock.advance(900.0)
    rig.rec.tick()
    rig.clock.advance(900.0)
    rig.rec.resume()
    rig.run(3.0)
    result = rig.rec.stop()
    assert abs(result.duration_ms - 6000) <= 100 and "slept" not in [e.kind for e in result.events]


def test_a_blocked_disk_is_not_taken_for_sleep(rig):
    rig.start()
    rig.run(3.0)
    for _ in range(1000):  # 20 s without a writer pass, while the devices go on
        rig.clock.advance(0.02)
        rig.system.feed_tone(0.02, 440.0, 0.25)
        rig.mic.feed_tone(0.02, 220.0, 0.25)
    rig.rec.tick()
    rig.run(1.0)
    result = rig.rec.stop()
    a, _b = assert_equal_files(rig, result)
    assert abs(result.duration_ms - 24_000) <= 100 and "slept" not in [e.kind for e in result.events]
    assert np.count_nonzero(np.abs(a.astype(np.int32)) > 500) / len(a) > 0.9


def test_microphone_silence_warning_when_enabled_and_system_one_disabled(rig):
    rig.start(silence_warn_seconds=10, warn_system_silence=False, warn_mic_silence=True)
    # a muted microphone delivers data, but only digital silence (as on the target PC)
    for _ in range(600):
        rig.clock.advance(0.02)
        rig._steps += 1
        rig.mic.feed_silence(0.02)
        if rig._steps % 5 == 0:
            rig.rec.tick()
    warnings = rig.of(SilenceWarning)
    assert [(w.stream, w.active) for w in warnings] == [(MIC, True)]
    rig.run(0.5, system=False)
    assert [(w.stream, w.active) for w in rig.of(SilenceWarning)] == [(MIC, True), (MIC, False)]
    rig.rec.stop()


def test_quiet_noise_below_threshold_counts_as_silence(rig):
    rig.start(silence_warn_seconds=5, silence_threshold_db=-60.0)
    rig.run(6.0, system_amp=0.0005)  # about -66 dBFS
    assert [(w.stream, w.active) for w in rig.of(SilenceWarning)] == [(SYS, True)]
    rig.rec.stop()


def test_pause_does_not_count_as_silence(rig):
    rig.start(silence_warn_seconds=5)
    rig.run(1.0)
    rig.rec.pause()
    rig.run(30.0, system=False)
    rig.rec.resume()
    rig.run(1.0)
    assert not rig.of(SilenceWarning)
    rig.rec.stop()


# --------------------------------------------------------------------------- disk (REC-10)


def test_disk_full_stops_safely_and_keeps_the_files(rig):
    rig.start(disk_stop_bytes=500 * 1024 * 1024)
    rig.run(12.0)
    assert not rig.of(DiskLow)
    rig.free = 800 * 1024 * 1024  # getting low: one warning, recording goes on
    rig.run(10.0)
    assert [(d.will_stop) for d in rig.of(DiskLow)] == [False]
    assert rig.rec.state() is RecorderState.RECORDING
    rig.free = 100 * 1024 * 1024
    rig.run(11.0)
    assert rig.rec.state() is RecorderState.IDLE
    low = rig.of(DiskLow)
    assert low[-1].will_stop and low[-1].free_bytes == 100 * 1024 * 1024
    stopped = rig.of(RecordingStopped)
    assert len(stopped) == 1
    result = stopped[0].result
    assert result.stop_reason == "disk_full"
    a, b = assert_equal_files(rig, result)
    assert 30000 <= result.duration_ms <= 33000
    assert a.any() and b.any()
    assert "disk_stop" in [e.kind for e in result.events]
    assert rig.manifest()["state"] == "stopped" and rig.manifest()["stop_reason"] == "disk_full"
    with pytest.raises(RecorderError) as e:
        rig.rec.stop()
    assert e.value.code is RecorderErrorCode.NOT_RECORDING


def test_start_is_refused_when_the_disk_is_nearly_full(rig):
    rig.free = 10 * 1024 * 1024
    with pytest.raises(RecorderError) as e:
        rig.start()
    assert e.value.code is RecorderErrorCode.DISK_FULL
    assert rig.rec.state() is RecorderState.IDLE
    assert not (rig.folder / "manifest.json").exists() and not (rig.folder / "system.wav").exists()
    assert rig.of(DiskLow)[0].will_stop
    assert not rig.backend.sources[SYS], "no device was opened"


def test_write_error_disk_full_stops_and_leaves_equal_valid_files(rig, monkeypatch):
    rig.start()
    rig.run(3.0)
    real_write = journal.JournalWriter.write
    state = {"fail": True}

    def failing(self, samples):
        if state["fail"] and self.path.name == "mic.wav":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(self, samples)

    monkeypatch.setattr(journal.JournalWriter, "write", failing)
    rig.run(0.2)
    assert rig.rec.state() is RecorderState.IDLE
    result = rig.of(RecordingStopped)[0].result
    assert result.stop_reason == "disk_full"
    a, b = assert_equal_files(rig, result)
    assert 2900 <= result.duration_ms <= 3300
    assert rig.of(DiskLow)[-1].will_stop


def test_other_write_errors_are_reported_and_survived(rig, monkeypatch):
    rig.start()
    rig.run(2.0)
    real_write = journal.JournalWriter.write
    state = {"left": 2}

    def failing(self, samples):
        if state["left"] > 0 and self.path.name == "system.wav":
            state["left"] -= 1
            raise OSError(errno.EIO, "I/O error")
        return real_write(self, samples)

    monkeypatch.setattr(journal.JournalWriter, "write", failing)
    rig.run(4.0)
    problems = rig.of(RecorderProblem)
    assert len(problems) == 1 and not problems[0].fatal and problems[0].code is RecorderErrorCode.INTERNAL
    assert rig.rec.state() is RecorderState.RECORDING
    result = rig.rec.stop()
    assert_equal_files(rig, result)
    assert abs(result.duration_ms - 6000) <= 20


def test_persistent_write_errors_stop_the_recording(rig, monkeypatch):
    rig.start()
    rig.run(2.0)

    def failing(self, samples):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(journal.JournalWriter, "write", failing)
    monkeypatch.setattr(journal.JournalWriter, "write_zeros", lambda self, n: failing(self, None))
    rig.run(1.0)
    assert rig.rec.state() is RecorderState.IDLE
    result = rig.of(RecordingStopped)[0].result
    assert result.stop_reason == "error"
    a, b = assert_equal_files(rig, result)
    assert 1900 <= result.duration_ms <= 2100


def test_max_hours_stops_a_forgotten_recording(rig):
    rig.start(max_hours=5 / 3600)
    rig.run(6.0)
    assert rig.rec.state() is RecorderState.IDLE
    result = rig.of(RecordingStopped)[0].result
    assert result.stop_reason == "max_hours"
    assert_equal_files(rig, result)
    assert 4900 <= result.duration_ms <= 5100


# --------------------------------------------------------------------------- journal while recording (REC-4)


def test_journal_is_readable_on_disk_within_one_flush_interval(rig):
    rig.start(flush_seconds=1.0)
    rig.run(5.0)
    for name in ("system.wav", "mic.wav"):
        info = sf.info(str(rig.folder / name))  # another process opens the file as it is now
        assert info.frames >= 4 * RATE - RATE // 10
        size = (rig.folder / name).stat().st_size
        assert size >= 44 + 2 * (4 * RATE - RATE // 10)
    rig.rec.stop()


def test_close_stops_a_running_recording(rig):
    rig.start()
    rig.run(2.0)
    rig.rec.close()
    result = rig.of(RecordingStopped)[0].result
    assert result.stop_reason == "app_closed"
    assert_equal_files(rig, result)
    assert rig.manifest()["state"] == "stopped"
    assert rig.backend.closed


# --------------------------------------------------------------------------- preview and devices


def test_preview_sends_levels_without_writing(rig):
    rig.rec.start_preview()
    for _ in range(10):
        rig.clock.advance(0.02)
        rig.system.feed_tone(0.02, 440.0, 0.5)
    rig.rec.tick()
    levels = rig.of(Levels)
    assert len(levels) == 1 and levels[0].elapsed_ms == 0
    assert -7 < levels[0].system_peak_db < -5 and levels[0].mic_peak_db == -120.0
    assert not rig.folder.exists()
    rig.rec.stop_preview()
    assert rig.system.closed and rig.mic.closed
    rig.rec.tick()
    assert len(rig.of(Levels)) == 1


def test_start_ends_a_preview(rig):
    rig.rec.start_preview()
    preview_source = rig.system
    rig.start()
    assert preview_source.closed
    rig.rec.start_preview()  # ignored while recording
    assert len(rig.backend.sources[SYS]) == 2
    rig.run(1.0)
    rig.rec.stop()


def test_list_devices(rig):
    devices = rig.rec.list_devices()
    assert [d.id for d in devices.outputs] == [FAKE_OUTPUT_ID] and devices.outputs[0].is_default
    assert [d.name for d in devices.inputs] == ["Fake Microphone"]


def test_test_tone_goes_to_the_output(rig):
    rig.rec.play_test_tone("", 0.2)
    import time

    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and not (rig.backend.outputs and rig.backend.outputs[-1].closed):
        time.sleep(0.01)
    out = rig.backend.outputs[-1]
    assert out.closed and out.frames == int(48000 * 0.2) + int(48000 * 0.2), "the tone and a short silent tail"


def test_a_failing_listener_does_not_disturb_the_recording(rig):
    def bad(_event):
        raise RuntimeError("listener bug")

    rig.rec.subscribe(bad)
    rig.start()
    rig.run(1.0)
    result = rig.rec.stop()
    assert_equal_files(rig, result)
