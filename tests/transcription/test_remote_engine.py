"""RemoteJobEngine against a fake command (never the real gpu-job): the job folder, the command line,
the privacy rules (TR-6, TR-7) and the exit-code table of ARCHITECTURE 9.4."""
from __future__ import annotations

import json
import shlex
import threading
import time
from pathlib import Path

import pytest

import fake_gpu
from transcription_helpers import audio_fingerprint, write_tone
from meetmerge.contracts import types as T
from meetmerge.contracts.engines import EngineError, Progress, TranscriptionRequest
from meetmerge.contracts.settings import GPU_JOB_PRESET_COMMAND, SECRET_MCP_HTTP_TOKEN, SECRET_SUMMARY_API_KEY, Settings
from meetmerge.storage import open_secret_store
from meetmerge.transcription import job_script, registry, worker
from meetmerge.transcription.queue import JobQueue
from meetmerge.transcription.remote_engine import ALLOWED_JOB_FILES, RemoteJobEngine, build_command, check_job_folder
from meetmerge.transcription.testing import run_queue_until

RC = T.ReasonCode
TOKEN = "tok-SECRET-http-9f8e7d6c5b4a"
API_KEY = "sk-SECRET-summary-1a2b3c4d5e6f"


@pytest.fixture
def fake(mr_home, monkeypatch, store):
    """Settings that use the fake tool; returns (settings, record folder)."""
    template, cancel, folder = fake_gpu.install(mr_home / "fake-tool")
    monkeypatch.setenv("FAKE_GPU_DIR", str(folder))
    monkeypatch.setenv("FAKE_GPU_MODE", "ok")
    s = store.load()
    s.general.user_name = "Alex Secretname"
    s.transcription.default_engine = "remote"
    s.transcription.fallback_order = ["remote", "local"]
    s.transcription.upload_notice_accepted = True
    s.transcription.vocabulary = ["Zanzibar"]
    s.transcription.language = "en"
    s.engine.remote.preset = "custom"
    s.engine.remote.command = template
    s.engine.remote.cancel_command = cancel
    s.engine.remote.max_minutes = 45
    store.save(s)
    return s, folder


def request_for(paths, repo, mid: int, job_id: int = 5, *, system: bool = True, mic: bool = True) -> TranscriptionRequest:
    d = repo.get_meeting(mid)
    folder = Path(d.audio_dir)
    return TranscriptionRequest(
        job_id=job_id, meeting_uid=d.row.uid, system_audio=folder / "system.flac" if system else None, mic_audio=folder / "mic.flac" if mic else None,
        duration_ms=1000, work_dir=paths.job_dir(job_id), models_dir=paths.models_dir, model="large-v3", language="en", diarize=True,
        max_speakers=0, vocabulary=("Zanzibar",),
    )


def engine_for(settings: Settings, paths) -> RemoteJobEngine:
    e = RemoteJobEngine(settings, paths)
    e.network_check = lambda: True  # tests never touch the network
    return e


def run(engine, request, cancelled=lambda: False):
    progress: list[Progress] = []
    return engine.transcribe(request, progress.append, cancelled), progress


# ----------------------------------------------------------------------------- the command line


def test_preset_command_is_filled_exactly_as_documented():
    args = build_command(GPU_JOB_PRESET_COMMAND, inputs=["params.json", "system.flac", "mic.flac"],
                         pip_packages=["faster-whisper==1.2.1", "sherpa-onnx==2.0.4", "soundfile"], input_flag="--in", pip_flag="--pip",
                         minutes=60, gpu="L4", model="large-v3")
    assert args == shlex.split("wsl ~/.local/bin/gpu-job --max 60 --gpu L4 --in params.json --in system.flac --in mic.flac "
                               "--pip faster-whisper==1.2.1 --pip sherpa-onnx==2.0.4 --pip soundfile --out out job.py")
    assert all(" " not in a for a in args)  # the tool needs arguments without spaces
    args = build_command('tool --model={model} "{job}" {inputs} -o {out} {pips}', inputs=["params.json", "mic.flac"], pip_packages=[],
                         input_flag="-i", pip_flag="-p", minutes=5, gpu="T4", model="small")
    assert args == ["tool", "--model=small", "job.py", "-i", "params.json", "-i", "mic.flac", "-o", "out"]
    for bad in ("wsl gpu-job {inputs} {job}", "", 'tool "unclosed {inputs} {out} {job}'):
        with pytest.raises(EngineError) as e:
            build_command(bad, inputs=[], pip_packages=[], input_flag="--in", pip_flag="--pip", minutes=1, gpu="L4", model="m")
        assert e.value.reason == RC.CMD_MISSING


