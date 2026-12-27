"""The meeting list (UI-SPEC 3.3): search box, Show and Tag filters, a QListView with a model and a
painted delegate (fast with 1,000 rows), group headings, status badges with progress, empty states.
OWNER: D.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date

from PySide6.QtCore import QAbstractListModel, QItemSelectionModel, QModelIndex, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QKeySequence, QPainter, QPen, QShortcut, QTextDocument
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from ..app import bridge
from ..contracts.storage import MeetingFilter
from ..contracts.types import JobInfo, MeetingRow, MeetingStatus
from . import fmt, icons, status, theme
from .actions import EXPORT_FORMATS, MeetingActions
from .context import UiContext
from .texts import t
from .widgets import BADGE_H, Banner, EmptyState, badge_width, button, label, paint_badge

ROW_ROLE = Qt.ItemDataRole.UserRole + 1  # MeetingRow, or None for a heading
HEADING_ROLE = Qt.ItemDataRole.UserRole + 2
SNIPPET_ROLE = Qt.ItemDataRole.UserRole + 3
ROW_H, ROW_H_TALL, HEADING_H = 56, 76, 30

FILTERS = (("LIB_FILTER_ALL", ()), ("LIB_FILTER_READY", status.READY), ("LIB_FILTER_PROGRESS", status.IN_PROGRESS),
           ("LIB_FILTER_ATTENTION", status.NEEDS_ATTENTION), ("LIB_FILTER_PRIVATE", ()))


def accessible_row_text(row: MeetingRow) -> str:
    """Full row text for screen readers: 'Client call: pricing, private, 25 Dec 2026, 52 min, Ready'."""
    when = fmt.parse_utc(row.started_at)
    bits = [row.title]
    if row.is_private:
        bits.append(t("A11Y_PRIVATE"))
    if row.was_recovered:
        bits.append(t("A11Y_RECOVERED"))
    bits += [fmt.date_long(when), fmt.duration_short(row.duration_ms), status.meeting_status(row).label]
    return ", ".join(bits)


class MeetingListModel(QAbstractListModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._items: list[tuple[str, MeetingRow | None]] = []  # (heading text, None) or ('', row)
        self._snippets: dict[int, str] = {}

    def set_rows(self, rows: list[MeetingRow], snippets: dict[int, str] | None = None, today: date | None = None) -> bool:
        """True when the list was built anew. Otherwise only rows changed: scrolling and selection stay as they are."""
        snippets = snippets or {}
        items: list[tuple[str, MeetingRow | None]] = []
        recording = [r for r in rows if r.status == MeetingStatus.RECORDING]  # pinned at the top
        items += [("", r) for r in recording]
        last = None
        for r in rows:
            if r.status == MeetingStatus.RECORDING:
                continue
            heading = fmt.group_heading(fmt.parse_utc(r.started_at), today)
            if heading != last:
                items.append((heading, None))
                last = heading
            items.append(("", r))
        def frame(entries) -> list:
            return [(h, r.id if r is not None else None) for h, r in entries]

        if frame(items) == frame(self._items) and snippets == self._snippets:
            old, self._items = self._items, items
            changed = [i for i, (a, b) in enumerate(zip(old, items)) if a != b]
            for i in changed:
                self.dataChanged.emit(self.index(i), self.index(i))
            if any(items[i][1] is not None and row_is_tall(items[i][1], "") != row_is_tall(old[i][1], "") for i in changed):
                self.layoutChanged.emit()
            return False
        self.beginResetModel()
        self._snippets = snippets
        self._items = items
        self.endResetModel()
        return True

    def rows(self) -> list[MeetingRow]:
        return [r for _, r in self._items if r is not None]

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._items)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        heading, row = self._items[index.row()]
        if role == ROW_ROLE:
            return row
        if role == HEADING_ROLE:
            return heading if row is None else None
        if role == SNIPPET_ROLE:
            return self._snippets.get(row.id, "") if row else ""
        if role == Qt.ItemDataRole.DisplayRole:
            return heading if row is None else row.title
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return heading if row is None else accessible_row_text(row)
        if role == Qt.ItemDataRole.ToolTipRole and row is not None:
            return status.meeting_status(row).tooltip or None
        return None

    def flags(self, index: QModelIndex):
        if index.isValid() and self._items[index.row()][1] is None:
            return Qt.ItemFlag.NoItemFlags  # headings cannot be selected
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    def index_of(self, meeting_id: int) -> QModelIndex:
        for i, (_, row) in enumerate(self._items):
            if row is not None and row.id == meeting_id:
                return self.index(i)
        return QModelIndex()

    def update_job(self, job: JobInfo) -> bool:
        """A job progressed: change the one row in place, no reload."""
        for i, (_, row) in enumerate(self._items):
            if row is not None and row.id == job.meeting_id:
                if row.status in (MeetingStatus.RECORDING, MeetingStatus.SAVING):
                    return False
                new_status = row.status if row.status == MeetingStatus.READY else MeetingStatus(job.state.value) \
                    if job.state.value in MeetingStatus._value2member_map_ else row.status
                if job.state.value not in ("done", "cancelled"):
                    self._items[i] = ("", replace(row, active_job=job, status=new_status))
                    idx = self.index(i)
                    self.dataChanged.emit(idx, idx)
                    return True
                return False
        return False


def row_is_tall(row: MeetingRow, snippet: str) -> bool:
    return bool(snippet) or status.meeting_status(row).busy


class MeetingDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index) -> QSize:
        row = index.data(ROW_ROLE)
        if row is None:
            return QSize(200, HEADING_H)
        return QSize(200, ROW_H_TALL if row_is_tall(row, index.data(SNIPPET_ROLE)) else ROW_H)

    def paint(self, p: QPainter, option, index) -> None:
        p.save()
        rect: QRect = option.rect
        row: MeetingRow | None = index.data(ROW_ROLE)
        base = QFont(option.font)
        base.setPixelSize(theme.SIZE["body"])
        if row is None:
            f = QFont(base)
            f.setPixelSize(theme.SIZE["caption"])
            f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(QColor(theme.tok("text.secondary")))
            p.drawText(rect.adjusted(16, 6, -8, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, index.data(HEADING_ROLE))
            p.restore()
            return
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        box = rect.adjusted(6, 2, -6, -2)
        if selected or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.tok("bg.selected" if selected else "bg.subtle")))
            p.drawRoundedRect(box, theme.RADIUS_CONTROL, theme.RADIUS_CONTROL)
        if selected and option.state & QStyle.StateFlag.State_HasFocus:
            p.setPen(QPen(QColor(theme.tok("accent")), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(box.adjusted(1, 1, -1, -1), theme.RADIUS_CONTROL, theme.RADIUS_CONTROL)
        view = status.meeting_status(row)
        x0, x1 = box.left() + 10, box.right() - 10
        # line 1: title, marks at the right
        right = x1
        for flag, name in ((row.is_private, "lock"), (row.was_recovered, "life-buoy")):
            if flag:
                right -= 16
                p.drawPixmap(right, box.top() + 9, icons.token_pixmap(name, "text.secondary", 16))
                right -= 6
        strong = QFont(base)
        strong.setWeight(QFont.Weight.DemiBold)
        p.setFont(strong)
        p.setPen(QColor(theme.tok("text.primary")))
        fm = QFontMetrics(strong)
        title_rect = QRect(x0, box.top() + 6, max(10, right - x0), 22)
        p.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   fm.elidedText(row.title, Qt.TextElideMode.ElideRight, title_rect.width()))
        # line 2: time and duration, badge at the right
        badge_w = badge_width(base, view.label)
        badge_x = x1 - badge_w
        paint_badge(p, QPoint(badge_x, box.top() + 30), view.label, view.icon, view.kind, base)
        if view.redoing:
            p.drawPixmap(badge_x - 20, box.top() + 32, icons.token_pixmap("refresh-cw", "text.secondary", 14))
            badge_x -= 22
        cap = QFont(base)
        cap.setPixelSize(theme.SIZE["caption"])
        p.setFont(cap)
        p.setPen(QColor(theme.tok("text.secondary")))
        when = fmt.parse_utc(row.started_at)
        line2 = fmt.row_time(when) if row.status == MeetingStatus.RECORDING else f"{fmt.row_time(when)} · {fmt.duration_short(row.duration_ms)}"
        l2 = QRect(x0, box.top() + 30, max(10, badge_x - x0 - 8), BADGE_H)
        p.drawText(l2, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   QFontMetrics(cap).elidedText(line2, Qt.TextElideMode.ElideRight, l2.width()))
        # line 3: snippet, or a progress bar with the engine line
        snippet = index.data(SNIPPET_ROLE)
        l3 = QRect(x0, box.top() + 54, x1 - x0, 16)
        if snippet:
            doc = QTextDocument()
            doc.setDefaultFont(cap)
            html = (snippet.replace("&", "&amp;").replace("<", "&lt;").replace("[[", "<b>").replace("]]", "</b>"))
            doc.setHtml(f'<span style="color:{theme.tok("text.secondary")}">{html}</span>')
            doc.setTextWidth(10_000)
            p.translate(l3.left() - 4, l3.top() - 5)
            doc.drawContents(p, QRect(0, 0, l3.width() + 4, 22))
        elif view.busy:
            bar = QRect(l3.left(), l3.top() + 5, 90, 6)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.tok("meter.track")))
            p.drawRoundedRect(bar, 3, 3)
            p.setBrush(QColor(theme.tok("accent")))
            if view.progress is not None:
                p.drawRoundedRect(QRect(bar.left(), bar.top(), max(4, int(bar.width() * view.progress)), 6), 3, 3)
            else:  # percentage unknown: a block in the middle
                p.drawRoundedRect(QRect(bar.left() + 30, bar.top(), 30, 6), 3, 3)
            p.setPen(QColor(theme.tok("text.secondary")))
            text_rect = QRect(bar.right() + 8, l3.top(), l3.width() - 98, 16)
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       QFontMetrics(cap).elidedText(view.engine_line, Qt.TextElideMode.ElideRight, text_rect.width()))
        p.restore()


class MeetingListPane(QWidget):
    """Left pane of the main window."""

    selected = Signal(object)  # meeting id or None
    start_requested = Signal()

    def __init__(self, ctx: UiContext, actions: MeetingActions, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx, self._actions = ctx, actions
        self._generation = 0
        self._pending_select: int | None = None
        self.search_query = ""
        self.setMinimumWidth(260)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(8)
        top = QVBoxLayout()
        top.setContentsMargins(12, 0, 12, 0)
        top.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText(t("LIB_SEARCH_PH"))
        self.search.setToolTip(t("LIB_SEARCH_TIP"))
        self.search.setAccessibleName(t("LIB_SEARCH_PH"))
        self.search.addAction(icons.icon("search", "text.secondary"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        top.addWidget(self.search)
        self.filter_combo = QComboBox()
        for key, _ in FILTERS:
            self.filter_combo.addItem(t(key))
        self.tag_combo = QComboBox()
        self.tag_label = QLabel(t("LIB_TAG_LBL"))
        self.tag_label.setBuddy(self.tag_combo)
        show_label = QLabel(t("LIB_FILTER_LBL"))
        show_label.setBuddy(self.filter_combo)
        for lab, combo in ((show_label, self.filter_combo), (self.tag_label, self.tag_combo)):
            row = QHBoxLayout()
            row.setSpacing(8)
            lab.setFixedWidth(44)
            row.addWidget(lab)
            row.addWidget(combo, 1)
            top.addLayout(row)
        self.count_label = label("", "caption")
        self.count_label.hide()
        top.addWidget(self.count_label)
        self.banner_box = QVBoxLayout()
        self.banner_box.setSpacing(6)
        top.addLayout(self.banner_box)
        lay.addLayout(top)

        self.model = MeetingListModel(self)
        self.view = QListView()
        self.view.setProperty("role", "plainlist")
        self.view.setModel(self.model)
        self.view.setItemDelegate(MeetingDelegate(self.view))
        self.view.setMouseTracking(True)
        self.view.setUniformItemSizes(False)
        self.view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)
        self.view.setAccessibleName(t("TRAY_MENU_OPEN"))
        self.view.selectionModel().currentChanged.connect(self._on_current)
        self.empty_none = EmptyState("mic", t("LIB_EMPTY_NONE"))
        self.empty_start = button(t("REC_BTN_START"), "record", "record")
        self.empty_start.clicked.connect(self.start_requested.emit)
        self.empty_none.extra.addWidget(self.empty_start)
        self.empty_search = EmptyState("search", "", t("LIB_EMPTY_SEARCH_BTN"), link=True)
        self.empty_search.clicked.connect(self.clear_search)
        self.empty_filter = EmptyState("search", t("LIB_EMPTY_FILTER"), t("LIB_EMPTY_FILTER_BTN"), link=True)
        self.empty_filter.clicked.connect(self.show_all)
        self.stack = QStackedWidget()
        for w in (self.view, self.empty_none, self.empty_search, self.empty_filter):
            self.stack.addWidget(w)
        lay.addWidget(self.stack, 1)
        self.bin_button = button("", "link", "trash-2")
        self.bin_button.clicked.connect(actions.open_bin)
        bin_row = QHBoxLayout()
        bin_row.setContentsMargins(12, 0, 12, 8)
        bin_row.addWidget(self.bin_button)
        bin_row.addStretch(1)
        lay.addLayout(bin_row)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self.reload)
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        self.filter_combo.currentIndexChanged.connect(lambda _i: self.reload())
        self.tag_combo.currentIndexChanged.connect(lambda _i: self.reload())
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self.search, activated=self.clear_search, context=Qt.ShortcutContext.WidgetShortcut)
        for key, slot in ((Qt.Key.Key_Delete, self.delete_selected), (Qt.Key.Key_F2, lambda: self.rename_requested.emit())):
            QShortcut(QKeySequence(key), self.view, activated=slot, context=Qt.ShortcutContext.WidgetShortcut)
        ctx.jobs.job_changed.connect(self._on_job)
        self._refresh_tags()
        self._refresh_bin()

    rename_requested = Signal()

    # ---- data
    def current_id(self) -> int | None:
        row = self.view.currentIndex().data(ROW_ROLE)
        return row.id if row is not None else None

    def selected_rows(self) -> list[MeetingRow]:
        return [r for r in (i.data(ROW_ROLE) for i in self.view.selectionModel().selectedIndexes()) if r is not None]

    def clear_search(self) -> None:
        self.search.clear()
        self._search_timer.stop()
        self.reload()

    def show_all(self) -> None:
        self.filter_combo.setCurrentIndex(0)
        if self.tag_combo.count():
            self.tag_combo.setCurrentIndex(0)

    def _refresh_tags(self) -> None:
        try:
            tags = self._ctx.repo.list_tags()
        except Exception:  # noqa: BLE001
            tags = []
        current = self.tag_combo.currentData()
        have = [self.tag_combo.itemData(i) for i in range(1, self.tag_combo.count())]
        if have != tags or self.tag_combo.count() == 0:
            self.tag_combo.blockSignals(True)
            self.tag_combo.clear()
            self.tag_combo.addItem(t("LIB_TAG_ANY"), "")
            for tag in tags:
                self.tag_combo.addItem(tag, tag)
            index = self.tag_combo.findData(current)
            self.tag_combo.setCurrentIndex(max(0, index))
            self.tag_combo.blockSignals(False)
        self.tag_combo.setVisible(bool(tags))  # hidden until at least one tag exists
        self.tag_label.setVisible(bool(tags))

    def _refresh_bin(self) -> None:
        """The way into the recycle bin, shown only when something is in it."""
        try:
            n = len(self._ctx.repo.list_bin())
        except Exception:  # noqa: BLE001
            n = 0
        self.bin_button.setText(t("BIN_LINK", n=n))
        self.bin_button.setVisible(n > 0)

    def _filter(self, text: str) -> MeetingFilter:
        return MeetingFilter(text=text, statuses=tuple(FILTERS[self.filter_combo.currentIndex()][1]),
                             tag=self.tag_combo.currentData() or "", limit=5000)

    def reload(self, select: int | None = None) -> None:
        """Read the list again, keeping the selection. Search runs off the UI thread (UI-SPEC section 8)."""
        if select is not None:
            self._pending_select = select
        self._refresh_tags()
        self._refresh_bin()
        query = self.search.text().strip()
        self._generation += 1
        generation = self._generation
        flt = self._filter(query)
        private_only = FILTERS[self.filter_combo.currentIndex()][0] == "LIB_FILTER_PRIVATE"
        repo = self._ctx.repo
        if not query:
            try:
                rows = repo.list_meetings(flt)
            except Exception:  # noqa: BLE001
                self._ctx.message.emit(t("ERR_DB", path=str(self._ctx.paths.home)))
                return
            self._show(generation, "", rows, {}, private_only)
            return
        self.count_label.setText(t("LIB_SEARCHING"))
        self.count_label.show()

        def work():
            rows = repo.list_meetings(flt)
            snippets: dict[int, str] = {}
            for hit in repo.search(query, limit=500):
                snippets.setdefault(hit.meeting_id, hit.snippet)
            return rows, snippets

        bridge.run_async(work, lambda r: self._show(generation, query, r[0], r[1], private_only),
                         lambda e: self._ctx.message.emit(t("ERR_DB", path=str(self._ctx.paths.home))))

    def _show(self, generation: int, query: str, rows: list[MeetingRow], snippets: dict[int, str], private_only: bool) -> None:
        if generation != self._generation:
            return  # a newer search is on its way
        if private_only:
            rows = [r for r in rows if r.is_private]
        keep = self._pending_select if self._pending_select is not None else self.current_id()
        asked, self._pending_select = self._pending_select is not None, None
        same_list = query == self.search_query
        self.search_query = query
        chosen, scroll = {r.id for r in self.selected_rows()}, self.view.verticalScrollBar().value()
        rebuilt = self.model.set_rows(rows, snippets)
        self.count_label.setVisible(bool(query))
        if query:
            self.count_label.setText(t("LIB_SEARCH_COUNT", n=len(rows)))
        if rows:
            self.stack.setCurrentWidget(self.view)
        elif query:
            self.empty_search.set_text(t("LIB_EMPTY_SEARCH", query=query))
            self.stack.setCurrentWidget(self.empty_search)
        elif self.filter_combo.currentIndex() or self.tag_combo.currentData():
            self.stack.setCurrentWidget(self.empty_filter)
        else:
            self.stack.setCurrentWidget(self.empty_none)
        index = self.model.index_of(keep) if keep is not None else QModelIndex()
        if index.isValid():
            if rebuilt or asked:
                self.view.setCurrentIndex(index)
        elif keep is not None and not self._still_there(keep):
            self.selected.emit(None)
        if rebuilt and same_list and not asked:  # a job made progress or a meeting was added: the user may be reading further down
            for meeting_id in chosen:
                other = self.model.index_of(meeting_id)
                if other.isValid():
                    self.view.selectionModel().select(other, QItemSelectionModel.SelectionFlag.Select)
            self.view.doItemsLayout()
            self.view.verticalScrollBar().setValue(scroll)

    def _still_there(self, meeting_id: int) -> bool:
        """A meeting that only left the search or the filter stays open: the user may be working in it."""
        try:
            self._ctx.repo.get_meeting(meeting_id)
        except Exception:  # noqa: BLE001 - deleted, or in the recycle bin
            return False
        return True

    def select(self, meeting_id: int) -> bool:
        index = self.model.index_of(meeting_id)
        if not index.isValid():
            if self.search.text() or self.filter_combo.currentIndex():
                self.search.blockSignals(True)
                self.search.clear()
                self.search.blockSignals(False)
                self.filter_combo.blockSignals(True)
                self.filter_combo.setCurrentIndex(0)
                self.filter_combo.blockSignals(False)
            self.reload(select=meeting_id)
            index = self.model.index_of(meeting_id)
        if index.isValid():
            self.view.setCurrentIndex(index)
            self.view.scrollTo(index)
            return True
        return False

    def _on_current(self, current: QModelIndex, _previous: QModelIndex) -> None:
        row = current.data(ROW_ROLE) if current.isValid() else None
        self.selected.emit(row.id if row is not None else None)

    def _on_job(self, change) -> None:
        if not change.transcript_saved:
            self.model.update_job(change.job)

    # ---- recovery banner (UI-SPEC 3.10)
    def show_recovery_banner(self, meeting_id: int, started_at: str) -> Banner:
        when = fmt.parse_utc(started_at)
        banner = Banner("warn", t("RECOVER_LIB_BANNER", date=fmt.day_month(when), time=fmt.hm(when)), t("RECOVER_BTN_OPEN"), closable=True, key="recovered")
        banner.clicked.connect(lambda: self.select(meeting_id))
        self.banner_box.addWidget(banner)
        return banner

    # ---- menu and keys
    def delete_selected(self) -> None:
        rows = self.selected_rows()
        if rows:
            self._actions.delete(rows)

    def build_menu(self, row: MeetingRow) -> QMenu:
        menu = QMenu(self)
        a = self._actions

        def add(text: str, slot, enabled: bool = True, tip: str = "") -> QAction:
            act = menu.addAction(text)
            act.triggered.connect(lambda _c=False: slot())
            act.setEnabled(enabled)
            if tip:
                act.setToolTip(tip)
            return act

        recording = row.status == MeetingStatus.RECORDING
        add(t("LIB_MENU_OPEN"), lambda: self.select(row.id))
        add(t("LIB_MENU_RENAME"), lambda: (self.select(row.id), self.rename_requested.emit()))
        add(t("LIB_MENU_PRIVATE_OFF") if row.is_private else t("LIB_MENU_PRIVATE_ON"), lambda: a.set_private(row.id, not row.is_private))
        add(t("MTG_BTN_COPY_AI"), lambda: a.copy_for_ai(row.id), row.has_transcript, t("COPY_AI_NO_TRANSCRIPT"))
        export = menu.addMenu(t("MTG_BTN_EXPORT"))
        export.setEnabled(not recording)
        for fmt_id, key in EXPORT_FORMATS:
            export.addAction(t(key)).triggered.connect(lambda _c=False, f=fmt_id: a.export(row, f))
        add(t("LIB_MENU_REDO"), lambda: a.redo(row), a.can_redo(row), "" if a.can_redo(row) else t("REDO_NO_AUDIO"))
        menu.addSeparator()
        add(t("LIB_MENU_DELETE"), lambda: a.delete(self.selected_rows() or [row]), not recording, t("DEL_RECORDING_TIP") if recording else "")
        menu.setToolTipsVisible(True)
        return menu

    def _context_menu(self, pos) -> None:
        index = self.view.indexAt(pos)
        row = index.data(ROW_ROLE) if index.isValid() else None
        if row is not None:
            self.build_menu(row).exec(self.view.viewport().mapToGlobal(pos))
