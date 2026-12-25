"""Shared text helpers: time formatting, transcript line layout, and loading one meeting for export.

Used by the export formats, by Copy for AI and by the MCP tools, so a transcript line looks the
same everywhere:  [H:MM:SS] Name: text

OWNER: C.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Sequence

from ..contracts.storage import Repository
from ..contracts.types import MeetingDetail, SegmentRow, SummaryRow, TranscriptInfo

_TIME_RE = re.compile(r"^\s*\[?\s*(?:(\d+):)?(?:(\d+):)?(\d+(?:[.,]\d+)?)\s*\]?\s*$")


def format_time(ms: int, *, millis: bool = False) -> str:
    """Milliseconds from the start of the meeting as 'H:MM:SS' (hours are not padded: '0:04:09', '12:00:01').

    With `millis=True` a fraction is added when the time is not a whole second ('0:04:09.350').
    The value is cut, not rounded, so a line never shows a time later than its real start.
    """
    ms = max(0, int(ms))
    total_s, frac = divmod(ms, 1000)
    h, rest = divmod(total_s, 3600)
    m, s = divmod(rest, 60)
    text = f"{h}:{m:02d}:{s:02d}"
    if millis and frac:
        text += f".{frac:03d}"
    return text


def parse_time(text: str | int | float) -> int:
    """'H:MM:SS', 'MM:SS' or seconds (a fraction is allowed), with or without square brackets -> milliseconds.

    Raises ValueError with a plain sentence for anything else.
    """
    if isinstance(text, bool):
        raise ValueError("A time must look like 1:02:03, 12:34 or a number of seconds.")
    if isinstance(text, (int, float)):
        if text < 0:
            raise ValueError("A time cannot be negative.")
        return int(round(float(text) * 1000))
    m = _TIME_RE.match(text)
    if not m:
        raise ValueError(f"'{text[:40]}' is not a time. Use H:MM:SS, MM:SS or a number of seconds.")
    first, second, last = m.group(1), m.group(2), m.group(3)
    seconds = float(last.replace(",", "."))
    if first is not None and second is not None:
        hours, minutes = int(first), int(second)
    elif first is not None:
        hours, minutes = 0, int(first)
    else:
        hours, minutes = 0, 0
    if (first is not None) and seconds >= 60:
        raise ValueError(f"'{text[:40]}' is not a time: seconds must be below 60.")
    if (second is not None) and minutes >= 60:
        raise ValueError(f"'{text[:40]}' is not a time: minutes must be below 60.")
    return int(round((hours * 3600 + minutes * 60 + seconds) * 1000))


def format_line(segment: SegmentRow) -> str:
    """One transcript line: '[H:MM:SS] Name: text'. Line breaks inside the text become spaces."""
    text = " ".join(segment.text.split())
    return f"[{format_time(segment.start_ms)}] {segment.speaker_name}: {text}"


def transcript_text(segments: Iterable[SegmentRow]) -> str:
    return "\n".join(format_line(s) for s in segments)


def format_duration_words(ms: int) -> str:
    """'1 h 05 min', '12 min', '40 s': for the facts line of an export."""
    total_s = max(0, int(ms)) // 1000
    h, rest = divmod(total_s, 3600)
    m, s = divmod(rest, 60)
    if h:
        return f"{h} h {m:02d} min"
    if m:
        return f"{m} min"
    return f"{s} s"


def format_started(started_at: str) -> str:
    """UTC ISO text -> local date and time 'YYYY-MM-DD HH:MM'. Falls back to the stored text."""
    try:
        dt = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return str(started_at)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def speaker_names(segments: Sequence[SegmentRow], detail: MeetingDetail | None = None) -> list[str]:
    """Display names in order of first appearance; speakers without a line come last."""
    names: list[str] = []
    for s in segments:
        if s.speaker_name not in names:
            names.append(s.speaker_name)
    if detail is not None:
        for sp in detail.speakers:
            if sp.name not in names:
                names.append(sp.name)
    return names


@dataclass(frozen=True, slots=True)
class ExportData:
    """Everything the export formats need about one meeting."""

    detail: MeetingDetail
    transcript: TranscriptInfo | None
    segments: tuple[SegmentRow, ...]
    summaries: tuple[SummaryRow, ...]


def load_export_data(repo: Repository, meeting_id: int, *, with_words: bool = False) -> ExportData:
    """Read one meeting. Raises contracts.storage.NotFound for an unknown id."""
    detail = repo.get_meeting(meeting_id)
    info = repo.get_transcript_info(meeting_id)
    segments = tuple(repo.get_segments(meeting_id, with_words=with_words)) if info is not None else ()
    summaries = tuple(repo.list_summaries(meeting_id))
    return ExportData(detail=detail, transcript=info, segments=segments, summaries=summaries)
