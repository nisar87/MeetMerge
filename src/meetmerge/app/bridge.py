"""Qt glue between the non-Qt parts and the windows. OWNER: D.

- `run_async`: run blocking work on a pool thread and get the result back on the UI thread.
- `RecorderModel`: the one object that knows the recording state for the UI. Recorder events arrive on
  a recorder thread and are forwarded with a queued signal; the tray, both recording panels and the
  list all read this object, so they can never disagree (UI-SPEC section 8).
- `JobsBridge`: job queue events as a queued signal.
- `DbWatcher`: polls `Repository.data_version()` once a second, so changes made by another process
  (an assistant saved a summary) reload the open views.
"""
from __future__ import annotations

import logging
import time
import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot

from ..contracts.jobs import JobChanged, JobQueueControl
from ..contracts.recorder import (
    CallDevice,
    DeviceChanged,
    DeviceList,
    DiskLow,
    Levels,
    PcSlept,
    RecorderControl,
    RecorderErrorCode,
    RecorderProblem,
    RecorderState,
    RecordingStopped,
    SilenceWarning,
    StateChanged,
)
from ..contracts.storage import Repository
from ..contracts.types import StreamKind

log = logging.getLogger("meetmerge.app.bridge")

# --------------------------------------------------------------------------- background work

_sync = False
_live: set[QObject] = set()


def set_sync(on: bool) -> None:
    """Tests only: run `run_async` work inline, so a test needs no waiting."""
    global _sync
    _sync = on


class _TaskSignals(QObject):
    done = Signal(object)
    failed = Signal(object)


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any], signals: _TaskSignals) -> None:
        super().__init__()
        self.fn, self.signals = fn, signals

    def run(self) -> None:  # pool thread
        try:
            result = self.fn()
        except BaseException as e:  # noqa: BLE001 - delivered to the caller's on_error
            log.info("background task failed: %s", "".join(traceback.format_exception_only(type(e), e)).strip())
            try:
                self.signals.failed.emit(e)
            except RuntimeError:
                pass
            return
        try:
            self.signals.done.emit(result)
        except RuntimeError:  # the app is closing and the signal object is gone
            pass


def run_async(fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
              on_error: Callable[[BaseException], None] | None = None) -> None:
    """Run `fn` off the UI thread. `on_done(result)` or `on_error(exception)` is called on the UI thread."""
    if _sync:
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001
            if on_error:
                on_error(e)
            else:
                log.warning("task failed: %r", e)
            return
        if on_done:
            on_done(result)
        return
    signals = _TaskSignals()
    _live.add(signals)

    def finish(cb: Callable[[Any], None] | None, value: Any) -> None:
        _live.discard(signals)
        signals.deleteLater()
        if cb:
            cb(value)

    signals.done.connect(lambda r: finish(on_done, r), Qt.ConnectionType.QueuedConnection)
    signals.failed.connect(lambda e: finish(on_error, e), Qt.ConnectionType.QueuedConnection)
    QThreadPool.globalInstance().start(_Task(fn, signals))


# --------------------------------------------------------------------------- recorder state for the UI

UI_IDLE, UI_STARTING, UI_RECORDING, UI_PAUSED, UI_SAVING = "idle", "starting", "recording", "paused", "saving"
PAUSED_LONG_SECONDS = 5 * 60
DEVICE_NOTICE_MS = 15_000


