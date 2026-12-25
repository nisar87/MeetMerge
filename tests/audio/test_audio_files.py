"""Journal, header repair, recovery, finalize and the reader: everything that works on files only."""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from meetmerge.audio import MeetingAudio, finalize_recording, find_interrupted, journal, recover_folder
from meetmerge.audio.journal import JournalWriter, repair_wav_header
from meetmerge.audio.testing import make_test_recording, tone
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.recorder import Manifest, RecorderError, RecorderErrorCode
from meetmerge.contracts.types import MeetingEvent, StreamKind

RATE = 16000
SYS, MIC = StreamKind.SYSTEM, StreamKind.MIC


def meeting_dir(home, uid="20261225-073012-a1b2c3"):
    folder = AppPaths(home).meeting_audio_dir(uid)
    folder.mkdir(parents=True)
    return folder


def interrupted(folder, system_s=5.0, mic_s=5.0, *, pid=0, flush_tail=True):
    """A folder as a killed recorder leaves it: manifest 'recording', two WAVs of possibly different length."""
    data = {}
    for kind, seconds, hz in ((SYS, system_s, 440.0), (MIC, mic_s, 220.0)):
        w = JournalWriter(journal.journal_path(folder, kind), RATE)
        samples = tone(seconds, RATE, hz)
        w.write(samples[: len(samples) - RATE // 2])
        w.flush()
        w.write(samples[len(samples) - RATE // 2 :])  # the last half second: on disk, but the header does not know
        w._f.flush()
        w._f.close()
        data[kind] = samples
    journal.write_manifest(folder, Manifest(meeting_uid=folder.name, state="recording", started_at="2026-12-25T07:30:12Z",
                                            sample_rate=RATE, pid=pid,
                                            system={"file": "system.wav", "had_device": True, "device_name": "Speakers"},
                                            mic={"file": "mic.wav", "had_device": True, "device_name": "Microphone"}))
    with open(folder / "events.jsonl", "w", encoding="utf-8") as f:
        f.write(journal.event_to_json(MeetingEvent(1000, "paused")) + "\n")
        f.write(journal.event_to_json(MeetingEvent(1000, "resumed")) + "\n")
        f.write('{"t_ms": 2000, "kind": "device_cha')  # the crash cut this line
    return data


# --------------------------------------------------------------------------- journal


def test_journal_is_a_normal_wav(mr_home):
    path = mr_home / "x.wav"
    w = JournalWriter(path, RATE)
    samples = tone(1.0, RATE)
    w.write(samples)
    w.write_zeros(100)
    w.close()
    data, rate = sf.read(path, dtype="int16")
    assert rate == RATE and len(data) == RATE + 100
    assert np.array_equal(data[:RATE], samples) and not data[RATE:].any()
    info = sf.info(str(path))
    assert info.channels == 1 and info.subtype == "PCM_16" and info.format == "WAV"


def test_flush_makes_data_and_header_visible_to_other_readers(mr_home):
    path = mr_home / "x.wav"
    w = JournalWriter(path, RATE)
    w.write(tone(2.0, RATE))
    assert sf.info(str(path)).frames == 0  # nothing promised before the flush
    w.flush()
    assert sf.info(str(path)).frames == 2 * RATE
    riff, data = struct.unpack_from("<I", path.read_bytes(), 4)[0], struct.unpack_from("<I", path.read_bytes(), 40)[0]
    assert data == 2 * RATE * 2 and riff == 36 + data
    w.close()


def test_header_repair_from_file_size(mr_home):
    path = mr_home / "x.wav"
    w = JournalWriter(path, RATE)
    samples = tone(3.0, RATE)
    w.write(samples[:RATE])
    w.flush()
    w.write(samples[RATE:])
    w._f.flush()
    w._f.close()  # killed: 2 s on disk that the header does not mention
    with open(path, "ab") as f:
        f.write(b"\x07")  # and half a sample
    assert struct.unpack_from("<I", path.read_bytes(), 40)[0] == RATE * 2
    frames, rate = repair_wav_header(path)
    assert (frames, rate) == (3 * RATE, RATE)
    data, _ = sf.read(path, dtype="int16")
    assert np.array_equal(data, samples)
    assert path.stat().st_size == 44 + 3 * RATE * 2
    assert repair_wav_header(path) == (3 * RATE, RATE)  # repeatable


def test_header_repair_when_the_header_itself_is_gone(mr_home):
    path = mr_home / "x.wav"
    samples = tone(1.0, RATE)
    path.write_bytes(bytes(44) + samples.tobytes())  # power cut: the header block never reached the disk
    with pytest.raises(ValueError):
        repair_wav_header(path)
    assert repair_wav_header(path, RATE) == (RATE, RATE)
    data, rate = sf.read(path, dtype="int16")
    assert rate == RATE and np.array_equal(data, samples)
    tiny = mr_home / "tiny.wav"
    tiny.write_bytes(b"RIFF")
    assert repair_wav_header(tiny, RATE) == (0, RATE)
    assert sf.info(str(tiny)).frames == 0


def test_events_file_ignores_a_broken_last_line(mr_home):
    folder = meeting_dir(mr_home)
    interrupted(folder)
    events = journal.read_events(folder)
    assert [e.kind for e in events] == ["paused", "resumed"]
    journal.read_events(folder, repair=True)
    journal.append_event(folder, MeetingEvent(3000, "recovered", None, {"x": 1}))
    lines = (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["kind"] for line in lines] == ["paused", "resumed", "recovered"]


def test_manifest_round_trip_and_unknown_keys(mr_home):
    folder = meeting_dir(mr_home)
    m = Manifest(meeting_uid="u", state="stopped", started_at="2026-12-25T07:30:12Z", frames=5, system={"file": "system.wav"})
    journal.write_manifest(folder, m)
    assert journal.read_manifest(folder) == m
    obj = json.loads((folder / "manifest.json").read_text())
    obj["future_field"] = 1
    (folder / "manifest.json").write_text(json.dumps(obj))
    assert journal.read_manifest(folder) == m
    (folder / "manifest.json").write_text("{ broken")
    assert journal.read_manifest(folder) is None
    assert not (folder / "manifest.json.tmp").exists()


# --------------------------------------------------------------------------- recovery (REC-5)


def test_recover_folder_repairs_pads_and_marks(mr_home):
    folder = meeting_dir(mr_home)
    data = interrupted(folder, system_s=5.0, mic_s=5.6)  # the mic file got one more flush before the kill
    assert find_interrupted(AppPaths(mr_home).audio_root) == [folder]
    result = recover_folder(folder)
    assert result is not None
    assert result.was_recovered and result.stop_reason == "recovered" and not result.is_final
    assert result.meeting_uid == folder.name and result.started_at == "2026-12-25T07:30:12Z"
    assert result.sample_rate == RATE and result.duration_ms == 5600
    assert [s.frames for s in result.streams] == [int(5.6 * RATE)] * 2
    a, _ = sf.read(result.streams[0].path, dtype="int16")
    b, _ = sf.read(result.streams[1].path, dtype="int16")
    assert len(a) == len(b) == int(5.6 * RATE)
    assert np.array_equal(a[: 5 * RATE], data[SYS]) and not a[5 * RATE :].any()
    assert np.array_equal(b, data[MIC])
    assert -13 < result.streams[0].peak_db < -11 and result.streams[0].had_device
    assert [e.kind for e in result.events] == ["paused", "resumed", "recovered"]
    manifest = journal.read_manifest(folder)
    assert manifest.state == "stopped" and manifest.was_recovered and manifest.pid == 0 and manifest.frames == len(a)
    assert manifest.system["device_name"] == "Speakers"
    assert find_interrupted(AppPaths(mr_home).audio_root) == []
    # safe to call twice: same result, nothing added
    again = recover_folder(folder)
    assert again == result


def test_recover_folder_with_one_file_missing(mr_home):
    folder = meeting_dir(mr_home)
    interrupted(folder, 3.0, 3.0)
    (folder / "mic.wav").unlink()
    result = recover_folder(folder)
    assert [s.frames for s in result.streams] == [3 * RATE] * 2
    b, _ = sf.read(result.streams[1].path, dtype="int16")
    assert len(b) == 3 * RATE and not b.any()
    assert result.streams[1].peak_db == -120.0


def test_recover_folder_without_manifest(mr_home):
    folder = meeting_dir(mr_home)
    interrupted(folder, 2.0, 2.0)
    (folder / "manifest.json").unlink()
    assert find_interrupted(AppPaths(mr_home).audio_root) == [folder]
    result = recover_folder(folder)
    assert result.duration_ms == 2000 and result.sample_rate == RATE
    assert result.meeting_uid == "20261225-073012-a1b2c3"
    assert result.started_at.startswith("2026-12-2") and result.started_at.endswith("Z")


def test_recover_folder_with_nothing_usable(mr_home):
    folder = meeting_dir(mr_home)
    assert recover_folder(folder) is None  # empty folder
    journal.write_manifest(folder, Manifest(meeting_uid=folder.name, state="recording", sample_rate=RATE))
    assert recover_folder(folder) is None  # manifest only
    for kind in (SYS, MIC):
        JournalWriter(journal.journal_path(folder, kind), RATE).close()
    assert recover_folder(folder) is None  # two empty journals
    assert journal.read_manifest(folder).state == "recording", "left as it was"
    assert recover_folder(mr_home / "does-not-exist") is None


def test_find_interrupted_skips_finished_and_running_recordings(mr_home):
    root = AppPaths(mr_home).audio_root
    assert find_interrupted(root) == []  # no audio folder yet
    done = meeting_dir(mr_home, "20261225-070000-000001")
    make_test_recording(done, 1.0, final=True)
    stopped = meeting_dir(mr_home, "20261225-070000-000002")
    make_test_recording(stopped, 1.0, final=False)
    dead = meeting_dir(mr_home, "20261225-070000-000003")
    interrupted(dead, pid=0)
    # a pid that exists but belongs to a process started long after the recording: a reused pid
    reused = meeting_dir(mr_home, "20200101-000000-000004")
    interrupted(reused, pid=os.getpid())
    m = journal.read_manifest(reused)
    m.started_at = "2020-01-01T00:00:00Z"
    journal.write_manifest(reused, m)
    # a recording that this very process is making right now
    live = meeting_dir(mr_home, "20261225-070000-000005")
    interrupted(live, pid=os.getpid())
    m = journal.read_manifest(live)
    m.started_at = "2999-01-01T00:00:00Z"
    journal.write_manifest(live, m)
    assert find_interrupted(root) == [reused, dead]
    with pytest.raises(RecorderError) as e:
        recover_folder(live, wait_seconds=0.2)
    assert e.value.code is RecorderErrorCode.ALREADY_RECORDING


CHILD = r"""
import sys, time
from pathlib import Path
from meetmerge.audio.recorder import Recorder
from meetmerge.audio.testing import FakeBackend
from meetmerge.contracts.recorder import StartRequest
folder = Path(sys.argv[1])
rec = Recorder(FakeBackend.realtime())
rec.start(StartRequest(meeting_uid=folder.name, folder=folder, keepalive_silence=False))
import os
print("recording", os.getpid(), flush=True)
time.sleep(60)
"""


def test_kill_a_recording_process_then_recover(mr_home):
    """Acceptance check 2: hard-kill the recording process; recovery loses well under 5 seconds."""
    import time

    folder = AppPaths(mr_home).meeting_audio_dir("20261225-073012-dead01")
    import psutil

    proc = subprocess.Popen([sys.executable, "-c", CHILD, str(folder)], stdout=subprocess.PIPE, text=True)
    try:
        word, pid = proc.stdout.readline().split()
        assert word == "recording"
        started = time.monotonic()
        assert find_interrupted(AppPaths(mr_home).audio_root) == [], "a live recorder is not 'interrupted'"
        time.sleep(4.0)
        # In a virtual environment `proc` is only the launcher of python.exe: kill the real recorder.
        psutil.Process(int(pid)).kill()  # TerminateProcess: no cleanup of any kind
        alive_s = time.monotonic() - started
    finally:
        proc.kill()
        proc.wait()
    psutil.wait_procs([p for p in [psutil.Process(int(pid))] if p.is_running()] if psutil.pid_exists(int(pid)) else [], timeout=5)
    assert journal.read_manifest(folder).state == "recording"
    assert find_interrupted(AppPaths(mr_home).audio_root) == [folder]
    result = recover_folder(folder)
    assert result is not None and result.was_recovered
    missing_s = alive_s - result.duration_ms / 1000
    assert missing_s < 5.0, f"{missing_s:.2f} s missing"
    assert missing_s < 2.0, f"expected about one flush interval, {missing_s:.2f} s missing"
    a, _ = sf.read(result.streams[0].path, dtype="int16")
    b, _ = sf.read(result.streams[1].path, dtype="int16")
    assert len(a) == len(b) == result.streams[0].frames
    assert np.abs(a[RATE : 2 * RATE].astype(np.int32)).max() > 3000 and np.abs(b[RATE : 2 * RATE].astype(np.int32)).max() > 3000
    final = finalize_recording(folder)
    assert final.is_final and final.was_recovered and final.streams[0].frames == len(a)


# --------------------------------------------------------------------------- finalize


def test_finalize_makes_verified_flac_and_removes_wav(mr_home):
    folder = meeting_dir(mr_home)
    stopped = make_test_recording(folder, 3.0, final=False, events=(MeetingEvent(500, "paused"),))
    wav = {s.stream: sf.read(s.path, dtype="int16")[0] for s in stopped.streams}
    result = finalize_recording(folder)
    assert result.is_final and result.duration_ms == 3000 and result.stop_reason == "user"
    assert [s.path.name for s in result.streams] == ["system.flac", "mic.flac"]
    assert [s.frames for s in result.streams] == [3 * RATE] * 2
    for s in result.streams:
        data, rate = sf.read(s.path, dtype="int16")
        assert rate == RATE and np.array_equal(data, wav[s.stream]), "lossless"
        assert s.peak_db == stopped.streams[0].peak_db
    assert not (folder / "system.wav").exists() and not (folder / "mic.wav").exists()
    assert not list(folder.glob("*.part"))
    assert journal.read_manifest(folder).state == "final"
    assert result.events == stopped.events
    assert (folder / "system.flac").stat().st_size < 3 * RATE * 2


def test_finalize_is_repeatable(mr_home):
    folder = meeting_dir(mr_home)
    make_test_recording(folder, 2.0, final=False)
    first = finalize_recording(folder)
    mtime = (folder / "system.flac").stat().st_mtime_ns
    second = finalize_recording(folder)
    assert second == first
    assert (folder / "system.flac").stat().st_mtime_ns == mtime, "nothing was rewritten"


def test_finalize_after_a_crash_in_the_middle(mr_home):
    """Crash states: a leftover .part, one stream already converted, FLAC renamed but WAV not yet deleted."""
    folder = meeting_dir(mr_home)
    stopped = make_test_recording(folder, 2.0, final=False)
    wav = {s.stream: sf.read(s.path, dtype="int16")[0] for s in stopped.streams}
    (folder / "mic.flac.part").write_bytes(b"half written rubbish")
    # system was finished completely by the crashed run
    sf.write(folder / "system.flac", wav[SYS], RATE, format="FLAC", subtype="PCM_16")
    result = finalize_recording(folder)
    assert result.is_final
    for s in result.streams:
        assert np.array_equal(sf.read(s.path, dtype="int16")[0], wav[s.stream])
    assert not list(folder.glob("*.part")) and not list(folder.glob("*.wav"))


def test_finalize_does_not_trust_a_wrong_flac(mr_home):
    folder = meeting_dir(mr_home)
    stopped = make_test_recording(folder, 2.0, final=False)
    good = sf.read(stopped.streams[0].path, dtype="int16")[0]
    sf.write(folder / "system.flac", good[: RATE // 2], RATE, format="FLAC", subtype="PCM_16")  # too short
    result = finalize_recording(folder)
    assert np.array_equal(sf.read(result.streams[0].path, dtype="int16")[0], good)


def test_finalize_failure_keeps_the_wav_files(mr_home, monkeypatch):
    folder = meeting_dir(mr_home)
    make_test_recording(folder, 2.0, final=False)
    from meetmerge.audio import finalize as fin

    monkeypatch.setattr(fin, "_same_audio", lambda wav, flac: (False, 1))
    with pytest.raises(RecorderError) as e:
        finalize_recording(folder)
    assert e.value.code is RecorderErrorCode.INTERNAL
    assert (folder / "system.wav").exists() and (folder / "mic.wav").exists()
    assert not list(folder.glob("*.flac")) and not list(folder.glob("*.part"))
    assert journal.read_manifest(folder).state == "stopped"
    monkeypatch.undo()
    assert finalize_recording(folder).is_final  # and it works the next time


def test_finalize_refuses_streams_of_different_length(mr_home):
    folder = meeting_dir(mr_home)
    make_test_recording(folder, 2.0, final=False)
    journal.append_zeros(folder / "mic.wav", 10)
    with pytest.raises(RecorderError):
        finalize_recording(folder)
    assert (folder / "system.wav").exists() and (folder / "mic.wav").exists()
    assert journal.read_manifest(folder).state == "stopped"


def test_finalize_recovers_an_interrupted_folder_first(mr_home):
    folder = meeting_dir(mr_home)
    interrupted(folder, 3.0, 3.5)
    result = finalize_recording(folder)
    assert result.is_final and result.was_recovered and result.duration_ms == 3500
    assert sf.info(str(folder / "system.flac")).frames == sf.info(str(folder / "mic.flac")).frames == int(3.5 * RATE)


def test_finalize_empty_folder_raises(mr_home):
    with pytest.raises(RecorderError):
        finalize_recording(meeting_dir(mr_home))


# --------------------------------------------------------------------------- MeetingAudio (UI-3)


@pytest.mark.parametrize("final", [False, True], ids=["wav", "flac"])
def test_meeting_audio_reads_both_streams_mixed(mr_home, final):
    folder = meeting_dir(mr_home)
    result = make_test_recording(folder, 4.0, final=False)
    system = sf.read(result.streams[0].path, dtype="int16")[0].astype(np.int32)
    mic = sf.read(result.streams[1].path, dtype="int16")[0].astype(np.int32)
    if final:
        finalize_recording(folder)
    audio = MeetingAudio(folder)
    try:
        assert audio.sample_rate == RATE and audio.duration_ms == 4000
        assert audio.has_system and audio.has_mic
        whole = audio.read(0, 10 * RATE)
        assert whole.dtype == np.int16 and whole.shape == (4 * RATE,)
        assert np.array_equal(whole, np.clip(system + mic, -32768, 32767))
        part = audio.read(1500, RATE)  # one second from 1.5 s: end of the system tone, start of the mic tone
        assert np.array_equal(part, (system + mic)[int(1.5 * RATE) : int(2.5 * RATE)].astype(np.int16))
        assert part[: RATE // 4].any() and part[-RATE // 4 :].any()
        tail = audio.read(3900, RATE)
        assert len(tail) == RATE // 10, "shorter at the end"
        assert len(audio.read(4000, 100)) == 0 and len(audio.read(99999, 100)) == 0
        assert np.array_equal(audio.read(1500, RATE), part), "reads are repeatable in any order"
        assert np.array_equal(audio.read_stream(MIC, 0, 4 * RATE), mic.astype(np.int16))
    finally:
        audio.close()
    audio.close()  # twice is fine


def test_meeting_audio_clips_instead_of_wrapping(mr_home):
    folder = meeting_dir(mr_home)
    for kind in (SYS, MIC):
        w = JournalWriter(journal.journal_path(folder, kind), RATE)
        w.write(np.full(RATE, 30000, dtype=np.int16))
        w.close()
    journal.write_manifest(folder, Manifest(meeting_uid=folder.name, state="stopped", sample_rate=RATE, frames=RATE, duration_ms=1000))
    with MeetingAudio(folder) as audio:
        assert (audio.read(0, RATE) == 32767).all()


def test_meeting_audio_with_one_or_no_stream(mr_home):
    folder = meeting_dir(mr_home)
    make_test_recording(folder, 1.0, final=True)
    (folder / "mic.flac").unlink()
    with MeetingAudio(folder) as audio:
        assert audio.has_system and not audio.has_mic and audio.duration_ms == 1000
        assert len(audio.read(0, RATE)) == RATE
    (folder / "system.flac").unlink()  # audio deleted (D-5)
    with MeetingAudio(folder) as audio:
        assert not audio.has_system and not audio.has_mic and audio.duration_ms == 0
        assert len(audio.read(0, RATE)) == 0


@pytest.mark.parametrize("fail_at", ["header", "samples"])
def test_one_failed_write_never_overwrites_earlier_audio(tmp_path, fail_at):
    import io

    class Flaky(io.FileIO):
        armed = False

        def write(self, b):
            if self.armed and (self.tell() == 0) == (fail_at == "header"):
                self.armed = False
                raise OSError(5, "transient")
            return super().write(b)

    path = tmp_path / "j.wav"
    w = journal.JournalWriter(path, 16000)
    w._f.close()
    raw = Flaky(path, "w+b")
    w._f = io.BufferedRandom(raw)
    w._f.write(journal.wav_header(16000, 0))
    w.write(np.full(160000, 1000, np.int16))
    w.flush(sync=False)
    w.write(np.full(1000, 2000, np.int16))
    raw.armed = True
    with pytest.raises(OSError):
        w.flush(sync=False)
    w.write(np.full(16000, 3000, np.int16))
    w.close()
    a = np.frombuffer(path.read_bytes()[44:], np.int16)
    assert len(a) == w.frames == 177000
    assert (a[:160000] == 1000).all() and (a[160000:161000] == 2000).all() and (a[161000:] == 3000).all()
