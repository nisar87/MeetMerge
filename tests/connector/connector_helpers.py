"""Helpers shared by owner C's test files: a seeded data folder with a server on top of it."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
from connector_fakes import FakeRepository, FakeSecretStore, FakeSettingsStore, seed

from meetmerge.connector.server import build_server
from meetmerge.contracts.paths import AppPaths


def real_storage_available() -> bool:
    try:
        from meetmerge.storage import open_repository, open_secret_store, open_settings_store  # noqa: F401
    except Exception:
        return False
    return True


class Env(SimpleNamespace):
    """One seeded data folder with a server on top of it."""

    def set_mcp(self, **changes: Any) -> None:
        """Change keys of [mcp] (or of [mcp.http] with the prefix http_) the way the settings window would."""
        settings = self.store.load()
        for key, value in changes.items():
            if key.startswith("http_"):
                setattr(settings.mcp.http, key[5:], value)
            else:
                setattr(settings.mcp, key, value)
        self.store.save(settings)

    def call(self, name: str, args: dict | None = None, client_name: str = "TestClient"):
        """One tool call through a real MCP client session (in memory). Returns the CallToolResult."""
        from mcp import Client
        from mcp.types import Implementation

        async def run():
            async with Client(self.server, client_info=Implementation(name=client_name, version="1")) as client:
                return await client.call_tool(name, args or {})

        return anyio.run(run)

    def ok(self, name: str, args: dict | None = None, **kw) -> dict:
        result = self.call(name, args, **kw)
        assert not result.is_error, result.content
        return result.structured_content

    def error(self, name: str, args: dict | None = None) -> str:
        result = self.call(name, args)
        assert result.is_error, result.structured_content
        return " ".join(c.text for c in result.content)


def make_env(kind: str, home: Path, *, leaky: bool = False) -> Env:
    paths = AppPaths(home)
    if kind == "real":
        from meetmerge.storage import open_repository, open_secret_store, open_settings_store

        repo = open_repository(paths)
        store = open_settings_store(paths)
        secrets = open_secret_store(paths)
    else:
        repo = FakeRepository(home, leaky=leaky)
        store = FakeSettingsStore()
        secrets = FakeSecretStore()
    ids = seed(repo, home)
    server = build_server(paths, repo=repo, settings_store=store)
    return Env(kind=kind, paths=paths, repo=repo, store=store, secrets=secrets, ids=ids, server=server, tools=server.tools)
