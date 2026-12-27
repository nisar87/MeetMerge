"""Setup guides for Claude Desktop, Claude Code, ChatGPT and other clients (AI-5).

This module only builds text for the user to copy. It never writes to another program's
configuration file and never registers the server anywhere.

OWNER: C.
"""
from __future__ import annotations

import glob
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from ..contracts.connector import MCP_HTTP_PATH, MCP_SERVER_NAME, MCP_TOKEN_URL_PREFIX, SetupBlock, SetupGuide
from ..contracts.paths import ENV_HOME
from ..contracts.settings import Settings
from ..updates import stable_path

TOKEN_PLACEHOLDER = "<token>"
EXE_NAME = "meetmerge-mcp.exe"
SERVER_MODULE = "meetmerge.connector.server"


@dataclass(frozen=True, slots=True)
class ServerCommand:
    """How a client starts the stdio server on this install."""

    command: str
    args: tuple[str, ...]
    env: Mapping[str, str]

    def command_line(self) -> str:
        return " ".join([_quote(self.command), *(_quote(a) for a in self.args)])


def _quote(value: str) -> str:
    return f'"{value}"' if (" " in value or not value) else value


def find_server_command(python_exe: str | None = None, environ: Mapping[str, str] | None = None) -> ServerCommand:
    """The exe made by `uv sync` next to the running Python; if it is missing, `python -m ...`."""
    environ = os.environ if environ is None else environ
    python = Path(python_exe or sys.executable)
    env: dict[str, str] = {}
    if environ.get(ENV_HOME):
        # The app runs with a data folder from the environment; a client must start the server with the same one.
        env[ENV_HOME] = str(Path(environ[ENV_HOME]))
    exe = python.parent / EXE_NAME
    if exe.is_file():
        return ServerCommand(str(stable_path(exe)), (), env)  # an update must not break the assistant's settings
    console_python = python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python
    return ServerCommand(str(console_python), ("-m", SERVER_MODULE), env)


def find_claude_desktop_config(environ: Mapping[str, str] | None = None) -> tuple[Path, bool]:
    """(path of claude_desktop_config.json, whether it exists). Only looks; never creates or reads the file."""
    environ = os.environ if environ is None else environ
    local = environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    roaming = environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    name = "claude_desktop_config.json"
    candidates: list[Path] = []
    candidates += [Path(p) for p in sorted(glob.glob(str(Path(local) / "Claude-Data" / "*" / name)))]
    candidates += [
        Path(p)
        for p in sorted(glob.glob(str(Path(local) / "Packages" / "Claude_*" / "LocalCache" / "Roaming" / "Claude" / name)))
    ]
    documented = Path(roaming) / "Claude" / name
    candidates.append(documented)
    for path in candidates:
        if path.is_file():
            return path, True
    return documented, False


def http_url(settings: Settings) -> str:
    return f"http://127.0.0.1:{int(settings.mcp.http.port)}{MCP_HTTP_PATH}"


def _stdio_entry(cmd: ServerCommand) -> dict:
    entry: dict = {"command": cmd.command, "args": list(cmd.args)}
    if cmd.env:
        entry["env"] = dict(cmd.env)
    return entry


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # a JSON string is also a valid TOML basic string


def claude_desktop_guide(cmd: ServerCommand, environ: Mapping[str, str] | None = None) -> SetupGuide:
    config_path, exists = find_claude_desktop_config(environ)
    snippet = json.dumps({"mcpServers": {MCP_SERVER_NAME: _stdio_entry(cmd)}}, indent=2, ensure_ascii=False)
    where = (
        "Open this file in Notepad: {block:0}"
        if exists
        else "Open this file in Notepad. It was not found on this PC, so create it, or in Claude open "
        "Settings > Developer > Edit Config to find the right place: {block:0}"
    )
    return SetupGuide(
        client="claude_desktop",
        title="Claude Desktop",
        intro="Claude Desktop starts the connector itself, on this PC. Nothing leaves the PC and no token is needed.",
        steps=(
            where,
            "Add the \"meetmerge\" entry below. If the file already has \"mcpServers\", put only the "
            "\"meetmerge\" part inside it, next to the other entries: {block:1}",
            "Save the file. Quit Claude completely (right-click its icon near the clock and choose Quit), then start it again.",
            "In a new chat ask: \"List my meetings.\" Claude asks for permission the first time.",
        ),
        blocks=(
            SetupBlock("Config file", str(config_path)),
            SetupBlock("Add to the config file", snippet),
        ),
        warning="Keep a copy of the file before you change it. A missing comma or bracket stops Claude from reading it.",
    )


