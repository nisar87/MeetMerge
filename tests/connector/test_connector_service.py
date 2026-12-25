"""ConnectorService: Copy for AI, export through the service, setup guides, token handling, templates."""
from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path

import pytest
from connector_fakes import PRIVATE_WORD

from meetmerge.connector import templates
from meetmerge.connector.copy_for_ai import build_copy_text
from meetmerge.contracts.settings import Settings
from meetmerge.connector import create_connector_service
from meetmerge.connector.setup_steps import build_setup_guides, find_claude_desktop_config, find_server_command
from meetmerge.connector.templates import (
    DEFAULT_TEMPLATE_BODY,
    DEFAULT_TEMPLATE_SLUG,
    install_builtin_templates,
    prompt_name,
)
from meetmerge.contracts.connector import ConnectorError, ConnectorService, CopyPayload, SetupGuide
from meetmerge.contracts.settings import SECRET_MCP_HTTP_TOKEN, Settings

# what the app turns into a clickable citation (UI spec: every [HH:MM:SS] or [MM:SS])
CITATION_RE = re.compile(r"\[(?:\d{1,2}:)?\d{1,2}:\d{2}\]")


@pytest.fixture
def service(env) -> ConnectorService:
    return create_connector_service(env.paths, env.repo, env.store, env.secrets)


def test_factory_returns_the_whole_contract(service):
    for name in ("export_meeting", "render_export", "build_copy_for_ai", "setup_guides", "http_server",
                 "ensure_http_token", "new_http_token", "test_stdio", "test_http", "install_builtin_templates"):
        assert callable(getattr(service, name)), name
    handle = service.http_server()
    assert handle is service.http_server()
    assert handle.is_running() is False and handle.url() == "http://127.0.0.1:8765/mcp"
    handle.stop()  # stopping a server that is not running is harmless


# --------------------------------------------------------------------------- Copy for AI (AI-6, D-7)


def test_copy_for_ai_content_and_size(env, service):
    payload = service.build_copy_for_ai(env.ids.public)
    assert isinstance(payload, CopyPayload)
    text = payload.text
    assert payload.chars == len(text) and payload.approx_tokens == round(len(text) / 4)
    assert payload.is_large is False
    # template first, then the facts, then the transcript in the shared line layout
    assert text.startswith("Write a summary of this meeting from its transcript.")
    for heading in ("## Overview", "## Questions asked", "## Requirements", "## Decisions", "## Action items", "## Open points", "## Passages to check in the audio"):
        assert heading in text
    assert text.index("## Passages to check in the audio") < text.index("Meeting: Kickoff with Acme") < text.index("Transcript:")
    assert "Duration: 0:01:05." in text and "Speakers: Speaker 1, Me, Speaker 2." in text and "Tags: acme, kickoff" in text
    assert re.search(r"Date: 2026-12-01 \d{2}:\d{2}\.", text)
    transcript = text.split("Transcript:\n\n", 1)[1]
    assert transcript.splitlines()[0] == "[0:00:01] Speaker 1: Good morning everyone."
    assert len(transcript.splitlines()) == 7
    # a pasted text cannot call tools: no connector instructions in it
    assert "save_summary" not in text and "get_transcript" not in text


def test_copy_for_ai_large_warning_follows_the_setting(env, service):
    long = service.build_copy_for_ai(env.ids.long)
    assert long.chars > 250_000 and long.is_large is True and long.approx_tokens == round(long.chars / 4)
    assert long.text.count("\n[") >= 2700 - 1
    settings = env.store.load()
    settings.copy_ai.large_chars = 1_000_000
    env.store.save(settings)
    assert service.build_copy_for_ai(env.ids.long).is_large is False
    settings.copy_ai.large_chars = 1000
    env.store.save(settings)
    assert service.build_copy_for_ai(env.ids.public).is_large is True


