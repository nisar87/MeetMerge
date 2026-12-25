"""Fixtures for the storage tests (owner B). The data folder comes from tests/conftest.py (under .tmp/tests)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from meetmerge.contracts import types as T
from meetmerge.contracts.paths import AppPaths, resolve_home
from meetmerge.contracts.recorder import RecordingResult, StreamFile
from meetmerge.storage import open_repository


@pytest.fixture
def paths(mr_home: Path) -> AppPaths:
    p = AppPaths(resolve_home())
    assert ".tmp" in p.home.parts  # never the real data folder
    p.ensure()
    return p


@pytest.fixture
def repo(paths: AppPaths):
    r = open_repository(paths)
    yield r
    r.close()


def write_audio(folder: Path, seconds: float = 1.0, suffix: str = ".flac", rate: int = 16000) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(seconds * rate)) / rate
    tone = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    for stem in ("system", "mic"):
        sf.write(str(folder / f"{stem}{suffix}"), tone, rate, format="FLAC" if suffix == ".flac" else "WAV", subtype="PCM_16")


def recording_result(paths: AppPaths, uid: str, *, final: bool = True, duration_ms: int = 1000, events=(), recovered: bool = False,
                     system_peak: float = -12.0, mic_peak: float = -20.0) -> RecordingResult:
    folder = paths.meeting_audio_dir(uid)
    suffix = ".flac" if final else ".wav"
    write_audio(folder, duration_ms / 1000, suffix)
    return RecordingResult(
        meeting_uid=uid, folder=folder, started_at="2026-12-25T07:30:12Z", sample_rate=16000, duration_ms=duration_ms,
        streams=(StreamFile(T.StreamKind.SYSTEM, folder / f"system{suffix}", duration_ms * 16, system_peak, True),
                 StreamFile(T.StreamKind.MIC, folder / f"mic{suffix}", duration_ms * 16, mic_peak, True)),
        events=tuple(events), stop_reason="recovered" if recovered else "user", was_recovered=recovered, is_final=final,
    )


_counter = [0]


@pytest.fixture
def make_meeting(repo, paths):
    """make_meeting(title=..., started_at=..., private=..., final=True) -> meeting id, with real audio files on disk."""

    def make(title: str = "Weekly sync", *, started_at: str = "2026-12-25T07:30:12Z", private: bool = False, final: bool = True,
             uid: str | None = None) -> int:
        _counter[0] += 1
        uid = uid or f"{started_at[:4]}{started_at[5:7]}{started_at[8:10]}-073012-{_counter[0]:06x}"
        mid = repo.create_meeting(uid, title, started_at, is_private=private)
        if final:
            repo.finish_recording(mid, recording_result(paths, uid, final=False))
            repo.set_audio_final(mid, recording_result(paths, uid, final=True))
            for stem in ("system", "mic"):
                (paths.meeting_audio_dir(uid) / f"{stem}.wav").unlink(missing_ok=True)
        return mid

    return make


def sample_result(engine: str = "local", model: str = "small", extra_text: str = "") -> T.TranscriptResult:
    return T.TranscriptResult(
        schema_version=1, engine=engine, model=model, language="en", duration_ms=9000, diarized=True,
        segments=(
            T.Segment(0, 1200, "S1", T.StreamKind.SYSTEM, "Good morning everyone", (T.Word(0, 500, "Good", 0.9), T.Word(500, 1200, "morning"))),
            T.Segment(1500, 2500, "me", T.StreamKind.MIC, "Hello, can you hear me?"),
            T.Segment(3000, 5000, "S2", T.StreamKind.SYSTEM, "The delivery date is the fifteenth of March" + extra_text),
            T.Segment(6000, 8000, "S1", T.StreamKind.SYSTEM, "We need the café budget approved"),
        ),
        speakers=("me", "S1", "S2"), stats={"seconds": 1.5},
    )
