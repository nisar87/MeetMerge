"""Settings, AI assistants: copy and paste, the connector on this PC, the web connector (UI-SPEC
3.6.4, groups 1 to 3; group 4 is for later). OWNER: D.
"""
from __future__ import annotations

import logging
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QSpinBox, QTabBar, QVBoxLayout, QWidget

from ...app import bridge
from ...contracts.connector import MCP_HTTP_PATH, MCP_TOKEN_URL_PREFIX, SetupGuide
from ...contracts.settings import SECRET_MCP_HTTP_TOKEN, Settings
from ...contracts.types import TestResult
from .. import dialogs, icons
from ..texts import t
from ..widgets import Banner, CopyField, StatusBadge, TestRow, button, copy_text, icon_button, label, switch
from .base import SettingsPage, field_row, hinted_check

log = logging.getLogger("meetmerge.ui.settings")
BLOCK = re.compile(r"\{block:(\d+)\}")
LOCAL_CLIENTS = ("claude_desktop", "claude_code", "chatgpt", "other")
WEB_CLIENTS = ("chatgpt_web", "other")
CLIENT_NAMES = {"claude_desktop": "AI_STEPS_CLAUDE_DESKTOP", "claude_code": "AI_STEPS_CLAUDE_CODE", "chatgpt": "AI_STEPS_CHATGPT",
                "chatgpt_web": "AI_STEPS_CHATGPT", "other": "AI_STEPS_OTHER"}


def _count(detail: str) -> int:
    m = re.search(r"meetings=(\d+)", detail or "")
    return int(m.group(1)) if m else 0


def describe_stdio(result: TestResult) -> list[tuple[bool, str]]:
    if result.ok:
        return [(True, t("TEST_MCP_OK", n=_count(result.detail)))]
    return [(False, t("TEST_MCP_NO_DATA" if result.code == "mcp_no_data" else "TEST_MCP_NO_START"))]


def describe_http(result: TestResult, port: int) -> list[tuple[bool, str]]:
    """Three lines when it works; the lines that passed plus one failure line when it does not."""
    lines: list[tuple[bool, str]] = []
    passed = {s.code for s in result.steps if s.ok}
    if "up" in passed:
        lines.append((True, t("TEST_HTTP_UP", port=port)))
    if "refuses" in passed:
        lines.append((True, t("TEST_HTTP_REFUSES")))
    if result.ok:
        lines.append((True, t("TEST_HTTP_OK", n=_count(result.detail))))
        return lines
    key = {"http_port_used": "TEST_HTTP_PORT_USED", "http_open_no_token": "TEST_HTTP_OPEN_NO_TOKEN", "mcp_no_data": "TEST_MCP_NO_DATA"}.get(
        result.code, "TEST_HTTP_NOT_RUNNING")
    lines.append((False, t(key, port=port)))
    return lines


class GuideView(QFrame):
    """The numbered steps of one assistant, each code block with its own Copy button."""

    def __init__(self, guide: SetupGuide) -> None:
        super().__init__()
        self.setProperty("role", "card")
        self.fields: list[CopyField] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)
        if guide.intro:
            lay.addWidget(label(guide.intro, wrap=True))
        if guide.warning:
            lay.addWidget(Banner("warn", guide.warning))
        used: set[int] = set()
        for n, step in enumerate(guide.steps, 1):
            wanted = [int(x) for x in BLOCK.findall(step)]
            text = " ".join(BLOCK.sub("", step).split())
            lay.addWidget(label(f"{n}. {text}", wrap=True, selectable=True))
            for i in wanted:
                if 0 <= i < len(guide.blocks):
                    used.add(i)
                    self._add_block(lay, guide.blocks[i])
        for i, block in enumerate(guide.blocks):
            if i not in used:
                self._add_block(lay, block)

    def _add_block(self, lay: QVBoxLayout, block) -> None:
        box = QVBoxLayout()
        box.setContentsMargins(20, 0, 0, 0)
        box.setSpacing(2)
        if block.label:
            box.addWidget(label(block.label, "caption"))
        field = CopyField(block.text, multiline="\n" in block.text)
        field.edit.setAccessibleName(block.label or t("AI_BTN_COPY"))
        box.addWidget(field)
        self.fields.append(field)
        lay.addLayout(box)


