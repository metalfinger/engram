"""Drive the REAL server over HTTP, the way a client does.

Every floor test in this suite pins `_speaker_key` to a fixed value, because the
key came from a live MCP session that direct function calls do not have. That made
the whole identity path untested: the suite stayed green whether or not a real
client could be told apart from another. This harness removes the pin — requests
go through uvicorn, the transport and the SDK's dispatch, and whatever key the
server derives is the key the assertions see.

One served app, two kinds of client, both the SDK's own:

  legacy — `initialize` handshake, then every request carries `mcp-session-id`
           (protocol revisions up to 2025-11-25)
  modern — no handshake, no session header; every request stands alone
           (revision 2026-07-28, the SDK client's default against this server)

`serve(stateless=...)` keeps its argument for the tests' readability: a
"stateless" test is one whose client holds no connection. The server is built
the same way for both, as production builds it — one endpoint answers both
revisions.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken
from mcp.types.version import LATEST_MODERN_VERSION

import engram_server.app as app_module


_TOKEN = "harness-token"


def authorize(monkeypatch: Any, *, subject: str, client_id: str) -> None:
    """Make every harness request arrive as `subject` on app install `client_id`.

    Tools read the caller through `app_module.get_access_token`, which the suite
    patches. But when the environment has OAuth credentials (the production
    checkout's .env does), the app is built WITH the bearer wall, so the request
    must also get past it: the provider is taught one token, which every harness
    client sends. With auth off the header is simply ignored."""
    from types import SimpleNamespace

    monkeypatch.setattr(
        app_module, "get_access_token",
        lambda: SimpleNamespace(subject=subject, client_id=client_id),
    )
    provider = app_module._provider
    if provider is not None:
        async def _load(token: str) -> AccessToken | None:
            if token != _TOKEN:
                return None
            return AccessToken(
                token=_TOKEN, client_id=client_id, scopes=["mcp"], expires_at=None,
                subject=subject,
            )

        monkeypatch.setattr(provider, "load_access_token", _load)


@asynccontextmanager
async def serve(*, stateless: bool = False, **app_options: Any):
    """Serve the app on an ephemeral local port; yields its /mcp URL."""
    # sse-starlette keeps a process-global "the server is exiting" flag, set when a
    # uvicorn server shuts down. Left set, every later server in this process
    # closes its SSE responses before writing them.
    from sse_starlette.sse import AppStatus

    AppStatus.should_exit = False
    app = app_module.build_http_app(json_response=True, **app_options)
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("test server did not start")
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        await task


class Conn:
    """One client. `legacy=True` handshakes and carries a session header."""

    def __init__(self, url: str, *, legacy: bool) -> None:
        self.url = url
        self.legacy = legacy
        # "auto" discovers first (`server/discover`) and only falls back to the
        # handshake on an older server — so against this server it IS the modern,
        # connectionless client; `open` asserts that rather than assuming it.
        self._http = httpx2.AsyncClient(
            headers={"authorization": f"Bearer {_TOKEN}"}, timeout=60.0
        )
        self._client = Client(
            streamable_http_client(url, http_client=self._http),
            mode="legacy" if legacy else "auto",
        )

    async def open(self) -> "Conn":
        await self._client.__aenter__()
        modern = self._client.protocol_version == LATEST_MODERN_VERSION
        assert modern is not self.legacy, (
            f"asked for {'legacy' if self.legacy else 'modern'}, "
            f"negotiated {self._client.protocol_version}"
        )
        return self

    async def call_raw(self, tool: str, **args: Any) -> Any:
        return await self._client.call_tool(tool, args)

    async def call(self, tool: str, **args: Any) -> dict[str, Any]:
        """Call a tool; return its decoded dict result (raises on a tool error)."""
        result = await self.call_raw(tool, **args)
        assert not result.is_error, f"{tool} failed: {result.content}"
        sc = result.structured_content
        if sc is not None:
            return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
        return json.loads(result.content[0].text)

    async def tool_schema(self, tool: str) -> dict[str, Any]:
        listing = await self._client.list_tools()
        for t in listing.tools:
            if t.name == tool:
                return t.input_schema
        raise AssertionError(f"no tool {tool}")

    @property
    def server_info(self) -> Any:
        return self._client.server_info

    async def close(self) -> None:
        await self._client.__aexit__(None, None, None)
        await self._http.aclose()


async def connect(url: str, *, legacy: bool) -> Conn:
    return await Conn(url, legacy=legacy).open()