# ----------------------------------------------------------------------------- what leaves the PC (TR-6, TR-7)


def test_job_folder_holds_exactly_the_allowed_files_and_no_secret_or_personal_text(fake, paths, repo, make_meeting):
    settings, folder = fake
    secrets = open_secret_store(paths)
    secrets.set(SECRET_MCP_HTTP_TOKEN, TOKEN)
    secrets.set(SECRET_SUMMARY_API_KEY, API_KEY)
    mid = make_meeting("Zanzibar Takeover Plan")
    repo.update_meeting(mid, notes="Confidential: call Anna Karenina about the price", tags=["topsecret"])
    uid = repo.get_meeting(mid).row.uid
    before = audio_fingerprint(paths, repo, mid)

    result, progress = run(engine_for(settings, paths), request_for(paths, repo, mid))
    rec = fake_gpu.read_record(folder)

    # 1. the folder the command worked in, at the moment it started: exactly the four allowed files
    assert rec["cwd_files"] == sorted(ALLOWED_JOB_FILES) == ["job.py", "mic.flac", "params.json", "system.flac"]
    assert Path(rec["cwd"]) == paths.job_dir(5)
    # 2. what was sent: those four and nothing else
    assert sorted(rec["uploaded"]) == ["job.py", "mic.flac", "params.json", "system.flac"]
    assert rec["inputs"] == ["params.json", "system.flac", "mic.flac"] and rec["script"] == "job.py" and rec["out"] == "out"
    # 3. the command line itself
    assert rec["argv"] == ["--max", "45", "--gpu", "L4", "--in", "params.json", "--in", "system.flac", "--in", "mic.flac",
                           "--pip", "faster-whisper==1.2.1", "--pip", "sherpa-onnx==2.0.4", "--pip", "soundfile", "--pip", "nvidia-cublas-cu12==12.9.3.13", "--out", "out", "job.py"]
    # 4. nothing secret or personal in any byte that was sent, nor on the command line
    # (job.py is left out of this search only because it is compared byte for byte with the source file in point 6)
    sent = b"".join(bytes.fromhex(h) for n, h in rec["uploaded"].items() if n != "job.py") + " ".join(rec["argv"]).encode()
    script = bytes.fromhex(rec["uploaded"]["job.py"])
    for forbidden in (TOKEN, API_KEY, "Secretname", "Alex", "Takeover", "Karenina", "Confidential", "topsecret", uid, str(paths.home)):
        assert forbidden.encode() not in script, forbidden
    home = str(paths.home)
    for forbidden in (TOKEN, API_KEY, "Secretname", "Alex", "Takeover", "Karenina", "Confidential", "topsecret", uid,
                      home, home.replace("\\", "/"), home.replace("\\", "\\\\"), "Projects", ".tmp", "MEETMERGE"):
        assert forbidden.encode() not in sent, forbidden
    # 5. params.json is the contract's JobParams and nothing more
    sent_params = json.loads(bytes.fromhex(rec["uploaded"]["params.json"]))
    import dataclasses

    from meetmerge.contracts.engines import JobParams

    assert set(sent_params) == {f.name for f in dataclasses.fields(JobParams)}
    assert (sent_params["engine"], sent_params["model"], sent_params["device"], sent_params["compute_type"]) == ("remote", "large-v3", "cuda", "float16")
    assert (sent_params["system_file"], sent_params["mic_file"], sent_params["language"], sent_params["vocabulary"]) == ("system.flac", "mic.flac", "en", ["Zanzibar"])
    assert sent_params["segmentation_url"].startswith("https://github.com/") and sent_params["embedding_url"].startswith("https://github.com/")
    for value in sent_params.values():
        assert not (isinstance(value, str) and (":\\" in value or value.startswith("/") or "Users" in value)), value  # no local path
    # 6. job.py is the pipeline file, byte for byte, and the audio that was sent is the lossless copy
    assert bytes.fromhex(rec["uploaded"]["job.py"]) == Path(job_script.__file__).read_bytes()
    assert bytes.fromhex(rec["uploaded"]["system.flac"]) == before["system.flac"]
    # 7. the meeting's own audio was only read; the copies are gone again afterwards
    assert audio_fingerprint(paths, repo, mid) == before
    assert not (paths.job_dir(5) / "system.flac").exists() and not (paths.job_dir(5) / "mic.flac").exists()

    assert (result.engine, result.model, result.language, result.diarized) == ("remote", "large-v3", "en", True)
    assert [(s.speaker, s.text) for s in result.segments] == [("S1", "Hello there."), ("me", "Yes."), ("S2", "Hi Anna.")]
    stages = [p.stage for p in progress]
    assert stages[:2] == [T.JobStage.PREPARING, T.JobStage.WAITING_GPU] and T.JobStage.TRANSCRIBING in stages
    assert T.JobStage.DIARIZING in stages and stages[-1] == T.JobStage.DOWNLOADING
    assert any(p.fraction and p.fraction > 0.3 for p in progress if p.stage == T.JobStage.TRANSCRIBING)


