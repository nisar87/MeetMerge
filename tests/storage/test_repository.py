"""SqliteRepository: every method of the Repository contract (owner B)."""
from __future__ import annotations

import dataclasses
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from storage_helpers import recording_result, sample_result  # tests/storage/conftest.py
from meetmerge.contracts import types as T
from meetmerge.contracts.storage import SCHEMA_VERSION, MeetingFilter, NewJob, NotFound, Repository, StorageError
from meetmerge.storage import open_repository
from meetmerge.storage.repository import SqliteRepository, fts_query, normalize_tags

JS = T.JobState


# ------------------------------------------------------------------ opening


def test_open_creates_database_with_schema_and_wal(paths):
    assert not paths.db_file.exists()
    repo = open_repository(paths)
    assert isinstance(repo, SqliteRepository)
    db = sqlite3.connect(paths.db_file)
    assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    db.close()
    repo.close()
    again = open_repository(paths)  # opening an existing database changes nothing
    assert again.list_meetings() == []
    again.close()


def test_every_contract_method_exists(repo):
    wanted = [n for n in dir(Repository) if not n.startswith("_")]
    assert len(wanted) > 30
    for name in wanted:
        assert callable(getattr(repo, name)), name


def test_database_of_a_newer_app_is_refused(paths):
    open_repository(paths).close()
    db = sqlite3.connect(paths.db_file)
    db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    db.close()
    with pytest.raises(StorageError, match="newer version"):
        open_repository(paths)


def test_closed_repository_raises_storage_error(paths):
    repo = open_repository(paths)
    repo.close()
    with pytest.raises(StorageError):
        repo.list_meetings()


# ------------------------------------------------------------------ meetings and status


def test_meeting_life_cycle_and_status(repo, paths):
    uid = "20261225-073012-a1b2c3"
    mid = repo.create_meeting(uid, "Budget review", "2026-12-25T07:30:12Z", consent_given=True)
    row = repo.get_meeting_by_uid(uid)
    assert row.id == mid and row.status == T.MeetingStatus.RECORDING and row.audio_state == T.AudioState.JOURNAL
    assert row.consent_given and not row.is_private and not row.has_transcript and row.active_job is None
    assert [m.id for m in repo.unfinished_recordings()] == [mid]
    with pytest.raises(StorageError):
        repo.create_meeting(uid, "again", "2026-12-25T07:30:12Z")

    events = (T.MeetingEvent(1200, "device_changed", T.StreamKind.MIC, {"old": "A", "new": "B"}), T.MeetingEvent(300, "paused"))
    repo.finish_recording(mid, recording_result(paths, uid, final=False, duration_ms=2000, events=events, recovered=True))
    d = repo.get_meeting(mid)
    assert d.row.status == T.MeetingStatus.SAVING and d.row.duration_ms == 2000 and d.row.was_recovered
    assert [e.kind for e in d.events] == ["paused", "device_changed"]  # by time
    assert d.events[1].stream == T.StreamKind.MIC and d.events[1].detail == {"old": "A", "new": "B"}
    assert Path(d.audio_dir) == paths.meeting_audio_dir(uid)
    assert [m.id for m in repo.unfinished_recordings()] == [mid]
    repo.finish_recording(mid, recording_result(paths, uid, final=False, duration_ms=2000, events=events))  # twice is safe
    assert len(repo.get_meeting(mid).events) == 2

    repo.set_audio_final(mid, recording_result(paths, uid, final=True, duration_ms=2000))
    row = repo.get_meeting(mid).row
    assert row.status == T.MeetingStatus.NOT_TRANSCRIBED and row.audio_state == T.AudioState.FINAL
    assert repo.unfinished_recordings() == []
    assert repo.stats().audio_bytes > 0 and repo.stats().meeting_count == 1
    assert repo.stream_peaks(mid) == (-12.0, -20.0)

    assert repo.get_meeting_by_uid("nope") is None
    with pytest.raises(NotFound):
        repo.get_meeting(999)
    with pytest.raises(NotFound):
        repo.finish_recording(999, recording_result(paths, uid))


def test_mark_audio_missing(repo):
    mid = repo.create_meeting("20261225-080000-000001", "Lost", "2026-12-25T08:00:00Z")
    repo.mark_audio_missing(mid)
    row = repo.get_meeting(mid).row
    assert row.audio_state == T.AudioState.MISSING and row.status == T.MeetingStatus.NOT_TRANSCRIBED


def test_stream_without_device_is_stored_as_silent(repo, paths):

    uid = "20261225-080000-000002"
    mid = repo.create_meeting(uid, "No mic", "2026-12-25T08:00:00Z")
    r = recording_result(paths, uid)
    r = dataclasses.replace(r, streams=(r.streams[0], dataclasses.replace(r.streams[1], had_device=False, peak_db=-3.0)))
    repo.finish_recording(mid, r)
    assert repo.stream_peaks(mid) == (-12.0, -120.0)


