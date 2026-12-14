# Configuration reference

Every key of the gateway's `config.toml`, with its default and the check `mcp-gateway` runs on it. The loader is `app/src/mcp_gateway/settings.py`; the commented sample is [app/config.example.toml](../app/config.example.toml). The file holds no secret.

## Contents

- [File location](#file-location)
- [Validation](#validation)
- [Top-level keys](#top-level-keys)
- [limits table](#limits-table)
- [results table](#results-table)
- [runtimes tables](#runtimes-tables)
- [Approvals modes](#approvals-modes)
- [Where data lives](#where-data-lives)

## File location

The first match wins:

1. The path given with `--config <path>` to `mcp-gateway` or `gw-admin`.
2. The path in the environment variable `GW_CONFIG`.
3. `$XDG_CONFIG_HOME/mcp-gateway/config.toml`, when `XDG_CONFIG_HOME` is set.
4. `~/.config/mcp-gateway/config.toml`.

The folder that holds the file is the configuration folder. `gw-admin register codex` also writes its key file there.

## Validation

- `mcp-gateway serve`, `mcp-gateway check`, and `gw-admin` load the file at start. Any error stops them with exit code 2 and the message `configuration error in <key>: <reason>`.
- A missing file, invalid TOML, or an unknown key at any level is an error. A top-level `host` or `bind` key is an error with the hint that the listener is always `127.0.0.1`.
- `policy`, `[runtimes.<name>].sandbox`, and `[runtimes.<name>].network` were removed in 0.3.0 and are errors: set sandbox and network access in each CLI's own configuration (`~/.claude/settings.json`, `~/.codex/config.toml`, `~/.gemini/antigravity-cli/settings.json`).
- Restart the service after an edit; the file is read only at start.

## Top-level keys

| Key | Type | Default | Validation and effect |
| --- | --- | --- | --- |
| `port` | integer | `8765` | 1024 to 65535. The listener is always `127.0.0.1:<port>`; the MCP endpoint is `http://127.0.0.1:<port>/mcp` |
| `public_hostname` | string | `""` | Empty, or a DNS name with no scheme, port, or path (lowercased). Set `"<domain>"` behind Cloudflare Tunnel; the `Host` check then also accepts it |
| `allowed_origins` | list of strings | `[]` | Each entry `https://<host>` or `http://<host>[:port]`. A request with an `Origin` header must match one entry, else 403; a request without `Origin` passes |
| `allowed_roots` | list of strings | none, required | At least one entry. Each must be absolute, an existing directory, and neither `/` nor the home directory. Entries are stored resolved (symlinks followed). A job's `cwd` must equal or lie under one of them |
| `data_dir` | string | `""` | Empty or an absolute path. Empty means `$XDG_DATA_HOME/mcp-gateway`, else `~/.local/share/mcp-gateway` |
| `keepalive_s` | integer | `15` | 0 to 25. Interval of SSE comment lines on long responses; `0` turns them off and exists only for tunnel check C1 |
| `notify_codex` | boolean | `true` | Send a message to the Codex thread that assigned a job when it ends `done`, `needs_input`, or `failed` ([usage.md](usage.md#codex-completion-messages)). Needs `[runtimes.codex].cli` to be an executable file, even with `enabled = false` |

Keep the configuration folder and `data_dir` outside every allowed root: a `cwd` that is, contains, or lies under either folder is refused with `cwd_not_allowed`.

## limits table

Each key is an integer of at least 1.

| Key | Default | Effect |
| --- | --- | --- |
| `depth` | `2` | Deepest job level; a level-1 job is depth 1. With 2, a level-1 worker may delegate and a level-2 worker may not |
| `fanout` | `4` | Children one job may ever create |
| `concurrent_per_root` | `8` | Queued plus running jobs in one root tree |
| `job_timeout_s` | `3600` | Default and maximum `timeout_s` of a job; the job ends `interrupted` with `timeout` |
| `root_budget_s` | `7200` | Default and maximum `budget_s` of a level-1 job, counted from its start; delegation is refused when under 60 seconds remain, and child jobs stop at the root deadline |
| `max_running` | `4` | Jobs running at once on the host; the rest stay `queued` |
| `calls_per_min` | `60` | Tool calls per principal per minute (per root tree for workers) |
| `assign_per_min` | `10` | `assign` calls per principal per minute (per root tree for workers) |

## results table

Each key is an integer of at least 1.

| Key | Default | Effect |
| --- | --- | --- |
| `ttl_s` | `604800` (7 days) | MCP task lifetime; the hourly cleanup also deletes finished jobs and tasks older than this |
| `poll_interval_ms` | `10000` | Poll interval the gateway suggests to task-aware clients |
| `audit_retention_days` | `90` | The hourly cleanup deletes audit rows older than this |

## runtimes tables

One `[runtimes.<name>]` table per runtime; at least one is required. Known names: `claude`, `codex`, `antigravity` (and `fake`, `fake-bare` for tests). The table order sets the default runtime of `assign`: the first table that is enabled and whose CLI file exists.

| Key | Type | Default | Validation and effect |
| --- | --- | --- | --- |
| `enabled` | boolean | `true` | `false` turns the runtime off; `catalog` shows `disabled in configuration` |
| `cli` | string | `""` | Absolute path when `enabled = true`, from `command -v claude`, `command -v codex`, or `command -v agy`. A missing file disables the runtime with a warning instead of an error |
| `approvals` | string | `"auto"` | `"auto"` or `"cli"`; see [Approvals modes](#approvals-modes) |

## Approvals modes

| Mode | How the CLI starts | When the CLI asks for permission |
| --- | --- | --- |
| `auto` (default) | In its own unattended mode: `claude` answers each permission prompt with allow; `codex` runs with `approvalPolicy` `never` and sandbox `danger-full-access` and accepts every approval request; `antigravity` selects "allow once", else "allow always" | The gateway allows it, records a `permission` event and an audit row with `allow`, and the job goes on. Only your own CLI deny rules stop an action |
| `cli` | With the CLI's own configuration | The gateway declines it and the job ends `needs_input` with a question naming the action |

- Under `auto` a worker has your full user access: it starts in `cwd` but may write and run commands anywhere the task needs. Read [SECURITY.md](../SECURITY.md) before you keep the default.
- `catalog`, `mcp-gateway check`, and `gw-admin status` show each runtime's mode.

## Where data lives

- `data_dir` holds the SQLite database and its daily backups (the newest 7 are kept).
- Keys are stored as SHA-256 digests; `gw-admin key create` prints a key once.
- `gw-admin register codex` writes `<configuration folder>/gateway-codex.env` (mode `0600`) with `export MCP_GATEWAY_API_KEY=...`; `--server-name` and `--env-var` change the file name and the variable. When a re-registration fails, the command restores the earlier env file.
