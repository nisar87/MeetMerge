"""Spike 06 client: checks stdio (via the SDK client) and HTTP (no token -> 401, token -> tools work)."""
import asyncio, subprocess, sys, time, json
import httpx

PORT, TOKEN = 8799, "spike-token-123"

async def stdio_check():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(command=sys.executable, args=["spikes/06_mcp_server.py", "stdio"])
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            prompts = await s.list_prompts()
            res = await s.call_tool("list_meetings", {"limit": 5})
            print("STDIO tools:", [t.name for t in tools.tools], "prompts:", [p.name for p in prompts.prompts])
            print("STDIO call structured:", res.structured_content if hasattr(res, "structured_content") else getattr(res, "structuredContent", None))

def http_check():
    proc = subprocess.Popen([sys.executable, "spikes/06_mcp_server.py", "http", str(PORT), TOKEN])
    try:
        url = f"http://127.0.0.1:{PORT}/mcp"
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "spike", "version": "0"}}}
        hdr = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        for _ in range(50):
            try:
                r = httpx.post(url, json=body, headers=hdr, timeout=2); break
            except httpx.TransportError: time.sleep(0.2)
        print("HTTP no token:", r.status_code, r.text[:80])
        r = httpx.post(url, json=body, headers={**hdr, "Authorization": "Bearer wrong"}); print("HTTP wrong token:", r.status_code)
        r = httpx.post(url, json=body, headers={**hdr, "Authorization": f"Bearer {TOKEN}"})
        print("HTTP good token:", r.status_code, r.text[:300])
        r = httpx.post(url, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "list_meetings", "arguments": {}}},
                       headers={**hdr, "Authorization": f"Bearer {TOKEN}", "MCP-Protocol-Version": "2025-06-18"})
        print("HTTP tools/call:", r.status_code, r.text[:300])
        r = httpx.post(url, json=body, headers={**hdr, "Authorization": f"Bearer {TOKEN}", "Host": "evil.example.com"})
        print("HTTP bad Host header (DNS rebinding check):", r.status_code, r.text[:80])
    finally:
        proc.terminate()

asyncio.run(stdio_check())
http_check()
