"""SQLite repository, settings store (TOML), secret store, logging setup, retention, data-folder move.
Imports: contracts only (plus sqlite3, tomlkit, keyring).

OWNER: B (storage + transcription). Only this owner edits files in this package.
"""
from __future__ import annotations

from ..contracts.paths import AppPaths
from ..contracts.settings import SecretStore, SettingsStore
from ..contracts.storage import Repository
from .logging_setup import register_secret, setup_logging
from .secrets import open_secret_store as _open_secret_store
from .settings_store import SettingsError, open_settings_store as _open_settings_store


def open_repository(paths: AppPaths) -> Repository:
    """Open the database of this data folder, creating it (and the folder) if missing."""
    from .repository import SqliteRepository

    return SqliteRepository(paths)


def open_settings_store(paths: AppPaths) -> SettingsStore:
    return _open_settings_store(paths)


def open_secret_store(paths: AppPaths) -> SecretStore:
    return _open_secret_store(paths)


__all__ = ["open_repository", "open_settings_store", "open_secret_store", "setup_logging", "register_secret", "SettingsError"]
