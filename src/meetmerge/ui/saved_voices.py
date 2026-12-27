"""Saved voices (SP-7): whose voices are saved, and how to delete them. OWNER: D."""
from __future__ import annotations

from PySide6.QtWidgets import QAbstractItemView, QListWidget, QWidget

from . import dialogs
from .texts import t
from .widgets import label


class SavedVoicesDialog(dialogs.BaseDialog):
    def __init__(self, voices, parent: QWidget | None = None) -> None:
        super().__init__(parent, t("VOICE_TITLE"), t("VOICE_LIST_HINT"), width=480)
        self._voices = voices
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setAccessibleName(t("VOICE_TITLE"))
        self.list.setMinimumHeight(180)
        self.content.addWidget(self.list)
        self.empty_label = label(t("VOICE_EMPTY"), "secondary", wrap=True)
        self.content.addWidget(self.empty_label)
        for key, text, slot in (("all", "VOICE_BTN_DELETE_ALL", lambda: self._delete(self.names())),
                                ("delete", "VOICE_BTN_DELETE", lambda: self._delete([i.text() for i in self.list.selectedItems()]))):
            btn = self.add_button(key, t(text))
            btn.clicked.disconnect()  # the window stays open
            btn.clicked.connect(lambda _c=False, s=slot: s())
        self.add_button("close", t("BTN_CLOSE"), "primary", default=True)
        self.list.itemSelectionChanged.connect(self._enable)
        self.reload()

    def names(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def reload(self) -> None:
        self.list.clear()
        self.list.addItems(self._voices.names())
        self.list.setVisible(self.list.count() > 0)
        self.empty_label.setVisible(self.list.count() == 0)
        self._enable()

    def _enable(self) -> None:
        self.buttons["all"].setEnabled(self.list.count() > 0)
        self.buttons["delete"].setEnabled(bool(self.list.selectedItems()))

    def _delete(self, names: list[str]) -> None:
        if names and dialogs.ask_text("VOICE_DELETE_CONFIRM", self, t("VOICE_DELETE_TITLE"), danger=True, names=", ".join(names)):
            self._voices.forget(None if len(names) == self.list.count() else names)
            self.reload()
