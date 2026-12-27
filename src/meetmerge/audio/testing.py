"""Test helpers for everybody (no audio device needed).

For other packages:
    FakeRecorder                 a RecorderControl without devices; writes a tiny real recording on stop()
    make_test_recording(folder)  a complete meeting folder on disk (WAV journal or final FLAC)

For the audio tests themselves:
    ManualClock, FakeSource, FakeBackend   scripted sources and an injected clock for `Recorder`
    FakeBackend.realtime()                 tone generators that deliver in real time (used when the
                                           environment variable MEETMERGE_FAKE_AUDIO=1 is set)
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import numpy as np

from ..contracts.recorder import (
    AudioDevice,
    DeviceList,
    Manifest,
    RecorderError,
    RecorderErrorCode,
    RecorderEvent,
    RecorderListener,
    RecorderState,
    RecordingResult,
    RecordingStopped,
    SourceFormat,
    StartRequest,
    StateChanged,
    Unsubscribe,
)
from ..contracts.types import MeetingEvent, StreamKind, utc_now_iso
from . import journal
from .devices import OpenedSource
from .finalize import finalize_recording
from .journal import STREAMS, JournalWriter, journal_path

log = logging.getLogger(__name__)

FAKE_OUTPUT_ID = "{0.0.0.00000000}.{fake-output-1}"
FAKE_MIC_ID = "{0.0.1.00000000}.{fake-mic-1}"


# =========================================================================== clock and sources


class ManualClock:
    """A monotonic clock that only moves when the test says so."""

    def __init__(self, start: float = 1000.0) -> None:
        self.t = float(start)

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += seconds
        return self.t


def tone(seconds: float, rate: int, hz: float = 440.0, amplitude: float = 0.25, phase_frames: int = 0) -> np.ndarray:
    """A sine as int16, continuous across calls when `phase_frames` is the number of frames made so far."""
    n = int(round(seconds * rate))
    t = (np.arange(n, dtype=np.float64) + phase_frames) / rate
    return np.rint(np.sin(2 * np.pi * hz * t) * amplitude * 32767.0).astype(np.int16)


class FakeSource:
    """contracts.recorder.AudioSource with scripted delivery. Like a real device it delivers nothing
    unless told to: `feed(...)` hands one chunk to the recorder with the current clock time as arrival."""

    def __init__(self, clock: Callable[[], float], rate: int = 48000, channels: int = 2, *, realtime_hz: float | None = None, amplitude: float = 0.2) -> None:
        self.clock = clock
        self.rate = rate
        self.channels = channels
        self.alive = False
        self.closed = False
        self.frames_fed = 0
        self.fail_open: Exception | None = None
        self._on_chunk: Callable[[bytes, int, float], None] | None = None
        self._realtime_hz = realtime_hz
        self._amplitude = amplitude
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # --- AudioSource
    def open(self, on_chunk: Callable[[bytes, int, float], None]) -> SourceFormat:
        if self.fail_open is not None:
            raise self.fail_open
        self._on_chunk = on_chunk
        self.alive = True
        if self._realtime_hz is not None:
            self._thread = threading.Thread(target=self._run_realtime, name="fake-source", daemon=True)
            self._thread.start()
        return SourceFormat(self.rate, self.channels)

    def is_alive(self) -> bool:
        return self.alive and not self.closed

    def close(self) -> None:
        self.closed = True
        self.alive = False
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(1.0)

    # --- script
    def feed(self, samples: np.ndarray, at: float | None = None) -> None:
        """Deliver mono int16 samples (copied to every channel) as one chunk."""
        if self._on_chunk is None or self.closed or not self.alive:
            return
        mono = np.asarray(samples, dtype="<i2")
        data = mono.tobytes() if self.channels == 1 else np.repeat(mono[:, None], self.channels, axis=1).tobytes()
        self.frames_fed += len(mono)
        self._on_chunk(data, len(mono), self.clock() if at is None else at)

    def feed_tone(self, seconds: float, hz: float = 440.0, amplitude: float = 0.25) -> np.ndarray:
        samples = tone(seconds, self.rate, hz, amplitude, self.frames_fed)
        self.feed(samples)
        return samples

    def feed_silence(self, seconds: float) -> None:
        self.feed(np.zeros(int(round(seconds * self.rate)), dtype=np.int16))

    def die(self) -> None:
        """The device vanished: no more data, `is_alive()` is False."""
        self.alive = False
        self._stop.set()

    def _run_realtime(self) -> None:
        block = self.rate // 50  # 20 ms
        t0 = time.monotonic()
        sent = 0
        while not self._stop.is_set():
            due = int((time.monotonic() - t0) * self.rate)
            while due - sent >= block and not self._stop.is_set():
                self.feed(tone(block / self.rate, self.rate, self._realtime_hz, self._amplitude, sent))
                sent += block
            self._stop.wait(0.005)


class FakeOutput:
    """devices.OutputStream that discards what is written (and blocks a little, like a real device)."""

    def __init__(self, device_id: str, rate: int = 48000, channels: int = 2) -> None:
        self.device_id = device_id
        self.sample_rate = rate
        self.channels = channels
        self.closed = False
        self.frames = 0
        self.fail: Exception | None = None

    def write(self, pcm16: bytes) -> None:
        if self.fail is not None:
            raise self.fail
        if self.closed:
            raise OSError("stream closed")
        self.frames += len(pcm16) // (2 * self.channels)
        time.sleep(0.02)

    def close(self) -> None:
        self.closed = True


@dataclass
class FakeDevice:
    id: str
    name: str
    kind: StreamKind
    rate: int = 48000
    channels: int = 2
    present: bool = True
    known: bool = True  # False: PortAudio has not seen it yet, a rescan() is needed before it can be opened


class FakeBackend:
    """devices.AudioBackend with scripted devices. One output and one microphone by default."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, *, with_mic: bool = True, with_output: bool = True, realtime: bool = False) -> None:
        self.clock = clock
        self.devices: dict[str, FakeDevice] = {}
        self.defaults: dict[StreamKind, str] = {StreamKind.SYSTEM: "", StreamKind.MIC: ""}
        self.call_defaults: dict[StreamKind, str] = {}  # stream -> device for calls, when it is not the default
        self.sources: dict[StreamKind, list[FakeSource]] = {StreamKind.SYSTEM: [], StreamKind.MIC: []}
        self.outputs: list[FakeOutput] = []
        self.fail_open: set[str] = set()  # device ids whose streams cannot be opened
        self.rescans = 0
        self.closed = False
        self._realtime = realtime
        if with_output:
            self.add_device(FAKE_OUTPUT_ID, "Fake Speakers", StreamKind.SYSTEM, default=True)
        if with_mic:
            self.add_device(FAKE_MIC_ID, "Fake Microphone", StreamKind.MIC, default=True)

    @classmethod
    def realtime(cls) -> "FakeBackend":
        """Sources that produce tones in real time: 440 Hz as system audio, 220 Hz as microphone."""
        return cls(time.monotonic, realtime=True)

    # --- script
    def add_device(self, device_id: str, name: str, kind: StreamKind, *, rate: int = 48000, channels: int = 2, default: bool = False, known: bool = True) -> FakeDevice:
        dev = FakeDevice(device_id, name, kind, rate, channels, True, known)
        self.devices[device_id] = dev
        if default:
            self.defaults[kind] = device_id
        return dev

    def remove_device(self, device_id: str, new_default: str = "") -> None:
        """Unplug a device: its sources die, the default moves to `new_default` ('' = no device left)."""
        dev = self.devices[device_id]
        dev.present = False
        for src in self.sources[dev.kind]:
            if getattr(src, "device_id", None) == device_id:
                src.die()
        if self.defaults[dev.kind] == device_id:
            self.defaults[dev.kind] = new_default

    def set_default(self, kind: StreamKind, device_id: str) -> None:
        self.defaults[kind] = device_id

    def source(self, kind: StreamKind) -> FakeSource:
        """The source in use: the one opened most recently that is still open."""
        every = self.sources[kind]
        return next((s for s in reversed(every) if not s.closed), every[-1])

    # --- AudioBackend
    def list_devices(self) -> DeviceList:
        def make(kind: StreamKind) -> tuple[AudioDevice, ...]:
            return tuple(
                AudioDevice(d.id, d.name, kind, d.id == self.defaults[kind], d.rate, d.channels)
                for d in self.devices.values()
                if d.kind is kind and d.present
            )

        return DeviceList(outputs=make(StreamKind.SYSTEM), inputs=make(StreamKind.MIC))

    def default_id(self, kind: StreamKind) -> str:
        return self.defaults[kind]

    def call_default(self, kind: StreamKind) -> tuple[str, str]:
        dev = self.devices.get(self.call_defaults.get(kind, self.defaults[kind]))
        return (dev.id, dev.name) if dev is not None else ("", "")

    def is_present(self, kind: StreamKind, device_id: str) -> bool:
        dev = self.devices.get(device_id)
        return dev is not None and dev.present and dev.kind is kind

    def can_open(self, kind: StreamKind, device_id: str) -> bool:
        dev = self.devices.get(device_id)
        return dev is not None and dev.present and dev.known

    def open_source(self, kind: StreamKind, device_id: str = "") -> OpenedSource:
        wanted = device_id or self.defaults[kind]
        dev = self.devices.get(wanted)
        if dev is None or not dev.present or dev.kind is not kind or not dev.known:
            raise LookupError(f"no {kind.value} device")
        hz = None
        if self._realtime:
            hz = 440.0 if kind is StreamKind.SYSTEM else 220.0
        src = FakeSource(self.clock, dev.rate, dev.channels, realtime_hz=hz)
        src.device_id = dev.id  # type: ignore[attr-defined]
        if dev.id in self.fail_open:
            src.fail_open = OSError(f"cannot open {dev.name}")
        self.sources[kind].append(src)
        return OpenedSource(source=src, device_id=dev.id, device_name=dev.name)

    def open_output(self, device_id: str = "") -> FakeOutput:
        wanted = device_id or self.defaults[StreamKind.SYSTEM]
        dev = self.devices.get(wanted)
        if dev is None or not dev.present or dev.kind is not StreamKind.SYSTEM:
            raise LookupError("no output device")
        out = FakeOutput(dev.id, dev.rate, min(2, dev.channels))
        self.outputs.append(out)
        return out

    def rescan(self) -> None:
        self.rescans += 1
        for dev in self.devices.values():
            dev.known = True

    def close(self) -> None:
        self.closed = True


