"""The recording panel (UI-SPEC 3.2): state line, timer, two device lines with live meters and level
words, warnings, the Private tick, Start/Stop and Pause/Resume. One class, two layouts: the pop-up
shown from the tray, the hero card of the Overview page and the compact strip of the other pages. All only show what
`RecorderModel` says, so they cannot disagree. OWNER: D.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..app.bridge import UI_IDLE, UI_PAUSED, UI_RECORDING, UI_SAVING, UI_STARTING, RecorderModel
from ..contracts.types import StreamKind
from . import fmt, icons, theme
from .context import UiContext, recorder_error_text
from .level_meter import LevelMeter
from .texts import t
from .widgets import Banner, ElidedLabel, accent_line, button, label, set_prop, switch


@dataclass(frozen=True)
class PanelView:
    """One row of the recording state table (UI-SPEC 4.1)."""

    label: str
    mark: str  # 'none' | 'ring' | 'dot' | 'bars'
    mark_token: str
    blink: bool
    timer_visible: bool
    main_text: str
    main_icon: str
    main_enabled: bool
    second_visible: bool
    second_text: str
    second_icon: str
    second_enabled: bool
    label_state: str  # 'normal' | 'quiet' | 'rec'


def panel_view(state: str) -> PanelView:
    start, stop, pause, resume = t("REC_BTN_START"), t("REC_BTN_STOP"), t("REC_BTN_PAUSE"), t("REC_BTN_RESUME")
    if state == UI_STARTING:
        return PanelView(t("REC_STATE_STARTING"), "ring", "text.secondary", False, True, start, "record", False, False, pause, "pause", False, "quiet")
    if state == UI_RECORDING:
        return PanelView(t("REC_STATE_RECORDING"), "dot", "rec", True, True, stop, "square", True, True, pause, "pause", True, "rec")
    if state == UI_PAUSED:
        return PanelView(t("REC_STATE_PAUSED"), "bars", "warn.icon", False, True, stop, "square", True, True, resume, "play", True, "normal")
    if state == UI_SAVING:
        return PanelView(t("REC_STATE_SAVING"), "ring", "text.secondary", False, True, stop, "square", False, True, pause, "pause", False, "quiet")
    return PanelView(t("REC_STATE_IDLE"), "none", "text.primary", False, False, start, "record", True, False, pause, "pause", False, "normal")


def panel_banners(model: RecorderModel, ctx: UiContext) -> list[tuple[str, str, str, str, bool]]:
    """Banners to show, as (key, kind, text, button text, closable). Order: error, disk, device changed,
    speaker silence, microphone silence, lost device, long pause (UI-SPEC 3.2)."""
    out: list[tuple[str, str, str, str, bool]] = []
    if model.disk_stopped and model.state == UI_IDLE:
        out.append(("disk_stop", "error", t("DISK_REC_STOPPED"), "", True))
    elif model.error_code is not None and model.state == UI_IDLE:
        out.append(("error", "error", recorder_error_text(model.error_code, model.error_while_recording, ctx), "", True))
    if model.is_recording:
        if model.disk_low_bytes is not None:
            out.append(("disk_low", "warn", t("DISK_REC_LOW", free=fmt.size(model.disk_low_bytes)), "", False))
        if model.trouble:
            out.append(("trouble", "warn", t("REC_WARN_TROUBLE"), "", False))
        if model.device_notice is not None:
            stream, name = model.device_notice
            out.append(("device", "info", t("REC_INFO_DEVICE_CHANGED", stream=stream_word(stream), device=name), "", False))
        for stream, (recorded, for_calls) in sorted(model.call_devices.items(), key=lambda i: i[0] != StreamKind.SYSTEM):
            out.append((f"call_{stream.value}", "warn", t("REC_WARN_CALL_DEVICE", stream=stream_word(stream).lower(), recorded=recorded, device=for_calls),
                        t("REC_WARN_SILENT_BTN"), False))
        if StreamKind.SYSTEM in model.silent:
            out.append(("silent_spk", "warn", t("REC_WARN_SILENT_SPK", duration=fmt.duration_words(model.silent[StreamKind.SYSTEM])),
                        t("REC_WARN_SILENT_BTN"), False))
        if StreamKind.MIC in model.silent:
            out.append(("silent_mic", "warn", t("REC_WARN_SILENT_MIC", duration=fmt.duration_words(model.silent[StreamKind.MIC])),
                        t("REC_WARN_SILENT_BTN"), False))
        if StreamKind.MIC in model.lost_streams:
            out.append(("lost_mic", "warn", t("REC_WARN_MIC_ONLY_LOST"), "", False))
        if StreamKind.SYSTEM in model.lost_streams:
            out.append(("lost_spk", "warn", t("REC_WARN_SPK_ONLY_LOST"), "", False))
        if model.paused_long:
            out.append(("paused_long", "warn", t("REC_WARN_PAUSED_LONG", duration=fmt.duration_words(5 * 60)), "", False))
    return out


def stream_word(stream: StreamKind) -> str:
    return t("REC_LBL_SPEAKER") if stream == StreamKind.SYSTEM else t("REC_LBL_MIC")


class RecordingPanel(QFrame):
    def __init__(self, ctx: UiContext, mode: str = "popup", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx, self._model, self.mode = ctx, ctx.recorder, mode
        self.setProperty("role", {"popup": "panel", "hero": "hero"}.get(mode, "strip"))
        self._banner_keys: list[tuple] = []
        self.banners: list[Banner] = []
        self._blink_step = 0
        self.pill: QFrame | None = None

        self.mark = QLabel()
        self.mark.setFixedSize(16, 16)
        self.state_label = label("", None)
        self.state_label.setProperty("state", "normal")
        self.timer_label = label("00:00:00", "bigtimer" if mode == "hero" else "timer")
        self.timer_label.setAccessibleName("Recorded time")
        self.start_stop = button(t("REC_BTN_START"), "record", "record")
        self.start_stop.setDefault(mode == "popup")
        self.start_stop.clicked.connect(self._on_main)
        self.pause_button = button(t("REC_BTN_PAUSE"), "secondary", "pause")
        self.pause_button.setMinimumHeight(theme.MAIN_BUTTON_H - 2)
        self.pause_button.clicked.connect(ctx.controller.toggle_pause)
        self.private_box = switch(t("REC_PRIVATE"))
        self.private_box.setToolTip(t("REC_PRIVATE_TIP") + "\n" + t("REC_PRIVATE_TIP_MORE"))
        self.private_box.setChecked(ctx.controller.private)
        self.private_box.toggled.connect(ctx.controller.set_private)
        ctx.controller.private_changed.connect(self._on_private)

        self.spk_meter = LevelMeter(t("REC_LEVEL_NAME_SPK"))
        self.mic_meter = LevelMeter(t("REC_LEVEL_NAME_MIC"), token="accent2")
        self.spk_name, self.mic_name = ElidedLabel(), ElidedLabel()
        self.spk_word, self.mic_word = label(t("REC_LEVEL_NONE"), "caption"), label(t("REC_LEVEL_NONE"), "caption")
        for meter, word in ((self.spk_meter, self.spk_word), (self.mic_meter, self.mic_word)):
            word.setMinimumWidth(96)
            meter.word_changed.connect(lambda key, w=word: w.setText(t(key)))
        self.banner_box = QVBoxLayout()
        self.banner_box.setSpacing(6)
        self.banner_box.setContentsMargins(0, 0, 0, 0)

        {"popup": self._build_popup, "hero": self._build_hero}.get(mode, self._build_strip)()

        self._blink = QTimer(self)
        self._blink.setInterval(500)  # dot visible 1.0 s, hidden 0.5 s
        self._blink.timeout.connect(self._on_blink)
        self._model.changed.connect(self.refresh)
        self._model.tick.connect(self._on_tick)
        self._model.levels.connect(self._on_levels)
        self.refresh()

    # ---- layouts
    def _device_cell(self, icon_name: str, title: str, tip: str) -> tuple[QLabel, QLabel]:
        pic = QLabel()
        pic.setPixmap(icons.token_pixmap(icon_name, "text.primary", 16))
        pic.setFixedSize(16, 16)
        pic.setToolTip(tip)
        name = label(title, "strong")
        name.setToolTip(tip)
        return pic, name

    def _build_popup(self) -> None:
        self.setFixedWidth(360)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.mark)
        head.addWidget(self.state_label)
        head.addStretch(1)
        head.addWidget(self.timer_label)
        lay.addLayout(head)
        for icon_name, title, tip, name, meter, word in (
                ("headphones", t("REC_LBL_SPEAKER"), t("REC_TIP_SPEAKER"), self.spk_name, self.spk_meter, self.spk_word),
                ("mic", t("REC_LBL_MIC"), t("REC_TIP_MIC"), self.mic_name, self.mic_meter, self.mic_word)):
            row = QHBoxLayout()
            row.setSpacing(8)
            pic, lab = self._device_cell(icon_name, title, tip)
            lab.setFixedWidth(88)
            row.addWidget(pic)
            row.addWidget(lab)
            row.addWidget(name, 1)
            lay.addLayout(row)
            line = QHBoxLayout()
            line.setContentsMargins(24, 0, 0, 0)
            line.setSpacing(8)
            line.addWidget(meter, 1)
            line.addWidget(word)
            lay.addLayout(line)
        lay.addLayout(self.banner_box)
        lay.addWidget(self.private_box)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.start_stop)
        buttons.addWidget(self.pause_button)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        QWidget.setTabOrder(self.start_stop, self.pause_button)
        QWidget.setTabOrder(self.pause_button, self.private_box)

    def _build_strip(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 10)
        outer.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(24)
        left = QVBoxLayout()
        left.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self.mark)
        head.addWidget(self.state_label)
        head.addSpacing(8)
        head.addWidget(self.timer_label)
        head.addStretch(1)
        left.addLayout(head)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.start_stop)
        buttons.addWidget(self.pause_button)
        buttons.addStretch(1)
        left.addLayout(buttons)
        left_box = QWidget()
        left_box.setLayout(left)
        left_box.setMinimumWidth(240)
        row.addWidget(left_box, 0)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(10)
        for r, (icon_name, title, tip, name, meter, word) in enumerate((
                ("headphones", t("REC_LBL_SPEAKER"), t("REC_TIP_SPEAKER"), self.spk_name, self.spk_meter, self.spk_word),
                ("mic", t("REC_LBL_MIC"), t("REC_TIP_MIC"), self.mic_name, self.mic_meter, self.mic_word))):
            pic, lab = self._device_cell(icon_name, title, tip)
            lab.hide()  # the strip shows icon + device name; the word 'Speaker' / 'Microphone' is in the tooltip
            pic.setAccessibleName(title)
            grid.addWidget(pic, r, 0)
            name.setMinimumWidth(110)
            meter.setMinimumWidth(80)
            grid.addWidget(name, r, 1)
            grid.addWidget(meter, r, 2)
            grid.addWidget(word, r, 3)
        grid.addWidget(self.private_box, 2, 0, 1, 4)
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(2, 2)
        row.addLayout(grid, 1)
        outer.addLayout(row)
        outer.addLayout(self.banner_box)

    def _build_hero(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(16)
        head = QHBoxLayout()
        head.setSpacing(16)
        self.pill = QFrame()
        self.pill.setProperty("role", "pill")
        pill = QHBoxLayout(self.pill)
        pill.setContentsMargins(10, 4, 14, 4)
        pill.setSpacing(8)
        pill.addWidget(self.mark)
        pill.addWidget(self.state_label)
        head.addWidget(self.pill)
        head.addWidget(self.timer_label)
        head.addStretch(1)
        head.addWidget(self.private_box)
        self.pill.setFixedHeight(30)
        lay.addLayout(head)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(14)
        for r, (icon_name, token, title, tip, name, meter, word) in enumerate((
                ("headphones", "accent", t("REC_LBL_SPEAKER"), t("REC_TIP_SPEAKER"), self.spk_name, self.spk_meter, self.spk_word),
                ("mic", "accent2", t("REC_LBL_MIC"), t("REC_TIP_MIC"), self.mic_name, self.mic_meter, self.mic_word))):
            pic, lab = self._device_cell(icon_name, title, tip)
            pic.setPixmap(icons.token_pixmap(icon_name, token, 18))
            pic.setFixedSize(18, 18)
            grid.addWidget(pic, r, 0)
            grid.addWidget(lab, r, 1)
            name.setMinimumWidth(120)
            grid.addWidget(name, r, 2)
            grid.addWidget(meter, r, 3)
            grid.addWidget(word, r, 4)
        grid.setColumnStretch(2, 2)
        grid.setColumnStretch(3, 3)
        lay.addLayout(grid)
        lay.addLayout(self.banner_box)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addWidget(self.start_stop)
        buttons.addWidget(self.pause_button)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        QWidget.setTabOrder(self.start_stop, self.pause_button)
        QWidget.setTabOrder(self.pause_button, self.private_box)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.mode != "strip":
            accent_line(self)

    # ---- behaviour
    def _on_main(self) -> None:
        if self._model.state == UI_IDLE:
            self._ctx.controller.start(self.window())
        else:
            self._ctx.controller.stop()

    def _on_private(self, on: bool) -> None:
        if self.private_box.isChecked() != on:
            self.private_box.blockSignals(True)
            self.private_box.setChecked(on)
            self.private_box.blockSignals(False)

    def _on_tick(self, elapsed_ms: int) -> None:
        self.timer_label.setText(fmt.clock(elapsed_ms))

    def _on_levels(self, spk: float, mic: float) -> None:
        if self.isVisible():
            self.spk_meter.set_level(spk)
            self.mic_meter.set_level(mic)

    def _on_blink(self) -> None:
        self._blink_step = (self._blink_step + 1) % 3
        self._paint_mark(visible=self._blink_step != 2)

    def _paint_mark(self, visible: bool = True) -> None:
        view = panel_view(self._model.state)
        shape, token = view.mark if visible else "none", view.mark_token
        if self.mode == "hero" and self._model.state == UI_IDLE:
            shape, token = "dot", "ok.icon"  # the green 'ready' dot of the pill
        self.mark.setPixmap(icons.mark_pixmap(shape, theme.tok(token), 16))

    def refresh(self) -> None:
        model = self._model
        view = panel_view(model.state)
        self.state_label.setText(view.label)
        set_prop(self.state_label, "state", view.label_state)
        self.mark.setVisible(view.mark != "none" or self.mode != "popup")
        if self.pill is not None:
            tone = {UI_IDLE: "ok", UI_RECORDING: "rec", UI_PAUSED: "warn"}.get(model.state, "")
            set_prop(self.pill, "tone", tone)
            set_prop(self.state_label, "tone", tone)
        self._blink_step = 0
        self._paint_mark()
        if view.blink and not self._blink.isActive():
            self._blink.start()
        elif not view.blink:
            self._blink.stop()
        self.timer_label.setVisible(view.timer_visible)
        self.timer_label.setText(fmt.clock(model.elapsed_ms))
        self.start_stop.setText(view.main_text)
        self.start_stop.setIcon(icons.icon(view.main_icon, "rec.on"))
        self.start_stop.setIconSize(QSize(16, 16))
        self.start_stop.setEnabled(view.main_enabled)
        self.pause_button.setVisible(view.second_visible)
        self.pause_button.setText(view.second_text)
        self.pause_button.setIcon(icons.icon(view.second_icon))
        self.pause_button.setEnabled(view.second_enabled)
        paused = model.state == UI_PAUSED
        self.spk_meter.set_paused(paused)
        self.mic_meter.set_paused(paused)
        self.spk_name.set_full_text(model.device_names.get(StreamKind.SYSTEM) or t("REC_NO_SPEAKER"))
        self.mic_name.set_full_text(model.device_names.get(StreamKind.MIC) or t("REC_NO_MIC"))
        self._refresh_banners()

    def _refresh_banners(self) -> None:
        wanted = panel_banners(self._model, self._ctx)
        keys = [(k, text) for k, _, text, _, _ in wanted]
        if keys == self._banner_keys:
            return
        self._banner_keys = keys
        for b in self.banners:
            self.banner_box.removeWidget(b)
            b.hide()  # deleteLater waits for the event loop
            b.deleteLater()
        self.banners = []
        for key, kind, text, btn, closable in wanted:
            banner = Banner(kind, text, btn, closable, key)
            if btn:
                banner.clicked.connect(lambda: self._ctx.show_settings.emit("audio"))
            if closable:
                banner.closed.connect(self._model.clear_error)
            self.banner_box.addWidget(banner)
            self.banners.append(banner)
        if self.mode == "popup":
            self.adjustSize()
            if self.window() is not self:
                self.window().adjustSize()

    def banner_keys(self) -> list[str]:
        return [b.key for b in self.banners]

    def showEvent(self, event) -> None:
        r = self._ctx.settings().recording
        self._model.request_preview(self, r.system_device_id, r.mic_device_id)
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._model.release_preview(self)
        super().hideEvent(event)
