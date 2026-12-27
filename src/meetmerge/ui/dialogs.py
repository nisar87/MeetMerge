"""Confirmations and notices (UI-SPEC 3.9 to 3.17). Every question goes through `ask` or one of the
dialog classes here; tests replace `ask` or drive the classes directly, so no test ever blocks on a
modal window. OWNER: D.
"""
from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..contracts.settings import ENGINE_LOCAL, ENGINE_REMOTE, Settings
from ..contracts.storage import BIN_DAYS
from ..contracts.types import MeetingRow
from . import fmt, icons
from .languages import LANGUAGES
from .level_meter import LevelMeter
from .texts import t
from .widgets import ElidedLabel, button, label, set_invalid, switch

DIALOG_W = 440
opened_paths: list[str] = []  # what open_folder was asked to open (also lets tests check it)


def open_folder(path: str | Path) -> None:
    """Show a folder in Explorer. Does nothing on the offscreen test platform."""
    opened_paths.append(str(path))
    if QGuiApplication.platformName() != "offscreen":
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class BaseDialog(QDialog):
    """Title, optional icon, body text, room for fields, and a right-aligned button row with the safe
    button on the left and the action on the right (UI-SPEC section 8)."""

    def __init__(self, parent: QWidget | None, title: str, body: str = "", icon: str = "", width: int = DIALOG_W) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(width)
        self.choice = ""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(12)
        if icon:
            token = {"triangle-alert": "warn.icon", "circle-alert": "rec", "info": "accent"}.get(icon, "text.secondary")
            pic = QLabel()
            pic.setPixmap(icons.token_pixmap(icon, token, 20))
            pic.setFixedSize(20, 20)
            top.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        self.content = QVBoxLayout()
        self.content.setSpacing(12)
        top.addLayout(self.content, 1)
        outer.addLayout(top)
        self.body_label = label(body, wrap=True)
        self.body_label.setMinimumWidth(width - 80)
        if body:
            self.content.addWidget(self.body_label)
        self.button_row = QHBoxLayout()
        self.button_row.setSpacing(8)
        self.button_row.addStretch(1)
        outer.addLayout(self.button_row)
        self.buttons: dict[str, object] = {}

    def add_button(self, key: str, text: str, kind: str = "secondary", *, accept: bool = False, default: bool = False, icon_name: str | None = None):
        btn = button(text, kind, icon_name)
        self.buttons[key] = btn

        def click() -> None:
            self.choice = key
            (self.accept if accept else self.reject)()

        btn.clicked.connect(click)
        btn.setAutoDefault(default)
        btn.setDefault(default)
        if default:
            btn.setFocus()
        self.button_row.addWidget(btn)
        return btn

    def text(self) -> str:
        return self.body_label.text()


def ask(parent: QWidget | None, title: str, body: str, yes: str, no: str, *, danger: bool = False, default_yes: bool = False,
        icon: str = "") -> bool:
    """A question with two verb buttons. The safe button is the default unless `default_yes`. Esc = no."""
    dlg = BaseDialog(parent, title, body, icon)
    dlg.add_button("no", no, default=not default_yes)
    dlg.add_button("yes", yes, "dangerfill" if danger else "primary", accept=True, default=default_yes,
                   icon_name="trash-2" if danger else None)
    return dlg.exec() == QDialog.DialogCode.Accepted


def tell(parent: QWidget | None, title: str, body: str, icon: str = "info") -> None:
    """A message the user must see, with one Close button."""
    dlg = BaseDialog(parent, title, body, icon)
    dlg.add_button("close", t("BTN_CLOSE"), "primary", accept=True, default=True)
    dlg.exec()


def ask_text(key: str, parent: QWidget | None, title: str, *, danger: bool = False, default_yes: bool = False, **kw) -> bool:
    """`ask` for a spec text that carries its own two button texts (KEY, KEY_NO, KEY_YES)."""
    return ask(parent, title, t(key, **kw), t(key + "_YES"), t(key + "_NO"), danger=danger, default_yes=default_yes)


