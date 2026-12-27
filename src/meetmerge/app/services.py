"""`AppServices`: the glue between recorder, storage, job queue and connector. No Qt in this module,
so it is tested without a window (ARCHITECTURE 6.5). OWNER: D.

What it does:
- start / pause / resume / stop a meeting (row first, then the recorder; a failed start removes the row);
- after every recording, however it ended: store the result, turn the journal into FLAC in a
  background thread, then queue the transcription;
- at start-up: recover interrupted recordings (REC-5), finish pending conversions, start the job
  queue, run the retention sweep, start the web connector if it is switched on;
- change the data folder (D-10), refused while a recording or a job is running;
- back up every day and on request (ST-8, `storage/backup.py`); a recording that starts ends the backup;
- save settings and apply their side effects (web connector process, start with Windows).

Functions of other owners that are not behind a protocol (audio recovery and finalize, retention,
moving the data folder) are taken through `AudioOps` / `StorageOps`, which import the real packages
lazily. Tests pass their own.
"""
from __future__ import annotations

import json
import logging
import os
import secrets as _secrets
import shutil
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..contracts.connector import ConnectorError, ConnectorService
from ..contracts.jobs import JobQueueControl
from ..contracts.paths import AppPaths, write_pointer
from ..contracts.recorder import (
    RecorderControl,
    RecorderError,
    RecorderErrorCode,
    RecorderProblem,
    RecorderState,
    RecordingResult,
    RecordingStopped,
    StartRequest,
    StateChanged,
)
from ..contracts.settings import SecretStore, Settings, SettingsStore
from ..contracts.storage import Repository, StorageError
from ..contracts.types import JobState, MeetingStatus, utc_now_iso
from ..ui import fmt
from .voices import Voices

log = logging.getLogger("meetmerge.app.services")
LATE_RECOVERY_SECONDS = 600.0
LATE_RECOVERY_POLL_SECONDS = 2.0
SAVE_RETRY_SECONDS, SAVE_RETRY_MAX_SECONDS = 240.0, 6 * 3600.0
BACKUP_STATE_KEY = "backup_state"
BACKUP_WARN_DAYS = 3  # a USB disk that is not connected for a day is normal


# --------------------------------------------------------------------------- other owners' plain functions


@dataclass(frozen=True)
class AudioOps:
    find_interrupted: Callable[[Path], list[Path]]
    recover_folder: Callable[[Path], RecordingResult | None]
    finalize_recording: Callable[[Path], RecordingResult]

    @staticmethod
    def real() -> "AudioOps":
        from .. import audio  # owner A; imported only when the real app runs

        return AudioOps(audio.find_interrupted, audio.recover_folder, audio.finalize_recording)


@dataclass(frozen=True)
class StorageOps:
    run_retention: Callable[[Repository, Settings], int]
    move_home: Callable[[Path, Path, Callable[[int, int], None]], None]
    start_empty: Callable[[Path], None]

    @staticmethod
    def real() -> "StorageOps":
        from ..storage import datafolder, retention  # owner B

        return StorageOps(retention.run_retention, datafolder.move_home, datafolder.start_empty)


# --------------------------------------------------------------------------- events and errors


@dataclass(frozen=True)
class MeetingStored:
    """A recording ended and its meeting row is stored (status 'saving')."""

    meeting_id: int
    title: str
    duration_ms: int
    stop_reason: str
    by_user: bool


@dataclass(frozen=True)
class MeetingFinalized:
    """The audio of a meeting is in its final form (or the conversion failed: ok=False, the journal stays)."""

    meeting_id: int
    ok: bool


@dataclass(frozen=True)
class RecoveryFailure:
    """An interrupted recording whose audio could not be read (UI-SPEC 3.10, the failure dialog)."""

    uid: str
    started_at: str  # UTC ISO, '' when unknown
    folder: Path


@dataclass(frozen=True)
class BackupChanged:
    """The backup started, went on or ended. `warn`: the daily backup has not worked for days, tell the user."""

    warn: bool = False


