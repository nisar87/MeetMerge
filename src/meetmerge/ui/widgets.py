"""Shared widgets (UI-SPEC section 8): buttons by kind, Banner, StatusBadge, CopyField, TestRow, and a
few small helpers. OWNER: D.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..app import bridge
from ..contracts.types import TestResult
from . import icons, theme
from .texts import t

# --------------------------------------------------------------------------- small helpers


def restyle(widget: QWidget) -> None:
    """Apply the stylesheet again after a dynamic property changed."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def set_prop(widget: QWidget, name: str, value) -> None:
    if widget.property(name) != value:
        widget.setProperty(name, value)
        restyle(widget)


def label(text: str = "", role: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    lab = QLabel(text)
    if role:
        lab.setProperty("role", role)
    lab.setWordWrap(wrap)
    if wrap:
        lab.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    if selectable:
        lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


def button(text: str, kind: str = "secondary", icon_name: str | None = None, tip: str = "") -> QPushButton:
    """A text button. kind: primary | record | secondary | quiet | danger | dangerfill | link | chip."""
    btn = QPushButton(text)
    btn.setProperty("kind", kind)
    if icon_name:
        token = {"primary": "accent.on", "record": "rec.on", "dangerfill": "rec.on", "danger": "err.text", "link": "accent"}.get(kind, "text.primary")
        btn.setIcon(icons.icon(icon_name, token))
        btn.setIconSize(QSize(16, 16))
    if tip:
        btn.setToolTip(tip)
    if kind == "link":
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    btn.setAutoDefault(False)
    return btn


def switch(text: str = "") -> QCheckBox:
    """A tick box that turns something on or off, drawn as a switch."""
    box = QCheckBox(text)
    box.setProperty("switch", "true")
    return box


def accent_line(widget: QWidget) -> None:
    """A soft cyan-to-purple line along the top edge of a card (call from paintEvent)."""
    p = QPainter(widget)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    grad = QLinearGradient(0, 0, widget.width(), 0)
    for stop, token, alpha in ((0.0, "accent", 0), (0.3, "accent", 230), (0.7, "accent2", 230), (1.0, "accent2", 0)):
        colour = QColor(theme.tok(token))
        colour.setAlpha(alpha)
        grad.setColorAt(stop, colour)
    p.setPen(QPen(grad, 2))
    p.drawLine(theme.RADIUS_CARD, 1, widget.width() - theme.RADIUS_CARD, 1)
    p.end()


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None, accent: bool = False) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self._accent = accent

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._accent:
            accent_line(self)


def icon_button(icon_name: str, tip: str, token: str = "text.primary", size: int = 32) -> QToolButton:
    """An icon-only button: 32 x 32, with tooltip and accessible name (UI-SPEC 6.3)."""
    btn = QToolButton()
    btn.setProperty("kind", "icon")
    btn.setIcon(icons.icon(icon_name, token))
    btn.setIconSize(QSize(16, 16))
    btn.setFixedSize(size, size)
    btn.setToolTip(tip)
    btn.setAccessibleName(tip)
    return btn


def divider() -> QFrame:
    line = QFrame()
    line.setProperty("role", "divider")
    line.setFixedHeight(1)
    return line


def set_invalid(widget: QWidget, invalid: bool) -> None:
    set_prop(widget, "invalid", "true" if invalid else "false")


def copy_text(text: str) -> None:
    QGuiApplication.clipboard().setText(text)


class ElidedLabel(QLabel):
    """A one-line label that shortens its text in the middle and shows all of it in the tooltip."""

    def __init__(self, text: str = "", mode: Qt.TextElideMode = Qt.TextElideMode.ElideMiddle, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(60)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full = text
        self.setToolTip(text)
        self._elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        return QSize(fm.horizontalAdvance(self._full) + 4, fm.height() + 2)

    def _elide(self) -> None:
        fm = QFontMetrics(self.font())
        super().setText(fm.elidedText(self._full, self._mode, max(20, self.width() - 2)))


class ClickSlider(QSlider):
    """A slider where a click jumps to the clicked place (UI-SPEC 3.4, seek bar)."""

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.maximum() > self.minimum():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self)
            if not handle.contains(event.position().toPoint()):
                x = event.position().x()
                value = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), int(x), max(1, self.width()))
                self.setValue(value)
                self.sliderMoved.emit(value)
        super().mousePressEvent(event)


