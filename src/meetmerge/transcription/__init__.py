"""Job queue, worker process, engine registry, local engine, remote job engine, the self-contained job script.
Imports: contracts, storage (through the Repository protocol).

OWNER: B (storage + transcription). Only this owner edits files in this package.
"""
from __future__ import annotations

from ..contracts.jobs import JobQueueControl
from ..contracts.paths import AppPaths
from ..contracts.settings import SettingsStore
from ..contracts.storage import Repository


def create_job_queue(paths: AppPaths, repo: Repository, settings_store: SettingsStore) -> JobQueueControl:
    """The transcription queue of the app process. Call `.start()` to begin scheduling."""
    from .queue import JobQueue

    return JobQueue(paths, repo, settings_store)


__all__ = ["create_job_queue"]
