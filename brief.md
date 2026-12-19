# Brief: mcp-agent-gateway

The real app this project builds: one person's MCP gateway that lets each session of their MCP client open a team and assign background jobs to the `claude`, `codex`, `agy`, and `opencode` CLIs of one host, whose workers call each other as peers through the gateway. It copies blueprint `0705-mcp-agent-gateway-py@1.0.0/bp-01-default` of the library repository `phamviet86/viets-programming`. Stack 1.0.0 rebuilt the gateway in place (stack ADRs 0019 to 0024; plan sign-off 2026-12-14). This file states the app and its acceptance criteria. [architecture.md](architecture.md) says what the project changes from the blueprint, and [test-report.md](test-report.md) holds the results.

## Goal

Let one person use the `claude`, `codex`, `agy`, and `opencode` CLIs on one host as workers of their own MCP client, so each part of a task goes to the vendor that does it best, and follow, steer, and collect that work.

- The gateway only connects, assigns, follows up, and lets workers call each other as peers.
- The gateway does not touch Git, files between hosts, CI, or each CLI's own sandbox settings.
- Per runtime, the gateway starts the CLI in the CLI's own unattended mode (`approvals = "auto"`, the default) or leaves approvals to the CLI's configuration (`approvals = "cli"`).
- The gateway checks each runtime CLI against its contract before the first job on a new CLI version, and the operator updates the CLIs with one command.

## Usage model

- One API key is one client. One session of that client, such as one Claude Code conversation, is one team, labelled `<client>.<team>`, such as `1.2`. One runtime CLI session is one worker; its jobs are labelled `<team>/<job>`, such as `1.2/3`.
- The client is the team leader. Its first call to a runtime tool opens a team; it passes `team` in every later call of the session.
- Every job runs in the background. The client waits with `wait` (up to 90 seconds per call) or MCP tasks, or keeps working and calls `status` later.
- Two levels:
  - Level 1: every job of a team, whether the client or a worker started it.
  - Level 2: a CLI's own native subagents (Claude `Agent`, Codex `collaboration.spawn_agent`, Antigravity `invoke_subagent`), which stay inside their job; the gateway neither counts nor manages them.
- A worker starts a peer job of another runtime in the same team through the gateway, with its job's capability token. The peer runs at level 1, directly under the gateway, in the worker's `cwd` or a folder inside it. Team limits cap peer starts and concurrent jobs.
- Each CLI runs with the sandbox and network settings of its own configuration on the host. Approvals follow the runtime's `approvals` key:
  - `auto`, the default (stack ADR 0013): the gateway starts the CLI in its own unattended mode and sets no limit on the worker. Workers start in `cwd` and write and run commands anywhere the task needs. Only the user's own CLI deny rules stop an action.
  - `cli`: the CLI's configuration decides. When a CLI asks for approval at run time, the job ends `needs_input` with a question naming the action, and the client answers with `reply`.
- The gateway listens on `127.0.0.1` only. Exposing it to other machines or to the claude.ai connector is the host's job: a tunnel or reverse proxy the host adds, outside this project.
- The install follows the MCP service layout v3: every name is `mcp-agent-gateway` (folders `~/.mcp-agent-gateway`, `~/.config/mcp-agent-gateway/` with `secrets/`, `~/.local/share/mcp-agent-gateway/` with the team folders in `teams/`, `~/.local/state/mcp-agent-gateway/`, `~/.cache/mcp-agent-gateway/`; macOS under `~/Library`; service, Compose project and volumes, client entry, key variable `MCP_AGENT_GATEWAY_API_KEY`), port 8766. Config is what the operator edits (`gw-admin setup` seeds `config.toml`); secrets are files, never environment values; what only the gateway writes, such as the hashed keys, the database, and the team folders, is data. Both installs use port 8766 by default: run one per host, or give the native install another `port`.

## Users

- The owner, through Claude Code and Codex on the gateway host (`http://127.0.0.1:8766/mcp`), connected with `gw-admin connect`.
- The owner, through Antigravity, VS Code, or another MCP client on the gateway host, registered by hand with a key from `gw-admin key create`.
- The owner, through claude.ai web, mobile, Claude Desktop, and clients on other machines, only when the host adds a front proxy (`gw-admin connect claude-ai --url <https URL>`).
- Workers that start peers of another runtime in their team through the same gateway.

