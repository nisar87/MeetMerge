"""A result without speakers never replaces one with speakers; a job whose end cannot be stored is not forgotten."""
from __future__ import annotations

import dataclasses
import io

import pytest

from meetmerge.contracts import types as T
from meetmerge.contracts.storage import MEETING_LANGUAGE_KEY, StorageError
from meetmerge.transcription import job_script
from meetmerge.transcription.queue import JobQueue
from test_queue import configure, engines, queue, until  # noqa: F401 - fixtures


def failed_separation(result):
    return dataclasses.replace(result, diarized=False, speakers=("me", "others"), stats={"diarization_error": "no model"},
                               segments=tuple(dataclasses.replace(s, speaker="others" if s.speaker != "me" else "me") for s in result.segments))


def test_a_result_without_speakers_does_not_replace_a_better_one(queue, repo, store, make_meeting, engines):  # noqa: F811
    configure(store, **{"transcription.max_attempts": 1})
    mid = make_meeting()
    job = queue.enqueue(mid)
    until(queue, repo, job, T.JobState.DONE)
    before = repo.get_transcript_info(mid)
    result = T.TranscriptResult(1, "local", "small", "en", 9000, True, tuple(
        T.Segment(s.start_ms, s.end_ms, s.speaker_key, s.stream, s.text) for s in repo.get_segments(mid)), ("me", "S1"), {})
    again = repo.update_job(queue.enqueue(mid).id, state=T.JobState.RUNNING, attempt=1)
    queue._save(again, failed_separation(result), store.load())
    assert before.diarized and repo.get_transcript_info(mid).id == before.id
    assert repo.get_job(again.id).state == T.JobState.FAILED and not repo.get_meeting(mid).unseparated
    repo.save_transcript(mid, None, failed_separation(result), "Me")
    assert repo.get_meeting(mid).unseparated


def test_the_end_of_a_job_is_stored_when_the_database_is_free_again(queue, repo, make_meeting, engines, monkeypatch):  # noqa: F811
    job, normal, calls = queue.enqueue(make_meeting()), JobQueue._finish, []

    def busy(self, *a):
        calls.append(1)
        if len(calls) < 3:
            raise StorageError("busy")
        return normal(self, *a)

    monkeypatch.setattr(JobQueue, "_finish", busy)
    assert until(queue, repo, job, T.JobState.DONE).state == T.JobState.DONE and len(calls) == 3 and not queue._running


def test_the_language_of_one_meeting_is_used_for_it_only(queue, repo, store, make_meeting, engines):  # noqa: F811
    local, _remote = engines
    first, second = make_meeting(), make_meeting()
    repo.set_state(MEETING_LANGUAGE_KEY.format(uid=repo.get_meeting(first).row.uid), "ur")
    for mid in (first, second):
        until(queue, repo, queue.enqueue(mid), T.JobState.DONE)
    assert [c.language for c in local.calls] == ["ur", "auto"]


def test_a_cut_off_download_is_not_kept(tmp_path, monkeypatch):
    class Answer(io.BytesIO):
        headers = {"Content-Length": "1000"}

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: Answer(b"x" * 400))
    with pytest.raises(job_script.JobError):
        job_script._download("https://example.org/model.onnx", str(tmp_path / "model.onnx"))
    assert list(tmp_path.iterdir()) == []
