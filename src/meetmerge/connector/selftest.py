"""The two "Test" buttons of Settings > AI assistants (CFG-4).

test_stdio: starts the stdio server as a child, exactly as an AI client would, lists the tools and calls
            list_meetings. Codes: mcp_ok, mcp_no_start, mcp_no_data.
test_http:  three calls to the running web connector: it answers; a call without the token is refused;
            a call with the token works. Codes: http_ok, http_not_running, http_port_used, http_open_no_token.

On success `detail` is 'meetings=<n>' (the number the UI shows).

OWNER: C.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Sequence

import httpx

from ..contracts.connector import MCP_HTTP_PATH, MCP_TOOLS
from ..contracts.paths import ENV_HOME, AppPaths
from ..contracts.types import TestResult, TestStep
from .setup_steps import ServerCommand, find_server_command

STDIO_TIMEOUT_S = 45.0
HTTP_TIMEOUT_S = 10.0
PROTOCOL_VERSION = "2025-06-18"


def _run_in_thread(fn: Callable[[], Any], timeout: float) -> Any:
    """Run `fn` in its own thread (it starts its own event loop; the caller may be a Qt thread)."""
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - reported to the caller
            box["error"] = exc

    thread = threading.Thread(target=work, name="connector-selftest", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError("the connector did not answer in time")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _flatten(exc: BaseException) -> str:
    """Short text of an exception, looking inside exception groups."""
    inner = getattr(exc, "exceptions", None)
    if inner:
        return "; ".join(_flatten(e) for e in inner)
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def test_stdio(paths: AppPaths, command: ServerCommand | Sequence[str] | None = None, timeout: float = STDIO_TIMEOUT_S) -> TestResult:
    import anyio
    from mcp import Client, StdioServerParameters

    if command is None:
        cmd = find_server_command()
    elif isinstance(command, ServerCommand):
        cmd = command
    else:
        cmd = ServerCommand(str(command[0]), tuple(str(a) for a in command[1:]), {})

    env = dict(os.environ)
    env.update(cmd.env)
    env[ENV_HOME] = str(paths.home)  # test the data folder this app is using
    started = time.monotonic()

    async def check() -> tuple[list[str], Any]:
        params = StdioServerParameters(command=cmd.command, args=list(cmd.args), env=env)
        with anyio.fail_after(timeout):
            async with Client(params) as client:
                listed = await client.list_tools()
                result = await client.call_tool("list_meetings", {"limit": 1})
                return [t.name for t in listed.tools], result

    try:
        names, result = _run_in_thread(lambda: anyio.run(check), timeout + 5)
    except Exception as exc:  # noqa: BLE001
        return TestResult(
            ok=False,
            code="mcp_no_start",
            detail=_flatten(exc)[:500],
            steps=(TestStep("start", False),),
            seconds=round(time.monotonic() - started, 2),
        )
    seconds = round(time.monotonic() - started, 2)
    steps = [TestStep("start", True), TestStep("tools", True, f"{len(names)} tools")]
    missing = sorted({t.name for t in MCP_TOOLS} - set(names))
    if missing:
        steps[1] = TestStep("tools", False, "missing: " + ", ".join(missing))
        return TestResult(False, "mcp_no_start", "The connector is missing tools: " + ", ".join(missing), tuple(steps), seconds)
    if result.is_error:
        text = " ".join(getattr(c, "text", "") for c in (result.content or []))[:500]
        steps.append(TestStep("read", False, text))
        return TestResult(False, "mcp_no_data", text, tuple(steps), seconds)
    total = int((result.structured_content or {}).get("total", 0))
    steps.append(TestStep("read", True, str(total)))
    return TestResult(True, "mcp_ok", f"meetings={total}", tuple(steps), seconds)


def _rpc(method: str, params: dict[str, Any], request_id: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "MCP-Protocol-Version": PROTOCOL_VERSION,
}
_INITIALIZE = _rpc(
    "initialize",
    {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": {"name": "meetmerge-selftest", "version": "1"}},
    1,
)


def test_http(
    port: int,
    token: str | None,
    on_step: Callable[[str], None] | None = None,
    *,
    host: str = "127.0.0.1",
    timeout: float = HTTP_TIMEOUT_S,
) -> TestResult:
    url = f"http://{host}:{int(port)}{MCP_HTTP_PATH}"
    started = time.monotonic()
    steps: list[TestStep] = []

    def done(ok: bool, code: str, detail: str = "") -> TestResult:
        return TestResult(ok, code, detail, tuple(steps), round(time.monotonic() - started, 2))

    def step(code: str, ok: bool, detail: str = "") -> None:
        steps.append(TestStep(code, ok, detail))
        if on_step is not None:
            try:
                on_step(code)
            except Exception:  # noqa: BLE001 - a UI callback must not break the test
                pass

    with httpx.Client(timeout=timeout, trust_env=False) as client:
        # 1. the server answers
        try:
            bare = client.post(url, json=_INITIALIZE, headers=_HEADERS)
        except httpx.HTTPError as exc:
            step("up", False, type(exc).__name__)
            return done(False, "http_not_running", f"No answer on port {port} ({type(exc).__name__}).")
        step("up", True, str(port))

        # 2. a call without the token is refused
        if bare.status_code == 200:
            step("refuses", False, "status 200 without a token")
            return done(False, "http_open_no_token", "A request without the token was answered with status 200.")
        ours = bare.status_code == 401 and "bearer" in bare.headers.get("www-authenticate", "").lower()
        if not ours:
            step("refuses", False, f"status {bare.status_code}")
            return done(False, "http_port_used", f"Port {port} answers, but not like the connector (status {bare.status_code}).")
        step("refuses", True)

        # 3. a call with the token works
        if not token:
            step("ok", False, "no token stored")
            return done(False, "http_not_running", "No token is stored. Turn the web connector off and on again.")
        auth = {**_HEADERS, "Authorization": f"Bearer {token}"}
        try:
            first = client.post(url, json=_INITIALIZE, headers=auth)
            if first.status_code == 200:
                call = client.post(url, json=_rpc("tools/call", {"name": "list_meetings", "arguments": {"limit": 1}}, 2), headers=auth)
            else:
                call = first
        except httpx.HTTPError as exc:
            step("ok", False, type(exc).__name__)
            return done(False, "http_not_running", f"The connector stopped answering ({type(exc).__name__}).")
        if call.status_code == 401:
            step("ok", False, "status 401 with the token")
            return done(False, "http_not_running", "The running connector uses a different token. Restart the web connector.")
        if call.status_code != 200:
            step("ok", False, f"status {call.status_code}")
            return done(False, "http_not_running", f"The connector answered with status {call.status_code}.")
        try:
            body = call.json()
            result = body["result"]
        except Exception:  # noqa: BLE001
            step("ok", False, "unexpected answer")
            return done(False, "http_not_running", "The connector gave an answer that could not be read.")
        if result.get("isError"):
            text = " ".join(str(c.get("text", "")) for c in result.get("content", []) if isinstance(c, dict))[:500]
            step("ok", False, text)
            return done(False, "mcp_no_data", text)
        total = int((result.get("structuredContent") or {}).get("total", 0))
        step("ok", True, str(total))
        return done(True, "http_ok", f"meetings={total}")


# These two are functions of the app, not pytest tests.
test_stdio.__test__ = False  # type: ignore[attr-defined]
test_http.__test__ = False  # type: ignore[attr-defined]
