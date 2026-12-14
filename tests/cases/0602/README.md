# Contract tests for position 0602: agent tooling

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0602/README.md` from the library repository `phamviet86/viets-programming` at stack 0.5.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0602_agent_tooling.py`, every `blueprints/bp-01-default/` path below maps to the project root, and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0602` passes these cases before it `fits` this stack. The contract is [0602-agent-tooling.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0602-agent-tooling.md). Write the code later in `blueprints/bp-01-default/tests/contract/test_0602_agent_tooling.py`, one test per case, named as in [0701-unit-integration-test.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0701-unit-integration-test.md#layout-and-naming).

## Levels

- `real-local`: runs in Docker in this container against the real gateway process, real SQLite, real HTTP, and real process groups.
- `simulated`: the same, with the fake runtimes standing in for the vendor CLIs, or a request carrying the tunnel's headers standing in for `cloudflared`.
- `not-tested-for-real`: needs a real client, a vendor login, a VPS, or Cloudflare.
- `retired`: the case no longer applies and has no test; its id stays reserved and is never reused.

Unless a case says otherwise: runtimes `fake` and `fake-bare`, a key with scopes `read run` for principal `owner`, `cwd` in a fresh folder under `/work`, and the case runs on both revisions through the `mcp_client` fixture.

## Tool cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-01 | Plain `assign` with `name: hi`, `cwd`, `text: "echo hi"`, no task | Receipt with `job`, `session`, resolved `cwd`, `state: queued` in under 2 s; `result(job)` later shows `done` and answer `echo: hi` | simulated |
| T0602-02 | Follow-up `assign` to a session running `wait`, text `echo two` | Second job `queued`; after `steer release` both finish in creation order | simulated |
| T0602-03 | Follow-up `assign` with a `runtime` or `cwd` that differs from the session | `invalid_argument` naming the field; no job created | simulated |
| T0602-04 | `assign` with a relative `cwd`; a missing folder; a folder outside `allowed_roots`; a symlink under `/work` pointing to `/etc`; the gateway's data directory | `invalid_argument` for the relative path; `cwd_not_allowed` with reasons `not a directory`, `outside allowed roots`, `outside allowed roots`, `gateway directory` | real-local |
| T0602-05 | Two new sessions with the same `cwd`, the first running `wait` | Second receipt is accepted and `warnings` names the first session | simulated |
| T0602-06 | `assign` with `model: nope` | `invalid_argument` listing `fake-small` and `fake-large` | simulated |
| T0602-07 | `steer` with `extra` on a session running `wait` | `{"method": "steer"}`; transcript has `user_message` with `steered: true`; answer contains `steered: extra` | simulated |
| T0602-08 | `steer` on a `fake-bare` session running `sleep 3` | `unsupported` naming `fake-bare`, `steer`, and the advice to use `assign` | simulated |
| T0602-09 | `interrupt` with `cascade: true` on a root running `delegate fake wait` with its child running | `interrupted` lists root and child; both jobs `interrupted` within 25 s | simulated |
| T0602-10 | `interrupt` on an idle session; on a `fake-bare` session running `wait` | `no_running_job`; then the `fake-bare` job ends `interrupted` through the process-group kill | simulated |
| T0602-11 | `list`; `list archived: true`; `list cwd: <folder>` with two sessions, one archived, one unfinished | Fields as in the contract; unfinished job shows `seconds_since_last_event`; filters work; newest first | simulated |
| T0602-12 | `result job`; `result session`; `result` with both; with neither | Job record; latest record plus `jobs` in order; `invalid_argument` twice | simulated |
| T0602-13 | `transcript limit 50` on a job with `events 120` whose text contains `gwk_abcd1234_x`; paging with `since`; `limit 500` | Latest 50 ascending; paging reaches all events with `more: false` at the end; the key shows as `[redacted]`; `limit 500` is `invalid_argument` | simulated |
| T0602-14 | `archive` an idle session and a busy one | Idle: `method: archive`; busy: `conflict` | simulated |
| T0602-15 | `unarchive` an archived session, then `list` | `method: unarchive`; the session is listed again | simulated |
| T0602-16 | `delete` an idle session whose job wrote `a.txt` in `cwd` | Session gone from `list`; jobs and events gone; audit rows kept; `a.txt` still exists | simulated |
| T0602-17 | `prune older_than: 1` with a session idle for 2 h (clock moved) and a leftover process group recorded on a finished job | Session in `archived`; the group in `stopped_process_groups` and gone; the job's `pgid` and `pgid_boot` cleared; nothing deleted | simulated |
| T0602-18 | `catalog` with `GW_FAKE_LOGGED_IN=0` for `fake-bare` | Each runtime lists `version`, `logged_in`, `supports`, models, and limits equal to the defaults, and no `sandbox` field (decision 11); `fake-bare` disabled with reason `not logged in`; no sandbox warning; `assign` to the disabled runtime is `disabled_runtime` | simulated |
| T0602-19 | `tools/list` with a `read` key; with a `read run` key | First lists `list`, `result`, `transcript`, `catalog`, `peers`; second lists all 12 in contract order; a `read` key calling `assign` gets `insufficient_scope` | real-local |
| T0602-20 | Every tool that takes a handle, plus `tasks/get` and `tasks/cancel`, called by principal `other` with handles of `owner` | `not_found` for tools; -32602 for task methods; `owner` data unchanged | real-local |

## HTTP face cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-21 | Start with `host = "0.0.0.0"` in the configuration; normal start, then list listening sockets | Exit code 2 naming `host`; the normal start listens only on `127.0.0.1:<port>` | real-local |
| T0602-22 | Requests with `Host: evil.test`, with and without a valid key; with `Host: 127.0.0.1:<port>`, `localhost:<port>`, and `gw.example.test` (set as `public_hostname`) | 421 for `evil.test` in both cases; normal answers for the three allowed values | real-local |
| T0602-23 | Request with `Origin: https://evil.test`; with no `Origin`; with an `Origin` listed in `allowed_origins` | 403; normal answer; normal answer | real-local |
| T0602-24 | `POST /mcp` without `Authorization`; with an invalid key | 401 `WWW-Authenticate: Bearer realm="mcp"`; 401 with `error="invalid_token"` | real-local |
| T0602-25 | `GET /mcp`, `DELETE /mcp`, `POST /sse` | 405, 405, 404 | real-local |
| T0602-26 | Three `assign` calls in one minute with `assign_per_min = 2` | Third is `rate_limited` with `retry_after_s` | real-local |
| T0602-27 | `GET /healthz` without a key; with the database file made unreadable | 200 `{"status": "ok"}` with no other field; then 503 `{"status": "degraded"}` | real-local |
| T0602-28 | `assign` with an extra field `foo` | `invalid_argument` with `field: foo` | real-local |
| T0602-29 | A running job's capability token used with `Host: 127.0.0.1:<port>`; with `Host: gw.example.test` | `catalog` answers; 401 `invalid_token` | simulated |
| T0602-30 | 2025-11-25 `tasks/result` on a `sleep 40` job | The SSE response carries a comment line at least every 15 s and ends with the job record | real-local |

