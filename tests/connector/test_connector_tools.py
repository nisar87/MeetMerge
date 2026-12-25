"""The MCP tools, called through a real MCP client session (in memory) against `build_server`.

Every test with the `env` fixture runs twice: on the in-memory fake repository and on owner B's real
SQLite repository (skipped when that package cannot be imported).
"""
from __future__ import annotations

import logging
import re

import anyio
import pytest
from connector_fakes import LONG_SEGMENTS, LONG_TIE_AT_MS, PRIVATE_WORD, PUBLIC_WORD
from connector_helpers import make_env

from meetmerge.connector.tools import NO_DATA_MESSAGE, WRITES_OFF_MESSAGE
from meetmerge.contracts.connector import (
    MCP_TOOLS,
    MeetingDetailJson,
    MeetingJson,
    SearchHitJson,
    SegmentJson,
    SpeakerJson,
    SummaryHeadJson,
    SummaryJson,
    TemplateJson,
    TranscriptJson,
)
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.types import MeetingStatus


def keys(typed_dict) -> set[str]:
    return set(typed_dict.__required_keys__) | set(typed_dict.__optional_keys__)


LINE_RE = re.compile(r"^\[\d+:\d{2}:\d{2}\] [^:]+: .+$")


# --------------------------------------------------------------------------- registration


def test_registered_tools_equal_the_contract(fake_env):
    from mcp import Client

    async def run():
        async with Client(fake_env.server) as client:
            return (await client.list_tools()).tools

    tools = anyio.run(run)
    assert sorted(t.name for t in tools) == sorted(spec.name for spec in MCP_TOOLS)
    by_name = {t.name: t for t in tools}
    for spec in MCP_TOOLS:
        tool = by_name[spec.name]
        assert tool.annotations.read_only_hint is spec.read_only, spec.name
        assert tool.description and len(tool.description) > 20
        assert tool.output_schema, spec.name
    # argument names as fixed in the contract
    assert list(by_name["get_transcript"].input_schema["properties"]) == ["meeting_id", "start", "end", "speaker", "format"]
    assert list(by_name["list_meetings"].input_schema["properties"]) == ["limit", "offset", "date_from", "date_to", "tag", "status"]
    assert list(by_name["save_summary"].input_schema["properties"]) == ["meeting_id", "content", "template", "author"]
    assert list(by_name["update_meeting"].input_schema["properties"]) == ["meeting_id", "title", "tags", "notes"]
    assert list(by_name["rename_speaker"].input_schema["properties"]) == ["meeting_id", "speaker", "new_name"]
    assert list(by_name["fetch"].input_schema["properties"]) == ["id"]
    assert list(by_name["search"].input_schema["properties"]) == ["query"]
    assert by_name["get_transcript"].input_schema["required"] == ["meeting_id"]


# --------------------------------------------------------------------------- list / search / get


def test_list_meetings_shape_and_private_filter(env):
    out = env.ok("list_meetings")
    assert set(out) == {"meetings", "total"}
    assert out["total"] == 3
    assert [m["title"] for m in out["meetings"]] == ["Not transcribed yet", "Quarterly review", "Kickoff with Acme"]
    for m in out["meetings"]:
        assert set(m) == keys(MeetingJson)
        assert m["is_private"] is False
    kickoff = out["meetings"][2]
    assert kickoff["duration"] == "0:01:05" and kickoff["duration_ms"] == 65000
    assert kickoff["tags"] == ["acme", "kickoff"]
    assert kickoff["status"] == MeetingStatus.READY.value and kickoff["has_transcript"] is True
    assert kickoff["summary_count"] == 1 and kickoff["engine"] == "local" and kickoff["model"] == "small"
    assert out["meetings"][0]["status"] == "not_transcribed" and out["meetings"][0]["engine"] is None

    env.set_mcp(allow_private=True)  # takes effect without rebuilding the server
    out = env.ok("list_meetings")
    assert out["total"] == 4
    assert any(m["is_private"] and m["title"] == "Salary talk" for m in out["meetings"])

    env.set_mcp(allow_private=False)
    assert env.ok("list_meetings")["total"] == 3


