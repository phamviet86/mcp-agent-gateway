# Contract tests for position 0602: agent tooling

> Copy of `stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contract-tests/0602/README.md` from the library repository `phamviet86/viets-programming` at stack 1.0.0. `tests/check_case_ids.py` (T0701-02) reads the table below. In this project the tests live in `tests/contract/test_0602_agent_tooling.py`, every `blueprints/bp-01-default/` path below maps to the project root (`app/` for the uv project), and `~/Dev/0705-mcp-agent-gateway-py-bp-01` maps to the test folder `~/Dev/mcp-agent-gateway`. Change a case in the library first, then copy the table again.

Every module of position `0602` passes these cases before it `fits` this stack. The contract is [0602-agent-tooling.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0602-agent-tooling.md). Write the code in `blueprints/bp-01-default/tests/contract/test_0602_agent_tooling.py`, one test per case, named as in [0701-unit-integration-test.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0701-unit-integration-test.md#layout-and-naming). The job, team, peer, and limit rules behind the tools are tested at the engine in [contract-tests/0203](../0203/README.md).

## Levels

- `real-local`: runs in Docker in this container against the real gateway process, real SQLite, real HTTP, and real process groups.
- `simulated`: the same, with the fake runtimes standing in for the vendor CLIs, or a request with `Host: gw.example.test` standing in for a front proxy that the host adds.
- `not-tested-for-real`: needs a real client, a vendor login, or a public HTTPS URL that the host provides.

## Defaults

Unless a case says otherwise:

- Runtimes `fake` and `fake-bare`, a key with scopes `read run` for principal `owner`, and `cwd` in a fresh folder under `/work`.
- Each case runs on both revisions through the `mcp_client` fixture.
- Cases up to `T0602-71` use a key with tool set `full`, which the 12 tools need; later cases use a `simple` key.
- With peers on, every job's worker holds a capability token; the `fake-agent` directives `peer` and `peer-detach` call the runtime tools with it ([0607-agent-runtime.md](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/contracts/0607-agent-runtime.md#fake-runtimes)).

## Reserved ids

- Moved to `0203`, with the mapping in [contract-tests/0203](../0203/README.md#moved-cases): `T0602-02` to `T0602-11`, `T0602-13` to `T0602-17`, `T0602-54` to `T0602-56`, `T0602-58`, `T0602-60` to `T0602-63`, `T0602-72` to `T0602-77`, `T0602-79` to `T0602-83`, `T0602-85` to `T0602-87`, `T0602-89`.
- Retired by [ADR 0019](https://github.com/phamviet86/viets-programming/blob/main/stacks/07-ai-apps/0705-mcp-agent-gateway-py/system-design/decisions/0019-two-levels-peers-through-the-gateway.md), with no test: `T0602-43` to `T0602-49`, `T0602-51`, `T0602-52`.
- Never reuse a reserved id.

## Tool cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-01 | Plain `assign` with `name: hi`, `cwd`, `text: "echo hi"`, no task | Receipt with `job`, `session`, resolved `cwd`, `state: queued` in under 2 s; `result(job)` later shows `done` and answer `echo: hi` | simulated |
| T0602-12 | `result job`; `result session`; `result` with both; with neither | Job record; latest record plus `jobs` in order; `invalid_argument` twice | simulated |
| T0602-18 | `catalog` with `GW_FAKE_LOGGED_IN=0` for `fake-bare` | Each runtime lists `version`, `logged_in`, `supports`, models, and limits equal to the defaults, and no `sandbox` field; `fake-bare` disabled with reason `not logged in`; no sandbox warning; `assign` to the disabled runtime is `disabled_runtime` | simulated |
| T0602-19 | `tools/list` with a `full` `read` key; with a `full` `read run` key | First lists `list`, `result`, `transcript`, `catalog`, `peers`; second lists all 12 in contract order; a `read` key calling `assign` gets `insufficient_scope` | real-local |
| T0602-20 | Every tool that takes a handle, plus `tasks/get` and `tasks/cancel`, called by principal `other` with handles of `owner` | `not_found` for tools; -32602 for task methods; `owner` data unchanged | real-local |
| T0602-28 | `assign` with an extra field `foo` | `invalid_argument` with `field: foo` | real-local |
| T0602-59 | `catalog` with `approvals = "auto"` for `fake` and no `approvals` key for `fake-bare` | `fake` lists `approvals: "auto"`; `fake-bare` lists `approvals: "cli"` | simulated |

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
| T0602-29 | A running job's capability token used with `Host: 127.0.0.1:<port>`; with `Host: gw.example.test` | `status` answers with the worker's team; 401 `invalid_token` | simulated |
| T0602-30 | 2025-11-25 `tasks/result` on a `sleep 40` job | The SSE response carries a comment line at least every 15 s and ends with the job record | real-local |
| T0602-53 | A finished job's capability token calls `status` | 401 `invalid_token` | real-local |
| T0602-92 | `assign_per_min = 2`: one `assign` with a `full` key and two `fake` calls with a `simple` key of the same principal | The third call is `rate_limited` with `retry_after_s` | real-local |

## Revision and task cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-31 | 2026-07-28 client declaring the tasks extension: `assign` `sleep 2`, then `tasks/get` at once | `resultType: task`, `status: working`, `pollIntervalMs: 10000`, `ttlMs: 604800000`; the immediate `tasks/get` succeeds | simulated |
| T0602-32 | Same; poll `tasks/get` until final | `completed`; `result.structuredContent` equals `result(job)`; a text block holds the same JSON | simulated |
| T0602-33 | Same with text `ask Which port?`; `tasks/update` with an answer; poll | `input_required` with key `q-<job>-1`; acknowledgement; back to `working`, then `completed` with a follow-up job in the same session whose text holds the answer | simulated |
| T0602-34 | Same with text `fail boom` | `completed` with `result.isError: true`, code `runtime_failed`, message `boom` | simulated |
| T0602-35 | Same with text `peer-detach fake wait` then `wait`; a second client job of the same team running `wait`; `tasks/cancel` on the first task after the peer starts | Acknowledged; task `cancelled`; the first job and its peer `interrupted`; the second client job still `running` | simulated |
| T0602-36 | 2026-07-28 `tasks/result` and `tasks/list` | -32601 for both | simulated |
| T0602-37 | 2025-11-25 `initialize`, `tools/list`, `assign` with `params.task` | No `MCP-Session-Id` header; `capabilities.tasks` advertised; `assign` has `execution.taskSupport: optional`; answer `{task: {taskId, status: working, ttl, pollInterval}}` | simulated |
| T0602-38 | 2025-11-25 `tasks/result` on a `sleep 2` task | Blocks, then returns the `CallToolResult` with the job record | simulated |
| T0602-39 | 2025-11-25 `tasks/list` as `owner` and as `other`, each with tasks | Each sees only its own tasks | simulated |
| T0602-40 | 2025-11-25 task with text `fail boom` | `failed` | simulated |
| T0602-41 | Request with protocol version `1900-01-01` | -32022 with `data.supported` equal to `["2026-07-28", "2025-11-25"]` | real-local |
| T0602-42 | Restart the gateway while a job runs `wait`, then `result`, `tasks/get`, and a follow-up `assign` | Job `failed` with `gateway_restart`; task final; the process group is gone; the follow-up resumes the vendor session (`resumed: 2`) | simulated |
| T0602-90 | 2026-07-28 client declaring the tasks extension calls `fake` with `sleep 2`; 2025-11-25 `tools/list` | `CreateTaskResult` as for `assign` in `T0602-31` and `completed` with the job record, labels included; every runtime tool has `execution.taskSupport: optional` on 2025-11-25 | simulated |

## Tool set and audit cases

Key A is client 1 and key B client 2, both of principal `owner`.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-78 | `tools/list` with a `simple` key; with `fake-bare` disabled; with a worker's capability token; a `simple` key calls `assign`; a `full` key calls `wait` | 7 tools in contract order, one runtime tool per test runtime (`fake`, `fake-bare`, `wait`, `status`, `stop`, `reply`, `runtimes`); without `fake-bare` its tool is gone; the worker sees the same simple tools without `runtimes`; `insufficient_scope` with `tool_set` for both calls | real-local |
| T0602-94 | The `runtimes` tool: `tools/list` and a call with a `simple` key; the same call with a worker's capability token and with a `full` key | Listed last with `readOnlyHint` and no input; the answer holds `runtimes` and `warnings`; each entry has `cli`, `version`, `logged_in`, `auth_method`, `approvals`, `connectors`, `supports`, `unsupported`, `disabled`, `disabled_reason`, `contract_state`, `contract_checked_at`, `contract_cli_version`, `contract_reason`, `activity`, and `models` with efforts and default; `fake` shows `contract_state: ok` on `0.6.0`; the worker and the `full` key get `insufficient_scope`, the worker's message saying client keys only | real-local |
| T0602-95 | `catalog` with a `full` key on a gateway with no stored contract check | Each runtime entry has the same keys as in `T0602-94`; `contract_state` is `unchecked` with no time and no version, and the runtime is not disabled | real-local |
| T0602-91 | A key created with `--tools full`: `tools/list`, `assign` a new session, a follow-up `assign`, `peers` on a job whose worker started a peer | 12 tools; the first job opens a new team and the follow-up joins it, both records carry `label` and `team`; `peers` lists the chain with `started_by` and `parent_job` and `remaining` with the team limits | simulated |
| T0602-57 | Any tool call, then read the `audit` table | One row per call with principal, `key_id`, tool, redacted arguments, outcome, and correlation id; no key or `Authorization` value anywhere in the database | real-local |
| T0602-84 | `wait` with `timeout_s: 40` on a `wait` job, over HTTP | The call answers within 41 s; when the response is `text/event-stream`, it carries a comment line at least every 15 s; record which form fastmcp used | real-local |

## Codex completion message cases

These cases run a gateway whose `[runtimes.codex]` has `enabled = false` and `cli` set to a stand-in `codex` program that records its argv. Unless a case says otherwise, a call carries what Codex 0.174.0 sent over HTTP in live run 6: the header `User-Agent: codex-mcp-client/0.174.0`, and a `_meta` with `x-codex-turn-metadata` `{"session_id", "thread_id": <id>, "turn_id", "turn_trigger": "user", "thread_source", "model"}` and a top-level `threadId`, without `io.modelcontextprotocol/clientInfo`.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-64 | Client-key `assign` over `127.0.0.1` for jobs that end `done`, `failed` (with `turn_trigger = "queue"`), `needs_input` (with client info `codex-mcp-client` and no Codex `User-Agent`), and `interrupted` | Each receipt has `notification` naming the thread and a `next` that mentions the message; the stand-in runs once per job for the first three, with `queue --thread <id> --message "MCP gateway session <name> (<session>) is <state>. Call the gateway result tool for this session."`; it never runs for `interrupted`; audit rows `notify:codex` `ok` | simulated |
| T0602-65 | `turn_trigger = "exec"`; then `notify_codex = false` with an eligible `_meta` | No `notification` field; the stand-in never runs | simulated |
| T0602-66 | `clientInfo.name = "claude-code"` and no Codex `User-Agent`; the Codex `_meta` with neither the Codex `User-Agent` nor client info; then a plain `assign` with no Codex keys | No `notification` field; the stand-in never runs | simulated |
| T0602-67 | An eligible `_meta` sent with `Host` set to the public hostname | The job runs; no `notification` field; the stand-in never runs | simulated |
| T0602-68 | A client job with an eligible `_meta`; its worker, with its capability token, starts a peer with the same `_meta`; the client job is then interrupted | The peer receipt has no `notification`; the stand-in never runs, neither for the peer (`done`) nor for the client job (`interrupted`) | simulated |
| T0602-69 | The stand-in exits 3 | The job stays `done` with its answer; one `notification_error` transcript event names the thread and `status 3`; audit row `notify:codex` `failed` | simulated |
| T0602-70 | A real interactive Codex CLI session on the user's computer assigns a job to the gateway over `127.0.0.1` | The receipt has `notification`; when the job is `done`, the Codex thread gets the gateway's message as a new turn and calls `result`; record the `User-Agent` and the `_meta` keys Codex sent | not-tested-for-real |
| T0602-71 | `codex_thread(meta, user_agent)` for `turn_trigger` `user` and `queue`: with the Codex `User-Agent` and no client info; with client info `codex-mcp-client` and no or another `User-Agent`; with neither; with client info `claude-code`; then `exec` with both signals; `x-codex-turn-metadata` as a JSON string; a missing or empty `thread_id`; a missing or empty `turn_trigger`; a top-level `threadId` alone | The thread id for the first two with `user` and `queue`, and for the JSON string; `None` for every other input | real-local |
| T0602-93 | The `codex` stand-in client case of `T0602-64` repeated with the runtime tool `fake` instead of `assign` | The receipt has `notification`; the stand-in runs once with the message of `T0602-64` | simulated |

## File channel cases

Project cases, not yet in the library's table (the 0602 ids end at 99, so the rest of the file channel cases are `T0203-52` to `T0203-58` in [contract-tests/0203](../0203/README.md#file-channel-cases)): `upload`, `download`, and `files` move files between a client and a team's current folder, inline as base64 or through one-time URLs `<endpoint>/files/<token>`. A `simple` key and a team opened by a runtime-tool call without `cwd` unless a case says otherwise; the gateway reaches the URLs on `127.0.0.1`.

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-96 | `tools/list` with a `simple` key, a `full` key, and a `read` key; `upload` with a `read` key; with an extra field; without `path`; a worker's capability token listing and calling the tools; then a gateway with `[files].enabled = false` | The three tools close both sets; the `read` key lists `download` and `files` only and gets `insufficient_scope` (`scope: run`) from `upload`; `invalid_argument` with `field: foo` and `field: path`; a worker has none and gets `insufficient_scope`; with the channel off the tools are absent, a call is unknown-tool `-32602`, and a ticket URL answers 404 | simulated |
| T0602-97 | `upload` with `content` to `in/data.bin`; `files` of the team folder and of `in`; `download` with `inline: true`; missing file, folder, and bad base64; the audit table | The file lands in `<root>/<team>/in/data.bin` and the result is `{path, size, digest}` with `sha256:<hex>`; the listing names `folder`, one `dir` entry, then one `file` entry with `size` and an ISO `modified`, never the marker; the download returns the same bytes in `content` with no `url`; `not_found` twice, `invalid_argument` on `content`; `file:upload` and `file:download` audit rows hold team, path, size, and digest, and no `tool:upload` row holds the base64 | simulated |
| T0602-98 | `upload` without `content`, then PUT 300 kB to its `url`; `download` and GET its `url`; a call with `Host` set to the public hostname, on a gateway with `public_path` | The ticket has `url`, `method: "PUT"`, `form_url` (`url` plus `/form`), `expiresAt`, `maxSize`; the PUT answers 201 with `{path, size, digest}` and leaves no temporary file; the GET returns the bytes with `Content-Type: application/octet-stream`, `Content-Disposition: attachment; filename*=UTF-8''...`, `nosniff`, `no-store`, and `Content-Length`; the public call's URL is `https://<public hostname><public_path>/files/<token>` and works on `/mcp/files/...` too; two audit rows | simulated |
| T0602-99 | A ticket used twice; a ticket after `ticket_ttl_s` (test clock); an upload ticket's `form_url` after use and after expiry; unknown and malformed tokens; an upload that fails | The second use, the expired ticket, and every bad token get 404 with an empty body; an upload ticket that failed on an existing file is gone too (409, then 404) and its audit row says `conflict` | simulated |

## OpenCode and usage meters

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-100 | Start OpenCode with a simple key, validate effort, wait and reply | Only enabled tools appear, the configured model is used, unsupported effort fails, sessions resume | simulated |
| T0602-101 | Read usage from both tool sets with fake CLIs | Shared one-minute cache, normalized windows, no reset identifiers, a failed meter warns and returns null | simulated |

## Live client cases

| Id | Checks | Pass condition | Level |
| --- | --- | --- | --- |
| T0602-50 | Claude Code, Codex, and the claude.ai connector, each connected with `gw-admin connect`, list tools, start a job with a runtime tool, and collect it; then the same with a `--tools full` key and `catalog`, `assign`, `result` | The `simple` key lists 8 tools with three runtimes and the `full` key 12; the result arrives through `wait`, `status`, `result`, or tasks | not-tested-for-real |
| T0602-88 | Live on the user's computer: one background job per runtime tool from Claude Code with MCP tasks, the session working on while it runs; the same with `wait`; from Codex, the completion message for a `codex` tool job; one peer call from each runtime to another | Claude Code is told when each job ends; `wait` returns each record; the Codex thread gets the message; every peer answer reaches its starter | not-tested-for-real |