## Revision and task cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-31 | 2026-07-28 client declaring the tasks extension: `assign` `sleep 2`, then `tasks/get` at once | `resultType: task`, `status: working`, `pollIntervalMs: 10000`, `ttlMs: 604800000`; the immediate `tasks/get` succeeds | simulated |
| T0602-32 | Same; poll `tasks/get` until final | `completed`; `result.structuredContent` equals `result(job)`; a text block holds the same JSON | simulated |
| T0602-33 | Same with text `ask Which port?`; `tasks/update` with an answer; poll | `input_required` with key `q-<job>-1`; acknowledgement; back to `working`, then `completed` with a follow-up job in the same session whose text holds the answer | simulated |
| T0602-34 | Same with text `fail boom` | `completed` with `result.isError: true`, code `runtime_failed`, message `boom` | simulated |
| T0602-35 | Same with text `delegate fake wait`; `tasks/cancel` after the child starts | Acknowledged; task `cancelled`; parent and child jobs `interrupted` | simulated |
| T0602-36 | 2026-07-28 `tasks/result` and `tasks/list` | -32601 for both | simulated |
| T0602-37 | 2025-11-25 `initialize`, `tools/list`, `assign` with `params.task` | No `MCP-Session-Id` header; `capabilities.tasks` advertised; `assign` has `execution.taskSupport: optional`; answer `{task: {taskId, status: working, ttl, pollInterval}}` | simulated |
| T0602-38 | 2025-11-25 `tasks/result` on a `sleep 2` task | Blocks, then returns the `CallToolResult` with the job record | simulated |
| T0602-39 | 2025-11-25 `tasks/list` as `owner` and as `other`, each with tasks | Each sees only its own tasks | simulated |
| T0602-40 | 2025-11-25 task with text `fail boom` | `failed` | simulated |
| T0602-41 | Request with protocol version `1900-01-01` | -32022 with `data.supported` equal to `["2026-07-28", "2025-11-25"]` | real-local |
| T0602-42 | Restart the gateway while a job runs `wait`, then `result`, `tasks/get`, and a follow-up `assign` | Job `failed` with `gateway_restart`; task final; the process group is gone; the follow-up resumes the vendor session (`resumed: 2`) | simulated |

