"""JSON export (ST-6): meeting, speakers, segments with words, summaries, events.

OWNER: C.
"""
from __future__ import annotations

import json
from typing import Any

from .render import ExportData, format_time

EXPORT_SCHEMA_VERSION = 1


def build_json(data: ExportData) -> dict[str, Any]:
    row = data.detail.row
    info = data.transcript
    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "meeting": {
            "id": row.id,
            "uid": row.uid,
            "title": row.title,
            "started_at": row.started_at,
            "duration_ms": row.duration_ms,
            "duration": format_time(row.duration_ms),
            "tags": list(row.tags),
            "notes": data.detail.notes,
            "is_private": row.is_private,
            "consent_given": row.consent_given,
            "was_recovered": row.was_recovered,
            "status": str(row.status),
            "audio_state": str(row.audio_state),
        },
        "transcript": None
        if info is None
        else {
            "engine": info.engine,
            "model": info.model,
            "language": info.language,
            "diarized": info.diarized,
            "created_at": info.created_at,
            "segment_count": len(data.segments),
        },
        "speakers": [{"key": s.key, "name": s.name} for s in data.detail.speakers],
        "segments": [
            {
                "id": s.id,
                "idx": s.idx,
                "start_ms": s.start_ms,
                "end_ms": s.end_ms,
                "start": format_time(s.start_ms),
                "speaker_key": s.speaker_key,
                "speaker": s.speaker_name,
                "stream": str(s.stream),
                "text": s.text,
                "is_edited": s.is_edited,
                "words": [
                    {"start_ms": w.start_ms, "end_ms": w.end_ms, "text": w.text, "prob": w.prob} for w in s.words
                ],
            }
            for s in data.segments
        ],
        "summaries": [
            {
                "id": s.id,
                "template_slug": s.template_slug,
                "template_name": s.template_name,
                "author": s.author,
                "source": s.source,
                "created_at": s.created_at,
                "content_md": s.content_md,
            }
            for s in data.summaries
        ],
        "events": [
            {
                "t_ms": e.t_ms,
                "time": format_time(e.t_ms),
                "kind": e.kind,
                "stream": None if e.stream is None else str(e.stream),
                "detail": dict(e.detail),
            }
            for e in data.detail.events
        ],
    }


def render_json(data: ExportData) -> str:
    return json.dumps(build_json(data), ensure_ascii=False, indent=2, default=str) + "\n"
