"""Drive the REAL server over HTTP, the way a client does.

Every floor test in this suite pins `_speaker_key` to a fixed value, because the
key came from a live MCP session that direct function calls do not have. That made
the whole identity path untested: the suite stayed green whether or not a real
client could be told apart from another. This harness removes the pin — requests
go through uvicorn, the transport and the SDK's dispatch, and whatever key the
server derives is the key the assertions see.

Raw JSON-RPC over httpx rather than the SDK client, so the harness can say
exactly which kind of client it is being:

  legacy    — initialize handshake, then every request carries `mcp-session-id`
  stateless — no handshake, no session header; each request stands alone

The SDK-version-specific parts (how the app is built in each mode) live in
`_build_app` and nowhere else.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any

import httpx
import uvicorn

import engram_server.app as app_module

_PROTOCOL = "2025-06-18"
_TOKEN = "harness-token"


def authorize(monkeypatch: Any, *, subject: str, client_id: str) -> None:
    """Make every harness request arrive as `subject` on app install `client_id`.

    Tools read the caller through `app_module.get_access_token`, which the suite
    patches. But when the environment has OAuth credentials (the production
    checkout's .env does), the app is built WITH the bearer wall, so the request
    must also get past it: the provider is taught one token, which every harness
    client sends. With auth off the header is simply ignored."""
    from types import SimpleNamespace

    from mcp.server.auth.provider import AccessToken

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


def _build_app(*, stateless: bool) -> Any:
    mcp = app_module.mcp
    # One session manager can only be run once; each served app needs a fresh one.
    mcp._session_manager = None
    mcp.settings.stateless_http = stateless
    # Plain JSON responses: identity does not depend on response framing, and it
    # keeps sse-starlette's process-global shutdown state out of a suite that
    # starts and stops many servers.
    mcp.settings.json_response = True
    return mcp.streamable_http_app()


@asynccontextmanager
async def serve(*, stateless: bool):
    """Serve the app on an ephemeral local port; yields its base URL."""
    # sse-starlette keeps a process-global "the server is exiting" flag, set when a
    # uvicorn server shuts down. Left set, every later server in this process
    # closes its SSE responses before writing them.
    from sse_starlette.sse import AppStatus

    AppStatus.should_exit = False
    app = _build_app(stateless=stateless)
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
        app_module.mcp._session_manager = None
        app_module.mcp.settings.stateless_http = False
        app_module.mcp.settings.json_response = False


def _parse(resp: httpx.Response) -> dict[str, Any]:
    """A JSON-RPC response arrives as plain JSON or as one SSE `data:` event."""
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                msg = json.loads(line[5:].strip())
                if "result" in msg or "error" in msg:
                    return msg
        raise AssertionError(f"no JSON-RPC response in SSE body: {resp.text[:300]}")
    return resp.json()


class Conn:
    """One client. `legacy=True` handshakes and carries a session header."""

    def __init__(self, url: str, *, legacy: bool) -> None:
        self.url = url
        self.legacy = legacy
        self.session_id = ""
        self._id = 0
        self._http = httpx.AsyncClient(timeout=30.0)

    def _headers(self) -> dict[str, str]:
        h = {
            "accept": "application/json, text/event-stream",
            "content-type": "application/json",
            "mcp-protocol-version": _PROTOCOL,
            "authorization": f"Bearer {_TOKEN}",
        }
        if self.session_id:
            h["mcp-session-id"] = self.session_id
        return h

    async def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        resp = await self._http.post(
            self.url,
            headers=self._headers(),
            json={"jsonrpc": "2.0", "id": self._id, "method": method, "params": params},
        )
        assert resp.status_code == 200, f"{method} -> HTTP {resp.status_code}: {resp.text[:300]}"
        if not self.session_id:
            self.session_id = resp.headers.get("mcp-session-id", "") if self.legacy else ""
        return _parse(resp)

    async def open(self) -> "Conn":
        if self.legacy:
            out = await self._rpc("initialize", {
                "protocolVersion": _PROTOCOL,
                "capabilities": {},
                "clientInfo": {"name": "harness", "version": "0"},
            })
            assert "result" in out, out
            assert self.session_id, "a stateful server must hand a legacy client a session id"
            await self._http.post(
                self.url, headers=self._headers(),
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
        return self

    async def call(self, tool: str, **args: Any) -> dict[str, Any]:
        """Call a tool; return its decoded dict result (raises on a tool error)."""
        out = await self._rpc("tools/call", {"name": tool, "arguments": args})
        assert "result" in out, f"{tool} -> {out}"
        result = out["result"]
        assert not result.get("isError"), f"{tool} failed: {result.get('content')}"
        if result.get("structuredContent") is not None:
            sc = result["structuredContent"]
            return sc.get("result", sc) if isinstance(sc, dict) else sc
        return json.loads(result["content"][0]["text"])

    async def tool_schema(self, tool: str) -> dict[str, Any]:
        out = await self._rpc("tools/list", {})
        for t in out["result"]["tools"]:
            if t["name"] == tool:
                return t["inputSchema"]
        raise AssertionError(f"no tool {tool}")

    async def close(self) -> None:
        await self._http.aclose()


async def connect(url: str, *, legacy: bool) -> Conn:
    return await Conn(url, legacy=legacy).open()
