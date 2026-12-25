"""AppServices without Qt (ARCHITECTURE section 12, owner D row)."""
from __future__ import annotations

import dataclasses

import os
from pathlib import Path

import pytest

import mr_fakes as fk
from meetmerge.app.services import DataFolderBusy, DataFolderError, MeetingFinalized, MeetingStored
from meetmerge.contracts.connector import ConnectorError
from meetmerge.contracts.recorder import RecorderError, RecorderErrorCode, RecorderState
from meetmerge.contracts.types import AudioState, JobStage, JobState, MeetingStatus


def test_services_module_has_no_qt():
    import subprocess
    import sys

    code = "import sys, meetmerge.app.services; print(any(m.startswith('PySide6') for m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_start_creates_row_then_starts_recorder(env):
    mid = env.services.start_meeting(is_private=True)
    row = env.repo.get_meeting(mid).row
    assert row.status == MeetingStatus.RECORDING and row.is_private
    assert row.title.startswith("Meeting, ")
    assert env.services.current_meeting_id() == mid
    req = env.recorder.requests[0]
    assert req.meeting_uid == row.uid and req.folder == env.paths.meeting_audio_dir(row.uid)
    assert req.disk_stop_bytes == 500 * 1024 * 1024 and req.warn_system_silence and not req.warn_mic_silence
    assert env.queue.recording_active is True
    env.services.stop_meeting()


def test_start_passes_settings_to_the_recorder(env):
    s = env.store.load()
    s.recording.mic_device_id, s.recording.silence_warn_seconds, s.recording.warn_mic_silence = "in-2", 90, True
    env.services.save_settings(s)
    env.services.start_meeting("Client call")
    req = env.recorder.requests[0]
    assert (req.mic_device_id, req.silence_warn_seconds, req.warn_mic_silence) == ("in-2", 90, True)
    mid = env.services.stop_meeting()
    assert env.repo.get_meeting(mid).row.title == "Client call"


def test_stop_stores_finalizes_and_queues_a_job(env):
    events = []
    env.services.subscribe(events.append)
    mid = env.services.start_meeting()
    assert env.services.stop_meeting() == mid
    assert env.services.wait_background(5)
    row = env.repo.get_meeting(mid).row
    assert row.duration_ms == 52_000 and row.audio_state == AudioState.FINAL
    assert row.status == MeetingStatus.QUEUED and row.active_job.engine == "local"
    assert env.queue.enqueued == [(mid, None, None)]
    assert env.audio.finalized == [env.paths.meeting_audio_dir(row.uid)]
    assert env.services.current_meeting_id() is None and env.queue.recording_active is False
    assert [type(e) for e in events] == [MeetingStored, MeetingFinalized]
    assert events[0].by_user and events[0].meeting_id == mid and events[1].ok
    # the recorder also sent RecordingStopped for the same recording: it was stored only once
    assert len(env.repo.meetings) == 1 and len(env.repo.jobs) == 1


def test_stop_without_recording_raises(env):
    with pytest.raises(RecorderError) as e:
        env.services.stop_meeting()
    assert e.value.code == RecorderErrorCode.NOT_RECORDING


def test_second_start_is_refused(env):
    env.services.start_meeting()
    with pytest.raises(RecorderError) as e:
        env.services.start_meeting()
    assert e.value.code == RecorderErrorCode.ALREADY_RECORDING
    assert len(env.repo.meetings) == 1
    env.services.stop_meeting()


def test_start_failure_removes_the_row(env):
    env.recorder.fail_start = RecorderError(RecorderErrorCode.NO_OUTPUT_DEVICE, "no loopback device")
    with pytest.raises(RecorderError):
        env.services.start_meeting()
    assert env.repo.meetings == {}
    assert env.services.current_meeting_id() is None
    assert env.queue.recording_active is None and env.queue.enqueued == []
    env.recorder.fail_start = None
    assert env.services.start_meeting() > 0  # and a later start works
    env.services.stop_meeting()


