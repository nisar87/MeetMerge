"""What every settings page shares: the link between a settings key and its control (so a test can
check that every key of the schema has a control), field rows with a label and a hint, and error
texts under a field. OWNER: D.
"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...contracts.settings import Settings
from ..context import UiContext
from ..texts import t
from ..widgets import label, set_invalid

LABEL_W = 200

# Keys of the settings schema that have no control, each with the reason. The schema-coverage test
# fails for any key that is neither bound on a page nor listed here.
NOT_USER_FACING: dict[str, str] = {
    "version": "file format version, written by the store",
    "general.hotkey": "later (REC-11)",
    "general.consent_reminder": "later (REC-12)",
    "transcription.vocabulary": "later (TR-13)",
    "summary.auto_enabled": "later (AI-7)",
    "summary.provider": "later (AI-7)",
    "summary.base_url": "later (AI-7)",
    "summary.model": "later (AI-7)",
    "summary.template_slug": "later (AI-7)",
    "summary.include_private": "later (AI-7)",
    "engine.speech_api.base_url": "later (TR-14)",
    "engine.speech_api.model": "later (TR-14)",
    "recording.sample_rate": "technical; changing it has no use for speech",
    "recording.keepalive_silence": "technical safeguard of the loopback capture",
    "recording.align_tolerance_ms": "technical",
    "recording.flush_seconds": "technical (REC-4 limit)",
    "recording.silence_threshold_db": "technical",
    "recording.isolate_process": "technical (Q-1)",
    "recording.max_hours": "safety stop, not offered in the UI spec",
    "storage.disk_stop_mb": "shown as text on the Storage page, not editable (UI-SPEC 3.6.6)",
    "transcription.max_speakers": "0 = automatic; the UI spec has no control",
    "transcription.auto_transcribe": "always on in version 1; the UI spec has no control",
    "transcription.defer_local_while_recording": "technical (Q-1)",
    "engine.local.cpu_threads": "technical",
    "engine.local.beam_size": "technical",
    "engine.local.vad_filter": "technical",
    "engine.local.word_timestamps": "technical (TR-10)",
    "diarization.segmentation_url": "technical",
    "diarization.embedding_url": "technical",
    "diarization.cluster_threshold": "technical",
    "diarization.min_duration_on": "technical",
    "diarization.min_duration_off": "technical",
    "diarization.threads": "technical",
    "mcp.transcript_page_chars": "technical",
    "copy_ai.large_chars": "technical",
}


def get_key(settings: Settings, key: str) -> Any:
    obj: Any = settings
    for part in key.split("."):
        obj = getattr(obj, part)
    return obj


def set_key(settings: Settings, key: str, value: Any) -> None:
    obj: Any = settings
    parts = key.split(".")
    for part in parts[:-1]:
        obj = getattr(obj, part)
    setattr(obj, parts[-1], value)


def field_row(text: str, widget: QWidget | None, hint: str = "", *, extra: list[QWidget] | None = None,
              below: list[QWidget] | None = None) -> QHBoxLayout:
    """Label on the left; control, hint and error text on the right."""
    row = QHBoxLayout()
    row.setSpacing(12)
    lab = QLabel(text)
    lab.setFixedWidth(LABEL_W)
    lab.setWordWrap(True)
    lab.setMinimumHeight(32)
    if widget is not None:
        lab.setBuddy(widget)
    row.addWidget(lab, 0, Qt.AlignmentFlag.AlignTop)
    right = QVBoxLayout()
    right.setSpacing(4)
    line = QHBoxLayout()
    line.setSpacing(8)
    if widget is not None:
        line.addWidget(widget)
    for w in extra or []:
        line.addWidget(w)
    line.addStretch(1)
    right.addLayout(line)
    if hint:
        right.addWidget(label(hint, "hint", wrap=True))
    for w in below or []:
        right.addWidget(w)
    row.addLayout(right, 1)
    return row


def hinted_check(box: QCheckBox, hint: str) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setSpacing(2)
    lay.addWidget(box)
    h = label(hint, "hint", wrap=True)
    h.setContentsMargins(46 if box.property("switch") else 24, 0, 0, 0)
    lay.addWidget(h)
    return lay


def inline_row(text_key: str, widgets: dict[str, QWidget], **fixed: Any) -> QHBoxLayout:
    """A sentence with controls inside it, e.g. 'Try again [3] times, waiting [30] minutes between tries.'"""
    from ..texts import parts

    row = QHBoxLayout()
    row.setSpacing(6)
    first_label: QLabel | None = None
    for kind, value in parts(text_key):
        if kind == "text":
            if value.strip():
                lab = QLabel(value.strip())
                row.addWidget(lab)
                first_label = first_label or lab
        elif value in widgets:
            row.addWidget(widgets[value])
            if first_label is not None and first_label.buddy() is None:
                first_label.setBuddy(widgets[value])
        else:
            row.addWidget(QLabel(str(fixed.get(value, ""))))
    row.addStretch(1)
    return row


class SettingsPage(QWidget):
    page_id = ""
    title_key = ""
    changed = Signal()

    def __init__(self, ctx: UiContext, window: Any = None) -> None:
        super().__init__()
        self.ctx = ctx
        self.window_ = window
        self._bindings: dict[str, tuple[Callable[[], Any], Callable[[Any], None]]] = {}
        self._errors: list[tuple[QWidget, QLabel]] = []
        self._locked: list[tuple[QWidget, str]] = []
        self._loading = False
        self.form = QVBoxLayout(self)
        self.form.setContentsMargins(24, 20, 24, 24)
        self.form.setSpacing(12)
        self.form.addWidget(label(t(self.title_key), "title"))

    # ---- bindings
    def bind(self, key: str, getter: Callable[[], Any], setter: Callable[[Any], None], signal=None) -> None:
        self._bindings[key] = (getter, setter)
        if signal is not None:
            signal.connect(self.touch)

    def bind_line(self, key: str, edit: QLineEdit) -> QLineEdit:
        self.bind(key, lambda: edit.text().strip(), lambda v: edit.setText(str(v)), edit.textChanged)
        return edit

    def bind_check(self, key: str, box: QCheckBox) -> QCheckBox:
        self.bind(key, box.isChecked, lambda v: box.setChecked(bool(v)), box.toggled)
        return box

    def bind_spin(self, key: str, spin: QSpinBox | QDoubleSpinBox) -> QSpinBox | QDoubleSpinBox:
        self.bind(key, spin.value, spin.setValue, spin.valueChanged)
        return spin

    def bind_combo(self, key: str, combo: QComboBox) -> QComboBox:
        """A combo whose items carry the stored value as item data."""
        def setter(value: Any) -> None:
            i = combo.findData(value)
            if i < 0:
                combo.addItem(str(value), value)
                i = combo.count() - 1
            combo.setCurrentIndex(i)

        self.bind(key, combo.currentData, setter, combo.currentIndexChanged)
        return combo

    def bind_lines(self, key: str, edit: QPlainTextEdit) -> QPlainTextEdit:
        """A list of strings, one per line."""
        self.bind(key, lambda: [x.strip() for x in edit.toPlainText().splitlines() if x.strip()],
                  lambda v: edit.setPlainText("\n".join(v)), edit.textChanged)
        return edit

    def bound_keys(self) -> set[str]:
        return set(self._bindings)

    def touch(self, *_args: Any) -> None:
        if not self._loading:
            self.changed.emit()

    # ---- load and store
    def load(self, settings: Settings) -> None:
        self._loading = True
        try:
            for key, (_get, setter) in self._bindings.items():
                setter(get_key(settings, key))
            self.after_load(settings)
            self.clear_errors()
        finally:
            self._loading = False

    def store(self, settings: Settings) -> None:
        for key, (getter, _set) in self._bindings.items():
            set_key(settings, key, getter())

    def after_load(self, settings: Settings) -> None: ...

    def validate(self) -> QWidget | None:
        """Mark wrong fields; return the first one, or None when the page is right."""
        return None

    def confirm_save(self, old: Settings, new: Settings) -> bool:
        """Questions that belong to Save. False cancels the save."""
        return True

    def apply(self, old: Settings, new: Settings) -> None:
        """After the settings file was written: things a page keeps outside the file."""

    def has_other_changes(self) -> bool:
        return False

    # ---- errors
    def error_label(self, widget: QWidget) -> QLabel:
        lab = label("", "error", wrap=True)
        lab.hide()
        self._errors.append((widget, lab))
        return lab

    def set_error(self, widget: QWidget, text: str | None) -> bool:
        for w, lab in self._errors:
            if w is widget:
                lab.setText(text or "")
                lab.setVisible(bool(text))
        set_invalid(widget, bool(text))
        return bool(text)

    def clear_errors(self) -> None:
        for w, lab in self._errors:
            lab.hide()
            set_invalid(w, False)

    def error_texts(self) -> list[str]:
        return [lab.text() for _w, lab in self._errors if lab.text() and not lab.isHidden()]

    # ---- recording lock
    def lock_while_recording(self, widget: QWidget) -> None:
        self._locked.append((widget, widget.toolTip()))

    def set_recording(self, active: bool) -> None:
        for widget, tip in self._locked:
            widget.setEnabled(not active)
            widget.setToolTip(t("SET_LOCKED_RECORDING") if active else tip)
        self.recording_changed(active)

    def recording_changed(self, active: bool) -> None: ...

    def save_before_test(self, row: Any) -> bool:
        """Test buttons test what is in the form, so unsaved changes are saved first."""
        if self.window_ is None:
            return True
        return self.window_.save_before_test(row)
