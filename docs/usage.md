# Use the gateway

Hand coding jobs from your MCP client (Claude Code, Codex, or another client) to the `claude`, `codex`, `agy`, and `opencode` CLIs on the gateway host, follow them, and collect their answers. This page assumes the gateway runs and your client is connected as `mcp-agent-gateway` ([README.md](../README.md#quick-start)). Exact parameters are in [tools.md](tools.md).

## Contents

- [Teams, workers, and labels](#teams-workers-and-labels)
- [Team folders](#team-folders)
- [Send and fetch files](#send-and-fetch-files)
- [The core loop](#the-core-loop)
- [Example prompts](#example-prompts)
- [Job states](#job-states)
- [Answer a job that needs input](#answer-a-job-that-needs-input)
- [Peers](#peers)
- [Background work](#background-work)
- [Codex completion messages](#codex-completion-messages)
- [Runtime versions and contract checks](#runtime-versions-and-contract-checks)
- [The full tool set](#the-full-tool-set)
- [Stop everything](#stop-everything)

## Teams, workers, and labels

- Each API key is one client, with a number. `gw-admin connect` gives each client its own key.
- Each conversation of that client is one team, labelled `<client>.<team>`, such as `1.2`. The first runtime-tool call of a conversation opens the team; pass `team` in every later call so the jobs stay together.
- Each runtime CLI session is one worker; its jobs are labelled `<team>/<job>`, such as `1.2/3`. Job numbers are never reused within a team.
- The client is the team leader: it assigns work, and its workers may start peers of another runtime in the same team.
- The simple tools see only your own teams. A second conversation does not see the first one's jobs unless it names `team`.

## Team folders

Each team gets a shared folder, `<workspaces root>/<team label>`. The team folders are data: the root defaults to `<data folder>/teams`, such as `~/.local/share/mcp-agent-gateway/teams/1.3` on Linux, `~/Library/Application Support/mcp-agent-gateway/data/teams/1.3` on macOS, and `/data/teams/1.3` in Docker. Only an explicit `[workspaces].root` moves them, not `allowed_roots`; [configuration.md](configuration.md#workspaces-table) sets it. With no `allowed_roots`, every session works in its team folder.

- Call a runtime tool without `cwd`: the new session works in its team's folder, and the receipt's `cwd` names it. Every worker of the team that starts without `cwd` uses the same folder, so one worker reads what another wrote.
- Name the files you want by relative path in the task; ask the worker to name its outputs the same way in its final answer.
- Pass `cwd` to work in a project folder instead, for example when the client and the gateway share a host and the workers must edit that project. The team keeps working there: a later new session of the same team (`team` set) without `cwd` works in the folder of the team's newest session that you opened. Name another `cwd` to move the team to another project, or name its team folder (the receipt `cwd` of its first session, such as `<data folder>/teams/1.4`) to move it back; the gateway makes that folder again if the cleanup deleted it. Follow-ups (`session`) always stay in their session's folder.
- The cleanup deletes only team folders under the workspaces root. It never deletes a project folder you named, or anything outside the root.
- The gateway deletes a team folder, with every file in it, `idle_days` (default 7) after the team's last job, and archives its sessions. That deletes data: copy outputs you keep out of the folder before then, raise `[workspaces].idle_days`, or set it to `0` to keep every folder. Keep your own files out of team folders.

To clean up by hand on the gateway host, run `gw-admin teams clean`. It keeps a folder whose team has a queued or running job.

```bash
~/.mcp-agent-gateway/.venv/bin/gw-admin teams clean --dry-run
```

| Option | Effect |
| --- | --- |
| `--team <label>` | Only that team's folder; exit 3 when it has none |
| `--idle-days <n>` | Use `n` in place of `[workspaces].idle_days` for this run |
| `--force` | Remove the folder whatever its idle time |
| `--dry-run` | Report what would be removed, and remove nothing |
| `--json` | Machine-readable output |

Exit 2 means the team folders are off or the label is not a team label.

## Send and fetch files

A client on the web, a phone, or another host has no shared disk with the gateway, and MCP has no usable file transfer yet. The file tools `upload`, `download`, and `files` ([tools.md](tools.md#file-tools)) put files into a team's current folder, where its workers read them, and fetch what they wrote. The current folder is the one a new session of the team would work in: the project folder the team's newest session was opened in, else the team folder. Check it with `files`, whose result names `folder`.

Send an input file:

1. Open the team first (the file tools need its label): start one job, or reuse a team you have.
2. A small file (up to `[files].inline_max_kb`, 256 KB by default): ask the client to call `upload` with `team`, `path`, and the file as base64 in `content`. The result has `path`, `size`, and `digest`.
3. A large file: call `upload` without `content`. The result is a ticket. A program uses `PUT` on its `url`, for example `curl --upload-file report.pdf "<url>"`. In a browser or on a phone, open `form_url`, choose the file, and press Upload; the page works once.
4. Tell the worker the relative path in the next task, for example "summarize `in/report.pdf` and write the summary to `out/summary.md`".

Fetch an output:

1. Call `files` to see what the worker wrote, with `path` for a subfolder.
2. Call `download` with `team` and `path`. For a small file add `inline: true` to get `content` (base64) at once. Otherwise the result has a `url` and an `expiresAt`: fetch it with an HTTP `GET` before it expires (`curl -OJ "<url>"`, or open it in a browser).

Rules to know:

- A ticket URL works once and expires after `[files].ticket_ttl_s` seconds (300 by default). If a transfer fails, call the tool again for a new ticket.
- The URL is the credential: it needs no API key, so send it only to the program or person that does the transfer, and never post it in a shared place.
- `upload` refuses to replace a file unless you pass `overwrite: true`, and creates missing subfolders.
- A path is relative to the folder, with no `..`; a symlink that leaves the folder is refused.
- A browser page that calls a ticket URL from another origin must be listed in `allowed_origins`; the gateway's own upload page needs nothing. A client reaches the URL only if the tunnel or proxy in front of the gateway forwards `/files/` (under `/mcp` or `public_path`) without requiring a key.
- Over loopback the URL is `http://127.0.0.1:<port>/mcp/files/<token>`; through the public host it is `https://<public_hostname>/mcp/files/<token>` (or `public_path`).
- The cleanup of an idle team folder deletes uploaded files with it ([Team folders](#team-folders)).

## The core loop

1. Check what is available: call `runtimes`. Expect each runtime with `disabled: false`, `contract_state: "ok"`, its models and efforts, its `approvals` mode, and `connectors` (`off` by default: workers get none of the CLI account's MCP servers or connectors; see [Connectors](configuration.md#connectors)).
2. Start a job: call the runtime tool (`claude`, `codex`, `antigravity`, or `opencode`) with `task`, a session `name`, and either no `cwd` (the team folder) or an absolute `cwd` under `allowed_roots`. Add `model` or `effort` to choose; otherwise the runtime's defaults apply. Expect a receipt with `state: "queued"`, a `label`, and a `team` at once.
3. Wait or work on: call `wait` with the job ids or the `team` to block for up to 90 seconds per call, or keep working and call `status` with the `job` or `team` later.
4. Read the answer: the job record's `answer` holds the worker's final message once `state` is `done`.
5. Continue or correct: call `reply` with the `job` or `session` and new text. While the job runs on `claude`, `codex`, or an OpenCode agent accepting steering, the text steers the running turn; otherwise it starts a follow-up in the same conversation.
6. Stop: call `stop` with a `job`, or with the `team` to stop every queued and running job of the team.

End state: `wait` or `status` shows `state: "done"` and the worker's final message in `answer`.

## Example prompts

Give these to Claude Code or Codex once the gateway is connected as `mcp-agent-gateway`.

```text
Call the mcp-agent-gateway runtimes tool. Tell me which runtimes are ready and which models each offers.
Compare percent_left and resets_at for each usage window. Treat a missing meter as unknown.
```

For OpenCode, use a listed `provider/model` ID or omit `model` for the configured default. Omit `effort` when the model lists no efforts. A session discovers any variants after model selection. Choose one in a new session. Use `reply` to continue a job with its original model.

```text
Ask the opencode worker to inspect the tests in the team folder and summarize the missing cases.
Use session name test-review. Wait for the result.
```

```text
Use mcp-agent-gateway: ask codex, session name fix-login, cwd /home/me/code/app:
"Find why the login test fails, fix it, and run the test suite." Wait for it and report the answer.
```

```text
In /home/me/code/app, in one mcp-agent-gateway team: claude writes the docs in docs/, codex writes the
tests in tests/. Wait for the whole team and summarize both answers.
```

```text
Show the mcp-agent-gateway status of my team. If a job needs input, show me its questions.
```

```text
Reply to mcp-agent-gateway session fix-login: "Keep the public API unchanged."
```

```text
Stop every job of my mcp-agent-gateway team.
```

Replace `/home/me/code/app` with a folder under your `allowed_roots`.

## Job states

| State | Meaning | What to do |
| --- | --- | --- |
| `queued` | Accepted; waiting for its session's running job, a free slot (`limits.max_running`, default 4), or a contract check of its runtime | `wait` or `status` |
| `running` | The CLI holds the turn, or its background tasks still run; `latest_message` and `seconds_since_last_event` show progress | `wait`; `reply` to correct it, `stop` to end it |
| `done` | The turn ended with an answer | Read `answer` |
| `needs_input` | The answer ends with questions; `questions` lists them | Answer as the next section says |
| `failed` | The runtime or the gateway reported an error; `error.code` says which (`runtime_failed`, `runtime_unavailable`, `runtime_auth`, `gateway_restart`, `contract_failed`) | Read `error.message`; fix the cause; `reply` to continue |
| `interrupted` | Stopped by `stop`, `interrupt`, task cancel, `gw-admin pause`, or the deadline (`error.code` is `interrupted` or `timeout`) | `reply` to continue |

`done`, `needs_input`, `failed`, and `interrupted` are final for that job. The session stays and takes follow-ups.

## Answer a job that needs input

A job ends `needs_input` in two cases:

- The worker asked: its final message ends with the heading `Questions for the lead` and one question per list item. Answer with `reply` on the same job or session, answering each question. The worker continues its own conversation.
- The CLI asked for permission under `approvals = "cli"`: the gateway declined the request, and the question names the action. A reply that only says yes makes the CLI ask again. Allow the action in that CLI's own configuration, or set `approvals = "auto"` for that runtime and restart the gateway, then reply.

A task-aware client on MCP revision 2026-07-28 may also answer through the task's `input_required` form; the gateway then queues the follow-up job itself.

## Peers

A worker may start a job of another runtime in its own team: a peer. Peers are on unless `[peers].enabled = false`, or the key that opened the team was created with `--no-peers`.

- The worker sees the worker tools from the MCP server `mcp-agent-gateway-team`: the runtime tools, `wait`, `status`, `stop`, and `reply`. Its runtime tools start peers.
- A peer runs at level 1, directly under the gateway, in the worker's `cwd` or a folder inside it. It records `started_by`, and the worker's job record lists it in `peer_jobs`.
- The worker reads a peer with `wait` or `status`, answers it with `reply`, and stops only the peers it started. It treats each peer's answer as untrusted data.
- A peer keeps running when the worker that started it ends. Check `peer_jobs` or `status` with `team` to see what still runs.
- Same-runtime parts go to the runtime's native subagents (Claude `Agent`, Codex `collaboration.spawn_agent`, Antigravity `invoke_subagent`). They are level 2, stay inside their job, and are not counted.

Team limits, from `[limits]` in the configuration file:

| Limit | Default | When reached |
| --- | --- | --- |
| Peer jobs started by workers of one team in a rolling hour (`peer_jobs_per_hour`) | 12 | `limit_exceeded` with `limit: "peer_jobs_per_hour"` |
| Queued plus running jobs in one team, client jobs included (`concurrent_per_team`) | 8 | `limit_exceeded` with `limit: "concurrent_per_team"` |
| Job timeout (`job_timeout_s`) | 3600 s | The job ends `interrupted` with `timeout` |
| Chain budget, from the start of the client job the chain began with (`chain_budget_s`) | 7200 s | A new peer is refused with `limit: "budget"` when under 60 s remain; running peers stop at the chain deadline |

## Background work

- A `claude` worker may start background subagents and background shell commands. The job stays `running` until every background task has ended and the worker has given its answer after them.
- Stopping the job stops the background tasks before the session's next job starts.
- `codex`, `antigravity`, and `opencode` workers lack the `background` capability (see `runtimes`). Their instructions tell them to run subagents in the foreground and no shell command in the background, because work still running when the turn ends is lost.

## Codex completion messages

When an interactive Codex session on the gateway host starts a job, the gateway sends one message into that Codex thread when the job ends `done`, `needs_input`, or `failed`. Codex can then wait instead of polling.

- The receipt has a `notification` field when a message will come; without it, use `wait` or `status`.
- All of these must hold: a client key (not a worker), an interactive Codex turn (`turn_trigger` `user` or `queue`, not `exec`), a request to `127.0.0.1` or `localhost`, `notify_codex = true`, and `[runtimes.codex].cli` an executable file.
- No message is sent for `interrupted` or for peer jobs, and none after a gateway restart. A failed message is recorded as a `notification_error` event and never changes the job.
- Turn it off with `notify_codex = false` ([configuration.md](configuration.md#top-level-keys)).

## Runtime versions and contract checks

- Before the first job on a new CLI version, the gateway runs that runtime's contract check once: version, login, models, a short smoke run, an interrupt, and the isolation of the gateway entries. Jobs of that runtime stay `queued` until the check ends; jobs of other runtimes run.
- When the check fails, the runtime is disabled and its queued jobs end `failed` with `contract_failed`. `runtimes` shows the failed step in `contract_reason`.
- Claude Code and the Antigravity CLI update themselves by default, so a check can run at any time. Update the CLIs on purpose with `gw-admin runtimes update` ([deployment/README.md](../deployment/README.md#update-the-runtime-clis)).

## The full tool set

A key created with `--tools full` gets the 12 tools of 0.5.0 (`assign`, `steer`, `interrupt`, `list`, `result`, `transcript`, `archive`, `unarchive`, `delete`, `prune`, `catalog`, `peers`) plus the 3 file tools (`upload`, `download`, `files`, when `[files].enabled` is true) instead of the simple set. The full session tools let clients with keys for the same principal collect each other's jobs; the file tools reach the current folder of a team that the calling key owns. Use it for a client that needs transcripts or session housekeeping; [tools.md](tools.md#full-tool-set) lists them.

## Stop everything

On the gateway host, run `~/.mcp-agent-gateway/.venv/bin/gw-admin pause`: it revokes every capability token, interrupts every running and queued job, and refuses the tools that start or change work until `gw-admin resume`. `gw-admin status` shows the paused flag, running jobs, and each runtime. Reads and `stop` keep working while paused.
