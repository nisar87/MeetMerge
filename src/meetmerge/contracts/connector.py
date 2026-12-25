"""Contract of the AI-assistant side (owner C): MCP tool shapes, export, Copy for AI, setup steps.

The MCP tool list below is the public interface for Claude, ChatGPT and other assistants (AI-3).
Tool names, argument names and result keys are fixed here; C implements them in connector/tools.py
on top of the Repository. The same tool functions serve stdio and HTTP.

All tools return a JSON object. Errors are returned as an MCP tool error with a plain sentence that
tells the assistant what to do next (e.g. 'Meeting 12 was not found. Call list_meetings.').
Private meetings do not exist for the MCP server unless Settings.mcp.allow_private is on (AI-8):
they are left out of lists and searches and 'not found' for every other tool.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, NotRequired, Protocol, TypedDict

from .types import TestResult

MCP_SERVER_NAME = "meetmerge"
MCP_HTTP_PATH = "/mcp"
MCP_TOKEN_URL_PREFIX = "/t"  # optional secret-path form: /t/<token>/mcp

# --------------------------------------------------------------------------- tool result shapes


class MeetingJson(TypedDict):
    id: int
    title: str
    started_at: str  # UTC ISO
    duration: str  # 'H:MM:SS'
    duration_ms: int
    tags: list[str]
    status: str  # MeetingStatus value
    has_transcript: bool
    is_private: bool
    summary_count: int
    engine: str | None
    model: str | None


class SpeakerJson(TypedDict):
    key: str  # 'me', 'S1', ...
    name: str


class MeetingDetailJson(MeetingJson):
    notes: str
    language: str | None
    speakers: list[SpeakerJson]
    summaries: list["SummaryHeadJson"]
    events: list[dict]  # [{'time': '0:12:03', 'kind': 'device_changed', ...}]
    has_audio: bool


class SegmentJson(TypedDict):
    id: int
    start: str  # 'H:MM:SS'
    start_ms: int
    end_ms: int
    speaker: str  # display name
    speaker_key: str
    text: str


class TranscriptJson(TypedDict):
    meeting_id: int
    title: str
    format: str  # 'text' | 'json'
    text: NotRequired[str]  # format='text': lines '[H:MM:SS] Speaker: text'
    segments: NotRequired[list[SegmentJson]]  # format='json'
    truncated: bool  # True: more follows; call again with start = next_start
    next_start: str | None  # 'H:MM:SS' to pass as `start` for the next page
    total_segments: int


class SummaryHeadJson(TypedDict):
    id: int
    template: str | None
    author: str
    created_at: str


class SummaryJson(SummaryHeadJson):
    content: str  # Markdown


class SearchHitJson(TypedDict):
    meeting_id: int
    title: str
    started_at: str
    kind: str  # 'segment' | 'summary' | 'meeting'
    time: str | None  # 'H:MM:SS' for segment hits
    snippet: str


class TemplateJson(TypedDict):
    slug: str
    name: str
    description: str
    is_default: bool
    body: NotRequired[str]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    read_only: bool  # sets the MCP annotation readOnlyHint; ChatGPT asks the user before non-read-only tools
    args: str  # argument list as documentation
    returns: str
    summary: str


# The complete tool list. `tests/contracts` checks that C's server registers exactly these names.
MCP_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("list_meetings", True,
             "limit: int = 20, offset: int = 0, date_from: str = '', date_to: str = '', tag: str = '', status: str = ''",
             "{'meetings': [MeetingJson], 'total': int}",
             "List meetings, newest first."),
    ToolSpec("search_meetings", True,
             "query: str, limit: int = 20",
             "{'results': [SearchHitJson]}",
             "Full-text search over transcripts, summaries, titles, notes and tags."),
    ToolSpec("get_meeting", True,
             "meeting_id: int",
             "MeetingDetailJson",
             "Details of one meeting: speakers, summaries (headers), events."),
    ToolSpec("get_transcript", True,
             "meeting_id: int, start: str = '', end: str = '', speaker: str = '', format: str = 'text'",
             "TranscriptJson",
             "The transcript: whole, a time range ('H:MM:SS', 'MM:SS' or seconds), or one speaker. Long transcripts come in pages."),
    ToolSpec("get_summaries", True,
             "meeting_id: int",
             "{'summaries': [SummaryJson]}",
             "All saved summaries of a meeting."),
    ToolSpec("save_summary", False,
             "meeting_id: int, content: str, template: str = '', author: str = ''",
             "{'summary_id': int, 'created_at': str}",
             "Save a summary (Markdown) into the app. Cite times as [H:MM:SS]."),
    ToolSpec("rename_speaker", False,
             "meeting_id: int, speaker: str, new_name: str",
             "{'speaker': SpeakerJson, 'lines_changed': int}",
             "Give a speaker a real name in one meeting."),
    ToolSpec("update_meeting", False,
             "meeting_id: int, title: str | None = None, tags: list[str] | None = None, notes: str | None = None",
             "MeetingJson",
             "Change title, tags or notes."),
    ToolSpec("list_templates", True,
             "",
             "{'templates': [TemplateJson]}",
             "Summary templates (also offered as MCP prompts)."),
    ToolSpec("get_template", True,
             "slug: str = ''",
             "TemplateJson (with body)",
             "The text of one template; '' gives the default. For clients without MCP prompt support."),
    ToolSpec("search", True,
             "query: str",
             "{'results': [{'id': str, 'title': str, 'url': str}]}",
             "ChatGPT deep-research compatible search. id is 'meeting:<id>'."),
    ToolSpec("fetch", True,
             "id: str",
             "{'id': str, 'title': str, 'text': str, 'url': str, 'metadata': dict}",
             "ChatGPT deep-research compatible fetch: the full transcript text of one meeting."),
)

# MCP prompts (AI-4): one per template, named 'summary_<slug with - replaced by _>', argument meeting_id: int.
# The prompt text = template body + fixed instructions: read with get_transcript, save with save_summary.
MCP_PROMPT_PREFIX = "summary_"


# --------------------------------------------------------------------------- export, Copy for AI, setup steps


class ExportFormat:
    MARKDOWN = "md"
    TEXT = "txt"
    JSON = "json"
    SRT = "srt"  # later-S
    DOCX = "docx"  # later-S


@dataclass(frozen=True, slots=True)
class CopyPayload:
    """AI-6 / D-7: what 'Copy for AI' puts on the clipboard, and how big it is (shown before copying)."""

    text: str
    chars: int
    approx_tokens: int  # chars / 4, rounded
    is_large: bool  # chars > Settings.copy_ai.large_chars


@dataclass(frozen=True, slots=True)
class SetupBlock:
    label: str  # e.g. 'Config file', 'Command'
    text: str  # ready to copy
    is_code: bool = True


@dataclass(frozen=True, slots=True)
class SetupGuide:
    """AI-5: steps for one client, generated for this install's paths, port and data folder."""

    client: str  # 'claude_desktop' | 'claude_code' | 'chatgpt' | 'other'
    title: str
    intro: str
    steps: tuple[str, ...]  # numbered sentences; '{block:N}' marks where SetupBlock N is shown
    blocks: tuple[SetupBlock, ...]
    warning: str = ""


