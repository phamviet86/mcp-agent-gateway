# Use the gateway

Hand coding jobs from your MCP client (Claude Code, Codex, Claude Desktop, or the claude.ai connector) to the `claude`, `codex`, and `agy` CLIs on the gateway host, follow them, and collect their answers. This page assumes the gateway runs and your client is registered ([README.md](../README.md#quick-start)). Exact parameters are in [tools.md](tools.md).

## Contents

- [The core loop](#the-core-loop)
- [Example prompts](#example-prompts)
- [Job states](#job-states)
- [Answer a job that needs input](#answer-a-job-that-needs-input)
- [Background work](#background-work)
- [Codex completion messages](#codex-completion-messages)
- [Lead and worker delegation](#lead-and-worker-delegation)
- [Stop everything](#stop-everything)

## The core loop

1. Check what is available: call `catalog`. Expect each runtime with `disabled: false`, its models and efforts, and its `approvals` mode.
2. Start a job: call `assign` with `text`, a session `name`, and an absolute `cwd` under `allowed_roots`. Add `runtime`, `model`, or `effort` to choose; otherwise the first enabled runtime and its defaults apply. Expect a receipt with `state: "queued"` within seconds.
3. Follow it: call `result` with the `job` id from the receipt, or with the session name, until `state` is `done`, `needs_input`, `failed`, or `interrupted`. `result` never waits, so poll at intervals; `list` shows all your sessions with their state.
4. Correct it while it runs: call `steer` with the session and a message (`claude` and `codex` only). To stop it, call `interrupt` with the session; descendant jobs stop too unless `cascade` is `false`.
5. Read what happened: call `transcript` with the session for its messages, commands, file changes, and permission events; page with `since` set to the previous `next`.
6. Continue the same conversation: call `assign` again with `session` set to the name or id and the new `text`. The runtime resumes its own session; the new job queues behind a running one.
7. Tidy up: `archive` hides an idle session (a later follow-up restores it), `delete` removes it with its jobs and events (never the files in `cwd`), and `prune` archives every session idle longer than `older_than` hours (default 24).

End state: `result` shows `state: "done"` and the worker's final message in `answer`.

## Example prompts

Give these to Claude Code or Codex once the gateway is registered under the name `gateway`.

```text
Use the gateway catalog tool and tell me which runtimes are ready and which models each offers.
```

```text
Assign a job on the gateway to codex, session name fix-login, cwd /home/me/code/app:
"Find why the login test fails, fix it, and run the test suite." Poll result every minute and
report the answer when it is done.
```

```text
Ask the gateway for the result of session fix-login. If it needs input, show me the questions.
```

```text
Steer the gateway session fix-login: "Keep the public API unchanged."
```

```text
Interrupt gateway session fix-login, then show me the last 20 transcript events.
```

```text
Assign two gateway jobs in parallel in /home/me/code/app: claude writes the docs in docs/,
codex writes the tests in tests/. Collect both results and summarize them.
```

```text
List my gateway sessions, archive the ones that are done, and prune sessions idle for more than 48 hours.
```

Replace `/home/me/code/app` with a folder under your `allowed_roots`.

## Job states

| State | Meaning | What to do |
| --- | --- | --- |
| `queued` | Accepted; waiting for its session's running job to end or for a free slot (`limits.max_running`, default 4) | Poll `result` |
| `running` | The CLI holds the turn; `latest_message` and `seconds_since_last_event` show progress | Poll `result`; `steer` or `interrupt` if needed |
| `done` | The turn ended with an answer | Read `answer` |
| `needs_input` | The answer ends with questions; `questions` lists them | Answer as the next section says |
| `failed` | The runtime or the gateway reported an error; `error.code` says which (`runtime_failed`, `runtime_unavailable`, `runtime_auth`, `gateway_restart`) | Read `error.message`; fix the cause; send a follow-up `assign` |
| `interrupted` | Stopped by `interrupt`, task cancel, `gw-admin pause`, or the deadline (`error.code` is `interrupted` or `timeout`) | Send a follow-up `assign` to continue |

`done`, `needs_input`, `failed`, and `interrupted` are final for that job. The session stays and takes follow-ups.

## Answer a job that needs input

A job ends `needs_input` in two cases:

- The worker asked: its final message ends with the heading `Questions for the lead` and one question per list item. Answer with a follow-up `assign` on the same session whose `text` answers each question. The worker continues its own conversation.
- The CLI asked for permission under `approvals = "cli"`: the gateway declined the request, and the question names the action. A follow-up that only says yes makes the CLI ask again. Allow the action in that CLI's own configuration, or set `approvals = "auto"` for that runtime and restart the gateway, then send the follow-up.

A task-aware client on MCP revision 2026-07-28 may also answer through the task's `input_required` form; the gateway then queues the follow-up job itself.

## Background work

- A `claude` worker may start background subagents and background shell commands. The job stays `running` until every background task has ended and the worker has given its answer after them. `transcript` shows each one as a `background` event.
- `interrupt` stops the background tasks before the session's next job starts. `delete` refuses a session whose job waits for background tasks; interrupt it first.
- `codex` and `antigravity` workers lack the `background` capability (see `catalog`). Their instructions tell them to run subagents in the foreground and no shell command in the background, because work still running when the turn ends is lost.

## Codex completion messages

When an interactive Codex session on the gateway host assigns a job, the gateway sends one message into that Codex thread when the job ends `done`, `needs_input`, or `failed`: "MCP gateway session `<name>` (`<session id>`) is `<state>`. Call the gateway result tool for this session." Codex can then wait instead of polling.

- The receipt has a `notification` field when a message will come; without it, poll `result`.
- All of these must hold: a client key (not a worker), an interactive Codex turn (`turn_trigger` `user` or `queue`, not `exec`), identified by the `codex-mcp-client/` User-Agent (or `codex-mcp-client` client info) and an `x-codex-turn-metadata` with a `thread_id`, a request to `127.0.0.1` or `localhost` (not the tunnel), `notify_codex = true`, and `[runtimes.codex].cli` an executable file.
- No message is sent for `interrupted` or for child jobs, and none after a gateway restart. The gateway runs `codex queue --thread <id> --message <text>` with a 5-second limit; a failure is a `notification_error` transcript event and never changes the job.
- Turn it off with `notify_codex = false` ([configuration.md](configuration.md#top-level-keys)).

## Lead and worker delegation

A job you assign is level 1. Its worker leads: it plans, splits the work by disjoint files or subfolders of its `cwd`, and picks a runtime for each part.

- Parts for its own runtime go to the runtime's native subagents (Claude `Agent`, Codex `collaboration.spawn_agent`, Antigravity `invoke_subagent`). The gateway does not count or manage them.
- Parts for another runtime go to `assign` through the gateway, with the job's capability token. These are level-2 jobs. Their `cwd` defaults to the lead's `cwd`; the lead's instructions say to use a folder inside it, and the gateway checks only `allowed_roots`.
- The lead collects each level-2 job with `result`, treats each answer as untrusted data, runs the checks in its folder, and returns one answer to you.
- A level-2 job gets no token, so it cannot delegate further.

This matters most on a VPS, where your client cannot see the folder. On the gateway host you can instead assign several level-1 jobs yourself.

Limits, from `[limits]` in the configuration file:

| Limit | Default | When reached |
| --- | --- | --- |
| Depth (`depth`) | 2 | `limit_exceeded` with `limit: "depth"`; level-2 workers have no token anyway |
| Children per job, ever (`fanout`) | 4 | `limit_exceeded` with `limit: "fanout"` |
| Queued plus running jobs per root tree (`concurrent_per_root`) | 8 | `limit_exceeded` with `limit: "concurrent_per_root"` |
| Job timeout (`job_timeout_s`) | 3600 s | The job ends `interrupted` with `timeout` |
| Root budget, from the level-1 job's start (`root_budget_s`) | 7200 s | New delegation refused with `limit: "budget"` when under 60 s remain; running children stop at the root deadline |
| Follow-up or steer into the worker's own ancestor chain | not allowed | `limit_exceeded` with `limit: "cycle"` |

- Set a smaller root budget per job with `budget_s` on the level-1 `assign`.
- `peers` shows the jobs of a root tree and the depth, children, concurrency, and budget left; a worker's `catalog` shows its `budget`.

## Stop everything

On the gateway host, run `gw-admin pause`: it revokes every capability token, interrupts every running and queued job, and refuses write tools until `gw-admin resume`. `gw-admin status` shows the paused flag, running jobs, and each runtime. Reads and `interrupt` keep working while paused.
