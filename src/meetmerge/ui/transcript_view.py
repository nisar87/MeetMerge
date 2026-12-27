"""The transcript (UI-SPEC 3.4): one painted row per line (time, speaker in the speaker's colour,
wrapping text), event rows between them, click to play, in-place text correction, speaker rename,
copy. A 3-hour meeting has thousands of rows, so there is a model and a delegate, not a widget per
row. OWNER: D.
"""
from __future__ import annotations

import bisect
from dataclasses import replace

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut, QTextLayout, QTextOption
from PySide6.QtWidgets import QAbstractItemView, QListView, QMenu, QPlainTextEdit, QStyle, QStyledItemDelegate, QWidget

from ..contracts.types import SPEAKER_ME, MeetingEvent, SegmentRow, Speaker, StreamKind
from . import fmt, icons, theme
from .texts import t
from .widgets import copy_text

SEG_ROLE = Qt.ItemDataRole.UserRole + 1  # SegmentRow or None
EVENT_ROLE = Qt.ItemDataRole.UserRole + 2  # event text or None
TIME_W, SPEAKER_W, PAD, MIN_ROW_H = 72, 120, 12, 36
LINE_FACTOR = 1.4


def event_text(event: MeetingEvent) -> str:
    """The caption of an event row (EVT_*), or '' for events that are not shown."""
    stream = t("REC_LBL_SPEAKER") if event.stream == StreamKind.SYSTEM else t("REC_LBL_MIC")
    d = event.detail or {}
    if event.kind == "device_changed":
        name = d.get("new") or d.get("new_name") or d.get("device") or d.get("name") or ""
        return t("EVT_DEVICE_CHANGED", stream=stream, device=name) if name else t("EVT_DEVICE_LOST", stream=stream)
    if event.kind == "stream_lost":
        return t("EVT_DEVICE_LOST", stream=stream)
    if event.kind == "paused":
        ms = d.get("paused_ms") or d.get("duration_ms") or (d.get("seconds") or 0) * 1000
        if ms:
            return t("EVT_PAUSED", duration=fmt.duration_words(ms / 1000))
        return t("EVT_PAUSED", duration="").replace(" for ", "").strip()
    if event.kind == "slept":
        return t("EVT_SLEPT", duration=fmt.duration_words(d.get("seconds") or 0))
    if event.kind == "recovered":
        return t("EVT_RECOVERED")
    return ""


def line_text(seg: SegmentRow) -> str:
    """What Copy puts on the clipboard: '[00:00:15] Speaker 2: text'."""
    return f"[{fmt.clock(seg.start_ms)}] {seg.speaker_name}: {seg.text}"


class TranscriptModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[tuple[int, SegmentRow | None, str]] = []  # (time ms, segment or None, event text)
        self._starts: list[int] = []
        self._seg_rows: list[int] = []
        self._colours: dict[int, int] = {}
        self.current_row = -1
        self.highlight: tuple[str, ...] = ()

    def set_content(self, segments: list[SegmentRow], speakers: list[Speaker], events: list[MeetingEvent]) -> None:
        self.beginResetModel()
        items: list[tuple[int, SegmentRow | None, str]] = [(s.start_ms, s, "") for s in segments]
        for ev in events:
            text = event_text(ev)
            if text:
                items.append((ev.t_ms, None, text))
        items.sort(key=lambda it: (it[0], it[1] is not None))
        self._items = items
        self._index()
        self._colours = {}
        n = 1
        for sp in speakers:  # 'Me' always gets the first colour
            if sp.key == SPEAKER_ME:
                self._colours[sp.id] = 0
            else:
                self._colours[sp.id] = n
                n += 1
        self.current_row = -1
        self.endResetModel()

    def _index(self) -> None:
        self._seg_rows = [i for i, it in enumerate(self._items) if it[1] is not None]
        self._starts = [self._items[i][0] for i in self._seg_rows]

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def segments(self) -> list[SegmentRow]:
        return [it[1] for it in self._items if it[1] is not None]

    def colour_index(self, speaker_id: int) -> int:
        return self._colours.get(speaker_id, 1)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        ms, seg, ev = self._items[index.row()]
        if role == SEG_ROLE:
            return seg
        if role == EVENT_ROLE:
            return ev if seg is None else None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.AccessibleTextRole):
            return f"{fmt.clock(ms)} {ev}" if seg is None else f"{fmt.clock(ms)}, {seg.speaker_name}: {seg.text}"
        if role == Qt.ItemDataRole.ToolTipRole and seg is not None:
            return t("TRX_TIP_PLAY_LINE")
        return None

    def flags(self, index: QModelIndex):
        if index.isValid() and self._items[index.row()][1] is None:
            return Qt.ItemFlag.NoItemFlags  # event rows: not clickable, not editable
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def row_at_time(self, ms: int) -> int:
        """The row of the line that is spoken at `ms` (the last line that starts at or before it)."""
        i = bisect.bisect_right(self._starts, ms) - 1
        return self._seg_rows[i] if i >= 0 else (self._seg_rows[0] if self._seg_rows else -1)

    def set_current_time(self, ms: int | None) -> int:
        row = -1 if ms is None else self.row_at_time(ms)
        if row != self.current_row:
            old, self.current_row = self.current_row, row
            for r in (old, row):
                if 0 <= r < len(self._items):
                    idx = self.index(r)
                    self.dataChanged.emit(idx, idx)
        return row

    def replace_segment(self, seg: SegmentRow) -> None:
        for i, it in enumerate(self._items):
            if it[1] is not None and it[1].id == seg.id:
                self._items[i] = (it[0], seg, "")
                idx = self.index(i)
                self.dataChanged.emit(idx, idx)
                return

    def set_highlight(self, words: tuple[str, ...]) -> None:
        self.highlight = tuple(w.lower() for w in words if w)
        if self._items:
            self.dataChanged.emit(self.index(0), self.index(len(self._items) - 1))

    def first_match_row(self) -> int:
        if not self.highlight:
            return -1
        for i, it in enumerate(self._items):
            if it[1] is not None and self.matches(it[1]):
                return i
        return -1

    def matches(self, seg: SegmentRow) -> bool:
        low = seg.text.lower()
        return bool(self.highlight) and all(w in low for w in self.highlight)


def _layout(text: str, font: QFont, width: int) -> tuple[QTextLayout, float]:
    """Wrapped text with 1.4 line spacing (QSS cannot set line height)."""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    step = QFontMetrics(font).height() * LINE_FACTOR
    y = 0.0
    layout.beginLayout()
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(max(40, width))
        line.setPosition(QPointF(0, y + (step - line.height()) / 2))
        y += step
    layout.endLayout()
    return layout, y


