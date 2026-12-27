"""The meeting page (UI-SPEC 3.4): header (title, date, duration, engine, status, tags, Private),
the buttons Copy for AI / Export / More, banners, the tabs Transcript / Summaries / Notes, and the
player bar at the bottom. OWNER: D.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timezone

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..app import bridge
from ..contracts.types import AudioState, JobInfo, JobState, MeetingDetail, MeetingEvent, MeetingStatus, SegmentRow, StreamKind
from . import dialogs, fmt, icons, status
from .actions import EXPORT_FORMATS, MeetingActions
from .context import UiContext
from .playback import SPEEDS, AudioPlayer
from .summaries_view import SummariesView
from .texts import t
from .transcript_view import TranscriptView
from .widgets import Banner, ClickSlider, ElidedLabel, EmptyState, StatusBadge, button, icon_button, label, switch

log = logging.getLogger("meetmerge.ui.page")

AUDIO_DELETED_KEY = "ui.audio_deleted_at.{id}"


class PlayerBar(QFrame):
    """Play/Pause, back and forward 10 s, position, speed, volume, 'Follow playback' (UI-SPEC 3.4)."""

    def __init__(self, player: AudioPlayer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.player = player
        self.setProperty("role", "strip")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 8, 16, 8)
        outer.setSpacing(4)
        self.notice = label("", "caption", wrap=True)
        self.notice.hide()
        outer.addWidget(self.notice)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.back_button = icon_button("rotate-ccw", t("PLAYER_TIP_BACK"))
        self.play_button = icon_button("play", t("PLAYER_TIP_PLAY"), size=36)
        self.fwd_button = icon_button("rotate-cw", t("PLAYER_TIP_FWD"))
        self.back_button.clicked.connect(lambda: player.skip(-10_000))
        self.fwd_button.clicked.connect(lambda: player.skip(10_000))
        self.play_button.clicked.connect(player.toggle)
        self.slider = ClickSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName(t("PLAYER_SEEK_NAME"))
        self.slider.setRange(0, 0)
        self.slider.setSingleStep(5_000)
        self.slider.setPageStep(30_000)
        self.slider.sliderMoved.connect(self._on_drag)
        self.slider.sliderReleased.connect(lambda: player.seek(self.slider.value()))
        self.slider.actionTriggered.connect(self._on_slider_action)
        self.time_label = label("00:00:00 / 00:00:00", "caption")
        self.time_label.setMinimumWidth(130)
        self.speed = QComboBox()
        self.speed.setToolTip(t("PLAYER_TIP_SPEED"))
        self.speed.setAccessibleName(t("PLAYER_TIP_SPEED"))
        for s in SPEEDS:
            self.speed.addItem(f"{s:g}×", s)
        self.speed.setCurrentIndex(SPEEDS.index(1.0))
        self.speed.currentIndexChanged.connect(lambda _i: player.set_speed(self.speed.currentData()))
        vol_icon = QLabel()
        vol_icon.setPixmap(icons.token_pixmap("volume-2", "text.secondary", 16))
        self.volume = ClickSlider(Qt.Orientation.Horizontal)
        self.volume.setToolTip(t("PLAYER_TIP_VOLUME"))
        self.volume.setAccessibleName(t("PLAYER_TIP_VOLUME"))
        self.volume.setRange(0, 100)
        self.volume.setValue(100)
        self.volume.setFixedWidth(80)
        self.volume.valueChanged.connect(lambda v: player.set_volume(v / 100))
        self.follow = switch(t("PLAYER_FOLLOW"))
        self.follow.setChecked(True)
        for w in (self.back_button, self.play_button, self.fwd_button):
            row.addWidget(w)
        row.addWidget(self.slider, 1)
        row.addWidget(self.time_label)
        outer.addLayout(row)
        options = QHBoxLayout()  # a second line, so nothing is cut off in a narrow window
        options.setSpacing(8)
        options.addWidget(self.speed)
        options.addSpacing(8)
        options.addWidget(vol_icon)
        options.addWidget(self.volume)
        options.addStretch(1)
        options.addWidget(self.follow)
        outer.addLayout(options)
        self._controls = (self.back_button, self.play_button, self.fwd_button, self.slider, self.speed, self.volume)
        player.position_changed.connect(self._on_position)
        player.state_changed.connect(self.refresh)
        player.error.connect(lambda key: self._show_notice(t(key)))
        self._error = ""
        self.refresh()

    def _on_drag(self, value: int) -> None:
        self.time_label.setText(f"{fmt.clock(value)} / {fmt.clock(self.player.duration_ms)}")

    def _on_slider_action(self, _action: int) -> None:
        if not self.slider.isSliderDown():  # keyboard, wheel or a click on the groove
            QTimer.singleShot(0, lambda: self.player.seek(self.slider.sliderPosition()))

    def _on_position(self, ms: int) -> None:
        if not self.slider.isSliderDown():
            self.slider.blockSignals(True)
            self.slider.setValue(ms)
            self.slider.blockSignals(False)
            self.time_label.setText(f"{fmt.clock(ms)} / {fmt.clock(self.player.duration_ms)}")

    def _show_notice(self, text: str) -> None:
        self._error = text
        self.refresh()

    def clear_error(self) -> None:
        self._error = ""

    def refresh(self) -> None:
        p = self.player
        self.slider.setRange(0, max(0, p.duration_ms))
        for w in self._controls:
            w.setEnabled(p.enabled)
        playing = p.is_playing
        self.play_button.setIcon(icons.icon("pause" if playing else "play"))
        self.play_button.setIconSize(QSize(20, 20))
        self.play_button.setToolTip(t("PLAYER_TIP_PAUSE" if playing else "PLAYER_TIP_PLAY"))
        self.play_button.setAccessibleName(self.play_button.toolTip())
        if p.recording_active:
            text = t("PLAYER_REC_DISABLED")
        elif not p.has_audio:
            text = t("PLAYER_NO_AUDIO")
        else:
            text = self._error
        self.notice.setText(text)
        self.notice.setVisible(bool(text))
        self._on_position(p.position_ms)


class TagRow(QWidget):
    changed = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tags: list[str] = []
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(6)
        self.chips: list = []
        self.add_button = button(t("MTG_ADD_TAG"), "link", "plus")
        self.add_button.clicked.connect(self.start_add)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(t("MTG_TAG_PH"))
        self.edit.setAccessibleName(t("MTG_TAG_PH"))
        self.edit.setFixedWidth(140)
        self.edit.setMaxLength(40)
        self.edit.hide()
        self.edit.returnPressed.connect(self._commit)
        self.edit.editingFinished.connect(self._finish)
        self._lay.addWidget(self.add_button)
        self._lay.addWidget(self.edit)
        self._lay.addStretch(1)

    def tags(self) -> list[str]:
        return list(self._tags)

    def set_tags(self, tags) -> None:
        self._tags = list(tags)
        for chip in self.chips:
            self._lay.removeWidget(chip)
            chip.deleteLater()
        self.chips = []
        for i, tag in enumerate(self._tags):
            chip = button(tag, "chip", "x")
            chip.setLayoutDirection(Qt.LayoutDirection.RightToLeft)  # the x after the name
            chip.setToolTip(t("MTG_TIP_REMOVE_TAG", tag=tag))
            chip.setAccessibleName(t("MTG_TIP_REMOVE_TAG", tag=tag))
            chip.clicked.connect(lambda _c=False, name=tag: self.remove(name))
            self._lay.insertWidget(i, chip)
            self.chips.append(chip)

    def remove(self, tag: str) -> None:
        self.changed.emit([x for x in self._tags if x != tag])

    def start_add(self) -> None:
        self.add_button.hide()
        self.edit.clear()
        self.edit.show()
        self.edit.setFocus()

    def _commit(self) -> None:
        text = self.edit.text().strip()
        self.edit.clear()
        if text and text not in self._tags:
            self.changed.emit(self._tags + [text])

    def _finish(self) -> None:
        self._commit()
        self.edit.hide()
        self.add_button.show()


class MeetingPage(QWidget):
    connect_assistant_requested = Signal()

    def __init__(self, ctx: UiContext, actions: MeetingActions, player: AudioPlayer | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx, self._actions = ctx, actions
        self.player = player or AudioPlayer(self)
        self.meeting_id: int | None = None
        self.detail: MeetingDetail | None = None
        self._segments: list[SegmentRow] = []
        self._generation = 0
        self._notes_dirty = False
        self._user_scrolled_at_ms = -1
        self.banners: list[Banner] = []
        self._banner_sig: list = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        root.addWidget(self.stack)
        self.empty = EmptyState("file-text", t("MTG_EMPTY_NONE_SELECTED"))
        self.stack.addWidget(self.empty)
        body = QWidget()
        body.setProperty("role", "surface")
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.stack.addWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ---- header
        head = QVBoxLayout()
        head.setContentsMargins(16, 14, 16, 10)
        head.setSpacing(8)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.title_label = ElidedLabel("", Qt.TextElideMode.ElideRight)
        self.title_label.setProperty("role", "title")
        self.title_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.title_edit = QLineEdit()
        self.title_edit.setMaxLength(200)
        self.title_edit.hide()
        self.title_edit.returnPressed.connect(self._commit_title)
        self.title_edit.editingFinished.connect(self._commit_title)
        self.rename_button = icon_button("pencil", t("MTG_TIP_EDIT_TITLE"))
        self.rename_button.clicked.connect(self.start_rename)
        title_row.addWidget(self.title_label)
        title_row.addWidget(self.title_edit, 1)
        title_row.addWidget(self.rename_button)
        title_row.addStretch(1)
        self.copy_ai_button = QToolButton()
        self.copy_ai_button.setText(t("MTG_BTN_COPY_AI"))
        self.copy_ai_button.setProperty("kind", "primary")
        self.copy_ai_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.copy_ai_button.setIcon(icons.icon("copy", "accent.on"))
        self.copy_ai_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.copy_ai_button.setMinimumHeight(32)
        self.copy_ai_button.clicked.connect(lambda: self._actions.copy_for_ai(self.meeting_id))
        self.copy_menu = QMenu(self.copy_ai_button)
        self.copy_menu.aboutToShow.connect(self._fill_copy_menu)
        self.copy_ai_button.setMenu(self.copy_menu)
        self.export_button = button(t("MTG_BTN_EXPORT"), icon_name="download")
        self.export_menu = QMenu(self.export_button)
        for fmt_id, key in EXPORT_FORMATS:
            self.export_menu.addAction(t(key)).triggered.connect(lambda _c=False, f=fmt_id: self._actions.export(self.detail.row, f))
        self.export_button.setMenu(self.export_menu)
        self.more_button = button(t("MTG_BTN_MORE"), icon_name="ellipsis")
        self.more_menu = QMenu(self.more_button)
        self.more_menu.setToolTipsVisible(True)
        self.act_redo = self.more_menu.addAction(t("MTG_MENU_REDO"))
        self.act_redo.triggered.connect(lambda: self._actions.redo(self.detail.row))
        self.act_open_audio = self.more_menu.addAction(t("MTG_MENU_OPEN_AUDIO"))
        self.act_open_audio.triggered.connect(lambda: self._actions.open_audio_folder(self.meeting_id))
        self.more_menu.addSeparator()
        self.act_del_audio = self.more_menu.addAction(t("MTG_MENU_DEL_AUDIO"))
        self.act_del_audio.triggered.connect(self._delete_audio)
        self.act_delete = self.more_menu.addAction(t("MTG_MENU_DELETE"))
        self.act_delete.triggered.connect(lambda: self._actions.delete([self.detail.row]))
        self.more_button.setMenu(self.more_menu)
        for w in (self.copy_ai_button, self.export_button, self.more_button):
            title_row.addWidget(w)
        head.addLayout(title_row)

        info_row = QHBoxLayout()
        info_row.setSpacing(10)
        self.info_label = label("", "secondary")
        self.badge = StatusBadge()
        self.progress = QProgressBar()
        self.progress.setFixedWidth(110)
        self.progress.setTextVisible(False)
        self.engine_label = label("", "caption")
        self.consent_label = label(t("MTG_CONSENT"), "caption")
        info_row.addWidget(self.info_label)
        info_row.addWidget(self.badge)
        info_row.addWidget(self.progress)
        info_row.addWidget(self.engine_label)
        info_row.addWidget(self.consent_label)
        info_row.addStretch(1)
        head.addLayout(info_row)

        tag_row = QHBoxLayout()
        tag_row.setSpacing(12)
        self.tags = TagRow()
        self.tags.changed.connect(lambda tags: self._actions.set_tags(self.meeting_id, tags))
        self.private_box = switch(t("REC_PRIVATE"))
        self.private_box.setToolTip(t("REC_PRIVATE_TIP") + "\n" + t("REC_PRIVATE_TIP_MORE"))
        self.private_box.clicked.connect(lambda on: self._actions.set_private(self.meeting_id, on))
        tag_row.addWidget(self.tags, 1)
        tag_row.addWidget(self.private_box)
        head.addLayout(tag_row)
        self.banner_box = QVBoxLayout()
        self.banner_box.setSpacing(6)
        head.addLayout(self.banner_box)
        lay.addLayout(head)

        # ---- tabs
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.transcript = TranscriptView()
        self.transcript.setProperty("role", "plainlist")
        self.transcript_empty = EmptyState("file-text", "", t("MTG_BTN_TRANSCRIBE"))
        self.transcript_empty.clicked.connect(lambda: self._actions.transcribe(self.meeting_id))
        self.transcript_stack = QStackedWidget()
        self.transcript_stack.addWidget(self.transcript)
        self.transcript_stack.addWidget(self.transcript_empty)
        self.summaries = SummariesView()
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText(t("NOTES_PH"))
        self.notes.setAccessibleName(t("MTG_TAB_NOTES"))
        self.notes_saved = label("", "caption")
        notes_page = QWidget()
        nl = QVBoxLayout(notes_page)
        nl.setContentsMargins(16, 12, 16, 8)
        nl.setSpacing(4)
        nl.addWidget(self.notes, 1)
        nl.addWidget(self.notes_saved, 0, Qt.AlignmentFlag.AlignRight)
        self.tabs.addTab(self.transcript_stack, t("MTG_TAB_TRANSCRIPT"))
        self.tabs.addTab(self.summaries, t("MTG_TAB_SUMMARIES", n=0))
        self.tabs.addTab(notes_page, t("MTG_TAB_NOTES"))
        lay.addWidget(self.tabs, 1)
        self.player_bar = PlayerBar(self.player)
        lay.addWidget(self.player_bar)

        # ---- wiring
        self._notes_timer = QTimer(self)
        self._notes_timer.setSingleShot(True)
        self._notes_timer.setInterval(1000)
        self._notes_timer.timeout.connect(self.save_notes)
        self.notes.textChanged.connect(self._on_notes_changed)
        self.transcript.play_requested.connect(self._play_from)
        self.transcript.text_edited.connect(self._on_text_edited)
        self.transcript.rename_requested.connect(self.rename_speaker)
        self.transcript.speaker_chosen.connect(self._on_speaker_chosen)
        self.transcript.edit_started.connect(self.player.pause)
        self.transcript.scrolled_by_user.connect(self._on_user_scroll)
        self.summaries.citation_clicked.connect(self.on_citation)
        self.summaries.delete_requested.connect(self._delete_summary)
        self.summaries.copy_for_ai_requested.connect(lambda: self._actions.copy_for_ai(self.meeting_id))
        self.summaries.connect_requested.connect(self.connect_assistant_requested.emit)
        self.summaries.copied.connect(lambda: ctx.message.emit(t("SUM_COPIED")))
        self.player.position_changed.connect(self._on_position)
        self.player_bar.follow.toggled.connect(lambda on: setattr(self, "_user_scrolled_at_ms", -1))
        ctx.recorder.changed.connect(self._on_recorder)
        ctx.jobs.job_changed.connect(self._on_job)
        ctx.db.changed.connect(self.refresh)
        ctx.settings_saved.connect(self.refresh)
        self._actions.deleting.connect(self._on_deleting)
        self._actions.deleted.connect(self._on_deleted)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self.transcript, activated=self.player.toggle, context=Qt.ShortcutContext.WidgetShortcut)
        for seq, delta in (("Ctrl+Left", -10_000), ("Ctrl+Right", 10_000)):
            QShortcut(QKeySequence(seq), self, activated=lambda d=delta: self.player.skip(d), context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._on_recorder()

    # ---- loading
    def show_meeting(self, meeting_id: int | None, highlight: str = "") -> None:
        if meeting_id == self.meeting_id:
            if highlight:
                self.transcript.highlight(highlight)
            return
        self.save_notes()
        self.transcript.commit_edit()
        self.player.stop()
        self.player_bar.clear_error()
        self.meeting_id = meeting_id
        self.detail = None
        self._segments = []
        self._banner_sig = []
        if meeting_id is None:
            self.player.load(None)
            self.stack.setCurrentIndex(0)
            return
        self._load(first=True, highlight=highlight)

    def refresh(self) -> None:
        if self.meeting_id is not None:
            self._load(first=False)

    def _load(self, first: bool, highlight: str = "") -> None:
        meeting_id = self.meeting_id
        self._generation += 1
        generation = self._generation
        repo = self._ctx.repo

        def work():
            detail = repo.get_meeting(meeting_id)
            segments = repo.get_segments(meeting_id) if detail.row.has_transcript else []
            deleted_at = repo.get_state(AUDIO_DELETED_KEY.format(id=meeting_id)) if detail.row.audio_state == AudioState.DELETED else None
            voices = self._ctx.services.voices
            voices.look(meeting_id)
            return detail, segments, repo.list_summaries(meeting_id), deleted_at, voices.hints(meeting_id)

        def failed(error: BaseException) -> None:
            if generation == self._generation and self.meeting_id == meeting_id:
                log.info("meeting %s could not be loaded: %r", meeting_id, error)
                self.show_meeting(None)

        bridge.run_async(work, lambda r: self._loaded(generation, first, highlight, *r), failed)

    def _loaded(self, generation: int, first: bool, highlight: str, detail: MeetingDetail, segments, summaries, deleted_at, hints) -> None:
        if generation != self._generation or detail.row.id != self.meeting_id:
            return
        old = self.detail
        self.detail = detail
        self._deleted_at = deleted_at
        self._voice_hints = hints
        row = detail.row
        self.stack.setCurrentIndex(1)
        if segments != self._segments or first or (old and old.speakers != detail.speakers):
            if self.transcript.editor() is None:
                self._segments = list(segments)
                self.transcript.set_content(segments, detail.speakers, detail.events)
        self.summaries.set_summaries(summaries, row.has_transcript)
        self.tabs.setTabText(1, t("MTG_TAB_SUMMARIES", n=len(summaries)))
        if first or not self._notes_dirty and not self.notes.hasFocus():
            self.notes.blockSignals(True)
            if self.notes.toPlainText() != detail.notes:
                self.notes.setPlainText(detail.notes)
            self.notes.blockSignals(False)
            self._notes_dirty = False
            if first:
                self.notes_saved.setText("")
        has_audio = row.audio_state in (AudioState.FINAL, AudioState.JOURNAL) and row.status not in (MeetingStatus.RECORDING, MeetingStatus.SAVING)
        if first or (old is None) or (old.row.audio_state != row.audio_state) or (old.row.status != row.status and not self.player.is_playing
                                                                                 and has_audio != self.player.has_audio):
            self.player.load(detail.audio_dir if has_audio else None, row.duration_ms)
        self._show_header()
        if first:
            self.tabs.setCurrentIndex(0)
        if highlight:
            self.transcript.highlight(highlight)

    # ---- header
    def _show_header(self) -> None:
        d = self.detail
        row = d.row
        if not self.title_edit.isVisible():
            self.title_label.set_full_text(row.title)
        when = fmt.parse_utc(row.started_at)
        bits = [fmt.datetime_long(when)]
        if row.status != MeetingStatus.RECORDING:
            bits.append(fmt.duration_short(row.duration_ms))
        bits.append(status.meeting_engine_text(row))
        self.info_label.setText(" · ".join(bits))
        minutes = self._ctx.settings().engine.remote.max_minutes
        view = status.meeting_status(row, where="P", minutes=minutes)
        self.badge.set_view(view)
        job = row.active_job
        job_view = status.job_status(job, where="P", minutes=minutes) if job is not None and job.state != JobState.FAILED else None
        busy = bool(job_view and job_view.busy) or view.busy
        self.progress.setVisible(busy)
        if busy:
            p = (job_view or view).progress
            self.progress.setRange(0, 0 if p is None else 100)
            if p is not None:
                self.progress.setValue(round(p * 100))
        line = job_view.engine_line if job_view and busy else ""
        self.engine_label.setText(line)
        self.engine_label.setVisible(bool(line))
        self.consent_label.setVisible(row.consent_given)
        self.tags.set_tags(row.tags)
        self.private_box.setChecked(row.is_private)
        recording = row.status == MeetingStatus.RECORDING
        self.copy_ai_button.setEnabled(row.has_transcript)
        self.copy_ai_button.setToolTip(t("MTG_TIP_COPY_AI") if row.has_transcript else t("COPY_AI_NO_TRANSCRIPT"))
        self.export_button.setEnabled(not recording)
        can_redo = self._actions.can_redo(row)
        self.act_redo.setEnabled(can_redo)
        self.act_redo.setToolTip("" if can_redo else t("REDO_NO_AUDIO"))
        has_files = row.audio_state in (AudioState.FINAL, AudioState.JOURNAL)
        self.act_open_audio.setEnabled(has_files)
        self.act_del_audio.setEnabled(row.audio_state == AudioState.FINAL and not recording and row.status != MeetingStatus.SAVING)
        self.act_delete.setEnabled(not recording)
        self.act_delete.setToolTip(t("DEL_RECORDING_TIP") if recording else "")
        self._show_banners()
        self._show_transcript_state()

    def _banner_specs(self) -> list[tuple]:
        """(key, kind, text, [(button text, action)])"""
        d = self.detail
        row, job = d.row, d.row.active_job
        minutes = self._ctx.settings().engine.remote.max_minutes
        out: list[tuple] = []
        a = self._actions
        can_local = job is not None and job.engine != "local"
        if job is not None and job.state == JobState.FAILED:
            buttons = [(t("MTG_BTN_TRY_AGAIN"), lambda: a.retry(job))]
            if can_local:
                buttons.append((t("MTG_BTN_USE_LOCAL"), lambda: a.use_local(job)))
            out.append(("failed", "error", t("MTG_BANNER_FAILED", reason=status.reason_text(job, minutes)), buttons))
        elif job is not None and job.state == JobState.RETRY_WAIT:
            when = fmt.hm(fmt.parse_utc(job.next_attempt_at)) if job.next_attempt_at else "?"
            buttons = [(t("MTG_BTN_TRY_NOW"), lambda: a.retry(job))]
            if can_local:
                buttons.append((t("MTG_BTN_USE_LOCAL"), lambda: a.use_local(job)))
            out.append(("retry", "warn", t("MTG_BANNER_RETRY", reason=status.reason_text(job, minutes), time=when,
                                           n=min(job.attempt + 1, job.max_attempts), max=job.max_attempts), buttons))
        elif job is not None and job.state == JobState.NEEDS_OK:
            out.append(("needs_ok", "warn", t("MTG_BANNER_NEEDS_OK"), [(t("MTG_BTN_REVIEW"), lambda: a.review_upload(job, row))]))
        elif job is not None and row.has_transcript:
            out.append(("redoing", "info", t("MTG_BANNER_REDOING"), []))
        for ev in d.events:
            if ev.kind == "disk_stop":
                out.append(("disk_stop", "warn", t("MTG_BANNER_DISK_STOP", time=fmt.clock(ev.t_ms)), []))
            elif ev.kind == "stopped" and (ev.detail or {}).get("reason") in ("error", "max_hours"):
                key = "MTG_BANNER_STOP_ERROR" if ev.detail["reason"] == "error" else "MTG_BANNER_STOP_MAX_HOURS"
                out.append(("stopped", "warn", t(key, time=fmt.clock(ev.t_ms)), []))
            elif ev.kind == "slept":
                out.append(("slept", "warn", t("MTG_BANNER_SLEPT", duration=fmt.duration_words((ev.detail or {}).get("seconds") or 0), time=fmt.clock(ev.t_ms)), []))
            elif ev.kind == "silent_stream":
                if ev.stream == StreamKind.SYSTEM:
                    out.append(("silent_spk", "warn", t("MTG_BANNER_SILENT_SPK"), [(t("REC_WARN_SILENT_BTN"), lambda: self._ctx.show_settings.emit("audio"))]))
                elif (ev.detail or {}).get("had_device", True):
                    out.append(("silent_mic", "warn", t("MTG_BANNER_SILENT_MIC"), [(t("REC_WARN_SILENT_BTN"), lambda: self._ctx.show_settings.emit("audio"))]))
                else:
                    out.append(("no_mic", "info", t("MTG_BANNER_NO_MIC"), []))
        if d.unseparated:
            out.append(("unseparated", "warn", t("MTG_BANNER_UNSEPARATED"), []))
        if d.echo_lines:
            out.append(("echo", "info", t("MTG_BANNER_ECHO", n=d.echo_lines), []))
        renamed = next((e for e in reversed(d.events) if e.kind == "title_changed"), None)
        if renamed is not None:
            before, after = str(renamed.detail.get("old") or ""), str(renamed.detail.get("new") or "")
            if before and before != after and after == row.title:
                out.append(("title", "info", t("MTG_BANNER_TITLE", old=before),
                            [(t("MTG_BTN_TITLE_BACK"), lambda: self._answer_title(before)), (t("MTG_BTN_TITLE_KEEP"), lambda: self._answer_title(after))]))
        names = {s.key: s.name for s in d.speakers}
        for key, name in list(self._voice_hints.items())[:2]:  # more would hide the transcript; the next one comes after an answer
            out.append((f"voice_{key}", "info", t("VOICE_HINT", speaker=names.get(key, key), name=name),
                        [(t("VOICE_YES", name=name), lambda k=key, n=name: self._set_speaker_name(k, n)), (t("VOICE_NO"), lambda k=key: self._refuse_voice(k))]))
        if row.was_recovered:
            ev = next((e for e in d.events if e.kind == "recovered"), None)
            lost = (ev.detail or {}).get("lost_seconds") if ev else None
            seconds = max(1, round(lost if lost is not None else self._ctx.settings().recording.flush_seconds))
            out.append(("recovered", "warn", t("MTG_BANNER_RECOVERED", seconds=seconds, time=fmt.clock(ev.t_ms if ev else row.duration_ms)), []))
        if row.audio_state == AudioState.DELETED:
            if self._deleted_at:
                text = t("MTG_BANNER_NO_AUDIO", date=fmt.date_long(fmt.parse_utc(self._deleted_at)))
            else:  # deleted by the retention rule or an older version: the date is not stored
                text = t("MTG_BANNER_NO_AUDIO", date="?").replace(" on ?", "")
            out.append(("no_audio", "info", text, []))
        elif row.audio_state == AudioState.MISSING:
            out.append(("audio_missing", "warn", t("MTG_BANNER_AUDIO_MISSING"), []))
        return out

    def _answer_title(self, title: str) -> None:
        """The user keeps the assistant's title or puts the old one back. Both answers end the question."""
        repo, mid = self._ctx.repo, self.detail.row.id
        try:
            repo.update_meeting(mid, title=title)
            repo.add_events(mid, [MeetingEvent(t_ms=0, kind="title_changed", detail={"old": title, "new": title})])
        except Exception as e:  # noqa: BLE001
            log.warning("title not saved: %r", e)
            self._ctx.message.emit(t("ERR_DB_LOCKED"))
        self._ctx.changed()

    def _show_banners(self) -> None:
        specs = self._banner_specs()
        job = self.detail.row.active_job
        sig = [(k, text, job.id if job else None, job.state if job else None) for k, _kind, text, _b in specs]
        if sig == self._banner_sig:
            return
        self._banner_sig = sig
        for b in self.banners:
            self.banner_box.removeWidget(b)
            b.deleteLater()
        self.banners = []
        for key, kind, text, buttons in specs:
            banner = Banner(kind, text, key=key)
            for btn_text, slot in buttons:
                banner.add_button(btn_text, slot)
            self.banner_box.addWidget(banner)
            self.banners.append(banner)

    def banner_keys(self) -> list[str]:
        return [b.key for b in self.banners]

    def _show_transcript_state(self) -> None:
        row = self.detail.row
        if row.has_transcript and self._segments:
            self.transcript_stack.setCurrentIndex(0)
            return
        job = row.active_job
        show_button = False
        if row.has_transcript:
            text = t("TRX_EMPTY_NO_SPEECH")
        elif row.status == MeetingStatus.RECORDING:
            text = t("REC_STATE_RECORDING")
        elif row.status == MeetingStatus.SAVING:
            text = t("STATUS_SAVING")
        elif job is not None and job.state == JobState.RUNNING:
            text = t("TRX_EMPTY_WORKING")
        elif job is not None and job.state == JobState.FAILED:
            text = t("TRX_EMPTY_FAILED")
        elif job is not None:
            text = t("TRX_EMPTY_WAITING")
        else:
            text = t("STATUS_NONE")
            show_button = row.audio_state == AudioState.FINAL
        self.transcript_empty.set_text(text)
        self.transcript_empty.button.setVisible(show_button)
        self.transcript_stack.setCurrentIndex(1)

    def _fill_copy_menu(self) -> None:
        self.copy_menu.clear()
        try:
            templates = self._ctx.repo.list_templates()
        except Exception:  # noqa: BLE001
            templates = []
        for tpl in templates:
            act = self.copy_menu.addAction(t("MTG_MENU_COPY_WITH", template=tpl.name))
            act.triggered.connect(lambda _c=False, slug=tpl.slug: self._actions.copy_for_ai(self.meeting_id, slug))
        self.copy_menu.addSeparator()
        self.copy_menu.addAction(t("MTG_MENU_COPY_PLAIN")).triggered.connect(lambda: self._actions.copy_transcript_only(self.meeting_id))

    # ---- title
    def start_rename(self) -> None:
        if self.detail is None:
            return
        self.title_edit.setText(self.detail.row.title)
        self.title_label.hide()
        self.rename_button.hide()
        self.title_edit.show()
        self.title_edit.setFocus()
        self.title_edit.selectAll()

    def _commit_title(self) -> None:
        if not self.title_edit.isVisible():
            return
        text = self.title_edit.text().strip()
        self.title_edit.hide()
        self.title_label.show()
        self.rename_button.show()
        if self.detail is not None and text and text != self.detail.row.title:
            self.title_label.set_full_text(text)
            self._actions.rename(self.meeting_id, text)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and self.title_edit.isVisible():
            self.title_edit.setText(self.detail.row.title if self.detail else "")
            self._commit_title()
        else:
            super().keyPressEvent(event)

    # ---- notes (saved by themselves one second after the last key)
    def _on_notes_changed(self) -> None:
        self._notes_dirty = True
        self.notes_saved.setText("")
        self._notes_timer.start()

    def save_notes(self) -> None:
        self._notes_timer.stop()
        if not self._notes_dirty or self.meeting_id is None:
            return
        self._notes_dirty = False
        try:
            self._ctx.repo.update_meeting(self.meeting_id, notes=self.notes.toPlainText())
        except Exception as e:  # noqa: BLE001
            log.warning("notes not saved: %r", e)
            self._notes_dirty = True
            self._ctx.message.emit(t("ERR_DB_LOCKED"))
            return
        self.notes_saved.setText(t("NOTES_SAVED"))

    # ---- transcript
    def _on_text_edited(self, segment_id: int, text: str) -> None:
        try:
            self._ctx.repo.update_segment_text(segment_id, text)
        except Exception as e:  # noqa: BLE001
            log.warning("line not saved: %r", e)
            self._ctx.message.emit(t("ERR_DB_LOCKED"))
            self._segments = []
            self.refresh()
            return
        self._segments = self.transcript.tmodel.segments()
        self._ctx.changed()

    def rename_speaker(self, seg: SegmentRow) -> bool:
        if self.detail is None:
            return False
        others = [sp.name for sp in self.detail.speakers if sp.id != seg.speaker_id]
        count = sum(1 for s in self._segments if s.speaker_id == seg.speaker_id)
        voices = self._ctx.services.voices
        known = [n for n in voices.names() if n not in others] if voices.enabled() else []
        dlg = dialogs.RenameSpeakerDialog(self.window(), seg.speaker_name, count, others, known)
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.name == seg.speaker_name:
            return False
        same = next((sp for sp in self.detail.speakers if sp.id != seg.speaker_id and sp.name.lower() == dlg.name.lower()), None)
        if same is not None:
            return self._merge(seg, same, count)
        return self._set_speaker_name(seg.speaker_key, dlg.name)

    def _merge(self, seg: SegmentRow, into, count: int) -> bool:
        if not dialogs.ask_text("SPK_MERGE", self.window(), t("SPK_MERGE_TITLE"), name=seg.speaker_name, other=into.name, n=count):
            return False
        return self._change_speakers(self._ctx.repo.merge_speakers, seg.speaker_id, into.id)

    def _on_speaker_chosen(self, segment_ids: list[int], speaker) -> None:
        self._change_speakers(self._ctx.repo.set_lines_speaker, segment_ids, speaker.id if speaker is not None else None)

    def _change_speakers(self, change, *args) -> bool:
        try:
            change(self.meeting_id, *args)
        except Exception as e:  # noqa: BLE001
            log.warning("speakers not changed: %r", e)
            self._ctx.message.emit(t("ERR_DB_LOCKED"))
            return False
        self._ctx.changed()
        return True

    def _set_speaker_name(self, key: str, name: str) -> bool:
        """Only this meeting changes; the user's own name for new meetings is in Settings, General."""
        try:
            self._ctx.repo.rename_speaker(self.meeting_id, key, name)
            self._ctx.services.voices.learn(self.meeting_id, key, name)
        except Exception as e:  # noqa: BLE001
            log.warning("speaker not renamed: %r", e)
            self._ctx.message.emit(t("ERR_DB_LOCKED"))
            return False
        self._ctx.changed()
        return True

    def _refuse_voice(self, key: str) -> None:
        try:
            self._ctx.services.voices.refuse(self.meeting_id, key)
        except Exception as e:  # noqa: BLE001
            log.warning("answer not saved: %r", e)
            self._ctx.message.emit(t("ERR_DB_LOCKED"))
        self._ctx.changed()

    def _play_from(self, ms: int) -> None:
        self._user_scrolled_at_ms = -1
        if self.player.enabled:
            self.player_bar.clear_error()
            self.player.play_from(ms)
        else:
            self.transcript.tmodel.set_current_time(ms)

    def _on_user_scroll(self) -> None:
        # Following stops while the user reads elsewhere; it starts again at the next click on a line.
        if self.player.is_playing:
            self._user_scrolled_at_ms = self.player.position_ms

    def _on_position(self, ms: int) -> None:
        if self.detail is None or not self._segments:
            return
        follow = self.player_bar.follow.isChecked() and self.player.is_playing and self._user_scrolled_at_ms < 0
        self.transcript.set_position(ms, follow)

    def on_citation(self, ms: int) -> bool:
        """A click on [HH:MM:SS] in a summary: show that line and play from there (SUM-5)."""
        if self.detail is None or not self._segments or ms > max(self.detail.row.duration_ms, self._segments[-1].end_ms):
            self._ctx.message.emit(t("SUM_CITE_MISSING"))
            return False
        self.tabs.setCurrentIndex(0)
        self.transcript.jump_to_time(ms)
        if self.player.enabled:
            self.player.play_from(ms)
        return True

    # ---- other actions
    def _delete_summary(self, summary_id: int) -> None:
        if not dialogs.ask_text("SUM_DELETE_CONFIRM", self.window(), t("SUM_DELETE_TITLE"), danger=True):
            return
        try:
            self._ctx.repo.delete_summary(summary_id)
        except Exception as e:  # noqa: BLE001
            log.warning("summary not deleted: %r", e)
            self._ctx.message.emit(t("ERR_DB_LOCKED"))
            return
        self._ctx.changed()

    def _delete_audio(self) -> None:
        row = self.detail.row
        self.player.stop()
        if self._actions.delete_audio(row):
            try:
                now = datetime.now(timezone.utc).isoformat(timespec="seconds")
                self._ctx.repo.set_state(AUDIO_DELETED_KEY.format(id=row.id), now)
            except Exception as e:  # noqa: BLE001
                log.info("deletion date not stored: %r", e)

    def _on_deleting(self, meeting_id: int) -> None:
        if meeting_id == self.meeting_id:
            self.player.stop()

    def _on_deleted(self, meeting_id: int) -> None:
        if meeting_id == self.meeting_id:
            self._notes_dirty = False
            self.show_meeting(None)

    def _on_recorder(self) -> None:
        self.player.set_recording_active(self._ctx.recorder.is_active)

    def _on_job(self, change) -> None:
        job: JobInfo = change.job
        if self.detail is None or job.meeting_id != self.meeting_id or change.transcript_saved:
            return
        if job.state in (JobState.DONE, JobState.CANCELLED):
            self.refresh()
            return
        row = self.detail.row
        new_status = row.status
        if not row.has_transcript and row.status not in (MeetingStatus.RECORDING, MeetingStatus.SAVING):
            new_status = MeetingStatus(job.state.value)
        self.detail = replace(self.detail, row=replace(row, active_job=job, status=new_status))
        self._show_header()
