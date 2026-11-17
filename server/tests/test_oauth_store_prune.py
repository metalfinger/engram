"""Expired tokens leave the OAuth store instead of accumulating forever."""

import json

from mcp.server.auth.provider import AccessToken, RefreshToken

from engram_server.oauth.store import InMemoryOAuthStore


def _access(tok: str, expires_at):
    return AccessToken(token=tok, client_id="c", scopes=["mcp"], expires_at=expires_at)


def test_expired_access_tokens_are_pruned_and_live_ones_kept(tmp_path):
    path = str(tmp_path / "oauth.json")
    s = InMemoryOAuthStore(path=path)
    s.put_access(_access("dead-1", 100))
    s.put_access(_access("dead-2", 999))
    s.put_access(_access("live", 5000))
    s.put_access(_access("forever", None))
    s.put_refresh(RefreshToken(token="r-dead", client_id="c", scopes=["mcp"], expires_at=10))
    s.put_refresh(RefreshToken(token="r-forever", client_id="c", scopes=["mcp"]))

    assert s.prune_expired(now=1000) == 3

    assert s.get_access("dead-1") is None and s.get_access("dead-2") is None
    assert s.get_access("live") is not None and s.get_access("forever") is not None
    assert s.get_refresh("r-dead") is None and s.get_refresh("r-forever") is not None
    on_disk = json.loads((tmp_path / "oauth.json").read_text(encoding="utf-8"))
    assert sorted(on_disk["access"]) == ["forever", "live"], "the prune is persisted"


def test_pruning_nothing_reports_zero(tmp_path):
    s = InMemoryOAuthStore(path=str(tmp_path / "oauth.json"))
    s.put_access(_access("live", 5000))
    assert s.prune_expired(now=1000) == 0
    assert s.get_access("live") is not None