def test_status_follows_newest_job_and_transcript(repo, make_meeting):
    mid = make_meeting()
    status = lambda: repo.get_meeting(mid).row.status  # noqa: E731
    job = repo.create_job(NewJob(mid, ("remote", "local"), "large-v3", 3))
    assert status() == T.MeetingStatus.QUEUED and repo.get_meeting(mid).row.active_job.id == job.id
    for state, expected in ((JS.NEEDS_OK, "needs_ok"), (JS.RUNNING, "running"), (JS.RETRY_WAIT, "retry_wait"), (JS.FAILED, "failed"),
                            (JS.CANCELLED, "not_transcribed")):
        repo.update_job(job.id, state=state)
        assert status() == expected
    assert repo.get_meeting(mid).row.active_job is None  # cancelled is not active
    repo.save_transcript(mid, job.id, sample_result(), "Me")
    row = repo.get_meeting(mid).row
    assert row.status == T.MeetingStatus.READY and row.has_transcript and row.engine_used == "local" and row.model_used == "small"
    redo = repo.create_job(NewJob(mid, ("remote",), "large-v3", 3))
    row = repo.get_meeting(mid).row
    assert row.status == T.MeetingStatus.READY and row.active_job.id == redo.id  # a redo under way keeps the meeting readable


def test_list_filters_order_and_count(repo, make_meeting):
    a = make_meeting("Alpha planning", started_at="2026-12-01T09:00:00Z")
    b = make_meeting("Beta review", started_at="2026-12-10T09:00:00Z", private=True)
    c = make_meeting("Gamma retro", started_at="2026-12-20T18:30:00Z")
    repo.update_meeting(a, tags=["client", "Q4"])
    repo.update_meeting(c, tags=["client"], notes="remember the invoice")
    repo.save_transcript(b, None, sample_result(), "Me")
    assert [m.id for m in repo.list_meetings()] == [c, b, a]  # newest first
    assert repo.count_meetings() == 3
    assert [m.id for m in repo.list_meetings(MeetingFilter(include_private=False))] == [c, a]
    assert repo.count_meetings(MeetingFilter(include_private=False)) == 2
    assert [m.id for m in repo.list_meetings(MeetingFilter(tag="CLIENT"))] == [c, a]
    assert [m.id for m in repo.list_meetings(MeetingFilter(tag="q4"))] == [a]
    assert repo.list_meetings(MeetingFilter(tag="cli")) == []  # whole tags only
    assert [m.id for m in repo.list_meetings(MeetingFilter(date_from="2026-12-10"))] == [c, b]
    assert [m.id for m in repo.list_meetings(MeetingFilter(date_to="2026-12-10"))] == [b, a]  # the end day is included
    assert [m.id for m in repo.list_meetings(MeetingFilter(date_from="2026-12-02", date_to="2026-12-19T00:00:00Z"))] == [b]
    assert [m.id for m in repo.list_meetings(MeetingFilter(statuses=(T.MeetingStatus.READY,)))] == [b]
    assert repo.count_meetings(MeetingFilter(statuses=(T.MeetingStatus.NOT_TRANSCRIBED,))) == 2
    assert [m.id for m in repo.list_meetings(MeetingFilter(text="delivery"))] == [b]  # transcript text
    assert [m.id for m in repo.list_meetings(MeetingFilter(text="invoice"))] == [c]  # notes
    assert [m.id for m in repo.list_meetings(MeetingFilter(text="alph"))] == [a]  # title, prefix
    assert repo.list_meetings(MeetingFilter(text="delivery", include_private=False)) == []
    assert repo.count_meetings(MeetingFilter(text="delivery")) == 1
    assert repo.list_meetings(MeetingFilter(text="!!!")) == []
    assert [m.id for m in repo.list_meetings(MeetingFilter(limit=1, offset=1))] == [b]
    assert repo.list_tags() == ["client", "Q4"]


def test_update_meeting(repo, make_meeting):
    mid = make_meeting("Old title")
    row = repo.update_meeting(mid, title="  New title ", tags=["big client", "x", "X"], notes="n", is_private=True, consent_given=True)
    assert row.title == "New title" and row.tags == ("big-client", "x") and row.is_private and row.consent_given
    assert repo.get_meeting(mid).notes == "n"
    row = repo.update_meeting(mid, notes="other")  # None leaves the rest
    assert row.title == "New title" and row.tags == ("big-client", "x") and row.is_private
    assert repo.update_meeting(mid, tags=[]).tags == ()
    with pytest.raises(StorageError):
        repo.update_meeting(mid, title="   ")
    with pytest.raises(NotFound):
        repo.update_meeting(12345, title="x")
    assert normalize_tags(["a b", "", "c", "C"]) == "a-b c"