class RecorderModel(QObject):
    """Recording state as the UI shows it (UI-SPEC 4.1). Lives on the UI thread."""

    changed = Signal()  # state, banners or device names changed
    tick = Signal(int)  # recorded time in ms
    levels = Signal(float, float)  # speaker peak dBFS, microphone peak dBFS
    notice = Signal(str, object)  # things worth a tray message: kind, payload
    stopped = Signal(object)  # RecordingResult, after every recording
    _incoming = Signal(object)

    def __init__(self, recorder: RecorderControl, parent: QObject | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self._recorder = recorder
        self._clock = clock
        self.state = UI_IDLE
        self.meeting_uid: str | None = None
        self.elapsed_ms = 0
        self.silent: dict[StreamKind, int] = {}  # stream -> silent seconds, while a silence warning is active
        self.disk_low_bytes: int | None = None
        self.disk_stopped = False  # last recording was stopped by the disk guard (error banner until closed)
        self.error_code: RecorderErrorCode | None = None  # could not start / stopped by a problem
        self.error_while_recording = False
        self.device_notice: tuple[StreamKind, str] | None = None  # info banner for 15 s
        self.lost_streams: set[StreamKind] = set()
        self.trouble = False  # a part of this recording may be missing
        self.call_devices: dict[StreamKind, tuple[str, str]] = {}  # stream -> (recorded device, Windows device for calls)
        self.paused_long = False
        self.device_names: dict[StreamKind, str] = {}
        self.devices: DeviceList | None = None
        self._paused_since: float | None = None
        self._pending: str | None = None  # 'starting' / 'saving' set by the UI before the recorder confirms
        self._preview_users: set[int] = set()
        self._preview_on = False
        self._preview_ids = ("", "")
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self._clear_device_notice)
        self._pause_timer = QTimer(self)
        self._pause_timer.setInterval(1000)
        self._pause_timer.timeout.connect(self._check_paused_long)
        self._incoming.connect(self.handle_event, Qt.ConnectionType.QueuedConnection)
        self._unsubscribe = recorder.subscribe(self._incoming.emit)  # called on a recorder thread

    # ---- read
    @property
    def is_active(self) -> bool:
        """True from Start until the recording is saved. Playback is off while this is true (D-6)."""
        return self.state != UI_IDLE

    @property
    def is_recording(self) -> bool:
        return self.state in (UI_RECORDING, UI_PAUSED)

    @property
    def needs_look(self) -> bool:
        """Tray state 'Recording, needs a look': a silence, lost device or disk warning is showing."""
        return self.state == UI_RECORDING and (bool(self.silent) or bool(self.lost_streams) or self.disk_low_bytes is not None or self.trouble)

    @property
    def has_error(self) -> bool:
        return self.disk_stopped or self.error_code is not None

    # ---- set by the UI
    def set_pending(self, what: str | None) -> None:
        """The UI pressed Start ('starting') or Stop ('saving') and the recorder has not answered yet."""
        self._pending = what
        if what == UI_STARTING:
            self.error_code, self.disk_stopped, self.elapsed_ms, self.trouble = None, False, 0, False
            self._set_state(UI_STARTING)
        elif what == UI_SAVING:
            self._set_state(UI_SAVING)
        else:
            self._sync_state()

    def set_error(self, code: RecorderErrorCode | None, while_recording: bool = False) -> None:
        self.error_code, self.error_while_recording = code, while_recording
        self._pending = None
        self._sync_state()
        self.changed.emit()

    def clear_error(self) -> None:
        self.error_code, self.disk_stopped = None, False
        self.changed.emit()

    def set_devices(self, devices: DeviceList, system_id: str = "", mic_id: str = "") -> None:
        """Device names for the panel: the chosen device if it is connected, else the Windows default."""
        self.devices = devices
        for kind, items, wanted in ((StreamKind.SYSTEM, devices.outputs, system_id), (StreamKind.MIC, devices.inputs, mic_id)):
            chosen = next((d for d in items if wanted and d.id == wanted), None) or next((d for d in items if d.is_default), None)
            if chosen is None and items:
                chosen = items[0]
            if kind not in self.device_names or not self.is_recording:
                self.device_names[kind] = chosen.name if chosen else ""
        self.changed.emit()

    def refresh_devices(self, system_id: str = "", mic_id: str = "") -> None:
        run_async(self._recorder.list_devices, lambda d: self.set_devices(d, system_id, mic_id), lambda e: log.warning("list_devices failed: %r", e))

    def request_preview(self, owner: object, system_id: str = "", mic_id: str = "") -> None:
        """Live meters while idle (UI-SPEC 3.2): any visible panel asks for the preview."""
        self._preview_users.add(id(owner))
        self._preview_ids = (system_id, mic_id)
        self._apply_preview(force=True)

    def release_preview(self, owner: object) -> None:
        self._preview_users.discard(id(owner))
        self._apply_preview()

    def _apply_preview(self, force: bool = False) -> None:
        want = bool(self._preview_users) and self.state == UI_IDLE
        if want == self._preview_on and not (want and force):
            return
        self._preview_on = want
        ids = self._preview_ids
        fn = (lambda: self._recorder.start_preview(*ids)) if want else self._recorder.stop_preview
        run_async(fn, None, lambda e: log.info("preview: %r", e))

    def close(self) -> None:
        self._unsubscribe()
        self._notice_timer.stop()
        self._pause_timer.stop()

    # ---- recorder events (UI thread)
    @Slot(object)
    def handle_event(self, ev: object) -> None:
        if isinstance(ev, Levels):
            if self.state in (UI_RECORDING, UI_PAUSED) and ev.elapsed_ms != self.elapsed_ms:
                whole = ev.elapsed_ms // 1000 != self.elapsed_ms // 1000
                self.elapsed_ms = ev.elapsed_ms
                if whole:
                    self.tick.emit(self.elapsed_ms)
            self.levels.emit(ev.system_peak_db, ev.mic_peak_db)
        elif isinstance(ev, StateChanged):
            self._on_state(ev)
        elif isinstance(ev, SilenceWarning):
            was = ev.stream in self.silent
            if ev.active:
                self.silent[ev.stream] = ev.silent_seconds
                if not was:  # one tray message per silent period
                    self.notice.emit("silence", ev)
            else:
                self.silent.pop(ev.stream, None)
            self.changed.emit()
        elif isinstance(ev, DeviceChanged):
            self.device_names[ev.stream] = ev.new_name
            if ev.new_name:
                self.lost_streams.discard(ev.stream)
                self.device_notice = (ev.stream, ev.new_name)
                self._notice_timer.start(DEVICE_NOTICE_MS)
            else:
                self.lost_streams.add(ev.stream)
            self.notice.emit("device", ev)
            self.changed.emit()
        elif isinstance(ev, CallDevice):
            first = not self.call_devices
            if ev.call_name:
                self.call_devices[ev.stream] = (ev.recorded_name, ev.call_name)
                if first:  # often both streams differ: one tray message is enough
                    self.notice.emit("call_device", ev)
            else:
                self.call_devices.pop(ev.stream, None)
            self.changed.emit()
        elif isinstance(ev, PcSlept):
            self.notice.emit("slept", ev)
        elif isinstance(ev, DiskLow):
            first = self.disk_low_bytes is None
            self.disk_low_bytes = ev.free_bytes
            if ev.will_stop:
                self.disk_stopped = True
                self.notice.emit("disk_stop", ev)
            elif first:
                self.notice.emit("disk_low", ev)
            self.changed.emit()
        elif isinstance(ev, RecorderProblem):
            if ev.fatal and ev.code != RecorderErrorCode.DISK_FULL:
                self.set_error(ev.code, while_recording=self.is_recording)
                self.notice.emit("problem", ev)
            elif not ev.fatal and ev.code == RecorderErrorCode.INTERNAL and not self.trouble:
                self.trouble = True
                self.notice.emit("trouble", ev)
                self.changed.emit()
        elif isinstance(ev, RecordingStopped):
            if ev.result.stop_reason == "disk_full":
                self.disk_stopped = True
            self.stopped.emit(ev.result)
            self.changed.emit()

    def _on_state(self, ev: StateChanged) -> None:
        mapping = {RecorderState.IDLE: UI_IDLE, RecorderState.STARTING: UI_STARTING, RecorderState.RECORDING: UI_RECORDING,
                   RecorderState.PAUSED: UI_PAUSED, RecorderState.STOPPING: UI_SAVING}
        new = mapping[ev.state]
        self.meeting_uid = ev.meeting_uid
        if ev.elapsed_ms or new in (UI_STARTING,):
            self.elapsed_ms = ev.elapsed_ms
        if new in (UI_RECORDING, UI_PAUSED, UI_SAVING) and self._pending == UI_STARTING:
            self._pending = None
        if new == UI_IDLE and self._pending == UI_SAVING:
            pass  # the UI clears 'saving' itself when the meeting row is stored
        self._recorder_state = new
        self._sync_state()

    _recorder_state = UI_IDLE

    def _sync_state(self) -> None:
        new = self._recorder_state
        if self._pending == UI_STARTING and new == UI_IDLE:
            new = UI_STARTING
        if self._pending == UI_SAVING and new in (UI_IDLE, UI_RECORDING, UI_PAUSED):
            new = UI_SAVING
        self._set_state(new)

    def _set_state(self, new: str) -> None:
        old = self.state
        if new == old:
            return
        self.state = new
        if new == UI_PAUSED:
            self._paused_since = self._clock()
            self._pause_timer.start()
        else:
            self._paused_since, self.paused_long = None, False
            self._pause_timer.stop()
        if new == UI_RECORDING and old in (UI_IDLE, UI_STARTING):
            self.notice.emit("started", None)
        if new == UI_IDLE:
            self.silent.clear()
            self.disk_low_bytes = None
            self.device_notice = None
            self.lost_streams.clear()
            self.call_devices.clear()
            self.meeting_uid = None
        self._apply_preview()
        self.changed.emit()
        self.tick.emit(self.elapsed_ms)

    def _clear_device_notice(self) -> None:
        self.device_notice = None
        self.changed.emit()

    def _check_paused_long(self) -> None:
        if self._paused_since is not None and not self.paused_long and self._clock() - self._paused_since >= PAUSED_LONG_SECONDS:
            self.paused_long = True
            self.notice.emit("paused_long", int(self._clock() - self._paused_since))
            self.changed.emit()


