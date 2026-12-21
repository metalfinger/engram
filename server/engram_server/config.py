from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="ENGRAM_", extra="ignore"
    )

    # brain checkout (the server's working surface for ALL reads/writes)
    brain_path: Path = Path.home() / ".engram" / "brain"
    brain_remote: str = "git@github.com:metalfinger/brain.git"
    brain_branch: str = "main"
    deploy_key_path: Path = Path.home() / ".engram" / "id_engram"
    git_author_name: str = "helix-bot"
    git_author_email: str = "helix@metalfinger.xyz"
    git_timeout: float = 60.0
    pull_ttl: float = 60.0  # read-path pull throttle, seconds

    # http
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 9210
    public_url: str = "https://engram.metalfinger.xyz"  # THE host — machines AND humans
    # ONE DOMAIN (Hiren, 2026-08-01): two hostnames confused real users on day one.
    # engram.* is everything — no redirects, no second name; brain.* was removed
    # from the tunnel ingress and its DNS record retired. explorer_url stays as a
    # knob for self-hosters but defaults to the same host.
    explorer_url: str = "https://engram.metalfinger.xyz"

    # oauth (ProxyOAuthProvider -> upstream IdP)
    oauth_provider: str = "github"  # github | google
    oauth_callback_path: str = "/oauth/callback"
    github_client_id: str = ""
    github_client_secret: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    oauth_store_path: str = ""  # e.g. C:\Users\Admin\.engram\oauth_store.json
    allowed_logins: str = "metalfinger"  # comma-separated GitHub logins / Google emails

    # explorer auth (Cloudflare Access JWT verification)
    cf_access_team_domain: str = ""  # e.g. metalfinger.cloudflareaccess.com
    cf_access_aud: str = ""  # Access application AUD tag
    dev_no_access: bool = (
        False  # NEVER enable in production (tunnel origin = 127.0.0.1)
    )

    # Brain Navigator MCP App widget (SEP-1865). OFF by default: when false the
    # kb_* tools stay plain (conversational) and the ui:// resource is unregistered
    # — zero behavior change. ENGRAM_WIDGET=1 opts in.
    widget: bool = False
    # Serve the repo's skills/ over the MCP Skills extension (SEP-2640, Beta in mcp 2.4).
    # A client that reads skills from the server needs no hand-synced SKILL.md copy.
    # Empty skills_dir = the skills/ folder beside server/; nothing is served if absent.
    serve_skills: bool = True
    # Declare the MCP Apps extension (io.modelcontextprotocol/ui) in server capabilities.
    # OFF until a widget is seen mounting on claude.ai with it on: the widgets work today
    # without the declaration, and a host may treat a declaring server differently.
    advertise_ui_extension: bool = False
    skills_dir: str = ""

    # observability
    log_level: str = "INFO"  # root/uvicorn log level (DEBUG|INFO|WARNING|ERROR)

    # semantic search (Qdrant + local fastembed ONNX embeddings). Falls back to
    # the pure-Python text scorer whenever qdrant_url is empty or any call fails.
    semantic_search: bool = True
    qdrant_url: str = ""  # e.g. https://xxxx.cloud.qdrant.io:6333 — empty = text-only
    qdrant_api_key: str = ""
    qdrant_collection: str = "engram-brain"
    embed_model: str = "BAAI/bge-small-en-v1.5"

    # Semantic near-duplicate detection: kb_write warning + the nightly
    # similar-pairs sweep. Cosine floor — bge-small near-dupes usually score > 0.8.
    # None = the embedding model's calibrated value (semantic.ModelProfile; 0.80 for
    # bge-small). Cosine cutoffs are per-model: set an explicit number only to override.
    dupe_threshold: float | None = None

    # Artifact rebuild-guard (hallucination check for living documents): on a
    # type: artifact write that lists sources, kb_write compares the artifact body's
    # embedding centroid to its sources' centroid and warns (never blocks) when the
    # cosine falls below this floor — a low score means the document drifted from
    # what it claims to be built on. None = the embedding model's calibrated value
    # (semantic.ModelProfile; 0.5 for bge-small).
    artifact_drift_threshold: float | None = None

    # Vector list's vote in kb_search's rank fusion (text list = 1). None = the
    # embedding model's measured value (semantic.ModelProfile; 1.0 for bge-small).
    fusion_weight: float | None = None

    # Cross-encoder rerank of kb_search results (opt-in; OFF by default — it adds
    # latency and a one-time model download). When on and the semantic backend is
    # live, the fused top-k is reranked and the blended score is
    # 0.7*fused_norm + 0.3*sigmoid(ce) so an absolute magnitude survives for abstention.
    rerank_enabled: bool = False
    rerank_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"

    # in-process scheduler (nightly reconcile; presence-spool ingest; optional
    # backup mirror). ENGRAM_SCHEDULER=0 kills all; times are local-clock HH:MM.
    scheduler_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("ENGRAM_SCHEDULER", "ENGRAM_SCHEDULER_ENABLED"),
    )
    reconcile_at: str = "03:30"

    # Knowledge hygiene. STALENESS ONLY MATTERS FOR WORK STILL OPEN — a finished
    # project's decisions are done, not rotting, and flagging them is the noise
    # that teaches a reader to skip the section. So the real filter is project
    # liveness (measured from the newest log entry, never the declared `status:`,
    # which is itself stale-prone — every project here says "active"), and the
    # age thresholds only decide how long is long enough within live work.
    #
    # Measured against the real brain 2026-08-28: with the liveness gate, 45d
    # surfaces ten items led by engram's own v1-architecture.md (55d, 10 links) —
    # about to be superseded by the cloud migration, so exactly the catch this is
    # for. Dormant projects (stellar-ux, idle since 7 July) correctly drop out.
    # Set any limit to 0 to switch its section off entirely.
    stale_after_days_decision: int = 45
    stale_after_days_note: int = 90
    stale_report_limit: int = 7
    stale_project_live_days: int = 45
    consolidate_min_cluster: int = 3
    consolidate_max_clusters: int = 3
    # v3: the scheduled morning-briefing PUSH is retired — it manufactured its own
    # backlog (each day's "unread" was mostly previous briefings) and, with no
    # server-side LLM, could never be more than counts. The briefing is now a PULL
    # (the daily_briefing prompt composes from live tools). Set a HH:MM here only
    # to resurrect the legacy artifact job.
    briefing_at: str = ""

    # Auto-presence spool ingest. Claude Code hooks drop plain JSON intent files
    # into presence_spool_dir (NO git — a second checkout writer would race the
    # server's lock); a scheduler tick ingests them THROUGH the server lock every
    # presence_ingest_seconds, batched into one commit, deduped so a session only
    # re-commits when a meaningful field changed OR its `updated` is older than
    # presence_refresh_minutes (heartbeat throttle that keeps it inside the 15-min
    # roster window without a commit per prompt). Empty dir => the default below.
    presence_spool_dir: str = ""  # empty -> Path.home()/".engram"/"presence-spool"
    presence_ingest_seconds: int = 30
    presence_refresh_minutes: int = 5

    # v2 multi-tenancy (M0). Single-user behavior is untouched while multiuser is
    # False. tenancy_db_path holds accounts/invites (SQLite, WAL); users_root is
    # where per-user brains live (users_root/<handle>/brain.git bare + /brain
    # checkout). Empty strings resolve to the ~/.engram defaults below.
    multiuser: bool = False
    # v3 team-test policy default (Hiren, 2026-08-01): what an unmarked project's
    # visibility resolves to when neither the concept nor the project context.md
    # says otherwise. Code default stays 'private'; the live server sets
    # ENGRAM_DEFAULT_VISIBILITY=public for the consenting Alt Inc team — a
    # SETTING, not a code change, so it reverts the day Engram is no longer one
    # team. The _never_public segments ignore this entirely.
    default_visibility: str = "private"
    # Anyone with a GitHub/Google account can create their own Engram (the product
    # intent). Set ENGRAM_OPEN_SIGNUP=0 to go back to invite-only — existing invites
    # keep working either way. Only meaningful when multiuser is on.
    open_signup: bool = True
    tenancy_db_path: str = ""  # empty -> Path.home()/".engram"/"engram.db"
    users_root: str = ""  # empty -> Path.home()/".engram"/"users"

    # The operator: OAuth subjects that map to the ORIGINAL brain (settings.brain_path
    # + its GitHub remote) instead of a provisioned users_root brain. Comma-separated,
    # matching oauth/provider.subject_for's "<idp>:<login>" format.
    owner_handle: str = "hiren"
    owner_subjects: str = "github:metalfinger"
    # Owner's account email (M2): so the operator is a first-class user in the social
    # graph (contacts/DMs/notifications). Empty -> synthesized as <owner_handle>@engram.local.
    owner_email: str = ""

    # M1 dashboard + onboarding (browser session on the MCP host, separate from the
    # MCP bearer-token OAuth and from the explorer's Cloudflare Access).
    # dashboard_session_secret signs the session cookie (HMAC) — REQUIRED in
    # multiuser (main() refuses to start without it). dashboard_google/github creds
    # default to the same app creds as the MCP OAuth unless overridden.
    dashboard_session_secret: str = ""
    dashboard_session_ttl_hours: int = 168  # 7 days

    # Invite email (Cloudflare Email Sending REST API). Empty api_token = mailer
    # disabled: create_invite still works, the dashboard just shows the link to
    # copy manually instead of emailing it.
    cf_email_api_token: str = ""
    cf_email_account_id: str = ""
    invite_from_email: str = "no-reply@metalfinger.xyz"
    invite_from_name: str = "Engram"

    # M2 notifications. Telegram push channel: empty bot token = channel off (email
    # + dashboard badge still work). Per-user chat linking is a later step; a user
    # with no linked chat id simply doesn't get Telegram pushes.
    telegram_bot_token: str = ""

    # Search isolation (M0.5): every Qdrant point is stamped with this tenant id
    # and every query/delete/scroll carries it as a mandatory filter. The shared
    # collection is the ONE cross-tenant surface — per-user stores override this
    # with the user's handle (see provisioning.user_settings).
    tenant_id: str = "hiren"

    # Per-tenant limits (M0.7). Applied at the current_store() seam for NON-owner
    # callers only. Quota is the tenant checkout's on-disk ceiling (checked with a
    # short TTL cache); the rate limit is tool calls per minute per token subject.
    tenant_quota_mb: int = 200
    tenant_rate_per_min: int = 120
    # A thread/DM post storm is a nastier, narrower abuse than general tool chatter,
    # so posts get their own tighter per-minute cap (0 disables). Owner exempt.
    thread_post_per_min: int = 20

    # Off-site backups (M0.8): nightly mirror of every user bare repo to ONE
    # private git remote, each user on branch users/<handle> (no per-user repo
    # creation, one deploy key). Empty = mirror disabled. The operator brain is
    # excluded — it already pushes to its own GitHub remote on every write.
    backup_remote: str = ""  # e.g. git@github.com:metalfinger/brains-mirror.git
    backup_at: str = "04:30"


@lru_cache
def get_settings() -> Settings:
    return Settings()
