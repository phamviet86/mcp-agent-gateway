# Brief: mcp-agent-gateway

The real app this project builds: one person's MCP gateway that lets their MCP client assign, steer, and collect coding jobs on the `claude`, `codex`, and `agy` CLIs of one host. It copies blueprint `0705-mcp-agent-gateway-py@0.5.0/bp-01-default` of the library repository `phamviet86/viets-programming`, whose brief the user approved at gate 1 on 2026-12-13 and amended with decisions 11 to 17 on 2026-12-13 and 2026-12-14. This file states the app and its acceptance criteria. [architecture.md](architecture.md) says what the project changes from the blueprint, and [test-report.md](test-report.md) holds the results.

## Goal

Let one person use the `claude`, `codex`, and `agy` CLIs on one host as sub-agents of their own MCP client, so each part of a task goes to the vendor that does it best, and steer and collect that work.

- The gateway only connects, assigns, follows up, and delegates.
- The gateway does not touch Git, files between hosts, CI, or each CLI's own sandbox settings.
- Per runtime, the gateway starts the CLI in the CLI's own unattended mode (`approvals = "auto"`, the default) or leaves approvals to the CLI's configuration (`approvals = "cli"`).

## Usage model

- A client connects to the gateway with the same 12 tools whether the gateway runs on the same machine or on a VPS. Supported clients: Claude Desktop, Claude Code, Codex, the claude.ai account connector, and any MCP client that sends a custom header. The client treats the runtime CLIs as its sub-agents, for example Claude hands a part to Codex.
- Level 1 is a job the client assigns. A level-1 worker may split its work for level-2 workers in two ways:
  - The same runtime: the runtime's native subagents (Claude `Agent`, Codex `collaboration.spawn_agent`, Antigravity `invoke_subagent`), which the gateway neither counts nor manages.
  - Another runtime: `assign` through the gateway with the job's capability token.
- Level 2 cannot delegate further: a job at depth 2 gets no token. Level-2 workers work in the level-1 `cwd` or a folder inside it.
- Level 2 matters for remote use: the client cannot see the VPS folder, so a level-1 worker on the VPS leads the level-2 workers in that folder, integrates their work, runs the checks there, and returns one result. On the same host, the client can instead assign several level-1 jobs itself.
- Each CLI runs with the sandbox and network settings of its own configuration on the host. Approvals follow the runtime's `approvals` key in the gateway configuration:
  - `auto`, the default (decisions 13 and 14, ADR 0013): the gateway starts the CLI in its own unattended mode and sets no limit on the worker. Workers start in `cwd` and write and run commands anywhere the task needs. Only the user's own CLI deny rules stop an action.
  - `cli`: the CLI's configuration decides. When a CLI asks for approval at run time, the job ends `needs_input` with a question naming the action, and the client answers with a follow-up `assign`.

## Users

- The owner, through Claude Code, Codex, Antigravity, or VS Code on the gateway host (`http://127.0.0.1:<port>/mcp`) or on another machine (`https://<domain>/mcp`).
- The owner, through claude.ai web, mobile, and Claude Desktop with the account connector (VPS deployment only).
- Level-1 workers that lead level-2 workers of another runtime through the same gateway.

## Features

| Feature | Tools or commands |
| --- | --- |
| Assign work to a runtime in a chosen folder | `assign` |
| Follow and collect work | `result`, `transcript`, `list`, `catalog`, `peers` |
| Control running work | `steer`, `interrupt` |
| Keep sessions tidy | `archive`, `unarchive`, `delete`, `prune` |
| Lead level-2 workers of another runtime within limits | `assign` with a capability token, `result`; worker instructions |
| Choose approvals per runtime | `approvals = "auto"` (default) or `"cli"` in each `[runtimes.<name>]` table |
| Register Claude Code and Codex on the gateway host | `gw-admin register claude`, `gw-admin register codex` |
| Tell a local Codex lead that its job ended | `codex queue` after `done`, `needs_input`, or `failed`; `notify_codex` |
| Operate the gateway on its host | `mcp-gateway check`, `gw-admin key`, `pause`, `resume`, `status`, `principal` |
| Install and expose the gateway | `uv sync --locked`, launchd or systemd, Cloudflare Tunnel on a VPS ([deployment/README.md](deployment/README.md)) |
| Build, test, and release from this folder alone | `docker compose` test harness, GitHub Actions `test.yml` and `release.yml` |

## Acceptance criteria

Each criterion lists the test ids that check it. The `T` ids are rows of the copied contract-test tables in [tests/cases/](tests/cases/), each with one test in [tests/contract/](tests/contract/).

