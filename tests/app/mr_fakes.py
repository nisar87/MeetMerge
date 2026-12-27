"""Fakes for owner D's tests: an in-memory Repository, a scripted recorder, a job queue without
workers, a connector without MCP, in-memory settings and secrets. They implement the protocols of
`meetmerge.contracts`, so D's tests do not depend on the packages of owners A, B and C.
"""
from __future__ import annotations

import copy
import itertools
import threading
from dataclasses import replace
from pathlib import Path
from typing import Callable, Sequence

from meetmerge.app.services import AudioOps, StorageOps
from meetmerge.contracts.connector import ConnectorError, CopyPayload, SetupBlock, SetupGuide
from meetmerge.contracts.jobs import JobChanged
from meetmerge.contracts.recorder import (
    AudioDevice,
    DeviceList,
    RecorderError,
    RecorderErrorCode,
    RecorderState,
    RecordingResult,
    RecordingStopped,
    StartRequest,
    StateChanged,
    StreamFile,
)
from meetmerge.contracts.settings import SECRET_MCP_HTTP_TOKEN, Settings
from meetmerge.contracts.storage import BinnedMeeting, MeetingFilter, NewJob, NotFound, StorageError, StorageStats
from meetmerge.contracts.types import (
    ACTIVE_JOB_STATES,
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
    Segment,
    SegmentRow,
    Speaker,
    StreamKind,
    SummaryRow,
    TemplateRow,
    TestResult,
    TestStep,
    TranscriptInfo,
    TranscriptResult,
    utc_now_iso,
)

DEFAULT_TEMPLATE_BODY = "Write a summary of this meeting.\n\n## Overview\n2 to 4 sentences.\n\n## Questions asked\nWho asked, what, and the answer if given. [H:MM:SS]\n"


# --------------------------------------------------------------------------- repository


