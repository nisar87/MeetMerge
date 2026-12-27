"""Entry point of the desktop app (`meetmerge`): single-instance check, logging, building the
services, start-up recovery, tray and windows, clean shutdown. OWNER: D.

`build_services` and `Application` are separate from `main` so tests can build the same app on fakes.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import logging
import multiprocessing
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QProcess, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from ..contracts.paths import AppPaths, resolve_home
from ..ui import dialogs, theme
from ..ui.actions import MeetingActions
from ..ui.context import UiContext
from ..ui.jobs_window import JobsWindow
from ..ui.main_window import MainWindow
from ..ui.settings.window import SettingsWindow
from ..ui.texts import t
from ..ui.tray import TrayController, draw_tray_pixmap
from .. import __version__, updates
from . import bridge
from .autostart import Autostart
from .services import AppServices, StartupReport
from .update_model import switch_back

log = logging.getLogger("meetmerge.app")
SAVE_RETRY_MS = 5 * 60 * 1000
SIGN_OUT_MS = 30 * 1000  # longer than Windows needs to end the session
BACKUP_CHECK_MS = 60 * 60 * 1000  # the app stays in the tray for days
STILL_RUNNING_KEY = "ui.still_running_shown"


def build_services(paths: AppPaths, *, autostart=None) -> AppServices:
    """The real services (ARCHITECTURE 4, 'Who calls whom')."""
    from .. import audio, connector, storage, transcription

    paths.ensure()
    store = storage.open_settings_store(paths)
    secrets = storage.open_secret_store(paths)
    repo = storage.open_repository(paths)
    recorder = audio.create_recorder(isolate=store.load().recording.isolate_process)
    queue = transcription.create_job_queue(paths, repo, store)
    service = connector.create_connector_service(paths, repo, store, secrets)
    return AppServices(paths, store, secrets, repo, recorder, queue, service,
                       autostart=autostart if autostart is not None else Autostart())


class Application(QObject):
    """Owns the tray and the windows, and the life of the app."""

    def __init__(self, services: AppServices, *, show_tray: bool = True) -> None:
        super().__init__()
        self.services = services
        self.ctx = UiContext(services, self)
        self.actions = MeetingActions(self.ctx)
        self.window = MainWindow(self.ctx, self.actions)
        self.tray = TrayController(self.ctx, self, show=show_tray)
        self.tray.main_window_visible = self._window_in_front
        self.settings_window: SettingsWindow | None = None
        self.jobs_window: JobsWindow | None = None
        self.first_run: dialogs.FirstRunWindow | None = None
        self.quitting = False
        self.on_exit = lambda: QApplication.instance().quit()  # tests replace it
        self.relaunch = relaunch
        self.release_instance = lambda: None
        ctx = self.ctx
        ctx.show_main.connect(self.show_main)
        ctx.show_settings.connect(self.show_settings)
        ctx.show_jobs.connect(self.show_jobs)
        ctx.quit_requested.connect(self.request_quit)
        ctx.restart_requested.connect(self.restart)
        ctx.updates.went_back.connect(ctx.restart_to_update)  # not when a recording was started meanwhile
        self.window.hidden_by_user.connect(self._on_window_hidden)
        self._backup_timer = QTimer(self)
        self._backup_timer.setInterval(BACKUP_CHECK_MS)
        self._backup_timer.timeout.connect(services.backup_if_due)
        self._backup_timer.timeout.connect(self._purge_bin)
        self._save_timer = QTimer(self)
        self._save_timer.setInterval(SAVE_RETRY_MS)
        self._save_timer.timeout.connect(self._retry_saving)

    # ---- start
    def _window_in_front(self) -> bool:
        """Only then are its banners seen: a window that is open behind the meeting program shows the user nothing."""
        return self.window.isVisible() and not self.window.isMinimized() and self.window.isActiveWindow()

    def start(self, *, first_run: bool, in_tray: bool) -> None:
        self.ctx.refresh_devices()
        # Recovery and conversions can take a while: off the UI thread.
        bridge.run_async(self._startup, self._started, self._startup_failed)
        if first_run:
            self.show_first_run()
        elif not in_tray:
            self.show_main()

    def _retry_saving(self) -> None:
        bridge.run_async(self.services.retry_saving, None, lambda e: log.warning("retry of saving: %r", e))

    def _purge_bin(self) -> None:
        bridge.run_async(self.services.purge_bin, lambda n: self.ctx.changed() if n else None,
                         lambda e: log.warning("recycle bin: %r", e))

    def _startup(self) -> StartupReport:
        self.services.startup()
        return self.services.last_startup

    def _started(self, report: StartupReport) -> None:
        self.ctx.db.start()
        self.ctx.db.notify()
        for meeting_id in report.recovered:
            self._tell_recovered(meeting_id)
        self._backup_timer.start()
        self._save_timer.start()
        self._purge_bin()  # before the backup, which must not copy what is removed now
        self.services.backup_if_due()
        if report.http_error:
            self.ctx.message.emit(t("AI_HTTP_START_FAIL"))
            self.tray.notify(t("AI_HTTP_START_FAIL"), "main", warn=True)
        for failure in report.failures:
            dialog = dialogs.RecoveryFailedDialog(self.window if self.window.isVisible() else None,
                                                  failure.started_at, failure.folder)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.open()

    def _startup_failed(self, error: BaseException) -> None:
        log.error("start-up failed: %r", error)
        self.ctx.db.start()
        self.show_main()
        self.ctx.message.emit(t("ERR_UNEXPECTED"))

    def _tell_recovered(self, meeting_id: int) -> None:
        from ..ui import fmt

        try:
            row = self.services.repo.get_meeting(meeting_id).row
        except Exception:  # noqa: BLE001
            log.exception("recovered meeting %d cannot be read", meeting_id)
            return
        when = fmt.parse_utc(row.started_at)
        self.window.show_recovered(meeting_id, row.started_at)
        self.tray.notify(t("RECOVER_TRAY", date=fmt.day_month(when), time=fmt.hm(when)), meeting_id, warn=True, always=True)

    # ---- windows
    def show_main(self) -> None:
        if self.window.isMinimized():
            self.window.showNormal()
        else:
            self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    def show_settings(self, page_id: str = "") -> None:
        self.show_main()
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self.ctx, self.window)
            self.settings_window.embed()
            self.settings_window.left.connect(self.window.leave_settings)
            self.window.add_page("settings", self.settings_window)
        w = self.settings_window
        self.window.show_page("settings")
        if page_id:
            w.open_page(page_id)

    def show_jobs(self) -> None:
        self.show_main()
        if self.jobs_window is None:
            self.jobs_window = JobsWindow(self.ctx, self.actions)
            self.jobs_window.embed()
            self.window.add_page("jobs", self.jobs_window)
        self.window.show_page("jobs")

    def show_first_run(self) -> None:
        general = self.services.settings().general
        w = dialogs.FirstRunWindow(None, self.ctx.recorder, self.services.paths.home, general.user_name,
                                   general.start_with_windows)
        w.tray_picture.setPixmap(draw_tray_pixmap("idle", 32, dark_taskbar=False))
        w.tone_button.clicked.connect(self._play_test_sound)
        w.finished.connect(lambda _r: self._first_run_done(w))
        self.first_run = w
        w.show()

    def _play_test_sound(self) -> None:
        recorder = self.services.recorder
        device = self.services.settings().recording.system_device_id
        bridge.run_async(lambda: recorder.play_test_tone(device, 2.0), None,
                         lambda e: log.warning("test sound failed: %r", e))

    def _first_run_done(self, w: dialogs.FirstRunWindow) -> None:
        self.first_run = None
        settings = self.services.settings_store.load()
        settings.general.user_name = w.user_name
        settings.general.start_with_windows = w.start_with_windows
        try:
            self.services.save_settings(settings)  # writes the settings file: first run is not shown again
        except Exception:  # noqa: BLE001
            log.exception("first-run choices could not be saved")
            self.ctx.message.emit(t("SET_SAVE_ERR"))
        self.tray.notify(t("FIRST_TRAY_HINT"), "popup", always=True)
        self.show_main()
        if w.open_settings_requested:
            self.show_settings("storage")

    def _on_window_hidden(self) -> None:
        repo = self.services.repo
        try:
            if repo.get_state(STILL_RUNNING_KEY):
                return
            repo.set_state(STILL_RUNNING_KEY, "1")
        except Exception:  # noqa: BLE001
            log.warning("could not store that the still-running hint was shown")
        self.tray.notify(t("TRAY_MSG_STILL_RUNNING"), "main", always=True)

    # ---- quit
    def request_quit(self) -> None:
        if self.quitting:
            return
        if self.ctx.recorder.is_recording or self.ctx.recorder.state == bridge.UI_STARTING:
            parent = self.window if self.window.isVisible() else None
            if not dialogs.confirm_quit(parent, self.ctx.recorder.elapsed_ms):
                return
        self.quit()

    def quit(self, then=None) -> None:
        """Hide everything, stop and save (off the UI thread), then end the process."""
        if self.quitting:
            return
        self._close_ui()

        def done(_result=None) -> None:
            self.close()
            if then is not None:
                then()
            self.on_exit()

        def failed(error: BaseException) -> None:
            log.error("shutdown failed: %r", error)
            done()

        bridge.run_async(self.services.shutdown, done, failed)

    def restart(self) -> None:
        """After the data folder changed: the app must start again to use it."""

        def again() -> None:
            self.release_instance()
            self.relaunch()

        self.quit(again)

    def end_session(self, manager) -> None:
        """Windows is signing out (UI-SPEC 3.16)."""
        if self.quitting:
            return
        if self.ctx.recorder.is_recording and manager.allowsInteraction():
            keep = not dialogs.confirm_quit(None, self.ctx.recorder.elapsed_ms)
            manager.release()
            if keep:
                manager.cancel()
                return
        self._close_ui()
        self.services.shutdown()  # Windows does not wait: save before returning
        self.close()
        # Another program can still stop the sign-out. Then this process, which has closed everything, must be replaced.
        self._sign_out_timer = QTimer(self)
        self._sign_out_timer.setSingleShot(True)
        self._sign_out_timer.timeout.connect(self._sign_out_was_cancelled)
        self._sign_out_timer.start(SIGN_OUT_MS)

    def _sign_out_was_cancelled(self) -> None:
        log.info("Windows did not sign out: starting again")
        self.release_instance()
        self.relaunch()
        self.on_exit()

    def _close_ui(self) -> None:
        self.quitting = True
        running, waiting, _attention = self.ctx.job_counts()
        if running + waiting:
            self.tray.notify(t("QUIT_JOBS_NOTE", n=running + waiting), "main", always=True)
        self.window.page.save_notes()
        self.window.page.transcript.commit_edit()
        self.window.page.player.stop()
        for w in (self.first_run, self.settings_window, self.jobs_window):
            if w is not None:
                w.hide()
        self.window.really_close = True
        self.window.hide()
        self.tray.popup.hide()

    def close(self) -> None:
        self._backup_timer.stop()
        self._save_timer.stop()
        self.ctx.close()
        self.tray.close()


def relaunch() -> None:
    install = updates.find_install()
    if install is not None:
        QProcess.startDetached(str(install.current / "Scripts" / updates.install.GUI_EXE), [])  # the version in use now
    else:
        QProcess.startDetached(sys.executable, ["-m", "meetmerge.app"])


def start_failed(paths: AppPaths) -> bool:
    """Tell the user, and offer the version before this one. True when that version is now in use."""
    box = QMessageBox(QMessageBox.Icon.Critical, t("APP_NAME"), t("ERR_DB", path=str(paths.home)), QMessageBox.StandardButton.Close)
    install = updates.find_install()
    version = install.previous(__version__) if install is not None else None
    back = None
    if version is not None:
        box.setInformativeText(t("UPD_START_FAILED", version=version))
        back = box.addButton(t("UPD_BTN_BACK", version=version), QMessageBox.ButtonRole.AcceptRole)
    box.exec()
    if back is None or box.clickedButton() is not back:
        return False
    from .. import storage

    repo = None
    try:
        repo = storage.open_repository(paths)
    except Exception as e:  # noqa: BLE001 - perhaps the very reason why the app did not start
        log.warning("the recycle bin could not be read: %r", e)
    try:
        switch_back(install, version, repo)
        return True
    except Exception as e:  # noqa: BLE001
        log.exception("going back to %s failed", version)
        QMessageBox.critical(None, t("APP_NAME"), t("UPD_ERR_TOO_OLD" if getattr(e, "code", "") == "too_old" else "UPD_ERR_BACK"))
        return False
    finally:
        if repo is not None:
            repo.close()


def start_updates(application: Application) -> None:
    """Look for a new version, now and later, if the user allows it, and remove old versions."""
    model, install = application.ctx.updates, updates.find_install()
    model.install_ = install
    if install is not None:
        bridge.run_async(install.clean_up, None, lambda e: log.warning("old versions not removed: %r", e))
    apply = lambda: model.set_automatic(application.services.settings().general.check_updates)  # noqa: E731
    application.ctx.settings_saved.connect(apply)
    apply()


class SingleInstance(QObject):
    """One app per data folder. A second start asks the first one to show its window."""

    def __init__(self, paths: AppPaths) -> None:
        super().__init__()
        key = hashlib.sha1(str(paths.home).lower().encode("utf-8")).hexdigest()[:16]
        self.name = f"MeetMerge-{key}"
        paths.ensure()
        self._lock = QLockFile(str(paths.home / "app.lock"))
        self._lock.setStaleLockTime(0)
        self._server: QLocalServer | None = None
        self.on_show = lambda: None

    def acquire(self) -> bool:
        if not self._lock.tryLock(100):
            self._tell_running()
            return False
        QLocalServer.removeServer(self.name)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)
        if not self._server.listen(self.name):
            log.warning("single-instance server: %s", self._server.errorString())
        return True

    def _tell_running(self) -> None:
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if socket.waitForConnected(1000):
            socket.write(b"show")
            socket.waitForBytesWritten(1000)
            socket.disconnectFromServer()

    def _on_connection(self) -> None:
        socket = self._server.nextPendingConnection()
        if socket is not None:
            socket.disconnected.connect(socket.deleteLater)
            self.on_show()

    def release(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        self._lock.unlock()


def _log_unhandled() -> None:
    def hook(kind, value, tb) -> None:
        log.error("unhandled exception", exc_info=(kind, value, tb))

    sys.excepthook = hook
    threading.excepthook = lambda args: log.error(
        "unhandled exception in thread %s", getattr(args.thread, "name", "?"),
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def _set_icon(app: QApplication) -> None:
    """Our own icon in the title bar and the taskbar, not the one of Python."""
    app.setWindowIcon(QIcon(str(Path(theme.__file__).with_name("assets") / "meetmerge.ico")))
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MeetMerge.App")
    except (AttributeError, OSError):
        pass


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(prog="meetmerge", add_help=False)
    parser.add_argument("--tray", action="store_true", help="start in the tray without a window")
    args, rest = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    app = QApplication.instance() or QApplication([sys.argv[0], *rest])
    app.setApplicationName("MeetMerge")
    _set_icon(app)
    app.setQuitOnLastWindowClosed(False)
    theme.apply_theme(app)  # the default (dark) until the settings are read

    paths = AppPaths(resolve_home())
    instance = None
    try:
        instance = SingleInstance(paths)
        if not instance.acquire():
            return 0
        from .. import storage

        storage.setup_logging(paths, "app")
        _log_unhandled()
        first_run = not paths.settings_file.exists()
        services = build_services(paths)
        theme.apply_theme(app, services.settings().general.theme)  # before any window: icons take its colours
        application = Application(services)
    except Exception:  # noqa: BLE001 - without a window the user would see nothing at all
        log.exception("the app could not start")
        back = start_failed(paths)
        if instance is not None:
            instance.release()
        if back:
            relaunch()
        return 1

    application.release_instance = instance.release
    instance.on_show = application.show_main
    app.commitDataRequest.connect(application.end_session, Qt.ConnectionType.DirectConnection)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        args.tray = False  # without a tray the window is the only way in
    application.start(first_run=first_run, in_tray=args.tray)
    start_updates(application)
    try:
        return app.exec()
    finally:
        services.shutdown()  # does nothing when quit() already did it
        instance.release()


if __name__ == "__main__":
    sys.exit(main())
