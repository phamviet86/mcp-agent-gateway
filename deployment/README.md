# Deploy mcp-agent-gateway

Install gateway 1.0.0 natively on its host into `~/.agent-gateway`, run it as a service on `127.0.0.1:8766`, connect each client, keep the runtime CLIs up to date, and upgrade or release it. The host is a Mac with a launchd agent or a Linux machine with a systemd user unit. Version 1.0.0 installs beside a 0.5.0 gateway and never touches it.

The facts below come from the stack documents of the library repository `phamviet86/viets-programming` (`stacks/07-ai-apps/0705-mcp-agent-gateway-py/`: `system-design/flows/deployment-and-client-setup.md` and the contracts 0401 and 0903). Steps those documents mark `unverified` keep the mark here. Library documents are named by their path in that repository.

## Contents

- [Before you start](#before-you-start)
- [Install identity](#install-identity)
- [Install](#install)
- [Service](#service)
- [Connect clients](#connect-clients)
- [Update the runtime CLIs](#update-the-runtime-clis)
- [Upgrade and rollback](#upgrade-and-rollback)
- [Move from 0.5.0](#move-from-050)
- [Reach beyond the host](#reach-beyond-the-host)
- [Release](#release)
- [Done when](#done-when)
- [If it fails](#if-it-fails)

## Before you start

- Run every step as the user who owns the runtime CLI logins, never as root. All uv paths follow the home directory of the user that runs uv, so install and run the service as the same user. Source: library `13-developer-tools-and-workflow/1304-package-and-tool-management/installing-python-services-with-uv.md`, <https://docs.astral.sh/uv/reference/storage/>.
- Expect `uv --version` to print 0.13.15 or newer. Install uv with its standalone installer, pinned: `curl -LsSf https://astral.sh/uv/0.13.15/install.sh | sh`, or `brew install uv` on a Mac that uses Homebrew. <https://docs.astral.sh/uv/getting-started/installation/>
- Expect `python3 --version` to be 3.13 or newer, or let uv provide Python 3.13 (`app/.python-version` pins it).
- Install each runtime CLI natively and sign in with its normal login: `claude`, then `/login`; `codex login`; `agy`, then sign in. On a Mac the logins may sit in the Keychain.
- The gateway always runs natively, never in a container: a Mac login in the macOS Keychain leaves no file to mount (stack ADR 0002).
- Read each vendor's current terms before you run the CLIs unattended, Google's for Antigravity included.

## Install identity

Every name of 1.0.0 differs from 0.5.0, so both run at once (library contract 0903, "Install identity").

| Item | 1.0.0 | 0.5.0, left untouched |
| --- | --- | --- |
| Install folder | `~/.agent-gateway` | `~/mcp-gateway` or the 0.5.0 checkout |
| Configuration file | `~/.config/agent-gateway/config.toml` (or under `$XDG_CONFIG_HOME`) | `~/.config/mcp-gateway/config.toml` |
| Data folder | `~/.local/share/agent-gateway` (or under `$XDG_DATA_HOME`) | `~/.local/share/mcp-gateway` |
| Default port | `8766` | `8765` |
| launchd agent | `local.agent-gateway`, `~/Library/LaunchAgents/local.agent-gateway.plist` | `local.mcp-gateway` |
| launchd logs | `~/Library/Logs/agent-gateway.out.log`, `~/Library/Logs/agent-gateway.err.log` | `~/Library/Logs/mcp-gateway.*.log` |
| systemd user unit | `agent-gateway.service` | `mcp-gateway.service` |
| MCP server name in clients | `agent-gateway` | `gateway` |
| Codex key variable and file | `AGENT_GATEWAY_API_KEY`, `~/.config/agent-gateway/agent-gateway-codex.env` | `MCP_GATEWAY_API_KEY`, `~/.config/mcp-gateway/gateway-codex.env` |

- Both versions name their commands `mcp-gateway` and `gw-admin`. Call each by its absolute path, such as `~/.agent-gateway/.venv/bin/gw-admin`, and link neither into `~/.local/bin` while both installs exist.

## Install

1. Clone this repository, or update a clone, at the commit or tag to install. Keep the clone outside every folder you will list in `allowed_roots`.

   ```bash
   git clone <repository-url> ~/src/mcp-agent-gateway
   ```

2. Install the production environment into `~/.agent-gateway` from `app/` of the clone:

   ```bash
   cd ~/src/mcp-agent-gateway/app
   UV_PROJECT_ENVIRONMENT="$HOME/.agent-gateway/.venv" uv sync --locked --no-dev --no-editable
   ```

   Expect `~/.agent-gateway/.venv/bin/mcp-gateway` and `~/.agent-gateway/.venv/bin/gw-admin` to exist. `--locked` fails when `uv.lock` and `pyproject.toml` disagree; `--no-dev` skips the test packages; `--no-editable` installs every package into the environment, so it works without the clone. <https://docs.astral.sh/uv/concepts/projects/sync/>, <https://docs.astral.sh/uv/reference/environment/>
3. Copy the service templates and the version records into the install folder:

   ```bash
   cp -R service config.example.toml pyproject.toml uv.lock .python-version ~/.agent-gateway/
   ```

   `gw-admin service install` reads the templates from `service/` of the folder that holds `.venv`.
4. Set up the host, once per folder where clients may send work:

   ```bash
   ~/.agent-gateway/.venv/bin/gw-admin setup --root ~/code --root ~/work
   ```

   It finds each CLI (the configured path, then `claude`, `codex`, `agy` on `PATH`), checks its login, runs the contract check per runtime (version, login, models, a smoke run, an interrupt, and the isolation of the gateway entries), records each result, and writes `~/.config/agent-gateway/config.toml` with mode `0600`. Expect exit code 0, one `pass <name> <version> approvals <mode>` line per working runtime, and a note on the vendors' terms. Fix each `fail <name> <reason>` line and run `setup` again. `--check` runs the checks and writes nothing. Each check spends a little model usage.
5. Review the file: `approvals` is `"auto"` for every runtime by default, which runs each CLI unattended with your full user access ([docs/configuration.md](../docs/configuration.md#approvals-modes), [SECURITY.md](../SECURITY.md)). Keep the configuration folder and the data folder outside every allowed root.
6. Check the installation:

   ```bash
   ~/.agent-gateway/.venv/bin/mcp-gateway check
   ```

   Expect exit code 0, one `ok` line each for `config`, `database`, and `notify_codex`, and one line per runtime that ends with `approvals <mode>`.
7. Install the service ([Service](#service)), then connect the clients ([Connect clients](#connect-clients)).

End state: `curl -s http://127.0.0.1:8766/healthz` returns `{"status":"ok"}`, and a connected client lists the 8 tools of `agent-gateway`.

- Running `uv sync` in `~/.agent-gateway` instead of `app/` of the clone fails: the vendored packages under `app/packages/` resolve only inside the clone.
- Keep the Mac logged in: whether a launchd agent reads Keychain logins with no console login is unverified (stack gap G4).

## Service

Install, replace, or remove the service with one command each, as the user who runs the gateway:

```bash
~/.agent-gateway/.venv/bin/gw-admin service install
~/.agent-gateway/.venv/bin/gw-admin service uninstall
```

- `service install` renders `service/local.agent-gateway.plist.template` (macOS) or `service/agent-gateway.service.template` (Linux) with your home folder, the install folder, and a `PATH` that holds each configured CLI's folder; writes it to `~/Library/LaunchAgents/local.agent-gateway.plist` or `~/.config/systemd/user/agent-gateway.service`; loads it; and waits up to 15 seconds for `/healthz`. Exit 0 means the service answers. An existing 1.0.0 service file is unloaded and replaced; a 0.5.0 service file has another name and is never touched.
- On Linux, `service install` prints `loginctl enable-linger <user>` when linger is off. Run it once, so the user manager starts at boot and stays after logout. <https://www.freedesktop.org/software/systemd/man/latest/loginctl.html>
- `service uninstall` unloads and removes the service file and keeps the configuration file and the data folder.
- Restart after a configuration change: `launchctl kickstart -k gui/$(id -u)/local.agent-gateway` on macOS, `systemctl --user restart agent-gateway` on Linux.
- Status: `launchctl print gui/$(id -u)/local.agent-gateway` on macOS, `systemctl --user status agent-gateway` on Linux.
- Logs: `~/Library/Logs/agent-gateway.out.log` and `~/Library/Logs/agent-gateway.err.log` on macOS, which launchd does not rotate (unverified); `journalctl --user -u agent-gateway` on Linux (unverified).
- The launchd agent sets `ExitTimeOut` to 40 seconds and the systemd unit `TimeoutStopSec=40` with `KillMode=control-group`, above the gateway's 30-second shutdown, so running jobs are interrupted and their process groups killed before the service manager kills the gateway. launchd's own default is "system-defined" per the launchd.plist(5) man page (unverified on a current Apple page). <https://www.freedesktop.org/software/systemd/man/latest/systemd.kill.html>
- A service runs no login shell. When a runtime CLI is a Node script, the folder of `node` must be on the service `PATH`; edit the service file by hand when `service install` did not add it.
- Fallback when user units are unavailable on Linux: a system unit with `User=<user>`; the CLIs must then be logged in under that user.

### Antigravity signed in over SSH (Linux)

Do this on a Linux host where you signed in to `agy` over SSH. Without it, the service reports `antigravity` as not logged in and disables it, although `agy` works in your SSH session ([cause and detection](../docs/troubleshooting.md#antigravity-login-under-a-linux-service)).

1. Create the drop-in `~/.config/systemd/user/agent-gateway.service.d/antigravity-login.conf`:

   ```ini
   [Service]
   Environment="SSH_CONNECTION=127.0.0.1 1 127.0.0.1 22"
   ```

2. Load it and restart:

   ```bash
   systemctl --user daemon-reload
   systemctl --user restart agent-gateway
   ```

3. Call the `runtimes` tool from a client and expect `antigravity` enabled and logged in. Do not rely on `gw-admin setup` or `mcp-gateway check` over SSH: both pass without the drop-in.

- The value is a placeholder that makes `agy` act as in an SSH session; it opens no connection. The workers of the other CLIs also see the variable.

## Connect clients

Every client sends `Authorization: Bearer <key>`. Each connection is a new client with its own key, the `simple` tool set unless `--tools full`, and peers on unless `--no-peers`. One key reaches every enabled runtime.

### gw-admin connect

On the gateway host, in a terminal of your own, not inside a Claude Code session:

```bash
~/.agent-gateway/.venv/bin/gw-admin connect claude-code --dry-run   # print the steps, key redacted
~/.agent-gateway/.venv/bin/gw-admin connect claude-code             # key "claude-code", server "agent-gateway", user scope
~/.agent-gateway/.venv/bin/gw-admin connect codex                   # key "codex", env file + codex mcp add
```

- Claude Code: the command runs `claude mcp get agent-gateway` first and stops on an existing entry, then `claude mcp add-json --scope user agent-gateway -` with the JSON on stdin, so the key never reaches a command line. Claude Code keeps the key in `~/.claude.json`. Needs Claude Code v2.1.327 or later. <https://code.claude.com/docs/en/mcp>
- Codex: the command writes `~/.config/agent-gateway/agent-gateway-codex.env` (mode `0600`) with `export AGENT_GATEWAY_API_KEY=<key>` and runs `codex mcp add agent-gateway --url http://127.0.0.1:8766/mcp --bearer-token-env-var AGENT_GATEWAY_API_KEY`. Add the printed line `[ -f <file> ] && . <file>` to your shell profile and start Codex from a new shell. A Codex started from a desktop app reads no shell profile, so it does not get the key this way. <https://learn.chatgpt.com/docs/extend/mcp>
- Inside a Claude Code session (`CLAUDECODE=1`), `connect claude-code` exits 2 with a hint and creates no key, because `claude mcp add-json ... -` refuses stdin there. `--dry-run` works anywhere.
- Options: `--name`, `--principal`, `--scopes`, `--tools simple|full`, `--no-peers`, `--url`, `--server-name`, `--cli`, `--env-var`, `--replace`, `--dry-run`.
- To connect again, pass a new `--name`: `connect codex --name codex-2` replaces the Codex entry, and `connect claude-code --name claude-2 --replace` removes and re-adds the Claude Code entry. Once the client accepts the new key, `gw-admin` revokes the earlier key of the same client and server name and prints its key id. A failed client command revokes the new key and restores the earlier env file.
- Both commands act only on `agent-gateway`. The 0.5.0 entry `gateway`, its env file, and its keys stay as they are.
- Check: `claude mcp get agent-gateway` shows `Authorization: [REDACTED]`; `codex mcp list` lists `agent-gateway` (and, unchanged, `gateway`); each client lists the 8 tools of `agent-gateway` and answers `runtimes`.

### claude.ai connector

claude.ai connects from Anthropic's cloud, so it needs a public HTTPS URL that the host's own front proxy serves ([Reach beyond the host](#reach-beyond-the-host)).

1. On the gateway host, in a terminal, run `~/.agent-gateway/.venv/bin/gw-admin connect claude-ai --url https://<public host>/mcp`. It refuses a missing URL, `http://`, `127.0.0.1`, and `localhost`, and prints the form values: name `agent-gateway`, the URL, authentication "Static headers", header `Authorization`, value `Bearer <key>`.
2. In claude.ai, add a custom connector with those values, then clear the key from the terminal scrollback.
3. Open a chat, enable the connector, and ask it to list its tools. Expect the 8 tools.

- claude.ai cannot edit connector authentication: to change the key, run `connect claude-ai` again, remove the connector, and add it again; the new key revokes the earlier one. <https://claude.com/docs/connectors/building/authentication>
- On Team and Enterprise plans every member shares that key; add `--principal team` when members must not see the owner's sessions.
- The connector listed tools and answered calls in a partial live run on 2026-12-15, with a key that `connect claude-ai` did not make; the `connect claude-ai` steps are untested live until case `T0401-32` runs in full ([test-report.md](../test-report.md#live-run-on-linux-vps-2026-12-15)).

### Manual entries

For other clients, other scopes, and other machines. Create a key with `~/.agent-gateway/.venv/bin/gw-admin key create --name <client>`, which prints `gwk_<key_id>_<secret>` once; add `--scopes read` for a read-only client or `--tools full` for the 12 tools. Supply the key in the variable `GW_API_KEY`, never as a literal value in a committed file.

- Claude Code: `claude mcp add --transport http --scope user agent-gateway http://127.0.0.1:8766/mcp --header 'Authorization: Bearer ${GW_API_KEY}'`, or an entry with `"type": "http"`, the URL, and `"headers": {"Authorization": "Bearer ${GW_API_KEY}"}` in a project's `.mcp.json`. Whether `claude mcp add --header` expands `${VAR}` at add time is unverified; confirm with `claude mcp get agent-gateway`.
- Codex: a table `[mcp_servers.agent-gateway]` with `url = "http://127.0.0.1:8766/mcp"` and `bearer_token_env_var = "GW_API_KEY"` in `~/.codex/config.toml`. Name the entry `agent-gateway` and keep it out of project `.codex/config.toml` files, so Codex workers turn it off and never hold its key.
- Antigravity: `agy mcp add --type http -H "Authorization: Bearer $GW_API_KEY" gw-local http://127.0.0.1:8766/mcp`. This stores the expanded key in `~/.gemini/config/mcp_config.json`; keep that file out of every repository. Whether `agy acp` workers load these entries is unverified, and the gateway cannot turn them off, so prefer no gateway entry in Antigravity's own configuration on the gateway host.
- VS Code: register an HTTP MCP server with the URL and an `Authorization: Bearer` header; the exact entry format is unverified, so read VS Code's official MCP configuration page first.
- Run `gw-admin key list` and expect a row per key with no secret. Treat a key pasted into chat, a ticket, or a log as exposed and revoke it with `gw-admin key revoke <name>`.

## Update the runtime CLIs

Claude Code and the Antigravity CLI update themselves by default, and a new CLI version can break an adapter. The gateway checks each new version before its first job; this procedure updates a CLI on purpose.

1. See each CLI's version and contract state: call the `runtimes` tool from a client, or run:

   ```bash
   ~/.agent-gateway/.venv/bin/gw-admin runtimes check all
   ```

2. Update one runtime or all, as the user who owns the gateway, never as root:

   ```bash
   ~/.agent-gateway/.venv/bin/gw-admin runtimes update all
   ```

   For each runtime it refuses new jobs (`runtime_updating`), waits up to `--timeout` seconds (default 600) for running jobs (`--force` stops them), prints and runs the vendor's update command for the detected install method, and runs the contract check. When the install method is unknown, it prints the vendor's commands and runs nothing: run the one that fits your install, or pass `--method <method>`.
3. Expect exit code 0, a `<runtime>: version <before> -> <after>` line, and `contract ok` per runtime. On `contract failed at <step>`, the gateway refuses that runtime's jobs: roll the CLI back with the vendor's method, or wait for a fixed adapter, then run `gw-admin runtimes check <runtime>`.

End state: `gw-admin runtimes check all` exits 0, and `runtimes` shows `contract_state: "ok"` on the new version of each runtime.

- To keep a CLI from changing between checks, turn its auto-update off with the vendor's setting; otherwise the check before the next job catches the change. Source: library `09-artificial-intelligence/0903-ai-agents-and-tool-protocols/driving-coding-agent-runtimes.md`, section "Update commands and auto-update".
- Set `[runtimes].daily_check = true` to add one check per runtime a day.

## Upgrade and rollback

Upgrade a 1.0.x install to a later 1.x version. An install still in `~/agent-gateway` moves first: see [Move the install folder](#move-the-install-folder-to-agent-gateway). A 0.x install is never upgraded; see [Move from 0.5.0](#move-from-050).

1. Pause and wait for running jobs when they matter: `~/.agent-gateway/.venv/bin/gw-admin pause`, then `gw-admin status`. A restart fails every running job with `gateway_restart`.
2. Update the clone: `git -C ~/src/mcp-agent-gateway pull`, or check out the release tag.
3. Sync with a reinstall of the 8 local packages, because their version stays the same between builds and a plain sync keeps the installed code:

   ```bash
   cd ~/src/mcp-agent-gateway/app
   UV_PROJECT_ENVIRONMENT="$HOME/.agent-gateway/.venv" uv sync --locked --no-dev --no-editable \
     --reinstall-package mcp-gateway --reinstall-package gw-jobs --reinstall-package gw-store \
     --reinstall-package gw-auth --reinstall-package gw-tooling --reinstall-package gw-runtime-claude \
     --reinstall-package gw-runtime-codex --reinstall-package gw-runtime-antigravity
   cp -R service config.example.toml pyproject.toml uv.lock .python-version ~/.agent-gateway/
   ```

4. Run `~/.agent-gateway/.venv/bin/mcp-gateway check`; expect exit code 0.
5. Restart: `launchctl kickstart -k gui/$(id -u)/local.agent-gateway` on macOS, `systemctl --user restart agent-gateway` on Linux. A new migration runs at start, after a `gateway-pre-migrate-*.db` backup in the data folder.
6. Run `gw-admin resume` if you paused in step 1.

- Roll back by checking out the previous tag in the clone and repeating steps 3 to 5. A database already migrated forward stays at its version; when the older code cannot open it, stop the service and restore the `gateway-pre-migrate-*.db` backup (unverified: no test covers a rollback across a migration). <https://docs.astral.sh/uv/concepts/projects/sync/>

### Move the install folder to ~/.agent-gateway

Earlier 1.0.0 builds installed into `~/agent-gateway`; the install folder is now the hidden `~/.agent-gateway`. A virtual environment cannot be moved, so install again and point the service at the new folder. The configuration, the data folder, the keys, and the client entries stay as they are.

1. Pause and wait for running jobs when they matter: `~/agent-gateway/.venv/bin/gw-admin pause`.
2. Do steps 2 and 3 of [Install](#install) into `~/.agent-gateway`.
3. Run `~/.agent-gateway/.venv/bin/gw-admin service install`: it replaces the service file with one that runs from the new folder, and waits for `/healthz`.
4. Run `~/.agent-gateway/.venv/bin/gw-admin resume` if you paused, then `gw-admin status`.
5. Remove the old folder: `rm -rf ~/agent-gateway`.

## Move from 0.5.0

1.0.0 is a new install with its own names (see [Install identity](#install-identity)); nothing carries over from 0.5.0.

1. Leave the 0.5.0 gateway running. Do [Install](#install), [Service](#service), and [Connect clients](#connect-clients) for 1.0.0. Expect both gateways to answer: 0.5.0 on 8765, 1.0.0 on 8766.
2. Note the changes a 0.5.0 user meets:
   - The client tools come from `agent-gateway` (Claude Code: `mcp__agent-gateway__<tool>`), next to the 0.5.0 `gateway` tools.
   - New keys get the simple tools; create a key with `--tools full` for the 12 tools of 0.5.0.
   - `gw-admin register` is gone; use `gw-admin connect`.
   - Codex reads `AGENT_GATEWAY_API_KEY`; add the new profile line from `connect codex` and keep or drop the 0.5.0 line.
   - Delegation by depth is gone: workers start peers in their team, within the team limits.
   - 0.5.0 sessions, jobs, and keys stay in the 0.5.0 database; 1.0.0 starts empty.
3. Retiring 0.5.0 is a separate decision. When you make it, remove its service, client entries (`gateway`), env file, and folders with the 0.5.0 commands; 1.0.0 never does.

## Reach beyond the host

The gateway serves `127.0.0.1` only. Exposing it to other machines or to the claude.ai connector is the host's job, outside this project.

- Put a tunnel or reverse proxy in front that terminates HTTPS, sends `Host: <public_hostname>`, and forwards `Authorization` unchanged.
- Set `public_hostname` in the configuration file to that host name, then restart the service.
- To share one host name between services by path, set `public_path` to the path the proxy forwards, such as `/agents`, and publish only that path. The endpoint is then `https://<public host>/agents`; local clients and workers keep using `/mcp`.
- Keep inbound traffic on the port blocked in the host firewall; the front proxy reaches the gateway on `127.0.0.1`.
- Allow responses held open for up to 110 seconds, with an SSE comment every `keepalive_s` seconds, for `wait` and task results.
- Check from another machine: `curl -s -o /dev/null -w '%{http_code}' -X POST https://<public host>/mcp` prints `401`; with `public_path`, use that path instead of `/mcp`.

### Cloudflare Tunnel

Settings for a published route of a Cloudflare Tunnel that runs on the gateway host, checked with a remotely-managed tunnel and cloudflared 2026.12.0:

| Setting | Value |
| --- | --- |
| Hostname | `mcp.<domain>` |
| Path | An anchored regex, such as `^/agents$`. An unanchored `agents` matches anywhere in the path |
| Service URL | `http://127.0.0.1:8766`, with no path |
| HTTP Host Header (`httpHostHeader`) | `mcp.<domain>`, the public host name |
| `public_hostname` in `config.toml` | `mcp.<domain>`, the same name |
| `public_path` in `config.toml` | `/agents`, the path the regex matches; leave it empty when the route publishes `/mcp` |

- The Path field only selects the route; the tunnel forwards the request path unchanged. `cloudflared tunnel ingress validate` rejects a service URL with a path (`ingress rules don't support proxying to a different path on the origin service`), so the gateway must serve the public path itself through `public_path`.
- `Authorization` passes through the tunnel unchanged: a request without a key gets the gateway's own 401.
- A `wait` of about one minute returned through the tunnel, with an SSE comment every 15 seconds. The full 110 seconds is untested.

## Release

The user creates each release; agents do not push tags.

1. Bump `version` in `app/pyproject.toml` and `__version__` in `app/src/mcp_gateway/__init__.py`, and give `CHANGELOG.md` a `## <version> - <date>` section; push to `main` and wait for the `test` workflow to pass. For 1.0.0 these are already in place.
2. Run "Checklist before publishing" of the library document `13-developer-tools-and-workflow/1305-technical-documentation/github-repository-documentation.md`.
3. Create the tag `v<version>` in one of two ways, from an account that may push tags:
   - Run `git tag -a v<version> -m "mcp-gateway <version>"`, then `git push origin v<version>`.
   - Or on the repository page, open Releases, choose "Draft a new release", type the new tag `v<version>` on `main`, and publish.
4. The `release` workflow checks the versions, runs the tests, builds the sdists and wheels, and attaches them to the release (creating it for a pushed tag). Expect 18 files on the release page: an sdist and a wheel each for `mcp-gateway` and the 8 vendored packages.

- The workflow creates the release with `gh release create --generate-notes`. Generated notes list merged pull requests, so with direct pushes to `main` they hold little more than the full-changelog link; `CHANGELOG.md` is the record of changes. <https://docs.github.com/en/repositories/releasing-projects-on-github/automatically-generated-release-notes>
- The release files record the version. Install from a clone, as above, so `uv.lock` decides every version.

## Done when

- `mcp-gateway check` exits 0, `/healthz` returns `{"status":"ok"}` on port 8766, and the 0.5.0 gateway, when present, still answers on its own port (case `T0903-21`).
- `gw-admin setup` passed each signed-in runtime (case `T0903-19`), and `gw-admin runtimes check all` exits 0.
- Claude Code and Codex, each connected with `gw-admin connect`, list the 8 tools, start a job with a runtime tool, and collect it with `wait` (case `T0602-50`).
- With a front proxy that the host provides, the claude.ai connector lists the 8 tools (cases `T0401-17` and `T0401-32`).

## If it fails

The common install and service failures are below; [docs/troubleshooting.md](../docs/troubleshooting.md) lists every symptom, including client connection, runtime, and job errors.

- `uv sync` cannot find a `gw-*` package: the sync ran outside `app/` of the clone.
- `gw-admin setup` prints `fail <name> <reason>`: install or sign in to that CLI as the service user, then run `setup` again.
- `mcp-gateway check` exits 2: a configuration key is wrong; the message names it.
- `gw-admin service install` times out: read the log path it prints; a port in use means another program holds `port`.
- A runtime works in a terminal but not in the service: the service `PATH` lacks a folder the CLI needs.
- A key leaked: run `gw-admin key revoke <name>` and connect the client again.