class GuideTabs(QWidget):
    def __init__(self, clients: tuple[str, ...]) -> None:
        super().__init__()
        self.clients = clients
        self._guides: dict[str, SetupGuide] = {}
        self._shown: list[str] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label(t("AI_STEPS_LBL")))
        self.bar = QTabBar()
        self.bar.setExpanding(False)
        self.bar.setDrawBase(False)
        self.bar.currentChanged.connect(self._show)
        row.addWidget(self.bar)
        row.addStretch(1)
        lay.addLayout(row)
        self._holder = QVBoxLayout()
        lay.addLayout(self._holder)
        self.view: GuideView | None = None

    def set_guides(self, guides: list[SetupGuide]) -> None:
        self._guides = {g.client: g for g in guides}
        keep = self._shown[self.bar.currentIndex()] if 0 <= self.bar.currentIndex() < len(self._shown) else None
        self._shown = [c for c in self.clients if c in self._guides]
        self.bar.blockSignals(True)
        while self.bar.count():
            self.bar.removeTab(0)
        for client in self._shown:
            self.bar.addTab(t(CLIENT_NAMES[client]) if client in CLIENT_NAMES else self._guides[client].title)
        self.bar.setCurrentIndex(self._shown.index(keep) if keep in self._shown else 0)
        self.bar.blockSignals(False)
        self._show(self.bar.currentIndex())

    def current_client(self) -> str | None:
        i = self.bar.currentIndex()
        return self._shown[i] if 0 <= i < len(self._shown) else None

    def _show(self, index: int) -> None:
        if self.view is not None:
            self._holder.removeWidget(self.view)
            self.view.deleteLater()
            self.view = None
        if 0 <= index < len(self._shown):
            self.view = GuideView(self._guides[self._shown[index]])
            self._holder.addWidget(self.view)


def _group_title(number: int, text: str) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(10)
    num = label(str(number), "subtitle")
    num.setFixedWidth(16)
    row.addWidget(num)
    row.addWidget(label(text, "subtitle"))
    row.addStretch(1)
    return row


