# Test report: mcp-agent-gateway

Run date: 2026-12-14, project 0.5.0 based on `0705-mcp-agent-gateway-py@0.5.0/bp-01-default` with the fixes from live run 6 (see [Fixes from live run 6](#fixes-from-live-run-6-2026-12-14) and [Run on 2026-12-14: version 0.5.0](#run-on-2026-12-14-version-050); the 0.4.0 run is kept below). Result: pass. Every `real-local` and `simulated` contract case passed in Docker from the project folder alone; every `live` and `vps` case is `not-tested-for-real` in Docker, and the live results below are inherited from the blueprint, whose application code this project does not change. ISO/IEC 25010:2023 characteristics tested: functional suitability, security, reliability, compatibility, maintainability, flexibility (installability).

## Results per position

| Position | Package in `app/packages/` | Cases | Result | Test level |
| --- | --- | --- | --- | --- |
| 0301 relational DB | `sqlite` (`gw-store` 0.5.0) | T0301-01 to 16 | 16 pass | real-local |
| 0401 authentication | `gateway-api-keys` (`gw-auth` 0.5.0) | T0401-01 to 25 | 23 pass, 2 skipped | real-local and simulated; T0401-17 (VPS tunnel) not-tested-for-real; T0401-23 (real `claude` and `codex` CLIs) skipped in Docker, partly run in the blueprint's live run 6 |
| 0602 agent tooling | `fastmcp` (`gw-tooling` 0.5.0) | T0602-01 to 71 | 69 cases pass as 117 tests, 2 skipped | real-local and simulated (fake runtimes, stand-in `codex`); T0602-50 (real clients) not-tested-for-real; T0602-70 (real Codex queue message) failed in the blueprint's live run 6, fixed, not re-run |
| 0607 agent runtime | `fake` and `fake-bare` (`gw-testkit`), job core | T0607-01 to 11, 14 to 18, 23, 24, 26 to 28 | 21 pass | real-local; T0607-14 simulated |
| 0607 agent runtime | `claude-agent-sdk`, `codex-app-server`, `antigravity-acp` | T0607-19 to 22, 25, 29 | 6 skipped in Docker | not-tested-for-real here; see [Inherited live results](#inherited-live-results) |
| 0701 test harness | `pytest` (`gw-testkit` 0.5.0) | T0701-01 to 08 | 8 pass | real-local |
| 0805 reverse proxy and CDN | none (Cloudflare Tunnel, optional) | T0805-01 to 09 | 4 pass, 5 skipped | T0805-01 to 04 simulated; 05 to 09 not-tested-for-real |
| 0903 package manager | uv | T0903-01 to 13 | 11 cases pass as 23 tests, 2 skipped | real-local; T0903-09 (Mac) and T0903-10 (VPS) not-tested-for-real |

## Counts

| Run | Command (project root, `~/Dev/mcp-agent-gateway`) | Result |
| --- | --- | --- |
| Image build | `docker compose build` | pass: `uv sync --locked --no-dev --no-editable` into `/opt/prod-venv` and `uv sync --locked --no-editable --group dev` into `/opt/venv`, context = project folder only |
| Contract suite | `docker compose up -d --wait gateway`, `docker compose run --rm tests` | 0.5.0 with the live-run-6 fixes: 212 passed, 17 deselected, 0 failed, 505.7 s (0301 16, 0401 23, 0602 117, 0607 21, 0701 8, 0805 4, 0903 23). 0.5.0 before the fixes: 209 passed, 17 deselected, 0 failed, 493.3 s (0301 16, 0401 21, 0602 116, 0607 21, 0701 8, 0805 4, 0903 23); JUnit in `out/junit.xml` of the test folder. 0.4.0: 186 passed, 14 deselected |
| Live and VPS cases | `docker compose run --rm tests pytest -m "live or vps" -rs` | 17 skipped, each `not-tested-for-real` |
| Package unit tests | `docker compose run --rm packages` | 73 passed, 0 failed (72 before the live-run-6 fixes): `sqlite` 12, `gateway-api-keys` 6, `fastmcp` 9, `claude-agent-sdk` 13, `codex-app-server` 14, `antigravity-acp` 12, `pytest` 7 |
| Release build | `docker compose --profile build run --rm build` | pass: 16 files in `out/dist`, the sdist and wheel of `mcp-gateway` 0.5.0, `gw-store` 0.2.0, `gw-auth` 0.5.0, `gw-tooling` 0.5.0, `gw-runtime-claude` 0.5.0, `gw-runtime-codex` 0.5.0, `gw-runtime-antigravity` 0.5.0, `gw-testkit` 0.5.0 |
| Wheel install (0.4.0, not rerun for 0.5.0) | `uv tool install --find-links <dist> mcp-gateway==0.4.0` in a fresh `python:3.13-slim` container with uv 0.13.15 | pass: `mcp-gateway --version` printed `mcp-gateway 0.4.0`; `gw-admin` and `mcp-gateway` installed; third-party packages resolved from PyPI, not from `uv.lock` |
| Lockfile | `docker compose --profile lock run --rm lock` | Live-run-6 fixes: `gw-store` 0.2.0 to 0.5.0, nothing else. 0.5.0: the seven local packages moved to 0.5.0 (`gw-auth` from 0.2.0), no other change; the lock equals the blueprint's lock except the package paths. 0.4.0: `app/uv.lock` rewritten: only the directory paths of the seven local packages changed (from `../../../../../modules/...` to `packages/...`); no version or hash changed. T0903-01 (`uv lock --check --offline`) passes |

The type check (T0607-01, `mypy --strict` against the `AgentRuntime` Protocol) and the case-id check (T0701-02, against the tables in `tests/cases/`) ran inside the contract suite. The blueprint defines no linter, so no lint ran.

## Acceptance criteria

| Criterion in [brief.md](brief.md) | Result |
| --- | --- |
| 1 to 7, 9 to 11 | pass: every listed `T` case passed in the contract suite |
| 12 to 14 | pass for every listed simulated and real-local case, including `T0602-71`, `T0401-24`, and `T0401-25`; live cases ran in the blueprint's live run 6 with faults in `T0602-70` and `T0401-23` that are fixed and not re-run (see [Fixes from live run 6](#fixes-from-live-run-6-2026-12-14)) |
| 8 | pass for `T0301-10`, `T0602-42`, `T0903-06`, `T0903-08`; `T0903-09` and `T0903-10` not-tested-for-real |
| 10, 11 (live parts) | inherited from the blueprint's live runs 2 and 4 |
| 15 | pass: image build with `--locked`, `T0903-01`, `T0903-02`, `T0701-01`, `T0701-02` |
| 16 | pass: 73 package tests |
| 17 | local half pass (release build; wheel install on 0.4.0); the GitHub workflow has not run yet |

## Run on 2026-12-14: version 0.5.0

Took blueprint `0705-mcp-agent-gateway-py@0.5.0/bp-01-default` (stack decisions 15 to 17) as [architecture.md](architecture.md#taking-blueprint-fixes) describes: `src/` to `app/src/` (new `notifications.py` and `register.py`), six changed modules to `app/packages/<module-id>/`, the contract tests to `tests/contract/`, and the tables of 0401, 0602, 0607, and 0903 to `tests/cases/`. The project path changes stay. [CHANGELOG.md](CHANGELOG.md), section 0.5.0, lists the features.

| Check | Result |
| --- | --- |
| Image build | pass, with the regenerated `app/uv.lock` |
| Package unit tests | 72 passed |
| Contract suite | 209 passed, 17 deselected, 493.3 s; new cases `T0401-19` to `22`, `T0602-62` to `69`, `T0607-26` to `28` (26 updated), `T0903-13` passed; `T0701-02` found every case id in `tests/cases/` |
| Live and VPS cases | 17 skipped; new live cases `T0607-29` (real Claude background work), `T0602-70` (real Codex queue message), and `T0401-23` (`gw-admin register` against the real CLIs) not run |
| Release build | 16 files, versions as in [Counts](#counts) |

## Fixes from live run 6 (2026-12-14)

The blueprint's live run 6 on the user's Mac (version 0.5.0, Codex 0.174.0, Claude Code 2.1.339) found three faults. The library fixed the blueprint and its modules first ([blueprint report](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/blueprints/bp-01-default/test-report.md), sections "Live run 6" and "Fixes from live run 6"); this project took the same files: `app/src/mcp_gateway/` (`notifications.py`, `register.py`, `core.py`), `app/packages/sqlite` (migration `0004-api-key-registration.sql`, `registered_keys()`, version 0.5.0), `app/packages/gateway-api-keys` (`create_key(..., registration=...)`), `app/packages/fastmcp` (`CallContext.user_agent`), `tests/`, and the tables `tests/cases/0401` and `tests/cases/0602`. Version stays 0.5.0; [CHANGELOG.md](CHANGELOG.md), section 0.5.0, "Fixes from live run 6", lists them.

| Live run 6 case | Result | Now |
| --- | --- | --- |
| 1a, 1b, 1c | pass | unchanged |
| 1d | not exercised | unchanged |
| 2a | fail: Codex sent no `io.modelcontextprotocol/clientInfo` in the `tools/call` `_meta` | Codex is detected by `User-Agent: codex-mcp-client/...` or the client info, plus `x-codex-turn-metadata.thread_id`; `user` and `queue` turns are eligible, `exec` is not (`T0602-71`); not re-run live; manual `codex queue` delivery was confirmed |
| 2b, 2c | no message | follow 2a |
| 3a | pass | unchanged |
| 3b | not completed: run inside a Claude Code session, where `claude mcp add-json ... -` refuses stdin | refused upfront with exit 2 before any key (`T0401-25`) |
| 3c | pass | unchanged |
| 3d | Codex entry overwritten, earlier key left active | the earlier key of the same client and server name is revoked once the client accepts the new one (`T0401-24`); `register claude` checks `claude mcp get` first and takes `--replace` |

A codex worker refused background work because runtimes without the `background` capability keep the foreground rule; this is intended, so Codex background turn behaviour stays unverified.

| Check (test folder `~/Dev/mcp-agent-gateway`, fresh copy) | Result |
| --- | --- |
| `docker compose --profile lock run --rm lock` | `gw-store` 0.2.0 to 0.5.0, nothing else; copied back to `app/uv.lock` |
| `docker compose build` | pass |
| `docker compose run --rm packages` | 73 passed |
| `docker compose run --rm tests` | 212 passed, 17 deselected, 0 failed, 505.7 s |

## Fixes from the project review (2026-12-14)

The project review found these issues. The library fixed the blueprint and its modules first ([blueprint report](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/blueprints/bp-01-default/test-report.md), same section); this project took the same files as described in [architecture.md](architecture.md#taking-blueprint-fixes). [CHANGELOG.md](CHANGELOG.md), section 0.4.0 "Fixes from the project review", lists them.

- Claude workers: the capability token is written to a `0600` file in the launcher's `0700` temporary folder and passed as a path, so it no longer appears in the `claude` command line.
- Recorded process groups carry the host boot id (`jobs.pgid_boot`, migration `0003-job-pgid-boot.sql`); restart recovery, `prune`, and `gw-admin pause` skip a `pgid` from another or an unknown boot and clear it once the group is gone. New case `T0301-16`; `T0602-17` checks the cleared `pgid`.
- The `assign` default skips a runtime whose CLI file is missing. New case `T0602-61`.
- launchd `ExitTimeOut` 40 (checked by `T0903-05`); systemd `Wants=network-online.target`.
- The `lock` service runs in the test image, so it works on macOS; `test.yml` runs on pushes to `main` and pull requests with a `concurrency` group; `release.yml` checks `__version__` and the `CHANGELOG.md` heading and runs `test.yml` before it releases.
- Documents: quick start (`enabled = false` for a CLI not installed, `serve` in its own terminal), the `/healthz` body, the release-wheel package count, and the contract links in the vendored docstrings.

| Check | Result |
| --- | --- |
| `docker compose build` | pass |
| `docker compose run --rm packages` | 64 passed |
| `docker compose run --rm tests` | 186 passed, 14 deselected, 402.0 s |
| `docker compose run --rm tests pytest -m "live or vps" -rs` | 14 skipped, each `not-tested-for-real` |
| `docker compose --profile lock run --rm lock` | ran in the test image; `app/uv.lock` unchanged |
| `release.yml` version check | its shell step passed for tag `v0.4.0` and failed as expected for `v0.4.1` and for a missing `## 0.4.0` heading, run in a container; both workflow files parse as YAML; neither workflow has run on GitHub |
| Live | the Claude config-file path and schema 3 ran on the user's Mac in the blueprint's live run 5; `ExitTimeOut` under launchd is not tested |

## Inherited live results

The application code is the blueprint's code (0.4.0 for runs 1 to 5; 0.5.0 for run 6), so the blueprint's live runs on the user's Mac stand for this project. Details are in `stacks/07-ai-apps/0705-mcp-agent-gateway-py/blueprints/bp-01-default/test-report.md` of the library repository `phamviet86/viets-programming`:

- Live run 1 (2026-12-13, 0.2.0): assign, resume, steer, interrupt, transcript, and delete on all three vendor CLIs, and claude delegating to codex (T0607-22). The sandbox rows were made obsolete by 0.3.0.
- Live run 2 (2026-12-13, 0.2.0): level-2 workers, cases `X1` to `X5` and native subagents `N1` and `N2`.
- Live run 3 (2026-12-14, 0.3.0): stock CLI configurations make every write ask for approval, which led to the `approvals` option.
- Live run 4 (2026-12-14, 0.4.0, `approvals = "auto"` by default): T0607-25 passed on all three runtimes, except the deny-rule sub-check (skipped by the user) and the codex sandbox (not exercised); 23 jobs, all `done` with no question.
- Live run 5 (2026-12-14, 0.4.0 with decision 14 and the project-review fixes): 12 jobs on all three runtimes, all `done`; codex ran with `danger-full-access` on start and resume; every runtime wrote outside `cwd` with no authorization; the codex accept replies and the Antigravity `allow_always` fallback were not exercised because no request needed them.
- Live run 6 (2026-12-14, 0.5.0): background work 1a to 1c pass; the Codex completion message failed (no client info in `_meta`), fixed; `register claude` and `register codex` pass from the user's terminal; `register claude` inside a Claude Code session and a repeated `register codex` exposed two faults, fixed. See [Fixes from live run 6](#fixes-from-live-run-6-2026-12-14).

## Open items

1. Gate 3 (owner approval of the preview in `project.yaml` and this report) has not happened.
2. The `test` workflow passed on GitHub for the standalone repository. The `release` workflow has not run: release `v0.5.0` (0.4.0 was never tagged) waits for the owner to create the tag (see `deployment/README.md`, section Release).
3. Live runs of this project's own checkout on the user's Mac: not done; the blueprint's live run 5 ran the same code. The codex accept replies and the Antigravity `allow_always` fallback have not run live.
4. 0.5.0 live cases ran in the blueprint's live run 6, not from this checkout. Re-run `T0602-70` (Codex completion message with the amended detection rule) and `T0401-23` (re-registration, `--replace`, and the Claude Code session refusal against the real CLIs). Unverified: the exit status of `claude mcp get` for a missing name, that Claude Code's stdin refusal keys on `CLAUDECODE`, that `codex mcp add` always replaces an entry of the same name, and Codex background turns.
5. Real deployment: launchd and systemd (T0903-09, T0903-10), the VPS tunnel (T0805-05 to 09, T0401-17), checks C1 to C4, and real clients (T0602-50) are not-tested-for-real.
6. The wheel route resolves third-party packages anew; the versions it installs can differ from `app/uv.lock`.
7. The unverified points and the gaps of the blueprint report (its sections "Gaps and deviations" and "Unverified points") still apply; blueprint gap 6 (install folder) now reads: the install folder is `app/` of a checkout of this repository.

## Rerun

Test folder: `~/Dev/mcp-agent-gateway` (outside the library repository). Copy this project folder there, then run from that folder:

```bash
mkdir -p out && chmod 777 out
docker compose build                 # behind a TLS proxy: GW_BUILD_NETWORK=host GW_EXTRA_CA_DIR=<folder with the proxy *.crt>
docker compose run --rm packages
docker compose up -d --wait gateway
docker compose run --rm tests
docker compose run --rm tests pytest -m "live or vps" -rs
docker compose --profile build run --rm build
docker compose down -v
```

Live cases on the user's computer: run `uv sync --locked --no-editable --group dev` in `app/`, then from the project root `LIVE_RUNTIME=<claude|codex|antigravity> app/.venv/bin/pytest -m live -rs`.
