# Cloud migration design: Engram off this PC

**Status:** proposal, 2026-11-17. Nothing here has been provisioned. The choice of host,
any spend, the DNS cutover and moving secrets are Hiren's.

**Why:** Engram is down whenever this PC is off, asleep or rebooting. That was an
accepted trade in `decisions/2026-07-deploy-this-pc.md`; it stops being acceptable the
day a teammate depends on it.

## What the server actually needs

Audited from `engram_server/config.py` and the code, not from memory.

| Need | Today | In the cloud |
|---|---|---|
| One long-lived process | uvicorn, port 9210 | Same. The long-poll bus is one asyncio Condition in one process; two instances would not see each other's turns. |
| A git checkout on local disk | `~/.engram/brain` (45 MB) + deploy key `~/.engram/id_engram` | Persistent volume. The server is the brain's only writer; that stays true. |
| Per-user bare repos | `~/.engram/users/` (247 KB, 1 user) | Same volume. |
| SQLite | `~/.engram/engram.db` (992 KB, WAL) | Same volume. SQLite on a network filesystem is unsafe; the disk must be a real block device. |
| OAuth client store | `~/.engram/oauth_store.json` (1.2 MB) | Same volume. |
| Embedding model | fastembed `bge-small-en-v1.5`, downloaded on first use | Baked into the image or cached on the volume; ~130 MB, CPU only. |
| Vector search | Qdrant Cloud | Unchanged, already off this PC. |
| Public HTTPS | cloudflared tunnel `my-pc` → 127.0.0.1:9210 | Either the same tunnel pattern (run `cloudflared` beside the server) or the host's own TLS. |
| Secrets | `server/.env` | Host secret store, injected as `ENGRAM_*` environment variables. `Settings` already reads the environment. |
| Autostart | HKCU Run / Task Scheduler → `start-engram.ps1` | The host's restart policy. |
| Logs | `~/.engram/logs/engram-YYYYMMDD.log` | stdout; the host keeps them. |

Windows-only code: one path normalisation branch in `session_prep.py`. Nothing else
checks the platform. Every path above is already a setting with a home-directory
default, so the container needs configuration, not code changes.

## What does not move

- Hooks, skills, the status line, the tray app, the Chrome extension: per machine, and
  they already talk to the public URL.
- `kb_prepare_session` / `kb_finish_session` run git in the *caller's* repo path. Once
  the server is not on the caller's machine, a server-side `repo_path` means nothing.
  **This is the one real design problem in the move** (see Open questions).

## What changes

**Presence spool.** Today hooks write `~/.engram/presence-spool/<session>.json` and the
server ingests the directory. That only works for sessions on the server's own
machine; other machines already upload over HTTP. After the move every machine
uploads, and local-directory ingest is switched off (`presence_ingest_seconds=0`).

**Backup becomes mandatory.** A cloud volume is one disk. `ENGRAM_BACKUP_REMOTE` (already
built, see `docs/BACKUP-RESTORE.md`) covers the per-user repos; the owner brain already
pushes to GitHub on every write. Not covered today: `engram.db` (rooms, DMs,
notifications, API keys, accounts) and `oauth_store.json`. Add a nightly
`sqlite3 .backup` of `engram.db` to the volume plus an off-site copy before cutover.

**Stateless-safe identity** (shipped in this wave) removes the assumption that a
client's connection lives in this process's memory, which is what made a restart
during a deploy expensive.

## Where to host it

The constraint that decides it: one always-on process with a real persistent disk.

| Option | Fit | Cost (estimate, verify before choosing) | Notes |
|---|---|---|---|
| **Small VM** (Hetzner CX22 / similar, 2 vCPU, 4 GB) | Exact | about €4–6 a month | Plain Docker + cloudflared. Nothing clever. You patch the OS. |
| **Fly.io** machine + volume | Good | about $5–8 a month (shared 1x, 1 GB RAM + 1 GB volume) | One machine, `auto_stop_machines = false`. Volume is single-attach, which matches the single-process rule. 1 GB RAM is tight with the embedding model loaded. |
| **Cloud Run** + mounted bucket | Poor | low | Scales to zero and to many; a GCS mount is not a safe home for SQLite or a git checkout. |
| **Cloudflare Workers / Containers** | No | — | No durable local disk for a git working tree; the server would have to be rewritten around the GitHub API and Durable Objects. That is a different product. |

**Recommendation: the small VM, kept behind the existing Cloudflare tunnel.** It is the
same shape as today (one box, one process, one tunnel), so the migration is a copy and
a DNS-free tunnel repoint rather than a redesign. Fly.io is the alternative if you
would rather not own a machine.

## Cutover

1. Build the image (`server/deploy/Dockerfile`), run it on the new host against an empty volume, confirm `/health`-equivalent (dashboard root 200, `/mcp` 401 without a token).
2. Stop the server on this PC. From here until step 6 Engram is down; expect 10–15 minutes.
3. Copy `~/.engram/{brain,users,engram.db,oauth_store.json,id_engram}` to the volume. Checkpoint the WAL first (`PRAGMA wal_checkpoint(TRUNCATE)`), so the copy is one file.
4. Set the `ENGRAM_*` secrets on the host from `server/.env`.
5. Start the container. Run `python -m engram_server.doctor`.
6. Point the tunnel at the new host: run `cloudflared` there with the same tunnel credentials and remove the `engram.metalfinger.xyz` ingress from this PC's `my-pc` tunnel config. No DNS change; the hostname already points at the tunnel.
7. From a real client: `kb_doctor`, a thread round trip, a dashboard sign-in. OAuth clients keep working because `oauth_store.json` moved with the data and the public URL did not change.
8. Remove the HKCU autostart on this PC only after a day of clean running.

**Rollback** at any point before step 8: stop the container, restore the ingress on this
PC, start `start-engram.ps1`. If writes happened on the new host, copy the volume back
first; the brain itself is safe either way because every write is pushed to GitHub.

## Open questions for Hiren

1. **Host:** VM or Fly.io?
2. **Session lifecycle off-box.** `kb_prepare_session` creates a worktree in the
   caller's repo by running git on the server. With the server remote, either (a) the
   tool returns the git commands for the calling session to run itself, or (b) it
   stays a local-only feature that works when the server is on the same machine.
   (a) is the honest answer and a small change; it should be decided before cutover.
3. **Keep this PC as a warm standby?** Cheap to do (leave the checkout, pull nightly),
   but two possible writers is exactly what the single-writer rule forbids, so the
   standby must stay stopped unless the cloud host is confirmed down.
