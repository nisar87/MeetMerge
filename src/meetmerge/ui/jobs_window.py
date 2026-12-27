"""The jobs page (UI-SPEC 3.5): every transcription job with its engine, status, tries and the
buttons Cancel / Try now / Try again / Use this PC / Review / Details. OWNER: D.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QProgressBar,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..contracts.jobs import JobChanged
from ..contracts.types import ACTIVE_JOB_STATES, JobInfo, JobState, MeetingRow
from . import fmt, status
from .actions import MeetingActions
from .context import UiContext
from .texts import t
from .widgets import DetailsDialog, ElidedLabel, EmptyState, StatusBadge, button, label, switch

log = logging.getLogger("meetmerge.ui.jobs")
COLS = ("JOBS_COL_MEETING", "JOBS_COL_ENGINE", "JOBS_COL_STATUS", "JOBS_COL_TRY", "JOBS_COL_ACTION")


def job_details(job: JobInfo, title: str) -> str:
    """Technical text for the Details box. Never transcript text."""
    lines = [f"job: {job.id}", f"meeting: {job.meeting_id} ({title})", f"state: {job.state.value}",
             f"stage: {job.stage.value if job.stage else '-'}", f"engine: {job.engine} ({job.model})",
             f"engine plan: {', '.join(job.engine_plan)}", f"try: {job.attempt} of {job.max_attempts}",
             f"reason: {job.reason.value if job.reason else '-'}", f"fallback from: {job.fallback_from or '-'}",
             f"next try at: {job.next_attempt_at or '-'}", f"created: {job.created_at}", f"updated: {job.updated_at}", "",
             job.reason_detail or ""]
    return "\n".join(lines)


def job_actions(job: JobInfo) -> list[str]:
    """Which buttons a job row has, in order (text ids)."""
    remote = job.engine != "local"
    out: list[str] = []
    if job.state == JobState.FAILED:
        out.append("JOBS_BTN_TRY_AGAIN")
        if remote:
            out.append("JOBS_BTN_USE_LOCAL")
    elif job.state == JobState.RETRY_WAIT:
        out.append("JOBS_BTN_TRY_NOW")
        if remote:
            out.append("JOBS_BTN_USE_LOCAL")
    elif job.state == JobState.NEEDS_OK:
        out.append("MTG_BTN_REVIEW")
    if job.state in ACTIVE_JOB_STATES:
        out.append("JOBS_BTN_CANCEL")
    if job.reason_detail or job.state == JobState.FAILED:
        out.append("JOBS_BTN_DETAILS")
    return out


class _StatusCell(QWidget):
    def __init__(self) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.badge = StatusBadge()
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedWidth(70)
        top.addWidget(self.badge)
        top.addWidget(self.bar)
        top.addStretch(1)
        lay.addLayout(top)
        self.reason = label("", "caption", wrap=True)
        lay.addWidget(self.reason)

    def set_view(self, view: status.StatusView) -> None:
        self.badge.set_view(view)
        self.bar.setVisible(view.busy)
        if view.busy:
            self.bar.setRange(0, 0 if view.progress is None else 100)
            if view.progress is not None:
                self.bar.setValue(round(view.progress * 100))
        self.reason.setText(view.reason)
        self.reason.setVisible(bool(view.reason))


class JobsWindow(QWidget):
    def __init__(self, ctx: UiContext, actions: MeetingActions | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self._ctx = ctx
        self._actions = actions or MeetingActions(ctx, self)
        self.setWindowTitle(t("JOBS_TITLE"))
        self.setProperty("role", "window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.resize(960, 480)
        self.setMinimumSize(720, 320)
        self._embedded = False
        self._jobs: list[JobInfo] = []
        self._titles: dict[int, MeetingRow] = {}
        self._cells: dict[int, tuple[_StatusCell, QTableWidgetItem, tuple]] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        self.title_label = label(t("JOBS_TITLE"), "page")
        self.title_label.hide()
        lay.addWidget(self.title_label)
        lay.addWidget(label(t("JOBS_INTRO"), "secondary", wrap=True))
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels([t(c) for c in COLS])
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(True)
        self.table.setAccessibleName(t("JOBS_TITLE"))
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        h.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(2, 230)
        self.empty = EmptyState("circle-check", t("JOBS_EMPTY"))
        self.stack = QStackedWidget()
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.empty)
        lay.addWidget(self.stack, 1)
        bottom = QHBoxLayout()
        self.show_done = switch(t("JOBS_SHOW_DONE"))
        self.show_done.toggled.connect(lambda _on: self.reload())
        bottom.addWidget(self.show_done)
        bottom.addStretch(1)
        self.close_button = button(t("BTN_CLOSE"))
        self.close_button.clicked.connect(self.close)
        bottom.addWidget(self.close_button)
        lay.addLayout(bottom)
        ctx.jobs.job_changed.connect(self._on_job)
        ctx.db.changed.connect(self._on_db)
        self.reload()

    def embed(self) -> None:
        """Become a page of the main window."""
        self._embedded = True
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setMinimumSize(0, 0)
        self.layout().setContentsMargins(28, 20, 28, 16)
        self.title_label.show()
        self.close_button.hide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.table.setColumnHidden(1, event.size().width() < 900)  # narrow: keep the meeting titles readable

    # ---- data
    def _list(self) -> list[JobInfo]:
        try:
            jobs = self._ctx.queue.list_jobs(active_only=not self.show_done.isChecked())
        except Exception as e:  # noqa: BLE001
            log.warning("list_jobs failed: %r", e)
            return []
        if self.show_done.isChecked():
            limit = datetime.now(timezone.utc) - timedelta(days=7)

            def recent(job: JobInfo) -> bool:
                if job.state in ACTIVE_JOB_STATES:
                    return True
                try:
                    return fmt.parse_utc(job.updated_at).astimezone(timezone.utc) >= limit
                except Exception:  # noqa: BLE001
                    return True

            jobs = [j for j in jobs if recent(j)]
        order = {JobState.RUNNING: 0, JobState.NEEDS_OK: 1, JobState.FAILED: 2, JobState.RETRY_WAIT: 3, JobState.QUEUED: 4}
        return sorted(jobs, key=lambda j: (order.get(j.state, 9), j.created_at if j.state in ACTIVE_JOB_STATES else ""),
                      reverse=False)

    def _title(self, meeting_id: int) -> str:
        row = self._titles.get(meeting_id)
        return row.title if row else f"#{meeting_id}"

    def _positions(self) -> dict[int, int]:
        waiting = sorted((j for j in self._jobs if j.state == JobState.QUEUED), key=lambda j: j.created_at)
        return {j.id: i + 1 for i, j in enumerate(waiting)}

    def _view(self, job: JobInfo, positions: dict[int, int]) -> status.StatusView:
        return status.job_status(job, where="J", waiting_position=positions.get(job.id),
                                 minutes=self._ctx.settings().engine.remote.max_minutes)

    def _on_db(self) -> None:
        if not self.isVisible():
            return
        jobs = self._list()
        if [self._key(j) for j in jobs] != [self._key(j) for j in self._jobs] or any(self._row(j.meeting_id) != self._titles.get(j.meeting_id) for j in jobs):
            self.reload()
        else:  # only progress: a rebuilt table would swallow a click
            for job in jobs:
                self._on_job(JobChanged(job))

    @staticmethod
    def _key(job: JobInfo) -> tuple:
        return job.id, job.meeting_id, job.state, job.engine, job.model, job.reason, job.reason_detail

    def _row(self, meeting_id: int):
        """The meeting without its job, whose progress changes all the time."""
        try:
            return replace(self._ctx.repo.get_meeting(meeting_id).row, active_job=None)
        except Exception:  # noqa: BLE001
            return None

    def showEvent(self, event) -> None:
        self.reload()
        super().showEvent(event)

    def reload(self) -> None:
        self._jobs = self._list()
        self._titles = {}
        for job in self._jobs:
            if job.meeting_id not in self._titles:
                row = self._row(job.meeting_id)
                if row is not None:
                    self._titles[job.meeting_id] = row
        positions = self._positions()
        self._cells = {}
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._jobs))
        for r, job in enumerate(self._jobs):
            title = ElidedLabel(self._title(job.meeting_id), Qt.TextElideMode.ElideRight)
            title.setToolTip(f"{self._title(job.meeting_id)}\n{status.engine_name(job.engine)} ({job.model})")
            title.setContentsMargins(8, 0, 8, 0)
            self.table.setCellWidget(r, 0, title)
            self.table.setItem(r, 0, QTableWidgetItem(""))
            self.table.item(r, 0).setData(Qt.ItemDataRole.AccessibleTextRole, self._title(job.meeting_id))
            self.table.setItem(r, 1, QTableWidgetItem(f"{status.engine_name(job.engine)} ({job.model})"))
            cell = _StatusCell()
            cell.set_view(self._view(job, positions))
            self.table.setCellWidget(r, 2, cell)
            tries = QTableWidgetItem(t("JOB_TRY", n=max(1, job.attempt), max=job.max_attempts))
            tries.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(r, 3, tries)
            self.table.setCellWidget(r, 4, self._action_cell(job))
            self._cells[job.id] = (cell, tries, (job.state, job.engine, bool(job.reason_detail)))
        self._fit()
        self.stack.setCurrentIndex(0 if self._jobs else 1)

    def _fit(self) -> None:
        """Rows and the action column follow the cell widgets (the table does not do this reliably)."""
        action_w = 90
        for r in range(self.table.rowCount()):
            height = 44
            for c in (2, 4):
                cell = self.table.cellWidget(r, c)
                for widget in (cell, *cell.findChildren(QWidget)):
                    widget.ensurePolished()
                    if isinstance(widget, QPushButton):  # the layout keeps the size from before the style was applied
                        widget.setMinimumWidth(widget.sizeHint().width())
                cell.layout().invalidate()
                height = max(height, cell.sizeHint().height())
                if c == 4:
                    action_w = max(action_w, cell.sizeHint().width())
            self.table.setRowHeight(r, height)
        self.table.setColumnWidth(4, action_w + 16)

    def _action_cell(self, job: JobInfo) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)
        title = self._title(job.meeting_id)
        row = self._titles.get(job.meeting_id)
        a = self._actions
        slots = {
            "JOBS_BTN_TRY_AGAIN": lambda: a.retry(job),
            "JOBS_BTN_TRY_NOW": lambda: a.retry(job),
            "JOBS_BTN_USE_LOCAL": lambda: a.use_local(job),
            "MTG_BTN_REVIEW": lambda: row is not None and a.review_upload(job, row),
            "JOBS_BTN_CANCEL": lambda: a.cancel_job(job, title),
            "JOBS_BTN_DETAILS": lambda: DetailsDialog(job_details(job, title), self).exec(),
        }
        for key in job_actions(job):
            btn = button(t(key), "link" if key == "JOBS_BTN_DETAILS" else "secondary")
            btn.setAccessibleName(f"{t(key)}: {title}")
            btn.clicked.connect(lambda _c=False, k=key: (slots[k](), self.reload()) if k != "JOBS_BTN_DETAILS" else slots[k]())
            lay.addWidget(btn)
        lay.addStretch(1)
        return box

    def _on_job(self, change) -> None:
        if not self.isVisible():
            return
        job: JobInfo = change.job
        known = self._cells.get(job.id)
        if known is None or known[2] != (job.state, job.engine, bool(job.reason_detail)):
            self.reload()
            return
        for i, old in enumerate(self._jobs):
            if old.id == job.id:
                self._jobs[i] = job
        known[0].set_view(self._view(job, self._positions()))
        known[1].setText(t("JOB_TRY", n=max(1, job.attempt), max=job.max_attempts))

    # ---- for tests
    def row_texts(self) -> list[tuple[str, str, str, str, list[str]]]:
        out = []
        for r, job in enumerate(self._jobs):
            out.append((self._title(job.meeting_id), self.table.item(r, 1).text(), self._cells[job.id][0].badge.text(),
                        self.table.item(r, 3).text(), [t(k) for k in job_actions(job)]))
        return out

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and not self._embedded:
            self.close()
        else:
            super().keyPressEvent(event)
