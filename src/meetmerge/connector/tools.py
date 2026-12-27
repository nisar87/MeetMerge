"""The MCP tools of `contracts.connector.MCP_TOOLS`, written once and used by stdio and HTTP.

`MeetingTools` holds the logic as plain methods that return the `*Json` shapes (easy to test without
MCP). `register_tools` puts them on an `MCPServer`.

Rules kept here:
- Private meetings do not exist for an assistant unless `mcp.allow_private` is on (AI-8): they are
  left out of lists and searches, and every other tool answers "not found" with the same sentence
  it uses for an id that really does not exist.
- Write tools are refused when `mcp.allow_writes` is off.
- Long transcripts come in pages of at most `mcp.transcript_page_chars` characters.
- Nothing from a meeting (titles, text, summaries, names) is ever written to the log.

OWNER: C.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Callable, TypedDict

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from ..contracts.connector import (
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
from ..contracts.paths import AppPaths
from ..contracts.settings import Settings, SettingsStore
from ..contracts.storage import MeetingFilter, NotFound, Repository, StorageError
from ..contracts.types import (
    AudioState,
    MeetingDetail,
    MeetingEvent,
    MeetingRow,
    MeetingStatus,
    SegmentRow,
    Speaker,
    SummaryRow,
    TemplateRow,
)
from ..export.render import format_line, format_time, parse_time
from .templates import pick_default_template, prompt_name, template_with_instructions

log = logging.getLogger("meetmerge.connector.tools")

MEETING_URL_PREFIX = "meetmerge://meeting/"
FETCH_ID_PREFIX = "meeting:"
MAX_LIST_LIMIT = 200
MAX_SEARCH_LIMIT = 100
MAX_SUMMARY_CHARS = 200_000
MAX_TITLE_CHARS = 300
MAX_NOTES_CHARS = 100_000
MAX_NAME_CHARS = 80
MIN_PAGE_CHARS = 500
JSON_SEGMENT_OVERHEAD = 110  # rough size of the keys and numbers of one SegmentJson

CLOSE_OLD_AFTER_S = 60.0
MOVED_MESSAGE = (
    "Nothing was changed: the user chose another data folder in the app, so the meeting ids may be different now. "
    "Call list_meetings to see the current meetings, then try again with the right id."
)
NO_DATA_MESSAGE = (
    "The MeetMerge data folder could not be opened. "
    "Ask the user to start the MeetMerge app once and to check the data folder in Settings > Storage."
)
WRITES_OFF_MESSAGE = (
    "Changes by assistants are switched off in MeetMerge (Settings > AI assistants). "
    "Nothing was saved. Show the result to the user instead, or ask them to switch the setting on."
)


# --------------------------------------------------------------------------- result shapes of the wrapper objects


class MeetingListJson(TypedDict):
    meetings: list[MeetingJson]
    total: int


class SearchResultsJson(TypedDict):
    results: list[SearchHitJson]


class SummariesJson(TypedDict):
    summaries: list[SummaryJson]


class SavedSummaryJson(TypedDict):
    summary_id: int
    created_at: str


class RenamedSpeakerJson(TypedDict):
    speaker: SpeakerJson
    lines_changed: int


class TemplatesJson(TypedDict):
    templates: list[TemplateJson]


class DeepSearchItemJson(TypedDict):
    id: str
    title: str
    url: str


class DeepSearchJson(TypedDict):
    results: list[DeepSearchItemJson]


class FetchJson(TypedDict):
    id: str
    title: str
    text: str
    url: str
    metadata: dict[str, Any]


# --------------------------------------------------------------------------- shared state of one server process


class ConnectorState:
    """What the tools need: the repository (opened on first use) and the current settings.

    The settings file is read again whenever its modification time changes, so "allow AI access to
    private meetings" and "allow changes" take effect at once, without restarting the server.
    """

    def __init__(
        self,
        paths: AppPaths,
        *,
        repo: Repository | None = None,
        settings_store: SettingsStore | None = None,
        open_repo: Callable[[AppPaths], Repository] | None = None,
        open_settings: Callable[[AppPaths], SettingsStore] | None = None,
        find_home: Callable[[], Path] | None = None,
        on_moved: Callable[[AppPaths], None] = lambda _paths: None,
    ) -> None:
        """`find_home`: asked before every use, so that a server the assistant started long ago follows the data
        folder when the user changes it in the app."""
        self.paths = paths
        self._repo = repo
        self._settings_store = settings_store
        self._open_repo = open_repo
        self._open_settings = open_settings
        self._lock = threading.RLock()
        self._settings: Settings | None = None
        self._settings_key: tuple[int, int] | None = None
        self._templates_checked = False
        self._find_home = find_home
        self._on_moved = on_moved
        self._moved = False

    # ---- the data folder
    def _follow_home(self) -> None:
        """Called with the lock held."""
        if self._find_home is None:
            return
        home = self._find_home()
        if home == self.paths.home:
            return
        log.info("the data folder changed; using the new one from now on")
        old, self._repo = self._repo, None
        self._settings_store = self._settings = self._settings_key = None
        self._templates_checked = False
        self._moved = True
        self.paths = AppPaths(home)
        self._on_moved(self.paths)
        if old is not None:
            # A call that runs right now may still use it. Closed soon, so that the user can delete the old folder.
            timer = threading.Timer(CLOSE_OLD_AFTER_S, old.close)
            timer.daemon = True
            timer.start()

    def take_moved(self) -> bool:
        """True once after the folder changed: ids the assistant knows may belong to other meetings now."""
        with self._lock:
            self._follow_home()
            moved, self._moved = self._moved, False
            return moved

    # ---- repository
    def repo(self) -> Repository:
        with self._lock:
            self._follow_home()
            if self._repo is None:
                if self._open_repo is None or not self.paths.home.is_dir():
                    # Never create a data folder from here: a wrong path must be visible, not papered over.
                    raise ToolError(NO_DATA_MESSAGE)
                try:
                    self._repo = self._open_repo(self.paths)
                except Exception as exc:  # the error text may hold a path, never meeting content
                    log.error("could not open the database: %s", type(exc).__name__)
                    raise ToolError(NO_DATA_MESSAGE) from None
            if not self._templates_checked:
                self._templates_checked = True
                try:
                    from .templates import install_builtin_templates

                    install_builtin_templates(self._repo)
                except Exception as exc:
                    log.warning("could not install the built-in template: %s", type(exc).__name__)
            return self._repo

    def close(self) -> None:
        with self._lock:
            if self._repo is not None and self._open_repo is not None:
                try:
                    self._repo.close()
                except Exception:
                    pass
                self._repo = None

    # ---- settings
    def _file_key(self) -> tuple[int, int] | None:
        try:
            st = Path(self.paths.settings_file).stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def settings(self) -> Settings:
        with self._lock:
            self._follow_home()
            if self._settings_store is None:
                if self._open_settings is None:
                    return Settings()
                try:
                    self._settings_store = self._open_settings(self.paths)
                except Exception as exc:
                    log.error("could not open the settings: %s", type(exc).__name__)
                    return Settings()  # the defaults are the safe side: private hidden, localhost only
            key = self._file_key()
            if self._settings is None or key is None or key != self._settings_key:
                try:
                    self._settings = self._settings_store.load()
                except Exception as exc:
                    log.error("could not read the settings: %s", type(exc).__name__)
                    if self._settings is None:
                        self._settings = Settings()
                self._settings_key = key
            return self._settings


# --------------------------------------------------------------------------- converters


def local_time(stored: str) -> str:
    """'2026-12-25T07:30:12Z' -> '2026-12-25T12:30:12+05:00': the time the user saw on the clock of this PC."""
    try:
        return datetime.fromisoformat(stored.replace("Z", "+00:00")).astimezone().isoformat(timespec="seconds")
    except ValueError:
        return stored


def meeting_json(row: MeetingRow) -> MeetingJson:
    return {
        "id": row.id,
        "title": row.title,
        "started_at": local_time(row.started_at),
        "duration": format_time(row.duration_ms),
        "duration_ms": row.duration_ms,
        "tags": list(row.tags),
        "status": str(row.status.value if isinstance(row.status, MeetingStatus) else row.status),
        "has_transcript": bool(row.has_transcript),
        "is_private": bool(row.is_private),
        "summary_count": int(row.summary_count),
        "engine": row.engine_used,
        "model": row.model_used,
    }


def speaker_json(speaker: Speaker) -> SpeakerJson:
    return {"key": speaker.key, "name": speaker.name}


def summary_head_json(summary: SummaryRow) -> SummaryHeadJson:
    return {
        "id": summary.id,
        "template": summary.template_slug,
        "author": summary.author,
        "created_at": local_time(summary.created_at),
    }


def summary_json(summary: SummaryRow) -> SummaryJson:
    return {
        "id": summary.id,
        "template": summary.template_slug,
        "author": summary.author,
        "created_at": local_time(summary.created_at),
        "content": summary.content_md,
    }


def segment_json(seg: SegmentRow) -> SegmentJson:
    return {
        "id": seg.id,
        "start": format_time(seg.start_ms),
        "start_ms": seg.start_ms,
        "end_ms": seg.end_ms,
        "speaker": seg.speaker_name,
        "speaker_key": seg.speaker_key,
        "text": seg.text,
    }


def template_json(template: TemplateRow, *, with_body: bool = False) -> TemplateJson:
    out: TemplateJson = {
        "slug": template.slug,
        "name": template.name,
        "description": template.description,
        "is_default": bool(template.is_default),
    }
    if with_body:
        out["body"] = template_with_instructions(template)
    return out


def meeting_detail_json(detail: MeetingDetail, summaries: list[SummaryRow]) -> MeetingDetailJson:
    events: list[dict] = []
    for ev in detail.events:
        item: dict[str, Any] = {"time": format_time(ev.t_ms), "kind": ev.kind}
        if ev.stream is not None:
            item["stream"] = str(ev.stream)
        for key, value in ev.detail.items():
            if key not in item:
                item[key] = value if isinstance(value, (str, int, float, bool)) or value is None else str(value)
        events.append(item)
    base = meeting_json(detail.row)
    return {
        **base,
        "notes": detail.notes,
        "language": detail.language,
        "speakers": [speaker_json(s) for s in detail.speakers],
        "summaries": [summary_head_json(s) for s in summaries],
        "events": events,
        "has_audio": detail.row.audio_state in (AudioState.JOURNAL, AudioState.FINAL),
    }


def _not_found(meeting_id: int) -> ToolError:
    return ToolError(f"Meeting {meeting_id} was not found. Call list_meetings to see the meetings and their ids.")


def _clean_date(value: str, name: str) -> str:
    """A day of the user's calendar (or a full time) -> the stored form, UTC. `date_to` includes the whole day."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        if len(value) <= 10:
            when = datetime.combine(date.fromisoformat(value), time.max if name == "date_to" else time.min)
        else:
            when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError):
        raise ToolError(f"{name} must be a date like 2026-12-25 (or a full ISO date and time).") from None


