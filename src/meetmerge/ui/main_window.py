"""The main window: the sidebar on the left and one page at a time beside it (Overview, Meetings,
Jobs, Settings), a compact recording strip above the other pages while there is something to see,
and the status strip. Closing it only hides it; the app keeps running and a recording goes on.
OWNER: D.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QSplitter, QStackedWidget, QVBoxLayout, QWidget

from ..app.bridge import UI_IDLE
from ..contracts.types import MeetingStatus
from .actions import MeetingActions
from .context import UiContext
from .meeting_list import ROW_ROLE, MeetingListPane
from .meeting_page import MeetingPage
from .overview import OverviewPage
from .recording_panel import RecordingPanel, panel_banners
from .sidebar import Sidebar
from .texts import t
from .widgets import Card, EmptyState, button, label

MESSAGE_MS = 5000


class MainWindow(QMainWindow):
    hidden_by_user = Signal()  # the window was closed; the app tells the user once that it still runs

    def __init__(self, ctx: UiContext, actions: MeetingActions | None = None, player=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self.actions_ = actions or MeetingActions(ctx, self)
        self.really_close = False  # set by the app when it quits
        self.setWindowTitle(t("APP_NAME"))
        self.resize(1240, 800)
        self.setMinimumSize(1040, 640)

        central = QWidget()
        central.setProperty("role", "window")
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.sidebar = Sidebar(ctx)
        self.sidebar.navigate.connect(self.open_page)
        self.settings_button = self.sidebar.buttons["settings"]
        outer.addWidget(self.sidebar)
        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        outer.addLayout(column, 1)
        self.strip = RecordingPanel(ctx, "strip")
        column.addWidget(self.strip)
        self.stack = QStackedWidget()
        column.addWidget(self.stack, 1)
        self.overview = OverviewPage(ctx)
        self.overview.show_all.connect(lambda: self.open_page("meetings"))
        self.panel = self.overview.panel
        self.stack.addWidget(self.overview)
        self.pages: dict[str, QWidget] = {"overview": self.overview}
        self.current_page = "overview"

        self.list_pane = MeetingListPane(ctx, self.actions_)
        self.list_pane.setMaximumWidth(420)
        self.page = MeetingPage(ctx, self.actions_, player)
        self.recording_page = EmptyState("mic", t("LIB_REC_PAGE"))
        self.right = QStackedWidget()
        self.right.addWidget(self.page)
        self.right.addWidget(self.recording_page)
        card = Card()
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(1, 8, 1, 1)
        card_lay.addWidget(self.right)
        holder = QWidget()
        holder_lay = QVBoxLayout(holder)
        holder_lay.setContentsMargins(0, 12, 12, 8)
        holder_lay.addWidget(card)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.list_pane)
        self.splitter.addWidget(holder)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setSizes([290, 730])
        self.add_page("meetings", self.splitter)
        self.setCentralWidget(central)
        self._build_status()

        self.list_pane.selected.connect(self._on_selected)
        self.list_pane.start_requested.connect(lambda: ctx.controller.start(self))
        self.list_pane.rename_requested.connect(self.page.start_rename)
        self.page.connect_assistant_requested.connect(lambda: ctx.show_settings.emit("assistants"))
        ctx.message.connect(self.show_message)
        ctx.show_meeting.connect(self.show_meeting)
        ctx.db.changed.connect(self._on_db)
        ctx.jobs.job_changed.connect(lambda _c: self.refresh_jobs())
        self._shortcuts()
        self.list_pane.reload()
        self.refresh_jobs()
        ctx.recorder.changed.connect(self._sync_strip)
        self.sidebar.set_current("overview")
        self._sync_strip()
        self.panel.start_stop.setFocus()

    # ---- pages
    def add_page(self, name: str, widget: QWidget) -> None:
        self.pages[name] = widget
        self.stack.addWidget(widget)

    def open_page(self, name: str) -> None:
        """A sidebar button: Jobs and Settings are built by the app the first time."""
        if name == "settings":
            self._ctx.show_settings.emit("")
        elif name == "jobs":
            self._ctx.show_jobs.emit()
        else:
            self.show_page(name)

    def show_page(self, name: str) -> bool:
        """Show a page. False when the user chose to stay because of unsaved settings."""
        previous = self.current_page
        if previous != name:
            if previous == "settings" and not self.pages["settings"].confirm_leave():
                self.sidebar.set_current(previous)
                return False
            if previous == "meetings":
                self.page.save_notes()
                self.page.transcript.commit_edit()
                self.page.player.pause()
        self.current_page = name
        widget = self.pages[name]
        self.stack.setCurrentWidget(widget)
        widget.show()  # a page that closed itself stays hidden otherwise
        self.sidebar.set_current(name)
        self._sync_strip()
        return True

    def leave_settings(self) -> None:
        """Cancel or Escape on the settings page: back to the Overview."""
        if self.current_page == "settings":
            self.show_page("overview")

    def _sync_strip(self) -> None:
        model = self._ctx.recorder
        wanted = model.state != UI_IDLE or bool(panel_banners(model, self._ctx))
        self.strip.setVisible(wanted and self.current_page != "overview")

    # ---- status strip
    def _build_status(self) -> None:
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        self.jobs_box = QWidget()
        row = QHBoxLayout(self.jobs_box)
        row.setContentsMargins(12, 0, 0, 0)
        row.setSpacing(12)
        self.jobs_label = label("", "caption")
        self.jobs_link = button(t("LIB_JOBS_LINK"), "link")
        self.jobs_link.setToolTip("Ctrl+J")
        self.jobs_link.clicked.connect(self._ctx.show_jobs.emit)
        row.addWidget(self.jobs_label)
        row.addWidget(self.jobs_link)
        bar.addWidget(self.jobs_box, 1)
        row.addStretch(1)
        self.message_label = QLabel()
        self.message_label.setContentsMargins(0, 0, 12, 0)
        bar.addPermanentWidget(self.message_label)
        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.setInterval(MESSAGE_MS)
        self._message_timer.timeout.connect(self.message_label.clear)

    def show_message(self, text: str) -> None:
        self.message_label.setText(text)
        self.message_label.setToolTip(text)
        self._message_timer.start()

    def refresh_jobs(self) -> None:
        running, waiting, attention = self._ctx.job_counts()
        bits = []
        if running or waiting:
            bits.append(t("LIB_JOBS_SUMMARY", running=running, waiting=waiting))
        if attention:
            bits.append(t("LIB_JOBS_ATTENTION", n=attention))
        self.jobs_label.setText("   ·   ".join(bits))
        self.jobs_box.setVisible(bool(bits))

    # ---- meetings
    def show_meeting(self, meeting_id: int) -> None:
        if not self.show_page("meetings"):
            return
        if not self.list_pane.select(meeting_id):
            self.page.show_meeting(meeting_id)
            self.right.setCurrentWidget(self.page)

    def show_recovered(self, meeting_id: int, started_at: str) -> None:
        self.show_page("meetings")
        self.list_pane.show_recovery_banner(meeting_id, started_at)

    def _on_selected(self, meeting_id: int | None) -> None:
        row = self.list_pane.view.currentIndex().data(ROW_ROLE) if meeting_id is not None else None
        if row is not None and row.status == MeetingStatus.RECORDING:
            self.page.show_meeting(None)
            self.right.setCurrentWidget(self.recording_page)
            return
        self.right.setCurrentWidget(self.page)
        self.page.show_meeting(meeting_id, highlight=self.list_pane.search_query)

    def _on_db(self) -> None:
        self.list_pane.reload()
        self.refresh_jobs()
        # The recorded meeting became an ordinary one while it was selected: show its page.
        if self.right.currentWidget() is self.recording_page:
            self._on_selected(self.list_pane.current_id())

    # ---- keys (UI-SPEC 6.1)
    def _shortcuts(self) -> None:
        ctx = self._ctx

        def add(keys: str, slot) -> None:
            QShortcut(QKeySequence(keys), self, activated=slot, context=Qt.ShortcutContext.WindowShortcut)

        add("Ctrl+R", lambda: ctx.controller.toggle(self))
        add("Ctrl+Shift+R", ctx.controller.toggle_pause)
        add("Ctrl+F", self.focus_search)
        add("Ctrl+,", lambda: ctx.show_settings.emit(""))
        add("Ctrl+J", ctx.show_jobs.emit)
        add("Ctrl+Shift+C", self.copy_current)
        add("Ctrl+E", self.open_export_menu)
        for i in range(3):
            add(f"Ctrl+{i + 1}", lambda i=i: self.current_page == "meetings" and self.page.tabs.setCurrentIndex(i))

    def focus_search(self) -> None:
        if not self.show_page("meetings"):
            return
        self.list_pane.search.setFocus()
        self.list_pane.search.selectAll()

    def copy_current(self) -> None:
        detail = self.page.detail
        if self.current_page == "meetings" and detail is not None and detail.row.has_transcript:
            self.actions_.copy_for_ai(detail.row.id)

    def open_export_menu(self) -> None:
        if self.page.detail is not None and self.page.export_button.isVisible() and self.page.export_button.isEnabled():
            self.page.export_button.showMenu()

    # ---- closing
    def closeEvent(self, event) -> None:
        self.page.save_notes()
        self.page.transcript.commit_edit()
        if self.really_close:
            self.page.player.stop()
            event.accept()
            return
        self.page.player.pause()
        event.ignore()
        self.hide()
        self.hidden_by_user.emit()
