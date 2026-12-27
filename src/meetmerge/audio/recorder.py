"""Recorder: the in-process implementation of contracts.recorder.RecorderControl (ARCHITECTURE section 5).

Threads while recording:
  PortAudio callbacks -> one queue per stream (nothing else happens there)
  writer thread       -> every 100 ms: mono mix, resample, alignment rule, journal write, levels, flush,
                         silence warnings, disk guard, max-hours guard, keep-awake
  device thread       -> every second: default device changed? stream dead? reopen (REC-6), keep-alive
  event thread        -> delivers RecorderEvents to the subscribers

The device work has its own thread on purpose: closing or opening a device that was just unplugged can
block inside the driver, and that must never stop the writer from putting audio on disk.

At stop the files are completed and the manifest written BEFORE any device is touched, for the same reason.

Tests build `Recorder(backend=FakeBackend(...), clock=ManualClock(), threaded=False)` and drive it with
`tick()` and `watch()`; then nothing runs in the background and events are delivered at once.
"""
from __future__ import annotations

import logging
import os
import queue
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import soxr

from ..contracts.paths import EVENTS_NAME, MANIFEST_NAME
from ..contracts.recorder import (
    MANIFEST_VERSION,
    CallDevice,
    DeviceChanged,
    DeviceList,
    DiskLow,
    Levels,
    Manifest,
    PcSlept,
    RecorderError,
    RecorderErrorCode,
    RecorderEvent,
    RecorderListener,
    RecorderProblem,
    RecorderState,
    RecordingResult,
    RecordingStopped,
    SilenceWarning,
    SourceFormat,
    StartRequest,
    StateChanged,
    StreamFile,
    Unsubscribe,
)
from ..contracts.types import MeetingEvent, StreamKind, utc_now_iso
from . import journal
from .devices import AudioBackend, resolve_wanted
from .journal import STREAMS, EventLog, JournalWriter, journal_path
from .keepalive import KeepAlive, play_tone
from .power import KeepAwake
from .timeline import StreamAligner, TimelineClock

log = logging.getLogger(__name__)

TICK_SECONDS = 0.1
WATCH_SECONDS = 1.0
DISK_CHECK_SECONDS = 10.0
STALL_SECONDS = 2.0  # a stream that should deliver but did not for this long is reopened
RETRY_SECONDS = 2.0  # a stream without a device tries again this often
RESCAN_MIN_SECONDS = 30.0  # a full PortAudio restart (interrupts both streams briefly) at most this often
MAX_WRITE_FAILURES = 5  # consecutive failed writer ticks before the recording is stopped
MAX_TICK_FAILURES = 50  # the same for a bug (5 s): nothing is being written then, so stop, save and tell the user
CHOSEN_RETRY_SECONDS = 10.0  # a chosen device that does not open is tried again after this, then after twice as long ...
CHOSEN_RETRY_MAX_SECONDS = 300.0
RESCAN_AGAIN_SECONDS = 120.0  # the same for looking again for a device PortAudio does not know
SLEEP_SECONDS = 10.0  # nothing ran and nothing arrived for this long: the PC was asleep
SILENT_DB = journal.SILENT_DB
_EMPTY = np.zeros(0, dtype=np.int16)
_DISK_FULL_ERRNOS = {28}  # ENOSPC
_DISK_FULL_WINERRORS = {39, 112}  # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL


def _default_disk_free(path: Path) -> int:
    return shutil.disk_usage(path).free


def _db(x: float) -> float:
    """Linear amplitude (1.0 = full scale) to dBFS, floor -120."""
    if x <= 1e-6:
        return SILENT_DB
    return max(SILENT_DB, min(0.0, float(20.0 * np.log10(x))))


class _Slot:
    """One opened capture source of a stream."""

    __slots__ = ("source", "fmt", "device_id", "device_name", "resampler", "opened_s", "last_data_s", "ready")

    def __init__(self, source, device_id: str, device_name: str) -> None:
        self.source = source
        self.fmt: SourceFormat | None = None
        self.device_id = device_id
        self.device_name = device_name
        self.resampler = None
        self.opened_s = 0.0
        self.last_data_s: float | None = None
        self.ready = False


class _Stream:
    def __init__(self, kind: StreamKind, fixed_id: str, warn_silence: bool) -> None:
        self.kind = kind
        self.fixed_id = fixed_id
        self.queue: queue.SimpleQueue = queue.SimpleQueue()
        self.pending: list = []
        self.journal: JournalWriter | None = None
        self.aligner: StreamAligner | None = None
        self.slot: _Slot | None = None
        self.written_slot: _Slot | None = None
        self.had_device = False
        self.device_name = ""  # of the first device (for the manifest)
        self.peak = 0  # largest absolute sample written
        self.warn_silence = warn_silence
        self.silent_since_ms: int | None = None
        self.silence_active = False
        self.next_retry_s = 0.0
        self.backoff_s = RETRY_SECONDS
        self.last_tried = ""
        self.chosen_retry_s = 0.0
        self.chosen_backoff_s = CHOSEN_RETRY_SECONDS
        self.call_device = ""  # name last sent as CallDevice


@dataclass
class _Session:
    request: StartRequest
    folder: Path
    rate: int
    clock: TimelineClock
    streams: dict[StreamKind, _Stream]
    started_at: str
    events: EventLog | None = None
    keepalive: KeepAlive | None = None
    keepalive_retry_s: float = 0.0
    finished: bool = False
    done: threading.Event = field(default_factory=threading.Event)
    first_flush: threading.Event = field(default_factory=threading.Event)
    last_flush_s: float = 0.0
    last_process_s: float = 0.0
    last_disk_s: float = 0.0
    disk_warned: bool = False
    write_failures: int = 0
    tick_failures: int = 0
    problem_reported: bool = False
    event_problem_reported: bool = False
    max_frames: int = journal.WAV_MAX_FRAMES
    next_rescan_s: float = 0.0
    rescans: dict[str, tuple[float, float]] = field(default_factory=dict)  # device id -> (not before, next wait)
    writer: threading.Thread | None = None
    watcher: threading.Thread | None = None
    result: RecordingResult | None = None


class _Preview:
    def __init__(self) -> None:
        self.slots: dict[StreamKind, _Slot] = {}
        self.queues: dict[StreamKind, queue.SimpleQueue] = {k: queue.SimpleQueue() for k in STREAMS}
        self.done = threading.Event()
        self.thread: threading.Thread | None = None