def test_no_auto_transcribe_leaves_meeting_untranscribed(env):
    s = env.store.load()
    s.transcription.auto_transcribe = False
    env.services.save_settings(s)
    env.services.start_meeting()
    mid = env.services.stop_meeting()
    env.services.wait_background(5)
    assert env.queue.enqueued == []
    assert env.repo.get_meeting(mid).row.status == MeetingStatus.NOT_TRANSCRIBED


def test_recording_that_stops_by_itself_is_stored(env):
    """Disk full: the recorder ends the recording; nobody called stop_meeting."""
    events = []
    env.services.subscribe(events.append)
    mid = env.services.start_meeting()
    env.recorder.finish("disk_full")
    env.services.wait_background(5)
    row = env.repo.get_meeting(mid).row
    assert row.status == MeetingStatus.QUEUED
    assert env.repo.meetings[mid]["stop_reason"] == "disk_full"
    assert env.services.current_meeting_id() is None
    assert events[0].stop_reason == "disk_full" and not events[0].by_user


def test_finalize_failure_keeps_the_meeting_and_the_journal(env):
    env.audio.fail_finalize = True
    env.services.start_meeting()
    mid = env.services.stop_meeting()
    env.services.wait_background(5)
    assert env.repo.get_meeting(mid).row.status == MeetingStatus.SAVING
    assert env.queue.enqueued == []
    # the next start tries the conversion again
    env.audio.fail_finalize = False
    env.services.startup()
    assert env.repo.get_meeting(mid).row.status == MeetingStatus.QUEUED


def test_pause_resume_and_private_during_recording(env):
    mid = env.services.start_meeting()
    env.services.pause()
    assert env.recorder.state() == RecorderState.PAUSED
    env.services.resume()
    env.services.set_current_private(True)
    assert env.repo.get_meeting(mid).row.is_private
    env.services.stop_meeting()


# ---- start-up


def test_startup_recovers_an_interrupted_recording(env):
    """The app was killed mid-recording: the row says 'recording', the folder has a journal (REC-5)."""
    uid = "20261225-143000-a1b2c3"
    mid = env.repo.create_meeting(uid, "Meeting, 25 Dec 2026, 14:30", "2026-12-25T09:30:00Z")
    folder = env.paths.meeting_audio_dir(uid)
    env.audio.interrupted = [folder]
    env.audio.recover_results[uid] = fk.make_result(uid, folder, 600_000, stop_reason="recovered", recovered=True)
    assert env.services.startup() == [mid]
    row = env.repo.get_meeting(mid).row
    assert row.was_recovered and row.duration_ms == 600_000 and row.audio_state == AudioState.FINAL
    assert row.status == MeetingStatus.QUEUED and env.queue.enqueued == [(mid, None, None)]
    assert env.queue.started and env.storage.retention_runs == 1 and env.connector.templates_installed == 1
    assert env.services.last_startup.failures == []


def test_startup_recovers_a_folder_without_a_row(env):
    uid = "20261224-160500-ffffff"
    folder = env.paths.meeting_audio_dir(uid)
    env.audio.interrupted = [folder]
    env.audio.recover_results[uid] = fk.make_result(uid, folder, 30_000, stop_reason="recovered", recovered=True)
    ids = env.services.startup()
    assert len(ids) == 1
    row = env.repo.get_meeting(ids[0]).row
    assert row.uid == uid and row.title.startswith("Meeting, ") and row.was_recovered


def test_startup_marks_unusable_recording_and_reports_it(env):
    uid = "20261225-143000-bad000"
    mid = env.repo.create_meeting(uid, "Lost", "2026-12-25T09:30:00Z")
    env.audio.interrupted = [env.paths.meeting_audio_dir(uid)]
    env.audio.recover_results[uid] = None
    assert env.services.startup() == []
    row = env.repo.get_meeting(mid).row
    assert row.audio_state == AudioState.MISSING and row.status == MeetingStatus.NOT_TRANSCRIBED
    failure = env.services.last_startup.failures[0]
    assert failure.uid == uid and failure.started_at == "2026-12-25T09:30:00Z"


def test_startup_row_recording_without_any_folder(env):
    mid = env.repo.create_meeting("20261225-120000-000000", "No folder", "2026-12-25T07:00:00Z")
    assert env.services.startup() == []
    assert env.repo.get_meeting(mid).row.audio_state == AudioState.MISSING