## Delegation cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-43 | Root on `fake` with text `delegate fake-bare echo child` | Root answer contains `echo: child`; child has `parent_job` = root, `depth: 2`, and the parent's `cwd` | simulated |
| T0602-44 | Root delegates to `fake`, whose text tries `delegate fake echo x` | The child has no `GW_CAP_TOKEN`, so its delegate directive answers `unset token`; no grandchild job exists | simulated |
| T0602-45 | Root text with five `delegate` lines | Four children created; the fifth `limit_exceeded` with `limit: fanout` | simulated |
| T0602-46 | `concurrent_per_root = 3`, two children running `wait`, root delegates a third | Refused with `limit: concurrent_per_root` | simulated |
| T0602-47 | Root with `budget_s: 120`, child `timeout_s: 3600`; delegate again when 30 s remain (clock moved) | Child `deadline_at` equals root start plus 120; the late delegation is refused with `limit: budget` | simulated |
| T0602-48 | Child worker sends a follow-up `assign` to the root session | Refused with `limit: cycle` | simulated |
| T0602-49 | Worker in tree 1 calls `steer` and `result` with handles of tree 2 | `not_found` | simulated |
| T0602-50 | Claude Code, Codex, and the claude.ai connector each call `catalog`, `assign` with a fake job, and `result` | Tools listed; the result arrives through `result` or tasks | not-tested-for-real |
| T0602-51 | Child `assign` with a `cwd` outside `allowed_roots` | `cwd_not_allowed` | simulated |
| T0602-52 | Job at depth 2 runs `probe-env GW_CAP_TOKEN` | `unset`; the runtime got no gateway MCP entry | simulated |
| T0602-53 | A finished job's capability token calls `catalog` | 401 `invalid_token` | real-local |
| T0602-54 | Job with `timeout_s: 60` running `spawn-child 600` and `wait` (clock moved past the deadline) | Job `interrupted` with `timeout`; the runtime process and the grandchild are gone | simulated |

## Pause and audit cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-55 | `gw-admin pause` with three jobs running `wait`, one running `ignore-term`; then `assign`, `steer`, `result`, `list`, `interrupt` | `pause` exits 0 within 30 s; no job `running`; every recorded process group gone; all capability tokens revoked; `assign` and `steer` answer `paused`; reads and `interrupt` work | simulated |
| T0602-56 | Restart the gateway while paused; then `gw-admin resume` and `assign` | Still paused after restart; after `resume` the new job runs | real-local |
| T0602-57 | Any tool call, then read the `audit` table | One row per call with principal, `key_id`, tool, redacted arguments, outcome, and correlation id; no key or `Authorization` value anywhere in the database | real-local |

## Permission request case

Decision 11 of 2026-12-13 ([ADR 0011](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0011-runtime-owned-sandbox-and-approvals.md)): the runtime CLI decides approvals from the user's own configuration; the gateway grants none.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-58 | `assign` on `fake-bare` (`approvals = "cli"`) with text `write a.txt x`, `request-run rm -rf build`, `echo after`; then a follow-up `assign` to the same session with `echo skipped the cleanup` | `write` runs without a permission event; the job ends `needs_input` with one question that names `rm -rf build`; no `echo: after`; one `permission` event and one `permission` audit row with outcome `deny` and target `rm -rf build`; `build` still exists; the follow-up job ends `done` with `echo: skipped the cleanup` | simulated |

Decision 12 of 2026-12-14 ([ADR 0012](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0012-optional-auto-approval-per-runtime.md)): `approvals = "cli" | "auto"` per runtime; `T0602-58` covers `cli`; decision 13 made `auto` the default.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-59 | `catalog` with `approvals = "auto"` for `fake` and no `approvals` key for `fake-bare` | `fake` lists `approvals: "auto"`; `fake-bare` lists `approvals: "cli"` | simulated |
| T0602-60 | `approvals = "auto"` for `fake`: `assign` with text `request-write a.txt x`, `request-run touch built`, `echo after`; then the same request on `fake-bare` (`approvals = "cli"`) | The `fake` job ends `done` with no questions and `echo: after`; `a.txt` and `built` exist; two `permission` events with `decision: allow` and two `permission` audit rows with outcome `allow` and targets `a.txt` and `touch built`; the `fake-bare` job ends `needs_input` and leaves no file | simulated |