class MemoryRepository:
    """The Repository protocol kept in dictionaries. Status rules as in ARCHITECTURE 6.3."""

    def __init__(self, audio_root: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self.meetings: dict[int, dict] = {}
        self.binned: dict[int, str] = {}
        self.transcripts: dict[int, dict] = {}  # meeting_id -> {'info', 'speakers', 'segments'}
        self.summaries: dict[int, SummaryRow] = {}
        self.templates: dict[str, TemplateRow] = {}
        self.jobs: dict[int, JobInfo] = {}
        self.state: dict[str, str] = {}
        self.audio_root = audio_root
        self.version = 0
        self.closed = False
        self.fail_writes = False  # set True to make every write raise StorageError

    def _write(self) -> None:
        if self.fail_writes:
            raise StorageError("database is locked")
        self.version += 1

    # ---- lifecycle
    def close(self) -> None:
        self.closed = True

    def data_version(self) -> int:
        return self.version

    def stats(self) -> StorageStats:
        return StorageStats(len(self.meetings), sum(m["audio_bytes"] for m in self.meetings.values()), 4096, 148 * 1024**3)

    # ---- meetings
    def create_meeting(self, uid, title, started_at, *, is_private=False, consent_given=False) -> int:
        with self._lock:
            self._write()
            mid = next(self._ids)
            self.meetings[mid] = dict(
                id=mid, uid=uid, title=title, started_at=started_at, duration_ms=0, tags=(), notes="", is_private=is_private,
                consent_given=consent_given, was_recovered=False, rec_state="recording", audio_state=AudioState.JOURNAL,
                audio_bytes=0, audio_deleted_at=None, stop_reason="", events=[], audio_dir="")
            return mid

    def _m(self, meeting_id: int) -> dict:
        try:
            if meeting_id in self.binned:
                raise KeyError
            return self.meetings[meeting_id]
        except KeyError:
            raise NotFound(f"meeting {meeting_id}") from None

    def finish_recording(self, meeting_id, result: RecordingResult) -> None:
        with self._lock:
            m = self._m(meeting_id)
            self._write()
            m.update(rec_state="saving", duration_ms=result.duration_ms, was_recovered=result.was_recovered,
                     stop_reason=result.stop_reason, events=list(result.events), audio_dir=str(result.folder))

    def set_audio_final(self, meeting_id, result: RecordingResult) -> None:
        with self._lock:
            m = self._m(meeting_id)
            self._write()
            m.update(rec_state="done", audio_state=AudioState.FINAL, audio_bytes=1_500_000, audio_dir=str(result.folder))

    def mark_audio_missing(self, meeting_id) -> None:
        with self._lock:
            m = self._m(meeting_id)
            self._write()
            m.update(rec_state="done", audio_state=AudioState.MISSING)

    def _status(self, m: dict) -> tuple[MeetingStatus, JobInfo | None]:
        jobs = sorted((j for j in self.jobs.values() if j.meeting_id == m["id"]), key=lambda j: j.id)
        newest = jobs[-1] if jobs else None
        active = newest if newest and newest.state in ACTIVE_JOB_STATES else None
        if m["rec_state"] == "recording":
            return MeetingStatus.RECORDING, active
        if m["rec_state"] == "saving":
            return MeetingStatus.SAVING, active
        if m["id"] in self.transcripts:
            return MeetingStatus.READY, active
        if active:
            return MeetingStatus(active.state.value), active
        return MeetingStatus.NOT_TRANSCRIBED, None

    def _row(self, m: dict) -> MeetingRow:
        status, active = self._status(m)
        tr = self.transcripts.get(m["id"])
        return MeetingRow(
            id=m["id"], uid=m["uid"], title=m["title"], started_at=m["started_at"], duration_ms=m["duration_ms"],
            tags=tuple(m["tags"]), is_private=m["is_private"], consent_given=m["consent_given"], was_recovered=m["was_recovered"],
            audio_state=m["audio_state"], status=status, has_transcript=tr is not None,
            engine_used=tr["info"].engine if tr else None, model_used=tr["info"].model if tr else None, active_job=active,
            summary_count=sum(1 for s in self.summaries.values() if s.meeting_id == m["id"]))

    def get_meeting_by_uid(self, uid):
        with self._lock:
            return next((self._row(m) for m in self.meetings.values() if m["uid"] == uid), None)

    def list_meetings(self, flt: MeetingFilter = MeetingFilter()):
        with self._lock:
            rows = [self._row(m) for m in self.meetings.values() if m["id"] not in self.binned]
            if flt.text:
                ids = {h.meeting_id for h in self.search(flt.text, include_private=flt.include_private, limit=10_000)}
                rows = [r for r in rows if r.id in ids]
            if flt.statuses:
                rows = [r for r in rows if r.status in flt.statuses]
            if flt.tag:
                rows = [r for r in rows if flt.tag in r.tags]
            if not flt.include_private:
                rows = [r for r in rows if not r.is_private]
            rows.sort(key=lambda r: (r.started_at, r.id), reverse=True)
            return rows[flt.offset: flt.offset + flt.limit]

    def count_meetings(self, flt: MeetingFilter = MeetingFilter()) -> int:
        return len(self.list_meetings(replace(flt, limit=10**9, offset=0)))

    def get_meeting(self, meeting_id) -> MeetingDetail:
        with self._lock:
            m = self._m(meeting_id)
            tr = self.transcripts.get(meeting_id)
            return MeetingDetail(row=self._row(m), notes=m["notes"], audio_dir=m["audio_dir"],
                                 speakers=tuple(tr["speakers"]) if tr else (), language=tr["info"].language if tr else None,
                                 events=tuple(m["events"]))

    def update_meeting(self, meeting_id, *, title=None, tags=None, notes=None, is_private=None, consent_given=None) -> MeetingRow:
        with self._lock:
            m = self._m(meeting_id)
            self._write()
            if title is not None:
                m["title"] = title
            if tags is not None:
                m["tags"] = tuple(tags)
            if notes is not None:
                m["notes"] = notes
            if consent_given is not None:
                m["consent_given"] = consent_given
            if is_private is not None:
                m["is_private"] = is_private
                if is_private:
                    for j in list(self.jobs.values()):
                        if j.meeting_id == meeting_id and j.engine != "local" and j.state in (
                                JobState.QUEUED, JobState.NEEDS_OK, JobState.RETRY_WAIT):
                            self.jobs[j.id] = replace(j, engine="local", engine_plan=("local",), state=JobState.QUEUED,
                                                      reason=ReasonCode.PRIVATE_LOCAL, next_attempt_at=None)
            return self._row(m)

    def bin_meeting(self, meeting_id) -> None:
        with self._lock:
            self._m(meeting_id)
            self._write()
            self.binned[meeting_id] = utc_now_iso()

    def restore_meeting(self, meeting_id) -> None:
        with self._lock:
            self._write()
            self.binned.pop(meeting_id, None)

    def list_bin(self):
        with self._lock:
            return [BinnedMeeting(self._row(self.meetings[i]), when) for i, when in reversed(self.binned.items())]

    def purge_bin(self, days: int = 30) -> int:
        return 0

    def delete_meeting(self, meeting_id) -> None:
        with self._lock:
            m = self.meetings.get(meeting_id) or self._m(meeting_id)
            if m["rec_state"] == "recording":
                raise StorageError("meeting is being recorded")
            self._write()
            del self.meetings[meeting_id]
            self.binned.pop(meeting_id, None)
            self.transcripts.pop(meeting_id, None)
            for sid in [s.id for s in self.summaries.values() if s.meeting_id == meeting_id]:
                del self.summaries[sid]
            for jid in [j.id for j in self.jobs.values() if j.meeting_id == meeting_id]:
                del self.jobs[jid]

    def delete_audio(self, meeting_id) -> None:
        with self._lock:
            m = self._m(meeting_id)
            if m["rec_state"] == "recording" or any(j.meeting_id == meeting_id and j.state == JobState.RUNNING for j in self.jobs.values()):
                raise StorageError("meeting is busy")
            self._write()
            m.update(audio_state=AudioState.DELETED, audio_bytes=0, audio_deleted_at=utc_now_iso())

    def meetings_for_retention(self, older_than_days):
        from datetime import UTC, datetime, timedelta

        limit = (datetime.now(UTC) - timedelta(days=older_than_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return [self._row(m) for m in self.meetings.values() if m["audio_state"] == AudioState.FINAL and m["started_at"] < limit]

    def list_tags(self):
        return sorted({t for m in self.meetings.values() for t in m["tags"]})

    def unfinished_recordings(self):
        return [self._row(m) for m in self.meetings.values() if m["rec_state"] in ("recording", "saving")]

    # ---- transcript
    def save_transcript(self, meeting_id, job_id, result: TranscriptResult, me_name) -> int:
        with self._lock:
            self._m(meeting_id)
            self._write()
            tid = next(self._ids)
            speakers = []
            for key in result.speakers:
                name = me_name if key == "me" else "Others" if key == "others" else f"Speaker {key[1:]}"
                speakers.append(Speaker(next(self._ids), key, name))
            by_key = {s.key: s for s in speakers}
            segments = [SegmentRow(next(self._ids), i, s.start_ms, s.end_ms, by_key[s.speaker].id, s.speaker, by_key[s.speaker].name,
                                   s.stream, s.text, False, s.words) for i, s in enumerate(result.segments)]
            info = TranscriptInfo(tid, meeting_id, result.engine, result.model, result.language, result.diarized, utc_now_iso(), len(segments))
            self.transcripts[meeting_id] = {"info": info, "speakers": speakers, "segments": segments}
            return tid

    def get_transcript_info(self, meeting_id):
        tr = self.transcripts.get(meeting_id)
        return tr["info"] if tr else None

    def get_segments(self, meeting_id, *, start_ms=None, end_ms=None, speaker=None, with_words=False, limit=None, offset=0):
        tr = self.transcripts.get(meeting_id)
        if not tr:
            return []
        segs = list(tr["segments"])
        if start_ms is not None:
            segs = [s for s in segs if s.end_ms >= start_ms]
        if end_ms is not None:
            segs = [s for s in segs if s.start_ms <= end_ms]
        if speaker:
            segs = [s for s in segs if speaker.lower() in (s.speaker_key.lower(), s.speaker_name.lower())]
        segs = segs[offset:]
        return segs[:limit] if limit is not None else segs

    def update_segment_text(self, segment_id, text) -> None:
        with self._lock:
            for tr in self.transcripts.values():
                for i, s in enumerate(tr["segments"]):
                    if s.id == segment_id:
                        self._write()
                        tr["segments"][i] = replace(s, text=text, is_edited=True)
                        return
            raise NotFound(f"segment {segment_id}")

    def list_speakers(self, meeting_id):
        tr = self.transcripts.get(meeting_id)
        return list(tr["speakers"]) if tr else []

    def rename_speaker(self, meeting_id, speaker, new_name) -> Speaker:
        with self._lock:
            tr = self.transcripts.get(meeting_id)
            if not tr:
                raise NotFound("no transcript")
            for i, sp in enumerate(tr["speakers"]):
                if speaker.lower() in (sp.key.lower(), sp.name.lower()):
                    self._write()
                    new = replace(sp, name=new_name)
                    tr["speakers"][i] = new
                    tr["segments"] = [replace(s, speaker_name=new_name) if s.speaker_id == sp.id else s for s in tr["segments"]]
                    return new
            raise NotFound(f"speaker {speaker}")

    def set_lines_speaker(self, meeting_id, segment_ids, speaker_id) -> Speaker:
        tr = self.transcripts[meeting_id]
        self._write()
        if speaker_id is None:
            n = 1 + max(int(s.key[1:]) for s in tr["speakers"] if s.key[1:].isdigit())
            tr["speakers"].append(Speaker(next(self._ids), f"S{n}", f"Speaker {n}"))
            speaker_id = tr["speakers"][-1].id
        sp = next(s for s in tr["speakers"] if s.id == speaker_id)
        tr["segments"] = [replace(s, speaker_id=sp.id, speaker_key=sp.key, speaker_name=sp.name) if s.id in segment_ids else s for s in tr["segments"]]
        return sp

    def merge_speakers(self, meeting_id, speaker_id, into_id) -> None:
        tr = self.transcripts[meeting_id]
        self.set_lines_speaker(meeting_id, [s.id for s in tr["segments"] if s.speaker_id == speaker_id], into_id)
        tr["speakers"] = [s for s in tr["speakers"] if s.id != speaker_id]

    # ---- summaries and templates
    def add_summary(self, meeting_id, content_md, *, author, source, template_slug=None) -> SummaryRow:
        with self._lock:
            self._m(meeting_id)
            self._write()
            tpl = self.templates.get(template_slug or "")
            row = SummaryRow(next(self._ids), meeting_id, template_slug, tpl.name if tpl else None, author, source, content_md, utc_now_iso())
            self.summaries[row.id] = row
            return row

    def list_summaries(self, meeting_id):
        return sorted((s for s in self.summaries.values() if s.meeting_id == meeting_id), key=lambda s: (s.created_at, s.id), reverse=True)

    def delete_summary(self, summary_id) -> None:
        with self._lock:
            if summary_id not in self.summaries:
                raise NotFound(f"summary {summary_id}")
            self._write()
            del self.summaries[summary_id]

    def list_templates(self):
        return sorted(self.templates.values(), key=lambda t: (not t.is_builtin, t.name.lower()))

    def get_template(self, slug):
        try:
            return self.templates[slug]
        except KeyError:
            raise NotFound(f"template {slug}") from None

    def save_template(self, slug, name, description, body, *, is_default=False, is_builtin=None) -> TemplateRow:
        with self._lock:
            self._write()
            old = self.templates.get(slug)
            if is_default:
                for k, t in list(self.templates.items()):
                    self.templates[k] = replace(t, is_default=False)
            row = TemplateRow(old.id if old else next(self._ids), slug, name, description, body,
                              is_default,
                              old.is_builtin if old else False, utc_now_iso())
            self.templates[slug] = row
            return row

    def delete_template(self, slug) -> None:
        with self._lock:
            t = self.get_template(slug)
            if t.is_builtin:
                raise StorageError("builtin template")
            self._write()
            del self.templates[slug]

    def reset_builtin_templates(self) -> None:
        with self._lock:
            self._write()
            old = self.templates.get("default")
            self.templates["default"] = TemplateRow(old.id if old else next(self._ids), "default", "Default summary", "",
                                                    DEFAULT_TEMPLATE_BODY, old.is_default if old else True, True, utc_now_iso())

    # ---- search
    def search(self, query, *, include_private=True, limit=50):
        words = [w.lower() for w in query.split() if w]
        hits: list[SearchHit] = []
        if not words:
            return hits

        def snippet(text: str) -> str | None:
            low = text.lower()
            if not all(w in low for w in words):
                return None
            i = low.index(words[0])
            a, b = max(0, i - 30), min(len(text), i + len(words[0]) + 40)
            return ("…" if a else "") + text[a:i] + "[[" + text[i:i + len(words[0])] + "]]" + text[i + len(words[0]):b] + ("…" if b < len(text) else "")

        for m in self.meetings.values():
            if m["is_private"] and not include_private:
                continue
            tr = self.transcripts.get(m["id"])
            for s in tr["segments"] if tr else ():
                sn = snippet(s.text)
                if sn:
                    hits.append(SearchHit(m["id"], m["title"], m["started_at"], "segment", s.id, s.start_ms, sn))
            for su in self.summaries.values():
                sn = snippet(su.content_md) if su.meeting_id == m["id"] else None
                if sn:
                    hits.append(SearchHit(m["id"], m["title"], m["started_at"], "summary", su.id, None, sn))
            sn = snippet(" ".join([m["title"], m["notes"], " ".join(m["tags"])]))
            if sn:
                hits.append(SearchHit(m["id"], m["title"], m["started_at"], "meeting", m["id"], None, sn))
        return hits[:limit]

    # ---- jobs
    def create_job(self, job: NewJob) -> JobInfo:
        with self._lock:
            self._m(job.meeting_id)
            self._write()
            for j in list(self.jobs.values()):
                if j.meeting_id == job.meeting_id and j.state in ACTIVE_JOB_STATES:
                    self.jobs[j.id] = replace(j, state=JobState.CANCELLED)
            now = utc_now_iso()
            info = JobInfo(next(self._ids), job.meeting_id, job.initial_state, None, None, job.engine_plan[0], job.model,
                           tuple(job.engine_plan), 0, job.max_attempts, None, None, "", None, False, now, now)
            self.jobs[info.id] = info
            return info

    def get_job(self, job_id) -> JobInfo:
        try:
            return self.jobs[job_id]
        except KeyError:
            raise NotFound(f"job {job_id}") from None

    def list_jobs(self, *, active_only=True):
        jobs = sorted(self.jobs.values(), key=lambda j: j.id)
        return [j for j in jobs if j.state in ACTIVE_JOB_STATES] if active_only else jobs

    def update_job(self, job_id, *, state=None, stage=None, progress=None, engine=None, model=None, attempt=None,
                   next_attempt_at=None, reason=None, reason_detail=None, fallback_from=None, upload_ok=None,
                   engine_plan=None, clear_reason=False) -> JobInfo:
        with self._lock:
            j = self.get_job(job_id)
            self._write()
            changes = {k: v for k, v in dict(state=state, stage=stage, progress=progress, engine=engine, model=model, attempt=attempt,
                                             next_attempt_at=next_attempt_at, reason=reason, reason_detail=reason_detail,
                                             fallback_from=fallback_from, upload_ok=upload_ok).items() if v is not None}
            if engine_plan is not None:
                changes["engine_plan"] = tuple(engine_plan)
            if clear_reason:
                changes.update(reason=None, reason_detail="")
            if state is not None and state != JobState.RUNNING:
                changes.setdefault("stage", None)
                changes.setdefault("progress", None)
            changes["updated_at"] = utc_now_iso()
            self.jobs[job_id] = replace(j, **changes)
            return self.jobs[job_id]

    # ---- state and events
    def get_state(self, key):
        return self.state.get(key)

    def set_state(self, key, value) -> None:
        self._write()
        self.state[key] = value

    def add_events(self, meeting_id, events: Sequence[MeetingEvent]) -> None:
        self._write()
        self._m(meeting_id)["events"].extend(events)


# --------------------------------------------------------------------------- settings and secrets


class MemorySettingsStore:
    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or Settings()
        self._subs: list[Callable[[Settings], None]] = []
        self.saves = 0
        self.fail_with: Exception | None = None
        self.load_problem: str | None = None

    def load(self) -> Settings:
        return copy.deepcopy(self._settings)

    def save(self, settings: Settings) -> None:
        if self.fail_with:
            raise self.fail_with
        self._settings = copy.deepcopy(settings)
        self.saves += 1
        for cb in list(self._subs):
            cb(copy.deepcopy(self._settings))

    def last_load_problem(self):
        return self.load_problem

    def subscribe(self, callback):
        self._subs.append(callback)
        return lambda: self._subs.remove(callback) if callback in self._subs else None


class MemorySecrets:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value) -> None:
        self.values[name] = value

    def delete(self, name) -> None:
        self.values.pop(name, None)


# --------------------------------------------------------------------------- recorder


DEVICES = DeviceList(
    outputs=(AudioDevice("out-1", "Headphones (Jabra Evolve)", StreamKind.SYSTEM, True, 48000, 2),
             AudioDevice("out-2", "Speakers (Realtek Audio)", StreamKind.SYSTEM, False, 48000, 2)),
    inputs=(AudioDevice("in-1", "Microphone (Jabra Evolve)", StreamKind.MIC, True, 48000, 1),
            AudioDevice("in-2", "Microphone (USB headset)", StreamKind.MIC, False, 48000, 1)),
)


def make_result(uid: str, folder: Path, duration_ms: int = 52_000, *, stop_reason: str = "user", final: bool = False,
                recovered: bool = False, events: tuple[MeetingEvent, ...] = ()) -> RecordingResult:
    suffix = ".flac" if final else ".wav"
    frames = duration_ms * 16
    return RecordingResult(
        meeting_uid=uid, folder=folder, started_at=utc_now_iso(), sample_rate=16000, duration_ms=duration_ms,
        streams=(StreamFile(StreamKind.SYSTEM, folder / f"system{suffix}", frames, -12.0, True),
                 StreamFile(StreamKind.MIC, folder / f"mic{suffix}", frames, -20.0, True)),
        events=events, stop_reason=stop_reason, was_recovered=recovered, is_final=final)


class FakeRecorder:
    """A RecorderControl that records nothing. Events are sent by the test with `emit`, on the calling
    thread, or by start/stop themselves."""

    def __init__(self) -> None:
        self._state = RecorderState.IDLE
        self._listeners: list[Callable] = []
        self.requests: list[StartRequest] = []
        self.fail_start: RecorderError | None = None
        self.devices = DEVICES
        self.preview: tuple[str, str] | None = None
        self.tones: list[tuple[str, float]] = []
        self.closed = False
        self.duration_ms = 52_000
        self.calls: list[str] = []
        self._request: StartRequest | None = None

    def state(self) -> RecorderState:
        return self._state

    def subscribe(self, listener):
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def emit(self, event) -> None:
        for listener in list(self._listeners):
            listener(event)

    def _set(self, state: RecorderState, elapsed: int = 0) -> None:
        self._state = state
        self.emit(StateChanged(state, self._request.meeting_uid if self._request else None, elapsed))

    def list_devices(self) -> DeviceList:
        return self.devices

    def start(self, request: StartRequest) -> None:
        self.calls.append("start")
        if self._state != RecorderState.IDLE:
            raise RecorderError(RecorderErrorCode.ALREADY_RECORDING)
        self.requests.append(request)
        if self.fail_start:
            raise self.fail_start
        self._request = request
        self._set(RecorderState.STARTING)
        self._set(RecorderState.RECORDING)

    def pause(self) -> None:
        self.calls.append("pause")
        self._set(RecorderState.PAUSED, 5000)

    def resume(self) -> None:
        self.calls.append("resume")
        self._set(RecorderState.RECORDING, 5000)

    def stop(self) -> RecordingResult:
        self.calls.append("stop")
        if self._request is None:
            raise RecorderError(RecorderErrorCode.NOT_RECORDING)
        return self.finish("user")

    def finish(self, stop_reason: str) -> RecordingResult:
        """End the recording as the real recorder does: STOPPING, RecordingStopped, IDLE."""
        request = self._request
        self._set(RecorderState.STOPPING, self.duration_ms)
        result = make_result(request.meeting_uid, request.folder, self.duration_ms, stop_reason=stop_reason)
        self.emit(RecordingStopped(result))
        self._request = None
        self._state = RecorderState.IDLE
        self.emit(StateChanged(RecorderState.IDLE, None, 0))
        return result

    def start_preview(self, system_device_id="", mic_device_id="") -> None:
        self.preview = (system_device_id, mic_device_id)

    def stop_preview(self) -> None:
        self.preview = None

    def play_test_tone(self, device_id="", seconds=2.0) -> None:
        self.tones.append((device_id, seconds))

    def close(self) -> None:
        self.closed = True


# --------------------------------------------------------------------------- job queue


class FakeQueue:
    """JobQueueControl without workers: jobs are rows in the repository; the test moves them."""

    def __init__(self, repo: MemoryRepository, settings_store: MemorySettingsStore) -> None:
        self.repo, self.settings_store = repo, settings_store
        self._listeners: list[Callable] = []
        self.started = False
        self.shut_down = False
        self.recording_active: bool | None = None
        self.enqueued: list[tuple[int, str | None, str | None]] = []
        self.test_result = TestResult(True, "local_ok", "", (), 14.0)
        self.tested: list[str] = []
        self.calls: list[tuple[str, int]] = []

    def start(self) -> None:
        self.started, self.shut_down = True, False

    def shutdown(self, timeout_s: float = 10.0) -> None:
        self.shut_down = True

    def subscribe(self, listener):
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def emit(self, job: JobInfo, *, transcript_saved=False, fell_back=False) -> None:
        for listener in list(self._listeners):
            listener(JobChanged(job, transcript_saved, fell_back))

    def enqueue(self, meeting_id, *, engine=None, model=None) -> JobInfo:
        s = self.settings_store.load()
        self.enqueued.append((meeting_id, engine, model))
        row = self.repo.get_meeting(meeting_id).row
        plan = (engine,) if engine else tuple(dict.fromkeys([s.transcription.default_engine, *s.transcription.fallback_order]))
        if row.is_private:
            plan = ("local",)
        first = plan[0]
        model = model or (s.engine.local.model if first == "local" else s.engine.remote.model)
        state = JobState.NEEDS_OK if first == "remote" and s.transcription.ask_before_upload else JobState.QUEUED
        job = self.repo.create_job(NewJob(meeting_id, plan, model, s.transcription.max_attempts, state))
        self.emit(job)
        return job

    def _update(self, name: str, job_id: int, **changes) -> JobInfo:
        self.calls.append((name, job_id))
        job = self.repo.update_job(job_id, **changes)
        self.emit(job)
        return job

    def approve_upload(self, job_id, approved) -> JobInfo:
        if approved:
            return self._update("approve", job_id, state=JobState.QUEUED, upload_ok=True)
        return self._update("decline", job_id, state=JobState.QUEUED, engine="local", engine_plan=("local",))

    def retry_now(self, job_id) -> JobInfo:
        return self._update("retry_now", job_id, state=JobState.QUEUED, attempt=0, clear_reason=True)

    def use_local(self, job_id) -> JobInfo:
        return self._update("use_local", job_id, state=JobState.QUEUED, engine="local", engine_plan=("local",), clear_reason=True)

    def cancel(self, job_id) -> JobInfo:
        return self._update("cancel", job_id, state=JobState.CANCELLED)

    def list_jobs(self, *, active_only=True):
        return self.repo.list_jobs(active_only=active_only)

    def set_recording_active(self, active) -> None:
        self.recording_active = active

    def test_engine(self, engine_id, on_step=None) -> TestResult:
        self.tested.append(engine_id)
        if on_step:
            for step in ("send", "run", "get"):
                on_step(step)
        return self.test_result

    # helpers for tests
    def run(self, job_id: int, stage: JobStage, progress: float | None = None) -> JobInfo:
        job = self.repo.update_job(job_id, state=JobState.RUNNING, stage=stage, progress=progress, attempt=max(1, self.repo.get_job(job_id).attempt))
        self.emit(job)
        return job

    def finish(self, job_id: int, result: TranscriptResult, me_name: str = "Me") -> JobInfo:
        job = self.repo.get_job(job_id)
        self.repo.save_transcript(job.meeting_id, job_id, result, me_name)
        job = self.repo.update_job(job_id, state=JobState.DONE)
        self.emit(job, transcript_saved=True)
        return job


# --------------------------------------------------------------------------- connector


class FakeHttpHandle:
    def __init__(self, settings_store: MemorySettingsStore) -> None:
        self._store = settings_store
        self.running = False
        self.starts = 0
        self.stops = 0
        self.fail: ConnectorError | None = None

    def start(self) -> None:
        if self.fail:
            raise self.fail
        self.running = True
        self.starts += 1

    def stop(self) -> None:
        self.running = False
        self.stops += 1

    def is_running(self) -> bool:
        return self.running

    def url(self) -> str:
        return f"http://127.0.0.1:{self._store.load().mcp.http.port}/mcp"


class FakeConnector:
    def __init__(self, repo: MemoryRepository, settings_store: MemorySettingsStore, secrets: MemorySecrets) -> None:
        self.repo, self.settings_store, self.secrets = repo, settings_store, secrets
        self.handle = FakeHttpHandle(settings_store)
        self.stdio_result = TestResult(True, "mcp_ok", "meetings=3")
        self.http_result = TestResult(True, "http_ok", "meetings=3", (TestStep("up", True), TestStep("refuses", True), TestStep("ok", True, "meetings=3")))
        self.templates_installed = 0
        self.large = False
        self._tokens = itertools.count(1)

    def render_export(self, meeting_id, fmt) -> str:
        d = self.repo.get_meeting(meeting_id)
        lines = [f"[{s.start_ms // 1000}] {s.speaker_name}: {s.text}" for s in self.repo.get_segments(meeting_id)]
        return f"# {d.row.title} ({fmt})\n" + "\n".join(lines)

    def export_meeting(self, meeting_id, fmt, dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(self.render_export(meeting_id, fmt), encoding="utf-8")
        return dest

    def build_copy_for_ai(self, meeting_id, template_slug=None) -> CopyPayload:
        body = self.repo.templates[template_slug].body if template_slug in self.repo.templates else ""
        if template_slug is None:
            default = next((t for t in self.repo.templates.values() if t.is_default), None)
            body = default.body if default else ""
        text = body + "\n" + self.render_export(meeting_id, "txt")
        chars = 400_000 if self.large else len(text)
        return CopyPayload(text, chars, chars // 4, self.large)

    def setup_guides(self):
        exe = r"C:\Apps\MeetMerge\.venv\Scripts\meetmerge-mcp.exe"
        return [
            SetupGuide("claude_desktop", "Claude Desktop", "", (
                "Open Claude Desktop. Go to Settings, Developer, Edit Config.", 'Add this to the file, inside "mcpServers": {block:0}',
                "Close Claude Desktop completely and open it again.", 'Ask: "List my meetings."'),
                (SetupBlock("Config", '"meetmerge": {\n  "command": "' + exe.replace("\\", "\\\\") + '",\n  "args": []\n}'),)),
            SetupGuide("claude_code", "Claude Code", "", ("Open a terminal and run this command: {block:0}", 'Start Claude Code and ask: "List my meetings."'),
                       (SetupBlock("Command", f'claude mcp add --scope user meetmerge -- "{exe}"'),)),
            SetupGuide("chatgpt", "ChatGPT", "", ('Turn on the web connector and "Let other devices connect" above.',
                                                  "Use a tunnel tool to give this address a public https address: {block:0}",
                                                  "In ChatGPT, add a custom MCP server with the public address: {block:1}", 'Ask: "List my meetings."'),
                       (SetupBlock("Address", "http://127.0.0.1:8765/mcp"), SetupBlock("Public address", "https://<public name>/t/<token>/mcp")),
                       warning="ChatGPT connects from the internet, so it needs a public https address for this PC."),
            SetupGuide("other", "Other", "", ("In your assistant's MCP settings, add a local (stdio) server with this command: {block:0}",
                                              "In your assistant's MCP settings, add a server with this address and this header: {block:1}"),
                       (SetupBlock("Command", exe), SetupBlock("Address and header", "http://127.0.0.1:8765/mcp\nAuthorization: Bearer <token>"))),
        ]

    def http_server(self) -> FakeHttpHandle:
        return self.handle

    def ensure_http_token(self) -> str:
        token = self.secrets.get(SECRET_MCP_HTTP_TOKEN)
        if not token:
            token = self.new_http_token()
        return token

    def new_http_token(self) -> str:
        token = f"test-token-{next(self._tokens)}"
        self.secrets.set(SECRET_MCP_HTTP_TOKEN, token)
        return token

    def test_stdio(self) -> TestResult:
        return self.stdio_result

    def test_http(self, on_step=None) -> TestResult:
        if on_step:
            for step in ("up", "refuses", "ok"):
                on_step(step)
        return self.http_result

    def install_builtin_templates(self) -> None:
        self.templates_installed += 1
        if not self.repo.templates:
            self.repo.reset_builtin_templates()


# --------------------------------------------------------------------------- audio / storage functions


class FakeAudio:
    """find_interrupted / recover_folder / finalize_recording, scripted."""

    def __init__(self) -> None:
        self.interrupted: list[Path] = []
        self.recover_results: dict[str, RecordingResult | None] = {}
        self.finalized: list[Path] = []
        self.fail_finalize = False

    def find_interrupted(self, audio_root: Path) -> list[Path]:
        return list(self.interrupted)

    def recover_folder(self, folder: Path):
        return self.recover_results.get(folder.name)

    def finalize_recording(self, folder: Path) -> RecordingResult:
        if self.fail_finalize:
            raise OSError("disk error")
        self.finalized.append(folder)
        return make_result(folder.name, folder, final=True)

    def ops(self) -> AudioOps:
        return AudioOps(self.find_interrupted, self.recover_folder, self.finalize_recording)


class FakeStorageOps:
    def __init__(self) -> None:
        self.retention_runs = 0
        self.moves: list[tuple[Path, Path]] = []
        self.empties: list[Path] = []
        self.fail_move = False

    def run_retention(self, repo, settings) -> int:
        self.retention_runs += 1
        return 0

    def move_home(self, old: Path, new: Path, on_progress) -> None:
        if self.fail_move:
            raise OSError("copy failed")
        on_progress(1, 2)
        on_progress(2, 2)
        self.moves.append((old, new))

    def start_empty(self, new: Path) -> None:
        self.empties.append(new)

    def ops(self) -> StorageOps:
        return StorageOps(self.run_retention, self.move_home, self.start_empty)


# --------------------------------------------------------------------------- sample data


def sample_transcript(engine: str = "local", model: str = "small", lines: int = 6) -> TranscriptResult:
    texts = [
        ("me", StreamKind.MIC, "Good afternoon. Can you hear me?"),
        ("S1", StreamKind.SYSTEM, "Yes, we can hear you. Let us start with the price."),
        ("S2", StreamKind.SYSTEM, "Before that, one question. Is the support fee included in the yearly price?"),
        ("me", StreamKind.MIC, "Yes, support is included for the first year."),
        ("S1", StreamKind.SYSTEM, "Good. We need a quote for 40 users, and we need the invoice by Friday."),
        ("S2", StreamKind.SYSTEM, "Please also send the list of what the support covers."),
    ]
    segs = []
    for i in range(lines):
        key, stream, text = texts[i % len(texts)]
        start = 4000 + i * 6000
        segs.append(Segment(start, start + 5000, key, stream, text))
    return TranscriptResult(1, engine, model, "en", 52 * 60_000, True, tuple(segs), ("me", "S1", "S2"), {})


def add_meeting(repo: MemoryRepository, title: str, *, started_at: str | None = None, duration_ms: int = 52 * 60_000,
                transcript: bool = False, private: bool = False, tags: tuple[str, ...] = (), recovered: bool = False,
                audio_dir: Path | None = None, lines: int = 6) -> int:
    """A finished meeting (audio final), optionally with a transcript."""
    uid = f"20261225-1430{len(repo.meetings):02d}-abc{len(repo.meetings):03d}"
    mid = repo.create_meeting(uid, title, started_at or utc_now_iso(), is_private=private)
    folder = audio_dir or Path("nowhere") / uid
    repo.finish_recording(mid, make_result(uid, folder, duration_ms, recovered=recovered, stop_reason="recovered" if recovered else "user"))
    repo.set_audio_final(mid, make_result(uid, folder, duration_ms, final=True))
    if tags:
        repo.update_meeting(mid, tags=tags)
    if transcript:
        repo.save_transcript(mid, None, sample_transcript(lines=lines), "Me")
    return mid
