"""Settings, Transcription: the tabs General / This PC / Remote GPU with their Test buttons. OWNER: D."""
from __future__ import annotations

import json
import shlex

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QRadioButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...contracts.settings import (
    ENGINE_LOCAL,
    ENGINE_REMOTE,
    GPU_JOB_PRESET_CANCEL,
    GPU_JOB_PRESET_COMMAND,
    GPU_JOB_PRESET_ID,
    REMOTE_PLACEHOLDERS,
    REMOTE_REQUIRED_PLACEHOLDERS,
    Settings,
)
from ...contracts.types import TestResult
from .. import dialogs, fmt, icons
from ..saved_voices import SavedVoicesDialog
from ..texts import has, t
from ..widgets import Banner, TestRow, button, icon_button, label, switch
from .base import SettingsPage, field_row, hinted_check, inline_row

PRESET_CUSTOM = "custom"
# name -> (download size, note text id)   (ARCHITECTURE section 13)
MODELS = {
    "tiny": ("75 MB", "TRX_MODEL_NOTE_TINY"),
    "base": ("145 MB", "TRX_MODEL_NOTE_BASE"),
    "small": ("480 MB", "TRX_MODEL_NOTE_SMALL"),
    "medium": ("1.5 GB", "TRX_MODEL_NOTE_MEDIUM"),
    "large-v3-turbo": ("1.6 GB", "TRX_MODEL_NOTE_TURBO"),
    "large-v3": ("3.1 GB", "TRX_MODEL_NOTE_LARGE"),
}
BIG_FOR_SMALL_GPU = ("medium", "large-v3-turbo", "large-v3")
ENGINE_NAMES = {ENGINE_LOCAL: "JOBS_ENGINE_LOCAL", ENGINE_REMOTE: "JOBS_ENGINE_REMOTE"}


def describe_local(result: TestResult) -> list[tuple[bool, str]]:
    key = "TEST_" + result.code.upper()
    if result.ok and result.code == "local_ok":
        try:
            d = json.loads(result.detail or "{}")
        except ValueError:
            d = {}
        seconds = float(d.get("seconds") or result.seconds or 0)
        device = t("TEST_DEVICE_GPU") if str(d.get("device", "")).startswith("cuda") else t("TEST_DEVICE_CPU")
        estimate = fmt.duration_words(d.get("hour_estimate_seconds") or seconds * 360)
        return [(True, t("TEST_LOCAL_OK", seconds=round(seconds), device=device, estimate=estimate))]
    if not result.ok and result.code.startswith("local_") and has(key):
        return [(False, t(key))]
    return [(False, t("TEST_LOCAL_OTHER"))]


def describe_remote(result: TestResult, command: str = "") -> list[tuple[bool, str]]:
    key = "TEST_" + result.code.upper()
    if result.ok and result.code == "remote_ok":
        return [(True, t("TEST_REMOTE_OK", duration=fmt.duration_words(result.seconds or 0)))]
    if result.code == "remote_no_cmd":
        try:
            program = shlex.split(command)[0]
        except (ValueError, IndexError):
            program = command
        return [(False, t("TEST_REMOTE_NO_CMD", command=program))]
    if not result.ok and result.code.startswith("remote_") and has(key):
        return [(False, t(key))]
    return [(False, t("TEST_REMOTE_OTHER"))]


def test_step_text(code: str) -> str:
    """Busy text for a step a test reports. Unknown steps keep the last text."""
    name, _, value = code.partition(":")
    if name in ("send", "run", "get"):
        return t("TEST_REMOTE_STEP_" + name.upper())
    if name.startswith("download"):
        try:
            return t("TEST_LOCAL_DOWNLOADING", p=int(float(value)))
        except ValueError:
            return t("TEST_LOCAL_DOWNLOADING", p=0)
    return ""


test_step_text.__test__ = False  # not a pytest test


def model_combo(names: tuple[str, ...], with_notes: bool = True) -> QComboBox:
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    combo.setMinimumWidth(300)
    for name in names:
        size, note = MODELS[name]
        combo.addItem(t("TRX_MODEL_ITEM", name=name, size=size, note=t(note)) if with_notes else name, name)
    return combo


