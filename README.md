# mcp-agent-gateway

An MCP server for one person that lets Claude Code, Codex, or any MCP client open a team per session and hand background coding jobs to the `claude`, `codex`, and `agy` CLIs of one host, whose workers call each other as peers.

- 11 MCP tools for a client: one per runtime (`claude`, `codex`, `antigravity`), `wait`, `status`, `stop`, `reply`, `runtimes`, and the file tools `upload`, `download`, and `files`. Keys created with `--tools full` get the 12 tools of 0.5.0 plus the file tools instead.
- A file channel for web, mobile, desktop, and CLI clients: send input files to a team's folder and fetch the workers' outputs, inline or through one-time URLs ([docs/usage.md](docs/usage.md#send-and-fetch-files)).
- Every job runs in the background, natively with the CLI's own login, in its team's shared folder or a folder you choose under `allowed_roots`, and keeps its vendor session for follow-ups.
- Each client session is a team; a worker can start a peer of another runtime in its team through the gateway, within team limits.
- The gateway checks each CLI against its contract before the first job on a new version; `gw-admin runtimes update` updates the CLIs safely.
- One command each to set up the host (`gw-admin setup`), install the service (`gw-admin service install`), and connect Claude Code or Codex (`gw-admin connect`).
- Streamable HTTP on `127.0.0.1:8766/mcp` only (in Docker, published on the host's `127.0.0.1` only), with a gateway-issued API key on every request. Version 1.0.0 installs beside a 0.5.0 gateway and leaves it untouched.

## Two ways to install

- Native: install the gateway with uv into `~/.agent-gateway` on a Mac or a Linux machine, install and sign in to the `claude`, `codex`, and `agy` CLIs yourself, then run `gw-admin setup` ([Install](#install) below).
- Docker, for a Linux VPS: build one image on the host from this repository. It holds the gateway and the three CLIs, so you only sign in to each CLI and run `gw-admin setup`. Workers see the container, not the VPS ([deployment/README.md](deployment/README.md#docker-install-linux-vps)).

```bash
docker compose -f deployment/docker/compose.yaml up -d --build
docker compose -f deployment/docker/compose.yaml exec -it gateway claude auth login
docker compose -f deployment/docker/compose.yaml exec -it gateway codex login --device-auth
docker compose -f deployment/docker/compose.yaml exec -it gateway agy login --no-browser
docker compose -f deployment/docker/compose.yaml exec gateway gw-admin setup
docker compose -f deployment/docker/compose.yaml restart gateway
```

## Requirements

These are the requirements of the native install; the Docker install needs only Docker with Compose and about 6 GB of disk.

- macOS or Linux, with the gateway running as the user who owns the CLI logins.
- uv 0.13.15 or newer; Python 3.13 (uv can provide it).
- At least one of the `claude`, `codex`, and `agy` CLIs, installed and signed in.
- Claude Code v2.1.327 or later for `gw-admin connect claude-code`.

## Install

Install into `~/.agent-gateway` from a clone. Keep the clone and `~/.agent-gateway` outside every folder you will list in `allowed_roots`.

```bash
git clone <repository-url> ~/src/mcp-agent-gateway
cd ~/src/mcp-agent-gateway/app
UV_PROJECT_ENVIRONMENT="$HOME/.agent-gateway/.venv" uv sync --locked --no-dev --no-editable
cp -R service config.example.toml pyproject.toml uv.lock .python-version ~/.agent-gateway/
```

Expect `~/.agent-gateway/.venv/bin/mcp-gateway` and `~/.agent-gateway/.venv/bin/gw-admin` to exist. Run the sync in `app/` of the clone, not in `~/.agent-gateway`: the vendored packages resolve only inside the clone. While a 0.5.0 gateway is installed, call every command by its absolute path, because both versions name them `mcp-gateway` and `gw-admin`.

## Quick start

1. Set up the host for each folder where jobs may run. The command finds each CLI, checks its login, runs a short contract check per runtime (it spends a little model usage), and writes `~/.config/agent-gateway/config.toml`:

   ```bash
   ~/.agent-gateway/.venv/bin/gw-admin setup --root ~/code
   ```

   Expect exit code 0 and one `pass <name> <version> approvals auto` line per working runtime.
2. Check, then install and start the service (launchd on macOS, systemd user unit on Linux):

   ```bash
   ~/.agent-gateway/.venv/bin/mcp-gateway check
   ~/.agent-gateway/.venv/bin/gw-admin service install
   ```

   Expect `curl -s http://127.0.0.1:8766/healthz` to print `{"status":"ok"}`.
3. In a terminal of your own, not one inside a Claude Code session, connect Claude Code and Codex. Each command creates its own key and adds the server `agent-gateway`; the key is never printed:

   ```bash
   ~/.agent-gateway/.venv/bin/gw-admin connect claude-code
   ~/.agent-gateway/.venv/bin/gw-admin connect codex
   ```

4. For Codex, add the profile line that `connect codex` prints to your shell profile and start Codex from a new shell; Codex reads the key from `AGENT_GATEWAY_API_KEY`.
5. Ask Claude Code or Codex to call the `runtimes` tool of `agent-gateway`. Expect each runtime with its version, login, `contract_state: ok`, and models.

Other clients, a front proxy for remote use, upgrades, and runtime updates are in [deployment/README.md](deployment/README.md).

## Usage

Talk to your client in plain language; it calls the tools. The everyday loop:

1. Call a runtime tool (`claude`, `codex`, or `antigravity`) with `task`, a session `name`, and a `cwd`. The receipt names the job, its label such as `1.1/1`, and the team `1.1`; pass `team` in every later call of the same conversation.
2. Call `wait` with the job ids or the team to block for up to 110 seconds, or keep working and call `status` later.
3. Call `reply` to answer questions or continue a session; it steers a running job when the runtime can.
4. Call `stop` to stop one job or the whole team.
5. Call `runtimes` to see which CLIs are ready.

Example prompts:

```text
Use agent-gateway: ask codex to find why the login test fails in /home/me/code/app, fix it,
and run the tests. Session name fix-login. Wait for the result and summarize it.
```

```text
In /home/me/code/app, have claude write the docs in docs/ and codex write the tests in tests/,
in the same agent-gateway team. Wait for both and report what changed.
```

```text
Show the agent-gateway status of my current team. If a job needs input, show me its questions.
```

[docs/usage.md](docs/usage.md) covers teams, job states, answering questions, peers, background work, and Codex completion messages; [docs/tools.md](docs/tools.md) has every parameter.

## Configuration

`gw-admin setup` writes `~/.config/agent-gateway/config.toml` (or `$XDG_CONFIG_HOME/agent-gateway/config.toml`, or the path in `GW_CONFIG`). The settings most readers change:

- `allowed_roots`: the folders where jobs may run; `setup --root` replaces the list.
- `[workspaces]`: each team's shared folder, used when a new session has no `cwd` and the team never named one; by default `agent-gateway-workspaces/<team>` in the first allowed root, deleted 7 days after the team's last job ([docs/usage.md](docs/usage.md#team-folders)).
- `[files]`: the file channel's limits: `max_upload_mb` (100), `inline_max_kb` (256), `ticket_ttl_s` (300), and `enabled` ([docs/configuration.md](docs/configuration.md#files-table)).
- `[runtimes.<name>] approvals`: `"auto"` (default) runs the CLI unattended; `"cli"` leaves approvals to the CLI.
- `[runtimes] connectors` and `[runtimes.<name>] connectors`: `false` (default) keeps each CLI's own MCP servers and connectors (claude.ai connectors, ChatGPT apps, your MCP servers) away from workers; `true` leaves them on. Antigravity cannot be limited ([docs/configuration.md](docs/configuration.md#connectors)).
- `port`: 8766 by default. `listen_host`: `127.0.0.1` by default; only the Docker image sets `0.0.0.0`.

Every key, default, and validation rule is in [docs/configuration.md](docs/configuration.md).

## Security

- Under `approvals = "auto"`, the default, each worker runs with your full user access and no gateway limit: it starts in `cwd` but may read, write, and run commands anywhere your user can. Only your own CLI deny rules stop it. Set `approvals = "cli"` for a runtime to let its own configuration decide.
- Anyone with a client key can start such workers. Issue one key per client, never commit or paste a key, and revoke an exposed one with `gw-admin key revoke <name>`.
- A file ticket URL (`.../files/<token>`) is a bearer credential for one transfer: it works once, for 5 minutes by default, and needs no API key. Do not paste it into a shared place.
- The gateway serves `127.0.0.1` only (the Docker image listens on all interfaces of its container and publishes the port on the host's `127.0.0.1` only). Anything that exposes it beyond the host is yours to secure.
- Stop all agent work at once with `gw-admin pause`.

Report vulnerabilities as [SECURITY.md](SECURITY.md) describes.

## Troubleshooting

- `gw-admin setup` prints `fail <name> <reason>`: fix that CLI's install or login, then run `setup` again.
- `cwd_not_allowed`: the folder is outside `allowed_roots`, or under the configuration or data folder.
- `contract_failed` or `disabled_runtime` after a CLI update: run `gw-admin runtimes check <runtime>`; roll the CLI back or wait for a fixed adapter.
- `gw-admin connect claude-code` exits 2 with a `CLAUDECODE=1` hint: run it in your own terminal.
- `gw-admin service install` times out and the service log says the gateway cannot listen on its port: another program holds it, such as a 0.5.0 gateway when `port` is 8765. Set `port` to a free port and run `service install` again.

More symptoms and fixes are in [docs/troubleshooting.md](docs/troubleshooting.md).

## Documentation

| Document | Read it to |
| --- | --- |
| [docs/usage.md](docs/usage.md) | Use the gateway day to day: teams, job states, peers |
| [docs/tools.md](docs/tools.md) | Look up every tool's parameters, results, and errors |
| [docs/configuration.md](docs/configuration.md) | Look up every `config.toml` key |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Fix a failure by its symptom |
| [deployment/README.md](deployment/README.md) | Install natively or with Docker, connect clients, update runtimes, upgrade, move from 0.5.0, release |
| [brief.md](brief.md) | See every feature and acceptance criterion |
| [architecture.md](architecture.md) | See the layout, CI, release, and changes from the blueprint |
| [test-report.md](test-report.md) | See the latest test results and open items |
| [CHANGELOG.md](CHANGELOG.md) | See what each release changed |

This repository is a project of the private library repository `phamviet86/viets-programming`, built from blueprint `0705-mcp-agent-gateway-py@1.0.0/bp-01-default`, where the design decisions and contracts live.

## Contributing

This repository takes no outside contributions. The owner and coding agents follow [CONTRIBUTING.md](CONTRIBUTING.md), which also says how to run the tests in Docker.

## License

No license has been chosen. Default copyright applies: all rights are reserved by the owner.