def test_list_meetings_filters_and_paging(env):
    assert [m["title"] for m in env.ok("list_meetings", {"status": "ready"})["meetings"]] == ["Quarterly review", "Kickoff with Acme"]
    assert [m["title"] for m in env.ok("list_meetings", {"tag": "acme"})["meetings"]] == ["Kickoff with Acme"]
    out = env.ok("list_meetings", {"date_from": "2026-12-03", "date_to": "2026-12-03"})
    assert [m["title"] for m in out["meetings"]] == ["Quarterly review"] and out["total"] == 1
    page = env.ok("list_meetings", {"limit": 1, "offset": 1})
    assert [m["title"] for m in page["meetings"]] == ["Quarterly review"] and page["total"] == 3
    assert "Unknown status" in env.error("list_meetings", {"status": "nonsense"})
    assert "date_from" in env.error("list_meetings", {"date_from": "yesterday"})


def test_search_meetings_shape_and_private_filter(env):
    out = env.ok("search_meetings", {"query": PUBLIC_WORD})
    assert set(out) == {"results"} and len(out["results"]) == 1
    hit = out["results"][0]
    assert set(hit) == keys(SearchHitJson)
    assert hit["meeting_id"] == env.ids.public and hit["kind"] == "segment" and hit["time"] == "0:00:07"
    assert "[[" in hit["snippet"]

    assert env.ok("search_meetings", {"query": PRIVATE_WORD})["results"] == []
    env.set_mcp(allow_private=True)
    found = env.ok("search_meetings", {"query": PRIVATE_WORD})["results"]
    assert found and {h["meeting_id"] for h in found} == {env.ids.private}
    assert "search for" in env.error("search_meetings", {"query": "  "})


def test_get_meeting_shape(env):
    out = env.ok("get_meeting", {"meeting_id": env.ids.public})
    assert set(out) == keys(MeetingDetailJson)
    assert out["notes"] == "Bring the price list." and out["language"] == "en" and out["has_audio"] is True
    assert [set(s) for s in out["speakers"]] == [keys(SpeakerJson)] * 3
    assert {s["key"]: s["name"] for s in out["speakers"]} == {"me": "Me", "S1": "Speaker 1", "S2": "Speaker 2"}
    assert len(out["summaries"]) == 1 and set(out["summaries"][0]) == keys(SummaryHeadJson)
    assert out["summaries"][0]["template"] == "default" and out["summaries"][0]["author"] == "Claude"
    assert out["events"] == [
        {"time": "0:00:30", "kind": "device_changed", "stream": "system", "old_name": "Headset", "new_name": "Speakers"}
    ]


def test_private_meeting_is_not_found_for_every_tool(env):
    missing = env.error("get_meeting", {"meeting_id": 987654})
    private = env.ids.private
    expected = missing.replace("987654", str(private))
    assert "was not found" in missing
    calls = [
        ("get_meeting", {"meeting_id": private}),
        ("get_transcript", {"meeting_id": private}),
        ("get_transcript", {"meeting_id": private, "format": "json"}),
        ("get_summaries", {"meeting_id": private}),
        ("fetch", {"id": f"meeting:{private}"}),
        ("save_summary", {"meeting_id": private, "content": "x"}),
        ("rename_speaker", {"meeting_id": private, "speaker": "S1", "new_name": "X"}),
        ("update_meeting", {"meeting_id": private, "title": "X"}),
    ]
    for name, args in calls:
        text = env.error(name, args)
        # exactly the sentence used for an id that does not exist: nothing tells the assistant the meeting is there
        assert text.replace(f"Error executing tool {name}: ", "") == expected.replace("Error executing tool get_meeting: ", ""), name
        assert PRIVATE_WORD not in text and "Salary" not in text
    assert len(env.repo.list_summaries(private)) == 1  # nothing was written
    assert env.repo.get_meeting(private).row.title == "Salary talk"
    assert env.ok("search", {"query": PRIVATE_WORD})["results"] == []

    env.set_mcp(allow_private=True)
    assert PRIVATE_WORD in env.ok("get_transcript", {"meeting_id": private})["text"]
    assert env.ok("get_meeting", {"meeting_id": private})["is_private"] is True
    assert PRIVATE_WORD in env.ok("get_summaries", {"meeting_id": private})["summaries"][0]["content"]
    assert PRIVATE_WORD in env.ok("fetch", {"id": f"meeting:{private}"})["text"]
    assert env.ok("search", {"query": PRIVATE_WORD})["results"][0]["id"] == f"meeting:{private}"


