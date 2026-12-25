"""Settings, Audio: the two devices with live meters, the test sound, the silence warnings. OWNER: D."""
from __future__ import annotations

import logging

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QSpinBox

from ...app import bridge
from ...contracts.settings import DEVICE_FOLLOW_DEFAULT
from ...contracts.types import StreamKind
from ..level_meter import LevelMeter
from ..texts import t
from ..widgets import button, label, switch
from .base import SettingsPage, field_row, inline_row

log = logging.getLogger("meetmerge.ui.settings")


class AudioPage(SettingsPage):
    page_id = "audio"
    title_key = "SET_PAGE_AUDIO"

    def __init__(self, ctx, window=None) -> None:
        super().__init__(ctx, window)
        self._names = {StreamKind.SYSTEM: "", StreamKind.MIC: ""}  # stored names of the chosen devices
        self.spk_combo, self.mic_combo = QComboBox(), QComboBox()
        self.spk_now, self.mic_now = label("", "hint"), label("", "hint")
        self.spk_meter, self.mic_meter = LevelMeter(t("REC_LEVEL_NAME_SPK")), LevelMeter(t("REC_LEVEL_NAME_MIC"))
        self.spk_word, self.mic_word = label(t("REC_LEVEL_NONE"), "caption"), label(t("REC_LEVEL_NONE"), "caption")
        self.spk_missing, self.mic_missing = label("", "warnhint", wrap=True), label("", "warnhint", wrap=True)
        self.test_sound = button(t("AUD_TEST_SOUND"), icon_name="volume-2", tip=t("AUD_TEST_SOUND_HINT"))
        self.test_sound.clicked.connect(self._play_test_sound)
        for kind, title, combo, now, meter, word, missing in (
                (StreamKind.SYSTEM, "AUD_SPK_LBL", self.spk_combo, self.spk_now, self.spk_meter, self.spk_word, self.spk_missing),
                (StreamKind.MIC, "AUD_MIC_LBL", self.mic_combo, self.mic_now, self.mic_meter, self.mic_word, self.mic_missing)):
            combo.setMinimumWidth(300)
            combo.currentIndexChanged.connect(self._on_device_changed)
            self.lock_while_recording(combo)
            meter.setFixedWidth(180)
            meter.word_changed.connect(lambda key, w=word: w.setText(t(key)))
            word.setMinimumWidth(96)
            line = QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(meter)
            line.addWidget(word)
            if kind == StreamKind.SYSTEM:
                test = QHBoxLayout()  # its own line, so it fits a narrow window
                test.addWidget(self.test_sound)
                test.addStretch(1)
                test_holder = _Box(test)
            line.addStretch(1)
            holder = _Box(line)
            missing.hide()
            below = [now, holder, missing]
            if kind == StreamKind.SYSTEM:
                below[2:2] = [test_holder, label(t("AUD_TEST_SOUND_HINT"), "hint", wrap=True)]
            self.form.addLayout(field_row(t(title), combo, below=below))
        self.bind("recording.system_device_id", lambda: self.spk_combo.currentData() or "", lambda v: self._select(self.spk_combo, v),
                  self.spk_combo.currentIndexChanged)
        self.bind("recording.mic_device_id", lambda: self.mic_combo.currentData() or "", lambda v: self._select(self.mic_combo, v),
                  self.mic_combo.currentIndexChanged)
        self.bind("recording.system_device_name", lambda: self._chosen_name(StreamKind.SYSTEM),
                  lambda v: self._names.__setitem__(StreamKind.SYSTEM, v))
        self.bind("recording.mic_device_name", lambda: self._chosen_name(StreamKind.MIC), lambda v: self._names.__setitem__(StreamKind.MIC, v))

        self.warn_spk = self.bind_check("recording.warn_system_silence", switch(t("AUD_SILENCE_SPK")))
        self.warn_mic = self.bind_check("recording.warn_mic_silence", switch(t("AUD_SILENCE_MIC")))
        self.seconds = QSpinBox()
        self.seconds.setRange(10, 600)
        self.seconds.setAccessibleName(t("AUD_SILENCE_AFTER"))
        self.bind_spin("recording.silence_warn_seconds", self.seconds)
        self.form.addSpacing(12)
        self.form.addWidget(self.warn_spk)
        self.form.addWidget(self.warn_mic)
        after = QHBoxLayout()
        after.setSpacing(6)
        after_label = label(t("AUD_SILENCE_AFTER"))
        after_label.setBuddy(self.seconds)
        after.addWidget(after_label)
        after.addWidget(self.seconds)
        after.addWidget(label(t("AUD_SILENCE_UNIT")))
        after.addStretch(1)
        self.form.addLayout(after)
        self.form.addWidget(label(t("AUD_FOLLOW_NOTE"), "hint", wrap=True))
        self.form.addStretch(1)
        ctx.recorder.changed.connect(self._fill_devices)
        ctx.recorder.levels.connect(self._on_levels)

    # ---- devices
    def _combo(self, kind: StreamKind) -> QComboBox:
        return self.spk_combo if kind == StreamKind.SYSTEM else self.mic_combo

    def _chosen_name(self, kind: StreamKind) -> str:
        combo = self._combo(kind)
        device_id = combo.currentData() or ""
        if not device_id:
            return ""
        devices = self._devices(kind)
        return next((d.name for d in devices if d.id == device_id), self._names[kind])

    def _devices(self, kind: StreamKind):
        lst = self.ctx.recorder.devices
        if lst is None:
            return ()
        return lst.outputs if kind == StreamKind.SYSTEM else lst.inputs

    def _select(self, combo: QComboBox, device_id: str) -> None:
        combo.setProperty("wanted", device_id or "")
        self._fill_devices()

    def _fill_devices(self) -> None:
        was_loading, self._loading = self._loading, True
        try:
            for kind, now, missing in ((StreamKind.SYSTEM, self.spk_now, self.spk_missing), (StreamKind.MIC, self.mic_now, self.mic_missing)):
                combo = self._combo(kind)
                wanted = combo.property("wanted") or ""
                devices = self._devices(kind)
                have = [combo.itemData(i) for i in range(combo.count())]
                want_items = [DEVICE_FOLLOW_DEFAULT] + [d.id for d in devices]
                is_missing = bool(wanted) and wanted not in want_items
                if is_missing:
                    want_items.append(wanted)
                if have != want_items:
                    combo.blockSignals(True)
                    combo.clear()
                    combo.addItem(t("AUD_FOLLOW"), DEVICE_FOLLOW_DEFAULT)
                    for d in devices:
                        combo.addItem(d.name, d.id)
                    if is_missing:
                        combo.addItem(t("AUD_DEVICE_MISSING_ITEM", device=self._names[kind] or wanted), wanted)
                    combo.blockSignals(False)
                combo.blockSignals(True)
                combo.setCurrentIndex(max(0, combo.findData(wanted)))
                combo.blockSignals(False)
                default = next((d for d in devices if d.is_default), None) or (devices[0] if devices else None)
                if kind == StreamKind.MIC and not devices and self.ctx.recorder.devices is not None:
                    now.setText(t("AUD_NO_MIC"))
                    now.show()
                else:
                    now.setText(t("AUD_NOW", device=default.name) if default else "")
                    now.setVisible(not wanted and default is not None)
                missing.setText(t("AUD_DEVICE_MISSING", device=self._names[kind] or wanted) if is_missing else "")
                missing.setVisible(is_missing)
        finally:
            self._loading = was_loading

    def _on_device_changed(self) -> None:
        if self._loading:
            return
        for combo in (self.spk_combo, self.mic_combo):
            combo.setProperty("wanted", combo.currentData() or "")
        self._fill_devices()
        if self.isVisible():
            self.ctx.recorder.request_preview(self, self.spk_combo.currentData() or "", self.mic_combo.currentData() or "")

    def _play_test_sound(self) -> None:
        device_id = self.spk_combo.currentData() or ""
        self.test_sound.setEnabled(False)
        recorder = self.ctx.services.recorder
        bridge.run_async(lambda: recorder.play_test_tone(device_id, 2.0), lambda _r: self.test_sound.setEnabled(not self.ctx.recorder.is_active),
                         lambda e: (log.warning("test sound failed: %r", e), self.test_sound.setEnabled(True)))

    def _on_levels(self, spk: float, mic: float) -> None:
        if self.isVisible():
            self.spk_meter.set_level(spk)
            self.mic_meter.set_level(mic)

    def recording_changed(self, active: bool) -> None:
        self.test_sound.setEnabled(not active)  # the tone would be recorded into the meeting

    def showEvent(self, event) -> None:
        self.ctx.refresh_devices()
        self.ctx.recorder.request_preview(self, self.spk_combo.currentData() or "", self.mic_combo.currentData() or "")
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self.ctx.recorder.release_preview(self)
        super().hideEvent(event)


def _Box(layout):
    from PySide6.QtWidgets import QWidget

    w = QWidget()
    layout.setContentsMargins(0, 0, 0, 0)
    w.setLayout(layout)
    return w