# --------------------------------------------------------------------------- 3.11 first-upload notice


class UploadNoticeDialog(BaseDialog):
    """'Audio will leave this PC'. accepted() -> allowed. `ask_again` is the tick."""

    def __init__(self, parent: QWidget | None = None, ask_again: bool = False) -> None:
        super().__init__(parent, t("UPLOAD_TITLE"), t("UPLOAD_BODY"), "triangle-alert", 480)
        for key in ("UPLOAD_POINT_1", "UPLOAD_POINT_2", "UPLOAD_POINT_3"):
            self.content.addWidget(label("•  " + t(key), wrap=True))
        self.ask_again_box = QCheckBox(t("UPLOAD_ASK_AGAIN"))
        self.ask_again_box.setChecked(ask_again)
        self.content.addWidget(self.ask_again_box)
        self.add_button("keep", t("UPLOAD_BTN_KEEP"), default=True)
        self.add_button("allow", t("UPLOAD_BTN_ALLOW"), "primary", accept=True)

    @property
    def ask_again(self) -> bool:
        return self.ask_again_box.isChecked()


def upload_notice(parent: QWidget | None, ask_again: bool = False) -> tuple[bool, bool]:
    """Show the notice. Returns (allowed, ask every time)."""
    dlg = UploadNoticeDialog(parent, ask_again)
    allowed = dlg.exec() == QDialog.DialogCode.Accepted
    return allowed, dlg.ask_again


def ask_upload_each(parent: QWidget | None, title: str, duration_ms: int) -> bool:
    """'Needs your OK' for one meeting. True = send this meeting, False = use this PC."""
    return ask(parent, t("UPLOAD_ASK_TITLE"), t("UPLOAD_ASK_EACH", title=title, duration=fmt.duration_short(duration_ms)),
               t("UPLOAD_ASK_EACH_YES"), t("UPLOAD_ASK_EACH_NO"), icon="triangle-alert")


# --------------------------------------------------------------------------- 3.12 delete


def meeting_line(row: MeetingRow) -> str:
    return f'"{row.title}", {fmt.date_long(fmt.parse_utc(row.started_at))}, {fmt.duration_short(row.duration_ms)}'


def delete_meeting_text(rows: Sequence[MeetingRow], has_job: bool) -> tuple[str, str, str]:
    """(title, body, button) of the delete confirmation for one or several meetings."""
    if len(rows) == 1:
        title, btn = t("DEL_TITLE"), t("DEL_BTN")
        lines = [meeting_line(rows[0])]
    else:
        title, btn = t("DEL_TITLE_MANY", n=len(rows)), t("DEL_BTN_MANY", n=len(rows))
        lines = [f'"{r.title}"' for r in rows[:5]]
        if len(rows) > 5:
            lines.append(f"and {len(rows) - 5} more")
    body = "\n".join(lines) + "\n\n" + t("DEL_BODY", days=BIN_DAYS)
    if has_job:
        body += "\n" + t("DEL_JOB_LINE")
    return title, body, btn


def confirm_delete_meetings(parent: QWidget | None, rows: Sequence[MeetingRow], has_job: bool = False) -> bool:
    title, body, btn = delete_meeting_text(rows, has_job)
    return ask(parent, title, body, btn, t("BTN_CANCEL"), danger=True)


def confirm_delete_forever(parent: QWidget | None, rows: Sequence[MeetingRow]) -> bool:
    title, body, btn = delete_meeting_text(rows, False)
    return ask(parent, title, body.replace(t("DEL_BODY", days=BIN_DAYS), t("BIN_FOREVER_BODY")), t("BIN_BTN_FOREVER"), t("BTN_CANCEL"), danger=True)