def _weight(text: str) -> int:
    """Room a text takes for an assistant, in English characters: Urdu, Arabic or Chinese letters need about three times as much."""
    return len(text) + 2 * sum(1 for ch in text if ch > "\u024f")


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def parse_fetch_id(value: str) -> int:
    text = str(value).strip()
    for prefix in (FETCH_ID_PREFIX, MEETING_URL_PREFIX):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    if not re.fullmatch(r"\d{1,12}", text):
        raise ToolError("The id must look like 'meeting:12'. Call search first; it returns the ids.")
    return int(text)


# --------------------------------------------------------------------------- the tools


class MeetingTools:
    """The tool logic. Every public method is one MCP tool and returns a JSON-ready dict."""

    def __init__(self, state: ConnectorState) -> None:
        self.state = state

    # ---- helpers
    def _allow_private(self) -> bool:
        return bool(self.state.settings().mcp.allow_private)

    def _require_writes(self) -> None:
        if not self.state.settings().mcp.allow_writes:
            raise ToolError(WRITES_OFF_MESSAGE)
        if self.state.take_moved():
            raise ToolError(MOVED_MESSAGE)

    def _detail(self, meeting_id: int) -> MeetingDetail:
        """The meeting, or the 'not found' error. A hidden private meeting gives exactly the same error."""
        if isinstance(meeting_id, bool) or not isinstance(meeting_id, int):
            raise ToolError("meeting_id must be a whole number. Call list_meetings to see the ids.")
        try:
            detail = self.state.repo().get_meeting(meeting_id)
        except NotFound:
            raise _not_found(meeting_id) from None
        if detail.row.is_private and not self._allow_private():
            raise _not_found(meeting_id)
        return detail

    def _visible_ids(self, ids: list[int]) -> set[int]:
        """Second check behind the repository's own private filter: ids an assistant may see."""
        if self._allow_private():
            return set(ids)
        repo = self.state.repo()
        visible: set[int] = set()
        for meeting_id in dict.fromkeys(ids):
            try:
                if not repo.get_meeting(meeting_id).row.is_private:
                    visible.add(meeting_id)
            except NotFound:
                continue
        return visible

    def _page_chars(self) -> int:
        try:
            return max(MIN_PAGE_CHARS, int(self.state.settings().mcp.transcript_page_chars))
        except (TypeError, ValueError):
            return 60000

    def _match_speaker(self, meeting_id: int, wanted: str) -> Speaker:
        speakers = self.state.repo().list_speakers(meeting_id)
        needle = wanted.strip().casefold()
        for sp in speakers:
            if sp.key.casefold() == needle:
                return sp
        for sp in speakers:
            if sp.name.strip().casefold() == needle:
                return sp
        known = ", ".join(f"{sp.name} ({sp.key})" for sp in speakers) or "none"
        raise ToolError(f"This meeting has no speaker with that name or key. Its speakers are: {known}.")

    def _transcript_page(
        self, detail: MeetingDetail, start: str, end: str, speaker: str, as_json: bool
    ) -> tuple[list[SegmentRow], bool, str | None, int]:
        """(segments of this page, truncated, next_start, number of segments in the whole selection)."""
        repo = self.state.repo()
        meeting_id = detail.row.id
        if repo.get_transcript_info(meeting_id) is None:
            status = str(detail.row.status)
            raise ToolError(
                f"Meeting {meeting_id} has no transcript yet (status: {status}). "
                "The user can start the transcription in the MeetMerge app."
            )
        try:
            start_ms = parse_time(start) if str(start).strip() else None
            end_ms = parse_time(end) if str(end).strip() else None
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        if start_ms is not None and end_ms is not None and end_ms <= start_ms:
            raise ToolError("`end` must be later than `start`.")
        speaker_key = self._match_speaker(meeting_id, speaker).key if speaker.strip() else None

        # The time rule is applied here, not in the repository, so that paging is exact:
        # a line belongs to the range when it STARTS at or after `start` and before `end`.
        rows = repo.get_segments(meeting_id, speaker=speaker_key)
        selected = sorted(
            (
                s
                for s in rows
                if (start_ms is None or s.start_ms >= start_ms) and (end_ms is None or s.start_ms < end_ms)
            ),
            key=lambda s: (s.start_ms, s.idx),
        )
        budget = self._page_chars()
        page: list[SegmentRow] = []
        used = 0
        for seg in selected:
            cost = (_weight(seg.text) + _weight(seg.speaker_name) + JSON_SEGMENT_OVERHEAD) if as_json else (_weight(format_line(seg)) + 1)
            if page and used + cost > budget:
                break
            page.append(seg)
            used += cost
        # Lines that start at the very same millisecond stay on one page, because the next call
        # starts AT next_start and would otherwise repeat or skip them.
        n = len(page)
        while 0 < n < len(selected) and selected[n].start_ms == selected[n - 1].start_ms:
            n += 1
        page = selected[:n]
        truncated = n < len(selected)
        next_start = format_time(selected[n].start_ms, millis=True) if truncated else None
        return page, truncated, next_start, len(selected)

    # ---- read tools
    def list_meetings(
        self, limit: int = 20, offset: int = 0, date_from: str = "", date_to: str = "", tag: str = "", status: str = ""
    ) -> MeetingListJson:
        statuses: tuple[MeetingStatus, ...] = ()
        if status.strip():
            try:
                statuses = (MeetingStatus(status.strip().lower()),)
            except ValueError:
                raise ToolError("Unknown status. Use one of: " + ", ".join(s.value for s in MeetingStatus) + ".") from None
        allow = self._allow_private()
        flt = MeetingFilter(
            statuses=statuses,
            tag=tag.strip(),
            date_from=_clean_date(date_from, "date_from"),
            date_to=_clean_date(date_to, "date_to"),
            include_private=allow,
            limit=max(1, min(int(limit), MAX_LIST_LIMIT)),
            offset=max(0, int(offset)),
        )
        repo = self.state.repo()
        rows = [r for r in repo.list_meetings(flt) if allow or not r.is_private]
        return {"meetings": [meeting_json(r) for r in rows], "total": int(repo.count_meetings(flt))}

    def _search(self, query: str, limit: int) -> list:
        """Every word must match. When nothing has all of them (assistants like to search with whole questions), the meetings
        with the most of the words come first."""
        repo, private = self.state.repo(), self._allow_private()
        hits = list(repo.search(query, include_private=private, limit=limit))
        words = list(dict.fromkeys(w.lower() for w in re.findall(r"\w+", query) if len(w) > 2 or not w.isascii()))[:12]
        if hits or len(words) < 2:
            return hits
        found: dict[int, list] = {}
        for word in words:
            seen: set[int] = set()
            for h in repo.search(word, include_private=private, limit=MAX_SEARCH_LIMIT):
                if h.meeting_id not in seen:
                    seen.add(h.meeting_id)
                    found.setdefault(h.meeting_id, []).append(h)
        best = sorted(found.values(), key=lambda hs: (len(hs), hs[0].started_at), reverse=True)
        return [h for hs in best for h in hs][:limit]

    def search_meetings(self, query: str, limit: int = 20) -> SearchResultsJson:
        if not query.strip():
            raise ToolError("Give some words to search for.")
        limit = max(1, min(int(limit), MAX_SEARCH_LIMIT))
        hits = self._search(query, limit)
        visible = self._visible_ids([h.meeting_id for h in hits])
        results: list[SearchHitJson] = [
            {
                "meeting_id": h.meeting_id,
                "title": h.meeting_title,
                "started_at": local_time(h.started_at),
                "kind": h.kind,
                "time": format_time(h.start_ms) if h.start_ms is not None else None,
                "snippet": h.snippet,
            }
            for h in hits
            if h.meeting_id in visible
        ]
        return {"results": results[:limit]}

    def get_meeting(self, meeting_id: int) -> MeetingDetailJson:
        detail = self._detail(meeting_id)
        return meeting_detail_json(detail, self.state.repo().list_summaries(meeting_id))

    def get_transcript(
        self, meeting_id: int, start: str = "", end: str = "", speaker: str = "", format: str = "text"
    ) -> TranscriptJson:
        fmt = (format or "text").strip().lower()
        if fmt not in ("text", "json"):
            raise ToolError("format must be 'text' or 'json'.")
        detail = self._detail(meeting_id)
        page, truncated, next_start, total = self._transcript_page(detail, start, end, speaker, fmt == "json")
        result: TranscriptJson = {
            "meeting_id": detail.row.id,
            "title": detail.row.title,
            "format": fmt,
            "truncated": truncated,
            "next_start": next_start,
            "total_segments": total,
        }
        if fmt == "json":
            result["segments"] = [segment_json(s) for s in page]
        else:
            result["text"] = "\n".join(format_line(s) for s in page)
        return result

    def get_summaries(self, meeting_id: int) -> SummariesJson:
        self._detail(meeting_id)
        return {"summaries": [summary_json(s) for s in self.state.repo().list_summaries(meeting_id)]}

    def list_templates(self) -> TemplatesJson:
        return {"templates": [template_json(t) for t in self.state.repo().list_templates()]}

    def get_template(self, slug: str = "") -> TemplateJson:
        templates = self.state.repo().list_templates()
        wanted = slug.strip()
        if not wanted:
            chosen = pick_default_template(templates)
            if chosen is None:
                raise ToolError("There are no summary templates. The user can add one in Settings > Templates.")
            return template_json(chosen, with_body=True)
        chosen = self._find_template(templates, wanted)
        if chosen is None:
            known = ", ".join(t.slug for t in templates) or "none"
            raise ToolError(f"There is no template with that slug. The templates are: {known}.")
        return template_json(chosen, with_body=True)

    @staticmethod
    def _find_template(templates: list[TemplateRow], wanted: str) -> TemplateRow | None:
        needle = wanted.strip().casefold()
        for t in templates:
            if t.slug.casefold() == needle or prompt_name(t.slug).casefold() == needle:
                return t
        for t in templates:
            if t.name.strip().casefold() == needle:
                return t
        return None

    def search(self, query: str) -> DeepSearchJson:
        if not query.strip():
            return {"results": []}
        hits = self._search(query, 50)
        visible = self._visible_ids([h.meeting_id for h in hits])
        seen: dict[int, DeepSearchItemJson] = {}
        for h in hits:
            if h.meeting_id in visible and h.meeting_id not in seen:
                seen[h.meeting_id] = {
                    "id": f"{FETCH_ID_PREFIX}{h.meeting_id}",
                    "title": h.meeting_title,
                    "url": f"{MEETING_URL_PREFIX}{h.meeting_id}",
                }
        return {"results": list(seen.values())}

    def fetch(self, id: str) -> FetchJson:  # noqa: A002 - the argument name is fixed by ChatGPT
        meeting_id = parse_fetch_id(id)
        detail = self._detail(meeting_id)
        row = detail.row
        metadata: dict[str, Any] = {
            "meeting_id": row.id,
            "started_at": local_time(row.started_at),
            "duration": format_time(row.duration_ms),
            "tags": list(row.tags),
            "speakers": [s.name for s in detail.speakers],
            "status": str(row.status),
            "truncated": False,
            "next_start": None,
        }
        if self.state.repo().get_transcript_info(meeting_id) is None:
            text = "This meeting has no transcript yet."
        else:
            page, truncated, next_start, total = self._transcript_page(detail, "", "", "", False)
            text = "\n".join(format_line(s) for s in page)
            metadata["total_segments"] = total
            if truncated:
                metadata["truncated"] = True
                metadata["next_start"] = next_start
                text += (
                    f"\n\n[The transcript continues. Call get_transcript with meeting_id {row.id} "
                    f"and start {next_start} to read the rest.]"
                )
        return {
            "id": f"{FETCH_ID_PREFIX}{row.id}",
            "title": row.title,
            "text": text,
            "url": f"{MEETING_URL_PREFIX}{row.id}",
            "metadata": metadata,
        }

    # ---- write tools
    def save_summary(
        self, meeting_id: int, content: str, template: str = "", author: str = "", client_name: str = ""
    ) -> SavedSummaryJson:
        self._require_writes()
        self._detail(meeting_id)
        text = (content or "").strip()
        if not text:
            raise ToolError("The summary is empty. Put the summary text (Markdown) in `content`.")
        if len(text) > MAX_SUMMARY_CHARS:
            raise ToolError(f"The summary is too long ({len(text)} characters). Keep it under {MAX_SUMMARY_CHARS}.")
        repo = self.state.repo()
        slug: str | None = None
        if template.strip():
            templates = repo.list_templates()
            chosen = self._find_template(templates, template)
            if chosen is None:
                known = ", ".join(t.slug for t in templates) or "none"
                raise ToolError(
                    f"There is no template with that slug. The templates are: {known}. "
                    "Leave `template` empty if you used none."
                )
            slug = chosen.slug
        who = _one_line(author)[:MAX_NAME_CHARS] or _one_line(client_name)[:MAX_NAME_CHARS] or "AI assistant"
        row = repo.add_summary(meeting_id, text, author=who, source="mcp", template_slug=slug)
        log.info("summary %d saved for meeting %d (%d chars)", row.id, meeting_id, len(text))
        return {"summary_id": row.id, "created_at": row.created_at}

    def rename_speaker(self, meeting_id: int, speaker: str, new_name: str) -> RenamedSpeakerJson:
        self._require_writes()
        self._detail(meeting_id)
        name = _one_line(new_name)
        if not name:
            raise ToolError("new_name is empty. Give the name to show for this speaker.")
        if len(name) > MAX_NAME_CHARS:
            raise ToolError(f"new_name is too long. Keep it under {MAX_NAME_CHARS} characters.")
        if not speaker.strip():
            raise ToolError("Say which speaker to rename: a key such as 'S1' or the current name such as 'Speaker 1'.")
        repo = self.state.repo()
        if repo.get_transcript_info(meeting_id) is None:
            raise ToolError(f"Meeting {meeting_id} has no transcript yet, so it has no speakers to rename.")
        current = self._match_speaker(meeting_id, speaker)
        try:
            updated = repo.rename_speaker(meeting_id, current.key, name)
        except NotFound:
            raise ToolError("That speaker was not found in this meeting. Call get_meeting to see the speakers.") from None
        lines = len(repo.get_segments(meeting_id, speaker=updated.key))
        log.info("speaker renamed in meeting %d (%d lines)", meeting_id, lines)
        return {"speaker": speaker_json(updated), "lines_changed": lines}

    def update_meeting(
        self, meeting_id: int, title: str | None = None, tags: list[str] | None = None, notes: str | None = None
    ) -> MeetingJson:
        self._require_writes()
        self._detail(meeting_id)
        if title is None and tags is None and notes is None:
            raise ToolError("Nothing to change. Give at least one of: title, tags, notes.")
        clean_title: str | None = None
        if title is not None:
            clean_title = _one_line(title)
            if not clean_title:
                raise ToolError("The title cannot be empty.")
            if len(clean_title) > MAX_TITLE_CHARS:
                raise ToolError(f"The title is too long. Keep it under {MAX_TITLE_CHARS} characters.")
        clean_tags: list[str] | None = None
        if tags is not None:
            clean_tags = []
            for tag in tags:
                word = "-".join(str(tag).split()).strip("-")[:50]  # a tag has no spaces
                if word and word not in clean_tags:
                    clean_tags.append(word)
            if len(clean_tags) > 30:
                raise ToolError("Too many tags. Keep it to 30 or fewer.")
        # What the user wrote is never lost: notes and tags are added to, and a replaced title is remembered so that
        # the app can offer to put it back.
        repo = self.state.repo()
        old = repo.get_meeting(meeting_id)
        all_notes: str | None = None
        if notes is not None:
            added = notes.strip()
            if not added:
                raise ToolError("`notes` is empty. It is added to the notes; notes can only be deleted in the app.")
            mine = old.notes.rstrip()
            # an assistant that sends the old notes back with something added has already joined them
            all_notes = added if not mine or added.startswith(mine) or added.endswith(mine) else f"{mine}\n\n{added}"
            if len(all_notes) > MAX_NOTES_CHARS:
                raise ToolError(f"The notes would be too long. Keep them under {MAX_NOTES_CHARS} characters.")
        if clean_tags is not None:
            known = {tag.casefold() for tag in old.row.tags}
            clean_tags = [*old.row.tags, *(tag for tag in clean_tags if tag.casefold() not in known)]
            if len(clean_tags) > 30:
                raise ToolError("Too many tags. Keep it to 30 or fewer.")
        if clean_title is not None and clean_title != old.row.title:
            repo.add_events(meeting_id, [MeetingEvent(t_ms=0, kind="title_changed", detail={"old": old.row.title, "new": clean_title})])
        # is_private and consent_given are never passed: an assistant cannot change them.
        row = repo.update_meeting(meeting_id, title=clean_title, tags=clean_tags, notes=all_notes)
        log.info("meeting %d updated by an assistant", meeting_id)
        return meeting_json(row)


