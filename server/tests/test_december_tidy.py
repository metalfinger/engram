"""Fixes from the December 2026 log review: each one was found in production logs."""
from __future__ import annotations

import importlib.util
import io
import json
import logging
import urllib.error
from pathlib import Path

import pytest

from engram_server import doctor, scheduler
from engram_server.config import Settings
from engram_server.kbstore import KBStore
from engram_server.errors import GitError
from tests import transport_harness as th

SDK_LOG = "mcp.server.mcpserver.server"


@pytest.fixture
async def store(settings: Settings) -> KBStore:
    s = KBStore(settings)
    await s.start()
    return s


HOOK = Path(__file__).resolve().parents[2] / "hooks" / "engram_statusline.py"


@pytest.fixture()
def statusline(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("engram_statusline_under_test", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "CACHE", str(tmp_path / "status-cache.json"))
    monkeypatch.setattr(mod, "_credentials", lambda: ("https://example.invalid", "tok"))
    monkeypatch.setattr(mod, "_parent_output", lambda raw: "")
    return mod


def _reject(code):
    def urlopen(req, **kw):
        raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO(b""))
    return urlopen


def _render(mod, monkeypatch, capsys):
    spawned = []
    monkeypatch.setattr(mod, "_spawn_refresh", spawned.append)
    monkeypatch.setattr(mod.sys, "argv", ["engram_statusline.py"])
    monkeypatch.setattr(mod.sys, "stdin", io.StringIO(json.dumps({"session_id": "s1"})))
    mod.main()
    return capsys.readouterr().out, spawned


def test_rejected_token_is_shown_and_not_retried_every_render(statusline, monkeypatch, capsys):
    Path(statusline.CACHE).write_text(json.dumps({"at": 0, "your_turn": ["old-room"]}))
    monkeypatch.setattr("urllib.request.urlopen", _reject(401))
    statusline._refresh("s1")

    cached = json.loads(Path(statusline.CACHE).read_text())
    assert cached["auth_failed"] == 401
    assert "your_turn" not in cached, "state from before the rejection must not be shown as current"

    out, spawned = _render(statusline, monkeypatch, capsys)
    assert "sign-in expired" in out and "old-room" not in out
    assert spawned == [], "a rejected token must not be retried on the next render"

    # ...but it is retried once the back-off has passed, so a renewed token recovers alone.
    cached["at"] -= statusline.AUTH_RETRY_AFTER + 1
    Path(statusline.CACHE).write_text(json.dumps(cached))
    _, spawned = _render(statusline, monkeypatch, capsys)
    assert spawned == ["s1"]


def test_a_server_error_does_not_claim_the_sign_in_expired(statusline, monkeypatch, capsys):
    Path(statusline.CACHE).write_text(json.dumps({"at": 0, "your_turn": ["room"]}))
    monkeypatch.setattr("urllib.request.urlopen", _reject(502))
    statusline._refresh("s1")
    assert "auth_failed" not in json.loads(Path(statusline.CACHE).read_text())
    out, spawned = _render(statusline, monkeypatch, capsys)
    assert "sign-in expired" not in out and spawned == ["s1"]


async def test_doctor_is_not_failed_by_someone_elses_commit(store, monkeypatch) -> None:
    """HEAD moving while the doctor runs is another session writing, not the doctor."""
    real = store.kb_projects

    async def projects_while_another_session_writes():
        await store.kb_write("projects/alt/notes/concurrent.md", "---\ntype: note\ntitle: C\n---\n\nbody [x](../context.md)\n", "another session writes", "a concurrent note")
        return await real()

    monkeypatch.setattr(store, "kb_projects", projects_while_another_session_writes)
    report = await doctor.run_doctor(store.settings, store)
    verdict = {c["name"]: c["status"] for c in report["checks"]}
    assert verdict["projects"] == "pass", [c for c in report["checks"] if c["name"] == "projects"]
    assert store.repo.head_sha().strip() != report["head"], "HEAD must really have moved"
    assert verdict["no-commit"] == "pass", report["checks"]


async def test_doctor_still_fails_when_its_own_roundtrip_commits(store, monkeypatch) -> None:
    def commit_now():
        (store.repo.path / "stray.md").write_text("x")
        store.repo.run("add", "stray.md")
        store.repo.run("commit", "-m", "stray")

    async def fake():
        commit_now()
        return doctor._check("okf-roundtrip", "pass", "x")

    monkeypatch.setattr(doctor, "_roundtrip_check", fake)
    report = await doctor.run_doctor(store.settings, store)
    verdict = {c["name"]: c["status"] for c in report["checks"]}
    assert verdict["no-commit"] == "fail"


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "modern"])
async def test_a_refused_call_tells_the_caller_why(monkeypatch, caplog, store, legacy) -> None:
    """The message is the point of a KBError. The SDK withholds the text of any exception
    it does not know, so from mcp 2.x callers saw only "Error executing tool kb_x"."""
    from engram_server import app

    async def temp_brain():  # the default store is the machine's real brain checkout
        return store

    monkeypatch.setattr(app, "current_store", temp_brain)
    th.authorize(monkeypatch, subject="github:refused", client_id="client-refused")
    async with th.serve() as url:
        conn = await th.connect(url, legacy=legacy)
        try:
            with caplog.at_level(logging.INFO, logger=SDK_LOG):
                got = await conn.call_raw("kb_append_log", project="not/an-id", entry="x")
        finally:
            await conn.close()
    assert got.is_error
    assert "Invalid project id" in got.content[0].text and "kb_projects" in got.content[0].text
    lines = [r for r in caplog.records if r.name == SDK_LOG and "kb_append_log" in r.getMessage()]
    assert [r.levelname for r in lines] == ["INFO"] and not lines[0].exc_info


async def test_a_git_failure_reaches_the_caller_and_stays_loud_in_the_log(monkeypatch, caplog) -> None:
    from engram_server import app

    async def broken():
        raise GitError("git pull failed")

    monkeypatch.setattr(app, "current_store", broken)
    app._install_sdk_log_filter()
    th.authorize(monkeypatch, subject="github:refused", client_id="client-refused")
    async with th.serve() as url:
        conn = await th.connect(url, legacy=False)
        try:
            with caplog.at_level(logging.INFO, logger=SDK_LOG):
                got = await conn.call_raw("kb_append_log", project="demo", entry="x")
        finally:
            await conn.close()
    assert got.is_error and "git pull failed" in got.content[0].text
    lines = [r for r in caplog.records if r.name == SDK_LOG and "kb_append_log" in r.getMessage()]
    assert [r.levelname for r in lines] == ["ERROR"] and lines[0].exc_info


def test_a_job_switched_off_does_not_warn(caplog) -> None:
    with caplog.at_level(logging.WARNING):
        assert scheduler._parse_hhmm("") is None
        assert caplog.records == []
        assert scheduler._parse_hhmm("25:00") is None
        assert len(caplog.records) == 1
