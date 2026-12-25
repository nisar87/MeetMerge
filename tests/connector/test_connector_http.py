"""The HTTP connector's security checks, on the real ASGI app (token gate + SDK app) without a socket."""
from __future__ import annotations

import logging

import anyio
import httpx
import pytest

from meetmerge.connector import http_app
from meetmerge.connector.http_app import CachedSecret, bind_host, build_http_app, host_is_local, tokens_equal

TOKEN = "s3cr3t-Token_for-tests-0123456789abcdefghijk"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", "MCP-Protocol-Version": "2025-06-18"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "http-test", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_meetings", "arguments": {}}}


def bearer(token: str = TOKEN) -> dict:
    return {**HEADERS, "Authorization": f"Bearer {token}"}


def serve(env, fn, *, token=TOKEN, allow_remote=False, url_flag=None, base="http://127.0.0.1:8765"):
    """Run `fn(client)` against the app. `url_flag` is a dict {'on': bool} read at every request."""
    url_flag = url_flag or {"on": False}
    token_fn = token if callable(token) else (lambda: token)
    app = build_http_app(env.server, token=token_fn, allow_remote=allow_remote, allow_token_in_url=lambda: url_flag["on"])

    async def main():
        async with app.app.router.lifespan_context(app.app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as client:
                return await fn(client)

    return anyio.run(main)


def test_request_without_or_with_wrong_token_is_refused(fake_env):
    async def fn(c):
        out = {}
        out["none"] = await c.post("/mcp", json=INIT, headers=HEADERS)
        out["wrong"] = await c.post("/mcp", json=INIT, headers=bearer("wrong-token"))
        out["prefix"] = await c.post("/mcp", json=INIT, headers=bearer(TOKEN[:-1]))
        out["longer"] = await c.post("/mcp", json=INIT, headers=bearer(TOKEN + "x"))
        out["empty"] = await c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer "})
        out["basic"] = await c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": f"Basic {TOKEN}"})
        out["bare"] = await c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": TOKEN})
        out["query"] = await c.post(f"/mcp?token={TOKEN}&access_token={TOKEN}", json=INIT, headers=HEADERS)
        out["get"] = await c.get("/mcp", headers=HEADERS)
        out["other_path"] = await c.get("/", headers=HEADERS)
        out["tool"] = await c.post("/mcp", json=LIST, headers=HEADERS)
        return out

    for name, r in serve(fake_env, fn).items():
        assert r.status_code == 401, name
        assert r.headers["www-authenticate"] == "Bearer", name
        assert r.json() == {"error": "unauthorized"}, name
        assert "Kickoff" not in r.text


def test_request_with_the_right_token_works(fake_env):
    async def fn(c):
        first = await c.post("/mcp", json=INIT, headers=bearer())
        listed = await c.post("/mcp", json=LIST, headers=bearer())
        lower = await c.post("/mcp", json=INIT, headers={**HEADERS, "authorization": f"bearer {TOKEN}"})
        return first, listed, lower

    first, listed, lower = serve(fake_env, fn)
    assert first.status_code == 200 and first.json()["result"]["serverInfo"]["name"] == "meetmerge"
    assert listed.status_code == 200
    result = listed.json()["result"]
    assert result["structuredContent"]["total"] == 3 and not result.get("isError")
    assert lower.status_code == 200  # the scheme name is not case-sensitive


def test_host_header_check_when_limited_to_this_pc(fake_env):
    async def fn(c):
        evil = await c.post("/mcp", json=INIT, headers={**bearer(), "Host": "evil.example.com"})
        evil_port = await c.post("/mcp", json=INIT, headers={**bearer(), "Host": "evil.example.com:8765"})
        lookalike = await c.post("/mcp", json=INIT, headers={**bearer(), "Host": "127.0.0.1.evil.example.com"})
        lan = await c.post("/mcp", json=INIT, headers={**bearer(), "Host": "192.168.1.20:8765"})
        local = await c.post("/mcp", json=INIT, headers={**bearer(), "Host": "localhost:8765"})
        v6 = await c.post("/mcp", json=INIT, headers={**bearer(), "Host": "[::1]:8765"})
        origin = await c.post("/mcp", json=INIT, headers={**bearer(), "Origin": "https://evil.example.com"})
        return [evil, evil_port, lookalike, lan], [local, v6], origin

    refused, accepted, origin = serve(fake_env, fn)
    assert [r.status_code for r in refused] == [421, 421, 421, 421]
    assert [r.status_code for r in accepted] == [200, 200]
    assert origin.status_code == 403  # a web page on another site cannot call the connector


def test_allow_remote_accepts_other_hosts_but_still_needs_the_token(fake_env):
    async def fn(c):
        with_token = await c.post("/mcp", json=LIST, headers={**bearer(), "Host": "my-tunnel.example.com"})
        without = await c.post("/mcp", json=LIST, headers={**HEADERS, "Host": "my-tunnel.example.com"})
        wrong = await c.post("/mcp", json=LIST, headers={**bearer("nope"), "Host": "my-tunnel.example.com"})
        return with_token, without, wrong

    with_token, without, wrong = serve(fake_env, fn, allow_remote=True)
    assert with_token.status_code == 200 and with_token.json()["result"]["structuredContent"]["total"] == 3
    assert without.status_code == 401 and wrong.status_code == 401


def test_token_in_address_only_when_switched_on(fake_env):
    flag = {"on": False}

    async def fn(c):
        out = {}
        out["off"] = await c.post(f"/t/{TOKEN}/mcp", json=INIT, headers=HEADERS)
        flag["on"] = True
        out["on"] = await c.post(f"/t/{TOKEN}/mcp", json=INIT, headers=HEADERS)
        out["on_tool"] = await c.post(f"/t/{TOKEN}/mcp", json=LIST, headers=HEADERS)
        out["on_wrong"] = await c.post("/t/not-the-token/mcp", json=INIT, headers=HEADERS)
        out["on_empty"] = await c.post("/t//mcp", json=INIT, headers=HEADERS)
        out["on_no_path"] = await c.post(f"/t/{TOKEN}", json=INIT, headers=HEADERS)
        out["on_header_still_works"] = await c.post("/mcp", json=INIT, headers=bearer())
        out["on_plain_still_refused"] = await c.post("/mcp", json=INIT, headers=HEADERS)
        flag["on"] = False  # switching it off takes effect at once, without a restart
        out["off_again"] = await c.post(f"/t/{TOKEN}/mcp", json=INIT, headers=HEADERS)
        return out

    out = serve(fake_env, fn, url_flag=flag)
    codes = {k: r.status_code for k, r in out.items()}
    assert codes == {
        "off": 401, "on": 200, "on_tool": 200, "on_wrong": 401, "on_empty": 401, "on_no_path": 401,
        "on_header_still_works": 200, "on_plain_still_refused": 401, "off_again": 401,
    }
    assert out["on_tool"].json()["result"]["structuredContent"]["total"] == 3


def test_no_stored_token_means_everything_is_refused(fake_env):
    async def fn(c):
        return [
            await c.post("/mcp", json=INIT, headers=HEADERS),
            await c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer "}),
            await c.post("/mcp", json=INIT, headers={**HEADERS, "Authorization": "Bearer"}),
            await c.post("/t//mcp", json=INIT, headers=HEADERS),
        ]

    assert [r.status_code for r in serve(fake_env, fn, token="", url_flag={"on": True})] == [401, 401, 401, 401]


def test_token_is_compared_in_constant_time(fake_env, monkeypatch):
    calls = []
    real = http_app.hmac.compare_digest

    def spy(a, b):
        calls.append((len(a), len(b)))
        return real(a, b)

    monkeypatch.setattr(http_app.hmac, "compare_digest", spy)

    async def fn(c):
        await c.post("/mcp", json=INIT, headers=bearer("x"))
        await c.post("/mcp", json=INIT, headers=bearer())
        await c.post(f"/t/{TOKEN}/mcp", json=INIT, headers=HEADERS)

    serve(fake_env, fn, url_flag={"on": True})
    assert len(calls) == 3  # every decision goes through hmac.compare_digest
    assert all(a == b == 32 for a, b in calls)  # on digests of equal length, so the length does not leak either
    assert tokens_equal("abc", "abc") and not tokens_equal("abc", "abd") and not tokens_equal("", "") and not tokens_equal("x", "")
    assert tokens_equal(b"abc", "abc")


def test_token_is_never_logged(fake_env, caplog):
    caplog.set_level(logging.DEBUG)

    async def fn(c):
        await c.post("/mcp", json=INIT, headers=bearer())
        await c.post("/mcp", json=LIST, headers=bearer())
        await c.post("/mcp", json=INIT, headers=bearer("WRONGTOKENVALUE123"))
        await c.post(f"/t/{TOKEN}/mcp", json=LIST, headers=HEADERS)
        await c.post("/t/WRONGTOKENVALUE123/mcp", json=LIST, headers=HEADERS)
        await c.post("/mcp", json=INIT, headers={**bearer(), "Host": "evil.example.com"})

    serve(fake_env, fn, url_flag={"on": True})
    # "httpx" is this test's own client writing down the address it called; everything else is the server side.
    server_side = [r for r in caplog.records if r.name != "httpx"]
    text = "\n".join(f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in server_side)
    assert server_side
    assert TOKEN not in text and "WRONGTOKENVALUE123" not in text
    assert "Kickoff" not in "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("meetmerge"))


def test_bind_host_and_host_parsing():
    assert bind_host(False) == "127.0.0.1" and bind_host(True) == "0.0.0.0"
    for good in ("127.0.0.1", "127.0.0.1:8765", "localhost", "LOCALHOST:1", "[::1]", "[::1]:8765"):
        assert host_is_local(good), good
    for bad in ("", "evil.com", "127.0.0.1.evil.com", "localhost.evil.com:80", "127.0.0.1:80@evil.com", "[::1", "0.0.0.0", "192.168.0.2:8765", "127.0.0.1:abc"):
        assert not host_is_local(bad), bad


def test_cached_secret_follows_a_new_token_and_fails_closed():
    values = ["first"]
    clock = [100.0]

    def read():
        if values[0] == "boom":
            raise RuntimeError("credential store broken")
        return values[0]

    secret = CachedSecret(read, ttl=5.0)
    orig = http_app.time.monotonic
    http_app.time.monotonic = lambda: clock[0]
    try:
        assert secret() == "first"
        values[0] = "second"
        clock[0] += 1
        assert secret() == "first"  # still cached
        clock[0] += 5
        assert secret() == "second"
        values[0] = "boom"
        clock[0] += 6
        assert secret() == ""  # no token: the gate refuses everything
    finally:
        http_app.time.monotonic = orig


@pytest.mark.parametrize("kind", ["websocket"])
def test_other_connection_types_are_closed(fake_env, kind):
    app = build_http_app(fake_env.server, token=lambda: TOKEN)
    sent = []

    async def main():
        async def receive():
            return {"type": "websocket.connect"}

        async def send(message):
            sent.append(message)

        await app({"type": kind, "path": "/mcp", "headers": []}, receive, send)

    anyio.run(main)
    assert sent == [{"type": "websocket.close", "code": 1008}]
