"""Settings, Storage: the data folder and how to change it, how long audio is kept, the low-disk
warning (UI-SPEC 3.6.6 and 3.17). OWNER: D.
"""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QDialog, QDoubleSpinBox, QFileDialog, QLineEdit, QRadioButton, QSpinBox, QVBoxLayout, QWidget

from ...app import bridge
from ...app.services import DataFolderBusy, DataFolderError
from ...contracts.settings import Settings
from .. import dialogs, fmt
from ..texts import t
from ..widgets import button, label
from .base import SettingsPage, field_row, inline_row

log = logging.getLogger("meetmerge.ui.settings")


def choose_folder(parent: QWidget | None, start: str) -> str:
    """The folder dialog of 'Change…'. A separate function so tests can replace it."""
    return QFileDialog.getExistingDirectory(parent, t("FOLDER_TITLE"), start)


def folder_error_text(error: BaseException, new: Path, old: Path) -> str:
    if isinstance(error, DataFolderBusy):
        return t("FOLDER_BUSY")
    if isinstance(error, DataFolderError):
        if error.code == "no_space":
            return t("FOLDER_NO_SPACE", free=fmt.size(error.info.get("free", 0)), size=fmt.size(error.info.get("need", 0)))
        if error.code == "no_write":
            return t("FOLDER_NO_WRITE", path=str(error.info.get("path", new)))
        return t("FOLDER_MOVE_FAIL", old_path=str(error.info.get("old_path", old)))
    return t("FOLDER_MOVE_FAIL", old_path=str(old))


