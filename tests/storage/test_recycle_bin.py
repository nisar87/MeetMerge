"""The recycle bin (ST-9) on the real repository: gone for every reader, back with one call, removed after 30 days."""
from __future__ import annotations

import pytest

from meetmerge.contracts.storage import BIN_DAYS, MeetingFilter, NewJob, NotFound, StorageError
from meetmerge.contracts.types import JobState
from meetmerge.storage.repository import BIN_PREFIX, VOICE_HINTS_PREFIX
from storage_helpers import sample_result


def meeting(repo, paths, uid="20260101-100000-aaaaaa", title="Budget"):
    mid = repo.create_meeting(uid, title, "2026-01-01T10:00:00Z")
    repo.mark_audio_missing(mid)
    folder = paths.meeting_audio_dir(uid)
    folder.mkdir(parents=True)
    (folder / "system.flac").write_bytes(b"sound")
    repo.save_transcript(mid, None, sample_result(), "Me")
    repo.add_summary(mid, "zebra summary", author="Claude", source="mcp")
    repo.update_meeting(mid, notes="zebra note", tags=["money"])
    return mid


def age(repo, uid, when):
    repo.set_state(BIN_PREFIX + uid, when)


def test_in_the_bin_it_is_gone_for_every_reader_and_comes_back_whole(repo, paths):
    mid = meeting(repo, paths)
    job = repo.create_job(NewJob(mid, ("local",), "small", 3))
    before, lines = repo.get_meeting(mid), repo.get_segments(mid)
    repo.bin_meeting(mid)
    assert repo.list_meetings() == [] and repo.count_meetings() == 0 and repo.stats().meeting_count == 0
    assert repo.list_meetings(MeetingFilter(text="zebra")) == [] and repo.search("zebra") == [] and repo.list_tags() == []
    assert repo.list_jobs(active_only=False) == [] and repo.get_job(job.id).state == JobState.CANCELLED
    with pytest.raises(NotFound):
        repo.get_meeting(mid)
    assert [b.row.title for b in repo.list_bin()] == ["Budget"]
    assert (paths.meeting_audio_dir(before.row.uid) / "system.flac").read_bytes() == b"sound"
    repo.restore_meeting(mid)
    after = repo.get_meeting(mid)
    assert (after.notes, after.row.tags, after.row.summary_count, after.speakers) == (before.notes, before.row.tags, 1, before.speakers)
    assert repo.get_segments(mid) == lines and repo.search("zebra") and repo.list_bin() == []


def test_only_old_ones_are_removed_for_good(repo, paths):
    old, new = meeting(repo, paths), meeting(repo, paths, "20260102-100000-bbbbbb", "New")
    normal = meeting(repo, paths, "20260103-100000-cccccc", "Normal")
    repo.bin_meeting(old)
    repo.bin_meeting(new)
    assert repo.purge_bin() == 0
    repo.set_state(VOICE_HINTS_PREFIX + "20260101-100000-aaaaaa", "{}")
    age(repo, "20260101-100000-aaaaaa", "2026-01-02T00:00:00Z")
    assert repo.purge_bin(BIN_DAYS) == 1
    assert repo.get_state(VOICE_HINTS_PREFIX + "20260101-100000-aaaaaa") is None
    assert [b.row.id for b in repo.list_bin()] == [new] and [m.id for m in repo.list_meetings()] == [normal]
    assert not paths.meeting_audio_dir("20260101-100000-aaaaaa").exists()
    assert paths.meeting_audio_dir("20260103-100000-cccccc").exists()


def test_a_new_meeting_with_the_id_of_a_removed_one_is_not_in_the_bin(repo, paths):
    mid = meeting(repo, paths)
    repo.bin_meeting(mid)
    # A version without a bin removes the row and leaves the mark behind.
    with repo._write() as c:
        c.execute("DELETE FROM meetings WHERE id = ?", (mid,))
    again = meeting(repo, paths, "20260105-100000-dddddd", "Later")
    assert again == mid  # SQLite gives the id again
    age(repo, "20260101-100000-aaaaaa", "2026-01-02T00:00:00Z")
    assert [m.title for m in repo.list_meetings()] == ["Later"] and repo.purge_bin() == 0


def test_a_running_recording_cannot_go_into_the_bin(repo):
    mid = repo.create_meeting("20260101-100000-aaaaaa", "Now", "2026-01-01T10:00:00Z")
    with pytest.raises(StorageError):
        repo.bin_meeting(mid)
    assert len(repo.list_meetings()) == 1


def test_a_meeting_binned_while_it_is_saved_still_keeps_its_audio(repo, paths):
    mid = meeting(repo, paths)
    with repo._write() as c:
        c.execute("UPDATE meetings SET rec_state = 'saving' WHERE id = ?", (mid,))
    repo.bin_meeting(mid)
    assert [m.id for m in repo.unfinished_recordings()] == [mid]  # the next start finishes it
    assert repo.get_meeting_by_uid("20260101-100000-aaaaaa").id == mid  # and does not make a second meeting
