"""Markdown export (ST-6): title, facts, notes, summaries, transcript.

OWNER: C.
"""
from __future__ import annotations

from .render import ExportData, format_duration_words, format_line, format_started, format_time, speaker_names


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def render_markdown(data: ExportData) -> str:
    row = data.detail.row
    out: list[str] = [f"# {_one_line(row.title) or 'Meeting'}", ""]

    out.append(f"- Date: {format_started(row.started_at)}")
    out.append(f"- Duration: {format_time(row.duration_ms)} ({format_duration_words(row.duration_ms)})")
    names = speaker_names(data.segments, data.detail)
    if names:
        out.append(f"- Speakers: {', '.join(names)}")
    if row.tags:
        out.append(f"- Tags: {', '.join(row.tags)}")
    if data.transcript is not None:
        engine = f"{data.transcript.engine}, model {data.transcript.model}"
        if data.transcript.language:
            engine += f", language {data.transcript.language}"
        out.append(f"- Transcribed with: {engine}")
    if row.is_private:
        out.append("- Private: yes")
    if row.was_recovered:
        out.append("- Note: this recording was recovered after an interruption")
    out.append("")

    if data.detail.notes.strip():
        out += ["## Notes", "", data.detail.notes.strip(), ""]

    for summary in data.summaries:
        label = summary.template_name or summary.template_slug or "Summary"
        heading = f"## Summary: {_one_line(label)}"
        by = _one_line(summary.author)
        facts = f"*Written by {by}, {format_started(summary.created_at)}*" if by else f"*{format_started(summary.created_at)}*"
        out += [heading, "", facts, "", summary.content_md.strip(), ""]

    out += ["## Transcript", ""]
    if data.transcript is None:
        out += ["This meeting has no transcript yet.", ""]
    elif not data.segments:
        out += ["The transcript is empty: no speech was found.", ""]
    else:
        for seg in data.segments:
            # Two trailing spaces = a Markdown line break, so each line stays on its own row.
            out.append(format_line(seg) + "  ")
        out.append("")

    events = data.detail.events
    if events:
        out += ["## Recording events", ""]
        for ev in events:
            stream = f" ({ev.stream})" if ev.stream else ""
            extra = ", ".join(f"{k}: {_one_line(v)}" for k, v in sorted(ev.detail.items()))
            out.append(f"- [{format_time(ev.t_ms)}] {ev.kind}{stream}" + (f": {extra}" if extra else ""))
        out.append("")

    return "\n".join(out).rstrip("\n") + "\n"
