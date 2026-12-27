"""The storage API (owner B implements it in storage/repository.py as `SqliteRepository`).

Every other module reads and writes meetings ONLY through this protocol. Nobody else runs SQL.

Rules for the implementation:
- One instance per process is shared by all threads; it keeps one SQLite connection per thread.
- Every write method is one transaction (BEGIN IMMEDIATE ... COMMIT). Reads never block writes (WAL).
- Methods raise `NotFound` for an unknown id and `StorageError` for anything else.
- The repository never deletes or changes audio files except in `delete_meeting` and `delete_audio`.
- Several processes use the same database at once (app, MCP stdio server, MCP HTTP server).
  `data_version()` lets a process see that another one changed something.
"""
from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from typing import Protocol, Sequence

from .recorder import RecordingResult
from .types import (
    AudioState,
    JobInfo,
    JobStage,
    JobState,
    MeetingDetail,
    MeetingEvent,
    MeetingRow,
    MeetingStatus,
    ReasonCode,
    SearchHit,
    SegmentRow,
    Speaker,
    SummaryRow,
    TemplateRow,
    TranscriptInfo,
    TranscriptResult,
)

SCHEMA_VERSION = 1  # PRAGMA user_version


def schema_sql() -> str:
    """The full DDL (contracts/schema.sql). B's repository executes it on an empty database."""
    return resources.files(__package__).joinpath("schema.sql").read_text(encoding="utf-8")


class StorageError(Exception):
    pass


class NotFound(StorageError):
    pass


@dataclass(frozen=True, slots=True)
class MeetingFilter:
    text: str = ""  # '' = no text filter; otherwise a full-text query over transcripts, summaries, titles, notes, tags
    statuses: tuple[MeetingStatus, ...] = ()  # () = all
    tag: str = ""
    date_from: str = ""  # ISO date or datetime, inclusive
    date_to: str = ""
    include_private: bool = True  # the MCP server passes Settings.mcp.allow_private
    limit: int = 200
    offset: int = 0


@dataclass(frozen=True, slots=True)
class NewJob:
    meeting_id: int
    engine_plan: tuple[str, ...]  # engines to try, in order
    model: str  # model of the first engine
    max_attempts: int
    initial_state: JobState = JobState.QUEUED  # or NEEDS_OK


@dataclass(frozen=True, slots=True)
class StorageStats:
    meeting_count: int
    audio_bytes: int
    db_bytes: int
    free_bytes: int


@dataclass(frozen=True, slots=True)
class BinnedMeeting:
    row: MeetingRow
    deleted_at: str  # UTC ISO-8601


MEETING_LANGUAGE_KEY = "language:{uid}"  # app_state: the language chosen for one meeting in 'Transcribe again'
BIN_DAYS = 30  # then a deleted meeting is removed for good