def test_a_silent_stream_is_left_out_of_the_upload(fake, paths, repo, make_meeting):
    settings, folder = fake
    result, _ = run(engine_for(settings, paths), request_for(paths, repo, make_meeting(), mic=False))
    rec = fake_gpu.read_record(folder)
    assert rec["cwd_files"] == ["job.py", "params.json", "system.flac"] and rec["inputs"] == ["params.json", "system.flac"]
    assert json.loads(bytes.fromhex(rec["uploaded"]["params.json"]))["mic_file"] is None
    assert [s.speaker for s in result.segments] == ["S1", "S2"]
    with pytest.raises(EngineError) as e:
        run(engine_for(settings, paths), request_for(paths, repo, make_meeting(), system=False, mic=False))
    assert e.value.reason == RC.AUDIO_MISSING


def test_anything_else_in_the_job_folder_stops_the_upload(fake, paths, repo, make_meeting):
    settings, folder = fake
    engine = engine_for(settings, paths)
    req = request_for(paths, repo, make_meeting())
    job_dir = paths.job_dir(5)
    job_dir.mkdir(parents=True)
    (job_dir / "request.json").write_text('{"token": "x"}')  # leftovers of any kind are removed before the folder is filled
    (job_dir / "out").mkdir()
    (job_dir / "out" / "result.json").write_text("{}")
    engine.prepare_job_folder(req)
    assert sorted(p.name for p in job_dir.iterdir()) == ["job.py", "mic.flac", "params.json", "system.flac"]
    (job_dir / "notes.txt").write_text("private")  # and if something appears afterwards, the command is not started
    with pytest.raises(EngineError, match="unexpected file"):
        check_job_folder(job_dir)
    assert not (folder / "record.json").exists()


def test_wav_audio_is_sent_as_flac(fake, paths, repo, make_meeting):
    import soundfile as sf

    settings, folder = fake
    mid = make_meeting()
    audio_dir = Path(repo.get_meeting(mid).audio_dir)
    write_tone(audio_dir / "system.wav", 1.0)
    req = request_for(paths, repo, mid, mic=False)
    req = TranscriptionRequest(**{**{f: getattr(req, f) for f in req.__dataclass_fields__}, "system_audio": audio_dir / "system.wav"})
    run(engine_for(settings, paths), req)
    sent = bytes.fromhex(fake_gpu.read_record(folder)["uploaded"]["system.flac"])
    assert sent[:4] == b"fLaC"
    (paths.home / "check.flac").write_bytes(sent)
    a, _ = sf.read(str(paths.home / "check.flac"), dtype="int16")
    b, _ = sf.read(str(audio_dir / "system.wav"), dtype="int16")
    assert (a == b).all()  # lossless


# ----------------------------------------------------------------------------- the exit-code table (9.4)


