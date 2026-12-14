# Troubleshooting

Find the symptom, then apply the fix. Install and service problems are also covered step by step in [deployment/README.md](../deployment/README.md); tool error codes are listed in [tools.md](tools.md#error-codes).

## Contents

- [Start and check](#start-and-check)
- [Register clients](#register-clients)
- [Assign and run jobs](#assign-and-run-jobs)
- [Remote access through Cloudflare Tunnel](#remote-access-through-cloudflare-tunnel)
- [Keys](#keys)

## Start and check

| Symptom | Cause | Fix |
| --- | --- | --- |
| `mcp-gateway check` or `serve` exits 2 with `configuration error in <key>: ...` | The named key is missing, unknown, or invalid | Fix that key; [configuration.md](configuration.md) lists every rule |
| `configuration error in <path>: configuration file not found` | No file at `--config`, `GW_CONFIG`, or the XDG path | Copy `app/config.example.toml` to `~/.config/mcp-gateway/config.toml` |
| `configuration error in allowed_roots: ... may not be / or the home directory` | An allowed root is `/` or your home folder | List narrower folders, such as `~/code` |
| `configuration error in runtimes.<name>.sandbox: removed in 0.3.0 ...` | A key from before 0.3.0 | Delete it; set sandbox and network in the CLI's own configuration |
| `check` prints `fail runtime <name>: ... (not logged in)` and exits 1 | The CLI is not signed in as the user who runs the gateway | Sign in as that user (`claude`, then `/login`; `codex login`; `agy`), then rerun `check` |
| `check` prints a `fail runtime <name>` line about a missing CLI and exits 1; `catalog` warns `<name>: CLI not found at <path>; the runtime is disabled` | `cli` points to no file | Set `cli` to the output of `command -v claude`, `command -v codex`, or `command -v agy`, or set `enabled = false` |
| A runtime works in a terminal but fails under launchd or systemd | A service runs no login shell, so `PATH` lacks the folder of `node` when the CLI is a Node script | Add that folder to `PATH` in the service file ([deployment/README.md](../deployment/README.md#service-on-macos-launchd)) |
| `fail database ...` in `check`, or `database error: ...` | `data_dir` is not writable or the database is damaged | Fix the folder permissions; restore the newest copy from `<data_dir>/backups/` |

## Register clients

| Symptom | Cause | Fix |
| --- | --- | --- |
| `gw-admin register` prints `error: an active key is already named <name> (revoke it with gw-admin key revoke <name>, or pass --name)` | A key with that name exists and is not the key of this client entry | Run `gw-admin key revoke <name>`, or pass `--name <other>` |
| `gw-admin register` prints `error: an active key is already named <name> (gwk_<key id> is the key of the current <client> entry ...; pass --name <another name> ...)` | The key of the same entry holds the name | Pass `--name` with another name; `gw-admin` revokes the earlier key once the client accepts the new one |
| `gw-admin register claude` prints `error: Claude Code already has an MCP server named gateway; no key was created. ... pass --replace ...` | `claude mcp get gateway` found an entry; no key was created | Pass `--replace` to remove the entry and add the gateway with a new key, run `claude mcp remove --scope user gateway`, or pass `--server-name <other>` |
| `gw-admin register claude` prints `error: this shell runs inside a Claude Code session (CLAUDECODE=1) ...` and exits 2 | `claude mcp add-json ... -` refuses stdin inside a Claude Code session; no key was created | Run it in your own terminal, or `env -u CLAUDECODE gw-admin register claude` in an IDE terminal that sets the variable |
| `gw-admin register claude` fails and prints `hint: if gateway is already registered, run claude mcp remove --scope user gateway or pass --server-name` | Claude Code already has a server named `gateway` | Remove it as the hint says, or pass `--server-name <other>`; the new key was already revoked (the earlier key stays active) |
| `error: <client> CLI not found; install it or pass --cli <path>` | `claude` or `codex` is not on `PATH` and not in the `[runtimes.<client>]` table | Pass `--cli` with the absolute path |
| `claude mcp add-json` rejects `-` | Claude Code is older than v2.1.327 | Update Claude Code (`claude update`) and rerun |
| Codex from a terminal sees the gateway, but the Codex desktop app or IDE gets 401 | The key lives in `MCP_GATEWAY_API_KEY`, which only a shell that sources `gateway-codex.env` sets; an app started from the desktop reads no shell profile | Start Codex from a shell whose profile sources the file, or make the variable available to the app the way your OS sets environment variables for desktop apps (unverified per platform) |
| Codex gets 401 even from a new shell | The profile line `[ -f <file> ] && . <file>` was not added, or the shell was not restarted | Add the line `gw-admin register codex` printed to `~/.zshrc` or `~/.bashrc`, open a new shell, and check `echo ${MCP_GATEWAY_API_KEY:+set}` prints `set` |

## Assign and run jobs

| Symptom | Cause | Fix |
| --- | --- | --- |
| `cwd_not_allowed` with `reason: "outside allowed roots"` | `cwd` is not under any `allowed_roots` entry (symlinks are resolved first) | Use a folder under an allowed root, or add its parent to `allowed_roots` and restart |
| `cwd_not_allowed` with `reason: "gateway directory"` | `cwd` is, contains, or lies under the configuration folder or `data_dir` | Move the configuration and data folders outside every allowed root, or pick another `cwd` |
| `cwd_not_allowed` with `reason: "not a directory"` | The folder does not exist | Create it first |
| `invalid_argument` with `field: "cwd"` | `cwd` is relative | Pass an absolute path |
| `conflict` with `reason: "name taken"` | You already have a session with that name | Pick a new `name`, or continue the old one with `session` |
| `conflict` with `reason: "session busy"` on `archive` or `delete` | The session has a queued or running job (also a job waiting for background tasks) | `interrupt` it, then retry |
| `invalid_argument` naming `model` or `effort` | The value is not in `catalog` | Pick one from `catalog`, or leave it out for the default |
| `disabled_runtime` | The runtime is off, its CLI is missing, or it is not logged in (`reason` says which) | Fix the cause, then call `catalog` |
| Every job ends `needs_input` with a question naming an action | `approvals = "cli"` and the CLI's own configuration asks for that action | Allow it in the CLI's configuration, or set `approvals = "auto"` for that runtime and restart ([usage.md](usage.md#answer-a-job-that-needs-input)) |
| A job ends `failed` with `gateway_restart` | The gateway restarted while the job was unfinished | Send a follow-up `assign`; pause with `gw-admin pause` before planned restarts |
| A job ends `interrupted` with `timeout` | It ran past `timeout_s` or the root budget | Raise `timeout_s` (up to `limits.job_timeout_s`) or split the work |
| `limit_exceeded` | A delegation limit was reached (`limit` names it) | See the limits in [usage.md](usage.md#lead-and-worker-delegation) |
| `rate_limited` | More than `calls_per_min` calls or `assign_per_min` assigns in a minute | Wait `retry_after_s` seconds |
| `paused` | `gw-admin pause` is in effect | Run `gw-admin resume` |
| `unsupported` on `steer` | The runtime (`antigravity`) cannot steer | Send the text with a follow-up `assign` |
| A `claude` job stays `running` after its answer appeared | Its background tasks are still running | Wait, or `interrupt` the session |
| No Codex completion message arrives | The request went through the tunnel, came from `codex exec` (`turn_trigger` `exec`), the request has neither a `codex-mcp-client/` User-Agent nor `codex-mcp-client` client info, or its `x-codex-turn-metadata` has no `thread_id`, the job was a child or ended `interrupted`, `notify_codex` is `false`, or the gateway restarted | Poll `result`; look for a `notification_error` event in `transcript` |

## Remote access through Cloudflare Tunnel

| Symptom | Cause | Fix |
| --- | --- | --- |
| The connector gets 403 or 429 that the gateway did not log | The Cloudflare edge blocked it | Turn off Bot Fight Mode or add a WAF skip rule ([deployment/README.md](../deployment/README.md#vps-with-cloudflare-tunnel), step 8) |
| Every request through the tunnel gets 421 | `public_hostname` is empty or differs from the tunnel hostname, or `httpHostHeader` is not set | Set `public_hostname = "<domain>"` and `httpHostHeader: <domain>` |
| A browser-based client gets 403 | Its `Origin` is not in `allowed_origins` | Add `https://<host>` of that client to `allowed_origins` |

## Keys

| Symptom | Cause | Fix |
| --- | --- | --- |
| 401 on every call | The key is missing, mistyped, or revoked | Create a new key with `gw-admin key create --name <client>` or `gw-admin register` |
| 429 with `Retry-After` before any tool runs | Repeated failed key attempts | Fix the key and wait for the `Retry-After` seconds |
| A key appeared in chat, a ticket, a log, or a commit | The key is exposed | Run `gw-admin key revoke <name>` and register a new key |