# --------------------------------------------------------------------------- registration on the MCP server

_DESCRIPTIONS: dict[str, str] = {
    "list_meetings": (
        "List recorded meetings, newest first. Returns id, title, start time (local time of the user's PC), duration, tags, status and "
        "whether a transcript exists. `total` is the number of meetings that match; use `offset` to page. "
        "Filters: date_from / date_to (YYYY-MM-DD, days of the user's calendar, both included), tag, status (for example 'ready' = has a transcript)."
    ),
    "search_meetings": (
        "Full-text search over transcripts, summaries, titles, notes and tags. Use a few key words, not a "
        "whole question. If no place has every word, the meetings with the most of the words come first. "
        "Each hit gives the meeting, the kind of hit, the transcript time for spoken lines, and a snippet "
        "with the match between [[ and ]]."
    ),
    "get_meeting": (
        "Details of one meeting: the user's own notes, language, the speakers (key and display name), the saved summaries "
        "(headers only) and recording events such as a device change."
    ),
    "get_transcript": (
        "The transcript of a meeting as lines '[H:MM:SS] Speaker: text'. Give `start` and/or `end` "
        "('H:MM:SS', 'MM:SS' or seconds) for a time range: lines that start at or after `start` and before `end`. "
        "Give `speaker` (key such as 'S1' or display name) for one speaker. format='json' returns segments "
        "with ids and millisecond times. Long meetings come in pages: when `truncated` is true, call again with "
        "`start` = `next_start` and repeat until `truncated` is false."
    ),
    "get_summaries": "All saved summaries of a meeting, with their full Markdown text, template, author and time.",
    "save_summary": (
        "Save a summary (Markdown) into the MeetMerge app so the user sees it on the meeting page. "
        "Cite transcript times as [H:MM:SS], for example [0:12:34]; the app turns them into links to the audio. "
        "`template` is the slug of the template you followed, `author` your assistant or model name."
    ),
    "rename_speaker": (
        "Give a speaker a real name in one meeting, for example 'S1' or 'Speaker 1' becomes 'Ayesha'. "
        "Applies to all of that speaker's lines in that meeting. Only do this when the user asked for it or confirmed the name."
    ),
    "update_meeting": (
        "Change the title of a meeting, or add tags (words without spaces) or notes. `tags` and `notes` are added to what is "
        "there; removing them is only possible in the app. Leave out what should stay as it is."
    ),
    "list_templates": "The summary templates of the app (also offered as MCP prompts). Use get_template for the text of one.",
    "get_template": (
        "The full text of one summary template, with the instructions for reading the meeting and saving the result. "
        "An empty slug gives the default template. Follow it when the user asks for a summary."
    ),
    "search": "Search the recorded meetings. Returns matching meetings as {id, title, url}; pass an id to `fetch`.",
    "fetch": (
        "The transcript text of one meeting by id ('meeting:<number>') as returned by `search`. "
        "For a very long meeting the text is the first part and metadata.next_start says where get_transcript continues."
    ),
}


