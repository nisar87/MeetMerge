"""MeetingAudio: read a time range of a meeting, both streams mixed, for playback and export (UI-3).

Works on the journal (WAV) and on the final files (FLAC). Thread-safe. The two streams are added and
clipped, which is how the meeting sounded to the user.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np
import soundfile as sf

from ..contracts.types import StreamKind
from . import journal
from .journal import STREAMS, final_path, journal_path

log = logging.getLogger(__name__)


class MeetingAudio:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)
        self._lock = threading.Lock()
        self._files: dict[StreamKind, sf.SoundFile] = {}
        manifest = journal.read_manifest(self.folder)
        for kind in STREAMS:
            for path in (final_path(self.folder, kind), journal_path(self.folder, kind)):
                if not path.exists():
                    continue
                try:
                    f = sf.SoundFile(path, "r")
                except Exception:  # noqa: BLE001 - unreadable file: treat the stream as absent
                    log.exception("cannot open %s", path)
                    continue
                self._files[kind] = f
                break
        rates = {f.samplerate for f in self._files.values()}
        if len(rates) > 1:
            self.close()
            raise ValueError(f"streams of {self.folder.name} have different sample rates: {sorted(rates)}")
        self.sample_rate: int = rates.pop() if rates else int(manifest.sample_rate if manifest else 16000)
        frames = max((f.frames for f in self._files.values()), default=0)
        self._frames = int(frames)
        self.duration_ms: int = journal.frames_to_ms(self._frames, self.sample_rate)
        self.has_system: bool = StreamKind.SYSTEM in self._files
        self.has_mic: bool = StreamKind.MIC in self._files

    def read(self, start_ms: int, frames: int) -> np.ndarray:
        """int16, shape (n,), both streams mixed. Shorter than `frames` at the end, empty past the end."""
        start = max(0, int(start_ms) * self.sample_rate // 1000)
        want = max(0, min(int(frames), self._frames - start))
        if want <= 0:
            return np.zeros(0, dtype=np.int16)
        mix = np.zeros(want, dtype=np.int32)
        with self._lock:
            for f in self._files.values():
                if start >= f.frames:
                    continue
                f.seek(start)
                part = f.read(want, dtype="int16")
                mix[: len(part)] += part
        return np.clip(mix, -32768, 32767).astype(np.int16)

    def read_stream(self, kind: StreamKind, start_ms: int, frames: int) -> np.ndarray:
        """One stream alone (int16). Zeros when the meeting has no such stream."""
        start = max(0, int(start_ms) * self.sample_rate // 1000)
        want = max(0, min(int(frames), self._frames - start))
        out = np.zeros(want, dtype=np.int16)
        f = self._files.get(kind)
        if f is None or want <= 0:
            return out
        with self._lock:
            if start < f.frames:
                f.seek(start)
                part = f.read(want, dtype="int16")
                out[: len(part)] = part
        return out

    def close(self) -> None:
        with self._lock:
            for f in self._files.values():
                try:
                    f.close()
                except Exception:  # noqa: BLE001
                    log.exception("closing %s", self.folder)
            self._files.clear()

    def __enter__(self) -> "MeetingAudio":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
