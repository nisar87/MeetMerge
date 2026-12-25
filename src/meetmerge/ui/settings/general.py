"""Settings, General: the user's name in transcripts and Start with Windows. OWNER: D."""
from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QLineEdit, QWidget

from ..texts import t
from ..widgets import switch
from .base import SettingsPage, field_row, hinted_check


class GeneralPage(SettingsPage):
    page_id = "general"
    title_key = "SET_PAGE_GENERAL"

    def __init__(self, ctx, window=None) -> None:
        super().__init__(ctx, window)
        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(40)
        self.name_edit.setFixedWidth(260)
        self.bind_line("general.user_name", self.name_edit)
        self.form.addLayout(field_row(t("GEN_NAME_LBL"), self.name_edit, t("GEN_NAME_HINT"), below=[self.error_label(self.name_edit)]))
        self.autostart_box = switch(t("GEN_AUTOSTART"))
        self.bind_check("general.start_with_windows", self.autostart_box)
        self.form.addLayout(hinted_check(self.autostart_box, t("GEN_AUTOSTART_HINT")))
        self.theme_combo = QComboBox()
        for value, key in (("dark", "GEN_THEME_DARK"), ("light", "GEN_THEME_LIGHT"), ("system", "GEN_THEME_SYSTEM")):
            self.theme_combo.addItem(t(key), value)
        self.theme_combo.setFixedWidth(260)
        self.bind_combo("general.theme", self.theme_combo)
        self.form.addLayout(field_row(t("GEN_THEME_LBL"), self.theme_combo, t("GEN_THEME_HINT")))
        # Room for later: Hotkey, Consent reminder (UI-SPEC section 7).
        self.form.addStretch(1)

    def validate(self) -> QWidget | None:
        bad = self.set_error(self.name_edit, None if self.name_edit.text().strip() else t("GEN_NAME_ERR"))
        return self.name_edit if bad else None
