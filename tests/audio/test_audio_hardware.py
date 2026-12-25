"""Tests on the real audio devices of this PC. Run with:  uv run pytest tests/audio -m hardware -s

They play a short, quiet tone on the default output device. REC-6 (unplugging a device during a
recording) cannot be tested here: it is covered with fake sources only.
"""
from __future__ import annotations

import os
import time

import numpy as np
import psutil
import pytest
import soundfile as sf

from audio_rig import loud_ranges
from meetmerge.audio import create_recorder, finalize_recording
from meetmerge.audio.recorder import Recorder
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.recorder import Levels, RecorderProblem, RecorderState, RecordingStopped, StartRequest
from meetmerge.contracts.types import StreamKind

pytestmark = pytest.mark.hardware
RATE = 16000


@pytest.fixture
def real_devices(monkeypatch):
    monkeypatch.delenv("MEETMERGE_FAKE_AUDIO", raising=False)


def report(**values) -> None:
    print("\nHARDWARE " + " ".join(f"{k}={v}" for k, v in values.items()))


def record(rec, paths: AppPaths, uid: str, seconds: float, *, keepalive: bool, tone_at: float | None, tone_seconds: float = 1.0):
    events: list = []
    rec.subscribe(events.append)
    proc = psutil.Process()
    rec.start(StartRequest(meeting_uid=uid, folder=paths.meeting_audio_dir(uid), keepalive_silence=keepalive))
    t0 = time.monotonic()
    cpu0 = proc.cpu_times()
    tone_wall = None
    if tone_at is not None:
        # play the tone here (not with play_test_tone) to know the moment it is handed to the device
        from meetmerge.audio.keepalive import tone_pcm

        out = rec._backend().open_output("")
        pcm = tone_pcm(out.sample_rate, out.channels, tone_seconds) + bytes(int(out.sample_rate * 0.2) * out.channels * 2)
        time.sleep(max(0.0, tone_at - (time.monotonic() - t0)))
        tone_wall = time.monotonic() - t0
        out.write(pcm)
        out.close()
        time.sleep(max(0.0, seconds - (time.monotonic() - t0)))
    else:
        time.sleep(seconds)
    cpu1 = proc.cpu_times()
    wall = time.monotonic() - t0
    result = rec.stop()
    cpu = 100 * ((cpu1.user + cpu1.system) - (cpu0.user + cpu0.system)) / wall
    return result, events, wall, tone_wall, cpu, proc.memory_info().rss / 1e6


def test_list_real_devices(mr_home, real_devices):
    rec = Recorder()
    try:
        t = time.perf_counter()
        devices = rec.list_devices()
        first_ms = (time.perf_counter() - t) * 1000
        t = time.perf_counter()
        devices = rec.list_devices()
        again_ms = (time.perf_counter() - t) * 1000
    finally:
        rec.close()
    report(outputs=len(devices.outputs), inputs=len(devices.inputs), list_first_ms=round(first_ms), list_again_ms=round(again_ms))
    assert devices.outputs, "this PC has an output device"
    assert sum(d.is_default for d in devices.outputs) == 1
    for d in devices.outputs + devices.inputs:
        assert d.id.startswith("{0.0.") and d.name and d.sample_rate > 0 and d.channels > 0