def test_making_a_meeting_private_moves_waiting_remote_jobs_to_local(repo, make_meeting):
    """TR-6: in the same transaction as the privacy flag."""
    for state in (JS.QUEUED, JS.NEEDS_OK, JS.RETRY_WAIT):
        mid = make_meeting()
        job = repo.create_job(NewJob(mid, ("remote", "local"), "large-v3", 3, initial_state=JS.NEEDS_OK if state == JS.NEEDS_OK else JS.QUEUED))
        if state == JS.RETRY_WAIT:
            repo.update_job(job.id, state=JS.RETRY_WAIT, attempt=2, next_attempt_at="2026-12-25T09:00:00Z", reason=T.ReasonCode.NO_GPU, upload_ok=True)
        active = repo.update_meeting(mid, is_private=True).active_job
        assert active.engine == "local" and active.engine_plan == ("local",) and active.state == JS.QUEUED
        assert active.reason == T.ReasonCode.PRIVATE_LOCAL and active.attempt == 0 and not active.upload_ok and active.next_attempt_at is None
    # a local job with a remote fallback loses the fallback; a running remote job is left to the queue
    mid = make_meeting()
    job = repo.create_job(NewJob(mid, ("local", "remote"), "small", 3))
    assert repo.update_meeting(mid, is_private=True).active_job.engine_plan == ("local",)
    mid = make_meeting()
    job = repo.create_job(NewJob(mid, ("remote",), "large-v3", 3))
    repo.update_job(job.id, state=JS.RUNNING)
    assert repo.update_meeting(mid, is_private=True).active_job.engine == "remote"


def test_delete_meeting_removes_rows_search_entries_audio_and_job_folders(repo, paths, make_meeting):
    mid = make_meeting("Doomed")
    keep = make_meeting("Kept")
    uid = repo.get_meeting(mid).row.uid
    repo.save_transcript(mid, None, sample_result(), "Me")
    repo.save_transcript(keep, None, sample_result(), "Me")
    repo.add_summary(mid, "Decision: increase the budget", author="Claude", source="mcp")
    repo.add_events(mid, [T.MeetingEvent(1, "paused")])
    job = repo.create_job(NewJob(mid, ("local",), "small", 3))
    paths.job_dir(job.id).mkdir(parents=True)
    (paths.job_dir(job.id) / "system.flac").write_bytes(b"x")
    ctl = paths.jobs_dir / f"job_{job.id}.ctl"
    ctl.mkdir()
    assert paths.meeting_audio_dir(uid).exists()

    repo.delete_meeting(mid)
    with pytest.raises(NotFound):
        repo.get_meeting(mid)
    db = sqlite3.connect(paths.db_file)
    for table, n in (("meetings", 1), ("transcripts", 1), ("speakers", 3), ("segments", 4), ("summaries", 0), ("jobs", 0), ("meeting_events", 0)):
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == n, table
    assert db.execute("SELECT count(*) FROM summaries_fts WHERE summaries_fts MATCH 'budget'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM meetings_fts WHERE meetings_fts MATCH 'doomed'").fetchone()[0] == 0
    db.close()
    assert [h.meeting_id for h in repo.search("delivery")] == [keep]
    assert not paths.meeting_audio_dir(uid).exists() and not paths.job_dir(job.id).exists() and not ctl.exists()
    assert paths.meeting_audio_dir(repo.get_meeting(keep).row.uid).exists()
    with pytest.raises(NotFound):
        repo.delete_meeting(mid)


def test_delete_meeting_refused_while_recording(repo, paths):
    mid = repo.create_meeting("20261225-090000-00000a", "Live", "2026-12-25T09:00:00Z")
    with pytest.raises(StorageError, match="recorded"):
        repo.delete_meeting(mid)
    with pytest.raises(StorageError, match="recorded"):
        repo.delete_audio(mid)
    assert repo.get_meeting(mid).row.status == T.MeetingStatus.RECORDING


