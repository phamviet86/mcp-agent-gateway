# mcp-agent-gateway

An MCP server that lets Claude Code, Codex, or any MCP client hand background coding jobs to the `claude`, `codex`, `agy`, and `opencode` CLIs of one host, so one person runs a team of workers that call each other as peers.

[![test](https://github.com/phamviet86/mcp-agent-gateway/actions/workflows/test.yml/badge.svg)](https://github.com/phamviet86/mcp-agent-gateway/actions/workflows/test.yml)

## Overview

- Provides one tool per enabled runtime (`claude`, `codex`, `antigravity`, `opencode`), plus `wait`, `status`, `stop`, `reply`, `runtimes`, `upload`, `download`, and `files`.
- Treats each client session as a team: workers share a team folder and can start a peer of another runtime.
- Runs every job in the background with the CLI's own login and keeps its vendor session for follow-ups.
- Moves files between web, mobile, desktop, or CLI clients and a team's folder, inline or through one-time URLs.
- Checks each CLI against its contract before the first job on a new version.
- Serves Streamable HTTP on `127.0.0.1:8766/mcp` only, with a gateway-issued API key on every request.

## Requirements

Native install:

- macOS or Linux; run the gateway as the user who owns the CLI logins.
- uv 0.13.15 or newer; Python 3.13 (uv can provide it).
- At least one working CLI. OpenCode requires V2 and can use free models without a provider login.
- Claude Code v2.1.327 or later, only for `gw-admin connect claude-code`.

Docker install (Linux VPS):

- Docker Engine 28 or newer with the Compose plugin 2.24 or newer, git, and about 6 GB of free disk.
- The image includes four CLIs, with OpenCode pinned to 2.6.4. Sign in where required.
- The image also builds and runs on Docker Desktop for Mac (arm64, tested 2026-12-16 with Docker Desktop 4.103). On a Mac, native is still the recommended install.
- On an ARM64 Ubuntu VPS, Claude Code, Codex, and Antigravity jobs ran in the container on 2026-12-17 ([test-report.md](test-report.md#unreleased-docker-upgrade-on-an-arm64-linux-vps-2026-12-17)).

Choose Docker for a VPS: the workers' files stay isolated and one image holds everything. Choose native for a personal machine, or when the client shares the host and workers must edit host project folders.

## Install

### Native

1. Clone the repository anywhere; the clone is source for install and upgrade only. Install the runtime into `~/.mcp-agent-gateway` (a disposable `.venv` and the service templates) from `app/` of the clone. Keep the clone, `~/.mcp-agent-gateway`, and the gateway's own folders (step 3 and the list after step 4) outside every folder you will list in `allowed_roots`.

   ```bash
   git clone <repository-url> ~/src/mcp-agent-gateway
   cd ~/src/mcp-agent-gateway/app
   UV_PROJECT_ENVIRONMENT="$HOME/.mcp-agent-gateway/.venv" uv sync --locked --no-dev --no-editable
   cp -R service config.example.toml pyproject.toml uv.lock .python-version ~/.mcp-agent-gateway/
   ```

2. Install the CLIs you want and sign in where required. For OpenCode, use `npm install -g @opencode/cli@2.6.4` and check `opencode models --standalone`. OpenCode has no OS sandbox. Setup tests and enables each working CLI, including OpenCode when free models are available.
3. Set up the host. The command checks each CLI, writes `config.toml` in the configuration folder (folder mode `0700`, file `0600`; paths are in the table below), which you then edit by hand, and makes the empty secrets folder (mode `0700`). `--root <folder>` is optional: add it, once per folder, to let clients name a project folder as `cwd`. Without it every session works in its own team folder in the data folder.

   ```bash
   ~/.mcp-agent-gateway/.venv/bin/gw-admin setup --root ~/code
   ```

4. Install and start the service (launchd on macOS, systemd user unit on Linux):

   ```bash
   ~/.mcp-agent-gateway/.venv/bin/gw-admin service install
   ```

Expect `curl -s http://127.0.0.1:8766/healthz` to print `{"status":"ok"}`. Where the files are:

| Kind | Linux | macOS |
| --- | --- | --- |
| Configuration and secrets | `~/.config/mcp-agent-gateway/` (`config.toml`, `secrets/`) | `~/Library/Application Support/mcp-agent-gateway/config/` and `secrets/` |
| Data: database, hashed keys, team folders | `~/.local/share/mcp-agent-gateway/` (team folders in `teams/`) | `~/Library/Application Support/mcp-agent-gateway/data/` (team folders in `teams/`) |
| State and cache (unused; not created on macOS) | `~/.local/state/mcp-agent-gateway/`, `~/.cache/mcp-agent-gateway/` | `~/Library/Application Support/mcp-agent-gateway/state/`, `~/Library/Caches/mcp-agent-gateway/` |
| Logs | `journalctl --user -u mcp-agent-gateway` | `~/Library/Logs/mcp-agent-gateway/out.log` and `err.log` |

Back up the configuration, secrets, and data folders, and keep the first two private. The state and cache folders can be lost. The team folders are data: the gateway deletes an idle one with every file in it after `[workspaces].idle_days` (default 7), so copy out what you keep and never put your own files there; set `idle_days = 0` to keep every folder.

Both installs use `127.0.0.1:8766` by default and each has its own database and keys, so run one per host. To run both, give the native install a free `port` in its `config.toml`, restart it, and use that port in its client entries.

### Docker on a Linux VPS

The same steps build on Docker Desktop for Mac; see the notes in [deployment/README.md](deployment/README.md#docker-install-linux-vps).

1. Clone the repository on the VPS. Copy `.env.example` to `.env` (mode `0600`) and set `UID` and `GID` to the numbers `id -u` and `id -g` print: the container runs as you, so you can edit what the workers write. Create the workspace folder and a private `config/` as yourself, then build and start the image from the clone root, where `compose.yaml` is:

   ```bash
   mkdir -p ~/mcp-workspace/mcp-agent-gateway config
   chmod 0700 config
   docker compose up -d --build
   ```

2. Sign in to the CLIs you need inside the container. Skip the OpenCode login for free models.

   ```bash
   docker compose exec -it gateway claude auth login
   docker compose exec -it gateway codex login --device-auth
   docker compose exec -it gateway agy login --no-browser
   docker compose exec -it gateway opencode auth login
   ```

3. Enable the working runtimes, then restart so the gateway reads the new configuration:

   ```bash
   docker compose exec gateway gw-admin setup
   docker compose restart gateway
   ```

Expect `setup` to print one `pass <name> <version> approvals auto` line per working runtime, and `curl -s http://127.0.0.1:8766/healthz` to print `{"status":"ok"}`. On the VPS the workers see `/work`, the workspace folder you created, for your own projects; sessions that name no `cwd` work in `/data/teams/<team label>` in the data volume. Mounts, volumes, backup, and update are in [deployment/README.md](deployment/README.md#docker-install-linux-vps).

## Quick start

1. Check the configuration, database, secrets, and runtimes (native: `~/.mcp-agent-gateway/.venv/bin/mcp-gateway check`; Docker: `docker compose exec gateway mcp-gateway check`). Expect exit code 0 with `ok` lines (and `skip` for a disabled runtime), then check the port with `curl -s http://127.0.0.1:8766/healthz`.
2. Connect a client.
   - Native: run these in a terminal of your own, not inside a Claude Code session. Each command creates a key and adds the server `mcp-agent-gateway`; the key is never printed.

     ```bash
     ~/.mcp-agent-gateway/.venv/bin/gw-admin connect claude-code
     ~/.mcp-agent-gateway/.venv/bin/gw-admin connect codex
     ```

   - Docker: create a key, then give it to the client over an SSH tunnel as [deployment/README.md](deployment/README.md#connect-clients-1) describes.

     ```bash
     docker compose exec gateway gw-admin key create --name <client>
     ```

3. Native Codex: add the profile line that `connect codex` prints to your shell profile and start Codex from a new shell; Codex reads the key from `MCP_AGENT_GATEWAY_API_KEY`. Docker: set `MCP_AGENT_GATEWAY_API_KEY` on the client machine and add the Codex entry of [Manual entries](deployment/README.md#manual-entries).
4. Ask your client to call the `runtimes` tool of `mcp-agent-gateway`. Check each runtime's version, login, contract state and models. Codex and Antigravity also show remaining [usage windows](docs/tools.md#runtimes).

## Usage

Talk to your client in plain language; it calls the tools. The everyday loop:

1. Call a runtime tool (`claude`, `codex`, `antigravity`, or `opencode`) with `task`, a session `name`, and a `cwd`. Pass the `team` from the receipt in every later call of the conversation.
2. Call `wait` to block for up to 90 seconds, or keep working and call `status` later.
3. Call `reply` to answer a worker's questions or continue a session, and `stop` to stop a job or the team.

```text
Use mcp-agent-gateway: ask codex to find why the login test fails in <project folder>, fix it,
and run the tests. Session name fix-login. Wait for the result and summarize it.
```

A session that names no `cwd` works in its team folder, `<data folder>/teams/<team label>` (in Docker, `/data/teams/<team label>`). In Docker, a `cwd` is a path inside the container, such as `/work/code/app`. [docs/usage.md](docs/usage.md) covers teams, job states, peers, and files; [docs/tools.md](docs/tools.md) has every parameter.

## Configuration

`gw-admin setup` seeds `config.toml` in the configuration folder (in Docker, `config/config.toml` of the clone, mounted at `/config`) and you edit it afterwards. The database, the hashed keys, and the team folders live in the data folder (in Docker, the volume `mcp-agent-gateway-data`). Linux and macOS paths are in the table under [Native](#native). Two settings matter first:

- `allowed_roots`: the folders where a client may name a `cwd`; `gw-admin setup --root <folder>` replaces the list. It may be empty: then every session works in its team folder. Only an explicit `[workspaces].root` moves the team folders; `allowed_roots` alone does not.
- `[runtimes.<name>] approvals`: `"auto"` (default) runs the CLI unattended; `"cli"` leaves approvals to the CLI.

Two more settings you may change: `port` (default 8766) and `listen_host` (default `127.0.0.1`; only the Docker image sets `0.0.0.0`). In Docker, a changed port must match on both sides of the Compose mapping and in the image health check, or direct clients get 421 ([configuration.md](docs/configuration.md#listen_host)).

Restart the service after a change. Every key, default, and rule is in [docs/configuration.md](docs/configuration.md).

## Security

> [!WARNING]
> With the default `approvals = "auto"`, each worker runs with your full user access: it starts in `cwd` but may read, write, and run commands anywhere your user can. Set `approvals = "cli"` for a runtime to let its own configuration decide.

- Anyone with a client key can start such workers. Issue one key per client (the gateway stores only its hash and shows it once), keep each key in `MCP_AGENT_GATEWAY_API_KEY` or your client's secret store (the one exception is the `0600` Codex env file that `gw-admin connect codex` writes in the configuration folder), never in `config.toml` or a repository, and revoke an exposed one with `gw-admin key revoke <name>`.
- Secrets are files, never environment values: a secret goes in its own file (mode `0600`) in the secrets folder (see the table under [Native](#native)) or, in Docker, in `./secrets/` granted as a Compose secret. The gateway issues its own client keys and reads no secret file yet; `mcp-gateway check` lists the files it finds, never a value.
- The `cwd` and file-path checks limit where a client may point a job; they are no isolation. A worker runs as your user and can read the database beside its team folder.
- A file ticket URL (`.../files/<token>`) works once, for 300 seconds by default, with no key. Change that with `[files] ticket_ttl_s`, or remove the file tools with `[files] enabled = false`.
- The native listener is loopback only. Docker listens on all interfaces of the container and publishes the port on the host's `127.0.0.1`; containers on the same Docker network can reach it directly. Securing anything that exposes it beyond the host is your job.
- Run `gw-admin pause` to stop all agent work at once.

Report vulnerabilities as [SECURITY.md](SECURITY.md) describes.

## Troubleshooting

- `gw-admin setup` prints `fail <name> <reason>`: fix that CLI's install or login, then run `setup` again.
- `cwd_not_allowed`: the folder is outside `allowed_roots` and the team folders, or is the configuration, data, state, cache, or secrets folder itself or inside it (a team folder in `<data folder>/teams` is the one exception).
- `gw-admin connect claude-code` exits 2 with a `CLAUDECODE=1` hint: run it in your own terminal.
- `service install` times out because the port is taken (for example by the Docker install of this project on 8766): stop that install, or set `port` to a free port, and run it again.

More symptoms are in [docs/troubleshooting.md](docs/troubleshooting.md).

## Documentation

| Document | Read it to |
| --- | --- |
| [docs/usage.md](docs/usage.md) | Use the gateway day to day: teams, job states, peers, files |
| [docs/tools.md](docs/tools.md) | Look up every tool's parameters, results, and errors |
| [docs/configuration.md](docs/configuration.md) | Look up every `config.toml` key |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Fix a failure by its symptom |
| [deployment/README.md](deployment/README.md) | Install natively or with Docker, connect clients, update, upgrade, release |
| [architecture.md](architecture.md) | See the layout, CI, release, and changes from the blueprint |
| [brief.md](brief.md) | See every feature and acceptance criterion |
| [test-report.md](test-report.md) | See the latest test results |
| [CHANGELOG.md](CHANGELOG.md) | See what each release changed |

## Contributing

This repository takes no outside contributions. The owner and coding agents follow [CONTRIBUTING.md](CONTRIBUTING.md), which also says how to run the tests in Docker.

## License

This repository has no license file: default copyright applies, and the owner reserves all rights.
