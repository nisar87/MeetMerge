"""Copy for AI (AI-6, D-7): the template plus the transcript as one text for the clipboard.

Works with no setup and on private meetings too: the user copies by hand (D-8).

OWNER: C.
"""
from __future__ import annotations

from ..contracts.connector import ConnectorError, CopyPayload
from ..contracts.settings import Settings
from ..contracts.storage import Repository
from ..contracts.types import TemplateRow
from ..export.render import format_started, format_time, load_export_data, speaker_names, transcript_text
from .templates import pick_default_template

TRANSCRIPT_ONLY = ""  # pass as template_slug for "Copy transcript only"


def _choose_template(repo: Repository, settings: Settings, template_slug: str | None) -> TemplateRow | None:
    if template_slug == TRANSCRIPT_ONLY:
        return None
    templates = list(repo.list_templates())
    wanted = template_slug if template_slug is not None else settings.copy_ai.default_template_slug
    for t in templates:
        if t.slug == wanted:
            return t
    if template_slug is not None:
        raise ConnectorError("no_template", f"There is no template '{template_slug}'.")
    return pick_default_template(templates)


def build_copy_text(repo: Repository, settings: Settings, meeting_id: int, template_slug: str | None = None) -> str:
    data = load_export_data(repo, meeting_id)
    if data.transcript is None:
        raise ConnectorError("no_transcript", "This meeting has no transcript yet.")
    template = _choose_template(repo, settings, template_slug)
    row = data.detail.row
    names = speaker_names(data.segments, data.detail)

    parts: list[str] = []
    if template is not None:
        parts += [template.body.strip(), "", "---", ""]
    parts.append(f"Meeting: {' '.join(row.title.split())}")
    facts = f"Date: {format_started(row.started_at)}. Duration: {format_time(row.duration_ms)}."
    if names:
        facts += f" Speakers: {', '.join(names)}."
    parts.append(facts)
    if row.tags:
        parts.append(f"Tags: {', '.join(row.tags)}")
    if template is not None and data.detail.notes.strip():
        parts += ["", "The user's own notes about this meeting:", "", data.detail.notes.strip(), ""]
    parts.append(
        "Each transcript line starts with its time from the start of the recording, as [H:MM:SS]. "
        "Speaker names such as \"Speaker 1\" are labels made by the recorder, not real names."
    )
    parts += ["", "Transcript:", ""]
    parts.append(transcript_text(data.segments) if data.segments else "(The transcript is empty: no speech was found.)")
    return "\n".join(parts) + "\n"


def build_copy_for_ai(repo: Repository, settings: Settings, meeting_id: int, template_slug: str | None = None) -> CopyPayload:
    """`template_slug`: None = the default template, '' = transcript only, otherwise that template."""
    text = build_copy_text(repo, settings, meeting_id, template_slug)
    chars = len(text)
    return CopyPayload(
        text=text,
        chars=chars,
        approx_tokens=round(chars / 4),
        is_large=chars > int(settings.copy_ai.large_chars),
    )