@pytest.mark.parametrize("mode, reason, detail", [
    ("no_gpu", RC.NO_GPU, "could not get a L4"),  # exit 75
    ("timeout124", RC.REMOTE_TIMEOUT, "stopped after 45 minutes"),
    ("timeout137", RC.REMOTE_TIMEOUT, "stopped after 45 minutes"),
    ("bad_result", RC.BAD_RESULT, "missing or wrong field"),  # exit 0, result not valid
    ("no_result", RC.BAD_RESULT, "did not come back"),  # exit 0, no result
    ("script_error", RC.REMOTE_ERROR, "out_of_memory: RuntimeError: CUDA failed with error out of memory"),  # status.json ok=false
    ("lost_results", RC.UPLOAD_FAIL, "could not bring the results back"),
    ("upload_fail", RC.UPLOAD_FAIL, "upload of system.flac failed"),
    ("other", RC.REMOTE_ERROR, "exit code 5"),
    ("exit127", RC.CMD_MISSING, "No such file or directory"),
    ("nonzero_with_result", RC.REMOTE_ERROR, "exit code 9"),  # only exit code 0 counts as success
])
def test_exit_code_table(fake, paths, repo, make_meeting, monkeypatch, mode, reason, detail):
    settings, folder = fake
    monkeypatch.setenv("FAKE_GPU_MODE", mode)
    mid = make_meeting()
    before = audio_fingerprint(paths, repo, mid)
    with pytest.raises(EngineError) as e:
        run(engine_for(settings, paths), request_for(paths, repo, mid))
    assert e.value.reason == reason and detail in e.value.detail, e.value.detail
    assert audio_fingerprint(paths, repo, mid) == before  # TR-9: a failure never touches the audio
    assert not (paths.job_dir(5) / "system.flac").exists()  # and leaves no copy of it in the job folder


def test_other_failure_without_a_network_is_no_network(fake, paths, repo, make_meeting, monkeypatch):
    settings, folder = fake
    monkeypatch.setenv("FAKE_GPU_MODE", "other")
    engine = engine_for(settings, paths)
    engine.network_check = lambda: False
    with pytest.raises(EngineError) as e:
        run(engine, request_for(paths, repo, make_meeting()))
    assert e.value.reason == RC.NO_NETWORK and "something unexpected happened" in e.value.detail


def test_configured_exit_codes_are_used(fake, paths, repo, make_meeting, monkeypatch):
    settings, folder = fake
    settings.engine.remote.no_gpu_exit_codes = [5]
    settings.engine.remote.timeout_exit_codes = [75]
    for mode, reason in (("other", RC.NO_GPU), ("no_gpu", RC.REMOTE_TIMEOUT)):
        monkeypatch.setenv("FAKE_GPU_MODE", mode)
        with pytest.raises(EngineError) as e:
            run(engine_for(settings, paths), request_for(paths, repo, make_meeting()))
        assert e.value.reason == reason


def test_program_that_does_not_exist_is_cmd_missing(fake, paths, repo, make_meeting):
    settings, _ = fake
    settings.engine.remote.command = "no-such-program-xyz --max {minutes} {inputs} --out {out} {job}"
    with pytest.raises(EngineError) as e:
        run(engine_for(settings, paths), request_for(paths, repo, make_meeting()))
    assert e.value.reason == RC.CMD_MISSING and "no-such-program-xyz" in e.value.detail


def test_judge_reads_a_wsl_without_linux_as_cmd_missing(fake, paths):
    settings, _ = fake
    job_dir = paths.job_dir(9)
    job_dir.mkdir(parents=True)
    with pytest.raises(EngineError) as e:
        engine_for(settings, paths).judge(1, job_dir, ["Windows Subsystem for Linux has no installed distributions."], False)
    assert e.value.reason == RC.CMD_MISSING


def test_waiting_behind_another_job_is_reported_as_remote_busy(fake, paths, repo, make_meeting, monkeypatch):
    settings, _ = fake
    monkeypatch.setenv("FAKE_GPU_MODE", "busy")
    result, progress = run(engine_for(settings, paths), request_for(paths, repo, make_meeting()))
    assert Progress(T.JobStage.WAITING_GPU, None, "remote_busy") in progress and len(result.segments) == 3


def test_own_time_limit_ends_the_command_and_gives_remote_timeout(fake, paths, repo, make_meeting, monkeypatch):
    settings, folder = fake
    monkeypatch.setenv("FAKE_GPU_MODE", "hang")
    engine = engine_for(settings, paths)
    engine.limit_seconds = 0.5
    t = time.monotonic()
    with pytest.raises(EngineError) as e:
        run(engine, request_for(paths, repo, make_meeting()))
    assert e.value.reason == RC.REMOTE_TIMEOUT and time.monotonic() - t < 20
    assert (folder / "gpu_switched_off").exists()  # it was ended through the cancel command, so the tool could clean up


