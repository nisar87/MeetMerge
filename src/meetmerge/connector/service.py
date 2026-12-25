"""`ConnectorServiceImpl`: the one object the UI talks to for everything owner C provides.

OWNER: C.
"""
from __future__ import annotations

import logging
import secrets as _secrets
from pathlib import Path
from typing import Callable

from ..contracts.connector import ConnectorError, CopyPayload, HttpServerHandle, SetupGuide
from ..contracts.paths import AppPaths
from ..contracts.settings import SECRET_MCP_HTTP_TOKEN, SecretStore, SettingsStore
from ..contracts.storage import Repository
from ..contracts.types import TestResult
from ..export import export_to_file, render_export
from . import selftest
from .copy_for_ai import build_copy_for_ai
from .http_process import HttpServerProcess
from .setup_steps import build_setup_guides
from .templates import install_builtin_templates

log = logging.getLogger("meetmerge.connector.service")


class ConnectorServiceImpl:
    """Implements contracts.connector.ConnectorService."""

    def __init__(self, paths: AppPaths, repo: Repository, settings_store: SettingsStore, secrets: SecretStore) -> None:
        self._paths = paths
        self._repo = repo
        self._settings_store = settings_store
        self._secrets = secrets
        self._http = HttpServerProcess(paths, settings_store, secrets)

    # ---- export (ST-6)
    def export_meeting(self, meeting_id: int, fmt: str, dest: Path) -> Path:
        return export_to_file(self._repo, meeting_id, fmt, Path(dest))

    def render_export(self, meeting_id: int, fmt: str) -> str:
        return render_export(self._repo, meeting_id, fmt)

    # ---- Copy for AI (AI-6, D-7)
    def build_copy_for_ai(self, meeting_id: int, template_slug: str | None = None) -> CopyPayload:
        """None = the default template; '' = transcript only. Raises ConnectorError('no_transcript') without a transcript."""
        self.install_builtin_templates()
        return build_copy_for_ai(self._repo, self._settings_store.load(), meeting_id, template_slug)

    # ---- setup steps (AI-5)
    def setup_guides(self) -> list[SetupGuide]:
        return build_setup_guides(self._settings_store.load(), self._secrets.get(SECRET_MCP_HTTP_TOKEN))

    # ---- HTTP connector (AI-2)
    def http_server(self) -> HttpServerHandle:
        return self._http

    def ensure_http_token(self) -> str:
        token = self._secrets.get(SECRET_MCP_HTTP_TOKEN)
        if not token:
            token = self._make_token()
        return token

    def new_http_token(self) -> str:
        """Replace the token. A running server picks the new one up within a few seconds; the app
        should still restart it so that the old token stops working at once."""
        return self._make_token()

    def _make_token(self) -> str:
        token = _secrets.token_urlsafe(32)
        self._secrets.set(SECRET_MCP_HTTP_TOKEN, token)
        log.info("a new web connector token was stored")  # never the token itself
        return token

    # ---- tests (CFG-4)
    def test_stdio(self) -> TestResult:
        return selftest.test_stdio(self._paths)

    def test_http(self, on_step: Callable[[str], None] | None = None) -> TestResult:
        port = int(self._settings_store.load().mcp.http.port)
        return selftest.test_http(port, self._secrets.get(SECRET_MCP_HTTP_TOKEN), on_step)

    # ---- templates
    def install_builtin_templates(self) -> None:
        try:
            install_builtin_templates(self._repo)
        except Exception as exc:  # noqa: BLE001 - the app must start even if this fails
            log.error("could not install the built-in template: %s", type(exc).__name__)


__all__ = ["ConnectorServiceImpl", "ConnectorError"]
