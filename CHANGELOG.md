# Changelog

Each release of `mcp-gateway` and the packages in `app/packages/`. Add a section for every tag `v<version>` before pushing the tag.

## Unreleased

Fixes from the project review of 2026-12-14, taken from blueprint `0705-mcp-agent-gateway-py@0.4.0/bp-01-default` and its modules after the library fixed them.

### Fixed

- Claude workers: the capability token no longer appears on the `claude` command line. The adapter writes the gateway MCP entry to a `0600` file in the launcher's `0700` temporary folder and passes its path as `mcp_servers`; the file is removed when the run ends.
- Recorded process groups: the store records the host boot id with each `pgid` (migration `0003-job-pgid-boot.sql`, column `jobs.pgid_boot`). Restart recovery, `prune`, and the leftovers `gw-admin pause` reports skip a `pgid` from another boot or of unknown boot, and a `pgid` is cleared once its group is gone. `prune` now sends SIGTERM, then SIGKILL after 10 seconds.
- The default runtime of `assign` skips a runtime that is enabled but whose CLI file is missing.
- launchd template: `ExitTimeOut` 40 seconds, above the gateway's 30-second shutdown. systemd template: `Wants=network-online.target`.
- `docker compose --profile lock run --rm lock` runs in the test image, so it no longer mounts a host CA bundle path and works on macOS.
- CI: `test.yml` runs on pushes to `main` and on pull requests, with a `concurrency` group; `release.yml` also checks `__version__` and the changelog heading, and runs `test.yml` before releasing.
- Documents: quick start says to set `enabled = false` for a CLI that is not installed and to run `serve` in its own terminal; the expected `/healthz` body is `{"status":"ok"}`.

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