class Recorder:
    """Records two aligned streams into a folder. See contracts.recorder.RecorderControl."""

    def __init__(
        self,
        backend: AudioBackend | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        threaded: bool = True,
        disk_free: Callable[[Path], int] = _default_disk_free,
    ) -> None:
        self._backend_obj = backend
        self._clock = clock
        self._threaded = threaded
        self._disk_free = disk_free
        self._lock = threading.RLock()
        self._state = RecorderState.IDLE
        self._session: _Session | None = None
        self._preview: _Preview | None = None
        self._last_result: RecordingResult | None = None
        self._starting: _Session | None = None
        self._idle = threading.Event()
        self._idle.set()
        self._listeners: list[RecorderListener] = []
        self._listeners_lock = threading.Lock()
        self._event_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._event_thread: threading.Thread | None = None
        self._closed = False

    # ================================================================== small things

    def _backend(self) -> AudioBackend:
        if self._backend_obj is None:
            from .wasapi import WasapiBackend  # imported late: tests never need PyAudio

            self._backend_obj = WasapiBackend()
        return self._backend_obj

    def state(self) -> RecorderState:
        return self._state

    def subscribe(self, listener: RecorderListener) -> Unsubscribe:
        with self._listeners_lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._listeners_lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    def _emit(self, event: RecorderEvent) -> None:
        if not self._threaded:
            self._deliver(event)
            return
        with self._listeners_lock:
            if self._event_thread is None and not self._closed:
                self._event_thread = threading.Thread(target=self._event_main, name="mr-events", daemon=True)
                self._event_thread.start()
        self._event_queue.put(event)

    def _event_main(self) -> None:
        while True:
            event = self._event_queue.get()
            if event is None:
                return
            if isinstance(event, threading.Event):  # marker of flush_events()
                event.set()
                continue
            self._deliver(event)

    def flush_events(self, timeout: float = 2.0) -> bool:
        """Wait until every event emitted so far has reached the subscribers. The recorder process
        calls this before it answers a command, so the app sees a command's events before its reply."""
        thread = self._event_thread
        if not self._threaded or thread is None or thread is threading.current_thread() or not thread.is_alive():
            return True
        marker = threading.Event()
        self._event_queue.put(marker)
        return marker.wait(timeout)

    def _deliver(self, event: RecorderEvent) -> None:
        with self._listeners_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:  # noqa: BLE001 - a broken listener must not disturb the recorder
                log.exception("recorder listener failed on %s", type(event).__name__)

    def _set_state(self, state: RecorderState, uid: str | None, elapsed_ms: int = 0) -> None:
        self._state = state
        if state is RecorderState.IDLE:
            self._idle.set()
        else:
            self._idle.clear()
        self._emit(StateChanged(state, uid, elapsed_ms))

    def list_devices(self) -> DeviceList:
        return self._backend().list_devices()

    def play_test_tone(self, device_id: str = "", seconds: float = 2.0) -> None:
        play_tone(self._backend().open_output, device_id, seconds)

    # ================================================================== start

    def start(self, request: StartRequest) -> None:
        with self._lock:
            if self._closed:
                raise RecorderError(RecorderErrorCode.INTERNAL, "the recorder is closed")
            if self._state is not RecorderState.IDLE:
                raise RecorderError(RecorderErrorCode.ALREADY_RECORDING, f"recorder is {self._state.value}")
            self._stop_preview_locked()
            self._set_state(RecorderState.STARTING, request.meeting_uid)
        self._starting = None
        try:
            session = self._begin(request)
        except RecorderError as e:
            log.error("start failed: %s", e)
            self._abort_start(self._starting)
            self._emit(RecorderProblem(e.code, e.message, fatal=True))
            self._set_state(RecorderState.IDLE, None)
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("start failed")
            self._abort_start(self._starting)
            self._emit(RecorderProblem(RecorderErrorCode.INTERNAL, f"{type(e).__name__}: {e}", fatal=True))
            self._set_state(RecorderState.IDLE, None)
            raise RecorderError(RecorderErrorCode.INTERNAL, f"{type(e).__name__}: {e}") from e
        with self._lock:
            self._starting = None
            self._session = session
            self._set_state(RecorderState.RECORDING, request.meeting_uid)
        if self._threaded:
            session.writer = threading.Thread(target=self._writer_main, args=(session,), name="mr-writer", daemon=True)
            session.watcher = threading.Thread(target=self._watcher_main, args=(session,), name="mr-devices", daemon=True)
            session.writer.start()
            session.watcher.start()
            if not session.first_flush.wait(3.0):
                log.warning("the first journal flush took longer than 3 s")

    def _begin(self, request: StartRequest) -> _Session:
        backend = self._backend()
        folder = Path(request.folder)
        rate = int(request.sample_rate)
        if rate <= 0:
            raise RecorderError(RecorderErrorCode.INTERNAL, f"bad sample rate {request.sample_rate}")

        # 1. folder: never write into a folder that already holds a recording
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise RecorderError(RecorderErrorCode.FOLDER_NOT_WRITABLE, f"{folder}: {e}") from e
        taken = [n for n in (MANIFEST_NAME, EVENTS_NAME) if (folder / n).exists()]
        taken += [p.name for k in STREAMS for p in (journal_path(folder, k), journal.final_path(folder, k)) if p.exists()]
        if taken:
            raise RecorderError(RecorderErrorCode.FOLDER_NOT_WRITABLE, f"{folder} already holds a recording ({', '.join(taken)})")

        # 2. disk
        try:
            free = int(self._disk_free(folder))
        except OSError as e:
            raise RecorderError(RecorderErrorCode.FOLDER_NOT_WRITABLE, f"{folder}: {e}") from e
        if free < request.disk_stop_bytes:
            self._emit(DiskLow(free, will_stop=True))
            raise RecorderError(RecorderErrorCode.DISK_FULL, f"only {free // (1024 * 1024)} MB free")

        # 3. the output device must exist before anything is created
        try:
            backend.rescan()  # nothing is open now: see devices plugged in since the last recording
        except Exception:  # noqa: BLE001
            log.exception("device rescan before start failed (continuing with the known devices)")
        system_id = resolve_wanted(backend, StreamKind.SYSTEM, request.system_device_id)
        try:
            system_opened = backend.open_source(StreamKind.SYSTEM, system_id)
        except LookupError as e:
            raise RecorderError(RecorderErrorCode.NO_OUTPUT_DEVICE, str(e)) from e
        except Exception as e:  # noqa: BLE001
            raise RecorderError(RecorderErrorCode.DEVICE_OPEN_FAILED, f"system audio: {e}") from e

        clock = TimelineClock(self._clock)
        streams = {
            StreamKind.SYSTEM: _Stream(StreamKind.SYSTEM, request.system_device_id, request.warn_system_silence),
            StreamKind.MIC: _Stream(StreamKind.MIC, request.mic_device_id, request.warn_mic_silence),
        }
        session = _Session(request=request, folder=folder, rate=rate, clock=clock, streams=streams, started_at=utc_now_iso())
        session.max_frames = min(journal.WAV_MAX_FRAMES, int(max(0.0, request.max_hours) * 3600 * rate) or journal.WAV_MAX_FRAMES)

        # 4. files. From here on a failed start must remove what it created (start() calls _abort_start).
        self._starting = session
        try:
            journal.write_manifest(folder, self._manifest(session, "recording"))
            session.events = EventLog(folder)
            for st in streams.values():
                st.journal = JournalWriter(journal_path(folder, st.kind), rate)
                st.aligner = StreamAligner(rate, request.align_tolerance_ms)
        except OSError as e:
            raise RecorderError(RecorderErrorCode.FOLDER_NOT_WRITABLE, f"{folder}: {e}") from e

        # 5. devices. The clock starts first: every stream is placed on it by arrival time.
        if request.keepalive_silence:
            self._start_keepalive(session, system_opened.device_id)
        clock.start()
        now = clock.raw()
        session.last_flush_s = now
        session.last_process_s = now
        session.last_disk_s = now
        for st in streams.values():
            st.aligner.reset(now)
            st.next_retry_s = now + RETRY_SECONDS
        system_slot = self._open_slot(session, streams[StreamKind.SYSTEM], opened=system_opened)
        if system_slot is None:
            raise RecorderError(RecorderErrorCode.DEVICE_OPEN_FAILED, f"cannot open the system audio of {system_opened.device_name!r}")
        self._attach(streams[StreamKind.SYSTEM], system_slot)
        mic_id = resolve_wanted(backend, StreamKind.MIC, request.mic_device_id)
        mic_slot = self._open_slot(session, streams[StreamKind.MIC], device_id=mic_id) if mic_id else None
        if mic_slot is None:
            # no microphone is not an error: the stream is written as zeros until one appears (5.4)
            log.warning("recording without a microphone (%s)", "none found" if not mic_id else "could not be opened")
            if mic_id:
                self._emit(RecorderProblem(RecorderErrorCode.DEVICE_OPEN_FAILED, "The microphone could not be opened; recording continues without it.", fatal=False))
            # told like a microphone lost later: a user who speaks must not learn it after the meeting
            self._emit(DeviceChanged(StreamKind.MIC, "", "", 0))
        else:
            self._attach(streams[StreamKind.MIC], mic_slot)
        try:
            journal.write_manifest(folder, self._manifest(session, "recording"))
        except OSError as e:
            raise RecorderError(RecorderErrorCode.FOLDER_NOT_WRITABLE, f"{folder}: {e}") from e
        log.info(
            "recording %s started: rate %d, system %r, mic %r, keep-alive %s",
            request.meeting_uid, rate, streams[StreamKind.SYSTEM].device_name, streams[StreamKind.MIC].device_name,
            "on" if session.keepalive else "off",
        )
        return session

    def _abort_start(self, session: _Session | None) -> None:
        """A start failed after files were created: release everything and leave no ghost recording behind."""
        self._starting = None
        if session is None:
            return
        session.finished = True
        self._close_devices(session)
        for st in session.streams.values():
            if st.journal is not None:
                try:
                    st.journal.close()
                except OSError:
                    log.exception("closing a journal after a failed start")
        if session.events is not None:
            session.events.close()
        for path in [session.folder / MANIFEST_NAME, session.folder / EVENTS_NAME] + [journal_path(session.folder, k) for k in STREAMS]:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                log.exception("removing %s after a failed start", path.name)
        try:
            session.folder.rmdir()
        except OSError:
            pass

    def _manifest(self, s: _Session, state: str, *, frames: int = 0, stop_reason: str = "") -> Manifest:
        m = Manifest(
            version=MANIFEST_VERSION,
            meeting_uid=s.request.meeting_uid,
            state=state,
            started_at=s.started_at,
            sample_rate=s.rate,
            duration_ms=journal.frames_to_ms(frames, s.rate),
            frames=frames,
            stop_reason=stop_reason,
            was_recovered=False,
            pid=os.getpid() if state == "recording" else 0,
        )
        for st in s.streams.values():
            info = {
                "file": journal_path(s.folder, st.kind).name,
                "peak_db": journal.peak_to_db(st.peak),
                "had_device": st.had_device,
                "device_name": st.device_name,
            }
            if st.kind is StreamKind.SYSTEM:
                m.system = info
            else:
                m.mic = info
        return m

    # ================================================================== devices

    def _open_slot(self, s: _Session | None, st_or_queue, *, device_id: str = "", opened=None) -> _Slot | None:
        """Open a capture source and connect it to a queue. Returns None (and logs) on any failure."""
        if isinstance(st_or_queue, _Stream):
            kind, q = st_or_queue.kind, st_or_queue.queue
        else:
            kind, q = st_or_queue
        slot = None
        try:
            if opened is None:
                opened = self._backend().open_source(kind, device_id)
            slot = _Slot(opened.source, opened.device_id, opened.device_name)
            put = q.put

            def on_chunk(data: bytes, frames: int, arrival: float, _slot=slot) -> None:
                put((_slot, data, frames, arrival))

            fmt = opened.source.open(on_chunk)
            if s is not None and fmt.sample_rate != s.rate:
                slot.resampler = soxr.ResampleStream(fmt.sample_rate, s.rate, 1, dtype="float32", quality="HQ")
            slot.fmt = fmt
            slot.opened_s = self._clock()
            slot.ready = True
            return slot
        except Exception as e:  # noqa: BLE001 - LookupError (no device), OSError (PortAudio), anything from a driver
            log.warning("cannot open %s device %r: %s: %s", kind.value, device_id or "default", type(e).__name__, e)
            if slot is not None:
                self._close_source(slot)
            return None

    @staticmethod
    def _close_source(slot: _Slot | None) -> None:
        if slot is None:
            return
        try:
            slot.source.close()
        except Exception:  # noqa: BLE001
            log.exception("closing %r", slot.device_name)

    @staticmethod
    def _attach(st: _Stream, slot: _Slot) -> None:
        st.slot = slot
        if not st.had_device:
            st.had_device = True
            st.device_name = slot.device_name

    def _start_keepalive(self, s: _Session, device_id: str) -> None:
        ka = KeepAlive(self._backend().open_output, device_id)
        try:
            ka.start()
            s.keepalive = ka
        except Exception as e:  # noqa: BLE001 - gap filling still keeps the timeline right
            log.warning("keep-alive could not start on %r: %s: %s", device_id, type(e).__name__, e)
            s.keepalive = None

    def _close_devices(self, s: _Session) -> None:
        if s.keepalive is not None:
            s.keepalive.stop()
            s.keepalive = None
        for st in s.streams.values():
            slot, st.slot = st.slot, None
            self._close_source(slot)

    def _event(self, s: _Session, kind: str, stream: StreamKind | None = None, detail: dict | None = None, t_ms: int | None = None) -> None:
        if s.events is None:
            return
        try:
            s.events.add(MeetingEvent(t_ms=s.clock.now_ms() if t_ms is None else int(t_ms), kind=kind, stream=stream, detail=detail or {}))
        except OSError as e:
            log.exception("could not write event %s", kind)
            if not s.event_problem_reported:
                s.event_problem_reported = True
                self._emit(RecorderProblem(RecorderErrorCode.INTERNAL, f"The meeting's event list could not be written: {e}", fatal=False))

    def watch(self) -> None:
        """One pass of the device watcher (tests call this; the device thread calls it every second)."""
        s = self._session
        if s is None or s.finished:
            return
        now = s.clock.raw()
        for st in s.streams.values():
            if s.finished:
                return
            try:
                self._check_stream(s, st, now)
            except Exception:  # noqa: BLE001
                log.exception("device check failed for %s", st.kind.value)
            try:
                self._check_call_device(st)
            except Exception:  # noqa: BLE001
                log.exception("call device check failed for %s", st.kind.value)
        try:
            self._check_keepalive(s, now)
        except Exception:  # noqa: BLE001
            log.exception("keep-alive check failed")

    def _check_stream(self, s: _Session, st: _Stream, now: float) -> None:
        wanted = resolve_wanted(self._backend(), st.kind, st.fixed_id)
        slot = st.slot
        reason = None
        if slot is None:
            # every 2 s, and at once when Windows names another device than the one that failed
            if now >= st.next_retry_s or wanted != st.last_tried:
                reason = "retry"
        elif not wanted:
            reason = "device_removed"
        elif wanted != slot.device_id and not (wanted == st.fixed_id and self._stay_on_fallback(s, st, now)):
            reason = "device_changed"
        elif not slot.source.is_alive():
            reason = "stream_died"
        else:
            last = slot.last_data_s if slot.last_data_s is not None else slot.opened_s
            must_deliver = st.kind is StreamKind.MIC or (s.keepalive is not None and s.keepalive.is_alive())
            if must_deliver and now - last > STALL_SECONDS and now >= st.next_retry_s:
                reason = "no_data"
        if reason is not None:
            self._reopen(s, st, wanted, reason, now)

    def _stay_on_fallback(self, s: _Session, st: _Stream, now: float) -> bool:
        """The chosen device is connected but this stream runs on another one. Try the chosen one from time to time
        without closing the one that works: a device another program holds must not cut the recording every second."""
        if now < st.chosen_retry_s:
            return True
        if not self._backend().can_open(st.kind, st.fixed_id) and now >= s.next_rescan_s and now >= s.rescans.get(st.fixed_id, (0.0, 0.0))[0]:
            return False  # just connected: the normal way, with a rescan
        new = self._open_slot(s, st, device_id=st.fixed_id)
        if new is None:
            self._chosen_failed(st, now)
            return True
        self._close_source(new)  # it works now: change over the normal way
        return False

    @staticmethod
    def _chosen_failed(st: _Stream, now: float) -> None:
        st.chosen_retry_s = now + st.chosen_backoff_s
        st.chosen_backoff_s = min(st.chosen_backoff_s * 2, CHOSEN_RETRY_MAX_SECONDS)

    def _check_call_device(self, st: _Stream) -> None:
        """Teams, Zoom and others often play on the Windows device for calls, which can be another one than the default
        this recording follows. The user is told; a device chosen in the settings is never questioned."""
        slot = st.slot
        name = ""
        if slot is not None and not st.fixed_id:
            call_id, call_name = self._backend().call_default(st.kind)
            if call_id and call_id != slot.device_id:
                name = call_name
        if name != st.call_device:
            st.call_device = name
            if name:
                log.warning("%s: Windows uses %r for calls, this recording uses %r", st.kind.value, name, slot.device_name)
            self._emit(CallDevice(st.kind, slot.device_name if slot is not None else "", name))

    def _reopen(self, s: _Session, st: _Stream, wanted: str, reason: str, now: float) -> None:
        backend = self._backend()
        st.last_tried = wanted
        old = st.slot
        old_name = old.device_name if old is not None else ""
        if old is not None:
            st.slot = None
            self._close_source(old)
        new: _Slot | None = None
        if wanted:
            not_before, wait = s.rescans.get(wanted, (0.0, RESCAN_AGAIN_SECONDS))
            if not backend.can_open(st.kind, wanted) and now >= s.next_rescan_s and now >= not_before:
                # rarely for the same device: each time the other stream loses a moment
                s.next_rescan_s = now + RESCAN_MIN_SECONDS
                s.rescans[wanted] = (now + wait, wait * 2)
                self._full_rescan(s, st)
            new = self._open_slot(s, st, device_id=wanted)
            if new is None and st.fixed_id and wanted == st.fixed_id:
                fallback = backend.default_id(st.kind)
                if fallback and fallback != wanted:
                    new = self._open_slot(s, st, device_id=fallback)
                self._chosen_failed(st, now)
            elif new is not None:
                s.rescans.pop(wanted, None)
                if wanted == st.fixed_id:
                    st.chosen_retry_s, st.chosen_backoff_s = 0.0, CHOSEN_RETRY_SECONDS
        with self._lock:
            if s.finished:
                self._close_source(new)
                return
            if new is not None:
                self._attach(st, new)
        if new is not None and reason == "no_data":
            st.next_retry_s = now + st.backoff_s
            st.backoff_s = min(st.backoff_s * 2, 30.0)
        else:
            st.next_retry_s = now + RETRY_SECONDS
            if reason != "retry" or new is not None:
                st.backoff_s = RETRY_SECONDS
        new_name = new.device_name if new is not None else ""
        t_ms = s.clock.now_ms()
        if old is None and new is None:
            return  # still nothing: already logged as 'stream_lost'
        if new is None:
            log.warning("%s stream lost (%s), recording zeros until a device appears", st.kind.value, reason)
            self._event(s, "stream_lost", st.kind, {"old": old_name, "reason": reason}, t_ms)
        if new_name != old_name:
            log.info("%s device changed: %r -> %r (%s)", st.kind.value, old_name, new_name, reason)
            self._event(s, "device_changed", st.kind, {"old": old_name, "new": new_name, "reason": reason}, t_ms)
            self._emit(DeviceChanged(st.kind, old_name, new_name, t_ms))
        else:
            log.info("%s stream restarted on %r (%s)", st.kind.value, new_name, reason)
            self._event(s, "stream_restarted", st.kind, {"device": new_name, "reason": reason}, t_ms)

    def _full_rescan(self, s: _Session, st: _Stream) -> None:
        """PortAudio only sees a newly connected device after a restart, and a restart needs every stream
        closed. The other stream loses a fraction of a second; the alignment rule fills it."""
        log.info("rescanning audio devices for the %s stream", st.kind.value)
        if s.keepalive is not None:
            s.keepalive.stop()
            s.keepalive = None
        others = [o for o in s.streams.values() if o is not st and o.slot is not None]
        for other in others:
            slot, other.slot = other.slot, None
            self._close_source(slot)
        try:
            self._backend().rescan()
        except Exception:  # noqa: BLE001
            log.exception("device rescan failed")
        for other in others:
            wanted = resolve_wanted(self._backend(), other.kind, other.fixed_id)
            slot = self._open_slot(s, other, device_id=wanted) if wanted else None
            with self._lock:
                if s.finished:
                    self._close_source(slot)
                    return
                if slot is not None:
                    self._attach(other, slot)
            if slot is None:
                other.next_retry_s = s.clock.raw() + RETRY_SECONDS
                self._event(s, "stream_lost", other.kind, {"reason": "rescan"})
            else:
                self._event(s, "stream_restarted", other.kind, {"device": slot.device_name, "reason": "rescan"})

    def _check_keepalive(self, s: _Session, now: float) -> None:
        if not s.request.keepalive_silence or s.finished:
            return
        slot = s.streams[StreamKind.SYSTEM].slot
        ka = s.keepalive
        if slot is None:
            if ka is not None:
                ka.stop()
                s.keepalive = None
            return
        if ka is not None and ka.is_alive() and ka.device_id == slot.device_id:
            return
        if now < s.keepalive_retry_s:
            return
        s.keepalive_retry_s = now + RETRY_SECONDS
        if ka is not None:
            ka.stop()
            s.keepalive = None
        self._start_keepalive(s, slot.device_id)
        if s.finished and s.keepalive is not None:
            s.keepalive.stop()
            s.keepalive = None

    def _watcher_main(self, s: _Session) -> None:
        while not s.done.wait(WATCH_SECONDS):
            self.watch()

    # ================================================================== writer

    def _writer_main(self, s: _Session) -> None:
        awake = KeepAwake()
        awake.hold()
        try:
            next_tick = time.monotonic()
            while not s.done.is_set():
                self.tick()
                next_tick += TICK_SECONDS
                delay = next_tick - time.monotonic()
                if delay < -1.0:  # the PC was asleep or the disk stalled: do not try to catch up tick by tick
                    next_tick = time.monotonic()
                    delay = 0.0
                if delay > 0 and s.done.wait(delay):
                    break
        finally:
            awake.release()

    def tick(self) -> None:
        """One writer tick (tests call this; the writer thread calls it every 100 ms). Never raises."""
        stop_reason = None
        try:
            with self._lock:
                s = self._session
                if s is not None and not s.finished:
                    stop_reason = self._tick_locked(s)
                    s.tick_failures = 0
                elif self._preview is not None:
                    self._preview_tick(self._preview)
        except Exception as e:  # noqa: BLE001 - a bug here must not end the recording
            log.exception("writer tick failed")
            s = self._session
            if s is not None:
                s.tick_failures += 1
                if s.tick_failures >= MAX_TICK_FAILURES:
                    stop_reason = "error"
            if s is not None and not s.problem_reported:
                s.problem_reported = True
                self._emit(RecorderProblem(RecorderErrorCode.INTERNAL, f"{type(e).__name__}: {e}", fatal=False))
        if stop_reason is not None:
            try:
                self._finish(stop_reason)
            except RecorderError:
                pass  # somebody else stopped it in the same moment
            except Exception:  # noqa: BLE001
                log.exception("automatic stop (%s) failed", stop_reason)

    def _drain(self, st: _Stream) -> list[tuple[_Slot, list[tuple[bytes, int, float]]]]:
        """Everything that arrived, grouped by source, in order. Chunks of a source that is still being
        opened wait for the next tick."""
        items = st.pending
        st.pending = []
        q = st.queue
        while True:
            try:
                items.append(q.get_nowait())
            except queue.Empty:
                break
        batches: list[tuple[_Slot, list]] = []
        for i, item in enumerate(items):
            slot = item[0]
            if not slot.ready:
                st.pending = items[i:]
                break
            if batches and batches[-1][0] is slot:
                batches[-1][1].append(item[1:])
            else:
                batches.append((slot, [item[1:]]))
        return batches

    @staticmethod
    def _to_mono(fmt: SourceFormat, chunks: list[tuple[bytes, int, float]]) -> np.ndarray:
        raw = chunks[0][0] if len(chunks) == 1 else b"".join(c[0] for c in chunks)
        a = np.frombuffer(raw, dtype="<i2")
        ch = fmt.channels
        if ch > 1:
            a = a[: len(a) // ch * ch].reshape(-1, ch)
            # stereo: the mean. More channels: all of them over 2, so stereo content keeps its level.
            return a.sum(axis=1, dtype=np.float32) / np.float32(min(ch, 2) * 32768.0)
        return a.astype(np.float32) / np.float32(32768.0)

    def _samples(self, slot: _Slot, chunks: list) -> np.ndarray:
        x = self._to_mono(slot.fmt, chunks)
        if slot.resampler is not None and len(x):
            x = slot.resampler.resample_chunk(x)
        return np.clip(np.rint(x * 32768.0), -32768, 32767).astype(np.int16)

    @staticmethod
    def _level(samples: np.ndarray) -> tuple[float, float]:
        if len(samples) == 0:
            return SILENT_DB, SILENT_DB
        peak = max(int(samples.max()), -int(samples.min())) / 32768.0
        rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)))) / 32768.0
        return _db(peak), _db(rms)

    def _write(self, s: _Session, st: _Stream, actions: list, events: list) -> None:
        for a in actions:
            if isinstance(a, int):
                st.journal.write_zeros(a)
            else:
                st.journal.write(a)
                st.peak = max(st.peak, int(a.max()), -int(a.min()))
        for e in events:
            self._event(s, e.kind, st.kind, e.detail, e.t_ms)

    def _process(self, s: _Session, now: float) -> dict[StreamKind, tuple[float, float]]:
        """Drain both queues and (unless paused) write through the alignment rule. Returns the levels."""
        paused = s.clock.paused
        if now - s.last_process_s >= SLEEP_SECONDS and not paused:
            self._leave_out_sleep(s, now)
        s.last_process_s = now
        expected = min(int(s.clock.at_s(now) * s.rate), s.max_frames)
        levels: dict[StreamKind, tuple[float, float]] = {}
        for st in s.streams.values():
            peak_db, rms_db = SILENT_DB, SILENT_DB
            batches = self._drain(st)
            for slot, chunks in batches:
                samples = self._samples(slot, chunks)
                arrival = chunks[-1][2]
                slot.last_data_s = arrival
                p, r = self._level(samples)
                peak_db, rms_db = max(peak_db, p), max(rms_db, r)
                if paused:
                    continue
                if st.written_slot is not slot:
                    st.written_slot = slot
                    st.aligner.new_source()
                at_arrival = min(int(s.clock.at_s(arrival) * s.rate), s.max_frames)
                actions, events = st.aligner.step(samples, expected, now, arrival_s=arrival, expected_at_arrival=at_arrival)
                self._write(s, st, actions, events)
            if not batches and not paused:
                actions, events = st.aligner.step(_EMPTY, expected, now)
                self._write(s, st, actions, events)
            levels[st.kind] = (peak_db, rms_db)
        return levels

    def _leave_out_sleep(self, s: _Session, now: float) -> None:
        """Nothing ran since the last pass. If no audio arrived for a long time either, the PC was asleep: that time is
        not part of the meeting, so the clock goes on where it stood. (A slow disk alone also stops this thread, but then
        audio kept arriving and nothing is left out.)"""
        waiting: dict[StreamKind, list] = {}
        moments = {s.last_process_s, now}
        for st in s.streams.values():
            items, st.pending = st.pending, []
            while True:
                try:
                    items.append(st.queue.get_nowait())
                except queue.Empty:
                    break
            waiting[st.kind] = items
            moments.update(item[3] for item in items if s.last_process_s < item[3] < now)
        order = sorted(moments)
        asleep, awake = max(zip(order, order[1:]), key=lambda p: p[1] - p[0])
        if awake - asleep < SLEEP_SECONDS:
            for st in s.streams.values():
                st.pending = waiting[st.kind]
            return
        for st in s.streams.values():  # first what still belongs before the sleep
            st.pending = [i for i in waiting[st.kind] if i[3] <= asleep]
        try:
            s.last_process_s = asleep
            self._process(s, asleep)
            self._equalize(s, use_clock=True, at=asleep)
        finally:
            for st in s.streams.values():
                st.pending += [i for i in waiting[st.kind] if i[3] > asleep]
        s.clock.resume(awake)
        for st in s.streams.values():
            st.aligner.reset(awake)
            st.silent_since_ms = None
        t_ms, seconds = int(s.clock.at_s(awake) * 1000 + 0.001), int(round(awake - asleep))
        log.warning("the PC was asleep for %d s; that time is left out", seconds)
        self._event(s, "slept", detail={"seconds": seconds}, t_ms=t_ms)
        self._emit(PcSlept(t_ms, seconds))

    def _flush(self, s: _Session, *, sync: bool | None = None) -> None:
        for st in s.streams.values():
            st.journal.flush(sync=sync)

    def _tick_locked(self, s: _Session) -> str | None:
        """Returns a stop reason when the recording must end now, else None."""
        now = s.clock.raw()
        stop_reason = None
        levels: dict[StreamKind, tuple[float, float]] = {k: (SILENT_DB, SILENT_DB) for k in STREAMS}
        try:
            levels = self._process(s, now)
            if not s.first_flush.is_set():
                self._flush(s, sync=False)
                s.last_flush_s = now
                s.first_flush.set()
            elif now - s.last_flush_s >= s.request.flush_seconds:
                self._flush(s)
                s.last_flush_s = now
            s.write_failures = 0
        except OSError as e:
            stop_reason = self._write_failed(s, e)
        rec_ms = s.clock.now_ms()
        self._emit(Levels(levels[StreamKind.SYSTEM][0], levels[StreamKind.SYSTEM][1], levels[StreamKind.MIC][0], levels[StreamKind.MIC][1], rec_ms))
        if s.clock.paused:
            return stop_reason
        for st in s.streams.values():
            self._silence(s, st, levels[st.kind][0], rec_ms)
        if stop_reason is None and int(s.clock.now_s() * s.rate) >= s.max_frames:
            log.warning("recording %s reached its maximum length", s.request.meeting_uid)
            stop_reason = "max_hours"
        if stop_reason is None and now - s.last_disk_s >= DISK_CHECK_SECONDS:
            s.last_disk_s = now
            stop_reason = self._check_disk(s)
        return stop_reason

    def _write_failed(self, s: _Session, e: OSError) -> str | None:
        s.write_failures += 1
        log.error("journal write failed (%d in a row): %s", s.write_failures, e, exc_info=True)
        for st in s.streams.values():
            st.aligner.written = st.journal.frames  # what really reached the file object; the rule refills the rest
        disk_full = e.errno in _DISK_FULL_ERRNOS or getattr(e, "winerror", None) in _DISK_FULL_WINERRORS
        if disk_full:
            self._emit(DiskLow(0, will_stop=True))
            return "disk_full"
        if s.write_failures == 1:
            self._emit(RecorderProblem(RecorderErrorCode.INTERNAL, f"Writing the recording failed: {e}", fatal=False))
        if s.write_failures >= MAX_WRITE_FAILURES:
            return "error"
        return None

    def _check_disk(self, s: _Session) -> str | None:
        try:
            free = int(self._disk_free(s.folder))
        except OSError:
            log.exception("cannot read the free disk space")
            return None
        limit = s.request.disk_stop_bytes
        if free < limit:
            log.warning("disk nearly full (%d MB free): stopping the recording safely", free // (1024 * 1024))
            self._emit(DiskLow(free, will_stop=True))
            return "disk_full"
        if free < 2 * limit:
            if not s.disk_warned:
                s.disk_warned = True
                self._emit(DiskLow(free, will_stop=False))
        else:
            s.disk_warned = False
        return None

    def _silence(self, s: _Session, st: _Stream, peak_db: float, rec_ms: int) -> None:
        if not st.warn_silence and not st.silence_active:
            # With the microphone warning off (a muted listener is normal) one case is still told, once: a microphone
            # that has given no sound at all since the start is probably muted or the wrong one.
            never_heard = st.kind is StreamKind.MIC and st.slot is not None and _db(st.peak / 32768.0) < s.request.silence_threshold_db
            if not never_heard:
                st.silent_since_ms = None
                return
        if peak_db < s.request.silence_threshold_db:
            if st.silent_since_ms is None:
                st.silent_since_ms = rec_ms
            elif not st.silence_active and rec_ms - st.silent_since_ms >= s.request.silence_warn_seconds * 1000:
                st.silence_active = True
                self._emit(SilenceWarning(st.kind, True, (rec_ms - st.silent_since_ms) // 1000))
        else:
            st.silent_since_ms = None
            if st.silence_active:
                st.silence_active = False
                self._emit(SilenceWarning(st.kind, False, 0))

    # ================================================================== pause / resume

    def _equalize(self, s: _Session, *, use_clock: bool, at: float | None = None) -> int:
        """Pad both streams to the same frame count and freeze the clock exactly there."""
        target = max(st.aligner.written for st in s.streams.values())
        if use_clock:
            seconds = s.clock.now_s() if at is None else s.clock.at_s(at)
            target = max(target, min(int(seconds * s.rate), s.max_frames))
        for st in s.streams.values():
            pad, events = st.aligner.finish(target)
            self._write(s, st, [pad] if pad else [], events)
        s.clock.pause(target / s.rate)
        return target

    def pause(self) -> None:
        with self._lock:
            s = self._session
            if s is None or s.finished or self._state is not RecorderState.RECORDING:
                raise RecorderError(RecorderErrorCode.NOT_RECORDING, f"recorder is {self._state.value}")
            try:
                self._process(s, s.clock.raw())
                self._equalize(s, use_clock=True)
                self._flush(s, sync=True)
            except OSError as e:
                log.exception("pause: journal write failed")
                s.clock.pause()
                self._emit(RecorderProblem(RecorderErrorCode.INTERNAL, f"Writing the recording failed: {e}", fatal=False))
            self._event(s, "paused")
            for st in s.streams.values():
                st.silent_since_ms = None
            self._set_state(RecorderState.PAUSED, s.request.meeting_uid, s.clock.now_ms())

    def resume(self) -> None:
        with self._lock:
            s = self._session
            if s is None or s.finished or self._state is not RecorderState.PAUSED:
                raise RecorderError(RecorderErrorCode.NOT_RECORDING, f"recorder is {self._state.value}")
            for st in s.streams.values():  # what arrived while paused is not part of the meeting
                for slot, chunks in self._drain(st):
                    slot.last_data_s = chunks[-1][2]
            s.clock.resume()
            now = s.clock.raw()
            s.last_process_s = now
            for st in s.streams.values():
                st.aligner.reset(now)
                st.silent_since_ms = None
            self._event(s, "resumed")
            self._set_state(RecorderState.RECORDING, s.request.meeting_uid, s.clock.now_ms())

    # ================================================================== stop

    def stop(self) -> RecordingResult:
        try:
            return self._finish("user")
        except RecorderError as e:
            if e.code is not RecorderErrorCode.NOT_RECORDING or self._state is not RecorderState.STOPPING:
                raise
        # an automatic stop (disk full, max hours) is finishing right now: hand out its result
        self._idle.wait(10.0)
        if self._last_result is None:
            raise RecorderError(RecorderErrorCode.NOT_RECORDING, "nothing was being recorded")
        return self._last_result

    def _finish(self, reason: str) -> RecordingResult:
        with self._lock:
            s = self._session
            if s is None or s.finished or self._state not in (RecorderState.RECORDING, RecorderState.PAUSED):
                raise RecorderError(RecorderErrorCode.NOT_RECORDING, f"recorder is {self._state.value}")
            uid = s.request.meeting_uid
            self._set_state(RecorderState.STOPPING, uid, s.clock.now_ms())
            s.finished = True
            result = self._complete_files(s, reason)
            s.result = result
            self._last_result = result
        # The recording is safe on disk. Only now stop the threads and touch the devices.
        s.done.set()
        current = threading.current_thread()
        if s.watcher is not None and s.watcher is not current:
            s.watcher.join(5.0)
        closer = threading.Thread(target=self._close_devices, args=(s,), name="mr-close-devices", daemon=True)
        closer.start()
        closer.join(3.0)
        if closer.is_alive():
            log.warning("the audio devices did not close within 3 s (a driver is stuck); continuing")
        if s.writer is not None and s.writer is not current:
            s.writer.join(2.0)
        with self._lock:
            self._session = None
        log.info("recording %s stopped (%s): %d ms", uid, reason, result.duration_ms)
        self._emit(RecordingStopped(result))
        self._set_state(RecorderState.IDLE, None)
        return result

    def _complete_files(self, s: _Session, reason: str) -> RecordingResult:
        """Final drain, equal lengths, close the journals, write the manifest. Every step is tried even
        if an earlier one failed; whatever is on disk afterwards is described truthfully by the result."""
        failed = False
        try:
            if not s.clock.paused:
                self._process(s, s.clock.raw())
        except OSError:
            failed = True
            log.exception("stop: final write failed")
        for st in s.streams.values():
            st.aligner.written = st.journal.frames
        try:
            self._equalize(s, use_clock=not s.clock.paused)
        except OSError:
            failed = True
            log.exception("stop: padding failed")
            s.clock.pause()
        if reason == "disk_full":
            self._event(s, "disk_stop")
        elif reason not in ("user", "app_closed"):
            self._event(s, "stopped", detail={"reason": reason})
        for st in s.streams.values():
            try:
                st.journal.close()
            except OSError:
                failed = True
                log.exception("stop: closing %s failed", st.journal.path.name)
        frames = {st.kind: st.journal.frames for st in s.streams.values()}
        if failed or len(set(frames.values())) != 1:
            frames = self._repair_after_failed_stop(s, frames)
            self._emit(RecorderProblem(RecorderErrorCode.INTERNAL, "Writing the end of the recording failed; the last moments may be missing.", fatal=False))
        n = min(frames.values())
        checked = [(st.kind, journal.peak_to_db(st.peak), st.had_device) for st in s.streams.values()]
        for e in journal.silent_stream_events(checked, journal.frames_to_ms(n, s.rate), s.request.silence_threshold_db):
            self._event(s, e.kind, e.stream, e.detail, e.t_ms)
        if s.events is not None:
            s.events.close()
        manifest = self._manifest(s, "stopped", frames=n, stop_reason=reason)
        try:
            journal.write_manifest(s.folder, manifest)
        except OSError:
            # The manifest still says 'recording': the next start recovers this folder. Nothing is lost.
            log.exception("stop: could not write the manifest; recovery will finish this recording")
            self._emit(RecorderProblem(RecorderErrorCode.INTERNAL, "The recording was saved but its index file could not be written; it will be repaired at the next start.", fatal=False))
        events = s.events.events() if s.events is not None else ()
        return RecordingResult(
            meeting_uid=s.request.meeting_uid,
            folder=s.folder,
            started_at=s.started_at,
            sample_rate=s.rate,
            duration_ms=journal.frames_to_ms(n, s.rate),
            streams=tuple(
                StreamFile(st.kind, journal_path(s.folder, st.kind), n, journal.peak_to_db(st.peak), st.had_device)
                for st in (s.streams[k] for k in STREAMS)
            ),
            events=events,
            stop_reason=reason,
            was_recovered=False,
            is_final=False,
        )

    @staticmethod
    def _repair_after_failed_stop(s: _Session, frames: dict[StreamKind, int]) -> dict[StreamKind, int]:
        """A write failed during stop (disk full, disk gone). Make both files valid and equally long by
        cutting the longer one to the shorter: that needs no free space."""
        actual: dict[StreamKind, int] = {}
        for st in s.streams.values():
            try:
                if not st.journal.closed:
                    st.journal._f.close()  # noqa: SLF001
            except OSError:
                pass
            try:
                actual[st.kind], _ = journal.repair_wav_header(st.journal.path, s.rate)
            except (OSError, ValueError):
                log.exception("stop: cannot repair %s", st.journal.path.name)
                actual[st.kind] = frames.get(st.kind, 0)
        n = min(actual.values())
        for st in s.streams.values():
            if actual[st.kind] > n:
                try:
                    with open(st.journal.path, "r+b") as f:
                        f.truncate(journal.WAV_HEADER_BYTES + n * journal.BYTES_PER_FRAME)
                    journal.repair_wav_header(st.journal.path, s.rate)
                    actual[st.kind] = n
                except (OSError, ValueError):
                    log.exception("stop: cannot cut %s", st.journal.path.name)
        return actual

    # ================================================================== preview

    def start_preview(self, system_device_id: str = "", mic_device_id: str = "") -> None:
        with self._lock:
            if self._closed or self._state is not RecorderState.IDLE:
                return  # ignored while recording (the recording sends Levels itself)
            self._stop_preview_locked()
            backend = self._backend()
            try:
                backend.rescan()
            except Exception:  # noqa: BLE001
                log.exception("device rescan before preview failed")
            p = _Preview()
            for kind, fixed in ((StreamKind.SYSTEM, system_device_id), (StreamKind.MIC, mic_device_id)):
                wanted = resolve_wanted(backend, kind, fixed)
                slot = self._open_slot(None, (kind, p.queues[kind]), device_id=wanted) if wanted else None
                if slot is not None:
                    p.slots[kind] = slot
            self._preview = p
            if self._threaded:
                p.thread = threading.Thread(target=self._preview_main, args=(p,), name="mr-preview", daemon=True)
                p.thread.start()

    def _preview_main(self, p: _Preview) -> None:
        while not p.done.wait(TICK_SECONDS):
            self.tick()

    def _preview_tick(self, p: _Preview) -> None:
        levels = {}
        for kind in STREAMS:
            chunks = []
            q = p.queues[kind]
            while True:
                try:
                    chunks.append(q.get_nowait())
                except queue.Empty:
                    break
            slot = p.slots.get(kind)
            if slot is None or not chunks or not slot.ready:
                levels[kind] = (SILENT_DB, SILENT_DB)
                continue
            x = self._to_mono(slot.fmt, [c[1:] for c in chunks if c[0] is slot])
            samples = np.clip(np.rint(x * 32768.0), -32768, 32767).astype(np.int16)
            levels[kind] = self._level(samples)
        self._emit(Levels(levels[StreamKind.SYSTEM][0], levels[StreamKind.SYSTEM][1], levels[StreamKind.MIC][0], levels[StreamKind.MIC][1], 0))

    def stop_preview(self) -> None:
        with self._lock:
            self._stop_preview_locked()

    def _stop_preview_locked(self) -> None:
        p, self._preview = self._preview, None
        if p is None:
            return
        p.done.set()
        for slot in p.slots.values():
            self._close_source(slot)
        p.slots.clear()
        if p.thread is not None and p.thread is not threading.current_thread():
            # the preview thread may be waiting for this lock in tick(): it sees `done` and ends by itself
            p.thread.join(0.0)

    # ================================================================== close

    def close(self) -> None:
        if self._closed:
            return
        try:
            if self._state in (RecorderState.RECORDING, RecorderState.PAUSED):
                self._finish("app_closed")
        except RecorderError:
            pass
        except Exception:  # noqa: BLE001
            log.exception("stopping the recording at close failed")
        self._idle.wait(10.0)
        with self._lock:
            self._stop_preview_locked()
            self._closed = True
        if self._event_thread is not None:
            self._event_queue.put(None)
            if self._event_thread is not threading.current_thread():
                self._event_thread.join(2.0)
        if self._backend_obj is not None:
            try:
                self._backend_obj.close()
            except Exception:  # noqa: BLE001
                log.exception("closing the audio backend failed")
