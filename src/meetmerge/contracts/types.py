"""Shared data types. Every module imports these; nobody redefines them.

Rules:
- All times inside a meeting are integer milliseconds from the start of the recording (`*_ms`).
- All wall-clock times are ISO-8601 UTC strings with a trailing "Z" (`*_at`), made by `utc_now_iso()`.
- Enums are `StrEnum`: the value is what is stored in SQLite and sent over MCP.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


def utc_now_iso() -> str:
    """Current UTC time, e.g. '2026-12-25T07:30:12Z'."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- streams and speakers


class StreamKind(StrEnum):
    SYSTEM = "system"  # what the user hears (loopback)
    MIC = "mic"  # what the user says


SPEAKER_ME = "me"  # speaker key for every mic segment (SP-1)
SPEAKER_OTHERS = "others"  # speaker key when speaker separation is off (SP-4)
# Separated system speakers use keys "S1", "S2", ... (SP-2). Display names live in the `speakers` table.


# --------------------------------------------------------------------------- meetings


class MeetingStatus(StrEnum):
    """One value per row of UI-SPEC table 4.2. Computed by the repository, never stored."""

    RECORDING = "recording"
    SAVING = "saving"  # recording stopped or recovered; FLAC finalize not finished yet
    NOT_TRANSCRIBED = "not_transcribed"  # no transcript and no active job
    QUEUED = "queued"
    NEEDS_OK = "needs_ok"
    RUNNING = "running"  # look at JobInfo.stage / progress for the detail
    RETRY_WAIT = "retry_wait"
    FAILED = "failed"
    READY = "ready"  # has a current transcript (a redo may still be active: see MeetingRow.active_job)


class AudioState(StrEnum):
    JOURNAL = "journal"  # crash-safe WAV files still present (recording, or finalize pending)
    FINAL = "final"  # FLAC files verified, WAV removed
    DELETED = "deleted"  # user or retention deleted the audio; transcript kept (D-5)
    MISSING = "missing"  # files expected but not found on disk


@dataclass(frozen=True, slots=True)
class MeetingRow:
    """One meeting as shown in the list. Cheap to load (no transcript text)."""

    id: int
    uid: str  # folder name, e.g. '20261225-073012-a1b2c3'
    title: str
    started_at: str
    duration_ms: int
    tags: tuple[str, ...]
    is_private: bool
    consent_given: bool
    was_recovered: bool
    audio_state: AudioState
    status: MeetingStatus
    has_transcript: bool
    engine_used: str | None  # engine id of the current transcript, e.g. 'local'
    model_used: str | None
    active_job: JobInfo | None  # newest job that is not done/cancelled, if any
    summary_count: int


@dataclass(frozen=True, slots=True)
class MeetingDetail:
    row: MeetingRow
    notes: str
    audio_dir: str  # absolute path of the meeting's audio folder
    speakers: tuple[Speaker, ...]  # speakers of the current transcript
    language: str | None
    events: tuple[MeetingEvent, ...]
    echo_lines: int = 0  # microphone lines left out of the current transcript because they repeated the meeting sound (SP-6)
    unseparated: bool = False  # the voices should have been separated, but that failed: all other people are 'Others'


@dataclass(frozen=True, slots=True)
class MeetingEvent:
    """Something that happened during the recording (REC-6): device change, pause, gap, disk stop."""

    t_ms: int
    kind: str  # 'device_changed' | 'paused' | 'resumed' | 'gap_filled' | 'drift_trim' | 'stream_lost' | 'disk_stop' | 'stopped' | 'recovered' | 'slept' | 'silent_stream' | 'title_changed'
    stream: StreamKind | None = None
    detail: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- transcript


@dataclass(frozen=True, slots=True)
class Word:
    start_ms: int
    end_ms: int
    text: str
    prob: float | None = None


@dataclass(frozen=True, slots=True)
class Segment:
    """One transcript line as produced by an engine (before it has a database id)."""

    start_ms: int
    end_ms: int
    speaker: str  # speaker key: 'me', 'others', 'S1', ...
    stream: StreamKind
    text: str
    words: tuple[Word, ...] = ()  # empty when the engine gives no word times (TR-10)


@dataclass(frozen=True, slots=True)
class Speaker:
    id: int
    key: str  # 'me', 'others', 'S1', ...
    name: str  # display name, editable (SP-3)


@dataclass(frozen=True, slots=True)
class SegmentRow:
    """One stored transcript line."""

    id: int
    idx: int  # order within the transcript
    start_ms: int
    end_ms: int
    speaker_id: int
    speaker_key: str
    speaker_name: str
    stream: StreamKind
    text: str  # current text (after any correction)
    is_edited: bool
    words: tuple[Word, ...] = ()


@dataclass(frozen=True, slots=True)
class TranscriptInfo:
    id: int
    meeting_id: int
    engine: str
    model: str
    language: str | None
    diarized: bool
    created_at: str
    segment_count: int


@dataclass(frozen=True, slots=True)
class TranscriptResult:
    """The one result format of every engine, local or remote (TR-10, acceptance check 4).

    Serialised as `result.json` (see contracts/engines.py: result_to_json / result_from_json).
    """

    schema_version: int  # always RESULT_SCHEMA_VERSION
    engine: str  # 'local' | 'remote' | ...
    model: str  # e.g. 'small', 'large-v3'
    language: str | None  # detected or fixed language of the system stream (falls back to mic)
    duration_ms: int
    diarized: bool
    segments: tuple[Segment, ...]  # both streams merged, sorted by start_ms
    speakers: tuple[str, ...]  # speaker keys used, e.g. ('me', 'S1', 'S2')
    stats: dict[str, Any] = field(default_factory=dict)  # device, compute_type, seconds taken, ...


