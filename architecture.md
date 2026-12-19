# Architecture: mcp-agent-gateway

What this project changes or adds to blueprint `0705-mcp-agent-gateway-py@1.0.0/bp-01-default`, and the reason for each choice. The project keeps the blueprint's design for teams, workers, and peers; the `simple` and `full` tool sets; the job and team engine; the runtime adapters; the store; keys and capability tokens; `approvals`; background work; the Codex completion message; `gw-admin setup`, `service`, `connect`, and `runtimes`. The stack documents linked under [Stack decisions](#stack-decisions) own it.

## Contents

- [Starting point](#starting-point)
- [What 1.0.0 is](#what-100-is)
- [Layout](#layout)
- [Changes from the blueprint](#changes-from-the-blueprint)
- [Continuous integration](#continuous-integration)
- [Release](#release)
- [Deployment](#deployment)
- [Taking blueprint fixes](#taking-blueprint-fixes)
- [Stack decisions](#stack-decisions)

## Starting point

- The library repository is `phamviet86/viets-programming` (private). The blueprint lives there at `stacks/07-ai-apps/0705-mcp-agent-gateway-py/blueprints/bp-01-default`, and its eight module packages at `modules/<xx>-<slug>/<xxyy>-<type>/<module-id>/`.
- This folder is pushed as-is to its own GitHub repository, whose root is this folder. So it must build, test, and release with no path outside itself.
- The starting point was the blueprint's 1.0.0 code at library commit `aa9ac0d`, which includes the F8 fix (`runtime_checks` shipped as migration `0002-runtime-checks.sql`). See [Changes from the blueprint](#changes-from-the-blueprint) for the project's additions and [brief.md](brief.md) for its features.

## What 1.0.0 is

Stack 1.0.0 rebuilt the gateway in place (stack ADR 0023). The parts a reader of this project needs:

| Part | 1.0.0 | Owner in the library |
| --- | --- | --- |
| Teams | One API key is one client, one client session is one team (`1.2`), one runtime CLI session is one worker; jobs are labelled `1.2/3` | Contract 0203, ADR 0019 |
| Peers | A worker starts a peer of another runtime in its team through the gateway, at level 1, within `peer_jobs_per_hour`, `concurrent_per_team`, `job_timeout_s`, and `chain_budget_s`; native subagents are level 2 | Contract 0203, ADR 0019 |
| Tool sets | `simple` (default): 8 core tools (`claude`, `codex`, `antigravity`, `wait`, `status`, `stop`, `reply`, `runtimes`) plus the 3 file tools (`upload`, `download`, `files`; when `[files].enabled` is true) = 11 for a client key with three enabled runtimes, 7 for a worker with all three runtimes available (no `runtimes`, no file tools); `full`: the 12 tools of 0.5.0 plus the 3 file tools (when `[files].enabled` is true) | Contract 0602, ADRs 0020 and 0024 |
| Background jobs | Every job runs in the background; `wait` blocks up to 90 seconds | Contract 0203, ADR 0021 |
| Job engine | Its own module `gateway-team-jobs` (`gw_jobs`); the gateway's `tool_layer.py` is the MCP face over it | Contract 0203, ADR 0022 |
| Runtime management | The `runtimes` tool; `gw-admin runtimes check` and `update`; a contract check before the first job on a new CLI version; optional `[runtimes].daily_check` | Contracts 0203, 0607, 0903, ADR 0024 |
| Host setup | `gw-admin setup --root <folder>` seeds `config.toml` after a contract check per runtime (you edit it afterwards); `gw-admin service install` writes and loads the service | Contract 0903, ADR 0017 |
| Clients | `gw-admin connect claude-code`, `connect codex`, `connect claude-ai --url <https URL>`; `gw-admin register` is removed | Contract 0401, ADR 0018 |
| MCP service layout v3 | One name, `mcp-agent-gateway`, for the runtime `~/.mcp-agent-gateway`, the eight data categories (config and secrets in `~/.config/mcp-agent-gateway/`, data with the database and the team folders in `~/.local/share/mcp-agent-gateway/`, state, cache, runtime files, logs; macOS under `~/Library`), `local.mcp-agent-gateway`, `mcp-agent-gateway.service` with its directory directives and `LoadCredential=` lines, server name `mcp-agent-gateway`, key variable `MCP_AGENT_GATEWAY_API_KEY`, port 8766; Docker: root `compose.yaml`, project and volumes `mcp-agent-gateway-*`, Compose secrets at `/run/secrets`, the `local` logging driver, owner uid and gid, workspace bind mount; team folders in `<data folder>/teams` | Library `references/mcp-service-layout.md` |
| Exposure | `127.0.0.1` by default (`listen_host`); a tunnel or reverse proxy in front is the host's job; no `[public]` table | ADR 0023 |
| Database | One `0001-initial-schema.sql` plus `0002-runtime-checks.sql`; a 0.x database is refused before any write | Contract 0301 |

## Layout

```text
project.yaml  brief.md  architecture.md  README.md  CHANGELOG.md  test-report.md
SECURITY.md  CONTRIBUTING.md
compose.yaml  pytest.ini  .dockerignore  .gitignore   (compose.yaml is the Docker install; the test harness is tests/docker/)
app/                  uv project "mcp-gateway" 1.0.0
  pyproject.toml  uv.lock  .python-version  config.example.toml
  src/mcp_gateway/    the gateway: server, tool layer, admin CLI (setup, service, connect, runtimes), settings, registry
  service/            launchd and systemd templates (local.mcp-agent-gateway, mcp-agent-gateway.service)
  packages/<module-id>/   vendored module packages, each with pyproject.toml, src/, tests/, README.md, module.yaml
tests/
  conftest.py  check_case_ids.py  config/  contract/  harness_samples/  typecheck/
  cases/<xxyy>/README.md   copies of the stack's contract-test tables
deployment/README.md  runbook for the real host
docs/                 usage.md (how-to), tools.md and configuration.md (reference), troubleshooting.md
.github/workflows/    test.yml, release.yml
```

## Changes from the blueprint

| Change | Choice | Reason |
| --- | --- | --- |
| Module packages | Copy the eight packages into `app/packages/<module-id>/` (`gateway-team-jobs`, `sqlite`, `gateway-api-keys`, `fastmcp`, `claude-agent-sdk`, `codex-app-server`, `antigravity-acp`, `pytest`) with `pyproject.toml`, `src/`, `tests/`, `README.md`, and `module.yaml` | The blueprint reaches them through `../../../../../modules/...`, which does not exist in a standalone repository. `module.yaml` stays unchanged as the record of the library version and status each copy came from; the links in each package `README.md` point into the library and do not resolve here. |
| Path dependencies | Point `[tool.uv.sources]` of `app/pyproject.toml` at `packages/<module-id>`, and each package's own sources at `../<module-id>` | Keeps the same local, locked install as the blueprint; only the paths move. |
| `uv.lock` | The blueprint's lockfile with only the `source` and `requires-dist` directory paths of the eight local packages rewritten to `packages/<module-id>` | Every version and hash stays the blueprint's; `uv sync --locked` and `uv lock --check` (T0903-01) pass on it. |
| App folder | Put the uv project in `app/` and the suite in `tests/` | Separates the installable app from the test suite and the documents. |
| Install | Run `uv sync` in `app/` of a clone with `UV_PROJECT_ENVIRONMENT="$HOME/.mcp-agent-gateway/.venv"`, then copy `service/`, `config.example.toml`, `pyproject.toml`, `uv.lock`, and `.python-version` into `~/.mcp-agent-gateway` | The contract installs from the blueprint folder of a clone; here `app/` plays that role. The runtime folder is `~/.mcp-agent-gateway`, not the clone. |
| Pytest configuration | Move `[tool.pytest.ini_options]` from `pyproject.toml` to `pytest.ini` at the project root; the markers are `unit`, `integration`, and `live` | The suite runs from the project root (`pytest tests`), which is not an ancestor of `app/pyproject.toml`; pytest finds its configuration only in the arguments' folders and their parents. |
| Test paths | Replace `BP_DIR` and `STACK_DIR` with `ROOT` (project root), `APP_DIR` (`app/`), and `CASES_DIR` (`tests/cases/`) in `conftest.py`, `check_case_ids.py`, and the 0203, 0607, 0701, and 0903 tests | The blueprint read its files relative to the stack folder. |
| Case-id check (T0701-02) | Copy the stack's `system-design/contract-tests/<xxyy>/README.md` tables to `tests/cases/<xxyy>/README.md`, add a provenance note, and turn their links outside `contract-tests/` into GitHub links to the library repository | `check_case_ids.py` needs the tables; the case rows are unchanged, so the check is the same check. |
| Test image | Put the harness `Dockerfile` and `compose.yaml` in `tests/docker/` (the root `compose.yaml` is the Docker install), with the project root as build context; drop the `modules` and `contract-tests` extra build contexts; keep the optional `extra-ca` context for a TLS-inspecting proxy | The build context is the project folder alone. |
| Paths in the image | Project at `/project`, dev environment at `/opt/venv`, production environment at `/opt/prod-venv` (were `/app/.venv` and `/app/prod-venv`); `tests/config/config.toml` and T0903-02 follow | Avoids reading `/app` in the image as the project's `app/` folder. |
| Shared test gateway | Port 8767, as in the blueprint | The harness keeps its ports inside its own containers, and 8766 free for the install-layout case. |
| Compose services | Add `packages` (one `pytest` run per vendored package) and `build` (sdist and wheel of every package into `out/dist`) | Gives CI and the release one command each, and lets the release be checked locally. |
| Service templates | `{{PROJECT_DIR}}` names the install folder that holds `.venv`; T0903-05 to 07 render it as `/home/tester/.mcp-agent-gateway`; `gw-admin service install` tests pass `GW_INSTALL_DIR` as `app/` | `service install` reads the templates from the install folder; in the image, `app/` holds them. |
| File channel | Add `upload`, `download`, and `files` to both tool sets (tool set `both` in `tools.py`), the module `mcp_gateway/files.py`, and one-time ticket routes `<endpoint>/files/<token>` beside `/mcp` and `public_path` (a `FileGate` in the guard); `[files]` sets the limits | MCP has no usable file transfer yet, and a web or mobile client cannot share the gateway's disk. A side channel of plain HTTP carries large files: the token in the URL is the credential (random, in memory, single use, short TTL), so the client's browser or `curl` needs no API key and no MCP support; small files stay inline in the MCP call. The tools reuse the engine's team lookup, so a key reaches only its own teams. Report it back to the library as a feature made here. |
| OpenCode V2 | Add `opencode-acp` as a ninth local module. Share `gw_tooling.acp` between the Antigravity and OpenCode adapters. Keep their SDK dependency in the adapters. | One ACP transport handles process groups, team credentials, events, permissions and cancellation. Each adapter maps its own configuration and approval choices. |
| Usage meters | `TeamJobEngine.catalog` reads native meters on demand and shares one cache and lock per runtime across both tool sets. | Avoid repeated CLI calls and preserve model discovery and job submission when a meter fails. |
| Package docstring | `mcp_gateway/__init__.py` describes the project instead of the blueprint | Package metadata is visible in releases. |

## Continuous integration

`.github/workflows/test.yml` runs on every push to `main`, on every pull request, and when `release.yml` calls it (`on.workflow_call`). Its `concurrency` group `test-<ref>` cancels an older run of the same ref:

0. Check the install file: `docker compose config --quiet` (root `compose.yaml`).
1. Build the test image with `docker compose -f tests/docker/compose.yaml build`.
2. Run each vendored package's unit tests: `docker compose -f tests/docker/compose.yaml run --rm packages`.
3. Start the shared gateway and run the contract suite: `docker compose -f tests/docker/compose.yaml up -d --wait gateway`, then `docker compose -f tests/docker/compose.yaml run --rm tests` (`-m "unit or integration"`). `live` cases need the user's CLI logins or a Mac and stay out of CI.
4. Upload `out/junit.xml` as an artifact.

Reason: the same commands run locally under `~/Dev/mcp-agent-gateway` and in CI, so a green local run predicts a green CI run.

## Release

`.github/workflows/release.yml` runs on a pushed tag `v*`, or when a release for a tag `v*` is published from the GitHub web page:

1. Job `check-version`: the tag equals `v` plus `version` in `app/pyproject.toml`, `__version__` in `app/src/mcp_gateway/__init__.py` equals that version, and `CHANGELOG.md` has a `## <version>` heading.
2. Job `test` (`needs: check-version`): the whole `test.yml` workflow, reused through `on.workflow_call`.
3. Job `release` (`needs: test`): install uv with `astral-sh/setup-uv`, run `uv build` for `app/` and for each `app/packages/<module-id>/`, all into `dist/`, then attach every file in `dist/` to the release of the tag, creating it when absent, with `GITHUB_TOKEN` and `contents: write` on this job only.

- The packages are not published to PyPI (out of scope in [brief.md](brief.md)). The release files are a record of each version; the install runs from a clone, because the contract installs with the lockfile.
- With the app and nine module packages, a release carries 20 files.

## Deployment

The platform is the user's own host, as the stack decided: a Mac with a launchd agent, or a Linux host with a systemd user unit, listening on `127.0.0.1:8766` only. Install natively with `uv sync --locked --no-dev --no-editable` from `app/` of a clone into `~/.mcp-agent-gateway`, or run the Docker install from the root `compose.yaml`; both want port 8766 by default, so run one per host or give the native install another `port`. [deployment/README.md](deployment/README.md) is the runbook.

## Taking blueprint fixes

When the blueprint gets a fix, copy the changed files from the library repository into the matching path here (`src/` to `app/src/`, a module to `app/packages/<module-id>/`, a contract-test table to `tests/cases/<xxyy>/`), keep the path changes above, rewrite the local paths in `app/uv.lock` again when the blueprint's lockfile changed, run the suite in Docker, and record the fix in `project.yaml` `based_on` and `CHANGELOG.md`.

## Stack decisions

Paths in the library repository `phamviet86/viets-programming`, under `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/`. ADR 0005 (Cloudflare Tunnel) is superseded by ADR 0023 and ADR 0016 (`gw-admin register`) by ADRs 0018 and 0023, so they are left out. ADR 0009 (delegation limits) is amended by ADR 0019, and ADR 0007 (12 tools) by ADR 0020.

- `0001-python-and-fastmcp.md`
- `0002-native-runtimes-on-the-gateway-host.md`
- `0003-http-only-no-stdio.md`
- `0004-api-keys-always-no-oauth.md`
- `0006-gateway-scope-excludes-git-and-file-transfer.md`
- `0007-twelve-tools-with-cwd-and-allowed-roots.md`
- `0008-sqlite-state-store.md`
- `0009-delegation-through-the-gateway-with-limits.md`
- `0010-serve-both-mcp-revisions.md`
- `0011-runtime-owned-sandbox-and-approvals.md`
- `0012-optional-auto-approval-per-runtime.md`
- `0013-unrestricted-workers-under-auto.md`
- `0014-background-work-tracked-by-the-gateway.md`
- `0015-codex-completion-message.md`
- `0017-gw-admin-setup-with-smoke-runs.md`
- `0018-gw-admin-connect-per-client.md`
- `0019-two-levels-peers-through-the-gateway.md`
- `0020-simple-tool-set-named-after-the-agents.md`
- `0021-background-jobs-by-default-with-wait.md`
- `0022-split-the-job-and-team-engine-into-0203.md`
- `0023-version-1-0-0-rebuild-and-gate-2-on-localhost.md`
- `0024-runtime-management.md`

The skeleton (`stacks/07-ai-apps/0705-mcp-agent-gateway-py/skeleton.md`), the system design overview (`system-design/overview.md`), the contracts (`system-design/contracts/`), and the blueprint's `features.md` hold the rest of the design.