def _client_name(ctx: Context | None) -> str:
    """Name the MCP client gave about itself (clientInfo.name). Only used as the default author of a summary."""
    try:
        params = ctx.session.client_params  # type: ignore[union-attr]
        return str(params.client_info.name or "") if params is not None else ""
    except Exception:
        return ""


def _guard(name: str, call: Callable[[], Any]) -> Any:
    """Run one tool. Known problems become a plain sentence for the assistant; nothing else leaks out."""
    try:
        return call()
    except ToolError:
        raise
    except NotFound:
        raise ToolError("That item was not found. Call list_meetings to see the meetings and their ids.") from None
    except StorageError as exc:
        log.error("tool %s: storage error (%s)", name, type(exc).__name__)
        raise ToolError("The meeting database could not be read or changed just now. Try again in a moment.") from None
    except Exception as exc:
        # Type name only: an exception text could contain meeting content.
        log.error("tool %s failed: %s", name, type(exc).__name__)
        raise ToolError(f"The tool {name} failed inside MeetMerge ({type(exc).__name__}). Tell the user.") from None


def register_tools(server: MCPServer, tools: MeetingTools) -> None:
    """Register every tool of MCP_TOOLS on the server, with the read-only annotation from the contract."""
    specs = {spec.name: spec for spec in MCP_TOOLS}

    def options(name: str) -> dict[str, Any]:
        spec = specs[name]
        return {
            "name": name,
            "description": _DESCRIPTIONS[name],
            "annotations": ToolAnnotations(
                read_only_hint=spec.read_only,
                destructive_hint=False,
                idempotent_hint=spec.read_only or name != "save_summary",
                open_world_hint=False,
            ),
            "structured_output": True,
        }

    @server.tool(**options("list_meetings"))
    def list_meetings(
        limit: int = 20, offset: int = 0, date_from: str = "", date_to: str = "", tag: str = "", status: str = ""
    ) -> MeetingListJson:
        return _guard("list_meetings", lambda: tools.list_meetings(limit, offset, date_from, date_to, tag, status))

    @server.tool(**options("search_meetings"))
    def search_meetings(query: str, limit: int = 20) -> SearchResultsJson:
        return _guard("search_meetings", lambda: tools.search_meetings(query, limit))

    @server.tool(**options("get_meeting"))
    def get_meeting(meeting_id: int) -> MeetingDetailJson:
        return _guard("get_meeting", lambda: tools.get_meeting(meeting_id))

    @server.tool(**options("get_transcript"))
    def get_transcript(
        meeting_id: int, start: str = "", end: str = "", speaker: str = "", format: str = "text"  # noqa: A002
    ) -> TranscriptJson:
        return _guard("get_transcript", lambda: tools.get_transcript(meeting_id, start, end, speaker, format))

    @server.tool(**options("get_summaries"))
    def get_summaries(meeting_id: int) -> SummariesJson:
        return _guard("get_summaries", lambda: tools.get_summaries(meeting_id))

    @server.tool(**options("save_summary"))
    def save_summary(meeting_id: int, content: str, ctx: Context, template: str = "", author: str = "") -> SavedSummaryJson:
        client = _client_name(ctx)
        return _guard("save_summary", lambda: tools.save_summary(meeting_id, content, template, author, client))

    @server.tool(**options("rename_speaker"))
    def rename_speaker(meeting_id: int, speaker: str, new_name: str) -> RenamedSpeakerJson:
        return _guard("rename_speaker", lambda: tools.rename_speaker(meeting_id, speaker, new_name))

    @server.tool(**options("update_meeting"))
    def update_meeting(
        meeting_id: int, title: str | None = None, tags: list[str] | None = None, notes: str | None = None
    ) -> MeetingJson:
        return _guard("update_meeting", lambda: tools.update_meeting(meeting_id, title, tags, notes))

    @server.tool(**options("list_templates"))
    def list_templates() -> TemplatesJson:
        return _guard("list_templates", tools.list_templates)

    @server.tool(**options("get_template"))
    def get_template(slug: str = "") -> TemplateJson:
        return _guard("get_template", lambda: tools.get_template(slug))

    @server.tool(**options("search"))
    def search(query: str) -> DeepSearchJson:
        return _guard("search", lambda: tools.search(query))

    @server.tool(**options("fetch"))
    def fetch(id: str) -> FetchJson:  # noqa: A002
        return _guard("fetch", lambda: tools.fetch(id))

    registered = {
        "list_meetings", "search_meetings", "get_meeting", "get_transcript", "get_summaries", "save_summary",
        "rename_speaker", "update_meeting", "list_templates", "get_template", "search", "fetch",
    }
    if registered != set(specs):  # a contract change must not go unnoticed
        raise RuntimeError(f"MCP tool list differs from the contract: {sorted(registered ^ set(specs))}")
