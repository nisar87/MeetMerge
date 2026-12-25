"""The built-in summary template (SUM-1, SUM-3) and the fixed instructions that go with every template.

Time citations are written as [H:MM:SS] (for example [0:12:34]). The app turns every [H:MM:SS] or
[MM:SS] in a saved summary into a link that jumps to that moment (SUM-5), so the template insists
on this exact form.

OWNER: C.
"""
from __future__ import annotations

import hashlib

from ..contracts.connector import MCP_PROMPT_PREFIX
from ..contracts.storage import Repository
from ..contracts.types import TemplateRow

DEFAULT_TEMPLATE_SLUG = "default"
DEFAULT_TEMPLATE_NAME = "Meeting summary"
DEFAULT_TEMPLATE_DESCRIPTION = (
    "Overview, questions asked, requirements, important discussion, decisions, action items, open points, "
    "and passages to check in the audio. Every item cites its time in the transcript."
)

DEFAULT_TEMPLATE_BODY = """\
Write a summary of this meeting from its transcript.

How to write

- Use plain, natural language, the way a careful colleague writes notes. Short sentences. No filler, no praise, no introduction and no closing remarks.
- Report only what was said in the meeting. Do not guess, do not add advice and do not fill gaps. When something was not said (an owner, a date, an answer), write "not stated".
- After every item give the transcript time in square brackets, exactly in this form: [0:12:34]. Use the time of the line where the point is made. If the point comes up again later, give both times: [0:12:34] [0:48:10].
- Use the speaker names exactly as the transcript shows them, for example "Me", "Speaker 1" or a real name.
- Keep names, numbers, dates, amounts and product terms exactly as they were spoken.
- Write in the main language of the meeting unless the user asks for another language.
- If the user's own notes are given with the meeting, use them: they show what matters to the user. Cover every point in them, with the transcript time where it was discussed. When a point is only in the notes and not in the transcript, write "(from your notes)" instead of a time.
- Use exactly the headings below, in this order. If a section has nothing, keep the heading and write "None."

## Overview

Three to five sentences: what the meeting was about, who took part, and what came out of it.

## Questions asked

One bullet for each question. Say who asked, what they asked, and the answer with the name of the person who answered. If nobody answered, write "not answered".

- **Speaker 1** asked whether the report can be exported to Excel. Answer (Me): yes, from the next release. [0:05:12]

## Requirements

Everything a person said they need, want or expect. One bullet each. Say who stated it and what is required, with any deadline, number, amount or limit exactly as spoken.

- **Speaker 2**: the export must handle 50,000 rows. Deadline: end of March. [0:14:03]

## Important discussion

The topics that were discussed at length or that matter for what happens next, and that are not already covered by another section. One bullet for each topic: what it was about, the main points or reasons on each side with the name of who made them, and where it ended.

- Moving the release to April: **Speaker 1** wants more time for testing, **Me** is worried about the contract date. It ended without a decision. [0:18:20]

## Decisions

What was agreed, and by whom. Do not list things that were only suggested.

- The pilot starts with the Lahore office only. Agreed by Speaker 1 and Me. [0:22:47]

## Action items

One bullet for each task: the owner, the task, and the due date. Write "not stated" when no owner or no date was given.

- **Me**: send the price list to Speaker 2. Due: Friday. [0:31:40]

## Open points

Questions and topics that ended without an answer or a decision. Say what is still needed to close each one.

- Who pays for the extra licences: not decided, Speaker 1 will ask finance. [0:36:15]

## Passages to check in the audio

Places where the transcript may be wrong or unclear: garbled words, a name or number that looks wrong, people talking over each other, a speaker label that seems to change in the middle of a sentence, or text that does not fit the conversation. Give the time, what the transcript says, and why it is doubtful.

- [0:41:09] The transcript says "fifteen or fifty licences". The number is unclear.

If an item in another section depends on such a passage, add "(check audio)" to that item.

The example bullets above only show the form. Do not copy their content.
"""


# SHA-256 of the built-in text of earlier versions. A stored template with one of these was never edited by the user.
_EARLIER_BODIES = {
    "fdf98ab55d8ff6c80d3fcfdc0df99153973f40017f607e7a39f464fe1e38337e",  # 0.1 and 0.2
}


def prompt_name(slug: str) -> str:
    """MCP prompt name of a template: 'summary_' + slug with '-' as '_'."""
    return MCP_PROMPT_PREFIX + slug.replace("-", "_")


def read_and_save_instructions(slug: str, meeting_id: int | None = None) -> str:
    """The fixed lines added after a template body for an assistant that reads through the connector."""
    which = f"meeting {meeting_id}" if meeting_id is not None else "the meeting"
    id_arg = f"meeting_id {meeting_id}" if meeting_id is not None else "the meeting's id"
    return (
        "How to do this with the MeetMerge tools\n\n"
        f"1. Call `get_meeting` ({id_arg}) for the speakers and the user's own notes. Then read {which} with `get_transcript` ({id_arg}). A long meeting comes in pages: "
        "while the result says `truncated` is true, call `get_transcript` again with `start` set to `next_start`, "
        "until you have read all of it. Read the whole meeting before you write.\n"
        "2. Cite times as `[H:MM:SS]`, taken from the start of the transcript line, for example [0:12:34].\n"
        f"3. Save the result with `save_summary` ({id_arg}, the summary as Markdown in `content`, "
        f"template `{slug}`). Then show the summary to the user."
    )


def template_with_instructions(template: TemplateRow, meeting_id: int | None = None) -> str:
    return template.body.rstrip() + "\n\n---\n\n" + read_and_save_instructions(template.slug, meeting_id)


def pick_default_template(templates: list[TemplateRow]) -> TemplateRow | None:
    """The template marked as default, else the one with slug 'default', else the first one."""
    for t in templates:
        if t.is_default:
            return t
    for t in templates:
        if t.slug == DEFAULT_TEMPLATE_SLUG:
            return t
    return templates[0] if templates else None


def install_builtin_templates(repo: Repository) -> bool:
    """Insert the built-in template if the templates table is empty, or bring it up to date when it still has the text of
    an earlier version. Returns True if something was written.

    Never overwrites: a template the user edited or added is left alone.
    """
    templates = repo.list_templates()
    if templates:
        for t in templates:
            if t.slug == DEFAULT_TEMPLATE_SLUG and t.is_builtin and hashlib.sha256(t.body.strip().encode("utf-8")).hexdigest() in _EARLIER_BODIES:
                repo.save_template(t.slug, t.name, DEFAULT_TEMPLATE_DESCRIPTION, DEFAULT_TEMPLATE_BODY, is_default=t.is_default, is_builtin=True)
                return True
        return False
    repo.save_template(
        DEFAULT_TEMPLATE_SLUG,
        DEFAULT_TEMPLATE_NAME,
        DEFAULT_TEMPLATE_DESCRIPTION,
        DEFAULT_TEMPLATE_BODY,
        is_default=True,
    )
    return True
