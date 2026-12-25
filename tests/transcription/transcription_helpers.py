"""Fixtures for the transcription tests (owner B). Data folder: tests/conftest.py puts it under .tmp/tests."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from meetmerge.contracts import types as T
from meetmerge.contracts.paths import AppPaths, resolve_home
from meetmerge.contracts.recorder import RecordingResult, StreamFile
from meetmerge.storage import open_repository, open_settings_store


@pytest.fixture
def paths(mr_home: Path) -> AppPaths:
    p = AppPaths(resolve_home())
    assert ".tmp" in p.home.parts
    p.ensure()
    return p


@pytest.fixture
def repo(paths):
    r = open_repository(paths)
    yield r
    r.close()


@pytest.fixture
def store(paths):
    return open_settings_store(paths)


def write_tone(path: Path, seconds: float = 1.0, rate: int = 16000, amplitude: float = 0.2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(seconds * rate)) / rate
    sf.write(str(path), (amplitude * np.sin(2 * np.pi * 330 * t)).astype(np.float32), rate, subtype="PCM_16")


_n = [0]


@pytest.fixture
def make_meeting(repo, paths):
    """make_meeting(private=False, final=True, system_peak=-12, mic_peak=-20) -> id of a meeting with FLAC files on disk."""

    def make(title: str = "Weekly sync", *, private: bool = False, final: bool = True, system_peak: float = -12.0, mic_peak: float = -20.0) -> int:
        _n[0] += 1
        uid = f"20261225-0730{_n[0] % 60:02d}-{_n[0]:06x}"
        folder = paths.meeting_audio_dir(uid)
        mid = repo.create_meeting(uid, title, "2026-12-25T07:30:12Z", is_private=private)
        for stem in ("system", "mic"):
            write_tone(folder / f"{stem}.flac")
        result = RecordingResult(
            meeting_uid=uid, folder=folder, started_at="2026-12-25T07:30:12Z", sample_rate=16000, duration_ms=1000,
            streams=(StreamFile(T.StreamKind.SYSTEM, folder / "system.flac", 16000, system_peak, True),
                     StreamFile(T.StreamKind.MIC, folder / "mic.flac", 16000, mic_peak, True)),
            events=(), stop_reason="user", is_final=final,
        )
        repo.finish_recording(mid, result)
        if final:
            repo.set_audio_final(mid, result)
        return mid

    return make


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 25, 8, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


@pytest.fixture
def clock() -> Clock:
    return Clock()


def audio_fingerprint(paths: AppPaths, repo, meeting_id: int) -> dict[str, bytes]:
    folder = Path(repo.get_meeting(meeting_id).audio_dir)
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}
