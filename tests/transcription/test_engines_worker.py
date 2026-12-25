"""result.json validation, the engine registry, the local engine's error mapping, model lookup,
and the real worker process (with fake engines described in a file)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import soundfile as sf

from transcription_helpers import audio_fingerprint
from meetmerge.contracts import types as T
from meetmerge.contracts.engines import EngineError, TranscriptionRequest, result_from_json, result_to_json
from meetmerge.transcription import job_script, local_engine, models, registry, worker
from meetmerge.transcription.local_engine import LocalEngine, build_params, resolve_threads
from meetmerge.transcription.queue import JobQueue
from meetmerge.transcription.remote_engine import RemoteJobEngine
from meetmerge.transcription.sample import sample_duration_ms, sample_path
from meetmerge.transcription.testing import FakeEngine, make_result, run_queue_until, write_fake_engine_file

RC, JS = T.ReasonCode, T.JobState


# ----------------------------------------------------------------------------- result.json


def good() -> dict:
    return json.loads(result_to_json(make_result()))


def test_result_round_trip():
    r = make_result("remote", "large-v3")
    assert result_from_json(result_to_json(r)) == r


def _drop(key):
    def f(d):
        del d[key]
    return f


def _set(key, value):
    def f(d):
        d[key] = value
    return f


def _seg(i, key, value):
    def f(d):
        d["segments"][i][key] = value
    return f


def _seg_drop(i, key):
    def f(d):
        del d["segments"][i][key]
    return f


@pytest.mark.parametrize("change, message", [
    (_set("schema_version", 2), "schema_version"),
    (_drop("schema_version"), "schema_version"),
    (_drop("segments"), "missing or wrong field"),
    (_drop("engine"), "missing or wrong field"),
    (_drop("model"), "missing or wrong field"),
    (_drop("duration_ms"), "missing or wrong field"),
    (_drop("diarized"), "missing or wrong field"),
    (_drop("speakers"), "missing or wrong field"),
    (_set("segments", 5), "missing or wrong field"),
    (_set("speakers", None), "missing or wrong field"),
    (_set("duration_ms", None), "missing or wrong field"),
    (_seg_drop(0, "text"), "missing or wrong field"),
    (_seg_drop(0, "speaker"), "missing or wrong field"),
    (_seg_drop(1, "start_ms"), "missing or wrong field"),
    (_seg(0, "start_ms", None), "missing or wrong field"),
    (_seg(0, "words", [{"start_ms": 1}]), "missing or wrong field"),
    (_seg(0, "stream", "loudspeaker"), "loudspeaker"),
    (_seg(0, "start_ms", "soon"), "soon"),
    (_seg(0, "start_ms", -5), "bad times"),
    (_seg(1, "end_ms", 0), "bad times"),
    (_seg(2, "start_ms", 0), "not sorted"),
])
def test_result_from_json_rejects_bad_files(change, message):
    d = good()
    change(d)
    with pytest.raises(ValueError, match=message):
        result_from_json(json.dumps(d))


@pytest.mark.parametrize("text", ["", "not json at all", "[]", "null", '"text"', "{", '{"segments": []}', "\ufeff{}"])
def test_result_from_json_rejects_things_that_are_not_a_result(text):
    with pytest.raises(ValueError):
        result_from_json(text)


# ----------------------------------------------------------------------------- registry


def test_registry_gives_the_two_engines_and_refuses_others(paths, store):
    s = store.load()
    assert registry.engine_ids() == ("local", "remote")
    local, remote = registry.get_engine("local", s, paths), registry.get_engine("remote", s, paths)
    assert isinstance(local, LocalEngine) and local.is_remote is False and local.id == "local" and local.model_name() == "small"
    assert isinstance(remote, RemoteJobEngine) and remote.is_remote is True and remote.id == "remote" and remote.model_name() == "large-v3"
    with pytest.raises(registry.UnknownEngine):
        registry.get_engine("telepathy", s, paths)
    assert not registry.is_overridden("local")


# ----------------------------------------------------------------------------- local engine


def request(paths, folder: Path, **over) -> TranscriptionRequest:
    d = dict(job_id=3, meeting_uid="uid", system_audio=folder / "system.flac", mic_audio=folder / "mic.flac", duration_ms=1000,
             work_dir=paths.job_dir(3), models_dir=paths.models_dir, model="small", language="auto", diarize=True, max_speakers=0, vocabulary=("Anna",))
    d.update(over)
    return TranscriptionRequest(**d)


def test_build_params_and_threads(paths, store, repo, make_meeting):
    s = store.load()
    s.engine.local.beam_size, s.diarization.cluster_threshold = 3, 0.7
    folder = Path(repo.get_meeting(make_meeting()).audio_dir)
    p = build_params(request(paths, folder, language=""), s, engine_id="local", device="cpu", compute_type="int8", cpu_threads=4, system_file="a", mic_file=None)
    assert (p.schema_version, p.engine, p.model, p.device, p.compute_type, p.language, p.beam_size, p.cluster_threshold) == (1, "local", "small", "cpu", "int8", "auto", 3, 0.7)
    assert (p.system_file, p.mic_file, p.vocabulary, p.cpu_threads, p.duration_ms, p.diarize) == ("a", None, ("Anna",), 4, 1000, True)
    assert resolve_threads(6) == 6 and resolve_threads(0) >= 2


def test_local_engine_runs_the_job_script_in_place_and_maps_its_errors(paths, store, repo, make_meeting, monkeypatch):
    mid = make_meeting()
    folder = Path(repo.get_meeting(mid).audio_dir)
    before = audio_fingerprint(paths, repo, mid)
    engine = LocalEngine(store.load(), paths)
    monkeypatch.setattr(models, "ensure_whisper_model", lambda name, d, cb=None: Path("X:/model"))
    monkeypatch.setattr(models, "ensure_diarization_models", lambda d, a, b: (Path("s"), Path("e")))
    seen = {}

    def fake_run(params, in_dir, out_dir, report=None, **kw):
        seen.update(params=params, in_dir=in_dir, out_dir=out_dir, kw=kw)
        report("transcribing", 0.5)
        report("diarizing", None)
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        (Path(out_dir) / "result.json").write_text(result_to_json(make_result("local", "small")), encoding="utf-8")

    monkeypatch.setattr(job_script, "run", fake_run)
    progress = []
    result = engine.transcribe(request(paths, folder), progress.append, lambda: False)
    assert result == make_result("local", "small")
    assert seen["params"]["system_file"] == str(folder / "system.flac") and seen["params"]["mic_file"] == str(folder / "mic.flac")  # read in place
    assert seen["out_dir"] == str(paths.job_dir(3) / "out") and seen["kw"]["model_path"] == str(Path("X:/model")) and seen["kw"]["models_dir"] == str(paths.models_dir)
    assert [p.stage for p in progress] == [T.JobStage.PREPARING, T.JobStage.TRANSCRIBING, T.JobStage.DIARIZING] and progress[1].fraction == 0.5
    assert audio_fingerprint(paths, repo, mid) == before

    def failing(code, message=""):
        def run(*a, **k):
            raise job_script.JobError(code, message)
        return run

    for code, reason in (("model_download", RC.LOCAL_DOWNLOAD), ("out_of_memory", RC.LOCAL_MEMORY), ("audio_read", RC.AUDIO_MISSING),
                         ("gpu_unavailable", RC.LOCAL_ERROR), ("internal", RC.LOCAL_ERROR), ("something_new", RC.LOCAL_ERROR)):
        monkeypatch.setattr(job_script, "run", failing(code, "why"))
        with pytest.raises(EngineError) as e:
            engine.transcribe(request(paths, folder), lambda p: None, lambda: False)
        assert e.value.reason == reason and e.value.detail == f"{code}: why"

    def cancelled(*a, **k):
        raise job_script.JobCancelled()

    def memory(*a, **k):
        raise MemoryError()

    def nothing(*a, **k):
        pass

    for run, reason in ((cancelled, RC.CANCELLED), (memory, RC.LOCAL_MEMORY), (nothing, RC.BAD_RESULT)):
        monkeypatch.setattr(job_script, "run", run)
        with pytest.raises(EngineError) as e:
            engine.transcribe(request(paths, folder), lambda p: None, lambda: False)
        assert e.value.reason == reason
    assert audio_fingerprint(paths, repo, mid) == before

    def no_model(name, d, cb=None):
        raise models.ModelDownloadError("small: no connection")

    monkeypatch.setattr(models, "ensure_whisper_model", no_model)
    with pytest.raises(EngineError) as e:
        engine.transcribe(request(paths, folder), lambda p: None, lambda: False)
    assert e.value.reason == RC.LOCAL_DOWNLOAD and "no connection" in e.value.detail
    with pytest.raises(EngineError) as e:
        engine.transcribe(request(paths, folder, system_audio=folder / "gone.flac"), lambda p: None, lambda: False)
    assert e.value.reason == RC.AUDIO_MISSING and "gone.flac" in e.value.detail
    with pytest.raises(EngineError) as e:
        engine.transcribe(request(paths, folder, system_audio=None, mic_audio=None), lambda p: None, lambda: False)
    assert e.value.reason == RC.AUDIO_MISSING


def test_local_self_test_result_codes(paths, store, monkeypatch):
    engine = LocalEngine(store.load(), paths)

    def outcome(value):
        def transcribe(req, on_progress, is_cancelled):
            assert req.system_audio == sample_path() and req.mic_audio is None and req.model == "small"
            if isinstance(value, Exception):
                raise value
            return value
        monkeypatch.setattr(engine, "transcribe", transcribe)
        return engine.self_test(sample_path(), paths.jobs_dir / "t", lambda p: None)

    ok = make_result("local", "small")
    ok = T.TranscriptResult(1, "local", "small", "en", 13000, True, ok.segments, ok.speakers, {"seconds": 6.5, "device": "cpu", "compute_type": "int8"})
    r = outcome(ok)
    detail = json.loads(r.detail)
    assert (r.ok, r.code) == (True, "local_ok") and r.steps == (T.TestStep("run", True),)
    assert detail["device"] == "cpu" and detail["speakers"] == 2 and detail["audio_seconds"] == 13.2
    assert detail["hour_estimate_seconds"] == round(6.5 / (sample_duration_ms() / 1000) * 3600)  # CFG-4: time for one hour of audio
    for error, code in ((EngineError(RC.LOCAL_DOWNLOAD, "x"), "local_download_fail"), (EngineError(RC.LOCAL_MEMORY, "x"), "local_no_memory"),
                        (EngineError(RC.LOCAL_ERROR, "gpu_unavailable: no cuda"), "local_gpu_fail"), (EngineError(RC.LOCAL_ERROR, "internal: x"), "local_other")):
        r = outcome(error)
        assert (r.ok, r.code, r.detail) == (False, code, error.detail)
    empty = T.TranscriptResult(1, "local", "small", None, 13000, False, (), ())
    assert outcome(empty).code == "local_other"


def test_bundled_sample_is_a_short_16k_mono_flac():
    info = sf.info(str(sample_path()))
    assert (info.samplerate, info.channels, info.format) == (16000, 1, "FLAC") and 10 <= info.duration <= 20
    assert sample_duration_ms() == round(info.duration * 1000) and sample_path().stat().st_size < 500_000


def test_model_lookup_never_uses_the_network_and_reports_a_clear_error(paths, monkeypatch):
    assert models.find_whisper_model("small", paths.models_dir) is None  # empty models folder, HF_HUB_OFFLINE=1 (tests/conftest.py)
    folder = paths.home / "my-model"
    folder.mkdir()
    assert models.find_whisper_model(str(folder), paths.models_dir) == folder and models.ensure_whisper_model(str(folder), paths.models_dir) == folder
    calls = []
    with pytest.raises(models.ModelDownloadError, match="small"):
        models.ensure_whisper_model("small", paths.models_dir, calls.append)  # offline: the download fails
    assert calls and calls[0] is None
    assert models.whisper_repo_id("small") == "Systran/faster-whisper-small" and models.whisper_repo_id("a/b") == "a/b"
    assert not models.diarization_models_present(paths.models_dir, "https://x/seg.tar.bz2", "https://x/e.onnx")
    with pytest.raises(models.ModelDownloadError):
        models.ensure_diarization_models(paths.models_dir, "http://insecure/seg.tar.bz2", "https://x/e.onnx")


# ----------------------------------------------------------------------------- the real worker process


def test_worker_usage_and_missing_request(paths):
    env = {**os.environ, "MEETMERGE_HOME": str(paths.home)}
    r = subprocess.run([sys.executable, "-m", "meetmerge.transcription.worker"], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 2 and "usage" in r.stderr
    r = subprocess.run([sys.executable, "-m", "meetmerge.transcription.worker", str(paths.jobs_dir / "job_1.ctl")], capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 1 and r.stdout == ""  # nothing but protocol lines on stdout


def test_request_file_round_trip(paths, store, repo, make_meeting):
    folder = Path(repo.get_meeting(make_meeting()).audio_dir)
    from meetmerge.contracts.settings import SECRET_MCP_HTTP_TOKEN, SECRET_SUMMARY_API_KEY
    from meetmerge.storage import open_secret_store

    secrets = open_secret_store(paths)
    secrets.set(SECRET_MCP_HTTP_TOKEN, "tok-SECRET-1")
    secrets.set(SECRET_SUMMARY_API_KEY, "sk-SECRET-2")
    s = store.load()
    s.transcription.vocabulary = ["Zanzibar"]
    req = request(paths, folder, mic_audio=None)
    ctl = worker.control_dir(paths, 3)
    worker.write_request(ctl, "remote", req, s, meeting_private=False)
    engine, got, settings, private = worker.read_request(ctl)
    assert (engine, got, private) == ("remote", req, False) and settings == s
    assert ctl == paths.jobs_dir / "job_3.ctl" and ctl != paths.job_dir(3)  # control files never sit in the folder that is uploaded
    text = (ctl / worker.REQUEST_NAME).read_text(encoding="utf-8")
    assert "tok-SECRET-1" not in text and "sk-SECRET-2" not in text  # secrets live in the secret store, never in this file


@pytest.fixture
def process_queue(paths, repo, store, clock, monkeypatch):
    """A queue that starts REAL worker processes; the engines inside them are fakes read from a file."""
    s = store.load()
    s.transcription.upload_notice_accepted = True
    s.transcription.fallback_order = ["local", "remote"]
    store.save(s)
    spec = paths.home / "fake_engines.json"

    def make(*engines: FakeEngine) -> JobQueue:
        write_fake_engine_file(spec, *engines)
        monkeypatch.setenv(registry.ENV_FAKE_ENGINES, str(spec))
        q = JobQueue(paths, repo, store, clock=clock)
        made.append(q)
        return q

    made: list[JobQueue] = []
    yield make
    for q in made:
        q.shutdown(timeout_s=2)


def test_real_worker_process_runs_a_job_and_the_transcript_is_saved(process_queue, paths, repo, make_meeting):
    q = process_queue(FakeEngine("local", model="small"), FakeEngine("remote", model="large-v3"))
    events = []
    q.subscribe(events.append)
    mid = make_meeting()
    before = audio_fingerprint(paths, repo, mid)
    job = q.enqueue(mid)
    run_queue_until(q, lambda: repo.get_job(job.id).state == JS.DONE, timeout_s=90)
    assert repo.get_meeting(mid).row.status == T.MeetingStatus.READY and len(repo.get_segments(mid)) == 3
    assert any(e.job.state == JS.RUNNING and e.job.stage == T.JobStage.TRANSCRIBING for e in events)  # progress lines crossed the pipe
    assert [e.transcript_saved for e in events].count(True) == 1
    assert audio_fingerprint(paths, repo, mid) == before and list(paths.jobs_dir.iterdir()) == []
    assert (paths.logs_dir / "worker.log").exists()


def test_real_worker_process_failure_crash_and_fallback(process_queue, paths, repo, clock, make_meeting):
    local = FakeEngine("local", model="small").then_crash().then_fail(RC.LOCAL_MEMORY, "model too large")
    q = process_queue(local, FakeEngine("remote", model="large-v3"))
    mid = make_meeting()
    job = q.enqueue(mid)
    run_queue_until(q, lambda: repo.get_job(job.id).state == JS.RETRY_WAIT, timeout_s=90)
    j = repo.get_job(job.id)
    assert j.reason == RC.LOCAL_ERROR and "exit code 1" in j.reason_detail and "scripted crash" in j.reason_detail  # the traceback's last lines
    clock.advance(31)
    run_queue_until(q, lambda: repo.get_job(job.id).state == JS.DONE, timeout_s=120)
    j = repo.get_job(job.id)
    assert (j.engine, j.fallback_from, j.model) == ("remote", "local", "large-v3")  # memory error: straight to the next engine
    assert repo.get_meeting(mid).row.engine_used == "remote"


def test_real_worker_process_is_ended_by_cancel(process_queue, paths, repo, make_meeting):
    import psutil

    q = process_queue(FakeEngine("local", model="small").then_slow(120), FakeEngine("remote"))
    mid = make_meeting()
    before = audio_fingerprint(paths, repo, mid)
    job = q.enqueue(mid)
    run_queue_until(q, lambda: (repo.get_job(job.id).progress or 0) > 0 or repo.get_job(job.id).stage == T.JobStage.TRANSCRIBING, timeout_s=90)
    pid = json.loads((worker.control_dir(paths, job.id) / "worker.pid").read_text())["pid"]
    assert psutil.pid_exists(pid)
    t = time.monotonic()
    assert q.cancel(job.id).state == JS.CANCELLED
    run_queue_until(q, lambda: not q._running, timeout_s=30)
    assert time.monotonic() - t < 20 and not psutil.pid_exists(pid)
    assert repo.get_job(job.id).state == JS.CANCELLED and repo.get_transcript_info(mid) is None
    assert audio_fingerprint(paths, repo, mid) == before and list(paths.jobs_dir.iterdir()) == []


def test_engine_test_through_a_real_worker_process(process_queue, paths):
    q = process_queue(FakeEngine("local", model="small"), FakeEngine("remote", model="large-v3"))
    steps = []
    result = q.test_engine("remote", steps.append)
    assert (result.ok, result.code, steps) == (True, "remote_ok", ["send", "run"])
    assert list(paths.jobs_dir.iterdir()) == []
