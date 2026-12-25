"""`HttpServerHandle`: start, stop and watch the HTTP connector as a child process of the app.

The child is `python -m meetmerge.connector.server --http --parent-pid <app pid>`. It reads the
port, the exposure setting and the token itself; the token is never put on the command line or in
the environment. The child ends by itself when the app is gone, so the port is never left open.

OWNER: C.
"""
from __future__ import annotations

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Sequence

from ..contracts.connector import MCP_HTTP_PATH, ConnectorError
from ..contracts.paths import ENV_HOME, AppPaths
from ..contracts.settings import SECRET_MCP_HTTP_TOKEN, SecretStore, SettingsStore
from .http_app import bind_host
from .server import EXIT_NO_TOKEN
from .setup_steps import SERVER_MODULE

log = logging.getLogger("meetmerge.connector.http_process")

STDERR_FILE = "mcp-http-stderr.txt"
MAX_RESTARTS = 3


def port_is_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        if os.name == "nt":
            # Without this a second bind on a used port can succeed on Windows.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((host, int(port)))
        except OSError:
            return False
    return True


def port_answers(port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


class HttpServerProcess:
    """Implements contracts.connector.HttpServerHandle."""

    def __init__(
        self,
        paths: AppPaths,
        settings_store: SettingsStore,
        secrets: SecretStore,
        *,
        command: Sequence[str] | None = None,
        start_timeout: float = 30.0,
    ) -> None:
        self._paths = paths
        self._settings_store = settings_store
        self._secrets = secrets
        self._command = list(command) if command is not None else [sys.executable, "-m", SERVER_MODULE, "--http"]
        self._start_timeout = start_timeout
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._port: int | None = None
        self._stopping = False
        self._restarts = 0

    # ---- HttpServerHandle
    def start(self) -> None:
        with self._lock:
            if self.is_running():
                return
            self._restarts = 0
            self._launch()

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            self._stopping = True
            self._port = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    log.error("the web connector process did not end")
        log.info("web connector stopped")

    def is_running(self) -> bool:
        proc = self._proc  # no lock: start() may hold it for a while and the UI asks often
        return proc is not None and proc.poll() is None

    def url(self) -> str:
        port = self._port
        if port is None:
            port = int(self._settings_store.load().mcp.http.port)
        return f"http://127.0.0.1:{port}{MCP_HTTP_PATH}"

    # ---- internals
    def _stderr_path(self) -> Path:
        return self._paths.logs_dir / STDERR_FILE

    def _stderr_tail(self) -> str:
        try:
            lines = self._stderr_path().read_text(encoding="utf-8", errors="replace").strip().splitlines()
        except OSError:
            return ""
        return "\n".join(lines[-15:])[:2000]

    def _launch(self) -> None:
        http = self._settings_store.load().mcp.http
        port = int(http.port)
        host = bind_host(bool(http.allow_remote))
        if not self._secrets.get(SECRET_MCP_HTTP_TOKEN):
            raise ConnectorError("no_token", "No token is stored for the web connector.")
        if not port_is_free(host, port):
            raise ConnectorError("port_used", f"Port {port} is used by another program.")

        env = dict(os.environ)
        env[ENV_HOME] = str(self._paths.home)
        env["PYTHONUNBUFFERED"] = "1"
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        self._paths.logs_dir.mkdir(parents=True, exist_ok=True)
        command = [*self._command, "--parent-pid", str(os.getpid())]
        try:
            with open(self._stderr_path(), "wb") as err:
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=err,
                    env=env,
                    creationflags=flags,
                    close_fds=True,
                )
        except OSError as exc:
            raise ConnectorError("start_failed", f"The connector program could not be started ({type(exc).__name__}).") from exc

        deadline = time.monotonic() + self._start_timeout
        while True:
            code = proc.poll()
            if code is not None:
                if code == EXIT_NO_TOKEN:
                    raise ConnectorError("no_token", "No token is stored for the web connector.")
                raise ConnectorError("start_failed", f"The connector ended at once (exit code {code}).\n{self._stderr_tail()}".strip())
            if port_answers(port):
                break
            if time.monotonic() > deadline:
                proc.kill()
                raise ConnectorError("start_failed", f"The connector did not answer on port {port} in time.\n{self._stderr_tail()}".strip())
            time.sleep(0.1)

        self._proc = proc
        self._port = port
        self._stopping = False
        log.info("web connector started on port %d (pid %d)", port, proc.pid)
        threading.Thread(target=self._watch, args=(proc,), name="mcp-http-watch", daemon=True).start()

    def _watch(self, proc: subprocess.Popen) -> None:
        """If the child ends without stop() being called, start it again (a few times at most)."""
        code = proc.wait()
        with self._lock:
            if self._stopping or self._proc is not proc:
                return
            self._proc = None
            log.warning("the web connector ended by itself (exit code %s)", code)
            if self._restarts >= MAX_RESTARTS:
                log.error("the web connector ended %d times; not starting it again", self._restarts + 1)
                self._port = None
                return
            self._restarts += 1
        time.sleep(2.0)
        with self._lock:
            if self._stopping or self._proc is not None:
                return
            try:
                self._launch()
            except ConnectorError as exc:
                self._port = None
                log.error("the web connector could not be started again: %s", exc.code)