@dataclass(frozen=True)
class BackupStatus:
    running: bool = False
    percent: int = 0
    last: str = ""  # UTC ISO of the last complete backup into the chosen folder, '' = never
    folder: str = ""  # where that one is
    error: str = ""  # BackupError code of the last try, '' = it worked
    need: int = 0  # bytes, with 'no_space'


AppEvent = MeetingStored | MeetingFinalized | BackupChanged
AppListener = Callable[[AppEvent], None]


class DataFolderBusy(Exception):
    """D-10: the data folder cannot change while a recording or a transcription job is running."""


class DataFolderError(Exception):
    def __init__(self, code: str, detail: str = "", **info: Any) -> None:  # code: 'no_space' | 'no_write' | 'move_fail'
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail, self.info = code, detail, info


@dataclass
class StartupReport:
    recovered: list[int] = field(default_factory=list)
    failures: list[RecoveryFailure] = field(default_factory=list)
    http_error: str | None = None  # ConnectorError code when the web connector could not start


# --------------------------------------------------------------------------- the service


class AppServices:
    def __init__(self, paths: AppPaths, settings_store: SettingsStore, secrets: SecretStore, repo: Repository,
                 recorder: RecorderControl, queue: JobQueueControl, connector: ConnectorService, *,
                 audio_ops: AudioOps | None = None, storage_ops: StorageOps | None = None,
                 autostart: Any | None = None) -> None:
        self.paths = paths
        self.settings_store = settings_store
        self.secrets = secrets
        self.repo = repo
        self.recorder = recorder
        self.queue = queue
        self.connector = connector
        self._audio_ops = audio_ops
        self._storage_ops = storage_ops
        self._autostart = autostart  # app.autostart.Autostart, or None (tests): then the registry is never touched
        self._lock = threading.RLock()
        self._store_lock = threading.RLock()
        self._current_id: int | None = None
        self._current_uid: str | None = None
        self._stored: dict[str, int] = {}  # uid -> meeting id, for results already stored
        self._user_stop = False
        self._unstored: dict[str, RecordingResult] = {}  # finished, but the database did not take them yet
        self._unconverted: dict[int, tuple[Path, float, float]] = {}  # meeting -> (folder, not before, next wait)
        self._recorder_died = False
        self._threads: list[threading.Thread] = []
        self._listeners: list[AppListener] = []
        self._settings: Settings | None = None
        self._closed = False
        self._folder_change = False  # the data folder is being changed: no recording may start
        self._starting = False  # start-up recovery is running
        self.last_startup = StartupReport()
        self.restart_needed = False
        self._backup_thread: threading.Thread | None = None
        self._backup_status: BackupStatus | None = None
        self._backup_warned = ""  # local date: one warning a day
        self.voices = Voices(repo, paths, self.settings)
        self._unsub_recorder = recorder.subscribe(self._on_recorder_event)
        self._unsub_settings = settings_store.subscribe(self._on_settings_saved)

    # ---- small helpers
    @property
    def audio_ops(self) -> AudioOps:
        if self._audio_ops is None:
            self._audio_ops = AudioOps.real()
        return self._audio_ops

    @property
    def storage_ops(self) -> StorageOps:
        if self._storage_ops is None:
            self._storage_ops = StorageOps.real()
        return self._storage_ops

    def subscribe(self, listener: AppListener) -> Callable[[], None]:
        """App events (a meeting was stored, its audio is final). Called on whatever thread did the work."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def _emit(self, event: AppEvent) -> None:
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:  # noqa: BLE001 - a broken listener must not break recording
                log.exception("app listener failed")

    def settings(self) -> Settings:
        """The current settings (cached; refreshed after every save in this process)."""
        if self._settings is None:
            self._settings = self.settings_store.load()
        return self._settings

    def _on_settings_saved(self, settings: Settings) -> None:
        self._settings = settings

    # ---- start-up
    def startup(self) -> list[int]:
        """Recover interrupted recordings, finish pending conversions, start the queue, run retention,
        start the web connector when it is on. Returns the ids of recovered meetings.
        Blocking (FLAC conversion of a recovered meeting): the app calls it off the UI thread."""
        self._starting = True
        try:
            return self._startup()
        finally:
            self._starting = False

    def _startup(self) -> list[int]:
        report = StartupReport()
        self.paths.ensure()
        try:
            self.connector.install_builtin_templates()
        except Exception:  # noqa: BLE001
            log.exception("builtin templates could not be installed")
        try:
            self._recover_interrupted(report)
        except Exception:  # noqa: BLE001 - one bad meeting must not stop the transcription of all others
            log.exception("recovering interrupted recordings failed; the next start tries again")
        self.queue.start()
        try:
            n = self.storage_ops.run_retention(self.repo, self.settings())
            if n:
                log.info("retention: audio of %d meetings deleted", n)
        except Exception:  # noqa: BLE001
            log.exception("retention sweep failed")
        report.http_error = self.apply_http_server()
        self.last_startup = report
        return list(report.recovered)

    def _recover_interrupted(self, report: StartupReport) -> None:
        ops = self.audio_ops
        handled: set[str] = set()
        try:
            folders = list(ops.find_interrupted(self.paths.audio_root))
        except Exception:  # noqa: BLE001
            log.exception("looking for interrupted recordings failed")
            folders = []
        for folder in folders:
            uid = folder.name
            handled.add(uid)
            row = self.repo.get_meeting_by_uid(uid)
            try:
                result = ops.recover_folder(folder)
            except Exception:  # noqa: BLE001 - a full disk, a locked file: the audio is there, the next start tries again
                log.exception("recovery of %s failed", uid)
                report.failures.append(RecoveryFailure(uid, row.started_at if row else _uid_to_iso(uid), folder))
                continue
            if result is None:
                if row is not None:
                    self.repo.mark_audio_missing(row.id)
                report.failures.append(RecoveryFailure(uid, row.started_at if row else _uid_to_iso(uid), folder))
                continue
            if row is None:
                local = fmt.parse_utc(result.started_at)
                meeting_id = self.repo.create_meeting(uid, fmt.default_title(local), result.started_at)
            else:
                meeting_id = row.id
            self.repo.finish_recording(meeting_id, result)
            self._finalize(meeting_id, folder)
            report.recovered.append(meeting_id)
            log.info("recovered interrupted recording %s as meeting %d", uid, meeting_id)

        # Rows the database still calls 'recording' or 'saving' (crash between two steps, or the recorder
        # process finished cleanly after the app died).
        for row in self.repo.unfinished_recordings():
            if row.uid in handled or row.id == self._current_id:
                continue
            folder = self.paths.meeting_audio_dir(row.uid)
            if row.status == MeetingStatus.SAVING:
                self._finalize(row.id, folder)
                continue
            result = None
            if folder.is_dir():
                try:
                    result = ops.recover_folder(folder)
                except RecorderError as e:
                    if e.code != RecorderErrorCode.ALREADY_RECORDING:
                        raise
                    # The recorder of the last session is still finishing. The audio is fine: wait for it.
                    log.warning("the recorder of %s is still running; waiting for it", row.uid)
                    thread = threading.Thread(target=self._recover_later, args=(row.id, folder), name=f"recover-{row.uid}", daemon=True)
                    self._threads.append(thread)
                    thread.start()
                    continue
                except Exception:  # noqa: BLE001 - the files are there: keep the row, the next start tries again
                    log.exception("recovery of %s failed", row.uid)
                    report.failures.append(RecoveryFailure(row.uid, row.started_at, folder))
                    continue
            if result is None:
                self.repo.mark_audio_missing(row.id)
                report.failures.append(RecoveryFailure(row.uid, row.started_at, folder))
                continue
            self.repo.finish_recording(row.id, result)
            self._finalize(row.id, folder)
            report.recovered.append(row.id)

    def _recover_later(self, meeting_id: int, folder: Path) -> None:
        """Pick up a recording whose old recorder process was still alive at start-up. When it does not
        end in time the row stays as it is, and the next start tries again."""
        deadline = time.monotonic() + LATE_RECOVERY_SECONDS
        while not self._closed and time.monotonic() < deadline:
            try:
                result = self.audio_ops.recover_folder(folder)
            except RecorderError as e:
                if e.code == RecorderErrorCode.ALREADY_RECORDING:
                    time.sleep(LATE_RECOVERY_POLL_SECONDS)
                    continue
                log.exception("late recovery of %s failed", folder.name)
                return
            except Exception:  # noqa: BLE001
                log.exception("late recovery of %s failed", folder.name)
                return
            if result is not None:
                self.repo.finish_recording(meeting_id, result)
                self._finalize(meeting_id, folder)
            return

    # ---- recording
    def check_disk_before_start(self) -> tuple[int, bool]:
        """(free bytes on the data folder's disk, True when below the warn limit) (REC-10)."""
        free = self.free_bytes()
        return free, free < self.settings().storage.disk_warn_gb * 1024**3

    def free_bytes(self) -> int:
        probe = self.paths.home
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            return shutil.disk_usage(probe).free
        except OSError:
            return 0

    def disk_stop_bytes(self) -> int:
        return int(self.settings().storage.disk_stop_mb) * 1024 * 1024

    def start_meeting(self, title: str = "", *, is_private: bool = False, consent_given: bool = False) -> int:
        """Create the meeting row, then start the recorder. If the recorder cannot start, the row is
        removed again and the RecorderError is raised. Blocks up to about 2 s: call it off the UI thread."""
        with self._lock:
            if self._folder_change or self.restart_needed:  # after the change: blocked until the restart
                raise RecorderError(RecorderErrorCode.INTERNAL, "the data folder is being changed")
            if self._current_id is not None:
                raise RecorderError(RecorderErrorCode.ALREADY_RECORDING)
            s = self.settings()
            now = datetime.now().astimezone()
            uid = now.strftime("%Y%m%d-%H%M%S-") + _secrets.token_hex(3)
            meeting_id = self.repo.create_meeting(uid, title.strip() or fmt.default_title(now), utc_now_iso(),
                                                  is_private=is_private, consent_given=consent_given)
            self._current_id, self._current_uid, self._user_stop = meeting_id, uid, False
        r = s.recording
        request = StartRequest(
            meeting_uid=uid, folder=self.paths.meeting_audio_dir(uid),
            system_device_id=r.system_device_id, mic_device_id=r.mic_device_id, sample_rate=r.sample_rate,
            keepalive_silence=r.keepalive_silence, align_tolerance_ms=r.align_tolerance_ms, flush_seconds=r.flush_seconds,
            warn_system_silence=r.warn_system_silence, warn_mic_silence=r.warn_mic_silence,
            silence_warn_seconds=r.silence_warn_seconds, silence_threshold_db=r.silence_threshold_db,
            disk_stop_bytes=self.disk_stop_bytes(), max_hours=r.max_hours,
        )
        try:
            self.recorder.start(request)
        except BaseException:
            with self._lock:
                self._current_id = self._current_uid = None
            self._remove_row(meeting_id)
            raise
        try:
            self.queue.set_recording_active(True)
        except Exception:  # noqa: BLE001
            log.exception("queue.set_recording_active failed")
        return meeting_id

    def _remove_row(self, meeting_id: int) -> None:
        """Remove the row of a recording that never started. The repository refuses to delete a meeting
        that is 'recording', so it is first marked as having no audio."""
        try:
            try:
                self.repo.delete_meeting(meeting_id)
            except StorageError:
                self.repo.mark_audio_missing(meeting_id)
                self.repo.delete_meeting(meeting_id)
        except Exception:  # noqa: BLE001
            log.exception("could not remove the row of a recording that did not start (meeting %d)", meeting_id)

    def pause(self) -> None:
        self.recorder.pause()

    def resume(self) -> None:
        self.recorder.resume()

    def stop_meeting(self) -> int:
        """Stop the recorder, store the result, convert to FLAC in the background, then queue the
        transcription. Returns the meeting id. Blocks under 2 s: call it off the UI thread."""
        with self._lock:
            if self._current_id is None:
                raise RecorderError(RecorderErrorCode.NOT_RECORDING)
            self._user_stop = True
        result = self.recorder.stop()
        return self._store_result(result)

    def current_meeting_id(self) -> int | None:
        return self._current_id

    def set_current_private(self, is_private: bool) -> None:
        """The Private tick changed during a recording."""
        mid = self._current_id
        if mid is not None:
            self.repo.update_meeting(mid, is_private=is_private)

    def _on_recorder_event(self, event: object) -> None:  # recorder thread
        if isinstance(event, RecordingStopped):
            try:
                self._store_result(event.result)
            except Exception:  # noqa: BLE001
                log.exception("storing a finished recording failed (%s)", event.result.meeting_uid)
        elif isinstance(event, RecorderProblem):
            self._recorder_died = event.fatal and event.code == RecorderErrorCode.PROCESS_DIED
        elif isinstance(event, StateChanged) and event.state == RecorderState.IDLE and self._recorder_died:
            self._recorder_died = False
            if self._current_uid is not None:  # nothing could be recovered now: the next start of the app tries again
                self._release_current(self._current_uid)

    def _release_current(self, uid: str) -> None:
        """This recording is over, whatever happens to its result: the next one may start."""
        with self._lock:
            if self._current_uid != uid:
                return
            self._current_id = self._current_uid = None
        try:
            self.queue.set_recording_active(False)
        except Exception:  # noqa: BLE001
            log.exception("queue.set_recording_active failed")

    def retry_saving(self) -> None:
        """Called every few minutes: store and convert the recordings for which that failed."""
        if self._closed or self.backup_running():
            return
        for uid, result in list(self._unstored.items()):
            try:
                self._store_result(result)
            except Exception as e:  # noqa: BLE001
                log.warning("recording %s still cannot be stored: %r", uid, e)
        for meeting_id, (folder, not_before, _wait) in list(self._unconverted.items()):
            if time.monotonic() >= not_before and not any(th.is_alive() for th in self._threads):
                thread = threading.Thread(target=self._finalize, args=(meeting_id, folder), name=f"finalize-{folder.name}", daemon=True)
                self._threads.append(thread)
                thread.start()

    def _store_result(self, result: RecordingResult) -> int:
        """Store a finished recording exactly once, whoever reports it first (stop_meeting or the
        RecordingStopped event of a recording that ended by itself: disk full, time limit, process death)."""
        with self._store_lock:
            uid = result.meeting_uid
            if uid in self._stored:
                return self._stored[uid]
            with self._lock:
                is_current = uid == self._current_uid
                meeting_id = self._current_id if is_current else None
                by_user = self._user_stop if is_current else False
            try:
                if meeting_id is None:
                    row = self.repo.get_meeting_by_uid(uid)
                    meeting_id = row.id if row else self.repo.create_meeting(
                        uid, fmt.default_title(fmt.parse_utc(result.started_at)), result.started_at)
                self.repo.finish_recording(meeting_id, result)
            except Exception:
                first = uid not in self._unstored
                self._unstored[uid] = result
                self._release_current(uid)
                if first:
                    self._emit(MeetingFinalized(meeting_id or 0, False))
                raise
            self._unstored.pop(uid, None)
            self._stored[uid] = meeting_id
            self._release_current(uid)
            title = ""
            try:
                title = self.repo.get_meeting(meeting_id).row.title
            except Exception:  # noqa: BLE001
                pass
            self._emit(MeetingStored(meeting_id, title, result.duration_ms, result.stop_reason, by_user))
            thread = threading.Thread(target=self._finalize, args=(meeting_id, result.folder), name=f"finalize-{uid}", daemon=True)
            self._threads.append(thread)
            thread.start()
            return meeting_id

    def _finalize(self, meeting_id: int, folder: Path) -> bool:
        """Journal -> FLAC, then mark the audio final and queue the transcription. If the conversion
        fails the journal files stay; the meeting keeps status 'saving', and `retry_saving` or the next start tries again."""
        try:
            final = self.audio_ops.finalize_recording(folder)
            self.repo.set_audio_final(meeting_id, final)
        except Exception:  # noqa: BLE001
            log.exception("finalize failed for meeting %d", meeting_id)
            first = meeting_id not in self._unconverted
            wait = SAVE_RETRY_SECONDS if first else self._unconverted[meeting_id][2]
            self._unconverted[meeting_id] = (folder, time.monotonic() + wait, min(wait * 2, SAVE_RETRY_MAX_SECONDS))
            if first:  # told once
                self._emit(MeetingFinalized(meeting_id, False))
            return False
        self._unconverted.pop(meeting_id, None)
        try:
            if self.settings().transcription.auto_transcribe:
                self.queue.enqueue(meeting_id)
        except Exception:  # noqa: BLE001
            log.exception("could not queue the transcription of meeting %d", meeting_id)
        self._emit(MeetingFinalized(meeting_id, True))
        return True

    def wait_background(self, timeout_s: float = 30.0) -> bool:
        """Wait for running FLAC conversions. True when none is left."""
        for thread in list(self._threads):
            thread.join(timeout_s)
        self._threads = [t for t in self._threads if t.is_alive()]
        return not self._threads

    # ---- busy checks
    def is_recording(self) -> bool:
        return self._current_id is not None or self.recorder.state() != RecorderState.IDLE

    def has_running_job(self) -> bool:
        return any(j.state == JobState.RUNNING for j in self.queue.list_jobs(active_only=True))

    def is_busy(self) -> bool:
        """True while a recording, a conversion or a transcription job is running (D-10)."""
        self._threads = [t for t in self._threads if t.is_alive()]
        return self._starting or self.is_recording() or bool(self._threads) or self.backup_running() or self.voices.busy() or self.has_running_job()

    # ---- backup (ST-8)
    def backup_running(self) -> bool:
        return self._backup_thread is not None and self._backup_thread.is_alive()

    def backup_status(self) -> BackupStatus:
        if self._backup_status is None:
            try:
                data = json.loads(self.repo.get_state(BACKUP_STATE_KEY) or "{}")
                self._backup_status = BackupStatus(last=str(data.get("last") or ""), folder=str(data.get("folder") or ""),
                                                   error=str(data.get("error") or ""))
            except Exception:  # noqa: BLE001
                log.exception("the time of the last backup could not be read")
                self._backup_status = BackupStatus()
        return self._backup_status

    def backup_if_due(self) -> bool:
        """Called at the start and every hour. True when a backup was started."""
        s, status = self.settings().storage, self.backup_status()
        if not s.backup_daily or not self.paths.db_file.exists():
            return False
        today = datetime.now().astimezone().date()
        done_today = bool(status.last) and fmt.parse_utc(status.last).date() == today and status.folder == s.backup_folder
        copied_today = (self.paths.home / "backups" / f"meetings-{today.isoformat()}.db").exists()
        if copied_today and (done_today or not s.backup_folder):
            return False
        return self._start_backup("" if done_today else s.backup_folder, automatic=True)

    def backup_now(self) -> bool:
        """The button: everything into the chosen folder. False when it cannot start now."""
        folder = self.settings().storage.backup_folder
        return bool(folder) and self._start_backup(folder, automatic=False)

    def _start_backup(self, folder: str, *, automatic: bool) -> bool:
        with self._lock:
            if self._closed or self._folder_change or self.restart_needed or self.is_recording() or self.backup_running():
                return False
            self._backup_thread = threading.Thread(target=self._run_backup, args=(folder, automatic), name="backup", daemon=True)
            if folder:
                self._backup_status = replace(self.backup_status(), running=True, percent=0)
            self._backup_thread.start()
        return True

    def _run_backup(self, folder: str, automatic: bool) -> None:
        from ..storage import backup

        before = self.backup_status()

        def progress(done: int, total: int) -> None:
            percent = int(done * 100 / total) if total else 0
            if percent != self._backup_status.percent:
                self._backup_status = replace(self._backup_status, percent=percent)
                self._emit(BackupChanged())

        error = None
        self._emit(BackupChanged())
        try:
            try:
                backup.daily_copy(self.paths)
            except backup.BackupError as e:
                log.warning("daily copy of the database: %s", e)
                error = e
            if folder:
                skip = {row.uid for row in self.repo.unfinished_recordings() if row.id not in self._unconverted}
                # A meeting always comes first: the disk belongs to the recorder then.
                backup.run_backup(self.repo, self.paths, Path(folder), skip=skip, on_progress=progress,
                                  should_stop=lambda: self._closed or self._current_id is not None)
                error = None
        except backup.BackupError as e:
            log.warning("backup: %s", e)
            error = e
        except Exception as e:  # noqa: BLE001
            log.exception("backup failed")
            error = backup.BackupError("failed", str(e))
        status = replace(before, running=False, percent=0, error=error.code if error else "", need=error.need if error else 0)
        if folder and error is None:
            status = replace(status, last=utc_now_iso(), folder=folder)
        self._backup_status = status
        try:
            self.repo.set_state(BACKUP_STATE_KEY, json.dumps({"last": status.last, "folder": status.folder, "error": status.error}))
        except Exception:  # noqa: BLE001
            log.exception("the time of the backup could not be stored")
        self._emit(BackupChanged(warn=automatic and self._backup_overdue(status)))

    def _backup_overdue(self, status: BackupStatus) -> bool:
        today = datetime.now().astimezone()
        if status.error in ("", "stopped") or self._backup_warned == today.date().isoformat():
            return False
        if status.last and (today - fmt.parse_utc(status.last)).days < BACKUP_WARN_DAYS:
            return False
        self._backup_warned = today.date().isoformat()
        return True

    # ---- data folder (D-10)
    def folder_has_data(self, folder: Path) -> bool:
        return AppPaths(Path(folder)).db_file.exists()

    def folder_meeting_count(self, folder: Path) -> int:
        """Meetings in another data folder, counted by their audio folders (its database is not opened)."""
        root = AppPaths(Path(folder)).audio_root
        try:
            return sum(1 for year in root.iterdir() if year.is_dir() for m in year.iterdir() if m.is_dir())
        except OSError:
            return 0

    def check_new_folder(self, new: Path, move: bool) -> None:
        """Raise DataFolderBusy / DataFolderError('no_write' | 'no_space') when the change cannot be made."""
        if self.is_busy():
            raise DataFolderBusy()
        new = Path(new)
        try:
            new.mkdir(parents=True, exist_ok=True)
            probe = new / f".mr-write-test-{os.getpid()}"
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
        except OSError as e:
            raise DataFolderError("no_write", str(e), path=str(new)) from None
        if move and not self.folder_has_data(new):
            stats = self.repo.stats()
            need = stats.audio_bytes + stats.db_bytes
            free = shutil.disk_usage(new).free
            if free < need * 1.05 + 50 * 1024 * 1024:
                raise DataFolderError("no_space", "", free=free, need=need)

    def change_data_folder(self, new: Path, move: bool, on_progress: Callable[[int, int], None] | None = None) -> None:
        """Move the meetings to `new`, or start empty there, or (when `new` already holds Meeting
        Recorder data) just use it. Refused with DataFolderBusy while recording or while a job runs.
        After it returns `restart_needed` is True: the app must restart to use the new folder."""
        with self._lock:  # from here on start_meeting refuses, so no recording can land in the old folder
            if self._folder_change:
                raise DataFolderBusy()
            self.check_new_folder(new, move)
            self._folder_change = True
        try:
            self._change_data_folder(Path(new), move, on_progress)
        finally:
            self._folder_change = False

    def _change_data_folder(self, new: Path, move: bool, on_progress: Callable[[int, int], None] | None) -> None:
        old = self.paths.home
        if new.resolve() == old.resolve():
            return
        progress = on_progress or (lambda done, total: None)
        if self.folder_has_data(new):
            write_pointer(new)
        elif move:
            self.queue.shutdown()
            try:
                self.storage_ops.move_home(old, new, progress)
            except Exception as e:  # noqa: BLE001
                log.exception("moving the data folder failed")
                try:
                    self.queue.start()
                except Exception:  # noqa: BLE001
                    log.exception("queue restart failed")
                raise DataFolderError("move_fail", str(e), old_path=str(old)) from None
        else:
            try:
                self.storage_ops.start_empty(new)
            except Exception as e:  # noqa: BLE001
                raise DataFolderError("no_write", str(e), path=str(new)) from None
        self.restart_needed = True

    # ---- settings and their side effects
    def save_settings(self, new: Settings) -> str | None:
        """Save (raises what the store raises on invalid values), then apply: start with Windows, web
        connector process. Returns the connector error code if the web connector could not start."""
        old = self.settings()
        old_http = (old.mcp.http.enabled, old.mcp.http.port, old.mcp.http.allow_remote, old.mcp.http.allow_token_in_url)
        old_autostart = old.general.start_with_windows
        self.settings_store.save(new)
        self._settings = None
        s = self.settings()
        if self._autostart is not None and (s.general.start_with_windows != old_autostart
                                            or s.general.start_with_windows != self._autostart.is_enabled()):
            try:
                self._autostart.set_enabled(s.general.start_with_windows)
            except Exception:  # noqa: BLE001
                log.exception("start with Windows could not be changed")
        new_http = (s.mcp.http.enabled, s.mcp.http.port, s.mcp.http.allow_remote, s.mcp.http.allow_token_in_url)
        return self.apply_http_server(restart=new_http != old_http)

    def apply_http_server(self, restart: bool = False) -> str | None:
        """Make the web connector process match the settings. Returns None, or the ConnectorError code."""
        try:
            handle = self.connector.http_server()
            if self.settings().mcp.http.enabled:
                self.connector.ensure_http_token()
                if restart and handle.is_running():
                    handle.stop()
                if not handle.is_running():
                    handle.start()
            elif handle.is_running():
                handle.stop()
        except ConnectorError as e:
            log.warning("web connector: %s", e)
            return e.code
        except Exception:  # noqa: BLE001
            log.exception("web connector could not be started or stopped")
            return "start_failed"
        return None

    def new_http_token(self) -> str:
        token = self.connector.new_http_token()
        if self.settings().mcp.http.enabled:
            self.apply_http_server(restart=True)
        return token

    def purge_bin(self) -> int:
        """Remove for good what has been in the recycle bin too long. At start-up and every hour, off the UI thread."""
        if self.is_recording() or self.backup_running():
            return 0  # an hour later is soon enough
        n = self.repo.purge_bin()
        if n:
            log.info("recycle bin: %d old meetings removed", n)
        return n

    def run_retention_now(self) -> int:
        return self.storage_ops.run_retention(self.repo, self.settings())

    # ---- exit
    def shutdown(self) -> None:
        """App exit: a running recording is stopped and saved, conversions are finished, the queue and
        the web connector are stopped."""
        if self._closed:
            return
        if self._current_id is not None:
            try:
                self.stop_meeting()
            except Exception:  # noqa: BLE001
                log.exception("stopping the recording at exit failed")
        self._closed = True
        self.voices.close()
        if self._backup_thread is not None:
            self._backup_thread.join(20.0)  # it stops at the next megabyte
        self.wait_background(60.0)  # the conversion also queues the job, which then runs at the next start
        for step in (self._unsub_recorder, self._unsub_settings, self.recorder.close, self.queue.shutdown, self._stop_http):
            try:
                step()
            except Exception:  # noqa: BLE001
                log.exception("shutdown step failed")

    def _stop_http(self) -> None:
        handle = self.connector.http_server()
        if handle.is_running():
            handle.stop()


def _uid_to_iso(uid: str) -> str:
    """'20261225-073012-a1b2c3' (local time) -> UTC ISO, '' if the name is not a uid."""
    try:
        local = datetime.strptime(uid[:15], "%Y%m%d-%H%M%S").astimezone()
    except ValueError:
        return ""
    from datetime import UTC

    return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
