"""Where everything lives on disk (ST-1). Real code, used by every process.

Data folder resolution order:
  1. environment variable MEETMERGE_HOME   (tests and agents ALWAYS set this, inside the project's .tmp/)
  2. the pointer file  %LOCALAPPDATA%\\MeetMerge\\home.txt   (one line: the folder chosen in Settings)
  3. the default       %USERPROFILE%\\MeetMerge

The pointer file is the only thing the app keeps outside the data folder, besides Windows credentials
and the optional "start with Windows" registry entry. It cannot live inside the folder it points to.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_HOME = "MEETMERGE_HOME"
ENV_SECRET_BACKEND = "MEETMERGE_SECRET_BACKEND"  # 'keyring' (default) | 'file' (tests only)


def pointer_file() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "MeetMerge" / "home.txt"


def default_home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home()) / "MeetMerge"


def resolve_home() -> Path:
    """Return the data folder. Does not create it."""
    env = os.environ.get(ENV_HOME)
    if env:
        return Path(env).expanduser().resolve()
    try:
        text = pointer_file().read_text(encoding="utf-8").strip()
        if text:
            return Path(text)
    except OSError:
        pass
    return default_home()


def write_pointer(home: Path) -> None:
    """Remember a new data folder (D-10). Never called when MEETMERGE_HOME is set."""
    if os.environ.get(ENV_HOME):
        return
    p = pointer_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(str(home), encoding="utf-8")
    try:
        os.replace(tmp, p)  # the assistants' server reads this file at any moment: it must never see half of it
    except OSError:  # being read just now
        p.write_text(str(home), encoding="utf-8")
        tmp.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class AppPaths:
    """All paths, derived from the data folder. Build it once: AppPaths(resolve_home())."""

    home: Path

    @property
    def settings_file(self) -> Path:
        return self.home / "settings.toml"

    @property
    def db_file(self) -> Path:
        return self.home / "meetings.db"

    @property
    def audio_root(self) -> Path:
        return self.home / "audio"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def models_dir(self) -> Path:
        """Whisper models (Hugging Face cache layout) and diarization models."""
        return self.home / "models"

    @property
    def jobs_dir(self) -> Path:
        """Working folders of transcription jobs: jobs/job_<id>/ ."""
        return self.home / "jobs"

    @property
    def exports_dir(self) -> Path:
        return self.home / "exports"

    def meeting_audio_dir(self, uid: str) -> Path:
        """audio/<YYYY>/<uid>/ . `uid` starts with the date: '20261225-073012-a1b2c3'."""
        return self.audio_root / uid[:4] / uid

    def job_dir(self, job_id: int) -> Path:
        return self.jobs_dir / f"job_{job_id}"

    def ensure(self) -> None:
        for d in (self.home, self.audio_root, self.logs_dir, self.models_dir, self.jobs_dir):
            d.mkdir(parents=True, exist_ok=True)


# File names inside a meeting's audio folder. Fixed; nobody invents others.
MANIFEST_NAME = "manifest.json"
EVENTS_NAME = "events.jsonl"
JOURNAL_SUFFIX = ".wav"  # system.wav / mic.wav while recording
FINAL_SUFFIX = ".flac"  # system.flac / mic.flac after finalize
