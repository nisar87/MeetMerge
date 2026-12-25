"""ST-6: Markdown, plain text and JSON export, and the shared time/line helpers."""
from __future__ import annotations

import json
import re

import pytest

from meetmerge.contracts.storage import NotFound
from meetmerge.contracts.types import SegmentRow, StreamKind
from meetmerge.export import SUPPORTED_FORMATS, UnsupportedFormat, export_to_file, render_export, safe_file_stem
from meetmerge.export.render import format_duration_words, format_line, format_started, format_time, parse_time


def test_format_time():
    assert format_time(0) == "0:00:00"
    assert format_time(1_200) == "0:00:01"  # cut, never rounded up past the real start
    assert format_time(59_999) == "0:00:59"
    assert format_time(754_000) == "0:12:34"
    assert format_time(3 * 3600_000 + 5_000) == "3:00:05"
    assert format_time(12 * 3600_000 + 61_000) == "12:01:01"
    assert format_time(-5) == "0:00:00"
    assert format_time(4_000_250, millis=True) == "1:06:40.250" and format_time(4_000_000, millis=True) == "1:06:40"


@pytest.mark.parametrize("text, ms", [
    ("0", 0), ("90", 90_000), ("12.5", 12_500), ("12:34", 754_000), ("1:02:03", 3_723_000), ("01:02:03", 3_723_000),
    ("[0:12:34]", 754_000), (" 0:00:07 ", 7_000), ("1:06:40.250", 4_000_250), ("0:05", 5_000), ("100:00", 6_000_000),
    (75, 75_000), (1.5, 1_500),
])
def test_parse_time(text, ms):
    assert parse_time(text) == ms


@pytest.mark.parametrize("text", ["", "abc", "1:2:3:4", "5:75", "1:75:00", "-5", "1h", "12:", True])
def test_parse_time_rejects(text):
    with pytest.raises(ValueError):
        parse_time(text)


def test_time_round_trip():
    for ms in (0, 999, 1000, 4_000_250, 10_799_999):
        assert parse_time(format_time(ms, millis=True)) == ms


def test_format_line_and_helpers():
    seg = SegmentRow(1, 0, 754_300, 760_000, 1, "S1", "Ayesha Khan", StreamKind.SYSTEM, "  Two\nlines   here. ", False)
    assert format_line(seg) == "[0:12:34] Ayesha Khan: Two lines here."
    assert format_duration_words(65_000) == "1 min" and format_duration_words(3_900_000) == "1 h 05 min" and format_duration_words(40_000) == "40 s"
    assert re.fullmatch(r"2026-12-\d\d \d\d:\d\d", format_started("2026-12-01T09:00:00Z"))
    assert format_started("not a date") == "not a date"
    assert SUPPORTED_FORMATS == ("md", "txt", "json")


def test_markdown_export(seeded):
    repo, ids = seeded
    md = render_export(repo, ids.public, "md")
    lines = md.splitlines()
    assert lines[0] == "# Kickoff with Acme"
    assert "- Duration: 0:01:05 (1 min)" in lines
    assert "- Speakers: Speaker 1, Me, Speaker 2" in lines
    assert "- Tags: acme, kickoff" in lines
    assert "- Transcribed with: local, model small, language en" in lines
    assert not any(line.startswith("- Private") for line in lines)
    # order: notes, summaries, transcript, events
    order = [md.index(h) for h in ("## Notes", "## Summary: Meeting summary", "## Transcript", "## Recording events")]
    assert order == sorted(order)
    assert "Bring the price list." in md
    assert "*Written by Claude, 2026-" in md and "Export to Excel was asked for. [0:00:07]" in md
    transcript = md.split("## Transcript\n\n", 1)[1].split("\n\n## ", 1)[0].splitlines()
    assert transcript[0] == "[0:00:01] Speaker 1: Good morning everyone.  "  # two spaces = a Markdown line break
    assert len(transcript) == 7 and all(line.endswith("  ") for line in transcript)
    assert "- [0:00:30] device_changed (system): new_name: Speakers, old_name: Headset" in lines
    assert md.endswith("\n") and not md.endswith("\n\n")

    private = render_export(repo, ids.private, "md")
    assert "- Private: yes" in private
    empty = render_export(repo, ids.empty, "md")
    assert "This meeting has no transcript yet." in empty and "## Summary" not in empty


def test_text_export(seeded):
    repo, ids = seeded
    text = render_export(repo, ids.public, "txt")
    lines = text.splitlines()
    assert lines[0] == "Kickoff with Acme" and lines[1].endswith(", 0:01:05") and lines[2] == ""
    assert lines[3:] == [
        "[0:00:01] Speaker 1: Good morning everyone.",
        "[0:00:05] Me: Morning.",
        "[0:00:07] Speaker 1: Can the report be exported to Excel? We like marmalade.",
        "[0:00:13] Me: Yes, from the next release.",
        "[0:00:20] Speaker 2: The export must handle fifty thousand rows by the end of March.",
        "[0:00:40] Me: I will send the price list by Friday.",
        "[0:01:01] Speaker 2: Thanks, bye.",
    ]
    assert "Overview" not in text and "#" not in text  # transcript only
    assert "no transcript yet" in render_export(repo, ids.empty, "txt")
    long = render_export(repo, ids.long, ".TXT")  # the format name is forgiving
    assert long.count("\n") == 2700 + 3 and "[2:59:56]" in long


