"""A recording that cannot be stored or converted at once: the user is told, the app tries again, and can record meanwhile."""
from __future__ import annotations

import dataclasses

from meetmerge.app import services as mod
from meetmerge.app.services import MeetingFinalized
from meetmerge.contracts.recorder import RecorderErrorCode, RecorderProblem, RecorderState, StateChanged
from meetmerge.contracts.storage import StorageError
from meetmerge.contracts.types import AudioState, MeetingStatus


def told(env) -> list:
    events: list = []
    env.services.subscribe(events.append)
    return events


def test_a_failed_conversion_is_told_once_and_tried_again(env, monkeypatch):
    events = told(env)
    env.audio.fail_finalize = True
    env.services.start_meeting()
    mid = env.services.stop_meeting()
    env.services.wait_background(5)
    env.services.retry_saving()  # too early
    assert env.services.wait_background(5) and env.repo.get_meeting(mid).row.status == MeetingStatus.SAVING
    monkeypatch.setattr(mod.time, "monotonic", lambda base=mod.time.monotonic: base() + 100_000)
    env.services.retry_saving()
    env.services.wait_background(5)
    env.audio.fail_finalize = False
    monkeypatch.setattr(mod.time, "monotonic", lambda base=mod.time.monotonic: base() + 200_000)
    env.services.retry_saving()
    env.services.wait_background(5)
    assert env.repo.get_meeting(mid).row.status == MeetingStatus.QUEUED
    assert [e.ok for e in events if isinstance(e, MeetingFinalized)] == [False, True]


def test_a_busy_database_at_the_end_does_not_block_the_next_recording(env, monkeypatch):
    events = told(env)
    mid = env.services.start_meeting()
    normal = env.repo.finish_recording

    def busy(*a):
        raise StorageError("busy")

    monkeypatch.setattr(env.repo, "finish_recording", busy)
    env.recorder.finish("max_hours")
    assert env.services.current_meeting_id() is None and [e.ok for e in events] == [False]
    monkeypatch.setattr(env.repo, "finish_recording", normal)
    second = env.services.start_meeting()
    env.services.retry_saving()
    assert env.services.current_meeting_id() == second and env.repo.get_meeting(mid).row.status != MeetingStatus.RECORDING
    env.services.stop_meeting()
    env.services.wait_background(5)


def test_a_dead_recorder_without_result_frees_the_app(env):
    env.services.start_meeting()
    env.recorder._state = RecorderState.IDLE
    env.recorder.emit(RecorderProblem(RecorderErrorCode.PROCESS_DIED, "x", fatal=True))
    env.recorder.emit(StateChanged(RecorderState.IDLE, None))
    assert env.services.current_meeting_id() is None and not env.services.is_recording()


def test_a_recovery_that_fails_now_is_not_called_lost(env):
    uid = "20261225-143000-e55050"
    mid = env.repo.create_meeting(uid, "Full disk", "2026-12-25T09:30:00Z")
    folder = env.paths.meeting_audio_dir(uid)
    folder.mkdir(parents=True)
    env.audio.interrupted = [folder]

    def recover(_f):
        raise OSError("no space")

    env.services._audio_ops = dataclasses.replace(env.services.audio_ops, recover_folder=recover)
    env.services.startup()
    assert env.repo.get_meeting(mid).row.audio_state != AudioState.MISSING
    assert [f.uid for f in env.services.last_startup.failures] == [uid]
