"""What the move to mcp 2.x must not change for a client.

These go through the real transport (see transport_harness) because each one is a
behaviour the SDK owns and changed between major versions: which protocol
revisions connect, what a failed tool looks like on the wire, how big a request
may be, what version the server says it is. A direct function call cannot observe
any of them.
"""

import pytest

import engram_server.app as app_module
from engram_server.registry import StoreRegistry
from engram_server.version import SERVER_VERSION

from transport_harness import authorize, connect, serve

pytestmark = pytest.mark.asyncio(loop_scope="module")


@pytest.fixture()
def mu(settings, tmp_path, monkeypatch):
    s = settings.model_copy(update={
        "multiuser": True,
        "users_root": str(tmp_path / "users"),
        "tenancy_db_path": str(tmp_path / "engram.db"),
    })
    registry = StoreRegistry(s)
    monkeypatch.setattr(app_module, "registry", registry)
    monkeypatch.setattr(app_module, "settings", s)
    monkeypatch.setattr(app_module, "_presence_last", {})
    inv = registry.tenancy.create_invite("alice@example.com")
    registry.tenancy.accept_invite(
        inv.token, "alice", "alice@example.com", "google", "google:alice@example.com"
    )
    authorize(monkeypatch, subject="google:alice@example.com", client_id="install-1")
    return registry


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy-handshake", "modern-2026-07-28"])
async def test_both_protocol_revisions_connect_and_list_tools(mu, legacy):
    """One endpoint serves clients from before and after the stateless revision."""
    async with serve() as url:
        c = await connect(url, legacy=legacy)
        schema = await c.tool_schema("kb_load")
        info = c.server_info
        await c.close()
    assert "project" in schema["properties"]
    assert info is not None and info.name == "engram"
    assert info.version == SERVER_VERSION, "2.x reports '' unless the version is passed"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy-handshake", "modern-2026-07-28"])
async def test_kb_error_reaches_client_as_tool_error(mu, legacy):
    """A refusal is something the MODEL must read and react to. If it surfaced as a
    protocol error the host would show a failed call and the model would learn
    nothing about why."""
    async with serve() as url:
        c = await connect(url, legacy=legacy)
        result = await c.call_raw("kb_room_read", room="no-such-room")
        await c.close()
    assert result.is_error is True
    text = " ".join(getattr(b, "text", "") for b in result.content)
    assert "no-such-room" in text or "room" in text.lower(), text


async def test_large_body_is_accepted(mu):
    """1.x had no request-size cap; 2.x defaults to 4 MiB. Whole documents travel
    in one call (imports, HTML artifacts), so the server raises the cap."""
    big = "x" * (5 * 1024 * 1024)
    async with serve() as url:
        c = await connect(url, legacy=True)
        await c.call("kb_room_open", name="big", goal="size")
        result = await c.call_raw("kb_room_post", room="big", message=big, speaker="mac")
        await c.close()
    # Reaching the tool is the point: whatever it says about a 5 MiB turn, it was
    # the tool that answered, not the transport refusing the request.
    assert result.content, "the tool produced a result"


async def test_the_default_cap_would_have_refused_that_body(mu):
    """The control for the test above: with the SDK's own default the same call
    never reaches the tool. Without this, 'large body is accepted' would pass even
    if the override were deleted and the default happened to be generous."""
    big = "x" * (5 * 1024 * 1024)
    async with serve(max_request_body_size=4 * 1024 * 1024) as url:
        c = await connect(url, legacy=True)
        await c.call("kb_room_open", name="big", goal="size")
        with pytest.raises(Exception):  # noqa: B017, PT011 — transport-level refusal
            await c.call_raw("kb_room_post", room="big", message=big, speaker="mac")
        try:
            await c.close()
        except Exception:  # noqa: BLE001 — the connection may already be broken
            pass


async def test_the_bearer_wall_and_oauth_discovery_survive_the_upgrade(mu, monkeypatch):
    """Every connector finds its way in through these three responses. They are
    served by the SDK's auth routes, which changed in 2.x (issuer without a
    trailing slash, registration echoing metadata), so they are pinned here.
    Only meaningful when the app was built with OAuth (credentials in the env)."""
    if app_module._provider is None:
        pytest.skip("app built without OAuth in this environment")
    import httpx2

    from engram_server.oauth.store import InMemoryOAuthStore

    # A throwaway store: in the production checkout the real one is a file on
    # disk, and a test must never register a client into it.
    monkeypatch.setattr(app_module._provider, "store", InMemoryOAuthStore(path=None))

    async with serve() as url:
        base = url.rsplit("/mcp", 1)[0]
        async with httpx2.AsyncClient(timeout=30.0) as http:
            unauth = await http.post(
                url,
                headers={"accept": "application/json, text/event-stream",
                         "content-type": "application/json"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
            meta = await http.get(f"{base}/.well-known/oauth-authorization-server")
            reg = await http.post(f"{base}/register", json={
                "client_name": "contract-test",
                "redirect_uris": ["http://127.0.0.1:9/callback"],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            })
    assert unauth.status_code == 401
    assert "bearer" in unauth.headers.get("www-authenticate", "").lower()
    assert meta.status_code == 200
    doc = meta.json()
    assert doc["registration_endpoint"].endswith("/register")
    assert "S256" in doc["code_challenge_methods_supported"]
    assert reg.status_code in (200, 201), reg.text
    assert reg.json()["client_id"]
