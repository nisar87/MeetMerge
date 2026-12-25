"""A connector server on the in-memory fake repository, started as a child process by the tests.

It runs the real `run_stdio` / `run_http` of the connector; only the storage behind it is the fake, so
these tests do not depend on owner B's package.

    python child_server.py [--http] [--parent-pid N]

Settings come from <home>/fake_settings.json ({"port":..,"allow_remote":..,"allow_token_in_url":..,"allow_private":..}),
the token from <home>/fake_secrets.json ({"mcp_http_token": "..."}). Both are optional.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from connector_fakes import FakeRepository, FakeSecretStore, FakeSettingsStore, seed  # noqa: E402

from meetmerge.connector import server as connector_server  # noqa: E402
from meetmerge.connector.tools import ConnectorState  # noqa: E402
from meetmerge.contracts.paths import AppPaths, resolve_home  # noqa: E402
from meetmerge.contracts.settings import Settings  # noqa: E402


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main() -> int:
    paths = AppPaths(resolve_home())
    connector_server.setup_process_logging(paths)
    cfg = _json(paths.home / "fake_settings.json")
    settings = Settings()
    settings.mcp.allow_private = bool(cfg.get("allow_private", False))
    settings.mcp.http.port = int(cfg.get("port", 8765))
    settings.mcp.http.allow_remote = bool(cfg.get("allow_remote", False))
    settings.mcp.http.allow_token_in_url = bool(cfg.get("allow_token_in_url", False))
    secrets = FakeSecretStore()
    secrets.values.update(_json(paths.home / "fake_secrets.json"))

    repo = FakeRepository(paths.home)
    seed(repo, paths.home)
    state = ConnectorState(paths, repo=repo, settings_store=FakeSettingsStore(settings))
    server = connector_server.build_server(paths, state=state)
    if "--http" in sys.argv:
        parent = int(sys.argv[sys.argv.index("--parent-pid") + 1]) if "--parent-pid" in sys.argv else None
        return connector_server.run_http(server, secrets, parent_pid=parent)
    return connector_server.run_stdio(server)


if __name__ == "__main__":
    sys.exit(main())