def test_copy_for_ai_template_choices(env, service):
    env.repo.save_template("stand-up", "Stand-up", "", "STANDUP-BODY: yesterday, today, blockers.")
    chosen = service.build_copy_for_ai(env.ids.public, "stand-up")
    assert chosen.text.startswith("STANDUP-BODY") and "## Questions asked" not in chosen.text
    only = service.build_copy_for_ai(env.ids.public, "")  # "Copy transcript only"
    assert only.text.startswith("Meeting: Kickoff with Acme") and "## Overview" not in only.text and only.chars < chosen.chars
    settings = env.store.load()
    settings.copy_ai.default_template_slug = "stand-up"
    env.store.save(settings)
    assert service.build_copy_for_ai(env.ids.public).text.startswith("STANDUP-BODY")
    settings.copy_ai.default_template_slug = "deleted-template"  # falls back to the template marked as default
    env.store.save(settings)
    assert "## Questions asked" in service.build_copy_for_ai(env.ids.public).text
    with pytest.raises(ConnectorError) as err:
        service.build_copy_for_ai(env.ids.public, "no-such")
    assert err.value.code == "no_template"


def test_copy_for_ai_private_and_missing_transcript(env, service):
    # the user copies by hand, so a private meeting works even though assistants cannot see it (D-8)
    assert env.store.load().mcp.allow_private is False
    assert PRIVATE_WORD in service.build_copy_for_ai(env.ids.private).text
    with pytest.raises(ConnectorError) as err:
        service.build_copy_for_ai(env.ids.empty)
    assert err.value.code == "no_transcript"


# --------------------------------------------------------------------------- export through the service (ST-6)


def test_export_meeting_writes_files(env, service, mr_home):
    out_dir = mr_home / "exports"
    out_dir.mkdir()
    md = service.export_meeting(env.ids.public, "md", out_dir / "kickoff.md")
    assert md == out_dir / "kickoff.md" and md.read_text(encoding="utf-8") == service.render_export(env.ids.public, "md")
    named = service.export_meeting(env.ids.public, "json", out_dir)  # a folder: the file is named after the meeting
    assert named.parent == out_dir and named.name == "Kickoff with Acme 2026-12-01.json"
    assert json.loads(named.read_text(encoding="utf-8"))["schema_version"] == 1
    txt = service.export_meeting(env.ids.public, "txt", out_dir / "sub" / "t.txt")
    assert txt.read_text(encoding="utf-8").splitlines()[3] == "[0:00:01] Speaker 1: Good morning everyone."
    assert not list(out_dir.rglob("*.part"))
    with pytest.raises(ValueError):
        service.export_meeting(env.ids.public, "docx", out_dir / "x.docx")


# --------------------------------------------------------------------------- token (AI-2)


def test_http_token_is_created_once_and_can_be_replaced(env, service):
    assert env.secrets.get(SECRET_MCP_HTTP_TOKEN) is None
    token = service.ensure_http_token()
    assert len(token) >= 43 and re.fullmatch(r"[A-Za-z0-9_-]+", token)  # secrets.token_urlsafe(32)
    assert service.ensure_http_token() == token and env.secrets.get(SECRET_MCP_HTTP_TOKEN) == token
    new = service.new_http_token()
    assert new != token and len(new) >= 43 and service.ensure_http_token() == new
    # secrets never go into the settings file
    if env.paths.settings_file.exists():
        assert new not in env.paths.settings_file.read_text(encoding="utf-8")


