# Engram Upgrade Program (Nov 2026) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Engram survive the stateless MCP spec (2026-07-28), move it onto the `mcp` 2.x SDK, get it ready to leave this PC, and clear the maintenance backlog.

**Architecture:** Session identity stops depending on the live MCP connection object. A pure resolver derives a speaker key from, in order: the `mcp-session-id` header (legacy clients), the speaker's announced name, the OAuth client id. It never mints a random key per request. With identity fixed on SDK 1.x first (1.x can already run `stateless_http=True`, so the broken path can be forced and tested today), the SDK 2.0 upgrade becomes a mechanical rename plus a transport check.

**Tech Stack:** Python 3.13, `mcp` 1.28.1 → 2.x, uv, pytest, SQLite (`engram.db`), Qdrant Cloud, fastembed, Docker (phase 2).

**Spec:** The 2026-11-17 assessment (Task 0 writes it to the brain at `projects/personal/engram/research/2026-11-state-of-engram.md`). Protocol facts come from the [2026-07-28 spec post](https://blog.modelcontextprotocol.io/posts/2026-07-28/) and the [Python SDK v2 migration guide](https://py.sdk.modelcontextprotocol.io/v2/migration/).

**Workspace:** worktree `C:\Users\Admin\Documents\code\engram-upgrade`, branch `feat/stateless-identity` (own `.venv`, so production's locked venv is never touched). Production stays on `main` at `674769c` until a deploy task says otherwise.

## Global Constraints

- The brain has exactly ONE git writer: the production server. Any second server instance (tests, side port) must run on a temp brain and temp `engram.db`, never `~/.engram/`.
- Never read or edit `.env`; never put tokens in the repo.
- Run tests from `server/` with `uv run pytest tests/ -q` in the worktree; in the production checkout use `uv run --no-sync`.
- A guard and its absence producing the same observable measures nothing: every identity test must assert a value the broken version cannot produce.
- Threads and rooms share one protocol; `kb_thread_*` is not removed or renamed.
- No server-side LLM.
- The three `SKILL.md` copies (repo, `~/.claude/skills/engram/`, brain) stay byte-identical; the brain copy only changes through the server.
- Commit prefixes `feat:`/`fix:`/`docs:`/`build:`/`test:`/`chore:`; new commits only, no amend.
- Nothing is pushed, no PR opened, no account created, no money spent, no DNS changed without Hiren.

## What runs unattended and what waits for Hiren

| Phase | Unattended | Waits for Hiren |
|---|---|---|
| 1 Stateless identity + SDK 2.0 | Everything, including the live deploy if the side-port check passes | Push to origin |
| 2 Cloud migration | Design doc, Dockerfile, local container smoke test | Provider choice, spend, DNS cutover, moving secrets |
| 3 Team gates + scope | Checklist with exact commands, scope recommendation | `ENGRAM_BACKUP_REMOTE`, `ENGRAM_DEFAULT_VISIBILITY`, the scope decision |
| 4 Hygiene | SKILL sync, stale messages, stale Engram-owned threads, CLAUDE.md, brain log | `games-*` threads (other project), people pane, the 139 notifications |

## Review Focus

1. A stateless client that never names itself: expected one stable key per OAuth client, never a new speaker row per call (Task 2 test `test_stateless_unnamed_reads_make_one_speaker_row`).
2. Two sessions of one user on one machine, both stateless, both named differently: expected two voices that take turns (Task 2 `test_stateless_two_names_are_two_voices`).
3. A legacy (1.x-style, session-header) client talking to the 2.x server: expected to connect and keep per-connection identity (Task 6 old-client check).
4. A tool that raises `KBError` under SDK 2.x: expected the model still sees a readable tool error, not a transport failure (Task 5 `test_kb_error_reaches_client_as_tool_error`).
5. A `kb_import` or `kb_write` body over 4 MiB under SDK 2.x: expected the same limit behaviour as today, not a bare HTTP 413 (Task 5 `test_large_body_limit_matches_v1`).

---

## Phase 1: stateless-safe identity, then SDK 2.0

### Task 0: Record the assessment

**Files:** brain concept `projects/personal/engram/research/2026-11-state-of-engram.md` (via `kb_write`).

- [ ] **Step 1:** `kb_write` the assessment (resume check, spec change, competitors, where Engram stands, suggested order) as `type: research`, `confidence: tentative`, linking `specs/v3-team-memory-and-unified-app.md` and `decisions/2026-07-deploy-this-pc.md`.
- [ ] **Step 2:** Confirm the write returned no link-less warning.

### Task 1: Pure identity resolver

**Files:**
- Create: `server/engram_server/session_identity.py`
- Test: `server/tests/test_session_identity.py`

**Interfaces:**
- Produces: `derive_speaker_key(*, session_header: str = "", subject: str = "", client_id: str = "", name: str = "") -> str` and `class NameMemory` with `remember(subject: str, client_id: str, name: str) -> None`, `recall(subject: str, client_id: str) -> str` (TTL 7200 s, monotonic clock injectable as `now=`).

Key rules, in order:
1. `session_header` set → `"s-" + sha256(session_header)[:10]`
2. `name` set → `"n-" + sha256(subject + "\0" + name.strip().lower())[:10]`
3. `client_id` set → `"c-" + sha256(subject + "\0" + client_id)[:10]`
4. otherwise `""` (open floor, the existing failure-soft behaviour)

- [ ] **Step 1: Write the failing tests**

```python
def test_header_wins_and_is_stable():
    a = derive_speaker_key(session_header="abc", subject="u", client_id="c", name="mac")
    assert a == derive_speaker_key(session_header="abc") and a.startswith("s-")

def test_name_is_stable_across_calls_and_case():
    assert derive_speaker_key(subject="u", name="Mac ") == derive_speaker_key(subject="u", name="mac")

def test_same_name_different_users_differ():
    assert derive_speaker_key(subject="u1", name="mac") != derive_speaker_key(subject="u2", name="mac")

def test_client_fallback_is_stable_not_random():
    k = derive_speaker_key(subject="u", client_id="cid")
    assert k == derive_speaker_key(subject="u", client_id="cid") and k.startswith("c-")

def test_nothing_known_is_empty():
    assert derive_speaker_key() == ""

def test_name_memory_expires():
    m = NameMemory(); t = [0.0]
    m.remember("u", "c", "mac", now=lambda: t[0]); t[0] = 7201
    assert m.recall("u", "c", now=lambda: t[0]) == ""
```

- [ ] **Step 2:** Run `uv run pytest tests/test_session_identity.py -q`; expect ImportError.
- [ ] **Step 3:** Implement the module (stdlib only: `hashlib`, `time`).
- [ ] **Step 4:** Run again; expect 6 passed.
- [ ] **Step 5:** Commit `feat: pure speaker-key resolver that needs no live connection`.

### Task 2: Real-transport harness that forces the stateless path

**Files:**
- Create: `server/tests/test_transport_identity.py`
- Create: `server/tests/transport_harness.py`

**Interfaces:**
- Produces: `async def call_tool(app, name: str, args: dict, *, session: "Conn") -> dict` and `async def connect(mcp, *, stateless: bool) -> Conn` in `transport_harness.py`, driving `mcp.streamable_http_app()` in-process over `httpx.ASGITransport` with the SDK client. `stateless` toggles `mcp.settings.stateless_http` for the app built in that test. Uses the `mu` fixture pattern from `tests/test_room_floor_tools.py` (temp `engram.db`, temp users root) and patches `get_access_token` to a fixed subject and `client_id`.

- [ ] **Step 1: Write the tests** (these go through the wire; nothing monkeypatches `_speaker_key`)

```python
async def test_stateful_connection_keeps_one_key(...):
    # two reads on one connection -> exactly 1 row in room_speakers
async def test_stateful_two_connections_are_two_keys(...):
    # -> 2 rows
async def test_stateless_unnamed_reads_make_one_speaker_row(...):
    # 5 kb_room_read calls, stateless, no speaker -> exactly 1 row, key startswith "c-"
async def test_stateless_named_is_stable(...):
    # 3 kb_room_post(speaker="mac") -> 1 row named "mac", key startswith "n-"
async def test_stateless_two_names_are_two_voices(...):
    # post as "mac", read as "win" -> floor.is_you True for "win"; then "win" posts -> floor.is_you True for "mac"
async def test_stateless_nameless_tool_uses_last_announced_name(...):
    # post(speaker="mac") then kb_rooms() -> waiting_on_you computed for the same key as "mac"
```

- [ ] **Step 2:** Run; expected on current code: the two stateful tests pass, `test_stateless_unnamed_reads_make_one_speaker_row` FAILS with 5 rows, the others fail. Record the actual numbers in the commit message. If the stateful tests fail too, the harness is wrong: fix the harness before touching product code.
- [ ] **Step 3:** Commit `test: transport harness proving stateless requests mint a speaker per call` (failing tests marked `xfail(strict=True)` so the suite stays honest until Task 3 flips them).

### Task 3: Wire the resolver into the tools

**Files:**
- Modify: `server/engram_server/app.py` (`_speaker_key` at 2781, its 13 call sites, `kb_threads` at 1066, `kb_rooms`, the unnamed-session warning near 3170)
- Modify: test helpers that patch `_speaker_key` (`tests/test_room_floor_tools.py::_as_session` and every other `monkeypatch.setattr(app_module, "_speaker_key", ...)`; find with grep)
- Test: `server/tests/test_transport_identity.py`

**Interfaces:**
- Consumes: `derive_speaker_key`, `NameMemory` from Task 1.
- Produces: `_speaker_key(ctx: Context | None = None, name: str = "") -> str`. Tools that need identity take `ctx: Context | None = None` as their LAST parameter and pass it. One adapter, `_request_meta(ctx) -> tuple[str, str, str]` returning `(session_header, subject, client_id)`, is the only place that touches SDK request objects (so Task 5 changes one function). `kb_rooms` gains `speaker: str = ""`, `kb_threads` gains `sender: str = ""`.

- [ ] **Step 1:** Change `_speaker_key` and add `_request_meta`. When `name` is given, call `NameMemory.remember`; when it is not, use `NameMemory.recall` before falling to the client key. Remove `_SPEAKER_ATTR` and the `setattr` on the session.
- [ ] **Step 2:** Thread `ctx` through every tool that reaches `_speaker_key`, directly or via `_note_activity`. Check with the harness that a `ctx: Context | None = None` parameter is injected by the SDK and stays out of the tool's input schema; assert `"ctx" not in tool.inputSchema["properties"]` for `kb_room_post` in `test_transport_identity.py`.
- [ ] **Step 3:** Update the test helpers to `lambda *a, **k: key`.
- [ ] **Step 4:** Reword the unnamed-session warning: a nameless session is one voice per app install, and two sessions on one machine need names to be told apart.
- [ ] **Step 5:** Remove the `xfail` marks. Run `uv run pytest tests/test_transport_identity.py tests/test_session_identity.py -q`; expect all pass.
- [ ] **Step 6:** Run the full suite `uv run pytest tests/ -q`; expect the pre-change pass count plus the new tests, zero failures.
- [ ] **Step 7:** Commit `fix: speaker identity survives stateless MCP requests`.

### Task 4: Deploy 1a to production (still SDK 1.x) and verify

- [ ] **Step 1:** Merge `feat/stateless-identity` into `main` in the production checkout (`--no-ff`).
- [ ] **Step 2:** Restart per CLAUDE.md (kill the PID on 9210, start with the project's start script). Rollback is `git reset --hard 674769c` in a new commit-free state only if nothing else landed; otherwise `git revert -m 1 <merge>`; then restart.
- [ ] **Step 3:** Verify from this session's own connector: `kb_doctor` passes; open thread `upgrade-smoke`, post as `sender="a"`, read as `sender="b"`, confirm `floor.is_you` flips; close the thread.
- [ ] **Step 4:** Confirm no new ghost rows: count `room_speakers` rows for the shadow room before and after five nameless reads (read-only SQLite query on `~/.engram/engram.db`).

### Task 5: Upgrade to `mcp` 2.x

**Files:**
- Modify: `server/pyproject.toml` (`"mcp>=2.0,<3"`), `uv.lock`
- Modify: `server/engram_server/app.py` (import line 29, constructor at 302, `_request_meta`, serve loop near 4985), and the `FastMCP` type imports in `app_widget.py`, `navigator.py`, `explore_widget.py`, `meetings_widget.py`, `office_widget.py`, `social_widget.py`, `explorer/routes.py`
- Modify: `server/engram_server/oauth/provider.py`, `oauth/store.py` only where the 2.x auth types require it
- Test: `server/tests/test_transport_identity.py`, `server/tests/test_sdk2_contract.py` (new)

Decisions already made:
- `FastMCP` → `MCPServer` from `mcp.server.mcpserver`; every constructor argument after the name passed by keyword (positional `instructions` would land in `title`).
- `host`, `port`, `transport_security` move from the constructor to `streamable_http_app(...)`; `port` goes only to uvicorn.
- Server version passed explicitly from `engram_server/version.py` (2.x reports `""` otherwise).
- Engram's own `httpx` and `pydantic-settings` dependencies stay; only the SDK dropped them.
- Tool failures stay tool errors: where `KBError` reaches the SDK, it must surface as `ToolError`/`is_error=True`, because 2.x turns other exceptions into JSON-RPC errors.
- `max_request_body_size` set to whatever today's effective import limit is (read it from the code; if there is none, 16 MiB).
- The server keeps answering both the legacy handshake and `server/discover`; `stateless_http` stays off, so legacy clients keep their session header.

- [ ] **Step 1: Write `test_sdk2_contract.py`**

```python
async def test_server_discover_answers(...):        # 2.x client, modern mode, lists kb_load
async def test_legacy_initialize_still_answers(...):# handshake mode, lists kb_load
async def test_kb_error_reaches_client_as_tool_error(...):  # kb_read of a missing path -> is_error True, message readable
async def test_large_body_limit_matches_v1(...):    # body just under the limit accepted
async def test_widget_resource_still_served(...):   # ui://engram/app readable, mime type unchanged
async def test_server_reports_engram_version(...):  # server_info.version == version.py value
```

- [ ] **Step 2:** Bump the dependency, `uv sync` in the worktree, run the full suite, and list every failure before fixing any.
- [ ] **Step 3:** Apply the renames and constructor changes; update `_request_meta` for the 2.x context object; grep for `inputSchema|isError|structuredContent|mimeType|_mcp_server|request_context|get_context` and convert each hit.
- [ ] **Step 4:** Re-check the lifespan wrapper near 4985: the scheduler must still start exactly once on the serving loop. Assert it with a test that builds the app twice and counts `start_schedulers` calls per app (1 each).
- [ ] **Step 5:** Run `uv run pytest tests/ -q`; expect zero failures, including the Task 2 harness in both modes and a third mode added now: a modern (handshake-less) client.
- [ ] **Step 6:** Commit `build: move to mcp 2.x (MCPServer, 2026-07-28 spec, legacy clients still served)`.

### Task 6: Side-port verification with real clients

- [ ] **Step 1:** Start the worktree server on port 9211 against a temp brain (copy of `brain-skeleton/`, `git init`) and a temp `engram.db`, auth off, via environment overrides only.
- [ ] **Step 2:** New-client check: a script using the worktree's `mcp` 2.x client calls `kb_projects`, opens a thread, posts under two names, and asserts the floor flips.
- [ ] **Step 3:** Old-client check: the same script run with production's venv (`mcp` 1.28.1, `uv run --no-sync` from the production checkout) against 9211. Expect the same result.
- [ ] **Step 4:** Stop the side server and delete the temp brain. Record both outputs in the brain log.

### Task 7: Deploy SDK 2.x to production

Gate: Task 5 suite green AND both Task 6 checks green. If either fails and is not fixed within the session, the branch stays unmerged and the report says exactly what failed.

- [ ] **Step 1:** Merge into `main`, `uv sync` in the production checkout with the server stopped (the venv lock), restart.
- [ ] **Step 2:** Verify as in Task 4 steps 3–4, plus: the dashboard root returns 200, `/mcp` without a token returns 401, one widget tool call succeeds.
- [ ] **Step 3:** If verification fails: `git revert -m 1 <merge>`, `uv sync`, restart, re-verify, and leave the failure in the report.

### Task 8: Auth review against the new spec

- [ ] **Step 1:** Read the OAuth section of the migration guide (offset 200000 onward) and the spec's authorization page; list what 2.x offers for Client ID Metadata Documents and issuer validation.
- [ ] **Step 2:** If the SDK exposes a supported switch for CIMD alongside dynamic registration, enable it and add a test that a metadata-document client id is accepted while the `_valid_ext_redirect` allowlist and the per-request allow predicate for `egk_` keys still hold. If it does not, change nothing.
- [ ] **Step 3:** Write the outcome as `projects/personal/engram/decisions/2026-11-auth-after-stateless-spec.md`.

### Task 9: Dependency refresh

- [ ] **Step 1:** `uv lock --upgrade` in the worktree; list what moved.
- [ ] **Step 2:** Hold `fastembed` and the embedding model at their current versions unless the search bench (the bake-off bench from `8c1b02e`) shows recall@1 no lower than today's on the same corpus. A changed model silently invalidates every stored vector.
- [ ] **Step 3:** Full suite; commit `build: refresh locked dependencies`; deploy with Task 7 or as its own restart.

---

## Phase 2: off this PC

### Task 10: Cloud migration design and a container that runs

**Files:**
- Create: `docs/superpowers/specs/2026-11-17-cloud-migration-design.md`
- Create: `server/Dockerfile`, `server/.dockerignore`
- Brain: `projects/personal/engram/specs/cloud-migration.md` (tentative, awaiting Hiren)

- [ ] **Step 1:** Audit every path and host assumption (`~/.engram/*`, the deploy key, `presence-spool`, HKCU autostart, the `my-pc` tunnel, Windows-only code). List each with where it is configured.
- [ ] **Step 2:** Write the design: what moves (server, brain checkout, `engram.db`, OAuth store), what stays per machine (hooks, skills, tray), how the presence spool becomes upload-only, backup (this makes `ENGRAM_BACKUP_REMOTE` mandatory), cutover and rollback steps. Compare three targets on cost, persistent disk, and single-process fit: a small VM, Fly.io with a volume, Cloud Run with a mounted volume. Recommend one. State plainly that Workers is out: the server needs a git checkout on disk and one long-lived process.
- [ ] **Step 3:** Write the Dockerfile (python slim, uv, git, openssh-client, non-root, data dir as a volume) and prove it: build, run against a temp brain on port 9212, `kb_projects` over HTTP returns, container restart keeps the data.
- [ ] **Step 4:** Commit `build: container image for the server` and `docs: cloud migration design`. Do not provision anything.

---

## Phase 3: team gates and scope

### Task 11: Make Hiren's three decisions cheap

- [ ] **Step 1:** Write `docs/TEAM-GO-LIVE.md`: the exact variable names and example values for `ENGRAM_BACKUP_REMOTE` and `ENGRAM_DEFAULT_VISIBILITY`, how to verify each took effect, and the restart command.
- [ ] **Step 2:** Write `projects/personal/engram/ideas/2026-11-scope-after-claude-projects.md`: what Claude Projects' coordinator and shared memory now cover, what only Engram does (cross-machine, cross-tool, cross-person, decisions with reasons), and a recommendation with the evidence that would change it.

---

## Phase 4: hygiene

### Task 12: Clear the backlog that is Engram's own

- [ ] **Step 1:** SKILL sync. `~/.claude/skills/engram/SKILL.md` (sha `4d744e1bba06`, matches the server) versus the repo copy (differs). Diff them, decide which is newer by content, and make repo, `~/.claude`, and (through the server) the brain identical. Then add the naming rule from Task 3 to all three.
- [ ] **Step 2:** Read the two unread messages (24 Aug, 10 Oct). Act on anything still true, `kb_mark_read` both, and note what was dropped as stale.
- [ ] **Step 3:** Thread `storyboard-ghost-speaker-leak`: check whether the speaker-row growth it describes is the per-call minting Task 2 reproduces. If yes, post the finding and close it. Leave `storyboard-harness-architecture` and every `games-*` thread alone.
- [ ] **Step 4:** Close `ladder-live-test` loop in `context.md` if the thread is already closed (the workspace shows it closed; the context still lists it open).
- [ ] **Step 5:** Update `CLAUDE.md` (new section for this wave, corrected test count, the start-script path, which no longer exists at `scripts/`), `projects/personal/engram/context.md`, and append the session log with proof links.
- [ ] **Step 6:** Commit `docs: Nov 2026 upgrade wave`.

## Final report

One message for Hiren: what is live, what is on a branch and why, test counts before and after, the decisions waiting on him (Phase 2 target, the two gates, scope, push), and anything that failed with its output.

---

## What actually happened (2026-11-17)

Where execution departed from the plan above, and why.

- **Task 3 did not thread `ctx` through the tools.** The resolver reads the request
  ambiently instead: `mcp.get_context()` on 1.x, a server middleware that records the
  request headers in a contextvar on 2.x. Thirteen call sites and their callers stay
  untouched, and the transport harness proves the ambient value is the right one in
  every mode. `_speaker_key(name="")` is the signature.
- **Task 3 added a fold the plan missed.** A connectionless session that reads before
  it names itself is keyed by its app install first and its name second. Left alone,
  the first row is a ghost the floor can be handed to; `touch_speaker(also_absorb=)`
  folds it into the named row.
- **Tasks 4 and 7 became one deploy.** Both branches were ready together, and the 2.x
  branch contains the identity fix, so production went from `674769c` straight to
  2.x. `feat/stateless-identity` remains as the 1.x fallback.
- **Task 5's "stateless" test mode changed meaning.** On 2.x the server is built one
  way and answers both revisions; "stateless" is the *client* (SDK client in modern
  mode), not a server flag. The harness now drives the SDK's own client.
- **Task 5, lifespan check.** Not written as a unit test; verified by starting the
  real entrypoint three times (side port, container, production-shaped side port) and
  reading the single `scheduler: started` line.
- **Task 6 grew a production-shaped run.** Besides the plain side port, a second run
  with sign-in, multi-user and widgets on, two tokens for one user, checked by the
  2.3.0 client (legacy and modern) and the 1.28.1 client.
- **Task 8:** the SDK has no server-side CIMD handling, so nothing changed; decision
  recorded in the brain.
- **Task 9:** 45 packages refreshed; `fastembed`, `onnxruntime` and `tokenizers` held,
  so stored vectors stay valid. No bench run was needed because the embedding stack
  did not move.
- **Task 10:** `server/deploy/Dockerfile` already existed from v1 and was stale (it
  persisted only the brain, key and OAuth store; `engram.db` and the per-user repos
  would have been lost on restart). Updated rather than created. Smoke-tested: serves
  both revisions as a non-root user, data survives replacing the container.
- **Added, not in the plan:** nightly prune of ghost speakers and of expired OAuth
  tokens.

### Test environment, as found

The suite is not hermetic: `engram_server.app` builds itself from the process
environment at import. Tests that need the dashboard only pass with multi-user and
OAuth credentials set; eleven tests that assert single-user behaviour only pass
without them. Neither environment runs everything. Used here:

- production-like: `ENGRAM_MULTIUSER=1`, a 32+ character
  `ENGRAM_DASHBOARD_SESSION_SECRET`, dummy `ENGRAM_GITHUB_CLIENT_ID` / `_SECRET`
- plain: none of those

A fresh worktree also lacks the gitignored LimeZu art, which fails the office tests
until `server/engram_server/explorer/assets/limezu/` is copied in.