def test_cancel_runs_the_cancel_command_and_lets_the_tool_switch_off(fake, paths, repo, make_meeting, monkeypatch):
    settings, folder = fake
    monkeypatch.setenv("FAKE_GPU_MODE", "hang")
    engine = engine_for(settings, paths)
    flag = threading.Event()
    threading.Timer(0.7, flag.set).start()
    t = time.monotonic()
    with pytest.raises(EngineError) as e:
        run(engine, request_for(paths, repo, make_meeting()), flag.is_set)
    assert e.value.reason == RC.CANCELLED and time.monotonic() - t < 20
    assert (folder / "cancel_command_ran").read_text() == "-INT" and (folder / "gpu_switched_off").exists()


def test_cancel_without_a_cancel_command_still_ends_the_process(fake, paths, repo, make_meeting, monkeypatch):
    import psutil

    settings, folder = fake
    settings.engine.remote.cancel_command = ""
    monkeypatch.setenv("FAKE_GPU_MODE", "hang")
    engine = engine_for(settings, paths)
    engine.stop_grace_s = 1.0
    flag = threading.Event()
    threading.Timer(0.5, flag.set).start()
    with pytest.raises(EngineError) as e:
        run(engine, request_for(paths, repo, make_meeting()), flag.is_set)
    assert e.value.reason == RC.CANCELLED
    time.sleep(0.3)
    left = [p for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] and any("fake_gpu_job.py" in c for c in p.info["cmdline"])
            and any(str(folder.as_posix()) in c for c in p.info["cmdline"])]
    assert left == []


# ----------------------------------------------------------------------------- self test (CFG-4)


def test_self_test_uses_the_bundled_sample_and_maps_failures(fake, paths, monkeypatch):
    from meetmerge.transcription.sample import sample_path

    settings, folder = fake
    engine = engine_for(settings, paths)
    seen = []
    result = engine.self_test(sample_path(), paths.jobs_dir / "test_x", seen.append)
    assert result.ok and result.code == "remote_ok" and [s.code for s in result.steps] == ["send", "run", "get"] and result.seconds > 0
    rec = fake_gpu.read_record(folder)
    assert bytes.fromhex(rec["uploaded"]["system.flac"]) == sample_path().read_bytes() and "mic.flac" not in rec["uploaded"]
    for mode, code in (("no_gpu", "remote_no_gpu"), ("timeout124", "remote_timeout"), ("bad_result", "remote_bad_result"),
                       ("exit127", "remote_no_cmd"), ("other", "remote_other"), ("busy", "remote_busy")):
        monkeypatch.setenv("FAKE_GPU_MODE", mode)
        monkeypatch.setenv("FAKE_GPU_BUSY_SECONDS", "30")
        r = engine.self_test(sample_path(), paths.jobs_dir / "test_x", lambda p: None)
        assert (r.ok, r.code) == (False, code), r
        assert r.detail
    settings.engine.remote.command = "wsl-that-is-not-installed {inputs} --out {out} {job}"
    assert engine_for(settings, paths).self_test(sample_path(), paths.jobs_dir / "test_x", lambda p: None).code == "remote_no_cmd"


# ----------------------------------------------------------------------------- end to end through the queue and a real worker process


