"""The job queue state machine: every transition of ARCHITECTURE 8.3, slots, privacy, retries, recovery.

Most tests use FakeEngine (jobs run on a thread in this process) and drive the queue by calling tick().
Slot and recovery tests use hand-operated workers so that "still running" is exact, not a matter of timing.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from transcription_helpers import audio_fingerprint
from meetmerge.contracts import types as T
from meetmerge.contracts.engines import result_to_json
from meetmerge.contracts.jobs import JobChanged
from meetmerge.contracts.storage import NewJob, NotFound
from meetmerge.transcription import create_job_queue, worker
from meetmerge.transcription.queue import JobQueue
from meetmerge.transcription.testing import FakeEngine, make_result, run_queue_until, use_fake_engines

JS, RC = T.JobState, T.ReasonCode


def configure(store, **changes):
    """Change settings by dotted name, e.g. configure(store, **{'transcription.default_engine': 'remote'})."""
    s = store.load()
    s.transcription.upload_notice_accepted = True  # D-1: the notice was accepted in Settings (tests of needs_ok switch it off)
    for dotted, value in changes.items():
        obj = s
        parts = dotted.split(".")
        for part in parts[:-1]:
            obj = getattr(obj, part)
        setattr(obj, parts[-1], value)
    store.save(s)
    return s


REMOTE_FIRST = {"transcription.default_engine": "remote", "transcription.fallback_order": ["remote", "local"]}


@pytest.fixture
def engines(monkeypatch):
    local, remote = FakeEngine("local", model="small"), FakeEngine("remote", model="large-v3")
    use_fake_engines(monkeypatch, local=local, remote=remote)
    return local, remote


@pytest.fixture
def queue(paths, repo, store, clock, engines):
    configure(store)
    q = JobQueue(paths, repo, store, clock=clock)
    q.events = []  # type: ignore[attr-defined]
    q.subscribe(q.events.append)  # type: ignore[attr-defined]
    yield q
    q.shutdown(timeout_s=1.0)


def state(repo, job):
    return repo.get_job(job.id).state


def until(queue, repo, job, *states, timeout_s=10.0):
    run_queue_until(queue, lambda: repo.get_job(job.id).state in states, timeout_s)
    return repo.get_job(job.id)


# ----------------------------------------------------------------------------- enqueue


def test_enqueue_builds_the_plan_from_settings(queue, repo, store, make_meeting, engines):
    mid = make_meeting()
    job = queue.enqueue(mid)
    assert (job.state, job.engine, job.engine_plan, job.model, job.attempt, job.max_attempts) == (JS.QUEUED, "local", ("local",), "small", 0, 3)
    assert repo.get_meeting(mid).row.status == T.MeetingStatus.QUEUED
    assert queue.events[-1] == JobChanged(job)
    configure(store, **REMOTE_FIRST, **{"transcription.max_attempts": 5})
    job = queue.enqueue(make_meeting())
    assert (job.engine, job.engine_plan, job.model, job.max_attempts) == ("remote", ("remote", "local"), "large-v3", 5)
    job = queue.enqueue(make_meeting(), engine="local", model="medium")  # TR-12: another engine and model on request
    assert (job.engine, job.engine_plan, job.model) == ("local", ("local", "remote"), "medium")
    with pytest.raises(ValueError):
        queue.enqueue(mid, engine="telepathy")
    with pytest.raises(NotFound):
        queue.enqueue(99999)
    assert [j.id for j in queue.list_jobs()] == [j.id for j in repo.list_jobs()]


def test_enqueue_cancels_the_older_active_job_of_the_meeting(queue, repo, make_meeting):
    mid = make_meeting(final=False)  # audio not final: the first job just waits
    first = queue.enqueue(mid)
    second = queue.enqueue(mid)
    assert state(repo, first) == JS.CANCELLED and state(repo, second) == JS.QUEUED
    assert [e.job.id for e in queue.events if e.job.state == JS.CANCELLED] == [first.id]


def test_private_meeting_gets_the_local_plan_whatever_the_default_is(queue, repo, store, make_meeting, engines):
    local, remote = engines
    configure(store, **REMOTE_FIRST)
    mid = make_meeting(private=True)
    job = queue.enqueue(mid)
    assert (job.engine, job.engine_plan, job.model, job.reason, job.state) == ("local", ("local",), "small", RC.PRIVATE_LOCAL, JS.QUEUED)
    job2 = queue.enqueue(make_meeting(private=True), engine="remote", model="large-v3")  # even when asked for by name
    assert (job2.engine, job2.engine_plan, job2.model, job2.reason) == ("local", ("local",), "small", RC.PRIVATE_LOCAL)
    done = until(queue, repo, job2, JS.DONE)
    until(queue, repo, job, JS.DONE)
    assert done.reason == RC.PRIVATE_LOCAL  # the information stays visible
    assert remote.calls == [] and len(local.calls) == 2
    assert repo.get_meeting(mid).row.engine_used == "local"


# ----------------------------------------------------------------------------- the normal path


def test_queued_to_running_to_done_saves_the_transcript_and_cleans_up(queue, repo, paths, store, make_meeting, engines):
    local, _ = engines
    s = configure(store, **{"general.user_name": "Alex", "transcription.language": "ur", "transcription.vocabulary": ["Zanzibar"],
                            "transcription.max_speakers": 4})
    mid = make_meeting()
    before = audio_fingerprint(paths, repo, mid)
    job = queue.enqueue(mid)
    done = until(queue, repo, job, JS.DONE)
    assert (done.attempt, done.reason, done.stage, done.progress) == (1, None, None, None)
    row = repo.get_meeting(mid).row
    assert row.status == T.MeetingStatus.READY and row.engine_used == "local" and row.model_used == "small" and row.active_job is None
    assert [(sp.key, sp.name) for sp in repo.list_speakers(mid)] == [("me", "Alex"), ("S1", "Speaker 1"), ("S2", "Speaker 2")]
    assert len(repo.get_segments(mid)) == 3
    req = local.calls[0]
    folder = Path(repo.get_meeting(mid).audio_dir)
    assert (req.system_audio, req.mic_audio) == (folder / "system.flac", folder / "mic.flac")
    assert (req.job_id, req.meeting_uid, req.model, req.language, req.diarize, req.max_speakers, req.vocabulary) == (
        job.id, row.uid, "small", "ur", True, 4, ("Zanzibar",))
    assert req.work_dir == paths.job_dir(job.id) and req.models_dir == paths.models_dir and req.duration_ms == 1000
    assert not paths.job_dir(job.id).exists() and not worker.control_dir(paths, job.id).exists()  # job folders are deleted after success
    assert audio_fingerprint(paths, repo, mid) == before  # the audio is only read
    saved = [e for e in queue.events if e.transcript_saved]
    assert len(saved) == 1 and saved[0].job.id == job.id and saved[0].job.state == JS.DONE  # exactly once
    states = [e.job.state for e in queue.events if e.job.id == job.id]
    assert states[0] == JS.QUEUED and JS.RUNNING in states and states[-1] == JS.DONE
    assert any(e.job.stage == T.JobStage.SAVING for e in queue.events)
    queue.tick()
    assert len(local.calls) == 1  # a finished job is not run again


def test_job_waits_until_the_audio_is_final(queue, repo, paths, make_meeting, engines):
    local, _ = engines
    mid = make_meeting(final=False)
    job = queue.enqueue(mid)
    for _ in range(5):
        queue.tick()
    assert state(repo, job) == JS.QUEUED and local.calls == [] and repo.get_meeting(mid).row.status == T.MeetingStatus.SAVING
    import dataclasses

    from meetmerge.contracts.recorder import RecordingResult, StreamFile

    folder = Path(repo.get_meeting(mid).audio_dir)
    repo.set_audio_final(mid, RecordingResult(repo.get_meeting(mid).row.uid, folder, "2026-12-25T07:30:12Z", 16000, 1000,
                                              (StreamFile(T.StreamKind.SYSTEM, folder / "system.flac", 16000, -12.0, True),
                                               StreamFile(T.StreamKind.MIC, folder / "mic.flac", 16000, -20.0, True)), (), "user", is_final=True))
    assert until(queue, repo, job, JS.DONE).attempt == 1
    assert dataclasses.is_dataclass(job)


def test_progress_is_stored_and_reported_while_running(queue, repo, make_meeting, engines):
    local, _ = engines
    local.then_slow(0.6)
    queue._progress_db_seconds = 0.05  # normally once a second
    job = queue.enqueue(make_meeting())
    run_queue_until(queue, lambda: (repo.get_job(job.id).progress or 0) > 0)
    running = repo.get_job(job.id)
    assert running.state == JS.RUNNING and running.stage == T.JobStage.TRANSCRIBING and 0 < running.progress <= 1
    assert repo.get_meeting(running.meeting_id).row.active_job.stage == T.JobStage.TRANSCRIBING  # TR-15: visible in the list
    until(queue, repo, job, JS.DONE)
    progress = [e.job.progress for e in queue.events if e.job.stage == T.JobStage.TRANSCRIBING and e.job.progress is not None]
    assert len(progress) >= 2 and progress == sorted(progress)
    assert any(e.job.stage == T.JobStage.PREPARING for e in queue.events)


def test_silent_streams_are_skipped(queue, repo, make_meeting, engines):
    local, _ = engines
    job = queue.enqueue(make_meeting(mic_peak=-120.0))
    until(queue, repo, job, JS.DONE)
    assert local.calls[0].mic_audio is None and local.calls[0].system_audio is not None
    job = queue.enqueue(make_meeting(system_peak=-95.0))
    until(queue, repo, job, JS.DONE)
    assert local.calls[1].system_audio is None and local.calls[1].mic_audio is not None
    mid = make_meeting(system_peak=-120.0, mic_peak=-120.0)  # nothing was heard at all
    job = queue.enqueue(mid)
    until(queue, repo, job, JS.DONE)
    assert len(local.calls) == 2  # no engine was started for it
    assert repo.get_meeting(mid).row.status == T.MeetingStatus.READY and repo.get_segments(mid) == []


# ----------------------------------------------------------------------------- needs_ok (D-1)


def test_ask_before_upload_makes_remote_jobs_wait_for_the_user(queue, repo, store, make_meeting, engines):
    local, remote = engines
    configure(store, **REMOTE_FIRST, **{"transcription.ask_before_upload": True})
    job = queue.enqueue(make_meeting())
    assert job.state == JS.NEEDS_OK and repo.get_meeting(job.meeting_id).row.status == T.MeetingStatus.NEEDS_OK
    for _ in range(3):
        queue.tick()
    assert state(repo, job) == JS.NEEDS_OK and remote.calls == []  # nothing is sent without the answer
    other = queue.enqueue(make_meeting(), engine="local")
    until(queue, repo, other, JS.DONE)  # a job that waits for an answer does not block the others

    approved = queue.approve_upload(job.id, True)
    assert approved.state == JS.QUEUED and approved.upload_ok
    done = until(queue, repo, job, JS.DONE)
    assert len(remote.calls) == 1 and done.engine == "remote"
    assert queue.approve_upload(job.id, True).state == JS.DONE  # answering twice changes nothing


def test_answer_no_continues_with_the_next_engine_or_fails_with_upload_declined(queue, repo, store, make_meeting, engines):
    local, remote = engines
    configure(store, **REMOTE_FIRST, **{"transcription.ask_before_upload": True})
    job = queue.enqueue(make_meeting())
    declined = queue.approve_upload(job.id, False)
    assert (declined.state, declined.engine, declined.engine_plan, declined.model, declined.upload_ok) == (JS.QUEUED, "local", ("local",), "small", False)
    until(queue, repo, job, JS.DONE)
    assert remote.calls == [] and len(local.calls) == 1

    configure(store, **{"transcription.default_engine": "remote", "transcription.fallback_order": ["remote"], "transcription.ask_before_upload": True})
    job = queue.enqueue(make_meeting())
    declined = queue.approve_upload(job.id, False)
    assert (declined.state, declined.reason) == (JS.FAILED, RC.UPLOAD_DECLINED)
    again = queue.retry_now(job.id)  # trying again asks again: no upload without a yes
    assert again.state == JS.QUEUED
    queue.tick()
    assert state(repo, job) == JS.NEEDS_OK and remote.calls == []


def test_without_the_accepted_notice_a_remote_job_needs_ok_instead_of_stalling_silently(queue, repo, store, make_meeting, engines):
    local, remote = engines
    configure(store, **REMOTE_FIRST, **{"transcription.upload_notice_accepted": False})
    job = queue.enqueue(make_meeting())
    assert job.state == JS.NEEDS_OK
    # the guard is checked again just before a worker starts: a queued remote job made before the setting changed
    configure(store, **REMOTE_FIRST)
    late = queue.enqueue(make_meeting())
    assert late.state == JS.QUEUED
    configure(store, **REMOTE_FIRST, **{"transcription.ask_before_upload": True})
    queue.tick()
    assert state(repo, late) == JS.NEEDS_OK and remote.calls == []


# ----------------------------------------------------------------------------- retries, fallback, failure


def test_retry_count_spacing_and_fallback_order(queue, repo, store, clock, make_meeting, engines):
    """TR-9 with the defaults: 3 tries, 30 minutes apart, then the next engine of the plan."""
    local, remote = engines
    for _ in range(3):
        remote.then_fail(RC.REMOTE_ERROR, "exit code 1")
    configure(store, **REMOTE_FIRST)
    mid = make_meeting()
    job = queue.enqueue(mid)

    j = until(queue, repo, job, JS.RETRY_WAIT)
    assert (j.attempt, j.reason, j.reason_detail, j.next_attempt_at) == (1, RC.REMOTE_ERROR, "exit code 1", "2026-12-25T08:30:00Z")
    assert repo.get_meeting(mid).row.status == T.MeetingStatus.RETRY_WAIT
    clock.advance(29.9)
    for _ in range(3):
        queue.tick()
    assert state(repo, job) == JS.RETRY_WAIT and len(remote.calls) == 1  # not a second too early
    clock.advance(0.2)
    queue.tick()
    assert repo.get_job(job.id).state in (JS.QUEUED, JS.RUNNING, JS.RETRY_WAIT)
    run_queue_until(queue, lambda: len(remote.calls) == 2 and repo.get_job(job.id).state == JS.RETRY_WAIT)
    j = repo.get_job(job.id)
    assert (j.attempt, j.next_attempt_at) == (2, "2026-12-25T09:00:06Z")
    clock.advance(30)
    run_queue_until(queue, lambda: len(remote.calls) == 3)

    j = until(queue, repo, job, JS.DONE)  # third failure: no tries left, the plan's next engine takes over
    assert len(remote.calls) == 3 and len(local.calls) == 1
    assert (j.engine, j.model, j.attempt, j.fallback_from) == ("local", "small", 1, "remote")
    fell = [e for e in queue.events if e.fell_back]
    assert len(fell) == 1 and fell[0].job.state == JS.QUEUED and fell[0].job.engine == "local" and fell[0].job.attempt == 0
    assert fell[0].job.reason == RC.REMOTE_ERROR  # why it fell back stays readable
    assert repo.get_meeting(mid).row.engine_used == "local"


def test_no_gpu_is_never_retried_sooner_than_15_minutes(queue, repo, store, clock, make_meeting, engines):
    _, remote = engines
    remote.then_fail(RC.NO_GPU, "no L4 free").then_fail(RC.REMOTE_TIMEOUT)
    configure(store, **REMOTE_FIRST, **{"transcription.retry_minutes": 5})
    job = queue.enqueue(make_meeting())
    j = until(queue, repo, job, JS.RETRY_WAIT)
    assert (j.reason, j.next_attempt_at) == (RC.NO_GPU, "2026-12-25T08:15:00Z")
    clock.advance(15)
    run_queue_until(queue, lambda: len(remote.calls) == 2 and repo.get_job(job.id).state == JS.RETRY_WAIT)
    assert repo.get_job(job.id).next_attempt_at == "2026-12-25T08:20:00Z"  # other reasons use the configured 5 minutes


@pytest.mark.parametrize("reason", [RC.CMD_MISSING, RC.LOCAL_MEMORY])
def test_non_retryable_reason_goes_straight_to_fallback(queue, repo, store, make_meeting, engines, reason):
    local, remote = engines
    first, second = (remote, local) if reason == RC.CMD_MISSING else (local, remote)
    first.then_fail(reason, "detail")
    order = ["remote", "local"] if first is remote else ["local", "remote"]
    configure(store, **{"transcription.default_engine": order[0], "transcription.fallback_order": order})
    job = queue.enqueue(make_meeting())
    j = until(queue, repo, job, JS.DONE)
    assert len(first.calls) == 1 and len(second.calls) == 1 and j.fallback_from == order[0] and j.engine == order[1]
    assert not any(e.job.state == JS.RETRY_WAIT for e in queue.events)


def test_nothing_left_means_failed_and_the_old_transcript_and_audio_stay(queue, repo, paths, store, make_meeting, engines):
    """TR-9 / TR-12: a failed redo leaves everything as it was."""
    local, _ = engines
    mid = make_meeting()
    first = queue.enqueue(mid)
    until(queue, repo, first, JS.DONE)
    repo.rename_speaker(mid, "S1", "Anna")
    transcript = repo.get_transcript_info(mid)
    audio = audio_fingerprint(paths, repo, mid)

    local.then_fail(RC.LOCAL_MEMORY, "not enough memory for large-v3")
    redo = queue.enqueue(mid, model="large-v3")
    j = until(queue, repo, redo, JS.FAILED)
    assert (j.reason, j.reason_detail, j.attempt) == (RC.LOCAL_MEMORY, "not enough memory for large-v3", 1)
    row = repo.get_meeting(mid).row
    assert row.status == T.MeetingStatus.READY and row.active_job.id == redo.id and row.active_job.state == JS.FAILED
    assert repo.get_transcript_info(mid) == transcript and repo.list_speakers(mid)[1].name == "Anna"
    assert audio_fingerprint(paths, repo, mid) == audio
    for _ in range(3):
        queue.tick()
    assert state(repo, redo) == JS.FAILED and len(local.calls) == 2  # nothing more happens without the user


def test_after_retries_wait_does_not_fall_back(queue, repo, store, clock, make_meeting, engines):
    local, remote = engines
    remote.then_fail(RC.NO_GPU).then_fail(RC.NO_GPU)
    configure(store, **REMOTE_FIRST, **{"transcription.after_retries": "wait", "transcription.max_attempts": 2})
    job = queue.enqueue(make_meeting())
    until(queue, repo, job, JS.RETRY_WAIT)
    clock.advance(31)
    j = until(queue, repo, job, JS.FAILED)
    assert (j.engine, j.reason, j.attempt) == ("remote", RC.NO_GPU, 2) and local.calls == [] and not any(e.fell_back for e in queue.events)


def test_crash_and_bad_result_are_reported_and_retried(queue, repo, store, clock, make_meeting, engines):
    local, _ = engines
    local.then_crash().then_bad_result()
    mid = make_meeting()
    job = queue.enqueue(mid)
    j = until(queue, repo, job, JS.RETRY_WAIT)
    assert j.reason == RC.LOCAL_ERROR and "exit code 1" in j.reason_detail and "scripted crash" in j.reason_detail
    clock.advance(31)
    run_queue_until(queue, lambda: len(local.calls) == 2 and repo.get_job(job.id).state == JS.RETRY_WAIT)
    j = repo.get_job(job.id)
    assert j.reason == RC.BAD_RESULT and "sorted" in j.reason_detail and j.attempt == 2
    assert repo.get_transcript_info(mid) is None  # a bad result is never stored
    clock.advance(31)
    assert until(queue, repo, job, JS.DONE).attempt == 3


def test_retry_now_and_use_local(queue, repo, store, clock, make_meeting, engines):
    local, remote = engines
    remote.then_fail(RC.NO_GPU).then_fail(RC.CMD_MISSING)
    configure(store, **{"transcription.default_engine": "remote", "transcription.fallback_order": ["remote"]})
    job = queue.enqueue(make_meeting())
    until(queue, repo, job, JS.RETRY_WAIT)
    j = queue.retry_now(job.id)  # from RETRY_WAIT
    assert (j.state, j.attempt, j.reason, j.next_attempt_at) == (JS.QUEUED, 0, None, None)
    until(queue, repo, job, JS.FAILED)  # cmd_missing, no other engine
    j = queue.retry_now(job.id)  # from FAILED
    assert (j.state, j.attempt, j.reason, j.engine) == (JS.QUEUED, 0, None, "remote")
    until(queue, repo, job, JS.DONE)
    assert queue.retry_now(job.id).state == JS.DONE  # not possible any more: unchanged

    for prepare in ("failed", "retry_wait", "queued", "needs_ok"):
        remote.calls.clear()
        remote.outcomes[:] = []
        if prepare == "failed":
            remote.outcomes.append({"kind": "error", "reason": "cmd_missing", "detail": ""})
        if prepare == "retry_wait":
            remote.outcomes.append({"kind": "error", "reason": "no_gpu", "detail": ""})
        configure(store, **{"transcription.default_engine": "remote", "transcription.fallback_order": ["remote"],
                            "transcription.ask_before_upload": prepare == "needs_ok"})
        mid = make_meeting(final=prepare != "queued")
        job = queue.enqueue(mid)
        if prepare in ("failed", "retry_wait"):
            until(queue, repo, job, JS(prepare))
        assert state(repo, job) == JS(prepare)
        j = queue.use_local(job.id)
        assert (j.state, j.engine, j.engine_plan, j.model, j.attempt, j.reason, j.upload_ok) == (JS.QUEUED, "local", ("local",), "small", 0, None, False)
    assert queue.use_local(job.id).state == JS.QUEUED


# ----------------------------------------------------------------------------- cancel


def test_cancel_from_every_active_state(queue, repo, paths, store, clock, make_meeting, engines):
    local, remote = engines
    # queued
    job = queue.enqueue(make_meeting(final=False))
    j = queue.cancel(job.id)
    assert (j.state, j.reason) == (JS.CANCELLED, RC.CANCELLED) and repo.get_meeting(j.meeting_id).row.active_job is None
    # needs_ok
    configure(store, **REMOTE_FIRST, **{"transcription.ask_before_upload": True})
    job = queue.enqueue(make_meeting())
    assert queue.cancel(job.id).state == JS.CANCELLED
    # retry_wait and failed
    configure(store, **{"transcription.default_engine": "remote", "transcription.fallback_order": ["remote"], "transcription.ask_before_upload": False})
    remote.then_fail(RC.NO_GPU)
    job = queue.enqueue(make_meeting())
    until(queue, repo, job, JS.RETRY_WAIT)
    assert queue.cancel(job.id).state == JS.CANCELLED
    remote.then_fail(RC.CMD_MISSING)
    job = queue.enqueue(make_meeting())
    until(queue, repo, job, JS.FAILED)
    assert queue.cancel(job.id).state == JS.CANCELLED
    clock.advance(120)
    for _ in range(3):
        queue.tick()
    assert len(remote.calls) == 2  # cancelled jobs never run again
    # done / cancelled: unchanged
    assert queue.cancel(job.id).state == JS.CANCELLED
    with pytest.raises(NotFound):
        queue.cancel(99999)


def test_cancel_a_running_job_ends_the_worker_and_keeps_the_previous_transcript(queue, repo, paths, store, make_meeting, engines):
    local, _ = engines
    mid = make_meeting()
    until(queue, repo, queue.enqueue(mid), JS.DONE)
    transcript = repo.get_transcript_info(mid)
    audio = audio_fingerprint(paths, repo, mid)
    local.then_slow(30)
    job = queue.enqueue(mid)
    until(queue, repo, job, JS.RUNNING)
    t = time.monotonic()
    assert queue.cancel(job.id).state == JS.CANCELLED
    run_queue_until(queue, lambda: not queue._running)
    assert time.monotonic() - t < 5
    assert repo.get_transcript_info(mid) == transcript and audio_fingerprint(paths, repo, mid) == audio
    assert not paths.job_dir(job.id).exists() and not worker.control_dir(paths, job.id).exists()
    nxt = queue.enqueue(make_meeting())  # the slot is free again
    until(queue, repo, nxt, JS.DONE)
    assert state(repo, job) == JS.CANCELLED and not any(e.transcript_saved and e.job.id == job.id for e in queue.events)


def test_enqueue_again_while_running_replaces_the_running_job(queue, repo, make_meeting, engines):
    local, _ = engines
    local.then_slow(30)
    mid = make_meeting()
    first = queue.enqueue(mid)
    until(queue, repo, first, JS.RUNNING)
    second = queue.enqueue(mid)
    assert state(repo, first) == JS.CANCELLED
    until(queue, repo, second, JS.DONE)
    assert len(local.calls) == 2 and repo.get_transcript_info(mid) is not None


def test_meeting_deleted_while_its_job_runs(queue, repo, paths, make_meeting, engines):
    local, _ = engines
    local.then_slow(30)
    mid = make_meeting()
    job = queue.enqueue(mid)
    until(queue, repo, job, JS.RUNNING)
    repo.delete_meeting(mid)
    run_queue_until(queue, lambda: not queue._running)
    with pytest.raises(NotFound):
        repo.get_job(job.id)
    assert not paths.job_dir(job.id).exists()
    other = queue.enqueue(make_meeting())
    until(queue, repo, other, JS.DONE)


# ----------------------------------------------------------------------------- privacy (TR-6)


def test_meeting_made_private_while_queued_never_reaches_the_remote_engine(queue, repo, store, make_meeting, engines):
    local, remote = engines
    configure(store, **REMOTE_FIRST)
    mid = make_meeting(final=False)
    job = queue.enqueue(mid)
    assert job.engine == "remote"
    repo.update_meeting(mid, is_private=True)  # the user ticks Private while the job waits
    j = repo.get_job(job.id)
    assert (j.engine, j.engine_plan, j.reason) == ("local", ("local",), RC.PRIVATE_LOCAL)
    import dataclasses

    from meetmerge.contracts.recorder import RecordingResult, StreamFile

    folder = Path(repo.get_meeting(mid).audio_dir)
    repo.set_audio_final(mid, RecordingResult(repo.get_meeting(mid).row.uid, folder, "2026-12-25T07:30:12Z", 16000, 1000,
                                              (StreamFile(T.StreamKind.SYSTEM, folder / "system.flac", 16000, -12.0, True),
                                               StreamFile(T.StreamKind.MIC, folder / "mic.flac", 16000, -20.0, True)), (), "user", is_final=True))
    done = until(queue, repo, job, JS.DONE)
    assert remote.calls == [] and len(local.calls) == 1 and local.calls[0].model == "small"
    assert done.engine == "local" and repo.get_meeting(mid).row.engine_used == "local"
    assert dataclasses.is_dataclass(done)


def test_private_guard_right_before_start_even_if_the_job_row_says_remote(queue, repo, store, make_meeting, engines):
    """The check is made again when a worker is about to start, not only at enqueue (8.3)."""
    local, remote = engines
    configure(store, **REMOTE_FIRST)
    mid = make_meeting(private=True)
    job = repo.create_job(NewJob(mid, ("remote", "local"), "large-v3", 3))  # a row written around the queue
    done = until(queue, repo, job, JS.DONE)
    assert remote.calls == [] and len(local.calls) == 1
    assert (done.engine, done.engine_plan, done.reason, done.model) == ("local", ("local",), RC.PRIVATE_LOCAL, "small")


def test_meeting_made_private_during_retry_wait_or_while_running_remote_goes_local_afterwards(queue, repo, store, clock, make_meeting, engines):
    local, remote = engines
    configure(store, **REMOTE_FIRST)
    remote.then_fail(RC.NO_GPU)
    mid = make_meeting()
    job = queue.enqueue(mid)
    until(queue, repo, job, JS.RETRY_WAIT)
    repo.update_meeting(mid, is_private=True)
    until(queue, repo, job, JS.DONE)
    assert len(remote.calls) == 1 and len(local.calls) == 1  # the only remote call was before it became private

    remote.calls.clear()
    local.calls.clear()
    remote.outcomes[:] = [{"kind": "slow", "seconds": 30}]
    mid = make_meeting()
    job = queue.enqueue(mid)
    until(queue, repo, job, JS.RUNNING)
    repo.update_meeting(mid, is_private=True)  # the running remote job is stopped, not left to finish
    done = until(queue, repo, job, JS.DONE)
    assert len(remote.calls) == 1 and len(local.calls) == 1
    assert done.engine == "local" and done.reason == RC.PRIVATE_LOCAL


def test_fallback_never_picks_a_remote_engine_for_a_private_meeting(queue, repo, store, make_meeting, engines):
    local, remote = engines
    configure(store, **{"transcription.default_engine": "local", "transcription.fallback_order": ["local", "remote"]})
    mid = make_meeting()
    job = repo.create_job(NewJob(mid, ("local", "remote"), "small", 1))
    repo.update_meeting(mid, is_private=True)
    repo.update_job(job.id, engine_plan=["local", "remote"])  # as if the plan had not been cleaned
    local.then_fail(RC.LOCAL_MEMORY)
    j = until(queue, repo, job, JS.FAILED)
    assert j.reason == RC.LOCAL_MEMORY and remote.calls == []


def test_worker_refuses_a_private_meeting_on_a_remote_engine(paths, repo, store, make_meeting, engines):
    """Second lock behind the queue: even a request file that asks for it is not obeyed."""
    from meetmerge.contracts.engines import TranscriptionRequest

    local, remote = engines
    ctl = worker.control_dir(paths, 77)
    folder = Path(repo.get_meeting(make_meeting(private=True)).audio_dir)
    req = TranscriptionRequest(77, "uid", folder / "system.flac", folder / "mic.flac", 1000, paths.job_dir(77), paths.models_dir, "large-v3", "auto", True, 0)
    worker.write_request(ctl, "remote", req, store.load(), meeting_private=True)
    assert worker.run_job(ctl, paths, lambda obj: None) == worker.EXIT_ENGINE_ERROR
    status = json.loads((ctl / worker.STATUS_NAME).read_text())
    assert status["ok"] is False and status["reason"] == "private_local" and remote.calls == []
    worker.write_request(ctl, "local", req, store.load(), meeting_private=True)
    assert worker.run_job(ctl, paths, lambda obj: None) == worker.EXIT_OK and len(local.calls) == 1


# ----------------------------------------------------------------------------- audio problems


def test_missing_audio_fails_at_once_without_retries(queue, repo, paths, store, make_meeting, engines):
    local, remote = engines
    configure(store, **REMOTE_FIRST)
    mid = make_meeting()
    folder = Path(repo.get_meeting(mid).audio_dir)
    (folder / "system.flac").unlink()
    (folder / "mic.flac").unlink()
    j = until(queue, repo, queue.enqueue(mid), JS.FAILED)
    assert j.reason == RC.AUDIO_MISSING and j.attempt == 0 and local.calls == [] and remote.calls == []

    mid = make_meeting()
    repo.delete_audio(mid)
    j = until(queue, repo, queue.enqueue(mid), JS.FAILED)
    assert j.reason == RC.AUDIO_MISSING and "deleted" in j.reason_detail


# ----------------------------------------------------------------------------- slots (hand-operated workers)


class ManualWorker:
    def __init__(self, ctl_dir: Path, engine_id: str) -> None:
        self.ctl_dir, self.engine_id = ctl_dir, engine_id
        self.code = None
        self.lines: list[dict] = []
        self.terminated = False

    def poll(self):
        return self.code

    def read_progress(self):
        lines, self.lines = self.lines, []
        return lines

    def stderr_tail(self):
        return "Traceback ...\nMemoryError" if self.code == 1 else ""

    def terminate(self):
        self.terminated = True
        if self.code is None:
            self.code = -9

    def finish_ok(self):
        engine, request, _settings, _private = worker.read_request(self.ctl_dir)
        out = Path(request.work_dir) / "out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.json").write_text(result_to_json(make_result(engine, request.model)), encoding="utf-8")
        self.code = 0

    def finish_error(self, reason: str, detail: str = ""):
        (self.ctl_dir / worker.STATUS_NAME).write_text(json.dumps({"ok": False, "reason": reason, "detail": detail}), encoding="utf-8")
        self.code = 3


@pytest.fixture
def manual(paths, repo, store, clock, engines):
    configure(store)
    started: list[ManualWorker] = []

    def start_worker(ctl_dir, engine_id, self_test):
        w = ManualWorker(ctl_dir, engine_id)
        started.append(w)
        return w

    q = JobQueue(paths, repo, store, clock=clock, start_worker=start_worker, remote_stop_grace_s=0.0)
    q.started = started  # type: ignore[attr-defined]
    q.events = []  # type: ignore[attr-defined]
    q.subscribe(q.events.append)  # type: ignore[attr-defined]
    return q


def test_only_one_remote_job_runs_at_a_time_and_local_has_its_own_slot(manual, repo, store, make_meeting):
    """TR-8."""
    q = manual
    configure(store, **REMOTE_FIRST)
    r1, r2, r3 = (q.enqueue(make_meeting()) for _ in range(3))
    l1, l2 = (q.enqueue(make_meeting(), engine="local") for _ in range(2))
    for _ in range(5):
        q.tick()
    states = lambda: [repo.get_job(j.id).state for j in (r1, r2, r3, l1, l2)]  # noqa: E731
    assert states() == [JS.RUNNING, JS.QUEUED, JS.QUEUED, JS.RUNNING, JS.QUEUED]  # one remote + one local, oldest first
    assert [w.engine_id for w in q.started] == ["remote", "local"]
    q.started[1].finish_ok()
    q.tick()
    assert states() == [JS.RUNNING, JS.QUEUED, JS.QUEUED, JS.DONE, JS.RUNNING]
    for _ in range(5):
        q.tick()
    assert sum(1 for w in q.started if w.engine_id == "remote") == 1  # the remote slot is still taken
    q.started[0].finish_ok()
    q.tick()
    assert states() == [JS.DONE, JS.RUNNING, JS.QUEUED, JS.DONE, JS.RUNNING]
    assert sum(1 for w in q.started if w.engine_id == "remote" and w.code is None) == 1


def test_waiting_jobs_do_not_hold_a_slot(manual, repo, store, clock, make_meeting):
    q = manual
    configure(store, **REMOTE_FIRST)
    a, b = q.enqueue(make_meeting()), q.enqueue(make_meeting())
    q.tick()
    q.started[0].finish_error("no_gpu", "gpu-job: could not get a L4")
    q.tick()
    assert state(repo, a) == JS.RETRY_WAIT and state(repo, b) == JS.RUNNING  # 'a' waits, 'b' goes on
    assert repo.get_job(a.id).reason_detail == "gpu-job: could not get a L4"
    q.started[1].finish_ok()
    clock.advance(31)
    q.tick()
    assert state(repo, b) == JS.DONE and state(repo, a) == JS.RUNNING and repo.get_job(a.id).attempt == 2


def test_cancelled_remote_worker_keeps_the_slot_until_it_is_really_gone(paths, repo, store, clock, engines, make_meeting):
    configure(store, **REMOTE_FIRST)
    started: list[ManualWorker] = []

    def start_worker(ctl_dir, engine_id, self_test):
        started.append(ManualWorker(ctl_dir, engine_id))
        return started[-1]

    q = JobQueue(paths, repo, store, clock=clock, start_worker=start_worker, remote_stop_grace_s=60.0)
    a, b = q.enqueue(make_meeting()), q.enqueue(make_meeting())
    q.tick()
    assert q.cancel(a.id).state == JS.CANCELLED
    assert (started[0].ctl_dir / worker.CANCEL_NAME).exists() and not started[0].terminated  # asked to stop, given time to switch the GPU off
    for _ in range(3):
        q.tick()
    assert state(repo, b) == JS.QUEUED and len(started) == 1  # never two remote commands at once
    started[0].finish_error("cancelled")
    q.tick()
    assert state(repo, b) == JS.RUNNING and len(started) == 2 and state(repo, a) == JS.CANCELLED
    q.shutdown(timeout_s=0)
    assert started[1].terminated


def test_local_jobs_are_not_started_while_recording(manual, repo, store, make_meeting):
    """Q-1: `transcription.defer_local_while_recording`."""
    q = manual
    configure(store, **{"transcription.fallback_order": ["local", "remote"]})
    q.set_recording_active(True)
    loc = q.enqueue(make_meeting())
    rem = q.enqueue(make_meeting(), engine="remote")
    for _ in range(3):
        q.tick()
    assert state(repo, loc) == JS.QUEUED and state(repo, rem) == JS.RUNNING  # a remote job costs no CPU and may run
    q.set_recording_active(False)
    q.tick()
    assert state(repo, loc) == JS.RUNNING
    q.set_recording_active(True)  # a job that already runs continues
    q.started[1].lines.append({"type": "progress", "stage": "transcribing", "fraction": 0.5})
    q.tick()
    assert repo.get_job(loc.id).progress == 0.5
    configure(store, **{"transcription.defer_local_while_recording": False})
    q.started[1].finish_ok()
    other = q.enqueue(make_meeting())
    q.tick()
    assert state(repo, loc) == JS.DONE and state(repo, other) == JS.RUNNING


def test_worker_crash_with_a_memory_error_is_local_memory(manual, repo, make_meeting):
    q = manual
    job = q.enqueue(make_meeting())
    q.tick()
    q.started[0].code = 1  # stderr_tail of ManualWorker then shows a MemoryError
    q.tick()
    j = repo.get_job(job.id)
    assert (j.state, j.reason) == (JS.FAILED, RC.LOCAL_MEMORY) and "exit code 1" in j.reason_detail


def test_remote_busy_is_shown_while_waiting_and_cleared_when_the_job_speaks(manual, repo, store, make_meeting):
    q = manual
    configure(store, **REMOTE_FIRST)
    job = q.enqueue(make_meeting())
    q.tick()
    q.started[0].lines.append({"type": "progress", "stage": "waiting_gpu", "message": "remote_busy"})
    q.tick()
    j = repo.get_job(job.id)
    assert (j.stage, j.progress, j.reason) == (T.JobStage.WAITING_GPU, None, RC.REMOTE_BUSY)
    q.started[0].lines.append({"type": "progress", "stage": "transcribing", "fraction": 0.25})
    q.tick()
    j = repo.get_job(job.id)
    assert (j.stage, j.progress, j.reason) == (T.JobStage.TRANSCRIBING, 0.25, None)
    q.started[0].lines.append({"type": "progress", "stage": "downloading"})
    q.tick()
    assert repo.get_job(job.id).stage == T.JobStage.DOWNLOADING and repo.get_job(job.id).progress is None


# ----------------------------------------------------------------------------- app closed


def test_jobs_found_running_at_start_go_back_to_queued_with_app_closed(paths, repo, store, clock, engines, make_meeting):
    """8.3 last row: the app was closed or crashed in the middle of a job."""
    local, _ = engines
    configure(store)
    dead = JobQueue(paths, repo, store, clock=clock, start_worker=lambda c, e, s: ManualWorker(c, e))
    job = dead.enqueue(make_meeting())
    dead.tick()
    assert repo.get_job(job.id).state == JS.RUNNING and repo.get_job(job.id).attempt == 1
    stale = paths.jobs_dir / "job_424242"
    stale.mkdir()
    del dead  # the process is gone; nothing was cleaned up

    q = JobQueue(paths, repo, store, clock=clock, poll_seconds=0.02)
    events: list[JobChanged] = []
    q.subscribe(events.append)
    q.start()
    try:
        deadline = time.monotonic() + 10
        while repo.get_job(job.id).state != JS.DONE and time.monotonic() < deadline:
            time.sleep(0.02)
        j = repo.get_job(job.id)
        assert j.state == JS.DONE and j.attempt == 1  # the interrupted try was not counted
        requeued = [e.job for e in events if e.job.id == job.id and e.job.state == JS.QUEUED]
        assert requeued and requeued[0].reason == RC.APP_CLOSED and requeued[0].attempt == 0
        assert not stale.exists() and len(local.calls) == 1
    finally:
        q.shutdown(timeout_s=1)


def test_shutdown_requeues_running_jobs_and_ends_their_workers(manual, repo, make_meeting):
    q = manual
    job = q.enqueue(make_meeting())
    q.tick()
    q.shutdown(timeout_s=0.2)
    j = repo.get_job(job.id)
    assert (j.state, j.reason, j.attempt) == (JS.QUEUED, RC.APP_CLOSED, 0)
    assert q.started[0].terminated and (q.started[0].ctl_dir / worker.CANCEL_NAME).exists()
    assert repo.get_meeting(j.meeting_id).row.status == T.MeetingStatus.QUEUED


def test_leftover_worker_process_is_ended_at_start(paths, repo, store, clock, engines, make_meeting):
    import subprocess
    import sys

    import psutil

    configure(store)
    mid = make_meeting()
    job = repo.create_job(NewJob(mid, ("local",), "small", 3))
    repo.update_job(job.id, state=JS.RUNNING, attempt=1)
    ctl = worker.control_dir(paths, job.id)
    ctl.mkdir(parents=True)
    # a process whose command line looks like one of our workers and that would run for a minute
    code = "import time, sys; time.sleep(60)"
    proc = subprocess.Popen([sys.executable, "-c", code, "meetmerge.transcription.worker"])
    try:
        (ctl / "worker.pid").write_text(json.dumps({"pid": proc.pid, "create_time": psutil.Process(proc.pid).create_time()}))
        q = JobQueue(paths, repo, store, clock=clock)
        q._recover_after_restart()
        proc.wait(timeout=10)
        assert proc.returncode is not None and repo.get_job(job.id).state == JS.QUEUED
        # a pid that now belongs to something else is left alone
        me = psutil.Process()
        repo.update_job(job.id, state=JS.RUNNING)
        (ctl / "worker.pid").write_text(json.dumps({"pid": me.pid, "create_time": me.create_time()}))
        q._recover_after_restart()
        assert me.is_running()
    finally:
        if proc.poll() is None:
            proc.kill()


# ----------------------------------------------------------------------------- the real thread, listeners, engine test


def test_create_job_queue_with_its_scheduler_thread(paths, repo, store, engines, make_meeting):
    import threading

    configure(store)
    q = create_job_queue(paths, repo, store)
    assert isinstance(q, JobQueue)
    seen: list[tuple[str, JobChanged]] = []
    unsubscribe = q.subscribe(lambda ev: seen.append((threading.current_thread().name, ev)))
    q._poll_seconds = 0.02
    q.start()
    q.start()  # twice is harmless
    try:
        mid = make_meeting()
        job = q.enqueue(mid)
        deadline = time.monotonic() + 10
        while not any(ev.transcript_saved for _, ev in seen) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert repo.get_job(job.id).state == JS.DONE
        assert {name for name, _ in seen} == {"job-queue"}  # listeners are called on the scheduler thread
        unsubscribe()
        n = len(seen)
        q.enqueue(mid)
        time.sleep(0.3)
        assert len(seen) == n
    finally:
        q.shutdown(timeout_s=2)
    assert q._thread is None


def test_a_failing_listener_does_not_stop_the_queue(queue, repo, make_meeting):
    def bad(ev):
        raise RuntimeError("listener bug")

    queue.subscribe(bad)
    job = queue.enqueue(make_meeting())
    assert until(queue, repo, job, JS.DONE).state == JS.DONE


def test_test_engine_runs_the_engine_self_test(queue, paths, engines):
    local, remote = engines
    steps: list[str] = []
    result = queue.test_engine("local", steps.append)
    assert result.ok and result.code == "local_ok" and steps == ["load", "run"]
    steps.clear()
    remote.test_result = T.TestResult(False, "remote_no_gpu", "no L4 free", (T.TestStep("send", False, "no L4 free"),), 1.5)
    result = queue.test_engine("remote", steps.append)
    assert (result.ok, result.code, result.detail, result.seconds) == (False, "remote_no_gpu", "no L4 free", 1.5)
    assert result.steps == (T.TestStep("send", False, "no L4 free"),) and steps == ["send", "run"]
    assert queue.test_engine("telepathy").code == "telepathy_other"
    assert list(paths.jobs_dir.iterdir()) == []  # the test's working folders are removed
    assert queue.test_engine("local").ok  # on_step is optional