def test_delete_audio_only_keeps_transcript_and_summaries(repo, paths, make_meeting):
    """D-5."""
    mid = make_meeting()
    folder = paths.meeting_audio_dir(repo.get_meeting(mid).row.uid)
    (folder / "manifest.json").write_text("{}")
    repo.save_transcript(mid, None, sample_result(), "Me")
    repo.add_summary(mid, "A summary", author="Claude", source="mcp")
    job = repo.create_job(NewJob(mid, ("local",), "small", 3))
    repo.update_job(job.id, state=JS.RUNNING)
    with pytest.raises(StorageError, match="running"):
        repo.delete_audio(mid)
    assert (folder / "system.flac").exists()
    repo.update_job(job.id, state=JS.FAILED)
    paths.job_dir(job.id).mkdir(parents=True)
    (paths.job_dir(job.id) / "mic.flac").write_bytes(b"copy")

    repo.delete_audio(mid)
    assert not (folder / "system.flac").exists() and not (folder / "mic.flac").exists()
    assert (folder / "manifest.json").exists()  # only the audio goes
    assert not paths.job_dir(job.id).exists()  # a job folder can hold a copy of the audio
    row = repo.get_meeting(mid).row
    assert row.audio_state == T.AudioState.DELETED and row.has_transcript and row.summary_count == 1
    assert len(repo.get_segments(mid)) == 4 and len(repo.list_summaries(mid)) == 1
    assert repo.stats().audio_bytes == 0
    repo.delete_audio(mid)  # again: nothing left to do, no error


# ------------------------------------------------------------------ transcript


def test_save_transcript_and_read_segments(repo, make_meeting):
    mid = make_meeting()
    assert repo.get_transcript_info(mid) is None and repo.get_segments(mid) == [] and repo.list_speakers(mid) == []
    tid = repo.save_transcript(mid, None, sample_result(), "Alex")
    info = repo.get_transcript_info(mid)
    assert (info.id, info.engine, info.model, info.language, info.diarized, info.segment_count) == (tid, "local", "small", "en", True, 4)
    assert [(s.key, s.name) for s in repo.list_speakers(mid)] == [("me", "Alex"), ("S1", "Speaker 1"), ("S2", "Speaker 2")]
    segs = repo.get_segments(mid)
    assert [s.idx for s in segs] == [0, 1, 2, 3] and [s.speaker_key for s in segs] == ["S1", "me", "S2", "S1"]
    assert segs[0].stream == T.StreamKind.SYSTEM and segs[1].stream == T.StreamKind.MIC and segs[1].speaker_name == "Alex"
    assert segs[0].words == () and not segs[0].is_edited  # words only when asked for
    words = repo.get_segments(mid, with_words=True)[0].words
    assert words == (T.Word(0, 500, "Good", 0.9), T.Word(500, 1200, "morning", None))
    assert [s.idx for s in repo.get_segments(mid, start_ms=2000, end_ms=5500)] == [1, 2]
    assert [s.idx for s in repo.get_segments(mid, speaker="s1")] == [0, 3]
    assert [s.idx for s in repo.get_segments(mid, speaker="speaker 2")] == [2]
    assert [s.idx for s in repo.get_segments(mid, speaker="ALEX")] == [1]
    assert repo.get_segments(mid, speaker="nobody") == []
    assert [s.idx for s in repo.get_segments(mid, limit=2, offset=1)] == [1, 2]
    assert repo.get_meeting(mid).language == "en" and len(repo.get_meeting(mid).speakers) == 3
    with pytest.raises(NotFound):
        repo.get_segments(999)
    with pytest.raises(NotFound):
        repo.save_transcript(999, None, sample_result(), "Me")


def test_others_speaker_name_and_empty_transcript(repo, make_meeting):
    mid = make_meeting()
    r = T.TranscriptResult(1, "local", "small", None, 1000, False, (T.Segment(0, 10, "others", T.StreamKind.SYSTEM, "hi"),), ("others",))
    repo.save_transcript(mid, None, r, "Me")
    assert [(s.key, s.name) for s in repo.list_speakers(mid)] == [("others", "Others")]
    repo.save_transcript(mid, None, T.TranscriptResult(1, "local", "small", None, 1000, False, (), ()), "Me")
    assert repo.get_segments(mid) == [] and repo.get_meeting(mid).row.status == T.MeetingStatus.READY


def test_retranscribe_replaces_in_one_transaction_and_failure_keeps_the_old_one(repo, paths, make_meeting):
    """TR-12 / D-4."""
    mid = make_meeting()
    first = repo.save_transcript(mid, None, sample_result(), "Me")
    repo.rename_speaker(mid, "S1", "Anna")
    bad = T.TranscriptResult(1, "remote", "large-v3", "en", 9000, False,
                             (T.Segment(0, 10, "others", T.StreamKind.SYSTEM, "fine"), T.Segment(20, 30, "others", "not-a-stream", "boom")), ("others",))
    with pytest.raises(ValueError):
        repo.save_transcript(mid, None, bad, "Me")
    assert repo.get_transcript_info(mid).id == first and len(repo.get_segments(mid)) == 4  # nothing changed
    assert repo.list_speakers(mid)[1].name == "Anna"

    second = repo.save_transcript(mid, 7, sample_result("remote", "large-v3", " exactly"), "Me")
    assert second != first
    info = repo.get_transcript_info(mid)
    assert info.id == second and info.engine == "remote" and info.model == "large-v3"
    assert repo.list_speakers(mid)[1].name == "Speaker 1"  # D-4: names start again
    db = sqlite3.connect(paths.db_file)
    assert db.execute("SELECT count(*) FROM transcripts").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM segments").fetchone()[0] == 4
    assert db.execute("SELECT count(*) FROM speakers").fetchone()[0] == 3
    assert db.execute("SELECT count(*) FROM segments_fts WHERE segments_fts MATCH 'delivery'").fetchone()[0] == 1  # no stale index rows
    db.close()


