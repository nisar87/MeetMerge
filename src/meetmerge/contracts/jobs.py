"""Contract of the transcription job queue (owner B: transcription/queue.py `JobQueue`).

The queue lives in the app process. It owns one scheduler thread. It starts one worker PROCESS per
running job (`python -m meetmerge.transcription.worker`), so a transcription can never block
or crash the UI or the recorder. It is the only writer of the `jobs` table.

State machine (see ARCHITECTURE section 8 for the full table):

    QUEUED ──start──▶ RUNNING ──ok──▶ DONE
      ▲  ▲               │
      │  │               ├─ fail, tries left ─────────────▶ RETRY_WAIT ──time──▶ QUEUED
      │  │               ├─ fail, no tries, next engine ──▶ QUEUED (engine = next, attempt = 0)
      │  │               └─ fail, nothing left ───────────▶ FAILED
      │  └── approve_upload ── NEEDS_OK
      └───── retry / use_local ── FAILED | RETRY_WAIT
    any active state ──cancel──▶ CANCELLED

Slots: at most ONE remote job RUNNING (TR-8) and at most ONE local job RUNNING at a time.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

from .types import JobInfo, TestResult


@dataclass(frozen=True, slots=True)
class JobChanged:
    job: JobInfo
    transcript_saved: bool = False  # True exactly once, when the job reached DONE and the transcript is in the database
    fell_back: bool = False  # True exactly once, when the engine was switched after failures (tray message)


JobListener = Callable[[JobChanged], None]


class JobQueueControl(Protocol):
    def start(self) -> None:
        """Start the scheduler thread. Jobs found in RUNNING (the app was closed mid-job) go back to
        QUEUED with reason APP_CLOSED and the same attempt count. Leftover worker processes are killed."""
        ...

    def shutdown(self, timeout_s: float = 10.0) -> None:
        """App exit: stop the scheduler and end running workers. Their jobs become QUEUED + APP_CLOSED.
        A remote command is ended with CTRL_BREAK first so it can switch its GPU off."""
        ...

    def subscribe(self, listener: JobListener) -> Callable[[], None]:
        """Called on the scheduler thread for every change (progress at most 4 times per second)."""
        ...

    def enqueue(self, meeting_id: int, *, engine: str | None = None, model: str | None = None) -> JobInfo:
        """Queue a transcription (TR-1) or a re-transcription (TR-12).
        engine=None: default engine + fallback order from settings. A private meeting always gets
        the plan ('local',) (TR-6). If the first engine is remote and `ask_before_upload` is on, the job
        starts in NEEDS_OK. Any older active job of the meeting is cancelled."""
        ...

    def approve_upload(self, job_id: int, approved: bool) -> JobInfo:
        """Answer to 'Needs your OK'. Yes: QUEUED. No: the remote engine is removed from the plan;
        the job continues with the next engine, or becomes FAILED with UPLOAD_DECLINED."""
        ...

    def retry_now(self, job_id: int) -> JobInfo:
        """FAILED or RETRY_WAIT -> QUEUED with the same engine, attempt reset to 0."""
        ...

    def use_local(self, job_id: int) -> JobInfo:
        """'Use this PC' button: switch the job to the local engine and queue it."""
        ...

    def cancel(self, job_id: int) -> JobInfo: ...

    def list_jobs(self, *, active_only: bool = True) -> list[JobInfo]: ...

    def set_recording_active(self, active: bool) -> None:
        """Told by the app when a recording starts/stops. With `defer_local_while_recording` the queue does
        not START a local job while this is True (a running one continues at low priority)."""
        ...

    def test_engine(self, engine_id: str, on_step: Callable[[str], None] | None = None) -> TestResult:
        """CFG-4. Blocking; call from a worker thread. Uses the bundled sample, never a user's meeting."""
        ...
