"""Meeting and job status as the UI shows it: one function turns a MeetingRow or JobInfo into the
label, icon, colours and bar of UI-SPEC table 4.2. The list, the jobs window and the meeting page all
use it, so a status never reads differently in two places. No Qt. OWNER: D.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..contracts.types import JobInfo, JobStage, JobState, MeetingRow, MeetingStatus, ReasonCode
from . import fmt
from .texts import has, t

IN_PROGRESS = (MeetingStatus.SAVING, MeetingStatus.QUEUED, MeetingStatus.RUNNING, MeetingStatus.NEEDS_OK)
NEEDS_ATTENTION = (MeetingStatus.RETRY_WAIT, MeetingStatus.FAILED, MeetingStatus.NOT_TRANSCRIBED, MeetingStatus.NEEDS_OK)
READY = (MeetingStatus.READY,)


@dataclass(frozen=True)
class StatusView:
    key: str  # 'recording' | 'saving' | 'queued' | 'needs_ok' | 'local' | 'upload' | 'wait_gpu' | 'remote' | 'download' |
    #           'speakers' | 'retry' | 'fallback' | 'failed' | 'none' | 'ready'
    label: str
    icon: str  # icon name; 'record' is the solid circle
    kind: str  # badge colours: 'neutral' | 'info' | 'warn' | 'err' | 'ok'
    progress: float | None = None  # 0..1 when a percentage is known
    busy: bool = False  # show a bar: with `progress`, or a busy bar when progress is None
    reason: str = ""  # second line for problems
    engine_line: str = ""  # 'On this PC (small)'
    redoing: bool = False  # Ready, and a new transcript is being made
    tries: str = ""  # '2/3'

    @property
    def tooltip(self) -> str:
        bits = [self.engine_line, self.reason, t("STATUS_REDOING_TIP") if self.redoing else ""]
        return "\n".join(b for b in bits if b)


def engine_name(engine: str) -> str:
    return t("JOBS_ENGINE_LOCAL") if engine == "local" else t("JOBS_ENGINE_REMOTE") if engine == "remote" else engine


def engine_line(engine: str, model: str) -> str:
    return t("STATUS_ENGINE_LOCAL" if engine == "local" else "STATUS_ENGINE_REMOTE", model=model or "?")


def reason_text(job: JobInfo, minutes: int = 60) -> str:
    """The plain sentence for a job's reason code (UI-SPEC 5.5, plus the two codes of ARCHITECTURE 13)."""
    if job.reason is None:
        return ""
    key = "REASON_" + job.reason.value.upper()
    if not has(key):
        return t("REASON_REMOTE_ERROR" if job.engine != "local" else "REASON_LOCAL_ERROR")
    return t(key, minutes=minutes) if job.reason == ReasonCode.REMOTE_TIMEOUT else t(key)


