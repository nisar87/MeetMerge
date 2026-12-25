"""Retention sweep (REC-13): delete the AUDIO of old meetings, keep text and summaries. OWNER: B."""
from __future__ import annotations

import logging

from ..contracts.settings import Settings
from ..contracts.storage import Repository, StorageError
from ..contracts.types import JobState

log = logging.getLogger(__name__)


def run_retention(repo: Repository, settings: Settings) -> int:
    """Delete audio older than `storage.retention_days`. Returns the number of meetings whose audio was deleted.

    Guard against losing a meeting: audio is only deleted when the meeting HAS a transcript and no
    transcription job is waiting or running for it. A meeting that was never transcribed keeps its audio.
    """
    empty_trash = getattr(repo, "empty_trash", None)  # rest of an interrupted delete, if any
    if empty_trash is not None:
        empty_trash()
    days = int(settings.storage.retention_days)
    if days <= 0:
        return 0
    deleted = 0
    for m in repo.meetings_for_retention(days):
        if not m.has_transcript:
            continue
        if m.active_job is not None and m.active_job.state != JobState.FAILED:
            continue
        try:
            repo.delete_audio(m.id)
            deleted += 1
        except StorageError as e:
            log.warning("retention: audio of meeting %s not deleted: %s", m.id, e)
    if deleted:
        log.info("retention: audio of %d meeting(s) older than %d days deleted", deleted, days)
    return deleted