def test_tools_hide_private_meetings_even_if_the_repository_leaks(mr_home):
    env = make_env("fake", mr_home, leaky=True)
    assert all(not m["is_private"] for m in env.ok("list_meetings")["meetings"])
    assert env.ok("search_meetings", {"query": PRIVATE_WORD})["results"] == []
    assert env.ok("search", {"query": PRIVATE_WORD})["results"] == []


# --------------------------------------------------------------------------- transcript


def test_get_transcript_text_and_json(env):
    out = env.ok("get_transcript", {"meeting_id": env.ids.public})
    assert set(out) == keys(TranscriptJson) - {"segments"}
    assert out["format"] == "text" and out["truncated"] is False and out["next_start"] is None and out["total_segments"] == 7
    lines = out["text"].split("\n")
    assert lines[0] == "[0:00:01] Speaker 1: Good morning everyone."
    assert lines[1] == "[0:00:05] Me: Morning."
    assert all(LINE_RE.match(line) for line in lines) and len(lines) == 7

    js = env.ok("get_transcript", {"meeting_id": env.ids.public, "format": "json"})
    assert set(js) == keys(TranscriptJson) - {"text"}
    assert len(js["segments"]) == 7 and all(set(s) == keys(SegmentJson) for s in js["segments"])
    first = js["segments"][0]
    assert (first["start"], first["start_ms"], first["end_ms"], first["speaker"], first["speaker_key"]) == ("0:00:01", 1200, 4800, "Speaker 1", "S1")
    assert "format must be" in env.error("get_transcript", {"meeting_id": env.ids.public, "format": "xml"})


def test_get_transcript_time_range_and_speaker(env):
    pub = env.ids.public
    out = env.ok("get_transcript", {"meeting_id": pub, "start": "0:00:07", "end": "0:00:21"})
    assert [line[:9] for line in out["text"].split("\n")] == ["[0:00:07]", "[0:00:13]", "[0:00:20]"]
    assert out["total_segments"] == 3
    assert env.ok("get_transcript", {"meeting_id": pub, "start": "00:40"})["total_segments"] == 2  # MM:SS
    assert env.ok("get_transcript", {"meeting_id": pub, "start": "40"})["total_segments"] == 2  # seconds
    assert env.ok("get_transcript", {"meeting_id": pub, "end": "5"})["total_segments"] == 1

    by_key = env.ok("get_transcript", {"meeting_id": pub, "speaker": "s2"})
    by_name = env.ok("get_transcript", {"meeting_id": pub, "speaker": "speaker 2"})
    assert by_key["text"] == by_name["text"] and by_key["total_segments"] == 2
    assert all(": " in line and "Speaker 2" in line for line in by_key["text"].split("\n"))
    both = env.ok("get_transcript", {"meeting_id": pub, "speaker": "me", "start": "10", "end": "30"})
    assert both["text"] == "[0:00:13] Me: Yes, from the next release."

    assert "Speaker 1 (S1)" in env.error("get_transcript", {"meeting_id": pub, "speaker": "Nobody"})
    assert "not a time" in env.error("get_transcript", {"meeting_id": pub, "start": "soon"})
    assert "later than" in env.error("get_transcript", {"meeting_id": pub, "start": "30", "end": "10"})
    assert "no transcript yet" in env.error("get_transcript", {"meeting_id": env.ids.empty})


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_long_transcript_comes_in_pages(env, fmt):
    """A 3-hour meeting is read in pieces: every line exactly once, in order, each page within the limit."""
    page_chars = env.store.load().mcp.transcript_page_chars
    numbers: list[int] = []
    start = ""
    pages = 0
    while True:
        out = env.ok("get_transcript", {"meeting_id": env.ids.long, "start": start, "format": fmt})
        pages += 1
        if fmt == "text":
            texts = out["text"].split("\n")
            assert len(out["text"]) <= page_chars + 600  # + the lines that share one start time
        else:
            texts = [s["text"] for s in out["segments"]]
            assert sum(len(t) for t in texts) <= page_chars
        numbers += [int(re.search(r"Line number (\d{4})", t).group(1)) for t in texts]
        if pages == 1:
            assert out["total_segments"] == LONG_SEGMENTS and out["truncated"] is True
        if not out["truncated"]:
            assert out["next_start"] is None
            break
        assert out["next_start"]
        start = out["next_start"]
        assert pages < 50
    assert pages > 3
    assert sorted(numbers) == list(range(LONG_SEGMENTS))  # nothing lost, nothing twice
    assert len(numbers) == LONG_SEGMENTS


