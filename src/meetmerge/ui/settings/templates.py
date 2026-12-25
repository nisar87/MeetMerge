"""Settings, Summary templates (UI-SPEC 3.6.5). The templates are rows in the database; the changes
made here are written when the user presses Save, like every other page. OWNER: D.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QVBoxLayout, QWidget

from ...contracts.settings import Settings
from .. import dialogs, icons
from ..texts import t
from ..widgets import button, label
from .base import SettingsPage

log = logging.getLogger("meetmerge.ui.settings")


@dataclass
class _Draft:
    slug: str
    name: str
    description: str
    body: str
    is_builtin: bool
    is_new: bool = False


def make_slug(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "template"
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


class TemplatesPage(SettingsPage):
    page_id = "templates"
    title_key = "SET_PAGE_TPL"

    def __init__(self, ctx, window=None) -> None:
        super().__init__(ctx, window)
        self._drafts: list[_Draft] = []
        self._saved: dict[str, tuple[str, str, str]] = {}
        self._deleted: list[str] = []
        self._default = "default"
        self._current: _Draft | None = None
        self._showing = False
        self.form.addWidget(label(t("TPL_INTRO"), wrap=True))
        row = QHBoxLayout()
        row.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(8)
        self.list = QListWidget()
        self.list.setFixedWidth(230)
        self.list.setAccessibleName(t("SET_PAGE_TPL"))
        self.list.currentRowChanged.connect(self._on_row)
        left.addWidget(self.list, 1)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.new_button = button(t("TPL_BTN_NEW"), icon_name="plus")
        self.copy_button = button(t("TPL_BTN_COPY"))
        self.delete_button = button(t("TPL_BTN_DELETE"), "danger")
        self.new_button.clicked.connect(self.add_new)
        self.copy_button.clicked.connect(self.add_copy)
        self.delete_button.clicked.connect(self.delete_current)
        for b in (self.new_button, self.copy_button, self.delete_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        left.addLayout(buttons)
        row.addLayout(left)
        right = QVBoxLayout()
        right.setSpacing(6)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_label = label(t("TPL_NAME_LBL"))
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(80)
        name_label.setBuddy(self.name_edit)
        self.name_edit.textEdited.connect(self._on_edited)
        name_row.addWidget(name_label)
        name_row.addWidget(self.name_edit, 1)
        right.addLayout(name_row)
        right.addWidget(self.error_label(self.name_edit))
        self.body_edit = QPlainTextEdit()
        self.body_edit.setProperty("role", "mono")
        self.body_edit.setMinimumHeight(260)
        self.body_edit.setAccessibleName(t("SET_PAGE_TPL"))
        self.body_edit.textChanged.connect(self._on_edited)
        right.addWidget(self.body_edit, 1)
        right.addWidget(self.error_label(self.body_edit))
        right.addWidget(label(t("TPL_TEXT_HINT"), "hint", wrap=True))
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.default_button = button(t("TPL_BTN_DEFAULT"), icon_name="star")
        self.default_button.clicked.connect(self.make_default)
        self.restore_button = button(t("TPL_BTN_RESTORE"), "link")
        self.restore_button.clicked.connect(self.restore_original)
        actions.addWidget(self.default_button)
        actions.addWidget(self.restore_button)
        actions.addStretch(1)
        right.addLayout(actions)
        row.addLayout(right, 1)
        self.form.addLayout(row, 1)
        self.bind("copy_ai.default_template_slug", lambda: self._default, self._set_default)

    # ---- data
    def _set_default(self, slug: str) -> None:
        self._default = slug

    def after_load(self, settings: Settings) -> None:
        try:
            rows = self.ctx.repo.list_templates()
        except Exception as e:  # noqa: BLE001
            log.warning("templates could not be read: %r", e)
            rows = []
        keep = self._current.slug if self._current else None
        self._drafts = [_Draft(r.slug, r.name, r.description, r.body, r.is_builtin) for r in rows]
        self._saved = {r.slug: (r.name, r.description, r.body) for r in rows}
        self._deleted = []
        slugs = {d.slug for d in self._drafts}
        if self._default not in slugs:
            self._default = next((r.slug for r in rows if r.is_default), rows[0].slug if rows else "default")
        self._current = None
        self._fill_list(keep if keep in slugs else self._default)

    def _fill_list(self, select: str | None = None) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for d in self._drafts:
            is_default = d.slug == self._default
            item = QListWidgetItem(d.name)
            item.setData(Qt.ItemDataRole.UserRole, d.slug)
            if is_default:
                item.setIcon(icons.icon("star", "accent"))
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{d.name} {t('TPL_DEFAULT_MARK')}" if is_default else d.name)
            self.list.addItem(item)
        self.list.blockSignals(False)
        index = next((i for i, d in enumerate(self._drafts) if d.slug == select), 0 if self._drafts else -1)
        self.list.setCurrentRow(index)
        self._on_row(index)

    def _on_row(self, index: int) -> None:
        self._current = self._drafts[index] if 0 <= index < len(self._drafts) else None
        d = self._current
        self._showing = True
        self.name_edit.setText(d.name if d else "")
        self.body_edit.setPlainText(d.body if d else "")
        self._showing = False
        for w in (self.name_edit, self.body_edit, self.copy_button):
            w.setEnabled(d is not None)
        self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        d = self._current
        is_default = d is not None and d.slug == self._default
        can_delete = d is not None and not d.is_builtin and not is_default
        self.delete_button.setEnabled(can_delete)
        self.delete_button.setToolTip("" if can_delete or d is None else t("TPL_BUILTIN_TIP") if d.is_builtin else t("TPL_DEFAULT_TIP"))
        self.default_button.setEnabled(d is not None and not is_default)
        self.restore_button.setVisible(d is not None and d.is_builtin)

    def _on_edited(self, *_a) -> None:
        d = self._current
        if d is None or self._showing or self._loading:
            return
        d.name = self.name_edit.text().strip()
        d.body = self.body_edit.toPlainText()
        item = self.list.currentItem()
        if item is not None and item.text() != d.name:
            item.setText(d.name)
        self.touch()

    def _taken(self) -> set[str]:
        return {d.slug for d in self._drafts} | set(self._saved) | set(self._deleted)

    # ---- buttons
    def add_new(self) -> None:
        start = next((d.body for d in self._drafts if d.is_builtin), "")  # the built-in structure as a start
        self._add(t("TPL_NEW_NAME"), start, "")

    def add_copy(self) -> None:
        if self._current is not None:
            self._add(t("TPL_COPY_NAME", name=self._current.name), self._current.body, self._current.description)

    def _add(self, name: str, body: str, description: str) -> None:
        names = {d.name for d in self._drafts}
        base, n = name, 2
        while name in names:
            name, n = f"{base} {n}", n + 1
        draft = _Draft(make_slug(name, self._taken()), name, description, body, False, is_new=True)
        self._drafts.append(draft)
        self._fill_list(draft.slug)
        self.touch()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def delete_current(self) -> None:
        d = self._current
        if d is None or d.is_builtin or d.slug == self._default:
            return
        if not dialogs.ask_text("TPL_DELETE_CONFIRM", self.window(), t("TPL_DELETE_TITLE"), danger=True, name=d.name):
            return
        self._drafts.remove(d)
        if not d.is_new:
            self._deleted.append(d.slug)
        self._fill_list(self._default)
        self.touch()

    def make_default(self) -> None:
        if self._current is None:
            return
        self._default = self._current.slug
        self._fill_list(self._current.slug)
        self.touch()

    def restore_original(self) -> None:
        d = self._current
        if d is None or not d.is_builtin:
            return
        if not dialogs.ask_text("TPL_RESTORE_CONFIRM", self.window(), t("TPL_RESTORE_TITLE")):
            return
        original = self._original_body(d.slug)
        if original is None:
            self.ctx.message.emit(t("ERR_DB_LOCKED"))
            return
        self.body_edit.setPlainText(original)

    def _original_body(self, slug: str) -> str | None:
        """The repository can only reset ALL built-in templates, so: remember them, reset, read the
        original text, and put the stored texts back. Nothing changes in the database until Save."""
        repo = self.ctx.repo
        try:
            before = [r for r in repo.list_templates() if r.is_builtin]
            repo.reset_builtin_templates()
            original = repo.get_template(slug).body
            for r in before:
                repo.save_template(r.slug, r.name, r.description, r.body, is_default=r.is_default)
            return original
        except Exception as e:  # noqa: BLE001
            log.warning("original template text could not be read: %r", e)
            return None

    # ---- page hooks
    def has_other_changes(self) -> bool:
        return bool(self._deleted) or any(d.is_new or self._saved.get(d.slug) != (d.name, d.description, d.body) for d in self._drafts)

    def validate(self) -> QWidget | None:
        self.clear_errors()
        names: dict[str, _Draft] = {}
        for i, d in enumerate(self._drafts):
            problem = None
            widget: QWidget = self.name_edit
            if not d.name.strip():
                problem = t("TPL_NAME_EMPTY")
            elif d.name.strip().lower() in names:
                problem = t("TPL_NAME_USED")
            elif not d.body.strip():
                problem, widget = t("TPL_TEXT_EMPTY"), self.body_edit
            names.setdefault(d.name.strip().lower(), d)
            if problem:
                self.list.setCurrentRow(i)
                self.set_error(widget, problem)
                return widget
        return None

    def apply(self, old: Settings, new: Settings) -> None:
        repo = self.ctx.repo
        try:
            for slug in self._deleted:
                repo.delete_template(slug)
            was_default = next((r.slug for r in repo.list_templates() if r.is_default), None)
            for d in self._drafts:
                changed = d.is_new or self._saved.get(d.slug) != (d.name, d.description, d.body)
                default_changed = (d.slug == self._default) != (d.slug == was_default)
                if changed or (default_changed and d.slug == self._default):
                    repo.save_template(d.slug, d.name.strip(), d.description, d.body, is_default=d.slug == self._default)
        except Exception as e:  # noqa: BLE001
            log.warning("templates not saved: %r", e)
            self.ctx.message.emit(t("ERR_DB_LOCKED"))
        self.ctx.changed()