def test_update_segment_text_keeps_original_and_updates_search(repo, make_meeting):
    mid = make_meeting()
    repo.save_transcript(mid, None, sample_result(), "Me")
    seg = repo.get_segments(mid)[2]
    repo.update_segment_text(seg.id, "The delivery date is the fifth of April")
    after = repo.get_segments(mid)[2]
    assert after.text == "The delivery date is the fifth of April" and after.is_edited
    assert repo.search("March") == [] and len(repo.search("April")) == 1
    repo.update_segment_text(seg.id, "Second correction")
    repo.update_segment_text(seg.id, seg.text)  # back to what the engine wrote
    assert not repo.get_segments(mid)[2].is_edited and len(repo.search("March")) == 1
    with pytest.raises(NotFound):
        repo.update_segment_text(99999, "x")


def test_rename_speaker(repo, make_meeting):
    mid = make_meeting()
    with pytest.raises(NotFound):
        repo.rename_speaker(mid, "S1", "Anna")  # no transcript yet
    repo.save_transcript(mid, None, sample_result(), "Me")
    sp = repo.rename_speaker(mid, "s1", "  Anna   Lee ")
    assert (sp.key, sp.name) == ("S1", "Anna Lee")
    assert [s.speaker_name for s in repo.get_segments(mid)] == ["Anna Lee", "Me", "Speaker 2", "Anna Lee"]  # all of that speaker's lines
    assert repo.rename_speaker(mid, "anna lee", "Bob").key == "S1"  # by current display name
    assert repo.rename_speaker(mid, "me", "Alex").name == "Alex"
    with pytest.raises(NotFound):
        repo.rename_speaker(mid, "S9", "X")
    with pytest.raises(StorageError):
        repo.rename_speaker(mid, "S1", "  ")


# ------------------------------------------------------------------ summaries and templates


def test_summaries(repo, make_meeting):
    mid = make_meeting()
    repo.save_template("default", "Standard", "The usual", "## Overview")
    s1 = repo.add_summary(mid, "## Overview\nBudget approved [0:05]", author="Claude", source="mcp", template_slug="default")
    s2 = repo.add_summary(mid, "Second", author="gpt-5", source="api", template_slug="gone")
    assert (s1.template_slug, s1.template_name, s1.author, s1.source) == ("default", "Standard", "Claude", "mcp")
    assert s2.template_name is None and s1.created_at.endswith("Z")
    assert [s.id for s in repo.list_summaries(mid)] == [s1.id, s2.id]
    assert repo.get_meeting(mid).row.summary_count == 2
    repo.delete_summary(s1.id)
    assert [s.id for s in repo.list_summaries(mid)] == [s2.id] and repo.search("approved") == []
    with pytest.raises(NotFound):
        repo.delete_summary(s1.id)
    with pytest.raises(NotFound):
        repo.add_summary(999, "x", author="", source="mcp")
    with pytest.raises(NotFound):
        repo.list_summaries(999)
    with pytest.raises(StorageError):
        repo.add_summary(mid, "x", author="", source="telepathy")
    with pytest.raises(StorageError):
        repo.add_summary(mid, "   ", author="", source="mcp")


def test_templates(repo):
    assert repo.list_templates() == []
    d = repo.save_template("default", "Standard", "The usual", "ORIGINAL BODY")
    assert d.is_builtin and d.is_default  # slug 'default' is the built-in one; the first template is the default
    c = repo.save_template("client-req", "Client requirements", "", "Body A")
    assert not c.is_builtin and not c.is_default
    c = repo.save_template("client-req", "Client requirements", "desc", "Body B", is_default=True)  # update by slug
    assert c.is_default and c.body == "Body B" and c.description == "desc"
    assert [t.slug for t in repo.list_templates() if t.is_default] == ["client-req"]  # only one default
    assert repo.get_template("default").is_default is False
    with pytest.raises(StorageError, match="default"):
        repo.delete_template("client-req")
    with pytest.raises(StorageError, match="comes with the app"):
        repo.delete_template("default")
    repo.save_template("default", "Standard", "The usual", "EDITED BY USER", is_default=True)
    repo.delete_template("client-req")
    assert [t.slug for t in repo.list_templates()] == ["default"]
    with pytest.raises(NotFound):
        repo.get_template("client-req")
    with pytest.raises(NotFound):
        repo.delete_template("client-req")
    for bad in ("Bad Slug", "", "ünï"):
        with pytest.raises(StorageError):
            repo.save_template(bad, "n", "", "b")
    with pytest.raises(StorageError):
        repo.save_template("ok", " ", "", "b")
    with pytest.raises(StorageError):
        repo.save_template("ok", "n", "", " ")

    repo.reset_builtin_templates()
    t = repo.get_template("default")
    assert t.body == "ORIGINAL BODY" and t.is_builtin and t.is_default
    extra = repo.save_template("stand-up", "Stand-up", "", "v1", is_builtin=True)  # explicit built-in (extra argument)
    assert extra.is_builtin
    repo.save_template("stand-up", "Stand-up", "", "user edit")
    repo.reset_builtin_templates()
    assert repo.get_template("stand-up").body == "v1"


