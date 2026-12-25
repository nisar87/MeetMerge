"""Worker process: runs ONE transcription job (ARCHITECTURE 8.4). OWNER: B.

    python -m meetmerge.transcription.worker <control_dir>
    python -m meetmerge.transcription.worker --self-test <control_dir>

The control folder (`<data folder>/jobs/job_<id>.ctl/`) holds the queue's side of the protocol:
    request.json         written by the queue: engine id, the TranscriptionRequest, a snapshot of the settings
    cancel               created by the queue to ask the worker to stop
    worker_status.json   written here at the end: {"ok": true} or {"ok": false, "reason": ..., "detail": ...}
    test_result.json     written here by --self-test
The engine's own working folder is `request.work_dir` (`jobs/job_<id>/`); the result is written to
`<work_dir>/out/result.json`. The two folders are separate so that the folder a remote command works in
holds nothing but the files that may be uploaded.

stdout carries ONLY progress lines, one JSON object per line. Exit code: 0 ok, 3 an EngineError
(see worker_status.json), anything else a crash. The worker never touches the database.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable

from ..contracts.engines import JOB_OUT_DIR, JOB_RESULT_NAME, EngineError, Progress, TranscriptionRequest, result_to_json
from ..contracts.paths import AppPaths, resolve_home
from ..contracts.settings import Settings
from ..contracts.types import ReasonCode, TestResult, TestStep
from ..storage.settings_store import settings_from_dict, settings_to_dict

log = logging.getLogger(__name__)

REQUEST_NAME = "request.json"
STATUS_NAME = "worker_status.json"
CANCEL_NAME = "cancel"
TEST_RESULT_NAME = "test_result.json"
EXIT_OK = 0
EXIT_ENGINE_ERROR = 3


def control_dir(paths: AppPaths, job_id: int) -> Path:
    return paths.jobs_dir / f"job_{job_id}.ctl"


# ----------------------------------------------------------------------------- request.json


def write_request(ctl_dir: Path, engine_id: str, request: TranscriptionRequest, settings: Settings, *, meeting_private: bool) -> None:
    d = dataclasses.asdict(request)
    for key in ("system_audio", "mic_audio", "work_dir", "models_dir"):
        d[key] = None if d[key] is None else str(d[key])
    d["vocabulary"] = list(d["vocabulary"])
    ctl_dir.mkdir(parents=True, exist_ok=True)
    payload = {"engine": engine_id, "meeting_private": bool(meeting_private), "request": d, "settings": settings_to_dict(settings)}
    tmp = ctl_dir / (REQUEST_NAME + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, ctl_dir / REQUEST_NAME)


def read_request(ctl_dir: Path) -> tuple[str, TranscriptionRequest, Settings, bool]:
    payload = json.loads((ctl_dir / REQUEST_NAME).read_text(encoding="utf-8"))
    d = payload["request"]
    request = TranscriptionRequest(
        job_id=int(d["job_id"]),
        meeting_uid=str(d["meeting_uid"]),
        system_audio=Path(d["system_audio"]) if d.get("system_audio") else None,
        mic_audio=Path(d["mic_audio"]) if d.get("mic_audio") else None,
        duration_ms=int(d["duration_ms"]),
        work_dir=Path(d["work_dir"]),
        models_dir=Path(d["models_dir"]),
        model=str(d["model"]),
        language=str(d["language"]),
        diarize=bool(d["diarize"]),
        max_speakers=int(d["max_speakers"]),
        vocabulary=tuple(d.get("vocabulary") or ()),
        options=dict(d.get("options") or {}),
    )
    return str(payload["engine"]), request, settings_from_dict(payload.get("settings") or {}), bool(payload.get("meeting_private"))


def write_status(ctl_dir: Path, ok: bool, reason: ReasonCode | None = None, detail: str = "") -> None:
    data: dict[str, Any] = {"ok": ok}
    if not ok:
        data["reason"] = (reason or ReasonCode.LOCAL_ERROR).value
        data["detail"] = detail[:4000]
    tmp = ctl_dir / (STATUS_NAME + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, ctl_dir / STATUS_NAME)


# ----------------------------------------------------------------------------- one job


def run_job(ctl_dir: Path, paths: AppPaths, emit: Callable[[dict], None], is_cancelled: Callable[[], bool] | None = None) -> int:
    """Run the job described in `ctl_dir`. Used by the worker process and, for test engines, in-process.
    Returns the exit code. Unexpected exceptions are NOT caught here (they are a crash)."""
    from . import registry

    ctl_dir = Path(ctl_dir)
    engine_id, request, settings, meeting_private = read_request(ctl_dir)
    cancel_file = ctl_dir / CANCEL_NAME
    if is_cancelled is None:
        is_cancelled = cancel_file.exists

    def on_progress(p: Progress) -> None:
        obj: dict[str, Any] = {"type": "progress", "stage": p.stage.value}
        if p.fraction is not None:
            obj["fraction"] = round(float(p.fraction), 4)
        if p.message:
            obj["message"] = p.message[:200]
        emit(obj)

    try:
        try:
            engine = registry.get_engine(engine_id, settings, paths)
        except registry.UnknownEngine:
            raise EngineError(ReasonCode.LOCAL_ERROR, f"unknown engine {engine_id!r}") from None
        if meeting_private and engine.is_remote:
            # Second lock behind the queue's own check: a private meeting never leaves this PC (TR-6).
            raise EngineError(ReasonCode.PRIVATE_LOCAL, "a private meeting cannot be sent to a remote engine")
        Path(request.work_dir).mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        result = engine.transcribe(request, on_progress, is_cancelled)
        out_dir = Path(request.work_dir) / JOB_OUT_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = out_dir / (JOB_RESULT_NAME + ".tmp")
        tmp.write_text(result_to_json(result), encoding="utf-8")
        os.replace(tmp, out_dir / JOB_RESULT_NAME)
        write_status(ctl_dir, True)
        log.info("job %s: engine %s finished in %.1f s, %d segments", request.job_id, engine_id, time.monotonic() - started, len(result.segments))
        return EXIT_OK
    except EngineError as e:
        log.warning("job %s: engine %s failed: %s", request.job_id, engine_id, e.reason.value)
        write_status(ctl_dir, False, e.reason, e.detail)
        return EXIT_ENGINE_ERROR
    except MemoryError:
        write_status(ctl_dir, False, ReasonCode.LOCAL_MEMORY, "not enough memory")
        return EXIT_ENGINE_ERROR


def run_self_test(ctl_dir: Path, paths: AppPaths, emit: Callable[[dict], None]) -> int:
    """--self-test: run engine.self_test on the bundled sample and write test_result.json."""
    from . import registry
    from .sample import sample_path

    ctl_dir = Path(ctl_dir)
    engine_id, request, settings, _private = read_request(ctl_dir)

    def on_progress(p: Progress) -> None:
        obj: dict[str, Any] = {"type": "progress", "stage": p.stage.value}
        if p.fraction is not None:
            obj["fraction"] = round(float(p.fraction), 4)
        emit(obj)

    try:
        engine = registry.get_engine(engine_id, settings, paths)
        result = engine.self_test(sample_path(), Path(request.work_dir), on_progress)
    except Exception as e:  # a test must always give an answer
        log.exception("self test of %s crashed", engine_id)
        result = TestResult(False, f"{engine_id}_other", f"{type(e).__name__}: {e}", (TestStep("run", False),))
    tmp = ctl_dir / (TEST_RESULT_NAME + ".tmp")
    tmp.write_text(json.dumps(dataclasses.asdict(result), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, ctl_dir / TEST_RESULT_NAME)
    return EXIT_OK


def read_test_result(ctl_dir: Path) -> TestResult:
    d = json.loads((Path(ctl_dir) / TEST_RESULT_NAME).read_text(encoding="utf-8"))
    return TestResult(
        ok=bool(d["ok"]), code=str(d["code"]), detail=str(d.get("detail") or ""),
        steps=tuple(TestStep(str(s["code"]), bool(s["ok"]), str(s.get("detail") or "")) for s in d.get("steps") or ()),
        seconds=d.get("seconds"),
    )


# ----------------------------------------------------------------------------- process entry


def _protocol_stream():
    """Keep the real stdout for progress lines and point fd 1 at stderr, so that a library that prints
    (native code included) cannot break the protocol."""
    sys.stdout.flush()
    keep = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return os.fdopen(keep, "w", encoding="utf-8", buffering=1)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    self_test = False
    if argv and argv[0] == "--self-test":
        self_test = True
        argv = argv[1:]
    if len(argv) != 1:
        sys.stderr.write("usage: python -m meetmerge.transcription.worker [--self-test] <control_dir>\n")
        return 2
    ctl_dir = Path(argv[0])
    paths = AppPaths(resolve_home())
    try:
        from ..storage import setup_logging

        setup_logging(paths, "worker")
    except Exception:
        pass
    try:
        out = _protocol_stream()
    except OSError:
        out = sys.__stdout__

    def emit(obj: dict) -> None:
        try:
            out.write(json.dumps(obj) + "\n")
            out.flush()
        except (OSError, ValueError):
            pass  # the app went away; the job result still gets written

    try:
        if self_test:
            return run_self_test(ctl_dir, paths, emit)
        return run_job(ctl_dir, paths, emit)
    except MemoryError:
        sys.stderr.write("MemoryError\n")
        return 1
    except Exception:
        log.exception("worker crashed")
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