def confirm_delete_audio(parent: QWidget | None, row: MeetingRow) -> bool:
    return ask(parent, t("DEL_AUDIO_TITLE"), meeting_line(row) + "\n\n" + t("DEL_AUDIO_BODY"), t("DEL_AUDIO_BTN"), t("BTN_CANCEL"), danger=True)


# --------------------------------------------------------------------------- 3.13 disk space

JOURNAL_BYTES_PER_HOUR = 230 * 1024 * 1024  # two WAV streams at 16 kHz (ARCHITECTURE 5.4)


class DiskDialog(BaseDialog):
    """Low disk space before recording. choice: 'anyway' | 'cancel' | 'open'. `block` removes 'Record anyway'."""

    def __init__(self, parent: QWidget | None, free_bytes: int, drive: str, stop_bytes: int, block: bool,
                 bytes_per_hour: int = JOURNAL_BYTES_PER_HOUR) -> None:
        if block:
            title = t("DISK_BLOCK_TITLE")
            body = t("DISK_BLOCK_BODY", free=fmt.size(free_bytes), drive=drive, needed=fmt.size(stop_bytes))
        else:
            title = t("DISK_WARN_TITLE")
            usable = max(0, free_bytes - stop_bytes)
            body = t("DISK_WARN_BODY", free=fmt.size(free_bytes), drive=drive, hours=fmt.duration_words(usable / bytes_per_hour * 3600))
        super().__init__(parent, title, body, "triangle-alert", 480)
        self.add_button("open", t("DISK_BTN_OPEN"))
        self.add_button("cancel", t("BTN_CANCEL"), default=True)
        if not block:
            self.add_button("anyway", t("DISK_BTN_ANYWAY"), "primary", accept=True)


def disk_dialog(parent: QWidget | None, free_bytes: int, home: Path, stop_bytes: int, block: bool) -> bool:
    """True = record anyway."""
    drive = home.drive or str(home.anchor) or str(home)
    dlg = DiskDialog(parent, free_bytes, drive, stop_bytes, block)
    dlg.exec()
    if dlg.choice == "open":
        open_folder(home)
    return dlg.choice == "anyway"


# --------------------------------------------------------------------------- 3.14 transcribe again


def fill_language_combo(combo: QComboBox, current: str) -> None:
    combo.addItem(t("TRX_LANG_AUTO"), "auto")
    for code, name in LANGUAGES:
        combo.addItem(name, code)
    index = combo.findData(current)
    if index < 0 and current:
        combo.addItem(current, current)
        index = combo.count() - 1
    combo.setCurrentIndex(max(0, index))


LOCAL_MODELS = ("tiny", "base", "small", "medium", "large-v3-turbo", "large-v3")


class RedoDialog(BaseDialog):
    """Transcribe again with another engine or model (TR-12, D-4)."""

    def __init__(self, parent: QWidget | None, row: MeetingRow, settings: Settings) -> None:
        super().__init__(parent, t("REDO_TITLE"), f'"{row.title}"', "", 460)
        self._settings = settings
        form = QFormLayout()
        form.setSpacing(8)
        self.engine_combo = QComboBox()
        self.engine_combo.addItem(t("JOBS_ENGINE_LOCAL"), ENGINE_LOCAL)
        if not row.is_private:
            self.engine_combo.addItem(t("JOBS_ENGINE_REMOTE"), ENGINE_REMOTE)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.lang_combo = QComboBox()
        fill_language_combo(self.lang_combo, settings.transcription.language)
        for text_key, widget in (("REDO_ENGINE", self.engine_combo), ("REDO_MODEL", self.model_combo), ("REDO_LANG", self.lang_combo)):
            lab = QLabel(t(text_key))
            lab.setBuddy(widget)
            form.addRow(lab, widget)
        self.content.addLayout(form)
        self.content.addWidget(label(t("REDO_LANG_HINT"), "hint", wrap=True))
        if row.is_private:
            self.content.addWidget(label(t("REDO_PRIVATE_HINT"), "hint", wrap=True))
        note = QHBoxLayout()
        pic = QLabel()
        pic.setPixmap(icons.token_pixmap("info", "accent", 20))
        pic.setFixedSize(20, 20)
        note.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        note.addWidget(label(t("REDO_NOTE"), wrap=True), 1)
        self.content.addLayout(note)
        self.engine_combo.currentIndexChanged.connect(self._fill_models)
        index = self.engine_combo.findData(settings.transcription.default_engine)
        self.engine_combo.setCurrentIndex(max(0, index))
        self._fill_models()
        self.add_button("cancel", t("BTN_CANCEL"))
        self.add_button("go", t("REDO_BTN"), "primary", accept=True, default=True)

    def _fill_models(self) -> None:
        self.model_combo.clear()
        self.model_combo.addItems(list(LOCAL_MODELS))
        current = self._settings.engine.local.model if self.engine == ENGINE_LOCAL else self._settings.engine.remote.model
        self.model_combo.setCurrentText(current)

    @property
    def engine(self) -> str:
        return self.engine_combo.currentData()

    @property
    def model(self) -> str:
        return self.model_combo.currentText().strip()

    @property
    def language(self) -> str:
        return self.lang_combo.currentData()