class HttpServerHandle(Protocol):
    """The HTTP MCP server runs as a child process of the app (owner C provides this handle, owner D holds it)."""

    def start(self) -> None:
        """Start `python -m meetmerge.connector.server --http`. Raises ConnectorError if the port is in use."""
        ...

    def stop(self) -> None: ...

    def is_running(self) -> bool: ...

    def url(self) -> str:
        """e.g. 'http://127.0.0.1:8765/mcp'"""
        ...


class ConnectorError(Exception):
    def __init__(self, code: str, message: str = "") -> None:  # code: 'port_used' | 'no_token' | 'start_failed'
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


class ConnectorService(Protocol):
    """Everything the UI needs from owner C. Implemented by connector/service.py `ConnectorServiceImpl(paths, repo, settings_store, secrets)`."""

    def export_meeting(self, meeting_id: int, fmt: str, dest: Path) -> Path:
        """ST-6: write the meeting as Markdown, text or JSON. Returns the written file."""
        ...

    def render_export(self, meeting_id: int, fmt: str) -> str: ...

    def build_copy_for_ai(self, meeting_id: int, template_slug: str | None = None) -> CopyPayload: ...

    def setup_guides(self) -> list[SetupGuide]: ...

    def http_server(self) -> HttpServerHandle: ...

    def ensure_http_token(self) -> str:
        """Return the token, creating a random one (secrets.token_urlsafe(32)) if none exists."""
        ...

    def new_http_token(self) -> str: ...

    def test_stdio(self) -> TestResult:
        """CFG-4: start the stdio server as a child, list tools, call list_meetings."""
        ...

    def test_http(self, on_step: Callable[[str], None] | None = None) -> TestResult:
        """CFG-4: three checks: server answers, call without token is refused, call with token works."""
        ...

    def install_builtin_templates(self) -> None:
        """Insert the builtin templates if the templates table is empty (called at app start and by the MCP server)."""
        ...