def combo_model(combo: QComboBox) -> str:
    i = combo.currentIndex()
    text = combo.currentText().strip()
    if i >= 0 and text == combo.itemText(i):
        return combo.itemData(i) or text
    found = combo.findText(text)
    return combo.itemData(found) if found >= 0 else text


def set_combo_model(combo: QComboBox, value: str) -> None:
    i = combo.findData(value)
    if i >= 0:
        combo.setCurrentIndex(i)
    else:
        combo.setCurrentIndex(-1)
        combo.setEditText(value)


class TranscriptionPage(SettingsPage):
    page_id = "transcription"
    title_key = "SET_PAGE_TRX"

    def __init__(self, ctx, window=None) -> None:
        super().__init__(ctx, window)
        self._notice_accepted = False
        self._preset_guard = False
        self.tabs = QTabWidget()
        self.form.addWidget(self.tabs, 1)
        self._build_general()
        self._build_local()
        self._build_remote()

    # ================================================================== tab General
    def _build_general(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 16, 4, 8)
        lay.setSpacing(12)
        self.default_combo = QComboBox()
        for engine, key in ENGINE_NAMES.items():
            self.default_combo.addItem(t(key), engine)
        self.default_combo.currentIndexChanged.connect(self._on_default_changed)
        lay.addLayout(field_row(t("TRX_DEFAULT_LBL"), self.default_combo))
        order_label = label(t("TRX_ORDER_LBL"))
        lay.addWidget(order_label)
        self.order_list = QListWidget()
        self.order_list.setFixedHeight(76)
        self.order_list.setMaximumWidth(360)
        self.order_list.setAccessibleName(t("TRX_ORDER_LBL"))
        order_label.setBuddy(self.order_list)
        self.order_list.itemChanged.connect(self._on_order_item_changed)
        self.up_button = icon_button("arrow-up", t("TRX_TIP_UP"))
        self.down_button = icon_button("arrow-down", t("TRX_TIP_DOWN"))
        self.up_button.clicked.connect(lambda: self.move_engine(-1))
        self.down_button.clicked.connect(lambda: self.move_engine(1))
        QShortcut(QKeySequence("Alt+Up"), self.order_list, activated=lambda: self.move_engine(-1), context=Qt.ShortcutContext.WidgetShortcut)
        QShortcut(QKeySequence("Alt+Down"), self.order_list, activated=lambda: self.move_engine(1), context=Qt.ShortcutContext.WidgetShortcut)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.order_list)
        arrows = QVBoxLayout()
        arrows.setSpacing(4)
        arrows.addWidget(self.up_button)
        arrows.addWidget(self.down_button)
        arrows.addStretch(1)
        row.addLayout(arrows)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(label(t("TRX_ORDER_PRIVATE"), "hint"))
        self.bind("transcription.default_engine", self.default_combo.currentData, self._set_default, self.default_combo.currentIndexChanged)
        self.bind("transcription.fallback_order", self.fallback_order, self._set_order)
        self.bind("transcription.upload_notice_accepted", lambda: self._notice_accepted, self._set_notice)

        lay.addSpacing(12)
        lay.addWidget(label(t("TRX_RETRY_HEAD"), "subtitle"))
        self.tries = QSpinBox()
        self.tries.setRange(1, 10)
        self.tries.setAccessibleName(t("TRX_RETRY_HEAD"))
        self.minutes = QSpinBox()
        self.minutes.setRange(1, 240)
        self.minutes.setAccessibleName(t("TRX_REMOTE_LIMIT_UNIT"))
        self.bind_spin("transcription.max_attempts", self.tries)
        self.bind_spin("transcription.retry_minutes", self.minutes)
        lay.addLayout(inline_row("TRX_RETRY_LINE", {"n": self.tries, "m": self.minutes}))
        self.after_next = QRadioButton(t("TRX_AFTER_NEXT"))
        self.after_wait = QRadioButton(t("TRX_AFTER_WAIT"))
        group = QButtonGroup(self)
        group.addButton(self.after_next)
        group.addButton(self.after_wait)
        after = QVBoxLayout()
        after.setSpacing(4)
        after.addWidget(self.after_next)
        after.addWidget(self.after_wait)
        after_row = QHBoxLayout()
        after_row.setSpacing(12)
        after_label = label(t("TRX_AFTER_LBL"))
        after_label.setBuddy(self.after_next)
        after_row.addWidget(after_label, 0, Qt.AlignmentFlag.AlignTop)
        after_row.addLayout(after)
        after_row.addStretch(1)
        lay.addLayout(after_row)
        self.bind("transcription.after_retries", lambda: "wait" if self.after_wait.isChecked() else "fallback",
                  lambda v: (self.after_wait if v == "wait" else self.after_next).setChecked(True), self.after_next.toggled)

        lay.addSpacing(12)
        self.language = QComboBox()
        self.language.setMinimumWidth(260)
        dialogs.fill_language_combo(self.language, "auto")
        self.bind_combo("transcription.language", self.language)
        lay.addLayout(field_row(t("TRX_LANG_LBL"), self.language, t("TRX_LANG_HINT")))
        self.separate = self.bind_check("transcription.diarization", switch(t("TRX_SEPARATE")))
        lay.addLayout(hinted_check(self.separate, t("TRX_SEPARATE_HINT")))
        self.voices_box = self.bind_check("transcription.remember_voices", switch(t("TRX_VOICES")))
        lay.addLayout(hinted_check(self.voices_box, t("TRX_VOICES_HINT")))
        self.voices_button = button("")
        self.voices_button.clicked.connect(self._open_voices)
        lay.addWidget(self.voices_button, 0, Qt.AlignmentFlag.AlignLeft)
        self._show_voices()
        self.ctx.db.changed.connect(self._show_voices)
        lay.addSpacing(12)
        self.words = QPlainTextEdit()
        self.words.setFixedHeight(96)
        self.words.setAccessibleName(t("TRX_WORDS_LBL"))
        lay.addLayout(field_row(t("TRX_WORDS_LBL"), self.bind_lines("transcription.vocabulary", self.words), t("TRX_WORDS_HINT")))
        lay.addStretch(1)
        self.tabs.addTab(page, t("TRX_TAB_GENERAL"))

    def _show_voices(self) -> None:
        self.voices_button.setText(t("TRX_VOICES_BTN", n=len(self.ctx.services.voices.names())))

    def _open_voices(self) -> None:
        SavedVoicesDialog(self.ctx.services.voices, self.window()).exec()
        self._show_voices()

    def _order_engines(self) -> list[str]:
        return [self.order_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.order_list.count())]

    def fallback_order(self) -> list[str]:
        """Ticked engines in list order; the default engine is always first."""
        out = []
        for i in range(self.order_list.count()):
            item = self.order_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                out.append(item.data(Qt.ItemDataRole.UserRole))
        return out

    def _rebuild_order(self, engines: list[str], ticked: set[str], select: str | None = None) -> None:
        default = self.default_combo.currentData()
        engines = [default] + [e for e in engines if e != default]
        self.order_list.blockSignals(True)
        self.order_list.clear()
        for i, engine in enumerate(engines):
            item = QListWidgetItem(f"{i + 1}. {t(ENGINE_NAMES.get(engine, 'JOBS_ENGINE_REMOTE'))}")
            item.setData(Qt.ItemDataRole.UserRole, engine)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if engine in ticked or engine == default else Qt.CheckState.Unchecked)
            self.order_list.addItem(item)
            if engine == select:
                self.order_list.setCurrentItem(item)
        self.order_list.blockSignals(False)

    def _set_default(self, engine: str) -> None:
        self.default_combo.blockSignals(True)
        self.default_combo.setCurrentIndex(max(0, self.default_combo.findData(engine)))
        self.default_combo.blockSignals(False)

    def _set_order(self, order: list[str]) -> None:
        engines = list(order) + [e for e in ENGINE_NAMES if e not in order]
        self._rebuild_order(engines, set(order))

    def _set_notice(self, accepted: bool) -> None:
        self._notice_accepted = bool(accepted)

    def _allow_remote(self) -> bool:
        """The 'audio leaves this PC' notice, the first time Remote GPU is chosen or ticked (3.11)."""
        if self._notice_accepted:
            return True
        allowed, ask_again = dialogs.upload_notice(self.window(), self.ask_box.isChecked())
        if allowed:
            self._notice_accepted = True
            self.ask_box.setChecked(ask_again)
            self.touch()
        return allowed

    def _on_default_changed(self) -> None:
        if self._loading:
            return
        engine = self.default_combo.currentData()
        ticked = set(self.fallback_order())
        if engine == ENGINE_REMOTE and not self._allow_remote():
            self._set_default(self._order_engines()[0] if self.order_list.count() else ENGINE_LOCAL)
            return
        self._rebuild_order(self._order_engines(), ticked | {engine}, select=engine)
        self.touch()

    def _on_order_item_changed(self, item: QListWidgetItem) -> None:
        engine = item.data(Qt.ItemDataRole.UserRole)
        ticked = item.checkState() == Qt.CheckState.Checked
        if engine == self.default_combo.currentData() and not ticked:  # the default engine is always ticked
            self.order_list.blockSignals(True)
            item.setCheckState(Qt.CheckState.Checked)
            self.order_list.blockSignals(False)
            return
        if engine == ENGINE_REMOTE and ticked and not self._loading and not self._allow_remote():
            self.order_list.blockSignals(True)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.order_list.blockSignals(False)
            return
        self.touch()

    def move_engine(self, delta: int) -> None:
        row = self.order_list.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < self.order_list.count():
            return
        engines = self._order_engines()
        ticked = set(self.fallback_order())
        moved = engines[row]
        engines[row], engines[target] = engines[target], engines[row]
        new_default = engines[0]
        if new_default != self.default_combo.currentData():  # the first engine in the list is the default
            if new_default == ENGINE_REMOTE and not self._allow_remote():
                return
            self._set_default(new_default)
            ticked.add(new_default)
        self._rebuild_order(engines, ticked, select=moved)
        self.touch()

    # ================================================================== tab This PC
    def _build_local(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 16, 4, 8)
        lay.setSpacing(12)
        lay.addWidget(label(t("TRX_LOCAL_INTRO"), wrap=True))
        self.local_model = model_combo(tuple(MODELS))
        self.local_model_hint = label("", "hint", wrap=True)
        self.local_model.currentTextChanged.connect(self._refresh_local_hints)
        self.bind("engine.local.model", lambda: combo_model(self.local_model), lambda v: set_combo_model(self.local_model, v),
                  self.local_model.currentTextChanged)
        self.local_gpu_warn = label(t("TRX_LOCAL_GPU_SMALL"), "warnhint", wrap=True)
        lay.addLayout(field_row(t("TRX_LOCAL_MODEL"), self.local_model,
                                below=[self.error_label(self.local_model), self.local_model_hint, self.local_gpu_warn]))
        self.local_device = QComboBox()
        for value, key in (("auto", "TRX_LOCAL_DEV_AUTO"), ("cpu", "TRX_LOCAL_DEV_CPU"), ("cuda", "TRX_LOCAL_DEV_GPU")):
            self.local_device.addItem(t(key), value)
        self.bind_combo("engine.local.device", self.local_device)
        self.local_device.currentIndexChanged.connect(self._refresh_local_hints)
        lay.addLayout(field_row(t("TRX_LOCAL_DEVICE"), self.local_device))
        self.local_prec = QComboBox()
        for value, key in (("auto", "TRX_LOCAL_PREC_AUTO"), ("int8", "TRX_LOCAL_PREC_INT8"), ("float16", "TRX_LOCAL_PREC_F16"),
                           ("float32", "TRX_LOCAL_PREC_F32")):
            self.local_prec.addItem(t(key), value)
        self.bind_combo("engine.local.compute_type", self.local_prec)
        lay.addLayout(field_row(t("TRX_LOCAL_PREC"), self.local_prec))
        lay.addSpacing(8)
        self.local_test = TestRow(t("TRX_LOCAL_TEST"), lambda on_step: self.ctx.queue.test_engine(ENGINE_LOCAL, on_step), describe_local,
                                  test_step_text, before=lambda: self.save_before_test(self.local_test))
        lay.addWidget(self.local_test)
        lay.addStretch(1)
        self.tabs.addTab(page, t("TRX_TAB_LOCAL"))

    def _refresh_local_hints(self) -> None:
        name = combo_model(self.local_model)
        size = MODELS.get(name, ("", ""))[0]
        text = t("TRX_LOCAL_MODEL_HINT", size=size) if size else t("TRX_LOCAL_MODEL_HINT", size="?").replace(" (?)", "")
        self.local_model_hint.setText(text)
        self.local_gpu_warn.setVisible(self.local_device.currentData() == "cuda" and name in BIG_FOR_SMALL_GPU)

    # ================================================================== tab Remote GPU
    def _build_remote(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(4, 16, 4, 8)
        lay.setSpacing(12)
        lay.addWidget(label(t("TRX_REMOTE_INTRO"), wrap=True))
        lay.addWidget(Banner("warn", t("TRX_REMOTE_WARN")))
        self.preset = QComboBox()
        self.preset.addItem(t("TRX_REMOTE_PRESET_COLAB"), GPU_JOB_PRESET_ID)
        self.preset.addItem(t("TRX_REMOTE_PRESET_CUSTOM"), PRESET_CUSTOM)
        self.bind_combo("engine.remote.preset", self.preset)
        self.preset.currentIndexChanged.connect(self._on_preset_changed)
        lay.addLayout(field_row(t("TRX_REMOTE_PRESET"), self.preset))
        self.gpu = QLineEdit()
        self.gpu.setFixedWidth(120)
        self.bind_line("engine.remote.gpu", self.gpu)
        lay.addLayout(field_row(t("TRX_REMOTE_GPU"), self.gpu, below=[self.error_label(self.gpu)]))
        self.limit = QSpinBox()
        self.limit.setRange(5, 600)
        self.bind_spin("engine.remote.max_minutes", self.limit)
        self.limit.valueChanged.connect(self._refresh_remote_hints)
        self.limit_warn = label(t("TRX_REMOTE_LIMIT_HINT"), "warnhint", wrap=True)
        lay.addLayout(field_row(t("TRX_REMOTE_LIMIT"), self.limit, extra=[label(t("TRX_REMOTE_LIMIT_UNIT"))], below=[self.limit_warn]))
        # The 'slow on this PC' notes do not apply to a remote GPU, so the names are shown plain.
        self.remote_model = model_combo(("large-v3", "large-v3-turbo", "medium", "small"), with_notes=False)
        self.bind("engine.remote.model", lambda: combo_model(self.remote_model), lambda v: set_combo_model(self.remote_model, v),
                  self.remote_model.currentTextChanged)
        lay.addLayout(field_row(t("TRX_REMOTE_MODEL"), self.remote_model, below=[self.error_label(self.remote_model)]))

        head = QHBoxLayout()
        cmd_label = label(t("TRX_REMOTE_CMD"), "strong")
        head.addWidget(cmd_label)
        head.addStretch(1)
        self.reset_button = button(t("TRX_REMOTE_RESET"))
        self.reset_button.clicked.connect(self.reset_to_preset)
        head.addWidget(self.reset_button)
        lay.addLayout(head)
        self.command = QPlainTextEdit()
        self.command.setProperty("role", "mono")
        self.command.setFixedHeight(76)
        self.command.setAccessibleName(t("TRX_REMOTE_CMD"))
        cmd_label.setBuddy(self.command)
        self.bind("engine.remote.command", lambda: " ".join(self.command.toPlainText().split()), self.command.setPlainText, self.command.textChanged)
        self.command.textChanged.connect(self._on_command_edited)
        lay.addWidget(self.command)
        lay.addWidget(self.error_label(self.command))
        lay.addWidget(label(t("TRX_REMOTE_CMD_HINT", placeholders=" ".join(REMOTE_PLACEHOLDERS)), "hint", wrap=True))
        self.ask_box = self.bind_check("transcription.ask_before_upload", switch(t("TRX_REMOTE_ASK")))
        lay.addWidget(self.ask_box)

        # ---- advanced
        self.adv_toggle = button(t("TRX_REMOTE_ADV"), "link", "chevron-right")
        self.adv_toggle.setCheckable(True)
        self.adv_toggle.toggled.connect(self._toggle_advanced)
        lay.addWidget(self.adv_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.advanced = QWidget()
        adv = QVBoxLayout(self.advanced)
        adv.setContentsMargins(0, 0, 0, 0)
        adv.setSpacing(12)
        self.pips = QPlainTextEdit()
        self.pips.setProperty("role", "mono")
        self.pips.setFixedHeight(84)
        self.bind_lines("engine.remote.pip_packages", self.pips)
        adv.addLayout(field_row(t("TRX_REMOTE_PIPS"), self.pips, t("TRX_REMOTE_PIPS_HINT")))
        self.cancel_cmd = QLineEdit()
        self.cancel_cmd.setProperty("role", "mono")
        self.cancel_cmd.setMinimumWidth(380)
        self.bind_line("engine.remote.cancel_command", self.cancel_cmd)
        adv.addLayout(field_row(t("TRX_REMOTE_CANCEL"), self.cancel_cmd, t("TRX_REMOTE_CANCEL_HINT") + " " + t("TRX_REMOTE_CANCEL_NOTE")))
        self.input_flag, self.pip_flag = QLineEdit(), QLineEdit()
        for edit, key, text in ((self.input_flag, "engine.remote.input_flag", "TRX_REMOTE_INPUT_FLAG"),
                                (self.pip_flag, "engine.remote.pip_flag", "TRX_REMOTE_PIP_FLAG")):
            edit.setProperty("role", "mono")
            edit.setFixedWidth(120)
            self.bind_line(key, edit)
            adv.addLayout(field_row(t(text), edit))
        self.remote_prec = QComboBox()
        for value, key in (("float16", "TRX_LOCAL_PREC_F16"), ("int8_float16", ""), ("int8", "TRX_LOCAL_PREC_INT8"), ("float32", "TRX_LOCAL_PREC_F32")):
            self.remote_prec.addItem(t(key) if key else value, value)
        self.bind_combo("engine.remote.compute_type", self.remote_prec)
        adv.addLayout(field_row(t("TRX_REMOTE_PREC"), self.remote_prec))
        self.no_gpu_codes, self.timeout_codes = QLineEdit(), QLineEdit()
        for edit, key, text in ((self.no_gpu_codes, "engine.remote.no_gpu_exit_codes", "TRX_REMOTE_NO_GPU_CODES"),
                                (self.timeout_codes, "engine.remote.timeout_exit_codes", "TRX_REMOTE_TIMEOUT_CODES")):
            edit.setFixedWidth(160)
            self.bind(key, lambda e=edit: self._codes(e) or [], lambda v, e=edit: e.setText(", ".join(str(x) for x in v)), edit.textChanged)
            adv.addLayout(field_row(t(text), edit, below=[self.error_label(edit)]))
        self.part = QSpinBox()
        self.part.setRange(0, 600)
        self.part.setSpecialValueText(t("TRX_REMOTE_PART_AUTO"))
        self.bind_spin("engine.remote.part_minutes", self.part)
        adv.addLayout(field_row(t("TRX_REMOTE_PART"), self.part, t("TRX_REMOTE_PART_HINT"), extra=[label(t("TRX_REMOTE_LIMIT_UNIT"))]))
        self.extra_wait = QSpinBox()
        self.extra_wait.setRange(0, 1440)
        self.bind_spin("engine.remote.extra_wait_minutes", self.extra_wait)
        adv.addLayout(field_row(t("TRX_REMOTE_EXTRA_WAIT"), self.extra_wait, t("TRX_REMOTE_EXTRA_WAIT_HINT"), extra=[label(t("TRX_REMOTE_LIMIT_UNIT"))]))
        self.advanced.hide()
        lay.addWidget(self.advanced)

        lay.addSpacing(8)
        self.remote_test = TestRow(t("TRX_REMOTE_TEST"), lambda on_step: self.ctx.queue.test_engine(ENGINE_REMOTE, on_step),
                                   lambda r: describe_remote(r, self.command.toPlainText()), test_step_text,
                                   before=self._before_remote_test, intro=t("TEST_REMOTE_INTRO"))
        lay.addWidget(self.remote_test)
        lay.addStretch(1)
        self.tabs.addTab(page, t("TRX_TAB_REMOTE"))

    def _toggle_advanced(self, on: bool) -> None:
        self.advanced.setVisible(on)
        self.adv_toggle.setIcon(icons.icon("chevron-down" if on else "chevron-right", "accent"))

    @staticmethod
    def _codes(edit: QLineEdit) -> list[int] | None:
        """Whole numbers separated by commas; None when the text is not that."""
        out = []
        for part in edit.text().replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit():
                return None
            out.append(int(part))
        return out

    def _before_remote_test(self) -> bool:
        return self._allow_remote() and self.save_before_test(self.remote_test)

    def _on_preset_changed(self) -> None:
        if self._loading or self._preset_guard:
            return
        if self.preset.currentData() == GPU_JOB_PRESET_ID:
            self.reset_to_preset()
        self._refresh_remote_hints()

    def reset_to_preset(self) -> None:
        self._preset_guard = True
        try:
            self.command.setPlainText(GPU_JOB_PRESET_COMMAND)
            self.cancel_cmd.setText(GPU_JOB_PRESET_CANCEL)
            self.preset.setCurrentIndex(self.preset.findData(GPU_JOB_PRESET_ID))
        finally:
            self._preset_guard = False
        self.set_error(self.command, None)
        self._refresh_remote_hints()

    def _on_command_edited(self) -> None:
        if self._loading or self._preset_guard:
            return
        if " ".join(self.command.toPlainText().split()) != GPU_JOB_PRESET_COMMAND and self.preset.currentData() != PRESET_CUSTOM:
            self._preset_guard = True
            self.preset.setCurrentIndex(self.preset.findData(PRESET_CUSTOM))
            self._preset_guard = False
            self._refresh_remote_hints()

    def _refresh_remote_hints(self) -> None:
        self.limit_warn.setVisible(self.preset.currentData() == GPU_JOB_PRESET_ID and self.limit.value() > 60)

    # ================================================================== page hooks
    def after_load(self, settings: Settings) -> None:
        self._set_order(settings.transcription.fallback_order)
        self._refresh_local_hints()
        self._refresh_remote_hints()

    def validate(self) -> QWidget | None:
        first: QWidget | None = None

        def check(widget: QWidget, text: str | None, tab: int) -> None:
            nonlocal first
            if self.set_error(widget, text) and first is None:
                first = widget
                self.tabs.setCurrentIndex(tab)
                if widget in (self.no_gpu_codes, self.timeout_codes):
                    self.adv_toggle.setChecked(True)

        # The UI spec has no text for an empty model or GPU box; the general 'correct the marked fields' text is used.
        check(self.local_model, None if combo_model(self.local_model) else t("SET_FIX_ERRORS"), 1)
        command = self.command.toPlainText()
        missing = [p for p in REMOTE_REQUIRED_PLACEHOLDERS if p not in command]
        check(self.command, t("TRX_REMOTE_TPL_MISSING", missing=" ".join(missing)) if missing else None, 2)
        check(self.remote_model, None if combo_model(self.remote_model) else t("SET_FIX_ERRORS"), 2)
        check(self.gpu, None if self.gpu.text().strip() else t("SET_FIX_ERRORS"), 2)
        for edit in (self.no_gpu_codes, self.timeout_codes):
            check(edit, None if self._codes(edit) is not None else t("TRX_REMOTE_CODES_ERR"), 2)
        return first
