# Production image of mcp-agent-gateway for a Linux VPS: the gateway and the four runtime CLIs (claude, codex,
# agy, opencode) in one image. Build it on the host that runs it; nothing goes to a registry:
#
#   docker compose build
#
# The build context is the repository root (it uses only app/ and deployment/docker/entrypoint.sh; see
# Dockerfile.dockerignore). Logins, data, and work folders live in volumes (compose.yaml), the programs in the
# image (the gateway in /app), so an update is a rebuild, which preserves the volumes. The image runs as uid 10001,
# Folders follow MCP service layout v3: team folders in /data/teams, secrets as files at /run/secrets (Compose
# secrets), cache at /cache in the container layer, logs to stdout and stderr only. No secret is baked in.
# or as the owner's uid and gid (GW_UID, GW_GID, from .env) because the container writes a bind-mounted workspace.
#
# Build arguments (all optional):
#   CLAUDE_CODE_VERSION, CODEX_VERSION  npm version or tag of the two npm CLIs (default: latest)
#   NODE_VERSION                        Node.js version such as v24.1.0 (default: the current LTS release)
#   GW_UID, GW_GID                      user and group of the container (default 10001; compose passes the owner's)
#   HTTPS_PROXY, NO_PROXY               for a build behind a proxy
# `agy` has no version option: its installer fetches the current release.

FROM python:3.13-slim AS gateway
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore \
    UV_PROJECT_ENVIRONMENT=/app/.venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Optional extra CA certificates (*.crt) for a TLS-inspecting proxy; the default context holds none.
RUN --mount=type=bind,from=extra-ca,target=/extra-ca \
    sh -c 'cp /extra-ca/*.crt /usr/local/share/ca-certificates/ 2>/dev/null; update-ca-certificates >/dev/null 2>&1 || true'
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt PIP_CERT=/etc/ssl/certs/ca-certificates.crt
RUN pip install --no-cache-dir uv==0.13.15
COPY app /build/app
WORKDIR /build/app
# The lockfile decides every version; --locked fails when uv.lock and pyproject.toml disagree.
RUN --mount=type=cache,target=/root/.cache/uv,id=uv-agent-gateway-image \
    uv sync --locked --no-dev --no-editable

FROM python:3.13-slim
ARG CLAUDE_CODE_VERSION=latest
ARG CODEX_VERSION=latest
ARG NODE_VERSION=
ARG GW_UID=10001
ARG GW_GID=10001
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
RUN --mount=type=bind,from=extra-ca,target=/extra-ca \
    sh -c 'cp /extra-ca/*.crt /usr/local/share/ca-certificates/ 2>/dev/null; update-ca-certificates >/dev/null 2>&1 || true'
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt

# libatomic1: Node's official tarball needs it on the slim image. git and openssh-client: workers use them.
# apt runs over https when a proxy CA was added, because such a proxy refuses plain-HTTP apt.
ARG HTTPS_PROXY
ARG NO_PROXY
RUN if ls /usr/local/share/ca-certificates/*.crt >/dev/null 2>&1 && [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i 's#http://deb.debian.org#https://deb.debian.org#' /etc/apt/sources.list.d/debian.sources; \
        [ -z "$HTTPS_PROXY" ] || echo "Acquire::https::Proxy \"$HTTPS_PROXY\";" > /etc/apt/apt.conf.d/99proxy; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl tar gzip xz-utils git openssh-client procps libatomic1 \
    && rm -rf /var/lib/apt/lists/* /etc/apt/apt.conf.d/99proxy

# Node.js from nodejs.org: the given version, else the newest LTS release.
RUN set -e; \
    version="$NODE_VERSION"; \
    if [ -z "$version" ]; then \
        version=$(curl -fsSL https://nodejs.org/dist/index.json \
            | python -c "import json,sys; print(next(x['version'] for x in json.load(sys.stdin) if x['lts']))"); \
    fi; \
    arch=$(dpkg --print-architecture | sed 's/amd64/x64/'); \
    curl -fsSL "https://nodejs.org/dist/${version}/node-${version}-linux-${arch}.tar.xz" \
        | tar -xJ -C /usr/local --strip-components=1 --exclude='*/CHANGELOG.md' --exclude='*/LICENSE' --exclude='*/README.md'; \
    node --version

# claude, codex and opencode: npm, into /usr/local (root-owned: the CLIs never update themselves, a rebuild does).
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" "@openai/codex@${CODEX_VERSION}" "@opencode/cli@2.6.4" \
    && npm cache clean --force \
    && claude --version && codex --version

# agy: the vendor installer into /opt/agy, outside the home folder that a volume covers.
RUN mkdir -p /opt/agy && curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- --dir /opt/agy \
    && rm -rf /root/.gemini /root/.local /root/.cache \
    && /opt/agy/agy --version

# uid 10001 (MCP service layout), or the owner's uid and gid for a container that writes a bind-mounted workspace.
# /data (database, keys, team folders) and the home folder (CLI logins) are owned by it, so a new named volume at
# each path starts with that owner. /work (the allowed root) and /config are bind mounts from the host; /cache and
# /state stay in the container layer (the gateway writes no file there yet).
# The owner's gid may already exist in Debian (a Mac user has gid 20, Debian's dialout): the user then joins that group.
RUN { getent group "$GW_GID" >/dev/null || groupadd --gid "$GW_GID" gw; } \
    && useradd --create-home --uid "$GW_UID" --gid "$GW_GID" --shell /bin/bash gw \
    && mkdir -p /data /work /config /cache /state && chown "$GW_UID:$GW_GID" /data /work /config /cache /state \
    && chmod 0700 /data /cache /state
COPY --from=gateway /app /app
COPY deployment/docker/entrypoint.sh /usr/local/bin/gw-entrypoint
RUN chmod 0755 /usr/local/bin/gw-entrypoint

# SSH_CONNECTION is a placeholder that asks agy for its SSH login behavior (a file under ~/.gemini instead of a
# keyring the image lacks); it opens no connection. That the login survives a restart is unverified. The
# updaters are off: a rebuild updates.
ENV PATH=/app/.venv/bin:/opt/agy:${PATH} \
    HOME=/home/gw \
    SSH_CONNECTION="127.0.0.1 1 127.0.0.1 22" \
    AGY_CLI_DISABLE_AUTO_UPDATE=true \
    OPENCODE_DISABLE_AUTOUPDATE=1 \
    DISABLE_AUTOUPDATER=1 \
    GW_IN_CONTAINER=1 \
    GW_CONFIG=/config/config.toml \
    GW_DATA_DIR=/data \
    GW_SECRETS_DIR=/run/secrets \
    GW_STATE_DIR=/state \
    GW_CACHE_DIR=/cache \
    GW_RUN_DIR=/tmp/mcp-agent-gateway \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
USER gw
WORKDIR /work
EXPOSE 8766
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen(u.Request('http://127.0.0.1:8766/healthz', headers={'Host': '127.0.0.1:8766'}), timeout=2)"]
ENTRYPOINT ["gw-entrypoint"]
CMD ["mcp-gateway", "serve"]
