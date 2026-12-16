# Contract tests for position 0903: package manager

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0903/README.md` from the library repository `phamviet86/viets-programming` at stack 1.0.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0903_package_manager.py`, every `blueprints/bp-01-default/` path below maps to the project root (`app/` for the uv project), and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0903` passes these cases before it `fits` this stack. The contract is [0903-package-manager.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0903-package-manager.md). Write the code later in `blueprints/bp-01-default/tests/contract/test_0903_package_manager.py`.

## Levels

- `real-local`: runs in Docker in this container: uv commands in a clean image, file checks on the rendered service definitions, and the gateway's own signal handling.
- `not-tested-for-real`: needs a real launchd on a Mac or a real systemd user manager with linger on a Linux host.
- `retired`: the case no longer applies and has no test; its id stays reserved and is never reused.

## Stand-ins

- The setup cases `T0903-14` and `T0903-15` put stand-ins named `claude`, `codex`, and `agy` on `PATH` that run `fake-agent` and answer the login check.
- The service cases `T0903-16` and `T0903-20` put stand-ins named `launchctl` and `systemctl` on `PATH` that record their argv, with a gateway serving `/healthz`.
- The layout case `T0903-20` also puts the client stand-ins of [contract-tests/0401](../0401/README.md#stand-in-client-programs) on `PATH`.

## Install and configuration cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-01 | `uv lock --check` in the project; presence of `uv.lock` and `.python-version` | Exit 0; both files present; `.python-version` holds `3.13` | real-local |
| T0903-02 | `uv sync --locked --no-dev --no-editable` in a clean container from the project files | Exit 0; `.venv/bin/mcp-gateway` and `.venv/bin/gw-admin` exist; `mcp-gateway --version` prints the project version; no `dev` group package is installed | real-local |
| T0903-03 | `mcp-gateway check` with the sample configuration and the fake runtimes | Exit 0; one passing line per check, in order: `config`, `database`, `notify_codex`, then one per runtime | real-local |
| T0903-04 | `mcp-gateway serve` with each invalid configuration: an unknown key; `bind`; `port = 80`; a relative root; root `/`; root equal to `$HOME`; an empty `allowed_roots`; `keepalive_s = 40`; a `[policy]` table; `network` in a `[runtimes.<name>]` table | Exit 2 each time, naming the key; the last two also say the key belongs in each runtime CLI's own configuration | real-local |
| T0903-11 | `mcp-gateway check` and `gw-admin status --json` with `approvals = "cli"` for `fake` and no `approvals` key for `fake-bare` | `check` exits 0 and the runtime lines end with `approvals cli` and `approvals auto` (the default); `status` lists `approvals` `cli` and `auto` | real-local |
| T0903-12 | `mcp-gateway serve` with `approvals` set to `"yes"`, `"never"`, `true`, and `""` in `[runtimes.fake]` | Exit 2 each time; the message names `runtimes.fake.approvals` and says it must be `"cli"` or `"auto"` | real-local |
| T0903-13 | `mcp-gateway check` with `[runtimes.codex]` pointing at an executable stand-in and no `notify_codex` key, then `notify_codex = false`, then no `[runtimes.codex]`; `mcp-gateway serve` with `notify_codex` set to `"yes"` and `1` | `ok notify_codex true (codex queue through <cli>)`; `ok notify_codex false`; `ok notify_codex true (no message is sent: ...)`; exit 2 naming `notify_codex` each time | real-local |
| T0903-18 | `mcp-gateway serve` with `[peers].enabled = "yes"`; with a `[public]` table holding `url`; with `[limits].peer_jobs_per_hour = 0`; then a file with the four older limit keys | Exit 2 naming the key each time (`public` for the table); the last starts, ignores the old keys, and prints one warning per key that names the team limit replacing it | real-local |
| T0903-25 | `mcp-gateway serve` with `[workspaces]` holding `enabled = "yes"`; `idle_days = -1`; a relative `root`; a `root` outside `allowed_roots`; a `root` equal to an allowed root; a `root` inside the data folder; an unknown key (project case); then, as work-area rules of the MCP service layout, an `allowed_roots` entry that equals, contains, or lies inside the data, configuration (and its `secrets/`), runtime, or state folder, `/`, and `$HOME`; and a workspaces root equal to `/` or `$HOME` or inside the runtime folder | Exit 2 each time, naming `workspaces.enabled`, `workspaces.idle_days`, `workspaces.root`, or `workspaces.<key>`; `allowed_roots` for the work-area cases, with a message that the root overlaps the gateway's folder | simulated |
| T0903-26 | `mcp-gateway serve` with `[files]` holding `enabled = "yes"`; `max_upload_mb` 0, 100000, and `"big"`; `inline_max_kb` 0 and 4096; `ticket_ttl_s` 5 and 7200; an unknown key (project case); then the lowest and the highest valid values of the three limits | Exit 2 each time, naming `files.enabled`, `files.max_upload_mb`, `files.inline_max_kb`, `files.ticket_ttl_s`, or `files.<key>`; both valid files start | simulated |

## Connector configuration cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-27 | `mcp-gateway serve` with `[runtimes] connectors` set to `"yes"` and `1`, and `[runtimes.fake] connectors` set to `"on"` and `""`; then the loaded settings with no key, with `[runtimes] connectors = true`, with a per-runtime `false` under a shared `true`, and with a per-runtime `true` only; then `serve` with `fake-bare` (cannot enforce) at connectors off and on | Exit 2 each time with `configuration error in runtimes.connectors` or `runtimes.fake.connectors: must be true or false`; the effective value is false by default, the shared value when a runtime has none, and the runtime's own value when it has one; one start warning `fake-bare: connectors are off in the configuration` with connectors off, none for `fake` and none with connectors on | real-local |

## Docker deployment cases

Project cases of this repository (the Docker install in [deployment/README.md](../../../deployment/README.md#docker-install-linux-vps)); they are not in the stack's copy of this file.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-28 | `mcp-gateway serve` with `listen_host` set to `"localhost"`, `"10.0.0.5"`, `""`, `"[::1]"`, `4`, `true`, and a list; with a top-level `host`; then the loaded settings with no key and with each of `127.0.0.1`, `::1`, `0.0.0.0`, and `::` | Exit 2 each time, naming `listen_host` (`host` is an unknown key that points to `listen_host`); the default is `127.0.0.1` with no warning; the four valid values load, and only `0.0.0.0` and `::` add the not-loopback warning | simulated |
| T0903-29 | A gateway with `listen_host = "0.0.0.0"`, and one with the default; requests with each `Host` through `127.0.0.1` and through the container's other address | The first logs `listen_host 0.0.0.0 is not loopback` once at start, and `check` prints it as a warning; it answers on both addresses and the default one only on loopback; `Host` `127.0.0.1:<port>`, `localhost:<port>`, and the public host name pass; any other `Host` gets 421 on `/healthz` and `/mcp`, a foreign `Origin` 403, and no key 401 | real-local |
| T0903-30 | `gw-admin service install` and `service uninstall` with `GW_IN_CONTAINER=1`; `service uninstall` without it | Exit 2 with a message that names `docker compose` and the native install, nothing written; without the variable `uninstall` still exits 0 | real-local |
| T0903-31 | `gw-admin setup` with no `--root` over the file the image seeds (`listen_host = "0.0.0.0"`, `allowed_roots`, three runtimes with `enabled = false`), with the three stand-ins on `PATH` | Exit 0; the file keeps `listen_host`, `port`, and `allowed_roots` and holds each runtime `enabled = true`; `mcp-gateway check` on the seed starts with every runtime skipped and prints the warning | real-local |

## Service cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-05 | Render the launchd template for user `tester` and parse it with Python `plistlib` | Parses; `Label` is `local.mcp-agent-gateway`; `ProgramArguments`, `WorkingDirectory`, `HOME`, `PATH`, and log paths are absolute; `RunAtLoad` and `KeepAlive` are true; `ExitTimeOut` above 30 | real-local |
| T0903-06 | Render the systemd template and run `systemd-analyze verify --user` on it when the image has it, else a static parse | No error; `ExecStart` and `WorkingDirectory` absolute; `Restart=on-failure`; `KillMode=control-group`; `TimeoutStopSec` above 30 | real-local |
| T0903-07 | Search the rendered service files and the sample configuration for `~`, relative paths, and key-shaped strings | None found | real-local |
| T0903-08 | Send SIGTERM to `mcp-gateway serve` with a job running `spawn-child 600` and `wait` | The process exits within 30 s with code 0; the job is `interrupted`; the runtime process and the grandchild are gone | real-local |
| T0903-09 | On a Mac: load the agent, `launchctl kickstart -k`, reboot with the user logged in, then reboot without a console login | The service runs after each step; `catalog` reports each CLI logged in after the first reboot; record the Keychain result of the second (gap G4) | not-tested-for-real |
| T0903-10 | On a Linux host: `loginctl enable-linger`, enable the user unit, log out, reboot | The service runs after logout and after reboot; `systemctl --user stop` leaves no process of a running job | not-tested-for-real |
| T0903-16 | `gw-admin service install` with the `launchctl` stand-in (macOS branch) and with the `systemctl` stand-in (Linux branch); then `service uninstall` twice | The rendered file is written where the contract says and passes `T0903-05` or `T0903-06`; the stand-ins ran `bootstrap gui/<uid> <plist>`, or `daemon-reload` then `enable --now mcp-agent-gateway`; exit 0 after `/healthz` answers, exit 1 when it does not within 15 s; uninstall removes the file, keeps the configuration and `data_dir`, and exits 0 both times | real-local |
| T0903-17 | Retired by [ADR 0023](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0023-version-1-0-0-rebuild-and-gate-2-on-localhost.md): `gw-admin service install --tunnel`, removed with the tunnel position | No test | retired |
| T0903-20 | The install layout (MCP service layout v2): `gw-admin setup --root /work/a`, `mcp-gateway serve`, `gw-admin service install` with each stand-in branch, `gw-admin connect claude-code` and `connect codex`, then `service uninstall` | Setup wrote `config.toml` (mode `0600`) in `~/.config/mcp-agent-gateway` (mode `0700`); `serve` listens on 8766 with its data in `~/.local/share/mcp-agent-gateway`; the launchd `Label` is `local.mcp-agent-gateway` with logs `~/Library/Logs/mcp-agent-gateway.{out,err}.log`, and the systemd unit is `mcp-agent-gateway.service`; the client stand-ins added server `mcp-agent-gateway` with key variable `MCP_AGENT_GATEWAY_API_KEY`; the Codex key file `mcp-agent-gateway-codex.env` (mode `0600`, the layout's exception for a key the app writes for a client on the same host) is in the configuration folder; uninstall keeps the configuration and data | real-local |

## Setup cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-14 | `gw-admin setup --root /work/a --root /work/b` with no configuration file | Exit 0; one `pass <name> <version> approvals auto` line per runtime and the line about unattended runs and vendor terms; the file has mode `0600` in a `0700` folder, `allowed_roots` with both folders, each runtime's absolute `cli` and `enabled = true`; `mcp-gateway check` then exits 0; audit row `admin:setup`; `runtime_checks` holds `ok` on `9.9.9` for each runtime | real-local |
| T0903-15 | `setup` with the `codex` stand-in logged out, the `agy` stand-in missing, and `GW_FAKE_ASK_FIRST=touch x` for the `claude` stand-in under `approvals = "cli"`; then all three failing; then `--check` after the file exists; then no `--root` and no file; then an existing file with `keepalive_s = 10` and the four older limit keys `depth`, `fanout`, `concurrent_per_root`, and `root_budget_s` | `fail` lines naming the logout, the missing CLI, and `touch x`, each runtime written `enabled = false`, exit 1 when none passed; `--check` changes no byte of the file; exit 2 without `--root`; a later `setup` keeps `keepalive_s = 10` and removes the four older keys | real-local |
| T0903-19 | Live on the user's Mac: `gw-admin setup`, then `gw-admin service install` with launchd | Every signed-in runtime passes its smoke run; the agent loads and `/healthz` answers within 15 s; a connected client lists one runtime tool per passed runtime | not-tested-for-real |
| T0903-21 | Live on the user's Mac and on a Linux host: install as in [deployment/README.md](../../../deployment/README.md#direct-install), then `gw-admin connect claude-code` and `connect codex`; start a job through the gateway from one Claude Code session | The launchd agent `local.mcp-agent-gateway` or the user unit `mcp-agent-gateway.service` runs; `/healthz` answers on 8766; `claude mcp get mcp-agent-gateway` shows the entry; the job runs and shows in `status`; the runtime, configuration, and data folders hold what the layout says, and the macOS logs are in `~/Library/Logs` | not-tested-for-real |

## Runtime management cases

These cases cover [gw-admin runtimes](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0903-package-manager.md#gw-admin-runtimes) ([ADR 0024](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0024-runtime-management.md)). The gateway serves `fake` and `fake-bare`; `FAKE_AGENT_VERSION_FILE` holds the fake CLI's version, `fake-agent update` writes `FAKE_AGENT_NEXT_VERSION` or the next patch version to it, `FAKE_AGENT_UPDATE_FAIL=1` makes the update exit 1, and a version that ends in `-broken` fails every turn.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0903-22 | `gw-admin runtimes check`, then `check fake --json`, then `check fake` on `0.6.1-broken`, then a `fake` job, then `check claude` | Exit 0 with `fake 0.6.0: contract ok` and `fake-bare 0.6.0: contract ok`; the JSON lists the six steps; exit 1 with `contract failed at smoke:`; the row holds `failed` on `0.6.1-broken` with no activity; the job is refused with `disabled_runtime`; one `admin:runtimes-check` audit row per check; exit 2 for a runtime the configuration lacks | simulated |
| T0903-23 | `runtimes update fake` while a `sleep 6` job runs, with a new `fake` job sent meanwhile; then `--timeout 1` with a `sleep 120` job running, without and with `--force`; then with `FAKE_AGENT_UPDATE_FAIL=1`; then to `0.7.0-broken` | The new job gets `runtime_updating`; the update waits for the running job, which ends `done`, prints `$ <cli> update` and its output, `version 0.6.0 -> 0.6.5`, and `contract ok`, and exits 0; without `--force` exit 1 saying jobs are still running, with nothing updated; with `--force` the job ends `interrupted` saying the CLI is being updated, and exit 0; a failing update exits 1, still runs the check, and keeps the version; `0.7.0-broken` exits 1 with `contract failed` and later jobs get `disabled_runtime`; audit `admin:runtimes-update` rows hold the method, the command, and the versions before and after | simulated |
| T0903-24 | `runtimes update fake --method pip`; `--timeout -1`; an adapter whose update plan has no command; the command as root | Exit 1 naming the unknown method, with no command run; exit 2; the advice printed, no command run, no activity left, audit `skipped`; exit 2 with a message to run it as the gateway's user | simulated |