@pytest.mark.parametrize("keepalive", [True, False], ids=["keepalive", "gap-filling-only"])
def test_record_loopback_and_microphone(mr_home, real_devices, keepalive):
    """Spike 02 again, through the real recorder: a quiet tone at 3 s, 10 s in total."""
    paths = AppPaths(mr_home)
    rec = Recorder()
    try:
        result, events, wall, tone_wall, cpu, rss = record(rec, paths, "20261225-090000-hw0001", 10.0, keepalive=keepalive, tone_at=3.0)
    finally:
        rec.close()
    system, rate = sf.read(result.streams[0].path, dtype="int16")
    mic, _ = sf.read(result.streams[1].path, dtype="int16")
    diff_ms = abs(len(system) - len(mic)) * 1000 / rate
    tone = loud_ranges(system, rate, threshold=300)
    mic_values = np.unique(mic)
    report(keepalive=keepalive, wall_s=round(wall, 3), duration_ms=result.duration_ms, stream_length_difference_ms=diff_ms,
           system_peak_db=result.streams[0].peak_db, mic_peak_db=result.streams[1].peak_db,
           tone_sent_at_s=round(tone_wall, 3), tone_found=[(round(a, 2), round(b, 2)) for a, b in tone],
           events=[(e.kind, e.t_ms, e.detail.get("ms")) for e in result.events],
           cpu_percent_of_one_core=round(cpu, 2), rss_mb=round(rss, 1), mic_distinct_values=len(mic_values))
    assert rate == RATE and len(system) == len(mic) == result.streams[0].frames
    assert diff_ms == 0.0
    assert abs(result.duration_ms / 1000 - wall) < 0.35, "recorded time follows the wall clock"
    assert result.streams[0].had_device
    assert not [e for e in events if isinstance(e, RecorderProblem)]
    # the tone (amplitude 0.05, about -26 dBFS) is in the system stream, at the time it was played
    assert -32 < result.streams[0].peak_db < -20
    assert len(tone) == 1
    # the recorder's clock started inside start(), a little before t0
    latency = tone[0][0] - (tone_wall + result.duration_ms / 1000 - wall)
    report(tone_latency_ms=round(latency * 1000), tone_length_s=round(tone[0][1] - tone[0][0], 3))
    assert -0.05 <= latency <= 0.2, "tone position: output latency of the device (65 ms in spike 02) within the tolerance"
    assert 0.95 <= tone[0][1] - tone[0][0] <= 1.05, "the whole tone is there"
    levels = [e for e in events if isinstance(e, Levels)]
    assert len(levels) >= 80 and max(l.system_peak_db for l in levels) > -32
    if keepalive:
        assert not [e for e in result.events if e.kind in ("gap_filled", "drift_trim")], "loopback is continuous with keep-alive"
    assert cpu < 60, "one core is 100; Q-4 asks for under 5 % of the whole CPU"
    final = finalize_recording(result.folder)
    assert final.is_final and final.streams[0].frames == len(system)


def test_isolated_process_on_real_devices(mr_home, real_devices):
    paths = AppPaths(mr_home)
    rec = create_recorder(isolate=True)
    try:
        assert rec.list_devices().outputs
        child = psutil.Process(rec.pid())
        before = child.cpu_times()
        result, events, wall, _, _, _ = record(rec, paths, "20261225-090000-hw0002", 6.0, keepalive=True, tone_at=None)
        after = child.cpu_times()
        cpu = 100 * ((after.user + after.system) - (before.user + before.system)) / wall  # start and stop included
        rss = child.memory_info().rss / 1e6
        assert rec.state() is RecorderState.IDLE
    finally:
        rec.close()
    system, rate = sf.read(result.streams[0].path, dtype="int16")
    mic, _ = sf.read(result.streams[1].path, dtype="int16")
    report(isolated=True, wall_s=round(wall, 3), duration_ms=result.duration_ms, stream_length_difference_ms=abs(len(system) - len(mic)) * 1000 / rate,
           child_cpu_percent_of_one_core=round(cpu, 2), child_rss_mb=round(rss, 1), events=[e.kind for e in result.events])
    assert len(system) == len(mic) and abs(result.duration_ms / 1000 - wall) < 0.5
    assert [e for e in events if isinstance(e, RecordingStopped)][0].result == result
    assert rss < 300


def test_preview_levels_and_tone(mr_home, real_devices):
    rec = Recorder()
    events: list = []
    rec.subscribe(events.append)
    try:
        rec.start_preview()
        time.sleep(0.5)
        rec.play_test_tone("", 0.6)
        time.sleep(1.5)
        rec.stop_preview()
    finally:
        rec.close()
    levels = [e for e in events if isinstance(e, Levels)]
    report(preview_levels=len(levels), system_peak_db=round(max(l.system_peak_db for l in levels), 1), mic_peak_db=round(max(l.mic_peak_db for l in levels), 1))
    assert len(levels) >= 10 and all(l.elapsed_ms == 0 for l in levels)
    assert max(l.system_peak_db for l in levels) > -32, "the speaker meter moves with the test tone"
    assert not AppPaths(mr_home).audio_root.exists() or not any(AppPaths(mr_home).audio_root.rglob("*.wav"))
