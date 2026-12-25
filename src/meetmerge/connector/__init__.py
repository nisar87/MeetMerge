"""MCP server (stdio + HTTP), MCP tools and prompts, builtin templates, Copy for AI, setup steps, connector tests, optional summary API.
Imports: contracts, and the repository/settings/secret implementations only through open_* factories of storage.

OWNER: C (connector). Only this owner edits files in this package.
"""
from __future__ import annotations

from ..contracts.connector import ConnectorService
from ..contracts.paths import AppPaths
from ..contracts.settings import SecretStore, SettingsStore
from ..contracts.storage import Repository


def create_connector_service(
    paths: AppPaths, repo: Repository, settings_store: SettingsStore, secrets: SecretStore
) -> ConnectorService:
    """The object the UI uses for export, Copy for AI, setup steps, the web connector and its tests."""
    from .service import ConnectorServiceImpl  # imported here so that importing the package stays cheap

    return ConnectorServiceImpl(paths, repo, settings_store, secrets)


__all__ = ["create_connector_service"]
