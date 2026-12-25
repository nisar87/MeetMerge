"""Export a meeting as Markdown, plain text, JSON (ST-6); later SRT and DOCX (ST-7).

OWNER: C (connector). Only this owner edits files in this package.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from ..contracts.connector import ExportFormat
from ..contracts.storage import Repository
from .json_export import render_json
from .markdown import render_markdown
from .render import ExportData, format_line, format_time, load_export_data, parse_time, transcript_text
from .text import render_text

SUPPORTED_FORMATS = (ExportFormat.MARKDOWN, ExportFormat.TEXT, ExportFormat.JSON)


class UnsupportedFormat(ValueError):
    pass


def render_export(repo: Repository, meeting_id: int, fmt: str) -> str:
    """The export as text. Raises NotFound for an unknown meeting and UnsupportedFormat for an unknown format."""
    fmt = (fmt or "").lower().lstrip(".")
    if fmt not in SUPPORTED_FORMATS:
        raise UnsupportedFormat(f"Export format '{fmt}' is not available. Use one of: {', '.join(SUPPORTED_FORMATS)}.")
    data = load_export_data(repo, meeting_id, with_words=(fmt == ExportFormat.JSON))
    if fmt == ExportFormat.MARKDOWN:
        return render_markdown(data)
    if fmt == ExportFormat.TEXT:
        return render_text(data)
    return render_json(data)


def safe_file_stem(title: str, fallback: str = "meeting") -> str:
    """A file name without characters Windows refuses, at most 80 characters."""
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title)
    stem = " ".join(stem.split()).strip(" .")[:80].strip(" .")
    if not stem or stem.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?i)(COM|LPT)[1-9]", stem):
        return fallback
    return stem


def export_to_file(repo: Repository, meeting_id: int, fmt: str, dest: Path) -> Path:
    """Write the export. `dest` is a file path, or an existing folder (then the file is named after the meeting).

    Written to a temporary file first and then moved into place, so a half-written export never exists.
    """
    fmt = (fmt or "").lower().lstrip(".")
    text = render_export(repo, meeting_id, fmt)
    dest = Path(dest)
    if dest.is_dir():
        row = repo.get_meeting(meeting_id).row
        dest = dest / f"{safe_file_stem(row.title)} {row.started_at[:10]}.{fmt}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, dest)
    return dest


__all__ = [
    "ExportData",
    "SUPPORTED_FORMATS",
    "UnsupportedFormat",
    "export_to_file",
    "format_line",
    "format_time",
    "load_export_data",
    "parse_time",
    "render_export",
    "render_json",
    "render_markdown",
    "render_text",
    "safe_file_stem",
    "transcript_text",
]
