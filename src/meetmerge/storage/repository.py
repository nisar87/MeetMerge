"""SqliteRepository: the only code that talks SQL (implements contracts.storage.Repository). OWNER: B.

- One connection per thread, opened lazily. Every connection gets WAL, synchronous NORMAL, foreign keys
  and a 5 s busy timeout, so several processes can share the file (ST-4).
- Every write method is one BEGIN IMMEDIATE transaction.
- `MeetingRow.status` is computed here, in SQL, and nowhere else (ARCHITECTURE 6.3).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Sequence

from ..contracts.paths import AppPaths
from ..contracts.recorder import RecordingResult
from ..contracts.settings import ENGINE_LOCAL
from ..contracts.storage import BIN_DAYS, MEETING_LANGUAGE_KEY, BinnedMeeting, MeetingFilter, NewJob, NotFound, StorageError, StorageStats
from ..contracts.types import (
    ACTIVE_JOB_STATES,
    SPEAKER_ME,
    SPEAKER_OTHERS,
    AudioState,
    JobInfo,
    JobStage,
    JobState,
    MeetingDetail,
    MeetingEvent,
    MeetingRow,
    MeetingStatus,
    ReasonCode,
    SearchHit,
    SegmentRow,
    Speaker,
    StreamKind,
    SummaryRow,
    TemplateRow,
    TranscriptInfo,
    TranscriptResult,
    Word,
    utc_now_iso,
)
from .migrations import ensure_schema

log = logging.getLogger(__name__)
TRASH_DIR = "trash"  # audio of deleted meetings, for the moment between moving it aside and removing it

_ACTIVE_SQL = "(" + ",".join(f"'{s.value}'" for s in ACTIVE_JOB_STATES) + ")"
_AUDIO_FILE_STEMS = ("system", "mic")
_AUDIO_SUFFIXES = (".wav", ".flac", ".flac.part")
BUILTIN_SLUGS = frozenset({"default"})  # ARCHITECTURE 10.7: one built-in template, slug 'default'
_PRISTINE_PREFIX = "template_builtin:"
# The recycle bin (ST-9): app_state 'deleted:<uid>' = when. Not a column, so the version before this one can still open
# the database. By uid, because SQLite gives the id of a removed meeting to a new one.
BIN_PREFIX = "deleted:"
VOICE_HINTS_PREFIX = "voice_hints:"  # app_state: the names suggested for a meeting (app/voices.py)
_IN_BIN = f"(SELECT substr(key, {len(BIN_PREFIX) + 1}) FROM app_state WHERE key GLOB '{BIN_PREFIX}*')"

# One row per meeting with everything the list needs. Never reads `segments` (Q-4).
_MEETING_SELECT = f"""
SELECT m.id, m.uid, m.title, m.started_at, m.duration_ms, m.tags, m.notes, m.is_private, m.consent_given,
       m.was_recovered, m.rec_state, m.audio_state,
       t.id AS t_id, t.engine AS t_engine, t.model AS t_model, t.language AS t_language,
       (SELECT count(*) FROM summaries s WHERE s.meeting_id = m.id) AS summary_count,
       (SELECT max(j.id) FROM jobs j WHERE j.meeting_id = m.id AND j.state IN {_ACTIVE_SQL}) AS active_job_id,
       CASE
           WHEN m.rec_state = 'recording' THEN 'recording'
           WHEN m.rec_state = 'saving' THEN 'saving'
           WHEN t.id IS NOT NULL THEN 'ready'
           WHEN nj.state IN {_ACTIVE_SQL} THEN nj.state
           ELSE 'not_transcribed'
       END AS status
FROM meetings m
LEFT JOIN transcripts t ON t.meeting_id = m.id AND t.is_current = 1
LEFT JOIN jobs nj ON nj.id = (SELECT max(j2.id) FROM jobs j2 WHERE j2.meeting_id = m.id)
"""

_FTS_MEETING_IDS = """
    SELECT tr.meeting_id FROM segments_fts
        JOIN segments sg ON sg.id = segments_fts.rowid
        JOIN transcripts tr ON tr.id = sg.transcript_id
        WHERE segments_fts MATCH ?
    UNION
    SELECT su.meeting_id FROM summaries_fts
        JOIN summaries su ON su.id = summaries_fts.rowid
        WHERE summaries_fts MATCH ?
    UNION
    SELECT rowid FROM meetings_fts WHERE meetings_fts MATCH ?