def test_an_updated_builtin_template_becomes_the_new_original(repo):
    repo.save_template("default", "Summary", "", "v1", is_default=True)
    repo.save_template("default", "Summary", "", "v2", is_default=True, is_builtin=True)
    repo.save_template("default", "Summary", "", "user edit", is_default=True)
    repo.reset_builtin_templates()
    assert repo.get_template("default").body == "v2"


def test_the_number_of_echo_lines_comes_with_the_meeting(repo, make_meeting):
    mid = make_meeting()
    assert repo.get_meeting(mid).echo_lines == 0
    repo.save_transcript(mid, None, dataclasses.replace(sample_result(), stats={"echo_lines": 4}), "Me")
    assert repo.get_meeting(mid).echo_lines == 4


# ------------------------------------------------------------------ search


def test_full_text_search(repo, make_meeting):
    a = make_meeting("Budget review")
    b = make_meeting("Secret talk", private=True)
    repo.save_transcript(a, None, sample_result(), "Me")
    repo.save_transcript(b, None, sample_result(extra_text=" for the Zanzibar project"), "Me")
    repo.add_summary(a, "Action: Anna sends the Zanzibar contract", author="Claude", source="mcp")
    repo.update_meeting(a, notes="call the supplier", tags=["finance"])

    hits = repo.search("delivery date")
    assert {h.meeting_id for h in hits} == {a, b} and all(h.kind == "segment" for h in hits)
    h = next(x for x in hits if x.meeting_id == a)
    assert h.start_ms == 3000 and "[[delivery]]" in h.snippet and "[[date]]" in h.snippet and h.meeting_title == "Budget review"
    assert h.ref_id == repo.get_segments(a)[2].id
    assert [x.meeting_id for x in repo.search("delivery date", include_private=False)] == [a]
    kinds = {(x.kind, x.meeting_id) for x in repo.search("zanzibar")}
    assert kinds == {("summary", a), ("segment", b)}
    assert {(x.kind, x.meeting_id) for x in repo.search("zanzibar", include_private=False)} == {("summary", a)}
    assert [(x.kind, x.ref_id) for x in repo.search("supplier")] == [("meeting", a)]  # notes
    assert [(x.kind) for x in repo.search("finance")] == ["meeting"]  # tags
    assert [(x.kind) for x in repo.search("budget rev")] == ["meeting"]  # title; last word is a prefix
    assert len(repo.search("deliv")) == 2  # prefix on the last word
    assert repo.search("deliv date") == []  # only the LAST word is a prefix
    assert repo.search("delivery elephant") == []  # every word must match
    assert len(repo.search("cafe")) == 2  # diacritics are ignored
    assert len(repo.search("delivery", limit=1)) == 1
    for nasty in ('"', '" OR 1=1 --', "delivery AND", "(", "*", "NEAR(", "a:b", "'; DROP TABLE meetings; --", "", "   "):
        repo.search(nasty)  # plain text is never read as query syntax: no error
    assert fts_query('say "hello" wor') == '"say" "hello" "wor"*'
    assert repo.count_meetings() == 2


# ------------------------------------------------------------------ jobs