RESULT_SCHEMA_VERSION = 1


# --------------------------------------------------------------------------- summaries and templates


@dataclass(frozen=True, slots=True)
class SummaryRow:
    id: int
    meeting_id: int
    template_slug: str | None
    template_name: str | None
    author: str  # assistant or model that wrote it, e.g. 'Claude', 'gpt-5' (SUM-4)
    source: str  # 'mcp' | 'api' | 'app'
    content_md: str  # Markdown. Time citations look like [12:34] or [1:02:03] (SUM-5)
    created_at: str


@dataclass(frozen=True, slots=True)
class TemplateRow:
    id: int
    slug: str  # stable id, a-z0-9-, e.g. 'default'
    name: str
    description: str
    body: str  # the editable template text (SUM-2, SUM-3)
    is_default: bool
    is_builtin: bool  # builtin templates can be edited and reset, not deleted
    updated_at: str


# --------------------------------------------------------------------------- search


@dataclass(frozen=True, slots=True)
class SearchHit:
    meeting_id: int
    meeting_title: str
    started_at: str
    kind: str  # 'segment' | 'summary' | 'meeting' (title, notes, tags)
    ref_id: int  # segment id, summary id or meeting id
    start_ms: int | None  # for segments
    snippet: str  # short text with the match between '[[' and ']]'


# --------------------------------------------------------------------------- jobs


class JobState(StrEnum):
    QUEUED = "queued"
    NEEDS_OK = "needs_ok"  # waiting for the user to allow an upload (D-1)
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    FAILED = "failed"  # tries used up, waits for the user
    DONE = "done"
    CANCELLED = "cancelled"


ACTIVE_JOB_STATES = (JobState.QUEUED, JobState.NEEDS_OK, JobState.RUNNING, JobState.RETRY_WAIT, JobState.FAILED)


class JobStage(StrEnum):
    """What a RUNNING job is doing. Maps to the UI-SPEC 4.2 rows."""

    PREPARING = "preparing"  # copying audio into the job folder, loading the model
    UPLOADING = "uploading"  # remote: only when the engine can report it (the gpu-job preset cannot)
    WAITING_GPU = "waiting_gpu"  # remote: command started, job script has not reported yet
    TRANSCRIBING = "transcribing"
    DIARIZING = "diarizing"  # 'Finding speakers'
    DOWNLOADING = "downloading"  # remote: job script finished, command still fetching results
    SAVING = "saving"  # writing the transcript into the database


class ReasonCode(StrEnum):
    """Why a job failed, waits or was redirected. One UI text per code (UI-SPEC 5.5 REASON_*)."""

    NO_GPU = "no_gpu"
    REMOTE_BUSY = "remote_busy"
    NO_NETWORK = "no_network"
    UPLOAD_FAIL = "upload_fail"
    REMOTE_ERROR = "remote_error"
    REMOTE_TIMEOUT = "remote_timeout"
    BAD_RESULT = "bad_result"
    CMD_MISSING = "cmd_missing"
    LOCAL_MEMORY = "local_memory"
    LOCAL_DOWNLOAD = "local_download"
    LOCAL_ERROR = "local_error"
    LOCAL_STUCK = "local_stuck"  # the worker hung and was ended
    AUDIO_MISSING = "audio_missing"
    APP_CLOSED = "app_closed"
    PRIVATE_LOCAL = "private_local"  # information only: private meeting forced to the local engine
    UPLOAD_DECLINED = "upload_declined"  # user answered No to 'Needs your OK'
    CANCELLED = "cancelled"


# Reasons where trying the same engine again cannot help: skip the retries, go to fallback or FAILED.
NON_RETRYABLE_REASONS = frozenset(
    {ReasonCode.CMD_MISSING, ReasonCode.AUDIO_MISSING, ReasonCode.LOCAL_MEMORY, ReasonCode.UPLOAD_DECLINED}
)


@dataclass(frozen=True, slots=True)
class JobInfo:
    id: int
    meeting_id: int
    state: JobState
    stage: JobStage | None  # only while RUNNING
    progress: float | None  # 0.0 .. 1.0, or None when unknown (show a busy bar)
    engine: str  # engine being used or to be used next
    model: str
    engine_plan: tuple[str, ...]  # engines to try, in order (TR-5); private meetings: ('local',)
    attempt: int  # tries already made with the current engine
    max_attempts: int
    next_attempt_at: str | None  # when RETRY_WAIT ends
    reason: ReasonCode | None
    reason_detail: str  # short technical text for the Details box; never transcript text
    fallback_from: str | None  # engine that failed before this one took over
    upload_ok: bool  # the user allowed the upload for this job (only matters with ask_before_upload)
    created_at: str
    updated_at: str


# --------------------------------------------------------------------------- tests (CFG-4)


@dataclass(frozen=True, slots=True)
class TestStep:
    code: str  # e.g. 'send', 'run', 'get', 'up', 'refuses', 'ok'
    ok: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class TestResult:
    """Result of a 'Test' button. `code` selects the UI text (UI-SPEC TEST_* ids, lower-case, without 'TEST_')."""

    ok: bool
    code: str  # e.g. 'local_ok', 'local_download_fail', 'remote_no_gpu', 'mcp_ok', 'http_port_used'
    detail: str = ""  # technical text for the Details box
    steps: tuple[TestStep, ...] = ()
    seconds: float | None = None
