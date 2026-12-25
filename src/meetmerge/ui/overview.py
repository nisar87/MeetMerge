"""The start page: the recording card, four numbers from the library and the newest meetings. The
numbers are read off the UI thread. OWNER: D.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..app import bridge
from ..contracts.storage import MeetingFilter
from ..contracts.types import MeetingRow
from . import fmt, status
from .context import UiContext
from .meeting_list import accessible_row_text
from .recording_panel import RecordingPanel
from .texts import t
from .widgets import Card, ElidedLabel, StatusBadge, button, label

log = logging.getLogger("meetmerge.ui.overview")
RECENT = 4
STATS = ("week", "hours", "waiting", "disk")


@dataclass(frozen=True)
class Stats:
    week: int
    total_ms: int
    waiting: int
    free_bytes: int
    recent: tuple[MeetingRow, ...]


def week_start(now: datetime) -> datetime:
    """Monday 00:00 of the week of `now`, local time."""
    return (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def hours_text(ms: int) -> str:
    hours = ms / 3_600_000
    return f"{hours:.1f} h" if hours < 100 else f"{hours:.0f} h"


def gather(ctx: UiContext, now: datetime | None = None) -> Stats:
    """Blocking: the whole library is read once. Call it off the UI thread."""
    rows = ctx.repo.list_meetings(MeetingFilter(limit=1_000_000))
    start = week_start(now or datetime.now().astimezone())
    week = sum(1 for r in rows if fmt.parse_utc(r.started_at).astimezone() >= start)
    running, waiting, _attention = ctx.job_counts()
    return Stats(week, sum(r.duration_ms for r in rows), running + waiting, ctx.services.free_bytes(), tuple(rows[:RECENT]))


class MeetingCard(QPushButton):
    """One recent meeting. A button, so it works with the keyboard."""

    def __init__(self, row: MeetingRow, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.meeting_id = row.id
        self.setProperty("kind", "card")
        self.setAutoDefault(False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(accessible_row_text(row))
        self.setFixedHeight(92)
        self.setMinimumWidth(200)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(4)
        title = ElidedLabel(row.title, Qt.TextElideMode.ElideRight)
        title.setProperty("role", "strong")
        lay.addWidget(title)
        when = fmt.parse_utc(row.started_at).astimezone()
        lay.addWidget(label(f"{fmt.day_month(when)} · {fmt.hm(when)} · {fmt.duration_short(row.duration_ms)}", "caption"))
        badge = StatusBadge()
        badge.set_view(status.meeting_status(row))
        lay.addWidget(badge)
        for child in (title, badge, *self.findChildren(QWidget)):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


class OverviewPage(QScrollArea):
    show_all = Signal()

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._generation = 0
        self._stale = True
        self.stats: Stats | None = None
        self.setWidgetResizable(True)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(16)

        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(label(t("OV_KICKER"), "kicker"))
        head.addWidget(label(t("OV_TITLE"), "page"))
        head.addWidget(label(t("OV_SUB"), "secondary", wrap=True))
        lay.addLayout(head)

        self.panel = RecordingPanel(ctx, "hero")
        lay.addWidget(self.panel)

        stats = Card()
        row = QHBoxLayout(stats)
        row.setContentsMargins(20, 14, 20, 14)
        row.setSpacing(16)
        self.values = {}
        for key in STATS:
            cell = QVBoxLayout()
            cell.setSpacing(2)
            title = label(t(f"OV_STAT_{key.upper()}"), "secondary", wrap=True)
            value = label("–", "stat")
            hint = label(t(f"OV_STAT_{key.upper()}_HINT"), "caption", wrap=True)
            cell.addWidget(title)
            cell.addWidget(value)
            cell.addWidget(hint)
            cell.addStretch(1)
            value.setAccessibleName(t(f"OV_STAT_{key.upper()}"))
            self.values[key] = value
            row.addLayout(cell, 1)
        lay.addWidget(stats)

        heading = QHBoxLayout()
        heading.addWidget(label(t("OV_RECENT"), "subtitle"))
        heading.addStretch(1)
        self.all_button = button(t("OV_ALL"), "link")
        self.all_button.clicked.connect(self.show_all.emit)
        heading.addWidget(self.all_button)
        lay.addLayout(heading)
        self.empty_label = label(t("OV_RECENT_NONE"), "secondary", wrap=True)
        lay.addWidget(self.empty_label)
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1)
        lay.addLayout(self.grid)
        self.cards: list[MeetingCard] = []
        lay.addStretch(1)
        self.setWidget(body)

        ctx.db.changed.connect(self.invalidate)
        self._job_states: dict[int, object] = {}
        ctx.jobs.job_changed.connect(self._on_job)

    def invalidate(self) -> None:
        self._stale = True
        if self.isVisible():
            self.reload()

    def _on_job(self, change) -> None:
        job = change.job
        if self._job_states.get(job.id) != job.state:  # a new state, not only more progress
            self._job_states[job.id] = job.state
            self.invalidate()

    def showEvent(self, event) -> None:
        self.reload()  # disk space and the week change without a database write
        super().showEvent(event)

    def reload(self) -> None:
        self._stale = False
        self._generation += 1
        generation = self._generation
        ctx = self._ctx
        bridge.run_async(lambda: gather(ctx), lambda s: self._show(generation, s),
                         lambda e: log.warning("overview numbers not read: %r", e))

    def _show(self, generation: int, stats: Stats) -> None:
        if generation != self._generation:
            return
        self.stats = stats
        self.values["week"].setText(str(stats.week))
        self.values["hours"].setText(hours_text(stats.total_ms))
        self.values["waiting"].setText(str(stats.waiting))
        self.values["disk"].setText(fmt.size(stats.free_bytes))
        for card in self.cards:
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = []
        for i, meeting in enumerate(stats.recent):
            card = MeetingCard(meeting)
            card.clicked.connect(lambda _c=False, m=meeting.id: self._ctx.show_meeting.emit(m))
            self.grid.addWidget(card, i // 2, i % 2)
            self.cards.append(card)
        self.empty_label.setVisible(not stats.recent)
        self.all_button.setVisible(bool(stats.recent))