# --------------------------------------------------------------------------- banner

_BANNER_ICON = {"info": ("info", "accent"), "warn": ("triangle-alert", "warn.icon"), "error": ("circle-alert", "rec"), "ok": ("circle-check", "ok.icon")}


class Banner(QFrame):
    """UI-SPEC 3.7: icon, wrapping text, at most one button, optional close x."""

    clicked = Signal()
    closed = Signal()

    def __init__(self, kind: str, text: str, button_text: str = "", closable: bool = False, key: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind, self.key = kind, key
        self.setProperty("banner", kind)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 8)
        lay.setSpacing(8)
        name, token = _BANNER_ICON[kind]
        ic = QLabel()
        ic.setPixmap(icons.token_pixmap(name, token, 20))
        ic.setFixedSize(20, 20)
        lay.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        self.text_label = label(text, wrap=True)
        self.text_label.setMinimumWidth(120)
        lay.addWidget(self.text_label, 1)
        self.buttons: list[QPushButton] = []
        if button_text:
            self.add_button(button_text, self.clicked.emit)
        self._close = None
        if closable:
            self._close = icon_button("x", t("BTN_CLOSE"), size=28)
            self._close.clicked.connect(self._on_close)
            lay.addWidget(self._close, 0, Qt.AlignmentFlag.AlignTop)
        self.setAccessibleName(text)

    def add_button(self, text: str, slot: Callable[[], None]) -> QPushButton:
        btn = button(text)
        btn.clicked.connect(lambda: slot())
        index = self.layout().count() - (1 if getattr(self, "_close", None) else 0)
        self.layout().insertWidget(index, btn, 0, Qt.AlignmentFlag.AlignTop)
        self.buttons.append(btn)
        return btn

    def text(self) -> str:
        return self.text_label.text()

    def set_text(self, text: str) -> None:
        self.text_label.setText(text)
        self.setAccessibleName(text)

    def _on_close(self) -> None:
        self.hide()
        self.closed.emit()


# --------------------------------------------------------------------------- status badge

_BADGE = {"neutral": ("neutral.bg", "neutral.text"), "info": ("info.bg", "info.text"), "warn": ("warn.bg", "warn.text"),
          "err": ("err.bg", "err.text"), "ok": ("ok.bg", "ok.text")}
BADGE_H = 20


def badge_font(base: QFont) -> QFont:
    f = QFont(base)
    f.setPixelSize(theme.SIZE["caption"])
    f.setWeight(QFont.Weight.Normal)
    return f


def badge_width(base: QFont, text: str) -> int:
    return QFontMetrics(badge_font(base)).horizontalAdvance(text) + 6 + 14 + 4 + 8