def test_paging_never_splits_lines_with_the_same_start_time(env):
    env.set_mcp(transcript_page_chars=1000)  # small pages: 8 lines each, so the first page ends inside the tie
    tie = "1:06:40"  # LONG_TIE_AT_MS
    assert LONG_TIE_AT_MS == 4_000_000
    seen: list[str] = []
    start = "1:06:20"
    sizes = []
    for _ in range(6):
        out = env.ok("get_transcript", {"meeting_id": env.ids.long, "start": start, "end": "1:07:30"})
        lines = out["text"].split("\n")
        sizes.append(len(lines))
        seen += lines
        if not out["truncated"]:
            break
        start = out["next_start"]
    assert sizes[0] == 9  # 5 lines, then all 4 lines of the tie (one more than the 8 that fit)
    assert seen[4].startswith("[1:06:36]") and all(line.startswith(f"[{tie}]") for line in seen[5:9])
    assert len(seen) == len(set(seen)) == 18 and len(sizes) >= 2


def test_a_line_longer_than_the_page_still_makes_progress(fake_env):
    from meetmerge.contracts.types import Segment, StreamKind, TranscriptResult

    env = fake_env
    env.set_mcp(transcript_page_chars=1000)
    segs = tuple(Segment(i * 1000 + 250, i * 1000 + 900, "S1", StreamKind.SYSTEM, f"part{i} " + "word " * 600) for i in range(3))
    env.repo.save_transcript(env.ids.empty, None, TranscriptResult(1, "local", "small", "en", 5000, False, segs, ("S1",)), "Me")
    starts, start = [], ""
    for _ in range(5):
        out = env.ok("get_transcript", {"meeting_id": env.ids.empty, "start": start})
        assert out["text"].count("\n") == 0  # exactly one line per page
        starts.append(out["text"][:40])
        if not out["truncated"]:
            break
        start = out["next_start"]
        assert "." in start  # sub-second start times are passed on exactly
    assert [s.split(": ")[1][:5] for s in starts] == ["part0", "part1", "part2"]


def test_fetch_and_search_shapes_for_chatgpt(env):
    out = env.ok("search", {"query": PUBLIC_WORD})
    assert out == {"results": [{"id": f"meeting:{env.ids.public}", "title": "Kickoff with Acme", "url": f"meetmerge://meeting/{env.ids.public}"}]}
    doc = env.ok("fetch", {"id": f"meeting:{env.ids.public}"})
    assert set(doc) == {"id", "title", "text", "url", "metadata"}
    assert doc["id"] == f"meeting:{env.ids.public}" and doc["url"].endswith(f"/{env.ids.public}")
    assert doc["text"].startswith("[0:00:01] Speaker 1: Good morning everyone.")
    assert doc["metadata"]["truncated"] is False and doc["metadata"]["speakers"] == ["Me", "Speaker 1", "Speaker 2"]

    long_doc = env.ok("fetch", {"id": f"meeting:{env.ids.long}"})
    assert long_doc["metadata"]["truncated"] is True and long_doc["metadata"]["next_start"]
    assert len(long_doc["text"]) <= env.store.load().mcp.transcript_page_chars + 800
    assert "get_transcript" in long_doc["text"][-200:]
    rest = env.ok("get_transcript", {"meeting_id": env.ids.long, "start": long_doc["metadata"]["next_start"]})
    last_fetched = re.findall(r"Line number (\d{4})", long_doc["text"])[-1]
    assert int(re.search(r"Line number (\d{4})", rest["text"]).group(1)) == int(last_fetched) + 1

    assert "no transcript yet" in env.ok("fetch", {"id": str(env.ids.empty)})["text"]
    assert "meeting:12" in env.error("fetch", {"id": "meeting:abc"})


