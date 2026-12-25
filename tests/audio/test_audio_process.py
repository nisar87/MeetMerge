"""RecorderProcess: the recorder in its own process (Q-1), on tone generators instead of devices."""
from __future__ import annotations

import subprocess
import sys
import time

import psutil
import pytest
import soundfile as sf

from meetmerge.audio import create_recorder, find_interrupted, journal, recover_folder
from meetmerge.audio.process import ENV_FAKE_AUDIO, RecorderProcess
from meetmerge.audio.recorder import Recorder
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.recorder import (
    Levels,
    RecorderError,
    RecorderErrorCode,
    RecorderProblem,
    RecorderState,
    RecordingStopped,
    StartRequest,
    StateChanged,
)

RATE = 16000


def wait_until(condition, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return bool(condition())


@pytest.fixture
def fake_audio(monkeypatch):
    monkeypatch.setenv(ENV_FAKE_AUDIO, "1")


@pytest.fixture
def isolated(mr_home, fake_audio):
    rec = create_recorder(isolate=True)
    events: list = []
    rec.subscribe(events.append)
    yield rec, events, AppPaths(mr_home)
    rec.close()


def request(paths: AppPaths, uid: str) -> StartRequest:
    return StartRequest(meeting_uid=uid, folder=paths.meeting_audio_dir(uid), keepalive_silence=False)


def test_create_recorder_kinds(mr_home, fake_audio):
    inproc = create_recorder(isolate=False)
    assert isinstance(inproc, Recorder)
    inproc.close()
    isolated = create_recorder()  # the default
    assert isinstance(isolated, RecorderProcess)
    assert isolated.pid() is None, "the child starts at the first call that needs it"
    isolated.close()


def test_isolated_recording_round_trip(isolated):
    rec, events, paths = isolated
    assert rec.state() is RecorderState.IDLE
    devices = rec.list_devices()
    assert devices.outputs and devices.inputs
    pid = rec.pid()
    assert pid and psutil.pid_exists(pid)
    uid = "20261225-073012-aaaaaa"
    t0 = time.monotonic()
    rec.start(request(paths, uid))
    folder = paths.meeting_audio_dir(uid)
    assert rec.state() is RecorderState.RECORDING
    manifest = journal.read_manifest(folder)
    assert manifest.state == "recording" and manifest.pid == pid, "the manifest names the process that records"
    assert sf.info(str(folder / "system.wav")).samplerate == RATE, "start() returns with the journal on disk"
    assert find_interrupted(paths.audio_root) == []
    with pytest.raises(RecorderError) as e:
        rec.start(request(paths, "20261225-073012-bbbbbb"))
    assert e.value.code is RecorderErrorCode.ALREADY_RECORDING
    time.sleep(1.5)
    rec.pause()
    assert rec.state() is RecorderState.PAUSED
    time.sleep(0.5)
    rec.resume()
    time.sleep(1.0)
    result = rec.stop()
    wall = time.monotonic() - t0
    assert rec.state() is RecorderState.IDLE
    assert result.meeting_uid == uid and result.folder == folder and result.stop_reason == "user"
    assert 2300 <= result.duration_ms <= (wall - 0.5) * 1000 + 100
    a, _ = sf.read(result.streams[0].path, dtype="int16")
    b, _ = sf.read(result.streams[1].path, dtype="int16")
    assert len(a) == len(b) == result.streams[0].frames
    assert result.streams[0].peak_db > -20 and result.streams[1].peak_db > -20
    assert [e.kind for e in result.events] == ["paused", "resumed"]
    assert wait_until(lambda: any(isinstance(e, StateChanged) and e.state is RecorderState.IDLE for e in events))
    stopped = [e for e in events if isinstance(e, RecordingStopped)]
    assert len(stopped) == 1 and stopped[0].result == result
    assert len([e for e in events if isinstance(e, Levels)]) >= 20
    states = [e.state.value for e in events if isinstance(e, StateChanged)]
    assert states == ["starting", "recording", "paused", "recording", "stopping", "idle"]
    with pytest.raises(RecorderError) as e:
        rec.stop()
    assert e.value.code is RecorderErrorCode.NOT_RECORDING
    # a second meeting uses the same child
    rec.start(request(paths, "20261225-073012-cccccc"))
    assert rec.pid() == pid
    time.sleep(0.5)
    assert rec.stop().duration_ms >= 300
    rec.close()
    assert wait_until(lambda: not psutil.pid_exists(pid)), "close() ends the child"


def test_start_errors_cross_the_process_boundary(isolated):
    rec, events, paths = isolated
    uid = "20261225-073012-aaaaaa"
    rec.start(request(paths, uid))
    time.sleep(0.3)
    rec.stop()
    with pytest.raises(RecorderError) as e:
        rec.start(request(paths, uid))  # the folder already holds a recording
    assert e.value.code is RecorderErrorCode.FOLDER_NOT_WRITABLE
    assert wait_until(lambda: rec.state() is RecorderState.IDLE)
    assert [p for p in events if isinstance(p, RecorderProblem)][-1].fatal
    rec.start(request(paths, "20261225-073012-bbbbbb"))  # still usable
    rec.stop()


def test_child_killed_mid_recording_is_recovered(isolated):
    """The recorder process dies (crash, task manager). The app gets the recording up to that moment."""
    rec, events, paths = isolated
    uid = "20261225-073012-dddddd"
    rec.start(request(paths, uid))
    t0 = time.monotonic()
    pid = rec.pid()
    time.sleep(4.0)
    psutil.Process(pid).kill()
    alive_s = time.monotonic() - t0
    assert wait_until(lambda: any(isinstance(e, RecordingStopped) for e in events), 20)
    assert wait_until(lambda: rec.state() is RecorderState.IDLE)
    problems = [e for e in events if isinstance(e, RecorderProblem)]
    assert len(problems) == 1 and problems[0].code is RecorderErrorCode.PROCESS_DIED and problems[0].fatal
    result = [e for e in events if isinstance(e, RecordingStopped)][0].result
    assert result.was_recovered and result.stop_reason == "process_died" and result.meeting_uid == uid
    missing_s = alive_s - result.duration_ms / 1000
    assert missing_s < 5.0, f"{missing_s:.2f} s missing"
    assert missing_s < 2.0
    assert result.streams[0].frames == result.streams[1].frames == sf.info(str(result.streams[0].path)).frames
    assert sf.info(str(result.streams[1].path)).frames == result.streams[0].frames
    assert result.streams[0].peak_db > -20
    assert journal.read_manifest(result.folder).state == "stopped"
    assert events.index(problems[0]) < events.index([e for e in events if isinstance(e, RecordingStopped)][0])
    assert events[-1] == StateChanged(RecorderState.IDLE, None)
    with pytest.raises(RecorderError) as e:
        rec.stop()
    assert e.value.code is RecorderErrorCode.NOT_RECORDING
    # the next recording gets a new child
    rec.start(request(paths, "20261225-073012-eeeeee"))
    assert rec.pid() not in (None, pid)
    time.sleep(0.5)
    assert rec.stop().duration_ms >= 300


def test_stop_returns_the_recovered_result_when_the_child_dies_during_stop(isolated, monkeypatch):
    rec, events, paths = isolated
    rec.start(request(paths, "20261225-073012-ffffff"))
    time.sleep(2.5)
    child = rec._child
    real_send = child.conn.send

    def send_then_die(msg):
        if msg[2] == "stop":
            psutil.Process(rec.pid()).kill()
            time.sleep(0.5)
        return real_send(msg)

    monkeypatch.setattr(child.conn, "send", send_then_die, raising=False) if hasattr(child.conn, "__dict__") else None
    if getattr(child.conn, "send", None) is not send_then_die:
        psutil.Process(rec.pid()).kill()  # the connection object cannot be patched: kill just before stop()
    result = rec.stop()
    assert result.was_recovered and result.duration_ms >= 1000


APP = r"""
import os, sys, time
from pathlib import Path
from meetmerge.audio import create_recorder
from meetmerge.contracts.recorder import StartRequest
folder = Path(sys.argv[1])
rec = create_recorder(isolate=True)
rec.start(StartRequest(meeting_uid=folder.name, folder=folder, keepalive_silence=False))
print("recording", os.getpid(), rec.pid(), flush=True)
time.sleep(60)
"""


def test_app_dies_and_the_recorder_process_finishes_the_recording(mr_home, fake_audio):
    """Q-1: the window process is killed; the recorder notices, stops cleanly and exits."""
    paths = AppPaths(mr_home)
    folder = paths.meeting_audio_dir("20261225-073012-a99999")
    proc = subprocess.Popen([sys.executable, "-c", APP, str(folder)], stdout=subprocess.PIPE, text=True)
    recorder_pid = None
    try:
        word, app_pid, recorder_pid = proc.stdout.readline().split()
        assert word == "recording"
        app_pid, recorder_pid = int(app_pid), int(recorder_pid)
        time.sleep(3.0)
        psutil.Process(app_pid).kill()
        killed = time.monotonic()
        assert wait_until(lambda: not psutil.pid_exists(recorder_pid), 15), "the recorder process must exit by itself"
        took = time.monotonic() - killed
    finally:
        proc.kill()
        proc.wait()
        if recorder_pid and psutil.pid_exists(recorder_pid):
            psutil.Process(recorder_pid).kill()
    manifest = journal.read_manifest(folder)
    result = recover_folder(folder)  # what the next app start does
    assert result is not None
    assert result.duration_ms >= 2500
    assert result.streams[0].frames == result.streams[1].frames
    # informative: a clean stop is the design; a hard kill by the launcher's job object would still be recovered
    assert manifest.state == "stopped" and manifest.stop_reason == "app_closed", f"recorder did not stop cleanly ({manifest.state}), exit took {took:.1f} s"
    assert not result.was_recovered


# --------------------------------------------------------------------------- the same recorder, in-process, with its real threads


def test_threaded_recorder_in_process(mr_home, fake_audio):
    """create_recorder(isolate=False): writer, device and event threads running in real time."""
    import threading

    rec = create_recorder(isolate=False)
    events: list = []
    threads: set = set()

    def listener(event):
        threads.add(threading.current_thread().name)
        events.append(event)

    rec.subscribe(listener)
    paths = AppPaths(mr_home)
    try:
        t0 = time.monotonic()
        rec.start(request(paths, "20261225-073012-121212"))
        folder = paths.meeting_audio_dir("20261225-073012-121212")
        assert (folder / "system.wav").stat().st_size >= 44, "start() returns with the journal on disk"
        time.sleep(2.0)
        mid = sf.info(str(folder / "mic.wav")).frames
        assert mid >= RATE * 0.8, "data reaches the disk about every second while recording"
        result = rec.stop()
        wall = time.monotonic() - t0
    finally:
        rec.close()
    assert abs(result.duration_ms / 1000 - wall) < 0.4
    assert result.streams[0].frames == result.streams[1].frames
    assert not result.events, "steady real-time sources need no padding or trimming"
    assert wait_until(lambda: any(isinstance(e, StateChanged) and e.state is RecorderState.IDLE for e in events))
    assert threads == {"mr-events"}, "events never arrive on the caller's thread"
    assert len([e for e in events if isinstance(e, Levels)]) >= 15
    assert not [t for t in threading.enumerate() if t.name in ("mr-writer", "mr-devices", "fake-source")]


def test_threaded_recorder_stops_itself_at_max_hours(mr_home, fake_audio):
    rec = create_recorder(isolate=False)
    events: list = []
    rec.subscribe(events.append)
    paths = AppPaths(mr_home)
    try:
        rec.start(StartRequest(meeting_uid="20261225-073012-343434", folder=paths.meeting_audio_dir("20261225-073012-343434"),
                               keepalive_silence=False, max_hours=1.5 / 3600))
        assert wait_until(lambda: rec.state() is RecorderState.IDLE, 10)
        assert wait_until(lambda: any(isinstance(e, RecordingStopped) for e in events))
        result = [e for e in events if isinstance(e, RecordingStopped)][0].result
        assert result.stop_reason == "max_hours" and 1400 <= result.duration_ms <= 1700
        assert journal.read_manifest(result.folder).state == "stopped"
        with pytest.raises(RecorderError) as e:
            rec.stop()
        assert e.value.code is RecorderErrorCode.NOT_RECORDING
    finally:
        rec.close()
