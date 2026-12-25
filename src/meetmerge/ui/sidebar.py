"""The left sidebar of the main window: logo tile, the page buttons, a small live status box with
Stop and Pause while recording, and the version. OWNER: D.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import __version__
from ..app import update_model as upd
from ..app.bridge import UI_IDLE, UI_PAUSED, UI_SAVING
from ..contracts.types import JobState
from . import fmt, icons, theme
from .context import UiContext
from .recording_panel import panel_view
from .texts import t
from .widgets import button, label

log = logging.getLogger("meetmerge.ui.sidebar")
WIDTH = 220
NAV = (("overview", "NAV_OVERVIEW", "grid", ""), ("meetings", "NAV_MEETINGS", "file-text", "Ctrl+F"),
       ("jobs", "NAV_JOBS", "list-checks", "Ctrl+J"), ("settings", "NAV_SETTINGS", "settings", "Ctrl+,"))


class LogoTile(QWidget):
    """A rounded cyan-to-purple tile with five sound bars: the app's own mark."""

    def __init__(self, size: int = 36, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = self.width()
        grad = QLinearGradient(0, 0, s, s)
        grad.setColorAt(0, QColor(theme.tok("accent")))
        grad.setColorAt(1, QColor(theme.tok("accent2")))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawRoundedRect(QRectF(0, 0, s, s), s * 0.28, s * 0.28)
        p.setBrush(QColor(theme.tok("accent.on")))
        for i, h in enumerate((0.22, 0.44, 0.62, 0.36, 0.18)):
            p.drawRoundedRect(QRectF(s * (0.19 + i * 0.135), s * (1 - h) / 2, s * 0.08, s * h), s * 0.04, s * 0.04)
        p.end()


class NavButton(QPushButton):
    def __init__(self, text: str, icon_name: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._icon = icon_name
        self.setProperty("kind", "nav")
        self.setCheckable(True)
        self.setAutoDefault(False)
        self.setIconSize(QSize(18, 18))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 10, 0)
        lay.addStretch(1)
        self.count = label("", "count")
        self.count.setFixedHeight(18)
        self.count.hide()
        lay.addWidget(self.count, 0, Qt.AlignmentFlag.AlignVCenter)
        self.toggled.connect(lambda _on: self._paint_icon())
        self._paint_icon()

    def _paint_icon(self) -> None:
        self.setIcon(icons.icon(self._icon, "accent" if self.isChecked() else "text.secondary", 18))

    def set_count(self, n: int) -> None:
        self.count.setText(str(n))
        self.count.setVisible(n > 0)
        self.setAccessibleName(f"{self.text().strip()} ({n})" if n else self.text().strip())


class Sidebar(QFrame):
    navigate = Signal(str)  # 'overview' | 'meetings' | 'jobs' | 'settings'

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx, self._model = ctx, ctx.recorder
        self.setProperty("role", "sidebar")
        self.setFixedWidth(WIDTH)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 18, 15, 12)
        lay.setSpacing(4)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        brand.addWidget(LogoTile())
        brand.addWidget(label(t("APP_NAME"), "brand", wrap=True), 1)
        lay.addLayout(brand)
        lay.addSpacing(20)

        self.buttons: dict[str, NavButton] = {}
        for page, key, icon_name, keys in NAV:
            btn = NavButton(" " + t(key), icon_name)
            if keys:
                btn.setToolTip(keys)
            btn.clicked.connect(lambda _c=False, p=page: self._clicked(p))
            self.buttons[page] = btn
        for page in ("overview", "meetings", "jobs"):
            lay.addWidget(self.buttons[page])
        lay.addSpacing(16)
        lay.addWidget(self.buttons["settings"])
        lay.addStretch(1)

        self.status_box = QFrame()
        self.status_box.setProperty("role", "statusbox")
        box = QVBoxLayout(self.status_box)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(8)
        line = QHBoxLayout()
        line.setSpacing(8)
        self.dot = QLabel()
        self.dot.setFixedSize(16, 16)
        self.status_label = label("", "strong", wrap=True)
        line.addWidget(self.dot)
        line.addWidget(self.status_label, 1)
        box.addLayout(line)
        self.time_label = label("", "timer")
        box.addWidget(self.time_label)
        self.stop_button = button(t("TRAY_MENU_STOP"), "record", "square")
        self.stop_button.clicked.connect(ctx.controller.stop)
        self.pause_button = button(t("REC_BTN_PAUSE"), "secondary", "pause")
        self.pause_button.clicked.connect(ctx.controller.toggle_pause)
        box.addWidget(self.stop_button)
        box.addWidget(self.pause_button)
        lay.addWidget(self.status_box)
        lay.addSpacing(6)
        self.version_label = label(f"v{__version__}", "caption")
        lay.addWidget(self.version_label)
        self.update_button = button("", "primary", "download")
        self.update_button.clicked.connect(self._update_clicked)
        lay.insertWidget(lay.indexOf(self.version_label), self.update_button)
        ctx.updates.changed.connect(self.refresh_update)
        self.refresh_update()

        self._model.changed.connect(self.refresh)
        self._model.tick.connect(lambda ms: self.time_label.setText(fmt.clock(ms)))
        ctx.jobs.job_changed.connect(lambda _c: self.refresh_jobs())
        ctx.db.changed.connect(self.refresh_jobs)
        self._job_text = ""
        self.refresh_jobs()

    def _clicked(self, page: str) -> None:
        # The window decides (it may keep the current page), then puts the tick where it belongs.
        self.buttons[page].setChecked(not self.buttons[page].isChecked())
        self.navigate.emit(page)

    def set_current(self, page: str) -> None:
        for name, btn in self.buttons.items():
            btn.setChecked(name == page)

    def refresh_update(self) -> None:
        """Shown only when there is something to do: a new version, its progress, or the restart."""
        m = self._ctx.updates
        text = {upd.AVAILABLE: lambda: t("UPD_BTN_UPDATE", version=m.release.version),
                upd.INSTALLING: lambda: t("UPD_BTN_BUSY", p=m.percent),
                upd.READY: lambda: t("UPD_BTN_RESTART")}.get(m.state)
        self.update_button.setVisible(text is not None)
        if text is not None:
            self.update_button.setText(text())
        self.update_button.setEnabled(m.state != upd.INSTALLING)

    def _update_clicked(self) -> None:
        m = self._ctx.updates
        if m.state == upd.READY:
            self._ctx.restart_to_update()
        elif m.can_install:
            m.install()
        else:
            self._ctx.show_settings.emit("about")

    def refresh_jobs(self) -> None:
        running, waiting, attention = self._ctx.job_counts()
        self.buttons["jobs"].set_count(running + waiting + attention)
        self._job_text = ""
        if running:
            try:
                jobs = self._ctx.queue.list_jobs(active_only=True)
            except Exception as e:  # noqa: BLE001
                log.warning("list_jobs failed: %r", e)
                jobs = []
            for job in jobs:
                if job.state == JobState.RUNNING:
                    self._job_text = (t("NAV_TRANSCRIBING_UNKNOWN") if job.progress is None
                                      else t("NAV_TRANSCRIBING", p=round(job.progress * 100)))
                    break
        self.refresh()

    def refresh(self) -> None:
        model = self._model
        view = panel_view(model.state)
        recording = model.is_recording
        if model.state == UI_IDLE and self._job_text:
            text, shape, token = self._job_text, "ring", "accent"
        elif model.state == UI_IDLE:
            text, shape, token = view.label, "dot", "ok.icon"
        else:
            text, shape, token = view.label, view.mark, view.mark_token
        self.status_label.setText(text)
        self.dot.setPixmap(icons.mark_pixmap(shape, theme.tok(token), 16))
        self.time_label.setVisible(view.timer_visible)
        self.time_label.setText(fmt.clock(model.elapsed_ms))
        self.stop_button.setVisible(recording or model.state == UI_SAVING)
        self.stop_button.setEnabled(recording)
        self.pause_button.setVisible(recording)
        self.pause_button.setText(view.second_text)
        self.pause_button.setIcon(icons.icon("play" if model.state == UI_PAUSED else "pause"))
