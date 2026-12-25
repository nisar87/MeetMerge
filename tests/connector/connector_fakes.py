"""Test doubles for owner C's tests: an in-memory Repository, settings store and secret store, and a
`seed` function that fills ANY Repository (the fake or the real SQLite one) through the protocol only.

The fake implements the parts of contracts.storage.Repository that the connector and export use.
"""
from __future__ import annotations

import copy
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Sequence

from meetmerge.contracts.recorder import RecordingResult, StreamFile
from meetmerge.contracts.settings import Settings
from meetmerge.contracts.storage import MeetingFilter, NotFound, StorageError
from meetmerge.contracts.types import (
    AudioState,
    MeetingDetail,
    MeetingEvent,
    MeetingRow,
    MeetingStatus,
    SearchHit,
    Segment,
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


class FakeSettingsStore:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self.loads = 0

    def load(self) -> Settings:
        self.loads += 1
        return copy.deepcopy(self.settings)

    def save(self, settings: Settings) -> None:
        self.settings = copy.deepcopy(settings)

    def last_load_problem(self) -> str | None:
        return None

    def subscribe(self, callback: Callable[[Settings], None]) -> Callable[[], None]:
        return lambda: None


class FakeSecretStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


def _speaker_name(key: str, me_name: str) -> str:
    if key == "me":
        return me_name or "Me"
    if key == "others":
        return "Others"
    if key.startswith("S") and key[1:].isdigit():
        return f"Speaker {int(key[1:])}"
    return key


class FakeRepository:
    """In-memory Repository. `leaky=True` makes list and search ignore the private filter, to prove that
    the tools hide private meetings by themselves as well."""

    def __init__(self, home: Path | None = None, *, leaky: bool = False) -> None:
        self._home = home or Path(".")
        self._lock = threading.RLock()
        self._leaky = leaky
        self._next = 1
        self._meetings: dict[int, dict] = {}
        self._templates: dict[str, TemplateRow] = {}
        self._version = 0
        self.closed = False

    # ---- helpers
    def _id(self) -> int:
        self._next += 1
        return self._next - 1

    def _m(self, meeting_id: int) -> dict:
        try:
            return self._meetings[meeting_id]
        except KeyError:
            raise NotFound(f"meeting {meeting_id}") from None

    def _row(self, m: dict) -> MeetingRow:
        has_t = m["transcript"] is not None
        if m["rec_state"] == "recording":
            status = MeetingStatus.RECORDING
        elif m["rec_state"] == "saving":
            status = MeetingStatus.SAVING
        elif has_t:
            status = MeetingStatus.READY
        else:
            status = MeetingStatus.NOT_TRANSCRIBED
        return MeetingRow(
            id=m["id"], uid=m["uid"], title=m["title"], started_at=m["started_at"], duration_ms=m["duration_ms"],
            tags=tuple(m["tags"]), is_private=m["is_private"], consent_given=m["consent_given"], was_recovered=False,
            audio_state=m["audio_state"], status=status, has_transcript=has_t,
            engine_used=m["transcript"]["info"].engine if has_t else None,
            model_used=m["transcript"]["info"].model if has_t else None,
            active_job=None, summary_count=len(m["summaries"]),
        )

    # ---- lifecycle
    def close(self) -> None:
        self.closed = True

    def data_version(self) -> int:
        return self._version

    # ---- meetings
    def create_meeting(self, uid: str, title: str, started_at: str, *, is_private: bool = False, consent_given: bool = False) -> int:
        with self._lock:
            mid = self._id()
            self._meetings[mid] = dict(
                id=mid, uid=uid, title=title, started_at=started_at, duration_ms=0, tags=[], notes="",
                is_private=is_private, consent_given=consent_given, rec_state="recording",
                audio_state=AudioState.JOURNAL, transcript=None, summaries=[], events=[],
            )
            self._version += 1
            return mid

    def finish_recording(self, meeting_id: int, result: RecordingResult) -> None:
        with self._lock:
            m = self._m(meeting_id)
            m["duration_ms"] = result.duration_ms
            m["rec_state"] = "saving"
            m["events"] = list(result.events)

    def set_audio_final(self, meeting_id: int, result: RecordingResult) -> None:
        with self._lock:
            m = self._m(meeting_id)
            m["rec_state"] = "done"
            m["audio_state"] = AudioState.FINAL

    def add_events(self, meeting_id: int, events: Sequence[MeetingEvent]) -> None:
        with self._lock:
            self._m(meeting_id)["events"].extend(events)

    def _filtered(self, flt: MeetingFilter) -> list[dict]:
        out = []
        for m in self._meetings.values():
            row = self._row(m)
            if not flt.include_private and m["is_private"] and not self._leaky:
                continue
            if flt.statuses and row.status not in flt.statuses:
                continue
            if flt.tag and flt.tag.lower() not in [t.lower() for t in m["tags"]]:
                continue
            if flt.date_from and m["started_at"] < flt.date_from:
                continue
            if flt.date_to:
                top = flt.date_to + "T23:59:59Z" if len(flt.date_to) <= 10 else flt.date_to
                if m["started_at"] > top:
                    continue
            out.append(m)
        out.sort(key=lambda m: (m["started_at"], m["id"]), reverse=True)
        return out

    def list_meetings(self, flt: MeetingFilter = MeetingFilter()) -> list[MeetingRow]:
        with self._lock:
            rows = self._filtered(flt)
            return [self._row(m) for m in rows[flt.offset : flt.offset + flt.limit]]

    def count_meetings(self, flt: MeetingFilter = MeetingFilter()) -> int:
        with self._lock:
            return len(self._filtered(flt))

    def get_meeting(self, meeting_id: int) -> MeetingDetail:
        with self._lock:
            m = self._m(meeting_id)
            t = m["transcript"]
            return MeetingDetail(
                row=self._row(m), notes=m["notes"], audio_dir=str(self._home / "audio" / m["uid"]),
                speakers=tuple(t["speakers"]) if t else (), language=t["info"].language if t else None,
                events=tuple(m["events"]),
            )

    def get_meeting_by_uid(self, uid: str) -> MeetingRow | None:
        with self._lock:
            for m in self._meetings.values():
                if m["uid"] == uid:
                    return self._row(m)
            return None

    def update_meeting(self, meeting_id: int, *, title=None, tags=None, notes=None, is_private=None, consent_given=None) -> MeetingRow:
        with self._lock:
            m = self._m(meeting_id)
            if title is not None:
                if not title.strip():
                    raise StorageError("The title cannot be empty.")
                m["title"] = title.strip()
            if tags is not None:
                m["tags"] = list(dict.fromkeys("-".join(str(t).split()) for t in tags if str(t).strip()))
            if notes is not None:
                m["notes"] = notes
            if is_private is not None:
                m["is_private"] = bool(is_private)
            if consent_given is not None:
                m["consent_given"] = bool(consent_given)
            self._version += 1
            return self._row(m)

    # ---- transcript
    def save_transcript(self, meeting_id: int, job_id: int | None, result: TranscriptResult, me_name: str) -> int:
        with self._lock:
            m = self._m(meeting_id)
            tid = self._id()
            keys: list[str] = []
            for k in [*result.speakers, *(s.speaker for s in result.segments)]:
                if k not in keys:
                    keys.append(k)
            speakers = [Speaker(id=self._id(), key=k, name=_speaker_name(k, me_name)) for k in keys]
            by_key = {s.key: s for s in speakers}
            segments = [
                dict(id=self._id(), idx=i, start_ms=s.start_ms, end_ms=s.end_ms, speaker_key=s.speaker,
                     stream=StreamKind(s.stream), text=s.text, words=tuple(s.words), speaker_id=by_key[s.speaker].id)
                for i, s in enumerate(result.segments)
            ]
            info = TranscriptInfo(id=tid, meeting_id=meeting_id, engine=result.engine, model=result.model,
                                  language=result.language, diarized=result.diarized, created_at=utc_now_iso(),
                                  segment_count=len(segments))
            m["transcript"] = dict(info=info, speakers=speakers, segments=segments)
            self._version += 1
            return tid

    def get_transcript_info(self, meeting_id: int) -> TranscriptInfo | None:
        with self._lock:
            t = self._m(meeting_id)["transcript"]
            return t["info"] if t else None

    def get_segments(self, meeting_id: int, *, start_ms=None, end_ms=None, speaker=None, with_words=False, limit=None, offset=0) -> list[SegmentRow]:
        with self._lock:
            t = self._m(meeting_id)["transcript"]
            if not t:
                return []
            names = {s.key: s.name for s in t["speakers"]}
            rows = []
            for s in sorted(t["segments"], key=lambda s: (s["start_ms"], s["idx"])):
                if start_ms is not None and s["end_ms"] < start_ms:
                    continue
                if end_ms is not None and s["start_ms"] > end_ms:
                    continue
                if speaker and speaker.strip().lower() not in (s["speaker_key"].lower(), names[s["speaker_key"]].lower()):
                    continue
                rows.append(SegmentRow(
                    id=s["id"], idx=s["idx"], start_ms=s["start_ms"], end_ms=s["end_ms"], speaker_id=s["speaker_id"],
                    speaker_key=s["speaker_key"], speaker_name=names[s["speaker_key"]], stream=s["stream"], text=s["text"],
                    is_edited=False, words=s["words"] if with_words else (),
                ))
            rows = rows[offset:]
            return rows if limit is None else rows[:limit]

    def list_speakers(self, meeting_id: int) -> list[Speaker]:
        with self._lock:
            t = self._m(meeting_id)["transcript"]
            return list(t["speakers"]) if t else []

    def rename_speaker(self, meeting_id: int, speaker: str, new_name: str) -> Speaker:
        with self._lock:
            t = self._m(meeting_id)["transcript"]
            wanted = speaker.strip().lower()
            for i, s in enumerate(t["speakers"] if t else []):
                if s.key.lower() == wanted or s.name.lower() == wanted:
                    t["speakers"][i] = replace(s, name=" ".join(new_name.split()))
                    self._version += 1
                    return t["speakers"][i]
            raise NotFound(f"speaker in meeting {meeting_id}")

    # ---- summaries and templates
    def add_summary(self, meeting_id: int, content_md: str, *, author: str, source: str, template_slug: str | None = None) -> SummaryRow:
        with self._lock:
            m = self._m(meeting_id)
            if not content_md.strip():
                raise StorageError("The summary is empty.")
            t = self._templates.get(template_slug or "")
            row = SummaryRow(id=self._id(), meeting_id=meeting_id, template_slug=template_slug or None,
                             template_name=t.name if t else None, author=author, source=source,
                             content_md=content_md, created_at=utc_now_iso())
            m["summaries"].append(row)
            self._version += 1
            return row

    def list_summaries(self, meeting_id: int) -> list[SummaryRow]:
        with self._lock:
            return list(self._m(meeting_id)["summaries"])

    def delete_summary(self, summary_id: int) -> None:
        with self._lock:
            for m in self._meetings.values():
                for s in m["summaries"]:
                    if s.id == summary_id:
                        m["summaries"].remove(s)
                        return
            raise NotFound(f"summary {summary_id}")

    def list_templates(self) -> list[TemplateRow]:
        with self._lock:
            return sorted(self._templates.values(), key=lambda t: (not t.is_default, t.name.lower()))

    def get_template(self, slug: str) -> TemplateRow:
        with self._lock:
            try:
                return self._templates[slug]
            except KeyError:
                raise NotFound(f"template {slug}") from None

    def save_template(self, slug: str, name: str, description: str, body: str, *, is_default: bool = False, is_builtin: bool | None = None) -> TemplateRow:
        with self._lock:
            old = self._templates.get(slug)
            make_default = is_default or not any(t.is_default for s, t in self._templates.items() if s != slug)
            if make_default:
                for s, t in list(self._templates.items()):
                    self._templates[s] = replace(t, is_default=False)
            row = TemplateRow(id=old.id if old else self._id(), slug=slug, name=name, description=description, body=body,
                              is_default=make_default, is_builtin=old.is_builtin if old else slug == "default",
                              updated_at=utc_now_iso())
            self._templates[slug] = row
            self._version += 1
            return row

    def delete_template(self, slug: str) -> None:
        with self._lock:
            if slug not in self._templates:
                raise NotFound(f"template {slug}")
            del self._templates[slug]

    # ---- search
    def search(self, query: str, *, include_private: bool = True, limit: int = 50) -> list[SearchHit]:
        words = [w.lower() for w in query.split()]
        if not words:
            return []

        def snippet(text: str) -> str | None:
            low = text.lower()
            if not all(w in low for w in words):
                return None
            i = low.find(words[0])
            return text[max(0, i - 30) : i] + "[[" + text[i : i + len(words[0])] + "]]" + text[i + len(words[0]) : i + 60]

        hits: list[SearchHit] = []
        with self._lock:
            for m in self._meetings.values():
                if m["is_private"] and not include_private and not self._leaky:
                    continue
                snip = snippet(" ".join([m["title"], m["notes"], " ".join(m["tags"])]))
                if snip:
                    hits.append(SearchHit(m["id"], m["title"], m["started_at"], "meeting", m["id"], None, snip))
                for s in (m["transcript"] or {}).get("segments", []):
                    snip = snippet(s["text"])
                    if snip:
                        hits.append(SearchHit(m["id"], m["title"], m["started_at"], "segment", s["id"], s["start_ms"], snip))
                for s in m["summaries"]:
                    snip = snippet(s.content_md)
                    if snip:
                        hits.append(SearchHit(m["id"], m["title"], m["started_at"], "summary", s.id, None, snip))
        return hits[:limit]

    def __getattr__(self, name: str):  # any other protocol method: not needed by owner C
        raise NotImplementedError(f"FakeRepository.{name} is not implemented")


# --------------------------------------------------------------------------- seeding through the protocol

PRIVATE_WORD = "zebrafinch"  # appears only in the private meeting
PUBLIC_WORD = "marmalade"  # appears only in the public meeting
LONG_SEGMENTS = 2700  # one line every 4 seconds for 3 hours
LONG_TIE_AT_MS = 4_000_000  # several lines of the long meeting start at this very millisecond


def _finish(repo, home: Path, meeting_id: int, uid: str, duration_ms: int, events: Sequence[MeetingEvent] = ()) -> None:
    folder = Path(home) / "audio" / uid[:4] / uid
    streams = (
        StreamFile(StreamKind.SYSTEM, folder / "system.flac", duration_ms * 16, -12.0, True),
        StreamFile(StreamKind.MIC, folder / "mic.flac", duration_ms * 16, -20.0, True),
    )
    result = RecordingResult(meeting_uid=uid, folder=folder, started_at="2026-12-01T09:00:00Z", sample_rate=16000,
                             duration_ms=duration_ms, streams=streams, events=tuple(events), stop_reason="user", is_final=True)
    repo.finish_recording(meeting_id, result)
    repo.set_audio_final(meeting_id, result)


def _result(segments: list[Segment], duration_ms: int, speakers: tuple[str, ...]) -> TranscriptResult:
    return TranscriptResult(schema_version=1, engine="local", model="small", language="en", duration_ms=duration_ms,
                            diarized=True, segments=tuple(segments), speakers=speakers, stats={})


def seed(repo, home: Path) -> SimpleNamespace:
    """Four meetings: public (ready), private (ready), long (3 hours, ready), empty (not transcribed)."""
    from meetmerge.connector.templates import install_builtin_templates

    install_builtin_templates(repo)

    # public
    public = repo.create_meeting("20261201-090000-aaaaaa", "Kickoff with Acme", "2026-12-01T09:00:00Z")
    _finish(repo, home, public, "20261201-090000-aaaaaa", 65_000, [
        MeetingEvent(t_ms=30_000, kind="device_changed", stream=StreamKind.SYSTEM, detail={"old_name": "Headset", "new_name": "Speakers"}),
    ])
    segs = [
        Segment(1_200, 4_800, "S1", StreamKind.SYSTEM, "Good morning everyone.",
                (Word(1_200, 1_500, "Good", 0.98), Word(1_500, 2_000, "morning", 0.97), Word(2_000, 2_600, "everyone.", 0.9))),
        Segment(5_100, 6_000, "me", StreamKind.MIC, "Morning."),
        Segment(7_000, 12_500, "S1", StreamKind.SYSTEM, f"Can the report be exported to Excel? We like {PUBLIC_WORD}."),
        Segment(13_000, 16_000, "me", StreamKind.MIC, "Yes, from the next release."),
        Segment(20_400, 27_000, "S2", StreamKind.SYSTEM, "The export must handle fifty thousand rows by the end of March."),
        Segment(40_000, 44_000, "me", StreamKind.MIC, "I will send the price list by Friday."),
        Segment(61_000, 64_000, "S2", StreamKind.SYSTEM, "Thanks, bye."),
    ]
    repo.save_transcript(public, None, _result(segs, 65_000, ("me", "S1", "S2")), "Me")
    repo.update_meeting(public, tags=["acme", "kickoff"], notes="Bring the price list.")
    repo.add_summary(public, "## Overview\n\nKickoff. Export to Excel was asked for. [0:00:07]", author="Claude", source="mcp", template_slug="default")

    # private
    private = repo.create_meeting("20261202-100000-bbbbbb", "Salary talk", "2026-12-02T10:00:00Z", is_private=True)
    _finish(repo, home, private, "20261202-100000-bbbbbb", 20_000)
    repo.save_transcript(private, None, _result([
        Segment(1_000, 5_000, "S1", StreamKind.SYSTEM, f"This is confidential: the code name is {PRIVATE_WORD}."),
        Segment(6_000, 9_000, "me", StreamKind.MIC, "Understood."),
    ], 20_000, ("me", "S1")), "Me")
    repo.add_summary(private, f"Private summary about {PRIVATE_WORD}. [0:00:01]", author="Claude", source="mcp")

    # long: 3 hours
    long_id = repo.create_meeting("20261203-110000-cccccc", "Quarterly review", "2026-12-03T11:00:00Z")
    duration = 3 * 3600 * 1000
    _finish(repo, home, long_id, "20261203-110000-cccccc", duration)
    long_segs: list[Segment] = []
    for i in range(LONG_SEGMENTS):
        start = i * 4000
        if LONG_TIE_AT_MS <= start < LONG_TIE_AT_MS + 4 * 4000:
            start = LONG_TIE_AT_MS  # four lines with exactly the same start time
        speaker = ("me", "S1", "S2")[i % 3]
        stream = StreamKind.MIC if speaker == "me" else StreamKind.SYSTEM
        long_segs.append(Segment(start, start + 3500, speaker, stream,
                                 f"Line number {i:04d} of the quarterly review, with enough words to look like real speech in a meeting."))
    long_segs.sort(key=lambda s: s.start_ms)
    repo.save_transcript(long_id, None, _result(long_segs, duration, ("me", "S1", "S2")), "Me")

    # empty
    empty = repo.create_meeting("20261204-120000-dddddd", "Not transcribed yet", "2026-12-04T12:00:00Z")
    _finish(repo, home, empty, "20261204-120000-dddddd", 5_000)

    return SimpleNamespace(public=public, private=private, long=long_id, empty=empty)
