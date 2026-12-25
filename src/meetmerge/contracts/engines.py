"""Contract for transcription engines (TR-2) and the one result format (TR-10).

An engine turns the two audio files of a meeting into a TranscriptResult. It does NOT touch the
database and does NOT decide retries or fallback: the job queue does that. Adding an engine =
one module with a class that satisfies `TranscriptionEngine`, registered in transcription/registry.py.

Engines run inside the worker process (`python -m meetmerge.transcription.worker`), never in
the UI process and never in the recorder process.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .types import (
    RESULT_SCHEMA_VERSION,
    JobStage,
    ReasonCode,
    Segment,
    StreamKind,
    TestResult,
    TranscriptResult,
    Word,
)

# --------------------------------------------------------------------------- request / progress / error


@dataclass(frozen=True, slots=True)
class TranscriptionRequest:
    job_id: int
    meeting_uid: str
    system_audio: Path | None  # FLAC, mono, 16-bit. None when the stream is absent or silent (skip it)
    mic_audio: Path | None
    duration_ms: int
    work_dir: Path  # AppPaths.job_dir(job_id); the engine may write anything here; deleted after success
    models_dir: Path  # AppPaths.models_dir
    model: str
    language: str  # 'auto' or a language code
    diarize: bool
    max_speakers: int  # 0 = automatic
    vocabulary: tuple[str, ...] = ()
    options: dict[str, Any] = field(default_factory=dict)  # engine-specific, from Settings.engine.<id> and Settings.diarization


@dataclass(frozen=True, slots=True)
class Progress:
    stage: JobStage
    fraction: float | None = None  # 0.0 .. 1.0 of the whole job, None = unknown
    message: str = ""  # short technical note for the log; never transcript text


ProgressCallback = Callable[[Progress], None]
CancelCheck = Callable[[], bool]  # returns True when the job was cancelled; engines check it between steps


class EngineError(Exception):
    """The only exception an engine may raise on purpose. Anything else is treated as
    LOCAL_ERROR / REMOTE_ERROR by the worker."""

    def __init__(self, reason: ReasonCode, detail: str = "") -> None:
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)
        self.reason = reason
        self.detail = detail


class TranscriptionEngine(Protocol):
    id: str  # 'local', 'remote', ...
    is_remote: bool  # True: audio leaves the PC. Private meetings never use it (TR-6); one job at a time (TR-8)

    def model_name(self) -> str:
        """The model this engine would use now (from its settings). Stored with the job and the transcript."""
        ...

    def transcribe(self, request: TranscriptionRequest, on_progress: ProgressCallback, is_cancelled: CancelCheck) -> TranscriptResult:
        """Blocking. Raises EngineError(reason, detail). Must never modify or delete the audio files (TR-9)."""
        ...

    def self_test(self, sample_audio: Path, work_dir: Path, on_progress: ProgressCallback) -> TestResult:
        """CFG-4: run the bundled 10-second sample through this engine and say what is wrong if it fails."""
        ...


# --------------------------------------------------------------------------- result.json


def result_to_json(result: TranscriptResult) -> str:
    """Serialise a TranscriptResult. This exact layout is also what the remote job writes to /content/out/result.json."""
    d = asdict(result)
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))


def result_from_json(text: str) -> TranscriptResult:
    """Parse and validate result.json. Raises ValueError with a short reason when it is not usable
    (the caller turns that into ReasonCode.BAD_RESULT)."""
    try:
        d = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"not JSON: {e.msg}") from None
    if not isinstance(d, dict) or d.get("schema_version") != RESULT_SCHEMA_VERSION:
        raise ValueError("wrong or missing schema_version")
    try:
        segments = []
        last_start = -1
        for s in d["segments"]:
            seg = Segment(
                start_ms=int(s["start_ms"]),
                end_ms=int(s["end_ms"]),
                speaker=str(s["speaker"]),
                stream=StreamKind(s["stream"]),
                text=str(s["text"]),
                words=tuple(
                    Word(int(w["start_ms"]), int(w["end_ms"]), str(w["text"]), None if w.get("prob") is None else float(w["prob"]))
                    for w in s.get("words", ())
                ),
            )
            if seg.end_ms < seg.start_ms or seg.start_ms < 0:
                raise ValueError("segment with bad times")
            if seg.start_ms < last_start:
                raise ValueError("segments are not sorted by start_ms")
            last_start = seg.start_ms
            segments.append(seg)
        return TranscriptResult(
            schema_version=RESULT_SCHEMA_VERSION,
            engine=str(d["engine"]),
            model=str(d["model"]),
            language=None if d.get("language") is None else str(d["language"]),
            duration_ms=int(d["duration_ms"]),
            diarized=bool(d["diarized"]),
            segments=tuple(segments),
            speakers=tuple(str(x) for x in d["speakers"]),
            stats=dict(d.get("stats") or {}),
        )
    except (KeyError, TypeError) as e:
        raise ValueError(f"missing or wrong field: {e}") from None


# --------------------------------------------------------------------------- remote job contract (see ARCHITECTURE section 9)

JOB_SCRIPT_NAME = "job.py"  # copy of transcription/job_script.py
JOB_PARAMS_NAME = "params.json"
JOB_SYSTEM_NAME = "system.flac"
JOB_MIC_NAME = "mic.flac"
JOB_OUT_DIR = "out"  # local folder (relative to the job folder) that receives the remote /content/out
JOB_RESULT_NAME = "result.json"  # out/result.json: a TranscriptResult
JOB_STATUS_NAME = "status.json"  # out/status.json: {"ok": bool, "error_code": str, "error": str, "seconds": float, "gpu": str}
JOB_PROGRESS_PREFIX = "MRJOB "  # stdout lines 'MRJOB {"stage":"transcribing","fraction":0.4}' report progress
REMOTE_INPUT_DIR = "/content"  # where inputs land on the remote machine
REMOTE_OUTPUT_DIR = "/content/out"


@dataclass(frozen=True, slots=True)
class JobParams:
    """params.json: the only settings sent to a remote job. No secrets, no paths of this PC (TR-7)."""

    schema_version: int
    engine: str  # written back into the result ('remote' or 'local')
    model: str
    compute_type: str
    device: str  # 'cuda' for the remote job, 'auto' | 'cpu' | 'cuda' locally
    language: str
    beam_size: int
    vad_filter: bool
    word_timestamps: bool
    vocabulary: tuple[str, ...]
    diarize: bool
    max_speakers: int
    cluster_threshold: float
    min_duration_on: float
    min_duration_off: float
    segmentation_url: str
    embedding_url: str
    system_file: str | None  # 'system.flac' or None
    mic_file: str | None
    duration_ms: int
    cpu_threads: int = 0
    speaker_profiles: bool = False  # part of a long meeting: also return one voice profile per speaker (stats.speaker_profiles)
