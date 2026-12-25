"""The ASGI app of the HTTP connector: the SDK's streamable-HTTP app behind a token check (AI-2).

Order of the checks, before a request reaches the MCP SDK:
  1. Host header (only when the connector is limited to this PC): must be 127.0.0.1, localhost or [::1].
     Anything else is answered with 421. This stops DNS-rebinding attacks from a web page.
  2. Token: 'Authorization: Bearer <token>', or, only when `mcp.http.allow_token_in_url` is on,
     the address form /t/<token>/mcp. Compared in constant time. Anything else: 401.

The token is never logged, and no request path is ever logged (a path can contain the token).

OWNER: C.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time
from typing import Any, Awaitable, Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from ..contracts.connector import MCP_HTTP_PATH, MCP_TOKEN_URL_PREFIX

log = logging.getLogger("meetmerge.connector.http")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})
LOCAL_BIND = "127.0.0.1"
REMOTE_BIND = "0.0.0.0"


def bind_host(allow_remote: bool) -> str:
    """127.0.0.1 unless the user ticked 'Let other devices connect'."""
    return REMOTE_BIND if allow_remote else LOCAL_BIND


def tokens_equal(presented: str | bytes, expected: str | bytes) -> bool:
    """Constant-time comparison. An empty expected token never matches."""
    a = presented.encode("utf-8", "surrogatepass") if isinstance(presented, str) else bytes(presented)
    b = expected.encode("utf-8", "surrogatepass") if isinstance(expected, str) else bytes(expected)
    if not b:
        return False
    # Hash first so the comparison does not depend on the lengths either.
    return hmac.compare_digest(hashlib.sha256(a).digest(), hashlib.sha256(b).digest())


def host_is_local(host_header: str) -> bool:
    host = host_header.strip().lower()
    if not host:
        return False
    if host.startswith("["):  # [::1]:8765
        end = host.find("]")
        if end < 0:
            return False
        name, rest = host[: end + 1], host[end + 1 :]
    else:
        name, _, port = host.partition(":")
        rest = ":" + port if port else ""
    if rest and not (rest.startswith(":") and rest[1:].isdigit()):
        return False
    return name in LOCAL_HOSTS


class CachedSecret:
    """Reads a secret through `read`, at most once every `ttl` seconds.

    So a new token made in the app is used by a running server within a few seconds even if the
    restart of the server process did not happen.
    """

    def __init__(self, read: Callable[[], str | None], ttl: float = 5.0) -> None:
        self._read = read
        self._ttl = ttl
        self._value = ""
        self._at = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            now = time.monotonic()
            if self._at == 0.0 or now - self._at >= self._ttl:
                try:
                    self._value = self._read() or ""
                except Exception as exc:
                    log.error("could not read the connector token: %s", type(exc).__name__)
                    self._value = ""  # no token = every request is refused
                self._at = now
            return self._value


class TokenGate:
    """Pure ASGI wrapper around the MCP app. See the module text for the rules."""

    def __init__(
        self,
        app: Callable[[Scope, Receive, Send], Awaitable[None]],
        *,
        token: Callable[[], str],
        allow_remote: bool = False,
        allow_token_in_url: Callable[[], bool] = lambda: False,
    ) -> None:
        self._app = app
        self.app = app  # the wrapped MCP app (its lifespan must run; uvicorn does that through this wrapper)
        self._token = token
        self._allow_remote = allow_remote
        self._allow_token_in_url = allow_token_in_url

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope.get("type")
        if kind == "lifespan":
            await self._app(scope, receive, send)
            return
        if kind != "http":
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return

        headers = scope.get("headers") or []
        if not self._allow_remote:
            host = next((v for k, v in headers if k.lower() == b"host"), b"").decode("latin-1")
            if not host_is_local(host):
                await _reply(send, 421, b'{"error":"misdirected_request"}')
                return

        expected = self._token()
        path = scope.get("path") or ""
        url_prefix = MCP_TOKEN_URL_PREFIX + "/"

        if path.startswith(url_prefix):
            presented, slash, rest = path[len(url_prefix) :].partition("/")
            allowed = bool(self._allow_token_in_url())
            # Compare in every case, so that "switched off" and "wrong token" take the same time.
            ok = tokens_equal(presented, expected)
            if not (allowed and ok and slash):
                await _reply(send, 401, b'{"error":"unauthorized"}', bearer=True)
                return
            scope = dict(scope)
            scope["path"] = "/" + rest
            scope["raw_path"] = ("/" + rest).encode("utf-8")
            await self._app(scope, receive, send)
            return

        auth = next((v for k, v in headers if k.lower() == b"authorization"), b"")
        scheme, _, presented_bytes = auth.partition(b" ")
        ok = tokens_equal(presented_bytes.strip(), expected)
        if scheme.lower() != b"bearer" or not ok:
            await _reply(send, 401, b'{"error":"unauthorized"}', bearer=True)
            return
        await self._app(scope, receive, send)


async def _reply(send: Send, status: int, body: bytes, *, bearer: bool = False) -> None:
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if bearer:
        headers.append((b"www-authenticate", b"Bearer"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def build_http_app(
    server: MCPServer,
    *,
    token: Callable[[], str],
    allow_remote: bool = False,
    allow_token_in_url: Callable[[], bool] = lambda: False,
) -> TokenGate:
    """The complete app for uvicorn: token gate in front of the SDK's stateless streamable-HTTP app."""
    if allow_remote:
        # A tunnel or another device sends its own host name; the token is then the only protection.
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", "127.0.0.1", "localhost", "[::1]"],
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
        )
    inner = server.streamable_http_app(
        streamable_http_path=MCP_HTTP_PATH,
        json_response=True,
        stateless_http=True,
        transport_security=security,
        host=bind_host(allow_remote),
    )
    return TokenGate(inner, token=token, allow_remote=allow_remote, allow_token_in_url=allow_token_in_url)
