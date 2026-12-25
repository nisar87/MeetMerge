"""Find and recover interrupted recordings (REC-5, ARCHITECTURE 5.5). No devices needed.

    find_interrupted(audio_root) -> folders whose manifest says 'recording' and whose recorder is not alive
    recover_folder(folder)       -> RecordingResult, or None when nothing usable is in the folder

`recover_folder` is safe to call on any meeting folder and safe to call twice: a folder that is already
'stopped' or 'final' just gives its result again.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from ..contracts.paths import MANIFEST_NAME
from ..contracts.recorder import MANIFEST_VERSION, Manifest, RecorderError, RecorderErrorCode, RecordingResult
from ..contracts.types import MeetingEvent, StreamKind
from . import journal
from .journal import STREAMS, journal_path

log = logging.getLogger(__name__)

_PEAK_BLOCK_FRAMES = 1 << 20


def _parse_utc(text: str) -> float | None:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except (ValueError, TypeError):
        return None


def recorder_alive(manifest: Manifest) -> bool:
    """Is the process that wrote this 'recording' manifest still running? Guards against a reused pid:
    a process created after the recording started cannot be its recorder."""
    pid = int(manifest.pid or 0)
    if pid <= 0:
        return False
    try:
        import psutil

        if not psutil.pid_exists(pid):
            return False
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        started = _parse_utc(manifest.started_at)
        if started is not None and proc.create_time() > started + 2.0:
            return False
        return True
    except Exception:  # noqa: BLE001 - psutil.NoSuchProcess / AccessDenied / anything odd
        try:
            import psutil

            return psutil.pid_exists(pid)
        except Exception:  # noqa: BLE001
            return False


def _meeting_folders(audio_root: Path):
    try:
        years = sorted(p for p in Path(audio_root).iterdir() if p.is_dir())
    except OSError:
        return
    for year in years:
        try:
            folders = sorted(p for p in year.iterdir() if p.is_dir())
        except OSError:
            continue
        yield from folders


def find_interrupted(audio_root: Path) -> list[Path]:
    """Folders under audio/<YYYY>/ that hold an unfinished recording whose recorder is not running.
    A folder with journal files but a missing or unreadable manifest counts as interrupted too."""
    found: list[Path] = []
    for folder in _meeting_folders(Path(audio_root)):
        manifest = journal.read_manifest(folder)
        if manifest is None:
            has_manifest = (folder / MANIFEST_NAME).exists()
            has_wav = any(journal_path(folder, k).exists() for k in STREAMS)
            if has_wav and not any(journal.final_path(folder, k).exists() for k in STREAMS):
                log.warning("meeting folder %s has journal files but %s manifest", folder.name,
                            "an unreadable" if has_manifest else "no")
                found.append(folder)
            continue
        if manifest.state == "recording" and not recorder_alive(manifest):
            found.append(folder)
    return found


def scan_peak(path: Path) -> int:
    """Largest absolute sample of a PCM16 journal WAV (after header repair)."""
    peak = 0
    with open(path, "rb") as f:
        f.seek(journal.WAV_HEADER_BYTES)
        while True:
            buf = f.read(_PEAK_BLOCK_FRAMES * journal.BYTES_PER_FRAME)
            if len(buf) < journal.BYTES_PER_FRAME:
                break
            a = np.frombuffer(buf[: len(buf) // 2 * 2], dtype="<i2")
            peak = max(peak, int(a.max()), -int(a.min()))
    return peak


def _started_at_fallback(folder: Path) -> str:
    try:
        local = datetime.strptime(folder.name[:15], "%Y%m%d-%H%M%S")
        return local.astimezone().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    try:
        t = min(p.stat().st_ctime for p in folder.iterdir())
    except (OSError, ValueError):
        t = time.time()
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def recover_folder(folder: Path, *, reason: str = "recovered", wait_seconds: float = 5.0) -> RecordingResult | None:
    """Turn an interrupted recording into a normal stopped one. Returns None when nothing usable exists.

    Raises RecorderError(ALREADY_RECORDING) when the recorder that owns the folder is still running after
    `wait_seconds` (it is given that long to finish a clean stop of its own)."""
    folder = Path(folder)
    if not folder.is_dir():
        return None
    manifest = journal.read_manifest(folder)

    deadline = time.monotonic() + max(0.0, wait_seconds)
    while manifest is not None and manifest.state == "recording" and recorder_alive(manifest):
        if int(manifest.pid) == os.getpid() or time.monotonic() >= deadline:
            raise RecorderError(RecorderErrorCode.ALREADY_RECORDING, f"the recorder of {folder.name} is still running")
        time.sleep(0.1)
        manifest = journal.read_manifest(folder) or manifest

    if manifest is not None and manifest.state in ("stopped", "final"):
        result = journal.result_from_manifest(folder, manifest)
        if not any(s.path.exists() for s in result.streams):
            return None
        return result

    rate_hint = int(manifest.sample_rate) if manifest is not None and manifest.sample_rate else None
    frames: dict[StreamKind, int] = {}
    rates: set[int] = set()
    for kind in STREAMS:
        path = journal_path(folder, kind)
        if not path.exists():
            continue
        try:
            n, rate = journal.repair_wav_header(path, rate_hint)
        except (OSError, ValueError):
            log.exception("recovery: cannot repair %s in %s", path.name, folder.name)
            continue
        frames[kind] = n
        if rate:
            rates.add(rate)
    if not frames or max(frames.values()) == 0:
        log.warning("recovery: nothing usable in %s", folder.name)
        return None
    rate = rate_hint or (sorted(rates)[0] if rates else 16000)
    if rate_hint and rates and rates != {rate_hint}:
        log.warning("recovery: %s manifest rate %s differs from file rate %s; using the file", folder.name, rate_hint, rates)
        rate = sorted(rates)[0]

    target = max(frames.values())
    added: dict[str, int] = {}
    for kind in STREAMS:
        path = journal_path(folder, kind)
        have = frames.get(kind)
        if have is None:
            # file missing or unreadable: write a silent one so that both streams exist with equal length
            bad = path.with_name(path.name + ".damaged")
            if path.exists():
                os.replace(path, bad)
            with open(path, "wb") as f:
                f.write(journal.wav_header(rate, 0))
            have = 0
        if have < target:
            journal.append_zeros(path, target - have)
            added[kind.value] = target - have

    peaks = {kind: scan_peak(journal_path(folder, kind)) for kind in STREAMS}
    duration_ms = journal.frames_to_ms(target, rate)

    journal.read_events(folder, repair=True)
    journal.append_event(
        folder,
        MeetingEvent(t_ms=duration_ms, kind="recovered", detail={"reason": reason, "padded_frames": added}),
    )

    old = manifest or Manifest()
    checked = [(k, journal.peak_to_db(peaks[k]), journal.stream_info(old, k).get("had_device", True)) for k in STREAMS]
    for event in journal.silent_stream_events(checked, duration_ms):
        journal.append_event(folder, event)
    new = Manifest(
        version=MANIFEST_VERSION,
        meeting_uid=old.meeting_uid or folder.name,
        state="stopped",
        started_at=old.started_at or _started_at_fallback(folder),
        sample_rate=rate,
        duration_ms=duration_ms,
        frames=target,
        stop_reason=reason,
        was_recovered=True,
        pid=0,
    )
    for kind in STREAMS:
        info = dict(journal.stream_info(old, kind))
        info["file"] = journal_path(folder, kind).name
        info["peak_db"] = journal.peak_to_db(peaks[kind])
        if "had_device" not in info:
            info["had_device"] = peaks[kind] > 0 or kind in frames
        info.setdefault("device_name", "")
        if kind is StreamKind.SYSTEM:
            new.system = info
        else:
            new.mic = info
    journal.write_manifest(folder, new)
    log.info("recovered %s: %d frames (%d ms), padded %s", folder.name, target, duration_ms, added)
    return journal.result_from_manifest(folder, new)
