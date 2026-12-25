"""Checks of the shared contracts themselves (architect). They must keep passing while modules are built."""
from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest

from meetmerge.contracts import engines, paths, settings, storage, types
from meetmerge.contracts.connector import MCP_TOOLS


def test_home_comes_from_env(mr_home: Path) -> None:
    assert paths.resolve_home() == mr_home.resolve()
    assert ".tmp" in paths.resolve_home().parts
    p = paths.AppPaths(paths.resolve_home())
    assert p.meeting_audio_dir("20261225-073012-a1b2c3") == p.home / "audio" / "2026" / "20261225-073012-a1b2c3"


def test_schema_runs_and_fts_works(mr_home: Path) -> None:
    db = sqlite3.connect(mr_home / "t.db")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript(storage.schema_sql())
    assert db.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
    now = types.utc_now_iso()
    db.execute("INSERT INTO meetings (uid,title,started_at,created_at,updated_at) VALUES ('u1','Budget review',?,?,?)", (now, now, now))
    db.execute("INSERT INTO transcripts (meeting_id,engine,model,created_at) VALUES (1,'local','small',?)", (now,))
    db.execute("INSERT INTO speakers (transcript_id,key,name) VALUES (1,'S1','Speaker 1')")
    db.execute("INSERT INTO segments (transcript_id,idx,start_ms,end_ms,speaker_id,stream,text) VALUES (1,0,0,2000,1,'system','The delivery date is the fifteenth of March')")
    db.execute("INSERT INTO summaries (meeting_id,content_md,created_at) VALUES (1,'Decision: increase the budget',?)", (now,))
    assert db.execute("SELECT rowid FROM segments_fts WHERE segments_fts MATCH 'delivery'").fetchall() == [(1,)]
    assert db.execute("SELECT rowid FROM summaries_fts WHERE summaries_fts MATCH 'budget'").fetchall() == [(1,)]
    assert db.execute("SELECT rowid FROM meetings_fts WHERE meetings_fts MATCH 'review'").fetchall() == [(1,)]
    db.execute("UPDATE segments SET text = 'The delivery date moved to April' WHERE id = 1")
    assert db.execute("SELECT count(*) FROM segments_fts WHERE segments_fts MATCH 'march'").fetchone()[0] == 0
    db.execute("DELETE FROM meetings WHERE id = 1")  # cascades to transcript, speakers, segments, summaries
    assert db.execute("SELECT count(*) FROM segments").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM segments_fts WHERE segments_fts MATCH 'april'").fetchone()[0] == 0
    db.close()


def test_settings_defaults_are_complete_and_safe() -> None:
    s = settings.Settings()
    assert s.transcription.default_engine == settings.ENGINE_LOCAL  # CFG-3
    assert s.mcp.http.enabled is False and s.mcp.http.port == 8765  # D-2
    assert s.mcp.allow_private is False  # AI-8
    assert s.recording.warn_system_silence is True and s.recording.warn_mic_silence is False  # D-9
    assert s.transcription.ask_before_upload is False  # D-1
    assert s.storage.retention_days == 0  # REC-13
    for ph in settings.REMOTE_REQUIRED_PLACEHOLDERS:
        assert ph in s.engine.remote.command
    assert dataclasses.asdict(s)["engine"]["local"]["model"] == "small"


def test_result_json_round_trip() -> None:
    r = types.TranscriptResult(
        schema_version=types.RESULT_SCHEMA_VERSION, engine="local", model="tiny", language="en", duration_ms=5000, diarized=True,
        segments=(
            types.Segment(0, 1200, "S1", types.StreamKind.SYSTEM, "Good morning", (types.Word(0, 500, "Good", 0.9), types.Word(500, 1200, "morning"))),
            types.Segment(1500, 2500, "me", types.StreamKind.MIC, "Hello"),
        ),
        speakers=("me", "S1"), stats={"seconds": 1.5},
    )
    assert engines.result_from_json(engines.result_to_json(r)) == r
    with pytest.raises(ValueError):
        engines.result_from_json('{"schema_version": 99}')
    with pytest.raises(ValueError):
        engines.result_from_json("not json")


def test_tool_names_are_unique() -> None:
    names = [t.name for t in MCP_TOOLS]
    assert len(names) == len(set(names))
    for required in ("list_meetings", "search_meetings", "get_meeting", "get_transcript", "get_summaries", "save_summary", "rename_speaker", "update_meeting"):
        assert required in names  # AI-3