## Default runtime case

Fix of 2026-12-14 from the project review: a runtime left enabled while its CLI is not installed no longer becomes the `assign` default.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-61 | `fake` enabled with a `cli` path that does not exist, then `fake-bare`; `assign` without `runtime` | `catalog` lists `fake` as disabled; the new session runs on `fake-bare` and the job ends `done` | simulated |

Decision 15 of 2026-12-14 ([ADR 0014](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0014-background-work-tracked-by-the-gateway.md)): the gateway keeps a job `running` while the worker's background tasks run.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-62 | `assign` with text `background 3 build` then `echo started` on `fake`; `result` one second after the task's pid file appears | `result` says `running` after the agent's first result; the job ends `done` with answer `background: build exit 0`; the transcript holds `background` events `running` then `completed` | simulated |
| T0602-63 | `assign` with text `background 120 long` then `echo started`; `interrupt` while the task runs; then a follow-up `assign` to the same session | The job ends `interrupted`; the task process is gone before the follow-up starts; the follow-up ends with `echo: next` | simulated |

Decision 16 of 2026-12-14 ([ADR 0015](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0015-codex-completion-message.md)): a completion message to a local Codex main session. These cases run a gateway whose `[runtimes.codex]` has `enabled = false` and `cli` set to a stand-in `codex` program that records its argv. Unless a case says otherwise, a call carries what Codex 0.174.0 sent over HTTP in live run 6: the header `User-Agent: codex-mcp-client/0.174.0`, and a `_meta` with `x-codex-turn-metadata` `{"session_id", "thread_id": <id>, "turn_id", "turn_trigger": "user", "thread_source", "model"}` and a top-level `threadId`, without `io.modelcontextprotocol/clientInfo`.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-64 | Top-level `assign` over `127.0.0.1` for jobs that end `done`, `failed` (with `turn_trigger = "queue"`), `needs_input` (with client info `codex-mcp-client` and no Codex `User-Agent`), and `interrupted` | Each receipt has `notification` naming the thread and a `next` that mentions the message; the stand-in runs once per job for the first three, with `queue --thread <id> --message "MCP gateway session <name> (<session>) is <state>. Call the gateway result tool for this session."`; it never runs for `interrupted`; audit rows `notify:codex` `ok` | simulated |
| T0602-65 | `turn_trigger = "exec"`; then `notify_codex = false` with an eligible `_meta` | No `notification` field; the stand-in never runs | simulated |
| T0602-66 | `clientInfo.name = "claude-code"` and no Codex `User-Agent`; the Codex `_meta` with neither the Codex `User-Agent` nor client info; then a plain `assign` with no Codex keys | No `notification` field; the stand-in never runs | simulated |
| T0602-67 | An eligible `_meta` sent with `Host` set to the public hostname | The job runs; no `notification` field; the stand-in never runs | simulated |
| T0602-68 | A root job with an eligible `_meta`; its worker, with its capability token, assigns a child with the same `_meta`; the root is then interrupted | The child receipt has no `notification`; the stand-in never runs, neither for the child (`done`) nor for the root (`interrupted`) | simulated |
| T0602-69 | The stand-in exits 3 | The job stays `done` with its answer; one `notification_error` transcript event names the thread and `status 3`; audit row `notify:codex` `failed` | simulated |
| T0602-70 | A real interactive Codex CLI session on the user's computer assigns a job to the gateway over `127.0.0.1` | The receipt has `notification`; when the job is `done`, the Codex thread gets the gateway's message as a new turn and calls `result`; record the `User-Agent` and the `_meta` keys Codex sent. Live run 6 (0.5.0): failed, no `notification`, because the `_meta` held no client info; fixed by the rule of T0602-71, not yet re-run | not-tested-for-real |
| T0602-71 | `codex_thread(meta, user_agent)` for `turn_trigger` `user` and `queue`: with the Codex `User-Agent` and no client info; with client info `codex-mcp-client` and no or another `User-Agent`; with neither; with client info `claude-code`; then `exec` with both signals; `x-codex-turn-metadata` as a JSON string; a missing or empty `thread_id`; a missing or empty `turn_trigger`; a top-level `threadId` alone | The thread id for the first two with `user` and `queue`, and for the JSON string; `None` for every other input | real-local |
