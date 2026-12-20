# Changelog

Each release of `mcp-gateway` and the packages in `app/packages/`. Record changes under `## Unreleased`, and rename it to `## <version> - <date>` before pushing the tag `v<version>`.

## Unreleased

### Features

- Add the `opencode` runtime for OpenCode V2 with model selection, discovered effort options, approvals, steering, interruption, resume, deletion and delegation. Share the ACP client with Antigravity. Pin the Docker CLI to 2.6.4. The example and Docker seed disable OpenCode. Setup enables it after a successful check. OpenCode has no OS sandbox and connector isolation remains unverified.
- Show plan usage in `runtimes` and `catalog`. Cache Codex and Antigravity meters for a minute, return `null` with a warning on read failure, and expose only the count of available reset credits. Claude and OpenCode have no native meter here.

- `connectors` in the configuration file, `[runtimes] connectors` and `[runtimes.<name>] connectors`: turns the runtimes' own third-party connectors off for workers. Default `false`: Claude Code starts in strict MCP mode with `ENABLE_CLAUDEAI_MCP_SERVERS=false`, and Codex starts with `features.apps=false` and every MCP server of the user's Codex configuration disabled; Antigravity cannot be limited, so it is reported as `not enforced` with a warning at start. `runtimes` and `catalog` list `connectors` per runtime (`off`, `on`, `not enforced`). Behaviour change: workers lose claude.ai connectors, ChatGPT apps, and the user's own Codex MCP servers by default; set `connectors = true` to keep them. The worker's own gateway entry, skills, and built-in tools are unchanged. This is a change of this repository; blueprint 1.0.0 does not have it.
- `public_path` in the configuration file: a second endpoint path beside `/mcp`, such as `/agents`, for a tunnel or reverse proxy that shares one host name between services by path. Default empty: only `/mcp` is served, as before. This is a change of this repository; blueprint 1.0.0 does not have it.
- Team folders: a new session called without `cwd` works in its team's folder, `<workspaces root>/<team label>`, so the workers of one team share files. The `[workspaces]` table sets `enabled` (default `true`), `root` (default `mcp-agent-gateway-workspaces` in the first allowed root), and `idle_days` (default 7). The hourly cleanup deletes a team folder after that many idle days and archives its sessions; `gw-admin teams clean` runs it by hand. `catalog` reports `workspace_root`, and workers in a team folder get instructions about it. A team keeps working where its newest client-opened session works: name a project `cwd` to move the team there, and name its team folder to move it back. A call without `cwd` used to fail with `invalid_argument`. This is a change of this repository.
- File channel: `upload`, `download`, and `files` move files between a client (web, mobile, desktop, or CLI) and a team's current folder, in both tool sets. A small file travels inline as base64; a large one through a one-time URL `<endpoint>/files/<token>` that works once, for `[files].ticket_ttl_s` seconds (default 300), with no API key: `upload` returns a ticket for HTTP `PUT` and a browser upload page (`form_url`), `download` returns a URL to `GET`. The `[files]` table sets `enabled` (default `true`; `false` removes the three tools and the URLs), `max_upload_mb` (default 100), `inline_max_kb` (default 256), and `ticket_ttl_s`. Paths stay inside the team folder, refuse `..` and symlinks that leave it, and writes are atomic and never overwrite unless `overwrite` is true. Each transfer writes a `file:upload` or `file:download` audit row. With four enabled runtimes a simple client key lists 12 tools and a `full` key lists 15. This is a change of this repository.

