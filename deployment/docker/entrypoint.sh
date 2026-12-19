#!/bin/sh
# Entry of the gateway image. On the first start it seeds a configuration file that the gateway accepts before
# any CLI is signed in: listen on all interfaces of the container (compose publishes the port on the host's
# 127.0.0.1 only), allow /work for the owner's projects, and list the four CLIs disabled. Team folders default to
# /data/teams in the data volume. The file holds no secret: secrets come as files at /run/secrets (Compose
# secrets). The owner edits the file afterwards, so it is
# config (`config/config.toml` of the clone, mounted at /config); `gw-admin setup` then enables each CLI that
# passes its checks and keeps every other key. An existing file is never touched.
set -eu

config="${GW_CONFIG:-$HOME/.config/mcp-agent-gateway/config.toml}"
if [ ! -f "$config" ]; then
    mkdir -p -m 0700 "$(dirname "$config")" 2>/dev/null || mkdir -p "$(dirname "$config")"
    umask 077
    cat > "$config" <<TOML
# Seeded by the Docker image on its first start; edit it freely. \`gw-admin setup\` updates the runtimes and keeps the rest.
port = 8766
listen_host = "0.0.0.0"
allowed_roots = ["/work"]

[runtimes.claude]
enabled = false
cli = "$(command -v claude)"

[runtimes.codex]
enabled = false
cli = "$(command -v codex)"

[runtimes.antigravity]
enabled = false
cli = "$(command -v agy)"

[runtimes.opencode]
enabled = false
cli = "$(command -v opencode)"
TOML
    echo "gw-entrypoint: wrote $config; sign in to each CLI, then run gw-admin setup" >&2
fi
exec "$@"