# --------------------------------------------------------------------------- jobs and database


class JobsBridge(QObject):
    """Job queue events on the UI thread."""

    job_changed = Signal(object)  # JobChanged
    _incoming = Signal(object)

    def __init__(self, queue: JobQueueControl, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._incoming.connect(self.job_changed, Qt.ConnectionType.QueuedConnection)
        self._unsubscribe = queue.subscribe(self._on_job)

    def _on_job(self, change: JobChanged) -> None:  # scheduler thread
        try:
            self._incoming.emit(change)
        except RuntimeError:
            pass

    def close(self) -> None:
        self._unsubscribe()


class DbWatcher(QObject):
    """Emits `changed` when the database was written, by this process or another one."""

    changed = Signal()

    def __init__(self, repo: Repository, parent: QObject | None = None, interval_ms: int = 1000) -> None:
        super().__init__(parent)
        self._repo = repo
        self._last: int | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.poll)

    def start(self) -> None:
        self._last = self._version()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def poll(self) -> None:
        v = self._version()
        if v is not None and v != self._last:
            self._last = v
            self.changed.emit()

    def notify(self) -> None:
        """Called after a write made by the UI itself: SQLite's data_version does not change for the
        connection that wrote, so the UI says it directly."""
        self._last = self._version()
        self.changed.emit()

    def _version(self) -> int | None:
        try:
            return self._repo.data_version()
        except Exception as e:  # noqa: BLE001 - a locked database must not stop the timer
            log.warning("data_version failed: %r", e)
            return None