## Features

| Feature | Tools or commands |
| --- | --- |
| Assign work to a runtime in a chosen folder, in a team per client session | Runtime tools `claude`, `codex`, `antigravity`, `opencode` (one per enabled runtime) |
| Wait for, follow, and collect work | `wait`, `status` |
| Control running work and answer questions | `stop`, `reply` |
| See each runtime's version, login, contract state, models, and available usage meters | `runtimes` (client keys only) |
| Let workers start peers of another runtime in their team, within team limits | The worker tools from the MCP server `mcp-agent-gateway-team`; worker instructions |
| Use the 12 tools of earlier versions | `--tools full` keys: `assign`, `steer`, `interrupt`, `list`, `result`, `transcript`, `archive`, `unarchive`, `delete`, `prune`, `catalog`, `peers` |
| Choose approvals per runtime | `approvals = "auto"` (default) or `"cli"` in each `[runtimes.<name>]` table |
| Set up the host and the service | `gw-admin setup --root <folder>`, `gw-admin service install`, `service uninstall` |
| Connect Claude Code, Codex, and the claude.ai connector | `gw-admin connect claude-code`, `connect codex`, `connect claude-ai --url <https URL>` |
| Manage the runtime CLIs | `gw-admin runtimes check`, `gw-admin runtimes update`; the automatic contract check before the first job on a new CLI version; `[runtimes].daily_check` |
| Tell a local Codex lead that its job ended | `codex queue` after `done`, `needs_input`, or `failed`; `notify_codex` |
| Operate the gateway on its host | `mcp-gateway check`, `gw-admin key`, `pause`, `resume`, `status`, `principal` |
| Build, test, and release from this folder alone | `docker compose` test harness (`tests/docker/`), GitHub Actions `test.yml` and `release.yml` |

## Acceptance criteria

Each criterion lists the test ids that check it. The `T` ids are rows of the copied contract-test tables in [tests/cases/](tests/cases/), each with one test in [tests/contract/](tests/contract/). A case marked `live` needs the user's own CLI logins or Mac and is not-tested-for-real in Docker.

