# mcp-agent-gateway

An MCP server for one person that assigns, steers, and collects coding jobs on the `claude`, `codex`, and `agy` CLIs of one host. Connect Claude Code, Codex, Claude Desktop, or the claude.ai connector to it, and use the three CLIs as sub-agents: each job runs natively with the CLI's own login, in a folder you choose, and a level-1 worker can lead level-2 workers of another runtime through the same gateway.

- 12 MCP tools: `assign`, `steer`, `interrupt`, `list`, `result`, `transcript`, `archive`, `unarchive`, `delete`, `prune`, `catalog`, `peers`.
- Streamable HTTP on `127.0.0.1:<port>/mcp` only, with a gateway-issued API key on every request; Cloudflare Tunnel publishes it for the claude.ai connector.
- Approvals per runtime: `auto` (default) starts each CLI in its own unattended mode; `cli` leaves approvals to the CLI's configuration and returns `needs_input` when it asks.
- Background work: a Claude worker may run background subagents and commands; the job stays `running` until they end, and `interrupt` stops them.
- A local Codex session that assigns a job gets a message in its thread when the job ends (`notify_codex`, default on).
- State in SQLite; operator commands `mcp-gateway check` and `gw-admin register | key | pause | resume | status | principal`.

[brief.md](brief.md) lists every feature and acceptance criterion, [architecture.md](architecture.md) explains the layout and build choices, and [deployment/README.md](deployment/README.md) is the full install runbook.

## Quick start

Run these on the host where the CLIs are installed and logged in, as the user who owns the logins. Requires uv 0.13.15 or newer and Python 3.13.

1. Clone the repository into `~/mcp-agent-gateway` and install:

   ```bash
   cd ~/mcp-agent-gateway/app
   uv sync --locked --no-dev --no-editable
   ```

2. Configure: run `mkdir -p ~/.config/mcp-gateway`, copy `app/config.example.toml` to `~/.config/mcp-gateway/config.toml`, set `allowed_roots` to the folders where jobs may run, and set each `[runtimes.<name>] cli` to the output of `command -v claude codex agy`. For any of the three CLIs that is not installed, set `enabled = false` in its `[runtimes.<name>]` table. Keep the configuration folder outside `allowed_roots`.
3. Check, then run the gateway in this terminal and leave it running:

   ```bash
   .venv/bin/mcp-gateway check     # expect exit 0 and one ok line per runtime
   .venv/bin/mcp-gateway serve     # listens on 127.0.0.1:8765
   ```

4. In a second terminal, `cd ~/mcp-agent-gateway/app`, then register Claude Code. The command creates the key `claude` (scopes `read,run`) and runs `claude mcp add-json --scope user gateway -` with the key on stdin; the key is never printed:

   ```bash
   .venv/bin/gw-admin register claude --dry-run   # print the steps with the key redacted
   .venv/bin/gw-admin register claude
   ```

5. Register Codex the same way. The key goes to `~/.config/mcp-gateway/gateway-codex.env` (mode `0600`), and Codex reads it from `MCP_GATEWAY_API_KEY`:

   ```bash
   .venv/bin/gw-admin register codex
   ```

   Add the line the command prints to your shell profile and start Codex from a new shell. Then ask Claude Code or Codex to call `catalog`. Expect the list of runtimes with their versions and login status.

For a permanent service (launchd or systemd), Codex, the claude.ai connector, and a VPS behind Cloudflare Tunnel, follow [deployment/README.md](deployment/README.md).

## Run the tests

Tests run only in Docker, from the project root. Docker Compose builds the test image from this folder alone.

```bash
docker compose build
docker compose run --rm packages                 # unit tests of each package in app/packages/
docker compose up -d --wait gateway
mkdir -p out && chmod 777 out                    # the tests container writes out/junit.xml as uid 1000
docker compose run --rm tests                    # contract suite: unit and integration cases
docker compose run --rm tests pytest -m "live or vps" -rs   # skipped: need real CLI logins or a VPS
docker compose down -v
```

- Build the release files locally with `docker compose --profile build run --rm build`; they land in `out/dist/`.
- Regenerate `app/uv.lock` after a dependency change with `docker compose build`, then `docker compose --profile lock run --rm lock`; it runs `uv lock` in the test image, so it needs no host file and works on macOS and Linux.
- Behind a TLS-inspecting proxy, set `GW_EXTRA_CA_DIR` to a folder with its `*.crt` and `GW_BUILD_NETWORK=host`.
- GitHub Actions runs the same commands on every push to `main` and on every pull request (`.github/workflows/test.yml`). A pushed tag `v<version>` first checks that the tag matches the version in `app/pyproject.toml`, `app/src/mcp_gateway/__init__.py`, and a `## <version>` heading in `CHANGELOG.md`, runs the same test workflow, then builds the sdist and wheel of every package and attaches them to the GitHub release (`.github/workflows/release.yml`).

## Layout

```text
app/                    uv project mcp-gateway: src/mcp_gateway/, pyproject.toml, uv.lock,
                        config.example.toml, service/ (launchd and systemd templates)
app/packages/           the seven gw-* packages the gateway is built from, each with its own tests
tests/                  contract suite (contract/), fixtures (conftest.py), case tables (cases/)
deployment/README.md    install and operations runbook
Dockerfile compose.yaml pytest.ini   test harness
brief.md architecture.md test-report.md CHANGELOG.md project.yaml
```

## Origin

This repository is a project of the private library repository `phamviet86/viets-programming`, built from blueprint `0705-mcp-agent-gateway-py@0.5.0/bp-01-default`. Design decisions and contracts live there; [architecture.md](architecture.md) lists them.
