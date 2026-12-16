#!/bin/sh
# Entry of the gateway image. On the first start it writes a configuration file that the gateway accepts before
# any CLI is signed in: listen on all interfaces of the container (compose publishes the port on the host's
# 127.0.0.1 only), allow /work, and list the three CLIs disabled. `gw-admin setup` then enables each CLI that
# passes its checks and keeps every other key. An existing file is never touched.
set -eu

config="${GW_CONFIG:-$HOME/.config/agent-gateway/config.toml}"
if [ ! -f "$config" ]; then
    mkdir -p -m 0700 "$(dirname "$config")"
    umask 077
    cat > "$config" <<TOML
# Written by the Docker image on its first start; \`gw-admin setup\` updates the runtimes and keeps the rest.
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
TOML
    echo "gw-entrypoint: wrote $config; sign in to each CLI, then run gw-admin setup" >&2
fi
exec "$@"