def test_startup_finishes_a_pending_conversion(env):
    uid = "20261225-101010-cccccc"
    mid = env.repo.create_meeting(uid, "Half saved", "2026-12-25T05:10:10Z")
    env.repo.finish_recording(mid, fk.make_result(uid, env.paths.meeting_audio_dir(uid)))
    assert env.repo.get_meeting(mid).row.status == MeetingStatus.SAVING
    assert env.services.startup() == []  # not a recovery, only an unfinished conversion
    assert env.repo.get_meeting(mid).row.status == MeetingStatus.QUEUED


def test_startup_starts_web_connector_only_when_enabled(env):
    env.services.startup()
    assert not env.connector.handle.running
    s = env.store.load()
    s.mcp.http.enabled = True
    env.store.save(s)
    env.services.startup()
    assert env.connector.handle.running and env.secrets.values  # a token was made


# ---- data folder (D-10)


def test_data_folder_change_refused_while_recording(env, mr_home):
    env.services.start_meeting()
    with pytest.raises(DataFolderBusy):
        env.services.change_data_folder(mr_home / "new", True, None)
    assert env.storage.moves == [] and not env.services.restart_needed
    env.services.stop_meeting()


def test_data_folder_change_refused_while_a_job_runs(env, mr_home):
    mid = fk.add_meeting(env.repo, "Weekly")
    job = env.queue.enqueue(mid)
    env.queue.run(job.id, JobStage.TRANSCRIBING, 0.4)
    with pytest.raises(DataFolderBusy):
        env.services.change_data_folder(mr_home / "new", True, None)
    with pytest.raises(DataFolderBusy):
        env.services.change_data_folder(mr_home / "new", False, None)
    assert env.storage.moves == [] and env.storage.empties == []
    # a job that only waits does not block the change
    env.repo.update_job(job.id, state=JobState.QUEUED)
    env.services.change_data_folder(mr_home / "new", True, None)
    assert env.storage.moves == [(env.paths.home, mr_home / "new")]


def test_data_folder_move_and_start_empty(env, mr_home):
    progress = []
    env.services.change_data_folder(mr_home / "moved", True, lambda a, b: progress.append((a, b)))
    assert env.storage.moves == [(env.paths.home, mr_home / "moved")] and progress == [(1, 2), (2, 2)]
    assert env.services.restart_needed and env.queue.shut_down
    env.services.change_data_folder(mr_home / "empty", False, None)
    assert env.storage.empties == [mr_home / "empty"]


def test_data_folder_with_existing_data_is_used_as_it_is(env, mr_home):
    other = mr_home / "other"
    other.mkdir()
    (other / "meetings.db").write_bytes(b"x")
    assert env.services.folder_has_data(other)
    env.services.change_data_folder(other, True, None)
    assert env.storage.moves == [] and env.storage.empties == [] and env.services.restart_needed
    assert os.environ["MEETMERGE_HOME"]  # so the real pointer file was not written


def test_data_folder_move_failure_keeps_everything(env, mr_home):
    env.storage.fail_move = True
    with pytest.raises(DataFolderError) as e:
        env.services.change_data_folder(mr_home / "x", True, None)
    assert e.value.code == "move_fail" and e.value.info["old_path"] == str(env.paths.home)
    assert not env.services.restart_needed and env.queue.started  # the queue runs again


def test_data_folder_not_writable(env, mr_home):
    blocker = mr_home / "file.txt"
    blocker.write_text("x")
    with pytest.raises(DataFolderError) as e:
        env.services.check_new_folder(blocker / "sub", True)
    assert e.value.code == "no_write"


# ---- settings side effects


