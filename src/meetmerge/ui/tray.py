"""Tray icon, tray menu, tray messages and the recording pop-up (UI-SPEC 2.8, 3.1). The six icon
states differ in shape, not only in colour. OWNER: D.
"""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QColor, QCursor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QVBoxLayout, QWidget

from ..app.bridge import UI_PAUSED, UI_RECORDING, UI_SAVING, RecorderModel
from ..contracts.types import JobState, StreamKind
from . import fmt, theme
from .context import UiContext
from .recording_panel import RecordingPanel, stream_word
from .texts import t

IDLE, REC, REC_WARN, PAUSED, WORKING, ERROR = "idle", "rec", "rec_warn", "paused", "working", "error"


def tray_state(model: RecorderModel, jobs_working: int, jobs_attention: int) -> str:
    """Which of the six icons to show. Recording always wins, then Paused, Error, Working, Idle."""
    if model.state == UI_RECORDING:
        return REC_WARN if model.needs_look or model.call_devices else REC
    if model.state == UI_PAUSED:
        return PAUSED
    if model.has_error or jobs_attention > 0:
        return ERROR
    if model.state == UI_SAVING or jobs_working > 0:
        return WORKING
    return IDLE


def tray_tooltip(state: str, elapsed_ms: int, jobs: int) -> str:
    time = fmt.clock(elapsed_ms)
    if state == REC:
        return t("TRAY_TIP_REC", time=time)
    if state == REC_WARN:
        return t("TRAY_TIP_REC_WARN", time=time)
    if state == PAUSED:
        return t("TRAY_TIP_PAUSED", time=time)
    if state == WORKING:
        return t("TRAY_TIP_WORKING", n=max(1, jobs))
    if state == ERROR:
        return t("TRAY_TIP_ERROR")
    return t("TRAY_TIP_IDLE")


def taskbar_is_dark() -> bool:
    """Windows taskbar theme (read only). Dark is the Windows default."""
    if sys.platform != "win32":
        return True
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "SystemUsesLightTheme")[0] == 0
    except OSError:
        return True


def draw_tray_pixmap(state: str, size: int = 32, dark_taskbar: bool = True) -> QPixmap:
    """One tray picture. Each shape has a 1px outline in the opposite tone so it reads on any taskbar."""
    fg = QColor(theme.TRAY_LIGHT if dark_taskbar else theme.TRAY_DARK)
    outline = QColor(theme.TRAY_DARK if dark_taskbar else theme.TRAY_LIGHT)
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 32.0
    p.scale(s, s)
    thin = QPen(outline, 1.2)

    def ring() -> None:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(outline, 6.4))
        p.drawEllipse(QRectF(5, 5, 22, 22))
        p.setPen(QPen(fg, 4))
        p.drawEllipse(QRectF(5, 5, 22, 22))

    def triangle(points: list[QPointF], fill: str) -> None:
        path = QPainterPath()
        path.moveTo(points[0])
        for pt in points[1:]:
            path.lineTo(pt)
        path.closeSubpath()
        p.setPen(QPen(QColor(theme.TRAY_DARK), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(QColor(fill))
        p.drawPath(path)

    if state in (REC, REC_WARN):
        p.setPen(thin)
        p.setBrush(QColor(theme.TRAY_REC))
        p.drawEllipse(QRectF(3, 3, 26, 26))
        if state == REC_WARN:
            triangle([QPointF(23, 15), QPointF(31, 30), QPointF(15, 30)], theme.TRAY_WARN)
    elif state == PAUSED:
        p.setPen(thin)
        p.setBrush(QColor(theme.TRAY_WARN))
        p.drawRoundedRect(QRectF(6, 4, 8, 24), 1.5, 1.5)
        p.drawRoundedRect(QRectF(18, 4, 8, 24), 1.5, 1.5)
    elif state == ERROR:
        triangle([QPointF(16, 3), QPointF(30, 28), QPointF(2, 28)], theme.TRAY_WARN)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TRAY_DARK))
        p.drawRoundedRect(QRectF(14.5, 11, 3, 9), 1, 1)
        p.drawEllipse(QRectF(14.3, 22, 3.4, 3.4))
    elif state == WORKING:
        ring()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fg)
        for x in (10.5, 16, 21.5):
            p.drawEllipse(QPointF(x, 16), 1.9, 1.9)
    else:
        ring()
    p.end()
    return pm


