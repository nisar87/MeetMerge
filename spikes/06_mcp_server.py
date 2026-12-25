"""Spike 06: mcp 2.x MCPServer with one tool + one prompt.
  python spikes/06_mcp_server.py stdio          -> stdio server
  python spikes/06_mcp_server.py http PORT TOKEN -> streamable HTTP on 127.0.0.1 with bearer check (ASGI wrapper)
"""
import hmac, sys
from mcp.server.mcpserver import MCPServer

server = MCPServer("meetmerge-spike", version="0.0.1", log_level="WARNING")

@server.tool()
def list_meetings(limit: int = 20) -> dict:
    """List meetings, newest first."""
    return {"meetings": [{"id": 1, "title": "Spike meeting"}][:limit], "total": 1}

@server.prompt()
def default_summary(meeting_id: int) -> str:
    """Default summary template."""
    return f"Summarise meeting {meeting_id}."

class BearerGate:
    """Pure ASGI wrapper: 401 unless 'Authorization: Bearer <token>' matches."""
    def __init__(self, app, token: str):
        self.app, self.token = app, token.encode()
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            auth = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(auth, b"Bearer " + self.token):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"www-authenticate", b"Bearer"), (b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await self.app(scope, receive, send)

if __name__ == "__main__":
    if sys.argv[1] == "stdio":
        server.run("stdio")
    else:
        import uvicorn
        app = server.streamable_http_app(json_response=True, stateless_http=True)
        uvicorn.run(BearerGate(app, sys.argv[3]), host="127.0.0.1", port=int(sys.argv[2]), log_level="warning")