def test_save_settings_applies_autostart_and_web_connector(env):
    s = env.store.load()
    s.general.start_with_windows = True
    s.mcp.http.enabled = True
    assert env.services.save_settings(s) is None
    assert env.run_key.values == {"MeetMerge": "test-command"}
    assert env.connector.handle.running and env.connector.handle.starts == 1
    s = env.store.load()
    s.mcp.http.port = 9000
    env.services.save_settings(s)
    assert env.connector.handle.starts == 2 and env.connector.handle.stops == 1  # restarted for the new port
    s = env.store.load()
    s.general.user_name = "Alex"
    env.services.save_settings(s)
    assert env.connector.handle.starts == 2  # untouched by an unrelated change
    assert env.services.settings().general.user_name == "Alex"
    s = env.store.load()
    s.general.start_with_windows = False
    s.mcp.http.enabled = False
    env.services.save_settings(s)
    assert env.run_key.values == {} and not env.connector.handle.running


def test_web_connector_start_error_is_reported(env):
    env.connector.handle.fail = ConnectorError("port_used", "8765")
    s = env.store.load()
    s.mcp.http.enabled = True
    assert env.services.save_settings(s) == "port_used"


def test_new_token_restarts_running_connector(env):
    s = env.store.load()
    s.mcp.http.enabled = True
    env.services.save_settings(s)
    first = env.connector.ensure_http_token()
    assert env.services.new_http_token() != first
    assert env.connector.handle.starts == 2


def test_disk_check(env):
    free, low = env.services.check_disk_before_start()
    assert free > 0 and low is False
    s = env.store.load()
    s.storage.disk_warn_gb = 100_000.0
    env.store.save(s)
    assert env.services.check_disk_before_start()[1] is True


def test_shutdown_saves_a_running_recording(env):
    mid = env.services.start_meeting()
    env.services.shutdown()
    row = env.repo.get_meeting(mid).row
    assert row.audio_state == AudioState.FINAL and row.status == MeetingStatus.QUEUED  # the job runs at the next start
    assert env.recorder.closed and env.queue.shut_down


def test_startup_waits_for_a_recorder_that_is_still_finishing(env, monkeypatch):
    from meetmerge.app import services as mod
    from meetmerge.contracts.recorder import RecorderError, RecorderErrorCode

    monkeypatch.setattr(mod, "LATE_RECOVERY_POLL_SECONDS", 0.01)
    uid = "20261225-143000-a11fe0"
    mid = env.repo.create_meeting(uid, "Still finishing", "2026-12-25T09:30:00Z")
    folder = env.paths.meeting_audio_dir(uid)
    folder.mkdir(parents=True)
    calls = []

    def recover(f):
        calls.append(f)
        if len(calls) < 4:
            raise RecorderError(RecorderErrorCode.ALREADY_RECORDING)
        return fk.make_result(uid, folder, 60_000)

    env.services._audio_ops = dataclasses.replace(env.services.audio_ops, recover_folder=recover)
    env.services.startup()
    assert env.services.wait_background(5)
    row = env.repo.get_meeting(mid).row
    assert len(calls) == 4 and row.audio_state == AudioState.FINAL and row.duration_ms == 60_000


def test_startup_keeps_the_row_when_recovery_fails(env, monkeypatch):
    uid = "20261225-143000-e44040"
    mid = env.repo.create_meeting(uid, "Locked file", "2026-12-25T09:30:00Z")
    env.paths.meeting_audio_dir(uid).mkdir(parents=True)

    def recover(f):
        raise PermissionError("locked")

    env.services._audio_ops = dataclasses.replace(env.services.audio_ops, recover_folder=recover)
    env.services.startup()
    assert env.repo.get_meeting(mid).row.audio_state != AudioState.MISSING  # the next start tries again
    assert env.services.last_startup.failures[0].uid == uid


def test_no_recording_can_start_while_the_data_folder_moves(env, mr_home):
    from meetmerge.contracts.recorder import RecorderError

    refused = []

    def progress(done, total):
        try:
            env.services.start_meeting()
        except RecorderError:
            refused.append(1)

    real = env.services.storage_ops.move_home

    def move(old, new, on_progress):
        progress(0, 1)
        return real(old, new, on_progress)

    env.services._storage_ops = dataclasses.replace(env.services.storage_ops, move_home=move)
    env.services.change_data_folder(mr_home / "new", True, None)
    assert refused and env.services.restart_needed
    with pytest.raises(RecorderError):
        env.services.start_meeting()  # until the restart
