"""The living-office backend: /brain/api/office.json, /brain/api/session/{sid}, /brain/office.

These exercise the JSON derivations end-to-end over a REAL git checkout (the ``gitrepo``
fixture clones the brain skeleton), since the activity feed and the dossier timeline are
``git log`` / ``git show`` derived. Files are seeded on disk and committed with the exact
commit-message grammar the server itself uses, so the path->kind and subject->actor maps
are tested against the shapes they will actually meet in production.
"""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.testclient import TestClient

from engram_server.config import Settings
from engram_server.explorer import register as register_explorer
from engram_server.gitops import GitRepo

GITHUB = "https://github.com/metalfinger/engram.git"


def _client(settings: Settings) -> TestClient:
    mcp = MCPServer("test-office")
    register_explorer(mcp, settings)
    app = Starlette(routes=mcp._custom_starlette_routes)
    return TestClient(app)


def _open(settings: Settings) -> Settings:
    return settings.model_copy(update={"dev_no_access": True})


def _git(brain: Path, *args: str) -> None:
    proc = subprocess.run(
        ["git", "-C", str(brain), *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"


def _commit(brain: Path, rel: str, content: str, message: str, when: str | None = None) -> None:
    """Write ``rel`` under the checkout and commit it with ``message`` (no push).

    ``when`` (ISO) backdates the author + committer date so history-gap heuristics
    (the returning-employee flag) can be exercised deterministically.
    """
    target = brain / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    _git(brain, "add", "-A", "--", rel)
    env = None
    if when is not None:
        import os

        env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    proc = subprocess.run(
        ["git", "-C", str(brain), "commit", "-m", message],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    assert proc.returncode == 0, f"git commit failed: {proc.stderr}"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _updated(delta_min: float) -> str:
    return (_now() + dt.timedelta(minutes=delta_min)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _presence_doc(
    sid: str,
    *,
    name: str,
    status: str,
    updated: str,
    working_on: str = "Building the office",
    repo: str = "engram",
    branch: str = "main",
    project: str = "engram",
    host: str = "my-pc",
) -> str:
    return "\n".join(
        [
            "---",
            "type: presence",
            f"session: {sid}",
            f"name: {name}",
            f"status: {status}",
            f"working_on: {working_on}",
            f"repo: {repo}",
            f"branch: {branch}",
            f'repo_remote: "{GITHUB}"',
            'cwd: "C:/code/engram"',
            f"project: {project}",
            f"host: {host}",
            f"updated: {updated}",
            "---",
            "",
            f"# {name}",
            "",
        ]
    )


def _thread_files(brain: Path, tid: str, sender: str, message: str) -> None:
    _commit(
        brain,
        f"threads/{tid}/thread.md",
        "---\ntype: thread\nstatus: open\ntopic: Roll call\n"
        f"participants:\n  - {sender}\n  - bob\n---\n\n# Roll call\n",
        f"thread: {tid} {sender} opened",
    )
    _commit(
        brain,
        f"threads/{tid}/turns/2026-07-09T120000-{sender}.md",
        f"---\ntype: thread-turn\nsender: {sender}\ntimestamp: 2026-07-09T12:00:00+00:00\n"
        f"seq: 1\n---\n\n{message}\n",
        f"thread: {tid} {sender} posted",
    )


def _seed_repo(settings: Settings) -> None:
    """Give the checkout a real .git so office_api's git log/show have history."""
    repo = GitRepo(
        path=settings.brain_path,
        remote=settings.brain_remote,
        branch=settings.brain_branch,
        ssh_key=settings.deploy_key_path,
        author=(settings.git_author_name, settings.git_author_email),
        timeout=settings.git_timeout,
    )
    repo.ensure_clone()


# ------------------------------------------------------------ office.json


def test_office_json_shape_and_seeded_session(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/alice-cc.md",
        _presence_doc("alice-cc", name="Alice-CC", status="working", updated=_updated(-2)),
        "workspace: presence alice-cc (working)",
    )
    resp = _client(_open(settings)).get("/brain/api/office.json")
    assert resp.status_code == 200
    body = resp.json()
    assert set(("now", "sessions", "recent", "rooms", "threads", "activity")) <= set(body)
    assert isinstance(body["sessions"], list)
    assert isinstance(body["recent"], list)
    row = next(s for s in body["sessions"] if s["session"] == "alice-cc")
    assert row["name"] == "Alice-CC"
    assert row["status"] == "working"
    assert row["repo"] == "engram"
    assert row["branch"] == "main"
    assert row["repo_remote"] == GITHUB
    assert row["live"] is True
    assert isinstance(row["age_sec"], int) and row["age_sec"] >= 0


def test_office_json_thread_with_last_turn(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _thread_files(brain, "roll-call", "alice", "Who's on deck today?")
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    thread = next(t for t in body["threads"] if t["thread"] == "roll-call")
    assert thread["status"] == "open"
    assert thread["topic"] == "Roll call"
    assert thread["turn_count"] == 1
    assert thread["last_turn"] is not None
    assert thread["last_turn"]["sender"] == "alice"
    assert "Who's on deck today?" in thread["last_turn"]["message"]


def test_office_json_activity_maps_kind_from_paths(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/bob-cc.md",
        _presence_doc("bob-cc", name="Bob-CC", status="idle", updated=_updated(-1)),
        "workspace: presence bob-cc (idle)",
    )
    _thread_files(brain, "standup", "bob", "Standing up the office backend.")
    events = _client(_open(settings)).get("/brain/api/office.json").json()["activity"]
    assert events, "activity feed should not be empty over a real repo"
    kinds = {e["kind"] for e in events}
    assert "presence" in kinds
    assert "thread" in kinds
    # actor + summary derived from the commit subject grammar
    presence_ev = next(e for e in events if e["kind"] == "presence")
    assert presence_ev["session"] == "bob-cc"
    thread_ev = next(e for e in events if e["kind"] == "thread")
    assert thread_ev["session"] == "bob"
    assert "standup" in thread_ev["summary"]


# ------------------------------------------------------------ session dossier


def test_session_dossier_timeline_and_current(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    # Two commits to the same presence file → a resume with a status change.
    _commit(
        brain,
        "workspace/presence/alice-cc.md",
        _presence_doc("alice-cc", name="Alice-CC", status="working", updated=_updated(-30)),
        "workspace: presence alice-cc (working)",
    )
    _commit(
        brain,
        "workspace/presence/alice-cc.md",
        _presence_doc("alice-cc", name="Alice-CC", status="blocked", updated=_updated(-2)),
        "workspace: presence alice-cc (blocked)",
    )
    body = _client(_open(settings)).get("/brain/api/session/alice-cc").json()
    assert body["session"] == "alice-cc"
    assert body["current"] is not None
    assert body["current"]["status"] == "blocked"
    assert body["first_seen"]
    assert "engram" in body["repos_touched"]
    kinds = [e["kind"] for e in body["timeline"]]
    assert "appeared" in kinds
    assert "status" in kinds
    # reverse-chron: the newest event is first
    ts = [e["ts"] for e in body["timeline"]]
    assert ts == sorted(ts, reverse=True)


def test_session_dossier_unknown_sid_404(settings: Settings) -> None:
    _seed_repo(settings)
    resp = _client(_open(settings)).get("/brain/api/session/nobody-here")
    assert resp.status_code == 404
    assert resp.json() == {"error": "not found"}


def test_session_dossier_traversal_sid_404(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    # A real file that a traversal would try to reach — must never be served.
    _commit(
        brain,
        "workspace/presence/alice-cc.md",
        _presence_doc("alice-cc", name="Alice-CC", status="working", updated=_updated(-1)),
        "workspace: presence alice-cc (working)",
    )
    client = _client(_open(settings))
    for evil in ("..", "../alice-cc", "..%2falice-cc", "Alice-CC", "a/b", "a.b"):
        resp = client.get(f"/brain/api/session/{evil}")
        assert resp.status_code == 404, f"{evil!r} should 404, got {resp.status_code}"


# ------------------------------------------------------------ rooms + returning


def _iso_at(delta_min: float) -> str:
    return (_now() + dt.timedelta(minutes=delta_min)).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def test_session_with_project_lands_in_that_room(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/dev-a.md",
        _presence_doc("dev-a", name="Dev-A", status="working", updated=_updated(-1),
                      project="engram", repo="engram"),
        "workspace: presence dev-a (working)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "dev-a")
    assert row["room"] == "engram"
    assert row["room_kind"] == "project"
    # the room also appears in the top-level rooms list
    room = next(r for r in body["rooms"] if r["id"] == "engram")
    assert room["kind"] == "project"


def test_session_repo_matches_known_project_room(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    # A known project dir with a human title; the session declares only a matching repo.
    _commit(
        brain,
        "projects/myproj/context.md",
        "---\ntype: project\ntitle: My Project\n---\n\n# My Project\n",
        "kb: seed myproj",
    )
    _commit(
        brain,
        "workspace/presence/dev-b.md",
        _presence_doc("dev-b", name="Dev-B", status="working", updated=_updated(-1),
                      project="", repo="myproj"),
        "workspace: presence dev-b (working)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "dev-b")
    assert row["room"] == "myproj"
    assert row["room_kind"] == "project"
    assert row["room_label"] == "My Project"


def test_session_repo_not_a_project_is_repo_room(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/dev-c.md",
        _presence_doc("dev-c", name="Dev-C", status="working", updated=_updated(-1),
                      project="", repo="randomtool"),
        "workspace: presence dev-c (working)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "dev-c")
    assert row["room"] == "randomtool"
    assert row["room_kind"] == "repo"
    assert row["room_label"] == "randomtool"


def test_session_neither_project_nor_repo_is_unassigned(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/dev-d.md",
        _presence_doc("dev-d", name="Dev-D", status="available", updated=_updated(-1),
                      project="", repo=""),
        "workspace: presence dev-d (available)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "dev-d")
    assert row["room"] == "unassigned"
    assert row["room_kind"] == "unassigned"
    assert row["room_label"] == "Unassigned / visiting"
    assert any(r["kind"] == "unassigned" for r in body["rooms"])


def test_returning_flag_and_first_seen_from_history(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    # Two heartbeats 40 min apart → a gap wider than the return threshold.
    _commit(
        brain,
        "workspace/presence/back-again.md",
        _presence_doc("back-again", name="Back-Again", status="working", updated=_updated(-40)),
        "workspace: presence back-again (working)",
        when=_iso_at(-40),
    )
    _commit(
        brain,
        "workspace/presence/back-again.md",
        _presence_doc("back-again", name="Back-Again", status="working", updated=_updated(-1)),
        "workspace: presence back-again (working)",
        when=_iso_at(-1),
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "back-again")
    assert row["returning"] is True
    assert row["first_seen"]  # populated from the oldest commit
    # first_seen is well before the latest heartbeat
    assert row["first_seen"] < row["updated"]


def test_new_hire_is_not_returning(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/fresh-hire.md",
        _presence_doc("fresh-hire", name="Fresh-Hire", status="working", updated=_updated(-1)),
        "workspace: presence fresh-hire (working)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "fresh-hire")
    assert row["returning"] is False
    assert row["first_seen"]


# ------------------------------------------------------------ graduated presence (live / idle / recent)


def test_office_json_excludes_departed_lists_in_recent(settings: Settings) -> None:
    """A live session spawns a character (sessions[]); one departed >2h is dossier-only (recent[])."""
    _seed_repo(settings)
    brain = settings.brain_path
    # Live: heartbeat 2 min old. Departed: 3 h old (past the 2-h idle window).
    _commit(
        brain,
        "workspace/presence/live-one.md",
        _presence_doc("live-one", name="Live-One", status="working", updated=_updated(-2)),
        "workspace: presence live-one (working)",
    )
    _commit(
        brain,
        "workspace/presence/gone-one.md",
        _presence_doc("gone-one", name="Gone-One", status="idle", updated=_updated(-180),
                      project="pixelpuri", repo="pixelpuri"),
        "workspace: presence gone-one (idle)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()

    live_ids = {s["session"] for s in body["sessions"]}
    recent_ids = {s["session"] for s in body["recent"]}
    assert "live-one" in live_ids
    assert "live-one" not in recent_ids
    assert "gone-one" in recent_ids
    assert "gone-one" not in live_ids
    # every sessions[] row is genuinely live; every recent[] row is not
    assert all(s["live"] is True for s in body["sessions"])
    assert all(s["live"] is False for s in body["recent"])
    # recent rows keep the full row shape so the UI can list them
    gone = next(s for s in body["recent"] if s["session"] == "gone-one")
    assert gone["name"] == "Gone-One"
    assert gone["room"] == "pixelpuri"


def test_office_json_quiet_session_idles_at_desk(settings: Settings) -> None:
    """A 30-min-old OPEN session stays in sessions[] (keeps its desk) as a quiet idle tier."""
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/quiet-one.md",
        _presence_doc("quiet-one", name="Quiet-One", status="working", updated=_updated(-30)),
        "workspace: presence quiet-one (working)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "quiet-one")
    assert row["live"] is True
    assert row["quiet"] is True
    assert row["status"] == "idle"  # overridden from "working" — dozing, not active
    assert "quiet-one" not in {s["session"] for s in body["recent"]}


def test_office_json_active_session_not_quiet(settings: Settings) -> None:
    """A 5-min-old session is fully live: quiet false, status untouched."""
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/active-one.md",
        _presence_doc("active-one", name="Active-One", status="working", updated=_updated(-5)),
        "workspace: presence active-one (working)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "active-one")
    assert row["live"] is True
    assert row["quiet"] is False
    assert row["status"] == "working"


def test_office_json_quiet_done_status_preserved(settings: Settings) -> None:
    """A quiet-tier session that already reported 'done' is NOT relabeled idle."""
    _seed_repo(settings)
    brain = settings.brain_path
    _commit(
        brain,
        "workspace/presence/wrapped-one.md",
        _presence_doc("wrapped-one", name="Wrapped-One", status="done", updated=_updated(-45)),
        "workspace: presence wrapped-one (done)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    row = next(s for s in body["sessions"] if s["session"] == "wrapped-one")
    assert row["quiet"] is True
    assert row["status"] == "done"  # done beats the idle override


def test_office_json_rooms_include_idle_tier_exclude_departed(settings: Settings) -> None:
    """Idle-tier sessions occupy desks (their room appears); a >2h room is gone (empty office)."""
    _seed_repo(settings)
    brain = settings.brain_path
    # Idle tier (45 min) → its room should appear.
    _commit(
        brain,
        "workspace/presence/idler.md",
        _presence_doc("idler", name="Idler", status="working", updated=_updated(-45),
                      project="pixelpuri", repo="pixelpuri"),
        "workspace: presence idler (working)",
    )
    # Departed (>2h), the ONLY occupant of its room → room must not appear.
    _commit(
        brain,
        "workspace/presence/ghost.md",
        _presence_doc("ghost", name="Ghost", status="idle", updated=_updated(-200),
                      project="stellar-ux-exploration", repo="stellar-ux-exploration"),
        "workspace: presence ghost (idle)",
    )
    body = _client(_open(settings)).get("/brain/api/office.json").json()
    room_ids = {r["id"] for r in body["rooms"]}
    assert "pixelpuri" in room_ids  # idle tier occupies a desk
    assert "stellar-ux-exploration" not in room_ids  # departed → empty
    assert "idler" in {s["session"] for s in body["sessions"]}
    assert "ghost" in {s["session"] for s in body["recent"]}


# ------------------------------------------------------------ /brain/office page


def test_office_page_serves_html(settings: Settings) -> None:
    resp = _client(_open(settings)).get("/brain/office")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]


# ------------------------------------------------------------ web thread surface


def _client_store(settings: Settings):
    """A TestClient wired with an explicit KBStore (the production wiring the web
    thread-post endpoint needs — routes through the shared lock-safe kb_thread_post)."""
    from engram_server.kbstore import KBStore

    store = KBStore(settings)
    mcp = MCPServer("test-office")
    register_explorer(mcp, settings, store)
    app = Starlette(routes=mcp._custom_starlette_routes)
    return TestClient(app)


def _seed_thread(brain: Path, tid: str = "office-chat", sender: str = "cc-a", msg: str = "first turn") -> None:
    _thread_files(brain, tid, sender, msg)


def test_thread_json_returns_transcript_and_honors_since(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _seed_thread(brain, "office-chat", "cc-a", "hello from the office")
    client = _client_store(_open(settings))

    resp = client.get("/brain/api/thread/office-chat.json")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["thread"] == "office-chat"
    assert body["status"] == "open"
    assert [t["message"] for t in body["turns"]] == ["hello from the office"]
    cursor = body["cursor"]
    assert cursor

    # ?since=<cursor> returns only newer turns (none here → empty).
    again = client.get(f"/brain/api/thread/office-chat.json?since={cursor}").json()
    assert again["turns"] == []


def test_thread_json_unknown_404(settings: Settings) -> None:
    _seed_repo(settings)
    client = _client_store(_open(settings))
    resp = client.get("/brain/api/thread/never-here.json")
    assert resp.status_code == 404
    assert resp.json() == {"error": "not found"}


def test_thread_post_writes_turn_as_hiren(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _seed_thread(brain, "ask-hiren", "cc-a", "@hiren: ship it?")
    client = _client_store(_open(settings))

    resp = client.post("/brain/api/thread/ask-hiren/post", json={"message": "yes — ship it"})
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    result = resp.json()
    assert result["thread"] == "ask-hiren"
    assert "hiren" in result["participants"]

    # The turn is visible in the transcript, attributed to hiren.
    body = client.get("/brain/api/thread/ask-hiren.json").json()
    hiren_turns = [t for t in body["turns"] if t["sender"] == "hiren"]
    assert [t["message"] for t in hiren_turns] == ["yes — ship it"]


def test_thread_post_custom_sender(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _seed_thread(brain, "sender-test", "cc-a", "who's there?")
    client = _client_store(_open(settings))
    resp = client.post(
        "/brain/api/thread/sender-test/post", json={"message": "me", "sender": "hiren@web"}
    )
    assert resp.status_code == 200
    assert "hiren@web" in resp.json()["participants"]


def test_thread_post_rejects_empty_and_oversize(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    _seed_thread(brain, "reject-room", "cc-a", "seed")
    client = _client_store(_open(settings))

    empty = client.post("/brain/api/thread/reject-room/post", json={"message": "   "})
    assert empty.status_code == 400

    big = client.post("/brain/api/thread/reject-room/post", json={"message": "x" * 4001})
    assert big.status_code == 400


def test_thread_post_unknown_thread_409(settings: Settings) -> None:
    _seed_repo(settings)
    client = _client_store(_open(settings))
    resp = client.post("/brain/api/thread/no-such-thread/post", json={"message": "hi"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "unknown thread"


def test_thread_post_closed_thread_409(settings: Settings) -> None:
    _seed_repo(settings)
    brain = settings.brain_path
    # A closed thread: thread.md carries status closed.
    _commit(
        brain,
        "threads/done-room/thread.md",
        "---\ntype: thread\nstatus: closed\ntopic: Wrapped\nclosed_by: cc-a\n"
        "participants:\n  - cc-a\n---\n\n# Wrapped\n",
        "thread: done-room cc-a close",
    )
    _commit(
        brain,
        "threads/done-room/turns/2026-07-09T120000-cc-a.md",
        "---\ntype: thread-turn\nsender: cc-a\ntimestamp: 2026-07-09T12:00:00+00:00\nseq: 1\n---\n\nfinal.\n",
        "thread: done-room cc-a posted",
    )
    client = _client_store(_open(settings))
    resp = client.post("/brain/api/thread/done-room/post", json={"message": "one more"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "thread closed"


# ------------------------------------------------------------ office sprite assets

_KNOWN_ASSET = "limezu/characters/Adam_16x16.png"


def test_office_asset_serves_png(settings: Settings) -> None:
    resp = _client(_open(settings)).get(f"/brain/office/assets/{_KNOWN_ASSET}")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["cache-control"] == "public, max-age=3600"
    assert resp.content[:8] == b"\x89PNG\r\n\x1a\n"  # real PNG magic


def test_office_asset_unknown_file_404(settings: Settings) -> None:
    resp = _client(_open(settings)).get("/brain/office/assets/limezu/characters/Nope_16x16.png")
    assert resp.status_code == 404


def test_office_asset_rejects_bad_extension(settings: Settings) -> None:
    # LICENSE.md exists in the assets tree but .md is not a served type.
    resp = _client(_open(settings)).get("/brain/office/assets/limezu/LICENSE.md")
    assert resp.status_code == 404


def test_office_asset_rejects_traversal(settings: Settings) -> None:
    client = _client(_open(settings))
    # Encoded '..' segments must never escape the assets root (httpx keeps %2f encoded).
    for evil in (
        "..%2f..%2foffice.png",
        "..%2f..%2f..%2fapp.png",
        "..%2f..%2fexplorer.png",
    ):
        resp = client.get(f"/brain/office/assets/{evil}")
        assert resp.status_code == 404, f"{evil!r} should 404, got {resp.status_code}"


# ------------------------------------------------------------ access gate


def test_office_endpoints_stay_guarded(settings: Settings) -> None:
    client = _client(settings)  # dev_no_access False → Access gate holds
    assert client.get("/brain/api/office.json").status_code == 403
    assert client.get("/brain/api/session/alice-cc").status_code == 403
    assert client.get("/brain/office").status_code == 403
    # the new web thread surface is guarded too (GET transcript + POST reply)
    assert client.get("/brain/api/thread/any-thread.json").status_code == 403
    assert client.post("/brain/api/thread/any-thread/post", json={"message": "x"}).status_code == 403
    # sprite assets are guarded too
    assert client.get(f"/brain/office/assets/{_KNOWN_ASSET}").status_code == 403