# --------------------------------------------------------------------------- summaries and templates


def test_get_summaries_shape(env):
    out = env.ok("get_summaries", {"meeting_id": env.ids.public})
    assert set(out) == {"summaries"} and len(out["summaries"]) == 1
    assert set(out["summaries"][0]) == keys(SummaryJson)
    assert out["summaries"][0]["content"].startswith("## Overview")
    assert env.ok("get_summaries", {"meeting_id": env.ids.empty}) == {"summaries": []}


def test_save_summary(env):
    pub = env.ids.public
    out = env.ok("save_summary", {"meeting_id": pub, "content": "## Overview\n\nShort. [0:00:13]", "template": "default"}, client_name="Claude Desktop")
    assert set(out) == {"summary_id", "created_at"} and out["created_at"].endswith("Z")
    saved = env.repo.list_summaries(pub)[-1]
    assert saved.id == out["summary_id"] and saved.source == "mcp" and saved.template_slug == "default"
    assert saved.author == "Claude Desktop"  # the MCP client's own name when the assistant gives none
    assert saved.content_md == "## Overview\n\nShort. [0:00:13]"

    env.ok("save_summary", {"meeting_id": pub, "content": "Second.", "author": "gpt-5", "template": "summary_default"})
    second = env.repo.list_summaries(pub)[-1]
    assert second.author == "gpt-5" and second.template_slug == "default"
    env.ok("save_summary", {"meeting_id": pub, "content": "Third."})
    assert env.repo.list_summaries(pub)[-1].template_slug is None
    assert len(env.ok("get_summaries", {"meeting_id": pub})["summaries"]) == 4

    assert "empty" in env.error("save_summary", {"meeting_id": pub, "content": "   "})
    assert "no template" in env.error("save_summary", {"meeting_id": pub, "content": "x", "template": "nope"})
    assert "too long" in env.error("save_summary", {"meeting_id": pub, "content": "x" * 200_001})
    assert "was not found" in env.error("save_summary", {"meeting_id": 424242, "content": "x"})
    assert len(env.repo.list_summaries(pub)) == 4


def test_write_tools_are_refused_when_writes_are_off(env):
    env.set_mcp(allow_writes=False)
    pub = env.ids.public
    for name, args in [
        ("save_summary", {"meeting_id": pub, "content": "x"}),
        ("rename_speaker", {"meeting_id": pub, "speaker": "S1", "new_name": "Ayesha"}),
        ("update_meeting", {"meeting_id": pub, "title": "Changed"}),
    ]:
        assert WRITES_OFF_MESSAGE in env.error(name, args), name
    assert len(env.repo.list_summaries(pub)) == 1
    detail = env.repo.get_meeting(pub)
    assert detail.row.title == "Kickoff with Acme"
    assert {s.key: s.name for s in detail.speakers}["S1"] == "Speaker 1"
    # reading still works
    assert env.ok("get_transcript", {"meeting_id": pub})["total_segments"] == 7
    env.set_mcp(allow_writes=True)
    assert env.ok("update_meeting", {"meeting_id": pub, "title": "Changed"})["title"] == "Changed"