def test_jobs(repo, make_meeting):
    mid = make_meeting()
    j1 = repo.create_job(NewJob(mid, ("remote", "local"), "large-v3", 3, initial_state=JS.NEEDS_OK))
    assert (j1.state, j1.engine, j1.model, j1.engine_plan, j1.attempt, j1.max_attempts) == (JS.NEEDS_OK, "remote", "large-v3", ("remote", "local"), 0, 3)
    assert j1.stage is None and j1.progress is None and j1.reason is None and not j1.upload_ok and j1.fallback_from is None
    j2 = repo.create_job(NewJob(mid, ("local",), "small", 2))
    old = repo.get_job(j1.id)
    assert old.state == JS.CANCELLED and old.reason == T.ReasonCode.CANCELLED  # one active job per meeting
    assert [j.id for j in repo.list_jobs()] == [j2.id] and [j.id for j in repo.list_jobs(active_only=False)] == [j1.id, j2.id]

    j = repo.update_job(j2.id, state=JS.RUNNING, stage=T.JobStage.TRANSCRIBING, progress=0.4, attempt=1)
    assert (j.state, j.stage, j.progress, j.attempt) == (JS.RUNNING, T.JobStage.TRANSCRIBING, 0.4, 1)
    assert repo.update_job(j2.id, progress=0.6).progress == 0.6 and repo.update_job(j2.id, progress=7).progress == 1.0
    j = repo.update_job(j2.id, stage=T.JobStage.DIARIZING)
    assert j.stage == T.JobStage.DIARIZING and j.progress is None  # new stage, percentage unknown
    j = repo.update_job(j2.id, state=JS.RETRY_WAIT, next_attempt_at="2026-12-25T09:00:00Z", reason=T.ReasonCode.NO_GPU, reason_detail="none free")
    assert j.stage is None and j.progress is None and j.next_attempt_at == "2026-12-25T09:00:00Z"
    assert (j.reason, j.reason_detail) == (T.ReasonCode.NO_GPU, "none free")
    j = repo.update_job(j2.id, state=JS.QUEUED, engine="remote", model="large-v3", fallback_from="local", upload_ok=True, engine_plan=["remote"])
    assert j.next_attempt_at is None and (j.engine, j.model, j.fallback_from, j.upload_ok, j.engine_plan) == ("remote", "large-v3", "local", True, ("remote",))
    assert j.reason == T.ReasonCode.NO_GPU  # kept until cleared
    j = repo.update_job(j2.id, clear_reason=True)
    assert j.reason is None and j.reason_detail == ""
    assert repo.update_job(j2.id, reason=T.ReasonCode.BAD_RESULT).reason_detail == ""
    with pytest.raises(NotFound):
        repo.get_job(999)
    with pytest.raises(NotFound):
        repo.update_job(999, state=JS.DONE)
    with pytest.raises(NotFound):
        repo.create_job(NewJob(999, ("local",), "small", 3))
    with pytest.raises(StorageError):
        repo.create_job(NewJob(mid, (), "small", 3))
    with pytest.raises(StorageError):
        repo.create_job(NewJob(mid, ("local",), "small", 3, initial_state=JS.RUNNING))


def test_state_events_and_data_version(repo, paths, make_meeting):
    assert repo.get_state("k") is None
    repo.set_state("k", "v1")
    repo.set_state("k", "v2")
    assert repo.get_state("k") == "v2"
    mid = make_meeting()
    repo.add_events(mid, [T.MeetingEvent(5, "gap_filled", T.StreamKind.SYSTEM, {"ms": 1500})])
    assert repo.get_meeting(mid).events[-1].kind == "gap_filled"
    with pytest.raises(NotFound):
        repo.add_events(999, [])

    v = repo.data_version()
    assert repo.data_version() == v  # reading changes nothing
    repo.set_state("k", "v3")
    v2 = repo.data_version()
    assert v2 != v  # our own write
    other = sqlite3.connect(paths.db_file)  # stands for another process
    other.execute("UPDATE app_state SET value = 'x' WHERE key = 'k'")
    other.commit()
    other.close()
    assert repo.data_version() != v2 and repo.get_state("k") == "x"
    st = repo.stats()
    assert st.db_bytes > 0 and st.free_bytes > 0 and st.meeting_count == 1


# ------------------------------------------------------------------ speed and concurrency