# =========================================================================== recordings on disk


def _speech_sapi(text: str, voice_index: int) -> np.ndarray | None:
    """Real speech from the Windows text-to-speech voices (16 kHz mono int16), or None if unavailable."""
    path = None
    try:
        import comtypes
        import comtypes.client
        import soundfile as sf

        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        voice = comtypes.client.CreateObject("SAPI.SpVoice", dynamic=True)
        stream = comtypes.client.CreateObject("SAPI.SpFileStream", dynamic=True)
        stream.Format.Type = 18  # SAFT16kHz16BitMono
        fd, path = tempfile.mkstemp(suffix=".wav", prefix="mr-speech-")
        os.close(fd)
        stream.Open(path, 3, False)  # SSFMCreateForWrite
        voices = voice.GetVoices()
        count = int(voices.Count)
        if count:
            voice.Voice = voices.Item(voice_index % count)
        voice.AudioOutputStream = stream
        voice.Speak(text, 0)
        stream.Close()
        data, rate = sf.read(path, dtype="int16")
        if data.ndim > 1:
            data = data[:, 0]
        if rate != 16000 or len(data) < 1600:
            return None
        return np.ascontiguousarray(data)
    except Exception:  # noqa: BLE001 - no SAPI, no voices: the caller falls back to a synthetic signal
        log.info("Windows text-to-speech is not available for the test recording", exc_info=True)
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