def test_rename_speaker(env):
    pub = env.ids.public
    out = env.ok("rename_speaker", {"meeting_id": pub, "speaker": "S1", "new_name": "  Ayesha   Khan "})
    assert out == {"speaker": {"key": "S1", "name": "Ayesha Khan"}, "lines_changed": 2}
    text = env.ok("get_transcript", {"meeting_id": pub})["text"]
    assert "[0:00:01] Ayesha Khan: Good morning everyone." in text and "Speaker 1" not in text
    again = env.ok("rename_speaker", {"meeting_id": pub, "speaker": "ayesha khan", "new_name": "Ayesha"})  # by current name
    assert again["speaker"] == {"key": "S1", "name": "Ayesha"}
    assert "Speaker 2 (S2)" in env.error("rename_speaker", {"meeting_id": pub, "speaker": "S9", "new_name": "X"})
    assert "empty" in env.error("rename_speaker", {"meeting_id": pub, "speaker": "S2", "new_name": " "})
    assert "no transcript yet" in env.error("rename_speaker", {"meeting_id": env.ids.empty, "speaker": "S1", "new_name": "X"})


def test_update_meeting(env):
    pub = env.ids.public
    out = env.ok("update_meeting", {"meeting_id": pub, "title": " Acme  kickoff ", "tags": ["client a", "acme", "acme", " "], "notes": "New notes."})
    assert set(out) == keys(MeetingJson)
    # tags and notes are added; what the user wrote stays, and the old title is remembered
    assert out["title"] == "Acme kickoff" and out["tags"] == ["acme", "kickoff", "client-a"]
    detail = env.repo.get_meeting(pub)
    assert detail.notes == "Bring the price list.\n\nNew notes." and detail.row.is_private is False
    changed = [e.detail for e in detail.events if e.kind == "title_changed"]
    assert [d["new"] for d in changed] == ["Acme kickoff"] and changed[0]["old"] not in ("", "Acme kickoff")
    assert "only be deleted in the app" in env.error("update_meeting", {"meeting_id": pub, "notes": " "})
    joined = "Bring the price list.\n\nNew notes.\n- one more"
    env.ok("update_meeting", {"meeting_id": pub, "notes": joined, "title": "Acme kickoff"})  # old notes sent back: not doubled
    assert env.repo.get_meeting(pub).notes == joined
    assert len([e for e in env.repo.get_meeting(pub).events if e.kind == "title_changed"]) == 1
    assert "Nothing to change" in env.error("update_meeting", {"meeting_id": pub})
    assert "cannot be empty" in env.error("update_meeting", {"meeting_id": pub, "title": "  "})
    # an assistant has no way to change the private flag: the argument does not exist
    result = env.call("update_meeting", {"meeting_id": pub, "is_private": True, "title": "T"})
    assert env.repo.get_meeting(pub).row.is_private is False or result.is_error


def test_templates_tools(env):
    out = env.ok("list_templates")
    assert set(out) == {"templates"} and len(out["templates"]) == 1
    assert set(out["templates"][0]) == keys(TemplateJson) - {"body"}
    assert out["templates"][0]["slug"] == "default" and out["templates"][0]["is_default"] is True

    default = env.ok("get_template")
    assert set(default) == keys(TemplateJson)
    assert "## Questions asked" in default["body"] and "save_summary" in default["body"] and "get_transcript" in default["body"]
    assert env.ok("get_template", {"slug": "default"})["body"] == default["body"]
    assert "default" in env.error("get_template", {"slug": "missing"})


