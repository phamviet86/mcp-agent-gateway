# mcp-agent-gateway

An MCP server for one person that lets Claude Code, Codex, Claude Desktop, or the claude.ai connector hand coding jobs to the `claude`, `codex`, and `agy` CLIs of one host, then steer them and collect their answers.

- 12 MCP tools: `assign`, `steer`, `interrupt`, `list`, `result`, `transcript`, `archive`, `unarchive`, `delete`, `prune`, `catalog`, `peers`.
- Each job runs natively with the CLI's own login, in a folder you choose under `allowed_roots`, and keeps its vendor session for follow-ups.
- A level-1 worker can lead level-2 workers of another runtime through the same gateway, within depth, fan-out, and time limits.
- Streamable HTTP on `127.0.0.1:<port>/mcp` only, with a gateway-issued API key on every request; Cloudflare Tunnel publishes it for the claude.ai connector.
- Approvals per runtime: `auto` (default) runs each CLI unattended; `cli` leaves approvals to the CLI and returns `needs_input` when it asks.
- Claude workers may run background work; local Codex sessions get a message when their job ends.

## Requirements

- macOS or Linux, with the gateway running as the user who owns the CLI logins.
- uv 0.13.15 or newer; Python 3.13 (uv can provide it).
- At least one of the `claude`, `codex`, and `agy` CLIs, installed and signed in.

## Install

```bash
git clone <repository-url> ~/mcp-agent-gateway
cd ~/mcp-agent-gateway/app
uv sync --locked --no-dev --no-editable
```

Expect `app/.venv/bin/mcp-gateway` and `app/.venv/bin/gw-admin` to exist. Keep the checkout outside every folder you will list in `allowed_roots`.

## Quick start

1. Configure: run `mkdir -p ~/.config/mcp-gateway`, copy `app/config.example.toml` to `~/.config/mcp-gateway/config.toml`, set `allowed_roots` to the folders where jobs may run, and set each `[runtimes.<name>] cli` to the output of `command -v claude codex agy`. Set `enabled = false` in the table of any CLI that is not installed.
2. Check, then run the gateway in this terminal and leave it running:

   ```bash
   .venv/bin/mcp-gateway check     # expect exit 0 and one ok line per runtime
   .venv/bin/mcp-gateway serve     # listens on 127.0.0.1:8765
   ```

3. In a second terminal of your own, not one inside a Claude Code session (`gw-admin register claude` exits 2 there when `CLAUDECODE=1`), `cd ~/mcp-agent-gateway/app` and register Claude Code. The command creates the key `claude` (scopes `read,run`) and adds the gateway as `gateway` with the key on stdin; the key is never printed:

   ```bash
   .venv/bin/gw-admin register claude --dry-run   # print the steps with the key redacted
   .venv/bin/gw-admin register claude
   ```

4. Register Codex the same way with `.venv/bin/gw-admin register codex`. Add the line it prints to your shell profile and start Codex from a new shell; Codex reads the key from `MCP_GATEWAY_API_KEY`.
5. Ask Claude Code or Codex to call the gateway's `catalog` tool. Expect each runtime with its version, login status, and `approvals` mode.

For a permanent service (launchd or systemd), other clients, and a VPS behind Cloudflare Tunnel, follow [deployment/README.md](deployment/README.md).

## Usage

Talk to your client in plain language; it calls the tools. The everyday loop:

1. `assign`: start a job with `text`, a session `name`, and a `cwd`; optional `runtime`, `model`, `effort`. Returns a receipt at once.
2. `result` or `list`: poll until the job is `done`, `needs_input`, `failed`, or `interrupted`.
3. `steer` or `interrupt`: correct or stop a running job.
4. `transcript`: read the worker's messages, commands, and file changes.
5. `assign` with `session`: continue the same conversation, or answer a job's questions.
6. `archive`, `delete`, `prune`: tidy finished sessions.

Example prompts:

```text
Assign a job on the gateway to codex, session name fix-login, cwd /home/me/code/app:
"Find why the login test fails, fix it, and run the tests." Poll result until it is done.
```

```text
Show me the result of gateway session fix-login; if it needs input, list the questions.
```

```text
Assign two gateway jobs in parallel in /home/me/code/app: claude writes docs/, codex writes tests/.
Collect both results and summarize them.
```

[docs/usage.md](docs/usage.md) covers job states, answering `needs_input`, background work, Codex completion messages, and lead and worker delegation.

## Configuration

The file is `~/.config/mcp-gateway/config.toml` (or `$XDG_CONFIG_HOME/mcp-gateway/config.toml`, or the path in `GW_CONFIG`). A first run needs `allowed_roots` and each runtime's `cli`; `port` defaults to 8765 and each runtime's `approvals` to `"auto"`. Every key, default, and validation rule is in [docs/configuration.md](docs/configuration.md).

## Security

- Under `approvals = "auto"`, the default, each worker runs with your full user access and no gateway limit: it starts in `cwd` but may read, write, and run commands anywhere your user can. Only your own CLI deny rules stop it. Set `approvals = "cli"` for a runtime to let its own configuration decide.
- Anyone with a client key can start such workers. Issue one key per client, never commit or paste a key, and revoke an exposed one with `gw-admin key revoke <name>`.
- Stop all agent work at once with `gw-admin pause`.

Read [SECURITY.md](SECURITY.md) for the threat notes and how to report a vulnerability.

## Troubleshooting

- `mcp-gateway check` exits 2: a configuration key is wrong; the message names it.
- `cwd_not_allowed`: the folder is outside `allowed_roots`, or under the configuration or data folder.
- Every job ends `needs_input` under `approvals = "cli"`: allow the action in that CLI's configuration, or switch the runtime to `"auto"`.
- `gw-admin register` again for the same client and server name: the command revokes the earlier key once the client accepts the new one. For an existing Claude Code entry, pass `--replace` to replace it. If an active key already holds the key name, pass `--name` with another name.

More symptoms and fixes are in [docs/troubleshooting.md](docs/troubleshooting.md).

## Documentation

| Document | Read it to |
| --- | --- |
| [docs/usage.md](docs/usage.md) | Use the gateway day to day: the core loop, job states, delegation |
| [docs/tools.md](docs/tools.md) | Look up every tool's parameters, defaults, results, and errors |
| [docs/configuration.md](docs/configuration.md) | Look up every `config.toml` key |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Fix a failure by its symptom |
| [deployment/README.md](deployment/README.md) | Install as a service, expose through Cloudflare Tunnel, register clients, upgrade, release |
| [brief.md](brief.md) | See every feature and acceptance criterion |
| [architecture.md](architecture.md) | See the layout, CI, release, and changes from the blueprint |
| [test-report.md](test-report.md) | See the latest test results and open items |
| [CHANGELOG.md](CHANGELOG.md) | See what each release changed |

This repository is a project of the private library repository `phamviet86/viets-programming`, built from blueprint `0705-mcp-agent-gateway-py@0.5.0/bp-01-default`, where the design decisions and contracts live.

## Contributing

This repository takes no outside contributions. The owner and coding agents follow [CONTRIBUTING.md](CONTRIBUTING.md), which also says how to run the tests in Docker.

## License

No license has been chosen. Default copyright applies: all rights are reserved by the owner.
