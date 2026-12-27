"""What the user can do with a meeting, written once and used by the list menu, the meeting page and
the jobs window: Copy for AI, export, transcribe again, delete, delete audio only, private on/off,
and the job buttons (Try again, Try now, Use this PC, Review, Transcribe, Cancel). OWNER: D.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Sequence

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QDialog, QFileDialog, QWidget

from ..app import bridge
from ..contracts.connector import ExportFormat
from ..contracts.settings import ENGINE_REMOTE
from ..contracts.storage import MEETING_LANGUAGE_KEY
from ..contracts.types import AudioState, JobInfo, JobState, MeetingRow, MeetingStatus
from . import dialogs, fmt
from .context import UiContext
from .recycle_bin import RecycleBinDialog
from .texts import t
from .widgets import copy_text

log = logging.getLogger("meetmerge.ui.actions")

EXPORT_FORMATS = ((ExportFormat.MARKDOWN, "EXPORT_MD"), (ExportFormat.TEXT, "EXPORT_TXT"), (ExportFormat.JSON, "EXPORT_JSON"))


def safe_file_name(title: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title).strip(" .")
    return re.sub(r"\s+", " ", name)[:80] or "meeting"


def choose_save_path(parent: QWidget | None, suggested: str, fmt_id: str) -> str:
    """The save dialog of Export. A separate function so tests can replace it."""
    path, _ = QFileDialog.getSaveFileName(parent, t("MTG_BTN_EXPORT"), suggested, f"*.{fmt_id}")
    return path


class MeetingActions(QObject):
    deleting = Signal(int)  # about to be deleted: let go of its audio files
    deleted = Signal(int)

    def __init__(self, ctx: UiContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        self._parent = parent

    def _say(self, text: str) -> None:
        self._ctx.message.emit(text)

    def _write(self, fn, *args, **kw) -> bool:
        """A small database write on the UI thread. On failure the user is told to try again (ERR_DB_LOCKED)."""
        try:
            fn(*args, **kw)
        except Exception as e:  # noqa: BLE001
            log.warning("write failed: %r", e)
            self._say(t("ERR_DB_LOCKED"))
            return False
        self._ctx.changed()
        return True

    # ---- simple edits
    def set_private(self, meeting_id: int, on: bool) -> bool:
        return self._write(self._ctx.repo.update_meeting, meeting_id, is_private=on)

    def rename(self, meeting_id: int, title: str) -> bool:
        title = title.strip()
        return bool(title) and self._write(self._ctx.repo.update_meeting, meeting_id, title=title)

    def set_tags(self, meeting_id: int, tags: Sequence[str]) -> bool:
        clean = list(dict.fromkeys(tag.strip().replace(" ", "-") for tag in tags if tag.strip()))
        return self._write(self._ctx.repo.update_meeting, meeting_id, tags=clean)

    def set_notes(self, meeting_id: int, notes: str) -> bool:
        return self._write(self._ctx.repo.update_meeting, meeting_id, notes=notes)

    # ---- copy for AI (AI-6, D-7)
    def copy_for_ai(self, meeting_id: int, template_slug: str | None = None) -> None:
        ctx = self._ctx

        def done(payload) -> None:
            pages = fmt.pages(payload.chars)
            if payload.is_large and not dialogs.ask_text("COPY_AI_LARGE_CONFIRM", self._parent, t("COPY_AI_TITLE"), default_yes=True, pages=pages):
                return
            copy_text(payload.text)
            self._say(t("COPY_AI_DONE_LONG", pages=pages) if payload.is_large else t("COPY_AI_DONE"))

        bridge.run_async(lambda: ctx.connector.build_copy_for_ai(meeting_id, template_slug), done, self._unexpected)

    def copy_transcript_only(self, meeting_id: int) -> None:
        def done(text: str) -> None:
            copy_text(text)
            self._say(t("COPY_AI_DONE"))

        bridge.run_async(lambda: self._ctx.connector.build_copy_for_ai(meeting_id, "").text, done, self._unexpected)

    # ---- export (ST-6)
    def export(self, row: MeetingRow, fmt_id: str) -> None:
        suggested = str(Path.home() / "Documents" / f"{safe_file_name(row.title)}.{fmt_id}")
        path = choose_save_path(self._parent, suggested, fmt_id)
        if not path:
            return
        dest = Path(path)
        if dest.suffix.lower() != f".{fmt_id}":
            dest = dest.with_name(dest.name + f".{fmt_id}")
        bridge.run_async(lambda: self._ctx.connector.export_meeting(row.id, fmt_id, dest),
                         lambda written: self._say(t("EXPORT_DONE", path=str(written))),
                         lambda e: self._say(t("EXPORT_ERR", path=str(dest))))

    # ---- transcription
    def can_redo(self, row: MeetingRow) -> bool:
        return row.audio_state == AudioState.FINAL and row.status not in (MeetingStatus.RECORDING, MeetingStatus.SAVING)

    def redo(self, row: MeetingRow) -> bool:
        """Transcribe again (3.14). True when a job was queued."""
        settings = self._ctx.settings()
        settings.transcription.language = self._ctx.repo.get_state(MEETING_LANGUAGE_KEY.format(uid=row.uid)) or settings.transcription.language
        dlg = dialogs.RedoDialog(self._parent, row, settings)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        return self.redo_with(row, dlg.engine, dlg.model, dlg.language)

    def redo_with(self, row: MeetingRow, engine: str, model: str, language: str) -> bool:
        settings = self._ctx.settings()
        if engine == ENGINE_REMOTE and not self.ensure_upload_allowed():
            return False
        key = MEETING_LANGUAGE_KEY.format(uid=row.uid)  # for this meeting only; the setting for new meetings stays
        wanted = "" if language == settings.transcription.language else language
        if wanted != (self._ctx.repo.get_state(key) or "") and not self._write(self._ctx.repo.set_state, key, wanted):
            return False
        return self._write(self._ctx.queue.enqueue, row.id, engine=engine, model=model or None)

    def ensure_upload_allowed(self) -> bool:
        """The 'audio will leave this PC' notice, shown once (TR-6, D-1). True when sending is allowed."""
        settings = self._ctx.settings()
        if settings.transcription.upload_notice_accepted:
            return True
        allowed, ask_again = dialogs.upload_notice(self._parent, settings.transcription.ask_before_upload)
        if not allowed:
            return False
        settings.transcription.upload_notice_accepted = True
        settings.transcription.ask_before_upload = ask_again
        try:
            self._ctx.services.save_settings(settings)
        except Exception as e:  # noqa: BLE001
            log.warning("upload notice answer not saved: %r", e)
            self._say(t("SET_SAVE_ERR"))
            return False
        self._ctx.settings_saved.emit()
        return True

    def transcribe(self, meeting_id: int) -> bool:
        return self._write(self._ctx.queue.enqueue, meeting_id)

    def retry(self, job: JobInfo) -> bool:
        """Try again / Try now."""
        return self._write(self._ctx.queue.retry_now, job.id)

    def use_local(self, job: JobInfo) -> bool:
        return self._write(self._ctx.queue.use_local, job.id)

    def review_upload(self, job: JobInfo, row: MeetingRow) -> bool:
        """'Needs your OK': the first time the full notice, afterwards the short question for this meeting."""
        settings = self._ctx.settings()
        if not settings.transcription.upload_notice_accepted:
            allowed = self.ensure_upload_allowed()
        else:
            allowed = dialogs.ask_upload_each(self._parent, row.title, row.duration_ms)
        return self._write(self._ctx.queue.approve_upload, job.id, allowed)

    def cancel_job(self, job: JobInfo, title: str) -> bool:
        if not dialogs.ask_text("JOB_CANCEL_CONFIRM", self._parent, t("JOB_CANCEL_TITLE"), title=title):
            return False
        return self._write(self._ctx.queue.cancel, job.id)

    # ---- delete (ST-5, D-5)
    def delete(self, rows: Sequence[MeetingRow]) -> bool:
        rows = [r for r in rows if r.status != MeetingStatus.RECORDING]
        if not rows:
            return False
        has_job = any(r.active_job is not None and r.active_job.state != JobState.FAILED for r in rows)
        if not dialogs.confirm_delete_meetings(self._parent, rows, has_job):
            return False

        for row in rows:
            self.deleting.emit(row.id)

        def work() -> list[MeetingRow]:
            failed = []
            for row in rows:
                try:
                    if row.active_job is not None:
                        self._ctx.queue.cancel(row.active_job.id)
                    self._ctx.repo.bin_meeting(row.id)
                except Exception as e:  # noqa: BLE001
                    log.warning("delete of meeting %d failed: %r", row.id, e)
                    failed.append(row)
            return failed

        def done(failed: list[MeetingRow]) -> None:
            for row in rows:  # before changed(): the page must close first, or it tries to save notes of a deleted meeting
                if row not in failed:
                    self.deleted.emit(row.id)
            self._ctx.changed()
            if failed:
                self._say(t("DEL_ERR", title=failed[0].title))
            else:
                self._say(t("DEL_DONE", title=rows[0].title) if len(rows) == 1 else t("DEL_DONE_MANY", n=len(rows)))

        bridge.run_async(work, done, self._unexpected)
        return True

    def open_bin(self) -> None:
        RecycleBinDialog(self._ctx, self._parent).exec()

    def delete_audio(self, row: MeetingRow) -> bool:
        if not dialogs.confirm_delete_audio(self._parent, row):
            return False
        bridge.run_async(lambda: self._ctx.repo.delete_audio(row.id), lambda _r: self._ctx.changed(),
                         lambda e: self._say(t("DEL_ERR", title=row.title)))
        return True

    def open_audio_folder(self, meeting_id: int) -> None:
        try:
            dialogs.open_folder(self._ctx.repo.get_meeting(meeting_id).audio_dir)
        except Exception as e:  # noqa: BLE001
            log.warning("audio folder: %r", e)

    def _unexpected(self, error: BaseException) -> None:
        log.warning("action failed: %r", error)
        if getattr(error, "code", "") == "no_transcript":
            self._say(t("COPY_AI_NO_TRANSCRIPT"))
            return
        self._say(t("ERR_UNEXPECTED"))
