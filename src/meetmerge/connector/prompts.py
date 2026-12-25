"""One MCP prompt per summary template (AI-4).

Prompt name: 'summary_<slug with - as _>'. Argument: meeting_id. Text: the template body followed by
the fixed instructions (read with get_transcript, cite as [H:MM:SS], save with save_summary).

The templates are read from the database every time a client lists or gets prompts, so an edit in
the app shows up without restarting the server.

OWNER: C.
"""
from __future__ import annotations

import logging

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.prompts.base import Prompt

from ..contracts.types import TemplateRow
from .templates import prompt_name, template_with_instructions
from .tools import ConnectorState

log = logging.getLogger("meetmerge.connector.prompts")


def render_prompt(template: TemplateRow, meeting_id: int) -> str:
    return template_with_instructions(template, meeting_id)


class TemplatePrompts:
    """Keeps the prompts registered on a server equal to the templates in the database."""

    def __init__(self, server: MCPServer, state: ConnectorState) -> None:
        self._server = server
        self._state = state
        self._names: set[str] = set()

    def _templates(self) -> list[TemplateRow]:
        try:
            return list(self._state.repo().list_templates())
        except ToolError:
            return []  # no data folder: the server still starts, it just has no prompts
        except Exception as exc:
            log.error("could not read the templates: %s", type(exc).__name__)
            return []

    def sync(self) -> None:
        templates = self._templates()
        for name in self._names:
            try:
                self._server.remove_prompt(name)
            except ValueError:
                pass
        self._names = set()
        for template in templates:
            name = prompt_name(template.slug)
            if name in self._names:
                continue  # 'a-b' and 'a_b' give the same prompt name; the first one wins
            self._server.add_prompt(
                Prompt.from_function(
                    self._make_function(template.slug),
                    name=name,
                    title=template.name,
                    description=template.description or f"Write a summary with the template '{template.name}'.",
                )
            )
            self._names.add(name)

    def _make_function(self, slug: str):
        state = self._state

        def summary_prompt(meeting_id: int) -> str:
            # Read again at render time so the newest text of the template is used.
            for template in state.repo().list_templates():
                if template.slug == slug:
                    return render_prompt(template, meeting_id)
            raise ValueError("This template no longer exists. List the prompts again.")

        return summary_prompt