def test_token_is_not_logged(env, service, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    a = service.ensure_http_token()
    b = service.new_http_token()
    service.setup_guides()
    assert a not in caplog.text and b not in caplog.text


# --------------------------------------------------------------------------- setup guides (AI-5)


def test_setup_guides_for_this_install(env, service):
    settings = env.store.load()
    settings.mcp.http.port = 9123
    env.store.save(settings)
    guides = service.setup_guides()
    assert all(isinstance(g, SetupGuide) for g in guides)
    assert [g.client for g in guides] == ["claude_desktop", "claude_code", "chatgpt", "chatgpt_web", "other"]
    by = {g.client: g for g in guides}
    cmd = find_server_command()
    for g in guides:
        assert g.title and g.intro and g.steps and g.blocks
        used = {int(n) for step in g.steps for n in re.findall(r"\{block:(\d+)\}", step)}
        assert used == set(range(len(g.blocks))), g.client  # every block is shown exactly where a step says

    desktop = by["claude_desktop"]
    assert desktop.blocks[0].text.endswith("claude_desktop_config.json")
    entry = json.loads(desktop.blocks[1].text)["mcpServers"]["meetmerge"]
    assert entry["command"] == cmd.command and entry["args"] == list(cmd.args)
    assert Path(entry["command"]).is_file()
    assert entry["env"] == {"MEETMERGE_HOME": str(env.paths.home)}  # tests run with the folder from the environment
    assert "Quit Claude completely" in " ".join(desktop.steps)

    code = by["claude_code"]
    assert code.blocks[0].text.startswith("claude mcp add --scope user ") and cmd.command in code.blocks[0].text
    assert " meetmerge -- " in code.blocks[0].text
    assert "http://127.0.0.1:9123/mcp" in code.blocks[1].text and "Authorization: Bearer <token>" in code.blocks[1].text
    assert code.warning  # no token yet

    toml = tomllib.loads(by["chatgpt"].blocks[1].text)
    assert toml["mcp_servers"]["meetmerge"]["command"] == cmd.command
    assert toml["mcp_servers"]["meetmerge"]["args"] == list(cmd.args)

    web = by["chatgpt_web"]
    assert web.blocks[0].text == "https://<your public address>/t/<token>/mcp"
    assert "public https address" in web.intro and "Anyone who learns this address" in web.warning
    assert "9123" in " ".join(web.steps) and "No authentication" in " ".join(web.steps)

    other = by["other"]
    assert other.blocks[1].text == "http://127.0.0.1:9123/mcp" and other.blocks[2].text == "Authorization: Bearer <token>"

    token = service.ensure_http_token()
    by = {g.client: g for g in service.setup_guides()}
    assert by["other"].blocks[2].text == f"Authorization: Bearer {token}" and by["other"].warning == ""
    assert by["chatgpt_web"].blocks[0].text == f"https://<your public address>/t/{token}/mcp"
    assert f"Bearer {token}" in by["claude_code"].blocks[1].text and by["claude_code"].warning == ""


def test_setup_guides_never_touch_client_config_files(mr_home):
    local = mr_home / "LocalAppData"
    roaming = mr_home / "Roaming"
    store_cfg = local / "Claude-Data" / "claude_abc123" / "claude_desktop_config.json"
    store_cfg.parent.mkdir(parents=True)
    original = '{"mcpServers": {"other": {"command": "x"}}}'
    store_cfg.write_text(original, encoding="utf-8")
    environ = {"LOCALAPPDATA": str(local), "APPDATA": str(roaming)}

    path, exists = find_claude_desktop_config(environ)
    assert path == store_cfg and exists is True
    guides = build_setup_guides(Settings(), None, environ=environ)
    assert guides[0].blocks[0].text == str(store_cfg)
    assert "env" not in json.loads(guides[0].blocks[1].text)["mcpServers"]["meetmerge"]  # no folder override in use
    assert store_cfg.read_text(encoding="utf-8") == original
    assert not roaming.exists()  # nothing was created

    store_cfg.unlink()
    path, exists = find_claude_desktop_config(environ)
    assert path == roaming / "Claude" / "claude_desktop_config.json" and exists is False
    guides = build_setup_guides(Settings(), None, environ=environ)
    assert "was not found" in guides[0].steps[0]
    assert not roaming.exists()


def test_server_command_falls_back_to_python_module(mr_home):
    scripts = mr_home / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "pythonw.exe").write_bytes(b"")
    cmd = find_server_command(str(scripts / "pythonw.exe"), {})
    assert cmd.command == str(scripts / "python.exe") and cmd.args == ("-m", "meetmerge.connector.server") and cmd.env == {}
    (scripts / "meetmerge-mcp.exe").write_bytes(b"")
    cmd = find_server_command(str(scripts / "pythonw.exe"), {"MEETMERGE_HOME": str(mr_home)})
    assert cmd.command == str(scripts / "meetmerge-mcp.exe") and cmd.args == ()
    assert cmd.env == {"MEETMERGE_HOME": str(mr_home)}
    spaced = find_server_command(str(mr_home / "My Folder" / "python.exe"), {})
    assert spaced.command_line().startswith('"') and " -m " in spaced.command_line()


