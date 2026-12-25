"""Installing and updating the app from GitHub releases (ARCHITECTURE 12).

This package uses only the standard library: install.ps1 runs it straight from the downloaded wheel,
before any dependency exists.
"""
from __future__ import annotations

from .install import Install, InstallError, find_install, stable_path
from .release import Release, UpdateError, fetch_latest, is_newer

__all__ = ["Install", "InstallError", "Release", "UpdateError", "fetch_latest", "find_install", "is_newer", "stable_path"]