def job_status(job: JobInfo, *, where: str = "L", waiting_position: int | None = None, minutes: int = 60) -> StatusView:
    """`where`: 'L' list row, 'J' jobs window, 'P' meeting page ('Now using this PC' and 'Waiting in line' are J/P only)."""
    eline = engine_line(job.engine, job.model)
    local = job.engine == "local"
    tries = t("JOB_TRY", n=job.attempt, max=job.max_attempts) if job.attempt else ""
    pct = None if job.progress is None else max(0, min(100, round(job.progress * 100)))
    common = dict(engine_line=eline, tries=tries)
    if job.state == JobState.QUEUED:
        if job.fallback_from and where in "JP":
            return StatusView("fallback", t("STATUS_FALLBACK"), "monitor", "info", reason=reason_text(job, minutes), **common)
        label = t("STATUS_WAITING_LINE", n=waiting_position) if where == "J" and waiting_position else t("STATUS_WAITING")
        info_only = reason_text(job, minutes) if job.reason in (ReasonCode.PRIVATE_LOCAL, ReasonCode.APP_CLOSED) else ""
        return StatusView("queued", label, "clock", "neutral", reason=info_only, **common)
    if job.state == JobState.NEEDS_OK:
        return StatusView("needs_ok", t("STATUS_NEEDS_OK"), "triangle-alert", "warn", **common)
    if job.state == JobState.RUNNING:
        stage = job.stage or JobStage.PREPARING
        if stage == JobStage.DIARIZING:
            return StatusView("speakers", t("STATUS_SPEAKERS"), "user", "info", busy=True, progress=job.progress, **common)
        if stage == JobStage.DOWNLOADING or (stage == JobStage.SAVING and not local):
            return StatusView("download", t("STATUS_DOWNLOAD"), "download", "info", busy=True, **common)
        if stage == JobStage.WAITING_GPU:
            reason = t("REASON_REMOTE_BUSY") if job.reason == ReasonCode.REMOTE_BUSY else ""
            return StatusView("wait_gpu", t("STATUS_WAIT_GPU"), "clock", "info", busy=True, reason=reason, **common)
        if local:
            if job.fallback_from and where in "JP" and stage == JobStage.PREPARING:
                return StatusView("fallback", t("STATUS_FALLBACK"), "monitor", "info", busy=True, **common)
            p = 100 if stage == JobStage.SAVING else (pct or 0)
            return StatusView("local", t("STATUS_LOCAL", p=p), "monitor", "info", busy=True, progress=p / 100, **common)
        if stage in (JobStage.PREPARING, JobStage.UPLOADING):
            label = t("STATUS_UPLOAD", p=pct) if pct is not None and stage == JobStage.UPLOADING else t("STATUS_UPLOAD_BUSY")
            return StatusView("upload", label, "cloud-upload", "info", busy=True,
                              progress=job.progress if stage == JobStage.UPLOADING else None, **common)
        return StatusView("remote", t("STATUS_REMOTE"), "cloud-upload", "info", busy=True, progress=job.progress, **common)
    if job.state == JobState.RETRY_WAIT:
        when = fmt.hm(fmt.parse_utc(job.next_attempt_at)) if job.next_attempt_at else "?"
        return StatusView("retry", t("STATUS_RETRY", time=when), "clock", "warn", reason=reason_text(job, minutes), **common)
    if job.state == JobState.FAILED:
        return StatusView("failed", t("STATUS_FAILED"), "triangle-alert", "err", reason=reason_text(job, minutes), **common)
    if job.state == JobState.DONE:
        return StatusView("ready", t("STATUS_READY"), "circle-check", "ok", **common)
    return StatusView("none", t("STATUS_NONE"), "circle-alert", "neutral", reason=reason_text(job, minutes), **common)


def meeting_status(row: MeetingRow, *, where: str = "L", minutes: int = 60) -> StatusView:
    if row.status == MeetingStatus.RECORDING:
        return StatusView("recording", t("STATUS_RECORDING"), "record", "err")
    if row.status == MeetingStatus.SAVING:
        return StatusView("saving", t("STATUS_SAVING"), "clock", "neutral", busy=True)
    if row.status == MeetingStatus.READY:
        redoing = row.active_job is not None and row.active_job.state not in (JobState.FAILED,)
        eline = engine_line(row.engine_used or "local", row.model_used or "")
        return StatusView("ready", t("STATUS_READY"), "circle-check", "ok", engine_line=eline, redoing=redoing)
    if row.active_job is not None:
        return job_status(row.active_job, where=where, minutes=minutes)
    return StatusView("none", t("STATUS_NONE"), "circle-alert", "neutral")


def meeting_engine_text(row: MeetingRow) -> str:
    """The engine part of the meeting page's info line (MTG_ENGINE_*)."""
    if row.has_transcript and row.engine_used:
        return t("MTG_ENGINE_LOCAL" if row.engine_used == "local" else "MTG_ENGINE_REMOTE", model=row.model_used or "?")
    return t("MTG_ENGINE_NONE")