class Repository(Protocol):
    # ---- lifecycle
    def close(self) -> None: ...

    def data_version(self) -> int:
        """Changes whenever ANY process commits a write (PRAGMA data_version). The UI polls it once a second."""
        ...

    def stats(self) -> StorageStats: ...

    # ---- meetings
    def create_meeting(self, uid: str, title: str, started_at: str, *, is_private: bool = False, consent_given: bool = False) -> int:
        """Called when recording starts. The meeting is in status RECORDING with audio_state JOURNAL."""
        ...

    def finish_recording(self, meeting_id: int, result: RecordingResult) -> None:
        """Called after stop or recovery: stores duration, events, was_recovered. Status becomes SAVING."""
        ...

    def set_audio_final(self, meeting_id: int, result: RecordingResult) -> None:
        """Called after finalize (FLAC verified): audio_state FINAL. Status becomes NOT_TRANSCRIBED."""
        ...

    def mark_audio_missing(self, meeting_id: int) -> None:
        """Recovery found no usable audio for a meeting that was RECORDING. rec_state 'done', audio_state MISSING."""
        ...

    def get_meeting_by_uid(self, uid: str) -> MeetingRow | None: ...

    def list_meetings(self, flt: MeetingFilter = MeetingFilter()) -> list[MeetingRow]:
        """Newest first. Must return 1,000 rows in well under 1 second (Q-4)."""
        ...

    def count_meetings(self, flt: MeetingFilter = MeetingFilter()) -> int: ...

    def get_meeting(self, meeting_id: int) -> MeetingDetail: ...

    def update_meeting(
        self,
        meeting_id: int,
        *,
        title: str | None = None,
        tags: Sequence[str] | None = None,
        notes: str | None = None,
        is_private: bool | None = None,
        consent_given: bool | None = None,
    ) -> MeetingRow:
        """None = leave unchanged. Setting is_private=True while a remote job is QUEUED/NEEDS_OK/RETRY_WAIT
        moves that job to the local engine in the same transaction (TR-6)."""
        ...

    def bin_meeting(self, meeting_id: int) -> None:
        """ST-9: into the recycle bin. Every other read behaves as if the meeting were gone, its jobs are cancelled, and
        nothing is removed from the disk. Refused (StorageError) while RECORDING."""
        ...

    def restore_meeting(self, meeting_id: int) -> None: ...

    def list_bin(self) -> list[BinnedMeeting]:
        """Newest deletion first."""
        ...

    def purge_bin(self, days: int = BIN_DAYS) -> int:
        """Delete for good what has been in the bin for more than `days`. Returns how many meetings."""
        ...

    def delete_meeting(self, meeting_id: int) -> None:
        """ST-5, for good, in the bin or not: removes rows, the audio folder and any job folder. Refused (StorageError) while RECORDING."""
        ...

    def delete_audio(self, meeting_id: int) -> None:
        """D-5: removes the audio files only. audio_state becomes DELETED; transcript and summaries stay.
        Refused while RECORDING or while a job of this meeting is RUNNING."""
        ...

    def meetings_for_retention(self, older_than_days: int) -> list[MeetingRow]:
        """Meetings whose audio is older than N days and still present (REC-13)."""
        ...

    def list_tags(self) -> list[str]: ...

    def unfinished_recordings(self) -> list[MeetingRow]:
        """Meetings still in status RECORDING or SAVING: input for crash recovery at start-up (REC-5)."""
        ...

    # ---- transcript
    def save_transcript(self, meeting_id: int, job_id: int | None, result: TranscriptResult, me_name: str) -> int:
        """Stores the result as the meeting's current transcript and deletes the previous one, in ONE
        transaction (TR-12, D-4). Creates speaker rows: 'me' -> me_name, 'others' -> 'Others',
        'S<n>' -> 'Speaker <n>'. Returns the transcript id."""
        ...

    def get_transcript_info(self, meeting_id: int) -> TranscriptInfo | None: ...

    def get_segments(
        self,
        meeting_id: int,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        speaker: str | None = None,  # speaker key or display name, case-insensitive
        with_words: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[SegmentRow]:
        """Segments of the current transcript in time order (AI-3: whole, a time range, or one speaker)."""
        ...

    def update_segment_text(self, segment_id: int, text: str) -> None:
        """UI-4: correct a line. The engine's original text is kept in `original_text`."""
        ...

    def list_speakers(self, meeting_id: int) -> list[Speaker]: ...

    def rename_speaker(self, meeting_id: int, speaker: str, new_name: str) -> Speaker:
        """SP-3. `speaker` is a key ('S1') or a current display name. Applies to all of that speaker's lines."""
        ...

    def set_lines_speaker(self, meeting_id: int, segment_ids: Sequence[int], speaker_id: int | None) -> Speaker:
        """SP-5: these lines were said by this speaker of the meeting; None = by somebody new."""
        ...

    def merge_speakers(self, meeting_id: int, speaker_id: int, into_id: int) -> None:
        """SP-5: both are one person. All lines go to `into_id`; the other speaker is removed."""
        ...

    # ---- summaries and templates
    def add_summary(self, meeting_id: int, content_md: str, *, author: str, source: str, template_slug: str | None = None) -> SummaryRow: ...

    def list_summaries(self, meeting_id: int) -> list[SummaryRow]: ...

    def delete_summary(self, summary_id: int) -> None: ...

    def list_templates(self) -> list[TemplateRow]: ...

    def get_template(self, slug: str) -> TemplateRow: ...

    def save_template(self, slug: str, name: str, description: str, body: str, *, is_default: bool = False, is_builtin: bool | None = None) -> TemplateRow:
        """Insert or update by slug. `is_builtin=True`: the text is the app's own; `reset_builtin_templates` goes back to it."""
        ...

    def delete_template(self, slug: str) -> None:
        """Builtin templates cannot be deleted (StorageError)."""
        ...

    def reset_builtin_templates(self) -> None: ...

    # ---- search
    def search(self, query: str, *, include_private: bool = True, limit: int = 50) -> list[SearchHit]:
        """ST-3. `query` is plain user text; the repository escapes it for FTS5 (every word must match, prefix on the last)."""
        ...

    # ---- jobs (used only by the job queue, owner B, plus read access for the UI)
    def create_job(self, job: NewJob) -> JobInfo:
        """Cancels any other active job of the same meeting in the same transaction."""
        ...

    def get_job(self, job_id: int) -> JobInfo: ...

    def list_jobs(self, *, active_only: bool = True) -> list[JobInfo]: ...

    def update_job(
        self,
        job_id: int,
        *,
        state: JobState | None = None,
        stage: JobStage | None = None,
        progress: float | None = None,
        engine: str | None = None,
        model: str | None = None,
        attempt: int | None = None,
        next_attempt_at: str | None = None,
        reason: ReasonCode | None = None,
        reason_detail: str | None = None,
        fallback_from: str | None = None,
        upload_ok: bool | None = None,
        engine_plan: Sequence[str] | None = None,
        clear_reason: bool = False,
    ) -> JobInfo: ...

    # ---- small key/value state (not user settings)
    def get_state(self, key: str) -> str | None: ...

    def set_state(self, key: str, value: str) -> None: ...

    # ---- meeting events
    def add_events(self, meeting_id: int, events: Sequence[MeetingEvent]) -> None: ...


__all__ = [
    "SCHEMA_VERSION",
    "schema_sql",
    "StorageError",
    "NotFound",
    "MeetingFilter",
    "NewJob",
    "StorageStats",
    "Repository",
    "AudioState",
]