1. Every request without a valid key, with a bad `Host`, or with a bad `Origin` is refused with 401, 421, or 403. Covered by `T0401-03`, `T0401-04`, `T0602-22`, `T0602-23`, `T0602-24`, and `T0805-01`.
2. `assign` returns a receipt within 25 seconds; `result` returns the answer once the runtime finishes. Covered by `T0602-01`, `T0602-12`, `T0602-31`, and `T0602-32`.
3. A follow-up `assign` on the same session continues the runtime's own conversation. Covered by `T0602-02`, `T0607-04`, and `T0602-42`.
4. `interrupt` leaves no process of the job's process group alive. Covered by `T0602-09`, `T0602-10`, `T0607-06`, `T0607-07`, and `T0607-16`.
5. A `cwd` outside the allowed roots is refused with `cwd_not_allowed`, and a child's `cwd` defaults to its parent's. Covered by `T0602-04`, `T0602-43`, and `T0602-51`.
6. Delegation stops at depth 2, fan-out 4, and 8 concurrent jobs per root. Covered by `T0602-44`, `T0602-52`, `T0602-45`, and `T0602-46`.
7. `gw-admin pause` stops every running job and refuses write tools until `resume`. Covered by `T0602-55` and `T0602-56`.
8. The service restarts after a crash and marks unfinished jobs `failed`, keeping their sessions. Covered by `T0301-10`, `T0602-42`, `T0903-06`, and `T0903-08`; the restart by launchd or systemd on a real host is `T0903-09` and `T0903-10` (not-tested-for-real).
9. The gateway forces no sandbox or network setting on a CLI. Under `approvals = "cli"`, a permission request a CLI sends ends the job `needs_input` with a question that names the action, and a follow-up `assign` continues the session. Covered by `T0607-23` and `T0602-58`.
10. A level-1 worker leads level-2 workers: it splits the work, gives same-runtime parts to native subagents (in the background where the runtime has the `background` capability, else in the foreground) and other-runtime parts to `assign`, collects each child with `result` in the same folder, runs the checks there, and returns one answer; a level-2 worker has no gateway tools. Covered by `T0602-43` to `T0602-54` (`T0602-50`, the real-client check, is not-tested-for-real) and the live cases `X1` to `X5` of the blueprint's live run 2.
11. Under `approvals = "auto"`, a worker writes a file and runs a command in its `cwd`, and writes outside `cwd` when the task needs it, without a question; the worker instructions set no folder limit; each allowed request is recorded as a `permission` event and audit row with `allow`, and `catalog`, `mcp-gateway check`, and `gw-admin status` show each runtime's mode. Covered by `T0607-24`, `T0607-26`, `T0602-59`, `T0602-60`, `T0903-11`, `T0903-12`, and live case `T0607-25` of the blueprint's live run 4.
12. On a runtime with the `background` capability, a job whose worker starts background work stays `running` until that work ends and returns the answer given after it; `interrupt` stops the background work before the session's next job starts. Runtimes without the capability keep the foreground rule in their worker instructions. Covered by `T0607-26` to `T0607-28`, `T0602-62`, `T0602-63`, and live case `T0607-29` (not run).
13. A top-level `assign` from an interactive Codex session (a `user` or `queue` turn) over `127.0.0.1` gets one `codex queue` message in that thread when the job is `done`, `needs_input`, or `failed`; no message for `codex exec`, other clients, the tunnel, child jobs, `interrupted`, or `notify_codex = false`; a failed message is a transcript event and leaves the job unchanged. Covered by `T0602-64` to `T0602-69`, `T0602-71`, `T0903-13`, and live case `T0602-70` (failed in live run 6, fixed, not re-run).
14. `gw-admin register claude` and `gw-admin register codex` create a key and add the gateway to the client with its own add command; the key never appears on a command line, standard output, standard error, or a log; a failed client command revokes the key; `--dry-run` changes nothing; registering the same client and server name again revokes the earlier key once the client accepts the new one; `register claude` stops on an existing Claude Code entry unless `--replace` is given and refuses to run inside a Claude Code session. Covered by `T0401-19` to `T0401-22`, `T0401-24`, `T0401-25`, and live case `T0401-23` (partly run in live run 6).
15. The project builds and tests from its own folder with nothing outside it: `docker compose build` from the project root runs `uv sync --locked` for the production and the dev environment, and every `real-local` and `simulated` case has exactly one passing test. Covered by `T0903-01`, `T0903-02`, `T0701-01`, `T0701-02`, and the `suite` job of `.github/workflows/test.yml`.
16. Each vendored package under `app/packages/` passes its own unit tests. Covered by `docker compose run --rm packages` and the `packages` step of `.github/workflows/test.yml`.
17. A pushed tag `v<version>` builds the sdist and wheel of `mcp-gateway` and of each vendored package and attaches them to the GitHub release of that tag. Covered by `.github/workflows/release.yml`; the local half (`docker compose --profile build run --rm build`) is in [test-report.md](test-report.md), the GitHub half runs at the first tag.

## Out of scope

- Git operations, file transfer between hosts, CI for the user's own repositories, and worktrees.
- A stdio face, OAuth, and a gateway in a container on the real host (the CLIs' logins stay native).
- Publishing the packages to PyPI.
