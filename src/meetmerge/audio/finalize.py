"""Finalize a stopped recording: WAV journal -> FLAC, verified, then the WAV is removed (ARCHITECTURE 5.5).

Safe to call twice and safe to call again after a crash in the middle: every stream is handled on its
own, a `.flac.part` file is never trusted, and a WAV is deleted only after its FLAC was read back and
compared sample by sample. If anything fails a RecorderError is raised and the WAV files are still there.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import numpy as np
import soundfile as sf

from ..contracts.recorder import RecorderError, RecorderErrorCode, RecordingResult
from ..contracts.types import StreamKind
from . import journal
from .journal import STREAMS, final_path, journal_path
from .recovery import recover_folder

log = logging.getLogger(__name__)

_BLOCK = 1 << 18  # frames per block: 16 s at 16 kHz, 0.5 MB


def _encode(wav: Path, part: Path) -> int:
    with sf.SoundFile(wav, "r") as src:
        if src.channels != 1:
            raise ValueError(f"{wav.name}: expected mono, found {src.channels} channels")
        with sf.SoundFile(part, "w", samplerate=src.samplerate, channels=1, format="FLAC", subtype="PCM_16") as dst:
            total = 0
            while True:
                block = src.read(_BLOCK, dtype="int16")
                if len(block) == 0:
                    break
                dst.write(block)
                total += len(block)
    with open(part, "r+b") as f:  # fsync needs a writable handle on Windows
        os.fsync(f.fileno())
    return total


def _same_audio(wav: Path, flac: Path) -> tuple[bool, int]:
    """Read both files and compare every sample. Returns (equal, frames of the WAV)."""
    with sf.SoundFile(wav, "r") as a, sf.SoundFile(flac, "r") as b:
        if a.frames != b.frames or a.samplerate != b.samplerate or b.channels != 1:
            return False, a.frames
        while True:
            x = a.read(_BLOCK, dtype="int16")
            y = b.read(_BLOCK, dtype="int16")
            if len(x) != len(y) or not np.array_equal(x, y):
                return False, a.frames
            if len(x) == 0:
                return True, a.frames


def _flac_frames(flac: Path) -> int:
    with sf.SoundFile(flac, "r") as f:
        return int(f.frames)


def _finalize_stream(folder: Path, kind: StreamKind) -> int:
    """Returns the frame count of the stream's FLAC. Leaves the WAV in place (deleted by the caller
    after both streams are done and agree)."""
    wav = journal_path(folder, kind)
    flac = final_path(folder, kind)
    part = flac.with_name(flac.name + ".part")
    if part.exists():
        part.unlink()
    if not wav.exists():
        if flac.exists():
            return _flac_frames(flac)
        raise FileNotFoundError(f"{kind.value}: neither {wav.name} nor {flac.name} exists in {folder.name}")
    if flac.exists():
        # a previous finalize was interrupted between rename and delete: trust the FLAC only if it matches
        same, frames = _same_audio(wav, flac)
        if same:
            return frames
        flac.unlink()
    written = _encode(wav, part)
    same, frames = _same_audio(wav, part)
    if not same or written != frames:
        part.unlink(missing_ok=True)
        raise ValueError(f"{kind.value}: FLAC check failed ({written} frames written, {frames} in the journal)")
    os.replace(part, flac)
    return frames


def finalize_recording(folder: Path) -> RecordingResult:
    """WAV -> FLAC for both streams, verify, delete the WAV files, set the manifest to 'final'."""
    folder = Path(folder)
    manifest = journal.read_manifest(folder)
    if manifest is None or manifest.state == "recording":
        # never finalize a journal that was not closed properly: recover it first (raises if still recording)
        if recover_folder(folder) is None:
            raise RecorderError(RecorderErrorCode.INTERNAL, f"nothing to finalize in {folder}")
        manifest = journal.read_manifest(folder)
        if manifest is None:
            raise RecorderError(RecorderErrorCode.INTERNAL, f"no manifest in {folder}")
    if manifest.state == "final" and all(final_path(folder, k).exists() for k in STREAMS) and not any(
        journal_path(folder, k).exists() for k in STREAMS
    ):
        return journal.result_from_manifest(folder, manifest)

    try:
        frames = {kind: _finalize_stream(folder, kind) for kind in STREAMS}
        if len(set(frames.values())) != 1:
            raise ValueError(f"streams differ in length: {frames}")
        n = frames[StreamKind.SYSTEM]
        if manifest.frames and manifest.frames != n:
            log.warning("finalize %s: manifest says %d frames, files have %d; using the files", folder.name, manifest.frames, n)
        manifest.frames = n
        manifest.duration_ms = journal.frames_to_ms(n, manifest.sample_rate)
        manifest.state = "final"
        manifest.pid = 0
        for kind in STREAMS:
            journal.stream_info(manifest, kind)["file"] = final_path(folder, kind).name
        journal.write_manifest(folder, manifest)
    except RecorderError:
        raise
    except OSError as e:
        log.exception("finalize failed for %s; the journal files are kept", folder.name)
        code = RecorderErrorCode.DISK_FULL if getattr(e, "errno", None) == 28 else RecorderErrorCode.INTERNAL
        raise RecorderError(code, f"finalize failed, the WAV files are kept: {e}") from e
    except Exception as e:  # noqa: BLE001 - soundfile.LibsndfileError, ValueError
        log.exception("finalize failed for %s; the journal files are kept", folder.name)
        raise RecorderError(RecorderErrorCode.INTERNAL, f"finalize failed, the WAV files are kept: {e}") from e

    for kind in STREAMS:  # only now, with the manifest pointing at verified FLAC files
        try:
            journal_path(folder, kind).unlink(missing_ok=True)
        except OSError:
            log.exception("finalize %s: could not delete %s (harmless, retried next time)", folder.name, kind.value)
    return journal.result_from_manifest(folder, manifest)