"""


def fts_query(text: str) -> str:
    """Plain user text -> a safe FTS5 query: every word quoted (all must match), the last one as a prefix."""
    words = re.findall(r"\w+", text or "", flags=re.UNICODE)
    if not words:
        return ""
    parts = [f'"{w}"' for w in words[:-1]] + [f'"{words[-1]}"*']
    return " ".join(parts)


def normalize_tags(tags: Sequence[str]) -> str:
    """Tags are stored as words separated by one space; a tag has no spaces. Order kept, duplicates dropped."""
    if isinstance(tags, str):
        tags = tags.split()
    out: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        t = "-".join(str(tag).split())
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return " ".join(out)


def default_speaker_name(key: str, me_name: str) -> str:
    if key == SPEAKER_ME:
        return me_name or "Me"
    if key == SPEAKER_OTHERS:
        return "Others"
    m = re.fullmatch(r"S(\d+)", key)
    return f"Speaker {int(m.group(1))}" if m else key


def _words_to_json(words: Sequence[Word]) -> str | None:
    if not words:
        return None
    return json.dumps([[w.start_ms, w.end_ms, w.text, w.prob] for w in words], ensure_ascii=False, separators=(",", ":"))


def _words_from_json(text: str | None) -> tuple[Word, ...]:
    if not text:
        return ()
    try:
        return tuple(Word(int(a[0]), int(a[1]), str(a[2]), None if len(a) < 4 or a[3] is None else float(a[3])) for a in json.loads(text))
    except (ValueError, TypeError, IndexError):
        return ()


class SqliteRepository:
    """See contracts.storage.Repository. Extra public methods (not in the protocol) are marked 'extra'."""

    def __init__(self, paths: AppPaths) -> None:
        self._paths = paths
        self._db_file = paths.db_file
        self._local = threading.local()
        self._conns: list[sqlite3.Connection] = []
        self._conns_lock = threading.Lock()
        self._own_writes = 0
        self._closed = False
        paths.home.mkdir(parents=True, exist_ok=True)
        try:
            conn = self._conn()
            ensure_schema(conn)
        except sqlite3.Error as e:
            raise StorageError(f"Could not open the database {self._db_file}: {e}") from e

    # ------------------------------------------------------------------ connections

    def _conn(self) -> sqlite3.Connection:
        if self._closed:
            raise StorageError("The repository is closed.")
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._db_file, timeout=5.0, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            for attempt in range(20):  # switching a brand-new file to WAL can collide with another process
                try:
                    conn.execute("PRAGMA journal_mode = WAL")
                    break
                except sqlite3.OperationalError:
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA foreign_keys = ON")
            self._local.conn = conn
            with self._conns_lock:
                self._conns.append(conn)
        return conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as e:
            raise StorageError(f"The database is busy: {e}") from e
        try:
            yield conn
            conn.execute("COMMIT")
            self._own_writes += 1
        except BaseException as e:
            if conn.in_transaction:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            if isinstance(e, sqlite3.Error):
                raise StorageError(str(e)) from e
            raise

    def _read(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        try:
            return self._conn().execute(sql, params).fetchall()
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def close(self) -> None:
        self._closed = True
        with self._conns_lock:
            conns, self._conns = self._conns, []
        for c in conns:
            try:
                c.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    def data_version(self) -> int:
        # PRAGMA data_version only moves for commits made through OTHER connections, so our own are added.
        return int(self._read("PRAGMA data_version")[0][0]) + self._own_writes

    def stats(self) -> StorageStats:
        row = self._read(f"SELECT count(*) FILTER (WHERE uid NOT IN {_IN_BIN}) AS n, coalesce(sum(audio_bytes), 0) AS b FROM meetings")[0]
        db_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self._db_file) + suffix)
            try:
                db_bytes += p.stat().st_size
            except OSError:
                pass
        try:
            free = shutil.disk_usage(self._paths.home).free
        except OSError:
            free = 0
        return StorageStats(meeting_count=int(row["n"]), audio_bytes=int(row["b"]), db_bytes=db_bytes, free_bytes=free)

    # ------------------------------------------------------------------ row mapping

    def _jobs_by_id(self, ids: Sequence[int]) -> dict[int, JobInfo]:
        out: dict[int, JobInfo] = {}
        ids = [i for i in ids if i is not None]
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            for r in self._read(f"SELECT * FROM jobs WHERE id IN ({marks})", chunk):
                out[r["id"]] = self._job_from_row(r)
        return out

    @staticmethod
    def _job_from_row(r: sqlite3.Row) -> JobInfo:
        try:
            plan = tuple(str(x) for x in json.loads(r["engine_plan"]))
        except (ValueError, TypeError):
            plan = (r["engine"],)
        state = JobState(r["state"])
        return JobInfo(
            id=r["id"],
            meeting_id=r["meeting_id"],
            state=state,
            stage=JobStage(r["stage"]) if r["stage"] and state == JobState.RUNNING else None,
            progress=r["progress"] if state == JobState.RUNNING else None,
            engine=r["engine"],
            model=r["model"],
            engine_plan=plan,
            attempt=r["attempt"],
            max_attempts=r["max_attempts"],
            next_attempt_at=r["next_attempt_at"],
            reason=ReasonCode(r["reason"]) if r["reason"] else None,
            reason_detail=r["reason_detail"] or "",
            fallback_from=r["fallback_from"],
            upload_ok=bool(r["upload_ok"]),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def _meeting_rows(self, rows: Sequence[sqlite3.Row]) -> list[MeetingRow]:
        jobs = self._jobs_by_id([r["active_job_id"] for r in rows])
        return [
            MeetingRow(
                id=r["id"],
                uid=r["uid"],
                title=r["title"],
                started_at=r["started_at"],
                duration_ms=r["duration_ms"],
                tags=tuple(r["tags"].split()),
                is_private=bool(r["is_private"]),
                consent_given=bool(r["consent_given"]),
                was_recovered=bool(r["was_recovered"]),
                audio_state=AudioState(r["audio_state"]),
                status=MeetingStatus(r["status"]),
                has_transcript=r["t_id"] is not None,
                engine_used=r["t_engine"],
                model_used=r["t_model"],
                active_job=jobs.get(r["active_job_id"]),
                summary_count=r["summary_count"],
            )
            for r in rows
        ]

    def _meeting_row(self, meeting_id: int) -> MeetingRow:
        rows = self._read(_MEETING_SELECT + f" WHERE m.id = ? AND m.uid NOT IN {_IN_BIN}", (meeting_id,))
        if not rows:
            raise NotFound(f"meeting {meeting_id}")
        return self._meeting_rows(rows)[0]

    @staticmethod
    def _require_meeting(conn: sqlite3.Connection, meeting_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if row is None:
            raise NotFound(f"meeting {meeting_id}")
        return row

    # ------------------------------------------------------------------ meetings

    def create_meeting(self, uid: str, title: str, started_at: str, *, is_private: bool = False, consent_given: bool = False) -> int:
        now = utc_now_iso()
        with self._write() as c:
            if c.execute("SELECT 1 FROM meetings WHERE uid = ?", (uid,)).fetchone():
                raise StorageError(f"A meeting with uid {uid} already exists.")
            cur = c.execute(
                "INSERT INTO meetings (uid, title, started_at, is_private, consent_given, rec_state, audio_state, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'recording', 'journal', ?, ?)",
                (uid, title, started_at, int(is_private), int(consent_given), now, now),
            )
            return int(cur.lastrowid)

    @staticmethod
    def _peaks(result: RecordingResult) -> tuple[float | None, float | None]:
        sys_peak = mic_peak = None
        for s in result.streams:
            # A stream that never had a device is all zeros: store it as silent so it is skipped.
            peak = float(s.peak_db) if s.had_device else -120.0
            if s.stream == StreamKind.SYSTEM:
                sys_peak = peak
            elif s.stream == StreamKind.MIC:
                mic_peak = peak
        return sys_peak, mic_peak

    @staticmethod
    def _insert_events(c: sqlite3.Connection, meeting_id: int, events: Sequence[MeetingEvent]) -> None:
        c.executemany(
            "INSERT INTO meeting_events (meeting_id, t_ms, kind, stream, detail) VALUES (?, ?, ?, ?, ?)",
            [
                (meeting_id, int(e.t_ms), e.kind, e.stream.value if e.stream else None, json.dumps(e.detail or {}, ensure_ascii=False, default=str))
                for e in events
            ],
        )

    def finish_recording(self, meeting_id: int, result: RecordingResult) -> None:
        sys_peak, mic_peak = self._peaks(result)
        size = sum(_safe_size(s.path) for s in result.streams)
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            c.execute(
                "UPDATE meetings SET duration_ms = ?, sample_rate = ?, was_recovered = max(was_recovered, ?), stop_reason = ?,"
                " system_peak_db = ?, mic_peak_db = ?, audio_bytes = ?, rec_state = 'saving', audio_state = 'journal', updated_at = ?"
                " WHERE id = ?",
                (int(result.duration_ms), int(result.sample_rate), int(result.was_recovered), result.stop_reason, sys_peak, mic_peak, size, utc_now_iso(), meeting_id),
            )
            c.execute("DELETE FROM meeting_events WHERE meeting_id = ?", (meeting_id,))  # safe to call twice (recovery)
            self._insert_events(c, meeting_id, result.events)

    def set_audio_final(self, meeting_id: int, result: RecordingResult) -> None:
        sys_peak, mic_peak = self._peaks(result)
        size = sum(_safe_size(s.path) for s in result.streams)
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            c.execute(
                "UPDATE meetings SET duration_ms = ?, sample_rate = ?, system_peak_db = coalesce(?, system_peak_db),"
                " mic_peak_db = coalesce(?, mic_peak_db), audio_bytes = ?, rec_state = 'done', audio_state = 'final', updated_at = ? WHERE id = ?",
                (int(result.duration_ms), int(result.sample_rate), sys_peak, mic_peak, size, utc_now_iso(), meeting_id),
            )

    def mark_audio_missing(self, meeting_id: int) -> None:
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            c.execute(
                "UPDATE meetings SET rec_state = 'done', audio_state = 'missing', audio_bytes = 0, updated_at = ? WHERE id = ?",
                (utc_now_iso(), meeting_id),
            )

    def get_meeting_by_uid(self, uid: str) -> MeetingRow | None:
        rows = self._read(_MEETING_SELECT + " WHERE m.uid = ?", (uid,))
        return self._meeting_rows(rows)[0] if rows else None

    @staticmethod
    def _filter_sql(flt: MeetingFilter) -> tuple[str, list[Any]]:
        where: list[str] = [f"uid NOT IN {_IN_BIN}"]
        params: list[Any] = []
        if flt.text.strip():
            q = fts_query(flt.text)
            if not q:
                where.append("0")
            else:
                where.append(f"id IN ({_FTS_MEETING_IDS})")
                params += [q, q, q]
        if flt.statuses:
            where.append("status IN (" + ",".join("?" * len(flt.statuses)) + ")")
            params += [MeetingStatus(s).value for s in flt.statuses]
        if flt.tag.strip():
            where.append("(' ' || lower(tags) || ' ') LIKE ? ESCAPE '\\'")
            tag = flt.tag.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.append(f"% {tag} %")
        if flt.date_from.strip():
            where.append("started_at >= ?")
            params.append(flt.date_from.strip())
        if flt.date_to.strip():
            d = flt.date_to.strip()
            where.append("started_at <= ?")
            params.append(d + "T23:59:59Z" if len(d) <= 10 else d)
        if not flt.include_private:
            where.append("is_private = 0")
        return " WHERE " + " AND ".join(where), params

    def list_meetings(self, flt: MeetingFilter = MeetingFilter()) -> list[MeetingRow]:
        where, params = self._filter_sql(flt)
        limit = flt.limit if flt.limit and flt.limit > 0 else -1
        rows = self._read(
            f"SELECT * FROM ({_MEETING_SELECT}){where} ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, limit, max(0, flt.offset)],
        )
        return self._meeting_rows(rows)

    def count_meetings(self, flt: MeetingFilter = MeetingFilter()) -> int:
        where, params = self._filter_sql(flt)
        if not flt.statuses and not flt.text.strip():  # cheap path: no need to compute the status
            return int(self._read(f"SELECT count(*) FROM meetings{where}", params)[0][0])
        return int(self._read(f"SELECT count(*) FROM ({_MEETING_SELECT}){where}", params)[0][0])

    def get_meeting(self, meeting_id: int) -> MeetingDetail:
        row = self._meeting_row(meeting_id)
        extra = self._read(
            "SELECT m.notes, t.language, t.stats FROM meetings m LEFT JOIN transcripts t ON t.meeting_id = m.id AND t.is_current = 1 WHERE m.id = ?",
            (meeting_id,),
        )[0]
        try:
            stats = json.loads(extra["stats"]) if extra["stats"] else {}
            echo_lines, unseparated = int(stats.get("echo_lines") or 0), bool(stats.get("diarization_error")) and any(s.key == SPEAKER_OTHERS for s in self.list_speakers(meeting_id))
        except (ValueError, TypeError, AttributeError):
            echo_lines, unseparated = 0, False
        events = []
        for e in self._read("SELECT t_ms, kind, stream, detail FROM meeting_events WHERE meeting_id = ? ORDER BY t_ms, id", (meeting_id,)):
            try:
                detail = json.loads(e["detail"]) if e["detail"] else {}
            except ValueError:
                detail = {}
            stream = None
            if e["stream"] in (StreamKind.SYSTEM.value, StreamKind.MIC.value):
                stream = StreamKind(e["stream"])
            events.append(MeetingEvent(t_ms=e["t_ms"], kind=e["kind"], stream=stream, detail=detail if isinstance(detail, dict) else {}))
        return MeetingDetail(
            row=row,
            notes=extra["notes"],
            audio_dir=str(self._paths.meeting_audio_dir(row.uid)),
            speakers=tuple(self.list_speakers(meeting_id)),
            language=extra["language"],
            events=tuple(events),
            echo_lines=echo_lines,
            unseparated=unseparated,
        )

    def update_meeting(
        self,
        meeting_id: int,
        *,
        title: str | None = None,
        tags: Sequence[str] | None = None,
        notes: str | None = None,
        is_private: bool | None = None,
        consent_given: bool | None = None,
    ) -> MeetingRow:
        sets: list[str] = []
        params: list[Any] = []
        if title is not None:
            if not title.strip():
                raise StorageError("The title cannot be empty.")
            sets.append("title = ?")
            params.append(title.strip())
        if tags is not None:
            sets.append("tags = ?")
            params.append(normalize_tags(tags))
        if notes is not None:
            sets.append("notes = ?")
            params.append(notes)
        if is_private is not None:
            sets.append("is_private = ?")
            params.append(int(bool(is_private)))
        if consent_given is not None:
            sets.append("consent_given = ?")
            params.append(int(bool(consent_given)))
        now = utc_now_iso()
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            if sets:
                c.execute(f"UPDATE meetings SET {', '.join(sets)}, updated_at = ? WHERE id = ?", [*params, now, meeting_id])
            if is_private:
                # TR-6: a waiting job that would upload the audio is moved to this PC in the same transaction.
                # The repository cannot ask an engine whether it is remote, so every engine except 'local' counts.
                # model = '' makes the queue fill in the local model when the job starts.
                c.execute(
                    "UPDATE jobs SET engine = ?, engine_plan = ?, model = '', state = 'queued', attempt = 0, next_attempt_at = NULL,"
                    " reason = ?, reason_detail = '', upload_ok = 0, stage = NULL, progress = NULL, updated_at = ?"
                    " WHERE meeting_id = ? AND state IN ('queued','needs_ok','retry_wait') AND engine <> ?",
                    (ENGINE_LOCAL, json.dumps([ENGINE_LOCAL]), ReasonCode.PRIVATE_LOCAL.value, now, meeting_id, ENGINE_LOCAL),
                )
                # Jobs that are running, or will fall back later, must never plan a remote engine either.
                c.execute(
                    "UPDATE jobs SET engine_plan = ?, updated_at = ? WHERE meeting_id = ? AND state IN ('queued','running','retry_wait','failed') AND engine = ?",
                    (json.dumps([ENGINE_LOCAL]), now, meeting_id, ENGINE_LOCAL),
                )
        return self._meeting_row(meeting_id)

    def _remove_job_folders(self, job_ids: Sequence[int]) -> None:
        for jid in job_ids:
            for folder in (self._paths.job_dir(jid), self._paths.jobs_dir / f"job_{jid}.ctl"):
                shutil.rmtree(folder, ignore_errors=True)

    def bin_meeting(self, meeting_id: int) -> None:
        now = utc_now_iso()
        with self._write() as c:
            m = self._require_meeting(c, meeting_id)
            if m["rec_state"] == "recording":
                raise StorageError("This meeting is being recorded. Stop the recording first.")
            c.execute("INSERT OR IGNORE INTO app_state (key, value) VALUES (?, ?)", (BIN_PREFIX + m["uid"], now))
            c.execute(
                "UPDATE jobs SET state = 'cancelled', stage = NULL, progress = NULL, next_attempt_at = NULL, reason = ?, updated_at = ?"
                f" WHERE meeting_id = ? AND state IN {_ACTIVE_SQL}",
                (ReasonCode.CANCELLED.value, now, meeting_id),
            )

    def restore_meeting(self, meeting_id: int) -> None:
        with self._write() as c:
            m = self._require_meeting(c, meeting_id)
            c.execute("DELETE FROM app_state WHERE key = ?", (BIN_PREFIX + m["uid"],))

    def list_bin(self) -> list[BinnedMeeting]:
        when = {r["key"][len(BIN_PREFIX):]: r["value"] for r in self._read("SELECT key, value FROM app_state WHERE key GLOB ?", (BIN_PREFIX + "*",))}
        if not when:
            return []
        rows = self._meeting_rows(self._read(_MEETING_SELECT + f" WHERE m.uid IN {_IN_BIN}"))
        found = [BinnedMeeting(r, when[r.uid]) for r in rows if r.uid in when]
        return sorted(found, key=lambda b: (b.deleted_at, b.row.id), reverse=True)

    def purge_bin(self, days: int = BIN_DAYS) -> int:
        cutoff = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        removed = 0
        for b in self.list_bin():
            if b.deleted_at >= cutoff:
                continue
            try:
                self.delete_meeting(b.row.id)
                removed += 1
            except StorageError as e:
                log.warning("meeting %d stays in the recycle bin for now: %s", b.row.id, e)
        return removed

    def delete_meeting(self, meeting_id: int) -> None:
        with self._write() as c:
            m = self._require_meeting(c, meeting_id)
            if m["rec_state"] == "recording":
                raise StorageError("This meeting is being recorded. Stop the recording first.")
            job_ids = [r[0] for r in c.execute("SELECT id FROM jobs WHERE meeting_id = ?", (meeting_id,))]
            uid = m["uid"]
            # The audio is moved aside first. Windows refuses that while any file in the folder is open, so
            # either everything goes or nothing does: no audio stays behind without its meeting.
            self._move_to_trash(self._paths.meeting_audio_dir(uid))
            # Children first, so the search-index triggers of segments and summaries run (cascade would also do it).
            c.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
            c.execute("DELETE FROM app_state WHERE key IN (?, ?, ?)", (BIN_PREFIX + uid, VOICE_HINTS_PREFIX + uid, MEETING_LANGUAGE_KEY.format(uid=uid)))
        self.empty_trash()
        self._remove_job_folders(job_ids)

    def _move_to_trash(self, folder: Path) -> None:
        if not folder.exists():
            return
        trash = self._paths.home / TRASH_DIR
        trash.mkdir(parents=True, exist_ok=True)
        for attempt in range(10):  # a worker that was just cancelled needs a moment to let go of the files
            try:
                os.replace(folder, trash / f"{folder.name}-{time.time_ns()}")
                return
            except OSError as e:
                error = e
                time.sleep(0.2)
        raise StorageError(f"The audio is in use and could not be deleted ({error}). Close anything that plays it and try again.")

    def empty_trash(self) -> None:
        trash = self._paths.home / TRASH_DIR
        if trash.exists():
            shutil.rmtree(trash, ignore_errors=True)
            if trash.exists():
                log.warning("deleted audio is still in the trash folder; it is removed at the next start or delete")

    def delete_audio(self, meeting_id: int) -> None:
        with self._write() as c:
            m = self._require_meeting(c, meeting_id)
            if m["rec_state"] == "recording":
                raise StorageError("This meeting is being recorded. Stop the recording first.")
            if c.execute("SELECT 1 FROM jobs WHERE meeting_id = ? AND state = 'running'", (meeting_id,)).fetchone():
                raise StorageError("A transcription of this meeting is running. Wait for it or cancel it first.")
            job_ids = [r[0] for r in c.execute("SELECT id FROM jobs WHERE meeting_id = ?", (meeting_id,))]
            folder = self._paths.meeting_audio_dir(m["uid"])
            failed: list[str] = []
            for stem in _AUDIO_FILE_STEMS:
                for suffix in _AUDIO_SUFFIXES:
                    p = folder / f"{stem}{suffix}"
                    try:
                        p.unlink(missing_ok=True)
                    except OSError as e:
                        failed.append(f"{p.name}: {e}")
            if failed:
                raise StorageError("The audio could not be deleted (" + "; ".join(failed) + "). Close anything that plays it and try again.")
            now = utc_now_iso()
            c.execute(
                "UPDATE meetings SET audio_state = 'deleted', audio_bytes = 0, audio_deleted_at = ?, rec_state = 'done', updated_at = ? WHERE id = ?",
                (now, now, meeting_id),
            )
        self._remove_job_folders(job_ids)  # job folders can hold copies of the audio

    def meetings_for_retention(self, older_than_days: int) -> list[MeetingRow]:
        if older_than_days <= 0:
            return []
        cutoff = (datetime.now(UTC) - timedelta(days=older_than_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = self._read(
            _MEETING_SELECT + " WHERE m.rec_state = 'done' AND m.audio_state IN ('journal','final') AND m.started_at < ?"
            f" AND m.uid NOT IN {_IN_BIN} ORDER BY m.started_at",
            (cutoff,),
        )
        return self._meeting_rows(rows)

    def list_tags(self) -> list[str]:
        seen: dict[str, str] = {}
        for r in self._read(f"SELECT tags FROM meetings WHERE tags <> '' AND uid NOT IN {_IN_BIN}"):
            for t in r["tags"].split():
                seen.setdefault(t.lower(), t)
        return sorted(seen.values(), key=str.lower)

    def unfinished_recordings(self) -> list[MeetingRow]:
        rows = self._read(_MEETING_SELECT + " WHERE m.rec_state IN ('recording','saving') ORDER BY m.started_at, m.id")
        return self._meeting_rows(rows)

    def stream_peaks(self, meeting_id: int) -> tuple[float | None, float | None]:
        """extra: (system_peak_db, mic_peak_db). Used by the job queue to skip a silent stream (<= -90 dBFS)."""
        rows = self._read("SELECT system_peak_db, mic_peak_db FROM meetings WHERE id = ?", (meeting_id,))
        if not rows:
            raise NotFound(f"meeting {meeting_id}")
        return rows[0]["system_peak_db"], rows[0]["mic_peak_db"]

    # ------------------------------------------------------------------ transcript

    def save_transcript(self, meeting_id: int, job_id: int | None, result: TranscriptResult, me_name: str) -> int:
        keys: list[str] = []
        for k in [*result.speakers, *(s.speaker for s in result.segments)]:
            if k not in keys:
                keys.append(k)
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            # The old transcript stays readable by every other connection until COMMIT (TR-12).
            c.execute("UPDATE transcripts SET is_current = 0 WHERE meeting_id = ?", (meeting_id,))
            cur = c.execute(
                "INSERT INTO transcripts (meeting_id, job_id, engine, model, language, diarized, is_current, stats, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (meeting_id, job_id, result.engine, result.model, result.language, int(result.diarized),
                 json.dumps(result.stats or {}, ensure_ascii=False, default=str), utc_now_iso()),
            )
            tid = int(cur.lastrowid)
            speaker_ids: dict[str, int] = {}
            for k in keys:
                cur = c.execute("INSERT INTO speakers (transcript_id, key, name) VALUES (?, ?, ?)", (tid, k, default_speaker_name(k, me_name)))
                speaker_ids[k] = int(cur.lastrowid)
            c.executemany(
                "INSERT INTO segments (transcript_id, idx, start_ms, end_ms, speaker_id, stream, text, words) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (tid, i, int(s.start_ms), int(s.end_ms), speaker_ids[s.speaker], StreamKind(s.stream).value, s.text, _words_to_json(s.words))
                    for i, s in enumerate(result.segments)
                ],
            )
            # segments reference speakers without ON DELETE CASCADE ordering guarantees: remove the old lines explicitly.
            old = [r[0] for r in c.execute("SELECT id FROM transcripts WHERE meeting_id = ? AND id <> ?", (meeting_id, tid))]
            for old_id in old:
                c.execute("DELETE FROM segments WHERE transcript_id = ?", (old_id,))
                c.execute("DELETE FROM speakers WHERE transcript_id = ?", (old_id,))
                c.execute("DELETE FROM transcripts WHERE id = ?", (old_id,))
            c.execute("UPDATE meetings SET updated_at = ? WHERE id = ?", (utc_now_iso(), meeting_id))
            return tid

    def _current_transcript_id(self, meeting_id: int) -> int | None:
        rows = self._read("SELECT id FROM transcripts WHERE meeting_id = ? AND is_current = 1", (meeting_id,))
        return rows[0][0] if rows else None

    def get_transcript_info(self, meeting_id: int) -> TranscriptInfo | None:
        rows = self._read(
            "SELECT t.*, (SELECT count(*) FROM segments s WHERE s.transcript_id = t.id) AS n FROM transcripts t"
            " WHERE t.meeting_id = ? AND t.is_current = 1",
            (meeting_id,),
        )
        if not rows:
            if not self._read("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)):
                raise NotFound(f"meeting {meeting_id}")
            return None
        r = rows[0]
        return TranscriptInfo(
            id=r["id"], meeting_id=r["meeting_id"], engine=r["engine"], model=r["model"], language=r["language"],
            diarized=bool(r["diarized"]), created_at=r["created_at"], segment_count=r["n"],
        )

    def get_segments(
        self,
        meeting_id: int,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        speaker: str | None = None,
        with_words: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[SegmentRow]:
        tid = self._current_transcript_id(meeting_id)
        if tid is None:
            if not self._read("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)):
                raise NotFound(f"meeting {meeting_id}")
            return []
        where = ["s.transcript_id = ?"]
        params: list[Any] = [tid]
        if start_ms is not None:
            where.append("s.end_ms >= ?")  # a line that is still being spoken at start_ms belongs to the range
            params.append(int(start_ms))
        if end_ms is not None:
            where.append("s.start_ms <= ?")
            params.append(int(end_ms))
        if speaker is not None and speaker.strip():
            where.append("(lower(p.key) = lower(?) OR lower(p.name) = lower(?))")
            params += [speaker.strip(), speaker.strip()]
        words_col = "s.words" if with_words else "NULL"
        rows = self._read(
            f"SELECT s.id, s.idx, s.start_ms, s.end_ms, s.speaker_id, p.key, p.name, s.stream, s.text, s.original_text, {words_col} AS words"
            f" FROM segments s JOIN speakers p ON p.id = s.speaker_id WHERE {' AND '.join(where)} ORDER BY s.start_ms, s.idx LIMIT ? OFFSET ?",
            [*params, -1 if limit is None else int(limit), max(0, int(offset))],
        )
        return [
            SegmentRow(
                id=r["id"], idx=r["idx"], start_ms=r["start_ms"], end_ms=r["end_ms"], speaker_id=r["speaker_id"],
                speaker_key=r["key"], speaker_name=r["name"], stream=StreamKind(r["stream"]), text=r["text"],
                is_edited=r["original_text"] is not None, words=_words_from_json(r["words"]),
            )
            for r in rows
        ]

    def update_segment_text(self, segment_id: int, text: str) -> None:
        text = text.strip()
        with self._write() as c:
            row = c.execute("SELECT text, original_text FROM segments WHERE id = ?", (segment_id,)).fetchone()
            if row is None:
                raise NotFound(f"segment {segment_id}")
            if text == row["text"]:
                return
            original = row["original_text"] if row["original_text"] is not None else row["text"]
            # Typing the engine's text back removes the 'edited' mark.
            c.execute("UPDATE segments SET text = ?, original_text = ? WHERE id = ?", (text, None if text == original else original, segment_id))

    def list_speakers(self, meeting_id: int) -> list[Speaker]:
        rows = self._read(
            "SELECT p.id, p.key, p.name FROM speakers p JOIN transcripts t ON t.id = p.transcript_id"
            " WHERE t.meeting_id = ? AND t.is_current = 1 ORDER BY p.id",
            (meeting_id,),
        )
        return [Speaker(id=r["id"], key=r["key"], name=r["name"]) for r in rows]

    def rename_speaker(self, meeting_id: int, speaker: str, new_name: str) -> Speaker:
        new_name = " ".join(new_name.split())
        if not new_name:
            raise StorageError("The speaker name cannot be empty.")
        wanted = speaker.strip().lower()
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            rows = c.execute(
                "SELECT p.id, p.key, p.name FROM speakers p JOIN transcripts t ON t.id = p.transcript_id"
                " WHERE t.meeting_id = ? AND t.is_current = 1 ORDER BY p.id",
                (meeting_id,),
            ).fetchall()
            match = next((r for r in rows if r["key"].lower() == wanted), None) or next((r for r in rows if r["name"].lower() == wanted), None)
            if match is None:
                raise NotFound(f"speaker {speaker!r} in meeting {meeting_id}")
            c.execute("UPDATE speakers SET name = ? WHERE id = ?", (new_name, match["id"]))
            c.execute("UPDATE meetings SET updated_at = ? WHERE id = ?", (utc_now_iso(), meeting_id))
            return Speaker(id=match["id"], key=match["key"], name=new_name)

    def set_lines_speaker(self, meeting_id: int, segment_ids: Sequence[int], speaker_id: int | None) -> Speaker:
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            rows = c.execute(
                "SELECT p.id, p.key, p.name, p.transcript_id FROM speakers p JOIN transcripts t ON t.id = p.transcript_id"
                " WHERE t.meeting_id = ? AND t.is_current = 1 ORDER BY p.id", (meeting_id,)).fetchall()
            match = next((r for r in rows if r["id"] == speaker_id), None)
            if not rows or (match is None and speaker_id is not None):
                raise NotFound(f"speaker {speaker_id} in meeting {meeting_id}")
            if match is None:
                n = 1 + max((int(r["key"][1:]) for r in rows if re.fullmatch(r"S\d+", r["key"])), default=0)
                key, name = f"S{n}", default_speaker_name(f"S{n}", "")
                new_id = c.execute("INSERT INTO speakers (transcript_id, key, name) VALUES (?, ?, ?)", (rows[0]["transcript_id"], key, name)).lastrowid
                target = Speaker(id=int(new_id), key=key, name=name)
            else:
                target = Speaker(id=match["id"], key=match["key"], name=match["name"])
            for segment_id in segment_ids:
                c.execute("UPDATE segments SET speaker_id = ? WHERE id = ? AND transcript_id = ?", (target.id, segment_id, rows[0]["transcript_id"]))
            c.execute("UPDATE meetings SET updated_at = ? WHERE id = ?", (utc_now_iso(), meeting_id))
            return target

    def merge_speakers(self, meeting_id: int, speaker_id: int, into_id: int) -> None:
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            known = {r["id"] for r in c.execute(
                "SELECT p.id FROM speakers p JOIN transcripts t ON t.id = p.transcript_id WHERE t.meeting_id = ? AND t.is_current = 1", (meeting_id,))}
            if speaker_id == into_id or not {speaker_id, into_id} <= known:
                raise NotFound(f"speakers {speaker_id} and {into_id} in meeting {meeting_id}")
            c.execute("UPDATE segments SET speaker_id = ? WHERE speaker_id = ?", (into_id, speaker_id))
            c.execute("DELETE FROM speakers WHERE id = ?", (speaker_id,))
            c.execute("UPDATE meetings SET updated_at = ? WHERE id = ?", (utc_now_iso(), meeting_id))

    # ------------------------------------------------------------------ summaries and templates

    @staticmethod
    def _summary_from_row(r: sqlite3.Row) -> SummaryRow:
        return SummaryRow(
            id=r["id"], meeting_id=r["meeting_id"], template_slug=r["template_slug"], template_name=r["template_name"],
            author=r["author"], source=r["source"], content_md=r["content_md"], created_at=r["created_at"],
        )

    def add_summary(self, meeting_id: int, content_md: str, *, author: str, source: str, template_slug: str | None = None) -> SummaryRow:
        if source not in ("mcp", "api", "app"):
            raise StorageError(f"Unknown summary source {source!r}.")
        if not content_md or not content_md.strip():
            raise StorageError("The summary is empty.")
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            slug = template_slug.strip() if template_slug and template_slug.strip() else None
            name = None
            if slug:
                t = c.execute("SELECT name FROM templates WHERE slug = ?", (slug,)).fetchone()
                name = t["name"] if t else None
            cur = c.execute(
                "INSERT INTO summaries (meeting_id, template_slug, template_name, author, source, content_md, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (meeting_id, slug, name, author or "", source, content_md, utc_now_iso()),
            )
            c.execute("UPDATE meetings SET updated_at = ? WHERE id = ?", (utc_now_iso(), meeting_id))
            return self._summary_from_row(c.execute("SELECT * FROM summaries WHERE id = ?", (cur.lastrowid,)).fetchone())

    def list_summaries(self, meeting_id: int) -> list[SummaryRow]:
        if not self._read("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)):
            raise NotFound(f"meeting {meeting_id}")
        return [self._summary_from_row(r) for r in self._read("SELECT * FROM summaries WHERE meeting_id = ? ORDER BY created_at, id", (meeting_id,))]

    def delete_summary(self, summary_id: int) -> None:
        with self._write() as c:
            if c.execute("DELETE FROM summaries WHERE id = ?", (summary_id,)).rowcount == 0:
                raise NotFound(f"summary {summary_id}")

    @staticmethod
    def _template_from_row(r: sqlite3.Row) -> TemplateRow:
        return TemplateRow(
            id=r["id"], slug=r["slug"], name=r["name"], description=r["description"], body=r["body"],
            is_default=bool(r["is_default"]), is_builtin=bool(r["is_builtin"]), updated_at=r["updated_at"],
        )

    def list_templates(self) -> list[TemplateRow]:
        return [self._template_from_row(r) for r in self._read("SELECT * FROM templates ORDER BY is_default DESC, is_builtin DESC, name COLLATE NOCASE, id")]

    def get_template(self, slug: str) -> TemplateRow:
        rows = self._read("SELECT * FROM templates WHERE slug = ?", (slug,))
        if not rows:
            raise NotFound(f"template {slug!r}")
        return self._template_from_row(rows[0])

    def save_template(self, slug: str, name: str, description: str, body: str, *, is_default: bool = False, is_builtin: bool | None = None) -> TemplateRow:
        """Insert or update by slug.

        extra: `is_builtin`. The protocol has no way to say "this is a built-in template", so: a NEW template
        is built-in when `is_builtin=True` is passed or when its slug is in BUILTIN_SLUGS ('default'). The
        text a built-in is first saved with (or any later save with is_builtin=True) is remembered as its
        original, which `reset_builtin_templates` restores.
        """
        slug = slug.strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
            raise StorageError("A template id may only contain a-z, 0-9 and '-'.")
        if not name.strip():
            raise StorageError("The template name cannot be empty.")
        if not body.strip():
            raise StorageError("The template text cannot be empty.")
        now = utc_now_iso()
        with self._write() as c:
            existing = c.execute("SELECT * FROM templates WHERE slug = ?", (slug,)).fetchone()
            has_default = c.execute("SELECT 1 FROM templates WHERE is_default = 1 AND slug <> ?", (slug,)).fetchone() is not None
            make_default = bool(is_default) or not has_default  # there is always exactly one default
            if make_default:
                c.execute("UPDATE templates SET is_default = 0 WHERE slug <> ?", (slug,))
            if existing is None:
                builtin = bool(is_builtin) if is_builtin is not None else slug in BUILTIN_SLUGS
                c.execute(
                    "INSERT INTO templates (slug, name, description, body, is_default, is_builtin, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (slug, name.strip(), description, body, int(make_default), int(builtin), now),
                )
                remember = builtin
            else:
                builtin = bool(existing["is_builtin"]) or bool(is_builtin)
                c.execute(
                    "UPDATE templates SET name = ?, description = ?, body = ?, is_default = ?, is_builtin = ?, updated_at = ? WHERE slug = ?",
                    (name.strip(), description, body, int(make_default), int(builtin), now, slug),
                )
                remember = bool(is_builtin)
            if remember:
                c.execute(
                    "INSERT INTO app_state (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (_PRISTINE_PREFIX + slug, json.dumps({"name": name.strip(), "description": description, "body": body}, ensure_ascii=False)),
                )
            return self._template_from_row(c.execute("SELECT * FROM templates WHERE slug = ?", (slug,)).fetchone())

    def delete_template(self, slug: str) -> None:
        with self._write() as c:
            row = c.execute("SELECT * FROM templates WHERE slug = ?", (slug,)).fetchone()
            if row is None:
                raise NotFound(f"template {slug!r}")
            if row["is_builtin"]:
                raise StorageError("This template comes with the app and cannot be deleted.")
            if row["is_default"]:
                raise StorageError("This is the default template. Make another template the default first.")
            c.execute("DELETE FROM templates WHERE slug = ?", (slug,))

    def reset_builtin_templates(self) -> None:
        """Put every built-in template back to the text it was first installed with (re-creating a missing one)."""
        now = utc_now_iso()
        with self._write() as c:
            for r in c.execute("SELECT key, value FROM app_state WHERE key LIKE ?", (_PRISTINE_PREFIX + "%",)).fetchall():
                slug = r["key"][len(_PRISTINE_PREFIX):]
                try:
                    d = json.loads(r["value"])
                    name, description, body = str(d["name"]), str(d["description"]), str(d["body"])
                except (ValueError, KeyError, TypeError):
                    continue
                if c.execute("SELECT 1 FROM templates WHERE slug = ?", (slug,)).fetchone():
                    c.execute("UPDATE templates SET name = ?, description = ?, body = ?, is_builtin = 1, updated_at = ? WHERE slug = ?", (name, description, body, now, slug))
                else:
                    has_default = c.execute("SELECT 1 FROM templates WHERE is_default = 1").fetchone() is not None
                    c.execute(
                        "INSERT INTO templates (slug, name, description, body, is_default, is_builtin, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?)",
                        (slug, name, description, body, int(not has_default), now),
                    )

    # ------------------------------------------------------------------ search

    def search(self, query: str, *, include_private: bool = True, limit: int = 50) -> list[SearchHit]:
        q = fts_query(query)
        if not q or limit <= 0:
            return []
        private = f" AND m.uid NOT IN {_IN_BIN}" + ("" if include_private else " AND m.is_private = 0")
        hits: list[tuple[float, int, SearchHit]] = []
        seg = self._read(
            "SELECT m.id AS mid, m.title, m.started_at, sg.id AS ref, sg.start_ms,"
            " snippet(segments_fts, 0, '[[', ']]', '…', 16) AS snip, bm25(segments_fts) AS rank"
            " FROM segments_fts JOIN segments sg ON sg.id = segments_fts.rowid JOIN transcripts tr ON tr.id = sg.transcript_id"
            " JOIN meetings m ON m.id = tr.meeting_id"
            f" WHERE segments_fts MATCH ? AND tr.is_current = 1{private} ORDER BY rank LIMIT ?",
            (q, limit),
        )
        for r in seg:
            hits.append((r["rank"], 1, SearchHit(r["mid"], r["title"], r["started_at"], "segment", r["ref"], r["start_ms"], r["snip"])))
        summ = self._read(
            "SELECT m.id AS mid, m.title, m.started_at, su.id AS ref,"
            " snippet(summaries_fts, 0, '[[', ']]', '…', 16) AS snip, bm25(summaries_fts) AS rank"
            " FROM summaries_fts JOIN summaries su ON su.id = summaries_fts.rowid JOIN meetings m ON m.id = su.meeting_id"
            f" WHERE summaries_fts MATCH ?{private} ORDER BY rank LIMIT ?",
            (q, limit),
        )
        for r in summ:
            hits.append((r["rank"], 2, SearchHit(r["mid"], r["title"], r["started_at"], "summary", r["ref"], None, r["snip"])))
        meet = self._read(
            "SELECT m.id AS mid, m.title, m.started_at,"
            " snippet(meetings_fts, -1, '[[', ']]', '…', 16) AS snip, bm25(meetings_fts) AS rank"
            " FROM meetings_fts JOIN meetings m ON m.id = meetings_fts.rowid"
            f" WHERE meetings_fts MATCH ?{private} ORDER BY rank LIMIT ?",
            (q, limit),
        )
        for r in meet:
            hits.append((r["rank"], 0, SearchHit(r["mid"], r["title"], r["started_at"], "meeting", r["mid"], None, r["snip"])))
        hits.sort(key=lambda h: (h[0], h[1], -h[2].meeting_id))
        return [h[2] for h in hits[:limit]]

    # ------------------------------------------------------------------ jobs

    def create_job(self, job: NewJob) -> JobInfo:
        if not job.engine_plan:
            raise StorageError("A job needs at least one engine.")
        if job.initial_state not in (JobState.QUEUED, JobState.NEEDS_OK):
            raise StorageError("A new job starts as queued or needs_ok.")
        now = utc_now_iso()
        with self._write() as c:
            self._require_meeting(c, job.meeting_id)
            c.execute(
                f"UPDATE jobs SET state = 'cancelled', stage = NULL, progress = NULL, next_attempt_at = NULL, reason = ?, updated_at = ?"
                f" WHERE meeting_id = ? AND state IN {_ACTIVE_SQL}",
                (ReasonCode.CANCELLED.value, now, job.meeting_id),
            )
            cur = c.execute(
                "INSERT INTO jobs (meeting_id, state, engine, model, engine_plan, attempt, max_attempts, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (job.meeting_id, JobState(job.initial_state).value, job.engine_plan[0], job.model or "", json.dumps(list(job.engine_plan)),
                 int(job.max_attempts), now, now),
            )
            return self._job_from_row(c.execute("SELECT * FROM jobs WHERE id = ?", (cur.lastrowid,)).fetchone())

    def get_job(self, job_id: int) -> JobInfo:
        rows = self._read("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not rows:
            raise NotFound(f"job {job_id}")
        return self._job_from_row(rows[0])

    def list_jobs(self, *, active_only: bool = True) -> list[JobInfo]:
        where = f" WHERE meeting_id NOT IN (SELECT id FROM meetings WHERE uid IN {_IN_BIN})"
        if active_only:
            where += f" AND state IN {_ACTIVE_SQL}"
        return [self._job_from_row(r) for r in self._read(f"SELECT * FROM jobs{where} ORDER BY id")]

    def update_job(
        self,
        job_id: int,
        *,
        state: JobState | None = None,
        stage: JobStage | None = None,
        progress: float | None = None,
        engine: str | None = None,
        model: str | None = None,
        attempt: int | None = None,
        next_attempt_at: str | None = None,
        reason: ReasonCode | None = None,
        reason_detail: str | None = None,
        fallback_from: str | None = None,
        upload_ok: bool | None = None,
        engine_plan: Sequence[str] | None = None,
        clear_reason: bool = False,
    ) -> JobInfo:
        """None = leave unchanged, with these rules that keep a row consistent:
        - a state other than RUNNING clears stage and progress; a state other than RETRY_WAIT clears next_attempt_at;
        - a new stage without a progress value clears the progress (unknown: show a busy bar)."""
        with self._write() as c:
            row = c.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise NotFound(f"job {job_id}")
            v: dict[str, Any] = {}
            if state is not None:
                v["state"] = JobState(state).value
            new_state = v.get("state", row["state"])
            if stage is not None:
                v["stage"] = JobStage(stage).value
                if progress is None and v["stage"] != row["stage"]:
                    v["progress"] = None
            if progress is not None:
                v["progress"] = min(1.0, max(0.0, float(progress)))
            if new_state != JobState.RUNNING.value:
                v["stage"] = None
                v["progress"] = None
            if engine is not None:
                v["engine"] = engine
            if model is not None:
                v["model"] = model
            if attempt is not None:
                v["attempt"] = max(0, int(attempt))
            if next_attempt_at is not None:
                v["next_attempt_at"] = next_attempt_at
            if new_state != JobState.RETRY_WAIT.value:
                v["next_attempt_at"] = None
            if clear_reason:
                v["reason"] = None
                v["reason_detail"] = ""
            if reason is not None:
                v["reason"] = ReasonCode(reason).value
                if reason_detail is None and not clear_reason:
                    v.setdefault("reason_detail", "")
            if reason_detail is not None:
                v["reason_detail"] = reason_detail[:4000]
            if fallback_from is not None:
                v["fallback_from"] = fallback_from
            if upload_ok is not None:
                v["upload_ok"] = int(bool(upload_ok))
            if engine_plan is not None:
                v["engine_plan"] = json.dumps(list(engine_plan))
            v["updated_at"] = utc_now_iso()
            cols = ", ".join(f"{k} = ?" for k in v)
            c.execute(f"UPDATE jobs SET {cols} WHERE id = ?", [*v.values(), job_id])
            return self._job_from_row(c.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())

    # ------------------------------------------------------------------ state and events

    def get_state(self, key: str) -> str | None:
        rows = self._read("SELECT value FROM app_state WHERE key = ?", (key,))
        return rows[0][0] if rows else None

    def set_state(self, key: str, value: str) -> None:
        with self._write() as c:
            c.execute("INSERT INTO app_state (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))

    def add_events(self, meeting_id: int, events: Sequence[MeetingEvent]) -> None:
        with self._write() as c:
            self._require_meeting(c, meeting_id)
            self._insert_events(c, meeting_id, events)


def _safe_size(path: Path) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0