def test_json_export(seeded):
    repo, ids = seeded
    data = json.loads(render_export(repo, ids.public, "json"))
    assert set(data) == {"schema_version", "meeting", "transcript", "speakers", "segments", "summaries", "events"}
    assert data["schema_version"] == 1
    m = data["meeting"]
    assert m["id"] == ids.public and m["uid"] == "20261201-090000-aaaaaa" and m["title"] == "Kickoff with Acme"
    assert m["duration_ms"] == 65000 and m["duration"] == "0:01:05" and m["tags"] == ["acme", "kickoff"]
    assert m["notes"] == "Bring the price list." and m["is_private"] is False and m["status"] == "ready" and m["audio_state"] == "final"
    assert data["transcript"]["engine"] == "local" and data["transcript"]["model"] == "small" and data["transcript"]["segment_count"] == 7
    assert data["speakers"] == [{"key": "me", "name": "Me"}, {"key": "S1", "name": "Speaker 1"}, {"key": "S2", "name": "Speaker 2"}]
    first = data["segments"][0]
    assert {k: first[k] for k in ("idx", "start_ms", "end_ms", "start", "speaker_key", "speaker", "stream", "text", "is_edited")} == {
        "idx": 0, "start_ms": 1200, "end_ms": 4800, "start": "0:00:01", "speaker_key": "S1", "speaker": "Speaker 1",
        "stream": "system", "text": "Good morning everyone.", "is_edited": False,
    }
    assert first["words"] == [
        {"start_ms": 1200, "end_ms": 1500, "text": "Good", "prob": 0.98},
        {"start_ms": 1500, "end_ms": 2000, "text": "morning", "prob": 0.97},
        {"start_ms": 2000, "end_ms": 2600, "text": "everyone.", "prob": 0.9},
    ]
    assert data["segments"][1]["words"] == [] and data["segments"][1]["stream"] == "mic"
    assert len(data["summaries"]) == 1
    assert data["summaries"][0]["template_slug"] == "default" and data["summaries"][0]["author"] == "Claude" and data["summaries"][0]["source"] == "mcp"
    assert data["summaries"][0]["content_md"].startswith("## Overview")
    assert data["events"] == [{"t_ms": 30000, "time": "0:00:30", "kind": "device_changed", "stream": "system",
                               "detail": {"old_name": "Headset", "new_name": "Speakers"}}]

    empty = json.loads(render_export(repo, ids.empty, "json"))
    assert empty["transcript"] is None and empty["segments"] == [] and empty["speakers"] == []


def test_export_keeps_other_scripts_and_odd_characters(seeded):
    repo, ids = seeded
    repo.update_meeting(ids.public, title='Budget: "Q1" <draft> / اجلاس', notes="نوٹ — ملاقات")
    md = render_export(repo, ids.public, "md")
    assert md.startswith('# Budget: "Q1" <draft> / اجلاس\n')
    data = json.loads(render_export(repo, ids.public, "json"))
    assert data["meeting"]["title"] == 'Budget: "Q1" <draft> / اجلاس' and data["meeting"]["notes"] == "نوٹ — ملاقات"
    assert "اجلاس" in render_export(repo, ids.public, "json")  # written as text, not as \\u escapes


def test_unknown_meeting_and_format(seeded):
    repo, ids = seeded
    with pytest.raises(NotFound):
        render_export(repo, 999_999, "md")
    for fmt in ("srt", "docx", "", "pdf"):
        with pytest.raises(UnsupportedFormat):
            render_export(repo, ids.public, fmt)


def test_export_to_file(seeded, mr_home):
    repo, ids = seeded
    repo.update_meeting(ids.public, title='Plan: "A/B" test?')
    out = mr_home / "out"
    out.mkdir()
    written = export_to_file(repo, ids.public, "md", out)
    assert written.name == "Plan A B test 2026-12-01.md"
    assert written.read_bytes().startswith("# Plan:".encode()) and b"\r\n" not in written.read_bytes()
    explicit = export_to_file(repo, ids.public, "json", out / "deep" / "er" / "m.json")
    assert json.loads(explicit.read_text(encoding="utf-8"))["schema_version"] == 1
    again = export_to_file(repo, ids.public, "json", explicit)  # overwriting is fine
    assert again == explicit and not list(out.rglob("*.part"))


def test_safe_file_stem():
    assert safe_file_stem('a<b>c:d"e/f\\g|h?i*j') == "a b c d e f g h i j"
    assert safe_file_stem("  trailing dots... ") == "trailing dots"
    assert safe_file_stem("CON") == "meeting" and safe_file_stem("com1") == "meeting" and safe_file_stem("???") == "meeting"
    assert len(safe_file_stem("x" * 300)) == 80