# --------------------------------------------------------------------------- built-in template (SUM-1, SUM-3)


def test_builtin_template_covers_what_the_owner_asked_for():
    body = DEFAULT_TEMPLATE_BODY
    headings = re.findall(r"^## (.+)$", body, flags=re.M)
    assert headings == ["Overview", "Questions asked", "Requirements", "Important discussion", "Decisions", "Action items", "Open points", "Passages to check in the audio"]

    def section(name: str) -> str:
        return body.split(f"## {name}\n", 1)[1].split("\n## ", 1)[0].lower()

    assert "who asked" in section("Questions asked") and "answer" in section("Questions asked")
    assert "who stated it" in section("Requirements") and "deadline" in section("Requirements") and "number" in section("Requirements")
    assert "agreed" in section("Decisions")
    assert "discussed at length" in section("Important discussion") and "where it ended" in section("Important discussion")
    assert "owner" in section("Action items") and "due date" in section("Action items")
    assert "without an answer or a decision" in section("Open points")
    assert "transcript may be wrong" in section("Passages to check in the audio")
    intro = body.split("## Overview", 1)[0]
    assert "plain, natural language" in intro and "No filler" in intro and "not stated" in intro
    assert "Do not guess" in intro and "exactly in this form: [0:12:34]" in intro
    # every example item carries a citation the app can turn into a link
    examples = [line for line in body.splitlines() if line.startswith("- ") and "## Overview" not in line and body.index(line) > body.index("## Overview")]
    assert len(examples) == 7 and all(CITATION_RE.search(line) for line in examples)
    assert "—" not in body and "–" not in body


def test_the_template_of_an_earlier_version_is_brought_up_to_date_only_when_unedited(env, monkeypatch):
    old = "The text of version 0.2.\n"
    monkeypatch.setattr(templates, "_EARLIER_BODIES", {hashlib.sha256(old.strip().encode()).hexdigest()})
    env.repo.save_template("default", "My name for it", "old", old, is_default=True)
    assert install_builtin_templates(env.repo) is True
    t = env.repo.get_template("default")
    assert t.body == DEFAULT_TEMPLATE_BODY and t.name == "My name for it" and t.is_default and t.is_builtin
    env.repo.save_template("default", "My name for it", "old", old + "One line of my own.", is_default=True)
    assert install_builtin_templates(env.repo) is False
    assert env.repo.get_template("default").body.endswith("my own.")


def test_copy_for_ai_has_the_users_notes_with_a_template_only(env):
    with_template = build_copy_text(env.repo, Settings(), env.ids.public)
    assert "The user's own notes about this meeting:\n\nBring the price list." in with_template
    assert with_template.index("Bring the price list.") < with_template.index("Transcript:")
    assert "Bring the price list." not in build_copy_text(env.repo, Settings(), env.ids.public, "")


def test_install_builtin_templates_is_safe_to_repeat(env, service):
    assert [t.slug for t in env.repo.list_templates()] == [DEFAULT_TEMPLATE_SLUG]
    t = env.repo.get_template("default")
    assert t.is_default and t.is_builtin and t.body == DEFAULT_TEMPLATE_BODY
    env.repo.save_template("default", t.name, t.description, "The user's own wording.", is_default=True)
    service.install_builtin_templates()
    assert install_builtin_templates(env.repo) is False
    assert env.repo.get_template("default").body == "The user's own wording."  # an edit is never overwritten
    assert prompt_name("client-requirements") == "summary_client_requirements"