- `listen_host` in the configuration file: the address the listener binds, one of `127.0.0.1` (default), `::1`, `0.0.0.0`, or `::`. A non-loopback value logs a warning at start and in `mcp-gateway check`. The `Host`, `Origin`, and key checks are unchanged. A top-level `host` or `bind` key is still an error and now points to `listen_host`. This is a change of this repository.
- Docker install for a Linux VPS: `deployment/docker/Dockerfile`, `compose.yaml`, and `entrypoint.sh` build one image on the host with the gateway and the `claude`, `codex`, `agy`, and `opencode` CLIs (Node.js from nodejs.org, the CLIs fixed by the image, `SSH_CONNECTION` placeholder for `agy`, updaters off). Volumes hold the logins, configuration, data, and `/work`; the port is published on the host's `127.0.0.1` only; the container runs as uid 1000 with all capabilities dropped. On its first start the container writes a configuration with `listen_host = "0.0.0.0"`, `allowed_roots = ["/work"]`, and all four runtimes disabled; `gw-admin setup` enables them and keeps the other keys. `gw-admin service install` and `uninstall` exit 2 when `GW_IN_CONTAINER=1`, which the image sets. The test harness at the repository root is unchanged. Project cases `T0903-28` to `T0903-31`.

### Breaking changes

The project adopts the MCP service layout v2 of the owner's library (`references/mcp-service-layout.md`): every name is `mcp-agent-gateway`. Nothing is migrated: uninstall the earlier build and install again ([deployment/README.md](deployment/README.md#uninstall-an-earlier-build)).

- Runtime folder `~/.mcp-agent-gateway` (was `~/.agent-gateway`; `~/agent-gateway` before that).
- Configuration folder `$XDG_CONFIG_HOME/mcp-agent-gateway/` (was `agent-gateway`), mode `0700`; `gw-admin setup` still seeds `config.toml` there (mode `0600`) and you edit it afterwards (layout v2: an app-seeded, owner-edited file stays config).
- Data folder `$XDG_DATA_HOME/mcp-agent-gateway/` (was `agent-gateway`); `GW_DATA_DIR` overrides it. The state folder `$XDG_STATE_HOME/mcp-agent-gateway/` is reserved for disposable files; the gateway writes none. macOS service logs stay in `~/Library/Logs/mcp-agent-gateway.out.log` and `.err.log` (were `agent-gateway.*.log`); rotate them with `newsyslog`.
- systemd user unit `mcp-agent-gateway.service` (was `agent-gateway.service`); launchd label `local.mcp-agent-gateway` (was `local.agent-gateway`); the templates are `service/mcp-agent-gateway.service.template` and `service/local.mcp-agent-gateway.plist.template`.
- MCP server name in the clients `mcp-agent-gateway` (was `agent-gateway`); Claude Code shows the tools as `mcp__mcp-agent-gateway__<tool>`. The workers' own entry is `mcp-agent-gateway-team` (was `agent-gateway-team`), and the team-folder marker `.mcp-agent-gateway-team` (was `.agent-gateway-team`).
- Codex key variable `MCP_AGENT_GATEWAY_API_KEY` (was `AGENT_GATEWAY_API_KEY`); the key file is `mcp-agent-gateway-codex.env` in the configuration folder, mode `0600` (was `agent-gateway-codex.env`; layout v2 allows a key file the app writes for a same-host client). The `MCP_GATEWAY_API_KEY` of 0.5.0 is no longer stripped from the workers' environment.
- Default team-folder root `<first allowed root>/mcp-agent-gateway-workspaces` (was `agent-gateway-workspaces`); set `[workspaces].root` to keep the old folder.
- `allowed_roots`, `[workspaces].root`, and the work areas may not be `/` or your home folder, nor contain or lie inside the runtime, configuration, data, or state folder (exit 2). This keeps them from being a working folder; it is not isolation ([SECURITY.md](SECURITY.md)).
- `wait` blocks up to 90 seconds (was 110) and defaults to 60 (was 100), so no tool call outlives a 100 s proxy timeout. `tasks/result` still blocks until the job ends, as the MCP tasks specification says; poll `tasks/get` behind a proxy.
- Docker install: `compose.yaml` at the repository root (was `deployment/docker/compose.yaml`; run `docker compose up -d --build` from the clone, after `cp .env.example .env`). Compose project, image, and volumes `mcp-agent-gateway`, `mcp-agent-gateway:local`, `mcp-agent-gateway-data` and `mcp-agent-gateway-home` (were `agent-gateway`, `data`, `home`). The container runs as your uid and gid (`UID` and `GID` in `.env`, was uid 10001), `./config` is a read-write bind mount at `/config` that holds the seeded `config.toml` (was `/data/config.toml`), `/work` is a bind mount of `MCP_WORKSPACE_DIR` (default `~/mcp-workspace/mcp-agent-gateway`; was the volume `work`), and the logs rotate (`json-file`, 10 MB, 3 files). The image has a `HEALTHCHECK`. Native and Docker installs must not run at once.
- The test harness moved from the root `Dockerfile` and `compose.yaml` to `tests/docker/Dockerfile` and `tests/docker/compose.yaml` (Compose project `mcp-agent-gateway-tests`); run it with `docker compose -f tests/docker/compose.yaml ...` ([CONTRIBUTING.md](CONTRIBUTING.md)).
- Case `T0903-20` and live case `T0903-21` now check the install layout; the side-by-side install with a 0.5.0 gateway is dropped.