class StoragePage(SettingsPage):
    page_id = "storage"
    title_key = "SET_PAGE_STORAGE"
    _progress = Signal(int, int)

    def __init__(self, ctx, window=None) -> None:
        super().__init__(ctx, window)
        self._retention_count = 0
        self.folder_edit = QLineEdit(str(ctx.paths.home))
        self.folder_edit.setCursorPosition(0)
        self.folder_edit.setToolTip(str(ctx.paths.home))
        self.folder_edit.setReadOnly(True)
        self.folder_edit.setMinimumWidth(300)
        self.change_button = button(t("STO_BTN_CHANGE"))
        self.change_button.clicked.connect(self.change_folder)
        self.lock_while_recording(self.change_button)
        self.open_button = button(t("STO_BTN_OPEN"), icon_name="folder-open")
        self.open_button.clicked.connect(lambda: dialogs.open_folder(ctx.paths.home))
        self.usage = label("", "hint", wrap=True)
        self.form.addLayout(field_row(t("STO_FOLDER_LBL"), self.folder_edit, t("STO_FOLDER_HINT"),
                                      extra=[self.change_button, self.open_button], below=[self.usage]))

        self.forever = QRadioButton(t("STO_KEEP_FOREVER"))
        self.after_days = QRadioButton()
        self.after_days.setAccessibleName(t("STO_KEEP_DAYS", n="").replace("  ", " "))
        group = QButtonGroup(self)
        group.addButton(self.forever)
        group.addButton(self.after_days)
        self.days = QSpinBox()
        self.days.setRange(1, 3650)
        self.days.setValue(90)
        self.days.setAccessibleName(t("STO_KEEP_LBL"))
        self.days.valueChanged.connect(lambda _v: self.after_days.setChecked(True) if not self._loading else None)
        days_row = inline_row("STO_KEEP_DAYS", {"n": self.days})
        days_row.insertWidget(0, self.after_days)
        keep = QVBoxLayout()
        keep.setSpacing(4)
        keep.addWidget(self.forever)
        keep.addLayout(days_row)
        keep.addWidget(label(t("STO_KEEP_HINT"), "hint"))
        holder = QWidget()
        keep.setContentsMargins(0, 0, 0, 0)
        holder.setLayout(keep)
        self.form.addSpacing(12)
        self.form.addLayout(field_row(t("STO_KEEP_LBL"), None, below=[holder]))
        self.bind("storage.retention_days", lambda: self.days.value() if self.after_days.isChecked() else 0, self._set_retention,
                  self.forever.toggled)
        self.days.valueChanged.connect(self.touch)

        self.form.addSpacing(12)
        self.form.addWidget(label(t("STO_DISK_HEAD"), "subtitle"))
        self.warn_gb = QDoubleSpinBox()
        self.warn_gb.setRange(0.5, 100.0)
        self.warn_gb.setDecimals(1)
        self.warn_gb.setSingleStep(0.5)
        self.warn_gb.setAccessibleName(t("STO_DISK_HEAD"))
        self.bind_spin("storage.disk_warn_gb", self.warn_gb)
        self.form.addLayout(inline_row("STO_DISK_WARN", {"n": self.warn_gb}))
        self.stop_label = label("", "hint", wrap=True)
        self.form.addWidget(self.stop_label)
        # Room for later: Backup (ST-8).
        self.form.addStretch(1)
        self._progress_dialog: dialogs.ProgressDialog | None = None
        self._progress.connect(self._on_progress)

    def _set_retention(self, days: int) -> None:
        (self.after_days if days else self.forever).setChecked(True)
        if days:
            self.days.setValue(int(days))

    def after_load(self, settings: Settings) -> None:
        self.stop_label.setText(t("STO_DISK_STOP", limit=fmt.size(settings.storage.disk_stop_mb * 1024 * 1024)))
        self.refresh_usage()

    def refresh_usage(self) -> None:
        def done(stats) -> None:
            self.usage.setText(t("STO_FOLDER_USAGE", size=fmt.size(stats.audio_bytes + stats.db_bytes), n=stats.meeting_count,
                                 free=fmt.size(stats.free_bytes)))

        bridge.run_async(self.ctx.repo.stats, done, lambda e: log.info("stats failed: %r", e))

    def showEvent(self, event) -> None:
        self.refresh_usage()
        super().showEvent(event)

    # ---- retention (REC-13): ask on Save, then delete the old audio
    def confirm_save(self, old: Settings, new: Settings) -> bool:
        self._retention_count = 0
        days = new.storage.retention_days
        if not days or days == old.storage.retention_days:
            return True
        try:
            count = len(self.ctx.repo.meetings_for_retention(days))
        except Exception as e:  # noqa: BLE001
            log.warning("retention count failed: %r", e)
            count = 0
        if count == 0:
            return True
        self._retention_count = count
        return dialogs.ask_text("STO_RETENTION_CONFIRM", self.window(), t("STO_RETENTION_TITLE"), danger=True, n=days, count=count)

    def apply(self, old: Settings, new: Settings) -> None:
        if new.storage.retention_days and new.storage.retention_days != old.storage.retention_days:
            bridge.run_async(self.ctx.services.run_retention_now, lambda _n: (self.ctx.changed(), self.refresh_usage()),
                             lambda e: log.warning("retention failed: %r", e))

    # ---- change the data folder (3.17, D-10)
    def change_folder(self) -> bool:
        services = self.ctx.services
        parent = self.window()
        if services.is_busy():
            dialogs.tell(parent, t("FOLDER_TITLE"), t("FOLDER_BUSY"), "triangle-alert")
            return False
        picked = choose_folder(parent, str(self.ctx.paths.home.parent))
        if not picked:
            return False
        new, old = Path(picked), self.ctx.paths.home
        if new.resolve() == old.resolve():
            return False
        has_data = services.folder_has_data(new)
        try:
            stats = self.ctx.repo.stats()
            count, used = stats.meeting_count, stats.audio_bytes + stats.db_bytes
        except Exception:  # noqa: BLE001
            count, used = 0, 0
        dlg = dialogs.ChangeFolderDialog(parent, new, count, used, has_data, services.folder_meeting_count(new) if has_data else 0)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        move = dlg.move
        try:
            services.check_new_folder(new, move)
        except (DataFolderBusy, DataFolderError) as e:
            dialogs.tell(parent, t("FOLDER_TITLE"), folder_error_text(e, new, old), "triangle-alert")
            return False
        if move:
            self._progress_dialog = dialogs.ProgressDialog(parent, "FOLDER_MOVING")
            self._progress_dialog.show()

        def finish() -> None:
            if self._progress_dialog is not None:
                self._progress_dialog.hide()
                self._progress_dialog.deleteLater()
                self._progress_dialog = None

        def done(_r) -> None:
            finish()
            self.ctx.restart_requested.emit()

        def failed(error: BaseException) -> None:
            finish()
            log.warning("data folder change failed: %r", error)
            dialogs.tell(parent, t("FOLDER_TITLE"), folder_error_text(error, new, old), "triangle-alert")

        bridge.run_async(lambda: services.change_data_folder(new, move, self._progress.emit), done, failed)
        return True

    def _on_progress(self, done: int, total: int) -> None:
        if self._progress_dialog is not None:
            self._progress_dialog.set_progress(done, total)
