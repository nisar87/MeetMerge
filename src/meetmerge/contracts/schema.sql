-- MeetMerge database schema, version 1 (PRAGMA user_version = 1).
-- Owner B executes this file on an empty database. It is part of the contract: do not change it
-- without the architect/supervisor, because the MCP server and the UI rely on it through the Repository.
--
-- Per-connection settings (set by the repository on EVERY connection, not stored in the file):
--   PRAGMA journal_mode = WAL;        -- ST-4 (persists in the file once set)
--   PRAGMA synchronous = NORMAL;      -- safe with WAL: a crash never corrupts, at worst the last commit is lost
--   PRAGMA foreign_keys = ON;
--   PRAGMA busy_timeout = 5000;       -- several processes share the file
--
-- Times: *_at are UTC ISO-8601 text ('2026-12-25T07:30:12Z'); *_ms are integer milliseconds.

CREATE TABLE meetings (
    id               INTEGER PRIMARY KEY,
    uid              TEXT    NOT NULL UNIQUE,              -- audio folder name, '20261225-073012-a1b2c3'
    title            TEXT    NOT NULL,
    started_at       TEXT    NOT NULL,
    duration_ms      INTEGER NOT NULL DEFAULT 0,
    tags             TEXT    NOT NULL DEFAULT '',          -- words separated by one space, each tag has no spaces
    notes            TEXT    NOT NULL DEFAULT '',
    is_private       INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0,1)),
    consent_given    INTEGER NOT NULL DEFAULT 0 CHECK (consent_given IN (0,1)),
    was_recovered    INTEGER NOT NULL DEFAULT 0 CHECK (was_recovered IN (0,1)),
    rec_state        TEXT    NOT NULL DEFAULT 'recording'  -- 'recording' | 'saving' | 'done'
                     CHECK (rec_state IN ('recording','saving','done')),
    audio_state      TEXT    NOT NULL DEFAULT 'journal'
                     CHECK (audio_state IN ('journal','final','deleted','missing')),
    audio_bytes      INTEGER NOT NULL DEFAULT 0,
    audio_deleted_at TEXT,
    sample_rate      INTEGER NOT NULL DEFAULT 16000,
    system_peak_db   REAL,                                 -- NULL until known; <= -90 means 'silent stream, skip it'
    mic_peak_db      REAL,
    stop_reason      TEXT    NOT NULL DEFAULT '',
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL
);
CREATE INDEX idx_meetings_started ON meetings (started_at DESC);

CREATE TABLE meeting_events (
    id         INTEGER PRIMARY KEY,
    meeting_id INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    t_ms       INTEGER NOT NULL,
    kind       TEXT    NOT NULL,
    stream     TEXT,                                       -- 'system' | 'mic' | NULL
    detail     TEXT    NOT NULL DEFAULT '{}'               -- JSON object
);
CREATE INDEX idx_events_meeting ON meeting_events (meeting_id, t_ms);

-- One row per stored transcript. A meeting has at most one with is_current = 1.
CREATE TABLE transcripts (
    id            INTEGER PRIMARY KEY,
    meeting_id    INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    job_id        INTEGER,
    engine        TEXT    NOT NULL,
    model         TEXT    NOT NULL,
    language      TEXT,
    diarized      INTEGER NOT NULL DEFAULT 0,
    is_current    INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0,1)),
    stats         TEXT    NOT NULL DEFAULT '{}',           -- JSON object
    created_at    TEXT    NOT NULL
);
CREATE UNIQUE INDEX idx_transcripts_current ON transcripts (meeting_id) WHERE is_current = 1;

CREATE TABLE speakers (
    id            INTEGER PRIMARY KEY,
    transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
    key           TEXT    NOT NULL,                        -- 'me' | 'others' | 'S1' ...
    name          TEXT    NOT NULL,                        -- display name (SP-3)
    UNIQUE (transcript_id, key)
);

CREATE TABLE segments (
    id            INTEGER PRIMARY KEY,
    transcript_id INTEGER NOT NULL REFERENCES transcripts (id) ON DELETE CASCADE,
    idx           INTEGER NOT NULL,
    start_ms      INTEGER NOT NULL,
    end_ms        INTEGER NOT NULL,
    speaker_id    INTEGER NOT NULL REFERENCES speakers (id),
    stream        TEXT    NOT NULL CHECK (stream IN ('system','mic')),
    text          TEXT    NOT NULL,
    original_text TEXT,                                    -- engine text, set the first time a line is corrected
    words         TEXT                                     -- JSON array [[start_ms,end_ms,"text",prob], ...] or NULL
);
CREATE INDEX idx_segments_transcript ON segments (transcript_id, start_ms);
CREATE INDEX idx_segments_speaker ON segments (speaker_id);

