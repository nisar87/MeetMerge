"""Contract between the audio recorder (owner A) and everything else.

The recorder knows nothing about SQLite, Qt, engines or MCP. It gets a folder, records two aligned
streams into it, and reports what happens through events. The app (owner D) connects it to storage.

Threading: every method may be called from any thread. Events are delivered on a recorder-owned
listener thread, never on the caller's thread. A Qt listener must forward them with a queued signal.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Callable, Protocol

from .types import MeetingEvent, StreamKind

MANIFEST_VERSION = 1


class RecorderState(StrEnum):
    IDLE = "idle"
    STARTING = "starting"
    RECORDING = "recording"
    PAUSED = "paused"
    STOPPING = "stopping"  # UI label 'Saving…'


class RecorderErrorCode(StrEnum):
    NO_OUTPUT_DEVICE = "no_output_device"  # no loopback device at all: cannot start
    DEVICE_OPEN_FAILED = "device_open_failed"
    DISK_FULL = "disk_full"  # below the stop limit: refused to start, or stopped safely
    FOLDER_NOT_WRITABLE = "folder_not_writable"
    ALREADY_RECORDING = "already_recording"
    NOT_RECORDING = "not_recording"
    PROCESS_DIED = "process_died"  # the isolated recorder process ended unexpectedly
    INTERNAL = "internal"


class RecorderError(Exception):
    def __init__(self, code: RecorderErrorCode, message: str = "") -> None:
        super().__init__(f"{code.value}: {message}" if message else code.value)
        self.code = code
        self.message = message


# --------------------------------------------------------------------------- devices


@dataclass(frozen=True, slots=True)
class AudioDevice:
    id: str  # Windows endpoint id (stable across restarts), e.g. '{0.0.0.00000000}.{6372...}'
    name: str  # friendly name, e.g. 'Speakers (USB headset)'
    kind: StreamKind  # SYSTEM = an output device (captured through loopback), MIC = an input device
    is_default: bool
    sample_rate: int
    channels: int


@dataclass(frozen=True, slots=True)
class DeviceList:
    outputs: tuple[AudioDevice, ...]
    inputs: tuple[AudioDevice, ...]


# --------------------------------------------------------------------------- start / result


@dataclass(frozen=True, slots=True)
class StartRequest:
    """Everything the recorder needs. Built by the app from Settings; the recorder does not read settings."""

    meeting_uid: str
    folder: Path  # AppPaths.meeting_audio_dir(uid); the recorder creates it
    system_device_id: str = ""  # '' = follow the Windows default
    mic_device_id: str = ""
    sample_rate: int = 16000
    keepalive_silence: bool = True
    align_tolerance_ms: int = 100
    flush_seconds: float = 1.0
    warn_system_silence: bool = True
    warn_mic_silence: bool = False
    silence_warn_seconds: int = 60
    silence_threshold_db: float = -60.0
    disk_stop_bytes: int = 500 * 1024 * 1024
    max_hours: float = 12.0


@dataclass(frozen=True, slots=True)
class StreamFile:
    stream: StreamKind
    path: Path  # system.wav / mic.wav (journal) or system.flac / mic.flac (final)
    frames: int
    peak_db: float  # loudest sample of the whole stream, dBFS; -120.0 for pure silence
    had_device: bool  # False when no device existed for this stream (file is all zeros)


@dataclass(frozen=True, slots=True)
class RecordingResult:
    """A finished (or recovered) recording on disk. Both stream files have exactly the same frame count."""

    meeting_uid: str
    folder: Path
    started_at: str  # UTC ISO time of the first sample
    sample_rate: int
    duration_ms: int  # recorded time, pauses excluded
    streams: tuple[StreamFile, ...]  # always two: SYSTEM then MIC
    events: tuple[MeetingEvent, ...]
    stop_reason: str  # 'user' | 'disk_full' | 'error' | 'max_hours' | 'process_died' | 'recovered'
    was_recovered: bool = False
    is_final: bool = False  # True after finalize (FLAC); False while the files are still .wav


# --------------------------------------------------------------------------- events


@dataclass(frozen=True, slots=True)
class StateChanged:
    state: RecorderState
    meeting_uid: str | None
    elapsed_ms: int = 0


@dataclass(frozen=True, slots=True)
class Levels:
    """Sent about 10 times per second while recording or previewing (REC-9)."""

    system_peak_db: float  # dBFS, -120.0 .. 0.0
    system_rms_db: float
    mic_peak_db: float
    mic_rms_db: float
    elapsed_ms: int  # recorded time, pauses excluded; 0 in preview


@dataclass(frozen=True, slots=True)
class SilenceWarning:
    """Sent when a stream has been silent for the configured time, and again with active=False when sound returns."""

    stream: StreamKind
    active: bool
    silent_seconds: int


@dataclass(frozen=True, slots=True)
class DeviceChanged:
    """The device of a stream changed or disappeared; recording continued (REC-6). Also written to events.jsonl."""

    stream: StreamKind
    old_name: str
    new_name: str  # '' when no device is left for this stream (zeros are recorded until one appears)
    t_ms: int


@dataclass(frozen=True, slots=True)
class CallDevice:
    """Windows has two default devices: one for normal sound and one for calls. Sent when a stream follows the Windows
    default and the device for calls is another one, and again with call_name='' when they no longer differ."""

    stream: StreamKind
    recorded_name: str
    call_name: str


@dataclass(frozen=True, slots=True)
class PcSlept:
    """The PC was asleep during the recording. That time is left out; the recording goes on. Also in events.jsonl ('slept')."""

    t_ms: int  # recorded time at which the PC fell asleep
    seconds: int


@dataclass(frozen=True, slots=True)
class DiskLow:
    free_bytes: int
    will_stop: bool  # True: below the stop limit, the recorder is stopping safely now


@dataclass(frozen=True, slots=True)
class RecorderProblem:
    """Something went wrong but recording goes on (or could not start). `fatal` means the recorder is now IDLE."""

    code: RecorderErrorCode
    message: str
    fatal: bool


@dataclass(frozen=True, slots=True)
class RecordingStopped:
    """Sent once after every recording, whoever stopped it (user, disk full, max hours, process death)."""

    result: RecordingResult


RecorderEvent = StateChanged | Levels | SilenceWarning | DeviceChanged | CallDevice | PcSlept | DiskLow | RecorderProblem | RecordingStopped
RecorderListener = Callable[[RecorderEvent], None]
Unsubscribe = Callable[[], None]


# --------------------------------------------------------------------------- the control interface


class RecorderControl(Protocol):
    """Implemented by audio.Recorder (in-process), audio.RecorderProcess (isolated, default) and
    audio.testing.FakeRecorder (tests of other owners). Get one with audio.create_recorder(...)."""

    def state(self) -> RecorderState: ...

    def subscribe(self, listener: RecorderListener) -> Unsubscribe: ...

    def list_devices(self) -> DeviceList:
        """Current devices. Re-reads Windows every call (cheap, a few ms)."""
        ...

    def start(self, request: StartRequest) -> None:
        """Start recording. Returns when the first audio is on disk or raises RecorderError.
        Takes up to about 2 seconds; call it from a worker thread."""
        ...

    def pause(self) -> None:
        """Nothing is recorded while paused; the timeline does not advance. Both streams stay aligned."""
        ...

    def resume(self) -> None: ...

    def stop(self) -> RecordingResult:
        """Stop, pad both streams to the same length, close the journal files, write the manifest.
        Blocks for under 2 seconds. The same result is also sent as RecordingStopped."""
        ...

    def start_preview(self, system_device_id: str = "", mic_device_id: str = "") -> None:
        """Send Levels events without recording (Settings > Audio meters). Ignored while recording."""
        ...

    def stop_preview(self) -> None: ...

    def play_test_tone(self, device_id: str = "", seconds: float = 2.0) -> None:
        """Play a quiet tone on an output device so the user sees the speaker meter move."""
        ...

    def close(self) -> None:
        """Stop a running recording safely and release everything. Called at app exit."""
        ...


# --------------------------------------------------------------------------- audio source (for A's own tests and fakes)


@dataclass(frozen=True, slots=True)
class SourceFormat:
    sample_rate: int
    channels: int


class AudioSource(Protocol):
    """One capture stream. Real: audio/wasapi.py (PyAudioWPatch). Tests: audio/testing.py FakeSource.

    The source calls `on_chunk(pcm16_bytes, frame_count, arrival_monotonic_seconds)` from its own thread
    whenever the device delivers data. It delivers NOTHING while the device is silent or gone: filling
    gaps is the timeline's job, not the source's."""

    def open(self, on_chunk: Callable[[bytes, int, float], None]) -> SourceFormat: ...

    def is_alive(self) -> bool: ...

    def close(self) -> None: ...


# --------------------------------------------------------------------------- manifest.json (written by A, read by A's recovery)


@dataclass(slots=True)
class Manifest:
    """`manifest.json` in the meeting's audio folder. Written at start (state='recording'), rewritten
    atomically at stop and at finalize. Recovery looks for manifests whose state is 'recording'."""

    version: int = MANIFEST_VERSION
    meeting_uid: str = ""
    state: str = "recording"  # 'recording' | 'stopped' | 'final'
    started_at: str = ""
    sample_rate: int = 16000
    duration_ms: int = 0
    frames: int = 0
    stop_reason: str = ""
    was_recovered: bool = False
    pid: int = 0  # recorder process id while state == 'recording'
    system: dict = field(default_factory=dict)  # {'file': 'system.wav', 'peak_db': -12.3, 'had_device': True, 'device_name': '...'}
    mic: dict = field(default_factory=dict)
