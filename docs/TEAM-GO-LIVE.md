# Team go-live: the three things only Hiren can do

Everything the team product needs is built. These are the remaining switches. Each is a
line in `server/.env` followed by a restart; none needs a code change.

## 1. Off-site backup (hard gate)

Teammates' brains live only on the server's disk until this is set. Full detail in
[BACKUP-RESTORE.md](BACKUP-RESTORE.md); the short version:

1. Create a private GitHub repo, for example `metalfinger/brains-mirror`.
2. Add the existing deploy key (`~/.engram/id_engram.pub`) to it with **write** access.
3. Add to `server/.env`:
   ```
   ENGRAM_BACKUP_REMOTE=git@github.com:metalfinger/brains-mirror.git
   ```
4. Restart.

**Check it worked:** the start-up log line `scheduler: started (...)` appears, and after
the next 04:30 tick the mirror repo has one `users/<handle>` branch per account. To
check without waiting, run from `server/`:
`uv run --no-sync python -c "from engram_server.config import get_settings; from engram_server.backup import mirror_all; print(mirror_all(get_settings()))"`

**Not covered by this mirror:** `~/.engram/engram.db` (accounts, rooms, DMs,
notifications, API keys) and `oauth_store.json`. Until the cloud move adds a nightly
copy, back these up by hand before any risky change.

## 2. Default visibility

Decides what an unmarked project resolves to for a teammate searching the team's work.

```
ENGRAM_DEFAULT_VISIBILITY=public
```

- `private` (the code default): nothing is shared unless published. Safe, but team
  search finds nothing until people publish, which they will forget to do.
- `public`: the consenting-team setting the v3 PRD assumes. Never retroactive, imports
  stay private, and the never-public path segments ignore it.

**Check it worked:** the homepage's visibility copy changes to match, and the
dashboard shows an unmarked project's concepts as public.

## 3. Seed about 15 decisions

A new teammate's first `kb_explore` has to return something real. Pick the decisions a
teammate would otherwise ask you about (how we deploy, which model for what, naming,
review rules) and `kb_publish` them. This is curation, so it is yours; a session can
draft the list from the brain if you ask.

## Restart

Kill the process on port 9210, then run `server/scripts/start-engram.ps1`.

## After it is live

Measure the PRD §10 numbers at two weeks (see
`projects/personal/engram/specs/v3-team-memory-and-unified-app.md` in the brain). If
team search is not being used by then, read
`projects/personal/engram/ideas/2026-11-scope-after-claude-projects.md` before building
anything else for teams.
