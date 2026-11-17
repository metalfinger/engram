"""Speaker identity over the real transport — nothing here pins `_speaker_key`.

The claim under test: a client is the same speaker from one request to the next,
and two clients are two speakers, WHETHER OR NOT the client holds a connection.
The stateless half is the 2026-07-28 MCP revision's default shape. Each assertion
is a value the broken version cannot produce: a speaker row per call, or no rows
at all, both fail the exact counts below.
"""

from types import SimpleNamespace

import pytest

import engram_server.app as app_module
from engram_server.registry import StoreRegistry

from transport_harness import connect, serve

# One event loop for the module: the served app holds loop-bound state, and a
# second loop makes the SECOND test's server drop its first response.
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
    return registry


def _login(monkeypatch, client_id="app-install-1"):
    monkeypatch.setattr(
        app_module, "get_access_token",
        lambda: SimpleNamespace(subject="google:alice@example.com", client_id=client_id),
    )


def _speakers(registry) -> list[tuple[str, str]]:
    rows = registry.rooms._conn.execute(
        "SELECT speaker, name FROM room_speakers ORDER BY first_seen, speaker"
    ).fetchall()
    return [(str(r["speaker"]), str(r["name"] or "")) for r in rows]


async def test_stateful_connection_keeps_one_key(mu, monkeypatch):
    _login(monkeypatch)
    async with serve(stateless=False) as url:
        c = await connect(url, legacy=True)
        await c.call("kb_room_open", name="pairing", goal="identity")
        await c.call("kb_room_read", room="pairing")
        await c.call("kb_room_read", room="pairing")
        await c.close()
    assert len(_speakers(mu)) == 1


async def test_stateful_two_connections_are_two_keys(mu, monkeypatch):
    _login(monkeypatch)
    async with serve(stateless=False) as url:
        a = await connect(url, legacy=True)
        b = await connect(url, legacy=True)
        await a.call("kb_room_open", name="pairing", goal="identity")
        await a.call("kb_room_read", room="pairing")
        await b.call("kb_room_read", room="pairing")
        await a.close()
        await b.close()
    assert len(_speakers(mu)) == 2


@pytest.mark.xfail(strict=True, reason="stateless requests mint a speaker key per call")
async def test_stateless_unnamed_reads_make_one_speaker_row(mu, monkeypatch):
    _login(monkeypatch)
    async with serve(stateless=True) as url:
        c = await connect(url, legacy=False)
        await c.call("kb_room_open", name="pairing", goal="identity")
        for _ in range(5):
            await c.call("kb_room_read", room="pairing")
        await c.close()
    rows = _speakers(mu)
    assert len(rows) == 1, f"one app install is one voice, got {rows}"
    assert rows[0][0].startswith("c-")


@pytest.mark.xfail(strict=True, reason="stateless requests mint a speaker key per call")
async def test_stateless_named_is_stable(mu, monkeypatch):
    _login(monkeypatch)
    async with serve(stateless=True) as url:
        c = await connect(url, legacy=False)
        await c.call("kb_room_open", name="pairing", goal="identity")
        for i in range(3):
            await c.call("kb_room_post", room="pairing", message=f"turn {i}", speaker="mac")
        await c.close()
    named = [r for r in _speakers(mu) if r[1] == "mac"]
    assert len(named) == 1, _speakers(mu)
    assert named[0][0].startswith("n-")


async def test_stateless_two_names_are_two_voices(mu, monkeypatch):
    """Hiren's actual setup, on a stateless client: two sessions, one user, one
    machine. Names are the only thing that can tell them apart — and must."""
    _login(monkeypatch)
    async with serve(stateless=True) as url:
        c = await connect(url, legacy=False)
        await c.call("kb_room_open", name="pairing", goal="identity")
        await c.call("kb_room_post", room="pairing", message="parser is mine", speaker="mac")
        read = await c.call("kb_room_read", room="pairing", speaker="win")
        assert read["floor"]["is_you"] is True, read["floor"]
        out = await c.call("kb_room_post", room="pairing", message="tests are mine", speaker="win")
        assert out["floor"]["is_you"] is False
        back = await c.call("kb_room_read", room="pairing", speaker="mac")
        assert back["floor"]["is_you"] is True, back["floor"]
        await c.close()
    assert sorted(n for _, n in _speakers(mu) if n) == ["mac", "win"]


@pytest.mark.xfail(strict=True, reason="stateless requests mint a speaker key per call")
async def test_stateless_nameless_tool_uses_last_announced_name(mu, monkeypatch):
    """kb_rooms carries no speaker. After this install announced itself as 'mac',
    a nameless call must land on mac's key — not a second identity beside it."""
    _login(monkeypatch)
    async with serve(stateless=True) as url:
        c = await connect(url, legacy=False)
        await c.call("kb_room_open", name="pairing", goal="identity")
        await c.call("kb_room_post", room="pairing", message="hello", speaker="mac")
        await c.call("kb_room_read", room="pairing")
        await c.close()
    assert [n for _, n in _speakers(mu)] == ["mac"], _speakers(mu)


async def test_identity_plumbing_stays_out_of_tool_schemas(mu, monkeypatch):
    _login(monkeypatch)
    async with serve(stateless=False) as url:
        c = await connect(url, legacy=True)
        props = (await c.tool_schema("kb_room_post"))["properties"]
        await c.close()
    assert "ctx" not in props
    assert "speaker" in props