The project then adopts the MCP service layout v3 of the owner's library (`references/mcp-service-layout.md`). Layout v2 never had a release, so the points below replace the v2 points above where they differ. There is no migration code: install a native install fresh; a Docker install upgrades in place ([deployment/README.md](deployment/README.md#from-layout-v2-to-layout-v3)). The release number is left to the owner.

- Team folders are data. Without `[workspaces].root` they are `<data folder>/teams/<team label>`: `~/.local/share/mcp-agent-gateway/teams/` on Linux, `~/Library/Application Support/mcp-agent-gateway/data/teams/` on macOS, `/data/teams` in the Docker volume `mcp-agent-gateway-data` (was `<first allowed root>/mcp-agent-gateway-workspaces/<team label>`). Only an explicit `[workspaces].root` moves them; `allowed_roots` alone does not, so the Docker install, whose seeded `allowed_roots` is `["/work"]`, keeps them in `/data/teams`. Folders in the old place stay there; set `[workspaces].root` to that folder to keep using them. The data backup now carries the team folders and grows with the work in them.
- `[workspaces].idle_days` (default 7) deletes an idle, app-created team folder with every file in it; the install guide, `config.example.toml`, and `compose.yaml` now say so. `0` keeps every folder.
- `allowed_roots` may be empty while team folders are on: clients then name no `cwd`, and every session works in its team folder. `gw-admin setup` no longer needs `--root` on the first run (it exited 2 without it) and then writes `allowed_roots = []`. With `[workspaces].enabled = false` the list must still name a folder.
- A path strictly inside the team-folder root passes the `cwd` rules and the file channel's gateway-folder guard, so team folders in the data folder work. The refusal of `/`, your home folder, and overlapping roots stays, and now covers the secrets, cache, log, and runtime-file folders too: a root you choose may not equal, contain, or lie inside any gateway folder (exit 2).
- Secrets are files, never environment values. The gateway reads secret `<name>` from `GW_<NAME>_FILE`, then `$CREDENTIALS_DIRECTORY/<name>` (systemd `LoadCredential=`), then the secrets folder, and refuses a file with a group or other permission bit. `gw-admin service install` writes one `LoadCredential=<name>:<file>` line per file in the secrets folder; `gw-admin setup` makes the empty secrets folder (mode `0700`); `mcp-gateway check` prints a `secrets` line that lists each file by name, never a value. Docker grants each file of `./secrets/` as a Compose secret, read at `/run/secrets/<name>` (`GW_SECRETS_DIR`); `.env` holds no secret value. No gateway feature reads a secret yet, since the gateway issues its own client keys and stores only their hashes; that `LoadCredential=` works in a systemd user unit is unverified.
- The systemd unit sets `ConfigurationDirectory=`, `StateDirectory=`, `CacheDirectory=`, `LogsDirectory=`, and `RuntimeDirectory=` to `mcp-agent-gateway`, each with mode `0700`; the gateway makes its data folder itself. New settings variables `GW_SECRETS_DIR`, `GW_STATE_DIR`, `GW_CACHE_DIR`, `GW_LOG_DIR`, and `GW_RUN_DIR`.
- macOS folders move under `~/Library`: configuration, secrets, data, and state in `~/Library/Application Support/mcp-agent-gateway/{config,secrets,data,state}/` (was the XDG paths), cache in `~/Library/Caches/mcp-agent-gateway/`, and the launchd logs in `~/Library/Logs/mcp-agent-gateway/out.log` and `err.log` (was `~/Library/Logs/mcp-agent-gateway.{out,err}.log`), a folder `gw-admin service install` creates with mode `0700`.
- Docker: the `local` logging driver replaces `json-file` (100 MB per container, 5 compressed files); `/cache` and `/state` are in the container layer with no volume; the image sets `GW_SECRETS_DIR=/run/secrets`, `GW_STATE_DIR=/state`, `GW_CACHE_DIR=/cache`, and `GW_RUN_DIR=/tmp/mcp-agent-gateway`; `compose.yaml` documents the top-level `secrets`.
- The gateway still never calls MCP `roots`, and its job and session handles are unchanged: random values, stored before the receipt, and reached only by the client that owns them (case `T0203-60`).
- New cases `T0903-32` to `T0903-34` and `T0203-60`; changed cases `T0903-03`, `T0903-04`, `T0903-06`, `T0903-15`, and `T0903-20`.

