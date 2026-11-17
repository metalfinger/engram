"""Two accounts, one thread name: neither may see the other's floor.

A thread's transcript is per brain, but its floor state lives in the shared
database under a room name. Named from the thread alone, two accounts shared it —
speakers, timestamps and read marks crossed the tenant boundary. Found live with
two real accounts on 2026-11-17.
"""

from types import SimpleNamespace

import pytest

import engram_server.app as app_module
from engram_server import thread_floor
from engram_server.registry import StoreRegistry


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
    for h, e in (("alice", "alice@example.com"), ("bob", "bob@example.com")):
        inv = registry.tenancy.create_invite(e)
        registry.tenancy.accept_invite(inv.token, h, e, "google", f"google:{e}")
    return registry


def _as(monkeypatch, who: str) -> None:
    monkeypatch.setattr(
        app_module, "get_access_token",
        lambda: SimpleNamespace(subject=f"google:{who}@example.com", client_id=f"{who}-app"),
    )


def _names(floor: dict) -> list[str]:
    return sorted(s["name"] for s in floor["speakers"])


@pytest.mark.asyncio
async def test_same_thread_name_in_two_accounts_keeps_two_floors(mu, monkeypatch):
    _as(monkeypatch, "alice")
    await app_module.kb_thread_post("deploy", "alice-laptop", "shipping tonight")

    _as(monkeypatch, "bob")
    read = await app_module.kb_thread_read("deploy", sender="bob-probe")
    assert read["status"] == "none", "bob has no thread called deploy"
    assert not read.get("floor"), "bob must not be handed alice's floor: %r" % read.get("floor")

    posted = await app_module.kb_thread_post("deploy", "bob-desktop", "my own deploy thread")
    assert _names(posted["floor"]) == ["bob-desktop"]

    _as(monkeypatch, "alice")
    mine = await app_module.kb_thread_read("deploy", sender="alice-laptop")
    assert _names(mine["floor"]) == ["alice-laptop"], "and alice never sees bob"


@pytest.mark.asyncio
async def test_the_first_account_keeps_the_plain_name_the_second_is_scoped(mu, monkeypatch):
    """Existing shadow rooms must stay where they are: nothing is renamed."""
    _as(monkeypatch, "alice")
    await app_module.kb_thread_post("deploy", "alice-laptop", "one")
    _as(monkeypatch, "bob")
    await app_module.kb_thread_post("deploy", "bob-desktop", "two")

    alice = mu.tenancy.user_by_handle("alice")
    bob = mu.tenancy.user_by_handle("bob")
    a = thread_floor.find(mu.rooms, alice.id, "deploy")
    b = thread_floor.find(mu.rooms, bob.id, "deploy")
    assert a.name == "thread--deploy"
    assert b.name == f"thread--u{bob.id}--deploy"
    assert a.id != b.id
    assert thread_floor.thread_name(b.name, bob.id) == "deploy"
    assert thread_floor.thread_name(a.name, alice.id) == "deploy"


def test_a_scoped_looking_name_owned_by_someone_else_is_not_yours(mu):
    """Ownership is the check, not the spelling. Alice may legally name a thread
    'u2--deploy'; that must not hand her bob's floor for 'deploy'."""
    alice = mu.tenancy.user_by_handle("alice")
    bob = mu.tenancy.user_by_handle("bob")
    # bob's 'deploy' is forced onto the scoped name by alice holding the plain one
    thread_floor.find_or_create(mu.rooms, alice.id, "deploy")
    bobs = thread_floor.find_or_create(mu.rooms, bob.id, "deploy")
    assert bobs.name == f"thread--u{bob.id}--deploy"

    looks_like_bobs = f"u{bob.id}--deploy"
    assert thread_floor.find(mu.rooms, alice.id, looks_like_bobs) is None
    hers = thread_floor.find_or_create(mu.rooms, alice.id, looks_like_bobs)
    assert hers is None or hers.id != bobs.id