# --------------------------------------------------------------------------- 3.15 rename speaker


class RenameSpeakerDialog(BaseDialog):
    def __init__(self, parent: QWidget | None, name: str, line_count: int, other_names: Sequence[str], suggestions: Sequence[str] = ()) -> None:
        super().__init__(parent, t("SPK_TITLE"))
        self._others = {n.strip().lower() for n in other_names}
        row = QHBoxLayout()
        self.edit = QLineEdit(name)
        self.edit.selectAll()
        self.edit.setMaxLength(60)
        if suggestions:
            completer = QCompleter(sorted(set(suggestions)), self.edit)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            self.edit.setCompleter(completer)
        lab = QLabel(t("SPK_LBL", name=name))
        lab.setBuddy(self.edit)
        row.addWidget(lab)
        row.addWidget(self.edit, 1)
        self.content.addLayout(row)
        self.error = label("", "error", wrap=True)
        self.error.hide()
        self.content.addWidget(self.error)
        self.content.addWidget(label(t("SPK_HINT", n=line_count), "hint", wrap=True))
        self.add_button("cancel", t("BTN_CANCEL"))
        self.ok = self.add_button("go", t("SPK_BTN"), "primary", default=True)
        self.ok.clicked.disconnect()
        self.ok.clicked.connect(self.try_accept)
        self.edit.setFocus()

    @property
    def name(self) -> str:
        return self.edit.text().strip()

    def try_accept(self) -> bool:
        problem = t("SPK_NAME_EMPTY") if not self.name else ""  # the name of another speaker: the page asks whether they are one person
        self.error.setText(problem)
        self.error.setVisible(bool(problem))
        set_invalid(self.edit, bool(problem))
        if problem:
            self.edit.setFocus()
            return False
        self.choice = "go"
        self.accept()
        return True


# --------------------------------------------------------------------------- 3.16 quit, 3.10 recovery failure


def confirm_quit(parent: QWidget | None, elapsed_ms: int) -> bool:
    """True = stop and quit. Default and Esc: keep recording."""
    return ask(parent, t("QUIT_TITLE"), t("QUIT_BODY", time=fmt.clock(elapsed_ms)), t("QUIT_BTN_STOP"), t("QUIT_BTN_KEEP"))


class RecoveryFailedDialog(BaseDialog):
    def __init__(self, parent: QWidget | None, started_at: str, folder: Path) -> None:
        when = fmt.parse_utc(started_at)
        super().__init__(parent, t("RECOVER_FAIL_TITLE"), t("RECOVER_FAIL_BODY", date=fmt.day_month(when), time=fmt.hm(when)), "triangle-alert", 480)
        self.folder = folder
        opener = self.add_button("open", t("STO_BTN_OPEN"))
        opener.clicked.disconnect()
        opener.clicked.connect(lambda: open_folder(folder))
        self.add_button("close", t("BTN_CLOSE"), "primary", accept=True, default=True)


