"""SP-5: a line moves to another speaker, two speakers become one. And the retention sweep leaves the recycle bin alone."""
from __future__ import annotations

import pytest

from meetmerge.contracts.storage import NotFound
from storage_helpers import sample_result
from test_recycle_bin import meeting


def lines(repo, mid):
    return [(s.speaker_key, s.speaker_name) for s in repo.get_segments(mid)]


def test_lines_get_another_or_a_new_speaker(repo, paths):
    mid = meeting(repo, paths)
    segs, people = repo.get_segments(mid), {s.key: s for s in repo.list_speakers(mid)}
    repo.set_lines_speaker(mid, [segs[0].id], people["S2"].id)
    assert [k for k, _ in lines(repo, mid)] == ["S2", "me", "S2", "S1"]
    new = repo.set_lines_speaker(mid, [segs[2].id, segs[3].id], None)
    assert (new.key, new.name) == ("S3", "Speaker 3") and [k for k, _ in lines(repo, mid)] == ["S2", "me", "S3", "S3"]
    other = meeting(repo, paths, "20260102-100000-bbbbbb", "Other")
    with pytest.raises(NotFound):
        repo.set_lines_speaker(mid, [segs[0].id], repo.list_speakers(other)[0].id)
    repo.set_lines_speaker(mid, [repo.get_segments(other)[0].id], new.id)  # a line of another meeting is left alone
    assert lines(repo, other)[0][0] == "S1"


def test_two_speakers_become_one(repo, paths):
    mid = meeting(repo, paths)
    people = {s.key: s for s in repo.list_speakers(mid)}
    repo.rename_speaker(mid, "S1", "Sara")
    repo.merge_speakers(mid, people["S2"].id, people["S1"].id)
    assert [n for _, n in lines(repo, mid)] == ["Sara", "Me", "Sara", "Sara"] and [s.key for s in repo.list_speakers(mid)] == ["me", "S1"]
    assert repo.search("delivery")  # the text is still found
    with pytest.raises(NotFound):
        repo.merge_speakers(mid, people["S2"].id, people["S1"].id)
    repo.save_transcript(mid, None, sample_result(), "Me")


def test_retention_does_not_touch_the_recycle_bin(repo, paths):
    mid = meeting(repo, paths)
    with repo._write() as c:
        c.execute("UPDATE meetings SET rec_state = 'done', audio_state = 'final' WHERE id = ?", (mid,))
    assert [r.id for r in repo.meetings_for_retention(30)] == [mid]
    repo.bin_meeting(mid)
    assert repo.meetings_for_retention(30) == []