def test_list_of_1000_meetings_is_fast(repo, paths):
    """Q-4: the list opens in under 1 second with 1,000 meetings."""
    db = sqlite3.connect(paths.db_file)
    now = T.utc_now_iso()
    db.execute("BEGIN")
    for i in range(1000):
        day, hour = 1 + i % 28, i % 24
        db.execute("INSERT INTO meetings (id, uid, title, started_at, duration_ms, tags, rec_state, audio_state, created_at, updated_at)"
                   " VALUES (?, ?, ?, ?, 3600000, 'client weekly', 'done', 'final', ?, ?)",
                   (i + 1, f"2026{1 + i % 12:02d}{day:02d}-{hour:02d}0000-{i:06x}", f"Meeting number {i}", f"2026-{1 + i % 12:02d}-{day:02d}T{hour:02d}:00:00Z", now, now))
        if i % 2 == 0:
            db.execute("INSERT INTO transcripts (id, meeting_id, engine, model, created_at) VALUES (?, ?, 'local', 'small', ?)", (i + 1, i + 1, now))
            db.execute("INSERT INTO speakers (id, transcript_id, key, name) VALUES (?, ?, 'S1', 'Speaker 1')", (i + 1, i + 1))
            db.executemany("INSERT INTO segments (transcript_id, idx, start_ms, end_ms, speaker_id, stream, text) VALUES (?, ?, ?, ?, ?, 'system', ?)",
                           [(i + 1, k, k * 1000, k * 1000 + 900, i + 1, f"line {k} of meeting {i} about the quarterly budget") for k in range(40)])
        if i % 3 == 0:
            db.execute("INSERT INTO jobs (meeting_id, state, engine, engine_plan, created_at, updated_at) VALUES (?, 'queued', 'local', '[\"local\"]', ?, ?)", (i + 1, now, now))
        if i % 5 == 0:
            db.execute("INSERT INTO summaries (meeting_id, content_md, created_at) VALUES (?, 'Summary text', ?)", (i + 1, now))
    db.commit()
    db.close()
    repo.list_meetings(MeetingFilter(limit=1))  # open the connection outside the measurement
    t = time.perf_counter()
    rows = repo.list_meetings(MeetingFilter(limit=1000))
    elapsed = time.perf_counter() - t
    assert len(rows) == 1000 and rows[0].started_at >= rows[-1].started_at
    assert sum(1 for r in rows if r.has_transcript) == 500 and sum(1 for r in rows if r.active_job) == 334
    assert rows[0].summary_count in (0, 1)
    assert elapsed < 1.0, f"list took {elapsed:.3f} s"
    t = time.perf_counter()
    assert repo.count_meetings() == 1000 and len(repo.search("quarterly budget", limit=50)) == 50
    assert len(repo.list_meetings(MeetingFilter(statuses=(T.MeetingStatus.QUEUED,), limit=1000))) == 167
    assert time.perf_counter() - t < 1.0
    print(f"\n1,000 meetings listed in {elapsed * 1000:.0f} ms")


_WRITER = """
import sys
from meetmerge.contracts.paths import AppPaths, resolve_home
from meetmerge.storage import open_repository
repo = open_repository(AppPaths(resolve_home()))
mid, name, n = int(sys.argv[1]), sys.argv[2], int(sys.argv[3])
for i in range(n):
    repo.add_summary(mid, f"summary {name} {i}", author=name, source="mcp")
    repo.set_state("last_writer", name)
repo.close()
"""


def test_two_processes_and_this_one_write_at_once(repo, paths, make_meeting):
    """ST-4 / AI-9: the app and two connector processes share one database file."""
    mid = make_meeting()
    n = 60
    env = dict(os.environ)
    procs = [subprocess.Popen([sys.executable, "-c", _WRITER, str(mid), name, str(n)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
             for name in ("stdio", "http")]
    for i in range(n):
        repo.add_summary(mid, f"summary app {i}", author="app", source="app")
        repo.update_meeting(mid, notes=f"note {i}")
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err.decode(errors="replace")
    rows = repo.list_summaries(mid)
    assert len(rows) == 3 * n
    assert {a: sum(1 for r in rows if r.author == a) for a in ("stdio", "http", "app")} == {"stdio": n, "http": n, "app": n}
    assert len(repo.search("summary", limit=1000)) == 3 * n  # the search index kept up with every writer
    db = sqlite3.connect(paths.db_file)
    assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    db.close()


def test_two_processes_create_the_database_at_the_same_moment(paths):
    code = ("from meetmerge.contracts.paths import AppPaths, resolve_home\n"
            "from meetmerge.storage import open_repository\n"
            "r = open_repository(AppPaths(resolve_home())); r.set_state('x', '1'); r.close()\n")
    procs = [subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.PIPE) for _ in range(4)]
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err.decode(errors="replace")
    repo = open_repository(paths)
    assert repo.get_state("x") == "1"
    repo.close()


def test_threads_share_one_repository(repo, make_meeting):
    mid = make_meeting()
    errors: list[BaseException] = []

    def work(name: str) -> None:
        try:
            for i in range(40):
                repo.add_summary(mid, f"{name} {i}", author=name, source="app")
                repo.list_meetings()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(f"t{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(repo.list_summaries(mid)) == 160


def test_delete_meeting_with_a_file_in_use_changes_nothing(repo, paths, make_meeting):
    """Audio must never stay on the disk after its meeting is gone."""
    mid = make_meeting("Playing")
    folder = paths.meeting_audio_dir(repo.get_meeting(mid).row.uid)
    before = sorted(p.name for p in folder.iterdir())
    with open(next(p for p in folder.iterdir() if p.is_file()), "rb"):
        with pytest.raises(StorageError):
            repo.delete_meeting(mid)
        assert repo.get_meeting(mid).row.title == "Playing"
        assert sorted(p.name for p in folder.iterdir()) == before
    repo.delete_meeting(mid)
    assert not folder.exists() and not (paths.home / "trash").exists()