class TranscriptDelegate(QStyledItemDelegate):
    def __init__(self, view: "TranscriptView") -> None:
        super().__init__(view)
        self._view = view
        self._heights: dict[tuple[int, int, str], int] = {}

    def body_font(self, base: QFont) -> QFont:
        f = QFont(base)
        f.setPixelSize(theme.SIZE["body"])
        return f

    def text_rect(self, rect: QRect) -> QRect:
        return QRect(rect.left() + PAD + TIME_W + SPEAKER_W, rect.top() + 6, rect.width() - (2 * PAD + TIME_W + SPEAKER_W) - 28, rect.height() - 12)

    def sizeHint(self, option, index) -> QSize:
        seg: SegmentRow | None = index.data(SEG_ROLE)
        width = self._view.viewport().width()
        if seg is None:
            return QSize(width, 32)
        text_w = width - (2 * PAD + TIME_W + SPEAKER_W) - 28
        key = (seg.id, text_w, seg.text)
        h = self._heights.get(key)
        if h is None:
            _, text_h = _layout(seg.text, self.body_font(option.font), text_w)
            h = max(MIN_ROW_H, int(text_h) + 12)
            if len(self._heights) > 20_000:
                self._heights.clear()
            self._heights[key] = h
        return QSize(width, h)

    def paint(self, p: QPainter, option, index) -> None:
        p.save()
        rect: QRect = option.rect
        model: TranscriptModel = index.model()
        seg: SegmentRow | None = index.data(SEG_ROLE)
        font = self.body_font(option.font)
        caption = QFont(font)
        caption.setPixelSize(theme.SIZE["caption"])
        if seg is None:  # event row: centred caption with rules either side
            text = f"{fmt.clock(model._items[index.row()][0])}  {index.data(EVENT_ROLE)}"
            p.setFont(caption)
            p.setPen(QColor(theme.tok("text.secondary")))
            tw = QFontMetrics(caption).horizontalAdvance(text) + 16
            cx = rect.center().x()
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
            p.setPen(QPen(QColor(theme.tok("border")), 1))
            y = rect.center().y()
            p.drawLine(rect.left() + PAD, y, cx - tw // 2, y)
            p.drawLine(cx + tw // 2, y, rect.right() - PAD, y)
            p.restore()
            return
        current = index.row() == model.current_row
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if current or selected:
            p.fillRect(rect, QColor(theme.tok("bg.selected")))
        elif model.matches(seg):
            p.fillRect(rect, QColor(theme.tok("warn.bg")))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.fillRect(rect, QColor(theme.tok("bg.subtle")))
        if current:  # a bar as well as a tint: never colour alone
            p.fillRect(QRect(rect.left(), rect.top(), 3, rect.height()), QColor(theme.tok("accent")))
        if selected and option.state & QStyle.StateFlag.State_HasFocus:
            p.setPen(QPen(QColor(theme.tok("accent")), 2))
            p.drawRect(rect.adjusted(1, 1, -1, -1))
        line_h = int(QFontMetrics(font).height() * LINE_FACTOR)
        top = rect.top() + 6
        p.setFont(caption)
        p.setPen(QColor(theme.tok("text.secondary")))
        p.drawText(QRect(rect.left() + PAD, top, TIME_W - 8, line_h), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, fmt.clock(seg.start_ms))
        if seg.is_edited:
            p.drawText(QRect(rect.left() + PAD, top + line_h - 4, TIME_W - 8, 16), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, t("TRX_EDITED"))
        strong = QFont(font)
        strong.setWeight(QFont.Weight.DemiBold)
        p.setFont(strong)
        p.setPen(QColor(theme.speaker_colour(model.colour_index(seg.speaker_id))))
        name_rect = QRect(rect.left() + PAD + TIME_W, top, SPEAKER_W - 10, line_h)
        p.drawText(name_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(strong).elidedText(seg.speaker_name, Qt.TextElideMode.ElideRight, name_rect.width()))
        if index.row() != self._view.editing_row():
            tr = self.text_rect(rect)
            layout, _ = _layout(seg.text, font, tr.width())
            p.setPen(QColor(theme.tok("text.primary")))
            layout.draw(p, QPointF(tr.left(), tr.top()))
        if selected:
            p.drawPixmap(rect.right() - 28, rect.top() + 10, icons.token_pixmap("pencil", "text.secondary", 16))
        p.restore()


class _LineEditor(QPlainTextEdit):
    commit = Signal()
    cancel = Signal()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.commit.emit()
        elif event.key() == Qt.Key.Key_Escape:
            self.cancel.emit()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if event.reason() != Qt.FocusReason.PopupFocusReason:  # its own right-click menu (Cut, Paste) is not leaving
            self.commit.emit()


class TranscriptView(QListView):
    play_requested = Signal(int)  # start_ms of the clicked line
    text_edited = Signal(int, str)  # segment id, new text
    rename_requested = Signal(object)  # SegmentRow whose speaker should be renamed
    speaker_chosen = Signal(object, object)  # [segment ids], Speaker or None (somebody new)
    edit_started = Signal()
    scrolled_by_user = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tmodel = TranscriptModel(self)
        self.setModel(self.tmodel)
        self._delegate = TranscriptDelegate(self)
        self.setItemDelegate(self._delegate)
        self.setMouseTracking(True)
        self.setUniformItemSizes(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setAccessibleName(t("MTG_TAB_TRANSCRIPT"))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)
        self._editor: _LineEditor | None = None
        self._edit_row = -1
        self._auto_scroll = False
        self._speakers: list = []
        self.verticalScrollBar().actionTriggered.connect(lambda _a: self.scrolled_by_user.emit())
        for seq, slot in ((QKeySequence(Qt.Key.Key_F2), self.edit_current), (QKeySequence.StandardKey.Copy, self.copy_selected),
                          (QKeySequence(Qt.Key.Key_Return), self.play_current), (QKeySequence(Qt.Key.Key_Enter), self.play_current)):
            QShortcut(seq, self, activated=slot, context=Qt.ShortcutContext.WidgetShortcut)

    # ---- content
    def set_content(self, segments, speakers, events) -> None:
        self.cancel_edit()
        same_lines = [s.id for s in segments] == [s.id for s in self.tmodel.segments()]
        scroll, row = self.verticalScrollBar().value(), self.currentIndex().row()
        self._speakers = list(speakers)
        self.tmodel.set_content(list(segments), list(speakers), list(events))
        if same_lines and segments:  # a name or a line changed: the user stays where they are
            if row >= 0:
                self.setCurrentIndex(self.tmodel.index(row))
            self.doItemsLayout()
            self.verticalScrollBar().setValue(scroll)

    def editing_row(self) -> int:
        return self._edit_row

    def set_position(self, ms: int | None, follow: bool) -> None:
        row = self.tmodel.set_current_time(ms)
        if follow and row >= 0 and self._editor is None:
            self.scrollTo(self.tmodel.index(row), QAbstractItemView.ScrollHint.EnsureVisible)

    def jump_to_time(self, ms: int) -> int:
        """Scroll to the line at `ms` and make it the current row. Returns the row, -1 if there is none."""
        row = self.tmodel.row_at_time(ms)
        if row >= 0:
            self.tmodel.set_current_time(ms)
            index = self.tmodel.index(row)
            self.setCurrentIndex(index)
            self.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)
        return row

    def highlight(self, query: str) -> None:
        """After a search: tint the matching rows and scroll to the first one."""
        self.tmodel.set_highlight(tuple(query.split()))
        row = self.tmodel.first_match_row()
        if row >= 0:
            self.scrollTo(self.tmodel.index(row), QAbstractItemView.ScrollHint.PositionAtCenter)

    # ---- mouse and keys
    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() != Qt.MouseButton.LeftButton or event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return
        index = self.indexAt(event.position().toPoint())
        seg = index.data(SEG_ROLE) if index.isValid() else None
        if seg is None:
            return
        x = event.position().x()
        if PAD + TIME_W <= x < PAD + TIME_W + SPEAKER_W:
            self._speaker_menu(seg).exec(self.viewport().mapToGlobal(event.position().toPoint()))
        elif x >= self.viewport().width() - 34 and self.selectionModel().isSelected(index):
            self.edit_row(index.row())
        else:
            self.play_requested.emit(seg.start_ms)

    def mouseDoubleClickEvent(self, event) -> None:
        index = self.indexAt(event.position().toPoint())
        if index.isValid() and index.data(SEG_ROLE) is not None and event.position().x() >= PAD + TIME_W + SPEAKER_W:
            self.edit_row(index.row())
        else:
            super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:
        self.scrolled_by_user.emit()
        super().wheelEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.scheduleDelayedItemsLayout()

    def play_current(self) -> None:
        seg = self.currentIndex().data(SEG_ROLE) if self.currentIndex().isValid() else None
        if seg is not None:
            self.play_requested.emit(seg.start_ms)

    def copy_selected(self) -> None:
        rows = sorted(i.row() for i in self.selectionModel().selectedIndexes())
        lines = [line_text(self.tmodel.index(r).data(SEG_ROLE)) for r in rows if self.tmodel.index(r).data(SEG_ROLE) is not None]
        if lines:
            copy_text("\n".join(lines))

    def _speaker_menu(self, seg: SegmentRow) -> QMenu:
        menu = QMenu(self)
        menu.addAction(icons.icon("user"), t("TRX_MENU_RENAME_SPK")).triggered.connect(lambda _c=False: self.rename_requested.emit(seg))
        chosen = [s.id for s in (i.data(SEG_ROLE) for i in self.selectionModel().selectedIndexes()) if s is not None]
        ids = chosen if seg.id in chosen else [seg.id]
        by = menu.addMenu(t("TRX_MENU_SAID_BY") if len(ids) == 1 else t("TRX_MENU_SAID_BY_MANY", n=len(ids)))
        for sp in self._speakers:
            if sp.id != seg.speaker_id or len(ids) > 1:
                by.addAction(sp.name).triggered.connect(lambda _c=False, s=sp: self.speaker_chosen.emit(ids, s))
        by.addAction(t("TRX_MENU_SAID_BY_NEW")).triggered.connect(lambda _c=False: self.speaker_chosen.emit(ids, None))
        return menu

    def build_menu(self, seg: SegmentRow, row: int) -> QMenu:
        menu = self._speaker_menu(seg)
        menu.addAction(icons.icon("pencil"), t("TRX_TIP_EDIT")).triggered.connect(lambda _c=False: self.edit_row(row))
        menu.addAction(icons.icon("copy"), t("TRX_MENU_COPY_LINE")).triggered.connect(lambda _c=False: copy_text(line_text(seg)))
        return menu

    def _context_menu(self, pos) -> None:
        index = self.indexAt(pos)
        seg = index.data(SEG_ROLE) if index.isValid() else None
        if seg is not None:
            self.build_menu(seg, index.row()).exec(self.viewport().mapToGlobal(pos))

    # ---- editing a line (UI-4)
    def edit_current(self) -> None:
        if self.currentIndex().isValid():
            self.edit_row(self.currentIndex().row())

    def edit_row(self, row: int) -> bool:
        index = self.tmodel.index(row)
        seg = index.data(SEG_ROLE)
        if seg is None:
            return False
        self.commit_edit()
        self.edit_started.emit()  # the page pauses playback
        self.setCurrentIndex(index)
        self.scrollTo(index)
        editor = _LineEditor(self.viewport())
        editor.setPlainText(seg.text)
        editor.setToolTip(t("TRX_TIP_EDIT"))
        rect = self.visualRect(index)
        tr = self._delegate.text_rect(rect)
        editor.setGeometry(tr.left() - 7, rect.top() + 1, tr.width() + 14, max(rect.height() - 2, 60))
        editor.commit.connect(self.commit_edit)
        editor.cancel.connect(self.cancel_edit)
        self._editor, self._edit_row = editor, row
        editor.show()
        editor.setFocus()
        editor.selectAll()
        return True

    def editor(self) -> QPlainTextEdit | None:
        return self._editor

    def commit_edit(self) -> None:
        editor, row = self._editor, self._edit_row
        if editor is None:
            return
        self._editor, self._edit_row = None, -1
        seg = self.tmodel.index(row).data(SEG_ROLE)
        text = editor.toPlainText().strip()
        editor.hide()
        editor.deleteLater()
        if seg is not None and text and text != seg.text:
            self.tmodel.replace_segment(replace(seg, text=text, is_edited=True))
            self.text_edited.emit(seg.id, text)
        self.viewport().update()
        self.setFocus()

    def cancel_edit(self) -> None:
        editor = self._editor
        if editor is None:
            return
        self._editor, self._edit_row = None, -1
        editor.hide()
        editor.deleteLater()
        self.viewport().update()

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self.commit_edit()  # the row moved: close the editor, keeping what was typed
        return super().viewportEvent(event)