CREATE TABLE templates (
    id          INTEGER PRIMARY KEY,
    slug        TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL,
    description TEXT    NOT NULL DEFAULT '',
    body        TEXT    NOT NULL,
    is_default  INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1)),
    is_builtin  INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0,1)),
    updated_at  TEXT    NOT NULL
);

CREATE TABLE summaries (
    id            INTEGER PRIMARY KEY,
    meeting_id    INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    template_slug TEXT,
    template_name TEXT,
    author        TEXT    NOT NULL DEFAULT '',
    source        TEXT    NOT NULL DEFAULT 'mcp' CHECK (source IN ('mcp','api','app')),
    content_md    TEXT    NOT NULL,
    created_at    TEXT    NOT NULL
);
CREATE INDEX idx_summaries_meeting ON summaries (meeting_id, created_at);

CREATE TABLE jobs (
    id              INTEGER PRIMARY KEY,
    meeting_id      INTEGER NOT NULL REFERENCES meetings (id) ON DELETE CASCADE,
    state           TEXT    NOT NULL
                    CHECK (state IN ('queued','needs_ok','running','retry_wait','failed','done','cancelled')),
    stage           TEXT,
    progress        REAL,
    engine          TEXT    NOT NULL,
    model           TEXT    NOT NULL DEFAULT '',
    engine_plan     TEXT    NOT NULL,                      -- JSON array of engine ids, in order
    attempt         INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT,
    reason          TEXT,
    reason_detail   TEXT    NOT NULL DEFAULT '',
    fallback_from   TEXT,
    upload_ok       INTEGER NOT NULL DEFAULT 0,            -- user answered Yes to 'Needs your OK' for this job
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);
CREATE INDEX idx_jobs_state ON jobs (state);
CREATE INDEX idx_jobs_meeting ON jobs (meeting_id, id DESC);

CREATE TABLE app_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

-- ------------------------------------------------------------------ full-text search (ST-3)
-- Three external-content FTS5 tables, kept in step by triggers. rowid = id of the source row.

CREATE VIRTUAL TABLE segments_fts USING fts5 (
    text, content = 'segments', content_rowid = 'id', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER segments_ai AFTER INSERT ON segments BEGIN
    INSERT INTO segments_fts (rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER segments_ad AFTER DELETE ON segments BEGIN
    INSERT INTO segments_fts (segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER segments_au AFTER UPDATE OF text ON segments BEGIN
    INSERT INTO segments_fts (segments_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO segments_fts (rowid, text) VALUES (new.id, new.text);
END;

CREATE VIRTUAL TABLE summaries_fts USING fts5 (
    content_md, content = 'summaries', content_rowid = 'id', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER summaries_ai AFTER INSERT ON summaries BEGIN
    INSERT INTO summaries_fts (rowid, content_md) VALUES (new.id, new.content_md);
END;
CREATE TRIGGER summaries_ad AFTER DELETE ON summaries BEGIN
    INSERT INTO summaries_fts (summaries_fts, rowid, content_md) VALUES ('delete', old.id, old.content_md);
END;
CREATE TRIGGER summaries_au AFTER UPDATE OF content_md ON summaries BEGIN
    INSERT INTO summaries_fts (summaries_fts, rowid, content_md) VALUES ('delete', old.id, old.content_md);
    INSERT INTO summaries_fts (rowid, content_md) VALUES (new.id, new.content_md);
END;

CREATE VIRTUAL TABLE meetings_fts USING fts5 (
    title, notes, tags, content = 'meetings', content_rowid = 'id', tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TRIGGER meetings_ai AFTER INSERT ON meetings BEGIN
    INSERT INTO meetings_fts (rowid, title, notes, tags) VALUES (new.id, new.title, new.notes, new.tags);
END;
CREATE TRIGGER meetings_ad AFTER DELETE ON meetings BEGIN
    INSERT INTO meetings_fts (meetings_fts, rowid, title, notes, tags) VALUES ('delete', old.id, old.title, old.notes, old.tags);
END;
CREATE TRIGGER meetings_au AFTER UPDATE OF title, notes, tags ON meetings BEGIN
    INSERT INTO meetings_fts (meetings_fts, rowid, title, notes, tags) VALUES ('delete', old.id, old.title, old.notes, old.tags);
    INSERT INTO meetings_fts (rowid, title, notes, tags) VALUES (new.id, new.title, new.notes, new.tags);
END;

PRAGMA user_version = 1;
