"""JobQueue: the transcription job state machine (ARCHITECTURE section 8). OWNER: B.

Lives in the app process. One scheduler thread calls `tick()` twice a second; a tick
  1. reads the progress of running workers and handles the ones that ended,
  2. moves RETRY_WAIT jobs whose time has come back to QUEUED,
  3. starts QUEUED jobs, oldest first, when their slot is free and every guard passes.
All decisions (retries, fallback, privacy) are made here; engines and workers only transcribe.

For tests the clock and the "start a worker" function can be replaced, and `tick()` can be called
directly without starting the thread.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from dataclasses import field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable, Protocol

from ..contracts.engines import JOB_OUT_DIR, JOB_RESULT_NAME, TranscriptionEngine, TranscriptionRequest, result_from_json
from ..contracts.jobs import JobChanged, JobListener
from ..contracts.paths import ENV_HOME, FINAL_SUFFIX, MANIFEST_NAME, AppPaths
from ..contracts.settings import ENGINE_LOCAL, Settings, SettingsStore
from ..contracts.storage import MEETING_LANGUAGE_KEY, NewJob, NotFound, Repository, StorageError
from ..contracts.types import (
    ACTIVE_JOB_STATES,
    NON_RETRYABLE_REASONS,
    RESULT_SCHEMA_VERSION,
    AudioState,
    JobInfo,
    JobStage,
    JobState,
    MeetingStatus,
    ReasonCode,
    TestResult,
    TestStep,
    TranscriptResult,
)
from . import long_meetings, registry, worker
from .sample import sample_path

log = logging.getLogger(__name__)

SILENT_PEAK_DB = -90.0  # a stream that never got louder than this is skipped (ARCHITECTURE 5.4)
NO_GPU_MIN_WAIT_MINUTES = 15  # the gpu-job tool refuses a new try sooner than this
PID_NAME = "worker.pid"
STDERR_NAME = "worker_stderr.log"
_WINDOWS_MEMORY_EXIT_CODES = {0xC0000017, 0xC000012D, -1073741801, -1073741523}


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


# ----------------------------------------------------------------------------- workers


class WorkerHandle(Protocol):
    def poll(self) -> int | None:
        """Exit code, or None while the worker runs."""
        ...

    def read_progress(self) -> list[dict]:
        """Progress objects received since the last call."""
        ...

    def stderr_tail(self) -> str: ...

    def terminate(self) -> None: ...


StartWorker = Callable[[Path, str, bool], WorkerHandle]  # (control_dir, engine_id, self_test)


def _kill_process_tree(pid: int) -> None:
    try:
        import psutil

        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        for p in [*children, parent]:
            try:
                p.kill()
            except psutil.Error:
                pass
    except Exception:
        pass


def _work_done(pid: int) -> tuple[float, int]:
    """(processor seconds, bytes read and written) of a process and its children so far."""
    import psutil

    parent = psutil.Process(pid)
    cpu, data = 0.0, 0
    for p in [parent, *parent.children(recursive=True)]:
        try:
            times, io = p.cpu_times(), p.io_counters()
            cpu += times.user + times.system
            data += io.read_bytes + io.write_bytes
        except psutil.Error:
            pass
    return cpu, data


class StallWatch:
    """Notices a local worker that hangs. The progress alone cannot tell: separating the voices of a long meeting
    reports nothing for a long time, but it keeps the processor busy.

    Stuck = no new progress and no work for QUIET_S, or no new progress for `busy_limit_s` although it works."""

    QUIET_S = 15 * 60.0
    SAMPLE_S = 60.0
    MIN_CPU_SHARE = 0.01  # of one core: the threads that only wait and look use less
    MIN_BYTES = 1024 * 1024

    def __init__(self, handle: WorkerHandle, duration_ms: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._work = getattr(handle, "work_done", lambda: None)
        self._clock = clock
        self.busy_limit_s = 2 * 3600.0 + 2 * duration_ms / 1000
        self._last_tick = clock()
        self._last_line: tuple | None = None
        self._before = self._work()
        self._sample = self._quiet = self._silent = 0.0

    def stuck(self, lines: list[dict]) -> str:
        """Call this often, with the new progress lines. Returns what is wrong, or ''."""
        now = self._clock()
        passed = min(now - self._last_tick, self.SAMPLE_S)  # a PC that slept for hours is not a stuck worker
        self._last_tick = now
        for obj in lines:
            line = (obj.get("stage"), obj.get("fraction"))
            if line != self._last_line:
                self._last_line = line
                self._quiet = self._silent = 0.0
        self._silent += passed
        self._sample += passed
        if self._sample >= self.SAMPLE_S:
            after = self._work()
            if after is None or self._before is None:
                self._quiet = 0.0  # cannot be measured: only the long limit counts
            else:
                cpu, data = after[0] - self._before[0], after[1] - self._before[1]
                idle = 0 <= cpu < self._sample * self.MIN_CPU_SHARE and 0 <= data < self.MIN_BYTES
                self._quiet = self._quiet + self._sample if idle else 0.0
            self._before, self._sample = after, 0.0
        if self._quiet >= self.QUIET_S:
            return f"no progress and no work for {int(self._quiet // 60)} minutes"
        if self._silent >= self.busy_limit_s:
            return f"no progress for {int(self._silent // 60)} minutes"
        return ""


class ProcessWorker:
    """The real thing: `python -m meetmerge.transcription.worker <control_dir>` at below-normal priority."""

    def __init__(self, ctl_dir: Path, paths: AppPaths, self_test: bool = False) -> None:
        exe = Path(sys.executable)
        if exe.name.lower() == "pythonw.exe" and (exe.with_name("python.exe")).exists():
            exe = exe.with_name("python.exe")
        env = os.environ.copy()
        env[ENV_HOME] = str(paths.home)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        flags = 0
        for name in ("BELOW_NORMAL_PRIORITY_CLASS", "CREATE_NO_WINDOW", "CREATE_NEW_PROCESS_GROUP"):
            flags |= getattr(subprocess, name, 0)
        args = [str(exe), "-m", "meetmerge.transcription.worker"] + (["--self-test"] if self_test else []) + [str(ctl_dir)]
        self._stderr_path = ctl_dir / STDERR_NAME
        self._lines: list[dict] = []
        self._lock = threading.Lock()
        with open(self._stderr_path, "wb") as err:
            self._proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, env=env, creationflags=flags)
        self.pid = self._proc.pid
        try:
            import psutil

            created = psutil.Process(self.pid).create_time()
        except Exception:
            created = 0.0
        try:
            (ctl_dir / PID_NAME).write_text(json.dumps({"pid": self.pid, "create_time": created}), encoding="utf-8")
        except OSError:
            pass
        self._reader = threading.Thread(target=self._read, name="worker-output", daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self._proc.stdout is not None
        for raw in iter(self._proc.stdout.readline, b""):
            try:
                obj = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(obj, dict):
                with self._lock:
                    self._lines.append(obj)

    def poll(self) -> int | None:
        code = self._proc.poll()
        if code is not None:
            self._reader.join(timeout=2)
        return code

    def read_progress(self) -> list[dict]:
        with self._lock:
            lines, self._lines = self._lines, []
        return lines

    def work_done(self) -> tuple[float, int] | None:
        try:
            return _work_done(self.pid)
        except Exception:
            return None

    def stderr_tail(self) -> str:
        try:
            text = self._stderr_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.strip().splitlines()[-20:])[:3000]

    def terminate(self) -> None:
        if self._proc.poll() is None:
            _kill_process_tree(self._proc.pid)
            try:
                self._proc.kill()
            except OSError:
                pass
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


class ThreadWorker:
    """Runs the same worker code inside this process. Used only for engines replaced by test doubles
    (transcription.testing.use_fake_engines), so tests need no child process."""

    pid = None

    def __init__(self, ctl_dir: Path, paths: AppPaths, self_test: bool = False) -> None:
        self._ctl_dir = ctl_dir
        self._lines: list[dict] = []
        self._lock = threading.Lock()
        self._code: int | None = None
        self._stderr = ""
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(paths, self_test), name="fake-worker", daemon=True)
        self._thread.start()

    def _emit(self, obj: dict) -> None:
        with self._lock:
            self._lines.append(obj)

    def _run(self, paths: AppPaths, self_test: bool) -> None:
        try:
            if self_test:
                code = worker.run_self_test(self._ctl_dir, paths, self._emit)
            else:
                cancel = self._ctl_dir / worker.CANCEL_NAME
                code = worker.run_job(self._ctl_dir, paths, self._emit, lambda: self._stopped.is_set() or cancel.exists())
        except MemoryError:
            self._stderr, code = "MemoryError", 1
        except Exception:
            self._stderr, code = traceback.format_exc(), 1
        if self._code is None:
            self._code = code

    def poll(self) -> int | None:
        return self._code

    def read_progress(self) -> list[dict]:
        with self._lock:
            lines, self._lines = self._lines, []
        return lines

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr.strip().splitlines()[-20:])

    def terminate(self) -> None:
        self._stopped.set()
        self._thread.join(timeout=2.0)  # a test engine notices the stop within milliseconds
        if self._code is None:
            self._code = -9


@dataclasses.dataclass
class _Running:
    job: JobInfo
    handle: WorkerHandle
    engine_id: str
    is_remote: bool
    ctl_dir: Path
    cancelling: bool = False
    kill_at: float | None = None
    then_local: bool = False  # stopped because the meeting became private: run it on this PC next
    save_failed: bool = False  # the end could not be stored yet; told once in the log
    last_db_write: float = 0.0
    last_emit: float = 0.0
    started_wall: float = field(default_factory=time.time)
    watch: StallWatch | None = None  # local workers; a remote engine has its own time limits


# ----------------------------------------------------------------------------- the queue


class JobQueue:
    """Implements contracts.jobs.JobQueueControl."""

    def __init__(
        self,
        paths: AppPaths,
        repo: Repository,
        settings_store: SettingsStore,
        *,
        clock: Callable[[], datetime] | None = None,
        start_worker: StartWorker | None = None,
        poll_seconds: float = 0.5,
        remote_stop_grace_s: float = 45.0,
    ) -> None:
        self._paths = paths
        self._repo = repo
        self._settings_store = settings_store
        self._clock = clock or (lambda: datetime.now(UTC))
        self._start_worker: StartWorker = start_worker or self._default_start_worker
        self._poll_seconds = poll_seconds
        self._remote_stop_grace_s = remote_stop_grace_s
        self._monotonic = time.monotonic  # tests replace it
        self._progress_db_seconds = 1.0  # progress reaches the database at most this often (listeners: 4 times a second)
        self._lock = threading.RLock()
        self._running: dict[int, _Running] = {}
        self._listeners: list[JobListener] = []
        self._events: list[JobChanged] = []
        self._recording_active = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()

    # ---------------------------------------------------------------- helpers

    def _default_start_worker(self, ctl_dir: Path, engine_id: str, self_test: bool) -> WorkerHandle:
        if registry.is_overridden(engine_id):
            return ThreadWorker(ctl_dir, self._paths, self_test)
        return ProcessWorker(ctl_dir, self._paths, self_test)

    def _engine(self, engine_id: str, settings: Settings) -> TranscriptionEngine | None:
        try:
            return registry.get_engine(engine_id, settings, self._paths)
        except registry.UnknownEngine:
            return None

    def _is_remote(self, engine_id: str, settings: Settings) -> bool:
        engine = self._engine(engine_id, settings)
        return bool(engine is not None and engine.is_remote)

    def _emit(self, job: JobInfo, *, transcript_saved: bool = False, fell_back: bool = False) -> None:
        self._events.append(JobChanged(job, transcript_saved=transcript_saved, fell_back=fell_back))

    def _flush_events(self) -> None:
        with self._lock:
            events, self._events = self._events, []
            listeners = list(self._listeners)
        for ev in events:
            for cb in listeners:
                try:
                    cb(ev)
                except Exception:
                    log.exception("job listener failed")

    def _after_public_call(self) -> None:
        """Listeners are called on the scheduler thread; without one (tests) they are called right here."""
        thread = self._thread
        if thread is not None and thread.is_alive() and threading.current_thread() is not thread:
            self._wake.set()
        else:
            self._flush_events()

    def _cleanup_folders(self, job_id: int) -> None:
        shutil.rmtree(self._paths.job_dir(job_id), ignore_errors=True)
        shutil.rmtree(worker.control_dir(self._paths, job_id), ignore_errors=True)

    def _needs_ok(self, job_upload_ok: bool, settings: Settings) -> bool:
        """D-1: a remote job waits for the user when uploads must be confirmed and this one was not."""
        t = settings.transcription
        return (t.ask_before_upload or not t.upload_notice_accepted) and not job_upload_ok

    # ---------------------------------------------------------------- lifecycle

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._recover_after_restart()
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="job-queue", daemon=True)
            self._thread.start()
        self._wake.set()

    def _recover_after_restart(self) -> None:
        active = self._repo.list_jobs(active_only=True)
        for job in active:
            if job.state != JobState.RUNNING or job.id in self._running:
                continue
            self._kill_leftover_worker(job.id)
            job = self._repo.update_job(job.id, state=JobState.QUEUED, attempt=max(0, job.attempt - 1), reason=ReasonCode.APP_CLOSED,
                                        reason_detail="")
            log.info("job %s was running when the app closed; queued again", job.id)
            self._emit(job)
        # Folders of jobs that are finished or gone, and of interrupted tests, are of no use any more.
        keep = {j.id for j in active}
        try:
            for child in self._paths.jobs_dir.iterdir():
                name = child.name[:-4] if child.name.endswith(".ctl") else child.name
                if name.startswith("test_"):
                    shutil.rmtree(child, ignore_errors=True)
                elif name.startswith("job_") and name[4:].isdigit() and int(name[4:]) not in keep:
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass

    def _kill_leftover_worker(self, job_id: int) -> None:
        pid_file = worker.control_dir(self._paths, job_id) / PID_NAME
        try:
            info = json.loads(pid_file.read_text(encoding="utf-8"))
            import psutil

            proc = psutil.Process(int(info["pid"]))
            same = abs(proc.create_time() - float(info.get("create_time") or 0)) < 2.0
            if same and "meetmerge.transcription.worker" in " ".join(proc.cmdline()):
                log.warning("ending leftover worker process %s of job %s", proc.pid, job_id)
                _kill_process_tree(proc.pid)
        except Exception:
            pass  # no pid file, process gone, or not ours

    def shutdown(self, timeout_s: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self._poll_seconds * 4))
        with self._lock:
            for rj in list(self._running.values()):
                if not rj.cancelling:
                    try:
                        job = self._repo.get_job(rj.job.id)
                        if job.state == JobState.RUNNING:
                            job = self._repo.update_job(job.id, state=JobState.QUEUED, attempt=max(0, job.attempt - 1),
                                                        reason=ReasonCode.APP_CLOSED, reason_detail="")
                            self._emit(job)
                    except StorageError:
                        pass
                    self._stop_worker(rj, grace_s=timeout_s)
            deadline = time.monotonic() + max(0.0, timeout_s)
            while time.monotonic() < deadline and any(rj.handle.poll() is None for rj in self._running.values()):
                time.sleep(0.05)
            for rj in self._running.values():
                if rj.handle.poll() is None:
                    rj.handle.terminate()
            self._running.clear()
            self._thread = None
        self._flush_events()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("job queue tick failed")
            self._wake.wait(self._poll_seconds)
            self._wake.clear()

    def subscribe(self, listener: JobListener) -> Callable[[], None]:
        with self._lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._lock:
                if listener in self._listeners:
                    self._listeners.remove(listener)

        return unsubscribe

    def set_recording_active(self, active: bool) -> None:
        with self._lock:
            self._recording_active = bool(active)
        self._wake.set()

    def list_jobs(self, *, active_only: bool = True) -> list[JobInfo]:
        return self._repo.list_jobs(active_only=active_only)

    # ---------------------------------------------------------------- user actions

    def enqueue(self, meeting_id: int, *, engine: str | None = None, model: str | None = None) -> JobInfo:
        with self._lock:
            settings = self._settings_store.load()
            meeting = self._repo.get_meeting(meeting_id).row
            t = settings.transcription
            first = engine or t.default_engine
            if self._engine(first, settings) is None:
                raise ValueError(f"unknown transcription engine {first!r}")
            plan = [first] + [e for e in t.fallback_order if e != first and self._engine(e, settings) is not None]
            reason: ReasonCode | None = None
            use_model = model or ""
            if meeting.is_private:
                # TR-6: a private meeting is only ever processed on this PC, whatever was asked for.
                if self._is_remote(first, settings):
                    reason = ReasonCode.PRIVATE_LOCAL
                    use_model = ""  # the model that was asked for belongs to the remote engine
                plan = [ENGINE_LOCAL]
            first = plan[0]
            first_engine = self._engine(first, settings)
            assert first_engine is not None
            if not use_model:
                use_model = first_engine.model_name()
            state = JobState.NEEDS_OK if first_engine.is_remote and self._needs_ok(False, settings) else JobState.QUEUED
            for rj in self._running.values():  # an older job of this meeting that is running is ended
                if rj.job.meeting_id == meeting_id and not rj.cancelling:
                    self._stop_worker(rj, grace_s=self._remote_stop_grace_s)
            previous = [j for j in self._repo.list_jobs(active_only=True) if j.meeting_id == meeting_id]
            job = self._repo.create_job(NewJob(meeting_id=meeting_id, engine_plan=tuple(plan), model=use_model, max_attempts=int(t.max_attempts),
                                               initial_state=state))
            if reason is not None:
                job = self._repo.update_job(job.id, reason=reason)
            for old in previous:
                try:
                    self._emit(self._repo.get_job(old.id))
                except NotFound:
                    pass
                if old.id not in self._running:
                    self._cleanup_folders(old.id)
            self._emit(job)
        self._after_public_call()
        self._wake.set()
        return job

    def approve_upload(self, job_id: int, approved: bool) -> JobInfo:
        with self._lock:
            job = self._repo.get_job(job_id)
            if job.state != JobState.NEEDS_OK:
                return job
            settings = self._settings_store.load()
            if approved:
                job = self._repo.update_job(job_id, state=JobState.QUEUED, upload_ok=True, clear_reason=True)
            else:
                private = self._repo.get_meeting(job.meeting_id).row.is_private
                rest = [e for e in job.engine_plan if e != job.engine]
                nxt = next((e for e in rest if self._engine(e, settings) is not None and not (private and self._is_remote(e, settings))), None)
                if nxt is None:
                    job = self._repo.update_job(job_id, state=JobState.FAILED, reason=ReasonCode.UPLOAD_DECLINED, reason_detail="")
                else:
                    engine = self._engine(nxt, settings)
                    assert engine is not None
                    job = self._repo.update_job(job_id, state=JobState.QUEUED, engine=nxt, model=engine.model_name(), attempt=0,
                                                engine_plan=rest, upload_ok=False, clear_reason=True)
            self._emit(job)
        self._after_public_call()
        self._wake.set()
        return job

    def retry_now(self, job_id: int) -> JobInfo:
        with self._lock:
            job = self._repo.get_job(job_id)
            if job.state not in (JobState.FAILED, JobState.RETRY_WAIT):
                return job
            job = self._repo.update_job(job_id, state=JobState.QUEUED, attempt=0, clear_reason=True)
            self._emit(job)
        self._after_public_call()
        self._wake.set()
        return job

    def use_local(self, job_id: int) -> JobInfo:
        with self._lock:
            job = self._repo.get_job(job_id)
            if job.state not in (JobState.FAILED, JobState.RETRY_WAIT, JobState.QUEUED, JobState.NEEDS_OK):
                return job
            settings = self._settings_store.load()
            engine = self._engine(ENGINE_LOCAL, settings)
            model = engine.model_name() if engine is not None else ""
            job = self._repo.update_job(job_id, state=JobState.QUEUED, engine=ENGINE_LOCAL, model=model, engine_plan=[ENGINE_LOCAL], attempt=0,
                                        upload_ok=False, clear_reason=True)
            self._emit(job)
        self._after_public_call()
        self._wake.set()
        return job

    def cancel(self, job_id: int) -> JobInfo:
        with self._lock:
            job = self._repo.get_job(job_id)
            if job.state not in ACTIVE_JOB_STATES:
                return job
            rj = self._running.get(job_id)
            if rj is not None and not rj.cancelling:
                self._stop_worker(rj, grace_s=self._remote_stop_grace_s)
            job = self._repo.update_job(job_id, state=JobState.CANCELLED, reason=ReasonCode.CANCELLED, reason_detail="")
            if rj is None:
                self._cleanup_folders(job_id)
            self._emit(job)
        self._after_public_call()
        self._wake.set()
        return job

    def _stop_worker(self, rj: _Running, *, grace_s: float) -> None:
        """Ask a worker to end. A local worker is ended at once. A remote worker gets time to run the cancel
        command so the remote tool can switch its GPU off (8.5); its slot stays taken until it is gone."""
        rj.cancelling = True
        try:
            rj.ctl_dir.mkdir(parents=True, exist_ok=True)
            (rj.ctl_dir / worker.CANCEL_NAME).write_text("cancel", encoding="utf-8")
        except OSError:
            pass
        if rj.is_remote and grace_s > 0:
            rj.kill_at = time.monotonic() + grace_s
        else:
            rj.handle.terminate()

    # ---------------------------------------------------------------- the scheduler

    def tick(self) -> None:
        """One scheduling pass. Called by the scheduler thread; tests may call it directly."""
        with self._lock:
            settings = self._settings_store.load()
            self._poll_running(settings)
            self._release_retries()
            self._start_queued(settings)
        self._flush_events()

    def _poll_running(self, settings: Settings) -> None:
        for job_id, rj in list(self._running.items()):
            lines = rj.handle.read_progress()
            code = rj.handle.poll()
            if rj.cancelling:
                if code is not None:
                    del self._running[job_id]
                    self._cleanup_folders(job_id)
                    if rj.then_local:
                        self._continue_on_this_pc(job_id, settings)
                elif rj.kill_at is None or time.monotonic() >= rj.kill_at:
                    rj.handle.terminate()
                continue
            try:
                current = self._repo.get_job(job_id)
            except NotFound:
                current = None
            if current is None or current.state != JobState.RUNNING:
                # deleted with its meeting, or cancelled by another path: the worker has no purpose any more
                self._stop_worker(rj, grace_s=self._remote_stop_grace_s)
                continue
            rj.job = current
            if code is None and rj.is_remote and self._is_private(current.meeting_id):
                # TR-6: ticked Private while the remote job waits or runs. Stop it now; what was already sent cannot be recalled.
                rj.then_local = True
                self._stop_worker(rj, grace_s=self._remote_stop_grace_s)
                continue
            if code is None:
                self._apply_progress(rj, lines)
                problem = rj.watch.stuck(lines) if rj.watch is not None else ""
                if problem:
                    log.error("job %s is stuck in stage %s: %s; the worker is ended", job_id, rj.job.stage, problem)
                    rj.handle.terminate()
                    self._fail(rj.job, ReasonCode.LOCAL_STUCK, f"{problem} (stage {rj.job.stage})", settings)
                    del self._running[job_id]
                continue
            lines += rj.handle.read_progress()
            try:
                self._finish(rj, code, settings)
            except NotFound:
                self._cleanup_folders(job_id)
            except StorageError as e:  # a full disk or a busy database: the result is still in the job folder
                if not rj.save_failed:
                    log.error("the end of job %s could not be stored, trying again: %s", job_id, e)
                rj.save_failed = True
                continue
            del self._running[job_id]

    def _is_private(self, meeting_id: int) -> bool:
        try:
            return self._repo.get_meeting(meeting_id).row.is_private
        except NotFound:
            return False

    def _continue_on_this_pc(self, job_id: int, settings: Settings) -> None:
        try:
            job = self._repo.get_job(job_id)
        except NotFound:
            return
        if job.state == JobState.RUNNING:  # not cancelled by the user in the meantime
            self._switch_to_local(job, settings)

    def _apply_progress(self, rj: _Running, lines: list[dict]) -> None:
        last = None
        busy = False
        for obj in lines:
            if obj.get("type") != "progress":
                continue
            try:
                stage = JobStage(obj.get("stage"))
            except ValueError:
                continue
            fraction = obj.get("fraction")
            last = (stage, None if fraction is None else max(0.0, min(1.0, float(fraction))))
            busy = obj.get("message") == ReasonCode.REMOTE_BUSY.value
        if last is None:
            return
        stage, fraction = last
        now = time.monotonic()
        stage_changed = stage != rj.job.stage
        if stage_changed or busy or now - rj.last_db_write >= self._progress_db_seconds:
            kwargs: dict = {"stage": stage, "progress": fraction}
            if busy and rj.job.reason != ReasonCode.REMOTE_BUSY:
                kwargs["reason"] = ReasonCode.REMOTE_BUSY
            elif not busy and rj.job.reason == ReasonCode.REMOTE_BUSY and stage != JobStage.WAITING_GPU:
                kwargs["clear_reason"] = True
            rj.job = self._repo.update_job(rj.job.id, **kwargs)
            rj.last_db_write = now
        else:
            rj.job = dataclasses.replace(rj.job, stage=stage, progress=fraction)
        if stage_changed or now - rj.last_emit >= 0.25:
            rj.last_emit = now
            self._emit(rj.job)

    def _finish(self, rj: _Running, code: int, settings: Settings) -> None:
        job = rj.job
        if code == worker.EXIT_OK:
            result_file = self._paths.job_dir(job.id) / JOB_OUT_DIR / JOB_RESULT_NAME
            try:
                result = result_from_json(result_file.read_text(encoding="utf-8"))
            except FileNotFoundError:
                self._fail(job, ReasonCode.BAD_RESULT, "the worker wrote no result file", settings)
                return
            except (OSError, ValueError) as e:
                self._fail(job, ReasonCode.BAD_RESULT, str(e), settings)
                return
            self._save(job, result, settings)
            return
        reason: ReasonCode | None = None
        detail = ""
        if code == worker.EXIT_ENGINE_ERROR:
            try:
                status = json.loads((rj.ctl_dir / worker.STATUS_NAME).read_text(encoding="utf-8"))
                reason = ReasonCode(status.get("reason"))
                detail = str(status.get("detail") or "")
            except (OSError, ValueError, AttributeError):
                reason = None
        if reason is None:  # a crash
            tail = rj.handle.stderr_tail()
            memory = code in _WINDOWS_MEMORY_EXIT_CODES or "MemoryError" in tail or "bad allocation" in tail
            if memory and not rj.is_remote:
                reason = ReasonCode.LOCAL_MEMORY
            else:
                reason = ReasonCode.REMOTE_ERROR if rj.is_remote else ReasonCode.LOCAL_ERROR
            detail = f"the worker ended with exit code {code}\n{tail}".strip()
        if reason == ReasonCode.CANCELLED:
            job = self._repo.update_job(job.id, state=JobState.CANCELLED, reason=ReasonCode.CANCELLED, reason_detail="")
            self._cleanup_folders(job.id)
            self._emit(job)
            return
        if reason == ReasonCode.PRIVATE_LOCAL:
            self._switch_to_local(job, settings)
            return
        if rj.is_remote and long_meetings.finished_since(self._paths.job_dir(job.id), rj.started_wall):
            # This try finished at least one part of a long meeting: that is progress, so all tries are available again.
            job = self._repo.update_job(job.id, attempt=0)
        self._fail(job, reason, detail, settings)

    def _save(self, job: JobInfo, result: TranscriptResult, settings: Settings) -> None:
        if result.stats.get("diarization_error") and not result.diarized and self._has_separated_transcript(job.meeting_id):
            # Never replace a transcript with speakers and names by one without.
            self._fail(job, ReasonCode.REMOTE_ERROR if self._is_remote(job.engine, settings) else ReasonCode.LOCAL_ERROR,
                       f"the voices could not be separated, so the transcript from before was kept: {result.stats['diarization_error']}", settings)
            return
        self._emit(self._repo.update_job(job.id, stage=JobStage.SAVING))
        try:
            self._repo.save_transcript(job.meeting_id, job.id, result, settings.general.user_name)
        except NotFound:
            raise
        except StorageError as e:
            self._fail(job, ReasonCode.LOCAL_ERROR, f"the transcript could not be saved: {e}", settings)
            return
        keep_reason = job.reason == ReasonCode.PRIVATE_LOCAL
        job = self._repo.update_job(job.id, state=JobState.DONE, clear_reason=not keep_reason)
        self._cleanup_folders(job.id)
        log.info("job %s done: %d segments from engine %s", job.id, len(result.segments), result.engine)
        self._emit(job, transcript_saved=True)

    def _has_separated_transcript(self, meeting_id: int) -> bool:
        info = self._repo.get_transcript_info(meeting_id)
        return info is not None and info.diarized

    def _switch_to_local(self, job: JobInfo, settings: Settings) -> JobInfo:
        engine = self._engine(ENGINE_LOCAL, settings)
        model = engine.model_name() if engine is not None else ""
        job = self._repo.update_job(job.id, state=JobState.QUEUED, engine=ENGINE_LOCAL, model=model, engine_plan=[ENGINE_LOCAL], attempt=0,
                                    upload_ok=False, reason=ReasonCode.PRIVATE_LOCAL, reason_detail="")
        self._emit(job)
        return job

    def _fail(self, job: JobInfo, reason: ReasonCode, detail: str, settings: Settings) -> None:
        """Section 8.3: retry later, fall back to the next engine, or give up and wait for the user."""
        t = settings.transcription
        detail = detail[:4000]
        log.warning("job %s failed on engine %s (try %d of %d): %s", job.id, job.engine, job.attempt, job.max_attempts, reason.value)
        if reason not in NON_RETRYABLE_REASONS and job.attempt < job.max_attempts:
            minutes = int(t.retry_minutes)
            if reason == ReasonCode.NO_GPU:
                minutes = max(minutes, NO_GPU_MIN_WAIT_MINUTES)
            job = self._repo.update_job(job.id, state=JobState.RETRY_WAIT, next_attempt_at=_iso(self._clock() + timedelta(minutes=minutes)),
                                        reason=reason, reason_detail=detail)
            self._emit(job)
            return
        nxt = None
        if t.after_retries == "fallback":
            try:
                private = self._repo.get_meeting(job.meeting_id).row.is_private
            except NotFound:
                private = True
            plan = list(job.engine_plan)
            rest = plan[plan.index(job.engine) + 1:] if job.engine in plan else []
            nxt = next((e for e in rest if self._engine(e, settings) is not None and not (private and self._is_remote(e, settings))), None)
        if nxt is not None:
            engine = self._engine(nxt, settings)
            assert engine is not None
            job = self._repo.update_job(job.id, state=JobState.QUEUED, engine=nxt, model=engine.model_name(), attempt=0, fallback_from=job.engine,
                                        reason=reason, reason_detail=detail)
            self._emit(job, fell_back=True)
            return
        job = self._repo.update_job(job.id, state=JobState.FAILED, reason=reason, reason_detail=detail)
        self._emit(job)

    def _release_retries(self) -> None:
        now = self._clock()
        for job in self._repo.list_jobs(active_only=True):
            if job.state != JobState.RETRY_WAIT:
                continue
            try:
                due = job.next_attempt_at is None or _parse_iso(job.next_attempt_at) <= now
            except ValueError:
                due = True
            if due:
                self._emit(self._repo.update_job(job.id, state=JobState.QUEUED))

    def _stream_peaks(self, meeting_id: int, audio_dir: Path) -> tuple[float | None, float | None]:
        getter = getattr(self._repo, "stream_peaks", None)
        if callable(getter):
            try:
                return getter(meeting_id)
            except StorageError:
                pass
        try:  # any other Repository: the recorder's manifest holds the same numbers
            manifest = json.loads((audio_dir / MANIFEST_NAME).read_text(encoding="utf-8"))

            def peak(d: dict) -> float | None:
                if d.get("had_device") is False:
                    return -120.0
                return None if d.get("peak_db") is None else float(d["peak_db"])

            return peak(manifest.get("system") or {}), peak(manifest.get("mic") or {})
        except (OSError, ValueError, TypeError):
            return None, None

    def _start_queued(self, settings: Settings) -> None:
        t = settings.transcription
        remote_busy = any(rj.is_remote for rj in self._running.values())
        local_busy = any(not rj.is_remote for rj in self._running.values())
        for job in self._repo.list_jobs(active_only=True):  # ordered by id: oldest first
            if job.state != JobState.QUEUED or job.id in self._running:
                continue
            try:
                detail = self._repo.get_meeting(job.meeting_id)
            except NotFound:
                continue
            meeting = detail.row
            engine = self._engine(job.engine, settings)
            if engine is None:
                self._fail(dataclasses.replace(job, attempt=job.max_attempts), ReasonCode.LOCAL_ERROR, f"unknown engine {job.engine!r}", settings)
                continue
            # ---- guards, checked again right before a worker starts (8.3)
            if engine.is_remote and meeting.is_private:
                job = self._switch_to_local(job, settings)  # TR-6: never upload a private meeting
                engine = self._engine(ENGINE_LOCAL, settings)
                if engine is None or engine.is_remote:
                    self._repo.update_job(job.id, state=JobState.FAILED, reason=ReasonCode.LOCAL_ERROR, reason_detail="no local engine")
                    continue
            if engine.is_remote and self._needs_ok(job.upload_ok, settings):
                self._emit(self._repo.update_job(job.id, state=JobState.NEEDS_OK))
                continue
            if meeting.status in (MeetingStatus.RECORDING, MeetingStatus.SAVING) or meeting.audio_state == AudioState.JOURNAL:
                continue  # the audio is not final yet; the job waits
            no_retry = dataclasses.replace(job, attempt=job.max_attempts)
            if meeting.audio_state in (AudioState.DELETED, AudioState.MISSING):
                self._fail(no_retry, ReasonCode.AUDIO_MISSING, f"the audio of this meeting is {meeting.audio_state.value}", settings)
                continue
            audio_dir = Path(detail.audio_dir)
            system_file = audio_dir / f"system{FINAL_SUFFIX}"
            mic_file = audio_dir / f"mic{FINAL_SUFFIX}"
            if not system_file.is_file() and not mic_file.is_file():
                self._fail(no_retry, ReasonCode.AUDIO_MISSING, "system.flac and mic.flac were not found", settings)
                continue
            if engine.is_remote:
                if remote_busy:
                    continue  # TR-8: one remote job at a time
            else:
                if local_busy:
                    continue
                if self._recording_active and t.defer_local_while_recording:
                    continue  # Q-1: do not start heavy work while recording
            sys_peak, mic_peak = self._stream_peaks(job.meeting_id, audio_dir)
            use_system = system_file.is_file() and not (sys_peak is not None and sys_peak <= SILENT_PEAK_DB)
            use_mic = mic_file.is_file() and not (mic_peak is not None and mic_peak <= SILENT_PEAK_DB)
            model = job.model or engine.model_name()
            if not use_system and not use_mic:
                # Both streams are silent: there is nothing to hear, so the transcript is empty.
                empty = TranscriptResult(schema_version=RESULT_SCHEMA_VERSION, engine=engine.id, model=model, language=None,
                                         duration_ms=meeting.duration_ms, diarized=False, segments=(), speakers=(),
                                         stats={"note": "both streams are silent"})
                try:
                    self._save(self._repo.update_job(job.id, state=JobState.RUNNING, stage=JobStage.SAVING, model=model), empty, settings)
                except NotFound:
                    pass
                continue
            # ---- start
            request = TranscriptionRequest(
                job_id=job.id, meeting_uid=meeting.uid, system_audio=system_file if use_system else None,
                mic_audio=mic_file if use_mic else None, duration_ms=meeting.duration_ms, work_dir=self._paths.job_dir(job.id),
                models_dir=self._paths.models_dir, model=model, language=self._repo.get_state(MEETING_LANGUAGE_KEY.format(uid=meeting.uid)) or t.language, diarize=bool(t.diarization),
                max_speakers=int(t.max_speakers), vocabulary=tuple(t.vocabulary),
            )
            ctl_dir = worker.control_dir(self._paths, job.id)
            try:
                shutil.rmtree(ctl_dir, ignore_errors=True)
                shutil.rmtree(request.work_dir / JOB_OUT_DIR, ignore_errors=True)
                self._paths.jobs_dir.mkdir(parents=True, exist_ok=True)
                worker.write_request(ctl_dir, engine.id, request, settings, meeting_private=meeting.is_private)
            except OSError as e:
                self._fail(job, ReasonCode.LOCAL_ERROR, f"the job folder could not be written: {e}", settings)
                continue
            keep_reason = job.reason == ReasonCode.PRIVATE_LOCAL
            job = self._repo.update_job(job.id, state=JobState.RUNNING, stage=JobStage.PREPARING, attempt=job.attempt + 1, model=model,
                                        clear_reason=not keep_reason)
            try:
                handle = self._start_worker(ctl_dir, engine.id, False)
            except Exception as e:
                self._fail(job, ReasonCode.REMOTE_ERROR if engine.is_remote else ReasonCode.LOCAL_ERROR, f"the worker could not be started: {e}", settings)
                continue
            self._running[job.id] = _Running(job=job, handle=handle, engine_id=engine.id, is_remote=engine.is_remote, ctl_dir=ctl_dir,
                                             last_db_write=time.monotonic(),
                                             watch=None if engine.is_remote else StallWatch(handle, meeting.duration_ms, self._monotonic))
            if engine.is_remote:
                remote_busy = True
            else:
                local_busy = True
            log.info("job %s started on engine %s (try %d of %d)", job.id, engine.id, job.attempt, job.max_attempts)
            self._emit(job)

    # ---------------------------------------------------------------- engine test (CFG-4)

    def test_engine(self, engine_id: str, on_step: Callable[[str], None] | None = None) -> TestResult:
        """Blocking. Runs the engine's self test on the bundled sample in a worker process.
        `on_step` gets short codes: remote 'send', 'run', 'get'; local 'load', 'download:<percent>', 'run'."""
        settings = self._settings_store.load()
        engine = self._engine(engine_id, settings)
        if engine is None:
            return TestResult(False, f"{engine_id}_other", f"unknown engine {engine_id!r}")
        tag = uuid.uuid4().hex[:8]
        work_dir = self._paths.jobs_dir / f"test_{tag}"
        ctl_dir = self._paths.jobs_dir / f"test_{tag}.ctl"
        request = TranscriptionRequest(
            job_id=0, meeting_uid="self-test", system_audio=sample_path(), mic_audio=None, duration_ms=0, work_dir=work_dir,
            models_dir=self._paths.models_dir, model=engine.model_name(), language=settings.transcription.language,
            diarize=settings.transcription.diarization, max_speakers=settings.transcription.max_speakers,
        )
        started = time.monotonic()
        last_step = ""

        def step(obj: dict) -> None:
            nonlocal last_step
            stage, fraction = obj.get("stage"), obj.get("fraction")
            if engine.is_remote:
                code = {"preparing": "send", "uploading": "send", "waiting_gpu": "send", "transcribing": "run", "diarizing": "run",
                        "downloading": "get"}.get(stage, "")
            elif stage == "preparing":
                code = "load" if fraction is None else f"download:{int(float(fraction) * 100)}"
            else:
                code = "run"
            if code and code != last_step and on_step is not None:
                last_step = code
                try:
                    on_step(code)
                except Exception:
                    log.exception("test step listener failed")

        try:
            self._paths.jobs_dir.mkdir(parents=True, exist_ok=True)
            worker.write_request(ctl_dir, engine_id, request, settings, meeting_private=False)
            handle = self._start_worker(ctl_dir, engine_id, True)
            watch = None if engine.is_remote else StallWatch(handle, 0, self._monotonic)
            while True:
                lines = handle.read_progress()
                for obj in lines:
                    step(obj)
                problem = watch.stuck(lines) if watch is not None else ""
                if problem:
                    handle.terminate()
                    return TestResult(False, f"{engine_id}_other", f"the test is stuck: {problem}", (TestStep("run", False),),
                                      time.monotonic() - started)
                if handle.poll() is not None:
                    break
                time.sleep(0.1)
            for obj in handle.read_progress():
                step(obj)
            try:
                return worker.read_test_result(ctl_dir)
            except (OSError, ValueError, KeyError):
                tail = handle.stderr_tail()
                return TestResult(False, f"{engine_id}_other", f"the test ended with exit code {handle.poll()}\n{tail}".strip(),
                                  (TestStep("run", False),), time.monotonic() - started)
        except Exception as e:
            return TestResult(False, f"{engine_id}_other", f"{type(e).__name__}: {e}", (TestStep("run", False),), time.monotonic() - started)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            shutil.rmtree(ctl_dir, ignore_errors=True)
