"""Real child processes: the stdio server and the HTTP server, plus the two "Test" buttons.

Each test runs with the fake-backed child (tests/connector/child_server.py, independent of owner B) and
with the real entry point `python -m meetmerge.connector.server` on owner B's storage.
"""
from __future__ import annotations

import http.server
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import psutil
import pytest
from connector_helpers import make_env, real_storage_available

from meetmerge.connector import selftest
from meetmerge.connector.http_process import HttpServerProcess, port_answers
from meetmerge.connector.setup_steps import ServerCommand
from meetmerge.contracts.connector import MCP_TOOLS, ConnectorError
from meetmerge.contracts.paths import AppPaths
from meetmerge.contracts.settings import SECRET_MCP_HTTP_TOKEN

CHILD = str(Path(__file__).resolve().parent / "child_server.py")
TOKEN = "process-test-token-0123456789-abcdefghijklmn"


def stdio_command(kind: str) -> list[str]:
    if kind == "real":
        return [sys.executable, "-m", "meetmerge.connector.server"]
    return [sys.executable, CHILD]


@pytest.fixture(params=["fake", "real"])
def kind(request, mr_home: Path) -> str:
    """Prepare the data folder for the child: the real one gets a seeded SQLite database."""
    if request.param == "real":
        if not real_storage_available():
            pytest.skip("owner B's storage package is not importable")
        env = make_env("real", mr_home)
        env.repo.close()
    return request.param


class StdioChild:
    def __init__(self, command: list[str], home: Path) -> None:
        env = dict(os.environ)
        env["MEETMERGE_HOME"] = str(home)
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.lines: "queue.Queue[bytes | None]" = queue.Queue()
        self.raw_stdout = b""
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self.proc.stdout:
            self.raw_stdout += line
            self.lines.put(line)
        self.lines.put(None)

    def send(self, message: dict) -> None:
        self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def read(self, timeout: float = 60.0) -> dict:
        line = self.lines.get(timeout=timeout)
        assert line is not None, "the server closed stdout: " + self.proc.stderr.read().decode("utf-8", "replace")[-2000:]
        return json.loads(line)

    def finish(self) -> tuple[int, bytes]:
        self.proc.stdin.close()
        try:
            code = self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise
        time.sleep(0.2)
        return code, self.proc.stderr.read()