### Fixes

- Antigravity usage: one unreadable line of `agy usage` no longer drops the whole meter. On 2026-12-20 a line `Claude and GPT models\tFive Hour Limit Remaining\tdisabled` with no reset time made `runtimes` return `usage: null` with the warning `antigravity: usage unavailable (ValueError)`. A non-percentage value such as `disabled` now gives a window with `percent_left: 0` and `state: "disabled"`, a missing reset time gives `resets_at: null`, an unknown window label gives `window_minutes: null`, and any other bad line is skipped while the other windows are kept. `usage` is `null` only when no line can be read.
- Docker image: the build no longer fails when the owner's gid already exists in Debian (a Mac user has gid 20, Debian's `dialout`); the container user then joins that group, and the directories are owned by the numeric `UID:GID`.
- systemd user unit: `gw-admin service install` makes the state folder `~/.local/state/mcp-agent-gateway` (mode `0700`) before the unit starts. Without it, systemd 254 and later made that path a symlink to the configuration folder, so deleting the state folder's contents deleted `config.toml` and `secrets/`. Running `service install` again replaces such a link with a real folder and leaves the configuration, any other link, and an existing folder alone ([deployment/README.md](deployment/README.md#state-folder-linked-to-the-configuration-folder-linux)). New case `T0903-35`; changed case `T0903-06`.
- launchd agent: `gw-admin service install` and `service uninstall` wait up to 45 seconds until launchd has dropped the running service. Before, `install` over a running gateway could load the new agent while the old one was still stopping; `launchctl bootstrap` then failed with `5: Input/output error` and the gateway stayed down. When the service does not stop in time, both commands exit 1 and keep the service file.
- systemd user unit: `Wants=` and `After=network-online.target` are removed. The user manager has no such unit, so the lines ordered nothing.

### Documentation

