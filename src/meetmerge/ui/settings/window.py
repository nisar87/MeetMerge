"""The settings page (UI-SPEC 3.6): page list on the left, pages on the right, Save and Cancel at
the bottom. One instance, embedded in the main window (it can also stand alone). Leaving it with
unsaved changes asks first. OWNER: D.
"""
from __future__ import annotations

import copy
import logging
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from ...app import bridge
from ...contracts.settings import Settings
from .. import dialogs, icons, theme
from ..context import UiContext
from ..texts import t
from ..widgets import Banner, button, divider, label
from .about import AboutPage
from .assistants import AssistantsPage
from .audio import AudioPage
from .base import SettingsPage, get_key
from .general import GeneralPage
from .storage import StoragePage
from .templates import TemplatesPage
from .transcription import TranscriptionPage

log = logging.getLogger("meetmerge.ui.settings")
PAGES = (GeneralPage, AudioPage, TranscriptionPage, AssistantsPage, TemplatesPage, StoragePage, AboutPage)


class SettingsWindow(QDialog):
    left = Signal()  # closed by Cancel or Escape

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._dirty = False
        self._saving = False
        self._loaded = Settings()
        self.setWindowTitle(t("SET_TITLE"))
        self.setModal(False)
        self.resize(1020, 700)
        self.setMinimumSize(1000, 520)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.load_banner = Banner("warn", t("SET_LOAD_PROBLEM"), closable=True)
        self.load_banner.hide()
        root.addWidget(self.load_banner)
        self.title_label = label(t("SET_TITLE"), "page")
        self.title_label.setContentsMargins(12, 20, 12, 0)
        self.title_label.hide()
        root.addWidget(self.title_label)
        middle = QHBoxLayout()
        middle.setContentsMargins(12, 12, 0, 0)
        middle.setSpacing(0)
        self.page_list = QListWidget()
        self.page_list.setFixedWidth(190)
        self.page_list.setAccessibleName(t("SET_TITLE"))
        middle.addWidget(self.page_list)
        self.stack = QStackedWidget()
        middle.addWidget(self.stack, 1)
        root.addLayout(middle, 1)
        self.pages: list[SettingsPage] = []
        for cls in PAGES:
            page = cls(ctx, self)
            page.changed.connect(self._on_changed)
            self.pages.append(page)
            self.page_list.addItem(QListWidgetItem(t(page.title_key)))
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            page.setProperty("role", "surface")
            page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            scroll.setWidget(page)
            self.stack.addWidget(scroll)
        self.page_list.currentRowChanged.connect(self.stack.setCurrentIndex)
        root.addWidget(divider())
        bottom = QHBoxLayout()
        bottom.setContentsMargins(16, 10, 16, 10)
        bottom.setSpacing(8)
        self.status_label = label("")
        self.status_label.setWordWrap(True)
        bottom.addWidget(self.status_label, 1)
        self.cancel_button = button(t("SET_BTN_CANCEL"))
        self.cancel_button.clicked.connect(self.close)
        self.save_button = button(t("SET_BTN_SAVE"), "primary")
        self.save_button.setToolTip("Ctrl+S")
        self.save_button.clicked.connect(lambda: self.save())
        self.save_button.setEnabled(False)
        self.save_button.setAutoDefault(False)
        self.cancel_button.setAutoDefault(False)
        bottom.addWidget(self.cancel_button)
        bottom.addWidget(self.save_button)
        root.addLayout(bottom)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=lambda: self.save(),
                  context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.setInterval(3000)
        self._status_timer.timeout.connect(self._show_dirty_text)
        ctx.recorder.changed.connect(self._on_recorder)
        self.page_list.setCurrentRow(0)
        self.reload()
        self._on_recorder()

    def embed(self) -> None:
        """Become a page of the main window."""
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setMinimumSize(0, 0)
        self.title_label.show()
        self.page_list.setFixedWidth(170)

    def confirm_leave(self) -> bool:
        """True when nothing is lost: no changes, or the user agreed to drop them."""
        if not self._dirty:
            return True
        if not dialogs.ask_text("SET_DISCARD_CONFIRM", self.window(), t("SET_TITLE")):
            return False
        self.reload()
        return True

    # ---- state
    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def page(self, page_id: str) -> SettingsPage:
        return next(p for p in self.pages if p.page_id == page_id)

    def open_page(self, page_id: str) -> None:
        for i, p in enumerate(self.pages):
            if p.page_id == page_id:
                self.page_list.setCurrentRow(i)

    def bound_keys(self) -> set[str]:
        return set().union(*(p.bound_keys() for p in self.pages))

    def settings_value(self, key: str) -> Any:
        return get_key(self._loaded, key)

    def reload(self) -> None:
        """Show what is saved now; unsaved changes are dropped."""
        self._loaded = copy.deepcopy(self._ctx.services.settings())
        for p in self.pages:
            p.load(self._loaded)
        self._set_dirty(False)
        self._mark_pages(None)
        try:
            problem = self._ctx.services.settings_store.last_load_problem()
        except Exception:  # noqa: BLE001
            problem = None
        self.load_banner.setVisible(bool(problem))

    def _on_changed(self) -> None:
        self._set_dirty(True)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self.save_button.setEnabled(dirty and not self._saving)
        if dirty or not self._status_timer.isActive():
            self._status_timer.stop()
            self._show_dirty_text()

    def _show_dirty_text(self) -> None:
        self._status(t("SET_UNSAVED") if self._dirty else "", "normal")

    def _status(self, text: str, kind: str) -> None:
        self.status_label.setText(text)
        colour = {"error": "err.text", "ok": "ok.text"}.get(kind)
        self.status_label.setStyleSheet(f"color: {theme.tok(colour)};" if colour else "")

    def status_text(self) -> str:
        return self.status_label.text()

    def _mark_pages(self, bad: SettingsPage | None) -> None:
        for i, p in enumerate(self.pages):
            self.page_list.item(i).setIcon(icons.icon("circle-alert", "rec") if p is bad else QIcon())

    def _on_recorder(self) -> None:
        active = self._ctx.recorder.is_active
        for p in self.pages:
            p.set_recording(active)

    # ---- save
    def save(self, then: Any = None) -> bool:
        """Check, ask what must be asked, write. True when the save was started (it ends off the UI thread)."""
        if self._saving:
            return False
        for i, p in enumerate(self.pages):
            widget = p.validate()
            if widget is not None:
                self._mark_pages(p)
                self.page_list.setCurrentRow(i)
                self._status_timer.stop()
                self._status(t("SET_FIX_ERRORS"), "error")
                widget.setFocus()
                return False
        self._mark_pages(None)
        old = copy.deepcopy(self._ctx.services.settings())
        new = copy.deepcopy(old)
        for p in self.pages:
            p.store(new)
        for p in self.pages:
            if not p.confirm_save(old, new):
                return False
        self._saving = True
        self.save_button.setEnabled(False)

        def done(http_error: str | None) -> None:
            self._saving = False
            for p in self.pages:
                p.apply(old, new)
            self.reload()
            self._ctx.settings_saved.emit()
            self._ctx.refresh_devices()
            if http_error:
                self._status(t("AI_HTTP_START_FAIL"), "error")
            else:
                self._status(t("SET_SAVED"), "ok")
                self._status_timer.start()
            if then is not None:
                then()

        def failed(error: BaseException) -> None:
            self._saving = False
            log.warning("settings not saved: %r", error)
            self.save_button.setEnabled(self._dirty)
            self._status_timer.stop()
            self._status(t("SET_SAVE_ERR") if isinstance(error, OSError) else t("SET_FIX_ERRORS"), "error")

        bridge.run_async(lambda: self._ctx.services.save_settings(new), done, failed)
        return True

    def save_before_test(self, row: Any) -> bool:
        """A Test button was pressed. The engines read the saved settings, so unsaved changes are
        saved first and the test starts when that is done."""
        if not self._dirty:
            return True
        self.save(then=row.start)
        return False

    # ---- close
    def has_changes(self) -> bool:
        return self._dirty

    def reject(self) -> None:
        self.close()

    def closeEvent(self, event) -> None:
        if not self.confirm_leave():
            event.ignore()
            return
        self.reload()
        event.accept()
        self.left.emit()

    def showEvent(self, event) -> None:
        if not self._dirty:
            self.reload()
        super().showEvent(event)