def _speech_like(seconds: float, rate: int, pitch: float, seed: int) -> np.ndarray:
    """Not speech, but shaped like it: voiced bursts with a pitch and formants, separated by pauses."""
    rng = np.random.default_rng(seed)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    f0 = pitch * (1 + 0.05 * np.sin(2 * np.pi * 0.7 * t))
    phase = 2 * np.pi * np.cumsum(f0) / rate
    voiced = sum(np.sin(k * phase) / k for k in range(1, 12))
    syllables = np.clip(np.sin(2 * np.pi * 3.1 * t + rng.uniform(0, 6)), 0, None) ** 0.5
    words = (np.sin(2 * np.pi * 0.45 * t + rng.uniform(0, 6)) > -0.3).astype(float)
    x = voiced * syllables * words
    x = x / (np.abs(x).max() or 1.0) * 0.3
    return np.rint(x * 32767).astype(np.int16)


_SYSTEM_LINES = (
    "Good morning everyone. Let us start with the delivery plan for the new release.",
    "The client asked for the report by Friday, and the budget is fifteen thousand dollars.",
)
_MIC_LINES = (
    "Thank you. I have two questions about the schedule.",
    "Can we move the review meeting to next Tuesday?",
)


def _resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    if src == dst:
        return x
    import soxr

    y = soxr.resample(x.astype(np.float32) / 32768.0, src, dst)
    return np.clip(np.rint(y * 32768.0), -32768, 32767).astype(np.int16)


