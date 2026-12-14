# Changelog

Each release of `mcp-gateway` and the packages in `app/packages/`. Record changes under `## Unreleased`, and rename it to `## <version> - <date>` before pushing the tag `v<version>`.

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
