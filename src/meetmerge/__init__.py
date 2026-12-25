"""MeetMerge. See docs/ARCHITECTURE.md for the module map and who owns what."""
from __future__ import annotations


def _version() -> str:
    from importlib import metadata

    try:
        return metadata.version("meetmerge")  # pyproject.toml is the only place that names the version
    except metadata.PackageNotFoundError:
        return "0.0.0"


__version__ = _version()