def _speech_tracks(frames: int, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """System and microphone tracks that take turns: a system line, then a mic line, repeated."""
    system = np.zeros(frames, dtype=np.int16)
    mic = np.zeros(frames, dtype=np.int16)
    clips: list[tuple[int, np.ndarray]] = []  # (0 = system, 1 = mic, samples)
    for i in range(2):
        for who, lines in ((0, _SYSTEM_LINES), (1, _MIC_LINES)):
            clip = _speech_sapi(lines[i], voice_index=who)
            if clip is None:
                clip = _speech_like(3.0, 16000, 120.0 if who == 0 else 200.0, seed=10 * i + who)
            clips.append((who, _resample(clip, 16000, rate)))
    pos = int(0.3 * rate)
    k = 0
    while pos < frames:
        who, clip = clips[k % len(clips)]
        target = system if who == 0 else mic
        n = min(len(clip), frames - pos)
        target[pos : pos + n] = clip[:n]
        pos += len(clip) + int(0.5 * rate)
        k += 1
    return system, mic


def make_test_recording(
    folder: Path,
    seconds: float = 3.0,
    *,
    final: bool = True,
    speech: bool = False,
    sample_rate: int = 16000,
    meeting_uid: str | None = None,
    started_at: str | None = None,
    events: tuple[MeetingEvent, ...] = (),
    silent_mic: bool = False,
    stop_reason: str = "user",
) -> RecordingResult:
    """Write a complete meeting folder: two equally long streams, manifest.json and events.jsonl.

    final=True  -> system.flac / mic.flac, manifest state 'final' (as after `finalize_recording`)
    final=False -> system.wav / mic.wav, manifest state 'stopped' (as right after `stop()`)
    speech=False: a 440 Hz tone in the first half of the system stream and a 220 Hz tone in the second
                  half of the microphone stream. speech=True: spoken English sentences that take turns
                  (Windows text-to-speech; a speech-shaped synthetic signal if that is not available).
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rate = int(sample_rate)
    frames = max(1, int(round(seconds * rate)))
    if speech:
        system, mic = _speech_tracks(frames, rate)
    else:
        system = np.zeros(frames, dtype=np.int16)
        mic = np.zeros(frames, dtype=np.int16)
        a, b = int(frames * 0.10), int(frames * 0.45)
        system[a:b] = tone((b - a) / rate, rate, 440.0, 0.25)[: b - a]
        c, d = int(frames * 0.55), int(frames * 0.90)
        mic[c:d] = tone((d - c) / rate, rate, 220.0, 0.25)[: d - c]
    if silent_mic:
        mic[:] = 0
    peaks = {}
    for kind, data in ((StreamKind.SYSTEM, system), (StreamKind.MIC, mic)):
        w = JournalWriter(journal_path(folder, kind), rate)
        w.write(data)
        w.close()
        peaks[kind] = int(np.abs(data.astype(np.int32)).max()) if len(data) else 0
    with open(folder / journal.EVENTS_NAME, "w", encoding="utf-8", newline="\n") as f:
        for e in events:
            f.write(journal.event_to_json(e) + "\n")
    manifest = Manifest(
        meeting_uid=meeting_uid or folder.name,
        state="stopped",
        started_at=started_at or utc_now_iso(),
        sample_rate=rate,
        duration_ms=journal.frames_to_ms(frames, rate),
        frames=frames,
        stop_reason=stop_reason,
        pid=0,
        system={"file": "system.wav", "peak_db": journal.peak_to_db(peaks[StreamKind.SYSTEM]), "had_device": True, "device_name": "Fake Speakers"},
        mic={"file": "mic.wav", "peak_db": journal.peak_to_db(peaks[StreamKind.MIC]), "had_device": True, "device_name": "Fake Microphone"},
    )
    journal.write_manifest(folder, manifest)
    if final:
        return finalize_recording(folder)
    return journal.result_from_manifest(folder, manifest)


# =========================================================================== FakeRecorder


class FakeRecorder:
    """A RecorderControl for the tests of other packages. No devices, no threads.

    * Events are delivered synchronously, on the calling thread, in the same order the real recorder
      uses: StateChanged(STARTING), StateChanged(RECORDING), ... StateChanged(STOPPING),
      RecordingStopped(result), StateChanged(IDLE).
    * `stop()` writes a small real recording (WAV journal, manifest 'stopped') into the request's folder
      and returns its RecordingResult, so `finalize_recording`, `MeetingAudio` and the engines work on it.
    * Script it:  `fail_next_start = RecorderError(...)`, `emit(event)` for any event,
      `auto_stop("disk_full")` for a stop the user did not ask for, `seconds` / `speech` for the content.
    * `calls` lists the method names called, `events` everything that was emitted.
    """

    def __init__(self, *, seconds: float = 1.0, speech: bool = False, devices: DeviceList | None = None) -> None:
        self.seconds = seconds
        self.speech = speech
        self.devices = devices or DeviceList(
            outputs=(AudioDevice(FAKE_OUTPUT_ID, "Fake Speakers", StreamKind.SYSTEM, True, 48000, 2),),
            inputs=(AudioDevice(FAKE_MIC_ID, "Fake Microphone", StreamKind.MIC, True, 48000, 2),),
        )
        self.fail_next_start: RecorderError | None = None
        self.calls: list[str] = []
        self.events: list[RecorderEvent] = []
        self.requests: list[StartRequest] = []
        self.results: list[RecordingResult] = []
        self.previewing = False
        self.closed = False
        self._state = RecorderState.IDLE
        self._request: StartRequest | None = None
        self._listeners: list[RecorderListener] = []
        self._lock = threading.RLock()

    # --- script
    def emit(self, event: RecorderEvent) -> None:
        self.events.append(event)
        for listener in list(self._listeners):
            listener(event)

    def auto_stop(self, reason: str = "disk_full") -> RecordingResult:
        """The recorder stops by itself (disk full, max hours, process death): events only, as in real life."""
        return self._stop(reason)

    @property
    def request(self) -> StartRequest | None:
        """The StartRequest of the recording in progress."""
        return self._request

    # --- RecorderControl
    def state(self) -> RecorderState:
        return self._state

    def subscribe(self, listener: RecorderListener) -> Unsubscribe:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def list_devices(self) -> DeviceList:
        self.calls.append("list_devices")
        return self.devices

    def _set(self, state: RecorderState, elapsed_ms: int = 0) -> None:
        self._state = state
        uid = self._request.meeting_uid if self._request is not None and state is not RecorderState.IDLE else None
        self.emit(StateChanged(state, uid, elapsed_ms))

    def start(self, request: StartRequest) -> None:
        with self._lock:
            self.calls.append("start")
            if self._state is not RecorderState.IDLE:
                raise RecorderError(RecorderErrorCode.ALREADY_RECORDING, f"recorder is {self._state.value}")
            self.previewing = False
            self._request = request
            self._set(RecorderState.STARTING)
            if self.fail_next_start is not None:
                error, self.fail_next_start = self.fail_next_start, None
                self._request = None
                from ..contracts.recorder import RecorderProblem

                self.emit(RecorderProblem(error.code, error.message, fatal=True))
                self._set(RecorderState.IDLE)
                raise error
            Path(request.folder).mkdir(parents=True, exist_ok=True)
            self.requests.append(request)
            self._set(RecorderState.RECORDING)

    def pause(self) -> None:
        with self._lock:
            self.calls.append("pause")
            if self._state is not RecorderState.RECORDING:
                raise RecorderError(RecorderErrorCode.NOT_RECORDING, f"recorder is {self._state.value}")
            self._set(RecorderState.PAUSED)

    def resume(self) -> None:
        with self._lock:
            self.calls.append("resume")
            if self._state is not RecorderState.PAUSED:
                raise RecorderError(RecorderErrorCode.NOT_RECORDING, f"recorder is {self._state.value}")
            self._set(RecorderState.RECORDING)

    def stop(self) -> RecordingResult:
        self.calls.append("stop")
        return self._stop("user")

    def _stop(self, reason: str) -> RecordingResult:
        with self._lock:
            if self._state not in (RecorderState.RECORDING, RecorderState.PAUSED) or self._request is None:
                raise RecorderError(RecorderErrorCode.NOT_RECORDING, f"recorder is {self._state.value}")
            request = self._request
            self._set(RecorderState.STOPPING)
            events = (MeetingEvent(0, "disk_stop"),) if reason == "disk_full" else ()
            result = make_test_recording(
                request.folder,
                self.seconds,
                final=False,
                speech=self.speech,
                sample_rate=request.sample_rate,
                meeting_uid=request.meeting_uid,
                events=events,
                stop_reason=reason,
            )
            if reason == "process_died":
                result = replace(result, was_recovered=True)
            self.results.append(result)
            self.emit(RecordingStopped(result))
            self._request = None
            self._set(RecorderState.IDLE)
            return result

    def start_preview(self, system_device_id: str = "", mic_device_id: str = "") -> None:
        self.calls.append("start_preview")
        if self._state is RecorderState.IDLE:
            self.previewing = True

    def stop_preview(self) -> None:
        self.calls.append("stop_preview")
        self.previewing = False

    def play_test_tone(self, device_id: str = "", seconds: float = 2.0) -> None:
        self.calls.append("play_test_tone")

    def close(self) -> None:
        self.calls.append("close")
        if self._state in (RecorderState.RECORDING, RecorderState.PAUSED):
            self._stop("app_closed")
        self.previewing = False
        self.closed = True