1. Every request without a valid key, with a bad `Host`, or with a bad `Origin` is refused with 401, 421, or 403; the listener binds only to `127.0.0.1`. Covered by the 0401 and 0602 request-check cases in [tests/cases/0401/README.md](tests/cases/0401/README.md) and [tests/cases/0602/README.md](tests/cases/0602/README.md).
2. With four enabled runtimes and files enabled, a simple client gets 12 tools and a full client gets 15. Workers get eight simple tools, excluding `runtimes` and the file tools. Disabled runtime tools stay hidden. Covered by `T0602-78`, `T0602-94`, `T0602-95`, `T0602-100`, `T0602-101`, and live cases `T0602-50` (real clients) and `T0602-88` (background jobs from Claude Code).
3. The first runtime-tool call of a session opens a team and returns a receipt with `label` and `team` within 25 seconds; `wait` and `status` return the job record once the runtime finishes; a team's job numbers are never reused. Covered by the 0203 cases `T0203-01` to `T0203-42`.
4. A follow-up with `reply` or `session` continues the runtime's own conversation; `reply` steers a running job when the runtime can steer. Covered by the 0203 reply cases and `T0607-04`.
5. `stop` and `interrupt` leave no process of the job's process group alive. Covered by `T0607-06`, `T0607-07`, `T0607-16`, and the 0203 stop cases.
6. A `cwd` outside the allowed roots is refused with `cwd_not_allowed`; a peer's `cwd` defaults to, and must lie inside, its starter's. Covered by the 0203 cwd cases.
7. Team limits hold: 12 peer jobs per team per hour, 8 queued plus running jobs per team, a 1-hour job timeout, and a 2-hour chain budget. Covered by the 0203 team-limit cases.
8. A worker starts a peer of another runtime in its team through the gateway, reads it with `wait` or `status`, and stops only the peers it started; a peer records `started_by`. Covered by the 0203 peer cases, `T0401-33`, and live case `T0607-31` (passed in the blueprint's live run 8).
9. `gw-admin pause` stops every running job and refuses write tools until `resume`. Covered by the 0203 kill-switch cases.
10. The service restarts after a crash and marks unfinished jobs `failed`, keeping their sessions. Covered by the 0301 restart cases and `T0903-06` and `T0903-08`; the restart by launchd or systemd on a real host is `T0903-09` and `T0903-10` (live).
11. The gateway forces no sandbox or network setting on a CLI. Under `approvals = "cli"`, a permission request ends the job `needs_input` with a question that names the action. Under `approvals = "auto"`, each allowed request is recorded as a `permission` event and audit row with `allow`. Covered by `T0607-23`, `T0607-24`, `T0607-26`, `T0903-11`, `T0903-12`, and live case `T0607-25`.
12. On a runtime with the `background` capability, a job stays `running` until its worker's background work ends; `interrupt` stops that work first. Covered by `T0607-26` to `T0607-28` and live case `T0607-29`.
13. A top-level job from an interactive Codex session over `127.0.0.1` gets one `codex queue` message in that thread when it ends `done`, `needs_input`, or `failed`, and none in the other cases. Covered by the 0602 completion-message cases, `T0903-13`, and live case `T0602-70`.
14. `gw-admin setup --root <folder>` finds each CLI, checks its login, runs the contract check, writes `config.toml` with mode `0600` in the configuration folder, and records each check. Covered by `T0903-14`, `T0903-15`, and live case `T0903-19`.
15. `gw-admin service install` writes and loads the launchd agent `local.mcp-agent-gateway` or the systemd user unit `mcp-agent-gateway.service` and waits for `/healthz`. Covered by the 0903 service cases, `T0903-20` (the install layout), and live cases `T0903-09`, `T0903-10`, and `T0903-21`.
16. `gw-admin connect claude-code` and `connect codex` create a key and add the server `mcp-agent-gateway` with the client's own add command; the key never appears on a command line, standard output, standard error, or a log; a failed client command revokes the key; `--dry-run` changes nothing; connecting the same client and server name again revokes the earlier key; `connect claude-code` refuses to run inside a Claude Code session; `connect claude-ai` refuses an `http`, `127.0.0.1`, or `localhost` URL; `gw-admin register` exits 2 and names `connect`. Covered by `T0401-19` to `T0401-25` and `T0401-27` to `T0401-30` (`T0401-23` live), and `T0401-32` (live, with a front proxy the host provides).
17. Before the first job on a new CLI version, the gateway runs the runtime's contract check once and refuses its jobs while the check fails; `gw-admin runtimes check` and `gw-admin runtimes update` check and update the CLIs, drain running jobs first, and refuse to run as root; the `runtimes` tool shows each runtime's contract state. Covered by `T0203-43` to `T0203-47`, `T0301-21` to `T0301-23`, `T0607-34` to `T0607-36`, `T0903-22` to `T0903-24`, and live case `T0607-37` (passed in the blueprint's live run 9).
18. The project builds and tests from its own folder with nothing outside it: `docker compose -f tests/docker/compose.yaml build` from the project root runs `uv sync --locked` for the production and the dev environment, and every `real-local` and `simulated` case has exactly one passing test. Covered by `T0903-01`, `T0903-02`, `T0701-01`, `T0701-02`, and the `suite` job of `.github/workflows/test.yml`.
19. Each vendored package under `app/packages/` passes its own unit tests. Covered by `docker compose -f tests/docker/compose.yaml run --rm packages` and the `packages` step of `.github/workflows/test.yml`.
20. A pushed tag `v<version>` builds the sdist and wheel of `mcp-gateway` and of each vendored package and attaches them to the GitHub release of that tag. Covered by `.github/workflows/release.yml`; the GitHub half runs at the first tag.
21. A client with no shared disk (web, mobile, desktop, or CLI on another host) sends input files to a team's current folder and fetches the workers' outputs with the tools `upload`, `download`, and `files`: small files inline as base64, large files through one-time URLs `<endpoint>/files/<token>` (HTTP `PUT` and `GET`, and a browser upload page). A ticket works once and expires; paths stay inside the folder; `[files]` sets the limits. Covered by `T0602-96` to `T0602-99`, `T0203-52` to `T0203-58`, and `T0903-26`.

## Out of scope

- Git operations, file transfer between hosts other than the file channel below, CI for the user's own repositories, and worktrees.
- A stdio face, OAuth, and a gateway in a container on the real host (the CLIs' logins stay native).
- A tunnel, reverse proxy, or firewall rule: exposing the gateway beyond the host is the host's job.
- Publishing the packages to PyPI.