def test_stdio_child_answers_list_meetings_and_prints_nothing_else(kind, mr_home):
    child = StdioChild(stdio_command(kind), mr_home)
    try:
        child.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "raw-test", "version": "1"}}})
        init = child.read()
        assert init["id"] == 1 and init["result"]["serverInfo"]["name"] == "meetmerge"
        child.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        child.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        listed = child.read()
        assert sorted(t["name"] for t in listed["result"]["tools"]) == sorted(s.name for s in MCP_TOOLS)
        child.send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_meetings", "arguments": {}}})
        called = child.read()
        assert called["id"] == 3 and not called["result"].get("isError")
        assert called["result"]["structuredContent"]["total"] == 3
        titles = [m["title"] for m in called["result"]["structuredContent"]["meetings"]]
        assert "Kickoff with Acme" in titles and "Salary talk" not in titles  # private stays hidden
        # an error path, which is where stray output usually comes from
        child.send({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_transcript", "arguments": {"meeting_id": 999999}}})
        failed = child.read()
        assert failed["result"]["isError"] is True
        child.send({"jsonrpc": "2.0", "id": 5, "method": "prompts/list"})
        assert [p["name"] for p in child.read()["result"]["prompts"]] == ["summary_default"]
    finally:
        code, stderr = child.finish()
    assert code == 0, stderr.decode("utf-8", "replace")[-2000:]
    # stdout held the five answers and nothing else: every line is one JSON-RPC message
    out_lines = child.raw_stdout.decode("utf-8").splitlines()
    assert len(out_lines) == 5
    for line in out_lines:
        message = json.loads(line)
        assert message["jsonrpc"] == "2.0" and "id" in message
    # and the log file holds no meeting content
    log_file = mr_home / "logs" / "mcp.log"
    if log_file.exists():
        text = log_file.read_text(encoding="utf-8", errors="replace")
        assert "Kickoff" not in text and "Good morning" not in text and "marmalade" not in text


def test_selftest_stdio_ok(kind, mr_home):
    cmd = stdio_command(kind)
    result = selftest.test_stdio(AppPaths(mr_home), ServerCommand(cmd[0], tuple(cmd[1:]), {}))
    assert result.ok and result.code == "mcp_ok", (result.code, result.detail)
    assert result.detail == "meetings=3"
    assert [s.code for s in result.steps] == ["start", "tools", "read"] and all(s.ok for s in result.steps)


def test_selftest_stdio_with_the_installed_command(mr_home):
    """The default command is what the setup guides show: the exe next to this Python (or python -m ...)."""
    if not real_storage_available():
        pytest.skip("owner B's storage package is not importable")
    env = make_env("real", mr_home)
    env.repo.close()
    result = selftest.test_stdio(AppPaths(mr_home))
    assert result.ok and result.detail == "meetings=3", (result.code, result.detail)


def test_selftest_stdio_reports_a_missing_data_folder(mr_home):
    if not real_storage_available():
        pytest.skip("owner B's storage package is not importable")
    missing = mr_home / "no-such-folder"
    cmd = stdio_command("real")
    result = selftest.test_stdio(AppPaths(missing), ServerCommand(cmd[0], tuple(cmd[1:]), {}))
    assert not result.ok and result.code == "mcp_no_data", (result.code, result.detail)
    assert not missing.exists()


def test_selftest_stdio_reports_a_program_that_cannot_start(mr_home):
    result = selftest.test_stdio(AppPaths(mr_home), [str(mr_home / "not-a-program.exe")], timeout=10)
    assert not result.ok and result.code == "mcp_no_start"
    broken = selftest.test_stdio(AppPaths(mr_home), [sys.executable, "-c", "import sys; sys.exit(3)"], timeout=10)
    assert not broken.ok and broken.code == "mcp_no_start"


# --------------------------------------------------------------------------- HTTP child process


def http_handle(kind: str, home: Path, port: int, *, token: str | None = TOKEN, allow_remote: bool = False) -> HttpServerProcess:
    paths = AppPaths(home)
    if kind == "real":
        from meetmerge.storage import open_secret_store, open_settings_store

        store = open_settings_store(paths)
        settings = store.load()
        settings.mcp.http.enabled = True
        settings.mcp.http.port = port
        settings.mcp.http.allow_remote = allow_remote
        store.save(settings)
        secrets = open_secret_store(paths)
        if token:
            secrets.set(SECRET_MCP_HTTP_TOKEN, token)
        return HttpServerProcess(paths, store, secrets)
    from connector_fakes import FakeSecretStore, FakeSettingsStore

    store = FakeSettingsStore()
    store.settings.mcp.http.port = port
    store.settings.mcp.http.allow_remote = allow_remote
    secrets = FakeSecretStore()
    (home / "fake_settings.json").write_text(json.dumps({"port": port, "allow_remote": allow_remote}), encoding="utf-8")
    if token:
        secrets.set(SECRET_MCP_HTTP_TOKEN, token)
        (home / "fake_secrets.json").write_text(json.dumps({SECRET_MCP_HTTP_TOKEN: token}), encoding="utf-8")
    return HttpServerProcess(paths, store, secrets, command=[sys.executable, CHILD, "--http"])


def listening_addresses(pid: int, port: int) -> set[str]:
    """Addresses the server listens on. The venv's python.exe is a small launcher that runs the real
    interpreter as its child, so the child processes are looked at as well."""
    root = psutil.Process(pid)
    pids = {root.pid, *(c.pid for c in root.children(recursive=True))}
    found = set()
    for conn in psutil.net_connections(kind="tcp"):
        if conn.pid in pids and conn.laddr and conn.laddr.port == port and not conn.raddr:
            found.add(conn.laddr.ip)
    return found


def test_http_child_process_on_a_free_port(kind, mr_home, free_port):
    handle = http_handle(kind, mr_home, free_port)
    assert not handle.is_running()
    handle.start()
    try:
        assert handle.is_running()
        assert handle.url() == f"http://127.0.0.1:{free_port}/mcp"
        pid = handle._proc.pid
        assert listening_addresses(pid, free_port) == {"127.0.0.1"}  # this PC only

        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_meetings", "arguments": {}}}
        with httpx.Client(trust_env=False, timeout=20) as client:
            assert client.post(handle.url(), json=body, headers=headers).status_code == 401
            assert client.post(handle.url(), json=body, headers={**headers, "Authorization": "Bearer wrong"}).status_code == 401
            assert client.post(handle.url().replace("/mcp", f"/t/{TOKEN}/mcp"), json=body, headers=headers).status_code == 401
            evil = client.post(handle.url(), json=body, headers={**headers, "Authorization": f"Bearer {TOKEN}", "Host": "evil.example.com"})
            assert evil.status_code == 421
            good = client.post(handle.url(), json=body, headers={**headers, "Authorization": f"Bearer {TOKEN}", "MCP-Protocol-Version": "2025-06-18"})
            assert good.status_code == 200
            assert good.json()["result"]["structuredContent"]["total"] == 3
            assert "server" not in {k.lower() for k in good.headers}

        seen: list[str] = []
        result = selftest.test_http(free_port, TOKEN, seen.append)
        assert result.ok and result.code == "http_ok" and result.detail == "meetings=3", (result.code, result.detail)
        assert seen == ["up", "refuses", "ok"] and [s.code for s in result.steps] == seen

        wrong = selftest.test_http(free_port, "some-other-token")
        assert not wrong.ok and wrong.code == "http_not_running" and [s.ok for s in wrong.steps] == [True, True, False]

        handle.start()  # a second start is harmless
        assert handle._proc.pid == pid

        other = http_handle(kind, mr_home, free_port)
        with pytest.raises(ConnectorError) as err:
            other.start()
        assert err.value.code == "port_used"
        assert handle.is_running()
    finally:
        handle.stop()
    assert not handle.is_running()
    deadline = time.monotonic() + 10
    while port_answers(free_port) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not port_answers(free_port)
    down = selftest.test_http(free_port, TOKEN)
    assert not down.ok and down.code == "http_not_running" and [s.code for s in down.steps] == ["up"]
    # the token is in no file the server wrote
    for file in (mr_home / "logs").glob("*"):
        assert TOKEN not in file.read_text(encoding="utf-8", errors="replace"), file.name


def test_http_child_binds_all_interfaces_only_when_allowed(mr_home, free_port):
    handle = http_handle("fake", mr_home, free_port, allow_remote=True)
    handle.start()
    try:
        assert listening_addresses(handle._proc.pid, free_port) == {"0.0.0.0"}
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Host": "tunnel.example.com"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_meetings", "arguments": {}}}
        with httpx.Client(trust_env=False, timeout=20) as client:
            assert client.post(handle.url(), json=body, headers=headers).status_code == 401
            assert client.post(handle.url(), json=body, headers={**headers, "Authorization": f"Bearer {TOKEN}"}).status_code == 200
    finally:
        handle.stop()


