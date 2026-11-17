# Engram server image. Build context = server/ :
#   docker compose -f deploy/compose.yml up -d --build
# Design + cutover steps: docs/superpowers/specs/2026-11-17-cloud-migration-design.md
FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# Dependency layer first (cache-friendly), then the package itself.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

COPY engram_server ./engram_server
RUN uv sync --frozen --no-dev

# /state is the ONLY stateful mount, and it is the process's HOME. Every default
# in the server is `~/.engram/...` (brain checkout, deploy key, per-user repos,
# engram.db, OAuth store, presence spool), so pointing HOME at the volume puts all
# of it on persistent disk without naming each path — a setting added later lands
# there too, instead of silently in the container's writable layer.
RUN useradd --uid 10001 --home-dir /state --no-create-home engram \
    && mkdir -p /state && chown engram:engram /state
ENV HOME=/state \
    PYTHONUTF8=1 \
    UV_NO_SYNC=1 \
    ENGRAM_MCP_HOST=0.0.0.0 \
    ENGRAM_MCP_PORT=9210 \
    ENGRAM_OAUTH_STORE_PATH=/state/.engram/oauth_store.json \
    FASTEMBED_CACHE_PATH=/state/.cache/fastembed

USER engram
VOLUME /state
EXPOSE 9210
CMD ["/app/.venv/bin/engram-server"]
