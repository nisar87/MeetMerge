"""RecorderProcess: the recorder in its own process (ARCHITECTURE 3 and 5.8, Q-1).

A frozen or crashed window must not stop a recording, so the app talks to a child process that does
nothing but audio. The two sides exchange small pickled tuples over one duplex pipe:

    child -> app     ("hello", pid)            once, first
    app   -> child   ("cmd", id, name, args)
    child -> app     ("reply", id, "ok", value) | ("reply", id, "error", code, message) | ("event", RecorderEvent)

Commands: start, pause, resume, stop, preview, stop_preview, devices, tone, close.

* If the pipe closes (the app died), the child stops any recording cleanly and exits; the next app start
  finds the complete recording through `recover_folder`.
* If the child dies, RecorderProcess sends RecorderProblem(PROCESS_DIED, fatal=True), runs `recover_folder`
  on the open meeting and sends RecordingStopped with the recovered result. The next call starts a new child.

The child is started with `python -m meetmerge.audio <pipe>` (subprocess + a named pipe from
`multiprocessing.connection`), not with `multiprocessing.Process`: a spawned multiprocessing child imports
the parent's main module again, which would start a second app if that module has no `__main__` guard.
"""
from __future__ import annotations

import atexit
import itertools
import logging
import os
import secrets
import subprocess
import sys
import threading
import weakref
from multiprocessing.connection import Client, Connection, Listener
from pathlib import Path

from ..contracts.recorder import (
    DeviceList,
    RecorderError,
    RecorderErrorCode,
    RecorderEvent,
    RecorderListener,
    RecorderProblem,
    RecorderState,
    RecordingResult,
    RecordingStopped,
    StartRequest,
    StateChanged,
    Unsubscribe,
)
from .recovery import recover_folder

log = logging.getLogger(__name__)

ENV_PIPE_KEY = "MEETMERGE_PIPE_KEY"
ENV_FAKE_AUDIO = "MEETMERGE_FAKE_AUDIO"  # '1': tone generators instead of devices (tests, demos)
_SPAWN_TIMEOUT = 30.0
_TIMEOUTS = {"start": 30.0, "stop": 30.0, "close": 20.0}
_DEFAULT_TIMEOUT = 15.0


def new_in_process_recorder():
    """The recorder that runs inside this process (also used by the child)."""
    from .recorder import Recorder

    if os.environ.get(ENV_FAKE_AUDIO, "").strip() not in ("", "0"):
        from .testing import FakeBackend

        return Recorder(backend=FakeBackend.realtime())
    return Recorder()


# =========================================================================== app side


class _Pending:
    __slots__ = ("event", "ok", "value")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.ok = False
        self.value = None


class _Child:
    def __init__(self, proc: subprocess.Popen, conn: Connection, real_pid: int) -> None:
        self.proc = proc  # in a virtual environment this is only the small launcher of python.exe
        self.real_pid = real_pid  # the Python process that records (what manifest.json calls 'pid')
        self.conn = conn
        self.send_lock = threading.Lock()
        self.closing = False
        self.gone = threading.Event()
        self.listener: threading.Thread | None = None

    def kill(self) -> None:
        """End the recorder process at once (it did not answer). Recovery then saves the open meeting."""
        if self.real_pid and self.real_pid != self.proc.pid:
            try:
                import psutil

                real = psutil.Process(self.real_pid)
                if real.ppid() == self.proc.pid:  # still ours, not a reused pid
                    real.kill()
            except Exception:  # noqa: BLE001 - already gone
                pass
        try:
            self.proc.kill()
        except OSError:
            pass


def _close_at_exit(ref: "weakref.ref[RecorderProcess]") -> None:
    obj = ref()
    if obj is not None:
        obj.close()