def claude_code_guide(cmd: ServerCommand, settings: Settings, token: str | None) -> SetupGuide:
    env_part = "".join(f' --env {key}="{value}"' for key, value in cmd.env.items())
    stdio = f"claude mcp add --scope user{env_part} {MCP_SERVER_NAME} -- {cmd.command_line()}"
    http = (
        f"claude mcp add --transport http {MCP_SERVER_NAME} {http_url(settings)} "
        f'--header "Authorization: Bearer {token or TOKEN_PLACEHOLDER}"'
    )
    return SetupGuide(
        client="claude_code",
        title="Claude Code",
        intro="Run one command in a terminal. Claude Code then starts the connector itself when it needs it.",
        steps=(
            "Open a terminal and run: {block:0}",
            "Start Claude Code and type /mcp. \"meetmerge\" should be listed as connected.",
            "Only if you prefer the web connector (it must be switched on above), use this command instead: {block:1}",
        ),
        blocks=(
            SetupBlock("Command", stdio),
            SetupBlock("Command for the web connector", http),
        ),
        warning="" if token else "The second command needs the token. Turn on the web connector first; the token then appears here.",
    )


def chatgpt_desktop_guide(cmd: ServerCommand) -> SetupGuide:
    lines = [f"[mcp_servers.{MCP_SERVER_NAME}]", f"command = {_toml_string(cmd.command)}"]
    lines.append("args = [" + ", ".join(_toml_string(a) for a in cmd.args) + "]")
    if cmd.env:
        lines += ["", f"[mcp_servers.{MCP_SERVER_NAME}.env]"]
        lines += [f"{key} = {_toml_string(value)}" for key, value in cmd.env.items()]
    return SetupGuide(
        client="chatgpt",
        title="ChatGPT desktop app and Codex",
        intro="The ChatGPT desktop app and Codex can start the connector on this PC, like Claude does. "
        "No token and no public address are needed.",
        steps=(
            "In the app open Settings > MCP servers > Add server and choose STDIO. Enter this as the command: {block:0}",
            "Or add this block to the file .codex\\config.toml in your user folder: {block:1}",
            "Restart the app. Ask: \"List my meetings.\"",
        ),
        blocks=(
            SetupBlock("Command", cmd.command_line()),
            SetupBlock("Block for config.toml", "\n".join(lines)),
        ),
        warning="This route was set up from OpenAI's documentation and has not been tried on this PC.",
    )


def chatgpt_web_guide(settings: Settings, token: str | None) -> SetupGuide:
    address = f"https://<your public address>{MCP_TOKEN_URL_PREFIX}/{token or TOKEN_PLACEHOLDER}{MCP_HTTP_PATH}"
    return SetupGuide(
        client="chatgpt_web",
        title="ChatGPT on the web",
        intro="ChatGPT on the web connects from the internet. It needs a public https address for this PC, and it "
        "cannot send a token in a header, so the token has to be part of the address. This takes some technical "
        "work. If you only need a summary, \"Copy for AI\" is easier and safer.",
        steps=(
            "Turn on the web connector above.",
            "Tick \"Accept the token in the address\". Leave \"Let other devices connect\" off: the tunnel runs on this PC.",
            f"Publish port {int(settings.mcp.http.port)} of this PC with a tunnel service of your choice. "
            "It gives you a public https address. The app does not do this for you. In the tunnel program, set the "
            "host header to localhost (cloudflared: --http-host-header localhost, ngrok: --host-header=localhost); "
            "without it the app refuses the connection.",
            "In ChatGPT open Plugins, press +, choose \"Add custom MCP server\", and enter this address: {block:0}",
            "For authentication choose \"No authentication\".",
            "When you no longer need it, untick that option again and make a new token.",
        ),
        blocks=(SetupBlock("Server address", address),),
        warning="Anyone who learns this address can read your meetings. The address can end up in the records of the "
        "tunnel service. Without a tunnel that adds https, the token travels unencrypted. "
        "Custom MCP servers may not be available on every ChatGPT plan.",
    )


def other_guide(settings: Settings, token: str | None, cmd: ServerCommand) -> SetupGuide:
    return SetupGuide(
        client="other",
        title="Other assistants",
        intro="Any program that speaks MCP can connect in one of two ways.",
        steps=(
            "A program on this PC that can start a local MCP server (stdio) uses this command: {block:0}",
            "A program that connects to an address uses the web connector (it must be switched on): {block:1}",
            "It must send the token with every request, in this header: {block:2}",
        ),
        blocks=(
            SetupBlock("Command", cmd.command_line()),
            SetupBlock("Address", http_url(settings)),
            SetupBlock("Header", f"Authorization: Bearer {token or TOKEN_PLACEHOLDER}"),
        ),
        warning="" if token else "No token exists yet. Turn on the web connector first; the token then appears here.",
    )


def build_setup_guides(
    settings: Settings,
    token: str | None,
    *,
    python_exe: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[SetupGuide]:
    cmd = find_server_command(python_exe, environ)
    return [
        claude_desktop_guide(cmd, environ),
        claude_code_guide(cmd, settings, token),
        chatgpt_desktop_guide(cmd),
        chatgpt_web_guide(settings, token),
        other_guide(settings, token, cmd),
    ]
