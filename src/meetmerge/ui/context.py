"""What every window needs, in one object: the services, the shared recording state, job and database
signals, and the recording actions (Start / Stop / Pause) used by the tray, both panels and the
keyboard shortcuts. OWNER: D.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QWidget

from ..app import bridge
from ..app.bridge import UI_IDLE, UI_SAVING, UI_STARTING, DbWatcher, JobsBridge, RecorderModel
from ..app.services import AppServices, BackupChanged, MeetingFinalized, MeetingStored
from ..app.update_model import UpdateModel
from ..contracts.recorder import RecorderError, RecorderErrorCode
from ..contracts.types import StreamKind
from . import dialogs, fmt
from .texts import t

log = logging.getLogger("meetmerge.ui")


class UiContext(QObject):
    message = Signal(str)  # status-bar text for the result of a click (UI-SPEC 3.8)
    settings_saved = Signal()
    show_settings = Signal(str)  # page id, '' = keep the current page
    show_jobs = Signal()
    show_meeting = Signal(int)
    show_main = Signal()
    quit_requested = Signal()
    restart_requested = Signal()  # after the data folder changed or an update was installed
    meeting_stored = Signal(object)  # MeetingStored (UI thread)
    meeting_not_saved = Signal(object)  # MeetingFinalized with ok=False (UI thread)
    backup_changed = Signal(object)  # BackupChanged (UI thread)
    _app_event = Signal(object)

    def __init__(self, services: AppServices, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.queue = services.queue
        self.connector = services.connector
        self.paths = services.paths
        self.recorder = RecorderModel(services.recorder, self)
        self.jobs = JobsBridge(services.queue, self)
        self.db = DbWatcher(services.repo, self)
        self.controller = RecordingController(self)
        self.updates = UpdateModel(self)
        self._app_event.connect(self._on_app_event, Qt.ConnectionType.QueuedConnection)
        self._unsub = services.subscribe(self._app_event.emit)
        self.jobs.job_changed.connect(self._on_job)

    def settings(self):
        return self.services.settings()

    def refresh_devices(self) -> None:
        r = self.settings().recording
        self.recorder.refresh_devices(r.system_device_id, r.mic_device_id)

    def job_counts(self) -> tuple[int, int, int]:
        """(running, waiting, need attention) over the active jobs."""
        from ..contracts.types import JobState

        running = waiting = attention = 0
        try:
            jobs = self.queue.list_jobs(active_only=True)
        except Exception as e:  # noqa: BLE001
            log.warning("list_jobs failed: %r", e)
            return 0, 0, 0
        for job in jobs:
            if job.state == JobState.RUNNING:
                running += 1
            elif job.state in (JobState.FAILED, JobState.NEEDS_OK):
                attention += 1
            else:
                waiting += 1
        return running, waiting, attention

    def changed(self) -> None:
        """The UI wrote to the database: reload the open views."""
        self.db.notify()

    def _on_app_event(self, event: object) -> None:
        if isinstance(event, MeetingStored):
            self.meeting_stored.emit(event)
        if isinstance(event, MeetingFinalized) and not event.ok:
            self.meeting_not_saved.emit(event)
        if isinstance(event, BackupChanged):
            self.backup_changed.emit(event)
        if isinstance(event, (MeetingStored, MeetingFinalized)):
            self.db.notify()

    def _on_job(self, change) -> None:
        if change.transcript_saved:
            self.look_for_voices(change.job.meeting_id)
        if change.transcript_saved or change.fell_back:
            self.db.notify()

    def look_for_voices(self, meeting_id: int) -> None:
        """SP-7, off by default. The answer comes later, as a change of the database."""
        bridge.run_async(lambda: self.services.voices.look(meeting_id), None, lambda e: log.info("voices: %r", e))

    def restart_to_update(self) -> None:
        """Never in the middle of a meeting. A running transcription goes on after the restart."""
        if self.recorder.is_active:
            self.message.emit(t("UPD_STOP_FIRST"))
        else:
            self.restart_requested.emit()

    def go_back(self) -> None:
        if self.recorder.is_active:
            self.message.emit(t("UPD_STOP_FIRST"))
        else:
            self.updates.go_back(self.repo)

    def close(self) -> None:
        self._unsub()
        self.updates.close()
        self.db.stop()
        self.jobs.close()
        self.recorder.close()


def recorder_error_text(code: RecorderErrorCode, while_recording: bool, ctx: UiContext) -> str:
    """REC_ERR_* for a recorder error code (UI-6: what happened and what to do)."""
    if while_recording:
        return t("REC_ERR_STOPPED")
    if code == RecorderErrorCode.NO_OUTPUT_DEVICE:
        return t("REC_ERR_NO_SPEAKER")
    if code == RecorderErrorCode.DEVICE_OPEN_FAILED:
        name = ctx.recorder.device_names.get(StreamKind.SYSTEM) or t("REC_LBL_SPEAKER")
        return t("REC_ERR_DEVICE_BUSY", device=name)
    if code == RecorderErrorCode.FOLDER_NOT_WRITABLE:
        return t("REC_ERR_FOLDER")
    if code == RecorderErrorCode.DISK_FULL:
        home = ctx.paths.home
        return t("DISK_BLOCK_BODY", free=fmt.size(ctx.services.free_bytes()), drive=home.drive or str(home),
                 needed=fmt.size(ctx.services.disk_stop_bytes()))
    return t("REC_ERR_OTHER")


class RecordingController(QObject):
    """Start, Stop, Pause and the Private tick. One instance; the tray, both panels and the shortcuts call it."""

    private_changed = Signal(bool)
    saved = Signal(int)  # meeting id, after Stop stored the meeting

    def __init__(self, ctx: UiContext) -> None:
        super().__init__(ctx)
        self._ctx = ctx
        self.private = False

    @property
    def _model(self) -> RecorderModel:
        return self._ctx.recorder

    def toggle(self, parent: QWidget | None = None) -> None:
        if self._model.state == UI_IDLE:
            self.start(parent)
        elif self._model.is_recording:
            self.stop()

    def start(self, parent: QWidget | None = None) -> None:
        ctx = self._ctx
        if self._model.state != UI_IDLE:
            return
        free, low = ctx.services.check_disk_before_start()  # REC-10
        stop_bytes = ctx.services.disk_stop_bytes()
        if free < stop_bytes:
            dialogs.disk_dialog(parent, free, ctx.paths.home, stop_bytes, True)
            return
        if low and not dialogs.disk_dialog(parent, free, ctx.paths.home, stop_bytes, False):
            return
        self._model.set_pending(UI_STARTING)
        private = self.private
        bridge.run_async(lambda: ctx.services.start_meeting(is_private=private), self._started, self._start_failed)

    def _started(self, meeting_id: int) -> None:
        self._model.set_pending(None)
        self._ctx.changed()

    def _start_failed(self, error: BaseException) -> None:
        code = error.code if isinstance(error, RecorderError) else RecorderErrorCode.INTERNAL
        log.warning("recording could not start: %r", error)
        self._model.set_error(code)
        self._ctx.changed()

    def stop(self) -> None:
        """No confirmation (UI-SPEC 3.2)."""
        if not self._model.is_recording:
            return
        self._model.set_pending(UI_SAVING)
        bridge.run_async(self._ctx.services.stop_meeting, self._stopped, self._stop_failed)

    def _stopped(self, meeting_id: int) -> None:
        self._model.set_pending(None)
        self.set_private(False)
        self._ctx.changed()
        try:
            title = self._ctx.repo.get_meeting(meeting_id).row.title
        except Exception:  # noqa: BLE001
            title = ""
        self._ctx.message.emit(t("REC_SAVED", title=title))
        self.saved.emit(meeting_id)

    def _stop_failed(self, error: BaseException) -> None:
        log.warning("stop failed: %r", error)
        self._model.set_pending(None)
        if not (isinstance(error, RecorderError) and error.code == RecorderErrorCode.NOT_RECORDING):
            self._model.set_error(RecorderErrorCode.INTERNAL, while_recording=True)
        self._ctx.changed()

    def toggle_pause(self) -> None:
        state = self._model.state
        if state == bridge.UI_RECORDING:
            bridge.run_async(self._ctx.services.pause, None, lambda e: log.warning("pause failed: %r", e))
        elif state == bridge.UI_PAUSED:
            bridge.run_async(self._ctx.services.resume, None, lambda e: log.warning("resume failed: %r", e))

    def set_private(self, on: bool) -> None:
        if on == self.private:
            return
        self.private = on
        if self._ctx.services.current_meeting_id() is not None:
            try:
                self._ctx.services.set_current_private(on)
                self._ctx.changed()
            except Exception as e:  # noqa: BLE001
                log.warning("private flag not saved: %r", e)
                self._ctx.message.emit(t("ERR_DB_LOCKED"))
        self.private_changed.emit(on)
