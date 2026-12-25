"""Test doubles for everybody's tests: FakeEngine and use_fake_engines. OWNER: B.

    from meetmerge.transcription.testing import FakeEngine, use_fake_engines

    def test_something(monkeypatch):
        remote = FakeEngine("remote").then_fail(ReasonCode.NO_GPU).then_ok()
        use_fake_engines(monkeypatch, remote=remote)      # 'local' gets a default FakeEngine too
        queue = create_job_queue(paths, repo, settings_store)
        ...
        run_queue_until(queue, lambda: repo.get_job(job.id).state == JobState.DONE)

With fake engines the queue runs jobs on a thread inside the test process: no child process, no model,
no network. A FakeEngine is instant unless told otherwise, and every call is recorded in `.calls`.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from ..contracts.engines import CancelCheck, EngineError, Progress, ProgressCallback, TranscriptionRequest, result_from_json, result_to_json
from ..contracts.settings import ENGINE_LOCAL, ENGINE_REMOTE
from ..contracts.types import RESULT_SCHEMA_VERSION, JobStage, ReasonCode, Segment, StreamKind, TestResult, TestStep, TranscriptResult, Word
from . import registry


def make_result(engine: str = ENGINE_LOCAL, model: str = "fake-model", *, duration_ms: int = 10_000, system: bool = True,
                mic: bool = True, diarized: bool = True) -> TranscriptResult:
    """A small valid transcript: two system speakers and one line of the user."""
    segments: list[Segment] = []
    if system:
        a, b = ("S1", "S2") if diarized else ("others", "others")
        segments.append(Segment(500, 2400, a, StreamKind.SYSTEM, "Good morning, shall we start with the budget?",
                                (Word(500, 900, "Good", 0.99), Word(900, 1400, "morning,", 0.98))))
        segments.append(Segment(5200, 7900, b, StreamKind.SYSTEM, "The delivery date is the fifteenth of March."))
    if mic:
        segments.append(Segment(2600, 4800, "me", StreamKind.MIC, "Yes, I need the numbers by Friday."))
    segments.sort(key=lambda s: s.start_ms)
    speakers: list[str] = ["me"] if mic else []
    for s in segments:
        if s.speaker not in speakers:
            speakers.append(s.speaker)
    return TranscriptResult(
        schema_version=RESULT_SCHEMA_VERSION, engine=engine, model=model, language="en", duration_ms=duration_ms,
        diarized=bool(diarized and system), segments=tuple(segments), speakers=tuple(speakers), stats={"device": "fake", "seconds": 0.0},
    )


class FakeEngine:
    """A scripted TranscriptionEngine. Each call uses up the oldest scripted outcome; when none is left the
    call succeeds. Build the script with the then_* methods (they return self); more can be added any time."""

    def __init__(self, engine_id: str = ENGINE_LOCAL, *, is_remote: bool | None = None, model: str = "fake-model",
                 result: TranscriptResult | None = None, delay_s: float = 0.0) -> None:
        self.id = engine_id
        self.is_remote = (engine_id != ENGINE_LOCAL) if is_remote is None else bool(is_remote)
        self.model = model
        self.result = result
        self.delay_s = delay_s  # every successful call takes this long (checks for cancel while waiting)
        self.outcomes: list[dict[str, Any]] = []
        self.calls: list[TranscriptionRequest] = []
        self.test_result: TestResult | None = None
        self._spec_file: str | None = None

    # ---- scripting
    def then_ok(self, result: TranscriptResult | None = None) -> "FakeEngine":
        self.outcomes.append({"kind": "ok", "result": None if result is None else result_to_json(result)})
        return self

    def then_fail(self, reason: ReasonCode, detail: str = "") -> "FakeEngine":
        self.outcomes.append({"kind": "error", "reason": ReasonCode(reason).value, "detail": detail})
        return self

    def then_crash(self) -> "FakeEngine":
        """The worker ends without a result, as after an unexpected exception."""
        self.outcomes.append({"kind": "crash"})
        return self

    def then_slow(self, seconds: float) -> "FakeEngine":
        """Take `seconds` (reporting progress, stopping early when cancelled), then succeed."""
        self.outcomes.append({"kind": "slow", "seconds": float(seconds)})
        return self

    def then_bad_result(self) -> "FakeEngine":
        """Give a result that the queue cannot accept (reason bad_result)."""
        self.outcomes.append({"kind": "bad_result"})
        return self

    # ---- TranscriptionEngine
    def model_name(self) -> str:
        return self.model

    def _next_outcome(self) -> dict[str, Any]:
        if self._spec_file:  # worker process: the position in the script lives in the file
            with open(self._spec_file, "r", encoding="utf-8") as f:
                spec = json.load(f)
            entry = spec[self.id]
            n = int(entry.get("calls", 0))
            entry["calls"] = n + 1
            tmp = self._spec_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(spec, f)
            os.replace(tmp, self._spec_file)
            outcomes = entry.get("outcomes") or []
            return outcomes[n] if n < len(outcomes) else {"kind": "ok"}
        return self.outcomes.pop(0) if self.outcomes else {"kind": "ok"}  # scripted outcomes are used up, first in first out

    def _wait(self, seconds: float, on_progress: ProgressCallback, is_cancelled: CancelCheck) -> None:
        end = time.monotonic() + seconds
        while True:
            if is_cancelled():
                raise EngineError(ReasonCode.CANCELLED)
            left = end - time.monotonic()
            if left <= 0:
                return
            if seconds > 0:
                on_progress(Progress(JobStage.TRANSCRIBING, max(0.0, min(1.0, 1 - left / seconds))))
            time.sleep(min(0.02, left))

    def transcribe(self, request: TranscriptionRequest, on_progress: ProgressCallback, is_cancelled: CancelCheck) -> TranscriptResult:
        self.calls.append(request)
        outcome = self._next_outcome()
        kind = outcome.get("kind", "ok")
        on_progress(Progress(JobStage.WAITING_GPU if self.is_remote else JobStage.PREPARING))
        if kind == "error":
            raise EngineError(ReasonCode(outcome["reason"]), outcome.get("detail", ""))
        if kind == "crash":
            raise RuntimeError("FakeEngine: scripted crash")
        if kind == "slow":
            self._wait(float(outcome["seconds"]), on_progress, is_cancelled)
        elif self.delay_s:
            self._wait(self.delay_s, on_progress, is_cancelled)
        if is_cancelled():
            raise EngineError(ReasonCode.CANCELLED)
        on_progress(Progress(JobStage.TRANSCRIBING, 1.0))
        if kind == "bad_result":
            # Not sorted by start time: result_to_json writes it, result_from_json refuses it.
            return TranscriptResult(
                schema_version=RESULT_SCHEMA_VERSION, engine=self.id, model=request.model, language="en", duration_ms=request.duration_ms,
                diarized=False, speakers=("others",),
                segments=(Segment(5000, 6000, "others", StreamKind.SYSTEM, "second"), Segment(1000, 2000, "others", StreamKind.SYSTEM, "first")),
            )
        if outcome.get("result"):
            return result_from_json(outcome["result"])
        if self.result is not None:
            return self.result
        return make_result(self.id, request.model, duration_ms=request.duration_ms, system=request.system_audio is not None,
                           mic=request.mic_audio is not None, diarized=request.diarize)

    def self_test(self, sample_audio: Path, work_dir: Path, on_progress: ProgressCallback) -> TestResult:
        on_progress(Progress(JobStage.WAITING_GPU if self.is_remote else JobStage.PREPARING))
        on_progress(Progress(JobStage.TRANSCRIBING, 1.0))
        if self.test_result is not None:
            return self.test_result
        return TestResult(True, f"{self.id}_ok", "{}", (TestStep("run", True),), 0.0)

    # ---- for tests that start the real worker process
    def to_spec(self) -> dict[str, Any]:
        return {"is_remote": self.is_remote, "model": self.model, "delay_s": self.delay_s, "outcomes": self.outcomes, "calls": 0,
                "result": None if self.result is None else result_to_json(self.result)}

    @classmethod
    def from_spec_file(cls, spec_file: str, engine_id: str) -> "FakeEngine":
        with open(spec_file, "r", encoding="utf-8") as f:
            entry = json.load(f)[engine_id]
        eng = cls(engine_id, is_remote=bool(entry.get("is_remote")), model=str(entry.get("model") or "fake-model"),
                  result=result_from_json(entry["result"]) if entry.get("result") else None, delay_s=float(entry.get("delay_s") or 0.0))
        eng._spec_file = spec_file
        return eng


def use_fake_engines(monkeypatch, *, local: FakeEngine | None = None, remote: FakeEngine | None = None) -> None:
    """Replace BOTH engines for the length of one test (pytest's monkeypatch undoes it). An engine that is not
    given gets a default FakeEngine, so no test can start a real model or a real remote job by accident."""
    monkeypatch.setitem(registry._OVERRIDES, ENGINE_LOCAL, local if local is not None else FakeEngine(ENGINE_LOCAL))
    monkeypatch.setitem(registry._OVERRIDES, ENGINE_REMOTE, remote if remote is not None else FakeEngine(ENGINE_REMOTE))


def write_fake_engine_file(path: Path, *engines: FakeEngine) -> Path:
    """For tests that use the REAL worker process: describe fake engines in a file and point the environment
    variable `registry.ENV_FAKE_ENGINES` at it (monkeypatch.setenv) before the queue starts the worker."""
    Path(path).write_text(json.dumps({e.id: e.to_spec() for e in engines}), encoding="utf-8")
    return Path(path)


def run_queue_until(queue, done: Callable[[], bool], timeout_s: float = 10.0) -> None:
    """Drive a queue whose scheduler thread was NOT started: call tick() until `done()` is true."""
    end = time.monotonic() + timeout_s
    while True:
        queue.tick()
        if done():
            return
        if time.monotonic() > end:
            raise AssertionError("the job queue did not reach the expected state in time")
        time.sleep(0.01)
