"""RemoteJobEngine: transcription as a job on a remote GPU machine (TR-4, ARCHITECTURE section 9). OWNER: B.

Runs inside the worker process. It
  1. builds the job folder with EXACTLY these files: job.py, params.json, system.flac, mic.flac
     (copies; the meeting's own audio is only read),
  2. fills the command template from Settings and runs it without a shell, the job folder as working directory,
  3. follows the output for progress lines, and
  4. judges the outcome from the exit code and the files that came back (table 9.4).

A meeting too long for one job goes as several jobs, each with a job folder of its own (section 9.5, long_meetings.py).

Nothing else is put into the folder before the command runs: no secret, no token, no title, no user name,
no path of this PC (TR-7). `check_job_folder` enforces the file list right before the command starts.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import queue as queue_mod
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from ..contracts.engines import (
    JOB_MIC_NAME,
    JOB_OUT_DIR,
    JOB_PARAMS_NAME,
    JOB_PROGRESS_PREFIX,
    JOB_RESULT_NAME,
    JOB_SCRIPT_NAME,
    JOB_STATUS_NAME,
    JOB_SYSTEM_NAME,
    CancelCheck,
    EngineError,
    Progress,
    ProgressCallback,
    TranscriptionRequest,
    result_from_json,
)
from ..contracts.paths import AppPaths
from ..contracts.settings import ENGINE_REMOTE, REMOTE_REQUIRED_PLACEHOLDERS, Settings
from ..contracts.types import JobStage, ReasonCode, TestResult, TestStep, TranscriptResult
from . import job_script, long_meetings
from .local_engine import build_params

log = logging.getLogger(__name__)

ALLOWED_JOB_FILES = frozenset({JOB_SCRIPT_NAME, JOB_PARAMS_NAME, JOB_SYSTEM_NAME, JOB_MIC_NAME})
# The Colab tool sends each file in one request and gives it about 30 seconds in total. An hour of audio does not
# fit into that on a home connection, so larger files travel in parts; the job script joins them again. Lossless.
UPLOAD_PART_BYTES = 3_000_000
_PART_NAME = re.compile(r"^(system|mic)\.flac\.part(\d{3})of(\d{3})$")
BUSY_TEXT = "another gpu job is running"  # gpu-job prints this while it waits for its turn
RESULTS_LOST_TEXT = "could not bring the results back"
_UPLOAD_PROBLEM = re.compile(r"upload.*(error|fail|could not|unable|refused)|(error|fail|could not|unable).*upload", re.IGNORECASE)
_STAGES = {
    "preparing": JobStage.TRANSCRIBING,  # the job script is loading its model on the remote machine
    "transcribing": JobStage.TRANSCRIBING,
    "diarizing": JobStage.DIARIZING,
    "done": JobStage.DOWNLOADING,
}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def default_network_check() -> bool:
    """True when a host name can be resolved (a quick sign that there is a network at all)."""
    result: list[bool] = []

    def probe() -> None:
        try:
            socket.getaddrinfo("www.google.com", 443)
            result.append(True)
        except OSError:
            result.append(False)

    t = threading.Thread(target=probe, daemon=True)
    t.start()
    t.join(5.0)
    return bool(result and result[0])


def build_command(template: str, *, inputs: list[str], pip_packages: list[str], input_flag: str, pip_flag: str,
                  minutes: int, gpu: str, model: str) -> list[str]:
    """Fill the command template (section 9.2) and return the argument list. No shell is involved."""
    missing = [ph for ph in REMOTE_REQUIRED_PLACEHOLDERS if ph not in template]
    if missing:
        raise EngineError(ReasonCode.CMD_MISSING, "the remote command must contain " + ", ".join(missing))
    try:
        tokens = shlex.split(template, posix=True)
    except ValueError as e:
        raise EngineError(ReasonCode.CMD_MISSING, f"the remote command cannot be read: {e}") from None
    if not tokens:
        raise EngineError(ReasonCode.CMD_MISSING, "the remote command is empty")
    simple = {"{job}": JOB_SCRIPT_NAME, "{out}": JOB_OUT_DIR, "{minutes}": str(int(minutes)), "{gpu}": gpu, "{model}": model}
    args: list[str] = []
    for tok in tokens:
        if tok == "{inputs}":
            for name in inputs:
                args += [input_flag, name]
        elif tok == "{pips}":
            for pkg in pip_packages:
                args += [pip_flag, pkg]
        else:
            for ph, value in simple.items():
                tok = tok.replace(ph, value)
            args.append(tok)
    return args


def check_job_folder(job_dir: Path) -> None:
    """Refuse to start the command if the job folder holds anything except the allowed files."""
    names = {p.name for p in job_dir.iterdir()}
    names = {n.split(".part")[0] if _PART_NAME.match(n) else n for n in names}
    extra = names - ALLOWED_JOB_FILES
    if extra:
        raise EngineError(ReasonCode.REMOTE_ERROR, "unexpected file in the job folder: " + ", ".join(sorted(extra)))
    if JOB_SCRIPT_NAME not in names or JOB_PARAMS_NAME not in names:
        raise EngineError(ReasonCode.REMOTE_ERROR, "the job folder is not complete")
    if JOB_SYSTEM_NAME not in names and JOB_MIC_NAME not in names:
        raise EngineError(ReasonCode.AUDIO_MISSING, "the meeting has no audio to transcribe")


def _copy_as_flac(src: Path, dst: Path) -> None:
    """Put a copy of one stream into the job folder as FLAC. The source is opened read-only."""
    if src.suffix.lower() == ".flac":
        shutil.copyfile(src, dst)
        return
    import soundfile as sf

    data, rate = sf.read(str(src), dtype="int16", always_2d=True)
    with open(dst, "wb") as f:
        sf.write(f, data, rate, format="FLAC", subtype="PCM_16")


def split_file(path: Path, part_bytes: int | None = None) -> list[str]:
    """Replace a large file by `<name>.part001of009` ... Returns the names to upload (just the file when it is small)."""
    size = part_bytes or UPLOAD_PART_BYTES
    total = -(-path.stat().st_size // size)
    if total <= 1:
        return [path.name]
    if total > 999:
        raise EngineError(ReasonCode.UPLOAD_FAIL, "the audio is too large to send")
    names = []
    with open(path, "rb") as f:
        for i in range(total):
            name = f"{path.name}.part{i + 1:03d}of{total:03d}"
            (path.parent / name).write_bytes(f.read(size))
            names.append(name)
    path.unlink()
    return names


def _tail(lines: list[str], n: int = 20) -> str:
    return "\n".join(lines[-n:])[:3000]


class RemoteJobEngine:
    id = ENGINE_REMOTE
    is_remote = True

    def __init__(self, settings: Settings, paths: AppPaths) -> None:
        self._settings = settings
        self._paths = paths
        self.network_check: Callable[[], bool] = default_network_check
        self.stop_grace_s = 30.0  # how long a cancelled command gets to switch its GPU off
        self.limit_seconds: float | None = None  # None = (max_minutes + extra_wait_minutes) * 60
        self.part_ms: int | None = None  # None = from the settings (part_minutes, max_minutes)
        self.fail_if_busy = False  # self-test: do not wait behind another job

    def model_name(self) -> str:
        return self._settings.engine.remote.model

    # ---------------------------------------------------------------- the job folder

    def prepare_job_folder(self, request: TranscriptionRequest, *, speaker_profiles: bool = False) -> list[str]:
        """Fill `request.work_dir` with job.py, params.json and the audio copies. Returns the input file names."""
        rem = self._settings.engine.remote
        job_dir = Path(request.work_dir)
        if job_dir.exists():
            for child in job_dir.iterdir():  # leftovers of an earlier try
                shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
        job_dir.mkdir(parents=True, exist_ok=True)

        inputs = [JOB_PARAMS_NAME]
        system_file = mic_file = None
        for src, name in ((request.system_audio, JOB_SYSTEM_NAME), (request.mic_audio, JOB_MIC_NAME)):
            if src is None:
                continue
            src = Path(src)
            if not src.is_file():
                raise EngineError(ReasonCode.AUDIO_MISSING, f"{src.name} was not found")
            try:
                _copy_as_flac(src, job_dir / name)
            except Exception as e:
                raise EngineError(ReasonCode.AUDIO_MISSING, f"{src.name} could not be read: {e}") from e
            inputs += split_file(job_dir / name)
            if name == JOB_SYSTEM_NAME:
                system_file = name
            else:
                mic_file = name
        if system_file is None and mic_file is None:
            raise EngineError(ReasonCode.AUDIO_MISSING, "the meeting has no audio to transcribe")

        params = build_params(
            request, self._settings, engine_id=self.id, device="cuda", compute_type=rem.compute_type, cpu_threads=0,
            system_file=system_file, mic_file=mic_file,
        )
        params = dataclasses.replace(params, speaker_profiles=speaker_profiles)
        (job_dir / JOB_PARAMS_NAME).write_text(json.dumps(dataclasses.asdict(params), ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        shutil.copyfile(Path(job_script.__file__), job_dir / JOB_SCRIPT_NAME)
        check_job_folder(job_dir)
        return inputs

    def command_args(self, inputs: list[str], model: str) -> list[str]:
        rem = self._settings.engine.remote
        return build_command(
            rem.command, inputs=inputs, pip_packages=list(rem.pip_packages), input_flag=rem.input_flag, pip_flag=rem.pip_flag,
            minutes=rem.max_minutes, gpu=rem.gpu, model=model,
        )

    # ---------------------------------------------------------------- running the command

    def _stop_command(self, proc: subprocess.Popen) -> None:
        """End the remote command so that it can switch its GPU off (section 8.5)."""
        if proc.poll() is not None:
            return
        cancel = self._settings.engine.remote.cancel_command.strip()
        if cancel:
            try:
                subprocess.run(shlex.split(cancel, posix=True), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=20, creationflags=_NO_WINDOW)
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                log.warning("remote cancel command failed: %s", e)
        elif sys.platform == "win32":
            try:
                import signal

                proc.send_signal(signal.CTRL_BREAK_EVENT)
            except (OSError, ValueError):
                pass
        else:
            proc.terminate()
        try:
            proc.wait(timeout=self.stop_grace_s)
        except subprocess.TimeoutExpired:
            log.warning("remote command did not end by itself; ending it")
            _kill_tree(proc)

    def transcribe(self, request: TranscriptionRequest, on_progress: ProgressCallback, is_cancelled: CancelCheck) -> TranscriptResult:
        rem = self._settings.engine.remote
        part_ms = self.part_ms or long_meetings.part_length_ms(rem.max_minutes, rem.part_minutes)
        sources = [Path(p) for p in (request.system_audio, request.mic_audio) if p is not None]
        parts = [(0, 0)]
        if all(p.is_file() for p in sources) and sources:  # a missing file is reported by prepare_job_folder
            try:
                parts = long_meetings.plan_parts(sources, part_ms)
            except Exception as e:
                raise EngineError(ReasonCode.AUDIO_MISSING, f"the audio could not be read: {e}") from e
        if len(parts) == 1:
            return self._transcribe_one(request, on_progress, is_cancelled)
        return self._transcribe_parts(request, parts, on_progress, is_cancelled)

    def _transcribe_parts(self, request: TranscriptionRequest, parts: list[tuple[int, int]], on_progress: ProgressCallback,
                          is_cancelled: CancelCheck) -> TranscriptResult:
        """One job per part, one after the other. Finished parts are kept in the work folder until the queue removes it
        with the job, so a new try continues where the last one stopped."""
        work = Path(request.work_dir)
        work.mkdir(parents=True, exist_ok=True)
        count = len(parts)
        base = self._parts_key(request)
        results: list[TranscriptResult] = []
        reached = [0.0]  # the progress never goes back
        for i, (start, end) in enumerate(parts):
            key = f"{base}:{i}:{start}:{end}"
            done = long_meetings.load_part(work, i, key)
            if done is None:
                if is_cancelled():
                    raise EngineError(ReasonCode.CANCELLED)

                def step(p: Progress, i: int = i) -> None:
                    reached[0] = max(reached[0], (i + (p.fraction or 0.0)) / count)
                    on_progress(dataclasses.replace(p, fraction=reached[0]))

                log.info("remote job %s: part %d of %d (%d to %d s)", request.job_id, i + 1, count, start // 1000, end // 1000)
                done = self._transcribe_slice(request, i, start, end, i == count - 1, step, is_cancelled)
                long_meetings.save_part(work, i, key, done)
            results.append(done)
        return long_meetings.merge_results(
            results, [start for start, _end in parts], duration_ms=request.duration_ms,
            min_similarity=1.0 - float(self._settings.diarization.cluster_threshold), max_speakers=request.max_speakers,
        )

    def _parts_key(self, request: TranscriptionRequest) -> str:
        """Changes when a kept part must not be used again: other audio, model, language or speaker settings."""
        rem = self._settings.engine.remote
        params = build_params(request, self._settings, engine_id=self.id, device="cuda", compute_type=rem.compute_type, cpu_threads=0,
                              system_file=None, mic_file=None)
        files = [(p.stat().st_size, p.stat().st_mtime_ns) if p is not None else None
                 for p in (request.system_audio and Path(request.system_audio), request.mic_audio and Path(request.mic_audio))]
        return hashlib.sha256(json.dumps([dataclasses.asdict(params), files]).encode()).hexdigest()

    def _transcribe_slice(self, request: TranscriptionRequest, index: int, start: int, end: int, last: bool, on_progress: ProgressCallback,
                          is_cancelled: CancelCheck) -> TranscriptResult:
        work = Path(request.work_dir)
        cut = work / "cut"
        folder = long_meetings.part_dir(work, index)
        shutil.rmtree(cut, ignore_errors=True)
        cut.mkdir(parents=True)
        try:
            files: dict[str, Path | None] = {}
            for src, name in ((request.system_audio, JOB_SYSTEM_NAME), (request.mic_audio, JOB_MIC_NAME)):
                try:
                    wrote = src is not None and long_meetings.write_slice(Path(src), cut / name, start, end, last=last)
                except Exception as e:
                    raise EngineError(ReasonCode.AUDIO_MISSING, f"{Path(src).name if src else name} could not be cut: {e}") from e
                files[name] = cut / name if wrote else None
            # max_speakers counts for the whole meeting, so it is applied when the parts are joined.
            piece = dataclasses.replace(request, system_audio=files[JOB_SYSTEM_NAME], mic_audio=files[JOB_MIC_NAME], duration_ms=end - start,
                                        work_dir=folder, max_speakers=0)
            return self._transcribe_one(piece, on_progress, is_cancelled, speaker_profiles=bool(request.diarize))
        finally:
            shutil.rmtree(cut, ignore_errors=True)
            shutil.rmtree(folder, ignore_errors=True)

    def _transcribe_one(self, request: TranscriptionRequest, on_progress: ProgressCallback, is_cancelled: CancelCheck, *,
                        speaker_profiles: bool = False) -> TranscriptResult:
        job_dir = Path(request.work_dir)
        on_progress(Progress(JobStage.PREPARING, None, "copying audio into the job folder"))
        inputs = self.prepare_job_folder(request, speaker_profiles=speaker_profiles)
        args = self.command_args(inputs, request.model)
        if is_cancelled():
            self._remove_audio_copies(job_dir)
            raise EngineError(ReasonCode.CANCELLED)
        check_job_folder(job_dir)
        log.info("remote job %s: starting command %s (%d inputs)", request.job_id, args[0], len(inputs))
        try:
            return self._run(args, job_dir, on_progress, is_cancelled)
        finally:
            self._remove_audio_copies(job_dir)  # no second copy of a meeting's audio stays behind

    @staticmethod
    def _remove_audio_copies(job_dir: Path) -> None:
        parts = [p.name for p in job_dir.iterdir() if _PART_NAME.match(p.name)] if job_dir.is_dir() else []
        for name in (JOB_SYSTEM_NAME, JOB_MIC_NAME, *parts):
            try:
                (job_dir / name).unlink(missing_ok=True)
            except OSError:
                pass

    def _run(self, args: list[str], job_dir: Path, on_progress: ProgressCallback, is_cancelled: CancelCheck) -> TranscriptResult:
        rem = self._settings.engine.remote
        try:
            proc = subprocess.Popen(
                args, cwd=str(job_dir), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=_NO_WINDOW | _NEW_GROUP,
            )
        except (FileNotFoundError, NotADirectoryError, PermissionError) as e:
            raise EngineError(ReasonCode.CMD_MISSING, f"{args[0]}: {e.strerror or e}") from None
        except OSError as e:
            raise EngineError(ReasonCode.CMD_MISSING, f"{args[0]}: {e}") from None

        lines_q: queue_mod.Queue[str | None] = queue_mod.Queue()

        def reader() -> None:
            assert proc.stdout is not None
            for raw in iter(proc.stdout.readline, b""):
                lines_q.put(raw.decode("utf-8", errors="replace").replace("\x00", "").rstrip("\r\n"))
            lines_q.put(None)

        threading.Thread(target=reader, daemon=True).start()
        on_progress(Progress(JobStage.WAITING_GPU))
        limit = self.limit_seconds if self.limit_seconds is not None else (rem.max_minutes + rem.extra_wait_minutes) * 60.0
        deadline = time.monotonic() + limit
        output: list[str] = []
        saw_job_line = False
        eof = False
        while not eof:
            try:
                line = lines_q.get(timeout=0.25)
            except queue_mod.Empty:
                line = ""
            if line is None:
                eof = True
            elif line:
                if line.startswith(JOB_PROGRESS_PREFIX):
                    saw_job_line = True
                    self._progress_line(line[len(JOB_PROGRESS_PREFIX):], on_progress)
                else:
                    output.append(line)
                    del output[:-200]
                    if BUSY_TEXT in line.lower():
                        if self.fail_if_busy:
                            self._stop_command(proc)
                            raise EngineError(ReasonCode.REMOTE_BUSY, line.strip())
                        on_progress(Progress(JobStage.WAITING_GPU, None, ReasonCode.REMOTE_BUSY.value))
            if is_cancelled():
                self._stop_command(proc)
                raise EngineError(ReasonCode.CANCELLED)
            if time.monotonic() > deadline:
                self._stop_command(proc)
                raise EngineError(ReasonCode.REMOTE_TIMEOUT, f"the command did not finish within {int(limit // 60)} minutes")
        code = proc.wait()
        log.info("remote command ended with exit code %s", code)
        return self.judge(code, job_dir, output, saw_job_line)

    @staticmethod
    def _progress_line(text: str, on_progress: ProgressCallback) -> None:
        try:
            obj = json.loads(text)
            stage = _STAGES.get(str(obj.get("stage")))
            if stage is None:
                return
            fraction = obj.get("fraction")
            fraction = None if fraction is None or stage == JobStage.DOWNLOADING else max(0.0, min(1.0, float(fraction)))
        except (ValueError, TypeError, AttributeError):
            return
        on_progress(Progress(stage, fraction))

    # ---------------------------------------------------------------- judging the outcome (table 9.4)

    def judge(self, exit_code: int, job_dir: Path, output: list[str], saw_job_line: bool) -> TranscriptResult:
        rem = self._settings.engine.remote
        text = "\n".join(output).lower()
        no_linux = exit_code != 0 and not saw_job_line and ("no installed distributions" in text or "wsl_e_" in text)
        if exit_code in (126, 127) or no_linux:  # the shell could not find or start the program
            raise EngineError(ReasonCode.CMD_MISSING, _tail(output, 5) or f"exit code {exit_code}")
        if exit_code in rem.no_gpu_exit_codes:
            raise EngineError(ReasonCode.NO_GPU, _tail(output, 3))
        if exit_code in rem.timeout_exit_codes:
            raise EngineError(ReasonCode.REMOTE_TIMEOUT, _tail(output, 3) or f"the job was stopped after {rem.max_minutes} minutes")
        out_dir = job_dir / JOB_OUT_DIR
        if exit_code == 0:
            try:
                return result_from_json((out_dir / JOB_RESULT_NAME).read_text(encoding="utf-8"))
            except FileNotFoundError:
                raise EngineError(ReasonCode.BAD_RESULT, f"{JOB_OUT_DIR}/{JOB_RESULT_NAME} did not come back") from None
            except (OSError, ValueError) as e:
                raise EngineError(ReasonCode.BAD_RESULT, str(e)) from None
        try:
            status = json.loads((out_dir / JOB_STATUS_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = None
        if isinstance(status, dict) and status.get("ok") is False:
            detail = f"{status.get('error_code') or 'error'}: {status.get('error') or ''}".strip()
            raise EngineError(ReasonCode.REMOTE_ERROR, detail[:1000])
        if RESULTS_LOST_TEXT in text or (not saw_job_line and any(_UPLOAD_PROBLEM.search(ln) for ln in output)):
            raise EngineError(ReasonCode.UPLOAD_FAIL, _tail(output, 5))
        if not self.network_check():
            raise EngineError(ReasonCode.NO_NETWORK, _tail(output, 5))
        raise EngineError(ReasonCode.REMOTE_ERROR, f"exit code {exit_code}\n{_tail(output, 20)}".strip())

    # ---------------------------------------------------------------- self test (CFG-4)

    def self_test(self, sample_audio: Path, work_dir: Path, on_progress: ProgressCallback) -> TestResult:
        """Run the real command with the bundled sample (never a user's meeting)."""
        import soundfile as sf

        info = sf.info(str(sample_audio))
        request = TranscriptionRequest(
            job_id=0, meeting_uid="self-test", system_audio=Path(sample_audio), mic_audio=None,
            duration_ms=int(info.frames * 1000 / info.samplerate), work_dir=Path(work_dir), models_dir=self._paths.models_dir,
            model=self.model_name(), language=self._settings.transcription.language, diarize=self._settings.transcription.diarization,
            max_speakers=self._settings.transcription.max_speakers, vocabulary=(),
        )
        done: list[str] = []

        def step(progress: Progress) -> None:
            code = {JobStage.PREPARING: "send", JobStage.UPLOADING: "send", JobStage.WAITING_GPU: "send",
                    JobStage.TRANSCRIBING: "run", JobStage.DIARIZING: "run", JobStage.DOWNLOADING: "get"}.get(progress.stage)
            if code and code not in done:
                done.append(code)
            on_progress(progress)

        started = time.monotonic()
        self.fail_if_busy = True
        try:
            result = self.transcribe(request, step, lambda: False)
        except EngineError as e:
            seconds = time.monotonic() - started
            program = ""
            try:
                program = shlex.split(self._settings.engine.remote.command)[0]
            except (ValueError, IndexError):
                pass
            code = {
                ReasonCode.CMD_MISSING: "remote_no_wsl" if program.lower() in ("wsl", "wsl.exe") and "gpu-job" not in e.detail else "remote_no_cmd",
                ReasonCode.NO_GPU: "remote_no_gpu",
                ReasonCode.REMOTE_BUSY: "remote_busy",
                ReasonCode.REMOTE_TIMEOUT: "remote_timeout",
                ReasonCode.BAD_RESULT: "remote_bad_result",
            }.get(e.reason, "remote_other")
            steps = tuple(TestStep(c, True) for c in done[:-1]) + ((TestStep(done[-1], False, e.detail),) if done else ())
            return TestResult(False, code, f"{e.reason.value}: {e.detail}".strip(": "), steps, seconds)
        finally:
            self.fail_if_busy = False
        seconds = time.monotonic() - started
        steps = tuple(TestStep(c, True) for c in ("send", "run", "get"))
        detail = json.dumps({
            "model": result.model, "seconds": round(seconds, 1), "job_seconds": result.stats.get("seconds"),
            "gpu": result.stats.get("gpu", ""), "segments": len(result.segments), "diarized": result.diarized,
            "diarization_error": result.stats.get("diarization_error", ""),
        })
        if not result.segments:
            return TestResult(False, "remote_bad_result", "The job ran but found no speech in the sample. " + detail, steps, seconds)
        return TestResult(True, "remote_ok", detail, steps, seconds)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
    except Exception:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
