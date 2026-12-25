"""Plain-text export (ST-6): the transcript only, one line per segment.

OWNER: C.
"""
from __future__ import annotations

from .render import ExportData, format_started, format_time, transcript_text


def render_text(data: ExportData) -> str:
    row = data.detail.row
    title = " ".join(row.title.split()) or "Meeting"
    head = f"{title}\n{format_started(row.started_at)}, {format_time(row.duration_ms)}\n\n"
    if data.transcript is None:
        return head + "This meeting has no transcript yet.\n"
    if not data.segments:
        return head + "The transcript is empty: no speech was found.\n"
    return head + transcript_text(data.segments) + "\n"
