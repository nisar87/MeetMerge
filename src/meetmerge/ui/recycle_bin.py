"""The recycle bin (ST-9): meetings the user deleted, to bring back or to delete for good. OWNER: D."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem, QWidget

from ..app import bridge
from ..contracts.storage import BIN_DAYS, BinnedMeeting
from . import dialogs, fmt
from .context import UiContext
from .texts import t
from .widgets import label

log = logging.getLogger("meetmerge.ui.recycle_bin")


def days_left(deleted_at: str) -> int:
    passed = datetime.now(timezone.utc) - fmt.parse_utc(deleted_at)
    return max(0, BIN_DAYS - passed.days)


class RecycleBinDialog(dialogs.BaseDialog):
    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent, t("BIN_TITLE"), t("BIN_HINT", days=BIN_DAYS), width=560)
        self._ctx = ctx
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setAccessibleName(t("BIN_TITLE"))
        self.list.setMinimumHeight(260)
        self.list.itemSelectionChanged.connect(self._enable)
        self.content.addWidget(self.list)
        self.empty_label = label(t("BIN_EMPTY"), "secondary")
        self.content.addWidget(self.empty_label)
        self.error = label("", "error", wrap=True)
        self.error.hide()
        self.content.addWidget(self.error)
        for key, text, kind, slot in (("empty", "BIN_BTN_EMPTY", "secondary", lambda: self._forever(self._items())),
                                      ("forever", "BIN_BTN_FOREVER", "secondary", lambda: self._forever(self.selected())),
                                      ("restore", "BIN_BTN_RESTORE", "primary", self._restore)):
            btn = self.add_button(key, t(text), kind)
            btn.clicked.disconnect()  # the window stays open
            btn.clicked.connect(lambda _c=False, s=slot: s())
        self.add_button("close", t("BTN_CLOSE"), default=True)
        self.reload()

    def _items(self) -> list[BinnedMeeting]:
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]

    def selected(self) -> list[BinnedMeeting]:
        return [i.data(Qt.ItemDataRole.UserRole) for i in self.list.selectedItems()]

    def reload(self) -> None:
        self.list.clear()
        for b in self._ctx.repo.list_bin():
            item = QListWidgetItem(t("BIN_ROW", title=b.row.title, date=fmt.date_long(fmt.parse_utc(b.row.started_at)),
                                     duration=fmt.duration_short(b.row.duration_ms), left=days_left(b.deleted_at)))
            item.setData(Qt.ItemDataRole.UserRole, b)
            self.list.addItem(item)
        some = self.list.count() > 0
        self.list.setVisible(some)
        self.empty_label.setVisible(not some)
        self.buttons["empty"].setEnabled(some)
        if some:
            self.list.setCurrentRow(0)
        self._enable()

    def _enable(self) -> None:
        for key in ("restore", "forever"):
            self.buttons[key].setEnabled(bool(self.list.selectedItems()))

    def _restore(self) -> None:
        self._each(self.selected(), self._ctx.repo.restore_meeting)

    def _forever(self, picked: list[BinnedMeeting]) -> None:
        if picked and dialogs.confirm_delete_forever(self, [b.row for b in picked]):
            self._each(picked, self._ctx.repo.delete_meeting)

    def _each(self, picked: list[BinnedMeeting], what: Callable[[int], None]) -> None:
        for key in ("restore", "forever", "empty"):
            self.buttons[key].setEnabled(False)

        def work() -> str:
            failed = ""
            for b in picked:
                try:
                    what(b.row.id)
                except Exception as e:  # noqa: BLE001
                    log.warning("recycle bin, meeting %d: %r", b.row.id, e)
                    failed = failed or b.row.title
            return failed

        def done(failed: str) -> None:
            self._ctx.changed()
            self.error.setText(t("DEL_ERR", title=failed) if failed else "")
            self.error.setVisible(bool(failed))
            self.reload()

        bridge.run_async(work, done, lambda e: log.warning("recycle bin: %r", e))
