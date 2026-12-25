"""Recorder, WASAPI capture, timeline alignment, crash-safe journal, recovery, FLAC finalize, audio reader for playback.
Imports: contracts only (plus PyAudioWPatch, pycaw, soundfile, soxr, numpy). No Qt, no SQLite.

Public functions (signatures fixed in ARCHITECTURE section 4):

    create_recorder(isolate=True) -> RecorderControl
    find_interrupted(audio_root)  -> list[Path]
    recover_folder(folder)        -> RecordingResult | None
    finalize_recording(folder)    -> RecordingResult
    MeetingAudio(folder)          -> reader for playback and export

For tests of other packages: `meetmerge.audio.testing` (FakeRecorder, make_test_recording).
Setting the environment variable MEETMERGE_FAKE_AUDIO=1 makes `create_recorder` use tone
generators instead of real devices (for tests and for trying the app on a PC without audio).

OWNER: A (audio). Only this owner edits files in this package.
"""
from __future__ import annotations

from ..contracts.recorder import RecorderControl
from .finalize import finalize_recording
from .reader import MeetingAudio
from .recovery import find_interrupted, recover_folder


def create_recorder(isolate: bool = True) -> RecorderControl:
    """The recorder. `isolate=True` (setting `recording.isolate_process`, the default) runs it in its
    own process, started at the first call that needs it; `False` runs it inside the calling process."""
    from .process import RecorderProcess, new_in_process_recorder

    if isolate:
        return RecorderProcess()
    return new_in_process_recorder()


__all__ = ["create_recorder", "find_interrupted", "recover_folder", "finalize_recording", "MeetingAudio"]
