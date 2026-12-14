# Tool reference

The 12 MCP tools the gateway serves at `/mcp`, in `tools/list` order, with every parameter, default, result field, and error code. The schemas come from `app/packages/fastmcp/src/gw_tooling/tools.py`; the behavior comes from `app/src/mcp_gateway/core.py`. For the everyday loop, read [usage.md](usage.md).

## Contents

- [Rules for every tool](#rules-for-every-tool)
- [Job record](#job-record)
- [assign](#assign)
- [steer](#steer)
- [interrupt](#interrupt)
- [list](#list)
- [result](#result)
- [transcript](#transcript)
- [archive](#archive)
- [unarchive](#unarchive)
- [delete](#delete)
- [prune](#prune)
- [catalog](#catalog)
- [peers](#peers)
- [Error codes](#error-codes)

## Rules for every tool

| Tool | Scope | Worker may call | Refused while paused | Annotations |
| --- | --- | --- | --- | --- |
| `assign` | `run` | yes | yes | `openWorldHint: true` |
| `steer` | `run` | yes | yes | `destructiveHint: false` |
| `interrupt` | `run` | yes | no | `destructiveHint: true` |
| `list` | `read` | no | no | `readOnlyHint: true` |
| `result` | `read` | yes | no | `readOnlyHint: true` |
| `transcript` | `read` | yes | no | `readOnlyHint: true` |
| `archive` | `run` | no | yes | `idempotentHint: true`, `destructiveHint: false` |
| `unarchive` | `run` | no | yes | `idempotentHint: true`, `destructiveHint: false` |
| `delete` | `run` | no | yes | `destructiveHint: true` |
| `prune` | `run` | no | yes | `destructiveHint: false` |
| `catalog` | `read` | yes | no | `readOnlyHint: true` |
| `peers` | `read` | yes | no | `readOnlyHint: true` |

- A client key has scopes `read`, `run`, and `admin`; keys get `read,run` unless created with `--scopes`. `tools/list` hides a tool whose scope the key lacks, and a call to it returns `insufficient_scope`.
- "Worker" means a level-1 job calling back with its capability token. A worker sees only the tools marked yes.
- Every input schema has `"additionalProperties": false`: an unknown field returns `invalid_argument` with `field`.
- A session argument takes the session id (`ses_<16 hex>`) or its name. A name matches `^[a-z0-9][a-z0-9-]{0,39}$` and is unique per principal. A job argument matches `^job_[0-9a-f]{16}$`.
- Every lookup is limited to the caller's principal; another principal's session or job returns `not_found`. A worker reaches only sessions and jobs of its own root tree.
- A business failure returns `isError: true` and `structuredContent.error` = `{"code", "message", ...extra fields}`. Success returns `structuredContent` and the same JSON as one text block.
- Rate limits per principal (per root tree for a worker): `limits.calls_per_min` tool calls (default 60) and `limits.assign_per_min` `assign` calls (default 10), each over a 60-second window. Excess calls return `rate_limited` with `retry_after_s`.
- While the gateway is paused (`gw-admin pause`), the tools marked "Refused while paused" return `paused`; reads and `interrupt` keep working.
- Every call writes one audit row with the arguments, secrets redacted.

## Job record

`result`, the final result of an `assign` task, and part of the `assign` receipt use this object. Fields that do not apply are `null`.

| Field | Type | Meaning |
| --- | --- | --- |
| `job` | string | Job id, `job_<16 hex>` |
| `session` | string | Session id, `ses_<16 hex>` |
| `name` | string or null | Session name |
| `state` | string | `queued`, `running`, `done`, `needs_input`, `failed`, or `interrupted` ([usage.md](usage.md#job-states)) |
| `answer` | string or null | The worker's final message |
| `questions` | array of strings | The items under the `Questions for the lead` heading when `state` is `needs_input`; otherwise `[]` |
| `error` | object or null | `{"code", "message"}` when `state` is `failed` or `interrupted` |
| `runtime`, `model`, `effort` | string or null | The session's runtime, model, and effort |
| `cwd` | string or null | The session's resolved folder |
| `root_job` | string | The level-1 job of the tree (the job itself for a level-1 job) |
| `parent_job` | string or null | The job that delegated this one |
| `depth` | integer | 1 for a job a client assigned, 2 for a job a worker assigned |
| `created_at`, `started_at`, `finished_at`, `deadline_at` | string or null | ISO 8601 times |
| `seconds_since_last_event` | number or null | For a `queued` or `running` job: seconds since the runtime last reported activity |
| `latest_message` | string or null | For a `running` job: the worker's latest message, up to 2000 characters |
| `usage` | object | Runtime counters plus `wall_s` (seconds since start) and `children` (jobs this job created) |
| `jobs` | array of strings | Only from `result` with `session`: every job id of the session in creation order |

## assign

Submit a job to a new session (`name` and `cwd`) or to an existing session (`session`). Returns at once; the job runs in the background.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `text` | string, required | none | 1 to 100000 characters; the task for the worker |
| `session` | string | none | 1 to 100 characters; name or id of an existing session; makes the call a follow-up |
| `name` | string | none | Required for a new session; pattern `^[a-z0-9][a-z0-9-]{0,39}$`; `conflict` when the name is taken |
| `cwd` | string | worker: the parent job's folder | Required for a new session from a client; 1 to 4096 characters; absolute; see [cwd rules](#cwd-rules) |
| `runtime` | string | the first runtime in configuration order that is enabled and whose CLI file exists | One of the configured runtimes (`claude`, `codex`, `antigravity`) |
| `model` | string | the runtime's default model in `catalog` | Up to 100 characters; must be a model `catalog` lists |
| `effort` | string | the model's `default_effort` in `catalog` | Up to 20 characters; must be one of the model's efforts |
| `timeout_s` | integer | `limits.job_timeout_s` (3600) | At least 60; capped at `limits.job_timeout_s` |
| `budget_s` | integer | `limits.root_budget_s` (7200) | At least 60; capped at `limits.root_budget_s`; applies to a level-1 job only |
| `caller_label` | string | none | Up to 80 characters; stored on the session and shown by `list` |

- A worker may pass only `text`, `session`, `name`, `cwd`, `runtime`, `model`, `effort`, and `timeout_s`; any other field returns `invalid_argument`.
- Follow-up: a `name`, `runtime`, `model`, `effort`, or `cwd` that differs from the session's returns `invalid_argument`. The job queues behind a running job of the same session, and an archived session is restored.
- A disabled runtime (off in configuration, CLI not found, or not logged in) returns `disabled_runtime` with `runtime` and `reason`.
- When another queued or running session uses the same resolved `cwd`, the call succeeds and `warnings` names that session.
- At most `limits.max_running` jobs (default 4) run at once on the host; the rest stay `queued`. A session runs one job at a time.

Receipt, when the client did not request an MCP task:

```json
{"job": "job_81c0a1b2c3d4e5f6", "session": "ses_1f2e3d4c5b6a7980", "name": "fix-login",
 "cwd": "/home/me/code/app", "state": "queued", "warnings": [],
 "next": "Poll result(job) until the state is done, needs_input, failed, or interrupted."}
```

- From an interactive Codex session on the gateway host, with `notify_codex = true`, the receipt adds `notification` ("A message will arrive in this Codex thread (<thread id>) when the job is done, needs_input, or failed.") and `next` says to wait for that message or poll ([usage.md](usage.md#codex-completion-messages)).
- A client that declares MCP tasks (the `io.modelcontextprotocol/tasks` extension on revision 2026-07-28, or `params.task` on 2025-11-25) gets a task instead of the receipt; the task's final result is the job record, and `needs_input` maps to `input_required` (2026-07-28) or `completed` with the questions (2025-11-25).
- Errors: `invalid_argument`, `not_found`, `conflict`, `cwd_not_allowed`, `disabled_runtime`, `limit_exceeded`, `paused`, `rate_limited`, `insufficient_scope`.

### cwd rules

1. `cwd` must be absolute, else `invalid_argument`.
2. The gateway resolves symlinks and `..` with `realpath`.
3. The resolved path must be an existing directory, else `cwd_not_allowed` with `reason: "not a directory"`.
4. It must equal or lie under one entry of `allowed_roots`, else `cwd_not_allowed` with `reason: "outside allowed roots"`.
5. It must not be, contain, or lie under the gateway's data folder or configuration folder, else `cwd_not_allowed` with `reason: "gateway directory"`.

`cwd` is only where the worker starts. Under `approvals = "auto"` the worker may read, write, and run commands anywhere the user can ([SECURITY.md](../SECURITY.md)).

## steer

Add a message to the running turn of a session.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `session` | string, required | none | 1 to 100 characters, name or id |
| `text` | string, required | none | 1 to 20000 characters |

- Result: `{"job": "<running job>", "method": "steer"}`. The transcript records a `user_message` event with `"steered": true`.
- Supported by `claude` and `codex`. On `antigravity` it returns `unsupported` with `runtime`, `operation`, and `advice` ("Send the text with assign; it queues behind the running turn.").
- A worker may not steer a session in its own ancestor chain: `limit_exceeded` with `limit: "cycle"`.
- Errors: `not_found`, `no_running_job` (nothing running, or the turn has not started within 15 seconds), `unsupported`, `limit_exceeded`, `paused`.

## interrupt

Stop the running turn of a session and, with `cascade`, every queued or running descendant job. Queued jobs of the same session stay queued.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `session` | string, required | none | 1 to 100 characters, name or id |
| `cascade` | boolean | `true` | Also interrupt the job's descendants |

- Result: `{"job": "<job>", "method": "interrupt", "interrupted": ["<job>", "<child job>", ...]}`.
- Each runtime gets up to 25 seconds to confirm the stop; otherwise its process group is killed. On `claude`, background tasks are stopped first. The job ends `interrupted` with error code `interrupted`.
- Works while the gateway is paused.
- Errors: `not_found`, `no_running_job`.

## list

List your sessions, newest activity first.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `all` | boolean | `false` | List every principal's sessions; needs scope `admin`, else `insufficient_scope` |
| `archived` | boolean | `false` | List archived sessions instead of active ones |
| `cwd` | string | none | Up to 4096 characters; keep sessions whose `cwd` equals or lies under this folder |

- Result: `{"sessions": [...]}`, each entry with `id`, `name`, `runtime`, `model`, `effort`, `cwd`, `state`, `last_message`, `last_activity`, `caller_label`, `root_job`, `archived`, `principal`, and `unfinished_jobs` (`id`, `state`, `started_at`, `seconds_since_last_event`).
- `state` is `archived` for an archived session, else the state of its first unfinished job, else `needs_input` when its latest job needs input, else `idle`.

## result

Return a job record. Never waits.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `job` | string | none | Pattern `^job_[0-9a-f]{16}$` |
| `session` | string | none | 1 to 100 characters, name or id |

- Give exactly one of `job` or `session`, else `invalid_argument`.
- With `session`: the latest job's record plus `jobs`, every job id of the session in creation order. A session with no jobs returns `not_found`.
- Errors: `invalid_argument`, `not_found`.

## transcript

Read a session's events, oldest first, with secrets redacted.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `session` | string, required | none | 1 to 100 characters, name or id |
| `since` | integer | none | At least 0; return events after this event id |
| `limit` | integer | 50 | 1 to 200 |
| `job` | string | none | Pattern `^job_[0-9a-f]{16}$`; only this job's events |

- Result: `{"events": [{"id", "job", "time", "kind", ...}], "next": <last event id>, "more": <bool>}`.
- Without `since`: the latest `limit` events, and `more` is `false`. With `since`: the next `limit` events after that id, and `more` says whether more follow; pass `next` as the new `since`.
- Event kinds: `user_message`, `delegation`, `agent_message`, `command`, `file_change`, `tool_call`, `permission`, `usage`, `background`, `error`, and `notification_error`.
- Values that start with `gwk_`, `gwc_`, `sk-`, `ghp_`, or `github_pat_`, and the text after `Bearer `, appear as `[redacted]`.
- Errors: `not_found`.

## archive

Hide an idle session from `list`.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `session` | string, required | none | 1 to 100 characters, name or id |

- Result: `{"session": "<id>", "method": "archive"}`, plus `warning` when the runtime's own session stays unchanged. Only `codex` archives its own session; `claude` and `antigravity` return a warning and the gateway still archives.
- Errors: `not_found`, `conflict` (the session has a queued or running job).

## unarchive

Restore an archived session.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `session` | string, required | none | 1 to 100 characters, name or id |

- Result: `{"session": "<id>", "method": "unarchive"}`, plus `warning` as for `archive`.
- Errors: `not_found`.

## delete

Remove an idle session with its jobs and events. Files in `cwd` are never touched, and the audit rows stay.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `session` | string, required | none | 1 to 100 characters, name or id |

- Result: `{"session": "<id>", "method": "delete"}`, plus `warning` when the runtime's own session could not be deleted.
- Errors: `not_found`, `conflict` (a queued or running job; a job waiting for background tasks is `running`, so interrupt it first).

## prune

Archive your sessions that have been idle longer than `older_than` hours, and stop leftover process groups of your finished jobs. Never deletes.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `older_than` | number | 24 | At least 0, in hours |

- Result: `{"archived": ["<session id>", ...], "stopped_process_groups": [<pgid>, ...], "warnings": ["<text>", ...]}`.
- Skips a session with a queued or running job. Stops only process groups recorded during the current boot: SIGTERM, then SIGKILL after 10 seconds.

## catalog

List runtimes, limits, budget, allowed roots, and the MCP revision in use. No parameters.

```json
{
  "runtimes": {
    "codex": {
      "version": "<cli version>", "logged_in": true, "auth_method": "<method>", "approvals": "auto",
      "supports": ["archive", "delegate", "delete", "interrupt", "resume", "steer"], "unsupported": ["background"],
      "disabled": false, "disabled_reason": null,
      "models": {"<model id>": {"efforts": ["low", "medium", "high"], "default": true, "default_effort": "medium"}}
    }
  },
  "limits": {"depth": 2, "fanout": 4, "concurrent_per_root": 8, "job_timeout_s": 3600, "root_budget_s": 7200, "max_running": 4},
  "budget": {"root_job": null, "remaining_s": null, "remaining_children": null},
  "allowed_roots": ["/home/me/code"],
  "revision": "2026-07-28",
  "tasks": true,
  "paused": false,
  "warnings": []
}
```

- `supports` per runtime: `claude` has `background`, `delegate`, `delete`, `interrupt`, `resume`, `steer`; `codex` has `archive`, `delegate`, `delete`, `interrupt`, `resume`, `steer`; `antigravity` has `delegate`, `delete`, `interrupt`, `resume`.
- `disabled_reason` is `disabled in configuration`, `CLI not found ...`, or `not logged in`. An unknown login status adds a warning and does not disable the runtime.
- Version and login status are cached for 60 seconds, model lists for 10 minutes; a failed model listing returns the last known list with a warning.
- `budget` is filled only for a worker: its root job, the seconds left of the root budget, and the children it may still create.

## peers

List the jobs of a root tree and the delegation limits left.

| Parameter | Type | Default | Rules |
| --- | --- | --- | --- |
| `job` | string | worker: its own root | Pattern `^job_[0-9a-f]{16}$`; required with a client key (any of your jobs; its root tree is used) |

- Result: `{"root_job", "jobs": [{"job", "session", "name", "runtime", "state", "parent_job", "depth", "cwd"}], "remaining": {"depth", "children", "concurrent", "budget_s"}}`.
- Errors: `invalid_argument` (client key without `job`), `not_found`.

## Error codes

| Code | When | Extra fields |
| --- | --- | --- |
| `invalid_argument` | Schema or rule violation | `field`; `valid` for a bad `model` or `effort` |
| `not_found` | Unknown or foreign session or job | `handle` |
| `conflict` | Session busy, name taken, database busy | `reason` |
| `cwd_not_allowed` | `cwd` fails the [cwd rules](#cwd-rules) | `cwd`, `reason` |
| `no_running_job` | `steer` or `interrupt` with nothing running | |
| `unsupported` | The runtime lacks the operation | `runtime`, `operation`, `advice` |
| `disabled_runtime` | Runtime off, CLI missing, or not logged in | `runtime`, `reason` |
| `limit_exceeded` | Delegation limit | `limit` (`depth`, `fanout`, `concurrent_per_root`, `budget`, `cycle`), `value`, `max` |
| `paused` | The gateway is paused | |
| `insufficient_scope` | The key lacks the tool's scope, a worker calls a client-only tool, or `list` with `all` lacks `admin` | `scope` |
| `rate_limited` | Per-principal rate limit | `retry_after_s` |

Job `error.code` values in a job record: `interrupted`, `timeout`, `gateway_restart` (the gateway restarted while the job was unfinished), `runtime_failed`, `runtime_unavailable`, `runtime_auth`, and `invalid_argument` (the runtime rejected a listed model or effort).

HTTP answers before any tool runs: 421 for a bad `Host`, 403 for a present `Origin` not in `allowed_origins`, 404 for another path, 405 for `GET` or `DELETE` on `/mcp`, 413 for a body over 4 MiB, 401 for a missing or invalid key, and 429 with `Retry-After` after repeated failed key attempts.
