"""Crash-safe files of one meeting: the WAV journal, events.jsonl and manifest.json (ARCHITECTURE 5.4, 5.5).

The journal is a plain PCM 16-bit mono WAV written by this module itself (44-byte header + samples), so
that the header can be refreshed at every flush and the file can be fsync'ed. Any WAV reader (soundfile)
opens it. After a kill the header may be up to one flush interval stale: `repair_wav_header` fixes it
from the file size.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import math
import os
import struct
import threading
from pathlib import Path

import numpy as np

from ..contracts.paths import EVENTS_NAME, FINAL_SUFFIX, JOURNAL_SUFFIX, MANIFEST_NAME
from ..contracts.recorder import MANIFEST_VERSION, Manifest, RecordingResult, StreamFile
from ..contracts.types import MeetingEvent, StreamKind

log = logging.getLogger(__name__)

WAV_HEADER_BYTES = 44
BYTES_PER_FRAME = 2  # mono, 16-bit
WAV_MAX_FRAMES = (0xFFFFFFFF - WAV_HEADER_BYTES) // BYTES_PER_FRAME  # a WAV cannot be larger than 4 GB
SILENT_DB = -120.0
SILENT_STREAM_DB = -60.0  # a whole recording below this held no sound
SILENT_STREAM_MIN_MS = 10_000  # shorter recordings are tests or mistakes
_ZERO_BLOCK = bytes(16000 * BYTES_PER_FRAME)

STREAMS: tuple[StreamKind, StreamKind] = (StreamKind.SYSTEM, StreamKind.MIC)


def journal_path(folder: Path, kind: StreamKind) -> Path:
    return folder / f"{kind.value}{JOURNAL_SUFFIX}"


def final_path(folder: Path, kind: StreamKind) -> Path:
    return folder / f"{kind.value}{FINAL_SUFFIX}"


def silent_stream_events(streams, duration_ms: int, threshold_db: float = SILENT_STREAM_DB) -> list[MeetingEvent]:
    """One 'silent_stream' event for each (kind, peak dB, had_device) that held no sound in the whole recording."""
    if duration_ms < SILENT_STREAM_MIN_MS:
        return []
    return [MeetingEvent(t_ms=duration_ms, kind="silent_stream", stream=kind, detail={"had_device": bool(had)})
            for kind, peak_db, had in streams if peak_db < threshold_db]


def peak_to_db(peak: int | float) -> float:
    """Largest absolute int16 sample value to dBFS. 0 gives -120.0."""
    if peak <= 0:
        return SILENT_DB
    return max(SILENT_DB, round(20.0 * math.log10(min(float(peak), 32768.0) / 32768.0), 2))


def wav_header(rate: int, data_bytes: int) -> bytes:
    data_bytes = min(data_bytes, 0xFFFFFFFF - 36)
    return (
        b"RIFF"
        + struct.pack("<I", 36 + data_bytes)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * BYTES_PER_FRAME, BYTES_PER_FRAME, 16)
        + b"data"
        + struct.pack("<I", data_bytes)
    )


# --------------------------------------------------------------------------- WAV journal


class JournalWriter:
    """Append-only PCM16 mono WAV. Not thread-safe: only the writer thread (or a caller holding the
    recorder lock) uses it. Errors are raised to the caller, never swallowed."""

    def __init__(self, path: Path, rate: int, *, fsync_every: int = 5) -> None:
        self.path = Path(path)
        self.rate = rate
        self.frames = 0
        self._fsync_every = max(1, fsync_every)
        self._flushes = 0
        self._misplaced = False  # True after a failed write: the file position cannot be trusted
        self._f = open(self.path, "w+b")
        self._f.write(wav_header(rate, 0))
        self._f.flush()

    @property
    def closed(self) -> bool:
        return self._f.closed

    def _to_end(self) -> None:
        """After a failed write or header refresh, go back to the end of the good samples. Without this the
        next samples would land on top of the start of the recording."""
        if self._misplaced:
            self._f.seek(WAV_HEADER_BYTES + self.frames * BYTES_PER_FRAME)
        self._misplaced = True  # until the caller finished without an error

    def write(self, samples: np.ndarray) -> None:
        if len(samples) == 0:
            return
        self._to_end()
        if samples.dtype != np.dtype("<i2"):
            samples = samples.astype("<i2")
        self._f.write(samples.tobytes())
        self.frames += len(samples)
        self._misplaced = False

    def write_zeros(self, frames: int) -> None:
        self._to_end()
        left = int(frames) * BYTES_PER_FRAME
        while left > 0:
            n = min(left, len(_ZERO_BLOCK))
            self._f.write(_ZERO_BLOCK[:n])
            left -= n
        self.frames += max(0, int(frames))
        self._misplaced = False

    def flush(self, *, sync: bool | None = None) -> None:
        """Push everything to the operating system and refresh the header. Every `fsync_every`-th call
        (or with sync=True) also asks the disk to store it (limits the loss on a power cut)."""
        data_bytes = self.frames * BYTES_PER_FRAME
        self._misplaced = True
        self._f.seek(0)
        self._f.write(wav_header(self.rate, data_bytes))
        self._f.seek(WAV_HEADER_BYTES + data_bytes)
        self._f.flush()
        self._misplaced = False
        self._flushes += 1
        if sync or (sync is None and self._flushes % self._fsync_every == 0):
            os.fsync(self._f.fileno())

    def close(self) -> None:
        if self._f.closed:
            return
        try:
            self.flush(sync=True)
        finally:
            self._f.close()


def repair_wav_header(path: Path, rate: int | None = None) -> tuple[int, int]:
    """Make the WAV header agree with the file size and cut the file to whole frames.
    Returns (frames, sample_rate). `rate` is used when the header is missing or unreadable.
    Raises OSError/ValueError when the file cannot be repaired (no header and no rate given)."""
    path = Path(path)
    size = path.stat().st_size
    with open(path, "r+b") as f:
        head = f.read(4096)
        data_at = head.find(b"data")
        ok = head[:4] == b"RIFF" and head[8:12] == b"WAVE" and data_at >= 12
        found_rate = None
        fmt_at = head.find(b"fmt ")
        if ok and 0 <= fmt_at and fmt_at + 16 <= len(head):
            channels, found_rate = struct.unpack_from("<HI", head, fmt_at + 10)
            if channels != 1 or found_rate <= 0:
                ok = False
        if not ok:
            # No usable header (power cut before the first flush reached the disk, or a damaged sector).
            # Our own journals always have the 44-byte header, so the samples start at byte 44.
            if rate is None:
                raise ValueError(f"{path.name}: no WAV header and no sample rate known")
            n = max(0, size - WAV_HEADER_BYTES) // BYTES_PER_FRAME * BYTES_PER_FRAME
            f.seek(0)
            f.write(wav_header(rate, n))
            f.truncate(WAV_HEADER_BYTES + n)
            return n // BYTES_PER_FRAME, rate
        data_start = data_at + 8
        n = max(0, size - data_start) // BYTES_PER_FRAME * BYTES_PER_FRAME
        f.seek(4)
        f.write(struct.pack("<I", data_start + n - 8))
        f.seek(data_at + 4)
        f.write(struct.pack("<I", n))
        f.truncate(data_start + n)
        f.flush()
        os.fsync(f.fileno())
    return n // BYTES_PER_FRAME, int(found_rate or rate or 0)


def append_zeros(path: Path, frames: int) -> None:
    """Append zero frames to a (repaired) journal WAV and fix its header."""
    if frames <= 0:
        return
    with open(path, "r+b") as f:
        f.seek(0, os.SEEK_END)
        left = frames * BYTES_PER_FRAME
        while left > 0:
            n = min(left, len(_ZERO_BLOCK))
            f.write(_ZERO_BLOCK[:n])
            left -= n
    repair_wav_header(path)


# --------------------------------------------------------------------------- events.jsonl


def event_to_json(event: MeetingEvent) -> str:
    return json.dumps(
        {
            "t_ms": int(event.t_ms),
            "kind": event.kind,
            "stream": event.stream.value if event.stream else None,
            "detail": event.detail,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def event_from_obj(obj: dict) -> MeetingEvent:
    stream = obj.get("stream")
    detail = obj.get("detail")
    return MeetingEvent(
        t_ms=int(obj["t_ms"]),
        kind=str(obj["kind"]),
        stream=StreamKind(stream) if stream else None,
        detail=detail if isinstance(detail, dict) else {},
    )


class EventLog:
    """events.jsonl: one JSON line per event, flushed at once. Thread-safe."""

    def __init__(self, folder: Path) -> None:
        self.path = Path(folder) / EVENTS_NAME
        self._lock = threading.Lock()
        self._events: list[MeetingEvent] = []
        self._f = open(self.path, "a", encoding="utf-8", newline="\n")

    def add(self, event: MeetingEvent) -> None:
        with self._lock:
            self._events.append(event)
            if self._f.closed:
                return
            self._f.write(event_to_json(event) + "\n")
            self._f.flush()

    def events(self) -> tuple[MeetingEvent, ...]:
        with self._lock:
            return tuple(sorted(self._events, key=lambda e: e.t_ms))

    def close(self) -> None:
        with self._lock:
            if not self._f.closed:
                try:
                    self._f.flush()
                    os.fsync(self._f.fileno())
                finally:
                    self._f.close()


def read_events(folder: Path, *, repair: bool = False) -> tuple[MeetingEvent, ...]:
    """Read events.jsonl. A broken line (normally only the last one, after a crash) is ignored.
    With repair=True a file with broken lines is rewritten with the good lines only, so that new
    lines can be appended safely."""
    path = Path(folder) / EVENTS_NAME
    try:
        raw = path.read_bytes()
    except OSError:
        return ()
    events: list[MeetingEvent] = []
    broken = not raw.endswith(b"\n") and bool(raw)
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            events.append(event_from_obj(json.loads(text.decode("utf-8"))))
        except (ValueError, KeyError, TypeError):
            broken = True
    if repair and broken:
        try:
            tmp = path.with_name(path.name + ".tmp")
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                for e in events:
                    f.write(event_to_json(e) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError:
            log.exception("could not repair %s", path)
    return tuple(sorted(events, key=lambda e: e.t_ms))


def append_event(folder: Path, event: MeetingEvent) -> None:
    with open(Path(folder) / EVENTS_NAME, "a", encoding="utf-8", newline="\n") as f:
        f.write(event_to_json(event) + "\n")
        f.flush()
        os.fsync(f.fileno())


# --------------------------------------------------------------------------- manifest.json


def write_manifest(folder: Path, manifest: Manifest) -> None:
    """Atomic: write a temporary file, fsync, rename over manifest.json."""
    folder = Path(folder)
    tmp = folder / (MANIFEST_NAME + ".tmp")
    text = json.dumps(dataclasses.asdict(manifest), ensure_ascii=False, indent=1)
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, folder / MANIFEST_NAME)


def read_manifest(folder: Path) -> Manifest | None:
    """None when the file is missing or unreadable."""
    try:
        obj = json.loads((Path(folder) / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    names = {f.name for f in dataclasses.fields(Manifest)}
    try:
        m = Manifest(**{k: v for k, v in obj.items() if k in names})
    except TypeError:
        return None
    if not isinstance(m.system, dict):
        m.system = {}
    if not isinstance(m.mic, dict):
        m.mic = {}
    if not m.version:
        m.version = MANIFEST_VERSION
    return m


def stream_info(manifest: Manifest, kind: StreamKind) -> dict:
    return manifest.system if kind is StreamKind.SYSTEM else manifest.mic


def result_from_manifest(folder: Path, manifest: Manifest) -> RecordingResult:
    """Build the RecordingResult of a stopped or final recording from what is on disk."""
    folder = Path(folder)
    is_final = manifest.state == "final"
    streams = []
    for kind in STREAMS:
        info = stream_info(manifest, kind)
        default = final_path(folder, kind) if is_final else journal_path(folder, kind)
        name = info.get("file")
        path = folder / name if isinstance(name, str) and name else default
        if not path.exists() and default.exists():
            path = default
        streams.append(
            StreamFile(
                stream=kind,
                path=path,
                frames=int(manifest.frames),
                peak_db=float(info.get("peak_db", SILENT_DB)),
                had_device=bool(info.get("had_device", False)),
            )
        )
    return RecordingResult(
        meeting_uid=manifest.meeting_uid or folder.name,
        folder=folder,
        started_at=manifest.started_at,
        sample_rate=int(manifest.sample_rate),
        duration_ms=int(manifest.duration_ms),
        streams=tuple(streams),
        events=read_events(folder),
        stop_reason=manifest.stop_reason,
        was_recovered=bool(manifest.was_recovered),
        is_final=is_final,
    )


def frames_to_ms(frames: int, rate: int) -> int:
    return int(frames * 1000 // rate) if rate > 0 else 0
