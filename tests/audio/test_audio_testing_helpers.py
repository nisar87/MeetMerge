"""audio.testing: the helpers other packages build their tests on."""
from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from meetmerge.audio import MeetingAudio, finalize_recording, recover_folder
from meetmerge.audio.testing import FakeRecorder, make_test_recording
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.recorder import (
    Levels,
    RecorderControl,
    RecorderError,
    RecorderErrorCode,
    RecorderProblem,
    RecorderState,
    RecordingStopped,
    StartRequest,
    StateChanged,
)
from meetmerge.contracts.types import MeetingEvent, StreamKind

UID = "20261225-073012-a1b2c3"


def test_make_test_recording_final(mr_home):
    folder = AppPaths(mr_home).meeting_audio_dir(UID)
    result = make_test_recording(folder)
    assert result.is_final and result.meeting_uid == UID and result.folder == folder
    assert result.sample_rate == 16000 and result.duration_ms == 3000 and result.stop_reason == "user"
    assert [s.stream for s in result.streams] == [StreamKind.SYSTEM, StreamKind.MIC]
    assert [s.path.name for s in result.streams] == ["system.flac", "mic.flac"]
    assert all(s.path.exists() and s.frames == 48000 and s.had_device and s.peak_db > -20 for s in result.streams)
    assert sorted(p.name for p in folder.iterdir()) == ["events.jsonl", "manifest.json", "mic.flac", "system.flac"]
    system, _ = sf.read(folder / "system.flac", dtype="int16")
    mic, _ = sf.read(folder / "mic.flac", dtype="int16")
    # the two tones do not overlap: system in the first half, microphone in the second
    assert system[:24000].any() and not system[24000:].any()
    assert mic[24000:].any() and not mic[:24000].any()
    assert finalize_recording(folder) == result
    assert recover_folder(folder) == result


def test_make_test_recording_journal_and_options(mr_home):
    folder = mr_home / "anywhere" / "m1"
    events = (MeetingEvent(100, "paused"), MeetingEvent(100, "resumed"))
    result = make_test_recording(folder, 1.5, final=False, sample_rate=48000, meeting_uid="custom", started_at="2026-01-02T03:04:05Z",
                                 events=events, silent_mic=True)
    assert not result.is_final and result.meeting_uid == "custom" and result.started_at == "2026-01-02T03:04:05Z"
    assert [s.path.name for s in result.streams] == ["system.wav", "mic.wav"]
    assert result.sample_rate == 48000 and result.streams[0].frames == 72000 and result.duration_ms == 1500
    assert result.events == events
    assert result.streams[1].peak_db == -120.0
    assert finalize_recording(folder).is_final


def test_make_test_recording_speech(mr_home):
    folder = AppPaths(mr_home).meeting_audio_dir(UID)
    result = make_test_recording(folder, 12.0, speech=True)
    system, rate = sf.read(result.streams[0].path, dtype="int16")
    mic, _ = sf.read(result.streams[1].path, dtype="int16")
    assert rate == 16000 and len(system) == len(mic) == 12 * 16000
    for data in (system, mic):
        loud = np.abs(data.astype(np.int32)) > 500
        assert 0.05 < loud.mean() < 0.9, "speech with pauses, not a constant tone and not silence"
    # the speakers take turns
    both = (np.abs(system.astype(np.int32)) > 500) & (np.abs(mic.astype(np.int32)) > 500)
    assert both.mean() < 0.01


def test_fake_recorder_is_a_recorder_control(mr_home):
    rec: RecorderControl = FakeRecorder()
    events = []
    unsubscribe = rec.subscribe(events.append)
    assert rec.state() is RecorderState.IDLE
    assert rec.list_devices().outputs[0].is_default and rec.list_devices().inputs
    folder = AppPaths(mr_home).meeting_audio_dir(UID)
    request = StartRequest(meeting_uid=UID, folder=folder)
    rec.start(request)
    assert rec.state() is RecorderState.RECORDING and folder.is_dir()
    with pytest.raises(RecorderError) as e:
        rec.start(request)
    assert e.value.code is RecorderErrorCode.ALREADY_RECORDING
    rec.pause()
    assert rec.state() is RecorderState.PAUSED
    rec.resume()
    rec.emit(Levels(-10.0, -20.0, -30.0, -40.0, 500))
    result = rec.stop()
    assert rec.state() is RecorderState.IDLE
    assert result.meeting_uid == UID and result.folder == folder and not result.is_final
    assert result.duration_ms == 1000 and all(s.path.exists() for s in result.streams)
    kinds = [type(e).__name__ if not isinstance(e, StateChanged) else e.state.value for e in events]
    assert kinds == ["starting", "recording", "paused", "recording", "Levels", "stopping", "RecordingStopped", "idle"]
    assert events[0].meeting_uid == UID and events[-1].meeting_uid is None
    assert [e for e in events if isinstance(e, RecordingStopped)][0].result == result
    # the recording is real: it can be finalized and played
    final = finalize_recording(folder)
    assert final.is_final
    with MeetingAudio(folder) as audio:
        assert audio.duration_ms == 1000 and audio.read(0, 16000).any()
    with pytest.raises(RecorderError) as e:
        rec.stop()
    assert e.value.code is RecorderErrorCode.NOT_RECORDING
    unsubscribe()
    rec.close()
    assert rec.calls[:3] == ["list_devices", "list_devices", "start"] and rec.calls[-1] == "close"
    assert len(events) == 8, "no events after unsubscribe"


def test_fake_recorder_scripted_failure_and_auto_stop(mr_home):
    rec = FakeRecorder(seconds=0.5)
    events = []
    rec.subscribe(events.append)
    folder = AppPaths(mr_home).meeting_audio_dir(UID)
    rec.fail_next_start = RecorderError(RecorderErrorCode.NO_OUTPUT_DEVICE, "no speakers")
    with pytest.raises(RecorderError) as e:
        rec.start(StartRequest(meeting_uid=UID, folder=folder))
    assert e.value.code is RecorderErrorCode.NO_OUTPUT_DEVICE
    assert rec.state() is RecorderState.IDLE and not folder.exists()
    problem = [x for x in events if isinstance(x, RecorderProblem)]
    assert len(problem) == 1 and problem[0].fatal
    rec.start(StartRequest(meeting_uid=UID, folder=folder))  # the failure was for one start only
    assert rec.request.meeting_uid == UID
    result = rec.auto_stop("disk_full")
    assert result.stop_reason == "disk_full" and result.duration_ms == 500
    assert rec.state() is RecorderState.IDLE
    assert [e.kind for e in result.events] == ["disk_stop"]
    assert isinstance(events[-2], RecordingStopped) and events[-1] == StateChanged(RecorderState.IDLE, None)


def test_fake_recorder_close_stops_a_recording(mr_home):
    rec = FakeRecorder()
    folder = AppPaths(mr_home).meeting_audio_dir(UID)
    rec.start_preview()
    assert rec.previewing
    rec.start(StartRequest(meeting_uid=UID, folder=folder))
    assert not rec.previewing
    rec.close()
    assert rec.closed and rec.results[0].stop_reason == "app_closed"
    assert (folder / "manifest.json").exists()