Docker results from an ARM64 Ubuntu VPS on 2026-12-17 ([test-report.md](test-report.md#unreleased-docker-upgrade-on-an-arm64-linux-vps-2026-12-17)) replace the earlier notes on untested jobs and login persistence: a Docker install of layout v2 upgrades in place, jobs of all three CLIs run in the container, copied logins survive a restart, and ticket URLs work through Cloudflare Tunnel. New note: `docker compose exec -T` reads the rest of a script sent on standard input. A login made inside the container stays unverified.

Corrected after a native macOS install and a Docker Desktop (arm64) trial, both on 2026-12-16 ([test-report.md](test-report.md#unreleased-native-and-docker-installs-on-a-mac-2026-12-16)), and two audits of the documents against the code:

- Native paths: the documents name the macOS configuration, secrets, and data folders (`~/Library/Application Support/mcp-agent-gateway/{config,secrets,data}/`) next to the Linux ones, and the configuration-file and `data_dir` lookups no longer say that macOS reads `XDG_*`. The Codex key file `mcp-agent-gateway-codex.env` is in the configuration folder, not in the Codex home. The macOS state and cache folders are not created. `--config` help text and the folder docstrings in `settings.py` say the same; the service templates no longer have placeholders that render into their own comments.
- Native install is confirmed: a launchd agent on a Mac with the user logged in ran jobs of `claude`, `codex`, and `antigravity` and peers between them. Still unverified: a Mac with no console login, the Keychain, `newsyslog`, and systemd.
- Docker install: it also builds and runs on Docker Desktop for Mac (arm64); the install steps create `config/` with mode `0700`, state the numeric `UID` and `GID`, and keep them stable (a rebuild does not change the ownership of existing volumes); the update command is `docker compose build --pull --no-cache` (the CLI layers were cached); a `.env` change needs `up -d --force-recreate`; the backup makes a private, timestamped archive outside the clone and restarts the gateway even when `tar` fails, and the restore checks the archive and makes a fresh backup before it removes the data volume; `down -v` deletes two volumes; a host port other than 8766 makes direct clients get 421; the seeded `listen_host` must stay `0.0.0.0`; in the container `codex sandbox` fails (`bwrap` cannot create a namespace) and the image lacks `bubblewrap` and `socat` ([docs/configuration.md](docs/configuration.md#approvals-modes)); the loopback publication does not keep other containers on the Docker network away; the Antigravity login persistence stays marked unverified; native and Docker installs can run together when the native one uses another `port`.
- `test-report.md`: the rerun and count commands name `-f tests/docker/compose.yaml`; without it `docker compose down -v` acts on the production install and deletes its volumes.
- Tool and rule facts: `--tools full` adds the 3 file tools; the `cwd` rules list the team-folder step; `allowed_roots` has no team-folder exception; `gw-admin runtimes update --force` waits for `--timeout` first; `gw-admin key list` shows active keys only; `gw-admin connect claude-ai` again needs a new `--name`; the manual client entries use `MCP_AGENT_GATEWAY_API_KEY`.

- [README.md](README.md) rewritten to the library's README structure: requirements for both install paths, a short Install section for each (native, Docker on a Linux VPS) with an observable check, a Security section, and a documentation table; the tool count a client lists after connecting is 11 in [deployment/README.md](deployment/README.md) (it said 8).
- Two install paths in [README.md](README.md) and [deployment/README.md](deployment/README.md): native, and Docker for a Linux VPS (build, sign in, setup, clients, mounts, update, backup, uninstall); the Docker threat notes in [SECURITY.md](SECURITY.md#docker-install).
- Linux service with `agy` signed in over SSH: the symptom, its detection, and a systemd drop-in that lets the service use the login ([deployment/README.md](deployment/README.md#antigravity-signed-in-over-ssh-linux)).
- Cloudflare Tunnel settings for a shared host name ([deployment/README.md](deployment/README.md#cloudflare-tunnel)).

## 1.0.0 - 2026-12-15

Taken from blueprint `0705-mcp-agent-gateway-py@1.0.0/bp-01-default` at library commit `aa9ac0d` (stack ADRs 0017 to 0024). Version 1.0.0 is a new, separate install: it runs beside a 0.5.0 gateway and never reads or changes it. Upgrade notes are in [deployment/README.md](deployment/README.md#move-from-050).

### Breaking changes

- New install identity: install folder `~/agent-gateway`, configuration `~/.config/agent-gateway/config.toml`, data `~/.local/share/agent-gateway/`, default port 8766, launchd agent `local.agent-gateway`, systemd user unit `agent-gateway.service`. A 0.5.0 install keeps `~/mcp-gateway`, port 8765, and its own names.
- New MCP server name in the clients: `agent-gateway` (0.5.0 used `gateway`). Claude Code shows the tools as `mcp__agent-gateway__<tool>`.
- New Codex key variable: `AGENT_GATEWAY_API_KEY`, set by `~/.config/agent-gateway/agent-gateway-codex.env` (0.5.0 used `MCP_GATEWAY_API_KEY` and `gateway-codex.env`).
- New database: one migration `0001-initial-schema.sql` replaces `0001` to `0004`, and `0002-runtime-checks.sql` adds the contract-check table. The gateway refuses a 0.x database before any write; 0.5.0 keys, sessions, and jobs do not carry over.
- `gw-admin register` is removed: it exits 2 and names `gw-admin connect claude-code` or `connect codex`.
- New keys get the `simple` tool set; the 12 tools of 0.5.0 need a key created with `--tools full`.
- Delegation by depth is gone: the `[limits]` keys `depth`, `fanout`, `concurrent_per_root`, and `root_budget_s` are ignored with a warning, and team limits replace them.
- The gateway serves `127.0.0.1` only. The `[public]` table is a configuration error, and the Cloudflare Tunnel runbook is gone; a tunnel or reverse proxy in front is the host's job.

### Features

- Teams and labels: one API key is one client, one client session is one team (`1.2`), and every job has a label (`1.2/3`). The first runtime-tool call of a session opens a team; later calls pass `team`.
- Simple tool set: one tool per enabled runtime (`claude`, `codex`, `antigravity`), `wait`, `status`, `stop`, `reply`, and `runtimes`; 8 tools for a client key with three runtimes, 7 for a worker.
- Background jobs by default: every job returns a receipt at once; `wait` blocks up to 110 seconds for up to 8 jobs or a whole team.
- Peers: a worker starts a job of another runtime in its own team through the MCP server `agent-gateway-team`, at level 1, and reads, answers, or stops the peers it started. Team limits: `peer_jobs_per_hour` (12), `concurrent_per_team` (8), `job_timeout_s` (3600), `chain_budget_s` (7200). `[peers].enabled` and `gw-admin key create --no-peers` turn peers off.
- Runtime management: the `runtimes` tool shows each CLI's path, version, login, contract state, and models; `gw-admin runtimes check [<runtime>|all]` runs the contract check; `gw-admin runtimes update [<runtime>|all]` drains the runtime's jobs, runs the vendor's update command, and checks the new version. Before the first job on a new CLI version the gateway runs the check once and refuses the runtime's jobs while it fails (`contract_failed`). `[runtimes].daily_check = true` adds one check per runtime a day.
- `gw-admin setup --root <folder>`: finds each CLI, checks its login, runs the contract check, and writes the configuration file with mode `0600`.
- `gw-admin service install` and `service uninstall`: write and load, or unload and remove, the launchd agent or systemd user unit, and wait for `/healthz`.
- `gw-admin connect claude-code`, `connect codex`, and `connect claude-ai --url <https URL>`: create a key and connect the client; `connect claude-ai` prints the connector form values for a public URL that the host provides.
- The job and team engine is its own package, `gw-jobs` (`app/packages/gateway-team-jobs/`).

### Fixes before release

- Codex workers: the adapter turns off only the gateway entries that `~/.codex/config.toml` holds, so Codex no longer refuses to start on an unknown entry name (blueprint live run 7, F1).
- Upgrade: `uv sync` reinstalls the eight local packages with `--reinstall-package`, because their version stays 1.0.0 between builds (live run 8, F6).
- `runtime_checks` ships as the new migration `0002-runtime-checks.sql`, and every shipped migration's hash is pinned, so an installed 1.0.0 database gets the table on upgrade (live run 9, F8).

### Package versions

- `mcp-gateway` and every package in `app/packages/`: 1.0.0. New package `gw-jobs` (`gateway-team-jobs`).

### Documentation

- README, `docs/`, `deployment/README.md`, `SECURITY.md`, and `CONTRIBUTING.md` rewritten for 1.0.0: install beside 0.5.0, `gw-admin setup`, `service install`, `connect`, the simple tools, teams and peers, and runtime updates.

## 0.5.0 - 2026-12-14

Taken from blueprint `0705-mcp-agent-gateway-py@0.5.0/bp-01-default` (stack decisions 15 to 17, ADRs 0014 to 0016). Release 0.4.0 was never tagged; 0.5.0 is the first tag.

### Features

- Background work: the Claude adapter tracks background subagents and commands (`TaskStartedMessage`, `TaskNotificationMessage`, `TaskUpdatedMessage`) and keeps the job `running` until they end, then returns the answer the worker gives after them. `interrupt` stops each background task with `stop_task` before the process group is killed. `catalog` lists the new `background` capability; the worker instructions now differ per runtime (background subagents allowed only where the runtime has the capability). Codex and Antigravity keep the foreground rule; their limits are in the adapter docstrings and READMEs.
- Codex completion message: a top-level `assign` from an interactive Codex session over `127.0.0.1` or `localhost` gets one `codex queue --thread <id> --message <text>` call when the job ends `done`, `needs_input`, or `failed`, with a 5-second timeout and outside the job locks. A failure is recorded as a `notification_error` transcript event and an audit row and never changes the job. New configuration key `notify_codex` (default `true`), shown by `mcp-gateway check`; the `assign` receipt has a `notification` field.
- `gw-admin register claude | codex`: creates a key and runs `claude mcp add-json --scope user gateway -` (key on stdin) or writes `~/.config/mcp-gateway/gateway-codex.env` (mode `0600`) and runs `codex mcp add gateway --url <url> --bearer-token-env-var MCP_GATEWAY_API_KEY`. The key is never printed; a failed client command revokes it; `--dry-run` prints the steps with the key redacted.
- Test kit: the fake agent simulates background tasks (`background <seconds> <name>`) and `stop_task`; the MCP test client sends `_meta` and extra headers.

### Package versions

- `gw_tooling` (fastmcp), `gw_runtime_claude`, `gw_runtime_codex`, `gw_runtime_antigravity`, `gw_auth` (gateway-api-keys), `gw_testkit` (pytest), `gw_store` (sqlite): 0.5.0. `gw_store` moved from 0.2.0 for migration `0004-api-key-registration.sql`.

### Fixes from live run 6

Live run 6 on the user's Mac (Codex 0.174.0, Claude Code 2.1.339) found three faults; they are fixed in Docker tests and not yet re-run live.

- Codex completion message: no message was ever sent, because Codex puts no `io.modelcontextprotocol/clientInfo` in a tool call's `_meta` over HTTP (it sends it only in `initialize`). A call now counts as from Codex when `_meta` `x-codex-turn-metadata` has a `thread_id` and the request `User-Agent` starts with `codex-mcp-client/` or the client info names `codex-mcp-client`. Turns with `turn_trigger` `user` and `queue` get the message; `exec` does not. The MCP front passes the header as `CallContext.user_agent`.
- `gw-admin register` again for the same client and server name left the earlier key active with no client holding it. Each key now records its entry (`<client>:<server-name>`, new column `api_keys.registration`); once the client accepts the new key, the earlier key is revoked and its key id printed. A failed Codex re-registration restores the earlier env file.
- `gw-admin register claude` now checks `claude mcp get <server-name>` before it creates a key and stops on an existing entry; the new flag `--replace` runs `claude mcp remove --scope user <server-name>` first.
- `gw-admin register claude` inside a Claude Code session (`CLAUDECODE=1`), where `claude mcp add-json ... -` refuses stdin, now exits 2 before it creates a key and says to run it in your own terminal; `--dry-run` still works there.

### Documentation

- README quick start and `deployment/README.md` register Claude Code and Codex with `gw-admin register`; the manual entries stay for other clients and remote use.
- README restructured: requirements, install, quick start, usage with example prompts, configuration, a security section on `approvals = "auto"`, troubleshooting, and a documentation map; the test commands moved to `CONTRIBUTING.md`.
- New `docs/usage.md` (how-to), `docs/tools.md` and `docs/configuration.md` (reference), and `docs/troubleshooting.md`.
- New `SECURITY.md` (supported versions, how to report, threat notes) and `CONTRIBUTING.md` (change, test, and release rules for the owner and coding agents).

## 0.4.0 - 2026-12-14

First release of the project, from blueprint `0705-mcp-agent-gateway-py@0.4.0/bp-01-default`.

### Features

- 12 MCP tools over Streamable HTTP on `127.0.0.1:<port>/mcp`, serving MCP revisions 2025-11-25 and 2026-07-28: `assign`, `steer`, `interrupt`, `list`, `result`, `transcript`, `archive`, `unarchive`, `delete`, `prune`, `catalog`, `peers`.
- Runtime adapters for the native `claude` CLI (Claude Agent SDK), `codex app-server`, and `agy acp` (Agent Client Protocol), each launched in its own process group in the job's `cwd`.
- Approvals per runtime: `approvals = "auto"` (default) starts each CLI in its own unattended mode with no gateway limit on the worker; `approvals = "cli"` leaves approvals to the CLI's configuration and ends a job `needs_input` when the CLI asks.
- Two-level delegation: a level-1 worker assigns level-2 jobs to another runtime with a per-job capability token, limited to depth 2, fan-out 4, 8 concurrent jobs per root, a 1-hour job timeout, and a 2-hour root budget.
- Gateway-issued API keys with `read`, `run`, and `admin` scopes and principals, failed-attempt rate limits, and `Host` and `Origin` checks.
- SQLite store with migrations, an append-only redacted audit log, daily backups, retention cleanup, and recovery of unfinished jobs as `failed` with `gateway_restart` after a restart.
- Operator commands: `mcp-gateway serve | check | --version`, `gw-admin key create | list | revoke`, `pause`, `resume`, `status`, `principal enable | disable`.
- launchd and systemd service templates and the Cloudflare Tunnel runbook in `deployment/README.md`.

### Project changes from the blueprint

- Vendored the seven module packages into `app/packages/` and pointed the uv path dependencies at them; `uv.lock` changed only in those paths.
- Test harness (`Dockerfile`, `compose.yaml`, `pytest.ini`) builds from the project root alone; contract-test tables copied into `tests/cases/`.
- GitHub Actions workflows for tests on push and pull request, and release files on tag `v*`.

### Fixes from the project review

- Claude workers: the capability token no longer appears on the `claude` command line. The adapter writes the gateway MCP entry to a `0600` file in the launcher's `0700` temporary folder and passes its path as `mcp_servers`; the file is removed when the run ends.
- Recorded process groups: the store records the host boot id with each `pgid` (migration `0003-job-pgid-boot.sql`, column `jobs.pgid_boot`). Restart recovery, `prune`, and the leftovers `gw-admin pause` reports skip a `pgid` from another boot or of unknown boot, and a `pgid` is cleared once its group is gone. `prune` now sends SIGTERM, then SIGKILL after 10 seconds.
- The default runtime of `assign` skips a runtime that is enabled but whose CLI file is missing.
- launchd template: `ExitTimeOut` 40 seconds, above the gateway's 30-second shutdown. systemd template: `Wants=network-online.target`.
- `docker compose --profile lock run --rm lock` runs in the test image, so it no longer mounts a host CA bundle path and works on macOS.
- CI: `test.yml` runs on pushes to `main` and on pull requests, with a `concurrency` group; `release.yml` also checks `__version__` and the changelog heading, and runs `test.yml` before releasing.
- Documents: quick start says to set `enabled = false` for a CLI that is not installed and to run `serve` in its own terminal; the expected `/healthz` body is `{"status":"ok"}`.