def tray_icon(state: str, dark_taskbar: bool | None = None) -> QIcon:
    dark = taskbar_is_dark() if dark_taskbar is None else dark_taskbar
    icon = QIcon()
    for size in (16, 20, 24, 32):
        icon.addPixmap(draw_tray_pixmap(state, size, dark))
    return icon


class PanelPopup(QWidget):
    """The recording pop-up shown from the tray: a frameless tool window around a RecordingPanel."""

    def __init__(self, ctx: UiContext) -> None:
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self._ctx = ctx
        self.setProperty("role", "window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setWindowTitle(t("APP_NAME"))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.panel = RecordingPanel(ctx, "popup", self)
        lay.addWidget(self.panel)

    def show_near(self, anchor: QRectF | None = None) -> None:
        """Above the tray, right-aligned to the screen edge with a 12px gap."""
        self.adjustSize()
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x = area.right() - self.width() - 12
        y = area.bottom() - self.height() - 12
        self.move(max(area.left() + 12, x), max(area.top() + 12, y))
        self.show()
        self.raise_()
        self.activateWindow()
        self.panel.start_stop.setFocus()

    def event(self, event) -> bool:
        # It hides when it loses focus, except while recording with a warning showing (UI-SPEC 3.1).
        if event.type() == QEvent.Type.WindowDeactivate and not self._ctx.recorder.needs_look:
            self.hide()
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(event)


# Stops the user did not ask for and that no other message tells about.
STOPPED_BY_ITSELF = {"error": "TRAY_MSG_STOPPED_ERROR", "max_hours": "TRAY_MSG_STOPPED_MAX_HOURS"}


class TrayController(QObject):
    def __init__(self, ctx: UiContext, parent: QObject | None = None, show: bool = True) -> None:
        super().__init__(parent)
        self._ctx, self._model = ctx, ctx.recorder
        self.state = IDLE
        self.jobs_working = self.jobs_attention = 0
        self.messages: list[tuple[str, object]] = []  # (text, target) of every tray message, newest last
        self._target: object = None
        self._job_states: dict[int, JobState] = {}
        self.main_window_visible = lambda: False  # set by the app
        self.tray = QSystemTrayIcon(self)
        self.popup = PanelPopup(ctx)
        self.menu = QMenu()
        self._build_menu()
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.messageClicked.connect(self._on_message_clicked)
        self._model.changed.connect(self.refresh)
        self._model.tick.connect(lambda _ms: self._refresh_time())
        self._model.notice.connect(self._on_notice)
        ctx.meeting_stored.connect(self._on_stored)
        ctx.jobs.job_changed.connect(self._on_job)
        ctx.backup_changed.connect(self._on_backup)
        ctx.meeting_not_saved.connect(self._on_not_saved)
        ctx.db.changed.connect(self.refresh_jobs)
        self.refresh_jobs()
        if show:
            self.tray.show()

    # ---- menu
    def _build_menu(self) -> None:
        m = self.menu
        self.act_status = QAction("", m)
        self.act_status.setEnabled(False)
        self.act_start = QAction(t("TRAY_MENU_START"), m)
        self.act_start.triggered.connect(lambda: self._ctx.controller.start(None))
        self.act_stop = QAction(t("TRAY_MENU_STOP"), m)
        self.act_stop.triggered.connect(self._ctx.controller.stop)
        self.act_pause = QAction(t("TRAY_MENU_PAUSE"), m)
        self.act_pause.triggered.connect(self._ctx.controller.toggle_pause)
        self.act_open = QAction(t("TRAY_MENU_OPEN"), m)
        self.act_open.triggered.connect(self._ctx.show_main.emit)
        self.act_jobs = QAction(t("TRAY_MENU_JOBS", n=0).replace(" (0)", ""), m)
        self.act_jobs.triggered.connect(self._ctx.show_jobs.emit)
        self.act_settings = QAction(t("TRAY_MENU_SETTINGS"), m)
        self.act_settings.triggered.connect(lambda: self._ctx.show_settings.emit(""))
        self.act_quit = QAction(t("TRAY_MENU_QUIT"), m)
        self.act_quit.triggered.connect(self._ctx.quit_requested.emit)
        m.addAction(self.act_status)
        self._sep_status = m.addSeparator()
        m.addAction(self.act_start)
        m.addAction(self.act_stop)
        m.addAction(self.act_pause)
        m.addSeparator()
        m.addAction(self.act_open)
        m.addAction(self.act_jobs)
        m.addAction(self.act_settings)
        m.addSeparator()
        m.addAction(self.act_quit)

    def menu_texts(self) -> list[str]:
        """Visible menu lines, top to bottom (separators left out)."""
        return [a.text() for a in self.menu.actions() if a.isVisible() and not a.isSeparator()]

    # ---- state
    def refresh_jobs(self) -> None:
        running, waiting, attention = self._ctx.job_counts()
        self.jobs_working, self.jobs_attention = running + waiting, attention
        self.refresh()

    def refresh(self) -> None:
        model = self._model
        new = tray_state(model, self.jobs_working, self.jobs_attention)
        if new != self.state or self.tray.icon().isNull():
            self.state = new
            self.tray.setIcon(tray_icon(new))
        recording = model.is_recording
        self.act_status.setVisible(recording)
        self._sep_status.setVisible(recording)
        self.act_start.setVisible(not recording)
        self.act_start.setEnabled(model.state == "idle")
        self.act_stop.setVisible(recording)
        self.act_pause.setVisible(recording)
        self.act_pause.setText(t("TRAY_MENU_RESUME") if model.state == UI_PAUSED else t("TRAY_MENU_PAUSE"))
        self.menu.setDefaultAction(self.act_stop if recording else self.act_start)  # shown bold
        jobs = self.jobs_working + self.jobs_attention
        self.act_jobs.setText(t("TRAY_MENU_JOBS", n=jobs) if jobs else t("TRAY_MENU_JOBS", n=0).replace(" (0)", ""))
        self._refresh_time()

    def _refresh_time(self) -> None:
        model = self._model
        key = "TRAY_MENU_STATUS_PAUSED" if model.state == UI_PAUSED else "TRAY_MENU_STATUS_REC"
        self.act_status.setText(t(key, time=fmt.clock(model.elapsed_ms)))
        self.tray.setToolTip(tray_tooltip(self.state, model.elapsed_ms, self.jobs_working))

    # ---- clicks
    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_popup()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.popup.hide()
            self._ctx.show_main.emit()

    def toggle_popup(self) -> None:
        if self.popup.isVisible():
            self.popup.hide()
        else:
            self._ctx.refresh_devices()
            self.popup.show_near()

    def _on_message_clicked(self) -> None:
        if isinstance(self._target, int):
            self._ctx.show_main.emit()
            self._ctx.show_meeting.emit(self._target)
        elif self._target == "popup":
            if not self.popup.isVisible():
                self.popup.show_near()
        elif self._target == "main":
            self._ctx.show_main.emit()

    # ---- messages (things that happen while no window is open)
    def notify(self, text: str, target: object = "popup", *, warn: bool = False, always: bool = False) -> None:
        self.messages.append((text, target))
        if not always and self.main_window_visible():
            return  # the window shows it as a banner or a status message
        self._target = target
        if self.tray.isVisible() and QSystemTrayIcon.supportsMessages():
            icon = QSystemTrayIcon.MessageIcon.Warning if warn else QSystemTrayIcon.MessageIcon.Information
            self.tray.showMessage(t("APP_NAME"), text, icon, 8000)

    def _on_notice(self, kind: str, payload: object) -> None:
        if kind == "started":
            self.notify(t("TRAY_MSG_REC_STARTED"))
        elif kind == "silence":
            key = "TRAY_MSG_SILENT_SPK" if payload.stream == StreamKind.SYSTEM else "TRAY_MSG_SILENT_MIC"
            self.notify(t(key, duration=fmt.duration_words(payload.silent_seconds)), warn=True)
        elif kind == "device":
            if payload.new_name:
                self.notify(t("TRAY_MSG_DEVICE_CHANGED", stream=stream_word(payload.stream), device=payload.new_name))
            else:
                key = "REC_WARN_MIC_ONLY_LOST" if payload.stream == StreamKind.MIC else "REC_WARN_SPK_ONLY_LOST"
                self.notify(t(key), warn=True)
        elif kind == "call_device":
            self.notify(t("TRAY_MSG_CALL_DEVICE", stream=stream_word(payload.stream).lower(), device=payload.call_name), warn=True)
        elif kind == "slept":
            self.notify(t("TRAY_MSG_SLEPT", duration=fmt.duration_words(payload.seconds)), warn=True, always=True)
        elif kind == "disk_low":
            self.notify(t("DISK_REC_LOW", free=fmt.size(payload.free_bytes)), warn=True)
        elif kind == "disk_stop":
            self.notify(t("DISK_REC_STOPPED_TRAY"), warn=True, always=True)
        elif kind == "paused_long":
            self.notify(t("REC_WARN_PAUSED_LONG", duration=fmt.duration_words(int(payload))), warn=True)
        elif kind == "trouble":
            self.notify(t("REC_WARN_TROUBLE"), warn=True, always=True)
        elif kind == "problem":
            self.notify(t("REC_ERR_STOPPED" if self._model.error_while_recording else "REC_ERR_OTHER"), warn=True, always=True)

    def _on_stored(self, event) -> None:
        if event.stop_reason in STOPPED_BY_ITSELF:
            self.notify(t(STOPPED_BY_ITSELF[event.stop_reason]), event.meeting_id, warn=True, always=True)
        elif event.stop_reason != "disk_full":
            self.notify(t("TRAY_MSG_REC_SAVED", duration=fmt.duration_short(event.duration_ms)), event.meeting_id)

    def _on_not_saved(self, event) -> None:
        self.notify(t("TRAY_MSG_NOT_SAVED"), event.meeting_id or "main", warn=True, always=True)

    def _on_backup(self, event) -> None:
        if event.warn:
            self.notify(t("TRAY_MSG_BACKUP_FAILED"), "main", warn=True, always=True)

    def _on_job(self, change) -> None:
        job = change.job
        old = self._job_states.get(job.id)
        self._job_states[job.id] = job.state
        title = None

        def meeting_title() -> str:
            try:
                return self._ctx.repo.get_meeting(job.meeting_id).row.title
            except Exception:  # noqa: BLE001
                return ""

        if change.transcript_saved:
            self.notify(t("TRAY_MSG_READY", title=meeting_title()), job.meeting_id)
        elif change.fell_back:
            self.notify(t("TRAY_MSG_FALLBACK", title=meeting_title()), job.meeting_id)
        elif job.state != old and job.state == JobState.FAILED:
            self.notify(t("TRAY_MSG_FAILED", title=meeting_title()), job.meeting_id, warn=True)
        elif job.state != old and job.state == JobState.NEEDS_OK:
            self.notify(t("TRAY_MSG_NEEDS_OK", title=meeting_title()), job.meeting_id, warn=True)
        if job.state != old:
            self.refresh_jobs()
        del title

    def close(self) -> None:
        self.popup.hide()
        self.tray.hide()
