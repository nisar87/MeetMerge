"""The Summaries tab (UI-SPEC 3.4): a picker, the summary as read-only Markdown, clickable time
citations (SUM-5), Copy and Delete. Summaries are written by assistants; the app does not edit them
(D-11). OWNER: D.
"""
from __future__ import annotations

import re

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QStackedWidget, QTextBrowser, QToolTip, QVBoxLayout, QWidget
from PySide6.QtGui import QCursor

from ..contracts.types import SummaryRow
from . import fmt, theme
from .texts import t
from .widgets import EmptyState, button, copy_text

CITATION = re.compile(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?\](?!\()")


def citation_ms(a: str, b: str, c: str | None) -> int:
    """[H:MM:SS] or [MM:SS] -> milliseconds."""
    if c is None:
        return (int(a) * 60 + int(b)) * 1000
    return (int(a) * 3600 + int(b) * 60 + int(c)) * 1000


def link_citations(markdown: str) -> str:
    """Turn every [HH:MM:SS] / [MM:SS] into a Markdown link 'cite:<ms>'."""
    def sub(m: re.Match) -> str:
        ms = citation_ms(m.group(1), m.group(2), m.group(3))
        return f"[\\[{m.group(0)[1:-1]}\\]](cite:{ms})"

    return CITATION.sub(sub, markdown)


def picker_text(s: SummaryRow) -> str:
    return t("SUM_PICKER_ITEM", template=s.template_name or s.template_slug or "-", author=s.author or t("SUM_AUTHOR_UNKNOWN"),
             datetime=fmt.datetime_short(fmt.parse_utc(s.created_at)))


class SummariesView(QWidget):
    citation_clicked = Signal(int)  # ms
    delete_requested = Signal(int)  # summary id
    copy_for_ai_requested = Signal()
    connect_requested = Signal()
    copied = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._summaries: list[SummaryRow] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(16, 12, 16, 0)
        pl.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.picker = QComboBox()
        self.picker.setMinimumWidth(320)
        self.picker.setAccessibleName(t("MTG_TAB_SUMMARIES", n="").replace(" ()", ""))
        self.picker.currentIndexChanged.connect(self._show_current)
        top.addWidget(self.picker)
        top.addStretch(1)
        self.copy_button = button(t("SUM_BTN_COPY"), icon_name="copy")
        self.copy_button.clicked.connect(self._copy)
        self.delete_button = button(t("SUM_BTN_DELETE"), "danger", "trash-2")
        self.delete_button.clicked.connect(self._delete)
        top.addWidget(self.copy_button)
        top.addWidget(self.delete_button)
        pl.addLayout(top)
        self.browser = QTextBrowser()
        self.browser.setProperty("role", "plain")
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.anchorClicked.connect(self._on_anchor)
        self.browser.highlighted.connect(self._on_hover)
        self.browser.document().setDefaultStyleSheet(f"a {{ color: {theme.tok('accent')}; }}")
        pl.addWidget(self.browser, 1)
        self.stack.addWidget(page)
        self.empty = EmptyState("file-text", t("SUM_EMPTY"), t("MTG_BTN_COPY_AI"))
        self.empty.clicked.connect(self.copy_for_ai_requested.emit)
        self.connect_link = button(t("SUM_EMPTY_LINK"), "link")
        self.connect_link.clicked.connect(self.connect_requested.emit)
        self.empty.extra.addWidget(self.connect_link)
        self.stack.addWidget(self.empty)
        self.set_summaries([])

    def set_summaries(self, summaries: list[SummaryRow], can_copy_for_ai: bool = True) -> None:
        if self._summaries and list(summaries) == self._summaries:
            return  # nothing new: do not move the text somebody is reading
        keep = self.current_id()
        self._summaries = list(summaries)  # newest first
        self.picker.blockSignals(True)
        self.picker.clear()
        for s in self._summaries:
            self.picker.addItem(picker_text(s), s.id)
        index = self.picker.findData(keep) if keep is not None else 0
        self.picker.setCurrentIndex(max(0, index))
        self.picker.blockSignals(False)
        self.empty.button.setEnabled(can_copy_for_ai)
        self.empty.button.setToolTip("" if can_copy_for_ai else t("COPY_AI_NO_TRANSCRIPT"))
        self.stack.setCurrentIndex(0 if self._summaries else 1)
        self._show_current()

    def count(self) -> int:
        return len(self._summaries)

    def current(self) -> SummaryRow | None:
        i = self.picker.currentIndex()
        return self._summaries[i] if 0 <= i < len(self._summaries) else None

    def current_id(self) -> int | None:
        s = self.current()
        return s.id if s else None

    def _show_current(self) -> None:
        s = self.current()
        self.browser.setMarkdown(link_citations(s.content_md) if s else "")

    def _on_anchor(self, url: QUrl) -> None:
        if url.scheme() == "cite":
            try:
                self.citation_clicked.emit(int(url.path() or url.toString().split(":", 1)[1]))
            except ValueError:
                pass

    def _on_hover(self, url: QUrl) -> None:
        if url.scheme() == "cite":
            try:
                ms = int(url.path() or url.toString().split(":", 1)[1])
            except ValueError:
                return
            QToolTip.showText(QCursor.pos(), t("SUM_TIP_CITATION", time=fmt.clock(ms)), self.browser)
        else:
            QToolTip.hideText()

    def _copy(self) -> None:
        s = self.current()
        if s:
            copy_text(s.content_md)
            self.copied.emit()

    def _delete(self) -> None:
        s = self.current()
        if s:
            self.delete_requested.emit(s.id)