class RecorderProcess:
    """contracts.recorder.RecorderControl, executed in a child process. Events are delivered on the
    thread that reads the pipe."""

    def __init__(self) -> None:
        self._lock = threading.RLock()  # child start/stop and the pending table
        self._child: _Child | None = None
        self._pending: dict[int, _Pending] = {}
        self._ids = itertools.count(1)
        self._state = RecorderState.IDLE
        self._listeners: list[RecorderListener] = []
        self._listeners_lock = threading.Lock()
        self._open: tuple[Path, str] | None = None  # (folder, uid) of the meeting being recorded
        self._death_result: RecordingResult | None = None
        self._closed = False
        atexit.register(_close_at_exit, weakref.ref(self))

    # ------------------------------------------------------------------ RecorderControl

    def state(self) -> RecorderState:
        return self._state

    def subscribe(self, listener: RecorderListener) -> Unsubscribe:
        with self._listeners_lock:
            self._listeners.append(listener)

        def unsubscribe() -> None:
            with self._listeners_lock:
                try:
                    self._listeners.remove(listener)
                except ValueError:
                    pass

        return unsubscribe

    def list_devices(self) -> DeviceList:
        return self._call("devices")

    def start(self, request: StartRequest) -> None:
        with self._lock:
            if self._open is not None:
                raise RecorderError(RecorderErrorCode.ALREADY_RECORDING, "a recording is in progress")
            self._open = (Path(request.folder), request.meeting_uid)
            self._death_result = None
        try:
            self._call("start", request)
        except RecorderError:
            # Nothing is being recorded. (If the child died, its recovery has already taken `_open`.)
            with self._lock:
                self._open = None
            raise

    def pause(self) -> None:
        self._call("pause")

    def resume(self) -> None:
        self._call("resume")

    def stop(self) -> RecordingResult:
        try:
            return self._call("stop")
        except RecorderError as e:
            if e.code is RecorderErrorCode.PROCESS_DIED and self._death_result is not None:
                return self._death_result  # the child died while stopping: this is what recovery saved
            raise

    def start_preview(self, system_device_id: str = "", mic_device_id: str = "") -> None:
        self._call("preview", system_device_id, mic_device_id)

    def stop_preview(self) -> None:
        if self._child is None:
            return
        self._call("stop_preview")

    def play_test_tone(self, device_id: str = "", seconds: float = 2.0) -> None:
        self._call("tone", device_id, seconds)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            child = self._child
        if child is None or child.gone.is_set():
            return
        try:
            self._send_and_wait(child, "close", (), _TIMEOUTS["close"])
        except RecorderError as e:
            log.warning("recorder process did not close cleanly: %s", e)
        child.closing = True
        try:
            child.proc.wait(5.0)
        except subprocess.TimeoutExpired:
            log.warning("recorder process still running after close; ending it")
            child.kill()
        try:
            child.conn.close()
        except OSError:
            pass
        if child.listener is not None and child.listener is not threading.current_thread():
            child.listener.join(5.0)

    # ------------------------------------------------------------------ plumbing

    def pid(self) -> int | None:
        """Process id of the running child (None when there is none). For tests and diagnostics."""
        child = self._child
        return child.real_pid if child is not None and not child.gone.is_set() else None

    def _emit(self, event: RecorderEvent) -> None:
        with self._listeners_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:  # noqa: BLE001
                log.exception("recorder listener failed on %s", type(event).__name__)

    def _ensure_child(self) -> _Child:
        with self._lock:
            if self._closed:
                raise RecorderError(RecorderErrorCode.INTERNAL, "the recorder is closed")
            child = self._child
            if child is not None and not child.gone.is_set():
                return child
            self._child = child = self._spawn()
            return child

    def _spawn(self) -> _Child:
        address = rf"\\.\pipe\meetmerge-{os.getpid()}-{secrets.token_hex(8)}"
        key = secrets.token_bytes(32)
        listener = Listener(address, family="AF_PIPE", authkey=key)
        env = dict(os.environ)
        env[ENV_PIPE_KEY] = key.hex()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "meetmerge.audio", address],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as e:
            listener.close()
            raise RecorderError(RecorderErrorCode.PROCESS_DIED, f"cannot start the recorder process: {e}") from e
        box: list = []

        def accept() -> None:
            try:
                box.append(listener.accept())
            except Exception as e:  # noqa: BLE001 - closed listener, failed authentication
                box.append(e)

        t = threading.Thread(target=accept, name="mr-recorder-accept", daemon=True)
        t.start()
        waited = 0.0
        while t.is_alive() and waited < _SPAWN_TIMEOUT and proc.poll() is None:
            t.join(0.1)
            waited += 0.1
        t.join(0.5)
        if not box or isinstance(box[0], Exception):
            try:
                proc.kill()
            except OSError:
                pass
            try:
                # unblock a still-waiting accept() by connecting once, then drop the listener
                if t.is_alive():
                    Client(address, family="AF_PIPE").close()
            except Exception:  # noqa: BLE001
                pass
            listener.close()
            why = box[0] if box else f"no connection after {waited:.0f} s (exit code {proc.poll()})"
            raise RecorderError(RecorderErrorCode.PROCESS_DIED, f"the recorder process did not start: {why}")
        listener.close()
        conn = box[0]
        real_pid = proc.pid
        try:
            if conn.poll(_SPAWN_TIMEOUT):
                hello = conn.recv()
                if isinstance(hello, tuple) and len(hello) == 2 and hello[0] == "hello":
                    real_pid = int(hello[1])
        except (EOFError, OSError) as e:
            try:
                proc.kill()
            except OSError:
                pass
            raise RecorderError(RecorderErrorCode.PROCESS_DIED, f"the recorder process ended while starting: {e}") from e
        child = _Child(proc, conn, real_pid)
        child.listener = threading.Thread(target=self._listen, args=(child,), name="mr-recorder-pipe", daemon=True)
        child.listener.start()
        log.info("recorder process started, pid %d", real_pid)
        return child

    def _call(self, name: str, *args):
        child = self._ensure_child()
        timeout = _TIMEOUTS.get(name, _DEFAULT_TIMEOUT)
        try:
            return self._send_and_wait(child, name, args, timeout)
        except TimeoutError:
            # A child that does not answer is as good as dead. End it: recovery saves the open meeting.
            log.error("recorder process did not answer %r within %.0f s; ending it", name, timeout)
            child.kill()
            child.gone.wait(15.0)
            raise RecorderError(RecorderErrorCode.PROCESS_DIED, f"the recorder process did not answer '{name}'") from None

    def _send_and_wait(self, child: _Child, name: str, args: tuple, timeout: float):
        pending = _Pending()
        with self._lock:
            call_id = next(self._ids)
            self._pending[call_id] = pending
        try:
            with child.send_lock:
                child.conn.send(("cmd", call_id, name, args))
        except (OSError, ValueError, EOFError) as e:
            with self._lock:
                self._pending.pop(call_id, None)
            child.gone.wait(15.0)  # let the listener finish its recovery before the caller goes on
            raise RecorderError(RecorderErrorCode.PROCESS_DIED, f"the recorder process is gone: {e}") from e
        if not pending.event.wait(timeout):
            with self._lock:
                self._pending.pop(call_id, None)
            raise TimeoutError(name)
        if pending.ok:
            return pending.value
        code, message = pending.value
        raise RecorderError(code, message)

    def _listen(self, child: _Child) -> None:
        conn = child.conn
        while True:
            try:
                msg = conn.recv()
            except (EOFError, OSError):
                break
            except Exception:  # noqa: BLE001 - an unpicklable or damaged message: skip it
                log.exception("bad message from the recorder process")
                continue
            try:
                if msg[0] == "event":
                    self._on_event(msg[1])
                elif msg[0] == "reply":
                    with self._lock:
                        pending = self._pending.pop(msg[1], None)
                    if pending is not None:
                        pending.ok = msg[2] == "ok"
                        pending.value = msg[3] if pending.ok else (RecorderErrorCode(msg[3]), msg[4])
                        pending.event.set()
            except Exception:  # noqa: BLE001
                log.exception("handling a message from the recorder process failed")
        self._on_child_gone(child)

    def _on_event(self, event: RecorderEvent) -> None:
        if isinstance(event, StateChanged):
            self._state = event.state
        elif isinstance(event, RecordingStopped):
            with self._lock:
                self._open = None
        self._emit(event)

    def _on_child_gone(self, child: _Child) -> None:
        try:
            child.conn.close()
        except OSError:
            pass
        try:
            code = child.proc.wait(5.0)
        except subprocess.TimeoutExpired:
            child.kill()
            code = None
        with self._lock:
            opened, self._open = self._open, None
        try:
            if child.closing or self._closed:
                log.info("recorder process ended (exit code %s)", code)
            else:
                log.error("recorder process died unexpectedly (exit code %s)", code)
                if opened is not None:
                    self._recover_after_death(*opened)
            self._state = RecorderState.IDLE
        finally:
            with self._lock:
                pending, self._pending = self._pending, {}
            for p in pending.values():
                p.ok = False
                p.value = (RecorderErrorCode.PROCESS_DIED, "the recorder process ended")
                p.event.set()
            child.gone.set()

    def _recover_after_death(self, folder: Path, uid: str) -> None:
        self._emit(RecorderProblem(RecorderErrorCode.PROCESS_DIED, "The recorder stopped unexpectedly. The meeting was saved up to that moment.", fatal=True))
        result = None
        try:
            result = recover_folder(folder, reason="process_died")
        except Exception:  # noqa: BLE001
            log.exception("recovery after the recorder process died failed for %s", uid)
        self._death_result = result
        self._state = RecorderState.IDLE
        if result is not None:
            self._emit(RecordingStopped(result))
        else:
            log.error("nothing could be recovered for %s", uid)
        self._emit(StateChanged(RecorderState.IDLE, None))


