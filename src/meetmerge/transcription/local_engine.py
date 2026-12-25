"""LocalEngine: Whisper + speaker separation on this PC (TR-3). OWNER: B.

Runs inside the worker process. It calls the same `job_script.run` that the remote job runs, so both
engines give the same result format. The audio files are only read.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import shutil
import time
from pathlib import Path

from ..contracts.engines import (
    JOB_OUT_DIR,
    JOB_RESULT_NAME,
    CancelCheck,
    EngineError,
    JobParams,
    Progress,
    ProgressCallback,
    TranscriptionRequest,
    result_from_json,
)
from ..contracts.paths import AppPaths
from ..contracts.settings import ENGINE_LOCAL, Settings
from ..contracts.types import RESULT_SCHEMA_VERSION, JobStage, ReasonCode, TestResult, TestStep, TranscriptResult
from . import job_script, models

log = logging.getLogger(__name__)

_STAGES = {
    "preparing": JobStage.PREPARING,
    "transcribing": JobStage.TRANSCRIBING,
    "diarizing": JobStage.DIARIZING,
    "done": JobStage.SAVING,
}
_ERROR_REASONS = {
    "model_download": ReasonCode.LOCAL_DOWNLOAD,
    "out_of_memory": ReasonCode.LOCAL_MEMORY,
    "audio_read": ReasonCode.AUDIO_MISSING,
    "gpu_unavailable": ReasonCode.LOCAL_ERROR,
    "internal": ReasonCode.LOCAL_ERROR,
}


def resolve_threads(configured: int) -> int:
    """0 = physical cores minus 2, at least 2 (leaves room for a recording, Q-1)."""
    if configured and configured > 0:
        return int(configured)
    try:
        import psutil

        cores = psutil.cpu_count(logical=False) or psutil.cpu_count() or 4
    except Exception:
        cores = 4
    return max(2, int(cores) - 2)


def build_params(request: TranscriptionRequest, settings: Settings, *, engine_id: str, device: str, compute_type: str,
                 cpu_threads: int, system_file: str | None, mic_file: str | None) -> JobParams:
    """The params both engines hand to the job script. Holds no secret, no path of this PC, no title, no name (TR-7)."""
    loc, dia = settings.engine.local, settings.diarization
    return JobParams(
        schema_version=RESULT_SCHEMA_VERSION,
        engine=engine_id,
        model=request.model,
        compute_type=compute_type,
        device=device,
        language=request.language or "auto",
        beam_size=int(loc.beam_size),
        vad_filter=bool(loc.vad_filter),
        word_timestamps=bool(loc.word_timestamps),
        vocabulary=tuple(request.vocabulary),
        diarize=bool(request.diarize),
        max_speakers=int(request.max_speakers),
        cluster_threshold=float(dia.cluster_threshold),
        min_duration_on=float(dia.min_duration_on),
        min_duration_off=float(dia.min_duration_off),
        segmentation_url=dia.segmentation_url,
        embedding_url=dia.embedding_url,
        system_file=system_file,
        mic_file=mic_file,
        duration_ms=int(request.duration_ms),
        cpu_threads=int(cpu_threads),
    )


class LocalEngine:
    id = ENGINE_LOCAL
    is_remote = False

    def __init__(self, settings: Settings, paths: AppPaths) -> None:
        self._settings = settings
        self._paths = paths

    def model_name(self) -> str:
        return self._settings.engine.local.model

    def transcribe(self, request: TranscriptionRequest, on_progress: ProgressCallback, is_cancelled: CancelCheck) -> TranscriptResult:
        loc = self._settings.engine.local
        for path in (request.system_audio, request.mic_audio):
            if path is not None and not Path(path).is_file():
                raise EngineError(ReasonCode.AUDIO_MISSING, f"{Path(path).name} was not found")
        if request.system_audio is None and request.mic_audio is None:
            raise EngineError(ReasonCode.AUDIO_MISSING, "the meeting has no audio to transcribe")

        on_progress(Progress(JobStage.PREPARING, None, "loading the model"))
        models_dir = Path(request.models_dir)
        model_path: Path | None = None
        try:
            model_path = models.ensure_whisper_model(request.model, models_dir, lambda f: on_progress(Progress(JobStage.PREPARING, f, "downloading the model")))
            if request.diarize and request.system_audio is not None:
                models.ensure_diarization_models(models_dir, self._settings.diarization.segmentation_url, self._settings.diarization.embedding_url)
        except models.ModelDownloadError as e:
            raise EngineError(ReasonCode.LOCAL_DOWNLOAD, str(e)) from e
        if is_cancelled():
            raise EngineError(ReasonCode.CANCELLED)

        params = build_params(
            request, self._settings, engine_id=self.id, device=loc.device, compute_type=loc.compute_type,
            cpu_threads=resolve_threads(loc.cpu_threads),
            system_file=str(request.system_audio) if request.system_audio else None,  # absolute: read in place, never copied
            mic_file=str(request.mic_audio) if request.mic_audio else None,
        )
        out_dir = Path(request.work_dir) / JOB_OUT_DIR
        shutil.rmtree(out_dir, ignore_errors=True)

        def report(stage: str, fraction: float | None) -> None:
            on_progress(Progress(_STAGES.get(stage, JobStage.TRANSCRIBING), fraction))

        try:
            job_script.run(dataclasses.asdict(params), str(request.work_dir), str(out_dir), report,
                           models_dir=str(models_dir), model_path=str(model_path), is_cancelled=is_cancelled)
        except job_script.JobCancelled:
            raise EngineError(ReasonCode.CANCELLED) from None
        except job_script.JobError as e:
            detail = f"{e.code}: {e.message}" if e.message else e.code
            raise EngineError(_ERROR_REASONS.get(e.code, ReasonCode.LOCAL_ERROR), detail) from e
        except MemoryError:
            raise EngineError(ReasonCode.LOCAL_MEMORY, "not enough memory for this model") from None
        try:
            return result_from_json((out_dir / JOB_RESULT_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise EngineError(ReasonCode.BAD_RESULT, str(e)) from e

    def self_test(self, sample_audio: Path, work_dir: Path, on_progress: ProgressCallback) -> TestResult:
        """Load the model (downloading it if needed) and transcribe the bundled sample."""
        import soundfile as sf

        work_dir = Path(work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        info = sf.info(str(sample_audio))
        audio_seconds = info.frames / float(info.samplerate)
        request = TranscriptionRequest(
            job_id=0, meeting_uid="self-test", system_audio=Path(sample_audio), mic_audio=None, duration_ms=int(audio_seconds * 1000),
            work_dir=work_dir, models_dir=self._paths.models_dir, model=self.model_name(),
            language=self._settings.transcription.language, diarize=self._settings.transcription.diarization,
            max_speakers=self._settings.transcription.max_speakers, vocabulary=tuple(self._settings.transcription.vocabulary),
        )
        steps: list[TestStep] = []
        started = time.monotonic()
        try:
            result = self.transcribe(request, on_progress, lambda: False)
        except EngineError as e:
            seconds = time.monotonic() - started
            if e.reason == ReasonCode.LOCAL_DOWNLOAD:
                code = "local_download_fail"
            elif e.reason == ReasonCode.LOCAL_MEMORY:
                code = "local_no_memory"
            elif e.detail.startswith("gpu_unavailable"):
                code = "local_gpu_fail"
            else:
                code = "local_other"
            steps.append(TestStep("run", False, e.detail))
            return TestResult(False, code, e.detail, tuple(steps), seconds)
        seconds = time.monotonic() - started
        work_seconds = float(result.stats.get("seconds") or seconds)
        detail = {
            "device": result.stats.get("device", ""),
            "compute_type": result.stats.get("compute_type", ""),
            "model": result.model,
            "audio_seconds": round(audio_seconds, 1),
            "seconds": round(seconds, 1),
            "hour_estimate_seconds": int(round(work_seconds / max(audio_seconds, 0.1) * 3600)),
            "segments": len(result.segments),
            "speakers": len([s for s in result.speakers if s != "me"]),
            "diarized": result.diarized,
            "diarization_error": result.stats.get("diarization_error", ""),
        }
        if not result.segments:
            steps.append(TestStep("run", False, "the sample gave no text"))
            return TestResult(False, "local_other", "The model ran but found no speech in the sample. " + json.dumps(detail), tuple(steps), seconds)
        steps.append(TestStep("run", True))
        return TestResult(True, "local_ok", json.dumps(detail), tuple(steps), seconds)
