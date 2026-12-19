# Configuration reference

Every key of the gateway's settings, with its default and the check `mcp-gateway` runs on it. The loader is `app/src/mcp_gateway/settings.py`; the commented sample is [app/config.example.toml](../app/config.example.toml). Config, secrets, data, and logs follow the MCP service layout v3: `config.toml` is config (`gw-admin setup` seeds it, you edit it afterwards), the data folder holds what only the gateway writes, and the gateway writes no file log. The file holds no secret.

## Contents

- [File location](#file-location)
- [Folders](#folders)
- [Write the file](#write-the-file)
- [Validation](#validation)
- [Top-level keys](#top-level-keys)
- [peers table](#peers-table)
- [workspaces table](#workspaces-table)
- [files table](#files-table)
- [limits table](#limits-table)
- [results table](#results-table)
- [runtimes table](#runtimes-table)
- [Approvals modes](#approvals-modes)
- [Connectors](#connectors)
- [Where data lives](#where-data-lives)

## File location

The first match wins:

1. The path given with `--config <path>` to `mcp-gateway` or `gw-admin`.
2. The path in the environment variable `GW_CONFIG`.
3. On macOS: `~/Library/Application Support/mcp-agent-gateway/config/config.toml` (`XDG_CONFIG_HOME` is not read there).
4. On Linux: `$XDG_CONFIG_HOME/mcp-agent-gateway/config.toml` when `XDG_CONFIG_HOME` is an absolute path, else `~/.config/mcp-agent-gateway/config.toml`.

The folder that holds the file is the configuration folder (mode `0700`; the file mode `0600`). In the Docker install `GW_CONFIG` is `/config/config.toml`, the file `config/config.toml` of the clone.

## Folders

| Folder | Path (override) | Holds | Back up |
| --- | --- | --- | --- |
| Runtime | `~/.mcp-agent-gateway/` | The `.venv` and the copied service templates; disposable, rebuilt on upgrade | No |
| Configuration | Linux `$XDG_CONFIG_HOME/mcp-agent-gateway/`, default `~/.config/mcp-agent-gateway/`, mode `0700`; macOS `~/Library/Application Support/mcp-agent-gateway/config/` (`GW_CONFIG` names the file) | `config.toml` (mode `0600`), seeded by `gw-admin setup` and edited by you; the same-host Codex key file `mcp-agent-gateway-codex.env` (mode `0600`, holds a client key). Keep secret values out of `config.toml` | Yes, keep it private |
| Secrets | Linux `$XDG_CONFIG_HOME/mcp-agent-gateway/secrets/`, default `~/.config/mcp-agent-gateway/secrets/` (mode `0700`); macOS `~/Library/Application Support/mcp-agent-gateway/secrets/` (mode `0700`); Docker `/run/secrets` (`GW_SECRETS_DIR`) | One file per secret, mode `0600` or `0400`; see below | Yes, keep it private |
| Data | Linux `$XDG_DATA_HOME/mcp-agent-gateway/`, default `~/.local/share/mcp-agent-gateway/`; macOS `~/Library/Application Support/mcp-agent-gateway/data/`; Docker `/data` (`GW_DATA_DIR` or `data_dir`) | The database with the hashed client keys and its backups, and the team folders in `teams/` | Yes, the main backup |
| State | Linux `$XDG_STATE_HOME/mcp-agent-gateway/`, default `~/.local/state/mcp-agent-gateway/`; macOS `~/Library/Application Support/mcp-agent-gateway/state/`; Docker `/state` (`GW_STATE_DIR`) | Nothing yet | No |
| Cache | Linux `$XDG_CACHE_HOME/mcp-agent-gateway/`, default `~/.cache/mcp-agent-gateway/`; macOS `~/Library/Caches/mcp-agent-gateway/`; Docker `/cache` (`GW_CACHE_DIR`) | Nothing yet; the gateway runs with the folder empty or missing | No |
| Runtime files | Linux `$XDG_RUNTIME_DIR/mcp-agent-gateway/`; macOS `$TMPDIR/mcp-agent-gateway/`; Docker `/tmp/mcp-agent-gateway` (`GW_RUN_DIR`) | Nothing yet | No |
| Logs | journald on Linux (`journalctl --user -u mcp-agent-gateway`); macOS `~/Library/Logs/mcp-agent-gateway/out.log` and `err.log` (launchd); Docker `docker compose logs gateway` (`local` driver); `GW_LOG_DIR` names the file-log folder | Output of the service; the gateway writes no log file itself | No |

- The gateway writes nothing to the state, cache, runtime-file, or log folders today, but no allowed root may overlap them or the other folders above. On macOS the state, cache, and runtime-file folders are not created at all (on Linux `gw-admin service install` makes the state folder and the systemd unit the others, all empty); `~/Library/Application Support/mcp-agent-gateway/` has the default mode, its `config/`, `secrets/`, and `data/` folders and `~/Library/Logs/mcp-agent-gateway/` are `0700`, and launchd's `out.log` and `err.log` are `0644`.
- Secrets are files, never environment values. The gateway reads secret `<name>` from the file that `GW_<NAME>_FILE` names, else `$CREDENTIALS_DIRECTORY/<name>` (systemd `LoadCredential=`), else the secrets folder, and refuses a file that group or others can access (mode `0600` or `0400`). No setting reads a secret yet: client keys live with the clients, the gateway stores only their hashes, and the CLI logins stay in each CLI's own folder (`~/.claude`, `~/.codex`, `~/.gemini`). `mcp-gateway check` lists validly named files in the secrets folder and `$CREDENTIALS_DIRECTORY` by name, and checks the mode bits of the secrets-folder files. The one key file in the configuration folder is the same-host Codex key file (the layout allows a key file that the app writes for a same-host client, mode `0600`).
- Retention: results `[results].ttl_s` (default 7 days), audit rows (default 90 days), and 7 daily database backups.
- The shell sees the same defaults as the service: the unit sets only `HOME` and `PATH`, so `gw-admin` needs no wrapper. Set `GW_CONFIG` or `GW_DATA_DIR` in your shell only if you moved those folders.

## Write the file

- `gw-admin setup --root <folder>` seeds `config.toml`: `allowed_roots` from the `--root` folders (repeat the flag for more), and each runtime's `cli`, `enabled`, and `approvals` after a contract check. It keeps every other value already in the file, creates the file with mode `0600` and its folder with mode `0700`, and removes the ignored 0.5.0 `[limits]` keys. After that the file is yours: edit it by hand.
- `--root` is optional, also on the first run: without it a first run writes `allowed_roots = []` and every session works in its team folder in the data folder, and a later run keeps the existing list. A given `--root` replaces `allowed_roots`. `gw-admin setup --check` runs the checks and records their results in the database, but writes no `config.toml` and makes no secrets folder.
- Every other setting: on a native install, start from [app/config.example.toml](../app/config.example.toml) and edit by hand. In Docker, edit the seeded `config/config.toml` and keep `listen_host = "0.0.0.0"`: the example file's `127.0.0.1` would leave the published port without a listener the host can reach.
- Restart the service after an edit; the gateway reads the file only at start: `launchctl kickstart -k gui/$(id -u)/local.mcp-agent-gateway` on macOS, `systemctl --user restart mcp-agent-gateway` on Linux, `docker compose restart gateway` in Docker.

## Validation

- `mcp-gateway serve`, `mcp-gateway check`, and `gw-admin` load the file at start. Any error stops them with exit code 2 and a message that names the key.
- A missing file, invalid TOML, or an unknown key at any level is an error. A top-level `host` or `bind` key is an error: use `listen_host`.
- The `[public]` table is an error: exposing the gateway beyond the host is the host's job.
- The `[policy]` table and a `sandbox` or `network` key in a `[runtimes.<name>]` table are errors: set sandbox and network access in each CLI's own configuration (`~/.claude/settings.json`, `~/.codex/config.toml`, `~/.gemini/antigravity-cli/settings.json`). For the CLI sandboxes in Docker, see [Approvals modes](#approvals-modes).
- The 0.5.0 `[limits]` keys `depth`, `fanout`, `concurrent_per_root`, and `root_budget_s` are accepted and ignored, with one warning each that names the team limit that replaced them.

## Top-level keys

| Key | Type | Default | Validation and effect |
| --- | --- | --- | --- |
| `port` | integer | `8766` | 1024 to 65535. The listener is `<listen_host>:<port>`; the MCP endpoint for local clients and workers is `http://127.0.0.1:<port>/mcp` (`http://localhost:<port>/mcp` when `listen_host` is `::1`). 8765 belongs to `mcp-gdrive-rag`, 8767 to the next MCP project |
| `listen_host` | string | `"127.0.0.1"` | One of `127.0.0.1`, `::1`, `0.0.0.0`, or `::`; any other value is an error. The address the listener binds. Leave it at the default on a native install. The Docker image sets `0.0.0.0` so Docker can forward the published port into the container; see [listen_host](#listen_host) |
| `public_hostname` | string | `""` | Empty, or a DNS name with no scheme, port, or path. Set it to the host name that a tunnel or reverse proxy in front of the gateway sends; the `Host` check then also accepts it |
| `public_path` | string | `""` | Empty, or a path such as `/agents`: a leading `/`, then letters, digits, `_`, or `-`, with no trailing `/`, and not `/healthz`. The gateway then serves the same MCP endpoint at this path as well as at `/mcp`. Set it when a tunnel or reverse proxy shares one host name between services by path and forwards the path unchanged |
| `allowed_origins` | list of strings | `[]` | Each entry `https://<host>` or `http://<host>[:port]`. A request with an `Origin` header must match one entry, else 403; a request without `Origin` passes |
| `allowed_roots` | list of strings | `[]` | May be empty while `[workspaces].enabled` is true: clients then name no `cwd` and every session works in its team folder; with `[workspaces].enabled = false` it needs at least one entry. Each entry must be absolute, an existing directory, and neither `/` nor the home directory, and may not equal, contain, or lie inside the runtime, configuration, secrets, data, state, cache, log, or runtime-file folder. A job's `cwd` must equal or lie under one of them, or lie strictly inside the team-folder root |
| `data_dir` | string | `""` | Empty or an absolute path; `GW_DATA_DIR` overrides it. Empty means `~/Library/Application Support/mcp-agent-gateway/data` on macOS, else `$XDG_DATA_HOME/mcp-agent-gateway` (default `~/.local/share/mcp-agent-gateway`) on Linux. |
| `keepalive_s` | integer | `15` | 0 to 25. Interval of SSE comment lines on long responses, such as `wait`; `0` turns them off |
| `notify_codex` | boolean | `true` | Send a message to the Codex thread that assigned a job when it ends `done`, `needs_input`, or `failed` ([usage.md](usage.md#codex-completion-messages)). Needs `[runtimes.codex].cli` to be an executable file, even with `enabled = false` |

### listen_host

- With a loopback value (`127.0.0.1`, `::1`) only programs on the same host reach the port. With `0.0.0.0` or `::` the gateway also accepts connections that arrive on any other interface, and logs the warning `listen_host <value> is not loopback` at start (`mcp-gateway check` prints it too). Set it only where something else limits who can connect: in the Docker image, the container's own network namespace, with the port published as `127.0.0.1:8766:8766`.
- The checks do not depend on the bind address. The gateway still answers 421 to a `Host` other than `127.0.0.1:<port>`, `localhost:<port>`, and `public_hostname`; 403 to an `Origin` outside `allowed_origins`; and 401 to a request without a valid key. Docker forwards the client's `Host` unchanged, and the gateway compares its port with its own `port`: the shipped mapping `127.0.0.1:8766:8766`, an SSH tunnel whose client side listens on 8766, and a front proxy that sends `public_hostname` pass. Publishing another host port, such as `127.0.0.1:18766:8766`, makes direct clients get 421 while the container stays healthy (the image probe sends `Host: 127.0.0.1:8766`); check it with `curl -fsS -H 'Host: 127.0.0.1:8766' http://127.0.0.1:18766/healthz`. For a new direct-client port, set `port` in `config.toml`, use the same number on both sides of the Compose port mapping, update the URL and `Host` header of the image health check, and run `docker compose up -d --build gateway`.
- What a non-loopback bind changes: the network no longer keeps other machines out, so the `Host` and key checks are the only barrier for anything that can reach the port. A capability token (`gwc_`) is accepted only with a local `Host` (`127.0.0.1:<port>` or `localhost:<port>`); a client that can reach the port and sends such a `Host` is treated as local, exactly as with a reverse proxy that forwards `Host: 127.0.0.1:8766`. A token is a secret that only the job's own worker holds, so this adds no new way to get one, but it is another reason never to expose the port without a proxy that sets `Host` itself.
- `::1` is for hosts where `localhost` resolves to IPv6 only: local clients must then use `localhost`, not `[::1]`, because the `Host` allow-list has no `[::1]` entry.
- `gw-admin setup` keeps `listen_host` and every other key it does not manage; the Docker image seeds `listen_host = "0.0.0.0"` on its first start.

Keep the gateway's folders (and the clone) outside every allowed root: the gateway refuses an `allowed_roots` entry or an explicit `workspaces.root` that overlaps any folder of the table above, with no exception, and neither may be `/` or your home folder. A job's `cwd` that is, contains, or lies under the configuration or data folder gets `cwd_not_allowed`; the one exception is a path strictly inside the team-folder root `<data folder>/teams`, which the gateway made for that purpose. This keeps them from being a working folder only; it is not isolation: workers run as your user and can still read them ([SECURITY.md](../SECURITY.md)).

## peers table

| Key | Type | Default | Effect |
| --- | --- | --- | --- |
| `enabled` | boolean | `true` | `false`: no worker gets a capability token or gateway tools, so no worker can start a peer. A key created with `--no-peers` turns peers off for the teams it opens |

## workspaces table

Team folders are data: each team gets its own folder under `root` (by default `<data folder>/teams`; back these folders up separately from the daily SQLite copies), and a new session called without `cwd` works there (unless the team's newest session works in a project folder that the client named: then the team keeps working there until the client names its team folder again), so the workers of one team read and write the same files.

| Key | Type | Default | Effect |
| --- | --- | --- | --- |
| `enabled` | boolean | `true` | `false`: no team folders; a new session needs `cwd` again (`invalid_argument` with `field: "cwd"`) |
| `root` | absolute path | `<data folder>/teams` | Parent folder of the team folders: `~/.local/share/mcp-agent-gateway/teams/1.3` on Linux, `~/Library/Application Support/mcp-agent-gateway/data/teams/1.3` on macOS, `/data/teams/1.3` in Docker. Only an explicit `root` moves them; `allowed_roots` alone does not. A `root` you set must lie strictly inside an allowed root, such as `<first allowed root>/mcp-agent-gateway-workspaces`, and may not equal, contain, or lie inside any gateway folder; those folders are then your data, outside the gateway's folders |
| `idle_days` | integer, 0 or more | `7` | The hourly cleanup deletes a team folder, with every file in it, this many days after the team's last activity: that deletes data, so copy out what you keep or raise it; `0` turns the cleanup off |

The gateway makes a team folder (mode `0700`) with a marker file `.mcp-agent-gateway-team` on the team's first job without `cwd`, and again when a follow-up finds it gone. The last activity of a team is the latest of its opening, its jobs' events, and the sessions that work in its folder.

The cleanup deletes only a folder that is a direct child of `root`, is named like a team label, is no symlink, holds the marker file, and belongs to a team with no queued or running job. It archives the sessions that worked in the folder and writes a `workspace:clean` audit row. A folder that a client named as `cwd` is never deleted. Run the cleanup by hand with [`gw-admin teams clean`](usage.md#team-folders).

## files table

The file channel: the tools `upload`, `download`, and `files`, and the one-time URLs `<endpoint>/files/<token>` that move large files ([usage.md](usage.md#send-and-fetch-files)).

| Key | Type | Default | Effect |
| --- | --- | --- | --- |
| `enabled` | boolean | `true` | `false`: the three tools are not listed and a call to one is an unknown-tool error; every ticket URL answers 404 |
| `max_upload_mb` | integer, 1 to 10240 | `100` | Largest file a ticket accepts, in MiB; a larger upload gets HTTP 413. `upload` returns it as `maxSize` in bytes |
| `inline_max_kb` | integer, 1 to 2048 | `256` | Largest file that travels inline as base64 in `upload` and `download`, in KiB; a larger one needs a ticket |
| `ticket_ttl_s` | integer, 10 to 3600 | `300` | Seconds a ticket URL stays valid; it works once |

Files go to and come from the team's current folder: the folder of the newest session the team's client opened, else its team folder (made when missing). Tickets live in the gateway's memory, so a restart drops them. The listener stays on `127.0.0.1`; a ticket URL reaches a client only through the tunnel or proxy that serves `public_hostname`, and `allowed_origins` also lists the web pages that may call a ticket URL from a browser.

## limits table

Each key is an integer of at least 1. A team is one client session; the limits are per team.

| Key | Default | Effect |
| --- | --- | --- |
| `peer_jobs_per_hour` | `12` | Peer jobs that the workers of one team may start in a rolling hour; client jobs do not count. Over it: `limit_exceeded` with `limit: "peer_jobs_per_hour"` |
| `concurrent_per_team` | `8` | Queued plus running jobs in one team, client jobs included. Over it: `limit_exceeded` with `limit: "concurrent_per_team"` |
| `job_timeout_s` | `3600` | Default and maximum `timeout_s` of a job; the job ends `interrupted` with `timeout` |
| `chain_budget_s` | `7200` | Wall time of a client job and the peers its worker starts, counted from the client job's start; a new peer is refused with `limit: "budget"` when under 60 seconds remain, and running peers stop at the chain deadline |
| `max_running` | `4` | Jobs running at once on the host; the rest stay `queued` |
| `calls_per_min` | `60` | Tool calls per principal per minute |
| `assign_per_min` | `10` | Calls of `assign` and the runtime tools together, per principal per minute |

## results table

Each key is an integer of at least 1.

| Key | Default | Effect |
| --- | --- | --- |
| `ttl_s` | `604800` (7 days) | MCP task lifetime; the hourly cleanup also deletes finished jobs and tasks older than this |
| `poll_interval_ms` | `10000` | Poll interval the gateway suggests to task-aware clients |
| `audit_retention_days` | `90` | The hourly cleanup deletes audit rows older than this |

## runtimes table

`[runtimes]` holds two keys of its own; every other table under it is a runtime, and at least one runtime table is required.

| Key | Type | Default | Effect |
| --- | --- | --- | --- |
| `daily_check` | boolean | `false` | `true`: the gateway runs the contract check of each enabled runtime once a day, besides the check before the first job on a new CLI version. Each check spends a little model usage |
| `connectors` | boolean | `false` | The default of every runtime for `[runtimes.<name>] connectors`; see [Connectors](#connectors) |

One `[runtimes.<name>]` table per runtime. Known names: `claude`, `codex`, `antigravity`, `opencode` (and `fake`, `fake-bare` for tests). The table name is also the name of the runtime's tool. The table order sets the default runtime of `assign`: the first table that is enabled and whose CLI file exists.

| Key | Type | Default | Validation and effect |
| --- | --- | --- | --- |
| `enabled` | boolean | `true` | `false` hides the runtime's tool from `tools/list`, returns `disabled_runtime` on a direct call, keeps it listed as disabled in `runtimes`, and skips it in `mcp-gateway check` |
| `cli` | string | `""` | Absolute path when `enabled = true`, from `command -v claude`, `command -v codex`, `command -v agy`, or `command -v opencode`. A missing file disables the runtime with a warning instead of an error |
| `approvals` | string | `"auto"` | `"auto"` or `"cli"`; see [Approvals modes](#approvals-modes) |
| `connectors` | boolean | `[runtimes] connectors` (`false`) | `false` limits inherited MCP servers and connectors where supported; `true` leaves them as the CLI has them; see [Connectors](#connectors) |
| `default_model` | string | first free `opencode/` model, else the first model listed | OpenCode only. A model that costs money is never the default unless named here. Use a non-empty `provider/model` ID listed by `opencode models --standalone`. An unknown ID fails the model check |

Use OpenCode V2. The example and Docker seed disable it. The `gw-admin setup` command enables it after a successful check, as it does for other runtimes. To leave it off, set `enabled = false` after setup. The adapter uses the service user's OpenCode login, data, and project settings. It sets `OPENCODE_DISABLE_AUTOUPDATE=1` in the child process.

`auth_method` is `provider` when at least one connection does not need authentication. Otherwise, a nonempty model list suffices and the gateway reports `opencode-free`. Confirm that the selected model actually works with `gw-admin runtimes check opencode`. The check spends model usage.

A runtime is also disabled while its CLI is logged out, or when its contract check failed on the CLI version installed now; `runtimes` shows the reason.

## Approvals modes

| Mode | How the CLI starts | When the CLI asks for permission |
| --- | --- | --- |
| `auto` (default) | In its own unattended mode: `claude` answers each permission prompt with allow; `codex` runs with `approvalPolicy` `never` and sandbox `danger-full-access` and accepts every approval request; `antigravity` selects "allow once", else "allow always". OpenCode selects `once` | The gateway allows it, records a `permission` event and an audit row with `allow`, and the job goes on. Only your own CLI deny rules stop an action |
| `cli` | With the CLI's own configuration | The gateway declines it and the job ends `needs_input` with a question naming the action |

- OpenCode has no OS sandbox. Under `cli` the adapter selects `reject` for permission requests. Operations that OpenCode already allows can still run.
- Under `auto` a worker has your full user access: it starts in `cwd` but may write and run commands anywhere the task needs. Read [SECURITY.md](../SECURITY.md) before you keep the default.
- `runtimes`, `catalog`, `mcp-gateway check`, and `gw-admin status` show each runtime's mode.
- In the stock Docker container, `codex sandbox` failed because `bwrap` could not create a namespace. Codex uses `danger-full-access` in `auto` mode. The image lacks `bubblewrap` and `socat` for Claude Code's Linux sandbox. The Claude and Antigravity adapters leave sandbox settings to their CLIs in both modes. Antigravity's sandbox was untested.

## Connectors

A worker inherits what its CLI account has: MCP servers you added, claude.ai connectors in Claude Code (Gmail, Drive, and the rest), ChatGPT apps in Codex, MCP servers that plugins bundle, and MCP servers in Antigravity or OpenCode. The gateway limits these by default where the runtime supports it. Turn them on with `connectors = true`, for every runtime in `[runtimes]` or for one runtime in its own table; a runtime table wins over the shared key.

```toml
[runtimes]
connectors = false          # default; the runtimes below inherit it

[runtimes.claude]
cli = "/Users/me/.local/bin/claude"
connectors = true           # only Claude Code keeps its connectors
```

With `connectors = false` the gateway changes how it launches each CLI; it never edits your CLI's own files.

| Runtime | What `connectors = false` does | Source |
| --- | --- | --- |
| `claude` | Starts Claude Code with only the gateway's MCP configuration (`--strict-mcp-config`, which also skips MCP servers from `.mcp.json`, `~/.claude.json`, and plugins) and sets `ENABLE_CLAUDEAI_MCP_SERVERS=false`, so the claude.ai connectors are not fetched. The gateway always starts Claude Code in strict MCP mode, so `connectors = true` brings back the claude.ai connectors only; your own MCP servers stay off in both modes | [CLI reference](https://code.claude.com/docs/en/cli-reference), [environment variables](https://code.claude.com/docs/en/env-vars) |
| `codex` | Starts `codex app-server` with `-c features.apps=false`, which turns off the ChatGPT apps, and `-c mcp_servers.<name>.enabled=false` for every `[mcp_servers.<name>]` entry in `$CODEX_HOME/config.toml` (default `~/.codex/config.toml`) except the worker's own gateway entry. An entry whose name has a character other than letters, digits, `_`, or `-` stays on. MCP servers that a plugin bundles are not covered: Codex has no per-plugin switch that keeps the plugin's skills | [configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference) |
| `antigravity` | Not enforced. `agy acp` reads `~/.gemini/config/mcp_config.json`, `<workspace>/.agents/mcp_config.json`, and plugins, and has no flag, environment variable, or ACP field that limits them. The only switches are `agy mcp disable` and `agy plugin disable`, which edit your own files, and the gateway does not. The gateway logs a warning at start, and `runtimes` shows `connectors: "not enforced"`. To keep servers away from workers, disable them with `agy mcp disable <name>` yourself | [MCP](https://antigravity.google/docs/settings?tab=cli), [CLI reference](https://antigravity.google/docs/cli/reference), [ACP](https://antigravity.google/docs/cli/acp) |
| `opencode` | Sets `OPENCODE_CONFIG_CONTENT` with ordered `mcp.use` policies. Deny `*` first, then allow `mcp-agent-gateway-team`. The last matching rule wins. Treat isolation as unverified until a live test confirms a user server is unreachable. The gateway reports `not enforced` | [OpenCode configuration](https://opencode.ai/docs/config/) |

- What stays on in every mode: the worker's own gateway entry `mcp-agent-gateway-team` with its capability token (the peer tools, when peers are on), skills, and the CLI's built-in tools: read and write files, shell, web search and fetch, and local image tools.
- `runtimes` and `catalog` show `connectors` for each runtime: `"off"`, `"on"`, or `"not enforced"` (the setting is off, but enforcement is unavailable or unverified).
- The setting applies to jobs that start after the gateway restarts; a running job keeps its launch.
- A setting changed from `false` to `true` for `claude` or `codex` gives workers every connector of that account, with the permissions of the account. Read [SECURITY.md](../SECURITY.md) first.

## Where data lives

- The data folder holds the SQLite database and its daily backups in `backups/` (the newest 7 are kept). Before a migration, the gateway writes a `gateway-pre-migrate-*.db` copy there.
- The gateway refuses a database of an older major version (0.x) before any write.
- Keys are stored as SHA-256 digests; `gw-admin key create` prints a key once.
- `gw-admin connect codex` writes `mcp-agent-gateway-codex.env` in the configuration folder ([File location](#file-location); mode `0600`, the layout's exception for a same-host client key file) with `export MCP_AGENT_GATEWAY_API_KEY=...`; `--server-name` and `--env-var` change the file name and the variable. When a re-connection fails, the command restores the earlier env file.
- The table `runtime_checks` records the last contract check of each runtime, written by the gateway and by `gw-admin setup` and `gw-admin runtimes`.