def paint_badge(p: QPainter, top_left: QPoint, text: str, icon_name: str, kind: str, base_font: QFont) -> QRect:
    """Draw a status badge (icon + word) and return its rectangle. Used by the widget and by the list delegates."""
    bg, fg = _BADGE[kind]
    w = badge_width(base_font, text)
    rect = QRect(top_left.x(), top_left.y(), w, BADGE_H)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(theme.tok(bg)))
    p.drawRoundedRect(rect, theme.RADIUS_CONTROL, theme.RADIUS_CONTROL)
    icon_colour = theme.tok("rec") if icon_name == "record" else theme.tok(fg)
    p.drawPixmap(rect.x() + 6, rect.y() + 3, icons.pixmap(icon_name, icon_colour, 14))
    p.setPen(QColor(theme.tok(fg)))
    p.setFont(badge_font(base_font))
    p.drawText(rect.adjusted(6 + 14 + 4, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
    p.restore()
    return rect


class StatusBadge(QWidget):
    """Icon + word in the status colours of UI-SPEC 4.2."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text, self._icon, self._kind = "", "clock", "neutral"
        self.setFixedHeight(BADGE_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_status(self, text: str, icon_name: str, kind: str, tooltip: str = "") -> None:
        self._text, self._icon, self._kind = text, icon_name, kind
        self.setAccessibleName(text)
        self.setToolTip(tooltip)
        self.setFixedWidth(badge_width(self.font(), text))
        self.update()

    def set_view(self, view) -> None:
        self.set_status(view.label, view.icon, view.kind, view.tooltip)

    def text(self) -> str:
        return self._text

    def kind(self) -> str:
        return self._kind

    def icon_name(self) -> str:
        return self._icon

    def sizeHint(self) -> QSize:
        return QSize(badge_width(self.font(), self._text), BADGE_H)

    def paintEvent(self, event) -> None:
        if self._text:
            p = QPainter(self)
            paint_badge(p, QPoint(0, 0), self._text, self._icon, self._kind, self.font())
            p.end()


# --------------------------------------------------------------------------- copy field


class CopyField(QFrame):
    """Read-only mono text with a Copy button (commands, config snippets, addresses)."""

    copied = Signal(str)

    def __init__(self, text: str = "", multiline: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        if multiline:
            self.edit = QPlainTextEdit()
            self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        else:
            self.edit = QLineEdit()
        self.edit.setReadOnly(True)
        self.edit.setProperty("role", "mono")
        lay.addWidget(self.edit, 1)
        self.copy_button = button(t("AI_BTN_COPY"), icon_name="copy")
        self.copy_button.clicked.connect(self._copy)
        lay.addWidget(self.copy_button, 0, Qt.AlignmentFlag.AlignTop)
        self._multiline = multiline
        self.set_text(text)

    def set_text(self, text: str) -> None:
        if self._multiline:
            self.edit.setPlainText(text)
            lines = min(8, max(1, text.count("\n") + 1))
            self.edit.setFixedHeight(lines * QFontMetrics(self.edit.font()).lineSpacing() + 30)
        else:
            self.edit.setText(text)
            self.edit.setCursorPosition(0)

    def text(self) -> str:
        return self.edit.toPlainText() if self._multiline else self.edit.text()

    def _copy(self) -> None:
        copy_text(self.text())
        self.copy_button.setText(t("AI_COPIED"))
        self.copied.emit(self.text())


# --------------------------------------------------------------------------- details dialog and test row


class DetailsDialog(QDialog):
    """Read-only technical text with a Copy button (jobs window 'Details', test 'Details')."""

    def __init__(self, details: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(t("JOB_DETAILS_TITLE"))
        self.setMinimumSize(520, 320)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        lay.addWidget(label(t("JOB_DETAILS_INTRO"), wrap=True))
        self.text = QPlainTextEdit(details)
        self.text.setReadOnly(True)
        self.text.setProperty("role", "mono")
        lay.addWidget(self.text, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        copy = button(t("JOB_DETAILS_COPY"), icon_name="copy")
        copy.clicked.connect(lambda: copy_text(self.text.toPlainText()))
        close = button(t("BTN_CLOSE"), "primary")
        close.clicked.connect(self.accept)
        close.setDefault(True)
        row.addWidget(copy)
        row.addWidget(close)
        lay.addLayout(row)


class TestRow(QWidget):
    """UI-SPEC 3.6 'Test buttons': button, busy line with a busy bar and 'Stop test', result lines with
    icon and text, 'Details' link.

    `runner(on_step)` is the blocking test; it runs off the UI thread and returns a TestResult.
    `describe(result)` turns the result into a list of (ok, text) lines.
    `step_text(code)` gives the busy text for a step the runner reports.
    """

    __test__ = False  # not a pytest class
    finished = Signal(object)  # TestResult
    _step = Signal(str)

    def __init__(self, button_text: str, runner: Callable[[Callable[[str], None]], TestResult],
                 describe: Callable[[TestResult], list[tuple[bool, str]]], step_text: Callable[[str], str] | None = None,
                 before: Callable[[], bool] | None = None, intro: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._runner, self._describe, self._step_text, self._before = runner, describe, step_text, before
        self._run_id = 0
        self._details = ""
        self.last_result: TestResult | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        if intro:
            lay.addWidget(label(intro, "hint", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.test_button = button(button_text)
        self.test_button.clicked.connect(self.start)
        self.stop_button = button(t("TEST_STOP"))
        self.stop_button.clicked.connect(self.stop)
        self.stop_button.hide()
        row.addWidget(self.test_button)
        row.addWidget(self.stop_button)
        row.addStretch(1)
        lay.addLayout(row)
        busy = QHBoxLayout()
        busy.setSpacing(8)
        self.busy_label = label(t("TEST_RUNNING"), "caption")
        self.busy_bar = QProgressBar()
        self.busy_bar.setRange(0, 0)
        self.busy_bar.setTextVisible(False)
        self.busy_bar.setFixedWidth(160)
        busy.addWidget(self.busy_label)
        busy.addWidget(self.busy_bar)
        busy.addStretch(1)
        self._busy = QWidget()
        self._busy.setLayout(busy)
        self._busy.hide()
        lay.addWidget(self._busy)
        self._results = QVBoxLayout()
        self._results.setSpacing(4)
        lay.addLayout(self._results)
        self.details_button = button(t("TEST_DETAILS"), "link")
        self.details_button.clicked.connect(self._show_details)
        self.details_button.hide()
        lay.addWidget(self.details_button)
        self.result_labels: list[QLabel] = []
        self._step.connect(self._on_step)

    def is_running(self) -> bool:
        return self._busy.isVisibleTo(self) or not self.test_button.isEnabled()

    def result_texts(self) -> list[str]:
        return [lab.text() for lab in self.result_labels]

    def start(self) -> None:
        if self._before and not self._before():
            return
        self._clear()
        self._run_id += 1
        run_id = self._run_id
        self.test_button.setEnabled(False)
        self.stop_button.show()
        self.busy_label.setText(t("TEST_RUNNING"))
        self._busy.show()
        bridge.run_async(lambda: self._runner(self._step.emit), lambda r: self._done(run_id, r), lambda e: self._failed(run_id, e))

    def stop(self) -> None:
        """Stop waiting for the result. (The engines have no way to end a test early.)"""
        self._run_id += 1
        self._reset_busy()
        self._add_line(False, t("TEST_STOPPED"))

    def _on_step(self, code: str) -> None:
        if self._step_text and not self.test_button.isEnabled():
            text = self._step_text(code)
            if text:
                self.busy_label.setText(text)

    def _done(self, run_id: int, result: TestResult) -> None:
        if run_id != self._run_id:
            return
        self._reset_busy()
        self.last_result = result
        self._details = result.detail
        for ok, text in self._describe(result):
            self._add_line(ok, text)
        self.details_button.setVisible(bool(result.detail) and not result.ok)
        self.finished.emit(result)

    def _failed(self, run_id: int, error: BaseException) -> None:
        self._done(run_id, TestResult(False, "error", f"{type(error).__name__}: {error}"))

    def _reset_busy(self) -> None:
        self.test_button.setEnabled(True)
        self.stop_button.hide()
        self._busy.hide()

    def _clear(self) -> None:
        while self._results.count():
            item = self._results.takeAt(0)
            if item.layout():
                while item.layout().count():
                    w = item.layout().takeAt(0).widget()
                    if w:
                        w.deleteLater()
        self.result_labels.clear()
        self.details_button.hide()

    def _add_line(self, ok: bool, text: str) -> None:
        row = QHBoxLayout()
        row.setSpacing(6)
        ic = QLabel()
        ic.setPixmap(icons.token_pixmap("circle-check" if ok else "circle-alert", "ok.icon" if ok else "rec", 16))
        ic.setFixedSize(16, 16)
        lab = label(text, "ok" if ok else "error", wrap=True)
        lab.setProperty("role", "ok" if ok else "errorbody")
        lab.setStyleSheet(f"color: {theme.tok('ok.text' if ok else 'err.text')};")
        row.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(lab, 1)
        self._results.addLayout(row)
        self.result_labels.append(lab)

    def _show_details(self) -> None:
        DetailsDialog(self._details, self.window()).exec()


class EmptyState(QWidget):
    """Centred icon + text + optional button or link (UI-SPEC 3.3 empty states)."""

    clicked = Signal()

    def __init__(self, icon_name: str, text: str, button_text: str = "", link: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(12)
        lay.addStretch(1)
        ic = QLabel()
        ic.setPixmap(icons.token_pixmap(icon_name, "text.secondary", 32))
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(ic)
        self.text_label = label(text, "secondary", wrap=True)
        self.text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.text_label)
        self.button = None
        if button_text:
            self.button = button(button_text, "link" if link else "secondary")
            self.button.clicked.connect(self.clicked.emit)
            lay.addWidget(self.button, 0, Qt.AlignmentFlag.AlignCenter)
        self.extra = QVBoxLayout()
        self.extra.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addLayout(self.extra)
        lay.addStretch(2)

    def set_text(self, text: str) -> None:
        self.text_label.setText(text)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.StyleChange:
            pass
        super().changeEvent(event)
