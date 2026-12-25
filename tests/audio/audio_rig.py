"""Helpers for the audio tests: a recorder on fake sources with a clock the test moves by hand."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import soundfile as sf

from meetmerge.audio.recorder import Recorder
from meetmerge.audio.testing import FakeBackend, ManualClock
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.recorder import StartRequest
from meetmerge.contracts.types import StreamKind

GB = 1024**3


class Rig:
    """Recorder(threaded=False) + FakeBackend + ManualClock. `run()` plays time forward in 20 ms steps:
    each step the chosen sources deliver 20 ms, every 100 ms the writer ticks, every second the device
    watcher runs: the same rhythm as the real threads."""

    STEP = 0.02

    def __init__(self, home: Path) -> None:
        self.paths = AppPaths(home)
        self.clock = ManualClock()
        self.backend = FakeBackend(self.clock)
        self.free = 50 * GB
        self.rec = Recorder(self.backend, clock=self.clock, threaded=False, disk_free=lambda _p: self.free)
        self.events: list = []
        self.rec.subscribe(self.events.append)
        self.uid = "20261225-073012-a1b2c3"
        self.folder = self.paths.meeting_audio_dir(self.uid)
        self._steps = 0

    def request(self, **kw) -> StartRequest:
        kw.setdefault("keepalive_silence", False)
        return StartRequest(meeting_uid=self.uid, folder=self.folder, **kw)

    def start(self, **kw) -> None:
        self.rec.start(self.request(**kw))

    @property
    def system(self):
        return self.backend.source(StreamKind.SYSTEM)

    @property
    def mic(self):
        return self.backend.source(StreamKind.MIC)

    def run(self, seconds: float, *, system: bool = True, mic: bool = True, system_hz: float = 440.0, mic_hz: float = 220.0,
            system_amp: float = 0.25, mic_amp: float = 0.25) -> None:
        for _ in range(int(round(seconds / self.STEP))):
            self.clock.advance(self.STEP)
            self._steps += 1
            if system and self.backend.sources[StreamKind.SYSTEM]:
                self.system.feed_tone(self.STEP, system_hz, system_amp)
            if mic and self.backend.sources[StreamKind.MIC]:
                self.mic.feed_tone(self.STEP, mic_hz, mic_amp)
            if self._steps % 5 == 0:
                self.rec.tick()
            if self._steps % 50 == 0:
                self.rec.watch()

    def of(self, cls) -> list:
        return [e for e in self.events if isinstance(e, cls)]

    def read(self, kind: StreamKind) -> np.ndarray:
        for name in (f"{kind.value}.flac", f"{kind.value}.wav"):
            if (self.folder / name).exists():
                data, rate = sf.read(self.folder / name, dtype="int16")
                return data
        raise FileNotFoundError(kind.value)

    def manifest(self) -> dict:
        return json.loads((self.folder / "manifest.json").read_text(encoding="utf-8"))

    def journal_events(self) -> list[dict]:
        return [json.loads(line) for line in (self.folder / "events.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]


def loud_ranges(samples: np.ndarray, rate: int, threshold: int = 1000, window_ms: int = 10) -> list[tuple[float, float]]:
    """(start_s, end_s) of the loud parts of a signal."""
    win = rate * window_ms // 1000
    n = len(samples) // win
    if n == 0:
        return []
    env = np.abs(samples[: n * win].astype(np.int32)).reshape(n, win).max(axis=1) > threshold
    edges = np.diff(np.concatenate(([0], env.astype(np.int8), [0])))
    starts = np.where(edges == 1)[0]
    ends = np.where(edges == -1)[0]
    return [(s * win / rate, e * win / rate) for s, e in zip(starts, ends)]
