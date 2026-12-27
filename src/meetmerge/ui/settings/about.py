"""Settings, About: version, the privacy statement, log files, licences. OWNER: D."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QHBoxLayout, QLineEdit

from ... import __version__
from ...app import update_model as upd
from ...updates.release import RELEASES_PAGE
from .. import dialogs
from ..texts import t
from ..widgets import button, label, switch
from .base import SettingsPage, field_row, hinted_check


class AboutPage(SettingsPage):
    page_id = "about"
    title_key = "SET_PAGE_ABOUT"

    def __init__(self, ctx, window=None) -> None:
        super().__init__(ctx, window)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(label(t("APP_NAME"), "subtitle"))
        self.version_label = label(t("ABOUT_VERSION", version=__version__), "secondary")
        head.addWidget(self.version_label)
        head.addStretch(1)
        self.form.addLayout(head)
        self.update_button = button(t("UPD_BTN_CHECK"), icon_name="download")
        self.update_button.clicked.connect(self._update_clicked)
        self.news_button = button(t("UPD_BTN_NEWS"))
        self.news_button.clicked.connect(self._open_release)
        self.update_label = label("", wrap=True)
        self.form.addLayout(field_row(t("UPD_LBL"), self.update_button, extra=[self.news_button], below=[self.update_label]))
        self.check_box = switch(t("UPD_AUTO"))
        self.bind_check("general.check_updates", self.check_box)
        self.form.addLayout(hinted_check(self.check_box, t("UPD_AUTO_HINT")))
        self.back_button = button("")
        self.back_button.clicked.connect(self._go_back)
        self.form.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.form.addSpacing(12)
        self.form.addWidget(label(t("ABOUT_PRIVACY"), wrap=True))
        self.form.addSpacing(12)
        for text, path, hint in ((t("STO_FOLDER_LBL"), ctx.paths.home, ""), (t("ABOUT_LOGS"), ctx.paths.logs_dir, t("ABOUT_LOGS_HINT"))):
            edit = QLineEdit(str(path))
            edit.setCursorPosition(0)
            edit.setToolTip(str(path))
            edit.setReadOnly(True)
            edit.setMinimumWidth(320)
            opener = button(t("STO_BTN_OPEN"), icon_name="folder-open")
            opener.setAccessibleName(f"{t('STO_BTN_OPEN')}: {text}")
            opener.clicked.connect(lambda _c=False, p=path: dialogs.open_folder(p))
            self.form.addLayout(field_row(text, edit, hint, extra=[opener]))
        self.licences_button = button(t("ABOUT_BTN_SHOW"))
        self.licences_button.setAccessibleName(f"{t('ABOUT_BTN_SHOW')}: {t('ABOUT_LICENCES')}")
        self.licences_button.clicked.connect(lambda: dialogs.tell(self.window(), t("ABOUT_LICENCES"), t("ABOUT_LICENCES_BODY")))
        self.form.addLayout(field_row(t("ABOUT_LICENCES"), self.licences_button))
        self.form.addStretch(1)
        ctx.updates.changed.connect(self._show_update)
        self._show_update()

    # ---- update
    def _show_update(self) -> None:
        m = self.ctx.updates
        version = m.release.version if m.release else ""
        button_text, text = {
            upd.IDLE: lambda: (t("UPD_BTN_CHECK"), ""),
            upd.CHECKING: lambda: (t("UPD_BTN_CHECK"), t("UPD_CHECKING")),
            upd.UP_TO_DATE: lambda: (t("UPD_BTN_CHECK"), t("UPD_LATEST")),
            upd.AVAILABLE: lambda: (t("UPD_BTN_UPDATE", version=version) if m.can_install else t("UPD_BTN_CHECK"),
                                    t("UPD_AVAILABLE" if m.can_install else "UPD_AVAILABLE_SOURCE", version=version)),
            upd.INSTALLING: lambda: (t("UPD_BTN_BUSY", p=m.percent), t("UPD_STEP_" + m.step.upper())),
            upd.READY: lambda: (t("UPD_BTN_RESTART"), t("UPD_READY", version=version)),
            upd.FAILED: lambda: (t("UPD_BTN_AGAIN"), t("UPD_ERR_" + m.error.upper())),
        }[m.state]()
        self.update_button.setText(button_text)
        self.update_button.setEnabled(m.state not in (upd.CHECKING, upd.INSTALLING))
        self.news_button.setVisible(m.release is not None)
        self.update_label.setText(text)
        self.update_label.setVisible(bool(text))
        previous = m.previous()
        self.back_button.setVisible(previous is not None)
        self.back_button.setText(t("UPD_BTN_BACK", version=previous or ""))

    def _go_back(self) -> None:
        version = self.ctx.updates.previous()
        if version and dialogs.ask_text("UPD_BACK_CONFIRM", self.window(), t("UPD_BTN_BACK", version=version), version=version):
            self.ctx.go_back()

    def _update_clicked(self) -> None:
        m = self.ctx.updates
        if m.state == upd.READY:
            self.ctx.restart_to_update()
        elif m.release is not None and m.can_install:
            m.install()
        else:
            m.check()

    def _open_release(self) -> None:
        m = self.ctx.updates
        # Only our own page: the address in the answer is not trusted.
        QDesktopServices.openUrl(QUrl(f"{RELEASES_PAGE}/tag/v{m.release.version}" if m.release else RELEASES_PAGE))