# =========================================================================== child side


def _child_logging() -> None:
    try:
        from ..contracts.paths import AppPaths, resolve_home

        paths = AppPaths(resolve_home())
        try:
            from ..storage import setup_logging  # owner B

            setup_logging(paths, "recorder")
            return
        except Exception:  # noqa: BLE001 - not available: use a plain rotating file
            pass
        from logging.handlers import RotatingFileHandler

        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(paths.logs_dir / "recorder.log", maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root = logging.getLogger()
        root.addHandler(handler)
        root.setLevel(logging.INFO)
    except Exception:  # noqa: BLE001 - logging must never stop the recorder
        pass


def _raise_priority() -> None:
    try:
        import psutil

        psutil.Process().nice(psutil.ABOVE_NORMAL_PRIORITY_CLASS)
    except Exception:  # noqa: BLE001
        log.info("could not raise the recorder's priority")


def child_main(argv: list[str]) -> int:
    """Main loop of the recorder process."""
    if not argv:
        print("usage: python -m meetmerge.audio <pipe address>", file=sys.stderr)
        return 2
    key = bytes.fromhex(os.environ.pop(ENV_PIPE_KEY, ""))
    conn = Client(argv[0], family="AF_PIPE", authkey=key or None)
    conn.send(("hello", os.getpid()))
    _child_logging()
    _raise_priority()
    log.info("recorder process ready, pid %d", os.getpid())
    recorder = new_in_process_recorder()
    send_lock = threading.Lock()

    def send(msg: tuple) -> bool:
        try:
            with send_lock:
                conn.send(msg)
            return True
        except (OSError, ValueError, EOFError):
            return False  # the app is gone; the main loop notices at its next read

    recorder.subscribe(lambda event: send(("event", event)))

    def handle(name: str, args: tuple):
        if name == "start":
            return recorder.start(*args)
        if name == "stop":
            return recorder.stop()
        if name == "pause":
            return recorder.pause()
        if name == "resume":
            return recorder.resume()
        if name == "devices":
            return recorder.list_devices()
        if name == "preview":
            return recorder.start_preview(*args)
        if name == "stop_preview":
            return recorder.stop_preview()
        if name == "tone":
            return recorder.play_test_tone(*args)
        if name == "close":
            return None
        raise RecorderError(RecorderErrorCode.INTERNAL, f"unknown command {name!r}")

    try:
        while True:
            try:
                msg = conn.recv()
            except (EOFError, OSError):
                log.warning("the app closed the pipe: stopping")
                break
            if not isinstance(msg, tuple) or len(msg) != 4 or msg[0] != "cmd":
                continue
            _, call_id, name, args = msg
            # Every event a command causes is sent before its reply (flush_events), so when a call
            # returns in the app, state() and the subscribers are already up to date.
            if name == "close":
                recorder.flush_events()
                recorder.close()  # stops a running recording safely before the reply; delivers its events
                send(("reply", call_id, "ok", None))
                break
            try:
                value = handle(name, args)
                recorder.flush_events()
                send(("reply", call_id, "ok", value))
            except RecorderError as e:
                recorder.flush_events()
                send(("reply", call_id, "error", e.code.value, e.message))
            except Exception as e:  # noqa: BLE001
                log.exception("command %s failed", name)
                recorder.flush_events()
                send(("reply", call_id, "error", RecorderErrorCode.INTERNAL.value, f"{type(e).__name__}: {e}"))
    finally:
        try:
            recorder.close()
        except Exception:  # noqa: BLE001
            log.exception("closing the recorder failed")
        try:
            conn.close()
        except OSError:
            pass
        logging.shutdown()
    return 0
