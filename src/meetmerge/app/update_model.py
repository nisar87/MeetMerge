"""The state of "is there a new version" for the UI: the sidebar button and Settings > About both read this
one object. The work itself is in `meetmerge.updates` and runs off the UI thread. OWNER: D.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from .. import __version__, updates
from . import bridge

log = logging.getLogger("meetmerge.app.updates")
IDLE, CHECKING, UP_TO_DATE, AVAILABLE, INSTALLING, READY, FAILED = (
    "idle", "checking", "up_to_date", "available", "installing", "ready", "failed")
CHECK_EVERY_MS = 6 * 60 * 60 * 1000  # the app stays in the tray for days


class UpdateModel(QObject):
    changed = Signal()
    _progress = Signal(str, int)  # from the pool thread

    def __init__(self, parent: QObject | None = None, *, version: str = __version__, install: Any = None,
                 fetch: Callable[[], updates.Release | None] = updates.fetch_latest) -> None:
        super().__init__(parent)
        self.version = version
        self.install_ = install  # updates.Install, or None when the app runs from the source code
        self._fetch = fetch
        self.state = IDLE
        self.release: updates.Release | None = None
        self.error = ""
        self.step, self.percent = "", 0
        self._progress.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        self._timer = QTimer(self)
        self._timer.setInterval(CHECK_EVERY_MS)
        self._timer.timeout.connect(lambda: self.check(quiet=True))

    @property
    def can_install(self) -> bool:
        return self.install_ is not None

    def set_automatic(self, on: bool) -> None:
        if on and not self._timer.isActive():
            self._timer.start()
            self.check(quiet=True)
        elif not on:
            self._timer.stop()

    def check(self, *, quiet: bool = False) -> None:
        """`quiet`: the app's own check. When it cannot reach GitHub, nothing is shown."""
        if self.state in (CHECKING, INSTALLING, READY):
            return
        before = self.state, self.error
        self._set(CHECKING)

        def failed(error: BaseException) -> None:
            log.warning("update check failed: %s", error)
            if quiet:
                self._set(*before)
            else:
                self._fail(error)

        bridge.run_async(self._fetch, self._checked, failed)

    def _checked(self, release: updates.Release | None) -> None:
        newer = release is not None and updates.is_newer(release.version, self.version)
        self.release = release if newer else None
        self._set(AVAILABLE if newer else UP_TO_DATE)

    def install(self) -> None:
        if self.release is None or not self.can_install or self.state not in (AVAILABLE, FAILED):
            return
        release, install = self.release, self.install_
        self.step, self.percent = "download", 0
        self._set(INSTALLING)
        bridge.run_async(lambda: install.install(release, self._progress.emit), lambda _r: self._set(READY), self._fail)

    def _on_progress(self, step: str, percent: int) -> None:
        if self.state == INSTALLING:
            self.step, self.percent = step, max(self.percent, percent)
            self.changed.emit()

    def _fail(self, error: BaseException) -> None:
        if not isinstance(error, updates.UpdateError):
            log.error("update failed", exc_info=error)
        self._set(FAILED, getattr(error, "code", "install"))

    def _set(self, state: str, error: str = "") -> None:
        self.state, self.error = state, error
        self.changed.emit()

    def close(self) -> None:
        self._timer.stop()