def test_http_child_is_not_started_without_a_token(kind, mr_home, free_port):
    handle = http_handle(kind, mr_home, free_port, token=None)
    with pytest.raises(ConnectorError) as err:
        handle.start()
    assert err.value.code == "no_token"
    assert not handle.is_running() and not port_answers(free_port)


def test_http_server_process_refuses_to_run_without_a_token(mr_home, free_port):
    """Even when started by hand, the server process itself ends instead of serving without a token."""
    (mr_home / "fake_settings.json").write_text(json.dumps({"port": free_port}), encoding="utf-8")
    env = dict(os.environ, MEETMERGE_HOME=str(mr_home))
    proc = subprocess.run([sys.executable, CHILD, "--http"], env=env, capture_output=True, timeout=60)
    assert proc.returncode == 3
    assert proc.stdout == b""


def test_http_child_ends_when_the_app_is_gone(mr_home, free_port):
    (mr_home / "fake_settings.json").write_text(json.dumps({"port": free_port}), encoding="utf-8")
    (mr_home / "fake_secrets.json").write_text(json.dumps({SECRET_MCP_HTTP_TOKEN: TOKEN}), encoding="utf-8")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    env = dict(os.environ, MEETMERGE_HOME=str(mr_home))
    proc = subprocess.Popen([sys.executable, CHILD, "--http", "--parent-pid", str(gone.pid)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert proc.wait(timeout=40) == 0
    finally:
        if proc.poll() is None:
            proc.kill()


# --------------------------------------------------------------------------- test_http against other programs


class _Handler(http.server.BaseHTTPRequestHandler):
    status = 404

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("content-length", 0)))
        self.send_response(self.status)
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@pytest.mark.parametrize("status, code", [(404, "http_port_used"), (200, "http_open_no_token")])
def test_selftest_http_recognises_a_foreign_or_open_server(free_port, status, code):
    handler = type("H", (_Handler,), {"status": status})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", free_port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        result = selftest.test_http(free_port, TOKEN)
    finally:
        server.shutdown()
        server.server_close()
    assert not result.ok and result.code == code
    assert [s.code for s in result.steps] == ["up", "refuses"] and result.steps[1].ok is False