class AssistantsPage(SettingsPage):
    page_id = "assistants"
    title_key = "SET_PAGE_AI"

    def __init__(self, ctx, window=None) -> None:
        super().__init__(ctx, window)
        self._token = ""
        self._token_visible = False
        f = self.form
        f.addWidget(label(t("AI_INTRO"), wrap=True))

        def body() -> QVBoxLayout:
            lay = QVBoxLayout()
            lay.setContentsMargins(26, 0, 0, 0)
            lay.setSpacing(10)
            f.addLayout(lay)
            return lay

        # ---- 1 copy and paste
        f.addSpacing(12)
        f.addLayout(_group_title(1, t("AI_G1_TITLE")))
        body().addWidget(label(t("AI_G1_BODY"), wrap=True))

        # ---- 2 on this PC
        f.addSpacing(12)
        f.addLayout(_group_title(2, t("AI_G2_TITLE")))
        g2 = body()
        g2.addWidget(label(t("AI_G2_BODY"), wrap=True))
        self.local_guides = GuideTabs(LOCAL_CLIENTS)
        g2.addWidget(self.local_guides)
        self.stdio_test = TestRow(t("AI_TEST_STDIO"), lambda _on_step: ctx.connector.test_stdio(), describe_stdio)
        g2.addWidget(self.stdio_test)

        # ---- 3 web address
        f.addSpacing(12)
        title3 = _group_title(3, t("AI_G3_TITLE"))
        self.open_badge = StatusBadge()
        self.open_badge.set_status(t("AI_BADGE_OPEN"), "triangle-alert", "warn")
        title3.insertWidget(2, self.open_badge)
        f.addLayout(title3)
        g3 = body()
        g3.addWidget(label(t("AI_G3_BODY"), wrap=True))
        self.http_on = self.bind_check("mcp.http.enabled", switch(t("AI_HTTP_ON")))
        g3.addWidget(self.http_on)
        self.http_box = QWidget()
        hb = QVBoxLayout(self.http_box)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(10)
        g3.addWidget(self.http_box)
        self.address = CopyField("")
        self.address.edit.setMinimumWidth(320)
        hb.addLayout(field_row(t("AI_HTTP_ADDR"), self.address))
        self.port = QSpinBox()
        self.port.setRange(1, 65535)  # the allowed range is checked on Save, with a message under the field
        self.bind_spin("mcp.http.port", self.port)
        self.port.valueChanged.connect(self._refresh_address)
        hb.addLayout(field_row(t("AI_HTTP_PORT"), self.port, t("AI_HTTP_PORT_HINT"), below=[self.error_label(self.port)]))
        self.token_edit = QLineEdit()
        self.token_edit.setReadOnly(True)
        self.token_edit.setProperty("role", "mono")
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setMinimumWidth(260)
        self.show_button = icon_button("eye", t("AI_TIP_SHOW"))
        self.show_button.clicked.connect(self._toggle_token)
        self.copy_token = button(t("AI_BTN_COPY"), icon_name="copy")
        self.copy_token.clicked.connect(lambda: copy_text(self._token))
        self.new_token = button(t("AI_TOKEN_NEW"))
        self.new_token.clicked.connect(self._new_token)
        self.token_none = label(t("AI_TOKEN_NONE"), "hint", wrap=True)
        hb.addLayout(field_row(t("AI_HTTP_TOKEN"), self.token_edit, t("AI_HTTP_TOKEN_HINT"),
                               extra=[self.show_button, self.copy_token, self.new_token], below=[self.token_none]))
        self.expose = switch(t("AI_EXPOSE"))
        self.bind_check("mcp.http.allow_remote", self.expose)
        self.expose.clicked.connect(self._on_expose_clicked)
        self.expose.toggled.connect(self._refresh_state)
        hb.addWidget(self.expose)
        self.expose_warn = Banner("warn", t("AI_EXPOSE_WARN"))
        hb.addWidget(self.expose_warn)
        self.token_url = self.bind_check("mcp.http.allow_token_in_url", switch(t("AI_TOKEN_URL")))
        self.token_url.toggled.connect(self._refresh_state)
        hb.addLayout(hinted_check(self.token_url, t("AI_TOKEN_URL_HINT")))
        self.token_address = QLineEdit()
        self.token_address.setReadOnly(True)
        self.token_address.setProperty("role", "mono")
        self.token_address.setMinimumWidth(320)
        self.copy_token_address = button(t("AI_BTN_COPY"), icon_name="copy")
        self.copy_token_address.clicked.connect(lambda: copy_text(self._token_address(True)))
        self.token_address_row = QWidget()
        tar = field_row(t("AI_TOKEN_URL_ADDR"), self.token_address, extra=[self.copy_token_address])
        tar.setContentsMargins(0, 0, 0, 0)
        self.token_address_row.setLayout(tar)
        hb.addWidget(self.token_address_row)
        self.web_guides = GuideTabs(WEB_CLIENTS)
        hb.addWidget(self.web_guides)
        self.http_test = TestRow(t("AI_TEST_HTTP"), lambda on_step: ctx.connector.test_http(on_step),
                                 lambda r: describe_http(r, self.port.value()), before=lambda: self.save_before_test(self.http_test))
        hb.addWidget(self.http_test)
        self.http_on.toggled.connect(self._refresh_state)

        # ---- what assistants may do (both connectors)
        f.addSpacing(12)
        self.private = switch(t("AI_PRIVATE"))
        self.bind_check("mcp.allow_private", self.private)
        self.private.clicked.connect(self._on_private_clicked)
        f.addLayout(hinted_check(self.private, t("AI_PRIVATE_HINT")))
        self.writes = self.bind_check("mcp.allow_writes", switch(t("AI_WRITES")))
        f.addLayout(hinted_check(self.writes, t("AI_WRITES_HINT")))
        # Room for later: group 4, 'Let the app write summaries by itself' (AI-7).
        f.addStretch(1)

    # ---- confirmations when a risky tick is turned on
    def _on_expose_clicked(self, on: bool) -> None:
        if on and not dialogs.ask_text("AI_EXPOSE_CONFIRM", self.window(), t("AI_CONFIRM_TITLE")):
            self.expose.setChecked(False)

    def _on_private_clicked(self, on: bool) -> None:
        if on and not dialogs.ask_text("AI_PRIVATE_CONFIRM", self.window(), t("AI_CONFIRM_TITLE")):
            self.private.setChecked(False)

    # ---- token
    def _read_token(self) -> None:
        try:
            self._token = self.ctx.services.secrets.get(SECRET_MCP_HTTP_TOKEN) or ""
        except Exception as e:  # noqa: BLE001
            log.warning("token could not be read: %s", type(e).__name__)
            self._token = ""
        self.token_edit.setText(self._token)
        self.token_none.setVisible(not self._token)
        for w in (self.show_button, self.copy_token):
            w.setEnabled(bool(self._token))
        self._refresh_address()

    def _toggle_token(self) -> None:
        self._token_visible = not self._token_visible
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Normal if self._token_visible else QLineEdit.EchoMode.Password)
        self.show_button.setIcon(icons.icon("eye-off" if self._token_visible else "eye"))
        tip = t("AI_TIP_HIDE" if self._token_visible else "AI_TIP_SHOW")
        self.show_button.setToolTip(tip)
        self.show_button.setAccessibleName(tip)
        self._refresh_address()

    def _new_token(self) -> None:
        if not dialogs.ask_text("AI_TOKEN_NEW_CONFIRM", self.window(), t("AI_CONFIRM_TITLE")):
            return
        self.new_token.setEnabled(False)

        def done(_result=None) -> None:
            self.new_token.setEnabled(True)
            self._read_token()
            self._load_guides()

        def failed(e: BaseException) -> None:
            log.warning("new token failed: %s", type(e).__name__)
            self.ctx.message.emit(t("ERR_UNEXPECTED"))
            done()

        # Also restarts the web connector, so the old token stops working at once. That takes some seconds.
        bridge.run_async(self.ctx.services.new_http_token, done, failed)

    def _token_address(self, real: bool) -> str:
        token = self._token if real else "•" * 12
        return f"http://127.0.0.1:{self.port.value()}{MCP_TOKEN_URL_PREFIX}/{token}{MCP_HTTP_PATH}"

    def _refresh_address(self) -> None:
        self.address.set_text(f"http://127.0.0.1:{self.port.value()}{MCP_HTTP_PATH}")
        self.token_address.setText(self._token_address(self._token_visible) if self._token else "")
        self.token_address.setCursorPosition(0)

    def _refresh_state(self) -> None:
        on = self.http_on.isChecked()
        for i in range(self.http_box.layout().count()):
            item = self.http_box.layout().itemAt(i)
            widgets = [item.widget()] if item.widget() else [item.layout().itemAt(j).widget() for j in range(item.layout().count())] if item.layout() else []
            for w in widgets:
                if w is not None:
                    w.setEnabled(on)
        self.http_box.setEnabled(on)  # when the web connector is off, everything under it is disabled
        self.expose_warn.setVisible(self.expose.isChecked())
        self.open_badge.setVisible(on and self.expose.isChecked())
        self.token_address_row.setVisible(self.token_url.isChecked() and bool(self._token))
        self.copy_token_address.setEnabled(bool(self._token))

    def _load_guides(self) -> None:
        try:
            guides = self.ctx.connector.setup_guides()
        except Exception as e:  # noqa: BLE001
            log.warning("setup guides failed: %r", e)
            guides = []
        self.local_guides.set_guides(guides)
        self.web_guides.set_guides(guides)

    # ---- page hooks
    def after_load(self, settings: Settings) -> None:
        self._read_token()
        self._load_guides()
        self._refresh_state()

    def validate(self) -> QWidget | None:
        bad = self.set_error(self.port, None if 1024 <= self.port.value() <= 65535 else t("AI_HTTP_PORT_ERR"))
        return self.port if bad else None