# --------------------------------------------------------------------------- 3.17 change data folder


class ChangeFolderDialog(BaseDialog):
    """After a new folder is picked: move the meetings, or start empty; or use the data already there."""

    def __init__(self, parent: QWidget | None, new_path: Path, meeting_count: int, used_bytes: int, has_data: bool,
                 existing_count: int = 0) -> None:
        super().__init__(parent, t("FOLDER_TITLE"), "", "", 500)
        path = label(t("FOLDER_NEW", path=str(new_path)), wrap=True, selectable=True)
        self.content.addWidget(path)
        self.has_data = has_data
        self.move_radio = QRadioButton(t("FOLDER_MOVE", n=meeting_count, size=fmt.size(used_bytes)))
        self.empty_radio = QRadioButton()
        empty_text = label(t("FOLDER_EMPTY"), wrap=True)
        if has_data:
            self.content.addWidget(label(t("FOLDER_HAS_DATA", n=existing_count), wrap=True))
        else:
            group = QButtonGroup(self)
            group.addButton(self.move_radio)
            group.addButton(self.empty_radio)
            self.move_radio.setChecked(True)
            self.content.addWidget(self.move_radio)
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(self.empty_radio, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(empty_text, 1)
            self.empty_radio.setAccessibleName(t("FOLDER_EMPTY"))
            self.content.addLayout(row)
        self.content.addWidget(label(t("FOLDER_RESTART"), "hint"))
        self.add_button("cancel", t("BTN_CANCEL"))
        self.add_button("go", t("FOLDER_BTN_USE") if has_data else t("FOLDER_BTN_CONTINUE"), "primary", accept=True, default=True)

    @property
    def move(self) -> bool:
        return not self.has_data and self.move_radio.isChecked()


class ProgressDialog(QDialog):
    """Busy window for moving the data folder: text with a percentage and a bar. No close button while it runs."""

    def __init__(self, parent: QWidget | None, text_key: str) -> None:
        super().__init__(parent)
        self._key = text_key
        self.setWindowTitle(t("FOLDER_TITLE"))
        self.setModal(True)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setMinimumWidth(DIALOG_W)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)
        self.text_label = label(t(text_key, p=0), wrap=True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        lay.addWidget(self.text_label)
        lay.addWidget(self.bar)

    def set_progress(self, done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 0
        self.bar.setValue(pct)
        self.text_label.setText(t(self._key, p=pct))

    def reject(self) -> None:  # Esc does not close it; the move cannot be interrupted half way
        pass


# --------------------------------------------------------------------------- 3.9 first run


class FirstRunWindow(QDialog):
    """Shown once, when no settings file exists. Everything on it is optional; closing it with x is the
    same as pressing the button. The caller reads `user_name` and `start_with_windows` afterwards."""

    def __init__(self, parent: QWidget | None, recorder_model, home: Path, user_name: str = "Me", start_with_windows: bool = False) -> None:
        super().__init__(parent)
        self._model = recorder_model
        self.open_settings_requested = False
        self.setWindowTitle(t("FIRST_TITLE"))
        self.setMinimumSize(520, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(10)
        lay.addWidget(label(t("FIRST_READY"), wrap=True))
        lay.addWidget(label(t("FIRST_CHECK_HEAD"), "subtitle"))
        self.spk_meter = LevelMeter(t("REC_LEVEL_NAME_SPK"))
        self.mic_meter = LevelMeter(t("REC_LEVEL_NAME_MIC"))
        self.spk_name = ElidedLabel()
        self.mic_name = ElidedLabel()
        self.spk_word = label(t("REC_LEVEL_NONE"), "caption")
        self.mic_word = label(t("REC_LEVEL_NONE"), "caption")
        self.tone_button = button(t("AUD_TEST_SOUND"))
        for icon_name, title, name, meter, word, extra in (
                ("headphones", t("REC_LBL_SPEAKER"), self.spk_name, self.spk_meter, self.spk_word, self.tone_button),
                ("mic", t("REC_LBL_MIC"), self.mic_name, self.mic_meter, self.mic_word, label(t("FIRST_MIC_HINT"), "hint"))):
            head = QHBoxLayout()
            pic = QLabel()
            pic.setPixmap(icons.token_pixmap(icon_name, "text.primary", 16))
            head.addWidget(pic)
            head.addWidget(label(title, "strong"))
            head.addWidget(name, 1)
            lay.addLayout(head)
            line = QHBoxLayout()
            line.setContentsMargins(24, 0, 0, 0)
            line.addWidget(meter, 1)
            word.setMinimumWidth(100)
            line.addWidget(word)
            lay.addLayout(line)
            if extra is self.tone_button:
                line.addWidget(extra)
            else:  # the hint is a sentence: its own line, so that it is never cut
                extra.setContentsMargins(24, 0, 0, 0)
                lay.addWidget(extra)
            meter.word_changed.connect(lambda key, w=word: w.setText(t(key)))
        form = QHBoxLayout()
        self.name_edit = QLineEdit(user_name)
        self.name_edit.setMaxLength(40)
        name_label = QLabel(t("GEN_NAME_LBL"))
        name_label.setBuddy(self.name_edit)
        form.addWidget(name_label)
        form.addWidget(self.name_edit, 1)
        lay.addSpacing(6)
        lay.addLayout(form)
        self.autostart_box = switch(t("GEN_AUTOSTART"))
        self.autostart_box.setChecked(start_with_windows)
        lay.addWidget(self.autostart_box)
        lay.addWidget(label(t("FIRST_HOW_HEAD"), "subtitle"))
        how = QHBoxLayout()
        how.addWidget(label(t("FIRST_HOW_BODY"), wrap=True), 1)
        self.tray_picture = QLabel()
        self.tray_picture.setFixedSize(32, 32)
        how.addWidget(self.tray_picture)
        lay.addLayout(how)
        lay.addWidget(label(t("FIRST_FOLDER"), wrap=True))
        folder = QHBoxLayout()
        folder.addWidget(label(str(home), "mono", wrap=True, selectable=True), 1)
        self.settings_link = button(t("FIRST_FOLDER_LINK"), "link")
        self.settings_link.clicked.connect(self._open_settings)
        folder.addWidget(self.settings_link)
        lay.addLayout(folder)
        lay.addStretch(1)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.start_button = button(t("FIRST_BTN"), "primary")
        self.start_button.setDefault(True)
        self.start_button.clicked.connect(self.accept)
        bottom.addWidget(self.start_button)
        lay.addLayout(bottom)
        if recorder_model is not None:
            recorder_model.levels.connect(self._on_levels)
            recorder_model.changed.connect(self._on_model)
            self._on_model()

    @property
    def user_name(self) -> str:
        return self.name_edit.text().strip() or "Me"

    @property
    def start_with_windows(self) -> bool:
        return self.autostart_box.isChecked()

    def _open_settings(self) -> None:
        self.open_settings_requested = True
        self.accept()

    def _on_levels(self, spk: float, mic: float) -> None:
        self.spk_meter.set_level(spk)
        self.mic_meter.set_level(mic)

    def _on_model(self) -> None:
        from ..contracts.types import StreamKind

        self.spk_name.set_full_text(self._model.device_names.get(StreamKind.SYSTEM) or t("REC_NO_SPEAKER"))
        self.mic_name.set_full_text(self._model.device_names.get(StreamKind.MIC) or t("REC_NO_MIC"))

    def showEvent(self, event) -> None:
        if self._model is not None:
            self._model.request_preview(self)
        super().showEvent(event)

    def done(self, result: int) -> None:
        if self._model is not None:
            self._model.release_preview(self)
        super().done(result)
