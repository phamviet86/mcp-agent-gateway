# Troubleshooting

Find the symptom, then apply the fix. Install and service problems are also covered step by step in [deployment/README.md](../deployment/README.md); tool error codes are listed in [tools.md](tools.md#error-codes). Commands below are short for `~/.mcp-agent-gateway/.venv/bin/<command>`.

## Contents

- [Install and setup](#install-and-setup)
- [Service](#service)
- [Connect clients](#connect-clients)
- [Runtimes and contract checks](#runtimes-and-contract-checks)
- [Assign and run jobs](#assign-and-run-jobs)
- [Access from beyond the host](#access-from-beyond-the-host)
- [Keys](#keys)

## Install and setup

| Symptom | Cause | Fix |
| --- | --- | --- |
| `uv sync --locked` fails to find a `gw-*` package | The sync ran in `~/.mcp-agent-gateway` instead of `app/` of the clone; the vendored packages resolve only inside the clone | Run the sync in `app/` of the clone with `UV_PROJECT_ENVIRONMENT="$HOME/.mcp-agent-gateway/.venv"` |
| `uv sync --locked` says the lockfile needs to be updated | `uv.lock` and `pyproject.toml` disagree | Fix it in the repository, never on the host |
| After an upgrade, the gateway still runs the old code | A plain `uv sync` keeps the local packages, whose version stays 1.0.0 | Sync again with `--reinstall-package` for the 8 local packages ([deployment/README.md](../deployment/README.md#upgrade-and-rollback)) |
| `gw-admin setup` exits 2 with `pass --root <folder>: team folders are off` | `[workspaces].enabled = false` and no allowed root | Pass `--root <folder>`, or turn team folders on; a first setup without `--root` is otherwise fine and leaves `allowed_roots = []` |
| `gw-admin setup` exits 2 naming `allowed_roots` | A root is relative, missing, `/`, or your home folder | Pass narrower folders that exist, such as `~/code` |
| `gw-admin setup` prints `fail <name> <reason>` | That CLI is missing, logged out, or failed a contract-check step | Install or sign in to the CLI as the user who runs the gateway, then run `setup` again; the runtime stays `enabled = false` until it passes |
| `mcp-gateway check` or `serve` exits 2 naming a key | The named key is missing, unknown, or invalid | Fix that key; [configuration.md](configuration.md) lists every rule |
| `configuration error` naming `public` | A `[public]` table from an older file | Delete it; set `public_hostname` only when the host adds a front proxy |
| A warning names `depth`, `fanout`, `concurrent_per_root`, or `root_budget_s` | Old `[limits]` keys in `config.toml` | Delete them from `config.toml`; the team limits replace them |
| `serve` refuses the database as from an older version | The data folder holds a 0.x database | Point `data_dir` (or `GW_DATA_DIR`) at a data folder of this project; 1.x never upgrades a 0.x database |
| `configuration error in allowed_roots: ... overlaps the gateway's <data, configuration, secrets, runtime, state, cache, logs, or runtime files> folder` | A root equals, contains, or lies inside one of the gateway's own folders | Choose a root outside `~/.mcp-agent-gateway` and the configuration, secrets, data, state, cache, log, and runtime-file folders. There is no exception for `allowed_roots`; team folders under `<data folder>/teams` work as a job's `cwd` without being listed |

## Service

| Symptom | Cause | Fix |
| --- | --- | --- |
| `gw-admin service install` prints `error: template ... not found` | `service/` was not copied into `~/.mcp-agent-gateway` | Copy `service/` from `app/` of the clone into `~/.mcp-agent-gateway`, then run `service install` again |
| `gw-admin service install` prints `error: /healthz did not answer 200 within 15 s; log: <path>` | The gateway did not start; the log names the cause | Read the log; a port in use means another program holds `port`, such as the Docker install of this project on 8766. Stop it, or set a free `port` and run `service install` again |
| On macOS, `gw-admin service install` prints `launchctl bootstrap ... exited with status 5`, or `the running service did not stop within 45 s` | The old gateway was still stopping; builds before this fix did not wait for it. Status 5 can also mean that the agent is disabled. A `launchctl print` status in the message means that launchd's state could not be read | Wait until `launchctl print gui/$(id -u)/local.mcp-agent-gateway` finds no service, then run `gw-admin service install` again. If status 5 stays, look for the label in `launchctl print-disabled gui/$(id -u)` and turn it on with `launchctl enable gui/$(id -u)/local.mcp-agent-gateway` |
| `linger is off: run loginctl enable-linger <user> once` | Linux user units stop at logout without linger | Run the printed command once |
| A runtime works in a terminal but fails under launchd or systemd | A service runs no login shell, so `PATH` lacks a folder the CLI needs, such as the folder of `node` | Run `gw-admin service install` again, which puts each configured CLI's folder on `PATH`; add any other folder to the service file by hand |
| `~/.local/state/mcp-agent-gateway` is a symlink to `~/.config/mcp-agent-gateway` | systemd 254 and later made the link at the first start of an earlier build's unit, or after the state folder was deleted | Do not delete its contents, which are your configuration and secrets. Run `gw-admin service install` again ([deployment/README.md](../deployment/README.md#state-folder-linked-to-the-configuration-folder-linux)) |
| Logs | | macOS: `~/Library/Logs/mcp-agent-gateway/out.log` and `err.log`. Linux: `journalctl --user -u mcp-agent-gateway`. Docker: `docker compose logs gateway` |

## Connect clients

| Symptom | Cause | Fix |
| --- | --- | --- |
| `gw-admin connect claude-code` prints `error: this shell runs inside a Claude Code session (CLAUDECODE=1) ...` and exits 2 | `claude mcp add-json ... -` refuses stdin inside a Claude Code session; no key was created | Run it in your own terminal; `--dry-run` works anywhere |
| `error: Claude Code already has an MCP server named mcp-agent-gateway; no key was created` | An earlier connection exists | Pass `--name <new key name> --replace` to remove the entry and add it with a new key |
| `error: an active key is already named <name> ...` | The earlier key of this client entry, or another key, holds the name | Pass `--name <new key name>`; `gw-admin` revokes the earlier key of the same entry once the client accepts the new one |
| `error: <client> exited with status <code>; the new key gwk_<id> is revoked` | The client's add command failed | Read the client output above the line, fix it, and run `connect` again |
| `error: <client> CLI not found; install it or pass --cli <path>` | `claude` or `codex` is not on `PATH` and not in the `[runtimes.<client>]` table | Pass `--cli` with the absolute path |
| `claude mcp add-json` rejects `-` | Claude Code is older than v2.1.327 | Update Claude Code and run `connect` again |
| Codex gets 401 | `MCP_AGENT_GATEWAY_API_KEY` is not set in the shell that started Codex | Add the profile line `connect codex` printed to `~/.zshrc` or `~/.bashrc`, open a new shell, and check that `echo ${MCP_AGENT_GATEWAY_API_KEY:+set}` prints `set`; a Codex started from a desktop app reads no shell profile |
| `connect claude-ai` refuses the URL | No `--url`, an `http://` URL, or a `127.0.0.1` or `localhost` host | Pass the public `https://` URL that your host's front proxy serves |
| `gw-admin register` exits 2 | `register` was removed in 1.0.0 | Use `gw-admin connect claude-code` or `connect codex` |

## Runtimes and contract checks

| Symptom | Cause | Fix |
| --- | --- | --- |
| Setup reports `OpenCode 2.x required` | V1, an unsupported build or a different binary on the service path | Check `opencode --version` and the configured absolute path. Install V2 and rerun setup |
| OpenCode cannot list the default model | The configured ID is missing or the service profile has no available models | Run `opencode models --standalone` as the service user. Fix or remove `default_model`, then run `gw-admin runtimes check opencode` |
| OpenCode or Antigravity reports `connectors: "not enforced"` | Isolation is unverified or unavailable | Disable sensitive MCP servers in the CLI profile or isolate the worker externally |
| `usage` is `null` | No native meter, a disabled or updating runtime, or a failed read | Check `warnings` and try again after 60 seconds. For Antigravity check `agy usage` as the service user. Claude and OpenCode have no native meter here |
| Jobs of one runtime stay `queued` for a while after a CLI update | The gateway runs that runtime's contract check before the first job on the new version | Wait; `runtimes` shows `activity: "checking"` |
| Jobs end `failed` with `contract_failed`, or calls return `disabled_runtime` naming `contract check failed on <version>` | The installed CLI version failed a contract step | Run `gw-admin runtimes check <runtime>` to see the step; roll the CLI back with the vendor's method, or wait for a fixed adapter, then check again |
| Calls return `runtime_updating` | `gw-admin runtimes update` holds the runtime | Wait for it to finish |
| `gw-admin runtimes update` prints the vendor's commands and runs nothing | The install method of that CLI is unknown | Run the command that fits your install, or pass `--method <method>`, then run `gw-admin runtimes check <runtime>` |
| `gw-admin runtimes update` stops with jobs still running | The drain timed out (`--timeout`, default 600 s) | Wait for the jobs, or pass `--force` (add `--timeout 0` to stop them at once instead of after the timeout) |
| `error: do not run gw-admin runtimes as root` | The command ran as root | Run it as the user who owns the gateway and the CLIs |
| `runtimes` shows `contract_state: "unchecked"` | No check covers the installed version yet | Run `gw-admin runtimes check <runtime>`, or let the next job trigger the check |
| A runtime is `disabled` with `not logged in` | The CLI's login check failed as the service user | Sign in as that user, then run `gw-admin runtimes check <runtime>` |
| On Linux, `runtimes` shows `antigravity` disabled with `not logged in`, though `agy` works over SSH | `agy` was signed in over SSH, and the service has no SSH variables; see [Antigravity login under a Linux service](#antigravity-login-under-a-linux-service) | Add the drop-in of that section and restart |

### Antigravity login under a Linux service

Seen on a Linux VPS with `agy` 1.5.31, signed in over SSH, with no keyring daemon on the host. `agy login --status` and `agy models` exit 0 in an SSH session and fail when `SSH_CLIENT` and `SSH_CONNECTION` are unset, as they are in a systemd user service. The likely reason, which the vendor does not state: `agy` reads its login file under `~/.gemini/antigravity-cli/` only when it detects SSH, and looks for a keyring otherwise.

1. Detect it. `gw-admin setup` and `mcp-gateway check` pass when you run them over SSH, so they hide the problem. Call the `runtimes` tool from a client, or run the login check without the SSH variables:

   ```bash
   env -u SSH_CLIENT -u SSH_CONNECTION agy login --status; echo "exit $?"
   ```

   A non-zero exit here, with exit 0 for a plain `agy login --status` over SSH, confirms the cause.
2. Work around it with the systemd drop-in in [deployment/README.md](../deployment/README.md#antigravity-signed-in-over-ssh-linux), then restart the service.
3. Call `runtimes` again and expect `antigravity` enabled and logged in.

## Assign and run jobs

| Symptom | Cause | Fix |
| --- | --- | --- |
| `cwd_not_allowed` with `reason: "outside allowed roots"` | `cwd` is not under any `allowed_roots` entry (symlinks are resolved first) | Use a folder under an allowed root, or add the parent to `allowed_roots` in `config.toml` (or pass every root to `gw-admin setup --root`, which replaces the list) and restart |
| `cwd_not_allowed` with `reason: "gateway directory"` | `cwd` is, contains, or lies under the gateway's configuration or data folder; the team folders in `<data folder>/teams` are the exception (another gateway folder gives `outside allowed roots`) | Move the gateway folders outside every allowed root, or pick another `cwd` |
| `cwd_not_allowed` with `reason: "not a directory"` | The folder does not exist | Create it first |
| `invalid_argument` with `field: "team"` | The `team` label conflicts with the session's team, or has a bad form | Pass the team from the session's first receipt, or leave `team` out for a new session |
| `not_found` for a job or team you started from another conversation | The simple tools see only the teams of your key, and only those you name | Pass `team` with that label, or use a `full` key |
| `conflict` with `reason: "name taken"` | You already have a session with that name | Pick a new `name`, or continue the old one with `session` or `reply` |
| `invalid_argument` naming `model` or `effort` | The value is not in `runtimes` | Pick one from `runtimes`, or leave it out for the default |
| Every job ends `needs_input` with a question naming an action | `approvals = "cli"` and the CLI's own configuration asks for that action | Allow it in the CLI's configuration, or set `approvals = "auto"` for that runtime and restart ([usage.md](usage.md#answer-a-job-that-needs-input)) |
| A worker says it has no Gmail, Drive, or other connector, or none of your MCP servers | `connectors = false`, the default, keeps each CLI's own connectors away from workers | Set `connectors = true` in `[runtimes]` or in that runtime's table and restart ([configuration.md](configuration.md#connectors)) |
| A job ends `failed` with `gateway_restart` | The gateway restarted while the job was unfinished | `reply` to continue; run `gw-admin pause` before planned restarts |
| A job ends `interrupted` with `timeout` | It ran past `timeout_s` or the chain budget | Raise `timeout_s` (up to `limits.job_timeout_s`) or split the work |
| `limit_exceeded` | A team limit was reached (`limit` names it) | See the limits in [usage.md](usage.md#peers) |
| `rate_limited` | More than `calls_per_min` calls or `assign_per_min` job starts in a minute | Wait `retry_after_s` seconds |
| `paused` | `gw-admin pause` is in effect | Run `gw-admin resume` |
| A `claude` job stays `running` after its answer appeared | Its background tasks are still running | Wait, or `stop` the job |
| No Codex completion message arrives | The call came from `codex exec`, through a front proxy, or from a worker; the job ended `interrupted`; `notify_codex` is `false`; or the gateway restarted | Use `wait` or `status`; a failed message is a `notification_error` event in the full set's `transcript` |

## Access from beyond the host

The gateway serves `127.0.0.1` only; a tunnel or reverse proxy in front is the host's job.

| Symptom | Cause | Fix |
| --- | --- | --- |
| A direct client of a Docker install gets 421 on its published host port, though `docker compose ps` shows `healthy` | The host port differs from the gateway's `port` (for example `127.0.0.1:18766:8766`), so the `Host` carries the wrong port | Publish `127.0.0.1:8766:8766`; or listen on port 8766 on the SSH client and forward to the gateway's actual published port; or change `port`, both sides of the mapping, and the health check together ([configuration.md](configuration.md#listen_host)) |
| Every request through the front proxy gets 421 | `public_hostname` is empty or differs from the `Host` the proxy sends | Set `public_hostname` to that host name and restart |
| The front proxy's path gets 404 | The proxy forwards a path other than `/mcp`, and `public_path` is empty or differs | Set `public_path` to that path, such as `/agents`, and restart |
| A browser-based client gets 403 | Its `Origin` is not in `allowed_origins` | Add `https://<host>` of that client to `allowed_origins` |
| 403 or 429 that the gateway did not log | The front proxy or its provider blocked the request | Check the proxy's own logs and bot or firewall settings |
| `cloudflared` rejects the ingress rule: `ingress rules don't support proxying to a different path on the origin service` | The service URL of the rule holds a path | Remove the path from the service URL and set `public_path` ([deployment/README.md](../deployment/README.md#cloudflare-tunnel)) |
| A long `wait` breaks off | The front proxy closes responses held open for up to 90 seconds | Raise the proxy's read timeout |

## Keys

| Symptom | Cause | Fix |
| --- | --- | --- |
| 401 on every call | The key is missing, mistyped, or revoked | Run `gw-admin connect` again for that client, or create a key with `gw-admin key create --name <client>` |
| 429 with `Retry-After` before any tool runs | Repeated failed key attempts | Fix the key and wait for the `Retry-After` seconds |
| A key appeared in chat, a ticket, a log, or a commit | The key is exposed | Run `gw-admin key revoke <name>` and connect the client again |