def test_prompts_follow_template_edits(env):
    from mcp import Client

    async def prompts_and_text(name: str | None, meeting_id: int):
        async with Client(env.server) as client:
            listed = await client.list_prompts()
            text = None
            if name:
                got = await client.get_prompt(name, {"meeting_id": str(meeting_id)})
                text = got.messages[0].content.text
            return {p.name: p for p in listed.prompts}, text

    prompts, text = anyio.run(prompts_and_text, "summary_default", env.ids.public)
    assert list(prompts) == ["summary_default"]
    assert [a.name for a in prompts["summary_default"].arguments] == ["meeting_id"]
    assert prompts["summary_default"].arguments[0].required is True
    assert "## Requirements" in text and f"meeting_id {env.ids.public}" in text
    assert "`save_summary`" in text and "template `default`" in text and "[H:MM:SS]" in text and "`truncated`" in text

    # the user adds a template and edits the default one in the app
    env.repo.save_template("client-requirements", "Client requirements", "Only requirements.", "List every requirement. UNIQUE-BODY-ONE")
    old = env.repo.get_template("default")
    env.repo.save_template("default", old.name, old.description, "Edited default body. UNIQUE-BODY-TWO", is_default=True)

    prompts, text = anyio.run(prompts_and_text, "summary_client_requirements", env.ids.long)
    assert sorted(prompts) == ["summary_client_requirements", "summary_default"]
    assert prompts["summary_client_requirements"].description == "Only requirements."
    assert "UNIQUE-BODY-ONE" in text and "template `client-requirements`" in text and f"meeting_id {env.ids.long}" in text
    _, text = anyio.run(prompts_and_text, "summary_default", env.ids.public)
    assert "UNIQUE-BODY-TWO" in text and "## Requirements" not in text
    assert "UNIQUE-BODY-TWO" in env.ok("get_template")["body"]
    assert "UNIQUE-BODY-ONE" in env.ok("get_template", {"slug": "client-requirements"})["body"]

    env.repo.delete_template("client-requirements")
    prompts, _ = anyio.run(prompts_and_text, None, 0)
    assert list(prompts) == ["summary_default"]


# --------------------------------------------------------------------------- no data folder, logging


def test_server_starts_without_a_data_folder_and_tools_say_so(mr_home):
    from mcp import Client

    from meetmerge.connector.server import build_server

    missing = mr_home / "does-not-exist"
    server = build_server(AppPaths(missing))  # real factories, opened lazily

    async def run():
        async with Client(server) as client:
            tools = await client.list_tools()
            prompts = await client.list_prompts()
            result = await client.call_tool("list_meetings", {})
            return tools.tools, prompts.prompts, result

    tools, prompts, result = anyio.run(run)
    assert len(tools) == len(MCP_TOOLS) and prompts == []
    assert result.is_error and NO_DATA_MESSAGE in result.content[0].text
    assert not missing.exists()  # the server never creates a data folder by itself


def test_nothing_from_a_meeting_is_logged(env, caplog):
    caplog.set_level(logging.DEBUG)
    pub = env.ids.public
    env.set_mcp(allow_private=True)
    env.ok("list_meetings")
    env.ok("search_meetings", {"query": PUBLIC_WORD})
    env.ok("get_meeting", {"meeting_id": pub})
    env.ok("get_transcript", {"meeting_id": pub})
    env.ok("get_transcript", {"meeting_id": env.ids.private})
    env.ok("get_summaries", {"meeting_id": pub})
    env.ok("save_summary", {"meeting_id": pub, "content": "SECRETSUMMARYTEXT [0:00:01]", "author": "SECRETAUTHOR"})
    env.ok("rename_speaker", {"meeting_id": pub, "speaker": "S1", "new_name": "SECRETNAME"})
    env.ok("update_meeting", {"meeting_id": pub, "title": "SECRETTITLE", "notes": "SECRETNOTES", "tags": ["secrettag"]})
    env.ok("fetch", {"id": f"meeting:{pub}"})
    env.error("get_transcript", {"meeting_id": pub, "speaker": "SECRETUNKNOWN"})
    env.error("get_meeting", {"meeting_id": 999999})
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("meetmerge"))
    for word in (PUBLIC_WORD, PRIVATE_WORD, "Kickoff", "Salary", "Good morning", "SECRET", "secrettag", "Speaker 1", "price list"):
        assert word not in ours, word
    # The SDK logs tool-error texts at INFO; the server process keeps the SDK at WARNING (see the stdio test).
    sdk_warnings = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("mcp") and r.levelno >= logging.WARNING)
    for word in (PUBLIC_WORD, PRIVATE_WORD, "Kickoff", "SECRET"):
        assert word not in sdk_warnings, word