def test_queue_worker_process_remote_engine_end_to_end(fake, paths, repo, store, clock, make_meeting, monkeypatch):
    """Queue -> real worker process -> RemoteJobEngine -> fake tool -> uploaded job.py -> transcript in the database.
    Then a private meeting with the same settings: nothing is 'uploaded' and the remote tool is never started."""
    settings, folder = fake
    queue = JobQueue(paths, repo, store, clock=clock)
    try:
        mid = make_meeting("Quarterly numbers")
        job = queue.enqueue(mid)
        assert job.engine == "remote"
        run_queue_until(queue, lambda: repo.get_job(job.id).state == T.JobState.DONE, timeout_s=90)
        row = repo.get_meeting(mid).row
        assert (row.status, row.engine_used, row.model_used) == (T.MeetingStatus.READY, "remote", "large-v3")
        assert [(s.speaker_name, s.text) for s in repo.get_segments(mid)] == [("Speaker 1", "Hello there."), ("Alex Secretname", "Yes."), ("Speaker 2", "Hi Anna.")]
        rec = fake_gpu.read_record(folder)
        assert rec["cwd_files"] == ["job.py", "mic.flac", "params.json", "system.flac"]  # the worker's own files are elsewhere
        assert not paths.job_dir(job.id).exists() and not worker.control_dir(paths, job.id).exists()

        (folder / "record.json").unlink()
        private = make_meeting("Private talk", private=True)
        assert registry.get_engine("local", settings, paths).is_remote is False
        monkeypatch.setenv("HF_HUB_OFFLINE", "1")  # the local model is not there: the job must fail locally, not go remote
        pjob = queue.enqueue(private)
        assert pjob.engine == "local" and pjob.engine_plan == ("local",)
        run_queue_until(queue, lambda: repo.get_job(pjob.id).state in (T.JobState.RETRY_WAIT, T.JobState.FAILED, T.JobState.DONE), timeout_s=120)
        j = repo.get_job(pjob.id)
        assert j.engine == "local" and j.reason == RC.LOCAL_DOWNLOAD and j.state == T.JobState.RETRY_WAIT
        assert not (folder / "record.json").exists()  # the remote tool never ran for the private meeting
    finally:
        queue.shutdown(timeout_s=2)


def test_remote_failure_through_the_worker_process_keeps_reason_and_detail(fake, paths, repo, store, clock, make_meeting, monkeypatch):
    settings, folder = fake
    monkeypatch.setenv("FAKE_GPU_MODE", "no_gpu")
    queue = JobQueue(paths, repo, store, clock=clock)
    try:
        mid = make_meeting()
        before = audio_fingerprint(paths, repo, mid)
        job = queue.enqueue(mid)
        run_queue_until(queue, lambda: repo.get_job(job.id).state == T.JobState.RETRY_WAIT, timeout_s=90)
        j = repo.get_job(job.id)
        assert (j.reason, j.attempt, j.next_attempt_at) == (RC.NO_GPU, 1, "2026-12-25T08:30:00Z") and "could not get a L4" in j.reason_detail
        assert audio_fingerprint(paths, repo, mid) == before
        assert sorted(p.name for p in paths.job_dir(job.id).iterdir()) == ["job.py", "params.json"]  # no audio copy stays behind
    finally:
        queue.shutdown(timeout_s=2)


def test_large_audio_travels_in_parts_and_is_joined_without_a_change(tmp_path):
    import numpy as np
    import soundfile as sf

    from meetmerge.contracts.engines import EngineError
    from meetmerge.transcription import job_script
    from meetmerge.transcription.remote_engine import split_file

    original = tmp_path / "original.flac"
    sf.write(str(original), np.random.default_rng(1).integers(-3000, 3000, 80000, dtype=np.int16), 16000, subtype="PCM_16")
    data = original.read_bytes()
    system = tmp_path / "job" / "system.flac"
    system.parent.mkdir()
    system.write_bytes(data)
    names = split_file(system, 10_000)
    assert len(names) == -(-len(data) // 10_000) > 9 and not system.exists()
    assert max((system.parent / n).stat().st_size for n in names) <= 10_000
    for name in ("job.py", "params.json"):
        (system.parent / name).write_text("x")
    check_job_folder(system.parent)  # parts are allowed files
    (system.parent / "system.flac.part001of002.txt").write_text("x")
    with pytest.raises(EngineError):
        check_job_folder(system.parent)
    (system.parent / "system.flac.part001of002.txt").unlink()

    lost = (system.parent / names[3]).read_bytes()
    (system.parent / names[3]).unlink()
    with pytest.raises(job_script.JobError, match="parts arrived"):
        job_script.load_audio(str(system))
    (system.parent / names[3]).write_bytes(lost)
    assert len(job_script.load_audio(str(system))) == 80000
    assert system.read_bytes() == data
    RemoteJobEngine._remove_audio_copies(system.parent)
    assert sorted(p.name for p in system.parent.iterdir()) == ["job.py", "params.json"]


def test_small_audio_is_sent_as_one_file(tmp_path):
    from meetmerge.transcription.remote_engine import split_file

    f = tmp_path / "mic.flac"
    f.write_bytes(b"x" * 100)
    assert split_file(f) == ["mic.flac"] and f.exists()
