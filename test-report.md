# Test report: mcp-agent-gateway

Run date: 2026-12-15, project 1.0.0 based on `0705-mcp-agent-gateway-py@1.0.0/bp-01-default` (library commit `aa9ac0d`, which includes the F8 fix of migration `0002-runtime-checks.sql`). Result: pass. Every `real-local` and `simulated` contract case passed in Docker from the project folder alone: 198 cases as 249 tests, 0 failed, 16 `live` cases deselected. No `live` case ran in full from this repository; five ran in part on a Linux VPS ([Live run on Linux VPS](#live-run-on-linux-vps-2026-12-15)). The other live results below are inherited from the blueprint, whose application code this project does not change. ISO/IEC 25010:2023 characteristics tested: functional suitability, security, reliability, compatibility (side by side with 0.5.0), maintainability, flexibility (installability).

## Unreleased OpenCode and usage meters (2026-12-19)

Ran the [Docker harness](CONTRIBUTING.md#run-the-tests) on arm64 with Python 3.13.18. The image built, the shared test gateway became healthy and `down -v` removed the test resources.

| Check | Result |
| --- | --- |
| Package tests | 129 passed, 0 failed. `sqlite` 21, `gateway-team-jobs` 18, `gateway-api-keys` 7, `fastmcp` 13, `claude-agent-sdk` 18, `codex-app-server` 23, `antigravity-acp` 15, `opencode-acp` 5 (after commit 365632f), `pytest` 10 |
| Contract tests | 287 passed (53 unit and 234 integration), 0 failed, 17 live deselected, 669.09 seconds |
| Case inventory | 259 registered IDs. Every real-local and simulated case has exactly one test |
| Release build | 10 wheels and 10 source distributions. Verified the shared ACP client and OpenCode module in the wheels |
| Deployment | Production Compose configuration validated. The entrypoint seeded four disabled runtimes with stand-in executables |

New cases `T0607-42` to `T0607-44`, `T0602-100`, `T0602-101` and `T0903-37` used fake CLIs. They covered OpenCode V2 sessions, permissions, model variants, delegation headers, negotiated steering, cancellation, deletion, setup, checks, upgrades, tool visibility and cached usage including failures. Read-only checks confirmed the native `agy usage` and Codex `account/rateLimits/read` response formats. No reset credit was spent.

Commit 365632f makes a free `opencode/` model the default when `default_model` is unset, so a job without a model never spends an API key; its package test and the OpenCode and tooling contract files passed again in Docker (69 passed, 3 live skipped).

### Live runs on a Mac, 2026-12-19

| Check | Result |
| --- | --- |
| Native upgrade | The live launchd service was paused, upgraded from this branch with `uv sync --reinstall-package`, checked, given `[runtimes.opencode]`, restarted, and resumed. `mcp-gateway check` reported `ok runtime opencode: version 2.6.4 logged_in True auth provider` |
| Native meters | `runtimes` returned the Codex weekly window (88% left) and four Antigravity windows (Gemini and Claude-GPT, weekly and five-hour) read live; Claude and OpenCode report `usage: null` |
| Native peer job | A Codex worker saw the `opencode` tool and started an OpenCode 2.6.4 job with `opencode/deepseek-v4.1-flash-free`: state `done`, answer `pong-opencode`, about 10,000 tokens, 2 seconds |
| Docker install | Built in 77 s (3.59 GB) on Docker Desktop for Mac with no login inside the container. Healthy, `/healthz` 200, `gw-admin setup` exit 0 with `pass opencode 2.6.4` and the other three runtimes not logged in, `mcp-gateway check` exit 0 (`auth opencode-free`). Over MCP with a fresh key, `tools/list` showed `opencode` and an OpenCode job answered `pong-docker`. Every container, image, volume, and build-cache entry the test created was removed |

Open: the Docker install has no documented way to change its published port while a native gateway holds 8766 (the test used a temporary Compose override); OpenCode still reports connectors as `not enforced` pending a live isolation test; no provider login was used inside the container.

## Unreleased: native and Docker installs on a Mac (2026-12-16)

Both installs of commit `49d05fc` ran on one Mac: macOS 27.3 arm64, uv 0.13.16, `claude` 2.1.348, `codex` 0.178.0, `agy` 1.5.32, Docker Desktop 4.103.0 (Docker 29.10.2, Compose 5.8.1). The Docker run also used the Dockerfile fix of this branch. The documents were corrected against these results ([CHANGELOG.md](CHANGELOG.md)).

Native install (launchd agent, user logged in), steps 1 to 4 of the README unchanged:

| Check | Result |
| --- | --- |
| Install | `uv sync`, `gw-admin setup` (3 `pass` lines), `gw-admin service install` (ok), and `/healthz` passed |
| Folders | The Mac wrote `~/Library/Application Support/mcp-agent-gateway/{config,secrets,data}/` (mode `0700`; `config.toml`, database, and backups `0600`) and `~/Library/Logs/mcp-agent-gateway/` (`out.log`, `err.log`); the gateway-specific folders under `~/.config`, `~/.local/share`, `~/.local/state`, `~/.cache`, and `~/Library/Caches` were absent. A setup without `--root` left `allowed_roots = []`, and sessions worked in `data/teams/<label>` |
| launchd | The rendered plist (label, `PATH`, `ExitTimeOut` 40, log paths) matched the template; the agent ran under `launchctl` |
| `mcp-gateway check` | Exit 0: `ok` for config, database, secrets (`none`), `notify_codex`, and the enabled runtimes; `skip` for the disabled `claude` |
| Live jobs through MCP | `claude`, `codex`, and `antigravity` each wrote a file and answered a follow-up in the same session; a `claude` worker started `codex` and `antigravity` peers. The agent wrote under folders of the home folder (Documents, Dev) with no macOS privacy error |
| Client | `gw-admin connect claude-code` in a terminal outside a Claude session added the server at user scope; `--server-name` also worked. Codex was not connected as a client |
| Runtime off | With `[runtimes.claude] enabled = false` and a restart, `tools/list` lacked `claude`, `runtimes` listed it as disabled, and a direct call returned `disabled_runtime` |
| HTTP | No key, a bad key, and a revoked key gave 401; the server negotiated protocol 2025-11-25 and a different `MCP-Protocol-Version` gave 400; `gw-admin key list` printed only its header once every key was revoked |

Docker install on arm64 (Docker Desktop), with `UID=501 GID=20` in `.env`:

| Check | Result |
| --- | --- |
| Build | The first build failed with `groupadd: GID '20' already exists` (Debian's `dialout`); the Dockerfile now joins an existing group, and the rebuild passed. Image 2.76 GB on disk (778 MB content), aarch64, Node v26.15.0, Python 3.13.18 |
| Run | Published as `127.0.0.1:18766` through a Compose override beside the native gateway on 8766; both stayed healthy. The process ran as 501:20 with no capabilities, `no-new-privileges`, a 4 GiB limit, and the `local` log driver; `/data`, `/cache`, `/state` were `0700` and `config.toml` `0600` |
| `Host` and key checks | `/healthz` 200 with `Host: 127.0.0.1:8766`; 421 with the mapped port's own `Host` (`127.0.0.1:18766`) and with `evil.example`; `/mcp` without a key 401 |
| Commands | `mcp-gateway check` exit 0; with no login `gw-admin setup` exit 1 with three `fail ... not logged in` lines and kept `listen_host` and `allowed_roots`; `gw-admin service install` exit 2; `connect claude-ai --dry-run` printed the form |
| MCP with a key | `initialize` negotiated 2025-11-25; `tools/list` gave 8 tools (the three disabled runtimes are not listed); a call to `codex` gave `disabled_runtime`; the key survived `down` and `up` and gave 401 after revoke |
| Backup and restore | The backup (`tar` run as the service user, `umask 077`) and the restore of [deployment/README.md](deployment/README.md#back-up) ran as written in bash and zsh: a `0600` archive, a restored database `0600` owned by the service user, the keys of the archive back, and the gateway `healthy`; an unreadable archive stopped the restore before any change |
| Update build | `docker compose build --pull` straight after a build left the Node, npm (`claude`, `codex`), and `agy` steps `CACHED`, so the update command needs `--no-cache`. A source-only change in `app/` and in a vendored package did reach the image, so the uv cache mount needs no change |
| CLI sandbox | `codex sandbox -- sh -c ...` in the container failed: `bwrap` has no permission to create a namespace. The Codex adapter requests `danger-full-access` in `auto` mode |
| Test harness (`tests/docker/compose.yaml`) | Package tests 122 passed (`sqlite` 21, `gateway-team-jobs` 17, `gateway-api-keys` 7, `fastmcp` 13, `claude-agent-sdk` 18, `codex-app-server` 22, `antigravity-acp` 14, `pytest` 10). Contract suite on arm64: 279 passed, 17 deselected (`live`), 0 failed, 630.41 s, on commit `49d05fc`, before this branch's documentation changes |

Not verified: a Mac with no console login (launchd and the Keychain), CLI logins and real jobs in the container, whether `agy` keeps its login in the container after a restart, the Keychain for secrets, `newsyslog` rotation, systemd (Linux), and `LoadCredential=` in a systemd user unit.

## Unreleased: Docker upgrade on an ARM64 Linux VPS (2026-12-17)

The Docker install of commit `2ee1de8` (layout v2) was upgraded in place to `344f96d` (layout v3). Host: Ubuntu 26.04 ARM64, Docker Engine 29.10.2, Compose 5.8.1, behind a remotely-managed Cloudflare Tunnel. The session that operates the VPS reported these results. No `live` case ran in full, so none counts as passed.

| Check | Result |
| --- | --- |
| Upgrade | The backup block for the data volume, `docker compose build --pull --no-cache`, and `docker compose up -d` passed. The volumes, `config.toml`, and logins carried over; the database stayed at schema 2; the container was `healthy` and published on `127.0.0.1:8766` only |
| CLIs | `claude` 2.1.351, `codex` 0.178.0, `agy` 1.5.32; `gw-admin runtimes check all` gave contract ok for all three |
| Logins after `docker compose restart gateway` | All three stayed signed in; `agy login --status` exit 0. The logins were copied earlier from the host into the home volume, not made in the container |
| Jobs from the claude.ai connector through the tunnel | `claude` (3 s) and `codex` (10 s) in `/data/teams/<team>`, `antigravity` (15 s) with `cwd` `/work`; each wrote a file |
| Ticket URLs through the tunnel, Path `^/agents(/files/.*)?$` | `PUT` of a 2.7 MB file 201, `GET` 200 with identical content, a second use of the upload URL 404 |
| From outside | `/agents` without a key 401; `/mcp`, `/healthz`, and `/agents/other` 404; port 8766 closed |

Not verified: a fresh install at `344f96d`, a login made inside the container (`agy login --no-browser` included), a restore on the VPS, a rollback, a reboot of the host, a `wait` of the full 90 seconds through the tunnel, and these checks on x86_64.

## Unreleased: launchd reload (2026-12-17)

The launchd fix of [CHANGELOG.md](CHANGELOG.md#fixes):

| Check | Result |
| --- | --- |
| Before the fix, on a Mac | `gw-admin service install` over a running gateway: `launchctl bootstrap` exited with status 5 (`Input/output error`) and nothing listened on 8766; `launchctl bootstrap` by hand about 10 seconds later worked |
| `launchctl print` exit status on that Mac | 0 for the loaded agent, 113 for an unknown service, 112 for a user with no GUI session |
| Test harness | Package tests 122 passed. Contract suite 281 passed, 17 deselected (`live`), 0 failed, 637 s. New: `T0903-36`, which fails with status 5 on the code before the fix |

Not verified: the fixed command under a real launchd; the tests use a `launchctl` stand-in.

## Unreleased: systemd user unit (2026-12-16)

The systemd user unit fixes of [CHANGELOG.md](CHANGELOG.md#fixes), installed as in [deployment/README.md](deployment/README.md#install) by a normal user in an Ubuntu 24.04 arm64 container with systemd 255 as PID 1, linger on, and no runtime CLI (`gw-admin setup` exit 1, every runtime disabled):

| Check | Result |
| --- | --- |
| Before the fix | The first start logged `Unit state directory ... missing but matching configuration directory ... exists, assuming update from systemd 253 or older, creating compatibility symlink`, and `~/.local/state/mcp-agent-gateway` was a link to the configuration folder; `systemctl --user show network-online.target` gave `LoadState=not-found` |
| Fresh install, second `service install`, restart | `/healthz` 200 each time; the state folder stayed a real folder (`0700`) and kept a file put in it; no symlink line in the journal; `systemd-analyze --user verify` exit 0 |
| `service install` over the link | The link was replaced by an empty folder (`0700`); `config.toml` and a dummy secret file were unchanged |
| State folder deleted, then a plain restart | systemd made the link again, as the guide warns |
| Test harness | Package tests 122 passed. Contract suite 280 passed, 17 deselected (`live`), 0 failed, 629 s. New: `T0903-35`; changed: `T0903-06`; both fail on the code before the fix |

Not verified: a real Linux host, a logout or reboot (`T0903-10`), jobs of real CLIs under the unit, and a systemd version other than 255. The link repair was narrowed to the exact link text systemd wrote after the container installs; the harness run above covers the narrowed code, and the container installs were not repeated.

## Unreleased: team folders, file channel, and connectors (2026-12-16)

Three changes merged: team folders (`[workspaces]`, cases `T0203-48` to `T0203-51` and `T0903-25`) with the install folder `~/.mcp-agent-gateway`; the file channel (`upload`, `download`, `files`, the one-time ticket URLs, and `[files]`; cases `T0602-96` to `T0602-99`, `T0203-52` to `T0203-58`, and `T0903-26`); and the `connectors` key (`[runtimes] connectors` and `[runtimes.<name>] connectors`; cases `T0203-59`, `T0607-38`, `T0607-39`, `T0607-41`, `T0903-27`, and the live case `T0607-40`). Run in Docker from the project folder on the merged tree: contract suite 271 passed, 17 deselected, 0 failed, 755.9 s; package unit tests 122 passed, 0 failed (`sqlite` 21, `gateway-team-jobs` 17, `gateway-api-keys` 7, `fastmcp` 13, `claude-agent-sdk` 18, `codex-app-server` 22, `antigravity-acp` 14, `pytest` 10). `T0701-02` found every case id and the type check `T0203-41` passed. `tools/list` cases `T0602-19`, `T0602-78`, `T0602-94`, and `T0401-27` expect the three file tools, and `T0602-94` and `T0602-95` also expect `connectors` in each runtime entry. No real Claude Code, Codex, or Antigravity CLI ran: the per-runtime launch options are checked as built values, and `T0607-40` is live. The 1.0.0 counts below are unchanged.

## Unreleased: MCP service layout v3 (2026-12-16)

Ported the library's MCP service layout v3 ([CHANGELOG.md](CHANGELOG.md#breaking-changes)): team folders in `<data folder>/teams`, optional `allowed_roots`, secrets as files, the eight folder categories, systemd directory directives, macOS folders under `~/Library`, and the `local` Docker logging driver. Run in Docker (`docker compose -f tests/docker/compose.yaml ...`, behind the session's TLS proxy with `GW_EXTRA_CA_DIR` and `GW_BUILD_NETWORK=host`):

| Check | Result |
| --- | --- |
| Contract suite | 279 passed, 17 deselected (`live`), 0 failed, 819 s. New: `T0203-60`, `T0903-32` to `T0903-34`; changed: `T0903-03`, `T0903-04`, `T0903-06`, `T0903-15`, `T0903-20`. `T0203-41` (mypy strict) passed |
| Package tests | 122 passed: `sqlite` 21, `gateway-team-jobs` 17, `gateway-api-keys` 7, `fastmcp` 13, `claude-agent-sdk` 18, `codex-app-server` 22, `antigravity-acp` 14, `pytest` 10 |
| Production image | built from the root `compose.yaml` with `UID=1000 GID=1000` and a temporary `secrets/example-key` (mode `0600`) granted through a Compose override; `up -d --wait` reached `healthy`; `/healthz` 200, 421 for another `Host`, 401 for `/mcp` without a key; the port is published as `127.0.0.1:8766` only; logging driver `local`; the gateway ran as uid 1000; `catalog` showed `workspace_root` `/data/teams` beside `allowed_roots` `["/work"]`; `mcp-gateway check` printed `ok secrets /run/secrets: example-key (folder)` and no value; `/data`, `/cache`, and `/state` had mode `0700`, only the data and home volumes existed, and `/run/secrets/example-key` kept mode `0600` |

Not verified: `LoadCredential=` in a real systemd user unit, the Keychain, launchd and systemd behaviour of the new unit and agent on real hosts, `newsyslog` rotation, a team folder made in `/data/teams` by a real job (the container's CLIs were not signed in; cases `T0903-34` and `T0203-60` cover the engine path), and real CLI logins in the container.

## Unreleased: MCP service layout v2 (2026-12-16)

Renamed every install name to `mcp-agent-gateway` and applied the library's layout v2 (see [CHANGELOG.md](CHANGELOG.md#breaking-changes)). Run in Docker (`docker compose -f tests/docker/compose.yaml ...`, behind the session's TLS proxy with `GW_EXTRA_CA_DIR` and `GW_BUILD_NETWORK=host`):

| Check | Result |
| --- | --- |
| Contract suite | 275 passed, 17 deselected, 0 failed, 774 s (new: work-area refusals in `T0903-25`, fail-closed `T0401-03`, install layout `T0903-20`) |
| Package tests | 77 passed: `fastmcp` 13, `claude-agent-sdk` 18, `codex-app-server` 22, `antigravity-acp` 14, `pytest` 10 (the other packages report in the same run) |
| Production image | built from the root `compose.yaml` with `UID=1000 GID=1000`; `up -d --wait` reached `healthy`; `claude` 2.1.42, `codex-cli` 0.178.0, `agy` 1.5.31 print their versions; the gateway ran as uid 1000; `/healthz` 200 with `Host: 127.0.0.1:8766`, 421 with another `Host`, 401 for `/mcp` without a key; `docker compose port gateway 8766` printed `127.0.0.1:8766`; volumes `mcp-agent-gateway-data` and `mcp-agent-gateway-home`; the entrypoint seeded `config/config.toml` (mode 0600, owned by uid 1000); log driver `json-file` 10m x 3 |

Not verified: launchd and systemd behaviour of the renamed units on real hosts, `newsyslog` rotation, the default uid 10001 when `.env` is absent, real CLI logins in the container.

## Unreleased: Docker install (2026-12-16)

Added `listen_host` and the Docker install of a Linux VPS ([deployment/README.md](deployment/README.md#docker-install-linux-vps)); four project cases in `tests/cases/0903/README.md`: `T0903-28` (`listen_host` validation), `T0903-29` (a non-loopback bind warns and keeps the Host, Origin, and key checks), `T0903-30` (`gw-admin service` exits 2 with `GW_IN_CONTAINER=1`), and `T0903-31` (`setup` keeps `listen_host` over the image's seed file). Run in Docker from the repository root with the unchanged harness commands: contract suite 275 passed, 17 deselected, 0 failed, 768.4 s; package unit tests 122 passed, 0 failed; `T0701-02` found every case id and the type check `T0203-41` passed. An earlier full run had one failure, `T0607-28` (a timing case of the fake runtime, unrelated to this change), which passed alone and in this run.

Smoke run of the production image on x86_64 (`docker compose build`, then `up -d`; built behind the session's TLS proxy with `GW_EXTRA_CA_DIR` and `GW_BUILD_NETWORK=host`):

| Check | Result |
| --- | --- |
| Image | 2.36 GB on disk, 0.65 GB compressed; Node.js v26.15.0, `claude` 2.1.42, `codex` 0.178.0, `agy` 1.5.31 |
| Start | `ps` shows `healthy` after about 25 s; the first start wrote the seed configuration (`listen_host = "0.0.0.0"`, `allowed_roots = ["/work"]`, three runtimes disabled); a restart (`down`, `up`) kept it and the database |
| `exec gateway claude --version`, `codex --version`, `agy --version` | Print the versions above, exit 0, as uid 1000 |
| `agy login --status`, `claude auth status`, `codex login status` | Not signed in, exit 1, no keyring or DBus error |
| `gw-admin status` | Exit 0; each runtime `logged_in: false` |
| `mcp-gateway check` | Exit 0 on the seed file (runtimes skipped, one `listen_host` warning); with the runtimes enabled it exits 1 with one `fail runtime <name> ... not logged in` line each, no crash |
| `gw-admin setup` with no login | Exit 1, three `fail ... not logged in` lines; the file kept `listen_host` and `allowed_roots` |
| `curl -H 'Host: 127.0.0.1:8766' http://127.0.0.1:8766/healthz` from the host | `{"status":"ok"}`; `Host: evil.example` gets 421; `/mcp` with a key made by `gw-admin key create` answered `initialize` with 200, without a key 401 |
| Published port | `docker compose port gateway 8766` prints `127.0.0.1:8766`; a request to the VPS's own address on 8766 was refused |
| `gw-admin service install` in the container | Exit 2 with the Docker hint |
| `gw-admin connect claude-ai --url https://gw.example.com/mcp --dry-run` | Prints the connector form values |
| Clean up | `down -v`, `docker rmi mcp-agent-gateway:local` |

Not verified: a real login to any of the three CLIs (no account was used), that `agy` keeps its login under `~/.gemini/antigravity-cli/` with the `SSH_CONNECTION` placeholder after a restart, a job run by a real CLI in the container with `cap_drop: [ALL]`, arm64, and a build on a host without a TLS proxy (the default `extra-ca` folder is empty; only `docker compose config` was run with it).

## Results per position

| Position | Package in `app/packages/` | Cases passed | Tests | Live cases (`not-tested-for-real` here) |
| --- | --- | --- | --- | --- |
| 0203 background jobs and teams | `gateway-team-jobs` (`gw-jobs` 1.0.0) | 47 (`T0203-01` to `T0203-47`) | 69 | none |
| 0301 relational DB | `sqlite` (`gw-store` 1.0.0) | 22 | 22 | none |
| 0401 authentication | `gateway-api-keys` (`gw-auth` 1.0.0) | 30 | 30 | `T0401-17`, `T0401-23`; `T0401-32` has no automated test |
| 0602 agent tooling | `fastmcp` (`gw-tooling` 1.0.0) | 45 | 62 | `T0602-50`, `T0602-70`, `T0602-88` |
| 0607 agent runtime | `claude-agent-sdk`, `codex-app-server`, `antigravity-acp`, and the fake runtimes of `pytest` | 27 | 27 | `T0607-19`, `T0607-20`, `T0607-21`, `T0607-25`, `T0607-29`, `T0607-31`, `T0607-37` |
| 0701 test harness | `pytest` (`gw-testkit` 1.0.0) | 8 | 8 | none |
| 0903 package manager | uv | 19 | 31 | `T0903-09`, `T0903-10`, `T0903-19`, `T0903-21` |

The case tables are the copies in [tests/cases/](tests/cases/0203/README.md); retired case ids keep their rows and have no test.

## Counts

| Run | Command (test folder `~/Dev/mcp-agent-gateway`) | Result |
| --- | --- | --- |
| Image build | `docker compose -f tests/docker/compose.yaml build` with `GW_EXTRA_CA_DIR=$PWD/ca GW_BUILD_NETWORK=host` (the session's TLS proxy) | pass: `uv sync --locked --no-dev --no-editable` into `/opt/prod-venv` and `uv sync --locked --no-editable --group dev` into `/opt/venv`, build context = project folder only, with the rewritten `app/uv.lock` |
| Contract suite | `docker compose -f tests/docker/compose.yaml up -d --wait gateway`, `docker compose -f tests/docker/compose.yaml run --rm tests` | 249 passed, 16 deselected, 0 failed, 691.5 s (0203 69, 0301 22, 0401 30, 0602 62, 0607 27, 0701 8, 0903 31); JUnit in `out/junit.xml` of the test folder |
| Live cases | `docker compose -f tests/docker/compose.yaml run --rm tests pytest -m live -rs -q` | 16 skipped, each `not-tested-for-real` |
| Package unit tests | `docker compose -f tests/docker/compose.yaml run --rm packages` | 111 passed, 0 failed: `sqlite` 21, `gateway-team-jobs` 16, `gateway-api-keys` 7, `fastmcp` 11, `claude-agent-sdk` 15, `codex-app-server` 18, `antigravity-acp` 13, `pytest` 10 |
| Release build | `docker compose -f tests/docker/compose.yaml --profile build run --rm build` | pass: 18 files in `out/dist`, the sdist and wheel of `mcp-gateway`, `gw-jobs`, `gw-store`, `gw-auth`, `gw-tooling`, `gw-runtime-claude`, `gw-runtime-codex`, `gw-runtime-antigravity`, and `gw-testkit`, all 1.0.0 |
| Lockfile | `uv lock --check --offline` in `/project/app` of the test image | pass: 89 packages resolved; the lock equals the blueprint's lock except the 8 local package paths (`packages/<module-id>` instead of `../../../../../modules/...`). `T0903-01` passes inside the suite |
| Case tables | `docker compose -f tests/docker/compose.yaml run --rm tests pytest -q tests/contract/test_0701_harness.py`, after copying the final `tests/cases/` | 8 passed: `T0701-02` found every case id in `tests/cases/`, and `T0701-08` found no `.venv`, `out`, data, or secrets in the project folder or `app/` |

The type checks (`T0607-01` against the `AgentRuntime` Protocol, and `tests/typecheck/job_engine_check.py` for the 0203 job engine) ran inside the contract suite. The blueprint defines no linter, so no lint ran. No source file changed during the test run, so nothing was copied back.

## Acceptance criteria

| Criterion in [brief.md](brief.md) | Result |
| --- | --- |
| 1, 3 to 7, 9 | pass: every listed case passed in the contract suite |
| 2, 8, 10 to 17 | pass for every listed `real-local` and `simulated` case; the live cases are `not-tested-for-real` here, see [Inherited live results](#inherited-live-results) |
| 18 | pass: image build with `--locked`, `T0903-01`, `T0903-02`, `T0701-01`, `T0701-02`; the `suite` job of `test.yml` has not run on GitHub for 1.0.0 |
| 19 | pass: 111 package tests |
| 20 | local half pass (release build, 18 files); the GitHub half of `release.yml` runs at the first `v1.0.0` tag |

## Inherited live results

The application code is the blueprint's 1.0.0 code, so the blueprint's live runs on the user's Mac stand for this project. Details are in `stacks/07-ai-apps/0705-mcp-agent-gateway-py/blueprints/bp-01-default/test-report.md` of the library repository ([blueprint report](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/blueprints/bp-01-default/test-report.md)):

- Live run 7 (2026-12-14): setup, service, team, peer, `stop`, and `reply` cases passed for Claude and Antigravity; Codex failed at start (F1), fixed in Docker.
- Live run 8 (2026-12-15): the Codex cases after the F1 fix, and peers across runtimes (`T0607-31`).
- Live run 9 (2026-12-15): `T0607-37` (runtime management: `gw-admin runtimes check` and `update`, the `runtimes` tool, `agy login --status` under launchd) passed with a manual workaround for F8 (migration `0001` edited after release).
- Live run 9b (2026-12-15): the F8 fix (migration `0002-runtime-checks.sql`) upgraded the run 9 install with `--reinstall-package` for all 8 local packages; every step passed.

## Live run on Linux VPS, 2026-12-15

Environment: Ubuntu 26.04.1 LTS aarch64, systemd 259, claude 2.1.347, codex 0.177.4, agy 1.5.31, uv 0.13.15, cloudflared 2026.12.0 (apt). The gateway ran 1.0.0 at commit `ebdc5e8`, then `7f29719`, as a systemd user service behind a remotely-managed Cloudflare Tunnel. The session that operated the VPS reported these results. No case ran in full, so none counts as passed.

| Case | Result | Done | Not done |
| --- | --- | --- | --- |
| `T0401-17` | partial | A claude.ai custom connector with the gateway key listed tools and answered calls through a public HTTPS URL | Revoking the key; `catalog` |
| `T0401-32` | partial | The connector worked and a `claude` job ran | A key made by `gw-admin connect claude-ai`; a second connect |
| `T0602-50` | partial | claude.ai with a `simple` key; jobs collected with `wait`. The client first showed 7 tools because `antigravity` was disabled (see the `agy` finding) | Seeing the 8-tool list after the fix; a `full` key; the Claude Code and Codex clients |
| `T0607-31` | partial | A `claude` job started an `antigravity` peer in the same team and got the right answer | The other two directions |
| `T0903-10` | partial | Linger on, user unit enabled and running | Reboot; logout; a stop during a job |

- **Setup:** `gw-admin setup` passed for all three CLIs. `claude` and `codex` jobs passed under the systemd user service.
- **Upgrade:** `ebdc5e8` to `7f29719` (pull, `uv sync` with `--reinstall-package`, `mcp-gateway check`, restart) worked, and the key stayed valid. Rollback was not tested.
- **`agy` login under a service:** the `runtimes` tool reported `antigravity` as not logged in and disabled it, though `agy` worked over SSH. `agy login --status` and `agy models` fail when `SSH_CLIENT` and `SSH_CONNECTION` are unset, also under `systemd-run --user`; unsetting `DBUS_SESSION_BUS_ADDRESS` changes nothing. With the drop-in of [deployment/README.md](deployment/README.md#antigravity-signed-in-over-ssh-linux), an `antigravity` job passed. `gw-admin setup` and `mcp-gateway check` over SSH do not show the problem.
- **Tunnel:** `Authorization` passed unchanged, and a request without a key got the gateway's own 401. One `wait` of about a minute returned with an SSE comment every 15 seconds; the full 110 seconds was not tested.

## Earlier versions

The 0.5.0 report (212 passed, 17 deselected; 73 package tests) and the 0.4.0 report are in the Git history of this file. [CHANGELOG.md](CHANGELOG.md) lists what 1.0.0 changed.

## Open items

1. Gate 3 (owner approval of the preview in `project.yaml` and this report) has not happened.
2. Release `v1.0.0` waits for the owner to push the tag (see [deployment/README.md](deployment/README.md#release)); the `test` workflow ran on GitHub for commit `339c353`: 111 package tests and 249 contract tests passed (16 `live` deselected), and only the JUnit upload failed because the report file had mode `0600`; the workflow now makes `out/` readable before the upload. The `release` workflow has not run.
3. Live runs of this project's own checkout on the user's Mac: jobs of all three CLIs ran by hand on 2026-12-16 ([native and Docker installs](#unreleased-native-and-docker-installs-on-a-mac-2026-12-16)), but no `live` case of the suite ran in full. Every live case in [Results per position](#results-per-position) is `not-tested-for-real` here.
4. `T0401-32` (claude.ai connector through a front proxy the host provides) has no automated test and ran live only in part. `T0401-17`, `T0602-50`, `T0607-31`, and `T0903-10` are partial too; [Live run on Linux VPS](#live-run-on-linux-vps-2026-12-15) lists what is left.
5. Rollback from 1.0.0 to an earlier 1.0.x after a migration has not been tested; see [deployment/README.md](deployment/README.md#upgrade-and-rollback).
6. The vendored package `README.md` files keep links into the library repository that do not resolve in the standalone repository, as in 0.5.0.
7. The unverified points and gaps of the blueprint report (its sections "Gaps and deviations" and "Unverified points") still apply.

## Rerun

Test folder: `~/Dev/mcp-agent-gateway` (outside the library repository). Copy this project folder there, then run from that folder:

```bash
mkdir -p out && chmod 777 out
docker compose -f tests/docker/compose.yaml build                 # behind a TLS proxy: GW_BUILD_NETWORK=host GW_EXTRA_CA_DIR=<folder with the proxy *.crt>
docker compose -f tests/docker/compose.yaml run --rm packages
docker compose -f tests/docker/compose.yaml up -d --wait gateway
docker compose -f tests/docker/compose.yaml run --rm tests
docker compose -f tests/docker/compose.yaml run --rm tests pytest -m live -rs
docker compose -f tests/docker/compose.yaml --profile build run --rm build
docker compose -f tests/docker/compose.yaml down -v
```

Live cases need the CLI logins of a real host, so they are the one exception to running tests in Docker. On the user's computer, run `uv sync --locked --no-editable --group dev` in `app/`, then from the project root `LIVE_RUNTIME=<claude|codex|antigravity> app/.venv/bin/pytest -m live -rs`.
